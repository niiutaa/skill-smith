#!/usr/bin/env python3
"""Keep the ledger, and make approved changes that can be undone.

  ledger.py status                     corrections known so far, for grouping
  ledger.py record FINDINGS.json       store findings and mark the batch as scanned
  ledger.py propose [--limit 5]        corrections that qualify for a rule
  ledger.py preview ID SPEC.json       show the exact diff; writes nothing to the destination
  ledger.py apply ID                   write the previewed change (only after approval)
  ledger.py decide ID reject|postpone
  ledger.py merge ID INTO              join two entries that turned out to be the same correction
  ledger.py review                     active rules, whether they work, and corrections repeated since
  ledger.py pack FILE                  save what is known to one file, for another computer or chat
  ledger.py unpack FILE                add what such a file knows to the ledger here
  ledger.py undo [ID] [--force]        reverse the last applied change, or the last one for that correction
"""
import argparse
import difflib
import hashlib
import json
import re
import sys
from pathlib import Path

from common import (codex_dir, config_dir, data_dir, ensure_private_dir, has_secret, now, read_input, read_json, redact, squash,
                    write_json)

SECTION = "## Rules learned from corrections"
KINDS = ("explicit", "reversal", "repeat", "preference")
MIN_SESSIONS = 2
# Apps whose rules live in an account setting. The user pastes and removes these; nothing here can.
PASTE = {
    "claude-chat": "Claude: Settings > Your Claude (or Account) > Instructions",
    "chatgpt": "ChatGPT: Settings > Personalization > Custom instructions",
    "other-ai": "the custom instructions of that AI app",
}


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
    findings = read_input(args.findings)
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
                "project": m["project"], "launch": m["launch"], "app": m["app"], "kind": e["kind"], "always": bool(e.get("always")),
                "quote": redact(quote)[:200]})
        if not c["evidence"]:
            fail("%s has no evidence" % cid)
    # The ledger goes first: if anything stops here, a rescan finds the same evidence and skips it.
    save(ledger)
    state_path = data_dir() / "state.json"
    state = read_json(state_path, {"version": 1, "seen": [], "files": {}})
    state["seen"] = sorted(set(state["seen"]) | {m["uuid"] for m in batch["messages"]} | set(batch["resent"]))
    state["files"].update(batch["files"])
    known = state.setdefault("sessions", {})  # needed to tell whether a rule has had a chance to work
    for m in batch["messages"]:
        known[m["session"]] = {k: m[k] for k in ("app", "launch", "session_start")}
    state["last_scan"] = now()
    write_json(state_path, state)
    (data_dir() / "batch.json").unlink()
    print("Recorded %d new corrections; %d messages marked as scanned." % (added, len(by_id)))


def loads_from(dest, e):
    """Does a rule kept at dest reach the kind of session this correction came from?"""
    if dest in PASTE or e["app"] in PASTE:
        return "always, once pasted" if dest == e["app"] else "never"
    dest = Path(dest).expanduser().resolve()
    if dest.name == "SKILL.md":
        return "when the skill is used"
    codex = e["app"] == "codex"
    if codex != dest.name.startswith("AGENTS") and (codex or codex_dir().resolve() in dest.parents):
        return "never"
    if (codex_dir() if codex else config_dir()).resolve() in dest.parents:
        return "always"
    if not codex and dest.name.startswith("AGENTS") and not claude_reads(dest, Path(e["launch"])):
        return "never"
    base = dest.parent
    for i, part in enumerate(dest.parts):
        if part == ".claude":
            base = Path(*dest.parts[:i])
            break
    launch = Path(e["launch"]).resolve()
    if base == launch or base in launch.parents:
        return "at start"
    return "only after touching files there" if launch in base.parents and not codex else "never"


