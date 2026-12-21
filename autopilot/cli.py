"""One-shot commands. None opens a PR, sends a message or publishes a release."""

import argparse
import json
import os
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from .github import Github
from .inventory import inventory
from .followup import inspect_item
from .development import candidate
from .artifacts import verify_artifacts
from .health import report_health
from .model import Guard, canonical, load, now, repo_name, require, save
from .release import plan, rehearse
from .replay import drill, replay
from .skill_cache import SkillCache
from .skills import NAMES, SKILL_COMMIT, verify_checkout
from .store import Store
from .worker import (
    ancestry,
    buckets,
    decision_digest,
    handoffs,
    markdown,
    prepare,
    run_scan,
    weekly,
)


def parser():
    p = argparse.ArgumentParser(prog="apollo-autopilot", description=__doc__)
    p.add_argument("--state", type=Path, default=Path.home() / ".local/state/apollo-autopilot")
    p.add_argument("--skill-cache", type=Path, help="private Apollo Skills revision cache")
    sub = p.add_subparsers(dest="command", required=True)
    scan = sub.add_parser(
        "scan", help="run one read-only reconciliation and write local reports"
    )
    follow = sub.add_parser(
        "inspect", help="refresh one public item without moving the scan watermark"
    )
    for cmd in (scan, follow):
        cmd.add_argument("--reader-id", type=int, required=True)
        cmd.add_argument("--bot-login", required=True)
        cmd.add_argument(
            "--responders", type=Path, help="private repository to numeric responder ID map"
        )
    follow.add_argument("--repo", type=repo_name, required=True)
    follow.add_argument("--kind", choices=["issue", "pr", "discussion"], required=True)
    follow.add_argument("--number", type=int, required=True)
    follow.add_argument("--expected-head")
    group = scan.add_mutually_exclusive_group(required=True)
    group.add_argument("--repo", action="append", type=repo_name)
    group.add_argument("--org")
    scan.add_argument("--days", type=int, default=35)
    scan.add_argument("--full", action="store_true", help="refresh the closed-item window")
    scan.add_argument("--discussions", action="store_true")
    scan.add_argument(
        "--workflow", action="append", default=[], help="owner/repo/numeric_workflow_id"
    )
    scan.add_argument("--export", type=Path, help="private output for offline inspection")
    sub.add_parser("report", help="regenerate local reports without network access")
    sub.add_parser("drill", help="simulate 14 days without approvals")
    r = sub.add_parser("replay", help="check scenario timelines")
    r.add_argument("scenarios", nargs="+", type=Path)
    verify = sub.add_parser("verify-skills")
    verify.add_argument("checkout", nargs="?", type=Path)
    update = sub.add_parser(
        "refresh-skills", help="check the upstream Skills main branch if due"
    )
    update.add_argument("--force", action="store_true", help="ignore the local refresh timer")
    sub.add_parser("skills-status", help="show local selection without a network call")
    guide = sub.add_parser(
        "read-skill", help="read a verified Skill entry without executing it"
    )
    guide.add_argument("name", choices=NAMES)
    guide.add_argument("--commit", help="reuse a previously accepted revision")
    release = sub.add_parser("plan-release", help="pin the release inputs including the Skill")
    release.add_argument("request", type=Path)
    tags = sub.add_parser("ancestry", help="check tag ancestry in a matching full clone")
    tags.add_argument("repo", type=repo_name)
    tags.add_argument("checkout", type=Path)
    sub.add_parser("audit", help="print local event history as JSON")
    pause = sub.add_parser("pause")
    pause.add_argument("scope")
    pause.add_argument("--reason", required=True)
    resume = sub.add_parser("resume")
    resume.add_argument("scope")
    preview = sub.add_parser("rehearse", help="preview a release with the pinned Skills")
    preview.add_argument("request", type=Path)
    preview.add_argument("--skills", type=Path)
    preview.add_argument("--checkout", type=Path, required=True)
    preview.add_argument("--chart-diff", type=Path)
    change = sub.add_parser(
        "candidate", help="validate a scoped test and fix in a new local worktree"
    )
    change.add_argument("contract", type=Path)
    for arg in ("checkout", "tools", "cache", "test-patch", "fix-patch"):
        change.add_argument("--" + arg, type=Path, required=True)
    check = sub.add_parser(
        "verify-artifacts", help="check local release evidence against a trusted manifest"
    )
    check.add_argument("manifest", type=Path)
    check.add_argument("--checkout", type=Path, required=True)
    check.add_argument("--folder", type=Path, required=True)
    scope = sub.add_parser(
        "release-scope", help="compare a local candidate with public GitHub PR metadata"
    )
    scope.add_argument("--reader-id", type=int, required=True)
    scope.add_argument("--bot-login", required=True)
    scope.add_argument("--repo", type=repo_name, required=True)
    scope.add_argument("--checkout", type=Path, required=True)
    scope.add_argument("--previous", required=True)
    scope.add_argument("--version", required=True)
    scope.add_argument("--commit", required=True)
    return p


def report(store, folder):
    groups = buckets(store)
    output = folder / "reports"
    save(output / "queue.md", markdown(store))
    save(output / "weekly.json", canonical(weekly(store, now())))
    save(output / "queue.json", canonical(groups))
    save(output / "handoffs.json", canonical(handoffs(store)))
    notices = decision_digest(store)
    save(output / "notices.json", canonical(notices))
    return {
        "queues": {k: len(v) for k, v in groups.items()},
        "notice_count": len(notices["notices"]),
        "excluded": store.one("SELECT count(*) FROM tasks WHERE worker='private'")[0],
        "reports": str(output),
    }


