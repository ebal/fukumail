# FukuMail

Fuku (福) is Japanese for good fortune. "FukuMail" reads as "good-fortune mail" that brings you luck, not trouble.

FukuMail is a calm, minimal, self-hosted webmail that runs as one Docker Compose service. It speaks IMAP and SMTP (SSL/TLS or STARTTLS) and keeps its own data in SQLite. It's built from plain HTML5, CSS3 and JavaScript with no build step. Anything beyond the basics is a plugin you switch on in the admin interface, and a local AI agent can work with your mail through the built-in [MCP](https://modelcontextprotocol.io/) server.

### Screenshots

<a href="docs/screenshots/inbox.png"><img src="docs/screenshots/inbox.png" alt="The inbox and a conversation in the Morning theme"></a>

<table>
<tr><td width="50%"><a href="docs/screenshots/dark.png"><img src="docs/screenshots/dark.png" alt="Tokyo Night theme, a message with four attachments"></a><br>Seventeen themes. Here Tokyo Night, with a message and its attachments.</td><td width="50%"><a href="docs/screenshots/compose.png"><img src="docs/screenshots/compose.png" alt="Writing a message in a window next to the conversation"></a><br>Write next to the conversation. Send later, and drafts kept on the device.</td></tr>
<tr><td width="50%"><a href="docs/screenshots/search.png"><img src="docs/screenshots/search.png" alt="The search builder with a query being built"></a><br>The search builder writes the query for you.</td><td width="50%"><a href="docs/screenshots/attachment-preview.png"><img src="docs/screenshots/attachment-preview.png" alt="A photo attachment in the large preview"></a><br>Preview pictures, PDFs and Office files without downloading.</td></tr>
<tr><td width="50%"><a href="docs/screenshots/phishing.png"><img src="docs/screenshots/phishing.png" alt="A phishing message with its warnings"></a><br>Look-alike senders and deceptive links get a clear warning.</td><td width="50%"><a href="docs/screenshots/newsletter.png"><img src="docs/screenshots/newsletter.png" alt="A newsletter with trackers blocked and one-click unsubscribe"></a><br>Trackers blocked, and one-click unsubscribe.</td></tr>
<tr><td width="50%"><a href="docs/screenshots/invitation.png"><img src="docs/screenshots/invitation.png" alt="A meeting invitation with Add to calendar"></a><br>Invitations go into your calendar in one click.</td><td width="50%"><a href="docs/screenshots/calendar.png"><img src="docs/screenshots/calendar.png" alt="The calendar in the Work week view"></a><br>CalDAV calendars: month, week, work week and agenda.</td></tr>
<tr><td width="50%"><a href="docs/screenshots/contacts.png"><img src="docs/screenshots/contacts.png" alt="The CardDAV address book"></a><br>CardDAV contacts, also used for address suggestions.</td><td width="50%"><a href="docs/screenshots/feeds.png"><img src="docs/screenshots/feeds.png" alt="RSS and Atom feeds next to the mail"></a><br>Follow sites and blogs through RSS and Atom.</td></tr>
<tr><td width="50%"><a href="docs/screenshots/later.png"><img src="docs/screenshots/later.png" alt="The Later page with a snoozed message and a scheduled send"></a><br>Snoozed mail and scheduled sends in one place.</td><td width="50%"><a href="docs/screenshots/filters.png"><img src="docs/screenshots/filters.png" alt="Server-side filters in Settings"></a><br>Filters run on your mail server, even with FukuMail closed.</td></tr>
<tr><td width="50%"><a href="docs/screenshots/screener.png"><img src="docs/screenshots/screener.png" alt="The Screener with three first-time senders, their sender checks and Let in or Screen out"></a><br>First-time senders wait for you to let them in, with their checks shown.</td><td width="50%"><a href="docs/screenshots/trackers.png"><img src="docs/screenshots/trackers.png" alt="The Trackers page: how much mail tracks you, the companies, their servers and the senders"></a><br>See who tracks your mail: companies, servers and senders.</td></tr>
<tr><td width="50%"><a href="docs/screenshots/tokens.png"><img src="docs/screenshots/tokens.png" alt="Settings, API and agents: making a token with a level and a lifetime, and the token list"></a><br>Give each script or agent its own token, with only the level it needs.</td><td width="50%"><a href="docs/screenshots/junk.png"><img src="docs/screenshots/junk.png" alt="The Junk report: maybe-not-spam, junk counts, a bar per day, where spam links point and who sends it"></a><br>See where your spam comes from, rescue good mail, and share the report.</td></tr>
</table>

