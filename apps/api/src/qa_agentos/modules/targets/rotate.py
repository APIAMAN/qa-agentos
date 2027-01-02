"""Re-encrypt every target credential with the newest key.

    python -m qa_agentos.modules.targets.rotate

Run it after putting a new key first in TARGET_CREDENTIALS_KEY; then the old key can be removed.
"""

from __future__ import annotations

import asyncio

from qa_agentos.core.config import settings
from qa_agentos.core.database import AsyncSessionLocal
from qa_agentos.models.domain import TargetCredential
from qa_agentos.modules.targets.encryption import CredentialCipher
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


async def reencrypt_all(session_factory: async_sessionmaker[AsyncSession], cipher: CredentialCipher) -> int:
    """All or nothing: a value that cannot be decrypted stops the change."""
    async with session_factory() as session:
        rows = (await session.execute(select(TargetCredential).with_for_update())).scalars().all()
        for row in rows:
            values = cipher.decrypt(row.target_id, row.id, row.encrypted_values)
            row.encrypted_values = cipher.encrypt(row.target_id, row.id, values)
        await session.commit()
        return len(rows)


if __name__ == "__main__":
    count = asyncio.run(reencrypt_all(AsyncSessionLocal, CredentialCipher(settings.TARGET_CREDENTIALS_KEY)))
    print(f"Re-encrypted {count} credential(s) with the newest key.")
