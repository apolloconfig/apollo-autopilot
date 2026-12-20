"""Replay facts one at a time. Each assertion sees only the past and present."""

from .model import add, digest, item_id, load, require
from .store import Store
from .worker import prepare


def delivery(rows):
    """One case can have several required PRs and target branches."""
    if any(r["acceptance"] == "failed" for r in rows.values()):
        return "acceptance_failed"
    if any(r["claimed"] and not r["merge"] for r in rows.values()):
        return "assist_contributor"
    if any(not r["merge"] for r in rows.values()):
        return "in_progress"
    if any(r["question"] and not r["artifact"] for r in rows.values()):
        return "follow_up"
    if any(not r["artifact"] for r in rows.values()):
        return "await_release"
    if any(r["acceptance"] != "passed" for r in rows.values()):
        return "await_acceptance"
    return "delivered"


def replay(path):
    case = load(path)
    rows = {}
    output = []
    for event in case["events"]:
        action = event["type"]
        key = event["target"]
        if action == "open":
            require(key not in rows, "duplicate target")
            rows[key] = dict(
                claimed=False, merge=None, artifact=None, acceptance=None, question=False
            )
        r = rows[key]
        if action == "claim":
            r["claimed"] = True
        elif action == "merged":
            r.update(merge=event["commit"], artifact=None, acceptance=None)
        elif action == "question":
            r["question"] = True
        elif action == "artifact":
            require(
                r["merge"]
                and event["commit"] == r["merge"]
                and event["verified"] is True
                and event.get("proof"),
                "wrong artifact",
            )
            r["artifact"] = event["proof"]
        elif action == "acceptance":
            require(
                event["result"] in ("failed", "passed")
                and r["merge"] == event["commit"]
                and event.get("proof"),
                "wrong acceptance",
            )
            r["acceptance"] = event["result"]
        else:
            require(action in ("open", "environment_failure"), "invalid event")
        state = delivery(rows)
        require(
            state == event["expect"],
            f"unexpected outcome for {case['case']} at {len(output)+1}",
        )
        output.append(state)
    return {"case": case["case"], "timeline": output, "targets": list(rows)}


def drill():
    """Two synthetic scans per day. No clock waits, writes to GitHub or messages."""
    start = "2025-01-01T02:00:00Z"
    s = Store(":memory:")
    repo = "example/demo"
    items = []
    changes = work = 0
    for day in range(14):
        at = add(start, days=day)
        if not day:
            items.append(example(repo, 1, at, True))
        items.append(example(repo, day + 2, at, False))
        for hours in (0, 8):
            tick = add(at, hours=hours)
            snap = {
                "schema": 1,
                "at": tick,
                "repo": repo,
                "branch": "main",
                "oid": "a" * 40,
                "releases": [],
                "discussions": False,
                "items": items,
            }
            changes += s.apply(snap)
            work += prepare(s, tick)
            require(s.apply(snap) == 0 and prepare(s, tick) == 0, "duplicate work")
    pending = s.one("SELECT count(*) FROM tasks WHERE bucket='decision'")[0]
    effects = s.one("SELECT count(*) FROM effects")[0]
    s.close()
    require((changes, work, pending, effects) == (15, 14, 1, 0), "unexpected drill outcome")
    return {
        "days": 14,
        "ticks": 28,
        "repeated_ticks": 28,
        "handoffs": work,
        "pending": pending,
        "external_operations": effects,
    }


def example(repo, number, at, machine):
    return {
        "id": item_id(repo, "issue", number),
        "kind": "issue",
        "repo": repo,
        "number": number,
        "title": "[agentics] workflow failed" if machine else f"Example question {number}",
        "state": "OPEN",
        "created": at,
        "updated": at,
        "assigned": False,
        "linked": [],
        "claim_signal": False,
        "partial_links": False,
        "partial_comments": False,
        "needs_information": False,
        "labels": [],
        "last_human": None,
        "last_by_staff": False,
        "machine": machine,
        "comment_count": 1,
        "first_response": None,
        "thread_digest": digest(number),
    }
