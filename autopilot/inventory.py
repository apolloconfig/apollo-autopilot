"""Compare a pinned release range with the project's changelog and milestone."""

import re

from .development import git
from .github import nodes, truncated
from .model import SHA, digest, require
from .release import JAVA, SERVER, VERSION

BATCH = 20
LIMIT = 500
PR_FIELDS = """
... on Commit {
  oid
  associatedPullRequests(first:10) {
    totalCount nodes { repository {nameWithOwner} state number mergeCommit {oid} milestone {number} }
  }
}
"""


def changes_at(checkout, repo, version, commit, previous):
    require(repo in (JAVA, SERVER), "only projects with a supported CHANGES.md")
    require(SHA.fullmatch(commit) and VERSION.fullmatch(version), "pin the candidate")
    require(
        previous.startswith("v")
        and VERSION.fullmatch(previous[1:])
        and tuple(map(int, previous[1:].split("."))) < tuple(map(int, version.split("."))),
        "specify an earlier stable tag",
    )
    require(
        git(checkout, "rev-parse", "--is-shallow-repository").strip() == b"false",
        "full checkout required",
    )
    origin = git(checkout, "remote", "get-url", "origin").decode().strip().removesuffix(".git")
    require(origin in ("https://github.com/" + repo, "git@github.com:" + repo), "wrong origin")
    base = (
        git(checkout, "rev-parse", "--verify", f"refs/tags/{previous}^{{commit}}")
        .decode()
        .strip()
    )
    history = (
        git(checkout, "rev-list", "--first-parent", f"--max-count={LIMIT + 1}", commit)
        .decode()
        .splitlines()
    )
    require(
        base in history and history[0] == commit and base != commit,
        "expected a first-parent release range of 1 to 500 commits",
    )
    commits = history[: history.index(base)][::-1]
    text = git(checkout, "show", commit + ":CHANGES.md").decode()
    prefix = "Apollo Java " if repo == JAVA else "Apollo "
    headings = re.findall(r"(?m)^Apollo (?:Java )?[0-9]+\.[0-9]+\.[0-9]+[ \t]*$", text)
    require([s.strip() for s in headings] == [prefix + version], "unexpected changelog version")
    root = re.escape("https://github.com/" + repo)
    listed = [int(n) for n in re.findall(root + r"/pull/([1-9][0-9]*)(?=[)\s?#]|$)", text)]
    milestones = set(re.findall(root + r"/milestone/([1-9][0-9]*)(?=[)\s?#]|$)", text))
    require(len(milestones) <= 1, "ambiguous milestone")
    milestone = int(milestones.pop()) if milestones else None
    return base, commits, listed, milestone


def merged(client, repo, commits, previous, base):
    for start in range(0, len(commits), BATCH):
        batch = commits[start : start + BATCH]
        fields = "nameWithOwner visibility isArchived isDisabled isFork "
        fields += f'release(tagName:"{previous}"){{isDraft isPrerelease tagCommit{{oid}}}} '
        fields += " ".join(
            f'c{i}:object(oid:"{oid}"){{{PR_FIELDS}}}' for i, oid in enumerate(batch)
        )
        data = client._query(repo, fields)
        version = data["release"]
        require(
            not any(data[k] for k in ("isArchived", "isDisabled", "isFork"))
            and version
            and not version["isDraft"]
            and not version["isPrerelease"]
            and (version["tagCommit"] or {}).get("oid") == base,
            "verify the stable release and its local tag",
        )
        for i, oid in enumerate(batch):
            obj = data[f"c{i}"]
            require(obj and obj["oid"] == oid, "candidate history not available on GitHub")
            conn = obj.get("associatedPullRequests")
            require(conn and "nodes" in conn and "totalCount" in conn, "missing PR metadata")
            matches = [
                pr
                for pr in nodes(conn)
                if pr["state"] == "MERGED"
                and pr["repository"]["nameWithOwner"] == repo
                and (pr["mergeCommit"] or {}).get("oid") == oid
            ]
            # A reference in a commit message does not establish a merge.
            if truncated(conn) or len(matches) != 1:
                yield oid, None, None
            else:
                pr = matches[0]
                yield oid, pr["number"], (pr["milestone"] or {}).get("number")


def inventory(client, checkout, repo, previous, version, commit):
    """Collect discrepancies for a maintainer. Nothing is accepted or published."""
    base, commits, listed, milestone = changes_at(checkout, repo, version, commit, previous)
    rows = []
    found = set()
    for oid, number, assigned in merged(client, repo, commits, previous, base):
        files = git(
            checkout,
            "diff",
            "--no-ext-diff",
            "--no-renames",
            "--name-only",
            "-z",
            oid + "^1",
            oid,
        )
        paths = files.split(b"\0")
        surfaces = []
        if any(b"/src/main/" in b"/" + p for p in paths):
            surfaces.append("main_sources")
        if any(p.split(b"/")[-1] == b"pom.xml" for p in paths):
            surfaces.append("maven")
        if any(p.startswith(b".github/") for p in paths):
            surfaces.append("github")
        if number is not None:
            found.add(number)
        rows.append(
            {
                "commit": oid,
                "pr": number,
                "listed": number in listed if number else None,
                "milestone": assigned,
                "surfaces": surfaces,
            }
        )
    report = {
        "schema": 1,
        "repo": repo,
        "previous": previous,
        "base": base,
        "version": version,
        "commit": commit,
        "milestone": milestone,
        "commits": rows,
        "unmatched_commits": [r["commit"] for r in rows if r["pr"] is None],
        "unlisted": sorted(found - set(listed)),
        "listed_without_exact_merge": sorted(set(listed) - found),
        "duplicate_links": sorted(n for n in set(listed) if listed.count(n) > 1),
        "other_or_missing_milestone": sorted(
            r["pr"] for r in rows if r["pr"] and milestone and r["milestone"] != milestone
        ),
        "capabilities": [],
    }
    return {**report, "fingerprint": digest(report)}
