# Writing plugins

Everything beyond the basics in FukuMail is a plugin. The built-in ones (in
`app/plugins/`) are good worked examples: start from the one closest to what you want.
A minimal plugin is in [`examples/plugins/hello/`](../examples/plugins/hello/), and
[`plugin.schema.json`](plugin.schema.json) describes `plugin.yaml` for editors and agents.
An administrator switches plugins on and off, and configures them, in **Admin → Plugins**
(or under `plugins:` in `config.yaml`). Changes apply immediately.

## Layout

```
data/plugins/hello/
├── plugin.yaml    required: the manifest
├── plugin.py      optional: server side (Python)
├── plugin.js      optional: browser side
└── plugin.css     optional: styles
```

Built-in plugins live in `app/plugins/` and yours in `data/plugins/`. Restart the container
after adding a plugin that has a `plugin.py`, because server code is loaded at start-up.

> Server code runs inside FukuMail with full access, to every user's mail, stored passwords
> and settings: plugins are not sandboxed. Browser code runs with the signed-in person's
> session. Only install plugins you trust.

## plugin.yaml

```yaml
id: hello                  # lowercase letters, digits and dashes
name: Hello
description: Says hello above every message.
version: 1.0.0
author: you
category: general          # privacy | security | productivity | reading | search | writing | fun | general
enabled_by_default: false
settings:                  # rendered as a form in the admin area
  - key: greeting
    type: string           # boolean | string | number | select | list
    label: What to say
    default: Hello!
  - key: api_key
    type: string
    label: API key
    secret: true           # never sent to browsers
    help: Shown under the field.
frontend:                  # optional: other file names than plugin.js and plugin.css
  gate: gate.js            # the ES module the /step page loads (see access_check)
  gate_style: gate.css
```

## Server side: plugin.py

```python
from fastapi import Depends
from fukumail.security import current_user


def register(api):
    # api.id, api.settings (dict), api.enabled, api.log, api.storage(user_id), api.router

    @api.hook("message_view")
    def view(ctx, parsed, msg):
        # ctx.user, ctx.account; parsed = the full parsed message; msg = what the browser gets.
        # The return value is sent to the browser as msg.plugins["hello"].
        return {"greeting": api.settings["greeting"]}

    @api.router.post("/count")                     # → POST /api/plugins/hello/count (it changes something)
    def count(user=Depends(current_user)):
        store = api.storage(user.id)                # per-user JSON key/value store
        n = store.get("n", 0) + 1
        store.set("n", n)
        return {"n": n}

    @api.mcp_tool("say_hello", "Greets someone.", {
        "type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]})
    def say_hello(user, args):
        return {"text": f"{api.settings['greeting']} {args['name']}"}
```

### Who may call a route

`current_user` lets in the web app and API tokens. An API token has a level, and FukuMail
checks it before your route runs: a **Counts only** token reaches only `GET /api/unread`,
a **Read** token only GET and HEAD, and **Read and change** and **Send** tokens everything
else. So:

- A GET route must only read. Never change anything in one, or a Read token could do it.
- A route that changes a **setting** (a switch, a rule, an account, a subscription) uses
  `browser_user` instead. It refuses every API token, so a leaked token can't change how
  FukuMail behaves:

```python
from fukumail.security import browser_user

@api.router.put("/me")
def set_on(body: dict = Body(...), user=Depends(browser_user)):
    ...
```

- Anything that makes mail go out calls `service.check_may_send(user)`, which only **Send**
  tokens pass.
- Agent tools say what they need: `api.mcp_tool(name, description, schema, access="read")`
  for a tool that only reads, `"change"` (the default) or `"send"`. Agents see and call only
  the tools their token's level covers, so mark every tool that only reads as `"read"`, or
  Read tokens won't get it.

### Hooks

