"""Logical client sessions and transaction state."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Final, Self

from elune import Int64

from ._utils import classrepr
from .exceptions import InvalidOperationError, OperationFailure
from .models import TxnState

if TYPE_CHECKING:
    from types import TracebackType

    from .client import Kover
    from .execution.protocols import ICommandExecutor
    from .models.address import Address

NO_SUCH_TRANSACTION: Final[int] = 251


@classrepr("lsid", "tx_number", "closed")
class Session:
    """A logical MongoDB session that owns no socket."""

    def __init__(
        self,
        document: dict[str, Any],
        client: Kover,
        *,
        executor: ICommandExecutor,
        start_tx: bool = False,
    ) -> None:
        self.document = document
        self.client = client
        self._executor = executor
        self._transaction_number = Int64(-1)
        self._state = TxnState.NONE
        self._transaction_options: dict[str, Any] | None = None
        self._pinned_server: Address | None = None
        self._closed = False
        self._entered = False
        self._context_tx_number: Int64 | None = None
        if start_tx:
            self.start_transaction()
            self._context_tx_number = self.tx_number

    async def __aenter__(self) -> Self:
        self._ensure_open()
        if self._entered:
            msg = "Session context cannot be entered twice"
            raise InvalidOperationError(msg)
        self._entered = True
        return self

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        if exc_value is not None:
            await self._close_after_error(exc_value)
            return

        try:
            if (
                self.in_transaction
                and self.tx_number == self._context_tx_number
            ):
                await self.commit_transaction()
        except BaseException as exc:
            await self._close_after_error(exc)
            raise

        await self.close()

    async def _close_after_error(self, error: BaseException) -> None:
        try:
            await self.close()
        except BaseException as exc:
            error.add_note(f"Session close failed: {exc!r}")
            raise error from exc

    @property
    def closed(self) -> bool:
        """Whether the session has been closed locally."""
        return self._closed

    def _ensure_open(self) -> None:
        if self.closed:
            msg = "Session is closed"
            raise InvalidOperationError(msg)

    @property
    def lsid(self) -> str:
        """Logical session id."""
        return self.document["id"].hex()

    @property
    def tx_number(self) -> Int64:
        """Latest transaction number."""
        return self._transaction_number

    @property
    def state(self) -> TxnState:
        """The transaction state."""
        return self._state

    @property
    def in_transaction(self) -> bool:
        """Whether this session is inside a transaction."""
        return self._state in {TxnState.STARTING, TxnState.IN_PROGRESS}

    @property
    def pinned_server_address(self) -> Address | None:
        """Pinned server address."""
        return self._pinned_server

    def pin_server(self, address: Address) -> None:
        """Pin a server address without pinning a connection.

        Raises:
            ValueError: if session already pinned to another server.

        """
        if self._pinned_server is not None and self._pinned_server != address:
            msg = "session is already pinned to another server"
            raise ValueError(msg)

        self._pinned_server = address

    def unpin_server(self) -> None:
        """Remove the server pin."""
        self._pinned_server = None

    def start_transaction(
        self,
        options: dict[str, Any] | None = None,
    ) -> None:
        """Start locally, without checking out a connection.

        A session supports one active transaction at a time, but can start
        another after commit or abort. Each new transaction receives a larger
        txnNumber; subsequent commands and commit retries retain that number.

        Args:
            options: Transaction options document reserved for future use.
                Currently stored locally, not applied to commands.

        Raises:
            ValueError: if transaction already has been started.

        """
        self._ensure_open()
        if self.in_transaction or self._state is TxnState.COMMITTING:
            msg = "Session already has an active transaction"
            raise ValueError(msg)

        self._transaction_number = Int64(self._transaction_number + 1)
        self._transaction_options = options
        self._state = TxnState.STARTING

    async def commit_transaction(
        self,
        *,
        deadline: float | None = None,
    ) -> None:
        """Commit the active transaction without advancing its number.

        A transaction still in STARTING finishes locally without a command.

        Raises:
            ValueError: If the session has no active transaction.
            OperationFailure: Reraised from .request.

        """
        self._ensure_open()
        if self._state is TxnState.COMMITTED:
            return

        if self._state is TxnState.STARTING:
            self._state = TxnState.COMMITTED
            self.unpin_server()
            return

        if self._state not in {
            TxnState.IN_PROGRESS,
            TxnState.COMMITTING,
        }:
            msg = "session has no active transaction"
            raise ValueError(msg)

        self._state = TxnState.COMMITTING
        try:
            await self._executor.execute(
                {"commitTransaction": 1.0},
                session=self,
                deadline=deadline,
            )
        except OperationFailure as exc:
            if not exc.is_unknown_commit_result:
                self._state = TxnState.ABORTED
                self.unpin_server()
            raise
        else:
            self._state = TxnState.COMMITTED
            self.unpin_server()

    async def abort_transaction(
        self,
        *,
        deadline: float | None = None,
    ) -> None:
        """Abort the active transaction and release its server pin.

        A transaction still in STARTING finishes locally without a command.

        Raises:
            ValueError: If the session has no active transaction.
            OperationFailure: If MongoDB rejects the abort with an error
                other than NoSuchTransaction.

        """
        self._ensure_open()
        if self._state is TxnState.ABORTED:
            return

        if self._state is TxnState.STARTING:
            self._state = TxnState.ABORTED
            self.unpin_server()
            return

        if self._state not in {
            TxnState.IN_PROGRESS,
            TxnState.COMMITTING,
        }:
            msg = "session has no active transaction"
            raise ValueError(msg)

        try:
            await self._executor.execute(
                {"abortTransaction": 1.0},
                session=self,
                deadline=deadline,
            )
        except OperationFailure as exc:
            # A failed write may have already aborted the transaction.
            if exc.code != NO_SUCH_TRANSACTION:
                raise

        finally:
            self._state = TxnState.ABORTED
            self.unpin_server()

    def apply_to(self, document: dict[str, Any]) -> bool:
        """Add session and transaction metadata to a command.

        Returns:
            Whether this command starts the transaction.

        """
        self._ensure_open()
        document["lsid"] = self.document
        if self._state not in {
            TxnState.STARTING,
            TxnState.IN_PROGRESS,
            TxnState.COMMITTING,
        }:
            return False

        starts_transaction = self._state is TxnState.STARTING
        if starts_transaction:
            document["startTransaction"] = True
            document.update(
                {
                    "txnNumber": self._transaction_number,
                    "autocommit": False,
                },
            )
            return True

        document.update(
            {
                "txnNumber": self._transaction_number,
                "autocommit": False,
            },
        )
        return False

    def mark_transaction_started(self) -> None:
        """Record that the server accepted the first transaction command."""
        if self._state is TxnState.STARTING:
            self._state = TxnState.IN_PROGRESS

    async def close(self, *, end_on_server: bool = True) -> None:
        """Abort an unfinished transaction and end this logical session.

        The session cannot be reused, even if server cleanup fails. Calling
        close again is a no-op.

        Args:
            end_on_server: Send ``endSessions``. The client disables this when
                it sends one command for a batch of locally closed sessions.
        """
        if self._closed:
            return

        if end_on_server:
            await self.client.end_sessions([self])
            return

        try:
            if self.in_transaction or self._state is TxnState.COMMITTING:
                await self.abort_transaction()
        finally:
            self.unpin_server()
            self._transaction_options = None
            self._closed = True
