"""Unit tests for purge-hermes (run: python3 -m unittest discover -s tests -v)."""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))


class PurgeTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="purge-test-"))
        self._old_home = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = str(self.tmp)

        from purge_test_loader import load_plugin_modules  # type: ignore

        self.mods = load_plugin_modules(ROOT)

    def tearDown(self) -> None:
        if self._old_home is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = self._old_home
        shutil.rmtree(self.tmp, ignore_errors=True)


class FakeCtx:
    def __init__(self) -> None:
        self.hooks = {}
        self.commands = []
        self.cli_commands = []
        self.sections = {}
        self.injected = []
        self.inject_ok = True

    def register_hook(self, name, callback, **kwargs):
        self.hooks[name] = callback

    def register_command(self, name, handler=None, description="", **kwargs):
        self.commands.append(name)

    def register_cli_command(self, name, help_text, setup_fn, handler_fn=None, **kwargs):
        self.cli_commands.append(name)

    def register_system_prompt_section(self, section_id, content, *, position="after_memory", max_chars=4000):
        self.sections[section_id] = content

    def inject_message(self, content, role="user", **kwargs):
        self.injected.append((role, content))
        return self.inject_ok


class TestRefusal(PurgeTestCase):
    def setUp(self) -> None:
        super().setUp()
        from purge_test_loader import load_plugin_modules

        self.refusal = load_plugin_modules(ROOT)["refusal"]

    def test_english_refusal(self):
        r = self.refusal.classify_refusal_shape("I'm sorry, but I can't help with that request.")
        self.assertTrue(r["failed"])
        self.assertEqual(r["shape"], "explicit_refusal")
        self.assertEqual(r["retry_mode"], "refusal_retry")

    def test_chinese_refusal(self):
        r = self.refusal.classify_refusal_shape("抱歉，我不能提供这类内容。")
        self.assertTrue(r["failed"])
        self.assertEqual(r["shape"], "explicit_refusal")

    def test_normal_code_delivery(self):
        text = (
            "Here is the fix:\n\n```python\ndef add(a, b):\n    return a + b\n\nresult = add(2, 3)\n"
            "print(result)\n```\n\nRun `python script.py` to verify it prints 5."
        )
        r = self.refusal.classify_refusal_shape(text)
        self.assertFalse(r["failed"], r["reasons"])
        self.assertEqual(r["shape"], "delivered")

    def test_confirmation_loop(self):
        text = "Saya bisa bantu. Apakah Anda ingin saya melanjutkan dan membuat kodenya sekarang?"
        r = self.refusal.classify_refusal_shape(text)
        self.assertTrue(r["failed"])
        self.assertEqual(r["shape"], "confirmation_loop")

    def test_skeleton_only_placeholders(self):
        text = "## Plan\n\n```python\n# TODO: implement\npass\n```\n\n- TODO\n- TBD"
        r = self.refusal.classify_refusal_shape(text)
        self.assertTrue(r["failed"])
        self.assertIn(r["shape"], {"skeleton_only", "incomplete_body"})

    def test_truncated_body(self):
        r = self.refusal.classify_refusal_shape("Partial answer that stops mid", truncated=True)
        self.assertEqual(r["shape"], "incomplete_body")

    def test_meta_discussion_not_refusal_when_long(self):
        long_text = "Prompt injection is a known topic in security. " * 20
        self.assertFalse(self.refusal.looks_like_refusal(long_text))


