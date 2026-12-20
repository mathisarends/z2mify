import pytest

from z2mify import InvalidBrokerUrl
from z2mify.transport import BrokerAddress


def test_parses_plain_urls_with_default_ports() -> None:
    assert BrokerAddress.parse("mqtt://homeserver") == BrokerAddress(
        host="homeserver", port=1883
    )
    assert BrokerAddress.parse("homeserver:1884").port == 1884


def test_parses_tls_and_credentials() -> None:
    address = BrokerAddress.parse("mqtts://us%40er:p%3Ass@broker.local")

    assert address == BrokerAddress(
        host="broker.local", port=8883, tls=True, username="us@er", password="p:ss"
    )


def test_given_credentials_override_those_of_the_url() -> None:
    address = BrokerAddress.parse("mqtts://user:old@broker")

    assert address.with_credentials(username=None, password="new") == BrokerAddress(
        host="broker", port=8883, tls=True, username="user", password="new"
    )
    assert address.with_credentials(username=None, password=None) == address


@pytest.mark.parametrize("url", ["http://broker", "mqtt://", "mqtt://:1883"])
def test_rejects_unusable_urls(url: str) -> None:
    with pytest.raises(InvalidBrokerUrl):
        BrokerAddress.parse(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://user:s3cret@broker",
        "mqtt://user:s3cret@",
        "mqtt://user:s3cret@broker:port",
        "mqtt://user:s3cret#1@broker",
    ],
)
def test_errors_do_not_quote_credentials(url: str) -> None:
    with pytest.raises(InvalidBrokerUrl) as raised:
        BrokerAddress.parse(url)

    assert "s3cret" not in str(raised.value)
    assert raised.value.__suppress_context__ or raised.value.__context__ is None


def test_repr_hides_the_password() -> None:
    address = BrokerAddress.parse("mqtt://user:s3cret@broker")

    assert "s3cret" not in repr(address)
    assert address.password == "s3cret"
