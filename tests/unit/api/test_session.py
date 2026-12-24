from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

from elune import Int64
import pytest

from kover.client import Kover
from kover.exceptions import InvalidOperationError, OperationFailure
from kover.execution.executor import CommandExecutor
from kover.models.address import Address
from kover.models.tx_state import TxnState
from kover.session import Session


def make_session(*, start_tx: bool = False) -> tuple[Session, AsyncMock]:
    executor = AsyncMock()
    executor.execute.return_value = ({"ok": 1}, Address(host="db"))
    client = Kover(executor)
    session = Session(
        {"id": "session"},
        client,
        executor=executor,
        start_tx=start_tx,
    )
    return session, executor


def test_transaction_state_and_metadata_lifecycle() -> None:
    session, _ = make_session()
    metadata: dict[str, object] = {}
    session.apply_to(metadata)
    assert metadata == {"lsid": session.document}
    assert session.state is TxnState.NONE
    assert not session.in_transaction

    options = {"readConcern": {"level": "snapshot"}}
    session.start_transaction(options)
    assert session.state is TxnState.STARTING
    assert session.tx_number == Int64(0)
    with pytest.raises(ValueError, match="active transaction"):
        session.start_transaction()

    first: dict[str, object] = {}
    starts_transaction = session.apply_to(first)
    assert first == {
        "lsid": session.document,
        "startTransaction": True,
        "txnNumber": Int64(0),
        "autocommit": False,
    }
    assert starts_transaction
    assert session.state is TxnState.STARTING
    session.mark_transaction_started()
    assert session.state is TxnState.IN_PROGRESS
    second: dict[str, object] = {}
    session.apply_to(second)
    assert second == {
        "lsid": session.document,
        "txnNumber": Int64(0),
        "autocommit": False,
    }
    assert session.state is TxnState.IN_PROGRESS
    assert options == {"readConcern": {"level": "snapshot"}}

    session.pin_server(Address(host="db"))
    with pytest.raises(ValueError, match="another server"):
        session.pin_server(Address(host="other"))
    session.unpin_server()
    assert session.pinned_server_address is None


async def test_failed_first_tx_command_retries_start_metadata() -> None:
    address = Address(host="db")
    selector = MagicMock()
    selector.select = AsyncMock(return_value=address)
    selector.invalidate = MagicMock()
    selector.description.return_value.server_type = "Standalone"
    pools = MagicMock()
    pool = pools.for_server.return_value
    pool.execute = AsyncMock()
    pools.close = AsyncMock()
    error = OSError("network unavailable")
    pool.execute.side_effect = [error, {"ok": 1}]
    executor = CommandExecutor(selector=selector, pools=pools)
    client = Kover(executor)
    session = Session({"id": "session"}, client, executor=executor)
    session.start_transaction()

    with pytest.raises(OSError, match="network unavailable") as caught:
        await session.client.command(
            {"insert": "items", "documents": [{"value": 1}]},
            database="shop",
            session=session,
        )

    assert caught.value is error
    assert session.state is TxnState.STARTING
    await session.client.command(
        {"insert": "items", "documents": [{"value": 1}]},
        database="shop",
        session=session,
    )
    assert pool.execute.await_args_list[0].args[0]["startTransaction"] is True
    assert pool.execute.await_args_list[1].args[0]["startTransaction"] is True
    assert session.state is TxnState.IN_PROGRESS
    await client.close()


@pytest.mark.parametrize(
    "failure",
    [
        OSError("socket closed"),
        OperationFailure(10107, "not primary"),
        OperationFailure(2, "bad value"),
    ],
)
async def test_executor_invalidates_only_on_network_or_topology_failure(
    failure: OperationFailure,
) -> None:
    address = Address(host="db")
    selector = MagicMock()
    selector.select = AsyncMock(return_value=address)
    selector.description.return_value.server_type = "Standalone"
    selector.invalidate = MagicMock()
    pools = MagicMock()
    pool = pools.for_server.return_value
    pool.execute = AsyncMock(side_effect=failure)
    pools.close = AsyncMock()
    client = Kover(CommandExecutor(selector=selector, pools=pools))

    with pytest.raises(type(failure)) as caught:
        await client.command({"ping": 1})

    assert caught.value is failure
    if isinstance(failure, OSError) or failure.code == 10107:
        selector.invalidate.assert_called_once_with(address)
    else:
        selector.invalidate.assert_not_called()
    await client.close()


async def test_commit_success_advances_transaction_and_is_idempotent() -> None:
    session, executor = make_session()
    session.start_transaction()
    session.mark_transaction_started()
    session.pin_server(Address(host="db"))
    await session.commit_transaction(deadline=12)
    assert session.state is TxnState.COMMITTED
    assert session.pinned_server_address is None
    await session.commit_transaction()
    assert executor.execute.await_count == 1
    assert executor.execute.await_args.kwargs["deadline"] == 12

    session.start_transaction()
    assert session.tx_number == Int64(1)
    await session.abort_transaction()
    assert session.state is TxnState.ABORTED
    await session.close()
    await session.client.close()