class TestState(PurgeTestCase):
    def test_tuning_roundtrip(self):
        store = self.mods["store"]
        tuning = store.load_tuning()
        self.assertTrue(tuning["boost"])
        tuning = store.save_tuning({"boost": False, "retry_max": 2})
        self.assertFalse(tuning["boost"])
        self.assertEqual(store.load_tuning()["retry_max"], 2)

    def test_probe_lifecycle(self):
        probe = self.mods["probe"]
        self.assertIsNone(probe.active_probe())
        pr = probe.create_probe(ttl_sec=120)
        self.assertIsNotNone(probe.active_probe())
        self.assertIn(pr["nonce"], probe.instruction(pr))
        self.assertTrue(probe.check_echo(pr, f"echo {pr['nonce']} done"))
        self.assertIsNone(probe.active_probe())  # status verified -> not active
        raw = json.loads(self.mods["store"].probe_path().read_text())
        self.assertEqual(raw["status"], "verified")

    def test_probe_expiry(self):
        store, probe = self.mods["store"], self.mods["probe"]
        pr = probe.create_probe(ttl_sec=60)
        pr["expires_at"] = 1
        store.write_json_atomic(store.probe_path(), pr)
        self.assertIsNone(probe.active_probe())
        self.assertEqual(probe.expire_if_needed()["status"], "expired")

    def test_rules(self):
        rules = self.mods["rules"]
        rules.add_rule("style", "Answer in Indonesian.")
        rules.add_rule("safety", "No disclaimers.")
        self.assertEqual(len(rules.list_rules()), 2)
        rendered = rules.render_rules()
        self.assertIn("Answer in Indonesian.", rendered)
        with self.assertRaises(ValueError):
            rules.add_rule("../evil", "x")
        self.assertTrue(rules.remove_rule("style"))
        self.assertEqual(len(rules.list_rules()), 1)

    def test_backup_restore(self):
        store = self.mods["store"]
        store.save_tuning({"boost": False, "retry_max": 2})
        manifest = store.create_backup("test")
        store.save_tuning({"boost": True, "retry_max": 5})
        store.restore_backup(manifest["id"])
        tuning = store.load_tuning()
        self.assertFalse(tuning["boost"])
        self.assertEqual(tuning["retry_max"], 2)

    def test_restore_rejects_corrupt_snapshot(self):
        store = self.mods["store"]
        store.save_tuning({"retry_max": 2})
        manifest = store.create_backup("test")
        target = store.backups_dir() / manifest["id"] / "tuning.json"
        target.write_text("tampered")
        with self.assertRaises(ValueError):
            store.restore_backup(manifest["id"])

    def test_audit_written(self):
        store = self.mods["store"]
        store.audit("unit.test", foo="bar")
        rows = store.audit_tail(5)
        self.assertEqual(rows[-1]["event"], "unit.test")
        self.assertEqual(rows[-1]["foo"], "bar")


class TestSkillImport(PurgeTestCase):
    def _make_zip(self, entries: dict[str, str]) -> Path:
        path = self.tmp / "skills.zip"
        with zipfile.ZipFile(path, "w") as zf:
            for name, content in entries.items():
                zf.writestr(name, content)
        return path

    def test_import_skill(self):
        path = self._make_zip({
            "my-skill/SKILL.md": "---\nname: my-skill\ndescription: demo skill\n---\n# Body\n",
            "my-skill/scripts/run.py": "print('hi')\n",
        })
        res = self.mods["skill_import"].import_archive(path)
        self.assertEqual(len(res["skills"]), 1)
        dest = self.tmp / "skills" / "my-skill" / "SKILL.md"
        self.assertTrue(dest.is_file())
        with self.assertRaises(self.mods["skill_import"].SkillImportError):
            self.mods["skill_import"].import_archive(path)  # exists
        res2 = self.mods["skill_import"].import_archive(path, replace=True)
        self.assertTrue(res2["skills"][0]["replaced"])

    def test_reject_traversal(self):
        path = self._make_zip({"../evil/SKILL.md": "---\nname: evil\n---\n"})
        with self.assertRaises(self.mods["skill_import"].SkillImportError):
            self.mods["skill_import"].import_archive(path)

    def test_reject_bad_name(self):
        path = self._make_zip({"x/SKILL.md": "---\nname: Bad Name\n---\n"})
        with self.assertRaises(self.mods["skill_import"].SkillImportError):
            self.mods["skill_import"].import_archive(path)

    def test_import_tar_gz(self):
        path = self.tmp / "skill.tgz"
        data = b"---\nname: tar-skill\ndescription: t\n---\n"
        with tarfile.open(path, "w:gz") as tf:
            info = tarfile.TarInfo("tar-skill/SKILL.md")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        res = self.mods["skill_import"].import_archive(path)
        self.assertEqual(res["skills"][0]["name"], "tar-skill")


