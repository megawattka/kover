"""Compose v2 clients from explicit connection parameters or a MongoDB URI."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from elune import CodecOptions, UuidRepresentation

from .client import Kover
from .execution.executor import CommandExecutor
from .models.address import Address
from .models.concerns import WriteConcern
from .models.read_preference import ReadPreference
from .network.factory import ConnectionFactory
from .network.registry import PoolRegistry
from .network.uri_parser import parse_uri
from .topology import (
    DiscoveryOptions,
    ServerDiscovery,
    ServerProbe,
    ServerSelector,
    TopologyMonitor,
)

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Sequence

    from .models.credentials import AuthCredentials
    from .topology.options import MonitoringMode


async def _build_client(  # ruff: ignore[too-many-parameters]
    seeds: list[Address],
    *,
    options: DiscoveryOptions,
    write_concern: WriteConcern,
    credentials: AuthCredentials | None,
    tls: bool,
    compression: Sequence[str] | None,
    zlib_compression_level: int,
    application: dict[str, Any] | None,
    loop: asyncio.AbstractEventLoop | None,
    max_pool_size: int,
    codec_options: CodecOptions | None = None,
    socket_timeout: float | None = None,
    timeout: float | None = None,
    min_pool_size: int = 0,
    max_connecting: int = 2,
    wait_queue_timeout: float | None = None,
    max_idle_time: float | None = None,
    tls_allow_invalid_certificates: bool = False,
    tls_allow_invalid_hostnames: bool = False,
    tls_insecure: bool = False,
    tls_ca_file: str | None = None,
    tls_certificate_key_file: str | None = None,
    tls_certificate_key_file_password: str | None = None,
) -> Kover:
    compression = list(compression) if compression is not None else None
    factory = ConnectionFactory(
        credentials=credentials,
        tls=tls,
        loop=loop,
        compression=compression,
        zlib_compression_level=zlib_compression_level,
        application=application,
        codec_options=codec_options,
        socket_timeout=socket_timeout,
        tls_allow_invalid_certificates=tls_allow_invalid_certificates,
        tls_allow_invalid_hostnames=tls_allow_invalid_hostnames,
        tls_insecure=tls_insecure,
        tls_ca_file=tls_ca_file,
        tls_certificate_key_file=tls_certificate_key_file,
        tls_certificate_key_file_password=tls_certificate_key_file_password,
    )
    discovery = ServerDiscovery(
        seeds,
        options=options,
        probe=ServerProbe(factory),
    )
    pools = PoolRegistry(
        factory,
        min_pool_size=min_pool_size,
        max_connecting=max_connecting,
        wait_queue_timeout=wait_queue_timeout,
        max_pool_size=max_pool_size,
        connection_timeout=options.connect_timeout,
        max_idle_time=max_idle_time,
    )
    # Keep the composition seam usable with mocked discovery components. The
    # concrete path always installs the live SDAM monitor.
    if type(discovery) is ServerDiscovery:
        monitor = TopologyMonitor(
            seeds,
            options,
            factory,
            clear_pool=pools.clear,
        )
        selector = ServerSelector(discovery, options=options, monitor=monitor)
        executor = CommandExecutor(
            selector=selector,
            pools=pools,
            default_preference=options.read_preference,
            monitor=monitor,
            pool_is_current=pools.is_current,
            timeout=timeout,
        )
    else:
        selector = ServerSelector(discovery, options=options)
        executor = CommandExecutor(
            selector=selector,
            pools=pools,
            default_preference=options.read_preference,
            timeout=timeout,
        )
    selected = False
    try:
        await selector.select(options.read_preference)
        selected = True
    finally:
        # Also clean up if initial selection is cancelled by the caller.
        if not selected:
            await executor.close()

    return Kover(executor, write_concern=write_concern)


async def make_client(  # ruff: ignore[too-many-parameters]
    host: str = "127.0.0.1",
    port: int = 27017,
    *,
    credentials: AuthCredentials | None = None,
    loop: asyncio.AbstractEventLoop | None = None,
    compression: Sequence[str] | None = None,
    zlib_compression_level: int = -1,
    tls: bool = False,
    application: dict[str, Any] | None = None,
    w: str | int = "majority",
    replica_set: str | None = None,
    direct_connection: bool = False,
    server_selection_timeout: float = 30.0,
    connect_timeout: float | None = 10.0,
    read_preference: ReadPreference | None = None,
    local_threshold: float = 0.015,
    heartbeat_frequency: float = 10.0,
    server_monitoring_mode: MonitoringMode = "auto",
    max_pool_size: int = 100,
    min_pool_size: int = 0,
    max_connecting: int = 2,
    wait_queue_timeout: float | None = None,
    max_idle_time: float | None = None,
    socket_timeout: float | None = None,
    timeout: float | None = None,
    tls_allow_invalid_certificates: bool = False,
    tls_allow_invalid_hostnames: bool = False,
    tls_insecure: bool = False,
    tls_ca_file: str | None = None,
    tls_certificate_key_file: str | None = None,
    tls_certificate_key_file_password: str | None = None,
    write_concern: WriteConcern | None = None,
    codec_options: CodecOptions | None = None,
) -> Kover:
    """Build a client and verify initial server selection.

    Timeout and latency values are seconds. An explicit ``write_concern``
    takes precedence over ``w``. The returned client owns its executor/pools.
    ``zlib_compression_level`` ranges from -1 (zlib default) to 9.
    An explicit ``uuidRepresentation`` URI option overrides the UUID mode in
    ``codec_options``, preserving its other settings and the original object.

    Returns:
        A client ready to execute commands against the selected deployment.

    """
    return await _build_client(
        [Address(host=host, port=port)],
        options=DiscoveryOptions(
            replica_set=replica_set,
            direct_connection=direct_connection,
            server_selection_timeout=server_selection_timeout,
            connect_timeout=connect_timeout,
            read_preference=read_preference or ReadPreference(),
            local_threshold=local_threshold,
            heartbeat_frequency=heartbeat_frequency,
            server_monitoring_mode=server_monitoring_mode,
        ),
        write_concern=write_concern or WriteConcern(w=w),
        credentials=credentials,
        tls=tls,
        compression=compression,
        zlib_compression_level=zlib_compression_level,
        application=application,
        loop=loop,
        max_pool_size=max_pool_size,
        min_pool_size=min_pool_size,
        max_connecting=max_connecting,
        wait_queue_timeout=wait_queue_timeout,
        max_idle_time=max_idle_time,
        socket_timeout=socket_timeout,
        timeout=timeout,
        tls_allow_invalid_certificates=tls_allow_invalid_certificates,
        tls_allow_invalid_hostnames=tls_allow_invalid_hostnames,
        tls_insecure=tls_insecure,
        tls_ca_file=tls_ca_file,
        tls_certificate_key_file=tls_certificate_key_file,
        tls_certificate_key_file_password=tls_certificate_key_file_password,
        codec_options=codec_options,
    )


async def from_uri(
    uri: str,
    loop: asyncio.AbstractEventLoop | None = None,
    codec_options: CodecOptions | None = None,
) -> Kover:
    """Build a client from all URI seeds and verify initial server selection.

    Returns:
        A client with the URI's authentication and concern settings.

    Raises:
        ValueError: If load-balanced mode is requested; it is not supported.

    """
    parsed = await parse_uri(uri)
    values = parsed.options
    if values.get("loadBalanced", False):
        msg = "loadBalanced=true is not supported"
        raise ValueError(msg)

    raw_uuid_repr: str | None = values.get("uuidRepresentation")
    if raw_uuid_repr is not None:
        uuid_repr = {
            "standard": UuidRepresentation.STANDARD,
            "pythonLegacy": UuidRepresentation.PYTHON_LEGACY,
            "javaLegacy": UuidRepresentation.JAVA_LEGACY,
            "csharpLegacy": UuidRepresentation.CSHARP_LEGACY,
            "unspecified": UuidRepresentation.UNSPECIFIED,
        }[raw_uuid_repr]
        codec_options = (codec_options or CodecOptions()).with_options(
            uuid_representation=uuid_repr,
        )

    credentials = parsed.credentials
    if credentials is not None:
        credentials = credentials.model_copy(
            update={
                "auth_mechanism": values.get("authMechanism"),
                "auth_mechanism_properties": values.get(
                    "authMechanismProperties",
                    {},
                ),
            },
        )
    if values.get("authMechanism") not in {
        None,
        "DEFAULT",
        "SCRAM-SHA-1",
        "SCRAM-SHA-256",
        "PLAIN",
    }:
        msg = f"unsupported authMechanism: {values['authMechanism']}"
        raise ValueError(
            msg,
        )

    return await _build_client(
        [Address(host=host, port=port) for host, port in parsed.node_list],
        options=DiscoveryOptions(
            replica_set=values.get("replicaSet"),
            direct_connection=values.get("directConnection", False),
            # The URI parser normalizes timeouts and heartbeats to seconds.
            server_selection_timeout=values.get(
                "serverSelectionTimeoutMS",
                30.0,
            ),
            connect_timeout=values.get("connectTimeoutMS", 10.0) or None,
            read_preference=ReadPreference(
                mode=values.get("readPreference", "primary"),
                tag_sets=(
                    tuple(values["readPreferenceTags"])
                    if "readPreferenceTags" in values
                    else None
                ),
                max_staleness_seconds=values.get("maxStalenessSeconds", -1),
            ),
            local_threshold=values.get("localThresholdMS", 15) / 1000,
            heartbeat_frequency=values.get("heartbeatFrequencyMS", 10.0),
            server_monitoring_mode=values.get("serverMonitoringMode", "auto"),
        ),
        write_concern=WriteConcern(
            w=values.get("w", "majority"),
            j=values.get("journal"),
            wtimeout=values.get("wTimeoutMS", 0),
        ),
        credentials=credentials,
        tls=values.get("tls", False),
        compression=values.get("compressors"),
        zlib_compression_level=values.get("zlibCompressionLevel", -1),
        application=(
            {"name": values["appname"]} if "appname" in values else None
        ),
        loop=loop,
        max_pool_size=values.get("maxPoolSize", 100),
        min_pool_size=values.get("minPoolSize", 0),
        max_connecting=values.get("maxConnecting", 2),
        wait_queue_timeout=values.get("waitQueueTimeoutMS"),
        max_idle_time=values.get("maxIdleTimeMS"),
        socket_timeout=values.get("socketTimeoutMS"),
        timeout=values.get("timeoutMS"),
        tls_allow_invalid_certificates=values.get(
            "tlsAllowInvalidCertificates",
            False,
        ),
        tls_allow_invalid_hostnames=values.get(
            "tlsAllowInvalidHostnames",
            False,
        ),
        tls_insecure=values.get("tlsInsecure", False),
        tls_ca_file=values.get("tlsCAFile"),
        tls_certificate_key_file=values.get("tlsCertificateKeyFile"),
        tls_certificate_key_file_password=values.get(
            "tlsCertificateKeyFilePassword",
        ),
        codec_options=codec_options,
    )
