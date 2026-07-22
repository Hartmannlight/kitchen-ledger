# Security policy

## Supported version

Kitchen Ledger is currently a beta. Security fixes target the latest commit on `main` and the
latest published container image only. Older images and source snapshots are not maintained.

## Reporting a vulnerability

Please do not open a public issue for a suspected vulnerability. Use GitHub's private
[security advisory form](https://github.com/Hartmannlight/kitchen-ledger/security/advisories/new)
and include affected versions, reproduction steps, impact, and any suggested mitigation.

Do not include real credentials, personal receipt images, database dumps, or production data in
the report. A maintainer will acknowledge the report when available, investigate it privately,
and coordinate disclosure after a fix or mitigation exists.

## Scope

Reports about authentication bypass, QR-token misuse, secret disclosure, unsafe receipt uploads,
ledger integrity, dependency vulnerabilities, and container-release integrity are in scope.
Operational issues caused solely by an unpatched host, exposed database/MQTT ports, or unchanged
example credentials remain the deployer's responsibility, but responsible reports are welcome.
