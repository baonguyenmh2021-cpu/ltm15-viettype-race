"""Password derivation for the LTM15 account schema."""

from hashlib import pbkdf2_hmac
from secrets import token_bytes
from typing import Final

PASSWORD_ITERATIONS: Final = 600_000


def derive_password(password: str) -> tuple[bytes, bytes, int]:
    """Return the digest, fresh salt and work factor for a new password."""
    salt = token_bytes(16)
    digest = pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS, dklen=32,
    )
    return digest, salt, PASSWORD_ITERATIONS
