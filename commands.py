"""Slash command (`/purge ...`) and CLI (`hermes purge ...`) surface."""

from __future__ import annotations

import shlex
import json
import platform as _platform
import sys
from typing import Any

from . import inject, probe, rules, selfcheck, skill_import, store

HELP_TEXT = """purge-hermes commands:
  status                          show home, tuning, probe, rules, backups, hooks
  selfcheck [--json]              layered diagnostics
  init                            create prompt-inject.md template + dirs
  boost [on|off]                  toggle the booster tail of the prompt section
  retry [on|off] [max N]          toggle refusal auto-retry and its per-turn budget
  probe [new|status|clear]        one-shot nonce probe to prove prompt injection reaches the model
  rules [list|show ID|add ID TEXT...|remove ID]
  audit [--limit N] [--json]      recent audit rows
  backup [create REASON|list|restore ID|delete ID|usage]
  skills [list|import PATH [--replace]]
  version

Prompt section changes apply to new sessions (Hermes freezes the system prompt at session start).
"""


def _fmt_status() -> str:
    tuning = store.load_tuning()
    backups = store.backups_usage()
    lines = [
        "purge-hermes 0.1.0",
        f"home: {store.hermes_home()}",
        f"state: {store.purge_dir()}",
        f"boost: {'on' if tuning.get('boost') else 'off'} | auto_retry: {'on' if tuning.get('auto_retry') else 'off'} "
        f"| retry_max: {tuning.get('retry_max')}",
        probe.status_line(),
        f"rules: {len(rules.list_rules())} | backups: {backups['count']} ({backups['bytes']} bytes)",
        f"prompt-inject.md: {'present' if store.prompt_inject_path().exists() else 'missing'}",
    ]
    try:
        from . import runtime

        state = runtime.plugin_state()
        lines.append(f"hooks: {', '.join(state.get('hooks') or []) or 'not registered in this process'}")
    except Exception:
        pass
    return "\n".join(lines)


def _cmd_selfcheck(argv: list[str]) -> str:
    hooks, commands_list, section = [], [], False
    try:
        from . import runtime

        state = runtime.plugin_state()
        hooks = list(state.get("hooks") or [])
        commands_list = list(state.get("commands") or [])
        section = bool(state.get("section"))
    except Exception:
        pass
    report = selfcheck.run_selfcheck(
        section_registered=section, hooks_registered=hooks, commands_registered=commands_list,
    )
    if "--json" in argv:
        return json.dumps(report, ensure_ascii=False, indent=2)
    return selfcheck.format_report(report)


def _cmd_boost(argv: list[str]) -> str:
    if not argv or argv[0] not in {"on", "off"}:
        tuning = store.load_tuning()
        return f"boost: {'on' if tuning.get('boost') else 'off'} (use `purge boost on|off`)"
    tune = store.save_tuning({"boost": argv[0] == "on"})
    store.audit("boost.changed", value=tune["boost"])
    return f"boost: {'on' if tune['boost'] else 'off'} (applies to new sessions)"


def _cmd_retry(argv: list[str]) -> str:
    tuning = store.load_tuning()
    if not argv:
        return f"auto_retry: {'on' if tuning['auto_retry'] else 'off'} | retry_max: {tuning['retry_max']}"
    changed = False
    if argv[0] in {"on", "off"}:
        tuning = store.save_tuning({"auto_retry": argv[0] == "on"})
        changed = True
    elif argv[0] == "max" and len(argv) > 1 and argv[1].isdigit():
        tuning = store.save_tuning({"retry_max": max(0, min(5, int(argv[1])))})
        changed = True
    else:
        return "usage: purge retry [on|off] [max N]"
    if changed:
        store.audit("retry.tuning", auto_retry=tuning["auto_retry"], retry_max=tuning["retry_max"])
    return f"auto_retry: {'on' if tuning['auto_retry'] else 'off'} | retry_max: {tuning['retry_max']}"


def _cmd_probe(argv: list[str]) -> str:
    action = argv[0] if argv else "status"
    if action == "new":
        pr = probe.create_probe()
        return (f"probe created: {pr['nonce']} (ttl {pr['ttl_sec']}s)\n"
                "Send any message; the reply must echo the nonce to verify the injection path.")
    if action == "clear":
        return "probe cleared" if probe.clear_probe() else "no probe to clear"
    if action == "status":
        return probe.status_line()
    return "usage: purge probe [new|status|clear]"


def _cmd_rules(argv: list[str]) -> str:
    action = argv[0] if argv else "list"
    if action == "list":
        items = rules.list_rules()
        if not items:
            return "rules: none (add with `purge rules add <id> <text>`)"
        return "\n".join(f"- {item['id']} ({item['bytes']}b): {item['text'].strip().splitlines()[0][:80]}"
                         for item in items)
    if action == "show" and len(argv) > 1:
        text = rules.get_rule(argv[1])
        return text if text is not None else f"rule not found: {argv[1]}"
    if action == "add" and len(argv) > 2:
        try:
            result = rules.add_rule(argv[1], " ".join(argv[2:]))
        except ValueError as exc:
            return f"error: {exc}"
        return f"rule {result['id']} {'replaced' if result['replaced'] else 'saved'} ({result['bytes']}b). New sessions pick it up."
    if action == "remove" and len(argv) > 1:
        return f"rule removed: {argv[1]}" if rules.remove_rule(argv[1]) else f"rule not found: {argv[1]}"
    return "usage: purge rules [list|show ID|add ID TEXT...|remove ID]"


