"""Pinned references to the trusted Apollo Skills repository."""

import ast
import os
import re
import subprocess
from pathlib import Path

from .checkpoints import GATES, HELM, JAVA, QUICK, SERVER, checkpoints, require_preserved
from .model import SHA, require

SKILL_REPO = "https://github.com/apolloconfig/apollo-skills"
# Offline deployments keep using this revision. Online updates must descend from it.
SKILL_COMMIT = "ff22c87554e0cc130f08aef0606ebe61c807f480"
SKILLS = {
    "triage": "apollo-issue-review",
    "diagnose": "apollo-issue-review",
    "qualify": "apollo-issue-to-pr",
    "scope": "apollo-issue-review",
    "assist": "apollo-issue-review",
    "steward": "apollo-pr-review",
    "review": "apollo-pr-review",
    "wait": "apollo-community-review",
    "track": "apollo-community-review",
    "verify": "apollo-community-review",
    "follow_up": "apollo-issue-review",
}
RELEASE = {
    SERVER: "apollo-release",
    JAVA: "apollo-java-release",
    QUICK: "apollo-quick-start-release",
    HELM: "apollo-helm-chart-release",
}
NAMES = sorted({*SKILLS.values(), *RELEASE.values()})


def reference(name, commit=SKILL_COMMIT):
    require(name in NAMES, "unknown skill")
    require(isinstance(commit, str) and SHA.fullmatch(commit), "invalid Skill revision")
    return {
        "name": name,
        "commit": commit,
        "url": f"{SKILL_REPO}/blob/{commit}/{name}/SKILL.md",
    }


def git(path, *args, timeout=20):
    """Use the deployment Git, without user remotes, credentials, templates or hooks."""
    return (
        subprocess.run(
            [
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "core.fsmonitor=false",
                "-c",
                "http.followRedirects=false",
                *args,
            ],
            cwd=path,
            stdin=subprocess.DEVNULL,
            check=True,
            capture_output=True,
            timeout=timeout,
            env={
                "PATH": os.environ["PATH"],
                "LC_ALL": "C",
                **{
                    k: v
                    for k, v in os.environ.items()
                    if k.lower() in ("https_proxy", "http_proxy", "all_proxy", "no_proxy")
                },
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_OPTIONAL_LOCKS": "0",
            },
        )
        .stdout.decode("utf-8")
        .strip()
    )


def verify_checkout(path, commit=SKILL_COMMIT):
    verified_gates(path, commit)
    return NAMES.copy()


def verified_gates(path, commit):
    """Check the complete checkout and return its ordered confirmation requirements."""
    path = Path(path).resolve(strict=True)
    require(git(path, "rev-parse", "--show-toplevel") == str(path), "invalid Skills root")
    require(git(path, "rev-parse", "HEAD") == commit, "unexpected Skill commit")
    require(
        not git(path, "status", "--porcelain", "--untracked-files=all", "--ignored"),
        "dirty Skill checkout",
    )
    tree = git(path, "ls-tree", "-r", "HEAD").splitlines()
    require(
        tree and all(line.startswith(("100644 blob ", "100755 blob ")) for line in tree),
        "links and submodules are not allowed in Skills",
    )
    releases = {}
    repos = {name: repo for repo, name in RELEASE.items()}
    gates = {}
    for name in NAMES:
        entry = path / name / "SKILL.md"
        require(
            entry.is_file() and entry.resolve() == entry and entry.stat().st_size <= 65536,
            "invalid Skill entry",
        )
        text = entry.read_text(encoding="utf-8")
        header, sep, body = text.partition("\n---\n")
        require(
            header.startswith("---\n")
            and sep
            and body.strip()
            and re.findall(r"^name:[ \t]*(.*)$", header, re.MULTILINE) == [name],
            "invalid Skill metadata",
        )
        if name in repos:
            script = entry.parent / "scripts" / "release_flow.py"
            require(script.is_file() and script.resolve() == script, "missing release script")
            releases[script] = (repos[name], body)
    # Check the syntax of helpers too. Refresh must never import or run upstream code.
    for script in path.glob("*/scripts/**/*.py"):
        require(script.is_file() and script.resolve() == script, "invalid Skill script")
        try:
            source = script.read_bytes()
            compile(source, str(script), "exec", dont_inherit=True)
            if script in releases:
                repo, guide = releases[script]
                syntax = ast.parse(source)
                gates[repo] = checkpoints(repo, guide, syntax)
                require(
                    any(
                        isinstance(n, ast.Constant) and n.value == "--dry-run"
                        for n in ast.walk(syntax)
                    ),
                    "missing release dry run",
                )
        except (SyntaxError, RecursionError) as exc:
            raise ValueError("invalid Skill script") from exc
    require_preserved(GATES, gates)
    return gates
