"""Readers, one per app. Each returns (messages, recognised) and only ever opens files for reading.

Unrecognised files are reported, never guessed at.
"""
import hashlib
import io
import json
import re
import shutil
import subprocess
import zipfile
from datetime import datetime, timezone

from common import redact, squash


class NeedsZstd(Exception):
    """A compressed Codex session, and nothing here can decompress it."""


PASTE_CHARS, PASTE_LINES = 1500, 25
PASTE_OPEN = re.compile(r"<pasted_content\b([^>]*)>")
APP_TAGS = (
    "system-reminder|bash-input|bash-stdout|bash-stderr|command-name|command-message|command-args"
    "|local-command-stdout|local-command-stderr|local-command-caveat|task-notification"
    "|side-sessions-event|ci-monitor-event|ide_opened_file|ide_selection|recent-project-folders"
)
APP_BLOCK = re.compile(r"<(%s)\b[^>]*>.*?(?:</\1\s*>|\Z)" % APP_TAGS, re.S)
FENCE = re.compile(r"^[ \t]*(```+|~~~+).*?(?:^[ \t]*\1[ \t]*$|\Z)", re.S | re.M)
QUOTED = re.compile(r"(?:^[ \t]*>.*(?:\n|\Z))+", re.M)
REJECTED = "The user doesn't want to proceed with this tool use."
SAID = "the user said:\n"
# Text Claude or the app wrote that is stored as if the user had typed it.
NOT_TYPED = ("Background (from the session that started this one)", "[User did not answer this question")
MARKER = re.compile(r"<!-- (?:reply \d+|attach) -->")


def read_jsonl(path):
    records = []
    with open_text(path) as f:
        for line in f:
            try:
                rec = json.loads(line)
            except ValueError:
                continue  # a line still being written
            if isinstance(rec, dict):
                records.append(rec)
    return records