| Hook | Arguments | Return |
| --- | --- | --- |
| `message_view` | `ctx, parsed, msg` | Data for the browser (`msg.plugins[id]`) |
| `remote_content_allowed` | `ctx, parsed, msg` | `True` / `False` / `None` (no opinion) |
| `before_send` | `ctx, email_message, payload` | A string to stop sending with that message |
| `after_send` | `ctx, email_message` | — |
| `transform_html` | `body, ctx, parsed, msg` | The new sanitised HTML (or `None` to leave it). Runs in a chain: each plugin gets the previous one's output |
| `fulltext_provider` | `ctx` | A function `fts_query -> (sql, params)` selecting `messages.rowid`s that match; ORed into every word search |
| `fulltext_missing` | `ctx, account_id, folder, limit` | UIDs of that folder your index hasn't read yet (at most `limit`), or `None` if you can't tell. With an answer, word searches in a fully cached folder run locally and ask the mail server only about these |
| `backup_copy` | `connection` | Nothing. A fresh copy of the database (a `sqlite3` connection, in a transaction) just before it is saved as a backup: drop data you can rebuild, so backups stay small. Don't touch other plugins' tables. Used by `local-index`, which leaves its search index out |
| `contact_suggestions` | `ctx, query, limit` | A list of `{name, email}` for the composer's address suggestions. They come before people you wrote to or had mail from |
| `new_mail` | `account, folder, count` | Nothing. Called after a sync fetched `count` new messages into a folder (from the IDLE watcher, background sync or a page). `account` has `id` and `user_id`; the new rows are already in the `messages` table. Runs in the sync thread: start a thread for slow work (`push` does). By the time that thread looks, more mail may have come in, so ask `cache.first_new_uid(api.storage(user_id), account.id, folder, count)` for the lowest UID to look at instead of taking the newest `count` (`mute` does) |
| `login_check` | `user_id, code` | A second sign-in step, after the password was right: `None` lets the person in, a string is the message to show (the browser then asks for a code and sends it as `code`). It is also called with `code` `''` to ask whether a step is on, so answer that without side effects. The step belongs to the mailbox: a new address that reaches the same mailbox (same server and username) is asked for the code of the user who turned it on. Unlike every other hook, one that raises stops the sign-in. Set `sign_in_step: true` in `plugin.yaml` too: then, if the plugin fails to load, people it stored data for can't sign in either (and nobody can, while its `require` setting is `required`). Used by `totp` |
| `access_check` | `user` | A step to finish before a browser session may use FukuMail (setting up two-step sign-in, say): `None` lets it through, a string is the message. Called on every signed-in browser request, so keep it fast. While it answers a string, that session reaches only `/api/plugins/<id>/…`; other requests get 403 with an `X-FukuMail-Gate: /step` header and the app goes to `/step`, which loads the module named `frontend.gate` in `plugin.yaml` into `#step`. API tokens aren't held back. A hook that raises refuses the request (503). Used by `totp` |
| `admin_user_actions` | `user_id` | A list of `{id, label, confirm, danger}` buttons for that person in Admin → Users |
| `admin_user_action` | `user_id, action` | Run the button `action` an admin pressed: return `{ok, message}`, or `None` for an action you don't know (answered as 400) |
| `message_indexed` | `account, folder, uid, msgid, parsed` | Nothing. Called by `local-index` for each message it has just downloaded and parsed (`parsed` as for `message_view`), in its background thread, so other plugins can read a message without downloading it again. Used by `tracker-stats`. Keep it fast |
| `user_removed` | `user_id, account_ids` | Nothing. A person was removed (Admin → Users, or a sign-in that starts them afresh). Tables that reference `users(id)` with `ON DELETE CASCADE` are cleared by themselves; delete what you keep per account here, because a later account can get the same id. Used by `local-index` |
| `notices` | `audience` | A list of short notes to show: `audience` is `"admin"` (Admin → Welcome) or `"user"` (Settings → About). Each is `{title, text, level, link}`: `level` is `info`, `ok` or `warn`, `link` is `{href, label}` with an http(s) address or a path in FukuMail. Admin notices can also carry `action: {label, post}`, a button that POSTs to one of your own routes (`/api/plugins/<id>/…`) and then draws the page again; people in Settings → About never get one. Shapes that don't fit are left out; the browser escapes all of it. Keep it cheap: it runs on every `/api/me`. Used by `update-check` |
| `startup` | — | Called once after all plugins load. Start background threads here and check `api.enabled` inside them |