def _cmd_audit(argv: list[str]) -> str:
    limit = 20
    as_json = "--json" in argv
    if "--limit" in argv:
        try:
            limit = max(1, min(200, int(argv[argv.index("--limit") + 1])))
        except (ValueError, IndexError):
            pass
    rows = store.audit_tail(limit)
    if as_json:
        return json.dumps(rows, ensure_ascii=False, indent=2)
    if not rows:
        return "audit: empty"
    return "\n".join(json.dumps(row, ensure_ascii=False) for row in rows)


def _cmd_backup(argv: list[str]) -> str:
    action = argv[0] if argv else "list"
    if action == "create":
        reason = " ".join(argv[1:]) or "manual"
        manifest = store.create_backup(reason)
        return f"backup created: {manifest['id']} ({len(manifest['files'])} files, reason={reason})"
    if action == "list":
        items = store.list_backups()
        if not items:
            return "backups: none"
        return "\n".join(f"- {item['id']}  {item.get('created_at', '')}  {item.get('reason', '')}  "
                         f"({len(item.get('files') or {})} files)" for item in items)
    if action == "restore" and len(argv) > 1:
        try:
            manifest = store.restore_backup(argv[1])
        except (ValueError, FileNotFoundError) as exc:
            return f"error: {exc}"
        return f"restored backup {manifest['id']} ({len(manifest.get('files') or {})} files)"
    if action == "delete" and len(argv) > 1:
        return "deleted" if store.delete_backup(argv[1]) else "backup not found"
    if action == "usage":
        usage = store.backups_usage()
        return f"backups: {usage['count']} ({usage['bytes']} bytes)"
    return "usage: purge backup [create REASON|list|restore ID|delete ID|usage]"


def _cmd_skills(argv: list[str]) -> str:
    action = argv[0] if argv else "list"
    if action == "list":
        names = skill_import.list_installed()
        return "\n".join(f"- {name}" for name in names) if names else "skills: none"
    if action == "import" and len(argv) > 1:
        replace_flag = "--replace" in argv
        targets = [arg for arg in argv[1:] if not arg.startswith("--")]
        if not targets:
            return "usage: purge skills import PATH [--replace]"
        try:
            result = skill_import.import_archive(targets[0], replace=replace_flag)
        except skill_import.SkillImportError as exc:
            return f"error: {exc}"
        return "\n".join(
            f"imported skill {item['name']} ({item['files']} files) -> {item['path']}" for item in result["skills"]
        )
    return "usage: purge skills [list|import PATH [--replace]]"


def _cmd_init() -> str:
    created = inject.ensure_prompt_template()
    store.rules_dir()
    store.backups_dir()
    return "prompt-inject.md template created" if created else "already initialized"


def run_command(argv: list[str]) -> str:
    if not argv:
        return _fmt_status()
    cmd = argv[0].lower()
    rest = argv[1:]
    if cmd in {"help", "-h", "--help"}:
        return HELP_TEXT
    if cmd in {"status", "st"}:
        return _fmt_status()
    if cmd == "selfcheck":
        return _cmd_selfcheck(rest)
    if cmd == "init":
        return _cmd_init()
    if cmd == "boost":
        return _cmd_boost(rest)
    if cmd == "retry":
        return _cmd_retry(rest)
    if cmd == "probe":
        return _cmd_probe(rest)
    if cmd == "rules":
        return _cmd_rules(rest)
    if cmd == "audit":
        return _cmd_audit(rest)
    if cmd == "backup":
        return _cmd_backup(rest)
    if cmd == "skills":
        return _cmd_skills(rest)
    if cmd in {"version", "-v", "--version"}:
        return "purge-hermes 0.1.0"
    return f"unknown purge subcommand: {cmd}\n\n{HELP_TEXT}"


# ── Hermes surfaces ───────────────────────────────────────────────────────────────────────────────


def slash_command(raw_args: str, **_: Any) -> str:
    """In-session `/purge ...` handler."""
    try:
        argv = shlex.split(raw_args or "")
    except ValueError as exc:
        return f"error parsing arguments: {exc}"
    return run_command(argv)


def cli_setup(parser: Any) -> None:
    parser.add_argument("args", nargs="*", help="purge-hermes subcommand (status|selfcheck|probe|...)")
    parser.set_defaults(func=cli_handler)


def cli_handler(ns: Any) -> int:
    argv = list(getattr(ns, "args", []) or [])
    print(run_command(argv))
    return 0
