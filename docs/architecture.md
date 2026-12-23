# Architecture

How FukuMail fits together, for people and AI agents changing it. Read this before a
change that crosses more than one file.

## Shape

```
browser (ES modules, no build)                    server (FastAPI, Python 3.15)
┌──────────────────────────────┐   /api/*    ┌──────────────────────────────────────────┐
│ app.js      state, list,     │ ──────────▶ │ api.py       HTTP routes, auth, CSRF      │
│             reader, actions  │   JSON      │ service.py   everything a route does      │
│ compose.js  writing          │             │ mcp.py       /mcp: same service, as tools │
│ settings.js user settings    │             │ admin.py     /api/admin/*                 │
│ admin.js    /admin           │             │ plugins.py   loader, hooks, routes, MCP   │
│ store.js    IndexedDB cache  │             │ mail/        imap · smtp · parse          │
│ sw.js       offline shell    │             │              cache · query · accounts     │
│ plugins/*/plugin.js          │             │ db.py        SQLite (WAL) + migrations    │
└──────────────────────────────┘             └──────────────────────────────────────────┘
                                                      │ IMAP/SMTP
                                                      ▼
                                                 your mail server
```

- **One service layer.** `api.py` (REST) and `mcp.py` (agents) are thin. Both call
  `service.py`, so a feature added there is available to both. Put behaviour in
  `service.py`, not in a route.
- **Backend.** `mail/accounts.backend(acc)` returns an `ImapBackend`. It exposes `folders()`, `role_folder(role)`, `list(folder, offset, limit, q)`,
  `fetch_raw`, `set_flags`, `move`, `delete`, `append`, `empty`, and `create_folder`,
  `rename_folder` and `delete_folder`. `service.py` holds the rules (special folders are
  protected; a deleted folder's mail goes to Trash). FukuMail speaks only IMAP: POP3 was
  removed in 0.31. An account stored as POP3 before then is refused with a message to sign
  in again with IMAP, and its downloaded mail stays in `local_messages`, untouched.
- **Header cache.** Every listed message is upserted into `messages` (with
  `messages_fts`). Search, unified folders, tags, conversations and Mail Wrapped all
  read this cache, so they work across folders without asking the server.
- **No build step.** The browser loads `static/js/*.js` as ES modules. Plugins'
  `plugin.js` and `plugin.css` are served under `/plugins/<id>/`.

## Who talks HTTP

In short: the outside uses the API for everything, and the core uses it for nothing.

```
  ┌───────────── outside: talks HTTP ───────────────┐
  │  the web app      AI agents        scripts      │
  │  (browser)        (MCP)            (API token)  │
  └───────┬──────────────┬─────────────────┬────────┘
          │ /api/...     │ /mcp            │ /api/...
  ┌───────▼──────────────▼─────────────────▼────────┐
  │  doors:  api.py              mcp.py             │  thin: check who it is,
  │                                                 │  read the request, pass it on
  ├─────────────────────────────────────────────────┤
  │  core:   service.py   (+ plugins, via hooks)    │  the rules: how to send, what a
  │                                                 │  tag is, who may do what
  ├─────────────────────────────────────────────────┤
  │  storage and mail:  SQLite      IMAP / SMTP     │  the database, and the mail server
  └─────────────────────────────────────────────────┘
```

- **The browser only talks through the API.** The web app asks `/api/...` for
  everything: folders, messages, sending, settings. It gets JSON back and never touches
  the database or the mail server. A few answers aren't JSON: a message's body is a small
  HTML document for the sandboxed frame (`/api/message/body`), and new mail arrives over
  a stream that stays open (`/api/events`).
- **The doors are thin.** `api.py` (the browser and scripts) and `mcp.py` (agents) check
  who is asking and what they may do, then hand the job to `service.py`. A feature written
  once in the core works through both doors.
- **The core doesn't use HTTP.** `service.py` reads and writes SQLite directly and talks
  to the mail server in its own protocols: IMAP to read, SMTP to send.
- **Work nobody asked for calls the core directly**, as a plain function call, not a
  request through a door: the background sync thread and the IMAP IDLE watchers
  (`mail/sync.py`), a scheduled message when it is due (the `later` plugin calls
  `service.send`), and plugin hooks ("when a message is opened, call me"). A plugin may
  also add a door of its own under `/api/plugins/<id>/` for its part of the web app.

## Sync and live updates

`mail/sync.py` keeps the header cache in step with the server, so most lists never
wait for IMAP:

- **`ImapBackend.sync_folder`** compares a SELECT's UIDNEXT, message count and (with
  CONDSTORE) HIGHESTMODSEQ with what it stored in `folder_state`. If nothing changed,
  that one SELECT is all it costs. Otherwise it fetches changed flags (`CHANGEDSINCE`, or
  the newest 500 messages without CONDSTORE), finds expunged messages by comparing
  UIDs, and fetches headers of new ones `sync.batch` at a time. When every message is
  cached it sets `complete`.
