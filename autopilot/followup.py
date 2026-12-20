"""Targeted, read-only follow-up without changing a repository scan watermark."""

import re
from contextlib import closing

from .github import FIELDS, META, normalize, nodes, machine, responder
from .model import SHA, digest, item_id, now, require, url
from .skills import SKILL_COMMIT, SKILLS
from .store import Store
from .worker import packet


def hints(node, bot, roster=None):
    """Point a human or Skill to likely gaps. Never generate a reply from a keyword."""
    pieces = [node.get("body", "")]
    pieces.extend(
        c["body"]
        for c in nodes(node["comments"])
        if not machine(c, bot) and not responder(c, roster)
    )
    text = "\n".join(pieces)
    checks = {
        "version": r"\b[vV]?[0-9]+\.[0-9]+(?:\.[0-9]+)?\b",
        "reproduction": r"复现步骤|重现步骤|重现方法|steps to reproduce|reproducer|reproduction",
        "expected": r"预期|期望|expected (?:result|behavior|behaviour)",
        "observed": r"实际|报错|异常|actual (?:result|behavior|behaviour)|exception|error",
    }
    return {
        key: "signal_present" if re.search(pattern, text, re.I) else "check_context"
        for key, pattern in checks.items()
    }


def inspect_item(client, repo, kind, number, expected_head=None, *, skill_commit=SKILL_COMMIT):
    """Read identifiers from a trusted caller. Ignore webhook bodies and authorization claims."""
    key = item_id(repo, kind, number)
    if expected_head is not None:
        require(kind == "pr" and SHA.fullmatch(expected_head), "invalid expected head")
    field = {"pr": "pullRequest", "issue": "issue", "discussion": "discussion"}[kind]
    data = client._query(repo, META + f" item:{field}(number:{number}){{body {FIELDS[kind]}}}")
    require(
        not any(data[k] for k in ("isArchived", "isDisabled", "isFork")), "inactive repository"
    )
    node = data.get("item")
    require(node and node["number"] == number and data["defaultBranchRef"], "missing target")
    roster = client.responders.get(repo)
    item = normalize(repo, kind, node, client.bot, roster)
    require(not item.get("private"), "handle sensitive work privately")
    if expected_head is not None:
        require(expected_head == item["head"], "head changed, discard the event")
    related = []
    for ref in item.get("linked", []):
        fields = f"nameWithOwner visibility pr:pullRequest(number:{ref}){{{FIELDS['pr']}}}"
        linked = client._query(repo, fields).get("pr")
        if linked:
            pr = normalize(repo, "pr", linked, client.bot, roster)
            if not pr.get("private"):
                related.append(pr)
    branch = data["defaultBranchRef"]
    snapshot = {
        "repo": repo,
        "schema": 1,
        "at": now(),
        "branch": branch["name"],
        "oid": branch["target"]["oid"],
        "discussions": kind == "discussion",
        "releases": client.stable_releases(data),
        "items": [item, *related],
    }
    with closing(Store(":memory:")) as s:
        s.apply(snapshot)
        row = next(r for r in s.rows() if r["item"] == key)
    result = {
        "schema": 1,
        "source": url(item),
        "observed": snapshot["at"],
        "queue": row["bucket"],
        "worker": row["worker"],
        "reason": row["reason"],
        "revision": row["revision"],
        "capabilities": [],
        "related": [
            {"url": url(r), "state": r["state"], "merge": r.get("merge_oid")} for r in related
        ],
    }
    if row["worker"] in SKILLS:
        result["handoff"] = packet(row, skill_commit)
    if kind == "issue" and row["worker"] in ("qualify", "diagnose", "triage"):
        result["context_hints"] = hints(node, client.bot, roster)
    if row["worker"] in ("track", "verify", "follow_up"):
        result["recent_stable_tags"] = [r["tag"] for r in snapshot["releases"][:5]]
    result["evidence_key"] = digest([key, row["revision"], digest(node.get("body", ""))])
    return result
