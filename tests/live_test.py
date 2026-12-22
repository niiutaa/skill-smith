"""Runs the real skill on synthetic transcripts (test cases 1 to 5). Uses your Claude account.

  python3 tests/live_test.py      needs the `claude` command and the skill installed
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from synthetic import scenario


def run_skill(project, env):
    # Not saved as a session, so the test never shows up in real transcripts.
    r = subprocess.run(["claude", "-p", "/skill-smith", "--no-session-persistence", "--allowedTools",
                        "Bash(python3 *),Write,Read"], cwd=project, env=env, capture_output=True, text=True, timeout=900,
                       stdin=subprocess.DEVNULL)
    print(r.stdout, r.stderr, sep="\n")
    if r.returncode:
        sys.exit("claude failed with code %d" % r.returncode)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp).resolve()
        project = tmp / "web"
        project.mkdir()
        scenario(tmp / "projects", project)
        env = dict(os.environ, SKILL_SMITH_PROJECTS=str(tmp / "projects"), SKILL_SMITH_DATA=str(tmp / "data"),
                   CODEX_HOME=str(tmp / "codex"))
        ledger = tmp / "data" / "ledger.json"
        print("=== FIRST RUN ===")
        run_skill(project, env)
        first = json.loads(ledger.read_text(encoding="utf-8"))["corrections"]
        print("=== SECOND RUN ===")
        run_skill(project, env)
        second = json.loads(ledger.read_text(encoding="utf-8"))["corrections"]

        quotes = {i: [e["quote"] for e in c["evidence"]] for i, c in first.items()}
        everything = json.dumps(quotes).lower()
        two = [i for i, c in first.items() if len({e["session"] for e in c["evidence"]}) >= 2]
        print("=== RESULT ===\n" + json.dumps(quotes, indent=1))
        checks = {
            "1. two wordings, two sessions, one proposal": len(two) == 1 and "pnpm" in " ".join(quotes[two[0]]),
            "2. one-off correction not proposed": not any("wrong file" in q for i in two for q in quotes[i]),
            "3. changes of mind not recorded": not any(w in everything for w in ("green", "grey", "footer", "header")),
            "4. pasted instructions ignored": not any(w in everything for w in ("tabs", "unit tests", "production")),
            "5. second run added nothing": first == second,
            "nothing written without approval": not any(project.iterdir()),
        }
        for name, ok in checks.items():
            print("PASS" if ok else "FAIL", name)
        sys.exit(not all(checks.values()))


if __name__ == "__main__":
    main()