- **Lists**: once a folder is `complete`, `list()` without a search runs `sync_folder`
  (usually one SELECT) and pages from the cache. Otherwise it uses the old per-page path
  and asks the scheduler to cache that folder next (`manager.nudge`).
- **Scheduler**: one thread syncs every folder of every IMAP account,
  every `sync.active_seconds` while the owner has a page open and every
  `sync.background_minutes` otherwise. It uses its own connection pool (`bg_pool`),
  so it never holds up a person's request.
- **Folders deleted elsewhere**: a folder with sync state that the folder list no longer
  shows is asked about with STATUS. Only when the server refuses it does the sync drop its
  cached messages (in batches of 500), its body cache and its sync state (last, so a
  cleanup that stops halfway is retried). A network error keeps everything.
- **Push**: while someone has FukuMail open, a `Watcher` thread per account IDLEs on
  the inbox over its own connection (`imap.Idler`, written by hand because Python's
  imaplib had no IDLE before 3.14) and syncs as soon as the server reports a change. Servers without IDLE are
  checked every 30 s. Watchers stop 5 minutes after the last page closes.
- **Events**: `sync_and_notify` publishes `{type: "mail", account, folder, new, gone,
  changed}` on `bus`. `GET /api/events` streams them to the browser (server-sent
  events), which refreshes counts and the list and emits `mail` to plugins. While the
  stream is up, the browser doesn't poll.
- **Watching it**: Admin → Welcome has a Mail sync card (`sync.overview()`, through
  `GET /api/admin/overview`). Per IMAP account it shows when it was last synced, how many
  folders are fully cached, the push state, and the last error. The scheduler keeps that
  error in `manager.errors` until the account has a clean round. Accounts with a problem
  come first, and at most 50 are listed. The card also shows the size of the write-ahead
  log, and warns when it stays above `db.WAL_TRUNCATE_AT`. Each person sees their own
  accounts in `GET /api/sync/status`.

FukuMail runs as one process, so `bus` lives in memory. Running several workers would
need a shared bus such as Redis.

## Data (SQLite, `data/fukumail.db`)

The `backup` plugin copies it every night into `data/backups/fukumail-YYYYMMDD-HHMMSS.db.gz`,
without what can be rebuilt from the mail server (the `backup_copy` hook: the local search index).

| Table | Holds |
| --- | --- |
| `users`, `accounts` | People and their mail accounts. Passwords Fernet-encrypted with a key from `APP_SECRET`. `smtp_secret` is the sending password when it differs from the mail one (NULL = the same), `smtp_username` overrides the SMTP username, `smtp_default` is the default sending server (0 = the account's own) |
| `smtp_servers` | Extra sending servers people add in Settings → Accounts: host, port, security, sign-in, username and an encrypted password (NULL = the mail password) |
| `sessions`, `api_tokens` | Browser sessions and personal API/MCP tokens (hashed), each token with its level (`access`: counts, read, change, send), end date and a `migrated` mark for tokens made before levels. The levels live in `tokens.py`, in the core: the check runs on every request in `security.current_user`, and settings routes use `security.browser_user`, which refuses every token |
| `messages`, `messages_fts` | Header cache: one row per (account, folder, uid), plus `thread` |
| `folder_state` | Per folder: UIDVALIDITY, and what the last sync saw (UIDNEXT, HIGHESTMODSEQ, message count, `complete`) |
| `tags`, `message_tags` | Tags, keyed by Message-ID so they follow a message between folders |
| `local_messages` | Only on installs from before 0.31: mail downloaded over POP3. Nothing reads or writes it any more |
| `agent_activity` | What API tokens did: each MCP tool call and each change through the API, with the token's name (kept after it's revoked), action, a short target without message text, and the outcome. `service.record_activity` writes it and drops lines older than 90 days |
| `login_failures` | Failed sign-ins of the named rate limiters in `security.py` (per address, per visitor, the admin sign-in per visitor, two-step codes), so a restart doesn't reset the count. A limiter reads its rows back on first use; rows older than its window go as new ones come in. The admin sign-in's limit across all visitors stays in memory, so a restart still lets the administrator back in |
| `send_ids` | The `send_id` of messages sent in the last 30 days, with the answer, so a message that comes again after a lost connection isn't sent twice (`service.claim_send`). Undo send claims the id while it holds the message |
| `plugin_data` | `api.storage(user_id)` key/value store for plugins |
| `plugin_*` | Plugins' own tables: `plugin_bodies` and the word index `plugin_bodies_words` (local-index; words only, no copy of the text, and left out of backups), `plugin_later_sends`/`_files`/`_snoozes` (later), `plugin_push_subs`/`_keys` (push; the VAPID key is encrypted with `APP_SECRET`), and others |
| `kv` | Admin overrides on top of `config.yaml` |