@pytest.mark.parametrize(
    ("unknown", "expected_state"),
    [
        (False, TxnState.ABORTED),
        (True, TxnState.COMMITTING),
    ],
)
async def test_commit_failure_changes_state_by_error_label(
    *,
    unknown: bool,
    expected_state: TxnState,
) -> None:
    session, executor = make_session()
    session.start_transaction()
    session.mark_transaction_started()
    session.pin_server(Address(host="db"))
    error = OperationFailure(91, "commit failed")
    if unknown:
        error.error_labels = frozenset({"UnknownTransactionCommitResult"})
    executor.execute.side_effect = error

    with pytest.raises(OperationFailure) as caught:
        await session.commit_transaction()
    assert caught.value is error
    assert session.state is expected_state
    if unknown:
        assert session.pinned_server_address == Address(host="db")
    else:
        assert session.pinned_server_address is None
    await session.client.close()


async def test_abort_tolerates_missing_transaction_and_always_unpins() -> None:
    session, executor = make_session()
    with pytest.raises(ValueError, match="no active transaction"):
        await session.abort_transaction()
    session.start_transaction()
    session.mark_transaction_started()
    session.pin_server(Address(host="db"))
    executor.execute.side_effect = OperationFailure(251, "not active")
    await session.abort_transaction(deadline=5)
    assert session.state is TxnState.ABORTED
    assert session.pinned_server_address is None
    assert executor.execute.await_args.kwargs["deadline"] == 5
    await session.abort_transaction()
    assert executor.execute.await_count == 1
    await session.client.close()


async def test_abort_propagates_other_errors_but_clears_transaction() -> None:
    session, executor = make_session()
    session.start_transaction()
    session.mark_transaction_started()
    session.pin_server(Address(host="db"))
    error = OperationFailure(8, "abort failed")
    executor.execute.side_effect = error
    with pytest.raises(OperationFailure) as caught:
        await session.abort_transaction()
    assert caught.value is error
    assert session.state is TxnState.ABORTED
    assert session.pinned_server_address is None
    await session.client.close()


async def test_close_aborts_and_repr_uses_binary_session_id() -> None:
    session, executor = make_session()
    session.document = {"id": b"\x01\x02"}
    assert "0102" in repr(session)
    session.start_transaction()
    session.mark_transaction_started()
    await session.close()
    assert session.state is TxnState.ABORTED
    assert session.closed
    assert [call.args[0] for call in executor.execute.await_args_list] == [
        {"abortTransaction": 1.0},
        {"endSessions": [session.document]},
    ]
    await session.close()
    assert executor.execute.await_count == 2
    with pytest.raises(InvalidOperationError, match="Session is closed"):
        session.start_transaction()
    await session.client.close()


@pytest.mark.parametrize(
    "error",
    [ValueError("body"), asyncio.CancelledError()],
)
@pytest.mark.parametrize("close_fails", [False, True])
async def test_session_context_closes_and_preserves_body_error(
    error: BaseException,
    *,
    close_fails: bool,
) -> None:
    session, executor = make_session()
    if close_fails:
        executor.execute.side_effect = OSError("cleanup failed")

    async def fail_inside_session() -> None:
        async with session as entered:
            assert entered is session
            raise error

    with pytest.raises(type(error)) as caught:
        await fail_inside_session()
    assert caught.value is error
    assert session.closed
    assert executor.execute.await_args.args[0] == {
        "endSessions": [session.document],
    }
    if close_fails:
        assert isinstance(error.__cause__, OSError)
        assert "cleanup failed" in error.__notes__[-1]


async def test_session_context_rejects_nested_entry_and_reuse() -> None:
    session, executor = make_session()
    async with session:
        with pytest.raises(InvalidOperationError, match="entered twice"):
            async with session:
                pytest.fail("The session context was entered again")
        assert not session.closed
    with pytest.raises(InvalidOperationError, match="Session is closed"):
        async with session:
            pytest.fail("The closed session context was reused")
    assert executor.execute.await_count == 1


async def test_close_without_server_end_only_aborts_transaction() -> None:
    session, executor = make_session()
    session.start_transaction()
    session.mark_transaction_started()
    session.pin_server(Address(host="db"))

    await session.close(end_on_server=False)
    await session.close()

    assert session.closed
    assert session.state is TxnState.ABORTED
    assert session.pinned_server_address is None
    executor.execute.assert_awaited_once_with(
        {"abortTransaction": 1.0},
        session=session,
        deadline=None,
    )


