"""Read-only GitHub collection. Avoid persisting arbitrary issue or comment text."""

import json
import re
import subprocess
import time
from urllib.parse import quote

from .model import Guard, NAME, SHA, add, digest, item_id, repo_name, require

PAGE = "pageInfo { hasNextPage endCursor }"
AUTHOR = "author { __typename login ... on User { databaseId } }"
COMMENT = AUTHOR + " authorAssociation createdAt updatedAt body"
COMMON = "number title createdAt updatedAt " + AUTHOR
THREAD = "comments(last:20) { totalCount nodes { " + COMMENT + " } }"
LABELS = "labels(first:40){totalCount nodes{name}}"
FIELDS = {
    "issue": COMMON
    + " state closedAt "
    + LABELS
    + THREAD
    + """
      assignees(first:10){totalCount nodes{login}}
      timelineItems(last:25,itemTypes:[CROSS_REFERENCED_EVENT,CLOSED_EVENT,REOPENED_EVENT]){
        totalCount nodes{
          ... on CrossReferencedEvent { source { ... on PullRequest { number url state } } }
          ... on ClosedEvent { closer { ... on PullRequest { number url state } } }
        }
      }""",
    "pr": COMMON
    + " state closedAt "
    + LABELS
    + THREAD
    + """
      mergedAt mergeCommit{oid} headRefOid headRefName baseRefName baseRefOid
      headRepository { nameWithOwner visibility } isDraft reviewDecision mergeable mergeStateStatus
      closingIssuesReferences(first:25){totalCount nodes{number url}}
      commits(last:1){nodes{commit{oid statusCheckRollup{state contexts(first:80){
        totalCount nodes{
          ... on CheckRun { name conclusion status checkSuite{app{slug}} }
          ... on StatusContext { context state }
        }
      }}}}}
      reviewThreads(first:80){totalCount nodes{isResolved comments(first:1){nodes{state}}}}
      reviews(last:40){totalCount nodes{author{__typename login} state commit{oid} submittedAt}}
    """,
    "discussion": COMMON
    + " closed answer{url} comments(last:20){totalCount nodes{"
    + COMMENT
    + " replies(last:10){totalCount nodes{"
    + COMMENT
    + "}}}}",
}

META = """
nameWithOwner isArchived isDisabled visibility isFork hasDiscussionsEnabled
defaultBranchRef {name target {oid}}
releases(first:20,orderBy:{field:CREATED_AT,direction:DESC}){
  nodes{tagName isDraft isPrerelease publishedAt tagCommit{oid}}
}
"""


def nodes(conn):
    return (conn or {}).get("nodes", [])


def truncated(conn):
    return (conn or {}).get("totalCount", 0) > len(nodes(conn))


def user(node):
    return (node.get("author") or {}).get("login", "")


def machine(node, bot):
    return (node.get("author") or {}).get("__typename") != "User" or user(
        node
    ).lower() == bot.lower()


def responder(comment, roster=None):
    # GitHub may hide membership from a reader outside the organization.
    # A pinned roster only classifies responses, never permissions.
    if roster is not None:
        return (comment.get("author") or {}).get("databaseId") in roster
    return comment.get("authorAssociation") in {"OWNER", "MEMBER", "COLLABORATOR"}


def validated_roster(config):
    require(isinstance(config, dict), "responder map must be an object")
    for repo, ids in config.items():
        repo_name(repo)
        require(
            isinstance(ids, list)
            and all(
                isinstance(uid, int) and not isinstance(uid, bool) and uid > 0 for uid in ids
            ),
            "use numeric responder IDs",
        )
    return {repo: frozenset(ids) for repo, ids in config.items()}


