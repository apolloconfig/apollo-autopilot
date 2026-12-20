# Security policy

Report suspected vulnerabilities privately. Use **Report a vulnerability** on the repository security page when available. Otherwise follow the [Apollo security reporting instructions](https://github.com/apolloconfig/apollo/blob/master/SECURITY.md). Include the affected revision, impact and a minimal reproduction. Never put credentials, private advisories, raw user messages or unredacted logs in a public issue.

## Deployment boundaries

- Trust only an operator-provisioned binary, checkout and policy. Treat GitHub titles, comments, patches, model output, workflow artifacts and logs as untrusted data. Sensitive titles and labels can be missed by heuristics. Use public sources only.
- Isolate the reader, development sandbox, private messenger and release environment. Pin the expected numeric GitHub identity independently. Keep tokens, private keys, messaging profiles and signing credentials out of checkouts and build caches.
- Run local candidates only in a disposable, resource-limited Linux environment with verified tools and dedicated public dependencies. Bubblewrap isolates filesystem views and network access. Use a stronger outer isolation layer for hostile code.
- Enabling `--skill-cache` trusts new revisions from the Apollo Skills main branch. Run refreshed scripts only in an isolated worker with no host credentials. Use an outer network sandbox for dry runs. The local GitHub adapter and environment filtering alone do not prevent arbitrary network or filesystem access.
- Keep the state directory private. A local operator with write access to it is trusted. Local audit records are not tamper-proof.
- On a suspected permission violation, pause work and revoke affected credentials. Preserve evidence and reconcile uncertain effects with the service before any retry. Never repair a release by silently replacing a tag or overwriting an artifact.
