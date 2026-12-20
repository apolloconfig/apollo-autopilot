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

## Release rehearsal

Use a separate full checkout and the exact [pinned Skills revision](../autopilot/skills.py). The release scripts require Git, Python, GitHub CLI, jq and Helm for charts. The coordinator checks out the requested commit in a temporary clone, isolates Git and CLI configuration and runs the Skill with `--dry-run`. The metadata adapter uses local tags and changelog entries. It omits live contributor enrichment and cannot validate production credentials.

```sh
python3 -m autopilot verify-skills /srv/apollo-skills
python3 -m autopilot rehearse request.json --skills /srv/apollo-skills \
  --checkout /srv/checkouts/apollo-java
```

Start with [an example request](../examples/release.json). Server and Java use `next_snapshot` and `highlights`. Server also accepts `branch` and `previous`. Quick Start takes the release version. Helm requires the SHA-256 of a two-chart version diff in `chart_patch` and the exact file through `--chart-diff`.

Release fingerprints cover the project, version, commit, channels, announcement digest, expiry, Skill and gates. The `next_step` function accepts only ordered receipts for that plan. Verify each external receipt independently. A rehearsal generates no production receipt. Keep the original Skill's confirmations and the project's protected environments.

After a release, check tag ancestry, verify archive digests, inspect registry manifests for expected platforms, test a consumer and revisit the original report. Record announcement and package evidence separately.
