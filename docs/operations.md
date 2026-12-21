# Operator guide

## Isolate the deployment

Use a non-login service user and a private home directory. Keep code, GitHub CLI configuration, state, worktrees and build caches separate. Choose a dedicated machine identity with no upstream write role. Never fall back to a maintainer token. Do not grant workflow or release permissions to a development job.

Install Python 3.11+, Git and GitHub CLI. Use a clean shell with a dedicated `HOME` and `GH_CONFIG_DIR`. Verify the machine account and Git author. For a private messenger, keep all secrets and owner mappings in a separate process outside this project.

```sh
gh api user --jq '[.login,.id]'
git config user.name
git config user.email
gh api repos/apolloconfig/apollo --jq '.permissions'
```

Before using a fork, independently check its owner ID, parent ID, target branch, head and permissions. Set the upstream push URL to a disabled destination. Publishing any contribution is a separate operator action.

## Read-only operation

Pick an isolated state directory for each fixed scope. The scan preserves prior tasks during incremental collection. Use the same repository selection on subsequent scans. Keep private data on local storage with mode 0700 for directories and 0600 for files.

```sh
python3 -m autopilot --state "$HOME/pilot" scan \
  --reader-id 12345678 --bot-login example-maintainer \
  --repo apolloconfig/apollo --repo apolloconfig/apollo-java \
  --discussions --export "$HOME/pilot/snapshots"
python3 -m autopilot --state "$HOME/pilot" report
python3 -m autopilot --state "$HOME/pilot" audit
```

Add `--workflow OWNER/REPO/NUMERIC_ID` once per public producer to inspect its ten latest completed runs. Scan failure returns status 2. A failing producer is a finding even when the scan succeeds. Follow its run link to distinguish quota, timeouts and configuration errors. Avoid retrying paid work automatically.

A private operator may run the same command at two chosen times a day. No scheduler is installed. To catch up after downtime, run it again. To re-read a longer history, use `--full --days 90`. An event adapter can also request an immediate refresh. Accept only authenticated delivery metadata, deduplicate event IDs and map the repository against a local allowlist.

## Consistent responder identities

GitHub can show different author associations to organization members and outside readers. Use a local map of trusted responders to make the classification independent of the viewer. Verify the numeric user IDs against a project-approved roster. Example content for `responders.json` is `{"example/project": [123456, 654321]}`. Pass `--responders /private/responders.json` to both `scan` and `inspect`.

For a mapped repository only these IDs count as responders. A report from the same author does not count as a response, and the machine identity is excluded. Unmapped repositories fall back to GitHub's author associations. Refresh with `--full` after a roster change. This map never grants a permission, a vote or merge authority.

The weekly response sample includes submitted human reviews and comments from people other than the author. It excludes pending reviews, draft-only threads and incomplete samples. Before classifying a contribution as unattended, check its full conversation and any linked work.

## Pausing and recovery

```sh
python3 -m autopilot --state "$HOME/pilot" pause '*' --reason "investigating delivery"
python3 -m autopilot --state "$HOME/pilot" resume '*'
```

Scopes include `*`, an exact repository, an item such as `example/project:issue:17`, a worker name or an action such as `notify`. Scans remain available while paused. Pausing suppresses new matching handoffs or operations. For an urgent stop, terminate the worker and revoke the affected credentials separately.

Back up a live database using SQLite's backup API. A copy of the database file alone may omit the write-ahead log. Preserve the state, decisions and receipts together. Restore to a fresh private directory and verify `PRAGMA integrity_check`. Check the GitHub object, release registry or messaging service for each outstanding effect. A timeout is ambiguous. Do not send the same request again.

## Private notifications and replies

[decisions.py](../autopilot/decisions.py) defines the integration boundary.

1. Read `notices.json`. Suppress unchanged notices using the stable content key. Render trusted text and fixed URLs only. Validate the exact receiver and rendered content before calling `reserve_notice`.
2. Store the reservation before the transport call. Record pending, unknown, failed or confirmed status with an external receipt. Preserve uncertain status across restarts. An operator reconciles any ambiguous result.
3. Create a short-lived local decision using `issue`. Bind the target, revision and exact plan, then display `command`. Accepted actions prepare a patch, review, proposal or release candidate.
4. A trusted adapter must verify the message provider and direct conversation before constructing `VerifiedReply`. Derive sender, service, conversation, receipt time and message ID from authenticated metadata. Never deserialize a reply supplied by a user into this class.
5. Refresh the repository after receipt, reconstruct the current plan independently and call `consume`. Changed facts, elapsed deadlines, a reused message or a second use of a decision block the operation. Only then may the private adapter resume the selected preparation task.

The public code includes no listener. A chat confirmation cannot approve or merge a contribution or publish a release.

## Local change validation

