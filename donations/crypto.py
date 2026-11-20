import base64
import hashlib
import logging
import os

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings

logger = logging.getLogger(__name__)

_ENCRYPTED_PREFIX = 'enc::'


def _get_payment_fernet() -> Fernet:
    """
    Derive a valid Fernet instance for encrypting payment gateway secrets.
    Uses PAYMENT_ENCRYPTION_KEY or FIELD_ENCRYPTION_KEY, falling back to
    EMAIL_ENCRYPTION_KEY, and finally a deterministic SHA-256 derivation from SECRET_KEY.
    """
    raw_key = (
        getattr(settings, 'PAYMENT_ENCRYPTION_KEY', None)
        or os.environ.get('PAYMENT_ENCRYPTION_KEY')
        or getattr(settings, 'FIELD_ENCRYPTION_KEY', None)
        or os.environ.get('FIELD_ENCRYPTION_KEY')
        or getattr(settings, 'EMAIL_ENCRYPTION_KEY', None)
        or os.environ.get('EMAIL_ENCRYPTION_KEY')
    )
    if raw_key:
        key_bytes = raw_key.encode('utf-8') if isinstance(raw_key, str) else raw_key
        return Fernet(key_bytes)

    derived = hashlib.sha256(f"bohn-payment:{settings.SECRET_KEY}".encode('utf-8')).digest()
    return Fernet(base64.urlsafe_b64encode(derived))


def encrypt_payment_secret(plain_text: str) -> str:
    """Encrypt a sensitive credential string with Fernet. Never returns plaintext."""
    if not plain_text:
        return ''
    value = plain_text.strip()
    if not value:
        return ''
    if value.startswith(_ENCRYPTED_PREFIX):
        return value
    fernet = _get_payment_fernet()
    token = fernet.encrypt(value.encode('utf-8')).decode('utf-8')
    return f'{_ENCRYPTED_PREFIX}{token}'


def decrypt_payment_secret(cipher_text: str) -> str:
    """Decrypt a stored Fernet secret string safely without exposing raw tokens in logs."""
    if not cipher_text:
        return ''
    raw = cipher_text
    if raw.startswith(_ENCRYPTED_PREFIX):
        raw = raw[len(_ENCRYPTED_PREFIX):]
    try:
        fernet = _get_payment_fernet()
        return fernet.decrypt(raw.encode('utf-8')).decode('utf-8')
    except (InvalidToken, ValueError) as exc:
        logger.error("Failed to decrypt payment secret (%s). Check PAYMENT_ENCRYPTION_KEY / SECRET_KEY.", type(exc).__name__)
        return ''


def mask_payment_secret(secret_value: str) -> str:
    """Return a masked display indicator showing only presence and trailing characters."""
    if not secret_value:
        return ''
    clean = secret_value.strip()
    if len(clean) <= 6:
        return '••••••••'
    return f'••••••••{clean[-4:]}'

