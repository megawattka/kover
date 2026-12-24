from __future__ import annotations

import inspect
from unittest.mock import AsyncMock, MagicMock

import pytest

from kover.client import Kover
from kover.exceptions import InvalidOperationError
from kover.execution.executor import CommandExecutor
from kover.execution.protocols import ICommandExecutor
from kover.models.address import Address
from kover.models.concerns import WriteConcern
from kover.models.read_preference import ReadPreference
from kover.models.tx_state import TxnState
from kover.session import Session


def test_constructor_only_accepts_executor_and_write_concern() -> None:
    assert list(inspect.signature(Kover).parameters) == [
        "executor",
        "write_concern",
    ]
    assert not {"from_uri", "make_client", "_create_executor", "pool"} & (
        Kover.__dict__.keys()
    )


async def test_command_delegates_without_preparing_or_copying_document() -> (
    None
):
    executor = AsyncMock(spec=ICommandExecutor)
    reply = {"ok": 1}
    address = Address(host="db")
    executor.execute.return_value = (reply, address)
    concern = WriteConcern(w=2)
    client = Kover(executor, write_concern=concern)
    session = Session({"id": "session"}, client, executor=executor)
    session.start_transaction()
    preference = ReadPreference(mode="nearest")
    command = {"insert": "items"}

    assert (
        await client.command(
            command,
            database="shop",
            session=session,
            deadline=42,
            read_preference=preference,
            server_address=address,
        )
        is reply
    )

    executor.execute.assert_awaited_once_with(
        command,
        database="shop",
        session=session,
        deadline=42,
        read_preference=preference,
        server_address=address,
        write_concern=concern,
    )
    assert executor.execute.await_args.args[0] is command
    assert command == {"insert": "items"}


async def test_command_uses_operation_override_and_updated_default() -> None:
    executor = AsyncMock(spec=ICommandExecutor)
    executor.execute.return_value = ({"ok": 1}, Address(host="db"))
    client = Kover(executor)
    override = WriteConcern(w=1)
    await client.command({"insert": "items"}, write_concern=override)
    assert executor.execute.await_args.kwargs["write_concern"] is override

    assert client.set_write_concern(w=2, j=True, wtimeout=100) is client
    await client.command({"insert": "items"})
    assert executor.execute.await_args.kwargs["write_concern"] == WriteConcern(
        w=2,
        j=True,
        wtimeout=100,
    )


async def test_foreign_session_is_rejected_before_execution() -> None:
    executor = AsyncMock(spec=ICommandExecutor)
    client = Kover(executor)
    foreign_executor = AsyncMock(spec=ICommandExecutor)
    foreign = Kover(foreign_executor)
    session = Session({}, foreign, executor=foreign_executor)
    with pytest.raises(ValueError, match="different client"):
        await client.command({"ping": 1}, session=session)
    executor.execute.assert_not_awaited()


async def test_closed_session_is_rejected_before_execution() -> None:
    executor = AsyncMock(spec=ICommandExecutor)
    client = Kover(executor)
    session = Session({}, client, executor=executor)
    await session.close(end_on_server=False)
    with pytest.raises(InvalidOperationError, match="Session is closed"):
        await client.command({"ping": 1}, session=session)
    executor.execute.assert_not_awaited()


def test_operation_signatures_only_accept_session() -> None:
    client = Kover(AsyncMock(spec=ICommandExecutor))
    collection = client.shop.items
    operations = (
        client.command,
        client.command_with_addr,
        client.bulk_write,
        client.shop.command,
        collection.insert_one,
        collection.insert_many,
        collection.update,
        collection.delete,
        collection.find_one,
        collection.find,
        collection.aggregate,
        collection.distinct,
        collection.count,
    )
    for operation in operations:
        parameters = inspect.signature(operation).parameters
        assert "session" in parameters
        assert "transaction" not in parameters


async def test_context_manager_closes_executor_and_propagates_errors() -> None:
    executor = AsyncMock(spec=ICommandExecutor)
    client = Kover(executor)
    error = RuntimeError("operation failed")

    async def fail_inside_context() -> None:
        async with client as entered:
            assert entered is client
            raise error

    with pytest.raises(RuntimeError, match="operation failed") as caught:
        await fail_inside_context()
    assert caught.value is error
    executor.close.assert_awaited_once_with()


async def test_administrative_and_session_helpers_use_executor() -> None:
    executor = AsyncMock(spec=ICommandExecutor)
    client = Kover(executor)
    executor.execute.return_value = (
        {"id": {"id": "session"}},
        Address(host="db"),
    )
    session = await client.start_session()
    assert session.client is client
    assert session.document == {"id": "session"}
    await client.refresh_sessions([session])
    assert executor.execute.await_args.args[0] == {
        "refreshSessions": [session.document],
    }
    await client.drop_database("shop")
    assert executor.execute.await_args.args[0] == {"dropDatabase": 1.0}
    assert executor.execute.await_args.kwargs["database"] == "shop"


@pytest.mark.parametrize(
    ("command", "explicit", "transaction", "expected"),
    [
        ({"insert": "items"}, None, False, {"w": 2}),
        ({"insert": "items"}, WriteConcern(w=1), False, {"w": 1}),
        ({"find": "items"}, None, False, None),
        ({"insert": "items"}, None, True, None),
        ({"insert": "items", "writeConcern": {"w": 3}}, None, False, {"w": 3}),
    ],
)
async def test_client_executor_pipeline_prepares_write_concern(
    command: dict[str, object],
    explicit: WriteConcern | None,
    *,
    transaction: bool,
    expected: dict[str, object] | None,
) -> None:
    address = Address(host="db")
    selector = MagicMock()
    selector.select = AsyncMock(return_value=address)
    pools = MagicMock()
    pool = pools.for_server.return_value
    pool.execute = AsyncMock(return_value={"ok": 1})
    pools.close = AsyncMock()
    executor = CommandExecutor(selector=selector, pools=pools)
    client = Kover(executor, write_concern=WriteConcern(w=2))
    session = Session({"id": "session"}, client, executor=executor)
    if transaction:
        session.start_transaction()
    original = command.copy()

    reply, addr = await client.command_with_addr(
        command,
        write_concern=explicit,
        session=session,
    )

    assert isinstance(reply, dict)
    assert addr == address
    assert reply == {"ok": 1}
    assert pool.execute.await_args is not None
    prepared = pool.execute.await_args.args[0]
    assert prepared.get("writeConcern") == expected
    assert command == original
    assert prepared["lsid"] == session.document
    if transaction:
        assert prepared["startTransaction"] is True
        assert session.state is TxnState.IN_PROGRESS
        assert session.pinned_server_address == address
    else:
        for field in ("startTransaction", "txnNumber", "autocommit"):
            assert field not in prepared
    await client.close()
    pools.close.assert_awaited_once_with()


def test_private_attributes_do_not_resolve_as_databases() -> None:
    client = Kover(AsyncMock(spec=ICommandExecutor))
    with pytest.raises(AttributeError, match="_missing"):
        getattr(client, "_" + "missing")
