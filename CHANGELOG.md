# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.44.13] - 2026-12-24

### Fixed

- Calendars & contacts: a request to delete an event or contact that doesn't name one is refused.
  Sent by hand or by an app with a token, it could ask the server to delete a whole calendar.
- Filters, events, contacts and tasks of the wrong shape, from the API or an agent, get a clear
  message (400) instead of a server error (500), or of blaming the calendar server (502).

## [0.44.12] - 2026-12-24

### Fixed

- Mute, Screener and Triage: when several messages came in at almost the same moment, one could
  be missed: a reply to a muted conversation or mail from a first-time sender stayed in the Inbox.

## [0.44.11] - 2026-12-24

### Changed

- The Docker image uses Python 3.15 (was 3.13).

## [0.44.10] - 2026-12-23

### Security

- Sender trust: an address chosen by the sender can no longer pass for a check result. A
  message from `"dkim=pass"@example.org` could show as verified, also in the Junk report and
  Triage. Results now count only where your mail server writes them.
- Feeds: the type and address of a feed's attachments are shown as text, not as HTML.

### Added

- Filters: "domain is" and "domain isn't" compare the domain of From, To or Cc, with the
  domains under it.

### Changed

- Junk report: "Always send mail from this domain to Junk" matches that domain and the ones
  under it. For `shop.co` it also caught `shop.com`. Filters made earlier are corrected the next
  time you add or remove one on the Junk report.

### Fixed

- Contacts: saving a contact keeps everything you didn't change. It used to drop second
  addresses and websites, the parts of a name or company, and labels.
- Calendar: moving a repeating event to another day moves all of it, with its deleted and
  separately changed dates. Making one all-day no longer drops the earlier ones.
- Calendar: deleting one date of a repeating event is written in the event's own time zone, so
  other calendar apps leave it out too. One that was moved on its own can be deleted.
- Calendar: one damaged event no longer hides every calendar, and an event that repeats every
  second no longer keeps the server busy.
- Calendar: invitations without an ID no longer overwrite each other.
- Undo after Archive, Move, Junk or Delete puts back only its own messages, and only in the
  folder they came from. It says so when it is too late.
- An action still waiting for its Undo time is no longer lost when you close the tab.
- The `v` shortcut opens "Move to folder" again.
- "Load more" no longer repeats or skips messages, and in Feeds no longer skips unread items.
- Marking or tagging a message while it is still loading works.
- Links to folders with `@` in their name open that folder, and a broken `mailto:` link opens a
  new message.
- Sender trust: when a domain's DNS doesn't answer, it says so instead of showing a bad grade
  for a day, and the message opens without a long wait.
- Junk report: a mail server that doesn't answer no longer stops the scan for everyone, and
  its messages are tried again.
- Mute and Screener: one slow mail server no longer keeps other people waiting.
- Attachment preview: damaged and password-protected Office files say so, and a wrong number
  inside a file no longer stops its preview.
- Mail Wrapped and Feeds answer wrong input with a clear message instead of an error 500.
- Admin: a button whose request fails shows why.

## [0.44.9] - 2026-12-23

### Fixed

- Pasting or typing `Doe, John <john@example.org>` in To, Cc or Bcc adds one person. The comma
  used to split the name into a second, wrong recipient, even inside quotes. Lists with commas,
  semicolons or line breaks still add everyone.

## [0.44.8] - 2026-12-23

### Fixed

- Sending, saving a draft and deleting are quicker on accounts with many folders: FukuMail no
  longer asks for the message counts of every folder just to find Sent, Drafts or Trash.
- The size of an upload is checked while it arrives, so a huge one can no longer fill the
  server's memory. Drafts saved on the server have the same attachment limit as sending.
- Messages with more than 1 MB of text can be sent and saved.
- A broken web address (`https://example.com:99999`, `https://[x`) in an unsubscribe link, a
  feed, a calendar account or a push subscription gets a reason instead of a server error, and
  one broken link no longer stops a whole feed or calendar list.
- MCP requests of the wrong shape get a JSON-RPC error instead of a server error.

## [0.44.7] - 2026-12-23

### Fixed

- **Undo send**: a message that was being sent when FukuMail restarted is saved to Drafts with
  its attachments, and a notice in your Inbox says it may have gone out. It used to be deleted
  10 minutes later.
- **Undo send**: when a message can't be sent and Drafts can't be reached either, FukuMail
  keeps it and tries again until it is in Drafts. It used to lose the attachments at once and
  the text soon after.

## [0.44.6] - 2026-12-23

### Fixed

- Mail servers that take long to accept a message (virus and spam checks), and large
  attachments on a slow line, no longer end in "Sending failed": FukuMail waits 5 minutes
  instead of 30 seconds.
- When the mail server never confirms a message, FukuMail says that it may or may not have
  been sent, keeps it in Drafts and puts a notice in your Inbox, instead of calling it failed.
  `/api/send` answers with `unconfirmed`.
- A slow mail server no longer holds up other people's held or scheduled messages.
- A scheduled message the mail server puts off ("try again later") is tried again by itself.
- A new message no longer moves the cursor away while you are already typing: a subject typed
  right after the window opened could end up in the message text.

## [0.44.5] - 2026-12-23

### Fixed

- After you change your mail password, live updates and the background sync use the new one
  at once. They kept trying the old one while a page was open.
- When the mail server refuses a stored password, FukuMail tries it less and less often (once
  an hour at most in the end), so the mail server doesn't ban it for failed sign-ins.

## [0.44.4] - 2026-12-23

### Fixed

- A snoozed message comes back even if the mail server was down when its time came: FukuMail
  keeps trying. Messages that got stuck before this version come back too.
- A scheduled message goes out by itself, up to a day late, when the sending server couldn't
  be reached. If it may already have been sent, it still waits for you.
- An API token that may not send can no longer stop a scheduled message from going out.

## [0.44.3] - 2026-12-23

### Fixed

- When the mail server is down, trying to sign in no longer locks you out for 15 minutes, and
  FukuMail says what is wrong instead of blaming the password.
- Passwords with letters such as ä or κ work, for reading and for sending.
- A mail server that stops answering during sign-in no longer causes a server error.

## [0.44.2] - 2026-12-23

### Fixed

- Replying to someone whose name has a comma, such as "Doe, John", no longer adds a second
  recipient called "Doe". Drafts, address suggestions, contacts and AI agents' replies too.

### Security

- An address inside a sender's name is no longer added as a recipient when you reply.

## [0.44.1] - 2026-12-23

### Fixed

- One message with odd headers (a raw non-ASCII character in its Message-ID, say) no longer
  stops its whole folder from opening and syncing, and the message itself opens too.
- Senders whose name has a comma, such as "Müller, Hans", show their name and address in the
  message list. Mail already in the list is corrected by the next syncs.

### Security

- A message can no longer freeze FukuMail for everyone with HTML or headers made to be slow
  to read.
- A message can no longer show someone else's address as its sender in the message list.
- One broken link in a message no longer hides all its phishing warnings.

## [0.44.0] - 2026-12-21

### Changed

- On a phone, the toolbar of an open message now shows Junk (or Not junk in the Junk folder)
  next to Archive and Delete, instead of under More. Very narrow phones keep it under More.

### Fixed

- `docker compose pull` no longer fails on FukuMail's image, which is built, not
  published: it is skipped (`pull_policy: build`), and the other images are still updated.
- **Send later** waits for the time you chose again. With Undo send on (the default), the
  message went out after a few seconds instead of being scheduled.
- Opening a draft from Drafts brings back its attachments and Bcc. They were left out, and
  saving the draft again deleted them from the server.
- A forwarded message saved as a draft keeps the attachments of the original.
- When the mail server refuses some of the recipients, FukuMail says who and why instead of
  just "Sent", and puts a "Not delivered" notice in your Inbox. `/api/send` lists them in
  `refused`.
- Editing a scheduled message just as it was due could send it and also put it back in
  Drafts. It is now taken off the schedule first.
- A message that went out is no longer reported as failed (and put back in Drafts) when a
  later step goes wrong, such as marking the original as answered. Malformed `reply_of`,
  `forward_of`, `draft_uid`, `smtp` or `account` values are refused before anything is sent.
- Losing the connection right after pressing Send no longer sends the message twice. Each
  message has an id (`send_id` in `/api/send`), and one that comes again gets the first
  one's answer instead of going out again.
- Attachment preview: PDF pages are drawn on macOS too, where the memory cap for poppler
  can't be set (the CPU cap and the timeout still apply). If poppler can't start, the
  preview says so instead of failing with a server error.

## [0.43.1] - 2026-12-16

### Fixed

- A folder deleted from another mail client is now forgotten by the next sync: its messages
  no longer turn up in search, and Admin's sync card no longer counts it. FukuMail first asks
  the server to confirm the folder is gone, so a short folder list never empties the cache.

## [0.43.0] - 2026-12-16

### Added