def open_text(path):
    if path.suffix != ".zst":
        return open(path, encoding="utf-8", errors="replace")
    # Codex compresses older sessions. Python can read them from 3.14, or with the zstandard package.
    try:
        from compression import zstd
        return zstd.open(path, "rt", encoding="utf-8", errors="replace")
    except ImportError:
        pass
    try:
        import zstandard
        return zstandard.open(path, "rt", encoding="utf-8", errors="replace")
    except ImportError:
        pass
    if shutil.which("zstd"):
        raw = subprocess.run(["zstd", "-dcq", str(path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             check=True).stdout
        return io.StringIO(raw.decode("utf-8", "replace"))
    raise NeedsZstd


def context(said, tools):
    """What the assistant said and did just before the message."""
    return {"said": redact(squash(said))[-320:], "did": tools[-3:]}


def stamp(value):
    """Any source's time, in the format common.now() uses."""
    if isinstance(value, (int, float)):
        when = datetime.fromtimestamp(value, timezone.utc)
    else:
        text = re.sub(r"\.(\d+)", lambda m: "." + m.group(1)[:6].ljust(6, "0"), str(value)).replace("Z", "+00:00")
        try:
            when = datetime.fromisoformat(text)
        except ValueError:
            return ""
        when = when.astimezone(timezone.utc) if when.tzinfo else when
    return when.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def message(app, uid, ts, session, start, text, before, cwd="", launch="", how="message", interrupted=False):
    return {"app": app, "uuid": uid, "ts": stamp(ts), "session": session, "session_start": stamp(start), "cwd": cwd,
            "launch": launch, "how": how, "before": before, "interrupted": interrupted, "text": redact(text),
            "maybe_paste": len(text) > PASTE_CHARS or text.count("\n") >= PASTE_LINES}


def strip_pastes(text):
    """Remove tagged pastes. The closing tag repeats the opening tag's attributes,
    so a fake closing tag inside a paste does not end it early."""
    out, pos = [], 0
    while True:
        m = PASTE_OPEN.search(text, pos)
        if not m:
            return "".join(out) + text[pos:]
        out.append(text[pos:m.start()] + "[PASTE]")
        close = "</pasted_content%s>" % m.group(1)
        end = text.find(close, m.end())
        if end < 0:
            return "".join(out)
        pos = end + len(close)


def typed_text(content):
    """Only what the user typed: no app-added text, pastes, code blocks or quotes."""
    if isinstance(content, str):
        blocks = [content]
    elif isinstance(content, list):
        blocks = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
    else:
        return ""
    cleaned = []
    for block in blocks:
        block = MARKER.sub("", APP_BLOCK.sub("", strip_pastes(block)))
        block = QUOTED.sub("[QUOTE]\n", FENCE.sub("[CODE]", block))
        block = block.strip()
        cleaned.append("" if block.startswith(NOT_TYPED) else block)
    return "\n".join(c for c in cleaned if c)


def has_words(text):
    return bool(re.search(r"\w", re.sub(r"\[(?:PASTE|CODE|QUOTE)\]", "", text)))


def describe_tool(block):
    args = block.get("input") or {}
    detail = ""
    for key in ("command", "file_path", "path", "url", "pattern", "description", "prompt"):
        if isinstance(args.get(key), str):
            detail = squash(args[key])
            break
    return "%s: %s" % (block.get("name"), redact(detail)[:140])


def answers(result):
    """Free text typed into a question dialog. Picking an offered option is not typing."""
    for q in result.get("questions") or []:
        question = q.get("question", "")
        labels = sorted((o.get("label", "") for o in q.get("options") or []), key=len, reverse=True)
        answer = (result.get("answers") or {}).get(question)
        answer = ", ".join(map(str, answer)) if isinstance(answer, list) else str(answer or "")
        for label in filter(None, labels):
            answer = answer.replace(label, "")
        note = ((result.get("annotations") or {}).get(question) or {}).get("notes") or ""
        text = typed_text("\n".join(t for t in (answer.strip(" ,\n"), note) if t))
        if has_words(text):
            yield question, text


def rejection(content):
    """What the user typed when declining a tool call."""
    for b in content if isinstance(content, list) else []:
        if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error"):
            body = b.get("content")
            if isinstance(body, list):
                body = "".join(x.get("text", "") for x in body if isinstance(x, dict))
            if isinstance(body, str) and body.startswith(REJECTED) and SAID in body:
                return typed_text(body.split(SAID, 1)[1])
    return ""


# --- Claude Code -----------------------------------------------------------------------------------------

def read_claude_code(path):
    records = read_jsonl(path)
    turns = [r for r in records if r.get("type") in ("user", "assistant")]
    shaped = [r for r in turns if isinstance((r.get("message") or {}).get("content"), (str, list)) and r.get("uuid")]
    if len(shaped) < len(turns) or (not turns and any("message" in r for r in records)):
        return [], False
    if any(str(r.get("entrypoint")).startswith("sdk-") for r in turns):
        return [], True  # started by a script (`claude -p`), so nobody typed it
    # Newer versions label who sent each message. Only trust unlabelled ones in files without labels.
    labelled = any(isinstance(r.get("origin"), dict) for r in turns)
    launch = next((r["cwd"] for r in records if r.get("cwd")), "")
    start = next((r["timestamp"] for r in records if r.get("timestamp")), "")
    found, said, tools, interrupted = [], "", [], False

    def add(rec, uid, text, before=None, how="message"):
        found.append(message("claude-code", uid, rec.get("timestamp") or start, rec.get("sessionId") or path.stem, start,
                             text, before or context(said, tools), rec.get("cwd") or launch, launch, how, interrupted))

    for rec in records:
        if rec.get("isSidechain") or rec.get("isMeta") or rec.get("isCompactSummary"):
            continue
        kind = rec.get("type")
        if kind == "assistant":
            for b in rec["message"]["content"] if isinstance(rec["message"]["content"], list) else []:
                if b.get("type") == "text" and b.get("text", "").strip():
                    said = b["text"]
                elif b.get("type") == "tool_use":
                    tools.append(describe_tool(b))
        elif kind == "attachment":
            a = rec.get("attachment") or {}
            if (a.get("type") == "queued_command" and a.get("commandMode") == "prompt" and not a.get("isMeta")
                    and (a.get("origin") or {}).get("kind") == "human"):
                text = typed_text(a.get("prompt"))
                if has_words(text):
                    add(rec, a.get("source_uuid") or rec.get("uuid"), text, how="sent while working")
        elif kind == "user":
            content = rec["message"]["content"]
            result = rec.get("toolUseResult")
            is_tool = "toolUseResult" in rec or (isinstance(content, list) and any(
                isinstance(b, dict) and b.get("type") == "tool_result" for b in content))
            if is_tool:
                if isinstance(result, dict) and isinstance(result.get("answers"), dict):
                    for i, (question, text) in enumerate(answers(result)):
                        add(rec, "%s#%d" % (rec["uuid"], i), text,
                            context(question, []), "answer to a question")
                text = rejection(content)
                if has_words(text):
                    add(rec, rec["uuid"], text, how="declined a tool call")
                continue
            raw = content if isinstance(content, str) else " ".join(
                b.get("text", "") for b in content if isinstance(b, dict))
            if raw.startswith("[Request interrupted by user"):
                interrupted = True
                continue
            if labelled and (rec.get("origin") or {}).get("kind") != "human":
                continue
            text = typed_text(content)
            if has_words(text):
                add(rec, rec["uuid"], text)
            said, tools, interrupted = "", [], False
    return found, True


# --- Codex -----------------------------------------------------------------------------------------------

CODEX_HEADER = re.compile(r"\s*# (?:Files|Applications) mentioned by the user:.*?^## My request[^\n]*\n", re.S | re.M)


def read_codex(path):
    records = read_jsonl(path)
    payloads = [(r, r["payload"]) for r in records if isinstance(r.get("payload"), dict)]
    meta = next((p for r, p in payloads if r.get("type") == "session_meta"), None)
    if meta is None:
        return [], False
    if meta.get("thread_source", "user") != "user" or not isinstance(meta.get("source"), str):
        return [], True  # a subagent or automation, not the user
    items = [(r, p["item"]) for r, p in payloads if p.get("type") == "item_completed" and isinstance(p.get("item"), dict)]
    if not items and any(p.get("role") == "user" for _, p in payloads):
        return [], False  # another version's layout
    # Chats without a project get a folder named after their first message. That is not a project, and may be private.
    launch = re.sub(r"([\\/]Documents[\\/]Codex)[\\/]\d{4}-\d\d-\d\d[\\/].*", r"\1", meta.get("cwd") or "")
    session = meta.get("id") or path.name.split(".")[0]
    start = meta.get("timestamp") or records[0].get("timestamp")
    found, said, tools = [], "", []
    for rec, item in items:
        kind = item.get("type")
        text = "\n".join(c.get("text") or "" for c in item.get("content") or [] if isinstance(c, dict))
        if kind == "AgentMessage":
            said = text or said
        elif kind == "CommandExecution":
            tools.append(describe_tool({"name": "Command", "input": {"command": (item.get("command") or [""])[-1]}}))
        elif kind == "McpToolCall":
            tools.append("%s: %s" % (item.get("server"), item.get("tool")))
        elif kind == "UserMessage":
            text = typed_text(CODEX_HEADER.sub("", text, count=1))
            if has_words(text):
                found.append(message("codex", item.get("id"), rec.get("timestamp"), session, start, text,
                                     context(said, tools), launch, launch))
            said, tools = "", []
    return found, True


# --- Chat exports: Claude and ChatGPT ----------------------------------------------------------------------

def export_files(path):
    """The conversation lists in an export: a .zip, an unpacked folder, or a single .json file."""
    def wanted(name):
        return re.fullmatch(r"conversations([-_]\d+)?\.json", name.rsplit("/", 1)[-1])
    if path.is_dir():
        for p in sorted(path.rglob("*.json")):
            if wanted(p.name):
                yield json.loads(p.read_text(encoding="utf-8-sig"))
    elif zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:  # read in memory, never unpacked to disk
            for name in sorted(z.namelist()):
                if wanted(name):
                    yield json.loads(z.read(name).decode("utf-8"))
    else:
        text = path.read_text(encoding="utf-8-sig")
        yield [json.loads(line) for line in text.splitlines() if line.strip()] if path.suffix == ".jsonl" \
            else json.loads(text)


def read_export(path):
    found, recognised = [], False
    for conversations in export_files(path):
        if isinstance(conversations, dict) or (conversations and all(is_message(m) for m in conversations)):
            conversations = [conversations]  # a single chat
        for c in conversations if isinstance(conversations, list) else []:
            if isinstance(c, list):
                c = {"messages": c}
            if not isinstance(c, dict):
                continue
            if isinstance(c.get("chat_messages"), list) and c.get("uuid"):
                recognised = True
                found += claude_chat(c)
            elif isinstance(c.get("mapping"), dict):
                recognised = True
                found += chatgpt(c)
            elif isinstance(c.get("messages"), list) and any(is_message(m) for m in c["messages"]):
                recognised = True
                found += other_chat(c)
    return found, recognised


def is_message(m):
    return isinstance(m, dict) and isinstance(m.get("role"), str) and isinstance(m.get("content"), (str, list))


def other_chat(c):
    """The plain role-and-content shape that many AI apps and exporters use."""
    def when(x):
        return next((x[k] for k in ("created_at", "create_time", "timestamp", "date") if x.get(k)), "")

    def digest(*parts):
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:32]
    messages = [m for m in c["messages"] if is_message(m)]
    session = str(c.get("id") or c.get("uuid") or digest(messages[0]["content"]))
    said = ""
    for i, m in enumerate(messages):
        role = m["role"].lower()
        if role in ("assistant", "model", "ai"):
            said = typed_text(m["content"])
        elif role in ("user", "human"):
            text = typed_text(m["content"])
            if has_words(text):
                # Without ids, a message is known by its chat, place and words, so a newer export adds nothing twice.
                yield message("other-ai", str(m.get("id") or digest(session, i, text)), when(m) or when(c), session,
                              when(c) or when(m), text, context(said, []))
            said = ""


def claude_chat(c):
    # Only "text" blocks are typed. Attachments, documents and app-added blocks have other types.
    texts = {m["uuid"]: "\n".join(b.get("text") or "" for b in m.get("content") or [] if b.get("type") == "text")
             for m in c["chat_messages"]}
    for m in c["chat_messages"]:
        text = typed_text(texts[m["uuid"]]) if m.get("sender") == "human" else ""
        if has_words(text):
            yield message("claude-chat", m["uuid"], m.get("created_at"), c["uuid"], c.get("created_at"), text,
                          context(texts.get(m.get("parent_message_uuid"), ""), []))


def chatgpt(c):
    nodes = c["mapping"]

    def said(node):
        m = node.get("message") or {}
        content = m.get("content") or {}
        if content.get("content_type") not in ("text", "multimodal_text"):
            return (m.get("author") or {}).get("role"), ""
        return (m.get("author") or {}).get("role"), "\n".join(p for p in content.get("parts") or [] if isinstance(p, str))

    for key, node in nodes.items():
        role, text = said(node)
        hidden = ((node.get("message") or {}).get("metadata") or {}).get("is_visually_hidden_from_conversation")
        text = typed_text(text) if role == "user" and not hidden else ""
        if not has_words(text):
            continue
        before, up, steps = "", nodes.get(node.get("parent")), 0
        while up and not before and steps < 50:  # past tool steps, to the last thing ChatGPT said
            r, t = said(up)
            if r == "user":
                break
            before = t if r == "assistant" else ""
            up, steps = nodes.get(up.get("parent")), steps + 1
        yield message("chatgpt", node["message"].get("id") or key, node["message"].get("create_time") or c.get("create_time"),
                      c.get("conversation_id") or c.get("id"), c.get("create_time"), text, context(before, []))
