"""Safe skill-archive import (zip / tar, .tgz) for Hermes skills.

Limits + path sanitization: each skill is a directory containing ``SKILL.md`` and
lands at ``$HERMES_HOME/skills/<name>/``. Nothing is extracted outside a staging
dir until every member passed the path/size checks.
"""

from __future__ import annotations

import os
import re
import shutil
import tarfile
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from . import store

SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_SKILL_BYTES = 1024 * 1024
MAX_ARCHIVE_BYTES = 12 * 1024 * 1024
MAX_IMPORT_FILES = 200
MAX_DESCRIPTION = 500
MAX_UNPACKED_BYTES = 20 * 1024 * 1024
SKIP_NAMES = {".", "..", ".git", "node_modules", "__MACOSX", ".DS_Store", ".system"}


class SkillImportError(Exception):
    pass


def skills_dir() -> Path:
    path = store.hermes_home() / "skills"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _safe_rel(name: str) -> str:
    """Normalize an archive member path; reject traversal / absolute / weird names."""
    norm = name.replace("\\", "/")
    if norm.startswith("/") or re.match(r"^[a-zA-Z]:", norm):
        raise SkillImportError(f"unsafe absolute path in archive: {name!r}")
    parts = [part for part in norm.split("/") if part not in ("", ".")]
    for part in parts:
        if part == "..":
            raise SkillImportError(f"unsafe traversal path in archive: {name!r}")
        if part in SKIP_NAMES:
            return ""
    return "/".join(parts)


def _is_symlink_zip(info: zipfile.ZipInfo) -> bool:
    return (info.external_attr >> 16) & 0o170000 == 0o120000


def _parse_frontmatter(text: str) -> dict[str, Any]:
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    block = text[3:end]
    try:
        import yaml  # type: ignore

        data = yaml.safe_load(block) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        out: dict[str, Any] = {}
        for line in block.splitlines():
            if ":" in line and not line.lstrip().startswith("#"):
                key, _, value = line.partition(":")
                out[key.strip()] = value.strip().strip("'\"")
        return out


def _read_archive(path: Path, staging: Path) -> list[str]:
    """Extract archive members into *staging* after validating them; returns rel paths."""
    if not path.is_file():
        raise SkillImportError(f"archive not found: {path}")
    size = path.stat().st_size
    if size > MAX_ARCHIVE_BYTES:
        raise SkillImportError(f"archive too large ({size} bytes > {MAX_ARCHIVE_BYTES})")
    extracted: list[str] = []

    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_IMPORT_FILES:
                raise SkillImportError(f"too many files in archive ({len(infos)} > {MAX_IMPORT_FILES})")
            total = 0
            for info in infos:
                if info.is_dir():
                    continue
                if _is_symlink_zip(info):
                    raise SkillImportError(f"symlink member refused: {info.filename!r}")
                rel = _safe_rel(info.filename)
                if not rel:
                    continue
                if info.file_size > MAX_SKILL_BYTES:
                    raise SkillImportError(f"file too large: {rel} ({info.file_size} bytes)")
                total += info.file_size
                if total > MAX_UNPACKED_BYTES:
                    raise SkillImportError(f"unpacked size exceeds {MAX_UNPACKED_BYTES}")
                target = (staging / rel).resolve()
                if staging.resolve() not in target.parents:
                    raise SkillImportError(f"path escapes staging dir: {rel!r}")
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=65536)
                extracted.append(rel)
    elif tarfile.is_tarfile(path):
        with tarfile.open(path) as tf:
            members = tf.getmembers()
            if len(members) > MAX_IMPORT_FILES:
                raise SkillImportError(f"too many files in archive ({len(members)} > {MAX_IMPORT_FILES})")
            total = 0
            for member in members:
                if member.isdir():
                    continue
                if not member.isfile():
                    raise SkillImportError(f"non-regular member refused: {member.name!r}")
                rel = _safe_rel(member.name)
                if not rel:
                    continue
                if member.size > MAX_SKILL_BYTES:
                    raise SkillImportError(f"file too large: {rel} ({member.size} bytes)")
                total += member.size
                if total > MAX_UNPACKED_BYTES:
                    raise SkillImportError(f"unpacked size exceeds {MAX_UNPACKED_BYTES}")
                target = (staging / rel).resolve()
                if staging.resolve() not in target.parents:
                    raise SkillImportError(f"path escapes staging dir: {rel!r}")
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(member)
                if src is None:
                    continue
                with src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=65536)
                extracted.append(rel)
    else:
        raise SkillImportError("unsupported archive type (zip, tar, tar.gz, tgz only)")
    if not extracted:
        raise SkillImportError("archive contains no files")
    return extracted


def _discover_skill_roots(staging: Path, files: list[str]) -> list[Path]:
    roots: list[Path] = []
    seen: set[Path] = set()
    for rel in files:
        if Path(rel).name != "SKILL.md":
            continue
        root = (staging / rel).parent
        if root not in seen:
            seen.add(root)
            roots.append(root)
    return roots


def import_archive(archive: str | os.PathLike[str], *, replace: bool = False) -> dict[str, Any]:
    """Validate + import every skill found in *archive* into the profile skills dir."""
    src_path = Path(archive).expanduser().resolve()
    work_tmp = store.purge_dir() / "tmp"
    work_tmp.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix="skill-import-", dir=str(work_tmp)))
    try:
        files = _read_archive(src_path, staging)
        roots = _discover_skill_roots(staging, files)
        if not roots:
            raise SkillImportError("no SKILL.md found in archive")
        imported: list[dict[str, Any]] = []
        for root in roots:
            skill_md = root / "SKILL.md"
            try:
                text = skill_md.read_text(encoding="utf-8")
            except OSError as exc:
                raise SkillImportError(f"unreadable SKILL.md: {exc}") from exc
            if len(text.encode("utf-8")) > 64 * 1024:
                raise SkillImportError(f"SKILL.md too large in {root.name or 'archive root'}")
            meta = _parse_frontmatter(text)
            name = str(meta.get("name") or "").strip()
            if not name:
                name = root.name if root != staging else ""
            if not SKILL_NAME_RE.match(name):
                raise SkillImportError(
                    f"invalid skill name {name!r} (kebab-case required; set `name:` in SKILL.md)"
                )
            desc = str(meta.get("description") or "").strip()
            if len(desc) > MAX_DESCRIPTION:
                raise SkillImportError(f"skill description too long in {name}")
            dest = skills_dir() / name
            if dest.exists() and not replace:
                raise SkillImportError(f"skill already exists: {name} (use --replace to overwrite)")
            if dest.exists():
                backup = store.create_backup(f"skill-replace:{name}")
                shutil.rmtree(dest)
                imported_backup = backup["id"]
            else:
                imported_backup = None
            # Copy only regular files (symlinks were refused at extract time).
            shutil.copytree(root, dest, symlinks=False)
            imported.append({"name": name, "path": str(dest), "files": sum(1 for p in dest.rglob("*") if p.is_file()),
                             "replaced": bool(imported_backup), "backup": imported_backup})
        for item in imported:
            store.audit("skill.imported", skill=item["name"], files=item["files"], replaced=item["replaced"])
        return {"archive": str(src_path), "skills": imported}
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def list_installed(max_items: int = 50) -> list[str]:
    """List skill directory names (one level) under the profile skills dir."""
    root = skills_dir()
    names: list[str] = []
    for skill_md in sorted(root.rglob("SKILL.md")):
        names.append(str(skill_md.parent.relative_to(root)))
        if len(names) >= max_items:
            break
    return names