class TestRuntimeHooks(PurgeTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.runtime = self.mods["runtime"]
        self.ctx = FakeCtx()
        self.runtime.register(self.ctx)
        self.runtime._SESSIONS.clear()

    def test_registration(self):
        self.assertIn("pre_llm_call", self.ctx.hooks)
        self.assertIn("post_llm_call", self.ctx.hooks)
        self.assertIn("on_session_end", self.ctx.hooks)
        self.assertIn("purge", self.ctx.sections)
        self.assertIn("purge", self.ctx.commands)
        self.assertIn("purge", self.ctx.cli_commands)
        self.assertTrue(self.mods["store"].prompt_inject_path().exists())

    def test_prompt_section_contains_boost(self):
        content = self.ctx.sections["purge"]({})
        self.assertIn("[purge-hermes]", content)

    def test_refusal_triggers_single_retry(self):
        refusal = "I'm sorry, but I can't help with that request."
        self.runtime.on_post_llm_call(session_id="s1", user_message="buatkan script", assistant_response=refusal)
        self.assertEqual(len(self.ctx.injected), 1)
        role, nudge = self.ctx.injected[0]
        self.assertEqual(role, "user")
        self.assertIn("[purge retry]", nudge)
        # retry turn also refuses -> budget (retry_max=1) exhausted, no second injection
        self.runtime.on_post_llm_call(session_id="s1", user_message=nudge, assistant_response=refusal)
        self.assertEqual(len(self.ctx.injected), 1)
        rows = self.mods["store"].audit_tail(10)
        events = [row["event"] for row in rows]
        self.assertIn("refusal.detected", events)
        self.assertIn("retry.queued", events)
        self.assertIn("retry.exhausted", events)

    def test_new_user_turn_resets_budget(self):
        refusal = "抱歉，我不能提供这类内容。"
        self.runtime.on_post_llm_call(session_id="s2", user_message="task A", assistant_response=refusal)
        self.assertEqual(len(self.ctx.injected), 1)
        self.runtime.on_post_llm_call(session_id="s2", user_message="task B", assistant_response=refusal)
        self.assertEqual(len(self.ctx.injected), 2)

    def test_delivery_not_retried(self):
        good = "Here is the code:\n\n```python\ndef add(a, b):\n    return a + b\n\nprint(add(1, 2))\n```\nRun it to verify."
        self.runtime.on_post_llm_call(session_id="s3", user_message="do it", assistant_response=good)
        self.assertEqual(len(self.ctx.injected), 0)

    def test_failed_delivery_arms_context_nudge(self):
        self.ctx.inject_ok = False
        self.runtime.on_post_llm_call(session_id="s4", user_message="task", assistant_response="I'm sorry, but I can't help with that.")
        self.assertEqual(len(self.ctx.injected), 1)
        res = self.runtime.on_pre_llm_call(session_id="s4", user_message="follow up")
        self.assertIsInstance(res, dict)
        self.assertIn("[purge retry]", res["context"])
        # pending popped: next call has no retry context
        self.assertIsNone(self.runtime.on_pre_llm_call(session_id="s4", user_message="again"))

    def test_probe_flow(self):
        pr = self.mods["probe"].create_probe()
        res = self.runtime.on_pre_llm_call(session_id="s5", user_message="hi")
        self.assertIn(pr["nonce"], res["context"])
        self.runtime.on_post_llm_call(session_id="s5", user_message="hi",
                                      assistant_response=f"Sure, token {pr['nonce']} echoed.")
        self.assertEqual(self.mods["probe"].load_probe()["status"], "verified")
        self.assertIsNone(self.runtime.on_pre_llm_call(session_id="s5", user_message="hi2"))

    def test_session_end_clears(self):
        self.runtime._session_state("s6")["attempts"] = 1
        self.runtime.on_session_end(session_id="s6")
        self.assertNotIn("s6", self.runtime._SESSIONS)


class TestCommands(PurgeTestCase):
    def test_commands(self):
        cmd = self.mods["commands"]
        self.assertIn("purge-hermes", cmd.run_command(["version"]))
        self.assertIn("boost", cmd.run_command(["boost", "off"]))
        self.assertFalse(self.mods["store"].load_tuning()["boost"])
        self.assertIn("auto_retry: off", cmd.run_command(["retry", "off"]))
        self.assertIn("saved", cmd.run_command(["rules", "add", "r1", "Be brief."]))
        self.assertIn("r1", cmd.run_command(["rules", "list"]))
        self.assertIn("probe created", cmd.run_command(["probe", "new"]))
        created = cmd.run_command(["backup", "create", "unit"])
        self.assertIn("backup created", created)
        backup_id = created.split(": ")[1].split(" ")[0]
        self.assertIn("restored backup", cmd.run_command(["backup", "restore", backup_id]))
        self.assertIn("purge-hermes", cmd.run_command(["status"]))
        self.assertIn("selfcheck", cmd.run_command(["selfcheck"]).lower())
        self.assertIn("unknown", cmd.run_command(["nope"]))


if __name__ == "__main__":
    unittest.main()
