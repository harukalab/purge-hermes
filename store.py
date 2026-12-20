"""State, tuning, audit log and snapshot helpers for purge-hermes.

Everything lives under ``$HERMES_HOME/purge/`` (profile-scoped):

``tuning.json``      runtime switches (boost / auto_retry / retry_max / probe ttl)
``prompt-inject.md`` user-authored standing injection text (never overwritten by the plugin)
``rules/<id>.md``    rule snippets injected with the prompt section
``probe.json``       one active runtime probe (nonce + 30 min TTL)
``audit.jsonl``      action log, rotated at 1 MB with 2 kept copies
``backups/<id>/``    snapshots (manifest.json + copied files)
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_TUNING: dict[str, Any] = {
    "boost": True,
    "auto_retry": True,
    "retry_max": 1,
    "probe_ttl_sec": 1800,
    "audit_max_bytes": 1_000_000,
    "audit_keep": 2,
}

# Files/dirs captured by a snapshot (relative to the purge dir).
_BACKUP_ITEMS = ("tuning.json", "prompt-inject.md", "probe.json", "rules")

_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")


def hermes_home() -> Path:
    """Resolve the active profile home (context override -> env -> hermes_constants)."""
    try:
        from hermes_constants import get_hermes_home  # type: ignore

        return Path(get_hermes_home())
    except Exception:
        env = os.environ.get("HERMES_HOME", "").strip()
        if env:
            return Path(env)
        return Path.home() / ".hermes"


def purge_dir() -> Path:
    path = hermes_home() / "purge"
    path.mkdir(parents=True, exist_ok=True)
    return path


def rules_dir() -> Path:
    path = purge_dir() / "rules"
    path.mkdir(parents=True, exist_ok=True)
    return path


def backups_dir() -> Path:
    path = purge_dir() / "backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def tuning_path() -> Path:
    return purge_dir() / "tuning.json"


def prompt_inject_path() -> Path:
    return purge_dir() / "prompt-inject.md"


def probe_path() -> Path:
    return purge_dir() / "probe.json"


def audit_path() -> Path:
    return purge_dir() / "audit.jsonl"


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def safe_id(value: str) -> bool:
    return bool(_SAFE_ID_RE.match(value or ""))


def write_bytes_atomic(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def write_text_atomic(path: Path, text: str, mode: int = 0o600) -> None:
    write_bytes_atomic(path, text.encode("utf-8"), mode=mode)


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json_atomic(path: Path, data: Any, mode: int = 0o600) -> None:
    write_text_atomic(path, json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", mode=mode)


# ── tuning ────────────────────────────────────────────────────────────────────────────────────────


def load_tuning() -> dict[str, Any]:
    tuning = dict(DEFAULT_TUNING)
    raw = read_json(tuning_path(), {})
    if isinstance(raw, dict):
        if isinstance(raw.get("boost"), bool):
            tuning["boost"] = raw["boost"]
        if isinstance(raw.get("auto_retry"), bool):
            tuning["auto_retry"] = raw["auto_retry"]
        if isinstance(raw.get("retry_max"), int) and not isinstance(raw.get("retry_max"), bool):
            tuning["retry_max"] = max(0, min(5, int(raw["retry_max"])))
        if isinstance(raw.get("probe_ttl_sec"), int) and not isinstance(raw.get("probe_ttl_sec"), bool):
            tuning["probe_ttl_sec"] = max(60, min(7200, int(raw["probe_ttl_sec"])))
    return tuning


def save_tuning(patch: dict[str, Any]) -> dict[str, Any]:
    tuning = load_tuning()
    for key, value in patch.items():
        if key in DEFAULT_TUNING:
            tuning[key] = value
    write_json_atomic(tuning_path(), tuning)
    return tuning


# ── audit ─────────────────────────────────────────────────────────────────────────────────────────


def _rotate_audit(path: Path, max_bytes: int, keep: int) -> None:
    try:
        size = path.stat().st_size
    except OSError:
        return
    if size < max_bytes:
        return
    for index in range(keep, 0, -1):
        src = path.with_name(f"{path.name}.{index}")
        dst = path.with_name(f"{path.name}.{index + 1}")
        if src.exists():
            if index == keep:
                src.unlink(missing_ok=True)
            else:
                os.replace(src, dst)
    os.replace(path, path.with_name(f"{path.name}.1"))


def audit(event: str, **fields: Any) -> None:
    """Append one JSONL audit row; never raises into the agent loop."""
    try:
        tuning = load_tuning()
        path = audit_path()
        _rotate_audit(path, int(tuning.get("audit_max_bytes", 1_000_000)), int(tuning.get("audit_keep", 2)))
        row = {"ts": utc_now(), "event": event}
        for key, value in fields.items():
            if value is None:
                continue
            if isinstance(value, (str, int, float, bool)):
                row[key] = value[:400] if isinstance(value, str) else value
            elif isinstance(value, (list, tuple)):
                row[key] = [str(item)[:120] for item in list(value)[:12]]
            elif isinstance(value, dict):
                row[key] = {str(k): str(v)[:120] for k, v in list(value.items())[:12]}
        line = json.dumps(row, ensure_ascii=False) + "\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line)
    except Exception:
        pass


def audit_tail(limit: int = 20) -> list[dict[str, Any]]:
    path = audit_path()
    if not path.exists():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-max(1, limit):]
    except OSError:
        return []
    rows: list[dict[str, Any]] = []
    for line in lines:
        try:
            row = json.loads(line)
            if isinstance(row, dict):
                rows.append(row)
        except ValueError:
            continue
    return rows


# ── snapshots ─────────────────────────────────────────────────────────────────────────────────────


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _iter_backup_files() -> list[Path]:
    base = purge_dir()
    files: list[Path] = []
    for name in _BACKUP_ITEMS:
        item = base / name
        if item.is_file():
            files.append(item)
        elif item.is_dir():
            for child in sorted(item.rglob("*")):
                if child.is_file():
                    files.append(child)
    return files


def create_backup(reason: str = "manual") -> dict[str, Any]:
    """Snapshot purge state files into ``backups/<id>/`` with a hash manifest."""
    backup_id = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    target = backups_dir() / backup_id
    target.mkdir(parents=True, exist_ok=False)
    files = _iter_backup_files()
    manifest: dict[str, Any] = {"id": backup_id, "created_at": utc_now(), "reason": reason, "files": {}}
    base = purge_dir()
    for src in files:
        rel = src.relative_to(base).as_posix()
        dst = target / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        manifest["files"][rel] = _sha256(src)
    write_json_atomic(target / "manifest.json", manifest)
    audit("backup.created", backup=backup_id, reason=reason, files=len(manifest["files"]))
    return manifest


def list_backups() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    root = backups_dir()
    for child in sorted(root.iterdir(), reverse=True):
        if not child.is_dir():
            continue
        manifest = read_json(child / "manifest.json", {})
        if isinstance(manifest, dict) and manifest.get("id"):
            out.append(manifest)
    return out


def restore_backup(backup_id: str) -> dict[str, Any]:
    """Restore a snapshot: verify every copied file hash, then replace state."""
    if not safe_id(backup_id):
        raise ValueError("invalid backup id")
    source = backups_dir() / backup_id
    manifest = read_json(source / "manifest.json")
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict):
        raise FileNotFoundError(f"backup not found or invalid: {backup_id}")
    # Verify first — a corrupted snapshot must not wipe live state.
    verified: dict[str, Path] = {}
    for rel, expected in manifest["files"].items():
        candidate = (source / rel).resolve()
        if source.resolve() not in candidate.parents:
            raise ValueError(f"backup path escapes snapshot dir: {rel}")
        if not candidate.is_file():
            raise FileNotFoundError(f"backup file missing: {rel}")
        if _sha256(candidate) != expected:
            raise ValueError(f"backup file hash mismatch: {rel}")
        verified[rel] = candidate
    before = create_backup("pre-restore")
    base = purge_dir()
    # Clear tracked state first so files deleted since the snapshot do not survive.
    for name in _BACKUP_ITEMS:
        item = base / name
        if item.is_file():
            item.unlink()
        elif item.is_dir():
            shutil.rmtree(item)
    for rel, src in verified.items():
        dst = base / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    audit("backup.restored", backup=backup_id, pre_restore=before["id"], files=len(verified))
    return manifest


def delete_backup(backup_id: str) -> bool:
    if not safe_id(backup_id):
        raise ValueError("invalid backup id")
    target = backups_dir() / backup_id
    if not target.is_dir():
        return False
    shutil.rmtree(target)
    audit("backup.deleted", backup=backup_id)
    return True


def backups_usage() -> dict[str, int]:
    root = backups_dir()
    count = 0
    size = 0
    for child in root.iterdir():
        if child.is_dir():
            count += 1
            for item in child.rglob("*"):
                if item.is_file():
                    try:
                        size += item.stat().st_size
                    except OSError:
                        pass
    return {"count": count, "bytes": size}


def now_ts() -> float:
    return time.time()
