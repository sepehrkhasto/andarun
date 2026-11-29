# Roadmap

## Done (v1)

- Accounts: username login, password change, Argon2id
- Invite-only sign-up with single-use, hashed codes; member cap of 8
- One encrypted chat room: WebCrypto (PBKDF2 + AES-GCM), padding, sender binding, replay detection
- Polling every 3 seconds (20 seconds when the tab is hidden), no WebSocket
- Message retention set by the owner from the room (1, 7, 30, 90 days or forever)
- Hardening: CSP with Trusted Types, rate limits, security headers, security log, `check --deploy` clean
- Tests: Django test suite plus browser tests of the full flow

## Next ideas

- Separate client (a page each member keeps on their own device) so the server can no longer change the encryption code: the only way to protect against a hacked server
- Per-member signing keys, so even members cannot pretend to be each other
- Show who has read up to which message, without the server learning more than it already does
- Move to a host reachable inside Iran during international shutdowns

