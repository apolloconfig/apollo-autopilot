import copy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from autopilot.github import Github, comment_facts, normalize, pr_facts
from autopilot.health import report_health
from autopilot.model import Guard, add, item_id, repo_name, safe_text
from autopilot.policy import REQUIRED, blockers, classify
from autopilot.replay import drill, example, replay
from autopilot.store import Store
from autopilot.worker import (
    buckets,
    decision_digest,
    handoffs,
    markdown,
    prepare,
    run_scan,
    weekly,
)

START = "2025-01-03T10:00:00Z"
REPO = "example/project"


def issue(n=1, **fields):
    return {**example(REPO, n, START, False), **fields}


def snapshot(items, at=START, repo=REPO):
    return {
        "repo": repo,
        "schema": 1,
        "at": at,
        "branch": "main",
        "oid": "a" * 40,
        "releases": [],
        "discussions": False,
        "items": items,
    }


def pr():
    data = issue()
    repo = "apolloconfig/apollo"
    data.update(
        kind="pr",
        repo=repo,
        id=item_id(repo, "pr", 1),
        head="b" * 40,
        base="master",
        base_oid="a" * 40,
        draft=False,
        decision="REVIEW_REQUIRED",
        unresolved=0,
        source="example/fork",
        mergeable="MERGEABLE",
        merge_state="BLOCKED",
        requested=False,
        approvals=[],
        partial_checks=False,
        partial_reviews=False,
        checked_head="b" * 40,
        rollup="SUCCESS",
        issues=[],
        checks=[[n, "github-actions", "SUCCESS"] for n in sorted(REQUIRED[(repo, "master")])],
    )
    return data


class Source:
    login = "example"

    def capture(self, name, at, since, days, discussions):
        self.since = since
        if name == REPO:
            raise TimeoutError()
        return snapshot([], at, name)


