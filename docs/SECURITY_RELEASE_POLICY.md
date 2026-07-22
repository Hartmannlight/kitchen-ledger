# Security and release policy

Last reviewed: 2026-07-23. Owner: repository maintainers.

## Scope and release train

This policy covers Python dependencies, GitHub Actions, the application container, and GHCR
publication for Kitchen Ledger. The beta has one supported train: the latest `main`. Publishing an
image does not deploy it to any host.

## Dependency updates

Renovate owns version and vulnerability-fix pull requests. Dependabot Alerts remain enabled as a
data source; Dependabot version and security-update PRs stay disabled to avoid duplicate bots.

| Update | Policy |
|---|---|
| Known vulnerability with a fix | PR automerge after required checks |
| Stable Python patch/minor | PR automerge after 14 days and required checks |
| Development tool patch/minor | PR automerge after 7 days and required checks |
| Docker digest / Action SHA | PR automerge after required checks |
| `0.x`, prerelease, or major | Review-only PR |
| uv lock maintenance | Isolated PR, automerge after required checks |

No update may bypass branch rules or failed tests. New direct dependencies require an intentional
human change.

## Required checks

Protect `main` and require these stable check names after their first successful run:

- `CI / quality-and-container-gate`
- `Dependency Review / dependency-review`

CodeQL runs on relevant changes and weekly. It should become required only after it has run
reliably for this repository and its alerts have an owner.

## Build and scan policy

`uv.lock` is authoritative. CI uses `uv sync --locked`; production images contain runtime
dependencies only. The official Python base is referenced by tag and digest. Renovate proposes
digest changes through tested PRs. The runtime is non-root and Compose drops Linux capabilities,
uses `no-new-privileges`, a read-only root filesystem, and explicit writable mounts.

Trivy checks the repository and release candidate for dependency vulnerabilities, leaked secrets,
and container/IaC misconfiguration. New fixable High or Critical findings fail publication.
Unfixed findings remain visible and require an issue or a narrowly scoped, documented exception
with CVE, reason, owner, and expiry. There is currently no ignore file.

## Publication, tags, SBOM, and provenance

The release workflow publishes to `ghcr.io/hartmannlight/kitchen-ledger` only after build, health
smoke test, and scans pass. Every build first receives the immutable
`sha-<12-char-commit>-r<run>` tag. A validated semantic Git tag such as `v0.1.0` is immutable.
`latest` moves only after the immutable image is published and validated. Because the project is
pre-1.0, no `stable`, major, or minor floating tags are published yet.

Each published image receives GitHub build-provenance and SBOM attestations. A CycloneDX SBOM is
also retained as a workflow artifact. Weekly rebuilds run Mondays at 03:23 UTC and get a new
immutable run tag even when source is unchanged.

## Failures, exceptions, and notifications

GitHub Actions and Renovate's dependency dashboard are the default notification channels. Failed
updates remain open and unmerged. No webhook secret is required. Security exceptions belong in a
private advisory or tracking issue and must include scope, owner, mitigation, and expiry.

## Limitations

These controls do not guarantee that an image is vulnerability-free. They cannot cover unknown
vulnerabilities, unavailable fixes, an insecure Docker host, exposed services, weak runtime
secrets, or operators who do not pull and restart containers. Multi-architecture images are not
validated. Database schema migration testing is absent because the current beta creates its schema
at startup and does not yet use Alembic.
