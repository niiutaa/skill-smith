#!/usr/bin/env python3
"""Keep the ledger, and make approved changes that can be undone.

  ledger.py status                     corrections known so far, for grouping
  ledger.py record FINDINGS.json       store findings and mark the batch as scanned
  ledger.py propose [--limit 5]        corrections that qualify for a rule
  ledger.py preview ID SPEC.json       show the exact diff; writes nothing to the destination
  ledger.py apply ID                   write the previewed change (only after approval)
  ledger.py decide ID reject|postpone
  ledger.py review                     active rules, and corrections repeated since
  ledger.py undo [--force]             reverse the last applied change
"""
import argparse
import difflib
import hashlib
import json
import re
import sys
from pathlib import Path

from common import (config_dir, data_dir, ensure_private_dir, has_secret, now, read_json, redact, squash,
                    write_json)

SECTION = "## Rules learned from corrections"
KINDS = ("explicit", "reversal", "repeat", "preference")
MIN_SESSIONS = 2


def fail(message):
    sys.exit("Refused: " + message)


def load():
    return read_json(data_dir() / "ledger.json", {"version": 1, "corrections": {}, "changes": []})


def save(ledger):
    write_json(data_dir() / "ledger.json", ledger)


def get(ledger, cid):
    if cid not in ledger["corrections"]:
        fail("no correction called %r" % cid)
    return ledger["corrections"][cid]


def sessions(evidence):
    return {e["session"] for e in evidence}


def dump(value):
    print(json.dumps(value, indent=1, ensure_ascii=False))


def status(_):
    dump([{"id": i, "summary": c["summary"], "status": c["status"], "sessions": len(sessions(c["evidence"])),
           "count": len(c["evidence"]), **({"rule": c["rule"]} if c.get("rule") else {})}
          for i, c in load()["corrections"].items()])


def record(args):
    batch = read_json(data_dir() / "batch.json", None)
    if batch is None:
        fail("there is no scanned batch to record against")
    by_id = {m["id"]: m for m in batch["messages"]}
    ledger = load()
    findings = json.loads(Path(args.findings).read_text(encoding="utf-8"))
    added = 0
    for f in findings["corrections"]:
        cid = f["id"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,60}", cid):
            fail("%r is not a short lowercase-with-hyphens id" % cid)
        c = ledger["corrections"].setdefault(cid, {"summary": redact(f.get("summary", "")), "status": "watching",
                                                   "evidence": []})
        if not c["summary"]:
            fail("%s needs a summary" % cid)
        known = {e["uuid"] for e in c["evidence"]}
        for e in f["evidence"]:
            m = by_id.get(e["msg"])
            if not m:
                fail("%s cites %s, which is not in this batch" % (cid, e["msg"]))
            if m["maybe_paste"]:
                fail("%s cites %s, which may be pasted text" % (cid, e["msg"]))
            quote = squash(e["quote"])
            if not re.search(r"\w", quote) or quote not in squash(m["text"]):
                fail("%s: the quote for %s is not in what the user typed" % (cid, e["msg"]))
            if e.get("kind") not in KINDS:
                fail("%s: kind must be one of %s" % (cid, ", ".join(KINDS)))
            if m["uuid"] in known:
                continue
            known.add(m["uuid"])
            added += 1
            c["evidence"].append({
                "uuid": m["uuid"], "ts": m["ts"], "session": m["session"], "session_start": m["session_start"],
                "project": m["project"], "launch": m["launch"], "kind": e["kind"], "always": bool(e.get("always")),
                "quote": redact(quote)[:200]})
        if not c["evidence"]:
            fail("%s has no evidence" % cid)
    # The ledger goes first: if anything stops here, a rescan finds the same evidence and skips it.
    save(ledger)
    state_path = data_dir() / "state.json"
    state = read_json(state_path, {"version": 1, "seen": [], "files": {}})
    state["seen"] = sorted(set(state["seen"]) | {m["uuid"] for m in batch["messages"]})
    state["files"].update(batch["files"])
    state["last_scan"] = now()
    write_json(state_path, state)
    (data_dir() / "batch.json").unlink()
    print("Recorded %d new corrections; %d messages marked as scanned." % (added, len(by_id)))


def loads_from(dest, launch):
    """Does an instructions file at dest load for a session started in launch?"""
    home = config_dir().resolve()
    dest, launch = Path(dest).expanduser().resolve(), Path(launch).resolve()
    if home in dest.parents:
        return "always"
    base = dest.parent
    for i, part in enumerate(dest.parts):
        if part == ".claude":
            base = Path(*dest.parts[:i])
            break
    if base == launch or base in launch.parents:
        return "at start"
    return "only after touching files there" if launch in base.parents else "never"


def summarise(cid, c):
    ev = sorted(c["evidence"], key=lambda e: e["ts"])
    return {
        "id": cid, "summary": c["summary"], "status": c["status"], "count": len(ev), "sessions": len(sessions(ev)),
        "said_always": any(e["always"] for e in ev), "projects": sorted({e["project"] for e in ev}),
        "started_in": sorted({e["launch"] for e in ev}),
        "evidence": [{"date": e["ts"][:10], "session": e["session"][:8], "project": Path(e["project"]).name,
                      "quote": e["quote"]} for e in ev]}


