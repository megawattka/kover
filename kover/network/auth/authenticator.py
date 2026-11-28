"""Authentication mechanism selection and execution."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .scram import ScramAuthenticator


def _plain_payload(username: str, password: str) -> bytes:
    return b"\0" + username.encode() + b"\0" + password.encode()


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from ...models.credentials import AuthCredentials
    from ..hello import HelloResult


class Authenticator:
    """Select and run the authentication mechanism advertised by hello."""

    def __init__(
        self,
        command: Callable[..., Awaitable[dict[str, Any]]],
    ) -> None:
        self._scram = ScramAuthenticator(command)
        self._command = command

    async def authenticate(
        self,
        hello: HelloResult,
        credentials: AuthCredentials | None,
    ) -> bytes | None:
        """Authenticate when the server and client provide credentials.

        Returns:
            The verified server signature, or ``None`` when not applicable.

        Raises:
            RuntimeError: If PLAIN authentication does not complete.
            ValueError: If the requested mechanism is unsupported.

        """
        if credentials is None:
            return None
        mechanism = credentials.auth_mechanism or hello.get_auth_mechanism()
        if mechanism is None:
            return None
        if mechanism == "PLAIN":
            reply = await self._command(
                {
                    "saslStart": 1.0,
                    "mechanism": "PLAIN",
                    "payload": _plain_payload(
                        credentials.username,
                        credentials.password,
                    ),
                    "autoAuthorize": 1,
                },
                database=credentials.auth_database,
            )
            if not reply.get("done"):
                msg = "PLAIN authentication conversation not completed"
                raise RuntimeError(msg)
            return None
        if mechanism not in {"SCRAM-SHA-1", "SCRAM-SHA-256"}:
            msg = f"unsupported authentication mechanism: {mechanism}"
            raise ValueError(msg)
        return await self._scram.authenticate(mechanism, credentials)
