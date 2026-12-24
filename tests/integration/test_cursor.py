import pytest

from kover.exceptions import InvalidOperationError, OperationFailure
from kover.models.tx_state import TxnState
from tests.integration.base import MongoTestCase


class CursorIntegrationTests(MongoTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.collection = await self.database.create_collection("items")
        await self.collection.insert_many(
            [{"value": value} for value in range(37)],
        )

    async def test_multiple_batches_and_early_close(self) -> None:
        cursor = self.collection.find().sort({"value": 1}).batch_size(2)
        assert (await anext(cursor))["value"] == 0
        assert [doc["value"] for doc in await cursor.to_list()] == list(
            range(1, 37),
        )
        await cursor.close()
        async with self.collection.find().batch_size(2) as cursor:
            await anext(cursor)
        with pytest.raises(StopAsyncIteration):
            await anext(cursor)
        assert await self.database.ping()

    async def test_listing_and_empty_result(self) -> None:
        names = await self.database.list_collections(name_only=True)
        assert names == ["items"]
        indexes = await self.collection.list_indexes()
        assert [index.name for index in indexes] == ["_id_"]
        assert await self.collection.find({"value": -1}).to_list() == []


class SessionIntegrationTests(MongoTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        hello = await self.client.command({"hello": 1})
        if not hello.get("setName"):
            self.skipTest("Transactions require a replica set")

        self.collection = await self.database.create_collection("items")
        self.session = await self.enterAsyncContext(
            await self.client.start_session(),
        )

    async def test_session_context_aborts_unfinished_transaction(self) -> None:
        async with await self.client.start_session() as session:
            session.start_transaction()
            await self.collection.insert_one({"value": 1}, session=session)

        assert session.closed
        assert not session.in_transaction
        assert session.state is TxnState.ABORTED
        assert await self.collection.count() == 0
        with pytest.raises(InvalidOperationError, match="Session is closed"):
            session.start_transaction()

    async def test_end_sessions_closes_batch(self) -> None:
        second = await self.enterAsyncContext(
            await self.client.start_session(),
        )
        self.session.start_transaction()
        await self.collection.insert_one({"value": 1}, session=self.session)

        await self.client.end_sessions([self.session, second])
        assert self.session.closed
        assert second.closed
        assert not self.session.in_transaction
        assert await self.collection.count() == 0

    async def test_commit_with_transaction_cursor(self) -> None:
        async with await self.client.start_session(start_tx=True) as session:
            await self.collection.insert_many(
                [{"value": value} for value in range(9)],
                session=session,
            )
            async with (
                self.collection.find(session=session)
                .sort({"value": 1})
                .batch_size(2) as cursor
            ):
                documents = await cursor.to_list()
                assert [doc["value"] for doc in documents] == list(range(9))
        assert session.state is TxnState.COMMITTED
        assert await self.collection.count() == 9

    async def test_empty_transactions_finish_and_session_can_be_reused(
        self,
    ) -> None:
        self.session.start_transaction()
        await self.session.commit_transaction()
        await self.session.commit_transaction()
        assert self.session.state is TxnState.COMMITTED

        self.session.start_transaction()
        await self.session.abort_transaction()
        assert self.session.state is TxnState.ABORTED

        self.session.start_transaction()
        await self.collection.insert_one({"value": 1}, session=self.session)
        await self.session.commit_transaction()
        assert await self.collection.count() == 1

    async def test_abort_and_reuse_session(self) -> None:
        self.session.start_transaction()
        await self.collection.insert_one({"value": 1}, session=self.session)
        await self.session.abort_transaction()
        assert self.session.state is TxnState.ABORTED
        assert await self.collection.find_one() is None
        self.session.start_transaction()
        await self.collection.insert_one({"value": 2}, session=self.session)
        await self.session.commit_transaction()
        assert await self.collection.count({"value": 2}) == 1

    async def test_duplicate_key_rolls_back_transaction(self) -> None:
        document = {"_id": "duplicate"}

        session = await self.client.start_session(start_tx=True)

        async def insert_duplicate() -> None:
            async with session:
                await self.collection.insert_one(document, session=session)
                await self.collection.insert_one(document, session=session)

        with pytest.raises(OperationFailure) as caught:
            await insert_duplicate()
        assert caught.value.code == 11000
        assert session.state is TxnState.ABORTED
        assert await self.collection.count() == 0
