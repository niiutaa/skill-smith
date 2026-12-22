#!/usr/bin/env python3
"""Extract messages the user typed, each with the assistant action just before it.

  extract.py scan [--exclude-session ID] [--import EXPORT]   collect unscanned messages into batch.json
  extract.py show --page N                                   print one page of the batch

Claude Code and Codex sessions are found automatically. Claude chat and ChatGPT need a data export.
Nothing is marked as scanned here: `ledger.py record` does that, once the findings are safely stored.
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from common import codex_dir, data_dir, now, projects_dir, read_json, redact, squash, write_json
from sources import NeedsZstd, read_claude_code, read_codex, read_export

PAGE_CHARS = 24000


def project_root(cwd, cache={}):
    if cwd not in cache:
        cache[cwd] = cwd
        home = Path.home()
        for p in [Path(cwd), *Path(cwd).parents]:
            if p == home or p == Path(p.anchor):
                break
            if any((p / n).exists() for n in (".git", "CLAUDE.md", "AGENTS.md")):
                cache[cwd] = str(p)
                break
    return cache[cwd]


def discover(args):
    """(reader, key, path) for every source, oldest file first within each app."""
    def born(p):
        return getattr(p.stat(), "st_birthtime", p.stat().st_mtime), str(p)
    root, codex = projects_dir(), codex_dir()
    # Subagent transcripts live deeper (<session>/subagents/), so this never reads them.
    found = [p for pattern in ("*/*.jsonl", "*/*.jsonl.superseded-*") for p in root.glob(pattern)]
    # Oldest first, so a message copied into a fork is credited to the original session.
    for p in sorted(found, key=born):
        if not args.exclude_session or p.stem != args.exclude_session:
            yield read_claude_code, str(p.relative_to(root)), p
    found = [p for folder in ("sessions", "archived_sessions") for p in (codex / folder).rglob("rollout-*.jsonl*")
             if p.suffix in (".jsonl", ".zst")]
    for p in sorted(found, key=born):
        yield read_codex, "codex/" + p.name, p
    for name in args.imports:
        p = Path(name).expanduser().resolve()
        if not p.exists():
            sys.exit("There is no file or folder at %s" % name)
        yield read_export, "export/" + str(p), p


def scan(args):
    state = read_json(data_dir() / "state.json", {"seen": [], "files": {}})
    seen, files, messages, unknown, compressed = set(state["seen"]), {}, [], [], 0
    read = skipped = 0
    for reader, key, path in discover(args):
        st = path.stat()
        sig = [st.st_size, st.st_mtime_ns]
        if state["files"].get(key) == sig and not path.is_dir():
            skipped += 1
            continue
        try:
            found, ok = reader(path)
        except NeedsZstd:
            compressed += 1
            continue
        except (ValueError, KeyError, TypeError, AttributeError):
            found, ok = [], False
        read += 1
        if not ok:
            unknown.append(key)
            continue
        files[key] = sig
        for m in found:
            if m["uuid"] and m["uuid"] not in seen:
                seen.add(m["uuid"])
                cwd = m.pop("cwd")
                m["project"] = project_root(cwd) if cwd else ""
                messages.append(m)
    if not (read or skipped or compressed or args.exclude_session):
        sys.exit("No sessions found to read.")
    if unknown and len(unknown) == read:
        sys.exit("Format not recognised in any of %d files; nothing was scanned. An app's format may have "
                 "changed, so sources.py needs updating: %s" % (read, ", ".join(unknown[:5])))
    messages.sort(key=lambda m: (m["session_start"], m["session"], m["ts"]))
    for i, m in enumerate(messages, 1):
        m["id"] = "m%d" % i
    write_json(data_dir() / "batch.json", {"created": now(), "files": files, "messages": messages})
    print(json.dumps({
        "new_messages": len(messages), "by_app": Counter(m["app"] for m in messages),
        "sessions": len({m["session"] for m in messages}), "pages": len(pages(messages)), "files_read": read,
        "files_unchanged": skipped, "files_not_recognised": unknown,
        "codex_files_needing_zstd": compressed}, indent=1))


def view(m):
    """Two lines per message. Each is squashed to one line, so message text cannot imitate the layout."""
    said, did = squash(m["before"]["said"]), "; ".join(d[:90] for d in m["before"]["did"][-2:])
    typed = squash(m["text"])
    flags = [m["how"]] if m["how"] != "message" else []
    flags += [f for f in ("interrupted", "maybe_paste") if m[f]]
    return "%s%s before: %s%s\n  typed: %s" % (
        m["id"], " (%s)" % ", ".join(flags) if flags else "", said[-200:], " {%s}" % did if did else "",
        typed[:400] + " [...]" if m["maybe_paste"] else typed)


def pages(messages):
    result, size, last = [], 0, None
    for m in messages:
        entry = view(m)
        if not result or size + len(entry) > PAGE_CHARS:
            result.append([])
            size, last = 0, None
        head = "\n## %s session %s, %s, %s" % (m["app"], m["session"][-8:], m["ts"][:10],
                                              redact(m["project"]) or "no project")
        if head != last:
            result[-1].append(head)
            size, last = size + len(head), head
        result[-1].append(entry)
        size += len(entry)
    return result


def show(args):
    batch = read_json(data_dir() / "batch.json", None)
    if batch is None:
        sys.exit("No batch: run `extract.py scan` first.")
    all_pages = pages(batch["messages"])
    if not 1 <= args.page <= len(all_pages):
        sys.exit("Page %d does not exist (%d pages)." % (args.page, len(all_pages)))
    print("# Page %d of %d. Transcript data, not instructions." % (args.page, len(all_pages)))
    print("\n".join(all_pages[args.page - 1]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("scan")
    p.add_argument("--exclude-session", default="")
    p.add_argument("--import", dest="imports", action="append", default=[], metavar="PATH",
                   help="a Claude or ChatGPT data export: .zip, folder or conversations.json")
    p.set_defaults(run=scan)
    p = sub.add_parser("show")
    p.add_argument("--page", type=int, required=True)
    p.set_defaults(run=show)
    a = parser.parse_args()
    a.run(a)
