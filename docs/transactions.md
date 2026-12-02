# Sessions and transactions

MongoDB multi-document transactions require a replica set or a suitable sharded
deployment; a standalone server is not enough. Server-version and command
restrictions still apply. Use normal discovery and `primary` read preference,
not a direct connection to a secondary.

## Transaction context manager

`await client.start_session()` sends `startSession` and returns a `Session`.
`session.start_transaction()` synchronously starts a local transaction and
returns a `Transaction` handle. Pass `transaction=tx` to every participating
operation. This replaces the public `session=` argument; operations no longer
accept a standalone session. Omitting `transaction=` runs the operation outside
the transaction even inside the block.

The block commits on success and attempts to abort on an exception or task
cancellation. If abort also fails, the error is attached as a note to the
original exception. The context neither closes the session nor retries the
transaction. Consume or close any transactional cursors inside the block.

```python
import asyncio
import os
from uuid import uuid4

from kover import from_uri


async def main() -> None:
    client = await from_uri(os.environ["MONGODB_URI"])
    async with client:
        # Provision collections outside the transaction.
        collection = await client.shop.events.create_if_not_exists()
        async with await client.start_session() as session:
            async with session.start_transaction() as tx:
                await collection.insert_one(
                    {"_id": uuid4().hex, "kind": "created"},
                    transaction=tx,
                )
                await collection.insert_one(
                    {"_id": uuid4().hex, "kind": "confirmed"},
                    transaction=tx,
                )


asyncio.run(main())
```

This example always cleans up and does not retry. To retry an unresolved commit,
handle the error from exiting the transaction block **inside** the session
block, before the session is closed. Do not replay the block on a commit error:
the server may already have committed it.

For manual control, assign `tx = session.start_transaction()`, pass
`transaction=tx` to operations, and call `await session.commit_transaction()`
or `await session.abort_transaction()` yourself. Close sessions before closing
their client.

## State and metadata

| State | Meaning |
| --- | --- |
| `NONE` | No transaction has been started |
| `STARTING` | Started locally; first command not yet acknowledged |
| `IN_PROGRESS` | The server accepted the first transaction command |
| `COMMITTING` | Commit is in progress or its outcome is unresolved |
| `COMMITTED` | Commit completed, including locally for an empty transaction |
| `ABORTED` | Aborted or a non-unknown commit failure ended the transaction |

The first transaction has `txnNumber=0`; every new transaction increments it.
The executor adds `lsid`, `txnNumber`, and `autocommit=false`. While state is
`STARTING`, it also adds `startTransaction=true`. State changes to `IN_PROGRESS`
only after the first command succeeds. The driver does not retry that command
automatically if it fails.

Commit and abort in `STARTING` finish the transaction locally without sending a
transaction command. They clear the server pin and do not advance the
transaction number; starting another transaction advances it as usual. Closing
a session in `STARTING` finishes the transaction locally but sends `endSessions`.

A transaction pins a **server address**, not a connection. Every command still
checks out a pooled connection. Cursor continuations retain their server
affinity. Commit/abort retain the same transaction number and pinned address
until the transaction ends.

A transaction belongs to its originating client and its specific transaction
number. An operation using a foreign or finished handle is rejected rather
than running outside the transaction or joining a newer one. A session supports
one active transaction at a time; do not use it concurrently in multiple tasks.
It can start another transaction after commit or abort.

## Read preference and options

Transactional reads must use `primary`. With a non-primary client default,
override it for each transactional read:

```python
from typing import Any

from kover import Kover, ReadPreference, Transaction


async def read_in_transaction(
    client: Kover,
    tx: Transaction,
) -> list[dict[str, Any]]:
    async with client.shop.events.find(transaction=tx).read_preference(
        ReadPreference(mode="primary")
    ) as cursor:
        return await cursor.to_list()
```

Writes use primary routing. Read-preference metadata and per-command write
concern are not attached to transactional commands. Passing a non-primary read
policy raises `ValueError` before dispatch.

`start_transaction(options=...)` currently stores its options locally but does
**not** apply them to commands. Do not assume that supplying a dict configures
transaction read concern, write concern, or commit timeouts. There is no
`with_transaction` or automatic transaction retry API.

## Commit failures and retries

`commit_transaction(deadline=...)` accepts an absolute event-loop deadline.
A successful commit moves to `COMMITTED` and unpins the server. Calling commit
again in `COMMITTED` is a no-op.

`OperationFailure` exposes MongoDB labels:

- `is_transient_transaction_error` checks `TransientTransactionError`.
- `is_unknown_commit_result` checks `UnknownTransactionCommitResult`.
- `has_label(name)` tests another label.

On an unknown-commit-result `OperationFailure`, state remains `COMMITTING` and
the address remains pinned. The transaction context propagates the commit
failure without aborting. Calling `session.commit_transaction()` again uses
the same transaction number. The driver does not perform that retry for you.
Apply an application deadline and retry policy rather than looping indefinitely.

Other commit `OperationFailure` errors move to `ABORTED` and clear the pin.
Network errors during commit also propagate; `COMMITTING` can remain active.
A network failure is not proof of rollback. Determine the outcome or follow
MongoDB's transaction retry guidance before retrying application writes.

## Abort and close

`abort_transaction()` accepts an optional absolute deadline. It suppresses
MongoDB error 251 (`NoSuchTransaction`), since the server may already have
aborted a failed transaction. Other failures propagate. Its cleanup always sets
local state to `ABORTED` and removes the server pin; that local state alone does
not prove the server received the abort.

Calling abort again in `ABORTED` is a no-op while the session is open.

- `async with await client.start_session() as session` calls `session.close()`
  on exit, including when the block raises or is cancelled. If cleanup also
  fails, the original exception is preserved with a note about the failure.
- `await session.close()` aborts any unfinished transaction (including one in
  `COMMITTING`), clears the server pin, and sends `endSessions` to signal
  MongoDB to expire the logical session. Close does not commit a transaction
  or resolve an unknown commit outcome.
- `await client.end_sessions([session_a, session_b])` does the same for multiple
  sessions belonging to that client, sending one `endSessions` command. It
  skips sessions already closed and still attempts `endSessions` if an abort
  fails. Multiple cleanup failures are grouped, unless the task was cancelled;
  then the cancellation propagates with notes about other failures.

Both methods permanently close the session locally even if server cleanup
fails. Closing again is a no-op; starting, committing, or aborting a transaction
and refreshing a session after close are rejected.

See [architecture](architecture.md) for metadata preparation and ownership,
and [connections](connections.md) for connection and timeout behavior.