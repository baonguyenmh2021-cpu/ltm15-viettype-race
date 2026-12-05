"""Password derivation for the LTM15 account schema."""

from hashlib import pbkdf2_hmac
from hmac import compare_digest
from secrets import token_bytes
from typing import Final

PASSWORD_ITERATIONS: Final = 600_000


def _password_digest(password: str, salt: bytes, iterations: int) -> bytes:
    return pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations, dklen=32)


def derive_password(password: str) -> tuple[bytes, bytes, int]:
    """Return the digest, fresh salt and work factor for a new password."""
    salt = token_bytes(16)
    digest = _password_digest(password, salt, PASSWORD_ITERATIONS)
    return digest, salt, PASSWORD_ITERATIONS


def verify_password(password: str, digest: bytes, salt: bytes, iterations: int) -> bool:
    """Verify a candidate with the work factor stored for this account."""
    return compare_digest(_password_digest(password, salt, iterations), digest)
