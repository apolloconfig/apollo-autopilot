# Contributing

Start with a short description of the maintenance failure and the evidence available at the time. For routing changes, add a test that introduces events in order. Keep live repository snapshots, actual messages, account IDs and credentials out of fixtures.

1. Work on a topic branch. Keep the change scoped to one concern.
2. Use Python 3.11 or newer and Git. Run `./scripts/check` from a clean checkout. The tests use disposable local repositories and an isolated state directory. They do not need a network connection.
3. For Python changes, run `ruff format autopilot tests` and `ruff check autopilot tests` if Ruff is available.
4. Use Conventional Commits. Explain the expected behavior, tests and any new permission or recovery requirements in the pull request.

Preserve the distinction between observation, local work, an operator decision and a verified effect. A green check, a signed-in machine account and a comment that looks like a command are insufficient authorization to act. New external effects need a separate design review covering identity, scope, idempotency, reconciliation and rollback.

This repository contains the public coordinator. Keep deployment adapters and credentials private. Changes to the underlying Skills belong in [apollo-skills](https://github.com/apolloconfig/apollo-skills).
