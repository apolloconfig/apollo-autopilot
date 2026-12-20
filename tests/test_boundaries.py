import copy
import hashlib
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from autopilot.decisions import (
    Channel,
    VerifiedReply,
    command,
    consume,
    issue as ask,
    record_status,
    reserve_notice,
)
from autopilot.development import (
    allow_paths,
    apply_patch,
    git,
    qualify,
    sandbox_command,
    worktree,
)
from autopilot.model import Guard, add, digest
from autopilot.release import SERVER, JAVA, HELM, QUICK, plan, next_step, verify_plan
from autopilot.rehearsal_gh import reply
from autopilot.store import Store
from autopilot.worker import ancestry, prepare, handoffs
from tests.test_reconciliation import REPO, START, issue, pr, snapshot


class Confirmation(unittest.TestCase):
    def setUp(self):
        self.s = Store(":memory:")
        self.addCleanup(self.s.close)
        self.i = issue(labels=["enhancement"])
        self.s.apply(snapshot([self.i]))
        self.task = self.s.rows()[0]
        self.plan = {
            "target": self.i["id"],
            "revision": self.task["revision"],
            "details": "private proposal",
        }
        self.code = ask(self.s, self.i["id"], "prepare_proposal", self.plan, START)
        row = self.s.one("SELECT * FROM decisions WHERE id=?", self.code)
        self.channel = Channel("owner", "private-room", "service")
        self.reply = VerifiedReply(
            "owner", "private-room", "service", "one", command(row), START, True
        )

    def test_exactly_one_use(self):
        self.assertEqual(
            ask(self.s, self.i["id"], "prepare_proposal", self.plan, START), self.code
        )
        op = consume(self.s, self.channel, self.reply, START, self.plan)
        for ident in ("one", "two"):
            with self.assertRaises(Guard):
                consume(
                    self.s,
                    self.channel,
                    replace(self.reply, message_id=ident),
                    START,
                    self.plan,
                )
        record_status(self.s, op, "confirmed", {"local_draft": "draft.md"}, START)
        self.assertEqual(self.s.one("SELECT count(*) FROM effects")[0], 1)
        self.assertEqual(self.s.one("SELECT state FROM effects")[0], "confirmed")

    def test_identity_and_context_binding(self):
        for change in (
            {"text": "OK"},
            {"sender": "someone-else"},
            {"direct": False},
            {"sender": "service"},
            {"service": "other"},
            {"conversation": "another-room"},
            {"message_id": ""},
            {"text": self.reply.text + " "},
            {"received_at": add(START, seconds=-5)},
        ):
            with self.assertRaises(Guard):
                consume(self.s, self.channel, replace(self.reply, **change), START, self.plan)
        self.assertIsNone(self.s.one("SELECT used FROM decisions")[0])

    def test_expired_or_replaced_plan(self):
        with self.assertRaises(Guard):
            consume(self.s, self.channel, self.reply, add(START, hours=1), self.plan)
        with self.assertRaises(Guard):
            consume(
                self.s, self.channel, self.reply, START, {**self.plan, "details": "changed"}
            )
        self.s.apply(snapshot([{**self.i, "thread_digest": "new"}]))
        with self.assertRaises(Guard):
            consume(self.s, self.channel, self.reply, START, self.plan)

    def test_requires_rescan_after_reply(self):
        at = add(START, minutes=1)
        reply = replace(self.reply, received_at=at)
        with self.assertRaises(Guard):
            consume(self.s, self.channel, reply, at, self.plan)
        self.s.apply(snapshot([self.i], at))
        self.assertTrue(consume(self.s, self.channel, reply, at, self.plan))

    def test_message_already_used_for_another_action(self):
        consume(self.s, self.channel, self.reply, START, self.plan)
        new_item = issue(2, labels=["enhancement"])
        self.s.apply(snapshot([self.i, new_item]))
        t = self.s.one("SELECT * FROM tasks WHERE item=?", new_item["id"])
        plan = {"target": t["item"], "revision": t["revision"]}
        ident = ask(self.s, t["item"], "prepare_proposal", plan, START)
        text = command(self.s.one("SELECT * FROM decisions WHERE id=?", ident))
        with self.assertRaises(Guard):
            consume(self.s, self.channel, replace(self.reply, text=text), START, plan)

    def test_no_privileged_chat_actions(self):
        for name in ("merge", "approve", "release", "publish", "prepare_patch", "send"):
            with self.assertRaises(Guard):
                ask(self.s, self.i["id"], name, self.plan, START)

    def test_pause_global_action_repository_or_task(self):
        for key in ("*", "prepare_proposal", REPO, self.i["id"]):
            self.s.pause(key, "investigating", START)
            with self.assertRaises(Guard):
                consume(self.s, self.channel, self.reply, START, self.plan)
            self.s.pause(key, None, START)
        self.assertTrue(prepare(self.s, START))
        self.s.pause(REPO, "maintenance", START)
        self.assertEqual(handoffs(self.s), [])

    def test_no_resend_when_timeout_or_repeated_content(self):
        op = reserve_notice(self.s, "owner", "first", START)
        record_status(self.s, op, "unknown", {"status": "timeout"}, START)
        for text in ("first", "other"):
            with self.assertRaises(Guard):
                reserve_notice(self.s, "owner", text, START)
        record_status(self.s, op, "confirmed", {"id": "message"}, START)
        with self.assertRaises(Guard):
            reserve_notice(self.s, "owner", "first", START)
        self.assertTrue(reserve_notice(self.s, "owner", "next", START))

    def test_stale_or_failed_facts_block_execution(self):
        for at in (add(START, hours=13), add(START, hours=-1)):
            with self.assertRaises(Guard):
                self.s.valid_task(self.i["id"], "prepare_proposal", at)
        self.s.failed(REPO, START, "timeout")
        with self.assertRaises(Guard):
            consume(self.s, self.channel, self.reply, START, self.plan)


