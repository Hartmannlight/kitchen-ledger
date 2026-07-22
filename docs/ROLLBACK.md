# Container rollback

## Identify the previous image

Open the successful `Container Release` workflow run preceding the incident. Record its source
commit, immutable `sha-<commit>-r<run>` tag, and `sha256:` image digest from the job summary. Prefer
the digest because it cannot move.

```bash
docker pull ghcr.io/hartmannlight/kitchen-ledger@sha256:<digest>
```

## Roll back without deleting tags

Change the deployment's image reference to the known-good digest (or immutable `sha-*` tag), then
recreate only the application container. Keep PostgreSQL and named data volumes intact and back
them up before any schema-affecting release.

```yaml
services:
  app:
    image: ghcr.io/hartmannlight/kitchen-ledger@sha256:<known-good-digest>
```

```bash
docker compose pull app
docker compose up -d --no-deps app
docker compose ps
docker compose logs --tail=100 app
```

Do not delete or overwrite immutable registry tags during rollback. After validation, a maintainer
may deliberately retag the known-good digest as `latest`; record why and link the incident.

## Pause and recover automation

Disable Renovate automerge in `renovate.json` (set `platformAutomerge` and affected package rules to
`false`) through a reviewed emergency PR, or suspend the Renovate GitHub App for the repository.
Do not bypass failing required checks. Fix or revert the change, rerun CI and `Container Release`,
then resume automation only after the immutable image passes the smoke and scan gates.

Record any temporary vulnerability exception with the CVE, affected image digest, justification,
compensating control, owner, and expiry date. Never use a blanket scanner suppression.
