import hashlib
import hmac
import re
import secrets

USERNAME_PATTERN = r"^[a-z0-9][a-z0-9_.-]{2,63}$"


def normalize_username(username: str) -> str:
    normalized = username.strip().lower()
    if not re.fullmatch(USERNAME_PATTERN, normalized):
        raise ValueError("Имя пользователя должно содержать 3–64 латинских символа, цифры или ._-")
    return normalized


def _derive_key(password: str, salt: bytes) -> str:
    return hashlib.scrypt(
        password.encode(), salt=salt, n=2**17, r=8, p=1, dklen=32, maxmem=256 * 1024**2
    ).hex()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}:{_derive_key(password, salt)}"


def verify_password(password: str, password_hash: str) -> bool:
    salt, expected = password_hash.split(":", 1)
    return hmac.compare_digest(_derive_key(password, bytes.fromhex(salt)), expected)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
