# Manual GitHub setup

Complete these steps after the initial public push.

## Repository and branch controls

1. Open **Settings → General → Pull Requests** and enable **Allow auto-merge**.
2. Open **Settings → Rules → Rulesets → New branch ruleset** for `main`.
3. Require pull requests, require branches to be up to date, block force pushes and deletion.
4. After one successful workflow run, require:
   - `CI / quality-and-container-gate`
   - `Dependency Review / dependency-review`
5. Do not enable casual administrator bypass. If Renovate should merge automatically, do not
   require a human approval for every Renovate PR.
6. Test the rule with a temporary PR containing a failing test; confirm GitHub refuses to merge it.

## Dependency and code security

1. Install the Renovate GitHub App for this repository and accept its onboarding PR.
2. Let Renovate own version and vulnerability-fix PRs.
3. Under **Settings → Security → Code security**, enable dependency graph, Dependabot Alerts,
   secret scanning, push protection, private vulnerability reporting, and CodeQL/default setup as
   available for the account plan.
4. Keep Dependabot version updates and security-update PRs disabled to avoid overlap with Renovate.
5. Confirm Renovate can read vulnerability alerts.

## Actions and GHCR

1. Set the default `GITHUB_TOKEN` permission to read-only under **Settings → Actions → General**.
2. Allow the pinned actions used in `.github/workflows/` according to the repository action policy.
3. Run `Container Release` manually once and confirm it publishes an immutable `sha-*` tag before
   moving `latest`.
4. Open the GHCR package settings, link it to this repository, and intentionally set package
   visibility. Keep immutable release/rebuild tags and enough prior images for rollback.
5. Verify the package has build-provenance and SBOM attestations and can be pulled as an intended
   public consumer.

No repository secrets are required for GHCR publishing; the workflow uses the scoped
`GITHUB_TOKEN`. Add notification secrets only if a separate, reviewed notification workflow is
introduced.

## Deployment hosts

Enable unattended OS security updates, monitor failed upgrades and required reboots, keep Docker
patched, back up persistent volumes, and document who pulls and recreates containers. Image updates
do not patch the host kernel and this repository does not deploy production automatically.
