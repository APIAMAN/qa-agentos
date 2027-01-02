"""Encryption of target credentials (Fernet: AES-128-CBC with HMAC-SHA256).

Each value is encrypted together with the ids of its credential and target. Fernet only proves that
*some* credential was encrypted with our key; the ids prove that it was this one, so a value copied to
another row (for a target the attacker controls) is refused.
"""

from __future__ import annotations

import json
import uuid
from typing import Dict, Mapping, Optional

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from pydantic import SecretStr


class CredentialKeyError(Exception):
    """The encryption key is missing or malformed. Never contains the key."""


class CredentialDecryptionError(Exception):
    """The stored value was encrypted with another key, or for another credential."""


class CredentialCipher:
    def __init__(self, keys: Optional[SecretStr]) -> None:
        parts = [part.strip() for part in (keys.get_secret_value() if keys else "").split(",") if part.strip()]
        if not parts:
            raise CredentialKeyError("TARGET_CREDENTIALS_KEY is not set, so target credentials cannot be used.")
        ciphers = []
        for position, part in enumerate(parts, 1):
            try:
                ciphers.append(Fernet(part))
            except ValueError:
                raise CredentialKeyError(f"TARGET_CREDENTIALS_KEY: key {position} is not a valid Fernet key.") from None
        self._fernet = MultiFernet(ciphers)

    def encrypt(self, target_id: uuid.UUID, credential_id: uuid.UUID, values: Mapping[str, SecretStr]) -> str:
        document = {
            "target_id": str(target_id),
            "credential_id": str(credential_id),
            "values": {key: value.get_secret_value() for key, value in values.items()},
        }
        return self._fernet.encrypt(json.dumps(document).encode("utf-8")).decode("ascii")

    def decrypt(self, target_id: uuid.UUID, credential_id: uuid.UUID, token: str) -> Dict[str, SecretStr]:
        try:
            document = json.loads(self._fernet.decrypt(token.encode("ascii")))
        except (InvalidToken, UnicodeEncodeError):
            raise CredentialDecryptionError("The credential was encrypted with a different key.") from None
        if (document["target_id"], document["credential_id"]) != (str(target_id), str(credential_id)):
            raise CredentialDecryptionError("The stored value belongs to a different credential.")
        return {key: SecretStr(value) for key, value in document["values"].items()}
