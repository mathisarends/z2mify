"""The MQTT boundary, public API for `Z2M(transport=...)`.

`Z2M` talks to a broker through `Transport` and `Session` only, so tests and
consumers can swap the broker for `z2mify.testing.FakeZ2M` or build their own
`MqttTransport`.
"""

import ssl
from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import Self
from urllib.parse import unquote, urlsplit

import aiomqtt

from z2mify.errors import ConnectionFailed

_DEFAULT_PORTS = {"mqtt": 1883, "tcp": 1883, "mqtts": 8883, "ssl": 8883}
_TLS_SCHEMES = {"mqtts", "ssl"}


@dataclass(frozen=True)
class Message:
    topic: str
    payload: bytes
    retain: bool = False


class Session(ABC):
    """One live broker connection."""

    @abstractmethod
    async def subscribe(self, topic_filter: str) -> None:
        """Receive messages on topics matching the MQTT `topic_filter`."""

    @abstractmethod
    async def publish(
        self, topic: str, payload: bytes, *, retain: bool = False
    ) -> None:
        """Publish a message; raises `ConnectionFailed` when disconnected."""

    @abstractmethod
    def messages(self) -> AsyncIterator[Message]:
        """Yield incoming messages; raise `ConnectionFailed` when the link drops."""


class Transport(ABC):
    @abstractmethod
    def connect(self) -> AbstractAsyncContextManager[Session]:
        """Open a session; raises `ConnectionFailed` when the broker is unreachable."""


@dataclass(frozen=True)
class BrokerAddress:
    host: str
    port: int
    tls: bool = False
    username: str | None = None
    password: str | None = field(default=None, repr=False)

    @classmethod
    def parse(cls, url: str) -> Self:
        """Parse `mqtt://user:pass@host:port` or `mqtts://...` (TLS).

        Raises `ValueError` for other URLs, without quoting their credentials.
        """
        if "://" not in url:
            url = f"mqtt://{url}"
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        if scheme not in _DEFAULT_PORTS:
            raise ValueError(f"Unsupported broker URL scheme {parts.scheme!r}")
        if not parts.hostname:
            raise ValueError("The broker URL has no host")
        try:
            port = parts.port
        except ValueError:
            # An unescaped `/` or `#` ends the host early, so the original message
            # would quote a part of the password as the port.
            raise ValueError(
                "The broker URL has no valid port; percent-encode special "
                "characters in the credentials"
            ) from None
        return cls(
            host=parts.hostname,
            port=port or _DEFAULT_PORTS[scheme],
            tls=scheme in _TLS_SCHEMES,
            username=unquote(parts.username) if parts.username else None,
            password=unquote(parts.password) if parts.password else None,
        )

    def with_credentials(self, *, username: str | None, password: str | None) -> Self:
        """Replace the credentials; `None` keeps the one from the URL."""
        return replace(
            self,
            username=username if username is not None else self.username,
            password=password if password is not None else self.password,
        )


class MqttTransport(Transport):
    """Connects with aiomqtt.

    On Windows, aiomqtt 2 needs a selector event loop:
    `asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)`.
    """

    def __init__(self, address: BrokerAddress, *, client_id: str) -> None:
        self._address = address
        self._client_id = client_id

    @asynccontextmanager
    async def connect(self) -> AsyncGenerator[Session, None]:
        address = self._address
        client = aiomqtt.Client(
            address.host,
            address.port,
            username=address.username,
            password=address.password,
            identifier=self._client_id,
            tls_context=ssl.create_default_context() if address.tls else None,
        )
        try:
            async with client:
                yield _MqttSession(client)
        except aiomqtt.MqttError as error:
            raise ConnectionFailed(
                f"MQTT broker {address.host}:{address.port}: {error}"
            ) from error


class _MqttSession(Session):
    def __init__(self, client: aiomqtt.Client) -> None:
        self._client = client

    async def subscribe(self, topic_filter: str) -> None:
        try:
            await self._client.subscribe(topic_filter, qos=1)
        except aiomqtt.MqttError as error:
            raise ConnectionFailed(str(error)) from error

    async def publish(
        self, topic: str, payload: bytes, *, retain: bool = False
    ) -> None:
        try:
            await self._client.publish(topic, payload, qos=1, retain=retain)
        except aiomqtt.MqttError as error:
            raise ConnectionFailed(str(error)) from error

    async def messages(self) -> AsyncIterator[Message]:
        try:
            async for message in self._client.messages:
                yield Message(
                    topic=message.topic.value,
                    payload=_as_bytes(message.payload),
                    retain=message.retain,
                )
        except aiomqtt.MqttError as error:
            raise ConnectionFailed(str(error)) from error


def _as_bytes(payload: object) -> bytes:
    if isinstance(payload, bytes | bytearray):
        return bytes(payload)
    if payload is None:
        return b""
    return str(payload).encode()
