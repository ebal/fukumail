# Security policy

FukuMail handles mail and mail passwords, so security reports are welcome and taken seriously.

## Supported versions

Only the latest release gets security fixes. FukuMail is still 0.x, and each fix ships as a new release, so please update before you report.

| Version | Supported |
| --- | --- |
| Latest 0.x release | Yes |
| Older releases | No |

## Report a vulnerability

Please report it privately, not in a public issue:

1. Open [Report a vulnerability](https://github.com/ebal/fukumail/security/advisories/new) (the Security tab of the repository).
2. Describe the problem and how to reproduce it: the FukuMail version, the steps or a proof of concept, and what an attacker gains.
3. Say whether you'd like to be credited, and under what name.

You'll get a reply as soon as possible. This is a one-person project, so please allow some time. Once a fix is released, the advisory is published, with credit if you want it.

Please don't test against servers you don't own, and don't read other people's mail while testing. The [end-to-end stack](tests/e2e/) runs FukuMail against a test mail server on your own machine.

## In scope

- The FukuMail server, its API and MCP endpoint, and the web app.
- The built-in plugins in `app/plugins/`.
- The Docker image and the default `docker-compose.yml`.

Of special interest: mail HTML or attachments that escape the sanitiser or the sandboxed frame, one user reaching another user's mail or settings, ways around sign-in, CSRF protection or the rate limit, and the server fetching private addresses it should refuse.

## Out of scope

- Your mail server, CalDAV/CardDAV server or reverse proxy.
- A deployment exposed without HTTPS, or with a weak `APP_SECRET` or `ADMIN_PASSWORD`.
- Third-party plugins. A plugin's server code runs inside FukuMail as trusted code, with full access to every user's mail, passwords and settings: there is no sandbox. Its browser code runs in the web app with the signed-in person's session. Install only plugins you would trust with your mail server's admin password.

## How FukuMail is hardened

See [Security notes](README.md#security-notes) in the README.
