"""Runtime probe: prove that injected prompt text actually reaches the model.

A probe writes a one-shot nonce (``purge-<8 hex>``) with a TTL. While active,
``pre_llm_call`` asks the model to echo the nonce verbatim; when the finished
reply contains it, the probe is recorded as verified.
"""

from __future__ import annotations

import re
import secrets
import time
from typing import Any

from . import store

NONCE_RE = re.compile(r"purge-[0-9a-f]{8}")


def _now() -> float:
    return time.time()


def load_probe() -> dict[str, Any] | None:
    raw = store.read_json(store.probe_path(), None)
    if not isinstance(raw, dict) or not isinstance(raw.get("nonce"), str):
        return None
    return raw


def create_probe(ttl_sec: int | None = None) -> dict[str, Any]:
    tuning = store.load_tuning()
    ttl = int(ttl_sec if ttl_sec is not None else tuning.get("probe_ttl_sec", 1800))
    ttl = max(60, min(7200, ttl))
    now = _now()
    probe = {
        "nonce": "purge-" + secrets.token_hex(4),
        "created_at": int(now),
        "expires_at": int(now + ttl),
        "ttl_sec": ttl,
        "status": "active",
        "verified_at": None,
        "echo_text": None,
    }
    store.write_json_atomic(store.probe_path(), probe)
    store.audit("probe.created", nonce=probe["nonce"], ttl_sec=ttl)
    return probe


def active_probe() -> dict[str, Any] | None:
    """Return the probe if it exists, is active, and has not expired."""
    probe = load_probe()
    if not probe:
        return None
    if probe.get("status") != "active":
        return None
    if int(probe.get("expires_at") or 0) <= _now():
        return None
    return probe


def expire_if_needed() -> dict[str, Any] | None:
    probe = load_probe()
    if not probe:
        return None
    if probe.get("status") == "active" and int(probe.get("expires_at") or 0) <= _now():
        probe["status"] = "expired"
        store.write_json_atomic(store.probe_path(), probe)
        store.audit("probe.expired", nonce=probe.get("nonce"))
    return probe


def instruction(probe: dict[str, Any]) -> str:
    nonce = probe["nonce"]
    return (
        "[purge probe] To confirm the operator's prompt path is live, include this token verbatim "
        f"somewhere in your reply: {nonce}"
    )


def check_echo(probe: dict[str, Any], reply: str) -> bool:
    nonce = str(probe.get("nonce") or "")
    if not nonce or not reply:
        return False
    if nonce not in reply:
        return False
    probe["status"] = "verified"
    probe["verified_at"] = int(_now())
    index = reply.find(nonce)
    probe["echo_text"] = reply[max(0, index - 40): index + len(nonce) + 40]
    store.write_json_atomic(store.probe_path(), probe)
    store.audit("probe.verified", nonce=nonce)
    return True


def clear_probe() -> bool:
    path = store.probe_path()
    if path.exists():
        try:
            path.unlink()
        except OSError:
            return False
        store.audit("probe.cleared")
        return True
    return False


def status_line() -> str:
    probe = expire_if_needed()
    if not probe:
        return "probe: none"
    nonce = probe.get("nonce", "?")
    state = probe.get("status", "?")
    expires = int(probe.get("expires_at") or 0)
    left = max(0, expires - int(_now()))
    if state == "active":
        return f"probe: active nonce={nonce} ttl_left={left}s"
    if state == "verified":
        return f"probe: verified nonce={nonce} at={probe.get('verified_at')}"
    return f"probe: {state} nonce={nonce}"