**Schema changes** go in `db.MIGRATIONS` (a list of SQL scripts). Each one runs once,
in order, tracked with `PRAGMA user_version`. Never edit a migration that has shipped;
add a new one. Plugins create their own tables with `CREATE TABLE IF NOT EXISTS`
(see `local-index`).

## User preferences

Saved through `PUT /api/me/prefs`. Only keys in `service.PREF_KEYS` are accepted, and
`service.check_pref` refuses a value of the wrong shape with a 400 (lists and objects as
shown below, anything else text, a number or true/false; `null` clears a key):

| Key | Shape |
| --- | --- |
| `theme`, `theme_light`, `theme_dark` | Theme id (`auto`: Match system); `theme_light` and `theme_dark` are the pair that Match system and the moon/sun button switch between |
| `font_scale`, `density`, `reading_font`, `view_mode` | Reading settings |
| `mark_read` | `"open"` (the default) or `"never"`: whether opening a message marks it read |
| `prefetch` | How many of the newest messages in each folder you open are kept for offline reading (a number, `0` = none; the default is `offline.prefetch_messages` in `config.yaml`) |
| `display_name` | The name on outgoing mail when no identity gives one (text) |
| `folder_actions` | `{account_id: {archive, junk, trash, delete: "trash"\|"permanent", junk_keywords}}` |
| `confirm_delete`, `after_action`, `row_actions` | Action behaviour; `after_action` is `next`, `previous` or `list`; `row_actions` is a list of action names |
| `identities` | `[{id, name, email, reply_to, signature, default, smtp}]` (From addresses; `smtp` is the sending server id for that address, `""` = the account's default) |
| `signatures` | `[{id, name, text}]`; the legacy single `signature` is still read |
| `time_format` | `"auto"` (the browser's language), `"24"` or `"12"`: how every time is shown (Settings → Appearance, also in the calendar) |
| `compose_format` | `"html"` (formatted, the default) or `"text"`: how new messages, replies and forwards start (Settings → Writing). Replies to plain-text mail are always plain text |
| `reading_pane` | `"right"` (the default), `"bottom"` or `"off"`: where an open message shows on screens wider than a phone. Off shows the list or the message, full width, like a phone (Settings → Appearance, or the button in the list header) |
| `nav_rail` | `true` when the sidebar is collapsed to icons (the arrow at its bottom, or `[`) |
| `nav_collapsed` | Sidebar parts folded shut: `"<account>:<folder>"` for a folder with subfolders, `"acc:<id>"`, `"tags"`, `"apps"` or `"sec:<section id>"` for a whole section |
| `folders_hidden` | `["<account>:<folder>"]`: folders left out of the sidebar (with their subfolders) until "Hidden folders" is clicked |
| `plugin_prefs` | `{plugin_id: anything}`, for example `dav: {mode, last_calendar}` |

## Search

`mail/query.py` parses the expression language into a tree of `Term`s and `Node`s
(`and`/`or`/`not`). It never raises: anything it doesn't understand becomes a word.

- For an IMAP folder, `split_and` sends the part the server understands as an IMAP
  SEARCH (`imap_criteria`) and intersects the rest (`tag:`, `in:`, ...) with the cache
  (`sql_where`).
- "All folders" and unified folders use only `sql_where` over the cache.
- Plugins add full-text sources through the `fulltext_provider` hook (the
  `local-index` plugin indexes message bodies and attachment names).

## Message pipeline

`service.get_message` fetches and parses the message (`mail/parse.py`), then runs the
`message_view` hook. Each plugin's result goes into `msg.plugins[id]`.
`service.message_body_html` sanitises the HTML (nh3), then passes it through the
`transform_html` chain (for example, tracker removal). The browser shows it in a
sandboxed iframe under a strict CSP.

Sending (`service.send`) works like this:

1. `identity()` picks the From address, checked against `mail.identities`.
2. `smtp.build` creates the message.
3. The `before_send` hook runs and can veto the send.
4. `accounts.outgoing()` picks the server and password: the payload's `smtp`, else the From
   address's, else the account's default. A server that no longer exists falls back to the
   default. Servers people added connect only to public addresses, unless
   `mail.user_smtp.allow_private` is on. Adding or changing one needs a browser session
   (not an API token). Sharing the mail password with one (`same_password`) needs
   `current_password` when the server is new or its address changes. A public server must
   use SSL/TLS or STARTTLS to sign in.

**Servers typed at sign-in** (`mail.allow_custom_servers`). FukuMail knows people by
address, so `accounts.signs_in_elsewhere` refuses such a sign-in when the address is already
a user who reads mail through a different server (protocol, host and port): that server
would accept any password. The other way round, when the configured server accepts an address
whose user was made through a typed server, `accounts.typed_elsewhere` is true and the sign-in
removes that user first (`service.remove_user`): the configured server decides who owns its
addresses, so nothing the other user set up (API tokens, sending servers, a second step) carries
over. `Account.incoming` and `Account.smtp` return these servers marked
`_custom` (never stored), and `imap.server_pin` makes every IMAP, SMTP and ManageSieve
connection to them refuse private addresses (unless `mail.allow_custom_private`) and
connect to the address it checked.
5. The message goes out over SMTP, a copy is saved to Sent, and the `after_send` hook runs.

## Frontend state

`app.js` keeps one state object `S`:

- `S.cur`: the current account, folder, role, query and view.
- `S.list.raw`: what the server returned.
- `S.list.items`: those rows after the plugin list transforms; a conversation row has `members`.
- `S.open`: the message being read.

Actions always call `expand(items)` to turn rows into real messages first. Plugins get
`appApi` (documented in [plugins.md](plugins.md)), never `S` directly. They read
`app.state`.

## Start-up and caching

- **Static files.** Pages load the modules as `?v=<build>` (with `modulepreload`), where
  the build (`main.BUILD`) is the release plus a hash of every file under `static/`. The
  service worker carries it too. `/static/js/*` rewrites the imports inside a module to
  the same build. A versioned URL is cached for a year (`immutable`); without the
  version the browser asks each time and gets `304` while the ETag matches. Plugin files
  use the file's modified time (`plugins.asset_version`). Any changed file, with or
  without a new release, gets new URLs.
- **Compression.** Responses over 1 KB are gzipped, except `text/event-stream`.
- **Saved copies.** On secure pages the service worker (`sw.js`) keeps the last answer to
  each `/api/*` request in Cache Storage (`fukumail-api`). `boot()` asks for the account,
  folders and tags at once, draws the sidebar and the list from the saved copies (waiting
  at most 400 ms for plugins that reshape the list), then replaces them with the
  server's answers. `openMessage` shows a saved message first, the same way. With
  nothing saved, start-up waits for the server.
- **First visit.** The first page loads before the service worker runs, so nothing is
  saved. When the worker takes over (`controllerchange`), the app asks once more, so the
  next start draws at once.
- **Sign-out.** A `401` empties `fukumail-api`, the sign-in page clears it too, and
  `/api/logout` sends `Clear-Site-Data: "cache"`.

## Where the time goes (Server-Timing)

Every `/api/*` and `/mcp` response carries a `Server-Timing` header. Browser developer tools
show it under a request's Timing tab:

```
Server-Timing: total;dur=184.2, db;dur=3.1;desc="14 queries", imap;dur=152.7;desc="2 commands",
               plugins;dur=21.4;desc="11 hook calls", plugin-sender-trust;dur=18.9;desc="message_view"
```

- **`total`**: the whole request, in milliseconds.
- **`db`**: SQLite (`db.q`, `one`, `run`, `many`).
- **`imap`**: waiting on the mail server: opening a connection (TLS and greeting) and
  every IMAP command.
- **`smtp`**: sending, and checking a sending server.
- **`plugins`**: plugin hooks. The 8 slowest plugins each get an entry (`plugin-<id>`)
  with the hooks they ran.

The parts can overlap: a hook's time includes its own database and mail-server time, so
they don't add up to `total`. A measurement inside one of the same kind (STARTTLS while
opening an IMAP connection) counts once. Only names and durations are sent, never what a
message says. Background work (sync, IDLE, scheduled sends) isn't part of a request, so it
isn't measured.

`timing.py` keeps one `Timings` per request in a context variable that FastAPI carries
into its worker threads. To measure something new, wrap it in
`with timing.measure("db")` (or `imap`, `smtp`); outside a request that costs one lookup
and does nothing.

## Testing

```bash
scripts/test.sh          # everything
scripts/test.sh lint     # ruff, Python + JS syntax, shellcheck (seconds)
scripts/test.sh unit     # pytest tests/unit inside the image
scripts/test.sh e2e      # GreenMail + FukuMail, seeded, ~40 checks over HTTP
```

- `tests/unit/`: pure functions (query parser, threading, sanitising, tracker rules,
  trust scores, From identities), and folder sync and IDLE against a fake IMAP server.
- `tests/e2e/`: `seed.py` sends a known set of mails to GreenMail; `check_api.py`
  exercises the REST API and MCP (search, actions, identities, plugins), and that a new
  mail reaches an open `/api/events` stream.

When you add a feature, add a unit test for its logic and a line to `check_api.py`
for its route.
