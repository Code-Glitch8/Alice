"""Windows DPAPI-backed storage for provider credentials."""
from __future__ import annotations
import base64
import os

_PREFIX = "dpapi:v1:"

def _is_windows() -> bool:
    return os.name == "nt"

def protect_secret(secret: str) -> str:
    """Encrypt a secret for the current Windows user before writing config."""
    value = str(secret or "")
    if not value:
        return ""
    if not _is_windows():
        raise RuntimeError("API credentials can only be saved securely on Windows.")
    try:
        import win32crypt
        protected = win32crypt.CryptProtectData(
            value.encode("utf-8"), "ALICE API credential", None, None, None, 0
        )
        ciphertext = protected[1] if isinstance(protected, tuple) else protected
        return _PREFIX + base64.b64encode(ciphertext).decode("ascii")
    except Exception as exc:
        raise RuntimeError(f"Windows could not encrypt the API key with DPAPI: {exc}") from exc

def unprotect_secret(value: str) -> str:
    """Decrypt a DPAPI credential saved by protect_secret."""
    token = str(value or "")
    if not token:
        return ""
    if not token.startswith(_PREFIX):
        raise ValueError("The saved API credential is not a supported encrypted value.")
    if not _is_windows():
        raise RuntimeError("Saved API credentials can only be decrypted on Windows.")
    try:
        import win32crypt
        ciphertext = base64.b64decode(token[len(_PREFIX):], validate=True)
        result = win32crypt.CryptUnprotectData(ciphertext, None, None, None, 0)
        plaintext = result[1] if isinstance(result, tuple) else result
        return plaintext.decode("utf-8")
    except Exception as exc:
        raise RuntimeError(
            "ALICE could not decrypt the saved API key. Sign in to Windows with "
            "the same user account that saved it, or enter the key again."
        ) from exc
