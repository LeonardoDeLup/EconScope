# Security Policy

## Reporting a vulnerability

Please report security issues privately rather than in a public issue.

Use GitHub's [private vulnerability reporting](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability)
on this repository. Include the affected version or commit, reproduction steps,
and the impact as you understand it.

Expect an acknowledgement within a few days. This is a personal project, not a
funded one, so please be patient with fix timelines.

## If you self-host

Two settings matter more than the rest:

- **`SECRET_KEY` must be set and stable.** The app refuses to start in
  production without it. Rotating it logs every user out.
- **The admin login path is disabled unless `ADMIN_USERNAME`, `ADMIN_EMAIL` and
  `ADMIN_PASSWORD` are all set.**

Also worth knowing:

- Do not bake a `.env` file into the container image. Pass configuration as
  runtime environment variables. `.dockerignore` excludes `.env` to make the
  mistake harder.
- `instance/` holds the SQLite database and user data. It is gitignored; keep
  it that way.
- Two API endpoints are deliberately CSRF-exempt. Both are unauthenticated and
  read-only, computing over public World Bank data with no session or database
  state involved. Each carries a comment explaining why. Do not extend that
  exemption to anything that writes.

## Scope

Reports about the deployed site at econscope.xyz and about this source are both
in scope. Findings in third-party data providers should go to those providers.
