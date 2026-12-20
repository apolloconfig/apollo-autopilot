"""Reconcile repositories and prepare bounded, read-only Skill inputs."""

import json
import re
import statistics
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

from .model import (
    BUCKETS,
    Guard,
    SHA,
    add,
    canonical,
    digest,
    now,
    require,
    safe_text,
    save,
    timestamp,
    url,
)
from .skills import SKILL_COMMIT, SKILLS, reference
from .health import health_alerts


def run_scan(
    store, client, name, *, days=35, discussions=False, export=None, full=False, clock=now
):
    resource = "scan/" + name
    at = clock()
    fence = store.acquire(resource, client.login, at, 1800)
    try:
        previous = store.one("SELECT * FROM repositories WHERE repo=?", name)
        if (
            previous
            and previous["metadata"]
            and discussions
            and not json.loads(previous["metadata"])["discussions"]
        ):
            full = True
        snap = client.capture(
            name, at, None if full else store.watermark(name), days, discussions
        )
        store.check_lease(resource, fence, clock())
        if export:
            save(Path(export) / (name.replace("/", "--") + ".json"), canonical(snap))
        return {"repo": name, "seen": len(snap["items"]), "changed": store.apply(snap)}
    except (Guard, subprocess.SubprocessError, OSError, KeyError, TypeError, ValueError) as e:
        reason = str(e) if isinstance(e, Guard) else type(e).__name__
        store.failed(name, at, reason)
        return {"repo": name, "error": reason}
    finally:
        store.release(resource, fence)


def packet(row, skill_commit=SKILL_COMMIT):
    """A work request is evidence for another worker, never a capability."""
    item = json.loads(row["data"])
    worker = row["worker"]
    handoff = {
        "schema": 1,
        "task": row["item"],
        "revision": row["revision"],
        "action": worker,
        "capabilities": [],
        "skill": reference(SKILLS[worker], skill_commit),
        "reason": row["reason"],
        "source": url(item),
        "input": {k: item[k] for k in ("updated", "thread_digest", "comment_count")},
    }
    if item["kind"] == "pr":
        handoff["input"].update(
            {
                k: item[k]
                for k in (
                    "base",
                    "head",
                    "base_oid",
                    "merge_oid",
                    "checks",
                    "unresolved",
                    "review_digest",
                    "source",
                )
            }
        )
        handoff["branch_writer"] = "none"
        handoff["recheck"] = [
            "head",
            "base",
            "active reviews",
            "open threads",
            "required checks",
            "CLA",
        ]
    elif item["kind"] == "issue":
        handoff["input"].update({k: item[k] for k in ("assigned", "claim_signal", "linked")})
        handoff["recheck"] = [
            "prior replies",
            "platform and version",
            "minimal reproduction",
            "expected vs observed",
            "claim or existing PR",
            "acceptance tests",
        ]
    else:
        handoff["recheck"] = ["accepted answer", "recent replies", "related issues"]
    if worker in ("track", "verify", "follow_up"):
        handoff["recheck"] = [
            "merge commit",
            "tag ancestry",
            "downloadable artifacts",
            "consumer acceptance",
            "original question",
        ]
    return handoff


def prepare(store, at=None, *, skill_commit=SKILL_COMMIT):
    """A restart can pick up unfinished local work. Never execute remote content."""
    count = 0
    for row in store.rows():
        if row["error"] or row["worker"] not in SKILLS:
            continue
        if store.one(
            "SELECT 1 FROM findings WHERE item=? AND fingerprint=? AND worker=?",
            row["item"],
            row["revision"],
            row["worker"],
        ):
            continue
        resource = "prepare/" + row["item"]
        try:
            stamp = at or now()
            store.valid_task(row["item"], row["worker"], stamp)
            fence = store.acquire(resource, "prepare", stamp)
        except Guard:
            continue
        try:
            count += store.finish(row, packet(row, skill_commit), resource, fence, at or now())
        finally:
            store.release(resource, fence)
    return count


def handoffs(store):
    return [
        json.loads(r[0])
        for r in store.con.execute(
            """
      SELECT f.result FROM findings f JOIN tasks t ON t.item=f.item AND t.revision=f.fingerprint
      JOIN repositories r ON r.repo=t.repo WHERE r.error IS NULL AND f.worker=t.worker
      AND NOT EXISTS(SELECT 1 FROM pauses p WHERE p.scope IN ('*',t.repo,t.item,t.worker))
      ORDER BY t.item"""
        )
    ]


def buckets(store):
    result = {k: [] for k in BUCKETS}
    for row in store.rows():
        if row["error"] or row["worker"] == "private":
            continue
        item = json.loads(row["data"])
        result[row["bucket"]].append(
            {
                "id": row["item"],
                "url": url(item),
                "title": item["title"],
                "updated": item["updated"],
                "reason": row["reason"],
                "worker": row["worker"],
                "revision": row["revision"],
                "head": item.get("head"),
                "branch": item.get("base"),
            }
        )
    for group in result.values():
        group.sort(key=lambda i: i["updated"], reverse=True)
    result["failed"] = [
        dict(r)
        for r in store.con.execute(
            "SELECT repo,error,watermark,attempted FROM repositories WHERE error IS NOT NULL ORDER BY repo"
        )
    ]
    return result


