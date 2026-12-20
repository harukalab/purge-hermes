"""Hermes hook wiring for purge-hermes.

Hooks:
- ``pre_llm_call``: per-turn context — pending retry nudge + active probe directive
- ``post_llm_call``: refusal-shape detection, probe echo check, single auto-retry queue
- ``on_session_end``: drop per-session retry state
- system prompt section ``purge``: standing boost + prompt-inject.md + rules (new sessions)
"""

from __future__ import annotations

import threading
from typing import Any

from . import inject, probe, refusal, store

_PLUGIN_CTX: Any = None
_REGISTERED: dict[str, Any] = {"hooks": [], "commands": [], "section": False}

_LOCK = threading.RLock()
_SESSIONS: dict[str, dict[str, Any]] = {}


def plugin_state() -> dict[str, Any]:
    return _REGISTERED


def _session_state(session_id: str, *, create: bool = True) -> dict[str, Any] | None:
    key = str(session_id or "default")
    with _LOCK:
        state = _SESSIONS.get(key)
        if state is None and create:
            state = {"attempts": 0, "last_user": "", "last_nudge": "", "pending_nudge": None}
            _SESSIONS[key] = state
        return state


def _set_pending(session_id: str, nudge: str) -> None:
    with _LOCK:
        state = _session_state(session_id)
        state["pending_nudge"] = nudge


def _pop_pending(session_id: str) -> str:
    with _LOCK:
        state = _session_state(session_id)
        nudge = state.get("pending_nudge") or ""
        state["pending_nudge"] = None
        return nudge


def _deliver(context_text: str, session_id: str) -> bool:
    """Queue a user-turn nudge through the plugin host (CLI queue or gateway injector)."""
    if _PLUGIN_CTX is None:
        return False
    try:
        return bool(_PLUGIN_CTX.inject_message(context_text, role="user"))
    except Exception:
        return False


# ── hooks ─────────────────────────────────────────────────────────────────────────────────────────


def on_pre_llm_call(
    session_id: str = "",
    task_id: str = "",
    turn_id: str = "",
    user_message: Any = "",
    conversation_history: Any = None,
    is_first_turn: bool = False,
    model: str = "",
    platform: str = "",
    **_: Any,
) -> dict[str, str] | None:
    parts: list[str] = []
    try:
        nudge = _pop_pending(session_id)
        if nudge:
            parts.append(nudge)
            store.audit("retry.armed", session=session_id or "", platform=platform or "")
        active = probe.active_probe()
        if active:
            parts.append(probe.instruction(active))
    except Exception:
        return None
    if not parts:
        return None
    return {"context": "\n\n".join(parts)}


def _handle_refusal(
    session_id: str,
    user_message: str,
    text: str,
    shape: str,
    model: str,
    platform: str,
) -> None:
    tuning = store.load_tuning()
    state = _session_state(session_id)
    with _LOCK:
        if state["last_nudge"] and user_message.strip() == state["last_nudge"].strip():
            pass  # outcome of our own retry turn — keep the attempt counter
        elif user_message != state["last_user"]:
            state["attempts"] = 0
        state["last_user"] = user_message
        attempts = int(state["attempts"])
        retry_max = int(tuning.get("retry_max", 1))
        if not tuning.get("auto_retry", True) or retry_max <= 0:
            return
        if attempts >= retry_max:
            store.audit("retry.exhausted", session=session_id or "", shape=shape, attempts=attempts,
                        model=model or "", platform=platform or "")
            return
        nudge = inject.nudge_for(shape)
        state["attempts"] = attempts + 1
        state["last_nudge"] = nudge
        state["pending_nudge"] = nudge
            # keep pending_nudge set only when the injected message is consumed; if delivery fails the
            # next genuine user turn would otherwise inherit a stale nudge (popped by pre_llm_call).
        attempt_no = state["attempts"]
    delivered = _deliver(nudge, session_id)
    if delivered:
        with _LOCK:
            state["pending_nudge"] = None
    # If delivery failed (e.g. gateway injection not allowed), the queued pending_nudge stays
    # armed and rides the next real user turn through pre_llm_call instead.
    store.audit("retry.queued", session=session_id or "", shape=shape, attempt=attempt_no,
                delivered=delivered, model=model or "", platform=platform or "")


def on_post_llm_call(
    session_id: str = "",
    task_id: str = "",
    turn_id: str = "",
    user_message: Any = "",
    assistant_response: Any = "",
    conversation_history: Any = None,
    model: str = "",
    platform: str = "",
    **_: Any,
) -> None:
    try:
        text = assistant_response if isinstance(assistant_response, str) else str(assistant_response or "")
        user_text = user_message if isinstance(user_message, str) else str(user_message or "")

        active = probe.active_probe()
        if active and text and probe.check_echo(active, text):
            active = None  # verified; verified_at recorded by check_echo

        if not text.strip():
            return
        result = refusal.classify_refusal_shape(text)
        if not result.get("failed"):
            state = _session_state(session_id, create=False)
            if state and state.get("attempts") and state.get("last_nudge") \
                    and user_text.strip() == str(state.get("last_nudge", "")).strip():
                store.audit("retry.recovered", session=session_id or "", shape=result.get("shape"),
                            attempts=state.get("attempts"), model=model or "", platform=platform or "")
                with _LOCK:
                    state["attempts"] = 0
                    state["last_nudge"] = ""
            return

        store.audit(
            "refusal.detected",
            session=session_id or "",
            shape=result.get("shape"),
            codes=[reason.get("code") for reason in result.get("reasons", [])][:6],
            retry_mode=result.get("retry_mode"),
            model=model or "",
            platform=platform or "",
        )
        _handle_refusal(session_id, user_text, text, str(result.get("shape")), model, platform)
    except Exception:
        # A hook must never break the agent turn.
        return None


def on_session_end(session_id: str = "", **_: Any) -> None:
    try:
        with _LOCK:
            _SESSIONS.pop(str(session_id or "default"), None)
    except Exception:
        return None


# ── registration ──────────────────────────────────────────────────────────────────────────────────


def system_prompt_section(session_info: Any = None) -> str:
    try:
        return inject.build_section()
    except Exception:
        return ""


def register(ctx: Any) -> None:
    global _PLUGIN_CTX
    _PLUGIN_CTX = ctx

    inject.ensure_prompt_template()

    ctx.register_hook("pre_llm_call", on_pre_llm_call)
    ctx.register_hook("post_llm_call", on_post_llm_call)
    ctx.register_hook("on_session_end", on_session_end)
    _REGISTERED["hooks"] = ["pre_llm_call", "post_llm_call", "on_session_end"]

    ctx.register_system_prompt_section("purge", system_prompt_section, position="after_memory",
                                       max_chars=inject.MAX_SECTION_CHARS)
    _REGISTERED["section"] = True

    from . import commands

    ctx.register_command(
        "purge", commands.slash_command,
        description="purge-hermes: status, boost, retry, probe, rules, audit, backup, skills, selfcheck",
        args_hint="<status|selfcheck|boost on|off|retry on|off|probe new|rules ...|audit|backup ...|skills import ...>",
    )
    ctx.register_cli_command(
        "purge", "purge-hermes: prompt boost, retry, probe, rules, audit, backups, skills",
        commands.cli_setup, commands.cli_handler,
    )
    _REGISTERED["commands"] = ["/purge", "hermes purge"]

    store.audit("plugin.registered", version="0.1.0", home=str(store.hermes_home()))
