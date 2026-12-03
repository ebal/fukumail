# API and MCP

## Authentication

Create a personal token in the app: **Settings → API & agents → Create token**. Send it as:

```
Authorization: Bearer hal_…
```

A token acts as you; revoke it in the same place. The administrator can turn tokens off
(`api.enabled: false`). The web app itself uses a session cookie, plus an `X-Halcyon: 1`
header on changes.

## REST

The full, interactive reference is at `/api/docs`. The most useful endpoints:

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/folders` | Accounts and folders with unread and total counts |
| POST | `/api/folders` | `{account, name, parent?}`: create a folder, inside `parent` when given. Returns `{folder}` (its id) |
| POST | `/api/folders/rename` | `{account, folder, name}`: rename in place; subfolders follow. Special folders get 400 |
| POST | `/api/folders/delete` | `{account, folder}`: messages go to Trash first, then the folder is deleted. Returns `{moved, trash}`. Special folders, folders used by Folders & actions, and folders with subfolders get 400 |
| GET | `/api/events` | Server-sent events: `event: mail` with `{account, folder, new, gone, changed}` when a folder changes on the server. New mail arrives within seconds (IMAP IDLE). `sync.push: false` turns it off (404) |
| GET | `/api/sync/status` | Per folder: messages on the server and in the cache, `complete`, `synced_at`; per account: IDLE `push.mode` (`idle`, `polling`, `retrying`, `off`) |
| POST | `/api/sync/run` | Sync every folder of your accounts now, in the background |
| GET | `/api/messages?folder=INBOX&account=1&q=…&offset=0&limit=50` | List or search a folder |
| GET | `/api/messages?folder=__all__&q=…` | Search every cached folder |
| GET | `/api/messages?folder=__unified__` | All inboxes together |
| GET | `/api/messages?folder=__unified:sent` | One role (`sent`, `archive`, `drafts`, `junk`, `trash`) across all accounts |
| GET | `/api/messages?folder=__tag:3` | Everything with tag 3 |
| GET | `/api/message?account=1&folder=INBOX&uid=42` | One message: headers, text, attachments, tags, plugin data |
| GET | `/api/message/body?…&images=1` | Sanitised HTML body |
| GET | `/api/message/source?…` | Raw message (.eml) |
| GET | `/api/attachment?…&part=2` | Download an attachment |
| POST | `/api/messages/flags` | `{account, folder, uids, add: ["\\Seen"], remove: []}` |
| POST | `/api/messages/move` | `{account, folder, uids, dest}` |
| POST | `/api/messages/archive` | `{account, folder, uids}`: to the chosen Archive folder. Returns `{folder}` |
| POST | `/api/messages/delete` | `{account, folder, uids, permanent?}`: to the Trash folder or deleted for good, per the person's *Folders & actions* setting; `permanent: true` forces it. Returns `{permanent, folder}` |
| POST | `/api/messages/junk` | `{account, folder, uids}`: to the chosen Junk folder; also sets `$Junk` so the server's spam filter learns |
| POST | `/api/messages/notjunk` | Back to the Inbox, sets `$NotJunk` |
| POST | `/api/folders/empty` | `{account, folder}`: deletes every message in the Trash or Junk folder for good (other folders get 400). Returns `{deleted, role}` |
| POST | `/api/messages/tags` | `{account, folder, uids, add: ["Work"], remove: []}` |
| GET/POST/PUT/DELETE | `/api/tags` | Manage tags |
| POST | `/api/send` | multipart: `message` (JSON) and `attachments` (files) |
| POST | `/api/drafts` | Same as send; saves to Drafts |

The `message` JSON for send and drafts:

```json
{
  "account": 1,
  "identity": "work",
  "to": ["Ada <ada@example.org>"], "cc": [], "bcc": [],
  "subject": "Hello", "text": "Plain text body",
  "in_reply_to": "<id@example.org>", "references": "<…>",
  "reply_of": {"account": 1, "folder": "INBOX", "uid": 42},
  "forward_of": {"account": 1, "folder": "INBOX", "uid": 7},
  "draft_uid": 3
}
```

`identity` is the id or address of one of the person's From identities (Settings →
Writing); leave it out for their default. Other addresses can be turned off, or limited
to some domains, by the administrator (`mail.identities` in `config.yaml`).

### Search syntax

| Kind | Examples |
| --- | --- |
| Words and phrases | `invoice`, `"exact phrase"` (subject, sender, snippet, and the body with the local index) |
| Fields | `from:ada` `to:` `cc:` `bcc:` `subject:` `body:` `text:` |
| State | `is:unread` `is:read` `is:flagged` `is:unflagged` `is:answered` `has:attachment` |
| Tags and folders | `tag:work` (or `label:`), `in:archive` (when searching all folders) |
| Dates | `before:2026-01-31` `after:2025-12-01` `on:2026-03-14` `older_than:30d` `newer_than:2w` (d, w, m, y) |
| Size | `larger:5M` `smaller:100K` |
| Logic | `OR` or `\|`, `-word` or `NOT word`, brackets: `(from:ada OR from:grace) -is:read` |

Parts the mail server understands go to it as an IMAP SEARCH. The rest (tags, `in:`,
anything in "All folders") runs on Halcyon's cache.

## MCP

Endpoint: `POST /mcp` (MCP streamable HTTP; replies are plain JSON). Same bearer token.

```bash
claude mcp add --transport http halcyon https://mail.example.com/mcp \
  --header "Authorization: Bearer hal_…"
```

| Tool | Does |
| --- | --- |
| `list_folders` | Accounts, folders, unread counts |
| `list_messages` | A folder's newest messages (optionally unread only, or filtered) |
| `search_messages` | Search with the syntax above, in one folder or everywhere |
| `read_message` | One message as text, with headers, tags and attachment names |
| `set_flags` | Read/unread, flagged |
| `move_messages`, `archive_messages` | Organise (Archive uses the person's chosen folder) |
| `junk_messages` | Mark as junk (`junk: true`) or not junk |
| `list_identities` | The From addresses this person may use |
| `create_folder`, `rename_folder` | Make or rename folders |
| `delete_folder` | Delete a folder (its messages go to Trash); needs `confirm: true` |
| `empty_folder` | Empty the Trash or Junk folder for good; needs `confirm: true` |
| `list_tags`, `tag_messages` | Tags by id or name (new names are created) |
| `create_draft` | Write a draft or a reply draft for you to review; `from` picks an identity |
| `send_message` | Only when the administrator sets `mcp.allow_send: true` |
| `check_sender_domain` | sender-trust plugin: grade a domain's mail set-up |
| `get_conversation` | conversations plugin: every message in a thread, oldest first |
| `mail_stats` | mail-wrapped plugin: volume, top senders and rhythm for a year |

Plugins can add their own tools; see [plugins.md](plugins.md).