def claude_reads(agents, launch):
    """Claude Code reads AGENTS.md only if no project CLAUDE.md applies, or if one imports or links to it."""
    if agents.name != "AGENTS.md":
        return False
    files = [p / n for p in {launch, *launch.parents, agents.parent}
             for n in ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md")]
    files = [f for f in files if f.exists() and f.parent.resolve() != config_dir().resolve()]
    return not files or any(
        f.resolve() == agents
        or any((f.parent / Path(ref).expanduser()).resolve() == agents
               for ref in re.findall(r"(?<!\S)@(\S*AGENTS\.md)", read_text(f)))
        for f in files)


def where(e):
    return "%s, %s" % (e["app"], e["launch"]) if e["launch"] else e["app"]


def summarise(cid, c):
    ev = sorted(c["evidence"], key=lambda e: e["ts"])
    return {
        "id": cid, "summary": c["summary"], "status": c["status"], "count": len(ev), "sessions": len(sessions(ev)),
        "said_always": any(e["always"] for e in ev), "projects": sorted({e["project"] for e in ev} - {""}),
        "apps": sorted({e["app"] for e in ev}), "started_in": sorted({where(e) for e in ev}),
        "evidence": [{"date": e["ts"][:10], "app": e["app"], "session": e["session"][-8:],
                      "project": Path(e["project"]).name,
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
    ok = (dest.name in ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", "AGENTS.override.md")
          or (dest.suffix == ".md" and any(parts[i:i + 2] == (".claude", "rules") for i in range(len(parts))))
          or (dest.name == "SKILL.md" and "skills" in parts)
          or (config_dir() / "rules" in dest.parents and dest.suffix == ".md"))
    if not ok or dest.resolve().suffix != ".md":
        fail("%s is not a rules file or a skill. Settings and hooks are never written here" % dest)
    override = dest.with_name("AGENTS.override.md")
    if dest.name == "AGENTS.md" and override.exists() and override.read_text(encoding="utf-8").strip():
        fail("Codex ignores this AGENTS.md because %s exists. Use that file as the destination" % override)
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
    bullet = as_bullet(spec["rule"], eol)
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


def as_bullet(rule, eol):
    return "- " + rule.strip().replace("\n", eol + "  ")


def without(spec, text):
    """The text with only this change reversed, or None if the rule is no longer there exactly as written."""
    eol = "\r\n" if "\r\n" in text else "\n"
    if spec["mode"] == "replace":
        new = spec["rule"].replace("\n", eol)
        return text.replace(new, spec["old"]) if text.count(new) == 1 else None
    if spec["mode"] != "add":
        return None
    lines, bullet = text.split(eol), as_bullet(spec["rule"], eol).split(eol)
    n = len(bullet)
    at = [i for i in range(len(lines)) if lines[i:i + n] == bullet]
    if len(at) != 1:
        return None
    del lines[at[0]:at[0] + n]
    if SECTION in lines:  # drop the heading too when its last rule is gone
        start = lines.index(SECTION)
        end = next((i for i in range(start + 1, len(lines)) if re.match(r"#{1,2} ", lines[i])), len(lines))
        if not any(line.strip() for line in lines[start + 1:end]):
            del lines[start:end]
            while start == len(lines) and lines[-2:] == ["", ""]:
                lines.pop()
    return eol.join(lines)


def read_text(path):
    return path.read_bytes().decode("utf-8") if path.exists() else None


def diff(before, after, path):
    return list(difflib.unified_diff((before or "").splitlines(), after.splitlines(),
                                     str(path) if before is not None else "/dev/null", str(path), lineterm=""))


def changed_lines(d):
    return [line for line in d[2:] if line[:1] in "+-"]


def check_text(spec):
    rule = spec.get("rule", "").strip()
    if not rule or rule.count("\n") > 1 or len(rule) > 320:
        fail("a rule must be one or two lines, at most 320 characters")
    if has_secret(rule) or has_secret(spec.get("content", "")):
        fail("the text contains something that looks like a secret or personal data")


def preview(args):
    c = get(load(), args.id)
    specs = read_input(args.spec)
    specs = specs if isinstance(specs, list) else [specs]
    parts = []
    for spec in specs:
        check_text(spec)
        if spec["dest"] in PASTE:
            spec["mode"] = "paste"
            lines = []
            print("Paste into %s\n+%s" % (PASTE[spec["dest"]], spec["rule"].strip()))
        else:
            dest = Path(spec["dest"]).expanduser()
            if not dest.is_absolute():
                fail("the destination must be an absolute path, or one of: " + ", ".join(PASTE))
            spec["dest"] = str(dest)
            check_destination(dest)
            before = read_text(dest)
            d = diff(before, new_text(spec, before), dest)
            lines = changed_lines(d)
            print("\n".join(d))
        print()
        parts.append({"spec": spec, "lines": lines})
    if len({p["spec"]["dest"] for p in parts}) < len(parts):
        fail("each destination can appear only once per change")
    write_json(data_dir() / "pending" / (args.id + ".json"), {"parts": parts})
    print("Does it load where the corrections happened?")
    for e in {where(e): e for e in c["evidence"]}.values():
        print("  %s: %s" % (where(e), best(specs, e)))


def best(places, e):
    """The most reliable way any of these places reaches sessions like e's."""
    order = ("always", "always, once pasted", "at start", "only after touching files there", "when the skill is used",
             "never")
    return min((loads_from(p["dest"], e) for p in places), key=order.index)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def apply(args):
    ledger = load()
    c = get(ledger, args.id)
    pending_path = data_dir() / "pending" / (args.id + ".json")
    pending = read_json(pending_path, None)
    if pending is None:
        fail("preview this change first")
    number = len(ledger["changes"]) + 1
    todo, parts = [], []
    for i, part in enumerate(pending["parts"]):  # check every destination before writing to any
        spec = part["spec"]
        if spec["mode"] == "paste":
            parts.append({"dest": spec["dest"], "paste": True})
            continue
        dest = Path(spec["dest"])
        check_destination(dest)
        before = read_text(dest)
        after = new_text(spec, before)
        if changed_lines(diff(before, after, dest)) != part["lines"]:
            fail("%s changed since the preview. Preview again and get approval again" % dest)
        backup = None
        if before is not None:
            backup = ensure_private_dir(data_dir() / "backups") / ("%04d-%d-%s" % (number, i, dest.name))
            backup.write_bytes(dest.read_bytes())
            backup.chmod(0o600)
        parts.append({"dest": str(dest), "spec": {k: spec[k] for k in ("mode", "old", "rule") if k in spec}, "backup": str(backup) if backup else None,
                      "made_dirs": [str(p) for p in (dest.parent, *dest.parent.parents) if not p.exists()],
                      "sha_after": sha(after.encode("utf-8"))})
        todo.append((dest, after))
    ledger["changes"].append({
        "number": number, "correction": args.id, "parts": parts, "applied_at": now(), "undone": False,
        "previous": {k: c.get(k) for k in ("status", "rule", "places", "applied_at", "decided_at")}})
    places = [{"dest": p["spec"]["dest"], "rule": p["spec"]["rule"].strip()} for p in pending["parts"]]
    changed = {p["dest"] for p in places}
    places += [p for p in c.get("places") or [] if p["dest"] not in changed]
    c.update(status="applied", rule=places[0]["rule"], places=places, applied_at=now())
    save(ledger)  # recorded before writing, so an interrupted write can still be undone
    for dest, after in todo:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(after.encode("utf-8"))
        print("Written to %s" % dest)
    for part in pending["parts"]:
        if part["spec"]["mode"] == "paste":
            print("The user must now paste this into %s:\n%s" % (PASTE[part["spec"]["dest"]], part["spec"]["rule"]))
    pending_path.unlink()
    print("Undo with /skill-smith undo.")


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


def merge(args):
    ledger = load()
    old, into = get(ledger, args.id), get(ledger, args.into)
    if old is into:
        fail("these are the same entry")
    if old["status"] == "applied" or any(x["correction"] == args.id for x in ledger["changes"]):
        fail("%s has a rule or had one, so merge the other way round" % args.id)
    if old["status"] == "rejected" and into["status"] == "watching":
        into.update(status="rejected", decided_at=old["decided_at"])  # a rejection must not get lost
    known = {e["uuid"] for e in into["evidence"]}
    into["evidence"] += [e for e in old["evidence"] if e["uuid"] not in known]
    del ledger["corrections"][args.id]
    save(ledger)
    (data_dir() / "pending" / (args.id + ".json")).unlink(missing_ok=True)
    print("%s is now part of %s" % (args.id, args.into))


def review(_):
    out = []
    seen = read_json(data_dir() / "state.json", {}).get("sessions", {}).values()
    for cid, c in load()["corrections"].items():
        if c["status"] != "applied":
            continue
        again, older = repeats(c)
        flags = []
        for place in c["places"]:
            if place["dest"] in PASTE:
                flags.append("cannot check: ask the user whether it is still in %s" % PASTE[place["dest"]])
                continue
            text = read_text(Path(place["dest"]))
            if text is None:
                flags.append("stale: %s is not on this computer" % place["dest"])
            elif squash(place["rule"]) not in squash(text):
                flags.append("stale: the rule was edited or removed by hand in %s" % place["dest"])
        reached = [e for e in again if best(c["places"], e) != "never"]
        if reached:
            flags.append("ineffective: corrected again %d time(s) where the rule loads" % len(reached))
        if len(reached) < len(again):
            flags.append("not covered: corrected again %d time(s) where the rule does not load"
                         % (len(again) - len(reached)))
        chances = sum(s["session_start"] > c["applied_at"] and best(c["places"], s) != "never" for s in seen)
        out.append({"id": cid, "rule": c["rule"], "sessions_before_rule": len(
                        sessions([e for e in c["evidence"] if e["ts"] <= c["applied_at"]])),
                    "sessions_since_where_it_loads": chances, "of_those_corrected_again": len(sessions(reached)), "places": [p["dest"] for p in c["places"]],
                    "applied": c["applied_at"][:10], "flags": flags,
                    "repeated": [{"date": e["ts"][:10], "where": where(e), "quote": e["quote"],
                                  "rule_loads_there": best(c["places"], e)} for e in again],
                    "repeated_in_sessions_older_than_rule": len(older)})
    dump(out)


def portable(path):
    """Home folders as ~, so a path means the same on another computer and does not carry the user's name."""
    home = str(Path.home())
    return "~" + path[len(home):].replace("\\", "/") if path.startswith(home) else redact(path)


def local(path):
    return str(Path(path).expanduser()) if path.startswith("~") else path


def convert(c, change):
    for e in c.get("evidence") or []:
        e["project"], e["launch"] = change(e["project"]), change(e["launch"])
    for p in c.get("places") or []:
        p["dest"] = change(p["dest"])


def pack(args):
    """Only what still makes sense elsewhere: no file backups, and home folders shortened to ~."""
    ledger, state = load(), read_json(data_dir() / "state.json", {"seen": []})
    for c in ledger["corrections"].values():
        convert(c, portable)
    known = {i: {**s, "launch": portable(s["launch"])} for i, s in state.get("sessions", {}).items()}
    ledger["changes"] = [x for x in ledger["changes"] if all(p.get("paste") for p in x["parts"])]
    for x in ledger["changes"]:
        convert(x["previous"], portable)
    path = Path(args.file).expanduser()
    write_file(path, json.dumps({"skill_smith_memory": 1, "ledger": ledger, "seen": state["seen"], "sessions": known}, indent=1,
                                ensure_ascii=False))
    print("Saved %d corrections to %s" % (len(ledger["corrections"]), path))


def write_file(path, text):
    if path.exists():
        fail("%s already exists" % path)
    path.write_bytes(text.encode("utf-8"))


def unpack(args):
    given = read_input(args.file)
    if not isinstance(given, dict) or given.get("skill_smith_memory") != 1:
        fail("this is not a skill-smith memory file")
    ledger, added = load(), 0

    def decided(c):
        return max(c.get("applied_at") or "", c.get("decided_at") or "")
    for cid, new in given["ledger"]["corrections"].items():
        if new["status"] not in ("watching", "postponed", "rejected", "undone", "applied"):
            fail("the memory file is damaged")
        convert(new, local)
        c = ledger["corrections"].get(cid)
        if c is None:
            ledger["corrections"][cid] = new
            added += len(new["evidence"])
            continue
        known = {e["uuid"] for e in c["evidence"]}
        fresh = [e for e in new["evidence"] if e["uuid"] not in known]
        added += len(fresh)
        evidence = c["evidence"] + fresh
        if decided(new) > decided(c):  # the latest decision counts
            places = c.get("places") or [] if c["status"] == new["status"] == "applied" else []
            there = [p["dest"] for p in new.get("places") or []]
            c.clear()
            c.update(new)
            if places:
                c["places"] = new["places"] + [p for p in places if p["dest"] not in there]
        c["evidence"] = evidence
    have = {(x["correction"], x["applied_at"]): x for x in ledger["changes"]}
    for x in given["ledger"]["changes"]:
        mine = have.get((x["correction"], x["applied_at"]))
        if mine:
            mine["undone"] = mine["undone"] or x["undone"]
        elif all(p.get("paste") and p["dest"] in PASTE for p in x["parts"]):
            convert(x["previous"], local)
            ledger["changes"].append(x)
    ledger["changes"].sort(key=lambda x: x["applied_at"])
    for i, x in enumerate(ledger["changes"], 1):
        x["number"] = i
    save(ledger)
    state = read_json(data_dir() / "state.json", {"version": 1, "seen": [], "files": {}})
    state["seen"] = sorted(set(state["seen"]) | set(given["seen"]))
    state["sessions"] = {**{i: {**s, "launch": local(s["launch"])} for i, s in given.get("sessions", {}).items()},
                         **state.get("sessions", {})}
    write_json(data_dir() / "state.json", state)
    print("Added %d corrections from the memory file." % added)


def undo(args):
    ledger = load()
    if args.id:
        get(ledger, args.id)
    active = [x for x in ledger["changes"] if not x["undone"]]
    change = next((x for x in reversed(active) if args.id in (None, x["correction"])), None)
    if not change:
        fail("there is nothing to undo" + (" for %s" % args.id if args.id else ""))
    later = {p["dest"] for x in active if x["number"] > change["number"] for p in x["parts"]}
    todo, blocked = [], []
    for part in change["parts"]:
        if part.get("paste"):
            continue
        dest = Path(part["dest"])
        current = dest.read_bytes() if dest.exists() else None
        original = Path(part["backup"]).read_bytes() if part["backup"] else None
        result, saved = original, False
        if current != original and (current is None or sha(current) != part["sha_after"]):
            # The file changed since. Take out only this rule and keep everything else.
            rest = without(part.get("spec") or {"mode": ""}, current.decode("utf-8")) if current is not None else None
            if rest is None:
                blocked.append((dest, current, original))
                saved = True
            else:
                result = rest.encode("utf-8") if rest.strip() or original is not None else None
        todo.append((part, dest, current, result, saved))
    if blocked:
        for dest, current, original in blocked:
            print("\n".join(diff((current or b"").decode("utf-8", "replace"),
                                 (original or b"").decode("utf-8", "replace"), dest)))
        names = ", ".join(str(x[0]) for x in blocked)
        if any(str(x[0]) in later for x in blocked):
            fail("this rule was edited by hand in %s, and later rules were added there. Nothing was undone. The user can "
                 "delete the rule from the file" % names)
        if not args.force:
            fail("this rule was edited by hand in %s. The diff above is what restoring the whole file would do, "
                 "including to later edits. Nothing was undone. Ask the user, then use --force" % names)
    for i, (part, dest, current, result, saved) in enumerate(todo):
        if saved and current is not None:
            kept = ensure_private_dir(data_dir() / "backups") / (
                "%04d-%d-before-undo-%s" % (change["number"], i, dest.name))
            kept.write_bytes(current)
            kept.chmod(0o600)
            print("Your edited version is saved at %s" % kept)
        if result is not None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(result)
        elif current is not None:
            dest.unlink()
            for folder in part["made_dirs"]:
                try:
                    Path(folder).rmdir()
                except OSError:
                    break
        print("Undone in %s%s" % (dest, " (file removed, as it did not exist before)" if result is None else ""))
    change["undone"] = True
    c = ledger["corrections"][change["correction"]]
    print("Rule: %s" % c["rule"])
    for part in change["parts"]:
        if part.get("paste"):
            print("The user must remove this from %s:\n%s" % (PASTE[part["dest"]], c["rule"]))
    if change["previous"]["status"] == "applied":
        c.update(change["previous"])
    else:
        c.update(status="undone", decided_at=now())
    save(ledger)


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
    p = sub.add_parser("merge")
    p.add_argument("id")
    p.add_argument("into")
    p.set_defaults(run=merge)
    sub.add_parser("review").set_defaults(run=review)
    for name, run in (("pack", pack), ("unpack", unpack)):
        p = sub.add_parser(name)
        p.add_argument("file")
        p.set_defaults(run=run)
    p = sub.add_parser("undo")
    p.add_argument("id", nargs="?")
    p.add_argument("--force", action="store_true")
    p.set_defaults(run=undo)
    a = parser.parse_args()
    a.run(a)
