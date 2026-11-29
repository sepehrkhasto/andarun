import base64
import binascii


def decode(value, *, exact=None, min_len=0, max_len=None):
    """Strict base64: returns the bytes, or raises ValueError.

    Only the canonical form is accepted (no spaces, no missing padding),
    so one ciphertext always has exactly one text form in the database.
    """
    if not isinstance(value, str) or not value.isascii():
        raise ValueError("not base64")
    try:
        raw = base64.b64decode(value, validate=True)
    except binascii.Error:
        raise ValueError("not base64") from None
    if base64.b64encode(raw).decode() != value:
        raise ValueError("not canonical base64")

    if exact is not None and len(raw) != exact:
        raise ValueError(f"must be {exact} bytes")
    if len(raw) < min_len or (max_len is not None and len(raw) > max_len):
        raise ValueError("wrong length")
    return raw
