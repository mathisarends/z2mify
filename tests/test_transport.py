import pytest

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


@pytest.mark.parametrize("url", ["http://broker", "mqtt://", "mqtt://:1883"])
def test_rejects_unusable_urls(url: str) -> None:
    with pytest.raises(ValueError):
        BrokerAddress.parse(url)
