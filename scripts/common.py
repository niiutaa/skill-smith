"""Shared helpers: locations, redaction, private file writes. Standard library only."""
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path


for _stream in (sys.stdout, sys.stderr):  # Windows consoles often cannot print every language otherwise
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


def config_dir():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def projects_dir():
    return Path(os.environ.get("SKILL_SMITH_PROJECTS") or config_dir() / "projects")


def codex_dir():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def data_dir():
    return Path(os.environ.get("SKILL_SMITH_DATA") or config_dir() / "skill-smith")


def now():
    """UTC, in the transcripts' own format, so timestamps compare as strings."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


# Order matters: whole blocks and labelled secrets go before the generic shapes.
_REDACTIONS = [
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)),
    ("masked", re.compile(r"<\\?<[A-Z][A-Z_]*_\d+>\\?>")),
    ("url-credentials", re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)")),
    ("key", re.compile(
        r"\b(?:sk|pk|rk)[-_][A-Za-z0-9_-]{12,}|\bgh[pousr]_[A-Za-z0-9]{16,}|\bgithub_pat_\w{16,}"
        r"|\bglpat-[\w-]{12,}|\bnpm_[A-Za-z0-9]{20,}|\bxox[a-z]-[\w-]{8,}|\b(?:AKIA|ASIA)[A-Z0-9]{12,}"
        r"|\bAIza[\w-]{20,}|\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*")),
    ("secret", re.compile(
        r"(?i)\b(?:bearer\s+|(?:[\w-]*(?:password|passwd|passphrase|secret|api[_ -]?key|access[_ -]?key|token))"
        r"[\"']?\s*(?:[:=]|\bis\b)\s*)[\"']?(?!\[REDACTED)[^\s\"',;]{6,}"
        r"|\b(?:пароль|парол[яею]|пин-?код|секрет|токен|ключ)\s*(?:[:=—–-]|это\b)\s*[\"'«]?(?!\[REDACTED)[^\s\"'»,;]{4,}")),
    ("id-number", re.compile(
        r"(?i)\b(?:паспорт\w*|серия|снилс|инн|passport)\b[^\d\n]{0,20}\d(?:[ -]?\d){5,13}\b")),
    ("email", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("iban", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?\b")),
    ("number", re.compile(  # any long number that is called a card, an account or an id
        r"(?i)\b(?:cards?|account|карт\w*|сч[её]т\w*)\b[^\d\n]{0,20}\d(?:[ -]?\d){7,}")),
    ("card", re.compile(r"(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])")),
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("phone", re.compile(r"\+\d[\d ().-]{7,}\d|(?<![\w-])8[ -]?\(?\d{3}\)?(?:[ -]?\d){7}(?![\w-])|\(?\b\d{3}\)?[ .-]\d{3}[ .-]\d{4}\b")),
    ("ip", re.compile(r"\b(?!127\.0\.0\.1\b|0\.0\.0\.0\b)(?:\d{1,3}\.){3}\d{1,3}\b")),
    ("token", re.compile(r"\b(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[a-z])(?=[A-Za-z0-9_-]*[A-Z])[A-Za-z0-9_-]{28,}\b")),
    ("token", re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{32,}\b")),
]
_USER_PATH = re.compile(r"(?:/Users|/home)/[^/\s\"'`]+|[A-Z]:\\Users\\[^\\\s\"'`]+")


def redact(text):
    """Replace secrets and personal data that have a recognisable shape."""
    for kind, pattern in _REDACTIONS:
        text = pattern.sub("[REDACTED:%s]" % kind, text)
    return _USER_PATH.sub("~", text)


def has_secret(text):
    return any(p.search(text) for _, p in _REDACTIONS) or "[REDACTED" in text


def squash(text):
    return re.sub(r"\s+", " ", text).strip()


def ensure_private_dir(path):
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def read_input(path):
    """JSON written by the assistant or the user. Some Windows tools start files with a byte order mark."""
    return json.loads(Path(path).expanduser().read_text(encoding="utf-8-sig"))


def write_json(path, value):
    """Atomic, owner-only. (On Windows the user's own profile folder is what keeps it private.)"""
    ensure_private_dir(path.parent)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(value, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)