def comment_facts(node, bot, roster=None):
    comments = list(nodes(node["comments"]))
    short = truncated(node["comments"]) or any(truncated(c.get("replies")) for c in comments)
    comments += [r for c in comments for r in nodes(c.get("replies"))]
    people = sorted([c for c in comments if not machine(c, bot)], key=lambda c: c["createdAt"])
    last = people[-1] if people else {}
    prose = re.sub(r"https?://[^\s)]+|\x60[^\x60]+\x60", "", last.get("body", ""))
    answered = bool(last and user(last) != user(node) and responder(last, roster))
    stable = [
        (user(c), c["createdAt"], c.get("updatedAt"), c.get("body", ""), responder(c, roster))
        for c in comments
    ]
    claim = re.compile(
        r"我(?:想|可以|来|准备|正在|已经|愿意).{0,7}(?:修复|解决|认领|提交|处理|试试|提.?pr)|"
        r"\b(?:i(?:'d like to| will|'ll| can| am|.m)?|let me|can i)\s+"
        r"(?:take|fix|handle|work(?:ing)? on|send a pr|submit a pr|pick this up)\b",
        re.I,
    )
    return {
        "comment_count": node["comments"]["totalCount"],
        "thread_digest": digest(stable),
        "partial_comments": short,
        "last_human": last.get("createdAt"),
        "question": bool(
            re.search(
                r"[?？]|release (?:a|date)|still (?:fails|broken)|doesn.t work|please help|再现|复现|仍然|何时|尚未|没解决|报错|失败",
                prose,
                re.I,
            )
        ),
        "acknowledgment": bool(
            re.search(
                r"^(?:thanks|thank you|great to see|谢谢|感谢|已解决)",
                last.get("body", "").strip(),
                re.I,
            )
        ),
        "last_by_staff": answered,
        "first_response": next((c["createdAt"] for c in people if user(c) != user(node)), None),
        "claim_signal": any(claim.search(c["body"]) for c in people),
        "needs_information": bool(
            answered
            and re.search(
                r"[?？]|请.{0,12}(?:提供|补充|补一下|给出|确认|贴一下)|could you|please (?:provide|share)",
                last.get("body", ""),
                re.I,
            )
        ),
    }