def eligible(c):
    ev = c["evidence"]
    if c["status"] == "applied":
        return False
    if c["status"] in ("rejected", "undone") and not any(e["ts"] > c["decided_at"] for e in ev):
        return False
    return len(sessions(ev)) >= MIN_SESSIONS or any(e["always"] for e in ev)


def propose(args):
    corrections = load()["corrections"]
    ready = [(i, c) for i, c in corrections.items() if eligible(c)]
    ready.sort(key=lambda x: (len(sessions(x[1]["evidence"])), len(x[1]["evidence"]),
                              max(e["ts"] for e in x[1]["evidence"])), reverse=True)
    limit = max(0, min(args.limit, 5))
    dump({"proposals": [summarise(*x) for x in ready[:limit]],
          "more_waiting": [i for i, _ in ready[limit:]],
          "watching": sum(1 for c in corrections.values() if c["status"] == "watching" and not eligible(c)),
          "repeated_since_rule": [i for i, c in corrections.items() if c["status"] == "applied" and repeats(c)[0]]})


def check_destination(dest):
    parts = dest.parts
    ok = (dest.name in ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md")
          or (dest.suffix == ".md" and any(parts[i:i + 2] == (".claude", "rules") for i in range(len(parts))))
          or (dest.name == "SKILL.md" and "skills" in parts)
          or (config_dir() / "rules" in dest.parents and dest.suffix == ".md"))
    if not ok or dest.resolve().suffix != ".md":
        fail("%s is not a rules file or a skill. Settings and hooks are never written here" % dest)
    if dest.name in ("CLAUDE.md", "CLAUDE.local.md") and not dest.exists() and config_dir() != dest.parent:
        folders = [dest.parent, *dest.parent.parents]
        if (any((p / "AGENTS.md").exists() for p in folders)
                and not any((p / n).exists() for p in folders for n in ("CLAUDE.md", "CLAUDE.local.md"))):
            fail("a new %s would stop the existing AGENTS.md from loading. Use AGENTS.md as the destination"
                 % dest.name)


def new_text(spec, before):
    """The destination's full text after the change. Line endings are kept."""
    mode = spec["mode"]
    if mode == "create":
        if before is not None:
            fail("the file already exists")
        return spec["content"]
    eol = "\r\n" if before and "\r\n" in before else "\n"
    text = before or ""
    if mode == "replace":
        if text.count(spec["old"]) != 1:
            fail("the text to replace must appear exactly once in the file")
        return text.replace(spec["old"], spec["rule"].replace("\n", eol))
    if mode != "add":
        fail("mode must be add, replace or create")
    bullet = "- " + spec["rule"].strip().replace("\n", eol + "  ")
    lines = text.split(eol)
    if SECTION in lines:
        end = lines.index(SECTION) + 1
        last = end
        while end < len(lines) and not re.match(r"#{1,2} ", lines[end]):
            if lines[end].strip():
                last = end + 1
            end += 1
        lines.insert(last, bullet)
        return eol.join(lines)
    if text and not text.endswith(eol):
        text += eol
    return text + (eol if text else "") + SECTION + eol + eol + bullet + eol


def read_text(path):
    return path.read_bytes().decode("utf-8") if path.exists() else None


def diff(before, after, path):
    return list(difflib.unified_diff((before or "").splitlines(), after.splitlines(),
                                     str(path) if before is not None else "/dev/null", str(path), lineterm=""))


def changed_lines(d):
    return [line for line in d[2:] if line[:1] in "+-"]


def preview(args):
    c = get(load(), args.id)
    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    dest = Path(spec["dest"]).expanduser()
    if not dest.is_absolute():
        fail("the destination must be an absolute path")
    spec["dest"] = str(dest)
    check_destination(dest)
    rule = spec.get("rule", "").strip()
    if not rule or rule.count("\n") > 1 or len(rule) > 320:
        fail("a rule must be one or two lines, at most 320 characters")
    if has_secret(rule) or has_secret(spec.get("content", "")):
        fail("the text contains something that looks like a secret or personal data")
    before = read_text(dest)
    d = diff(before, new_text(spec, before), dest)
    write_json(data_dir() / "pending" / (args.id + ".json"), {"spec": spec, "lines": changed_lines(d)})
    print("\n".join(d))
    print("\nLoads for sessions started in:")
    for launch in sorted({e["launch"] for e in c["evidence"]}):
        print("  %s: %s" % (launch, "skill, when used" if dest.name == "SKILL.md" else loads_from(dest, launch)))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def apply(args):
    ledger = load()
    c = get(ledger, args.id)
    pending_path = data_dir() / "pending" / (args.id + ".json")
    pending = read_json(pending_path, None)
    if pending is None:
        fail("preview this change first")
    spec = pending["spec"]
    dest = Path(spec["dest"])
    check_destination(dest)
    before = read_text(dest)
    after = new_text(spec, before)
    if changed_lines(diff(before, after, dest)) != pending["lines"]:
        fail("the file changed since the preview. Preview again and get approval again")
    number = len(ledger["changes"]) + 1
    backup = None
    if before is not None:
        backup = ensure_private_dir(data_dir() / "backups") / ("%04d-%s" % (number, dest.name))
        backup.write_bytes(dest.read_bytes())
        backup.chmod(0o600)
    made = [str(p) for p in dest.parent.parents if not p.exists()]
    if not dest.parent.exists():
        made.insert(0, str(dest.parent))
    ledger["changes"].append({
        "number": number, "correction": args.id, "dest": str(dest), "backup": str(backup) if backup else None,
        "made_dirs": made, "sha_after": sha(after.encode("utf-8")), "applied_at": now(), "undone": False,
        "previous": {k: c.get(k) for k in ("status", "rule", "dest", "applied_at", "decided_at")}})
    c.update(status="applied", rule=spec["rule"].strip(), dest=str(dest), applied_at=now())
    save(ledger)  # recorded before writing, so an interrupted write can still be undone
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(after.encode("utf-8"))
    pending_path.unlink()
    print("Applied to %s. Undo with /skill-smith undo." % dest)


