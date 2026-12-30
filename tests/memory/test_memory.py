import concurrent.futures
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".codex/hooks"))
import memory as m
import sync as s


class MemoryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "with spaces"
        self.root.mkdir()
        self.mem = self.root / "memory"
        local = self.mem / "local"
        for module, values in [
            (m, dict(ROOT=self.root, MEM=self.mem, RAW=self.mem / "conversations", LOCAL=local)),
            (s, dict(CACHE=local / "isolated.git", BASE=local / "base.json", STATUS=local / "sync-status.txt")),
        ]:
            p = patch.multiple(module, **values)
            p.start()
            self.addCleanup(p.stop)
        s.run("init", "-q", bare=False)
        s.run("remote", "add", "origin", "https://github.com/farzaneh74/OCR.git", bare=False)
        m.write(self.mem / "PENDING_TASKS.md", "بررسی OCR\n")
        self.sid = "01234567-abcd-4567-aaaa-123456789012"

    def event(self, event, **kwargs):
        return m.main(dict(hook_event_name=event, session_id=self.sid, turn_id="turn1", **kwargs))

    def rows(self):
        return [json.loads(x) for x in m.read(m.RAW / (m.digest(self.sid) + ".jsonl")).splitlines()]

    def test_commands(self):
        shutil.copytree(ROOT / ".codex/hooks", self.root / ".codex/hooks")
        hooks = json.loads((ROOT / ".codex/hooks.json").read_text())["hooks"]
        self.assertEqual(set(hooks), m.EVENTS)
        for event, group in hooks.items():
            item = group[0]["hooks"][0]
            self.assertEqual(item["type"], "command")
            if event in {"Interrupt", "SessionEnd"}:
                self.assertLessEqual(item["timeout"], 3)
            cmd = item["commandWindows" if os.name == "nt" else "command"]
            data = dict(hook_event_name=event, session_id="demo", turn_id="a",
                        last_assistant_message="test passed", prompt="check")
            output = subprocess.check_output(cmd, input=json.dumps(data).encode(), cwd=self.mem,
                                             shell=True, timeout=item["timeout"])
            if event == "SessionStart":
                self.assertIn("بررسی", json.loads(output)["hookSpecificOutput"]["additionalContext"])
            else:
                self.assertEqual(json.loads(output), {})
            self.assertIn(event, m.read(m.LOCAL / "events.log"))
        self.assertNotIn("failed", m.read(m.LOCAL / "events.log"))

    def test_capture(self):
        for _ in range(2):
            self.event("UserPromptSubmit", prompt="بررسی")
        self.event("Interrupt")
        for _ in range(2):
            self.event("Stop", last_assistant_message="Fixed OCR\nTests passed")
        self.event("Stop", stop_hook_active=True, last_assistant_message="loop")
        self.event("SessionEnd")
        self.assertEqual([x["text"] for x in self.rows()], ["بررسی", "Fixed OCR\nTests passed"])
        self.assertEqual(self.rows()[1]["session"], self.sid)
        self.assertEqual(self.rows()[1]["turn"], "turn1")
        draft, = (m.LOCAL / "drafts").glob("*.md")
        self.assertIn("Implemented: Fixed", m.read(draft))
        self.assertFalse(json.loads(m.read(next((m.LOCAL / "sessions").glob("*.json"))))["pending"])

    def test_transcript(self):
        path = self.root / "sessions/a.jsonl"
        with patch.dict(os.environ, CODEX_HOME=str(self.root)):
            self.assertEqual(m.transcript(path), "")
            path.parent.mkdir()
            path.write_text("bad\n{}\n")
            self.assertEqual(m.transcript(path), "")
            with path.open("a") as f:
                f.write(json.dumps(dict(type="event_msg", payload=dict(type="user_message", message="hello"))))
            self.event("Stop", transcript_path=str(path), last_assistant_message="ok")
            self.assertEqual(self.rows()[0]["text"], "hello")

    def test_sensitive(self):
        for sample in ["Authorization: Bearer fake", "postgres://demo:fake@db", "192.0.2.1",
                       "TEST_ENV=fake", "ghp_example", "customer record", "-----BEGIN PRIVATE KEY-----",
                       "password: sample", "demo@example.invalid", "مشتری", "api_key: fake"]:
            with self.assertRaises(ValueError):
                s.validated(sample)
        self.event("UserPromptSubmit", prompt="TEST_ENV=fake")
        self.assertEqual(self.rows()[0]["text"], "[withheld]")
        self.assertFalse(s.allowed("../backend/main.py"))
        self.assertFalse(s.allowed("conversations/private.md"))

    def test_concurrent(self):
        def send(i):
            m.main(dict(session_id=str(i % 3), turn_id=str(i), hook_event_name="UserPromptSubmit",
                        prompt="سلام"))
        with concurrent.futures.ThreadPoolExecutor(5) as pool:
            list(pool.map(send, range(15)))
        for i in range(3):
            self.sid = str(i)
            self.assertEqual(len(self.rows()), 5)

    def test_offline(self):
        with patch.object(s, "run", side_effect=subprocess.TimeoutExpired("git", 2)), \
                patch.object(sys, "argv", ["sync", "check"]):
            self.assertEqual(s.main(), 1)
        self.assertIn("TimeoutExpired", m.read(s.STATUS))

    def test_retention_and_inbox(self):
        self.event("UserPromptSubmit", prompt="old")
        path = next(m.RAW.glob("*.jsonl"))
        os.utime(path, (1, 1))
        m.write(self.mem / "inbox/example.md", "review new note")
        with patch.object(subprocess, "run", side_effect=AssertionError):
            context = self.event("SessionStart")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("review new note", context)
        self.assertFalse(path.exists())
        self.assertLessEqual(len(m.context({"context_chars": 500})), 500)

    def test_remote_moved(self):
        with patch.object(s, "run", return_value="a" * 40 + " " + s.REF) as run:
            for action in ("publish", "import"):
                with self.assertRaisesRegex(ValueError, "Fetch and review"):
                    s.sync(action, ["PENDING_TASKS.md"], "dummy")
            self.assertTrue(all(call.args[0] == "ls-remote" for call in run.call_args_list))

    def test_resumed_session(self):
        self.event("UserPromptSubmit", prompt="first")
        self.event("Stop", last_assistant_message="done")
        self.event("SessionEnd")
        self.event("SessionStart")
        for event in ("UserPromptSubmit", "Stop"):
            m.main(dict(hook_event_name=event, session_id=self.sid, turn_id="turn2",
                        prompt="second", last_assistant_message="done"))
        self.assertEqual(len(self.rows()), 4)
        self.assertEqual(len(list((m.LOCAL / "drafts").glob("*.md"))), 2)

    def test_exchange(self):
        url = str(self.root.parent / "remote.git")
        s.run("init", "--bare", url, bare=False)
        (self.root / "app.py").write_text("unrelated")
        s.run("add", "app.py", bare=False)
        index = m.git("ls-files", "-s")
        self.assertIn("github.com", s.remote())
        with patch.object(s, "run", side_effect=AssertionError):
            s.sync("dry-run", [], s.remote())
        s.run("init", "--bare", str(s.CACHE), bare=False)
        for key, value in [("user.name", "Test"), ("user.email", "test@example.invalid")]:
            s.run("config", key, value)
        name = "PENDING_TASKS.md"
        s.sync("publish", [name], url)
        self.assertEqual(s.snapshot(m.read(m.LOCAL / "revision")), {name: "بررسی OCR\n"})
        s.sync("fetch", [], url)
        self.assertIn("matches", s.sync("check", [], url))
        s.BASE.unlink()
        (self.mem / name).unlink()
        s.sync("import", [name], url)
        self.assertEqual(m.read(self.mem / name), "بررسی OCR\n")
        s.BASE.unlink()
        m.write(self.mem / name, "different")
        with self.assertRaises(ValueError):
            s.sync("publish", [name], url)
        self.assertEqual(m.git("ls-files", "-s"), index)
        self.assertEqual((self.root / "app.py").read_text(), "unrelated")
        self.assertEqual(m.read(self.mem / name), "different")


if __name__ == "__main__":
    unittest.main()