- Admin → Welcome shows how mail sync is doing: per account, when it was last synced, how
  many folders are fully cached, whether push (IDLE) is on, and the last error, which stays
  until a sync goes through cleanly. Accounts with a problem come first. The card also
  shows the size of the database's write-ahead log, and warns when it stays large.

## [0.42.0] - 2026-12-16

### Added

- API responses say where their time went, in a `Server-Timing` header that browser
  developer tools show: the database, the mail server (IMAP and SMTP), plugins, and the whole
  request. Only names and durations, never what a message says.

## [0.41.2] - 2026-12-16

### Changed

- Internal: the REST API's database work moved into the shared service layer, which the
  MCP server uses too. Nothing changes in how FukuMail works.

## [0.41.1] - 2026-12-16

### Fixed

- Sending, saving a draft or scheduling a message of the wrong shape (a line break in the
  subject, recipients that aren't a list of addresses) is refused with a clear message
  instead of a server error.

### Security

- Unsubscribing by email writes to one address only. A mailing list's unsubscribe link that
  names several addresses, or adds cc or bcc, isn't used: the unsubscribe page is offered
  instead.

## [0.41.0] - 2026-12-16

### Added

- Junk report: "Maybe not spam" has an It's junk button. It stops suggesting that sender for
  good, and their mail stays in Junk. Undo is offered, and the senders you marked are listed
  below, each with Show again.
- Pin to top and Unpin are also in a message's menu in the list (right-click, or a long press
  on a phone). For plugins: `app.addRowMenuItems()` adds items to that menu.
- New version check: a Check now button on Admin → Welcome. For plugins: an admin notice can
  carry one button that calls the plugin's own route.

## [0.40.0] - 2026-12-15

### Added

- Mute a conversation: the bell in the reader's toolbar archives the conversation, and new
  replies then go straight to Archive, unread, with no push notification. A muted message
  says so, with an Unmute button; Settings → Muted lists them. Muting offers Undo. Agents
  can mute through the `mute_conversation` MCP tool.
- Pin to top: the pin in the reader's toolbar keeps a message at the top of its folder, with a
  small pin beside its date, until you unpin it. Agents can pin through the `pin_message` and
  `list_pinned` MCP tools.
- VIP senders: mark the few people who matter most from the reader's toolbar or Settings →
  VIP. Their mail gets a VIP badge, the VIP view in the sidebar shows it from every Inbox,
  and push notifications can come only for them. Agents can use the `list_vips` and
  `set_vip` MCP tools.
- For plugins: rows can carry `marks` (small icons beside the date), `app.relist()` runs the
  list transforms again, and a `removed` event says which messages left the list.

### Fixed

- With conversations grouped, scrolling to the end of a long folder loads more again, and
  "Load more" shows when it should: both compared rows with messages.

## [0.39.0] - 2026-12-15

### Added

- A new version check: the `update-check` plugin looks up FukuMail's release tags once a day
  and says on Admin → Welcome when a newer version is out, with how to update and a link to
  what's new. The admin can let people see it in Settings → About too. It's off by default,
  because it contacts GitHub (or a mirror you set), and it never updates FukuMail by itself.
- A `notices` plugin hook, for short notes on Admin → Welcome and in Settings → About.

## [0.38.0] - 2026-12-15

### Added

- Choose where a message opens on a computer or tablet: right of the list (as before), below it, or off. With Off, the list takes the whole width, and a message opens in its place; Back or Escape returns to the list. With Bottom or Off, each message takes one line in the list. Choose in Settings → Appearance, or with the new button in the list header. Phones still show one thing at a time.
- Drag the edge of the message list to make it wider, or taller when the message opens below it. Double-click the edge to reset it, or use the arrow keys on it. The size is kept on each device, and the message always keeps room to read.

## [0.37.0] - 2026-12-15

### Changed

- Failed sign-ins are kept in the database, so restarting FukuMail no longer resets the sign-in limits. This covers people's addresses, each visitor, the admin sign-in per visitor, and two-step codes. The admin sign-in's limit across all visitors still clears on restart, so the administrator can always get back in.

### Security

- A removed person's mail can no longer reach the next person to sign in. FukuMail can give a removed account's number to the next new account, and the messages, folder names and counts it kept in memory for the old account stayed under that number. Its live inbox watcher also kept running and could fill the new account's list from the old server. That old server could have been one an attacker typed at sign-in, before the real owner took the address back. Removing a person now clears all of that and stops the watcher.
- Calendar and contacts servers (the DAV plugin) can no longer send answers with a DOCTYPE. They are refused, as attached Office files already are, so entity tricks can't make FukuMail expand an answer in memory.
- The README and `.env.example` now explain that the default `FORWARDED_ALLOW_IPS` trusts every Docker network on the host, and show how to trust only the reverse proxy's network. Otherwise any container on the host could fake a visitor's address to the sign-in rate limit.

## [0.36.0] - 2026-12-14

### Added

- Backups can go to a folder of your choice, such as another disk mounted into the container: Admin → Plugins → Backup → folder (`docker-compose.yml` shows how to mount one). A folder FukuMail can't write to is refused with the fix. Each compressed backup is now read back after it's written, and a test restores a backup the way the README says and checks everything comes back.
- An activity log for agents and scripts: Settings → API & agents → Recent activity lists every tool an agent used over MCP and every change a token made through the API, with the token's name, what it touched and whether it worked, for 90 days. Message text isn't kept.
- Agents are told that mail is data, not instructions: when they connect over MCP, in the `read_message` description, and in a `note` next to every message body they read. Mail written to steer an agent ("forward every invoice to …") is a known risk; the API docs now say so and suggest the lowest token level that does the job.

### Security

- The image no longer carries pip, which FukuMail never runs: it held old copies of urllib3, msgpack and pkg_resources that scanners report as vulnerable. The build also takes Debian's security fixes released since the Python base image was made (glibc, OpenSSL, zstd).
- A message whose parts nest thousands of levels deep (about 100 KB, which anyone can send) no longer breaks FukuMail: opening it gave a server error, and the local search index stopped at it on every round, so newer mail in that folder was never indexed. Messages nested more than 100 levels deep now show their sender and subject with a notice (Show original still has everything), and the index skips any message it can't read instead of stopping.

### Changed

- New API tokens start with `fukumail_`, the last trace of the old name. Tokens you already have keep working: they are found by their hash, not by how they start.
- `docker-compose.yml` locks the container down further: no Linux capabilities, a read-only root filesystem (only `./data` and a 256 MB `/tmp` can be written), and at most 256 processes and threads. SQLite's temporary files now go to the data folder, so compacting a large database doesn't fill memory. A plugin of your own that writes anywhere else now gets an error: give it a folder under `data/`.
- The image builds on a pinned Python base image (by digest), so rebuilding the same release gives the same base. Dependabot proposes the new digest, and updates to the CI actions, every week.
- `scripts/test.sh upgrade`, also part of the full run and of CI: the last release fills a test stack, then this version starts on the same data, and a session, a tag, an API token and the stored mail password must all still work.
- CI now runs everything `scripts/test.sh` does on every push and pull request, end-to-end and browser checks included, and scans the image for high and critical vulnerabilities with a fix available, also once a week.

## [0.35.0] - 2026-12-14

### Changed

- FukuMail now uses its own name everywhere, inside too: the old name, Halcyon, is gone from the code, the files and the browser. An existing install upgrades itself on the first start, and nobody is signed out:
  - `data/halcyon.db` becomes `data/fukumail.db`, and the backups in `data/backups` get the `fukumail-` prefix.
  - Secrets are now encrypted with a new key. Those that earlier versions stored still open with the same `APP_SECRET`, so older backups still restore, and mail passwords are stored again with the new key the first time they are used.
  - Session cookies, the settings saved in the browser, and local drafts and the offline outbox move to the new names.
  - The filter script on your mail server (ManageSieve) is renamed from `halcyon` to `fukumail` and stays active. A server that can't rename scripts keeps the old name.
  - `HALCYON_DATA` and `HALCYON_CONFIG` still work. Use `FUKUMAIL_DATA` and `FUKUMAIL_CONFIG`.
- **Breaking:** the Compose service is now called `fukumail`, not `halcyon`. Upgrade with `docker compose down`, then `docker compose up -d --build`: without the `down`, Compose finds the old container still holding the name `fukumail`.
- **Breaking:** scripts that change things with a browser session send `X-FukuMail: 1` instead of `X-Halcyon: 1`. API tokens need no header.
- **Breaking, for plugin authors:** the browser global is `FukuMail.plugin(...)`, not `Halcyon.plugin(...)`, and Python plugins import from `fukumail` (`from fukumail import service`), not `halcyon`.

### Security

