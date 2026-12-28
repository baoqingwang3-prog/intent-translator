from pathlib import Path
import tempfile
import unittest
import importlib.util

path=Path(__file__).resolve().parents[1]/"p19t.py"
s=importlib.util.spec_from_file_location("entry",path)
entry=importlib.util.module_from_spec(s)
s.loader.exec_module(entry)


class RunnerTests(unittest.TestCase):
    def test_scope_and_protocol_admission(self):
        with tempfile.TemporaryDirectory() as scratch:
            root=Path(scratch)/"proj"
            store=Path(scratch)/"snapshot"
            root.mkdir()
            for name in ["protocol.md","deep-protocol.md","résumé_protocol.md","report.md"]:
                (root/name).write_text("protocol",encoding="utf8")
            cutoff=10**14
            scope=entry.Scope("local","s","proj","native","T","replay",cutoff)
            job=entry.request("核查一下",[root],store,scope,entry.History.start(scope,"q"),"q",admitted=True)
            self.assertEqual(len(job["snapshot"]["files"]),3)
            self.assertNotIn("proj/report.md",job["snapshot"]["files"])
            with self.assertRaises(entry.lab.Gap):
                entry.request("",[root],store,scope,
                             entry.History.start(scope,"q"),"q",admitted=True)
            with self.assertRaises(PermissionError):
                entry.submit(job,store,root/"blocked",expected="changed",admitted=True)
            self.assertFalse((root/"blocked").exists())

    def test_readonly_native_arguments(self):
        wd=Path.cwd()
        args=entry.command("codex",wd,wd/"job",wd/"data",wd/"records","lock")
        self.assertIn("read-only",args)
        self.assertIn("--no-subagents",args)
        self.assertIn("--no-read-memories",args)
        self.assertIn("--ignore-user-config",args)
        self.assertIn("shell_tool",args)
        self.assertIn("unified_exec",args)
        self.assertNotIn("danger-full-access",args)
        self.assertEqual(args[args.index("-m")+1],"gpt-6.3-astra")
