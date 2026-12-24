"""Command routing and execution orchestration."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from ..exceptions import (
    NetworkError,
    OperationFailure,
    ProtocolError,
)
from ..models.read_preference import ReadPreference
from .context import OperationContext
from .preparation import prepare_command
from .protocols import ICommandExecutor
from .router import route_command

if TYPE_CHECKING:
    from collections.abc import Callable

    from ..models.address import Address
    from ..models.concerns import WriteConcern
    from ..session import Session
    from ..topology.monitor import TopologyMonitor
    from ..topology.protocols import IServerSelector
    from .protocols import IPoolProvider, IServerPool


class CommandExecutor(ICommandExecutor):
    """Select a server, prepare metadata, and execute one command."""

    def __init__(  # ruff: ignore[too-many-parameters]
        self,
        *,
        selector: IServerSelector,
        pools: IPoolProvider,
        default_preference: ReadPreference | None = None,
        monitor: TopologyMonitor | None = None,
        pool_is_current: Callable[[Address, IServerPool], bool] | None = None,
        timeout: float | None = None,
    ) -> None:
        self._selector = selector
        self._pools = pools
        self._default_preference = default_preference or ReadPreference()
        self._monitor = monitor
        self._pool_is_current = pool_is_current
        self._timeout = timeout

    async def execute(  # ruff: ignore[too-many-parameters]
        self,
        command: dict[str, Any],
        *,
        database: str = "admin",
        session: Session | None = None,
        read_preference: ReadPreference | None = None,
        server_address: Address | None = None,
        deadline: float | None = None,
        write_concern: WriteConcern | None = None,
    ) -> tuple[dict[str, Any], Address]:
        """Route and execute a command without mutating the input document.

        Returns:
            The server reply and the address of the server that replied.

        Raises:
            NetworkError: If communication with the selected server fails.
            OperationFailure: If the server rejects the command.
            ProtocolError: If the server sends a malformed wire response.
            OSError: If a socket operation fails before network translation.
            TimeoutError: If selection, connection checkout, or command
                execution times out.

        """
        if self._timeout is not None:
            operation_deadline = (
                asyncio.get_running_loop().time() + self._timeout
            )
            deadline = (
                operation_deadline
                if deadline is None
                else min(deadline, operation_deadline)
            )
        context = OperationContext(
            command=command,
            database=database,
            session=session,
            read_preference=read_preference,
            server_address=server_address,
            deadline=deadline,
            write_concern=write_concern,
        )
        address = await route_command(
            command,
            selector=self._selector,
            default_preference=self._default_preference,
            session=session,
            cursor_address=server_address,
            read_preference=read_preference,
            deadline=deadline,
        )
        prepared = prepare_command(
            context,
            address=address,
            selector=self._selector,
            default_preference=self._default_preference,
        )
        if prepared.transactional and session is not None:
            session.pin_server(address)

        pool = self._pools.for_server(address)
        try:
            reply = await pool.execute(
                prepared.document,
                database=context.database,
                deadline=deadline,
            )
        except TimeoutError:
            # Checkout and command timeouts do not invalidate the server.
            raise

        except (NetworkError, ProtocolError, OSError) as exc:
            self._report_error(address, pool, exc)
            raise

        except OperationFailure as exc:
            if exc.is_server_selection_error:
                self._report_error(address, pool, exc)
            raise

        if prepared.starts_transaction and session is not None:
            session.mark_transaction_started()

        return reply, address

    def _report_error(
        self,
        address: Address,
        pool: IServerPool,
        error: Exception,
    ) -> None:
        if self._monitor is None:
            self._selector.invalidate(address)
        elif self._pool_is_current is None or self._pool_is_current(
            address,
            pool,
        ):
            self._monitor.application_error(address, error)

    async def close(self) -> None:
        """Stop monitoring before closing the application server pools."""
        try:
            if self._monitor is not None:
                await self._monitor.stop()
        finally:
            await self._pools.close()