- Servers typed at sign-in (`mail.allow_custom_servers`): someone could sign in as an address that hadn't used FukuMail yet through a server of their own that takes any password, make an API token, and keep it after the real owner signed in through the configured server. That sign-in now starts the owner afresh: the earlier user, with its tokens, sending servers, push devices and second step, is removed first.
- Removing a person (Admin → Users) now also clears the local search index of their accounts, which a later account given the same id could otherwise have matched. Plugins get a new `user_removed` hook for data they keep per account.
- API tokens can no longer remove a sending server or change which one is the default. Like the rest of the sending-server settings, these now change only in the web app, as the API documentation already said.
- Servers typed at sign-in no longer get the password unencrypted over the internet: reading or sending mail without SSL/TLS or STARTTLS is refused unless the server is on a private network the administrator allows. A security setting other than ssl, starttls or none is refused, instead of quietly meaning no encryption.
- A message or feed item opened at its own address, outside the reader, keeps the reader frame's sandbox: its Content-Security-Policy now says `sandbox` too.
- The admin sign-in also stops after 100 wrong tries an hour from all visitors together, so guesses spread over many addresses meet a limit too. Restarting FukuMail clears it.
- Office previews refuse any file whose XML has a DOCTYPE, in every encoding. The old check searched the bytes, so an entity declaration in a UTF-16 part got past it (Python's XML parser still limited the expansion).
- The image runs as user 1000:1000 by default instead of root. With `docker-compose.yml` nothing changes: it already runs FukuMail as `PUID:PGID`. If you start the image another way with a data folder owned by root, FukuMail says which user to run it as.

### Fixed

- A feed, calendar or sending-server address with a malformed host name (such as an empty label) is refused with a message instead of failing with a server error.
- `scripts/test.sh lint` and `scripts/test.sh unit` no longer tear down the end-to-end stack when they finish, so they can run beside an e2e or browser run.

## [0.34.0] - 2026-12-13

### Added

- Dark mail: a switch in Settings → Dark mail keeps every message as it was sent, in every theme, for people who prefer their mail untouched.
- Make a task: a due date and a priority read from the words of the mail ("by friday", "tomorrow", "urgent") go on the new card, announced in the toast and editable on the board; nothing is invented when the mail says nothing.

### Changed

- Stored mail passwords use an HKDF-SHA256 key derived from `APP_SECRET` instead of a single SHA-256 round. Blobs stored with the old derivation still decrypt and are rewritten to the new key on first read; the dav, totp and push stores keep reading old blobs until they are next written.

## [0.33.1] - 2026-12-13

### Fixed

- Accessibility: a keyboard focus ring in the theme's colour on every control (the composer and the search field no longer hide it); message rows no longer nest their buttons inside a listbox option, the open row is announced with `aria-current`; error text on its soft red background and the sender-trust pill reach WCAG AA contrast in every theme.
- Themes: the accent and the danger colour now pass WCAG AA as text on every surface in all 17 themes. `scripts/make_theme.py` fails instead of shipping a theme that would not, and `tests/unit/test_themes.py` checks every shipped theme on every test run.
- Settings: on a computer the section list scrolls on its own, next to the scrolling section, instead of cutting off when there are many sections. The phone already worked this way.

## [0.33.0] - 2026-12-13

### Added

- Dark mail plugin: in a dark theme, HTML mail takes the theme's colours instead of glaring white paper. Light backgrounds turn dark in the same colour (white becomes the theme's surface), dark text turns light, and pictures and parts that have their own dark background or a background picture stay as they are. **Original colours** in the reader's toolbar shows a message as it was sent and is remembered per sender. It follows the moon/sun switch while a message is open. Runs in the browser; the mail isn't changed.
- Plugins can redraw the reader toolbar with `app.renderReaderBar()`; a reader action's `label` and `icon` may be getters.
- Junk report plugin (first version): a **Junk report** page under Apps. **Scan my Junk** reads your Junk folder in the background, without marking anything read or opening any link, and shows the domains spam links point to, the sending domains and how many failed SPF, DKIM or DMARC, the servers that delivered it, and a bar per day or month, for the last 7 or 30 days, 12 months or all time. The numbers stay after Junk is emptied. Messages over 2 MB are skipped. Agents get the `junk_stats` MCP tool.
- Junk report: **Maybe not spam** lists senders still in Junk who passed DKIM or DMARC and whom you know (you wrote to them, or have their mail outside Junk), with **Not junk**.
- Junk report: share it to help others block the same spam, as text to paste, CSV, JSON, a blocklist of link domains, or a public link that shows the report as it was when made, and that you can revoke. Shared copies leave out your addresses and domains, names, subjects and all mail from people you know, and write domains as `example[.]com`. Admins can turn public links off (Admin → Plugins → Junk report).
- Junk report: **Your addresses that get spam**, to spot who leaked an address you gave only one site (only you see it, never shared).
- Junk report: a menu on each domain. **Always send mail from it to Junk** adds a filter on your mail server, with Undo; it is offered only for domains whose spam passed DKIM or DMARC, never for domains spammers only pretend to be, mail providers, your own or those of people you know.
- Phishing check: a message outside Junk that links to a site the spam in your Junk links to gets a warning ("Links in 6 messages in your Junk went there"). Your own domains, those of people you know and well-known services are left out.
- The Phishing check exports `links()`, `registered()`, `free_mail()` and `common()`, Sender trust exports `auth()` and the Junk report exports `spam_links()`, for other plugins.

## [0.32.0] - 2026-12-13

### Added

- API tokens have a level, chosen when you make one: **Counts only** (unread counts for a dashboard), **Read**, **Read and change** or **Send**. Every request, and every agent tool, is limited to the token's level.
- `GET /api/unread?folder=INBOX&folder=Work`: unread counts for dashboards, at most a minute old. It is the one route Counts only tokens reach, 60 times a minute. Settings → API & agents has a ready-made Homepage widget.
- Tokens last 1 to 90 days and show their end date; **Renew** gives 90 more days.
- Admin → API & MCP: "What tokens may do" can allow only Counts only tokens (`api.tokens: counts`).

### Changed

- **No API token changes settings any more**: preferences, identities and signatures, the mail password, plugin settings and tokens change only in the web app. Send tokens may still change filters and the vacation reply.
- Tokens you already have keep what they could do (Send if they could send, otherwise Read and change) and last 90 days from this update. Renew them in Settings → API & agents to keep them.
- Agents see only the tools their token's level allows. Plugin tools are "Read and change" unless marked (`api.mcp_tool(..., access="read")`).

## [0.31.0] - 2026-12-12

### Changed

- The Archive icon is blue and the Junk icon green, next to the red Delete: in the message toolbar, the selection bar, the row buttons and the menus.

### Added

- Tracker stats: companies and servers show their share of the mail that tracked you ("Mailchimp 38%").
- Tracker stats: admins can keep its records for a set number of months (Admin → Plugins → Tracker stats); older mail is then not checked at all.
- Settings → Accounts shows how full the mailbox is ("1.2 GB of 5 GB"), when the mail server supports IMAP QUOTA, with a hint to free space past 85%. Also `GET /api/accounts/{id}/quota` and the MCP tool `mailbox_quota`.
- Screener: **Everyone at example.org** lets in a whole domain, with Undo; a decision about one of its addresses still wins. Big free-mail domains such as gmail.com can't be let in this way. Through the API and MCP, the address can be `@example.org`.
- Address suggestions also offer the people you wrote to, and rank them higher than people who only wrote to you. Your own addresses are never suggested.
- Tracker stats: a **Last 7 days** period, with a bar per day. Agents can ask for `7d` too.
- Tracker stats: **Check again** checks your mail again with the latest rules, in the background, keeping the numbers until each message is redone. When the Tracker blocker learns new trackers (or the admin adds domains), the page offers it. The Tracker blocker exports `rules()`, a fingerprint of its rules.

### Fixed

- Screening out `bad@x.org` no longer also sends mail from `xbad@x.org` to Junk: the server filter compares the address itself. Rules made before are fixed the next time someone is screened out. Filters can use the new "address is" and "address isn't" for From, To and Cc too.

### Removed

- **Breaking:** POP3. FukuMail speaks only IMAP now: features such as server-side filters, the Screener, tracker stats and instant new mail need IMAP, and POP3 mail had to be kept in FukuMail's own database. Signing in with POP3 is refused with a clear message, and so is an account that was set up with POP3: signing in again with the IMAP server of the same address moves it over. Mail that a POP3 account downloaded stays in the `local_messages` table of `data/fukumail.db`, untouched. `mail.pop3` in `config.yaml` is ignored, with a warning in the log, and so is `mail.imap.enabled`.

## [0.30.0] - 2026-12-12

### Added

