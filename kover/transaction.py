"""Transaction for kover library."""

from __future__ import annotations

from typing import TYPE_CHECKING, Self

from .exceptions import InvalidOperationError

if TYPE_CHECKING:
    from types import TracebackType

    from .session import Session


class Transaction:
    """A handle for one transaction returned by ``Session.start_transaction``.

    On exit, commit on success or attempt to abort on error.
    """

    def __init__(self, session: Session) -> None:
        self._session = session
        self._number = session.tx_number
        self._entered = False

    @property
    def session(self) -> Session:
        """The logical session that owns this transaction."""
        return self._session

    @property
    def active(self) -> bool:
        """Whether this transaction can still accept operations."""
        return (
            self._session.tx_number == self._number
            and self._session.in_transaction
        )

    def _ensure_active(self) -> None:
        if not self.active:
            msg = "Transaction is no longer active"
            raise InvalidOperationError(msg)

    async def __aenter__(self) -> Self:
        if self._entered:
            msg = "Transaction context cannot be entered twice"
            raise InvalidOperationError(msg)

        self._ensure_active()
        self._entered = True
        return self

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        # Never finalize a different transaction or abort an unresolved commit.
        if not self.active:
            return

        if exc_value is None:
            await self._session.commit_transaction()
        else:
            try:
                await self._session.abort_transaction()
            except BaseException as c_exc:
                exc_value.add_note(f"Transaction abort failed: {c_exc!r}")
                raise exc_value from c_exc
