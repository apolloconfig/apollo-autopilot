"""Plan and rehearse the pinned release Skills. No publish mode exists here."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from .model import SHA, digest, require, timestamp
from .skills import RELEASE, SKILL_COMMIT, reference, verify_checkout

SERVER = "apolloconfig/apollo"
JAVA = SERVER + "-java"
HELM = SERVER + "-helm-chart"
QUICK = SERVER + "-quick-start"
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
GATES = {
    SERVER: (
        "PUSH_RELEASE_PR",
        "CREATE_PRERELEASE",
        "TRIGGER_PACKAGE_WORKFLOW",
        "TRIGGER_DOCKER_WORKFLOW",
        "PROMOTE_RELEASE",
        "CREATE_ANNOUNCEMENT_DISCUSSION",
        "MANAGE_MILESTONES",
        "PUSH_POST_RELEASE_PR",
    ),
    JAVA: (
        "PUSH_RELEASE_PR",
        "CREATE_PRERELEASE",
        "TRIGGER_RELEASE_WORKFLOW",
        "CREATE_ANNOUNCEMENT_DISCUSSION",
        "PUSH_POST_RELEASE_PR",
    ),
    QUICK: ("TRIGGER_SYNC_WORKFLOW", "TRIGGER_DOCKER_WORKFLOW"),
    HELM: ("REVIEW_CHART_DIFF", "PUSH_BRANCH", "CREATE_PR"),
}
CHANNELS = {
    SERVER: ("github-release", "docker", "discussion"),
    JAVA: ("github-release", "maven-central", "discussion"),
    QUICK: ("sync-pr", "docker", "github-release"),
    HELM: ("chart-pr", "chart-index"),
}


def plan(repo, version, commit, body, expires, *, skill_commit=SKILL_COMMIT, **options):
    require(
        repo in RELEASE and VERSION.fullmatch(version) and SHA.fullmatch(commit),
        "invalid release target",
    )
    require(isinstance(body, str) and body.strip(), "an exact announcement draft is required")
    timestamp(expires)
    keys = {"next_snapshot", "highlights", "branch", "previous", "chart_patch"}
    require(not set(options) - keys, "unexpected argument")
    args = ["run", "--dry-run"]
    if repo != HELM:
        args.extend(
            [
                "--skip-auth-check",
                "--release-version",
                version,
                "--state-file",
                ".git/preview.json",
            ]
        )
    if repo in (SERVER, JAVA):
        ns = options.get("next_snapshot", "")
        highlights = options.get("highlights", [])
        require(re.fullmatch(r"\d+\.\d+\.\d+-SNAPSHOT", ns), "invalid next snapshot")
        require(
            highlights
            and all(
                isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in highlights
            ),
            "select merged PRs",
        )
        args.extend(["--next-snapshot", ns, "--highlight-prs", ",".join(map(str, highlights))])
    if repo == SERVER:
        branch = options.get("branch", "master")
        require(branch in ("master", "2.x"), "unsupported server line")
        args.extend(["--target-branch", branch])
        if options.get("previous"):
            require(re.fullmatch(r"v\d+\.\d+\.\d+", options["previous"]), "bad previous tag")
            args.extend(["--previous-tag", options["previous"]])
    if repo == HELM:
        require(
            re.fullmatch(r"[a-f0-9]{64}", options.get("chart_patch", "")), "pin the chart diff"
        )
    request = {
        "repo": repo,
        "version": version,
        "commit": commit,
        "announcement_sha256": hashlib.sha256(body.encode()).hexdigest(),
        "expires": expires,
        "skill": reference(RELEASE[repo], skill_commit),
        "channels": list(CHANNELS[repo]),
        "gates": list(GATES[repo]),
        "options": options,
        "arguments": args,
    }
    return {**request, "fingerprint": digest(request)}


def next_step(request, receipts, at, *, skill_commit=SKILL_COMMIT):
    """Reconcile in order. Missing or uncertain evidence never implies success."""
    verify_plan(request, skill_commit=skill_commit)
    require(timestamp(at) < timestamp(request["expires"]), "expired plan")
    steps = request["gates"]
    require(not set(receipts) - set(steps), "receipt outside scope")
    for index, step in enumerate(steps):
        if step not in receipts:
            require(
                not any(s in receipts for s in steps[index + 1 :]), "missing earlier receipt"
            )
            return {"step": step, "state": "needs_skill_confirmation"}
        proof = receipts[step]
        require(
            proof["plan"] == request["fingerprint"] and proof.get("step") == step,
            "receipt drift",
        )
        if proof.get("status") != "verified" or not proof.get("evidence"):
            return {"step": step, "state": "reconcile"}
    return {"step": None, "state": "check_artifacts_and_acceptance"}


def verify_plan(request, *, skill_commit=SKILL_COMMIT):
    require(
        digest({k: v for k, v in request.items() if k != "fingerprint"})
        == request["fingerprint"],
        "plan changed",
    )
    require(
        isinstance(request.get("options"), dict) and "skill_commit" not in request["options"],
        "unexpected Skill override",
    )
    baseline = plan(
        request["repo"],
        request["version"],
        request["commit"],
        "preview",
        request["expires"],
        skill_commit=skill_commit,
        **request["options"],
    )
    for k in baseline.keys() - {"announcement_sha256", "fingerprint"}:
        require(request[k] == baseline[k], "unapproved release arguments")


def rehearse(request, skills, checkout, chart_diff=b"", *, skill_commit=SKILL_COMMIT):
    """Use a throwaway clone. Some Skills create drafts even in dry-run mode."""
    verify_plan(request, skill_commit=skill_commit)
    verify_checkout(skills, skill_commit)
    repo = request["repo"]
    script = Path(skills).resolve() / RELEASE[repo] / "scripts" / "release_flow.py"
    with tempfile.TemporaryDirectory(prefix="release-preview-") as folder:
        tmp = Path(folder)
        local = tmp / repo.split("/")[1]
        env = {
            "HOME": folder,
            "PATH": os.environ["PATH"],
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_ALLOW_PROTOCOL": "file",
            "GH_CONFIG_DIR": str(tmp / "gh"),
            "LC_ALL": "C",
            "PYTHONUTF8": "1",
            "GH_NO_UPDATE_NOTIFIER": "1",
        }

        def git(*args, body=None):
            return subprocess.run(
                ["git", *args],
                cwd=tmp,
                env=env,
                input=body,
                check=True,
                capture_output=True,
                timeout=120,
            ).stdout

        git(
            "clone",
            "--quiet",
            "--no-checkout",
            "--no-hardlinks",
            str(Path(checkout).resolve()),
            str(local),
        )
        git(
            "-C",
            str(local),
            "remote",
            "set-url",
            "origin",
            "https://github.com/" + repo + ".git",
        )
        git("-C", str(local), "switch", "--detach", request["commit"])
        if repo == HELM:
            require(
                hashlib.sha256(chart_diff).hexdigest() == request["options"]["chart_patch"],
                "chart patch changed",
            )
            git("-C", str(local), "apply", "-", body=chart_diff)
            files = git("-C", str(local), "diff", "--name-only", "HEAD").decode().splitlines()
            require(
                sorted(files) == ["apollo-portal/Chart.yaml", "apollo-service/Chart.yaml"],
                "unexpected chart paths",
            )
            for chart in files:
                version = re.search(
                    r"^version:\s*(\S+)", (local / chart).read_text(), re.MULTILINE
                )
                require(version and version[1] == request["version"], "chart version mismatch")
        # The upstream dry runs still request metadata, including generate-notes.
        # Keep the playback offline, visibly exclude contributor enrichment.
        tags = git("-C", str(local), "tag", "--merged", "HEAD").decode().splitlines()
        (tmp / "context.json").write_text(
            json.dumps({"repo": repo, "version": request["version"], "tags": tags})
        )
        shim = tmp / "gh"
        shim.write_text(
            "#!"
            + sys.executable
            + "\n"
            + Path(__file__).with_name("rehearsal_gh.py").read_text()
        )
        shim.chmod(0o700)
        env.update(PATH=folder + os.pathsep + env["PATH"], GH_CONFIG_DIR=str(tmp / "config"))
        p = subprocess.run(
            [sys.executable, "-B", str(script), *request["arguments"]],
            cwd=local,
            env=env,
            capture_output=True,
            timeout=180,
            text=True,
        )
        require(
            not (tmp / "unsupported").exists(),
            "unexpected GitHub operation in release rehearsal",
        )
        return {
            "metadata": "offline tags and changelog, no contributor enrichment",
            "mode": "dry-run",
            "plan": request["fingerprint"],
            "skill": request["skill"],
            "exit": p.returncode,
            "log": p.stdout + p.stderr,
        }
