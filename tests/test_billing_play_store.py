"""The Android Publisher client (#581): URLs, and how Google's answers map to errors."""
from __future__ import annotations

import pytest

from src.billing import play_store
from src.billing.play_store import InvalidPurchase, PlayClient, PlayError

BASE = ("https://androidpublisher.googleapis.com/androidpublisher/v3/applications/"
        "com.traxjourney.app/purchases/")
TOKEN = "abc/def+ghi.jkl-12345678"


class _Response:
    def __init__(self, status_code, body=None):
        self.status_code = status_code
        self._body = body

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class _Session:
    def __init__(self, response=None, error=None):
        self.response, self.error = response, error
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if self.error is not None:
            raise self.error
        return self.response


def _client(**kw):
    session = _Session(**kw)
    return PlayClient(session, "com.traxjourney.app"), session


def test_get_reads_subscriptionsv2_with_the_token_escaped():
    client, session = _client(response=_Response(200, {"subscriptionState": "X"}))
    assert client.get(TOKEN) == {"subscriptionState": "X"}
    method, url, kwargs = session.calls[0]
    assert method == "GET"
    assert url == BASE + "subscriptionsv2/tokens/abc%2Fdef%2Bghi.jkl-12345678"
    assert kwargs["timeout"] > 0


def test_acknowledge_and_cancel_post_to_the_v1_subscription():
    client, session = _client(response=_Response(204))
    client.acknowledge("traxjourney.tier_2", TOKEN)
    client.cancel("traxjourney.tier_2", TOKEN)
    assert [(m, u) for m, u, _ in session.calls] == [
        ("POST", BASE + "subscriptions/traxjourney.tier_2/tokens/"
                        "abc%2Fdef%2Bghi.jkl-12345678:acknowledge"),
        ("POST", BASE + "subscriptions/traxjourney.tier_2/tokens/"
                        "abc%2Fdef%2Bghi.jkl-12345678:cancel"),
    ]


@pytest.mark.parametrize("code", [400, 404, 410])
def test_unknown_token_is_an_invalid_purchase(code):
    client, _ = _client(response=_Response(code))
    with pytest.raises(InvalidPurchase):
        client.get(TOKEN)


@pytest.mark.parametrize("code", [401, 403, 429, 500, 503])
def test_other_refusals_are_retryable(code):
    client, _ = _client(response=_Response(code))
    with pytest.raises(PlayError) as caught:
        client.get(TOKEN)
    assert not isinstance(caught.value, InvalidPurchase)


def test_network_failure_names_only_the_token_tail():
    client, _ = _client(error=ConnectionError(f"failed for {TOKEN}"))
    with pytest.raises(PlayError) as caught:
        client.get(TOKEN)
    assert TOKEN not in str(caught.value)
    assert "12345678" in str(caught.value)


def test_answer_that_is_not_json_is_retryable():
    client, _ = _client(response=_Response(200))
    with pytest.raises(PlayError):
        client.get(TOKEN)


def test_bad_service_account_key_is_a_play_error_without_the_key(monkeypatch, caplog):
    monkeypatch.setenv("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON", '{"private_key": "SECRET"}')
    monkeypatch.setenv("GOOGLE_PLAY_PACKAGE_NAME", "com.traxjourney.app")
    play_store.set_client(None)
    with pytest.raises(PlayError) as caught:
        play_store.get_client()
    assert "SECRET" not in str(caught.value)
    assert "SECRET" not in caplog.text