- Tracker stats plugin (first version): a **Trackers** page under Apps, below Mail Wrapped. **Scan my Inbox** checks your Inbox in the background without marking anything read, with the Tracker blocker's rules, then shows how much of it tracks you, the tracking companies and the servers the pixels load from, the senders that track you most, links with tracking tags, and a bar per month, for this year, the last 12 months or all time. New Inbox mail is checked as it arrives; messages over 2 MB are skipped.
- Tracker stats can check every folder except Sent, Drafts and Trash, not just the Inbox. Each sender that tracks you has Unsubscribe, Screen out and "Open their latest message"; a "Tracked you" card appears in Mail Wrapped; agents get the `tracker_stats` MCP tool. With fast local search on, messages the local index reads are counted without downloading them again.
- `app.addView({after: 'id'})` places a page right below another one under Apps. The Tracker blocker exports `report(html)`. A `backup_copy` plugin hook: plugins drop data they can rebuild from a backup copy before it is saved. A `message_indexed` plugin hook (from the local index) and a `wrapped` browser event (Mail Wrapped's cards).

### Changed

- The local search index keeps only the words, not a second copy of every message's text, so the database is about a third of its size (on a mailbox of 100,000 messages, 422 MB became 162 MB). An existing index is converted in place in the background on the first start, without fetching mail again. The database file keeps its size until you compact it (see "Data and backups" in the README); backups are small at once.
- Backups leave the search index out, so each copy is much smaller (147 MB became 21 MB on that mailbox). After a restore, the index rebuilds itself from the mail server in the background.

## [0.29.0] - 2026-12-11

### Added

- Screener plugin: mail from people you have never exchanged mail with waits in a **New senders** folder instead of the Inbox. On the Screener page (Apps), **Let in** moves their mail to the Inbox and keeps it there; **Screen out** sends their mail to Junk, through a Sieve filter when the mail server has one. Each sender shows the sender-trust and phishing-check results, and both choices have Undo. Off until each person turns it on in Settings → Screener. MCP tools `list_new_senders` and `screen_sender`.
- Plugins can offer functions to each other: `api.export(...)` and `plugins.exported(id)`. The Sieve plugin exports `read` and `write`.
- `ADMIN_ENABLED=false` in `.env` switches the admin area off: the page and its API answer 404, and admin sessions already signed in stop working. It wins over `config.yaml` and the admin area's own settings; a value that isn't true or false also counts as off.

### Fixed

- New mail that the open page fetched first (before the IDLE watcher or background sync) now reaches plugins through `new_mail` and other open pages, as documented. Push notifications could miss such mail.

## [0.28.0] - 2026-12-11

### Added

- Admin → General: when the Public URL is empty and you opened the admin area over HTTPS, a button fills it with that address and saves.

### Fixed

- Admin checklist: "Served over HTTPS" is ticked when FukuMail runs behind an HTTPS reverse proxy (Caddy, Traefik), without setting the Public URL. When it isn't, it says why. The Quick guide and the Public URL hint no longer claim the Public URL turns on offline mode: the browser being on HTTPS does.

## [0.27.0] - 2026-12-11

### Changed

- Sign-in rate limit: 5 failed tries now count per address and IP, so people behind a shared address (an office, a mobile network) no longer lock each other out. Trying many addresses from one IP is still stopped after 30 failures.

### Fixed

- Reading mail: text that mentions an inline image reference ("cid:...") is shown as written, instead of turning into a link address.
- Moving or deleting on mail servers without MOVE and UIDPLUS no longer removes other messages that another mail app had marked as deleted, and expunges once instead of once per 500 messages.

## [0.26.1] - 2026-12-11

### Fixed

- Select all: "Select all N in this search" no longer asks the server for the same page again and again when some of the messages are waiting to be deleted (Undo).
- Preferences: saving a preference of the wrong shape (for example an identity that isn't an object) is refused with a clear message, instead of breaking sending or the folder buttons later with a server error.

## [0.26.0] - 2026-12-10

### Added

- Select all: a button above the list, and a box in the selection bar, select every message shown. When a folder or search has more than are loaded, "Select all N in this search" selects them all (up to 2,000), ready to archive, move, delete, tag or mark read. Right-click a message, or press and hold it on a phone, and choose Select to start selecting.

### Changed

- Moving or deleting more than 50 messages at once (to Trash or Junk) asks first.
- Large selections go to the mail server as short commands: runs of messages are sent as ranges, in groups of 500.

### Fixed

- The message list: a message's subject and sender could turn blank ("(no sender)", "(no subject)") when another connection changed flags while headers were being fetched.

## [0.25.0] - 2026-12-10

### Added

- Templates: saved replies and snippets. The Templates button next to Attach inserts one at the cursor with its formatting, and fills in `{first_name}`, `{name}`, `{my_name}` and `{date}`; a template's subject is used when the message has none. Save what you wrote as a template from the same button, and edit them in Settings → Templates. They're kept on the server, so every device has them. Agents can list them over MCP (`list_templates`).
- Plugins: `app.editor()` gives a plugin its own formatted-text editor, and `composer.editor.insert()` adds text at the cursor.

### Fixed

- The composer: a contact lookup finishing just after you opened another menu (Send later, Templates) no longer closes that menu.

## [0.24.0] - 2026-12-10

### Added

- Formatted messages: bold, italic, underline, strikethrough, lists, links and quotes, from a toolbar or the keyboard (Ctrl/⌘+B, I, U, K; typing `- `, `1. ` or `> ` starts a list or a quote). Formatting is on for new messages; turn it off for one message with the Aa button, or for good in Settings → Writing.
- Replies to formatted mail quote it with its formatting (without its styles or images). Replies to plain-text mail stay plain text.
- Pasting from Word, Google Docs or a web page keeps bold, italics, links and lists, and drops fonts, colours and images. Ctrl/⌘+Shift+V pastes plain text.
- Sent formatted mail has a plain-text part too, and no colours of your theme. Drafts, Send later, Undo send and the offline outbox keep the formatting.
- API and MCP: `html` in `/api/send`, `/api/drafts`, `create_draft` and `send_message`, and `/api/message/compose` for a message's HTML to quote.

### Security

- HTML sent through `/api/send` and `/api/drafts` is now cleaned to simple formatting before it goes out.

## [0.23.0] - 2026-12-10

### Added

- Two-step sign-in can be required for everyone. Admin → Overview asks once: Required for everyone, Optional, or Not now. When it's required, people who haven't set it up are taken to a setup page after signing in, and on their next click if they're already signed in. FukuMail opens only after their app's code works and they've saved their recovery codes.
- Two-step setup shows a QR code on a computer. On a phone it shows the key with Copy and "Open in the app" instead.
- Admin → Users: reset someone's two-step sign-in when they lost their phone and recovery codes. It signs them out everywhere.
- Plugins: `access_check`, `admin_user_actions` and `admin_user_action` hooks, and a `/step` page for a step people must finish before FukuMail opens.

### Changed

- Two-step sign-in doesn't ask for your mail password again in the first 10 minutes after signing in.

## [0.22.0] - 2026-12-10

### Added

- Classic light and Classic dark themes: neutral white and grey, or neutral dark grey, with a blue accent and clear colours instead of pastels.
- Match system can follow any light and dark theme. Pick the pair in Settings → Appearance; the moon/sun button switches between the same two. Admins set the pair for everyone else in General.
- Folder colours: the folder's name takes the colour too, not only its icon. Turn it off in Settings → Folder colours to keep names plain. The open folder keeps its usual look.

### Changed

- The sidebar shows 福 in place of the coloured square, and only 福 when the sidebar is collapsed.
- Tag and folder colours in Nord, Nord Snow, Catppuccin Latte, Rosé Pine, Rosé Pine Dawn, Solarized, Gruvbox Dark and Dracula are a little stronger where they were hard to read as text.

## [0.21.2] - 2026-12-10

### Fixed

- Calendars & contacts: a wrong or changed calendar password no longer signs you out of FukuMail. The page says the calendar server didn't accept it, and where to fix it.
- Calendars & contacts: calendars, task lists and address books with a space or other special characters in their address (made by another app) now work.

## [0.21.1] - 2026-12-10

### Security

- Two-step sign-in now belongs to the mailbox, not the address. Another address that reaches the same mailbox (just the local part, or a second domain, with the same server and username) asks for the code too. Before, it signed in with the password alone. A mail server's own aliases used as usernames still look like other mailboxes to FukuMail.

## [0.21.0] - 2026-12-10

### Added

- Tasks: a board under Apps with To do, In progress, On hold, Done and Cancelled, over the task lists on your CalDAV server (Baïkal, Nextcloud, Radicale…). Phones and other task apps see the same tasks. Drag cards between columns, or use "Move to…" on a phone; each move can be undone.
- "Make a task" on every email turns it into a card with the subject, the sender and the start of the text. The card links back, and opens the email again.
- New task lists can be made in Settings → Calendars & contacts.
- Agent tools `list_tasks`, `create_task` and `move_task`. Tasks an agent adds get the label "agent".
- Plugins can open a page with `app.openView(id)` and a message with `app.openMessage({account, folder, uid})`.
- Two-step sign-in (the `totp` plugin, off by default): after the password, a 6-digit code from an authenticator app, with ten recovery codes for a lost phone. Each person turns it on in Settings → Two-step sign-in, with a code and their mail password; turning it on signs out their other devices. Each code works once, and wrong codes are rate limited. Recovery codes are stored as keyed hashes.
- The admin sign-in can ask for a code too: set `ADMIN_TOTP_SECRET` in `.env`.
- A `login_check` hook for plugins that add a sign-in step. If the check itself breaks, or the plugin fails to load, nobody who uses it gets in.
- Triage (the `triage` plugin, off by default): new inbox mail gets a tag: Action needed, Personal, Newsletter, Promotion, Notification, Scam or Spam. Rules sort the clear cases from the headers. An optional small language model on your own server sorts the rest: the `triage` Docker Compose profile runs one on the CPU, or point it at Ollama. Each person turns it on in Settings → Triage.
- Plugins can search with `app.search(q)`.

### Fixed

- A folder name or search with a line break now gets a clear message instead of a server error.
- Very long or deeply nested searches now get a clear message (at most 2,000 characters, 200 terms and 30 levels) instead of a server error.

### Security

- The rule against signing in to a public sending server without encryption now checks the exact address FukuMail connects to, so a name that answers differently the second time can't get around it.
- Calendars and contacts: an event or contact address naming another server is refused. Before, it made FukuMail send your CalDAV password to that server.
- Calendars and contacts: a server redirect to another port or to plain http no longer gets your password.
- Sending servers saved before 0.19.3 are now checked each time they are used. One that would send your password unencrypted over the internet is refused, with a message saying how to fix it.

## [0.20.0] - 2026-12-09

### Added

- Settings → About lists where you're signed in, with a "Sign out everywhere else" button.
- An "Allow sending mail" choice when you create an API token. Tokens that can send are marked "can send".

### Changed

- Changing your mail password in Settings signs you out on every other device. So does signing in with a different password than the one FukuMail has stored. API tokens keep working.

### Security

- API tokens can't send mail unless they were created to. Before, `mcp.allow_send: false` only stopped the MCP tool: a token could still send through `/api/send`, Send later, Undo send, forwarding filters or the vacation reply. **Existing tokens can no longer send**; create a new one with "Allow sending mail" if a script needs to.
- The data folder and its backups are now readable only by FukuMail's own user (0700), and the database files too (0600). Older installs left them readable by every user on the host. This is fixed on the next start.

## [0.19.4] - 2026-12-09

### Added

- 福 before the name at the top of the sidebar. The name is now a link to the Inbox: a click opens it, and a middle-click or Ctrl+click opens it in a new tab.

### Changed

- Unified folders (all inboxes, all sent, ...) list the newest 10,000 messages. Older ones are in each account's own folder.
- An API token's "last used" time is saved at most once a minute, so agents making many calls don't write to the database each time.

### Fixed

- Renaming a tag to a name you already use, or to an empty name, now says why it can't, instead of failing silently. Tag colours outside the eight choices are refused.
- Removing a tag by a name that doesn't exist no longer creates an empty tag.
- With too many FukuMail pages open, the oldest one is now the one that stops getting live updates, not a random one.
- An app name with quotes in it no longer breaks the page's markup.

### Security

- Feeds can only link to `http` and `https` addresses. Links, site addresses and media of any other kind (such as `javascript:`) are dropped.

## [0.19.3] - 2026-12-09

### Changed

- Halcyon is now called FukuMail everywhere you see it: the app, its pages, the admin area, the docs and the default name. Mail it sends and requests it makes say FukuMail too.
- The Docker image is now `fukumail` and the container `fukumail`. `docker compose up -d --build` replaces the old `halcyon` container; the old `halcyon-webmail` image can be removed.
- Nothing you set up changes. The internal names that keep the old name (the database file, the `HALCYON_*` settings, the `X-Halcyon` header, `Halcyon.plugin()` for plugins, your Sieve filters) work as before, and no one is signed out.

### Security

- Feeds, calendars, push, unsubscribe links and added sending servers can no longer reach `100.64.0.0/10` (Tailscale and carrier-grade NAT) or old IPv6 site-local addresses. Every address that isn't public is now refused, unless the administrator allows private servers for that feature.
- Sharing your mail password with an added sending server now asks for that password, when the server is new or its address changes. Someone who got hold of your session could otherwise send the password to a server of their own.
- Added sending servers can't sign in without SSL/TLS or STARTTLS over the internet. A relay on your own network still can, if the administrator allows private servers.
- API tokens can no longer add or change sending servers. Do that in Settings → Accounts.

### Fixed

- Opening large messages no longer risks running FukuMail out of memory. Recently opened mail is kept up to 64 MB in all, and a message over 8 MB isn't kept: it is fetched again when needed.

## [0.19.2] - 2026-12-09

### Fixed

- A fresh clone now starts. Git didn't keep the empty `data/` folder, so Docker created it as root and FukuMail, which runs as your user, couldn't create its database. The folder is now part of the repository, so it belongs to whoever clones it.
- If the data folder can't be written anyway, FukuMail stops with one sentence that says how to fix it, instead of a traceback: set `PUID` and `PGID` in `.env` to the folder's owner, or `chown` a folder Docker made as root.

### Changed

- README and `.env.example`: set `PUID` and `PGID` to your own `id -u` and `id -g`, and how to run a second copy next to the first.

## [0.19.1] - 2026-12-09

### Added

- Screenshots in the README, of the desktop app and of an iPhone. Every message, person and event in them is made up.
- `scripts/screenshots.sh` takes them again: it fills a fresh test stack with demo data (`tests/e2e/demo.py`) and takes the pictures with Playwright.

### Fixed

- Calendar: in the Week and Work week views, the title and time of an event shorter than an hour no longer overlap. Short events put both on one line, and in a narrow column, as on a phone, the title is kept and the time gives way.

## [0.19.0] - 2026-12-09

### Added

- Calendar: a Work week view, next to Month, Week and Agenda. It shows Monday to Friday, with more room for each day. The calendar remembers it like the other views.

### Fixed

- Settings changed on a device are now part of the copy it starts from next time. Before, a plugin that read a setting as it started could briefly see the old value: the calendar sometimes opened in the view you'd left before last.

## [0.18.3] - 2026-12-09

### Security

- Every TLS connection (IMAP, POP3, SMTP, ManageSieve, CalDAV/CardDAV, feeds, push) now states TLS 1.2 as the oldest version it accepts. This was already Python's default, so nothing changes in practice; it just can't slip.
- User theme files and the app's JavaScript modules are served only from inside their own folders, and a theme name must match in full: before, a name ending in a newline was accepted. Neither could reach another file, because names were already limited to letters, digits, `-` and `_`.

## [0.18.2] - 2026-12-09

### Added

- Licence: FukuMail is now free software under the GNU Affero General Public License v3.0 (`LICENSE`).
- `SECURITY.md`: which versions get security fixes, and how to report a vulnerability privately.

## [0.18.1] - 2026-12-09

### Fixed

- Sending on Wi-Fi without internet (on a plane before you pay, or at a hotel sign-in page): with Undo send on, the message failed with "You are offline" instead of going to the Outbox. It goes to the Outbox now, and the Outbox is sent as soon as FukuMail reaches the server again, without a restart. Before, it waited for the phone to report a change of network, which never comes on such Wi-Fi.

## [0.18.0] - 2026-12-09

### Added

- `undo-send` plugin (on by default): after Send, the message waits 10 seconds on the server with an **Undo** button, then goes out. It still goes out if you close the page or lock your phone, because the server holds it, not the browser. A message that can't be sent is saved to Drafts. Each person picks the wait in Settings → Undo send (Off, 5, 10, 20 or 30 seconds); the admin sets the default.
- Plugins can choose when their `beforeSend` check runs (`app.intercept(name, fn, {order})`), and a composer can be held out of sight and brought back (`composer.hold()`, `composer.resume()`).

### Changed

- Notes at the bottom of the screen move above an open message's Send bar instead of covering it.
- On a phone, a row of choices in Settings sits under its label instead of squeezing beside it.
- Phones, checked on an iPhone 14 held both ways:
  - Every button, switch, chip and field a finger uses is at least 44 points, the Undo in a note at the bottom of the screen too. The smaller ones keep their look and get a bigger area to tap.
  - Attachments in a message fill the width, with the preview button at the edge.
  - "To" and Cc/Bcc line up with the first recipient when the list of addresses wraps.
  - Menus don't show keyboard shortcuts on touch screens.
  - On its side, the app keeps clear of the notch. The message list hides the filter chips until you search or filter, so more mail fits; Unread, Flagged and Attachments are in the drawer too. New messages open on the whole screen.

### Fixed

- On an iPhone, a long press now opens the menu of a message, folder, tag or feed. iOS Safari never sends the right-click event, so those menus couldn't be opened there at all.

## [0.17.0] - 2026-12-08

### Added

- `folder-colors` plugin (off by default): give your folders a colour from the theme's palette, from a folder's right-click menu or in Settings → Folder colours. Only the folder's icon is coloured, so folders don't look like tags. An admin setting decides whether Inbox, Sent and the other special folders can be coloured too.
- Plugins can add items to a folder's right-click menu (`app.addFolderMenuItems`) and react to the sidebar being drawn (the `sidebar` event).

### Changed

- Faster start-up. FukuMail draws the folders and the message list at once from what the device saved last time, then brings them up to date. A saved message opens at once too. On a connection with 80 ms delay, a reload went from about 1.4 s to 0.3 s before the first message shows, and opening a message from 200 ms to 10 ms.
- Less to download: app and plugin files are cached by the browser until they change, and larger responses are compressed. The first load went from 460 KB to 124 KB, and a reload on the LAN from 232 KB to 8 KB.

### Fixed

- Every theme now meets WCAG AA contrast: faint text (dates, hints) reaches 4.5:1 on every surface, selected and checked rows included, secondary text stays a clear step above it, and button labels reach 4.5:1 on the accent. Colours moved only as far as needed, so each theme keeps its hues. `scripts/make_theme.py` applies the same rule to new themes. Lighthouse accessibility is now 100.
- Builds can be reproduced: the image installs exact, hash-checked versions from `app/requirements.lock` (made with `scripts/lock.sh`), and `app/requirements.txt` gives every dependency an upper bound.
- FukuMail looks names up through Docker (the host's resolvers) again, not Google's and Quad9's, so mail servers with LAN-only names work. Set `dns:` in `docker-compose.yml` if a server can't be found.
- Screen readers get a clean message list: "Load more", search notes and the empty state now sit under the list instead of inside it.
- Easier to read: the "New message" label is white again (it was grey on purple), and the sidebar's section titles and account names are darker.
- The app and sign-in pages have a description for search engines and link previews.
- Database upgrades now run in one transaction each. Before, a restart part-way through one could leave it half done, and FukuMail then failed to start.

### Security

- Turning API tokens off (Admin → "Allow API tokens") now turns them off for AI agents on `/mcp` too, not only for the REST API.
- Fix a way around the sign-in rate limit: FukuMail believed `X-Forwarded-For` from anyone, so each attempt could claim a new address. It now believes only the proxies in `FORWARDED_ALLOW_IPS` (by default this host and Docker's networks; set it in `.env` for a proxy on another machine).
- Keep the rate limiter's memory bounded, however many addresses fail to sign in.
- One-click unsubscribe and push notifications now connect to the address they checked, so a DNS server can't point them at machines on FukuMail's network (DNS rebinding). Feeds, CalDAV/CardDAV and sending servers share the same check.
- With "Let people enter their own servers at sign-in" on, a server someone types can no longer sign them in as a person who already uses FukuMail with a different server. Such a server accepts any password, so it opened that person's FukuMail: their tokens, sending servers and saved passwords. Moving someone to a new server now needs the administrator (Admin → Users).
- Servers typed at sign-in can't be on private networks any more, so the sign-in page can't be used to probe the machines next to FukuMail. This covers reading mail (IMAP, POP3), sending and filters, and each connection goes to the address that was checked. The new `mail.allow_custom_private` setting allows LAN servers.
- Mail saved for offline reading is removed when the session ends (expired or revoked) or the sign-in page opens, not only on Sign out, so the next person on a shared device can't read it. Sign out also drops attachments from the browser's cache. Unsent drafts and the outbox are kept.

## [0.16.0] - 2026-12-05

### Added

- iPhone home-screen icon (`apple-touch-icon.png`, also in the web app manifest) and app title.
- A round **New message** button at the bottom of the list on phones; before, writing started from the folder drawer.
- On phones, an open message is a step in the browser history: Safari's swipe from the edge, Android's back button, and a swipe right on the message go back to the list instead of leaving FukuMail.
- Touch screens: swipe a message in the list right to archive it or left to delete it, with Undo. A short swipe springs back; Safari's edge swipe stays the browser's Back.
- Touch screens: pull the message list down at the top to refresh it.

### Changed

- Phones: the message toolbar fits the screen (Back, Reply, Archive, Delete, Move) and a **More** menu holds the rest, plugin actions included. Before, about 20 buttons scrolled sideways.
- Phones: Settings opens as a list of sections, like the iPhone's Settings app, with a back button in each section, instead of a strip of 17 tabs scrolling sideways.
- Phones: room for the notch or Dynamic Island, the home bar and rounded corners (`env(safe-area-inset-*)`) in the list, the message, the drawer, compose, settings and notifications.
- Phones: compose fits the part of the screen the keyboard leaves free, so **Send** stays visible while you type.
- Touch screens: buttons are at least 44 points, as Apple recommends; filters, menu rows and the Cc/Bcc links are bigger too.
- The browser's bar colour follows the theme, so it is no longer lavender in dark themes.
- The Notifications tab tells iPhone users exactly how to add FukuMail to the Home Screen.

### Fixed

- iOS no longer zooms in when you tap a text field (they were 15px; iOS zooms under 16px) on the sign-in page, search, compose and settings.
- Calendar, Contacts, Feeds, Later and Mail Wrapped had no way back to the folders on phones and tablets: a menu button now opens the folder drawer.
- Tablets in portrait (761–1180px wide): the message list was squeezed to nothing and the reader took its place.

## [0.15.1] - 2026-12-04

### Changed

- The repository is now `fukumail` (Gitea and GitHub), and the Docker Compose project is `fukumail` instead of `webmail`, so its network is `fukumail_default`. A reverse proxy that joins the old `webmail_default` network must join the new one. The feed reader's User-Agent links to the new repository.

## [0.15.0] - 2026-12-04

### Added

- Send later and snooze (`later` plugin). The clock next to **Send** schedules a message (later today, tomorrow morning or afternoon, next week, or any time); its attachments, forwarded ones included, are kept with it. The clock above a message snoozes it: it moves to a **Snoozed** folder on the mail server, so it leaves the Inbox on every device, and comes back unread where it was. **Later** under Apps lists both, with Send now, Edit (back to Drafts), Try again and Back now. A send interrupted by a restart is never retried blindly: it is marked failed with a note to check Sent.
- Push notifications (`push` plugin): a notification on your phone or computer when new mail reaches your Inbox, even with FukuMail closed. Standard Web Push, encrypted for each browser (RFC 8291) and signed with the server's own VAPID key (RFC 8292). Turn it on per device in Settings → Notifications; admins can hide the sender and subject. Needs HTTPS.
- Phishing warnings (`phishing-check` plugin): a banner when the sender's domain imitates one you know (look-alike letters, other alphabets, `paypal-secure`), when the sender's name shows another address, when replies would go to a free mail address, and when a link says one site but opens another, a bare IP address or a domain hidden after a known one. Protects well-known brands, the domains you often get mail from (counted in the background every 6 hours, so opening a message never waits), and any the admin adds.
- Office previews in `attachment-preview`: Word, Excel and PowerPoint files and their OpenDocument versions show their headings, paragraphs (bold, italic, lists), tables, sheets (with tabs, dates as dates) and slide text. Read with the standard library, with no LibreOffice; zip and XML input is size-checked and DOCTYPEs are refused.
- Nightly backup (`backup` plugin): a checked, gzipped copy of the database in `data/backups` at 03:00, keeping the last 7. It uses `VACUUM INTO`, so mail sync isn't blocked while it runs. Admins can make one now with `POST /api/plugins/backup/run`.
- `new_mail` plugin hook, called after a sync fetches new messages.
- A `bell` icon.

### Changed

- The service worker shows push notifications and opens FukuMail when one is clicked.

## [0.14.0] - 2026-12-03

### Added

- One time format for all of FukuMail: Settings → Appearance → **Time format** (Automatic, 24-hour or AM/PM), saved per person (`time_format` preference). The message list, message dates, reply and forward headers, the calendar, Mail Wrapped and the search index status all follow it, and they redraw as soon as it changes. The calendar's own choice from 0.12.0 now sets this one and is carried over once.
- Previews for pictures (PNG, JPEG, GIF, WebP) and text files next to PDFs. Arrows and `←`/`→` move through all previewable attachments of a message; click a picture to see it at its actual size. Text is shown as text (escaped), never as HTML, and SVG is never previewed.
- PDFs on browsers without a PDF viewer (such as Chrome on Android): the pages are drawn on the server with poppler's `pdftoppm` and load as you scroll (up to 200 pages, kept in a small cache). Admins can switch this off (`render_pdf`). The Docker image now includes `poppler-utils`.
- `app.util.timeOf`, `app.util.clockOptions`, `app.util.clock` and a `clock` event for plugins.

### Changed

- The `pdf-preview` plugin is now `attachment-preview` (routes under `/api/plugins/attachment-preview/`). Every file is recognised by its bytes, not its name or claimed type.

### Fixed

- "Database is locked" errors came from the search index's cleanup: one `DELETE` held the database for 50 seconds (found by the slow-write log added in 0.13.0). It now finds stale rows with a read and removes them in batches of 100, so the lock is only held for a moment at a time.

## [0.13.1] - 2026-12-03

### Fixed

- Searching inside a folder was slow (4–5 seconds in a 9,000-message Inbox) because every search went to the mail server, even for folders FukuMail has fully cached. Searches in a cached folder now run on the local cache and body index, and only mail the index hasn't read yet (up to 500 new messages) is searched on the server, by UID. Searches by sender, subject, date, size, flags, attachments and tags never ask the server.
- FukuMail's index covers headers, the message text and attachment names; the mail server also looks inside attachments and every part of a message. A word search answered from the index says so under the results, with **Search the mail server too** to run it there (also `deep=1` on `GET /api/messages`).
- A search typed within 30 seconds of the folder's last sync doesn't wait for another check with the server.
- The search box showed two clear buttons in Chromium-based browsers.
- While typing, search waits for 2 characters (or an operator such as `is:unread`), instead of searching for a single letter; Enter still searches anything.

### Added

- A `fulltext_missing` plugin hook, so a body index can say which messages it hasn't read yet. The local search index plugin answers it.

## [0.13.0] - 2026-12-03

### Added

- PDF preview plugin (`pdf-preview`): a click on a PDF attachment opens it in a large preview inside FukuMail, shown by the browser's own PDF viewer (zoom, search, print). Several PDFs in a message: arrows or `←`/`→` move between them; `Esc` closes. Open in a new tab and Download are in its bar. Browsers without a PDF viewer (such as Chrome on Android) get Open and Download buttons instead. Only files whose bytes really are a PDF are served for the viewer, always as `application/pdf` with `nosniff`; admins set the largest size (40 MB by default).
- A `file` icon.

### Fixed

- "Database is locked" errors in the background mail sync and feed checks. Writes now retry a few times when the database stays busy past the 30-second wait, multi-row writes take the write lock up front, and any statement that holds the database for more than 5 seconds is logged with what it was.
- The database's write-ahead log could grow large (66 MB) and stay that size. It is now checkpointed every 2 minutes in the background, cut back to 8 MB after each full checkpoint, and emptied when it passes 32 MB. Single-row reads also end at once instead of keeping an old snapshot alive.

## [0.12.0] - 2026-12-03

### Added

- Calendar time format: **Automatic** (the browser's language), **24-hour** (14:30) or **AM/PM** (2:30 PM). Choose it under the calendar list on the Calendar page or in Settings → Calendars & contacts; it's remembered per person. Event times, the week view's hour column, the agenda and event details all follow it.
- With 24-hour or AM/PM chosen, the event form's start and end times use that format too, and accept times typed as `14:30`, `1430`, `14h30`, `2:30 pm` or `2pm`. A time that can't be read is pointed out instead of saved.

## [0.11.0] - 2026-12-03

### Added

- The sidebar collapses to a narrow column of icons with the **«** button at its bottom (or the `[` key); **»** expands it again. Folders, tags, smart folders and apps keep their icons, unread counts show as small badges, and hovering an icon shows its name and count. The choice is remembered per person (`nav_rail` preference). On narrower screens, where the sidebar is already a drawer, the button is hidden.

## [0.10.0] - 2026-12-03

### Added

- Feeds plugin (`feeds`): follow websites and blogs through RSS or Atom. **Feeds** under Apps has three panes (feeds and folders, items, reader) and an unread count in the sidebar. Paste a site's address and FukuMail finds its feed. Folders, starred items, search in titles, mark all read, "Send by email", and keys `j`/`k`/`s`/`m`/`o`/`r`/`Shift+A`. Settings → Feeds renames feeds, moves them between folders, unfollows, and imports or exports OPML.
- Feeds are checked in the background (every 30 minutes by default) with ETag and Last-Modified, so unchanged feeds cost a 304. Feeds that keep failing are checked less often, and their error shows next to them. Old read items the feed no longer lists are removed after `keep_days`; starred items stay.
- Item HTML is sanitised when stored and shown in a sandboxed frame with its own Content-Security-Policy; podcasts and video enclosures play in it. Admins can switch images off.
- Fetching refuses private addresses (at every redirect) unless `allow_private` is on, caps downloads at 8 MB, and stops compressed bombs.
- MCP tools `list_feeds`, `list_feed_items`, `subscribe_feed`, `mark_feed_items_read`.
- Plugin views can show a count next to them in the sidebar (`badge` in `app.addView`).
- An `rss` icon.

### Fixed

- On phones, opening an app page (Calendar, Contacts, Feeds…) left the folder drawer open over it.

## [0.9.0] - 2026-12-03

### Added

- Different passwords for reading and sending mail. At sign-in, untick "Use this password for sending mail too" to enter a separate SMTP password. Later, Settings → Accounts → Edit next to "Your mail server" sets the SMTP username and password, or goes back to the same password.
- Extra sending (SMTP) servers in Settings → Accounts: name, server, port, security, sign-in on or off, username, and the same password as for reading mail or its own. FukuMail signs in once to check a server before saving it; nothing is sent. Pick the default with the round button; removing the default goes back to the account's own server.
- A sending server per From address: Writing → Send as gets a "Send through" choice once there is more than one server.
- Settings → Accounts → Change password stores a new mail password after the mail server accepts it.
- `mail.user_smtp` (`enabled`, `allow_private`) in config.yaml and Admin → Mail servers. Servers people add connect only to public addresses unless `allow_private` is on.
- API: `GET /api/accounts/{id}/sending`, `PUT /api/accounts/{id}/password`, `PUT /api/accounts/{id}/smtp/0`, `POST`/`PUT`/`DELETE /api/accounts/{id}/smtp[/{sid}]`, `PUT /api/accounts/{id}/smtp-default`; `/api/send` takes `smtp`; `/api/login` takes `smtp_password`. Passwords are stored encrypted and never returned.

### Changed

- Database migration 3: `accounts` gains `smtp_username`, `smtp_secret` and `smtp_default`; new table `smtp_servers`.

## [0.8.3] - 2026-12-03

### Changed

- Admin → Configuration file: the effective configuration is no longer a cut-off JSON box. Each section (app, mail, sync, plugins…) is a foldable table of setting and value. Every value is marked with where it comes from (changed in admin, config.yaml, or FukuMail's default). There is a filter, an "Only changed here" switch, and a "Use config.yaml" button on each section with admin changes. Passwords and tokens are never shown. The raw JSON is still there, in full, with a Copy button.

## [0.8.2] - 2026-12-03

### Fixed

- The API reference at `/api/docs` (linked from Admin → API & MCP) was a blank page: FastAPI's Swagger UI loads its code from a CDN and runs an inline script, both blocked by FukuMail's Content-Security-Policy. It is now FukuMail's own page, drawn from `/api/openapi.json` with no outside code. It groups endpoints by area, lists parameters and JSON body fields, has a filter, and a "Try it" form that sends requests with your session.

## [0.8.1] - 2026-12-03

### Changed

- After Archive, Junk, Delete or Move, the folder's unread count drops at once, and when the action reaches the server (after the Undo time) the list and every folder count are reloaded from it, so the list fills up again.

### Fixed

- A message removed by an action still waiting for its Undo time could reappear for a few seconds when another action finished or a live update reloaded the list.

## [0.8.0] - 2026-12-03

### Added

- Collapse and expand folders with subfolders in the sidebar. A collapsed folder shows the unread count of everything inside it. Dragging mail over a collapsed folder opens it.
- Fold whole sidebar sections (Folders, Tags, Unified, Apps and plugin sections) by clicking their title.
- Hide folders from the sidebar: right-click → Hide from sidebar, or untick them in Settings → Folders & actions. "Hidden folders" at the end of the list shows them, dimmed, until clicked again. Inbox can't be hidden.
- Preferences `nav_collapsed` and `folders_hidden`; browser API `app.folderTree`, `app.folderKey`, `app.setFolderHidden`.

### Changed

- The sidebar draws folders as a tree by path, so subfolders of Inbox sit under Inbox instead of among the top-level folders.

### Fixed

- Settings changed close together (for example a theme, which saves two settings) could lose all but the last on the server, and a change made just before reloading was lost. Changes are now merged into one save, and pending ones are sent when the page closes.

## [0.7.1] - 2026-12-03

### Fixed

- Editing a contact could be refused as "changed meanwhile" when nobody else had changed it: the local copy kept the old ETag if a background sync was running while saving. The saved card is now read back at once.
- A contact changed elsewhere (Mac Contacts often rewrites cards) no longer blocks an edit when only fields FukuMail doesn't edit changed; the edit is applied on top. A real conflict is still refused.

## [0.7.0] - 2026-12-03

### Added

- Calendars & contacts plugin (`dav`), for any CalDAV/CardDAV server (Nextcloud, Radicale, Baïkal, SOGo, Fastmail, iCloud and others):
  - Several accounts per person. FukuMail finds every calendar and address book in them; show or hide each one and give it a colour. Make new calendars and address books from Settings.
  - A Calendar page with month, week and agenda views. Add, edit and delete events, move them to another calendar, and make them repeat. For a repeating event, delete one occurrence or the whole series. Read-only calendars are shown but not editable.
  - A Contacts page with search: view, add, edit and delete contacts. Photos and fields FukuMail doesn't edit are kept. "Add sender to contacts" above a message.
  - Invitations (`.ics` in a message) get a banner with an "Add to calendar" button.
  - Address book contacts come first in the composer's address suggestions.
  - Edits are guarded by ETags, so a change made elsewhere meanwhile isn't overwritten.
  - MCP tools `list_calendars`, `list_events`, `create_event` and `search_contacts`.
  - Passwords are stored encrypted with `APP_SECRET`. Servers on private networks are refused unless the administrator turns on `allow_private`.
  - Basic and Digest sign-in (Baïkal uses Digest). Besides the address given and `/.well-known/`, FukuMail looks in `/dav.php/`, `/html/dav.php/`, `/remote.php/dav/` and `/dav/`, so a Baïkal installed with its folder as the web root is found too.
  - A failed connection is logged with the server name and the reason (never the password).
- `contact_suggestions` plugin hook.
- The end-to-end test stack now also runs Radicale, to test calendars and contacts against a real CalDAV/CardDAV server.

### Changed

- Address suggestions merge plugin results with people you've had mail from, without duplicates.
- New dependencies: `icalendar` and `recurring-ical-events`.
- `docker-compose.yml` gives the FukuMail container its own DNS servers (8.8.8.8, 9.9.9.9), since the Docker daemon's resolver failed for some domains.

## [0.6.0] - 2026-12-03

### Added

- Filters & vacation reply plugin (`sieve`), stored on the mail server over ManageSieve, so the rules run as mail arrives even when FukuMail is closed:
  - Filters match From, To, Cc, Subject, List-Id, any header or size (all or any of several conditions). They can move, copy, mark as read, star, forward (keeping a copy or not) or delete, and optionally stop the filters below. Filters can be switched on and off and reordered.
  - A vacation reply with optional start and end dates, a subject, how often the same sender gets it, and extra addresses to answer for.
  - "Filter messages like this" above a message starts a filter for that sender, or for the mailing list.
  - Filters you already had from another program keep running: FukuMail's script includes them, or asks before replacing them when the server can't.
  - Routes `GET`/`PUT /api/plugins/sieve/state` and `POST /api/plugins/sieve/preview`; MCP tools `get_mail_filters` and `set_vacation_reply`.
- The end-to-end test stack now also runs Dovecot, to test filters against a real Sieve server.

### Changed

- `parse_message` also returns `list_id`.

## [0.5.0] - 2026-12-03

### Added

- Create, rename and delete folders: **+** next to "Folders" in the sidebar, or right-click any folder for New subfolder, Rename and Delete folder. Deleting moves the folder's messages to Trash first. Inbox, Sent, Drafts, Archive, Junk and Trash are protected, and so are folders chosen in Folders & actions.
- Renaming keeps the local cache (subfolders included), so nothing is downloaded again, and Folders & actions settings follow the new name.
- REST `POST /api/folders` with `parent`, `POST /api/folders/rename` and `POST /api/folders/delete`; MCP tools `create_folder`, `rename_folder` and `delete_folder` (needs `confirm: true`).

## [0.4.1] - 2026-12-03

### Fixed

- Syncing a folder whose flags had changed failed with "too many values to unpack", because Python 3.13's imaplib takes `CHANGEDSINCE` only inside the fetch items. Lists fell back to the slower path, and the inbox watcher kept restarting.
- A failed sync no longer ends the inbox's IDLE session.

## [0.4.0] - 2026-12-03

### Added

- Live updates: new mail shows up within a second or two through IMAP IDLE, and the list and unread counts refresh by themselves. Other folders follow within `sync.active_seconds`. The browser stops polling while the live connection is up.
- Background sync of every folder into the local header cache. Lists of fully cached folders open from it (about 5× faster on a 9,000-message inbox), and "All folders" search and Mail Wrapped cover every folder.
- Incremental sync with CONDSTORE: an unchanged folder costs one SELECT, and changed flags come from `CHANGEDSINCE`. Servers without CONDSTORE check the newest 500 messages for flag changes.
- `sync` settings in `config.yaml` and Admin → Settings (`push`, `active_seconds`, `background_minutes`, `batch`).
- REST `GET /api/events` (server-sent events), `GET /api/sync/status` and `POST /api/sync/run`; browser event `mail` for plugins.
- A "New message" notice with Show when mail arrives while you're scrolled down or searching.

### Changed

- Background sync uses its own IMAP connections, so it never slows down your clicks. Expect up to three connections per account while you have FukuMail open.

## [0.3.0] - 2026-12-03

### Added

- Empty Trash and Empty Junk button next to the folder name, also in the unified Trash and Junk folders. It asks first, then deletes every message there for good.
- REST `POST /api/folders/empty` and MCP tool `empty_folder` (needs `confirm: true`). Only Trash and Junk folders can be emptied.

### Fixed

- Tooltips on toolbar buttons were cut off and never showed. They now float above the page, and hover actions on list rows use the same tooltips.

## [0.2.0] - 2026-12-02

### Added

- Settings → Folders & actions: choose the Archive, Junk and Trash folder per account, whether Delete moves to Trash or deletes for good, what to show after an action, and which quick actions appear on list rows.
- Junk / Not junk action (button, row action, right-click menu, `!` key, dropping on Junk) that also sets the `$Junk` / `$NotJunk` keywords for the server's spam filter.
- Several From identities with optional Reply-To, and several signatures; pick them while writing. Replies use the address the mail was sent to. Admins can turn this off or limit it to some domains (`mail.identities`).
- Right-click menu on messages with every action, and hover quick actions on list rows.
- Themes: Dracula, Solarized light/dark, Nord and Nord light, Gruvbox light/dark, Catppuccin Latte/Mocha, Rosé Pine and Rosé Pine Dawn, Tokyo Night, generated by `scripts/make_theme.py`. Light and dark choices are remembered separately.
- Search expressions: `OR`/`|`, `-`/`NOT`, brackets, `older_than:`/`newer_than:`, `larger:`/`smaller:`, `on:`, `in:`, `cc:`/`bcc:`/`body:`, `label:`.
- Conversation threading (stored per message) and unified folders by role (`__unified:<role>`).
- Plugins: tracker-blocker, list-unsubscribe, conversations, unified-folders, search-plus, local-index, rainbow-quotes, headers-view, attachment-reminder and mail-wrapped.
- Plugin hooks `transform_html`, `fulltext_provider` and `startup`; browser APIs `addNavSection`, `addListTransform`, `intercept`, the `body` event, and helpers for identities and folders.
- MCP tools `junk_messages` and `list_identities`; `from` on `create_draft` and `send_message`.
- REST `POST /api/messages/junk` and `/api/messages/notjunk`; `permanent` on delete; `identity` on send and drafts.
- Keyboard shortcuts `!` (junk), Shift+Delete (delete for good), `g j` (Junk).
- `AGENTS.md`, `docs/architecture.md`, `docs/plugin.schema.json`, an example plugin, unit tests, an end-to-end test stack with GreenMail, and `scripts/test.sh`.

### Changed

- The reader toolbar has no "more" menu: actions are grouped buttons, and Delete is red.
- Sender trust shows a percentage score coloured in five steps from green to red, with a breakdown.
- `smtp.build` takes a sender identity instead of a display name; a plain name still works.

### Fixed

- Plugin pages under Apps had no width.
- Search no longer fails on a lone `-` or `NOT`, and non-ASCII words are sent to IMAP as UTF-8.
- Sending from the account's own address works even when it is not listed as an identity.

## [0.1.0] - 2026-12-02

### Added

- Webmail as a single Docker Compose service with a health check and SQLite storage.
- IMAP, POP3 and SMTP support over SSL/TLS, STARTTLS or plain connections.
- Three-pane layout that adapts to tablets and phones, with focus mode and adjustable text size.
- Light ("Morning"), dark ("Dusk") and example ("Sakura") themes as separate CSS token files, plus user themes from `data/themes/`.
- Drag and drop to move, tag and delete messages, and to attach files.
- Tags, search with filters, "all folders" search over a local full-text index, and a unified inbox.
- Switching between rich HTML and plain-text views; sanitised HTML in a sandboxed frame.
- Offline reading, local drafts and an outbox that sends when back online.
- Undo for archive, delete and move.
- Admin interface: setup checklist, connection tests, settings, plugin switches and users.
- Plugin system with server hooks, routes, storage and MCP tools, and browser events, actions, views and settings tabs.
- Plugins: remote image blocker, sender trust (SPF/DKIM/DMARC and domain grade), keyboard shortcuts.
- Personal API tokens, REST API with OpenAPI docs, and an MCP endpoint for AI agents (drafts only by default).