def release_command(args, cache):
    if args.command == "rehearse":
        require(bool(cache) != bool(args.skills), "select either --skill-cache or --skills")
    raw = load(args.request)
    require(
        isinstance(raw, dict) and not {"skill_commit", "skill_checkout"} & raw.keys(),
        "invalid release input",
    )
    revision = SKILL_COMMIT
    saved = "fingerprint" in raw
    if saved:
        # A persisted plan is never rebuilt against today's main.
        require(
            args.command == "rehearse" and isinstance(raw.get("skill"), dict),
            "expected a saved release plan",
        )
        if cache:
            revision = raw["skill"]["commit"]
    elif cache:
        revision = refresh(cache)["commit"]
    path = cache.checkout(revision) if cache else getattr(args, "skills", None)
    request = raw if saved else plan(**raw, skill_commit=revision, skill_checkout=path)
    if args.command == "plan-release":
        return request, 0
    result = rehearse(
        request,
        path,
        args.checkout,
        args.chart_diff.read_bytes() if args.chart_diff else b"",
        skill_commit=revision,
    )
    return result, result["exit"]


def refresh(cache, *, force=False):
    info = cache.refresh(force=force)
    if info["error"]:
        print(
            "Skill refresh failed at " + info["error"] + ". Retaining the previous pin.",
            file=sys.stderr,
        )
    return info


def execute(args):
    action = args.command
    cache = SkillCache(args.skill_cache) if args.skill_cache else None
    if action in ("refresh-skills", "skills-status", "read-skill"):
        require(cache, "specify --skill-cache")
        if action == "skills-status":
            return cache.status(), 0
        if action == "read-skill":
            return cache.guide(args.name, args.commit), 0
        info = refresh(cache, force=args.force)
        return info, 2 if info["error"] else 0
    if action in ("plan-release", "rehearse"):
        return release_command(args, cache)
    if action == "verify-skills":
        require(bool(cache) != bool(args.checkout), "select a Skill cache or checkout")
        if cache:
            cache.checkout()
            return NAMES, 0
        return verify_checkout(args.checkout), 0
    # Use a single revision throughout the operation. Inspection never polls Skills.
    skills = None
    if cache and action in ("scan", "inspect", "candidate"):
        skills = refresh(cache) if action == "scan" else cache.status()
    revision = skills["commit"] if skills else SKILL_COMMIT
    if action == "release-scope":
        client = Github(args.reader_id, args.bot_login)
        return inventory(
            client, args.checkout, args.repo, args.previous, args.version, args.commit
        ), 0
    if action == "inspect":
        client = Github(
            args.reader_id, args.bot_login, load(args.responders) if args.responders else None
        )
        return inspect_item(
            client, args.repo, args.kind, args.number, args.expected_head, skill_commit=revision
        ), 0
    if action == "drill":
        return drill(), 0
    if action == "replay":
        return [replay(f) for f in args.scenarios], 0
    if action == "verify-artifacts":
        return verify_artifacts(load(args.manifest), args.checkout, args.folder), 0
    folder = args.state.resolve()
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    require(not folder.stat().st_mode & 0o077, "state directory must be private (0700)")
    with closing(Store(folder / "state.sqlite")) as store:
        if action == "candidate":
            return candidate(
                store,
                load(args.contract),
                args.checkout,
                folder,
                args.test_patch.read_bytes(),
                args.fix_patch.read_bytes(),
                args.tools,
                args.cache,
                skill_commit=revision,
            ), 0
        if action == "audit":
            return [dict(r) for r in store.con.execute("SELECT * FROM audit ORDER BY seq")], 0
        if action in ("pause", "resume"):
            if action == "pause":
                require(args.reason.strip(), "provide a pause reason")
            store.pause(args.scope, args.reason if action == "pause" else None, now())
            return {"scope": args.scope, "action": action, **report(store, folder)}, 0
        if action == "ancestry":
            return ancestry(store, args.repo, args.checkout), 0
        if action == "report":
            return report(store, folder), 0
        require(1 <= args.days <= 365, "invalid lookback")
        client = Github(
            args.reader_id, args.bot_login, load(args.responders) if args.responders else None
        )
        repos = client.org(args.org) if args.org else list(dict.fromkeys(args.repo))
        require(repos, "no public projects found")
        results = []
        for name in repos:
            try:
                r = run_scan(
                    store,
                    client,
                    name,
                    days=args.days,
                    discussions=args.discussions,
                    export=args.export,
                    full=args.full,
                )
            except Guard as exc:
                r = {"repo": name, "error": str(exc)}
            results.append(r)
            print(canonical(r), file=sys.stderr, flush=True)
        flows = report_health(store, client, args.workflow, now())
        result = {
            "repos": len(results),
            "workflows": flows,
            "new_handoffs": prepare(store, skill_commit=revision),
            **({"skills": skills} if skills else {}),
            **report(store, folder),
        }
        incomplete = any("error" in r for r in results) or any(
            f["status"] == "unavailable" for f in flows
        )
        return result, 2 if incomplete else 0


def main(argv=None):
    os.umask(0o077)
    try:
        result, code = execute(parser().parse_args(argv))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return code
    except (Guard, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(
            str(exc) if isinstance(exc, Guard) else f"Operation stopped ({type(exc).__name__})",
            file=sys.stderr,
        )
        return 2