Use `apollo-issue-to-pr` to check scope, reproduction, expected behavior, non-goals and acceptance criteria. Reject permission changes, schema changes, breaking behavior and multi-module changes. Check current ownership and search for competing PRs before preparing patches.

```sh
python3 -m autopilot --state "$HOME/pilot" candidate contract.json \
  --checkout /srv/checkouts/apollo --tools /srv/build-tools --cache /srv/public-maven \
  --test-patch regression.patch --fix-patch fix.patch
```

See [the contract example](../examples/contract.json). Supply live hashes, the current revision, full base SHA and exact test failure text. The checkout must have an HTTPS GitHub origin matching the project. Run the command from trusted code on an isolated Linux worker. Install `/usr/bin/bwrap`. Provision `jdk17` or `jdk21`, `maven`, `central.xml` and a pinned `apollo-openapi.yaml` under the tools directory. The Maven settings must contain no secrets. The cache must hold only verified public dependencies. Set the optional `agent` to a cached Byte Buddy agent version if the tests require it. A clean build should have no access to the network, host home, Git metadata or credentials.

The resulting handoff stays local. Inspect the diff, test log, full module tests, formatting and every acceptance criterion. Check the latest claim, fork, base, head and applicable contribution requirements before seeking approval to open a real PR. Existing review and merge policies remain in force.

## Release scope

