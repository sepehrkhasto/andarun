"""Invite codes: generated, shown once, and stored only as a hash.

A code is 16 characters from an alphabet without look-alike characters
(no I, L, O, 0 or 1), about 79 bits of randomness. Because the code is
already random, a plain SHA-256 is enough to store it: a stolen database
does not reveal any code that is still unused.
"""
import hashlib
import secrets

ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 16
GROUP = 4


def generate_code():
    raw = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
    # XXXX-XXXX-XXXX-XXXX is easier to read out or type
    return "-".join(raw[i:i + GROUP] for i in range(0, CODE_LENGTH, GROUP))


def normalize_code(code):
    # accept lowercase, spaces and dashes, so a pasted code always works
    return "".join(ch for ch in code.upper() if ch in ALPHABET)


def hash_code(code):
    return hashlib.sha256(normalize_code(code).encode()).hexdigest()