def markdown(store):
    groups = buckets(store)
    lines = ["# Apollo maintenance queue", "", "Read-only. Verify decisions in GitHub.", ""]
    for group in ("decision", "failed", "release", "development", "waiting", "resolved"):
        lines.extend([f"## {group.title()} ({len(groups[group])})", ""])
        for i in groups[group]:
            if group == "failed":
                lines.append(
                    f"- {i['repo']} · {safe_text(i['error'])} · previous scan {i['watermark']}"
                )
            else:
                ref = f" ({i['head'][:10]})" if i["head"] else ""
                lines.append(
                    f"- [{i['id']}]({i['url']}){ref} {safe_text(i['title'])} · {safe_text(i['reason'],240)}"
                )
        lines.append("")
    return "\n".join(lines)


def decision_digest(store):
    groups = buckets(store)
    # No community-authored strings enter the notification channel.
    notices = []
    failures = defaultdict(list)
    for r in groups["decision"]:
        if r["worker"] == "ops":
            failures[r["id"].split(":")[0]].append(r["url"])
        else:
            notices.append(
                {
                    "url": r["url"],
                    "head": r["head"],
                    "action": r["worker"],
                    "revision": r["revision"],
                }
            )
    for repo, urls in sorted(failures.items()):
        notices.append({"repo": repo, "action": "check_workflows", "evidence": sorted(urls)})
    for r in health_alerts(store):
        source = r["selector"].rsplit("/", 1)[0]
        match = next(
            (
                n
                for n in notices
                if n.get("repo") == source and n["action"] == "check_workflows"
            ),
            None,
        )
        if match:
            match.setdefault("signals", []).append(r)
        else:
            notices.append({"repo": source, "action": "check_workflows", "signals": [r]})
    notices.extend({"repo": r["repo"], "action": "recover_scan"} for r in groups["failed"])
    notices.extend(
        {"url": r["url"], "action": "check_delivery", "revision": r["revision"]}
        for r in groups["release"]
        if r["worker"] == "follow_up"
    )
    notices.sort(key=canonical)
    return {"schema": 1, "key": digest(notices), "notices": notices}


def ancestry(store, repo, checkout):
    """Verify inclusion using full local Git history and immutable GitHub object IDs."""

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(checkout), *args], text=True, capture_output=True, timeout=40
        )

    check = git("rev-parse", "--is-shallow-repository")
    require(check.returncode == 0 and check.stdout.strip() == "false", "need full history")
    remote = git("remote", "get-url", "origin").stdout.strip().removesuffix(".git")
    require(
        remote in ("https://github.com/" + repo, "git@github.com:" + repo), "origin mismatch"
    )
    row = store.one("SELECT metadata,error FROM repositories WHERE repo=?", repo)
    require(row and not row["error"], "no current scan")
    tags = json.loads(row["metadata"])["releases"]
    verified = []
    for t in tags:
        require(SHA.fullmatch(t["oid"]), "bad tag commit")
        if not re.fullmatch(r"v?\d+\.\d+\.\d+", t["tag"]):
            continue
        ref = git("rev-parse", "--verify", "refs/tags/" + t["tag"] + "^{commit}")
        if ref.returncode == 0 and ref.stdout.strip() == t["oid"]:
            verified.append(t)
    result = []
    for r in store.rows(repo):
        item = json.loads(r["data"])
        if item.get("private") or item["state"] != "MERGED":
            continue
        record = {
            "item": r["item"],
            "merge": item["merge_oid"],
            "base": item["base"],
            "tag": None,
            "state": "no later stable release observed",
        }
        for t in sorted(tags, key=lambda x: x["published"]):
            if t["published"] < item["merged_at"]:
                continue
            record["state"] = "inclusion unverified"
            if t not in verified or not SHA.fullmatch(item["merge_oid"] or ""):
                continue
            match = git("merge-base", "--is-ancestor", item["merge_oid"], t["oid"])
            if match.returncode == 0:
                record.update(
                    state="included, verify artifacts and acceptance",
                    tag=t["tag"],
                    tag_oid=t["oid"],
                )
                break
        result.append(record)
    return result


def weekly(store, at):
    cutoff = add(at, days=-7)
    stale = []
    candidates = defaultdict(list)
    unanswered = []
    response = []
    active = 0
    merged = 0
    roles = Counter()
    for row in store.rows():
        if row["error"] or row["worker"] == "private":
            continue
        i = json.loads(row["data"])
        if i["updated"] >= cutoff:
            active += 1
            roles[row["worker"]] += 1
        if i.get("merged_at") and i["merged_at"] >= cutoff:
            merged += 1
        partial = i["partial_comments"] or i.get("partial_reviews", False)
        if i["created"] >= cutoff and i["first_response"] and not partial:
            response.append(
                round(
                    (timestamp(i["first_response"]) - timestamp(i["created"])).total_seconds()
                    / 3600,
                    2,
                )
            )
        if i["state"] != "OPEN" or i.get("answered"):
            continue
        if i["updated"] < cutoff:
            stale.append(url(i))
        if (
            not i["first_response"]
            and not partial
            and i["created"] < cutoff
            and not i["machine"]
        ):
            if i["kind"] != "pr" or (
                not i["draft"] and not i["approvals"] and not i["unresolved"]
            ):
                unanswered.append(url(i))
        if i["kind"] != "pr":
            subject = re.sub(r"[\W_]+", "", i["title"].casefold())
            if len(subject) >= 8:
                candidates[subject].append(url(i))
    return {
        "since": cutoff,
        "through": at,
        "active": active,
        "merged": merged,
        "roles": dict(roles),
        "stale": stale,
        "check_unanswered": unanswered,
        "duplicate_title_candidates": [a for a in candidates.values() if len(a) > 1],
        "first_observed_human_reply_hours_median": statistics.median(response)
        if response
        else None,
        "first_reply_sample": len(response),
        "failed": buckets(store)["failed"],
        "operator_minutes": None,
        "cost": None,
    }