def decide(args):
    ledger = load()
    c = get(ledger, args.id)
    if c["status"] == "applied":
        fail("this rule is active. Use undo")
    c.update(status={"reject": "rejected", "postpone": "postponed"}[args.decision], decided_at=now())
    save(ledger)
    (data_dir() / "pending" / (args.id + ".json")).unlink(missing_ok=True)
    print("%s: %s" % (args.id, c["status"]))


def repeats(c):
    """Corrections made after the rule was applied: (rule was loaded, session predates it)."""
    later = [e for e in c["evidence"] if e["ts"] > c["applied_at"]]
    return ([e for e in later if e["session_start"] > c["applied_at"]],
            [e for e in later if e["session_start"] <= c["applied_at"]])


def review(_):
    out = []
    for cid, c in load()["corrections"].items():
        if c["status"] != "applied":
            continue
        dest = Path(c["dest"])
        text = read_text(dest)
        again, older = repeats(c)
        wanted = squash(c["rule"])
        flags = []
        if text is None:
            flags.append("stale: the file is gone")
        elif wanted not in squash(text):
            flags.append("stale: the rule was edited or removed by hand")
        if again:
            flags.append("ineffective: corrected again %d time(s) since" % len(again))
        out.append({"id": cid, "rule": c["rule"], "dest": c["dest"], "applied": c["applied_at"][:10], "flags": flags,
                    "repeated": [{"date": e["ts"][:10], "started_in": e["launch"], "quote": e["quote"],
                                  "rule_loads_there": "skill, when used" if dest.name == "SKILL.md"
                                  else loads_from(dest, e["launch"])} for e in again],
                    "repeated_in_sessions_older_than_rule": len(older)})
    dump(out)


def undo(args):
    ledger = load()
    change = next((x for x in reversed(ledger["changes"]) if not x["undone"]), None)
    if not change:
        fail("there is nothing to undo")
    dest = Path(change["dest"])
    current = dest.read_bytes() if dest.exists() else None
    original = Path(change["backup"]).read_bytes() if change["backup"] else None
    if current != original and (current is None or sha(current) != change["sha_after"]):
        if not args.force:
            print("\n".join(diff((current or b"").decode("utf-8", "replace"),
                                 (original or b"").decode("utf-8", "replace"), dest)))
            fail("%s was edited after this change. The diff above is what undoing would do, including to those "
                 "edits. Ask the user, then use --force" % dest)
        if current is not None:
            kept = ensure_private_dir(data_dir() / "backups") / ("%04d-before-undo-%s" % (change["number"], dest.name))
            kept.write_bytes(current)
            kept.chmod(0o600)
            print("Your edited version is saved at %s" % kept)
    if original is not None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(original)
    elif current is not None:
        dest.unlink()
        for folder in change["made_dirs"]:
            try:
                Path(folder).rmdir()
            except OSError:
                break
    change["undone"] = True
    c = ledger["corrections"][change["correction"]]
    if change["previous"]["status"] == "applied":
        c.update(change["previous"])
    else:
        c.update(status="undone", decided_at=now())
    save(ledger)
    print("Undone: %s is back to how it was%s." % (dest, "" if original is not None else " (removed)"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status").set_defaults(run=status)
    p = sub.add_parser("record")
    p.add_argument("findings")
    p.set_defaults(run=record)
    p = sub.add_parser("propose")
    p.add_argument("--limit", type=int, default=5)
    p.set_defaults(run=propose)
    p = sub.add_parser("preview")
    p.add_argument("id")
    p.add_argument("spec")
    p.set_defaults(run=preview)
    p = sub.add_parser("apply")
    p.add_argument("id")
    p.set_defaults(run=apply)
    p = sub.add_parser("decide")
    p.add_argument("id")
    p.add_argument("decision", choices=("reject", "postpone"))
    p.set_defaults(run=decide)
    sub.add_parser("review").set_defaults(run=review)
    p = sub.add_parser("undo")
    p.add_argument("--force", action="store_true")
    p.set_defaults(run=undo)
    a = parser.parse_args()
    a.run(a)
