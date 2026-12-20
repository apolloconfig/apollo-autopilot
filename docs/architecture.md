# Architecture

The coordinator reconciles public evidence with private work. Existing GitHub Actions handle first responses and PR events. A separate worker can scan after an event or when an operator asks. Only the worker needs durable state. GitHub keeps the public history of contributions.

```mermaid
flowchart LR
  G[GitHub issues, PRs, discussions and releases] --> R[Read-only collector]
  A[Existing event handlers] --> G
  A --> H[Workflow status]
  R --> S[(Private SQLite)]
  H --> S
  S --> P[Policy and routing]
  P --> W[Skill handoffs]
  W --> L[Isolated local validation]
  P --> D[Decision preview]
  D --> B[Private notification adapter]
  B --> O[Operator]
  O --> V[Verified reply and fresh evidence]
  V --> S
  O --> U[Protected review and release controls]
```

## Invariants

1. A GitHub event is a hint to refresh an allowed repository. Free text never selects an executable, recipient, credential or release target.
2. A repository commits its new watermark and tasks in one SQLite transaction. The timestamp comes from the **start** of the scan. Overlap and a full refresh of open issues and PRs catch missed events and changed CI.
3. A task is keyed by repository, object kind and number. A revision binds the observation to routing, relevant related work, the base commit for development or decisions, and release evidence for delivery tracking. Replaying the same facts creates no new task or handoff.
4. Scan failures retain the last good watermark. A failed repository drops out of actionable reports until refreshed. A previously open item that disappears from the snapshot blocks a partial update. Refresh with a wider window and inspect transfers or deletions before recovering.
5. A lease uses an opaque ownership token. An expired worker cannot finish an operation for the next owner. Local development locks the issue across candidate revisions. An operator should designate a single branch writer when adding an external executor.
6. A decision and its operation reservation are consumed transactionally. A pending or uncertain effect blocks a second operation for the same recipient or task and action. A confirmed send proves delivery only.
7. A tag must refer to the observed commit. Git ancestry establishes inclusion. Artifact availability and consumer acceptance require separate evidence. Backports have independent targets.

## Data contracts

A schema 1 repository snapshot contains `repo`, `at`, `branch`, `oid`, `releases`, `discussions` and `items`. The collector keeps identifiers, titles, a comment digest and selected facts. It discards raw comments. It retains only a minimal routing record for sensitive matches. See [the normalizer](../autopilot/github.py) and [routing policy](../autopilot/policy.py).

A handoff can be consumed only in a trusted deployment. Its source is a public link and its capability list is empty. The operator resolves the Skill against a clean, pinned checkout. A receiving agent should re-read the thread, examine every outstanding review thread, check active claims and verify the revision before doing work.

```json
{
  "schema": 1,
  "task": "example/project:issue:17",
  "action": "qualify",
  "revision": "example-revision",
  "capabilities": [],
  "source": "https://github.com/example/project/issues/17",
  "skill": {"name": "apollo-issue-to-pr", "commit": "pinned-revision"},
  "input": {"thread_digest": "observed-digest", "assigned": false, "linked": []},
  "recheck": ["prior replies", "claim or existing PR", "acceptance tests"]
}
```

The operator owns the contract for a patch. The coordinator accepts a reviewed test patch and implementation patch for a single module. The runner applies the test first, requires the specified failure, applies the fix and reruns the same test selection offline. It keeps the worktree and evidence for review.

## Limitations to evaluate

- Comment classifications are heuristics. The collector samples the last 20 comments, 10 replies per discussion comment, 40 reviews, 80 threads and 80 checks. It flags truncated evidence and blocks review recommendations when review or check data is incomplete. Read the full thread before intervening.
- The two pilot check lists are conservative baselines. Live protection rules and human review remain authoritative. A changed head invalidates a prior recommendation.
- The first release page contains at most 20 entries. Missing tag ancestry or a missing package stays unverified. The coordinator also cannot infer acceptance from an issue closing.
- SQLite is single-host state. Restoring an old copy can lose receipts. Reconcile remote operations before resuming.
- The absence drill exercises routing and handoffs. It does not simulate real model output, user adoption, CI latency or cost.
