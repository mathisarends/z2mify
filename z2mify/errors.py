class Z2MError(Exception):
    pass


class ConnectionFailed(Z2MError):
    pass


class NotReady(Z2MError):
    pass


class DeviceNotFound(Z2MError, LookupError):
    pass


class CapabilityNotSupported(Z2MError):
    pass


class CapabilityNotWritable(Z2MError):
    pass


class InvalidCommand(Z2MError, ValueError):
    pass


class InvalidEventFilter(Z2MError, ValueError):
    pass


class InvalidBrokerUrl(Z2MError, ValueError):
    pass


class MalformedPayload(Z2MError, ValueError):
    pass


class CommandTimeout(Z2MError, TimeoutError):
    pass


class SyncTimeout(Z2MError, TimeoutError):
    pass