def pr_facts(n, bot):
    commits = nodes(n["commits"])
    commit = commits[-1]["commit"] if commits else {}
    rollup = commit.get("statusCheckRollup") or {}
    contexts = rollup.get("contexts")
    head = n["headRefOid"]
    checks = sorted(
        [
            [
                c.get("name", c.get("context", "")),
                ((c.get("checkSuite") or {}).get("app") or {}).get("slug", ""),
                c.get("conclusion") or c.get("state") or c.get("status", "UNKNOWN"),
            ]
            for c in nodes(contexts)
        ]
    )
    # A reviewer can see their own draft. Its threads are not public feedback.
    reviews = [r for r in nodes(n["reviews"]) if r["state"] != "PENDING"]
    threads = [
        t
        for t in nodes(n["reviewThreads"])
        if not any(c["state"] == "PENDING" for c in nodes(t.get("comments")))
    ]
    latest = {}
    for r in reviews:
        if not machine(r, bot) and r["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[user(r)] = r
    origin = n.get("headRepository") or {}
    return {
        "base": n["baseRefName"],
        "base_oid": n["baseRefOid"],
        "head": head,
        "source": origin.get("nameWithOwner") if origin.get("visibility") == "PUBLIC" else None,
        "source_branch": n["headRefName"],
        "draft": n["isDraft"],
        "decision": n["reviewDecision"],
        "mergeable": n["mergeable"],
        "merge_state": n["mergeStateStatus"],
        "merged_at": n["mergedAt"],
        "merge_oid": (n["mergeCommit"] or {}).get("oid"),
        "checks": checks,
        "rollup": rollup.get("state"),
        "checked_head": commit.get("oid"),
        "partial_checks": truncated(contexts),
        "unresolved": sum(not t["isResolved"] for t in threads),
        "partial_reviews": truncated(n["reviewThreads"]) or truncated(n["reviews"]),
        "review_digest": digest(reviews),
        "requested": any(r["state"] == "CHANGES_REQUESTED" for r in latest.values()),
        "approvals": sorted(
            author
            for author, r in latest.items()
            if r["state"] == "APPROVED"
            and (r.get("commit") or {}).get("oid") == head
            and author != user(n)
        ),
        "issues": sorted(
            x["number"]
            for x in nodes(n["closingIssuesReferences"])
            if x["url"].startswith("https://github.com/" + n["repo"] + "/issues/")
        ),
    }


def normalize(name, kind, n, bot, roster=None):
    item = {
        "id": item_id(name, kind, n["number"]),
        "repo": name,
        "number": n["number"],
        "kind": kind,
        "title": n["title"],
        "author": user(n),
        "machine": machine(n, bot),
        "created": n["createdAt"],
        "updated": n["updatedAt"],
        "closed": n.get("closedAt"),
        "state": n.get("state") or ("CLOSED" if n.get("closed") else "OPEN"),
        "labels": sorted(label["name"].casefold() for label in nodes(n.get("labels"))),
        **comment_facts(n, bot, roster),
    }
    if kind == "pr":
        item.update(pr_facts({**n, "repo": name}, bot))
        # A submitted review can precede any top-level human comment.
        for r in nodes(n["reviews"]):
            at = r.get("submittedAt")
            if at and r["state"] != "PENDING" and not machine(r, bot) and user(r) != user(n):
                item["first_response"] = min(item["first_response"] or at, at)
    elif kind == "issue":
        refs = [
            ref
            for t in nodes(n["timelineItems"])
            for ref in [t.get("source"), t.get("closer")]
            if ref and ref.get("url", "").startswith("https://github.com/" + name + "/pull/")
        ]
        item.update(
            assigned=n["assignees"]["totalCount"] > 0,
            linked=sorted(
                set(ref["number"] for ref in refs if ref["state"] in ("OPEN", "MERGED"))
            ),
            partial_links=truncated(n["timelineItems"]) or truncated(n["labels"]),
        )
    else:
        item["answered"] = bool(n["answer"])
    if re.search(
        r"(?i)\b(?:CVE-\d+|GHSA-|vulnerabilit(?:y|ies)|security risk|security report)|安全风险|安全漏洞|漏洞报告",
        n["title"],
    ) or {"security", "vulnerability"} & set(item["labels"]):
        return {k: item[k] for k in ("id", "repo", "kind", "number", "state", "updated")} | {
            "private": True
        }
    return item


class Github:
    """Fixed read operations only. Bind the reader to an immutable user ID."""

    def __init__(self, reader_id, bot, responders=None):
        require(NAME.fullmatch(bot), "invalid machine login")
        self.bot = bot
        self.responders = validated_roster(responders if responders is not None else {})
        identity = self._api("user", "--jq", "{id,login}")
        require(
            isinstance(reader_id, int)
            and not isinstance(reader_id, bool)
            and reader_id > 0
            and identity["id"] == reader_id,
            "reader ID mismatch",
        )
        self.login = identity["login"]

    @staticmethod
    def _api(*args):
        for attempt in range(3):
            try:
                p = subprocess.run(
                    ["gh", "api", "--hostname", "github.com", *args],
                    capture_output=True,
                    timeout=75,
                )
            except subprocess.TimeoutExpired:
                if attempt == 2:
                    raise
            else:
                if not p.returncode or not re.search(
                    rb"(?:HTTP 50[0234]|EOF|TLS handshake|connection reset|connection refused|timed out|i/o timeout)",
                    p.stderr,
                ):
                    break
            if attempt < 2:
                time.sleep(2**attempt)
        if p.returncode:
            found = re.search(rb"HTTP (\d{3})", p.stderr + p.stdout)
            code = found[1].decode() if found else "unavailable"
            raise Guard("GitHub read failed: " + code)
        value = json.loads(p.stdout)
        if isinstance(value, dict) and value.get("errors"):
            raise Guard("incomplete GitHub response")
        return value

    def org(self, owner):
        require(NAME.fullmatch(owner), "invalid owner")
        pages = self._api(
            f"orgs/{owner}/repos?type=public&per_page=100", "--paginate", "--slurp"
        )
        return sorted(
            repo_name(r["full_name"])
            for page in pages
            for r in page
            if r["visibility"] == "public"
            and not any(r[k] for k in ("disabled", "archived", "fork"))
            and "ghsa-" not in r["name"].lower()
            and (not r["name"].startswith(".") or r["name"] == ".github")
        )

    def _query(self, name, fields):
        owner, repo = repo_name(name).split("/")
        query = "query($o:String!,$r:String!){repository(owner:$o,name:$r){" + fields + "}}"
        data = self._api(
            "graphql", "-f", "query=" + query, "-f", "o=" + owner, "-f", "r=" + repo
        )["data"]["repository"]
        require(
            data and data["nameWithOwner"] == name and data["visibility"] == "PUBLIC",
            "repository moved, private or unavailable",
        )
        return data

    def _list(self, name, kind, cutoff, opened=False):
        collection = {"issue": "issues", "pr": "pullRequests", "discussion": "discussions"}[
            kind
        ]
        params = "states:[OPEN]," if opened else ""
        params += (
            "first:"
            + ("12" if kind == "pr" else "30")
            + ",orderBy:{field:UPDATED_AT,direction:DESC}"
        )
        seen = set()
        after = ""
        while True:
            fields = f"nameWithOwner visibility items:{collection}({params}{after}){{{PAGE} nodes{{{FIELDS[kind]}}}}}"
            batch = self._query(name, fields)["items"]
            for n in nodes(batch):
                if not opened and n["updatedAt"] < cutoff:
                    return
                yield normalize(name, kind, n, self.bot, self.responders.get(name))
            info = batch["pageInfo"]
            if not info["hasNextPage"]:
                return
            cursor = info["endCursor"]
            require(cursor and cursor not in seen, "invalid pagination")
            seen.add(cursor)
            after = ",after:" + json.dumps(cursor)

    @staticmethod
    def stable_releases(meta):
        return [
            {"tag": r["tagName"], "published": r["publishedAt"], "oid": r["tagCommit"]["oid"]}
            for r in nodes(meta["releases"])
            if not r["isDraft"]
            and not r["isPrerelease"]
            and r["publishedAt"]
            and r["tagCommit"]
        ]

    def capture(self, name, at, since=None, days=35, discussions=False):
        meta = self._query(name, META)
        require(
            not any(meta[k] for k in ("isArchived", "isDisabled", "isFork")),
            "inactive repository",
        )
        branch = meta["defaultBranchRef"]
        require(branch, "empty repository")
        cutoff = add(since, minutes=-15) if since else add(at, days=-days)
        items = {}
        for kind in ("issue", "pr"):
            # Open work needs a refresh even when CI changes without updatedAt.
            for opened in (True, False):
                for i in self._list(name, kind, cutoff, opened):
                    items[i["id"]] = i
        if discussions and meta["hasDiscussionsEnabled"]:
            for i in self._list(name, "discussion", cutoff):
                items[i["id"]] = i
        # A reply can reactivate a closed issue whose PR is older than the horizon.
        for i in list(items.values()):
            if (
                i.get("closed")
                and (i.get("last_human") or "") > i["closed"]
                and not i["last_by_staff"]
            ):
                for number in i.get("linked", []):
                    key = item_id(name, "pr", number)
                    if key not in items:
                        fields = f"nameWithOwner visibility pr:pullRequest(number:{number}){{{FIELDS['pr']}}}"
                        linked = self._query(name, fields)["pr"]
                        if linked:
                            items[key] = normalize(
                                name, "pr", linked, self.bot, self.responders.get(name)
                            )
        versions = self.stable_releases(meta)
        return {
            "schema": 1,
            "repo": name,
            "at": at,
            "since": cutoff,
            "branch": branch["name"],
            "oid": branch["target"]["oid"],
            "releases": versions,
            "discussions": bool(discussions and meta["hasDiscussionsEnabled"]),
            "items": list(items.values()),
        }

    def contains(self, repo, merged, tag_oid):
        require(SHA.fullmatch(merged) and SHA.fullmatch(tag_oid), "bad comparison")
        result = self._api(
            f"repos/{repo_name(repo)}/compare/{quote(merged)}...{quote(tag_oid)}?per_page=1",
            "--jq",
            "{status}",
        )
        return result["status"] in ("ahead", "identical")
