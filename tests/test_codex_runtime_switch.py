"""Version handshakes and interrupted deployment, with no live host or user data."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import switch_codex_runtime as switch  # noqa: E402


@unittest.skipUnless(sys.version_info >= (3, 11), "administration script uses tomllib")
class RuntimeSwitchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name).resolve()
        self.launcher = root / "fixed"
        self.launcher.write_bytes(b"stable")
        self.cfg = root / "config.toml"
        self.template = root / "sample.toml"
        self.skills = [root / "primary", root / "shared"]
        for skill in self.skills:
            skill.mkdir()
            (skill / "SKILL.md").write_bytes(b"example\n")
            (skill / "VERSION").write_bytes(b"1.0.0a1\n")
        self.entries = {}
        releases = {}
        for label, version in (("old", "1.0.0a1"), ("new", "1.0.0a2")):
            directory = root / "runtimes" / version / "venv" / ("Scripts" if os.name == "nt" else "bin")
            directory.mkdir(parents=True)
            entry = directory / "launcher"
            entry.write_bytes(version.encode())
            self.entries[label] = entry
            releases[label] = dict(version=version, entry=entry.name, entry_sha256=switch.sha(entry.read_bytes()),
                                   skill_sha256=switch.skill_digest(self.skills[0]))
        self.old, self.new = (releases[k]["version"] for k in ("old", "new"))
        self.state = root / "current.json"
        self.state.write_bytes((json.dumps(dict(version=self.old, command=str(self.launcher),
                                                runtime=str(root / "runtimes" / self.old)), indent=2) + "\n").encode())
        self.cfg.write_bytes(self.config())
        self.template.write_bytes(self.config())
        self.options = dict(runtime_root=str(root), launcher=str(self.launcher),
                            launcher_sha256=switch.sha(self.launcher.read_bytes()), codex_config=str(self.cfg), template=str(self.template),
                            skills=list(map(str, self.skills)), releases=releases)
        self.manager = switch.Manager(self.options)
        self.probe_error = False
        self.stub = patch.object(switch, "execute", side_effect=self.execute)
        self.stub.start()
        self.addCleanup(self.stub.stop)
        cli = patch.object(switch.shutil, "which", return_value="codex")
        cli.start()
        self.addCleanup(cli.stop)

    def config(self):
        return ('other = "unrelated data"\n[mcp_servers.intent-translator]\n'
                f'command = {json.dumps(str(self.launcher), ensure_ascii=False)}\nargs = []\n'
                '[mcp_servers.intent-translator.env]\nINTENT_TRANSLATOR_HOST = "codex"\nPYTHONUTF8 = "1"\nPYTHONIOENCODING = "utf-8"\n'
                f'INTENT_TRANSLATOR_SKILL_DIR = {json.dumps(str(self.skills[0]), ensure_ascii=False)}\n').encode()

    def execute(self, argv, env, payload=None):
        if argv[0] == "codex":
            return {"transport": dict(switch.tomllib.loads(self.cfg.read_text("utf8"))["mcp_servers"][switch.SERVER], type="stdio")}
        version = Path(argv[0]).parents[2].name
        if argv[-1] == switch.INSPECT:
            return [version, version, True, list(map(str, self.skills))]
        self.assertEqual(argv[-1], switch.PROBE)
        self.assertEqual(json.loads(payload)[0], json.loads(self.state.read_bytes())["command"])
        return dict(state="active", active=True, mcp_connected=True, stale_runtime=self.probe_error,
                    restart_required=False, degraded=False,
                    versions=dict(package=version, actual_runtime=version, installed_runtime=version,
                                  active_skill=version, skill_copies=[version, version]))

    def snapshot(self):
        return {k: path.read_bytes() for k, path in self.manager.tx.paths.items()}

    def test_switch_and_rollback_roundtrip(self):
        original = self.snapshot()
        report = self.manager.run("new")
        self.assertEqual(report["existing_sessions"], "unverified")
        self.assertEqual(report["fresh_process"], "active")
        self.assertEqual(self.cfg.read_bytes(), self.config())
        self.assertEqual(self.template.read_bytes(), self.config())
        self.assertEqual(json.loads(self.state.read_bytes())["version"], self.new)
        self.assertEqual(self.snapshot()["skill1"], (self.new + "\n").encode())
        self.assertFalse(self.manager.run("status")["changed"])
        self.assertFalse(self.manager.run("new")["changed"])
        self.manager.run("old")
        self.assertEqual(original, self.snapshot())

    def test_existing_partial_deployment_and_marker_only_drift(self):
        (self.skills[0] / "VERSION").write_bytes(self.new.encode())
        with self.assertRaises(ValueError):
            self.manager.run("status")
        self.manager.run("new")
        (self.skills[1] / "VERSION").write_bytes(self.old.encode())
        with self.assertRaises(ValueError):
            self.manager.run("status")
        self.manager.run("new")
        self.assertEqual(self.manager.run("status")["version"], self.new)

    def test_drift_after_commit_triggers_automatic_rollback(self):
        original = self.snapshot()
        self.probe_error = True
        with self.assertRaisesRegex(ValueError, "stale"):
            self.manager.run("new")
        self.assertFalse(self.manager.tx.journal.exists())
        self.assertEqual(self.snapshot(), original)

    def test_wrong_payload_is_not_relabelled(self):
        for file in [self.entries["new"], self.skills[1] / "SKILL.md"]:
            old = file.read_bytes()
            file.write_bytes(b"replacement")
            original = self.snapshot()
            with self.assertRaises(ValueError):
                self.manager.run("new")
            self.assertEqual(original, self.snapshot())
            file.write_bytes(old)

    def test_unknown_host_or_missing_copy_blocks_mutation(self):
        self.cfg.write_bytes(self.config().replace(b"args = []", b'args = ["unknown"]'))
        original = self.snapshot()
        with self.assertRaises(ValueError):
            self.manager.run("new")
        self.assertEqual(original, self.snapshot())
        (self.skills[1] / "VERSION").unlink()
        with self.assertRaises(ValueError):
            switch.Manager(self.options)

    def test_switch_lock_excludes_second_writer(self):
        with switch.exclusive(self.root / "switch.lock"):
            with self.assertRaises(OSError):
                self.manager.run("new")

    def test_mid_write_failure_restores_previous_files(self):
        original = self.snapshot()
        atomic = switch.atomic

        def fail_once(path, before, after):
            if path == self.state and json.loads(after)["version"] == self.new:
                raise OSError("injected write failure")
            atomic(path, before, after)

        with patch.object(switch, "atomic", side_effect=fail_once), self.assertRaises(OSError):
            self.manager.run("new")
        self.assertEqual(original, self.snapshot())

    def test_process_interruption_recovery_preserves_unrelated_edit(self):
        tx = self.manager.tx
        self.probe_error = True
        with patch.object(tx, "restore", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.manager.run("new")
        self.assertTrue(tx.journal.is_file())
        self.cfg.write_bytes(self.cfg.read_bytes().replace(b"unrelated data", b"user edit"))
        with self.assertRaises(ValueError):
            self.manager.run("status")
        self.probe_error = False
        self.manager.run("recover")
        self.assertEqual(self.cfg.read_bytes(), self.config().replace(b"unrelated data", b"user edit"))
        self.assertEqual(json.loads(self.state.read_bytes())["version"], self.old)

    def test_changed_managed_files_not_overwritten(self):
        tx = self.manager.tx
        self.probe_error = True
        with patch.object(tx, "restore", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.manager.run("new")
        custom = self.config().replace(b"args = []", b'args = ["manual"]')
        self.state.write_bytes(custom)
        snapshot = self.snapshot()
        with self.assertRaisesRegex(ValueError, "reconciliation"):
            self.manager.run("recover")
        self.assertEqual(snapshot, self.snapshot())
        self.assertTrue(tx.journal.exists())

    def test_template_cannot_point_to_unapproved_skill(self):
        self.template.write_bytes(self.config().replace(b"primary", b"foreign"))
        original = self.snapshot()
        with self.assertRaises(ValueError):
            self.manager.run("new")
        self.assertEqual(original, self.snapshot())

    def test_bad_journal_does_not_partially_recover(self):
        tx = self.manager.tx
        self.probe_error = True
        with patch.object(tx, "restore", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.manager.run("new")
        data = json.loads(tx.journal.read_bytes())
        data["payload"] += "!"
        tx.journal.write_text(json.dumps(data), "utf-8")
        original = self.snapshot()
        with self.assertRaises(ValueError):
            self.manager.run("recover")
        self.assertEqual(original, self.snapshot())


    def test_typo_or_empty_journal_cannot_trigger_recovery(self):
        tx = self.manager.tx
        self.probe_error = True
        with patch.object(tx, "restore", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.manager.run("new")
        before = self.snapshot()
        raw = tx.journal.read_bytes()
        for name in ("typo", "old", "status"):
            with self.assertRaises(ValueError):
                self.manager.run(name)
            self.assertEqual(tx.journal.read_bytes(), raw)
            self.assertEqual(self.snapshot(), before)
        tx.journal.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            self.manager.run("recover")
        self.assertTrue(tx.journal.exists())
        self.assertEqual(self.snapshot(), before)

    def test_launcher_uses_approved_interpreter_and_refuses_pending(self):
        with patch.object(switch.os, "execv") as launch:
            self.manager.serve()
            launch.assert_called_once_with(str(self.entries["old"]), [str(self.entries["old"])])
            self.manager.run("new")
            self.manager.serve()
            self.assertEqual(launch.call_args.args[0], str(self.entries["new"]))
            self.manager.tx.journal.write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "unfinished"):
                self.manager.serve()
            self.assertEqual(launch.call_count, 2)

    def test_subprocess_programs_compile(self):
        for program in (switch.INSPECT, switch.PROBE):
            compile(program, "<runtime-check>", "exec")

    def test_incomplete_or_changed_inventory_never_restores(self):
        tx = self.manager.tx
        self.probe_error = True
        with patch.object(tx, "restore", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.manager.run("new")
        before = self.snapshot()
        record = json.loads(tx.journal.read_bytes())
        payload = json.loads(record["payload"])
        del payload["entries"]["skill1"]
        record["payload"] = json.dumps(payload)
        record["sha256"] = switch.sha(record["payload"].encode())
        tx.journal.write_bytes(json.dumps(record).encode())
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.manager.run("recover")
        self.assertEqual(before, self.snapshot())
        self.assertTrue(tx.journal.exists())

    def test_rejects_wrong_interpreter_or_missing_inventory_and_never_writes_host(self):
        original = self.snapshot()
        for actual in ([self.old, self.new, True, []], [self.new, self.new, True, []]):
            with patch.object(switch, "execute", return_value=actual), self.assertRaises(ValueError):
                self.manager.run("new")
            self.assertEqual(original, self.snapshot())
        with patch.object(switch, "atomic", wraps=switch.atomic) as write:
            self.manager.run("new")
            self.manager.run("old")
        for call in write.call_args_list:
            self.assertNotIn(call.args[0], [self.cfg, self.template, self.launcher])

    def test_damaged_new_runtime_still_allows_rollback(self):
        self.manager.run("new")
        self.entries["new"].unlink()
        with self.assertRaisesRegex(ValueError, "entry point"):
            self.manager.run("status")
        self.assertEqual(self.manager.run("old")["version"], self.old)

    def test_rejects_alias_and_new_default_copy_but_allows_independent_destination(self):
        config = {"skills": [str(self.root / "one" / switch.SERVER)]}
        for path in [self.root / "one", self.root / "two", self.root / "two" / ".." / "one"]:
            with self.assertRaisesRegex(ValueError, "managed"):
                switch.check_destination(config, path, [self.root / "two"])
        switch.check_destination(config, self.root / "three", [self.root / "two"])
