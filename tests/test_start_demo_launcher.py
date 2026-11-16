"""Launcher helpers that do not need Docker, network or a model."""
import base64
import json
import socket

from scripts.start_demo import credential_fragment, next_free_port, port_in_use


def test_port_in_use_sees_a_listening_socket():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        assert port_in_use(port) is True
    assert port_in_use(port) is False


def test_next_free_port_skips_reserved_and_occupied_ports(monkeypatch):
    monkeypatch.setattr("scripts.start_demo.port_in_use", lambda port, host="127.0.0.1": port == 8000)
    # 8000 is occupied, 8001 is Chroma's host port: neither may be suggested.
    assert next_free_port(8000) == 8002


def test_credential_fragment_round_trips_and_is_url_safe():
    tokens = {"customer-1": "c1" * 20, "customer-2": "c2" * 20,
              "reviewer": "rv" * 20, "admin": "ad" * 20}
    fragment = credential_fragment(tokens)

    assert all(character.isalnum() or character in "-_" for character in fragment)
    assert "=" not in fragment                     # padding stripped
    padded = fragment + "=" * (-len(fragment) % 4)
    decoded = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    assert decoded == tokens


def test_fragment_covers_every_identity_the_page_offers():
    tokens = {"customer-1": "a", "customer-2": "b", "reviewer": "c", "admin": "d"}
    decoded = json.loads(base64.urlsafe_b64decode(
        credential_fragment(tokens) + "==").decode("utf-8"))
    assert {"customer-1", "customer-2"} <= set(decoded)
    assert {"reviewer", "admin"} <= set(decoded)
