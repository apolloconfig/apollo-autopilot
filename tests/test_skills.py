"""Exercise discovery, promotion and real dry-run selection without GitHub access."""

import json
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from autopilot import skill_cache
from autopilot.cli import execute, parser
from autopilot.model import Guard, add, canonical, digest
from autopilot.release import GATES, HELM, JAVA, next_step, verify_plan
from autopilot.skill_cache import SkillCache
from autopilot.skills import NAMES, RELEASE, SKILL_COMMIT, git, verify_checkout
from tests.test_followup import ReadOnlyFixture, github_issue
from tests.test_reconciliation import REPO, START, issue, snapshot


def init(path):
    path.mkdir()
    git(path, "init", "--quiet", "--template=", "--initial-branch=main")


def commit(path):
    git(path, "add", "--all")
    git(
        path,
        "-c",
        "user.name=Example",
        "-c",
        "user.email=bot@example.invalid",
        "commit",
        "--quiet",
        "-m",
        "test: update fixture",
    )
    return git(path, "rev-parse", "HEAD")


def guide(name, gates):
    content = f"---\nname: {name}\n---\nOriginal guide\n"
    if gates:
        content += "\n### Supported checkpoints\n\n" + "".join(f"- `{g}`\n" for g in gates)
    return content


def script(label, gates=GATES[JAVA]):
    declarations = ""
    if gates:
        declarations = "CHECKPOINTS = {" + ", ".join(map(repr, gates)) + "}\n"
        declarations += "def run(flow):\n"
        declarations += "".join(f"    flow._checkpoint({g!r}, 'preview')\n" for g in gates)
    return declarations + (
        "import sys\n"
        'assert __name__ == "__main__" and "--dry-run" in sys.argv\n'
        f'print("{label}")\n'
    )


