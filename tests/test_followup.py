import copy
import json
import unittest

from autopilot.followup import inspect_item
from autopilot.github import Github, comment_facts, normalize, validated_roster
from autopilot.model import Guard

AT = "2025-03-01T02:00:00Z"
REPO = "example/demo"


def author(login, uid):
    return {"login": login, "__typename": "User", "databaseId": uid}


def github_issue():
    return {
        "number": 17,
        "title": "Example report",
        "body": "Version 1.2.0. Expected behavior. Do not forward this text.",
        "author": author("reporter", 1),
        "state": "OPEN",
        "createdAt": AT,
        "updatedAt": AT,
        "assignees": {"totalCount": 0},
        "labels": {"nodes": [{"name": "bug"}]},
        "timelineItems": {"nodes": []},
        "comments": {
            "nodes": [
                {
                    "author": author("helper", 2),
                    "createdAt": AT,
                    "authorAssociation": "MEMBER",
                    "body": "Could you share steps to reproduce?",
                }
            ],
            "totalCount": 1,
        },
    }


class ReadOnlyFixture:
    stable_releases = staticmethod(Github.stable_releases)
    bot = "helper-bot"

    def __init__(self, node, roster=None):
        self.node = node
        self.responders = roster or {}
        self.queries = []

    def _query(self, name, fields):
        self.queries.append((name, fields))
        return {
            "item": self.node,
            "isArchived": False,
            "isDisabled": False,
            "isFork": False,
            "defaultBranchRef": {"name": "main", "target": {"oid": "c" * 40}},
            "releases": {
                "nodes": [
                    {
                        "tagName": "v1.2.0",
                        "isDraft": False,
                        "isPrerelease": False,
                        "publishedAt": AT,
                        "tagCommit": {"oid": "b" * 40},
                    }
                ]
            },
        }


class FollowUp(unittest.TestCase):
    def test_viewer_membership_is_not_a_stable_role(self):
        insider = github_issue()
        outsider = copy.deepcopy(insider)
        outsider["comments"]["nodes"][0]["authorAssociation"] = "CONTRIBUTOR"
        self.assertNotEqual(
            comment_facts(insider, "example-bot")["last_by_staff"],
            comment_facts(outsider, "example-bot")["last_by_staff"],
        )
        roster = validated_roster({REPO: [2]})
        first = inspect_item(ReadOnlyFixture(insider, roster), REPO, "issue", 17)
        second = inspect_item(ReadOnlyFixture(outsider, roster), REPO, "issue", 17)
        self.assertEqual(first["evidence_key"], second["evidence_key"])
        self.assertEqual(first["worker"], "wait")
        self.assertEqual(first["capabilities"], [])
        self.assertNotIn("Do not forward", json.dumps(first))
        self.assertNotIn("Could you", json.dumps(first))

    def test_member_does_not_approve_or_answer_own_report(self):
        node = github_issue()
        node["comments"]["nodes"][0]["author"] = node["author"]
        self.assertFalse(comment_facts(node, "example-bot", {1})["last_by_staff"])
        for bad in ([1], {REPO: ["a"]}, {REPO: [True]}, {REPO: [0]}, {"../a": [1]}):
            with self.assertRaises(Guard):
                validated_roster(bad)

    def test_hints_are_private_and_no_remote_actions(self):
        node = github_issue()
        node["comments"] = {"nodes": [], "totalCount": 0}
        client = ReadOnlyFixture(node)
        r = inspect_item(client, REPO, "issue", 17)
        self.assertEqual(r["worker"], "qualify")
        self.assertEqual(r["context_hints"]["version"], "signal_present")
        self.assertEqual(r["context_hints"]["reproduction"], "check_context")
        self.assertEqual(r["handoff"]["capabilities"], [])
        self.assertNotIn("Do not forward", json.dumps(r))
        self.assertEqual(len(client.queries), 1)
        self.assertNotIn("mutation", client.queries[0][1])
        node["body"] = "Edited report"
        self.assertNotEqual(
            r["evidence_key"], inspect_item(client, REPO, "issue", 17)["evidence_key"]
        )

    def test_event_head_must_still_match(self):
        node = github_issue()
        node.update(
            commits={"nodes": []},
            headRefOid="a" * 40,
            baseRefOid="c" * 40,
            headRefName="topic",
            baseRefName="main",
            reviews={"nodes": []},
            reviewThreads={"nodes": []},
            reviewDecision=None,
            mergeable="UNKNOWN",
            mergeStateStatus="UNKNOWN",
            mergedAt=None,
            mergeCommit=None,
            isDraft=False,
            closingIssuesReferences=None,
        )
        client = ReadOnlyFixture(node)
        with self.assertRaises(Guard):
            inspect_item(client, REPO, "pr", 17, "d" * 40)
        result = inspect_item(client, REPO, "pr", 17, "a" * 40)
        self.assertEqual(result["handoff"]["branch_writer"], "none")
        self.assertEqual(result["queue"], "waiting")

    def test_private_review_drafts_do_not_change_public_evidence(self):
        node = github_issue()
        node.update(
            comments={"nodes": [], "totalCount": 0},
            commits={"nodes": []},
            headRefOid="a" * 40,
            baseRefOid="c" * 40,
            headRefName="topic",
            baseRefName="main",
            reviews={"nodes": []},
            reviewThreads={"nodes": []},
            reviewDecision=None,
            mergeable="UNKNOWN",
            mergeStateStatus="UNKNOWN",
            mergedAt=None,
            mergeCommit=None,
            isDraft=False,
            closingIssuesReferences=None,
        )
        original = normalize(REPO, "pr", node, "helper-bot")
        draft = {"state": "PENDING", "author": author("helper", 2), "submittedAt": None}
        root = {"state": "PENDING"}
        node["reviews"] = {"totalCount": 1, "nodes": [draft]}
        node["reviewThreads"] = {
            "totalCount": 1,
            "nodes": [{"isResolved": False, "comments": {"nodes": [root]}}],
        }
        self.assertEqual(original, normalize(REPO, "pr", node, "helper-bot"))
        draft.update(state="COMMENTED", submittedAt=AT)
        root["state"] = "SUBMITTED"
        published = normalize(REPO, "pr", node, "helper-bot")
        self.assertEqual(published["unresolved"], 1)
        self.assertEqual(published["first_response"], AT)
        self.assertNotEqual(published["review_digest"], original["review_digest"])
        draft["author"] = author("helper-bot", 4)
        self.assertIsNone(normalize(REPO, "pr", node, "helper-bot")["first_response"])

    def test_sensitive_or_inconsistent_targets_stop(self):
        client = ReadOnlyFixture(github_issue())
        with self.assertRaises(Guard):
            inspect_item(client, REPO, "issue", 18)
        client.node["title"] = "Security report"
        with self.assertRaises(Guard):
            inspect_item(client, REPO, "issue", 17)
        with self.assertRaises(Guard):
            inspect_item(client, REPO, "discussion", -1)
