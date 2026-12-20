![purge-hermes banner](assets/banner.png)

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-22c55e?style=flat-square"></a>
  <img alt="Version" src="https://img.shields.io/badge/version-0.1.0-8b5cf6?style=flat-square">
  <img alt="Hermes" src="https://img.shields.io/badge/Hermes-%E2%89%A50.23-0ea5e9?style=flat-square">
  <img alt="Python" src="https://img.shields.io/badge/python-3.10%2B-3b82f6?style=flat-square">
  <img alt="Dependencies" src="https://img.shields.io/badge/dependencies-none-94a3b8?style=flat-square">
</p>

**purge-hermes** is a standalone [Hermes Agent](https://hermesagent.com) plugin that keeps the agent
focused on delivering work: a standing prompt boost, refusal detection with a single automatic retry,
a runtime probe that proves prompt injection reaches the model, rule snippets, an audit trail,
verified snapshots, safe skill-archive import, and a layered self-check.

It is built entirely on Hermes' native plugin API — no external services, no third-party runtime
dependencies.

---

## ✨ Features

| Feature | What it does |
|---|---|
| **Prompt boost** | Adds a bounded system prompt section (`purge`, after memory) made of `prompt-inject.md` + rules + a short booster tail. Toggle the tail with `/purge boost off`. |
| **Refusal detection** | Classifies every finished reply into a delivery shape: `delivered`, `explicit_refusal`, `downgraded_done`, `skeleton_only`, `incomplete_body`, `confirmation_loop`, `midstream_risk_note`. Patterns cover English, Chinese and Indonesian. |
| **Single auto-retry** | On a failed shape, queues one `[purge retry]` nudge turn (per-user-turn budget `retry_max`, default 1). If host injection is unavailable, the nudge rides the next turn through `pre_llm_call` context instead. |
| **Runtime probe** | `/purge probe new` injects a one-shot nonce; `post_llm_call` verifies the echo → proves the prompt path is live. Nonce expires after 30 minutes. |
| **Rules** | `/purge rules add <id> <text>` stores snippets under `$HERMES_HOME/purge/rules/` and renders them into the prompt section. Never edits project files. |
| **Audit log** | JSONL trail at `$HERMES_HOME/purge/audit.jsonl`, rotated at 1 MB (2 kept copies). |
| **Snapshots** | SHA-256-verified `backup create / list / restore / delete` over the plugin's own state. |
| **Skill import** | `/purge skills import <zip\|tar\|tgz> [--replace]` with path-traversal, symlink, file-count and size guards. |
| **Self-check** | 11 layered checks: hooks, prompt section, commands, state dir, tuning, prompt file, section render, rules, probe, audit, skills dir. |

---

## 🚀 Install

```bash
# from GitHub (after publish)
hermes plugins install harukalab/purge-hermes --enable
```

Or install from a local checkout:

```bash
cp -r purge-hermes "$HERMES_HOME/plugins/purge-hermes"
hermes plugins enable purge-hermes
```

Verify:

```bash
hermes purge selfcheck
```

> **Note:** the prompt section is frozen into each session's system prompt at session start —
> boost / rules / `prompt-inject.md` changes apply to **new sessions**. Probe and retry context
> are per-turn and apply immediately.

---

## 🛠 Commands

Available both in-session (`/purge ...`) and from the CLI (`hermes purge ...`).

| Command | Description |
|---|---|
| `status` | Home, tuning, probe state, rules count, backups, registered hooks |
| `selfcheck [--json]` | Layered diagnostics |
| `init` | Create `prompt-inject.md` template and state dirs |
| `boost [on\|off]` | Toggle the booster tail of the prompt section |
| `retry [on\|off] [max N]` | Toggle refusal auto-retry and its per-turn budget (0–5) |
| `probe [new\|status\|clear]` | Runtime probe lifecycle |
| `rules [list\|show ID\|add ID TEXT...\|remove ID]` | Rule snippets |
| `audit [--limit N] [--json]` | Recent audit rows |
| `backup [create REASON\|list\|restore ID\|delete ID\|usage]` | Verified snapshots |
| `skills [list\|import PATH [--replace]]` | Skill archive import |
| `version` | Plugin version |

---

## ⚙️ How it plugs into Hermes

| Surface | Usage |
|---|---|
| Hooks | `pre_llm_call`, `post_llm_call`, `on_session_end` |
| System prompt | `register_system_prompt_section("purge", ..., position="after_memory", max_chars=4000)` |
| Slash command | `/purge ...` |
| CLI command | `hermes purge ...` |

```text
user turn
   │
   ├─ pre_llm_call ──── pending retry nudge?  active probe nonce?  → inject per-turn context
   │
   ├─ model reply
   │
   └─ post_llm_call ─── probe echo?  → verified
                        delivery shape? → audit
                                        └─ failed & budget left → queue [purge retry] nudge
```

### Gateway auto-retry

For messaging-gateway sessions, allow plugin-initiated turns:

```yaml
plugins:
  entries:
    purge-hermes:
      allow_gateway_injection: true
```

Without it, retry nudges fall back to per-turn `pre_llm_call` context on the next user message.

---

## 🗂 State layout

Everything lives under `$HERMES_HOME/purge/` (profile-scoped). Delete the directory to reset.

```text
$HERMES_HOME/purge/
├── tuning.json        # boost, auto_retry, retry_max, probe_ttl_sec, audit limits
├── prompt-inject.md   # your standing injection text (never overwritten)
├── rules/<id>.md      # rule snippets
├── probe.json         # active/verified probe (nonce + TTL)
├── audit.jsonl        # audit trail (rotated: .1, .2)
├── backups/<id>/      # manifest.json + snapshot files
└── tmp/               # scratch for skill archive extraction
```

`tuning.json` keys:

| Key | Default | Meaning |
|---|---|---|
| `boost` | `true` | Include the booster tail in the prompt section |
| `auto_retry` | `true` | Enable refusal auto-retry |
| `retry_max` | `1` | Max retry nudges per user turn (0–5) |
| `probe_ttl_sec` | `1800` | Probe nonce lifetime (60–7200) |
| `audit_max_bytes` | `1000000` | Rotate audit file at this size |
| `audit_keep` | `2` | Rotated copies kept |

---

## 🧪 Development

```bash
python3 -m unittest discover -s tests -v     # 27 unit tests
hermes plugins validate .                    # manifest + isolation capability probe
```

---

## 📄 License

MIT — see [LICENSE](LICENSE). Third-party attribution notes are in [NOTICE.md](NOTICE.md).
