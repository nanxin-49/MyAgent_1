"""Launcher helpers that do not need Docker, network or a model."""
import base64
import json

from scripts.start_demo import credential_fragment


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
