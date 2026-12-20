"""Conservative routing. A recommendation never authorizes a write."""

from .model import add

# Known baselines only. Re-read live protections in GitHub before making a decision.
COMMON = {"license", "CLAssistant", "code-style-check"}
REQUIRED = {
    ("apolloconfig/apollo", "master"): COMMON | {"build (17)", "build (21)"},
    ("apolloconfig/apollo-java", "main"): COMMON
    | {
        "compat-api",
        "compat-spring-boot-spring-boot-2.7-jdk8",
        "compat-spring-boot-spring-boot-3.3-jdk17",
        "compat-spring-boot-spring-boot-4.0-jdk17",
        "compat-spring-spring-3.1.1-jdk8",
        "compat-spring-spring-6.1-jdk17",
        "compile-matrix (8)",
        "compile-matrix (11)",
        "compile-matrix (17)",
        "unit-integration-pr",
    },
}


def blockers(p, meta):
    reasons = []
    if p["draft"]:
        reasons.append("draft")
    if not p.get("source"):
        reasons.append("source unavailable")
    if p["base"] == meta["branch"] and p["base_oid"] != meta["oid"]:
        reasons.append("base changed")
    if p["mergeable"] != "MERGEABLE" or p["merge_state"] in (
        "DIRTY",
        "BEHIND",
        "UNKNOWN",
        "UNSTABLE",
        "DRAFT",
    ):
        reasons.append("merge state " + p["merge_state"])
    if p["requested"] or p["decision"] == "CHANGES_REQUESTED":
        reasons.append("changes requested")
    if p["unresolved"]:
        reasons.append("unresolved threads")
    if p["partial_checks"] or p["partial_reviews"]:
        reasons.append("incomplete review data")
    if p["rollup"] != "SUCCESS" or p["checked_head"] != p["head"]:
        reasons.append("CI missing, stale or failing")
    required = REQUIRED.get((p["repo"], p["base"]))
    if not required:
        reasons.append("check policy unknown")
    for name in sorted(required or ()):
        actual = [(app, result) for context, app, result in p["checks"] if context == name]
        if actual != [("github-actions", "SUCCESS")]:
            reasons.append("verify " + name)
    return reasons


def classify(i, meta, at, related=()):
    """Return a queue, a worker and a reason. No natural-language authority."""
    if i.get("private"):
        return "waiting", "private", "refer to the project security process"
    if (
        i["kind"] == "issue"
        and i["state"] == "OPEN"
        and i["machine"]
        and i["title"].lower().startswith("[agentics]")
    ):
        return "decision", "ops", "check the failing workflow before resuming automated replies"
    if i["kind"] == "discussion":
        if i["state"] == "CLOSED" or i["answered"]:
            return "resolved", "archive", "answered or closed"
        if i["last_by_staff"]:
            return "waiting", "wait", "maintainer responded"
        return "development", "diagnose", "unanswered discussion"
    if i["kind"] == "pr":
        if i["state"] == "MERGED":
            if i["title"].casefold().startswith("prepare apollo ") and i["title"].endswith(
                "-SNAPSHOT"
            ):
                return "resolved", "archive", "development version update, no release claim"
            if i.get("delivery_verified"):
                return "resolved", "archive", "delivery evidence recorded"
            if i.get("included"):
                return "release", "verify", "check published assets and consumer acceptance"
            if any(r["published"] >= i["merged_at"] for r in meta["releases"]):
                return "release", "verify", "check tag ancestry and artifacts"
            return "release", "track", "merged, no later stable release observed"
        if i["state"] == "CLOSED":
            if followup(i):
                return "development", "diagnose", "new reply after closure"
            return "resolved", "archive", "closed without merge"
        blocks = blockers(i, meta)
        if blocks:
            return "waiting", "steward", ", ".join(blocks)
        if i["decision"] == "APPROVED" and not i["approvals"]:
            return "waiting", "steward", "no observed human approval on current head"
        # BLOCKED may mean a missing approval or an additional rule.
        if i["merge_state"] == "BLOCKED" and i["decision"] != "REVIEW_REQUIRED":
            return "waiting", "steward", "check branch rules"
        return "decision", "review", "review current head in GitHub, approval may trigger merge"
    if i["state"] == "CLOSED":
        if followup(i):
            if not i.get("question"):
                if i.get("acknowledgment"):
                    return (
                        "resolved",
                        "archive",
                        "post-close acknowledgment, no question detected",
                    )
                return "development", "diagnose", "screen new comment after closure"
            if any(
                not p.get("private")
                and p["state"] == "MERGED"
                and not p.get("delivery_verified")
                for p in related
            ):
                return (
                    "release",
                    "follow_up",
                    "replied after closure, verify delivery before answering",
                )
            return "development", "diagnose", "new reply after closure"
        return "resolved", "archive", "closed, no later question observed"
    if i["assigned"] or i["linked"] or i["claim_signal"] or related:
        return "waiting", "assist", "check contributor ownership or linked PR before coding"
    if i["partial_links"] or i["partial_comments"]:
        return "development", "diagnose", "read complete history before taking ownership"
    if i["needs_information"]:
        return "waiting", "wait", "awaiting requested details"
    if i["last_by_staff"]:
        return "waiting", "wait", "check last exchange"
    if "bug" in i["labels"]:
        return "development", "qualify", "verify reproduction, scope and acceptance criteria"
    if {"enhancement", "feature request", "feature"} & set(i["labels"]):
        return "development", "scope", "prepare proposal for maintainer review"
    if i["last_human"] and not i["last_by_staff"]:
        return "development", "diagnose", "revisit contributor evidence"
    if i["created"] > add(at, hours=-12) and not i["comment_count"]:
        return "waiting", "triage", "give event-driven triage time to run"
    return "development", "diagnose", "check for missing triage or unanswered report"


def followup(i):
    return (i.get("last_human") or "") > (i.get("closed") or "") and not i["last_by_staff"]