On an iPhone it installs as an app, with the same features:

<table>
<tr><td width="33%"><a href="docs/screenshots/phone-inbox.png"><img src="docs/screenshots/phone-inbox.png" alt="The inbox on an iPhone"></a></td><td width="33%"><a href="docs/screenshots/phone-reader.png"><img src="docs/screenshots/phone-reader.png" alt="Reading a conversation on an iPhone"></a></td><td width="33%"><a href="docs/screenshots/phone-calendar.png"><img src="docs/screenshots/phone-calendar.png" alt="The calendar agenda on an iPhone"></a></td></tr>
<tr><td width="33%"><a href="docs/screenshots/phone-compose.png"><img src="docs/screenshots/phone-compose.png" alt="Writing a message on an iPhone"></a></td><td width="33%"><a href="docs/screenshots/phone-screener.png"><img src="docs/screenshots/phone-screener.png" alt="The Screener on an iPhone"></a></td><td width="33%"><a href="docs/screenshots/phone-trackers.png"><img src="docs/screenshots/phone-trackers.png" alt="The Trackers page on an iPhone"></a></td></tr>
</table>

All the mail, people and events in these pictures are made up. `scripts/screenshots.sh` takes them again from demo data.

### Features

- **Quiet design**: a pastel palette and 17 themes: Morning, Dusk, Classic, Sakura, Dracula, Solarized, Nord, Gruvbox, Catppuccin, Rosé Pine and Tokyo Night, in light and dark versions. Match system switches between the light and dark theme each person picks. Each theme is one CSS file of design tokens, and you can add your own.
- **Easy to read**: focus mode, adjustable text size (also for HTML mail), a serif reading font, quoted replies folded away.
- **Rich ⇄ text**: switch any message between its original HTML and clean text. Plain-text mail is shown with links and paragraphs.
- **Actions without menus**: Reply, Reply all and Forward sit next to each other. Archive, Junk and a red Delete appear on hover over a row. Right-click any message for every action.
- **Your folders, your rules**: choose which folder Archive and Junk use, and whether Delete moves to Trash or deletes for good. Settings are per account. Junk also teaches the server's spam filter.
- **Formatted or plain text**: bold, lists, links and quotes from a small toolbar or the keyboard (`- ` starts a list). Pasted text keeps its formatting but not its fonts and colours. Replies quote the original cleanly; replies to plain-text mail stay plain text.
- **Several From addresses and signatures**: pick the sender while writing. Replies come from the address the mail was sent to.
- **Drag and drop**: drag messages onto folders, tags, Junk or Trash, or files onto a message you're writing. Shift- or Ctrl-click to select several, or select all the results of a search at once.
- **Tags** with pastel colours, kept by Message-ID so they follow a message between folders.
- **Search** with expressions like `(from:ada OR from:grace) -is:read has:attachment newer_than:30d`. A search builder and saved searches come with it, and with the local index it finds words inside message bodies and attachment names across every folder.
- **Conversations**: replies grouped together, with earlier messages shown above the one you're reading.
- **Filters and vacation reply**: rules such as "from the newsletter, move to Reading and mark as read", and an out-of-office reply with dates. They're stored on your mail server (ManageSieve), so they run even when FukuMail is closed. Start one from any message with "Filter messages like this".
- **Calendars and contacts**: connect any CalDAV/CardDAV server (Nextcloud, Radicale, Baïkal, SOGo, Fastmail, iCloud…), several accounts and as many calendars as you have, each with its own colour. Month, week, work week (Monday to Friday) and agenda views; add, edit and move events between calendars; repeating events. Invitations in mail get an "Add to calendar" button, and your contacts appear first in address suggestions.
- **Tasks**: a board with To do, In progress, On hold, Done and Cancelled, over the task lists on your CalDAV server, so your phone and other task apps see the same tasks. Drag cards between columns (or use "Move to…" on a phone), and turn any email into a card with **Make a task**; the card opens its email again.
- **Attachment preview**: click a PDF, picture, text or Office file (Word, Excel, PowerPoint, OpenDocument) to see it in a large preview. PDFs use your browser's own viewer (zoom, search, print); on phones without one, FukuMail draws the pages. Office files show their text, tables, sheets and slides. Arrows move between the attachments of a message.
- **Screener**: mail from people you have never exchanged mail with waits in a **New senders** folder instead of your Inbox. Let them in, or screen them out: their mail goes to Junk from then on, through a filter on your mail server when it has one. Each sender shows whether they passed the sender checks and any phishing warnings before you decide. Off until you turn it on in Settings → Screener.
- **Send later and snooze**: pick a time next to Send, or snooze a message until tomorrow morning: it leaves the Inbox on every device and comes back unread. The Later page lists both.
- **Undo send**: after Send, the message waits a few seconds with an **Undo** button. The server holds it, so it still goes out if you close the page or lock your phone. Pick the delay, or turn it off, in Settings → Undo send.
- **Push notifications**: new mail shows a notification on your phone or computer even with FukuMail closed (needs HTTPS).
- **Feeds**: follow websites and blogs through RSS or Atom, next to your mail. Paste a site's address and FukuMail finds its feed. Folders, starred items, unread counts, OPML import and export, podcasts that play in place, and updates in the background.
- **Live and fast**: new mail shows up within a second or two (IMAP IDLE), without reloading. Every folder is kept in a local cache in the background, so lists open from it and "All folders" search covers everything. With CONDSTORE servers such as Dovecot, checking an unchanged folder costs one round trip.
- **Offline**: recent mail is kept in the browser. You can read and reply on a plane, and sends wait in an Outbox until you're back online.
- **Unified folders**: all inboxes, sent and archives across accounts, plus smart folders such as Unread, Flagged, Today and Attachments.
- **Privacy**: remote images are blocked by the browser's Content-Security-Policy. You can allow them once, or always for a message, a sender or a domain. Tracking pixels and `utm_` link parameters are removed even when images are allowed. Newsletters get a one-click Unsubscribe.
- **Sender trust**: an SPF/DKIM/DMARC score in percent, coloured from green to red, plus an A–F grade of the sender domain's mail set-up.
- **Phishing warnings**: a warning above messages from look-alike domains (paypa1.com, letters from other alphabets), with a fake address in the sender's name, with replies going to a free mail address, or with links that say one site and open another.
- **Mail Wrapped**: your year in mail. Top senders, busiest day, monthly volume and a weekly rhythm heatmap.
- **Passwords and sending servers**: reading and sending can use the same password or different ones. Add other SMTP servers (a work relay, your provider's), pick the default, and choose a server per From address. FukuMail signs in once to check a server before saving it.
- **API & MCP**: personal API tokens, a REST API (`/api/docs`), and an MCP endpoint for AI agents. Each token has a level (Counts only, Read, Read and change, or Send) and lasts at most 90 days, and no token can change your settings. A Counts only token feeds a dashboard widget with unread counts and nothing else.
- **Admin interface** with a setup checklist, connection tests, plugin switches and settings.
- **Responsive** for phones and tablets, and installable as an app over HTTPS. On a phone: a toolbar that fits the screen with a **More** menu, a round button to write, swipe right to go back, swipe a message to archive or delete it, pull to refresh, settings as a list, and room for the notch and home bar.

## Installation

### Requirements

- Docker with Compose v2
- An IMAP and SMTP server, for example Dovecot and Postfix, or your provider's

### Steps

```bash
cd fukumail
cp .env.example .env
```

Edit `.env`:

```bash
APP_SECRET=$(openssl rand -base64 48)   # paste the output; encrypts stored mail passwords
ADMIN_PASSWORD=choose-something-long
BIND_ADDR=127.0.0.1                     # or your LAN address to reach it from a phone
PUID=1000                               # `id -u`
PGID=1000                               # `id -g`
```

Put your servers in `config.yaml` (or skip this and use the admin interface):

```yaml
mail:
  imap: { enabled: true, host: imap.example.com, port: 993, security: ssl }
  smtp: { host: smtp.example.com, port: 587, security: starttls, auth: true }
```

Start it:

```bash
docker compose up -d --build
docker compose ps        # STATUS shows (healthy) after ~20 s
```

FukuMail runs as the `PUID`/`PGID` user from `.env` and keeps its database in `data/`, so set them to your own `id -u` and `id -g`. If the log says it can't write to its data folder, it also says which of the two to fix.

To run a second copy on the same machine, for example to try a new version, first change `name:` and `container_name:` in `docker-compose.yml` and `PORT` in `.env`. Otherwise the second copy replaces the first one's container.

## Usage

### First-time setup (5 minutes)

1. Open `http://<host>:8780/admin` and sign in with `ADMIN_PASSWORD`. To ask for a code from an authenticator app too, set `ADMIN_TOTP_SECRET` (see `.env.example`). When setup is done, `ADMIN_ENABLED=false` in `.env` switches the admin area off until you need it again. The admin sign-in allows 5 wrong tries per visitor in 15 minutes, and 100 an hour from everyone together. A restart clears only the second, so a flood of wrong guesses can't keep you out for long.
2. **Mail servers**: check the IMAP and SMTP settings and press **Test** next to each. You should see `Connected in … ms`.
3. **Plugins**: switch on what you want.
4. Open `http://<host>:8780/` and sign in with your normal email address and password. FukuMail checks them against your mail server and stores them encrypted with `APP_SECRET`.
5. For offline mode and phone install, serve FukuMail over HTTPS through a reverse proxy (below). FukuMail itself keeps speaking plain HTTP to the proxy; the admin checklist ticks HTTPS when the proxy tells it the page came over HTTPS.

### HTTPS with Caddy

```caddyfile
mail.example.com {
    reverse_proxy 127.0.0.1:8780
}
```

FukuMail believes `X-Forwarded-*` headers from the proxies in `FORWARDED_ALLOW_IPS`, so cookies are marked `Secure` automatically behind TLS and the sign-in rate limit sees each visitor's own address. The default (`127.0.0.1,::1,172.16.0.0/12`) covers a proxy on the same host or in a Docker container. If your proxy runs on another machine, add its address in `.env`:

```bash
FORWARDED_ALLOW_IPS=127.0.0.1,::1,172.16.0.0/12,192.168.1.10
```

Never set it to `*`: anyone could then fake their address and get past the rate limit.

The default trusts every Docker network on the host (`172.16.0.0/12`). If other containers run there, any of them could fake a visitor's address the same way. Trust only your proxy's network instead. This shows its range:

```bash
docker network inspect <network> -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}'
```

Then put that range in `.env`, for example `FORWARDED_ALLOW_IPS=127.0.0.1,::1,172.19.0.0/16`.

### Everyday use

| Action | How |
| --- | --- |
| Move or tag | Drag a message onto a folder or tag, or use the toolbar |
| Select several | Click the avatar, or Shift/Ctrl-click |
| Focus | The ⤢ button (or `z`): hides everything but the message |
| Text size | The − and + buttons, or Settings → Appearance |
| Rich / Text | The switch above each message (or `t`) |
| Images | “Show once” or “Always…” on the banner above the message |
| Every action | Right-click a message, or long-press it on a phone (Shift+right-click for the browser's own menu) |
| Quick actions | Hover over a row: Archive, Junk, Delete, Read, Flag (choose which in Settings → Folders & actions) |
| Delete for good | Shift+Delete, or set Delete to “Delete for good” in Settings → Folders & actions |
| Folders | **+** next to "Folders" makes one. Right-click a folder (long-press on a phone) for New subfolder, Rename, Hide from sidebar or Delete (its mail goes to Trash) |
| Collapse folders | The arrow next to a folder with subfolders folds them (a folded folder shows their unread count). Click a section title (Folders, Tags, Unified, Apps) to fold the whole section |
| Hide folders | Right-click → Hide from sidebar, or untick folders in Settings → Folders & actions. "Hidden folders" at the end of the list shows them again |
| Filters & vacation reply | Settings → Filters and Settings → Vacation reply, or the filter button above a message |
| Calendar & contacts | **Calendar** and **Contacts** under Apps in the sidebar. Add your accounts in Settings → Calendars & contacts |
| Add to calendar | Open an invitation and press **Add to calendar** above it |
| Tasks | **Tasks** under Apps in the sidebar. **Make a task** in the toolbar of an open email (on a phone, under More) turns it into a card |
| Empty Trash or Junk | Open the folder and press **Empty Trash** (or **Empty Junk**) next to its name |
| Search | Type an expression, or use the filter button to build one; ⌘/Ctrl+S saves it to the sidebar |
| Send as | The From line while writing, when you have more than one identity (Settings → Writing) |
| Sending password | At sign-in, untick "Use this password for sending mail too". Or later: Settings → Accounts → Edit next to "Your mail server" |
| More sending servers | Settings → Accounts → **Add a sending server**; the round button picks the default. Writing → Send as picks a server per address |
| New mail password | Changed it at your provider? Settings → Accounts → **Change password** |
| Feeds | **Feeds** under Apps; **+** follows a site or feed. Right-click or long-press a feed to rename, move to a folder or unfollow. Keys: `j`/`k` next and previous, `s` star, `m` read or unread, `o` open the site, `r` check now, `Shift+A` mark all read. OPML in Settings → Feeds |
| Undo send | Press **Undo** on the "Sending in 10 s" note at the bottom: the message comes back to edit. Change the wait in Settings → **Undo send** (Off, 5, 10, 20 or 30 seconds) |
| Send later | The clock next to **Send**: later today, tomorrow morning or afternoon, next week, or pick a time. **Later** under Apps lists them: send now, or Edit (back to Drafts) |
| Snooze | The clock above a message: it moves to a **Snoozed** folder and comes back to where it was, unread, at that time |
| Screener | Settings → **Screener** → turn it on. New first-time senders then wait on the **Screener** page under Apps: **Let in** or **Screen out**, with Undo. Settings → Screener lists past decisions; **Forget** removes one |
| Notifications | Settings → **Notifications** → Turn on, on each device (needs HTTPS). **Send a test** checks it |
| Attachments | Click a PDF, picture, text or Office file to preview it; `←`/`→` move between attachments, `Esc` closes. Ctrl-click opens it in a new tab. Click a picture for its actual size |
| Time format | Settings → Appearance → **Time format**: Automatic, 24-hour or AM/PM, for the message list, messages, the calendar and everything else (also under your calendars on the Calendar page) |
| Narrow sidebar | The **«** button at the bottom of the sidebar (or `[`) shrinks it to icons; hover an icon for its name and count. **»** brings it back. Remembered per person |
| Undo | Archive, delete and move wait 4 seconds; press **Undo** on the toast |

With the keyboard-shortcuts plugin on, press `?` for the full list (`e` archive, `!` junk,
`#` delete, `r`/`a`/`f` reply, reply all, forward, `[` narrow sidebar).

### On an iPhone

1. Open your FukuMail address (`https://…`) in Safari and sign in.
2. Tap **Share**, then **Add to Home Screen**. Open FukuMail from its new icon from now on: it runs full screen, like an app.
3. In **Settings → Notifications**, tap **Turn on** and allow notifications. iOS shows web notifications only for apps on the Home Screen.

In a message, the toolbar keeps Back, Reply, Archive, Junk, Delete and Move; everything else is under **⋯**. Swipe right to go back to the list. The round pen button at the bottom right writes a new message.

In the list, swipe a message right to archive it or left to delete it (**Undo** in the note that appears), and pull the list down to refresh it.

### Connect an AI agent (MCP)

In the app: **Settings → API & agents → Create token**, with the level the agent needs (Read, Read and change, or Send). Then, for Claude Code:

```bash
claude mcp add --transport http fukumail https://mail.example.com/mcp \
  --header "Authorization: Bearer fukumail_…"
```

Agents get only the tools their token's level allows: `list_folders`, `mailbox_quota`, `list_messages`, `search_messages`, `read_message`, `set_flags`, `move_messages`, `archive_messages`, `junk_messages`, `empty_folder`, `create_folder`, `rename_folder`, `delete_folder`, `list_tags`, `tag_messages`, `list_identities`, `create_draft`, plus plugin tools such as `check_sender_domain`, `get_conversation` and `mail_stats`. `send_message` only appears with a Send token and `mcp.allow_send: true`. See [docs/api.md](docs/api.md).

### REST API

```bash
curl -H "Authorization: Bearer fukumail_…" "http://localhost:8780/api/messages?folder=INBOX&limit=5"
```

Interactive reference: `http://<host>:8780/api/docs`.

For a dashboard, make a **Counts only** token: it can read `GET /api/unread?folder=INBOX` and nothing else. Settings → API & agents has a ready-made [Homepage](https://gethomepage.dev) widget, and [docs/api.md](docs/api.md#unread-counts-for-a-dashboard) explains the answer.

### Configuration

| Where | What |
| --- | --- |
| `.env` | Secrets and Docker settings: `APP_SECRET`, `ADMIN_PASSWORD`, `ADMIN_TOTP_SECRET`, `ADMIN_ENABLED`, `BIND_ADDR`, `PORT`, `PUID`, `PGID`, `LOG_LEVEL` |
| `config.yaml` | Everything else, commented. Mounted read-only. |
| Admin interface | Changes are stored as overrides in SQLite on top of `config.yaml`, which is never rewritten. **Configuration file → Clear all overrides** goes back to the file. |

FukuMail looks names up through Docker, which uses the host's resolvers, so mail servers with LAN-only names work. If it can't find a server that the host can, give the container its own resolvers with `dns:` in `docker-compose.yml` (there's a commented example).

### Data and backups

Everything FukuMail keeps is in `./data`:

- `fukumail.db`: users, encrypted credentials, tags, header cache and plugin data
- `themes/`: your themes
- `plugins/`: your plugins

Your IMAP mail stays on the mail server. Back up `./data` and `.env` together: the database is useless without `APP_SECRET`.

The `backup` plugin copies the database every night (03:00 by default) into `./data/backups`, gzipped, checked (the copy, and then the compressed file read back), and keeps the last 7. To keep them on another disk, mount a folder at `/backups` (there's an example in `docker-compose.yml`) and set Admin → Plugins → Backup → folder to `/backups`. A backup holds FukuMail's own data: people, settings, tags, filters and calendar links. Your mail stays on your mail server, which needs its own backups. Mail sync keeps running while it works. The search index is left out, which keeps a copy small: after a restore, FukuMail reads your mail again in the background to rebuild it, and searches ask the mail server meanwhile.

The database file never shrinks by itself: SQLite reuses the space that deleted data leaves. To give it back to the disk, for example after upgrading to 0.30 (the search index became much smaller), stop FukuMail and compact the file:

```bash
docker compose stop fukumail
docker compose run --rm --no-deps fukumail python -c "import sqlite3; sqlite3.connect('/data/fukumail.db').execute('VACUUM')"
docker compose start fukumail
```

On a hard disk this can take several minutes for a large database. Copy that folder off the machine too: a backup on the same disk doesn't survive the disk. To restore, stop FukuMail, unzip a copy over `data/fukumail.db`, delete `data/fukumail.db-wal` and `data/fukumail.db-shm`, and start it again with the same `.env`.

### Themes and plugins

- Themes: [docs/themes.md](docs/themes.md). Copy a CSS file, change the colours, done.
- Plugins: [docs/plugins.md](docs/plugins.md). A folder with `plugin.yaml`, plus optional `plugin.py` (server) and `plugin.js` (browser).

Built-in plugins:

| Plugin | What it does |
| --- | --- |
| `remote-images` | Blocks remote content; allow it per message, sender or domain |
| `tracker-blocker` | Removes tracking pixels (Mailchimp, SendGrid, HubSpot and more) and tracking parameters from links |
| `sender-trust` | SPF / DKIM / DMARC score in percent, coloured green → red, and an A–F domain grade (SPF, DMARC, DKIM, MTA-STS, TLS-RPT, BIMI) |
| `list-unsubscribe` | One-click unsubscribe (RFC 8058), by mail or web link, with an optional archive afterwards |
| `conversations` | Groups the list by thread and shows earlier messages above the one you read |
| `folder-colors` | Each person colours their folders (the icon and the name) from the theme's palette, from the right-click menu or Settings (off by default) |
| `unified-folders` | All inboxes / sent / archives across accounts, and smart folders (Unread, Today, Attachments, Large…) |
| `search-plus` | Search builder, saved searches in the sidebar, “More from this sender” |
| `local-index` | Background full-text index of message bodies and attachment names, for fast search across all folders |
| `rainbow-quotes` | Each quote level in its own pastel colour |
| `headers-view` | Compact, normal or full headers, with the raw header table |
| `attachment-reminder` | Warns before sending when you mention an attachment but didn't add one (several languages) |
| `keyboard-shortcuts` | Gmail/vim-style shortcuts, `?` for help |
| `mail-wrapped` | Your year in mail: stats, top senders, heatmap |
| `dav` | Calendars, tasks and contacts over CalDAV/CardDAV: several accounts and calendars, a tasks board with mail to card, invitations, contacts in address suggestions |
| `attachment-preview` | Previews PDFs (the browser's viewer, or pages drawn on the server for phones), pictures, text files and Office files (Word, Excel, PowerPoint, OpenDocument) |
| `phishing-check` | Warns about look-alike sender domains, fake addresses in the sender's name, free-mail Reply-To and links that open a different site than they show |
| `later` | Send later and snooze, with a Later page under Apps |
| `screener` | Holds mail from first-time senders in a New senders folder until you let them in or screen them out (a server filter sends their mail to Junk); each person turns it on in Settings. Agents get `list_new_senders` and `screen_sender` over MCP |
| `templates` | Saved replies and snippets, inserted from the composer with their formatting; `{first_name}`, `{my_name}` and `{date}` are filled in. Agents can list them over MCP |
| `undo-send` | Holds a sent message a few seconds on the server, with an Undo button; each person picks the delay |
| `push` | Push notifications for new mail (Web Push, end-to-end encrypted; needs HTTPS) |
| `mute` | Mute a conversation from the reader: it leaves the Inbox, and new replies go straight to Archive, unread, without a notification. Settings → Muted lists them |
| `pin` | Pin a message from the reader or its menu in the list (right-click, or a long press on a phone) to keep it at the top of its folder until you unpin it |
| `vip` | Mark the senders who matter most as VIPs: a badge on their mail, a VIP view of every Inbox, and push notifications only for them if you like. Settings → VIP lists them |
| `backup` | A nightly, checked, compressed copy of the database in `data/backups` |
| `update-check` | Off by default. Once a day, looks up FukuMail's release tags and says on Admin → Welcome when a newer version is out, with how to update. Optionally tells people in Settings → About too. It contacts GitHub, which sees your server's address; the tags address can point to a mirror. It never updates FukuMail by itself |
| `feeds` | RSS and Atom feeds: folders, starred items, OPML, background updates, `j`/`k` to move between items |
| `sieve` | Server-side filters and a vacation reply over ManageSieve (Dovecot, Cyrus, Stalwart…). Keeps any filters you already had |
| `totp` | Two-step sign-in: a code from an authenticator app after the password, with recovery codes. Required (everyone sets it up after their next sign-in: a QR code on a computer, the key to copy on a phone) or optional (each person turns it on in Settings). Admins reset it in Users. Off until you choose in the Admin setup checklist |
| `dark-mail` | In a dark theme, HTML mail follows the theme instead of white paper: light backgrounds turn dark in the same colour, dark text turns light, pictures and dark parts stay as they are. Original colours is one click away and remembered per sender |
| `junk-stats` | A Junk report page under Apps: the domains spam links point to, the sending domains that fail SPF, DKIM or DMARC, the servers that delivered it, Junk per day or month, and good mail that may be in Junk by mistake (with Not junk, or It's junk to stop being asked about that sender). Numbers stay after Junk is emptied. Shows which of your addresses get spam, and can send a sending domain's mail straight to Junk with a server filter. Share it without anything personal: as text, CSV, JSON, a blocklist or a public link you can revoke. Links are never opened; the Phishing check warns when other mail links to the same sites |
| `tracker-stats` | A Trackers page under Apps: how much of your Inbox tracks you, the tracking companies and servers, the senders that track you most and links with tracking tags, month by month. Each person starts it with "Scan my Inbox"; uses the Tracker blocker's rules |
| `triage` | Tags new inbox mail: Action needed, Personal, Newsletter, Promotion, Notification, Scam, Spam. Rules from the headers, plus an optional small language model on your own server. Off by default |

Every plugin can be switched off in Admin → Plugins, and most have settings there.

### Triage with a language model (optional)

The `triage` plugin sorts clear cases by rules alone. To sort the rest too, and to spot
mail that needs you, run a small model next to FukuMail, on the CPU:

```bash
docker compose --profile triage up -d
```

The first start downloads the model (about 2 GB) into `data/models`. Then turn on
Admin → Plugins → Triage → **Ask a language model**. On a 2011 Intel i7 it takes about
3 seconds a message and 2.2 GB of memory; a smaller model is in `.env.example`. Mail
text goes only to that container, which publishes no port. Any OpenAI-compatible
server works, such as Ollama.

## Security notes

- Mail passwords are stored encrypted (Fernet, key derived from `APP_SECRET`) because the API, MCP and long sessions need them. Changing `APP_SECRET` signs everyone out.
- HTML mail is sanitised server-side and shown in a sandboxed frame that can't run scripts. A strict CSP blocks remote loads unless allowed.
- State-changing requests from the browser need an `X-FukuMail` header (CSRF protection). Sign-in is rate-limited: 5 failed tries for one address from one IP, and 30 from one IP for any addresses, then a wait of up to 15 minutes. People behind a shared address (an office) don't lock each other out.
- **One container.** The live-update bus and the working copy of the sign-in rate limits live in one process. Failed sign-ins are also kept in the database, so a restart doesn't reset them, but a second worker would still split live updates in two and let each worker count on its own. FukuMail is designed to scale up, not out.
- Don't expose port 8780 to the internet without HTTPS in front of it.

To report a vulnerability, see [SECURITY.md](SECURITY.md).

## Contributing

The code is small and dependency-light:

- `app/fukumail/`: FastAPI backend (`mail/` holds the IMAP and SMTP backends)
- `app/static/`: frontend (ES modules, no build step)
- `app/plugins/`: built-in plugins; `examples/plugins/hello/` is a minimal one to copy

Start with [AGENTS.md](AGENTS.md) and [docs/architecture.md](docs/architecture.md). Both are written for people and AI coding agents alike. Run the checks with:

```bash
scripts/test.sh    # ruff + syntax + shellcheck, pytest unit tests, and an end-to-end run against GreenMail
```

It needs only Docker. Rebuild with `docker compose up -d --build`. Branch and commit names follow Conventional Commits; releases follow SemVer and are recorded in [CHANGELOG.md](CHANGELOG.md).

## Acknowledgements

Line icons adapted from [Feather Icons](https://feathericons.com/) (MIT).

## License

[GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0-only).

You may use, change and share FukuMail. If you run a changed version for other people over a network, you must offer them its source code under the same licence.
