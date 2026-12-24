from __future__ import annotations

from asyncio import CancelledError
from typing import Any
from unittest.mock import AsyncMock

import pytest

from kover.client import Kover
from kover.exceptions import InvalidOperationError
from kover.models.address import Address
from kover.models.concerns import ReadConcern, WriteConcern
from kover.models.replica_set import ReplicaSetConfig
from kover.session import Session


def result(reply: dict[str, Any]) -> tuple[dict[str, Any], Address]:
    return reply, Address(host="db")


def make_client() -> tuple[Kover, AsyncMock]:
    executor = AsyncMock()
    executor.execute.return_value = result({"ok": 1})
    return Kover(executor), executor


async def test_build_info_helper() -> None:
    client, executor = make_client()
    executor.execute.return_value = result(
        {
            "version": "8.0.1",
            "gitVersion": "revision",
            "allocator": "system",
            "modules": ["enterprise"],
            "javascriptEngine": "mozjs",
            "versionArray": [8, 0, 1, 0],
            "debug": False,
            "bits": 64,
            "maxBsonObjectSize": 16777216,
            "storageEngines": ["wiredTiger"],
            "ok": 1,
        },
    )
    info = await client.build_info()
    assert info.version == "8.0.1"
    assert info.git_version == "revision"
    await client.close()


async def test_default_rw_concern_returns_models_and_parameter_helpers() -> (
    None
):
    client, executor = make_client()
    executor.execute.return_value = result(
        {
            "defaultReadConcern": {"level": "majority"},
            "defaultWriteConcern": {"w": 3},
        },
    )
    concerns = await client.get_default_rw_concern(in_memory=True)
    assert concerns == (ReadConcern(level="majority"), WriteConcern(w=3))
    assert executor.execute.await_args.args[0] == {
        "getDefaultRWConcern": 1.0,
        "inMemory": True,
    }

    executor.execute.return_value = result({"featureFlag": True})
    assert await client.get_parameter("featureFlag") is True
    assert executor.execute.await_args.args[0] == {
        "getParameter": 1.0,
        "featureFlag": 1.0,
    }
    await client.set_parameter("featureFlag", value=False)
    assert executor.execute.await_args.args[0] == {
        "setParameter": 1.0,
        "featureFlag": False,
    }
    await client.close()


async def test_database_management_helpers_forward_arguments() -> None:
    client, executor = make_client()
    executor.execute.return_value = result(
        {
            "databases": [{"name": "shop"}],
            "totalSize": 12,
            "ok": 1,
        },
    )
    assert await client.list_database_names() == ["shop"]
    assert executor.execute.await_args.args[0] == {
        "listDatabases": 1.0,
        "nameOnly": True,
    }

    executor.execute.return_value = result({"n": 2, "ok": 1})
    await client.drop_database("shop")
    assert executor.execute.await_args.kwargs["database"] == "shop"
    assert executor.execute.await_args.args[0] == {"dropDatabase": 1.0}
    await client.close()


async def test_replica_set_commands_forward_config_and_status() -> None:
    client, executor = make_client()
    config = ReplicaSetConfig.default()
    executor.execute.return_value = result({"ok": 1})
    assert await client.replica_set_initiate(config) is None
    assert executor.execute.await_args.args[0]["replSetInitiate"] == (
        config.model_dump()
    )
    await client.replica_set_reconfig(
        config,
        force=True,
        max_time_ms=100,
    )
    assert executor.execute.await_args.args[0] == {
        "replSetReconfig": config.model_dump(),
        "force": True,
        "maxTimeMS": 100,
    }
    executor.execute.return_value = result({"members": [], "ok": 1})
    assert await client.get_replica_set_status() == {"members": [], "ok": 1}
    assert executor.execute.await_args.args[0] == {"replSetGetStatus": 1.0}
    await client.close()


async def test_sessions_ownership_is_validated() -> None:
    client, executor = make_client()
    executor.execute.return_value = result({"id": {"id": "logical"}})
    session = await client.start_session()
    assert session.client is client
    assert session.document == {"id": "logical"}
    await client.refresh_sessions([session])
    assert executor.execute.await_args.args[0] == {
        "refreshSessions": [session.document],
    }
    await client.end_sessions([session])
    assert executor.execute.await_args.args[0] == {
        "endSessions": [session.document],
    }
    assert session.closed
    with pytest.raises(InvalidOperationError, match="closed session"):
        await client.refresh_sessions([session])
    foreign_executor = AsyncMock()
    foreign_executor.execute.return_value = result({"id": {"id": "foreign"}})
    foreign_client = Kover(foreign_executor)
    with pytest.raises(ValueError, match="foreign"):
        await client.refresh_sessions([await foreign_client.start_session()])
    local = await client.start_session()
    local.start_transaction()
    foreign = await foreign_client.start_session()
    executor.execute.reset_mock()
    with pytest.raises(ValueError, match="foreign"):
        await client.end_sessions([local, foreign])
    assert not local.closed
    assert local.in_transaction
    executor.execute.assert_not_awaited()
    await client.close()
    await foreign_client.close()


async def test_end_sessions_aborts_then_sends_one_batch() -> None:
    client, executor = make_client()
    first = Session({"id": "first"}, client, executor=executor)
    second = Session({"id": "second"}, client, executor=executor)
    first.start_transaction()
    first.mark_transaction_started()
    first.pin_server(Address(host="db"))

    await client.end_sessions([first, second, first])
    assert first.closed
    assert second.closed
    assert not first.in_transaction
    assert first.pinned_server_address is None
    await first.close()
    await client.end_sessions([first, second])
    await client.end_sessions([])
    assert [call.args[0] for call in executor.execute.await_args_list] == [
        {"abortTransaction": 1.0},
        {"endSessions": [first.document, second.document]},
    ]
    assert executor.execute.await_args_list[0].kwargs["session"] is first
    assert executor.execute.await_args_list[1].kwargs["session"] is None


@pytest.mark.parametrize("end_fails", [False, True])
async def test_end_sessions_still_sends_batch_after_abort_failure(
    *,
    end_fails: bool,
) -> None:
    client, executor = make_client()
    first = Session({"id": "first"}, client, executor=executor)
    second = Session({"id": "second"}, client, executor=executor)
    first.start_transaction()
    first.mark_transaction_started()
    abort_error = OSError("abort failed")
    end_error = OSError("end failed")
    executor.execute.side_effect = [
        abort_error,
        end_error if end_fails else result({"ok": 1}),
    ]

    if end_fails:
        with pytest.RaisesGroup(
            OSError,
            OSError,
            match="Failed to end sessions",
        ) as caught:
            await client.end_sessions([first, second])
        assert caught.value.exceptions == (abort_error, end_error)
    else:
        with pytest.raises(OSError, match="abort failed") as abort_caught:
            await client.end_sessions([first, second])
        assert abort_caught.value is abort_error
    assert first.closed
    assert second.closed
    assert executor.execute.await_args.args[0] == {
        "endSessions": [first.document, second.document],
    }


async def test_end_sessions_preserves_cancellation_if_cleanup_fails() -> None:
    client, executor = make_client()
    session = Session({"id": "session"}, client, executor=executor)
    session.start_transaction()
    session.mark_transaction_started()
    cancellation = CancelledError()
    executor.execute.side_effect = [cancellation, OSError("end failed")]

    with pytest.raises(CancelledError) as caught:
        await session.close()

    assert caught.value is cancellation
    assert "end failed" in cancellation.__notes__[-1]
    assert session.closed
