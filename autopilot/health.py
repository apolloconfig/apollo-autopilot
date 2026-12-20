"""Check independent GitHub Actions producers without dispatching or retrying them."""

import subprocess

from .model import repo_name, require


def workflow_health(client, selector):
    repo, raw = selector.rsplit("/", 1)
    repo_name(repo)
    require(raw.isdecimal() and raw.isascii() and int(raw) > 0, "use a numeric workflow ID")
    meta = client._api("repos/" + repo, "--jq", "{full_name,visibility}")
    require(meta == {"full_name": repo, "visibility": "public"}, "public repository required")
    path = f"repos/{repo}/actions/workflows/{int(raw)}"
    flow = client._api(path, "--jq", "{id,state}")
    require(flow["id"] == int(raw), "workflow changed")
    runs = client._api(
        path + "/runs?per_page=10&status=completed",
        "--jq",
        "[.workflow_runs[]|{id,created_at,conclusion}]",
    )
    streak = 0
    for r in runs:
        if r["conclusion"] not in (
            "failure",
            "timed_out",
            "startup_failure",
            "action_required",
        ):
            break
        streak += 1
    state = (
        "disabled"
        if flow["state"] != "active"
        else "failed"
        if streak
        else "last_run_succeeded"
        if runs and runs[0]["conclusion"] == "success"
        else "unknown"
    )
    return {
        "selector": selector,
        "status": state,
        "consecutive_failures_in_sample": streak,
        "sample": len(runs),
        "last": runs[0]["created_at"] if runs else None,
        "url": f"https://github.com/{repo}/actions/runs/{int(runs[0]['id'])}" if runs else None,
    }


def report_health(store, client, selectors, at):
    results = []
    for selector in selectors:
        try:
            result = workflow_health(client, selector)
        except (ValueError, KeyError, OSError, subprocess.SubprocessError):
            result = {"selector": selector, "status": "unavailable"}
        with store.transaction():
            store.record(at, "workflow", selector, result)
        results.append(result)
    return results


def health_alerts(store):
    import json

    rows = store.con.execute(
        """SELECT detail FROM audit WHERE seq IN
        (SELECT max(seq) FROM audit WHERE event='workflow' GROUP BY object) ORDER BY object"""
    )
    return [
        x for row in rows if (x := json.loads(row["detail"]))["status"] != "last_run_succeeded"
    ]