Hooks run in plugin-id order and a failing hook is logged and skipped; it never breaks
the message or the send. Examples: `dav` (pages under Apps, `contact_suggestions`, `message_view` for invitations), `sieve` (an external protocol, settings tabs and MCP tools), `tracker-blocker` (`transform_html`), `local-index`
(`startup`, `fulltext_provider`), `list-unsubscribe` (`message_view` plus a route), `push`
(`new_mail`), `later` (a background thread, a page, and buttons in the composer and reader),
`mute` (`new_mail` with a thread, `message_view`, and an export that `push` asks so muted
conversations stay quiet), `pin` (a list transform that puts rows first and marks them, with
`app.relist()` when its data changes), `vip` (a sidebar section that is a search, row marks, and an export
`push` asks before it notifies), `undo-send` (a `beforeSend` interceptor that takes over sending, with a one-second background thread),
`backup` (admin-only routes with `Depends(current_admin)`), `update-check` (`notices` and a daily
check over the network, off by default), `screener` (`new_mail` with a
thread, and filters through the Sieve plugin's exports).

`parsed` has `subject`, `from`, `to`, `cc`, `date`, `msgid`, `text`, `html`, `attachments`,
`auth_results`, `received_spf`, `dkim_signatures`, `list_unsubscribe` and more. See
`fukumail/mail/parse.py`.

### Using another plugin's functions

A plugin offers functions to others with `api.export(name=fn, ...)` inside `register`. Another
plugin gets them with `plugins.exported(id)` (`from fukumail.plugins import plugins`): a dict of
the functions, or `{}` while that plugin is off or failed to load, so check for it every time
instead of keeping the dict. `sieve` exports `read(user, account)` (its state, with
`available` and the filter `model`) and `write(user, model, account)`, which `screener` uses to
add and remove its rules; `write` still refuses API tokens that may not send. `tracker-blocker` exports
`report(html)` (`{pixels: [{host, company}], links}`), which `tracker-stats` counts with, and `rules()`, a short fingerprint that changes when its rules do.
`phishing-check` exports `links(html)` (`[(href, text)]`) and `registered(host)` (`mail.example.co.uk` → `example.co.uk`),
and `sender-trust` exports `auth(parsed)` (`{spf, dkim, dmarc}` as the receiving server reported them, `{}` when it
didn't); `junk-stats` uses all three. `junk-stats` exports `spam_links(user_id, account_id, folder, domains)`:
which of the domains the spam in that person's Junk links to, `[(domain, messages)]`; the Phishing check warns with it.

Routes are only reachable while the plugin is enabled. MCP tools only appear while it is
enabled.

## Browser side: plugin.js

Plugins register through the browser global `FukuMail`.

```js
FukuMail.plugin('hello', (app, settings) => {
  // Show something above every message
  app.on('message', ({ msg, banners, extra, el, reload }) => {
    const data = msg.plugins.hello;
    if (!data) return;
    banners.insertAdjacentHTML('beforeend',
      `<div class="banner">${app.icon('info')}<span class="text">${app.esc(data.greeting)}</span></div>`);
  });

  // A button in the reader toolbar
  app.addReaderAction({ id: 'hello', label: 'Say hello', icon: 'zap',
    onClick: (msg) => app.toast(`Hello, ${msg.from.name}`) });
  // label and icon are read on every redraw (getters work); app.renderReaderBar() redraws
  // the toolbar, and `when: (msg) => bool` hides the button for some messages (see dark-mail)

  // A full page in the sidebar under “Apps” (calendar, contacts, stats…)
  app.addView({ id: 'hello', label: 'Hello', icon: 'grid',
    badge: () => 0,          // optional: a count shown next to it in the sidebar; call app.renderSidebar() when it changes
    after: 'mail-wrapped',   // optional: place it right below that view (else at the end)
    render: async (el) => { el.innerHTML = `<div class="reader-inner"><h1>${(await app.api('/api/plugins/hello/count', { method: 'POST' })).n}</h1></div>`; } });

  // A tab in the user's Settings
  app.addSettingsTab({ id: 'hello', label: 'Hello', icon: 'box',
    render: (el) => el.insertAdjacentHTML('beforeend', '<h3>Hello</h3>') });
});
```

### Events (`app.on`)

| Event | Data |
| --- | --- |
| `ready` | the app API |
| `folder` | `{account, folder, label, role}` |
| `list` | `{items, folder}` |
| `removed` | `{keys}`: messages left the list (archived, moved, deleted), just before it is drawn again. Keys are `app.keyOf(item)` |
| `message` | `{msg, el, banners, extra, reload(opts)}`; `extra` is the slot next to the sender's name |
| `compose` | the composer |
| `sent` | the payload that was sent |
| `mail` | `{account, folder, new, gone, changed}`: a folder changed on the server (live updates). The app has already refreshed the list and counts |
| `clock` | `'auto'`, `'24'` or `'12'`: the time format changed; redraw what shows times |
| `body` | `{msg, mode, doc, el, frame}` after a body is drawn. `mode` is `html` (inside the sandboxed frame: `doc` is its document), `text` or `plain` |
| `wrapped` | `{period, cards}` after Mail Wrapped is drawn: add your own `.wr-card` to `cards` for that period (`12m` or a year). `tracker-stats` does |
| `sidebar` | `{el}` after the sidebar is drawn (it is redrawn from scratch each time). Folder buttons carry `data-fkey` (`<account>:<folder path>`), `data-account`, `data-folder` and `data-role`; `folder-colors` uses this |

### Extension points

```js
// A section in the sidebar (see unified-folders and search-plus). `items` may be a
// function, re-evaluated on every redraw. An item opens a folder (`account` + `folder`;
// `__all__` = every folder, `__unified:<role>` = that role in every account) and, with
// `query`, runs a search there. `action` adds a button to the section title;
// `contextMenu(anchor, key)` handles right-clicks on items that carry a `key`.
app.addNavSection({
  id: 'mine', title: 'Mine',
  items: () => [{ folder: '__all__', label: 'Big mail', icon: 'paperclip', query: 'larger:5M', key: 'big' }],
  action: { label: 'Add', icon: 'plus', onClick: (button, app) => app.toast('add') },
  contextMenu: (anchor, key) => app.menu(anchor, [{ label: `Remove ${key}`, icon: 'trash', danger: true, onClick: () => {} }]),
});

// Change the message list before it is drawn (conversations groups by thread).
// A row with `members: [...]` stands for several messages; every action applies to all.
// A row's `marks: [{icon, label}]` show as small icons beside the date (pin uses one).
// Transforms run whenever the list is drawn; call app.relist() when your own data changed.
app.addListTransform((items, { folder }) => items);

// Items for a folder's right-click menu in the sidebar (see folder-colors; on a phone, a
// long press opens it). Called each
// time the menu opens with {account, folder, name, role, key}; return a list of menu items
// (as for app.menu) or [].
app.addFolderMenuItems((f, anchor) => (f.role ? [] : [{ label: 'Say hi', icon: 'zap', onClick: () => app.toast(`Hi from ${f.name}`) }]));

// Items for a message's menu in the list (right-click; a long press on a phone). `row` is the
// row pressed (a conversation row has `members`), `items` the messages the menu acts on: the
// whole selection when the row is part of it. Return menu items (as for app.menu) or [].
// pin uses it for Pin to top / Unpin.
app.addRowMenuItems((row, items) => (items.length === 1 ? [{ label: 'Say hi', icon: 'zap', onClick: () => app.toast(row.subject) }] : []));

// Veto or change something before it happens. Return false to stop. Interceptors run
// lowest `order` first (default 0); undo-send uses 100 because it takes over sending.
// The composer: composer.editor (insert({text, html}) at the cursor; ownPart() is what was
// written, without signature and quote; see templates), composer.form(payload) (FormData with
// the attachments, as /api/send takes it), composer.hold() (hide it and drop its local draft while you send),
// composer.resume() (bring it back to edit) and composer.finish() (close it: sent).
// payload.send_at (Unix time) is set when the message is being scheduled (send later) instead of sent now.
app.intercept('beforeSend', async (payload, composer) => true, { order: 0 });
```

Read-only helpers for plugins: `app.identities()`, `app.signatures()`,
`app.actionFolderName(account, 'archive'|'junk'|'trash')`, `app.allFolders()`,
`app.itemByKey(key)`, `app.expand(items)` (rows → real messages), `app.setSearch(q, {everywhere})`,
`app.rowMenu(anchor, items)`, and `app.util.{textToHtml, displayName, shortDate, longDate,
avatar, fileSize, debounce, hashIndex, timeOf, clockOptions, clock}`. Show times with
`app.util.timeOf(date)` (or `timeOf(date, {hourOnly: true})`), or pass `app.util.clockOptions()`
to `Intl.DateTimeFormat`, so they follow the person's time format; `app.util.clock()` is
`'auto'`, `'24'` or `'12'`.

### Per-user plugin preferences

Store a person's choices for your plugin under `app.prefs.plugin_prefs[id]` (saved with
`app.setPref('plugin_prefs', {...app.prefs.plugin_prefs, [id]: value})`), and server-side
state in `api.storage(user.id)`. Admin settings in `plugin.yaml` are for the whole server.

### Useful methods

`app.api(path, {method, body, form})`, `app.toast(text, {action, onAction, error, timeout})` (returns `{el, close}`),
`app.menu(anchor, items)` (an item is `{label, icon, hint, key, danger, onClick}`; `key` is a keyboard shortcut, hidden on touch screens), `app.icon(name)`, `app.esc(text)`, `app.state`, `app.prefs`,
`app.setPref(key, value)`, `app.next()`, `app.prev()`, `app.reply('reply'|'all'|'forward')`,
`app.compose({to, subject, text})`, `app.editor({format, html, text, onChange, placeholder})` (a formatted-text editor of your own: put its `toolbar` and `el` on the page; `value()` gives `{text, html}`), `app.archive()`, `app.trash(items, {permanent})`,
`app.junk()`, `app.notJunk()`, `app.toggleRead()`,
`app.toggleFlag()`, `app.moveMenu(button)`, `app.tagItems(tagId, add)`, `app.goRole('inbox')`, `app.toggleFocus()`, `app.toggleRail()`,
`app.fontStep(±0.05)`, `app.setViewMode('html'|'text')`, `app.openSettings(tab)`, `app.refresh()`, `app.relist()` (run the list transforms again),
`app.openView(id)` (a page added with `addView`), `app.openMessage({account, folder, uid})` (opens that message in its folder),
`app.search(q)` (searches all folders, as if typed in the search box).

Icon names are listed in `app/static/js/icons.js`. Style plugins with the theme tokens
(`var(--accent)` and so on; see [themes.md](themes.md)) so they match every theme.

## Checking your plugin

`scripts/test.sh lint` checks the syntax of every `plugin.py` and `plugin.js`. Add unit
tests for pure functions in `tests/unit/` (the `load_plugin('id')` helper imports a
plugin's `plugin.py`), and an end-to-end check in `tests/e2e/check_api.py` if it adds
routes or hooks.

Each API response's `Server-Timing` header shows how long your plugin's hooks took
(`plugin-<id>`, for the slowest plugins of that request), in the browser's developer tools.
A hook that runs when a message opens (`message_view`, `transform_html`) holds up the
reader, so keep slow work, like network lookups, cached or out of it.
