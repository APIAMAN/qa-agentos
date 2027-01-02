"""``python -m qa_agentos.egress``: run the proxy, configured by environment variables."""

from __future__ import annotations

import asyncio
import os
import sys

from pydantic import SecretStr

from qa_agentos.egress.passes import EgressPassError, PassSigner
from qa_agentos.egress.proxy import EgressProxy, log

PORT = 3128


async def main() -> None:
    try:
        signer = PassSigner(SecretStr(os.environ.pop("EGRESS_PROXY_KEY", "")))
    except EgressPassError as exc:
        sys.exit(str(exc))
    allow_private = os.environ.get("ALLOW_PRIVATE_TARGETS", "").strip().lower() in ("1", "true", "yes", "on")
    server = await EgressProxy(signer, allow_private=allow_private).start("0.0.0.0", PORT)
    log("started", port=PORT, allow_private=allow_private)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
