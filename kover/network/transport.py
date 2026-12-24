"""Asynchronous TCP/TLS byte transport."""

from __future__ import annotations

import asyncio
import ssl


class Transport:
    """Move opaque bytes over a TCP or TLS socket."""

    def __init__(  # ruff: ignore[too-many-parameters]
        self,
        host: str,
        port: int,
        *,
        tls: bool = False,
        loop: asyncio.AbstractEventLoop | None = None,
        socket_timeout: float | None = None,
        tls_allow_invalid_certificates: bool = False,
        tls_allow_invalid_hostnames: bool = False,
        tls_ca_file: str | None = None,
        tls_certificate_key_file: str | None = None,
        tls_certificate_key_file_password: str | None = None,
        tls_insecure: bool = False,
    ) -> None:
        self.host = host
        self.port = port
        self._tls = tls
        self._loop = loop
        self._socket_timeout = socket_timeout
        self._tls_allow_invalid_certificates = tls_allow_invalid_certificates
        self._tls_allow_invalid_hostnames = tls_allow_invalid_hostnames
        self._tls_ca_file = tls_ca_file
        self._tls_certificate_key_file = tls_certificate_key_file
        self._tls_certificate_key_file_password = (
            tls_certificate_key_file_password
        )
        self._tls_insecure = tls_insecure
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._closed = False

    @property
    def connected(self) -> bool:
        """Whether the socket remains open locally."""
        return self._writer is not None and not self._writer.is_closing()

    async def connect(self) -> None:
        """Establish the TCP or TLS connection."""
        context = None
        if self._tls:
            context = ssl.create_default_context(cafile=self._tls_ca_file)
            if self._tls_certificate_key_file is not None:
                context.load_cert_chain(
                    self._tls_certificate_key_file,
                    password=self._tls_certificate_key_file_password,
                )
            if self._tls_insecure or self._tls_allow_invalid_certificates:
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE
            elif self._tls_allow_invalid_hostnames:
                context.check_hostname = False
        self._reader, self._writer = await asyncio.open_connection(
            self.host,
            self.port,
            ssl=context,
            server_hostname=self.host if context is not None else None,
        )

    async def send(self, payload: bytes) -> None:
        """Write opaque bytes to the connected socket.

        Raises:
            OSError: if transport is not connected.

        """
        if self._writer is None or not self.connected:
            msg = "transport is not connected"
            raise OSError(msg)

        self._writer.write(payload)
        if self._socket_timeout is None:
            await self._writer.drain()
        else:
            async with asyncio.timeout(self._socket_timeout):
                await self._writer.drain()

    async def receive(self, size: int) -> bytes:
        """Read exactly ``size`` opaque bytes from the socket.

        Returns:
            bytes: received payload.

        Raises:
            OSError: if transport is not connected.

        """
        if self._reader is None or not self.connected:
            msg = "transport is not connected"
            raise OSError(msg)

        if self._socket_timeout is None:
            return await self._reader.readexactly(size)
        async with asyncio.timeout(self._socket_timeout):
            return await self._reader.readexactly(size)

    async def close(self) -> None:
        """Close the writer and await transport shutdown."""
        if self._closed:
            return

        self._closed = True
        if self._writer is not None:
            self._writer.close()
            await self._writer.wait_closed()