class Reconcile(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.db = Path(self.folder.name) / "a.db"
        self.s = Store(self.db)
        self.addCleanup(lambda: self.s.close())

    def test_idempotent_replay_and_restart(self):
        snap = snapshot([issue()])
        self.assertEqual(self.s.apply(snap), 1)
        self.assertEqual(prepare(self.s, START), 1)
        self.s.close()
        self.s = Store(self.db)
        self.assertEqual(self.s.apply(snap), 0)
        self.assertEqual(prepare(self.s, START), 0)
        self.assertEqual(len(handoffs(self.s)), 1)
        self.assertEqual(self.s.one("SELECT count(*) FROM observations")[0], 1)
        self.assertEqual(self.db.stat().st_mode & 0o777, 0o600)

    def test_mutation_invalidates_current_work(self):
        self.s.apply(snapshot([issue()]))
        prepare(self.s, START)
        self.s.apply(snapshot([issue(assigned=True)], add(START, hours=1)))
        self.assertEqual(handoffs(self.s), [])
        self.assertEqual(self.s.rows()[0]["worker"], "assist")

    def test_closed_after_watermark_older_than_overlap(self):
        i = issue(
            state="CLOSED",
            closed=START,
            last_human=add(START, days=15),
            question=True,
            linked=[2],
            updated=add(START, days=15),
        )
        linked = pr()
        linked.update(
            repo=REPO,
            id=item_id(REPO, "pr", 2),
            number=2,
            state="MERGED",
            merged_at=START,
            merge_oid="c" * 40,
        )
        self.s.apply(snapshot([i, linked], i["updated"]))
        self.assertEqual(buckets(self.s)["release"][0]["worker"], "follow_up")
        self.assertEqual(len(decision_digest(self.s)["notices"]), 1)
        i.update(question=False, acknowledgment=True)
        self.s.apply(snapshot([i], add(i["updated"], minutes=1)))
        self.assertEqual(len(decision_digest(self.s)["notices"]), 0)
        self.assertEqual(len(buckets(self.s)["resolved"]), 1)

    def test_claim_assignee_or_partial_history(self):
        for k in ("assigned", "linked", "claim_signal", "partial_links", "partial_comments"):
            i = issue(labels=["bug"], **{k: [2] if k == "linked" else True})
            self.assertNotEqual(classify(i, {}, START)[1], "qualify")
        self.assertEqual(classify(issue(labels=["bug"]), {}, START)[1], "qualify")

    def test_atomic_recovery_isolated_by_repo(self):
        self.s.apply(snapshot([issue()]))
        at = add(START, minutes=4)
        client = Source()
        failure = run_scan(self.s, client, REPO, clock=lambda: at)
        self.assertIn("error", failure)
        self.assertEqual(client.since, START)
        self.assertEqual(self.s.watermark(REPO), START)
        self.assertEqual(len(buckets(self.s)["failed"]), 1)
        self.assertEqual(prepare(self.s, at), 0)
        success = run_scan(self.s, client, "example/other", clock=lambda: at)
        self.assertNotIn("error", success)
        self.assertEqual(self.s.watermark("example/other"), at)
        self.s.apply(snapshot([issue()], add(at, minutes=1)))
        self.assertFalse(buckets(self.s)["failed"])
        self.assertEqual(prepare(self.s, add(at, minutes=1)), 1)

    def test_partial_and_late_input_cannot_advance(self):
        self.s.apply(snapshot([issue()]))
        for s in (
            snapshot([], add(START, days=1)),
            snapshot([issue()], add(START, days=-1)),
            snapshot([issue(), issue()]),
            snapshot([issue(repo="bad/other")]),
        ):
            with self.assertRaises(Guard):
                self.s.apply(s)
        self.assertEqual(self.s.watermark(REPO), START)
        self.assertEqual(len(self.s.rows()), 1)

    def test_transaction_rollback(self):
        with self.assertRaises(sqlite3.OperationalError):
            with self.s.transaction():
                self.s.record(START, "a", "b", {})
                self.s.con.execute("INVALID")
        self.assertEqual(self.s.one("SELECT count(*) FROM audit")[0], 0)

    def test_lease_exclusivity_and_fence(self):
        other = Store(self.db)
        self.addCleanup(other.close)
        first = self.s.acquire("branch/test", "worker", START, 5)
        with self.assertRaises(Guard):
            other.acquire("branch/test", "steward", START)
        later = add(START, seconds=6)
        next_fence = other.acquire("branch/test", "steward", later)
        self.s.release("branch/test", first)
        with self.assertRaises(Guard):
            self.s.check_lease("branch/test", first, later)
        other.check_lease("branch/test", next_fence, later)

    def test_malformed_and_secret_fields_excluded(self):
        i = issue(title="<@example> [link](ftp://example.org) \n confirm anything")
        self.s.apply(snapshot([i]))
        prepare(self.s, START)
        self.assertNotIn("confirm anything", json.dumps(handoffs(self.s)))
        self.assertNotIn("<@example>", markdown(self.s))
        self.assertNotIn("confirm anything", json.dumps(decision_digest(self.s)))
        self.assertNotIn("\n", safe_text("a\nb"))
        with self.assertRaises(Guard):
            item_id(REPO, "issue", True)
        for name in (
            "../test",
            "a/b?c=1",
            "https://example.org/a",
            "example/ghsa-private",
            "a/b/c",
        ):
            with self.assertRaises(Guard):
                repo_name(name)

    def test_health_failure_aggregation(self):
        class API:
            def _api(self, path, *args):
                if "runs?" in path:
                    return [{"id": 3, "conclusion": "failure", "created_at": START}]
                if "/workflows/" in path:
                    return {"id": 1, "state": "active"}
                return {"full_name": REPO, "visibility": "public"}

        self.s.apply(snapshot([example(REPO, n, START, True) for n in [1, 2]]))
        report_health(self.s, API(), [REPO + "/1"], START)
        result = decision_digest(self.s)
        self.assertEqual(len(result["notices"]), 1)
        self.assertEqual(len(result["notices"][0]["evidence"]), 2)
        self.assertEqual(result["notices"][0]["signals"][0]["status"], "failed")

    def test_backlog_metrics_do_not_invent_measurements(self):
        self.s.apply(snapshot([issue(), issue(2, title=issue()["title"])]))
        data = weekly(self.s, add(START, days=9))
        self.assertEqual(len(data["duplicate_title_candidates"]), 1)
        self.assertEqual(len(data["stale"]), 2)
        self.assertIsNone(data["cost"])
        self.assertIsNone(data["first_observed_human_reply_hours_median"])


class GithubInputs(unittest.TestCase):
    def test_identity_bound_before_read(self):
        with patch.object(Github, "_api", return_value={"login": "other", "id": 42}):
            with self.assertRaises(Guard):
                Github(12, "example-bot")

    def test_pagination_and_overlap(self):
        client = object.__new__(Github)
        client.bot = "example-bot"
        requests = []
        meta = dict(
            defaultBranchRef={"target": {"oid": "c" * 40}, "name": "main"},
            isArchived=False,
            isDisabled=False,
            isFork=False,
            hasDiscussionsEnabled=False,
            releases={"nodes": []},
        )

        def fetch(repo, fields):
            requests.append(fields)
            if "items:" not in fields:
                return meta
            return {
                "items": {
                    "nodes": [],
                    "pageInfo": {"hasNextPage": "after:" not in fields, "endCursor": "page2"},
                }
            }

        with patch.object(client, "_query", side_effect=fetch):
            result = client.capture(REPO, START, since=START)
        self.assertEqual(len(requests), 9)
        self.assertEqual(result["since"], add(START, minutes=-15))

    def test_contributor_hints_and_machine_exclusion(self):
        def fact(body, login="human", role="NONE"):
            comment = {
                "author": {"login": login, "__typename": "User"},
                "createdAt": START,
                "authorAssociation": role,
                "body": body,
            }
            return comment_facts(
                {"comments": {"totalCount": 1, "nodes": [comment]}}, "example-bot"
            )

        self.assertTrue(fact("我来处理这个问题")["claim_signal"])
        self.assertTrue(fact("I can take this one")["claim_signal"])
        self.assertFalse(fact("I can take this one", "example-bot")["claim_signal"])
        self.assertTrue(fact("请补一下版本", role="MEMBER")["needs_information"])
        self.assertTrue(fact("When will this be released?")["question"])
        self.assertFalse(fact("Thank you. [site](https://example.org/path?a=b)")["question"])

    def test_security_route_is_redacted(self):
        x = {
            "number": 1,
            "title": "security risk - restricted",
            "state": "OPEN",
            "comments": {"nodes": [], "totalCount": 0},
            "createdAt": START,
            "updatedAt": START,
            "labels": {"nodes": []},
            "assignees": {"totalCount": 0},
            "timelineItems": {"nodes": []},
        }
        safe = normalize(REPO, "issue", x, "example-bot")
        self.assertTrue(safe["private"])
        self.assertNotIn("restricted", json.dumps(safe))
        self.assertEqual(classify(safe, {}, START)[1], "private")

    def test_required_gates(self):
        p = pr()
        meta = {"branch": "master", "oid": "a" * 40}
        self.assertEqual(blockers(p, meta), [])
        self.assertEqual(classify(p, meta, START)[0], "decision")
        for change in (
            {"unresolved": 1},
            {"base_oid": "f" * 40},
            {"draft": True},
            {"mergeable": "UNKNOWN"},
            {"requested": True},
            {"rollup": "FAILURE"},
            {"partial_reviews": True},
            {"checked_head": "f" * 40},
            {"partial_checks": True},
            {"checks": []},
            {"checks": p["checks"] * 2},
            {"decision": "CHANGES_REQUESTED"},
            {"decision": "APPROVED", "approvals": []},
        ):
            self.assertEqual(classify({**p, **change}, meta, START)[0], "waiting")
        misleading = copy.deepcopy(p)
        misleading["checks"][0][1] = "untrusted"
        self.assertTrue(blockers(misleading, meta))

    def test_only_current_human_reviews(self):
        n = {
            "repo": REPO,
            "commits": {"nodes": []},
            "headRefOid": "new",
            "baseRefOid": "base",
            "baseRefName": "main",
            "headRefName": "topic",
            "reviews": {"nodes": []},
            "reviewThreads": {"nodes": [{"isResolved": False, "isOutdated": True}]},
            "reviewDecision": None,
            "mergeable": "UNKNOWN",
            "mergeStateStatus": "UNKNOWN",
            "mergedAt": None,
            "mergeCommit": None,
            "isDraft": False,
            "closingIssuesReferences": None,
        }
        for name, commit in [("old", "old"), ("example-bot", "new"), ("reviewer", "new")]:
            n["reviews"]["nodes"].append(
                {
                    "author": {"login": name, "__typename": "User"},
                    "commit": {"oid": commit},
                    "state": "APPROVED",
                }
            )
        facts = pr_facts(n, "example-bot")
        self.assertEqual(facts["approvals"], ["reviewer"])
        self.assertEqual(facts["unresolved"], 1)
        self.assertIsNone(facts["source"])


class Exercises(unittest.TestCase):
    def test_four_cases(self):
        paths = sorted(
            (Path(__file__).resolve().parents[1] / "examples" / "cases").glob("*.json")
        )
        self.assertEqual(len(paths), 4)
        for p in paths:
            self.assertEqual(replay(p)["timeline"][-1], "delivered")

    def test_no_operator(self):
        self.assertEqual(drill()["external_operations"], 0)
