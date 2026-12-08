# Security policy

## Reporting a vulnerability

Please report security problems privately, through GitHub's private vulnerability reporting:
[Report a vulnerability](https://github.com/Nothingtaro/ai-business-consultant-mvp/security/advisories/new).
Do not open a public issue, pull request or discussion for one.

A useful report says:

- what an attacker can do, and what they need first (a visitor cookie, their own API key, network position);
- the steps or a request that shows it, against a local instance;
- the commit you tested.

This is a personal project maintained in spare time. Reports are read and answered on a best-effort basis. Fixes go to `main`; there are no maintained release branches.

## In scope

- The API (`api/`) and the React workspace (`web/`): reading or deleting another visitor's runs, datasets or exports; getting around the spending caps, the per-IP limits or the request size limits; script injection in the workspace or in the generated PDF, PowerPoint or Markdown files.
- Leaking a visitor's API key, the server's key, or another visitor's input.
- Content in an uploaded file or a fetched web page that makes an agent reveal data it should not, or act outside its step.
- The Docker image and the deployment settings described in [docs/deployment.md](docs/deployment.md).

## Out of scope

- The quality or accuracy of the analysis the models write.
- Spend on a deployment whose operator raised or turned off the caps.
- Volume attacks against a public demo; the per-IP limits bound them, they do not prevent them.
- Findings that need a compromised server, a malicious operator, or a visitor's own browser.

## Do not test against other people's deployments

Test against an instance you run. Do not run automated scans or spend another operator's API key.