@pytest.mark.parametrize("action", ["commit", "abort", "close"])
async def test_empty_transaction_finishes_without_sending_commands(
    action: str,
) -> None:
    session, executor = make_session()
    session.start_transaction()
    session.pin_server(Address(host="db"))
    if action == "commit":
        await session.commit_transaction()
        await session.commit_transaction()
        assert session.state is TxnState.COMMITTED
    elif action == "abort":
        await session.abort_transaction()
        await session.abort_transaction()
        assert session.state is TxnState.ABORTED
    else:
        await session.close()
        await session.close()
        assert session.state is TxnState.ABORTED
        assert executor.execute.await_count == 1
        assert executor.execute.await_args.args[0] == {
            "endSessions": [session.document],
        }
    assert session.pinned_server_address is None
    assert session.tx_number == Int64(0)

    if action != "close":
        executor.execute.assert_not_awaited()
        session.start_transaction()
        assert session.tx_number == Int64(1)
        assert session.apply_to({})
        await session.close()
        assert executor.execute.await_count == 1
    await session.client.close()


async def test_session_context_commits_and_closes() -> None:
    session, executor = make_session(start_tx=True)
    async with session:
        assert session.in_transaction
        session.mark_transaction_started()

    assert session.closed
    assert session.state is TxnState.COMMITTED
    assert [call.args[0] for call in executor.execute.await_args_list] == [
        {"commitTransaction": 1.0},
        {"endSessions": [session.document]},
    ]


async def test_empty_transaction_context_finishes_locally() -> None:
    session, executor = make_session(start_tx=True)
    async with session:
        assert session.in_transaction

    assert session.closed
    assert session.state is TxnState.COMMITTED
    assert [call.args[0] for call in executor.execute.await_args_list] == [
        {"endSessions": [session.document]},
    ]


@pytest.mark.parametrize(
    "error",
    [ValueError("body"), asyncio.CancelledError()],
)
@pytest.mark.parametrize("abort_fails", [False, True])
async def test_transaction_context_aborts_and_preserves_body_error(
    error: BaseException,
    *,
    abort_fails: bool,
) -> None:
    session, executor = make_session(start_tx=True)
    if abort_fails:
        executor.execute.side_effect = [
            OSError("cleanup failed"),
            ({"ok": 1}, Address(host="db")),
        ]

    async def fail_inside_transaction() -> None:
        async with session:
            session.mark_transaction_started()
            raise error

    with pytest.raises(type(error)) as caught:
        await fail_inside_transaction()

    assert caught.value is error
    if abort_fails:
        assert isinstance(error.__cause__, OSError)
        assert "cleanup failed" in error.__notes__[-1]
    assert session.state is TxnState.ABORTED
    assert session.closed
    assert [call.args[0] for call in executor.execute.await_args_list] == [
        {"abortTransaction": 1.0},
        {"endSessions": [session.document]},
    ]


async def test_manual_unknown_commit_can_be_retried_before_close() -> None:
    session, executor = make_session()
    error = OperationFailure(
        91,
        "commit failed",
        labels=frozenset({"UnknownTransactionCommitResult"}),
    )
    executor.execute.side_effect = [error, ({"ok": 1}, Address(host="db"))]
    address = Address(host="db")
    session.start_transaction()
    session.mark_transaction_started()
    session.pin_server(address)

    with pytest.raises(OperationFailure) as caught:
        await session.commit_transaction()

    assert caught.value is error
    assert not session.in_transaction
    assert session.state is TxnState.COMMITTING
    assert session.pinned_server_address == address
    assert executor.execute.await_count == 1
    with pytest.raises(InvalidOperationError, match="committing"):
        await session.client.command({"find": "items"}, session=session)
    assert executor.execute.await_count == 1
    await session.commit_transaction()
    assert session.state is TxnState.COMMITTED
    assert session.tx_number == Int64(0)
    assert [call.args[0] for call in executor.execute.await_args_list] == [
        {"commitTransaction": 1.0},
        {"commitTransaction": 1.0},
    ]


async def test_auto_commit_error_survives_session_close_failure() -> None:
    session, executor = make_session(start_tx=True)
    error = OperationFailure(
        91,
        "commit outcome unknown",
        labels=frozenset({"UnknownTransactionCommitResult"}),
    )
    executor.execute.side_effect = [
        error,
        ({"ok": 1}, Address(host="db")),
        OSError("end failed"),
    ]

    async def run_transaction() -> None:
        async with session:
            session.mark_transaction_started()

    with pytest.raises(OperationFailure) as caught:
        await run_transaction()

    assert caught.value is error
    assert "end failed" in error.__notes__[-1]
    assert session.closed
    assert [call.args[0] for call in executor.execute.await_args_list] == [
        {"commitTransaction": 1.0},
        {"abortTransaction": 1.0},
        {"endSessions": [session.document]},
    ]


async def test_context_does_not_commit_a_replacement_transaction() -> None:
    session, executor = make_session(start_tx=True)
    async with session:
        await session.abort_transaction()
        session.start_transaction()
        session.mark_transaction_started()

    assert session.closed
    assert session.state is TxnState.ABORTED
    assert [call.args[0] for call in executor.execute.await_args_list] == [
        {"abortTransaction": 1.0},
        {"endSessions": [session.document]},
    ]
