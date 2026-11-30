# Andarun

[فارسی](README.fa.md)

Andarun is a private, end-to-end encrypted group chat room for a small circle of friends, built with Django. Messages are encrypted in the browser; the server stores only ciphertext.

The name means "inside" in Persian: the private inner quarter of a traditional Persian house.

## Features

- A chat list with several rooms (each with its own password, members and retention); sign-up only with a one-time invite code
- Messages encrypted in the browser with AES-256-GCM; each group has a random key locked for every member with their account key (no shared password), and never leaves the browser
- Polling for new messages (no WebSocket), so it runs on simple hosts such as PythonAnywhere with SQLite
- Messages expire after a period the room owner chooses
- Reactions, replies, edit, delete, pin, polls, mentions and search inside the room; all of these are encrypted too, so the server cannot tell them from ordinary messages
- Installable on iPhone and Android (PWA); notifications only while the app is open
- Owner tools inside the app: invites, deactivate members, rooms, a room name and an encrypted room photo, and a manual JSON backup (`manage.py restore_backup` brings it back)
- Strict security setup: CSP with Trusted Types, rate limits, Argon2id, security headers

What this protects against, and what it cannot: [SECURITY.md](SECURITY.md).

## Run it locally

Requires Python 3.12 or newer.

```bash
git clone https://github.com/sepehrkhasto/andarun.git
cd andarun
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -c "import secrets; open('.env','x').write('SECRET_KEY='+secrets.token_urlsafe(50)+'\nDEBUG=True\nALLOWED_HOSTS=localhost,127.0.0.1\n')"
python manage.py migrate
python manage.py createsuperuser   # this account is the room owner
python manage.py runserver
```

Open <http://localhost:8000/>, log in, and make your account passphrase, then create a group or ask someone for a private chat. Encryption needs HTTPS or `localhost`: opening the site from another device over plain `http://` will not work.

Invite a friend:

```bash
python manage.py create_invite --hours 48
```

The code is printed once and only its hash is stored.

## Tests

```bash
python manage.py test
```

## Deployment

A step-by-step guide for PythonAnywhere is in the [Persian README](README.fa.md#استقرار-روی-pythonanywhere). All settings come from environment variables; see `.env.example`.

## License

No license has been chosen yet, so all rights are reserved.
