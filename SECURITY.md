# Security Policy

Report suspected vulnerabilities privately through GitHub Security Advisories for this repository. Do not publish exploit details in public issues before a fix is available.

Never put PyPI API tokens, cloud credentials, private source documents, or archive data in the repository or GitHub Actions logs. PyPI publishing uses Trusted Publishing (OIDC), not long-lived API tokens.

Release tags must be created by trusted maintainers. Protect `main` and `v*` tags, require CI checks, enable two-factor authentication for maintainer accounts, and require approval on the `pypi` GitHub Environment.
