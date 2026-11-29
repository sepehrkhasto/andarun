# Security

## Reporting a vulnerability

Please do not open a public issue. Use the repository's **Security** tab, **Report a vulnerability**, with steps to reproduce and the commit you tested. I aim to answer within seven days.

## What Andarun protects, and what it cannot

Andarun is one encrypted chat room for a small, invite-only group (up to 8 people).

### Protected

| Against | How |
| --- | --- |
| Someone who gets a copy of the database (host staff, a backup, a breach) | Messages are encrypted in the browser with AES-256-GCM before they are sent. The key comes from the room password with PBKDF2-SHA256 (600,000 rounds) and never leaves the browser. The database holds only ciphertext. |
| Guessing the room password from a stolen database | The page can generate a random 25-character room password (about 124 bits), which no one can guess offline. A hand-picked room password may be as short as 6 characters, but then a stolen database could be attacked offline: PBKDF2 slows each guess, it does not stop a short password from being found. The page warns below 16 characters. |
| Message length | Every message is padded to a multiple of 256 bytes before encryption; the server refuses unpadded messages. |
| The server changing a message, showing it under another name, or replaying it | AES-GCM authenticates the text together with the sender's name and the key id; each message carries a random id inside the encryption. Altered, relabelled and replayed messages are flagged in the room. |
| Deleted messages being recovered from the database file | SQLite `secure_delete` overwrites deleted rows. Messages expire after the period the owner sets (default 7 days). Changing the room password deletes all messages. |
| Account takeover | Argon2id password hashing, rate limits on login, sign-up and password change, invite-only sign-up with single-use codes stored as hashes. |
| XSS, clickjacking, CSRF | Strict Content Security Policy (no inline scripts, nothing from other sites), Trusted Types on the room page, text rendered only with `textContent`, `X-Frame-Options: DENY`, CSRF tokens on every write, `SameSite` and `__Host-` cookies. |

### Notes on rooms (v2)

- Room names are stored readable, because the chat list must show them before a password is typed. Everything inside a room, including the room photo, is encrypted with that room's key.
- Reactions, edits, deletes, pins, polls and votes are ordinary encrypted messages, so the server cannot tell them apart. Who may edit or delete a message is checked in the browser against the sender the server records.
- Notifications work only while the app is open. They never contain the message, the sender or the room name.
- The service worker keeps copies of static files only, never pages or the API.

### Not protected (limits of a web app)

- **Real names.** Usernames are visible to every member and to the server. Sign-up requires confirming that the username is a pseudonym, but nobody can check it: pick a name that cannot be linked to you.
- **A malicious or hacked server.** The same server sends the JavaScript that does the encryption. Whoever controls it could send a version that steals the room password. This is the limit of every browser-based end-to-end encryption; only a client installed separately (see the roadmap) removes it.
- **Metadata.** The server knows the usernames, when each message was sent, when each member is online (polling), and the padded size of each message. The host's own logs see IP addresses.
- **A member's device.** Anyone who can use an unlocked browser tab can read the room. The room locks after 15 minutes without activity and on reload.
- **Removed members.** Someone who leaves still knows the old room password. The owner must change it; this also deletes the old messages from the server.
- **Availability.** The server can delete or withhold messages.

## OWASP Top 10:2025 checklist

| Risk | What is in place |
| --- | --- |
| A01 Broken Access Control | Every page and API needs login; disabled accounts lose access at once; owner-only actions check `is_staff` on the server; the admin path is configurable; there are no per-object URLs to guess. |
| A02 Security Misconfiguration | Settings from the environment; the app refuses to start without a strong `SECRET_KEY` and `ALLOWED_HOSTS` when `DEBUG` is off; `manage.py check --deploy` passes; HSTS, CSP, COOP, CORP, Permissions-Policy, no-store caching, `noindex`. |
| A03 Software Supply Chain Failures | Few dependencies, all pinned; no CDN or third-party script; checked with `pip-audit`. |
| A04 Cryptographic Failures | AES-256-GCM with random 96-bit IVs; PBKDF2-SHA256 at 600,000 rounds; non-extractable WebCrypto keys; Argon2id for account passwords; HTTPS only, with secure cookies. |
| A05 Injection | Django ORM only (no raw SQL); templates auto-escape; JavaScript never uses `innerHTML`; Trusted Types enforce it; strict base64 and JSON validation in the API. |
| A06 Insecure Design | Server stores no plaintext by design; threat model above; one-time hashed invites; member cap; generic errors that do not reveal which usernames exist. |
| A07 Authentication Failures | Account passwords may be short (4+ characters, by the group's choice); this is acceptable only because rate limits per IP, per account and per account+IP hold back online guessing, the account password never opens messages, and Argon2id protects the stored hash; session rotation at login; sessions end after 3 days; logout only by POST; password change logs out other sessions. |
| A08 Software or Data Integrity Failures | Scripts only from this site; messages authenticated with AES-GCM and bound to sender and key; replay detection. |
| A09 Security Logging & Alerting Failures | `andarun.security` log: logins, failed logins, rate-limit hits, sign-ups, password and retention changes. No IP addresses and no message content are logged. |
| A10 Mishandling of Exceptional Conditions | Oversized or malformed requests get a clean 400; plain error pages without details; the room page shows unreadable messages as such instead of failing; polling backs off on errors and on 429. |
