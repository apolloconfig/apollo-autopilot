"""Offline stand-in for metadata lookups made by the release notes helpers.

This program runs in a temporary directory, with no network client or credentials.
It supplies a compare link and tags. Optional PR data falls back to CHANGES.md.
"""

import json
import re
import sys
from pathlib import Path


def reply(args, meta):
    repo = meta["repo"]
    if args == ["api", f"repos/{repo}/releases?per_page=100"]:
        return [{"tag_name": t} for t in meta["tags"]]
    if args[:4] == ["api", "-X", "POST", f"repos/{repo}/releases/generate-notes"]:
        tag = "v" + meta["version"]
        previous = next(
            (s.split("=", 1)[1] for s in args if s.startswith("previous_tag_name=")), None
        )
        if previous:
            body = f"**Full Changelog**: https://github.com/{repo}/compare/{previous}...{tag}"
        else:
            body = ""
        return {"name": tag, "body": body}
    if (
        len(args) == 2
        and args[0] == "api"
        and re.fullmatch(
            "repos/" + re.escape(repo) + r"/pulls/\d+/files\?per_page=100", args[1]
        )
    ):
        return []
    if (
        len(args) == 7
        and args[:2] == ["pr", "view"]
        and args[2].isdigit()
        and args[3:6] == ["--repo", repo, "--json"]
    ):
        return {}
    raise ValueError("unsupported offline request")


if __name__ == "__main__":
    folder = Path(__file__).parent
    try:
        print(
            json.dumps(reply(sys.argv[1:], json.loads((folder / "context.json").read_text())))
        )
    except ValueError:
        (folder / "unsupported").touch()
        sys.exit(2)
