# Security Policy

## Reporting a vulnerability
Please open a private advisory: **Security > Report a vulnerability** on this GitHub repository. Do not post exploits or secrets in public issues.

## Project guarantees
- No credentials, tokens, API keys or personal data are committed to this repository (`.gitignore` blocks local state, tokens and logs).
- Release archives are unsigned. Verify the `.sha256` file attached to each GitHub release before running.
- The app does not send telemetry. Any network access is limited to features documented in the README.
- Run only releases built by this repository's GitHub Actions workflow.
