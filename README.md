# Apollo Autopilot

Apollo Autopilot helps maintainers follow a contribution from its first report through review and delivery. It collects public GitHub evidence, prepares work for [Apollo Skills](https://github.com/apolloconfig/apollo-skills) and keeps a small queue of decisions for people.

**Experimental, read-only on GitHub.** Running a scan never posts a comment, approves a PR, merges code, dispatches a workflow or sends a message. This project does not confer maintainer authority on a machine account.

## Try the offline examples

Use Python 3.11 or later and Git. The runtime has no third-party Python dependencies.

```sh
python3 -m autopilot replay examples/cases/*.json
python3 -m autopilot drill
./scripts/check
```

The four timelines cover a question after closure, an API and browser mismatch, a contributor taking ownership and a maintenance backport. The drill advances a simulated clock by 14 days. It prepares local work while a decision stays open. No credentials or timers are needed.

## Run a scan

Use a dedicated GitHub CLI profile with access to public repositories. Check the login and numeric account ID against an independent deployment record. Replace both example values below. The numeric ID pins the active reader. The machine login also excludes its comments from human feedback.

```sh
gh api user --jq '[.login, .id]'
python3 -m autopilot scan \
  --reader-id 12345678 --bot-login example-maintainer \
  --repo apolloconfig/apollo --repo apolloconfig/apollo-java \
  --discussions
```

By default, the first scan reads all open issues and PRs, plus issues, PRs and enabled discussions updated in the last 35 days. Later scans refresh open work and overlap the previous watermark by 15 minutes. Use `--full --days 90` to widen the historical window. `--org apolloconfig` replaces the repository list for a public community scan.

State lives under `~/.local/state/apollo-autopilot`. Set `--state /private/path` **before** the command to isolate a pilot, organization scan or rehearsal. Keep state outside the checkout.

To share [automatically refreshed Skills](docs/operations.md#refresh-apollo-skills), add `--skill-cache /private/skill-cache` before `scan`. Scans and new release plans check upstream at most once per six hours after a successful refresh. New plans include added confirmation steps from the verified revision. Old handoffs and saved plans retain their recorded commit. Without a cache, the bundled pin remains in effect.

| Local output | What it tells you |
| --- | --- |
| `reports/queue.md` and `queue.json` | Resolved or closed items, waiting work, diagnosis and development, delivery checks, decisions and failed scans |
| `reports/handoffs.json` | Which Skill to consult, which facts changed and what to recheck |
| `reports/notices.json` | A deduplicated preview for a private adapter. No message is sent |
| `reports/weekly.json` | Seven-day activity, response samples, unattended work and possible duplicates |
| `state.sqlite` | Observations, watermarks, tasks, leases, decisions, receipts and audit history |

A merged change is still a delivery check. For example, a user may ask when a fix will be available after their issue closed. Compare the merge commit with a tag in a full clone, then check the expected package and the original scenario.

```sh
python3 -m autopilot ancestry apolloconfig/apollo-java /path/to/apollo-java
python3 -m autopilot report
```

## Check a release candidate

For the server and Java client, compare the candidate's committed `CHANGES.md` with the PRs merged since the previous stable release. Supply a full checkout and an exact candidate commit.

```sh
python3 -m autopilot release-scope --reader-id 12345678 --bot-login example-maintainer \
  --repo apolloconfig/apollo-java --checkout /path/to/apollo-java \
  --previous v1.0.0 --version 1.1.0 --commit "$CANDIDATE_SHA"
```

Review [the discrepancies](docs/operations.md#release-scope) before selecting highlights or starting a release rehearsal. No draft, milestone or GitHub release is modified.

## Recheck a single thread

For a new comment or review event, a trusted caller can retrieve one item immediately without advancing the batch watermark. Pass the repository and number from verified event metadata. For PRs, add `--expected-head` to reject stale events.

```sh
python3 -m autopilot inspect --reader-id 12345678 --bot-login example-maintainer \
  --repo apolloconfig/apollo-java --kind issue --number 17
```

The JSON response identifies the next worker and the evidence that needs review. It contains no raw comment text or write capability. Use the same [responder policy](docs/operations.md) for event and batch reads.

## How work moves

| Existing event handlers | Autopilot | Maintainers |
| --- | --- | --- |
| First response, CI and review on a new head | Reconcile evidence, detect missed responses, prepare local work and track delivery | Decide scope, review the current commit and authorize release steps |
| Continue to operate independently | Keep private state and separate identity checks | Retain existing branch protection and release controls |

The CLI supports one-shot scans, local Maven patch validation on Linux and offline rehearsals of four release Skills. It has no recurring scheduler, chat listener, autonomous code writer or production publisher. Each handoff describes work that still needs verification.

Read the [design](docs/architecture.md), [operator guide](docs/operations.md), [pilot proposal](docs/pilot.md), [contribution guide](CONTRIBUTING.md) and [security policy](SECURITY.md).

Licensed under [Apache License 2.0](LICENSE).
