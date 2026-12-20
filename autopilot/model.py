"""Public evidence is data. Only the local policy can grant capabilities."""

import hashlib
import json
import os
import re
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

BUCKETS = ("resolved", "waiting", "development", "release", "decision", "failed")
KIND = ("issue", "pr", "discussion")
NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}")
SHA = re.compile(r"[a-f0-9]{40}")


class Guard(ValueError):
    """Stop the current operation without retrying a possible remote effect."""


def require(valid, message):
    if not valid:
        raise Guard(message)


def repo_name(name):
    parts = name.split("/")
    require(
        len(parts) == 2
        and NAME.fullmatch(parts[0])
        and (NAME.fullmatch(parts[1]) or parts[1] == ".github"),
        "bad repository",
    )
    require("ghsa-" not in name.lower(), "security work uses a separate private process")
    return name


def canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def timestamp(value):
    dt = datetime.fromisoformat(value)
    require(dt.tzinfo is not None, "expected timestamp with timezone")
    return dt.astimezone(UTC)


def iso(dt):
    return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def now():
    return iso(datetime.now(UTC))


def add(at, **delta):
    return iso(timestamp(at) + timedelta(**delta))


def save(path, data):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def item_id(repo, kind, number):
    require(
        kind in KIND
        and isinstance(number, int)
        and not isinstance(number, bool)
        and number > 0,
        "invalid object",
    )
    return f"{repo_name(repo)}:{kind}:{number}"


def url(item):
    section = {"issue": "issues", "pr": "pull", "discussion": "discussions"}[item["kind"]]
    item_id(item["repo"], item["kind"], item["number"])
    return f"https://github.com/{item['repo']}/{section}/{item['number']}"


def safe_text(s, limit=130):
    # Escape Markdown syntax and strip controls from community-authored titles.
    s = "".join(ch if ch.isprintable() else " " for ch in s)
    return re.sub(r"([\\@<>\[\]()*_#|~\x60!])", r"\\\1", " ".join(s.split())[:limit])
