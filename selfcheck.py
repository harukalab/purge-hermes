"""Layered self-check for purge-hermes."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from . import inject, probe, rules, store

OK = "ok"
PENDING = "pending"
BROKEN = "broken"
INFO = "info"


def _layer(name: str, state: str, detail: str = "") -> dict[str, str]:
    return {"layer": name, "state": state, "detail": detail}


def _writable_dir(path: Path) -> tuple[bool, str]:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe_file = path / f".write-test-{os.getpid()}"
        probe_file.write_text("x", encoding="utf-8")
        probe_file.unlink()
        return True, str(path)
    except OSError as exc:
        return False, f"{path}: {exc}"


def run_selfcheck(
    *,
    section_registered: bool = True,
    hooks_registered: list[str] | None = None,
    commands_registered: list[str] | None = None,
) -> dict[str, Any]:
    hooks_registered = hooks_registered or []
    commands_registered = commands_registered or []
    layers: list[dict[str, str]] = []

    # 1. plugin wiring
    expected_hooks = ["pre_llm_call", "post_llm_call", "on_session_end"]
    missing_hooks = [h for h in expected_hooks if h not in hooks_registered]
    if missing_hooks:
        layers.append(_layer("hooks", BROKEN, f"missing hooks: {', '.join(missing_hooks)}"))
    else:
        layers.append(_layer("hooks", OK, f"{len(hooks_registered)} hook(s) registered"))
    layers.append(_layer("prompt_section", OK if section_registered else BROKEN,
                         "system prompt section 'purge' registered" if section_registered else "not registered"))
    layers.append(_layer("commands", OK if commands_registered else PENDING,
                         ", ".join(commands_registered) or "no slash/CLI command registered"))

    # 2. state dir
    purge = store.purge_dir()
    ok, detail = _writable_dir(purge)
    layers.append(_layer("state_dir", OK if ok else BROKEN, detail))

    # 3. tuning
    try:
        tuning = store.load_tuning()
        layers.append(_layer("tuning", OK, "boost=%s auto_retry=%s retry_max=%s" % (
            tuning.get("boost"), tuning.get("auto_retry"), tuning.get("retry_max"))))
    except Exception as exc:  # pragma: no cover - defensive
        layers.append(_layer("tuning", BROKEN, str(exc)))

    # 4. prompt-inject file
    pfile = store.prompt_inject_path()
    if pfile.exists():
        layers.append(_layer("prompt_inject", OK, f"{pfile.stat().st_size} bytes"))
    else:
        layers.append(_layer("prompt_inject", PENDING, "missing (run `purge init` to create template)"))

    # 5. effective section size
    try:
        section = inject.build_section()
        state = OK if len(section) <= inject.MAX_SECTION_CHARS else BROKEN
        layers.append(_layer("section_render", state, f"{len(section)} chars (max {inject.MAX_SECTION_CHARS})"))
    except Exception as exc:
        layers.append(_layer("section_render", BROKEN, str(exc)))

    # 6. rules
    try:
        n_rules = len(rules.list_rules())
        layers.append(_layer("rules", OK, f"{n_rules} rule(s)"))
    except Exception as exc:
        layers.append(_layer("rules", BROKEN, str(exc)))

    # 7. probe
    try:
        layers.append(_layer("probe", INFO, probe.status_line()))
    except Exception as exc:
        layers.append(_layer("probe", BROKEN, str(exc)))

    # 8. audit writable
    try:
        store.audit("selfcheck")
        layers.append(_layer("audit", OK, str(store.audit_path())))
    except Exception as exc:
        layers.append(_layer("audit", BROKEN, str(exc)))

    # 9. skills dir writable
    try:
        skills = store.hermes_home() / "skills"
        ok, detail = _writable_dir(skills)
        layers.append(_layer("skills_dir", OK if ok else BROKEN, detail))
    except Exception as exc:
        layers.append(_layer("skills_dir", BROKEN, str(exc)))

    broken = [layer for layer in layers if layer["state"] == BROKEN]
    pending = [layer for layer in layers if layer["state"] == PENDING]
    return {
        "ok": not broken,
        "broken": len(broken),
        "pending": len(pending),
        "layers": layers,
        "hermes_home": str(store.hermes_home()),
    }


def format_report(report: dict[str, Any]) -> str:
    icons = {OK: "✅", PENDING: "⏳", BROKEN: "❌", INFO: "ℹ️"}
    lines = [f"purge-hermes selfcheck — {'OK' if report['ok'] else 'BROKEN'} "
             f"({report['broken']} broken, {report['pending']} pending)"]
    for layer in report["layers"]:
        lines.append(f"{icons.get(layer['state'], '?')} {layer['layer']:<16} {layer['state']:<7} {layer['detail']}")
    lines.append(f"home: {report['hermes_home']}")
    return "\n".join(lines)
