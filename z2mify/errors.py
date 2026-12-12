class Z2MError(Exception):
    """Base class for every error z2mify raises."""


class ConnectionFailed(Z2MError):
    """The broker could not be reached or the connection was lost."""


class NotReady(Z2MError):
    """Zigbee2MQTT did not publish its device registry within `ready_timeout`."""


class DeviceNotFound(Z2MError, LookupError):
    """No device or group matches the given name or IEEE address."""


class CapabilityNotSupported(Z2MError):
    """The device does not expose the requested capability."""


class CapabilityNotWritable(Z2MError):
    """The capability or property is read-only according to its expose."""


class CommandTimeout(Z2MError, TimeoutError):
    """The state topic did not reflect a confirmed command in time."""


class SyncTimeout(Z2MError, TimeoutError):
    """The broker did not echo the client's sync marker in time."""
