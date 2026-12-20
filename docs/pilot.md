# Proposal for a read-only maintenance pilot

**Status** · Proposed for maintainer discussion. This document grants no permissions.

The pilot asks whether an operator can stop manually polling every thread while still catching stalled contributions, failed first responses and questions about delivery. Start with the server and Java client. Collect before-and-after examples for the project maintainers.

| Phase | Available for evaluation | Evidence needed to expand |
| --- | --- | --- |
| M0 | Isolated runtime, public protocol and local checks | Independent identity and least-privilege checks |
| M1 | Reconciliation, private reports and restart handling | No unexplained missing items in a sample of live and reopened threads |
| M2 | One-shot scan, private notification boundary, replay-resistant decisions | A week of supervised observation, including missed events, noise and message receipts |
| M3 | Local single-module patch checks and review handoff | A separately authorized contribution demonstrating CLA, first-time CI, new-head review and human approval |
| M4 | Four Skill rehearsals and receipt reconciliation | Per-project release owners, explicit checkpoint approvals, signed artifacts where required and consumer checks |
| M5 | Public organization scan, discussion follow-up, backlog analysis and a simulated absence | Review with the community, observed trends and an incident-response owner |

Proposed measures include first useful response, contributor waiting time, merge-to-download delay, maintainer minutes, cost per resolved item, duplicate effects and incorrect delivery claims. A first human comment is only a proxy for a useful response. Missing measurements stay unknown.

Existing policies on contribution credit, reviews, releases and security remain in force. A machine account must not sign a contributor agreement, vote, promote a contributor or supply a human approval. Any move to recurring writes, wider repository access or a new governance role should go through the [Apollo governance process](https://github.com/apolloconfig/apollo/blob/master/GOVERNANCE.md).

Stop the affected action on an unauthorized effect, a duplicate send, a false release claim or a data leak. Keep read-only investigation available. The pilot can be withdrawn without changing existing upstream CI.
