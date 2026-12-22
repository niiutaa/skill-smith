#!/usr/bin/env python3
"""Build dist/skill-smith.zip, the version to upload to Claude chat and ChatGPT.

Those apps accept only the common SKILL.md fields, so the ones only Claude Code uses are left out.
"""
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "dist" / "skill-smith.zip"
FILES = ["LICENSE", "SKILL.md", "agents/openai.yaml", "scripts/common.py", "scripts/extract.py", "scripts/ledger.py",
         "scripts/sources.py"]
COMMON = ("name", "description", "license", "compatibility")


def chat_version(text):
    _, head, body = re.split(r"^---\n", text, maxsplit=2, flags=re.M)
    kept = [line for line in head.splitlines() if line.split(":")[0] in COMMON]
    return "---\n%s\n---\n%s" % ("\n".join(kept), body)


def contents():
    for name in FILES:
        text = (ROOT / name).read_text(encoding="utf-8")
        yield "skill-smith/" + name, chat_version(text) if name == "SKILL.md" else text


def build(target=TARGET):
    target.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(target, "w") as z:
        for name, text in contents():
            z.writestr(zipfile.ZipInfo(name), text.encode("utf-8"))  # fixed dates: same input, same file


if __name__ == "__main__":
    build()
    print("Built %s" % TARGET)
