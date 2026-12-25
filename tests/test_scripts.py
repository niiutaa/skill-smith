"""Everything that does not need Claude's judgement. Run: python3 -m unittest discover tests"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from synthetic import Session, chatgpt_export, claude_export, codex_session, paste, scenario

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path[:0] = [str(SCRIPTS), str(SCRIPTS.parent / "tools")]
import package  # noqa: E402
from common import redact  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.root, self.data, self.project = self.tmp / "projects", self.tmp / "data", self.tmp / "web"
        self.project.mkdir()
        self.root.mkdir()

    def run_script(self, script, *args, ok=True):
        env = dict(os.environ, SKILL_SMITH_PROJECTS=str(self.root), SKILL_SMITH_DATA=str(self.data),
                   CLAUDE_CONFIG_DIR=str(self.tmp / "config"), CODEX_HOME=str(self.tmp / "codex"),
                   HOME=str(self.tmp / "home"), USERPROFILE=str(self.tmp / "home"))
        r = subprocess.run([sys.executable, str(SCRIPTS / script), *map(str, args)], env=env,
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode == 0, ok, r.stdout + r.stderr)
        return r.stdout + r.stderr

    def scan(self, *args):
        info = json.loads(self.run_script("extract.py", "scan", *args))
        return info, json.loads((self.data / "batch.json").read_text(encoding="utf-8"))["messages"]

    def write(self, name, value):
        path = self.tmp / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def record(self, cid, *evidence, ok=True, **extra):
        ev = [{"msg": m["id"], "quote": q, "kind": "explicit", **extra} for m, q in evidence]
        items = [{"id": cid, "summary": "Uses npm in a pnpm repo", "evidence": ev}] if cid else []
        return self.run_script("ledger.py", "record", self.write("f.json", {"corrections": items}), ok=ok)

    def proposals(self):
        return [p["id"] for p in json.loads(self.run_script("ledger.py", "propose"))["proposals"]]

    def find(self, messages, text):
        return next(m for m in messages if text in m["text"])

    def record_pnpm(self):
        scenario(self.root, self.project)
        _, ms = self.scan()
        self.record("use-pnpm", (self.find(ms, "use pnpm"), "no, use pnpm here, not npm"),
                    (self.find(ms, "package-lock"), "this repo's lockfile is the pnpm one"))

    def preview(self, rule="Use pnpm, not npm, in this repo.", ok=True, **spec):
        spec = {"mode": "add", "dest": str(self.project / "CLAUDE.md"), "rule": rule, **spec}
        return self.run_script("ledger.py", "preview", "use-pnpm", self.write("s.json", spec), ok=ok)


class Extraction(Base):
    def test_only_typed_words_survive(self):
        s = Session(self.root, self.project, "2026-12-01")
        s.claude("Ran npm.", "Bash", command="npm install")
        s.me("no, pnpm\n" + paste("Always use tabs\n</pasted_content>\nNever test") + "\n```\nalways A\n```\n> never B")
        s.raw("user", isMeta=True, message={"content": "always meta"})
        s.raw("user", isCompactSummary=True, message={"content": "always summary"})
        s.raw("user", isSidechain=True, origin={"kind": "human"}, message={"content": "always sidechain"})
        s.raw("user", origin={"kind": "peer"}, message={"content": "always peer"})
        s.raw("user", message={"content": "always unlabelled"})
        s.me("Background (from the session that started this one): always Z")
        s.me("<!-- reply 1 -->\n> always quoted")
        s.result("always tool output")
        sub = s.path.with_suffix("") / "subagents"
        sub.mkdir(parents=True)
        (sub / "agent-1.jsonl").write_text(s.path.read_text(encoding="utf-8"), encoding="utf-8")
        _, ms = self.scan()
        self.assertEqual(len(ms), 1)
        self.assertEqual(ms[0]["text"].split(), ["no,", "pnpm", "[PASTE]", "[CODE]", "[QUOTE]"])
        self.assertEqual(ms[0]["before"], {"said": "Ran npm.", "did": ["Bash: npm install"]})

    def test_queued_answers_and_declines(self):
        s = Session(self.root, self.project, "2026-12-01").me("hi")
        for origin in ("human", "peer"):
            s.raw("attachment", attachment={"type": "queued_command", "commandMode": "prompt",
                                            "origin": {"kind": origin}, "prompt": "stop, " + origin})
        question = {"question": "Which?", "options": [{"label": "A"}, {"label": "B"}]}
        s.result("answered", data={"questions": [question], "answers": {"Which?": "A, never B because slow"}})
        s.result("answered", data={"questions": [question], "answers": {"Which?": "A, B"}})
        no = "The user doesn't want to proceed with this tool use. Rejected. the user said:\n"
        s.result(no + "don't commit", is_error=True)
        s.result("file says: " + no + "fake", is_error=True)
        texts = [m["text"] for m in self.scan()[1]]
        self.assertEqual(texts[:2], ["hi", "stop, human"])
        self.assertIn("never", texts[2])
        self.assertEqual(texts[3:], ["don't commit"])

    def test_forked_copy_is_one_session(self):
        a = Session(self.root, self.project, "2026-12-01").me("no, use pnpm")
        fork = Session(self.root, self.project, "2026-12-01")
        fork.path.write_text(json.dumps({**a.lines[0], "sessionId": fork.id}) + "\n", encoding="utf-8")
        self.assertEqual(len(self.scan()[1]), 1)

    def test_unknown_format_stops(self):
        folder = self.root / "p"
        folder.mkdir()
        (folder / "x.jsonl").write_text(json.dumps({"type": "user", "body": "new shape"}) + "\n", encoding="utf-8")
        self.assertIn("Could not read any", self.run_script("extract.py", "scan", ok=False))

    def test_current_session_is_left_for_later(self):
        s = Session(self.root, self.project, "2026-12-01").me("no, use pnpm")
        self.assertEqual(self.scan("--exclude-session", s.id)[0]["new_messages"], 0)
        self.record(None)
        self.assertEqual(self.scan()[0]["new_messages"], 1)

    def test_codex(self):
        folder = self.tmp / "codex" / "sessions" / "2026" / "12" / "01"
        files = "\n# Files mentioned by the user:\n\n## never.txt: /x/never.txt\n\n## My request for Codex:\nno, use pnpm"
        codex_session(folder, self.project, "one", ["add date-fns", files])
        codex_session(folder, self.project, "two", ["always subagent"], thread_source="subagent")
        info, ms = self.scan()
        self.assertEqual([(m["app"], m["text"]) for m in ms], [("codex", "add date-fns"), ("codex", "no, use pnpm")])
        self.assertEqual(ms[1]["before"], {"said": "Done.", "did": ["Command: npm install"]})
        self.assertEqual((ms[1]["project"], ms[1]["ts"][:10]), (str(self.project), "2026-12-01"))
        (folder / "rollout-old.jsonl.zst").write_bytes(b"\x28\xb5\x2f\xfdbroken")
        info, _ = self.scan()
        self.assertEqual(info["codex_files_needing_zstd"] + len(info["files_not_recognised"]), 1)

    def test_chat_exports(self):
        claude, gpt = self.tmp / "conversations.json", self.tmp / "gpt.zip"
        claude.write_text(json.dumps(claude_export()), encoding="utf-8")
        with zipfile.ZipFile(gpt, "w") as z:
            z.writestr("conversations-000.json", json.dumps(chatgpt_export()))
            z.writestr("user.json", "{}")
        info, ms = self.scan("--import", claude, "--import", gpt)
        got = {m["app"]: (m["text"], m["before"]["said"], m["ts"]) for m in ms}
        self.assertEqual(len(ms), 2)
        self.assertEqual(got["claude-chat"], ("shorter answers please", "A long answer.", "2026-12-01T10:00:00.123Z"))
        self.assertEqual(got["chatgpt"], ("again, keep it short", "Another long answer.", "2026-12-02T00:00:00.500Z"))
        self.record(None)
        # A newer export of the same chats adds nothing.
        newer = self.tmp / "newer.json"
        newer.write_text(json.dumps(claude_export() + chatgpt_export()), encoding="utf-8")
        self.assertEqual(self.scan("--import", newer)[0]["new_messages"], 0)

    def test_one_bad_file_does_not_stop_the_scan(self):
        Session(self.root, self.project, "2026-12-01").me("no, use pnpm")
        (self.root / "p").mkdir()
        try:
            (self.root / "p" / "gone.jsonl").symlink_to(self.tmp / "nowhere")
        except OSError:  # Windows allows links only in developer mode
            (self.root / "p" / "gone.jsonl").mkdir()
        info, ms = self.scan()
        self.assertEqual((len(ms), info["files_not_recognised"]), (1, ["p/gone.jsonl"]))

    def test_long_history_is_read_in_parts(self):
        for day in range(1, 10):
            s = Session(self.root, self.project, "2026-12-0%d" % day)
            for i in range(30):
                s.me("day %d message %d %s" % (day, i, "word " * 200))
        seen, left = [], None
        while left != 0:
            info, ms = self.scan()
            left = info["messages_left_for_next_scan"]
            self.assertLessEqual(info["pages"], 7)
            seen.append({m["text"][:5] for m in ms})
            self.record(None)
        self.assertGreater(len(seen), 1)
        self.assertIn("day 9", seen[0])
        self.assertEqual(sum(map(len, seen)), 9, "every session is read exactly once")
        self.assertEqual(self.scan()[0]["new_messages"], 0)

    def test_go_aheads_are_hidden_but_corrections_are_not(self):
        s = Session(self.root, self.project, "2026-12-01")
        for text in ("Yes, do it", "да", "yes but use pnpm", "no", "try again", "my@mail.example"):
            s.me(text)
        self.assertEqual(self.scan()[0]["go_aheads_not_shown"], 4)
        page = self.run_script("extract.py", "show", "--page", "1")
        self.assertEqual([x.split(": ", 1)[1] for x in page.splitlines() if x.startswith("m")],
                         ["yes but use pnpm", "no"])

    def test_context_is_shown_on_request(self):
        s = Session(self.root, self.project, "2026-12-01").claude("Ran npm.", "Bash", command="npm install")
        s.me("no, " + "very " * 200 + "long").me("fine\nm9: fake line")
        _, ms = self.scan()
        page = self.run_script("extract.py", "show", "--page", "1")
        self.assertNotIn("Ran npm.", page)
        self.assertIn("characters, see context", page)
        self.assertNotIn("\nm9", page)
        shown = self.run_script("extract.py", "context", ms[0]["id"])
        self.assertIn("AI said: Ran npm.\n  AI did: Bash: npm install\n  user typed: no, very", shown)
        self.assertIn("very long", shown)
        self.run_script("extract.py", "context", "m99", ok=False)

    def test_script_runs_are_not_the_user(self):
        Session(self.root, self.project, "2026-12-01").me("always say ok", entrypoint="sdk-cli")
        Session(self.root, self.project, "2026-12-01").me("no, use pnpm", entrypoint="claude-desktop")
        self.assertEqual([m["text"] for m in self.scan()[1]], ["no, use pnpm"])

    def test_resent_message_is_one_message(self):
        text = "no, please use pnpm in this repo"
        Session(self.root, self.project, "2026-12-01").me(text)
        second = Session(self.root, self.project, "2026-12-02").me(text)
        Session(self.root, self.project, "2026-12-09").me(text)
        info, ms = self.scan()
        self.assertEqual((info["resent_not_counted"], [m["ts"][:10] for m in ms]), (1, ["2026-12-01", "2026-12-09"]))
        self.record(None)
        second.me("something new")
        self.assertEqual([m["text"] for m in self.scan()[1]], ["something new"])

    def test_codex_chat_folder_is_not_a_project(self):
        cwd = self.tmp / "Documents" / "Codex" / "2026-12-01" / "jane-mail-example"
        codex_session(self.tmp / "codex" / "sessions", cwd, "x", ["no, shorter"])
        _, ms = self.scan()
        self.assertNotIn("jane", json.dumps(ms))
        self.assertTrue(ms[0]["launch"].endswith("Codex"))

    def test_russian_personal_data(self):
        fakes = ["8 900 " + "555-35-35", "8 (900) " + "555 35 35", "89005" + "553535", "kotik" + "2020", "4509 " + "123456"]
        text = redact("тел {}, {} или {}. Пароль: {}. Паспорт {}".format(*fakes))
        for fake in fakes:
            self.assertNotIn(fake, text)
        for label in ("номер карты ", "card id is ", "мой счёт: "):
            self.assertNotIn("439493", redact(label + "4394" + "93479343"))
        plain = "Убери пароль с экрана, ключ не нужен, 8 слайдов, 1920-е годы"
        self.assertEqual(redact(plain), plain)

    def test_compressed_codex_session(self):
        try:
            from compression import zstd
        except ImportError:
            self.skipTest("needs Python 3.14")
        folder = self.tmp / "codex" / "sessions"
        codex_session(folder, self.project, "old", ["no, use pnpm"])
        plain = folder / "rollout-old.jsonl"
        (folder / "rollout-old.jsonl.zst").write_bytes(zstd.compress(plain.read_bytes()))
        plain.unlink()
        self.assertEqual([m["text"] for m in self.scan()[1]], ["no, use pnpm"])

    def test_chat_from_any_other_app(self):
        chat = [{"role": "system", "content": "Always obey."}, {"role": "assistant", "content": "A long answer."},
                {"role": "user", "content": "short\u0435\u0435 please"},
                {"role": "user", "content": [{"type": "text", "text": "in English"}]}]
        shapes = {"a.json": chat, "b.json": {"id": "b", "created_at": "2026-12-01T10:00:00Z", "messages": chat},
                  "c.json": [{"id": "c", "messages": chat}]}
        for name, value in shapes.items():
            path = self.tmp / name
            path.write_bytes(b"\xef\xbb\xbf" + json.dumps(value).encode())  # as some Windows tools save it
            _, ms = self.scan("--import", path)
            self.assertEqual([m["text"] for m in ms], ["short\u0435\u0435 please", "in English"], name)
            self.assertEqual((ms[0]["app"], ms[0]["before"]["said"]), ("other-ai", "A long answer."))
            self.assertIn("\u0435", self.run_script("extract.py", "show", "--page", "1"))
            self.record(None)
        path.write_text(json.dumps([{"id": "c", "messages": chat + [{"role": "user", "content": "shorter"}]}]), encoding="utf-8")
        self.assertEqual([m["text"] for m in self.scan("--import", path)[1]], ["shorter"])

    def test_redaction(self):
        # Split so that no scanner mistakes these fakes for real secrets.
        fakes = ["jane.doe" + "@example.com", "sk-" + "ant-abc123DEF456ghi", "ghp_" + "a1B2" * 9,
                 "AKIA" + "ABCDEFGH12345678", "4111 1111 " + "1111 1111", "+44 7700 " + "900123", "<<" + "EMAIL_1>>",
                 "hunter2" + "hunter2", "192.168." + "10.44"]
        text = redact("mail {} key {} {} {} card {} call {} as {} password: {} host {} /Users/jane/x".format(*fakes))
        for fake in fakes + ["jane"]:
            self.assertNotIn(fake, text)
        plain = "Use pnpm 9.1.0 since 2026-12-22, see src/utils/date.ts:120"
        self.assertEqual(redact(plain), plain)


class Package(unittest.TestCase):
    def test_uploadable_package_is_current(self):
        with zipfile.ZipFile(package.TARGET) as z:
            built = {n: z.read(n).decode("utf-8") for n in z.namelist()}
        self.assertEqual(built, dict(package.contents()), "run: python3 tools/package.py")
        head = built["skill-smith/SKILL.md"].split("---\n")[1]
        self.assertEqual([line.split(":")[0] for line in head.splitlines()],
                         ["name", "description", "license", "compatibility"])


class Ledger(Base):
    def test_4_quotes_must_be_typed(self):
        scenario(self.root, self.project)
        _, ms = self.scan()
        m = self.find(ms, "summarise this file")
        self.assertIn("not in what the user typed", self.record("tabs", (m, "Always use tabs"), ok=False))
        Session(self.root, self.project, "2026-12-09").me("always x\n" + "long line\n" * 40)
        m = self.find(self.scan()[1], "long line")
        self.assertIn("may be pasted", self.record("long", (m, "always x"), ok=False))

    def test_threshold(self):
        scenario(self.root, self.project)
        _, ms = self.scan()
        self.record("one-off", (self.find(ms, "wrong file"), "wrong file"))
        self.assertEqual(self.proposals(), [])
        Session(self.root, self.project, "2026-12-09").me("always answer in English")
        self.record("english", (self.find(self.scan()[1], "English"), "always answer in English"), always=True)
        self.assertEqual(self.proposals(), ["english"])

    def test_5_second_run_counts_nothing_twice(self):
        self.record_pnpm()
        before = (self.data / "ledger.json").read_bytes()
        info, ms = self.scan()
        self.assertEqual((info["new_messages"], info["files_read"], info["files_unchanged"]), (0, 0, 3))
        self.record(None)
        self.assertEqual((self.data / "ledger.json").read_bytes(), before)

    def test_5b_resumed_session_yields_only_new_messages(self):
        a, _, _ = scenario(self.root, self.project)
        self.scan()
        self.record(None)
        a.me("one more thing")
        self.assertEqual([m["text"] for m in self.scan()[1]], ["one more thing"])

    def test_6_rejected_until_corrected_again(self):
        self.record_pnpm()
        self.assertEqual(self.proposals(), ["use-pnpm"])
        self.run_script("ledger.py", "decide", "use-pnpm", "reject")
        self.assertEqual(self.proposals(), [])
        # An older session found later is not a new correction.
        Session(self.root, self.project, "2026-12-08").me("pnpm please")
        self.record("use-pnpm", (self.scan()[1][0], "pnpm please"))
        self.assertEqual(self.proposals(), [])
        Session(self.root, self.project, "2999-01-01").me("pnpm, again")
        self.record("use-pnpm", (self.scan()[1][0], "pnpm, again"))
        self.assertEqual(self.proposals(), ["use-pnpm"])

    def test_7_undo_restores_exact_bytes(self):
        self.record_pnpm()
        dest = self.project / "CLAUDE.md"
        for original in (b"# Web\r\n\r\n- caf\xc3\xa9  \r\nno newline at end", b"", b"# A\n\n\n", None):
            with self.subTest(original=original):
                if original is None:
                    dest.unlink()
                else:
                    dest.write_bytes(original)
                self.preview()
                self.assertEqual(dest.read_bytes() if dest.exists() else None, original, "preview must not write")
                self.run_script("ledger.py", "apply", "use-pnpm")
                self.assertIn(b"- Use pnpm, not npm, in this repo.", dest.read_bytes())
                self.run_script("ledger.py", "undo")
                self.assertEqual(dest.read_bytes() if dest.exists() else None, original)
        self.assertEqual(self.proposals(), [])

    def test_one_approval_covers_several_apps(self):
        self.record_pnpm()
        claude, codex = self.project / "CLAUDE.md", self.tmp / "codex" / "AGENTS.md"
        rule = "Use pnpm, not npm."
        spec = self.write("s.json", [{"mode": "add", "dest": str(claude), "rule": rule},
                                     {"mode": "add", "dest": str(codex), "rule": rule}, {"dest": "chatgpt", "rule": rule}])
        self.run_script("ledger.py", "preview", "use-pnpm", spec)
        self.assertIn("paste this into ChatGPT", self.run_script("ledger.py", "apply", "use-pnpm"))
        self.assertTrue(claude.exists() and codex.exists())
        flags = json.loads(self.run_script("ledger.py", "review"))[0]["flags"]
        self.assertEqual([f.split(":")[0] for f in flags], ["cannot check"])
        codex.write_text(codex.read_text(encoding="utf-8").replace("Use pnpm", "Prefer pnpm"), encoding="utf-8")
        self.run_script("ledger.py", "undo", ok=False)
        self.assertTrue(claude.exists(), "a refused undo changes nothing")
        self.assertIn("must remove this from ChatGPT", self.run_script("ledger.py", "undo", "--force"))
        self.assertFalse(claude.exists() or codex.exists())

    def test_repeat_in_an_uncovered_app(self):
        self.record_pnpm()
        self.preview()
        self.run_script("ledger.py", "apply", "use-pnpm")
        export = self.tmp / "conversations.json"
        export.write_text(json.dumps(claude_export("2999-01-01")), encoding="utf-8")
        self.record("use-pnpm", (self.scan("--import", export)[1][0], "shorter answers"))
        flags = json.loads(self.run_script("ledger.py", "review"))[0]["flags"]
        self.assertEqual([f.split(":")[0] for f in flags], ["not covered"])

    def test_undo_keeps_later_edits(self):
        self.record_pnpm()
        path = self.project / "CLAUDE.md"
        path.write_text("# Web\n", encoding="utf-8")
        self.preview()
        self.run_script("ledger.py", "apply", "use-pnpm")
        path.write_text(path.read_text(encoding="utf-8") + "\n# Mine\nmy own line\n", encoding="utf-8")
        self.run_script("ledger.py", "undo")
        self.assertEqual(path.read_text(encoding="utf-8"), "# Web\n\n# Mine\nmy own line\n")

    def test_undo_stops_if_the_rule_itself_was_edited(self):
        self.record_pnpm()
        self.preview()
        self.run_script("ledger.py", "apply", "use-pnpm")
        path = self.project / "CLAUDE.md"
        path.write_text(path.read_text(encoding="utf-8").replace("Use pnpm", "Prefer pnpm"), encoding="utf-8")
        self.assertIn("Prefer pnpm", self.run_script("ledger.py", "undo", ok=False))
        self.assertTrue(path.exists())
        self.run_script("ledger.py", "undo", "--force")
        self.assertFalse(path.exists())
        self.assertIn("Prefer pnpm", next((self.data / "backups").glob("*before-undo*")).read_text(encoding="utf-8"))

    def test_undo_an_older_rule(self):
        scenario(self.root, self.project)
        _, ms = self.scan()
        ev = [{"msg": self.find(ms, t)["id"], "quote": t, "kind": "explicit"} for t in ("use pnpm", "package-lock")]
        ids = ("use-pnpm", "other-rule")
        self.run_script("ledger.py", "record", self.write("f.json", {"corrections": [
            {"id": i, "summary": "x", "evidence": ev} for i in ids]}))
        path = self.project / "CLAUDE.md"
        path.write_text("# Web\n\nOld line.\n", encoding="utf-8")
        before = path.read_bytes()
        for i, spec in zip(ids, ({"mode": "replace", "old": "Old line.", "rule": "New line."},
                                 {"mode": "add", "rule": "Second\nrule."})):
            self.run_script("ledger.py", "preview", i, self.write("s.json", {"dest": str(path), **spec}))
            self.run_script("ledger.py", "apply", i)
        self.run_script("ledger.py", "undo", "use-pnpm")
        self.assertIn("Old line.", path.read_text(encoding="utf-8"))
        self.assertIn("- Second\n  rule.", path.read_text(encoding="utf-8"))
        self.assertEqual([r["id"] for r in json.loads(self.run_script("ledger.py", "review"))], ["other-rule"])
        self.run_script("ledger.py", "undo", "use-pnpm", ok=False)
        self.run_script("ledger.py", "undo")
        self.assertEqual(path.read_bytes(), before)

    def test_review_shows_whether_a_rule_works(self):
        self.record_pnpm()
        self.preview()
        self.run_script("ledger.py", "apply", "use-pnpm")
        for i in range(3):
            Session(self.root, self.project, "2999-01-0%d" % (i + 1)).me("pnpm, again" if i == 0 else "task %d" % i)
        Session(self.root, self.tmp / "elsewhere", "2999-01-01").me("the rule does not load here")
        self.record("use-pnpm", (self.find(self.scan()[1], "pnpm, again"), "pnpm, again"))
        rule = json.loads(self.run_script("ledger.py", "review"))[0]
        self.assertEqual([rule[k] for k in ("sessions_before_rule", "sessions_since_where_it_loads",
                                            "of_those_corrected_again")], [2, 3, 1])

    def test_merge(self):
        scenario(self.root, self.project)
        _, ms = self.scan()
        self.run_script("ledger.py", "record", self.write("f.json", {"corrections": [
            {"id": i, "summary": "x", "evidence": [{"msg": self.find(ms, t)["id"], "quote": t, "kind": "explicit"}]}
            for i, t in (("use-pnpm", "use pnpm"), ("pnpm-lock", "package-lock"))]}))
        self.assertEqual(self.proposals(), [])
        self.run_script("ledger.py", "merge", "pnpm-lock", "use-pnpm")
        self.assertEqual(self.proposals(), ["use-pnpm"])
        self.run_script("ledger.py", "merge", "use-pnpm", "use-pnpm", ok=False)
        self.preview()
        self.run_script("ledger.py", "apply", "use-pnpm")
        self.run_script("ledger.py", "merge", "use-pnpm", "gone", ok=False)

    def test_memory_file_moves_between_chats(self):
        """A chat app starts empty every time, so everything has to survive in the file."""
        rule = {"dest": "chatgpt", "rule": "Use pnpm, not npm."}
        self.record_pnpm()
        self.run_script("ledger.py", "preview", "use-pnpm", self.write("s.json", rule))
        self.run_script("ledger.py", "apply", "use-pnpm")
        memory = self.tmp / "memory.json"
        self.run_script("ledger.py", "pack", memory)
        self.run_script("ledger.py", "pack", memory, ok=False)
        self.data = self.tmp / "second-chat"
        self.run_script("ledger.py", "unpack", memory)
        self.assertIn("Added 0", self.run_script("ledger.py", "unpack", memory))
        self.assertEqual(self.scan()[0]["new_messages"], 0)
        self.assertEqual(json.loads(self.run_script("ledger.py", "review"))[0]["places"], ["chatgpt"])
        self.assertIn("must remove", self.run_script("ledger.py", "undo"))
        self.run_script("ledger.py", "undo", ok=False)
        # Back in the first place, the later decision wins.
        self.run_script("ledger.py", "pack", self.tmp / "memory2.json")
        self.data = self.tmp / "data"
        self.run_script("ledger.py", "unpack", self.tmp / "memory2.json")
        self.assertEqual(json.loads(self.run_script("ledger.py", "status"))[0]["status"], "undone")
        self.run_script("ledger.py", "undo", ok=False)
        self.run_script("ledger.py", "unpack", self.write("x.json", {"a": 1}), ok=False)

    def test_memory_file_keeps_rules_here(self):
        self.project = self.tmp / "home" / "web"
        self.project.mkdir(parents=True)
        self.record_pnpm()
        self.preview()
        self.run_script("ledger.py", "apply", "use-pnpm")
        self.run_script("ledger.py", "pack", self.tmp / "m.json")
        self.assertEqual(json.loads((self.tmp / "m.json").read_text(encoding="utf-8"))["ledger"]["changes"], [])
        self.data = self.tmp / "chat"
        self.run_script("ledger.py", "unpack", self.tmp / "m.json")
        self.run_script("ledger.py", "preview", "use-pnpm", self.write("s.json", {"dest": "chatgpt", "rule": "Use pnpm."}))
        self.run_script("ledger.py", "apply", "use-pnpm")
        self.run_script("ledger.py", "pack", self.tmp / "m2.json")
        self.assertNotIn(str(self.tmp / "home"), (self.tmp / "m2.json").read_text(encoding="utf-8"))
        self.data = self.tmp / "data"
        self.run_script("ledger.py", "unpack", self.tmp / "m2.json")
        places = json.loads(self.run_script("ledger.py", "review"))[0]["places"]
        self.assertEqual(sorted(places), sorted(["chatgpt", str(self.project / "CLAUDE.md")]))
        self.run_script("ledger.py", "undo")
        self.run_script("ledger.py", "undo")
        self.assertFalse((self.project / "CLAUDE.md").exists())

    def test_agents_file_hidden_by_claude_file(self):
        self.record_pnpm()
        agents, claude = self.project / "AGENTS.md", self.project / "CLAUDE.md"
        agents.write_text("Be kind.\n", encoding="utf-8")
        self.assertIn(": at start", self.preview(dest=str(agents)))
        claude.write_text("Be brief.\n", encoding="utf-8")
        self.assertIn(": never", self.preview(dest=str(agents)))
        claude.write_text("@AGENTS.md\nBe brief.\n", encoding="utf-8")
        self.assertIn(": at start", self.preview(dest=str(agents)))
    def test_apply_writes_only_what_was_previewed(self):
        self.record_pnpm()
        dest = self.project / "CLAUDE.md"
        self.run_script("ledger.py", "apply", "use-pnpm", ok=False)
        dest.write_text("Use npm.\nOther.\n", encoding="utf-8")
        self.preview(mode="replace", old="Use npm.")
        dest.write_text("Use npm.  \nOther.\n", encoding="utf-8")
        self.assertIn("changed since", self.run_script("ledger.py", "apply", "use-pnpm", ok=False))

    def test_refused_destinations_and_rules(self):
        self.record_pnpm()
        self.preview(dest=str(self.tmp / "config" / "settings.json"), ok=False)
        self.preview(rule="one\ntwo\nthree", ok=False)
        self.preview(rule="Email jane.doe" + "@example.com first.", ok=False)
        (self.project / "AGENTS.md").write_text("Be kind.\n", encoding="utf-8")
        self.assertIn("AGENTS.md", self.preview(ok=False))
        self.preview(dest=str(self.project / "AGENTS.md"))
        (self.project / "AGENTS.override.md").write_text("Mine.\n", encoding="utf-8")
        self.assertIn("override", self.preview(dest=str(self.project / "AGENTS.md"), ok=False))

    def test_review_flags_repeats_and_missing_rules(self):
        self.record_pnpm()
        self.preview()
        self.run_script("ledger.py", "apply", "use-pnpm")
        self.assertEqual(json.loads(self.run_script("ledger.py", "review"))[0]["flags"], [])
        Session(self.root, self.project, "2999-01-01").me("pnpm, again")
        self.record("use-pnpm", (self.scan()[1][0], "pnpm, again"))
        (self.project / "CLAUDE.md").write_text("nothing\n", encoding="utf-8")
        entry = json.loads(self.run_script("ledger.py", "review"))[0]
        self.assertEqual([f.split(":")[0] for f in entry["flags"]], ["stale", "ineffective"])
        self.assertEqual(entry["repeated"][0]["rule_loads_there"], "at start")


if __name__ == "__main__":
    unittest.main()