class Development(unittest.TestCase):
    def test_manual_boundaries(self):
        i = issue(labels=["bug"])
        contract = dict(
            issue=i["id"],
            thread=i["thread_digest"],
            kind="bug",
            module="apollo-demo",
            security=False,
            breaking=False,
            unclaimed=True,
            scope="one file",
            acceptance="test",
            non_goals="no API changes",
            reproduction="input",
            actual="x",
            expected="y",
            version="v1",
        )
        self.assertEqual(qualify(i, contract), "apollo-demo")
        for fields in (
            {"unclaimed": False},
            {"security": True},
            {"breaking": True},
            {"actual": ""},
            {"module": "../../other"},
            {"thread": "stale"},
        ):
            with self.assertRaises(Guard):
                qualify(i, {**contract, **fields})
        for rel in (
            "scripts/sql/x.sql",
            "apollo-demo/src/test/java/FooSecurity.java",
            "apollo-other/src/main/java/Demo.java",
            "apollo-demo/src/main/schema.sql",
            "apollo-demo/src/test/../../../other",
            ".github/workflows/example.yml",
        ):
            with self.assertRaises(Guard):
                allow_paths("apollo-demo", [rel])

    def test_no_credential_or_network_fallback(self):
        args = sandbox_command(
            "/tmp/source", "/tmp/tools", "/tmp/cache", 21, "apollo-demo", "DemoTest"
        )
        for required in ("--unshare-all", "--offline", "--die-with-parent", "--new-session"):
            self.assertIn(required, args)
        for denied in ("--share-net", "--proc", "/home", "/root", "GH_TOKEN", "--bind-try"):
            self.assertNotIn(denied, args)
        with self.assertRaises(Guard):
            sandbox_command(
                "/tmp/src", "/tmp/tools", "/tmp/m2", 21, "apollo-demo", "X -DskipTests=true"
            )

    def test_real_worktree_and_patch(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "base"
            root.mkdir()
            git(root, "init", "-b", "main")
            f = root / "apollo-demo/src/test/Demo.java"
            f.parent.mkdir(parents=True)
            f.write_text("before\n")
            git(root, "add", ".")
            git(root, "status", "--short")
            git(root, "diff", "--cached")
            git(
                root,
                "-c",
                "user.name=Example",
                "-c",
                "user.email=example@example.org",
                "-c",
                "commit.gpgSign=false",
                "commit",
                "-m",
                "test: create local fixture",
            )
            base = git(root, "rev-parse", "HEAD").decode().strip()
            dest = worktree(root, Path(d) / "work", base, "issue-1-demo")
            patch = b"--- a/apollo-demo/src/test/Demo.java\n+++ b/apollo-demo/src/test/Demo.java\n@@ -1 +1 @@\n-before\n+after\n"
            with self.assertRaises(Guard):
                apply_patch(dest, patch, "apollo-demo", "main")
            proof = apply_patch(dest, patch, "apollo-demo", "test")
            self.assertEqual(proof["sha256"], hashlib.sha256(patch).hexdigest())
            self.assertEqual(f.read_text(), "before\n")
            self.assertEqual((dest / f.relative_to(root)).read_text(), "after\n")
            self.assertEqual(git(dest, "branch", "--show-current"), b"codex/issue-1-demo\n")
            self.assertEqual(git(root, "status", "--porcelain"), b"")
            self.check_ancestry(root, base)

    def check_ancestry(self, root, base):
        git(root, "remote", "add", "origin", "https://github.com/" + REPO + ".git")
        git(root, "tag", "v1.2.0")
        db = Store(":memory:")
        self.addCleanup(db.close)
        i = pr()
        i.update(repo=REPO, id=REPO + ":pr:1", state="MERGED", merged_at=START, merge_oid=base)
        snap = snapshot([i])
        snap["releases"] = [dict(oid=base, tag="v1.2.0", published=add(START, days=1))]
        db.apply(snap)
        self.assertEqual(ancestry(db, REPO, root)[0]["tag"], "v1.2.0")
        snap["releases"][0]["oid"] = "a" * 40
        db.apply(snap)
        self.assertIsNone(ancestry(db, REPO, root)[0]["tag"])
        with self.assertRaises(Guard):
            ancestry(db, "example/other", root)


class Release(unittest.TestCase):
    def setUp(self):
        self.args = dict(
            repo=JAVA,
            version="1.2.0",
            commit="c" * 40,
            body="Example",
            expires=add(START, hours=1),
            highlights=[2],
            next_snapshot="1.3.0-SNAPSHOT",
        )
        self.plan = plan(**self.args)

    def test_dry_run_only_four_targets(self):
        for repo in (SERVER, JAVA, HELM, QUICK):
            args = dict(self.args, repo=repo)
            if repo == HELM:
                args["chart_patch"] = "f" * 64
            request = plan(**args)
            self.assertIn("--dry-run", request["arguments"])
            self.assertNotIn("--confirm-checkpoint", request["arguments"])
        with self.assertRaises(Guard):
            plan(**self.args, confirm_checkpoint="PUSH_RELEASE_PR")
        with self.assertRaises(Guard):
            plan(**{**self.args, "version": "1.2.3 --other"})

    def test_scope_drift_and_injected_argv(self):
        for field in (
            "repo",
            "version",
            "commit",
            "channels",
            "announcement_sha256",
            "expires",
        ):
            tampered = {**self.plan, field: "changed"}
            with self.assertRaises(Guard):
                verify_plan(tampered)
        attack = copy.deepcopy(self.plan)
        attack["arguments"].remove("--dry-run")
        del attack["fingerprint"]
        attack["fingerprint"] = digest(attack)
        with self.assertRaises(Guard):
            verify_plan(attack)

    def test_resume_checks_order_expiry_and_proof(self):
        p = self.plan
        receipts = {}
        for step in p["gates"]:
            self.assertEqual(next_step(p, receipts, START)["step"], step)
            receipts[step] = dict(plan=p["fingerprint"], step=step, status="unknown")
            self.assertEqual(next_step(p, receipts, START)["state"], "reconcile")
            receipts[step].update(status="verified", evidence="receipt-url")
        self.assertEqual(
            next_step(p, receipts, START)["state"], "check_artifacts_and_acceptance"
        )
        with self.assertRaises(Guard):
            next_step(p, receipts, p["expires"])
        del receipts[p["gates"][0]]
        with self.assertRaises(Guard):
            next_step(p, receipts, START)

    def test_offline_adapter_denies_other_calls(self):
        for argv in (
            ["pr", "create"],
            ["api", "-X", "POST", "repos/example/demo/releases"],
            ["workflow", "run", "release.yml"],
            ["api", "user"],
        ):
            with self.assertRaises(ValueError):
                reply(argv, {"repo": REPO})