Run [the range check](../README.md#check-a-release-candidate) before preparing server or Java client release notes. Replace the example versions and pass the exact 40-character candidate commit. The previous tag must match a published, stable GitHub release in the same project. The tool follows up to 500 first-parent commits. A missing baseline, a shallow checkout or a different changelog version stops the check.

The report reads the committed `CHANGES.md`, even if local edits exist. It associates each first-parent commit with a single merged PR in the same repository by its exact GitHub merge commit. It counts a same-project PR URL as a reference. It cannot judge the wording of the entry.

| Finding | What to review |
| --- | --- |
| `unlisted` | Inspect PRs absent from the changelog. Changes under `src/main` and Maven dependencies deserve attention. A formatting change or a CI-only PR may need no entry. |
| `listed_without_exact_merge` | Check backports, a different merge strategy, references outside the range or a mistaken URL. |
| `unmatched_commits` | Inspect direct commits, partial results and ambiguous associations manually. |
| `other_or_missing_milestone` | Compare the PR milestone with the one linked in the changelog. If no milestone is linked, the comparison is unavailable. |
| `duplicate_links` | Check whether repeating a PR was intentional. |

The fingerprint binds the reported evidence. The result grants no capability, selects no highlights and triggers no workflow. A human still decides which changes deserve a release note.

## Refresh Apollo Skills

A private, shared revision cache lets two scans and a release worker use the same selection. This option trusts the maintainers of [apollo-skills](https://github.com/apolloconfig/apollo-skills) and changes which scripts a future rehearsal may run. Keep the cache out of the source checkout. Use a separate account and a sandbox for execution.

```sh
cache="$HOME/.local/state/apollo-skill-cache"
python3 -m autopilot --skill-cache "$cache" refresh-skills
python3 -m autopilot --skill-cache "$cache" skills-status
python3 -m autopilot --skill-cache "$cache" verify-skills
python3 -m autopilot --skill-cache "$cache" scan \
  --reader-id 12345678 --bot-login example-maintainer \
  --repo apolloconfig/apollo --repo apolloconfig/apollo-java
```

Pass `--skill-cache` before the subcommand. Without it, the command keeps the [bundled revision](../autopilot/skills.py) and never checks for updates. Refresh requires a local filesystem with advisory locks and atomic renames.

| Invocation | Skill selection |
| --- | --- |
| `scan`, `plan-release`, `rehearse` with a fresh request | Check `refs/heads/main` if at least six hours have passed since the previous success. Use one selection for the operation. |
| `inspect`, `candidate`, `read-skill`, `verify-skills`, `skills-status` | Use local state. An inspection still reads its target issue or PR. |
| Existing handoff or saved release plan | Use the recorded commit, even after an upgrade. |
| `refresh-skills --force` | Check immediately, with the same source and validation rules. |

This is an elapsed-time check at invocation. No background timer runs. Writers take a lock and recheck the clock. Each candidate comes from the fixed public repository at the exact advertised tip. It must descend from the last accepted revision or the initial bundled revision. The coordinator validates clean Git state, regular files, registered entry names, Python syntax and the dry-run option of all four release flows. It never imports the candidate during refresh. Static checks cannot establish that a script is safe or compatible with a live publisher.

For Server, Java and Quick Start, the ordered list under `### Supported checkpoints` in each Skill guide must match both the script's `CHECKPOINTS` set and the literal names used in `_checkpoint` calls. A revision can add confirmations, such as milestone management in Java. Deleting or reordering earlier confirmations, or changing the checkpoint format, requires an adapter review. Until then the previous revision stays active. Helm uses the coordinator's manual chart checks.

Each accepted revision has a directory named by its full commit. Only a completed validation can replace `active.json`. Preserve all directories referenced by ongoing tasks and the manifest together. A reader can keep using its version throughout an update.

Each eligible check can retry a failed Git lookup or download once. The two attempts share a 20-second lookup budget and a 60-second download budget. A retry uses its own temporary directory. Validation failures never trigger an immediate retry.

If the check fails, `skills-status` shows the error stage (`lookup`, `download` or `validation`), observed tip if known, active commit, last success and next eligible check. Scans can still reconcile GitHub. An explicit failed refresh exits with code 2. The next eligible call retries after 15 minutes. On first startup without an installed copy, scans can still link to the bundled pin, but reading files and running scripts from the cache require a verified installation. A modified copy fails verification. Recover a clean copy at the same revision before resuming.

Use the handoff's exact name and commit to resolve its instructions. For example, given a previously accepted revision in `$revision`, a read-only adapter can retrieve the entry as JSON.

```sh
python3 -m autopilot --skill-cache "$cache" read-skill apollo-issue-review --commit "$revision"
```

Treat text as guidance within the worker's capabilities. It cannot grant additional tools, GitHub access or release permissions. Tasks sharing the same item, evidence revision and role keep their existing handoff. A changed revision receives a new handoff.

## Release rehearsal

For a fixed installation, use a separate full checkout and the exact [pinned Skills revision](../autopilot/skills.py). The release scripts require Git, Python, GitHub CLI and jq. Chart rehearsals also require Helm and PyYAML in the interpreter running the CLI. The coordinator checks out the requested commit in a temporary clone, isolates Git and CLI configuration and runs the Skill with `--dry-run`. The metadata adapter uses local tags and changelog entries. It omits live contributor enrichment and cannot validate production credentials.

```sh
python3 -m autopilot verify-skills /srv/apollo-skills
python3 -m autopilot rehearse request.json --skills /srv/apollo-skills \
  --checkout /srv/checkouts/apollo-java
```

To use the revision cache, save the plan and keep the original request separately. The first command may refresh. Rehearsing a saved plan resolves a previously accepted, matching checkout locally and never polls for an upgrade.

```sh
python3 -m autopilot --skill-cache "$cache" plan-release request.json > plan.json
python3 -m autopilot --skill-cache "$cache" rehearse plan.json \
  --checkout /srv/checkouts/apollo-java
```

A fresh `rehearse request.json` can also select the latest verified Skill. The result includes the Skill reference and the plan fingerprint. The CLI exposes rehearsal only. A trusted adapter can check the next required confirmation against the exact saved revision.

```python
revision = saved_plan["skill"]["commit"]
step = next_step(
    saved_plan, receipts, at,
    skill_commit=revision, skill_checkout=cache.checkout(revision),
)
```

The coordinator rechecks the expected steps against that checkout. A different revision changes the fingerprint. Never reuse receipts from another plan. The original Skill may require a live preview before accepting a confirmation.

Start with [an example request](../examples/release.json). Server and Java use `next_snapshot` and `highlights`. Server also accepts `branch` and `previous`. Quick Start takes the release version. Helm requires the SHA-256 of a two-chart version diff in `chart_patch` and the exact file through `--chart-diff`.

Release fingerprints cover the project, version, commit, channels, announcement digest, expiry, Skill and gates. The `next_step` function accepts only ordered receipts for that plan. Verify each external receipt independently. A rehearsal generates no production receipt. Keep the original Skill's confirmations and the project's protected environments.

After a release, check tag ancestry, verify archive digests, inspect registry manifests for expected platforms, test a consumer and revisit the original report. Record announcement and package evidence separately.

## Check downloaded artifacts

```sh
python3 -m autopilot verify-artifacts manifest.json \
  --checkout /srv/checkouts/apollo-java --folder /srv/verified-downloads
```

Take the [manifest example](../examples/manifest.json) and pin the source commit and expected file digests from authenticated release evidence. Keep it separate from the downloads. Use names from [the artifact policy](../autopilot/artifacts.py). The server requires three GitHub ZIPs, Quick Start its ZIP, Java its client JAR and Helm both chart archives. For Helm the pinned Git index and packages must also agree. Java validates the client artifact only.

For each server and Quick Start image, use an entry such as `"apollo-portal": {"digest": "sha256:…", "metadata": "portal.json"}`. Supply the saved registry tag JSON in the same folder, including Linux amd64 and arm64 descriptors. The check compares metadata against the manifest. It does not fetch layers, verify signatures, execute consumers or authorize publishing. Use independently trusted expectations and recheck a moving tag before publication.
