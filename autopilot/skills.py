"""Resolve an audited Skill revision without executing repository instructions."""

import subprocess
from pathlib import Path

from .model import require

SKILL_REPO = "https://github.com/apolloconfig/apollo-skills"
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
    "apolloconfig/apollo": "apollo-release",
    "apolloconfig/apollo-java": "apollo-java-release",
    "apolloconfig/apollo-quick-start": "apollo-quick-start-release",
    "apolloconfig/apollo-helm-chart": "apollo-helm-chart-release",
}


def reference(name):
    require(name in {*SKILLS.values(), *RELEASE.values()}, "unknown skill")
    return {
        "name": name,
        "commit": SKILL_COMMIT,
        "url": f"{SKILL_REPO}/blob/{SKILL_COMMIT}/{name}/SKILL.md",
    }


def verify_checkout(path):
    path = Path(path).resolve()

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(path), *args], text=True, timeout=20
        ).strip()

    require(git("rev-parse", "HEAD") == SKILL_COMMIT, "unexpected Skill commit")
    require(
        not git("status", "--porcelain", "--untracked-files=all", "--ignored"),
        "dirty Skill checkout",
    )
    names = sorted({*SKILLS.values(), *RELEASE.values()})
    for name in names:
        entry = path / name / "SKILL.md"
        require(
            entry.is_file()
            and entry.resolve() == entry
            and "name: " + name in entry.read_text(),
            "invalid Skill entry",
        )
    return names
