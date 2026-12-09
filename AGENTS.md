# AGENTS.md

Instructions for AI coding agents (Claude Code, Codex, Cursor, Aider, ...) working on
FukuMail. Humans are welcome too. The README is for users; this file is for changing
the code.

## Start here

1. [docs/architecture.md](docs/architecture.md): how the pieces fit, data, prefs, search.
2. [docs/plugins.md](docs/plugins.md): hooks and the browser `app` API. Most new
   features should be a plugin.
3. Run `scripts/test.sh lint` to see that the tree is clean before you change anything.

## Ground rules

- **Plugin first.** If a feature can be a plugin in `app/plugins/<id>/`, make it one.
  Change the core only to add a missing hook or app API, and document that in
  `docs/plugins.md`.
- **Behaviour lives in `app/halcyon/service.py`.** `api.py` and `mcp.py` stay thin, so
  a feature works for both the web app and AI agents. Add a matching MCP tool when an
  agent would want the feature.
- **No build step, no new frontend dependencies.** Plain ES modules, CSS custom
  properties, and Feather-style icons in `static/js/icons.js`.
- **Use theme tokens** (`var(--accent)`, `var(--p0-bg)` ... `var(--p7-fg)`,
  `var(--danger)`) and never hard-coded colours, so all 15 themes keep working.
  Generate new themes with `scripts/make_theme.py`.
- **Schema changes are migrations**: append to `db.MIGRATIONS`. Don't edit shipped ones.
- **New user preference?** Add the key to `api.PREF_KEYS` and to the table in
  `docs/architecture.md`.
- **Security**:
  - Mail HTML is untrusted. It goes through `parse.sanitize_html`, then the
    `transform_html` chain, and is shown only in the sandboxed frame.
  - Never `innerHTML` user or mail data without `esc()`.
  - Outbound HTTP from the server must refuse private addresses
    (see `list-unsubscribe/_public`).
  - Secrets come from `.env`, never from `config.yaml` or the code.
- **Copy and UI**: short, plain, friendly sentences. Use sentence case for labels.
  Destructive actions use the `danger` style and ask for confirmation, or offer Undo.

## Checks before you finish

```bash
scripts/test.sh            # lint + unit + end-to-end; needs only Docker
```

All three must pass. For UI changes, also look at the result. Run
`docker compose up -d --build` and open http://127.0.0.1:8780, or take headless
screenshots with Playwright against the e2e stack.

## Conventions

- Commits: Conventional Commits (`feat(search): ...`, `fix(imap): ...`).
- Versions: SemVer in `VERSION`. Update `CHANGELOG.md` (Keep a Changelog) under
  `[Unreleased]`.
- Python dependencies: change the ranges in `app/requirements.txt`, run `scripts/lock.sh`
  (or `scripts/lock.sh upgrade`), rebuild and test. The image installs only the hashed
  pins in `app/requirements.lock`.
- Python: ruff config in `pyproject.toml`, 160 columns. Broad `except Exception`
  is fine around mail parsing and network I/O, and must log or return a safe value.
- Bash: `#!/bin/bash` and `set -e -u -o pipefail`, quote every expansion, use
  distinct exit codes, and the script must pass shellcheck.

## The old name

FukuMail used to be called Halcyon. Some internal names keep the old name, because
existing installs, data and plugins depend on them. Don't rename them:
the Python package `app/halcyon/`, the `X-Halcyon` header, `Halcyon.plugin()`, the
`HALCYON_*` variables, `data/halcyon.db` and its backups, the cookies and browser storage
keys, the Sieve script name and the `halcyon-v1:` key salt (renaming that makes every stored
password unreadable). Use FukuMail everywhere people read it.

## Map

| Path | What |
| --- | --- |
| `app/halcyon/` | Backend: `api.py`, `service.py`, `mcp.py`, `admin.py`, `plugins.py`, `db.py`, `config.py`, `security.py`, `themes.py` |
| `app/halcyon/mail/` | `imap.py`, `pop3.py`, `smtp.py`, `parse.py`, `cache.py`, `query.py`, `accounts.py`, `sync.py` (IDLE, background sync, live events) |
| `app/static/js/` | `app.js` (main), `compose.js`, `settings.js`, `admin.js`, `apidocs.js` (the /api/docs reference), `store.js`, `sw.js`, `util.js`, `icons.js` |
| `app/static/themes/` | One CSS file of tokens per theme |
| `app/plugins/` | Built-in plugins: good examples of every hook |
| `examples/plugins/hello/` | Smallest complete plugin |
| `docs/plugin.schema.json` | JSON Schema for `plugin.yaml` |
| `tests/unit/`, `tests/e2e/` | pytest unit tests; GreenMail end-to-end stack |
| `scripts/` | `test.sh`, `make_theme.py`, `lock.sh` (pins Python dependencies) |