class Refresh(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.seed = Path(temp.name) / "source"
        init(cls.seed)
        required = {name: GATES[repo] for repo, name in RELEASE.items() if repo != HELM}
        for name in NAMES:
            gates = required.get(name, ())
            folder = cls.seed / name
            folder.mkdir()
            (folder / "SKILL.md").write_text(guide(name, gates))
            if name in RELEASE.values():
                (folder / "scripts").mkdir()
                (folder / "scripts/release_flow.py").write_text(script("original", gates))
        cls.first = commit(cls.seed)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.remote = self.root / "upstream"
        git(self.root, "clone", "--template=", str(self.seed), str(self.remote))
        self.entry = self.remote / "apollo-issue-review/SKILL.md"
        self.flow = self.remote / RELEASE[JAVA] / "scripts/release_flow.py"
        self.clock = self.enterContext(patch.object(skill_cache, "now", return_value=START))
        self.enterContext(patch.object(skill_cache, "SKILL_COMMIT", self.first))
        self.enterContext(patch.object(skill_cache, "REMOTE", self.remote.as_uri()))
        self.cache = SkillCache(self.root / "versions")
        self.args = ["--skill-cache", str(self.cache.root), "--state", str(self.root / "state")]

    def cli(self, *args):
        result, code = execute(parser().parse_args([*self.args, *map(str, args)]))
        self.assertEqual(code, 0)
        return result

    def upgrade(self):
        self.entry.write_text(self.entry.read_text().replace("Original", "New"))
        self.flow.write_text(script("upgraded"))
        return commit(self.remote)

    def update_checkpoints(self, gates):
        self.flow.write_text(script("updated", gates))
        (self.remote / RELEASE[JAVA] / "SKILL.md").write_text(guide(RELEASE[JAVA], gates))
        return commit(self.remote)

    def test_plan_picks_up_a_new_confirmation_without_changing_old_receipts(self):
        request = Path(__file__).resolve().parents[1] / "examples/release.json"
        old = self.cli("plan-release", request)
        old_gates = old["gates"]
        self.assertEqual(old_gates, list(GATES[JAVA]))
        gates = [*old_gates[:-1], "MANAGE_MILESTONES", old_gates[-1]]
        revision = self.update_checkpoints(gates)
        self.clock.return_value = add(START, hours=6)
        updated = self.cli("plan-release", request)
        self.assertEqual(updated["gates"], gates)
        self.assertEqual(updated["skill"]["commit"], revision)
        self.assertNotEqual(updated["fingerprint"], old["fingerprint"])
        selected = dict(skill_commit=revision, skill_checkout=self.cache.checkout(revision))
        original = dict(skill_commit=self.first, skill_checkout=self.cache.checkout(self.first))

        def receipts(plan):
            return {
                g: dict(step=g, plan=plan["fingerprint"], status="verified", evidence="example")
                for g in old_gates[:-1]
            }

        self.assertEqual(
            next_step(old, receipts(old), START, **original)["step"], old_gates[-1]
        )
        self.assertEqual(
            next_step(updated, receipts(updated), START, **selected)["step"],
            "MANAGE_MILESTONES",
        )
        with self.assertRaises(Guard):
            next_step(updated, receipts(old), START, **selected)
        with self.assertRaises(Guard):
            verify_plan(updated, skill_commit=revision)
        for edit in (
            {"gates": old_gates},
            {"options": {**updated["options"], "skill_checkout": "."}},
        ):
            forged = {**updated, **edit}
            forged["fingerprint"] = digest(
                {k: v for k, v in forged.items() if k != "fingerprint"}
            )
            with self.assertRaises(Guard):
                verify_plan(forged, **selected)

    def test_refresh_cannot_drop_a_checkpoint_added_by_a_previous_revision(self):
        self.cache.refresh()
        added = (*GATES[JAVA], "EXTRA_CHECK")
        accepted = self.update_checkpoints(added)
        self.assertEqual(self.cache.refresh(force=True)["commit"], accepted)
        self.update_checkpoints(GATES[JAVA])
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                if legacy:
                    state = json.loads(self.cache.manifest.read_text())
                    del state["release_gates"]
                    self.cache.manifest.write_text(canonical(state))
                result = SkillCache(self.cache.root).refresh(force=True)
                self.assertEqual((result["error"], result["commit"]), ("validation", accepted))

    def test_incompatible_checkpoint_changes_retain_the_last_good_skill(self):
        self.cache.refresh()
        base = GATES[JAVA]
        changed = (*base, "EXTRA_CHECK")
        for gates in (base[1:], base[::-1], (*base, base[-1])):
            with self.subTest(gates=gates):
                self.update_checkpoints(gates)
                self.assertEqual(self.cache.refresh(force=True)["error"], "validation")
        path = self.remote / RELEASE[JAVA] / "SKILL.md"
        path.write_text(guide(RELEASE[JAVA], changed))
        draft = script("new", changed)
        for content in (
            script("new", base),
            draft.replace("flow._checkpoint('EXTRA_CHECK'", "flow._checkpoint(variable"),
            draft.replace("flow._checkpoint('EXTRA_CHECK'", "flow._checkpoint('OTHER_CHECK'"),
            draft.replace("CHECKPOINTS =", "OLD ="),
        ):
            self.flow.write_text(content)
            bad = commit(self.remote)
            result = self.cache.refresh(force=True)
            self.assertEqual((result["error"], result["commit"]), ("validation", self.first))
            self.assertFalse((self.cache.root / bad).exists())
        fixed = self.update_checkpoints(changed)
        self.assertEqual(self.cache.refresh(force=True)["commit"], fixed)

    def test_crash_between_install_and_activation_keeps_the_previous_pin(self):
        self.cache.refresh()
        new = self.upgrade()
        with patch.object(skill_cache, "save", side_effect=OSError("write failed")):
            with self.assertRaises(OSError):
                self.cache.refresh(force=True)
        self.assertEqual(SkillCache(self.cache.root).status()["commit"], self.first)
        with self.assertRaises(Guard):
            self.cache.checkout(new)
        with patch.object(skill_cache, "git", wraps=git) as commands:
            self.assertEqual(self.cache.refresh(force=True)["commit"], new)
            self.assertNotIn("clone", [c.args[1] for c in commands.call_args_list])

    def test_existing_release_plan_cannot_be_retargeted_via_a_request_option(self):
        raw = json.loads(
            (Path(__file__).resolve().parents[1] / "examples/release.json").read_text()
        )
        f = self.root / "request.json"
        with patch.object(skill_cache, "_tip", side_effect=AssertionError("network")):
            for key in ("skill_commit", "skill_checkout"):
                f.write_text(canonical({**raw, key: "0" * 40}))
                with self.assertRaises(Guard):
                    self.cli("plan-release", f)
                with self.assertRaises(Guard):
                    self.cli("rehearse", f, "--checkout", self.root)
        # Legacy operation continues to use the compiled pin without a cache or network.
        f.write_text(canonical(raw))
        result, status = execute(parser().parse_args(["plan-release", str(f)]))
        self.assertEqual((status, result["skill"]["commit"]), (0, SKILL_COMMIT))

    def test_failed_refresh_does_not_block_read_only_scan_or_load_failed_code(self):
        self.cache.refresh()
        sentinel = self.root / "execution"
        self.flow.write_text(f"from pathlib import Path\nPath({str(sentinel)!r}).touch()\n")
        bad = commit(self.remote)
        self.clock.return_value = add(START, hours=6)
        with patch("autopilot.cli.Github") as factory, patch(
            "autopilot.worker.now", self.clock
        ):
            factory.return_value.login = "reader"
            factory.return_value.capture.return_value = snapshot(
                [issue()], at=self.clock.return_value
            )
            result = self.cli(
                "scan", "--reader-id", "1", "--bot-login", "example-bot", "--repo", REPO
            )
        self.assertEqual(result["skills"]["observed_main"], bad)
        self.assertEqual(result["skills"]["next_check_at"], add(START, hours=6, minutes=15))
        self.assertEqual(result["new_handoffs"], 1)
        self.assertEqual(result["skills"]["commit"], self.first)
        self.assertFalse(sentinel.exists())
        with self.assertRaises(Guard):
            self.cache.checkout(bad)

    def test_concurrent_writers_check_once_and_timer_survives_restart(self):
        with patch.object(skill_cache, "_tip", wraps=skill_cache._tip) as tip:
            with ThreadPoolExecutor(max_workers=3) as workers:
                results = list(
                    workers.map(lambda _: SkillCache(self.cache.root).refresh(), range(3))
                )
            self.assertCountEqual(
                [r["status"] for r in results], ["updated", "cached", "cached"]
            )
            self.assertEqual(tip.call_count, 1)
            self.clock.return_value = add(START, seconds=6 * 3600 - 1)
            self.assertEqual(self.cli("refresh-skills")["status"], "cached")
            self.clock.return_value = add(START, hours=6)
            self.assertEqual(self.cli("refresh-skills")["status"], "unchanged")
            self.assertEqual(tip.call_count, 2)
            self.assertEqual(self.cli("refresh-skills", "--force")["status"], "unchanged")
            self.assertEqual(tip.call_count, 3)

    def test_network_retries_use_separate_directories_and_keep_the_original_time_budget(self):
        calls = {"ls-remote": [], "clone": []}

        def flaky(path, command, *args, **kwargs):
            if command in calls:
                calls[command].append(kwargs["timeout"])
                if command == "clone":
                    stage = Path(args[-1])
                    self.assertFalse(stage.exists())
                    if len(calls[command]) == 1:
                        stage.mkdir()
                        (stage / "interrupted").touch()
                        raise subprocess.CalledProcessError(128, command)
                elif len(calls[command]) == 1:
                    raise subprocess.TimeoutExpired(command, kwargs["timeout"])
            return git(path, command, *args, **kwargs)

        with patch.object(skill_cache, "git", side_effect=flaky):
            self.assertEqual(self.cache.refresh()["status"], "updated")
            self.assertEqual(self.cache.refresh()["status"], "cached")
        self.assertEqual(calls, {"ls-remote": [10, 10], "clone": [30, 30]})
        self.assertEqual(self.cache.checkout().name, self.first)
        self.assertFalse(list(self.cache.root.glob(".staging-*")))

    def test_exhausted_transport_and_validation_failures_are_distinguishable(self):
        self.cache.refresh()
        self.clock.return_value = add(START, hours=7)
        self.flow.write_text("invalid syntax!\n")
        bad = commit(self.remote)
        for failed, expected in (
            ("ls-remote", "lookup"),
            ("clone", "download"),
            (None, "validation"),
        ):

            def flaky(path, command, *args, **kwargs):
                if command == failed:
                    raise subprocess.TimeoutExpired(command, kwargs["timeout"])
                return git(path, command, *args, **kwargs)

            with self.subTest(step=expected), patch.object(
                skill_cache, "git", side_effect=flaky
            ) as calls:
                stale = self.cache.refresh(force=True)
                self.assertEqual(self.cache.refresh()["status"], "stale")
                self.assertEqual(stale["commit"], self.first)
                self.assertEqual(stale["error"], expected)
                self.assertEqual(stale["observed_main"], None if failed == "ls-remote" else bad)
                self.assertEqual(stale["checked_at"], START)
                self.assertEqual(stale["next_check_at"], add(START, hours=7, minutes=15))
                operations = [c.args[1] for c in calls.call_args_list]
                self.assertEqual(
                    operations.count("ls-remote"), 2 if failed == "ls-remote" else 1
                )
                self.assertEqual(
                    operations.count("clone"), {None: 1, "clone": 2, "ls-remote": 0}[failed]
                )
        self.assertFalse((self.cache.root / bad).exists())

    def test_failure_keeps_last_good_then_retries(self):
        self.cache.refresh()
        new = self.upgrade()
        self.clock.return_value = add(START, hours=6)
        with patch.object(
            skill_cache, "_tip", side_effect=subprocess.TimeoutExpired("git", 1)
        ) as tip:
            stale = self.cache.refresh()
            self.assertEqual(stale["checked_at"], START)
            self.assertEqual(stale["commit"], self.first)
            self.assertEqual(stale["error"], "lookup")
            self.clock.return_value = add(START, hours=6, minutes=14)
            self.assertEqual(self.cache.refresh()["status"], "stale")
            self.assertEqual(tip.call_count, 1)
        self.clock.return_value = add(START, hours=6, minutes=15)
        self.assertEqual(self.cache.refresh()["commit"], new)
        self.assertEqual(self.cache.status()["previous"], self.first)
        self.assertIsNone(self.cache.status()["error"])

    def test_invalid_entry_script_and_symlink_do_not_replace_working_copy(self):
        self.cache.refresh()
        original = self.entry.read_text()
        for edit in ("no entry", "wrong header", "syntax", "missing dry run", "symlink"):
            with self.subTest(edit=edit):
                self.entry.unlink(missing_ok=True)
                self.flow.write_text(script("original"))
                if edit != "no entry":
                    self.entry.write_text(original)
                if edit == "wrong header":
                    self.entry.write_text("---\nname: different\n---\n" + original)
                if edit == "syntax":
                    self.flow.write_text("# --dry-run\nno such syntax!\n")
                if edit == "missing dry run":
                    self.flow.write_text("# --dry-run in a comment is insufficient\npass\n")
                if edit == "symlink":
                    self.entry.unlink()
                    self.entry.symlink_to("../apollo-pr-review/SKILL.md")
                bad = commit(self.remote)
                state = self.cache.refresh(force=True)
                self.assertEqual((state["commit"], state["error"]), (self.first, "validation"))
                self.assertFalse((self.cache.root / bad).exists())
                self.assertEqual(self.cache.checkout().name, self.first)

    def test_conflicting_history_and_raced_ref_rejected(self):
        self.cache.refresh()
        newer = self.upgrade()
        with patch.object(skill_cache, "_tip", return_value="a" * 40):
            self.assertEqual(self.cache.refresh(force=True)["error"], "validation")
        self.assertEqual(self.cache.refresh(force=True)["commit"], newer)
        # A remote reset to an old, otherwise valid checkout must not activate it.
        with patch.object(skill_cache, "REMOTE", self.seed.as_uri()):
            self.assertEqual(self.cache.refresh(force=True)["error"], "validation")
        self.assertEqual(self.cache.checkout().name, newer)

    def test_dirty_copy_invalid_and_unknown_revisions_never_resolve(self):
        with self.assertRaises(Guard):
            self.cache.checkout()
        with patch.object(skill_cache, "_tip", side_effect=OSError()):
            self.assertFalse(self.cache.refresh()["installed"])
        self.cache.refresh(force=True)
        p = self.cache.checkout()
        with self.assertRaises(Guard):
            verify_checkout(p)
        with self.assertRaises(Guard):
            self.cache.guide("apollo-issue-review", "../outside")
        with self.assertRaises(Guard):
            self.cache.guide("../../users")
        (p / "local-file").write_text("untracked")
        with self.assertRaises(Guard):
            self.cache.checkout()
        with self.assertRaises(Guard):
            self.cache.checkout("0" * 40)
        self.cache.root.chmod(0o755)
        with self.assertRaises(Guard):
            SkillCache(self.cache.root)

    def test_refresh_does_not_mutate_outstanding_handoffs_or_poll_on_inspect(self):
        args = ("--reader-id", "1", "--bot-login", "example-bot", "--repo", REPO)
        with patch("autopilot.cli.Github") as factory, patch(
            "autopilot.worker.now", self.clock
        ):
            source = factory.return_value
            source.login = "reader"
            source.capture.return_value = snapshot([issue()])
            first = self.cli("scan", *args)
            self.assertEqual(first["skills"]["commit"], self.first)
            self.assertEqual(first["new_handoffs"], 1)
            newer = self.upgrade()
            self.clock.return_value = add(START, hours=7)
            source.capture.return_value = snapshot([issue(), issue(2)], at=add(START, hours=7))
            second = self.cli("scan", *args)
            self.assertEqual(second["new_handoffs"], 1)
            rows = json.loads((self.root / "state/reports/handoffs.json").read_text())
            self.assertEqual([r["skill"]["commit"] for r in rows], [self.first, newer])
            self.assertTrue(all(not r["capabilities"] for r in rows))
            factory.return_value = ReadOnlyFixture(github_issue())
            self.clock.return_value = add(START, days=2)
            with patch.object(skill_cache, "_tip", side_effect=AssertionError("network")):
                fresh = self.cli("inspect", *args, "--number", "17", "--kind", "issue")
                self.assertEqual(fresh["handoff"]["skill"]["commit"], newer)
                entry = self.cli("read-skill", "apollo-issue-review")
                old = self.cli("read-skill", "apollo-issue-review", "--commit", self.first)
                self.assertIn("New guide", entry["text"])
                self.assertIn("Original guide", old["text"])
                self.assertEqual(self.cli("verify-skills"), NAMES)

    def test_real_release_dry_run_uses_persisted_plan_across_rollout(self):
        source = self.root / "project"
        init(source)
        (source / "README.md").write_text("Fixture")
        revision = commit(source)
        request = self.root / "request.json"
        request.write_text(
            canonical(
                dict(
                    repo=JAVA,
                    version="1.0.0",
                    commit=revision,
                    body="Preview",
                    expires=add(START, days=3),
                    highlights=[1],
                    next_snapshot="1.1.0-SNAPSHOT",
                )
            )
        )
        first = self.cli("plan-release", request)
        prior = self.root / "saved.json"
        prior.write_text(canonical(first))
        newer = self.upgrade()
        self.clock.return_value = add(START, hours=8)
        updated = self.cli("rehearse", request, "--checkout", source)
        self.assertEqual(updated["log"].strip(), "upgraded")
        self.assertEqual(updated["skill"]["commit"], newer)
        self.assertNotEqual(updated["plan"], first["fingerprint"])
        with patch.object(skill_cache, "_tip", side_effect=AssertionError("network")):
            old = self.cli("rehearse", prior, "--checkout", source)
            self.assertEqual(old["log"].strip(), "original")
            self.assertEqual(old["plan"], first["fingerprint"])
        self.assertEqual(
            next_step(
                first,
                {},
                START,
                skill_commit=self.first,
                skill_checkout=self.cache.checkout(self.first),
            )["state"],
            "needs_skill_confirmation",
        )
        with self.assertRaises(Guard):
            verify_plan(first, skill_commit=newer, skill_checkout=self.cache.checkout(newer))
        first["skill"]["commit"] = "1" * 40
        first["fingerprint"] = digest({k: v for k, v in first.items() if k != "fingerprint"})
        prior.write_text(canonical(first))
        with self.assertRaises(Guard):
            self.cli("rehearse", prior, "--checkout", source)
        self.assertNotEqual(self.first, SKILL_COMMIT)
