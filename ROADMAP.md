# Roadmap

## Done (v1)

- Accounts: username login, password change, Argon2id
- Invite-only sign-up with single-use, hashed codes; member cap of 8
- One encrypted chat room: WebCrypto (PBKDF2 + AES-GCM), padding, sender binding, replay detection
- Polling every 3 seconds (20 seconds when the tab is hidden), no WebSocket
- Message retention set by the owner from the room (1, 7, 30, 90 days or forever)
- Hardening: CSP with Trusted Types, rate limits, security headers, security log, `check --deploy` clean
- Tests: Django test suite plus browser tests of the full flow

## Done (v2)

- Several rooms with a chat list; each room has its own password, members and retention
- Reactions, replies, edit, delete, pin, polls, mentions, search
- Profile colour, encrypted room photo, room rename
- PWA (manifest, service worker for static files only) and in-app notifications
- Owner tools in the app and manual JSON backup / restore
- Admin panel in the app's look

## Next ideas

- Direct chats between two members (the room model already allows it)
- Real push notifications (needs a push service, so the server would learn when messages arrive)

- Separate client (a page each member keeps on their own device) so the server can no longer change the encryption code: the only way to protect against a hacked server
- Per-member signing keys, so even members cannot pretend to be each other
- Show who has read up to which message, without the server learning more than it already does
- Move to a host reachable inside Iran during international shutdowns



## v3 (done)

- Groups made by any member, with a random key locked for each member (no room password).
- Private chats between two members with an automatic key, started by a request the other person accepts.
- Saved messages.
- Encrypted profile photos, shown to members of shared rooms.
- A clearer invite-only sign-up page (steps, show/hide password).
- A read-only channel with the time, date and weather in Tehran (Open-Meteo, fetched by the server). Price and movie channels were left out: those sites are not on PythonAnywhere's free-plan allowlist.

Ideas for later: a safety-number check between two people, a retention choice for private chats, a recovery file for the account key.
