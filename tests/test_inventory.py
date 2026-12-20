import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from autopilot.development import git
from autopilot.inventory import inventory
from autopilot.model import Guard
from autopilot.release import JAVA, SERVER


class PublicMetadata:
    def __init__(self, base, commits):
        self.release = {"isDraft": False, "isPrerelease": False, "tagCommit": {"oid": base}}
        self.records = {}
        self.calls = 0
        for index, commit in enumerate(commits):
            self.records[commit] = {
                "nodes": [
                    {
                        "state": "MERGED",
                        "repository": {"nameWithOwner": JAVA},
                        "number": index + 10,
                        "mergeCommit": {"oid": commit},
                        "milestone": {"number": 5} if index == 0 else None,
                    }
                ],
                "totalCount": 1,
            }

    def _query(self, repo, fields):
        assert (
            repo == JAVA and 'release(tagName:"v1.0.0")' in fields and "mutation" not in fields
        )
        self.calls += 1
        data = {
            "isFork": False,
            "isDisabled": False,
            "isArchived": False,
            "release": self.release,
        }
        for key, oid in re.findall(r'(c\d+):object\(oid:"([0-9a-f]{40})"\)', fields):
            data[key] = {"oid": oid, "associatedPullRequests": self.records[oid]}
        return data


class Inventory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        git(self.root, "init", "-b", "main")
        git(self.root, "config", "user.email", "test@example.org")
        git(self.root, "config", "user.name", "Test")
        git(self.root, "remote", "add", "origin", "https://github.com/" + JAVA + ".git")
        self.base = self.commit("pom.xml", "old")
        git(self.root, "tag", "v1.0.0")
        self.first = self.commit("mod/src/main/java/App.java", "// source")
        self.last = self.commit(
            "CHANGES.md",
            "Apollo Java 1.1.0\n"
            "* [one](https://github.com/apolloconfig/apollo-java/pull/10)\n"
            "* [other](https://github.com/apolloconfig/apollo/pull/11)\n"
            "[all](https://github.com/apolloconfig/apollo-java/milestone/5?closed=1)\n",
        )
        self.client = PublicMetadata(self.base, [self.first, self.last])

    def commit(self, name, text):
        f = self.root / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        git(self.root, "add", "--", name)
        git(self.root, "commit", "-m", "test: example (#999)")
        return git(self.root, "rev-parse", "HEAD").decode().strip()

    def report(self):
        return inventory(self.client, self.root, JAVA, "v1.0.0", "1.1.0", self.last)

    def test_pinned_changelog_and_exact_merge_identity(self):
        # Read committed bytes even when the working directory is dirty.
        (self.root / "CHANGES.md").write_text("untrusted change")
        with patch("autopilot.inventory.BATCH", 1):
            result = self.report()
        self.assertEqual(self.client.calls, 2)
        self.assertEqual(result["unlisted"], [11])
        self.assertEqual(result["other_or_missing_milestone"], [11])
        self.assertEqual(result["commits"][0]["surfaces"], ["main_sources"])
        self.assertEqual(result["unmatched_commits"], [])
        self.assertEqual(result["capabilities"], [])
        self.assertEqual(self.report()["fingerprint"], result["fingerprint"])
        self.client.records[self.last]["nodes"][0]["milestone"] = {"number": 5}
        self.assertNotEqual(self.report()["fingerprint"], result["fingerprint"])

    def test_cross_repository_wrong_merge_and_incomplete_connections(self):
        record = self.client.records[self.first]
        original = record["nodes"][0]
        for change in [
            {"repository": {"nameWithOwner": SERVER}},
            {"mergeCommit": {"oid": self.last}},
            {"state": "OPEN"},
            {"mergeCommit": None},
        ]:
            record["nodes"] = [{**original, **change}]
            result = self.report()
            self.assertEqual(result["unmatched_commits"], [self.first])
            self.assertEqual(result["listed_without_exact_merge"], [10])
        record.update(nodes=[original], totalCount=2)
        self.assertEqual(self.report()["unmatched_commits"], [self.first])
        record.update(nodes=[original, original])
        self.assertEqual(self.report()["unmatched_commits"], [self.first])

    def test_wrong_tag_or_preview_is_not_a_valid_baseline(self):
        for update in [
            {"isDraft": True},
            {"isPrerelease": True},
            {"tagCommit": None},
            {"tagCommit": {"oid": self.last}},
        ]:
            with self.subTest(update=update), patch.dict(
                self.client.release, update
            ), self.assertRaises(Guard):
                self.report()

    def test_invalid_request_never_queries_github(self):
        for repo, tag, version, oid in [
            (SERVER, "v1.0.0", "1.1.0", self.last),
            (JAVA, "v1.0.0", "1.1.0", self.base),
            (JAVA, "v1.0.0", "1.1.1", self.last),
            (JAVA, "v1.0.0", "1.1.0", "HEAD"),
            (JAVA, "v2.0.0", "1.1.0", self.last),
            (JAVA, "--all", "1.1.0", self.last),
        ]:
            with self.assertRaises(Guard):
                inventory(self.client, self.root, repo, tag, version, oid)
        self.assertEqual(self.client.calls, 0)
