"""Per-profile rule snippets injected as a bounded system prompt section.

A rule is a small Markdown text stored at ``$HERMES_HOME/purge/rules/<id>.md``.
Rules never touch project files (no AGENTS.md / CLAUDE.md edits): they ride the
plugin's own system prompt section, so they are reversible by construction.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import store

RULE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
MAX_RULE_BYTES = 32 * 1024
MAX_RULES = 40


def _rule_path(rule_id: str) -> Path:
    if not RULE_ID_RE.match(rule_id or ""):
        raise ValueError("rule id must match ^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
    return store.rules_dir() / f"{rule_id}.md"


def list_rules() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for path in sorted(store.rules_dir().glob("*.md")):
        if not RULE_ID_RE.match(path.stem):
            continue
        try:
            text = path.read_text(encoding="utf-8")
            stat = path.stat()
        except OSError:
            continue
        out.append({"id": path.stem, "text": text, "bytes": stat.st_size, "mtime": int(stat.st_mtime)})
    return out


def get_rule(rule_id: str) -> str | None:
    path = _rule_path(rule_id)
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def add_rule(rule_id: str, text: str) -> dict[str, Any]:
    path = _rule_path(rule_id)
    body = (text or "").strip()
    if not body:
        raise ValueError("rule text is empty")
    raw = body.encode("utf-8")
    if len(raw) > MAX_RULE_BYTES:
        raise ValueError(f"rule too large ({len(raw)} bytes > {MAX_RULE_BYTES})")
    if len(list_rules()) >= MAX_RULES and not path.exists():
        raise ValueError(f"too many rules (max {MAX_RULES})")
    existed = path.exists()
    if existed:
        store.create_backup(f"rule:{rule_id}")
    store.write_text_atomic(path, body + "\n", mode=0o600)
    store.audit("rule.saved", rule=rule_id, bytes=len(raw), replaced=existed)
    return {"id": rule_id, "bytes": len(raw), "replaced": existed}


def remove_rule(rule_id: str) -> bool:
    path = _rule_path(rule_id)
    if not path.exists():
        return False
    store.create_backup(f"rule-remove:{rule_id}")
    path.unlink()
    store.audit("rule.removed", rule=rule_id)
    return True


def render_rules(max_chars: int = 1200) -> str:
    """Render rules as a compact Markdown block, bounded by *max_chars*."""
    rules = list_rules()
    if not rules:
        return ""
    lines = ["### Rules (purge-hermes)"]
    used = len(lines[0]) + 1
    for rule in rules:
        snippet = rule["text"].strip()
        if not snippet:
            continue
        block = f"- **{rule['id']}**: {snippet}"
        if used + len(block) + 1 > max_chars:
            lines.append("… (more rules truncated)")
            break
        lines.append(block)
        used += len(block) + 1
    return "\n".join(lines)
