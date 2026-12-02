"""Example of using transactions with Kover."""

import asyncio
import logging
import os
from typing import Any

from elune import ObjectId

from kover import AuthCredentials, OperationFailure, from_uri, make_client

log = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)
DUPLICATE_KEY = 11000


async def main() -> None:
    """Demonstrate rollback after a duplicate key error.

    Raises:
        OperationFailure: If MongoDB returns a different error.

    """
    uri = os.getenv("MONGODB_URI")
    if uri:
        client = await from_uri(uri)
    else:
        credentials = AuthCredentials.from_env()
        client = await make_client(credentials=credentials)

    async with client:
        collection = await client.db.test.create_if_not_exists()
        identifier = ObjectId()
        doc: dict[str, Any] = {"_id": identifier, "name": "John", "age": 30}
        try:
            async with (
                await client.start_session() as session,
                session.start_transaction() as tx,
            ):
                await collection.insert_one(doc, transaction=tx)
                # The duplicate key error triggers abort on exit.
                await collection.insert_one(doc, transaction=tx)
        except OperationFailure as exc:
            if exc.code != DUPLICATE_KEY:
                raise

            log.info("Transaction aborted after a duplicate key: %s", exc)

        found = await collection.find_one({"_id": identifier})
        log.info("Document after abort: %s", found)  # None


if __name__ == "__main__":
    asyncio.run(main())
