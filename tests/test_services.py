import asyncio
import json
from datetime import date
from types import SimpleNamespace

import pytest

from app.services import integrations
from app.services.integrations import (
    DEMO_RECIPE,
    _mcp_payload,
    _package_mass_g,
    _receipt_multiplier,
    export_to_sparky,
    extract_receipt,
    get_tandoor_recipe,
    list_tandoor_recipes,
    lookup_openfoodfacts,
    validate_sparky,
)
from app.services.scale import EventHub, ScaleGateway
from app.services.security import decrypt_secret, encrypt_secret


class FakeResponse:
    def __init__(self, data, *, content_type="application/json"):
        self._data = data
        self.headers = {"content-type": content_type}
        self.text = data if isinstance(data, str) else json.dumps(data)
        self.raise_called = False

    def raise_for_status(self):
        self.raise_called = True

    def json(self):
        return self._data


class FakeAsyncClient:
    responses = []
    calls = []

    def __init__(self, *args, **kwargs):
        self.init_args = args
        self.init_kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self.responses.pop(0)

    async def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self.responses.pop(0)


@pytest.fixture
def fake_http(monkeypatch):
    FakeAsyncClient.responses = []
    FakeAsyncClient.calls = []
    monkeypatch.setattr(integrations.httpx, "AsyncClient", FakeAsyncClient)
    return FakeAsyncClient


def settings(**overrides):
    values = {
        "tandoor_url": None,
        "tandoor_token": None,
        "openfoodfacts_url": "https://off.example",
        "openfoodfacts_user_agent": "test-agent",
        "openai_api_key": None,
        "openai_model": "test-model",
        "openai_reasoning_effort": "low",
        "sparky_url": None,
        "mqtt_url": None,
        "mqtt_topic": "scale/state",
        "mqtt_username": None,
        "mqtt_password": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_tandoor_fallback_and_remote_requests(fake_http):
    assert asyncio.run(list_tandoor_recipes(settings())) == [DEMO_RECIPE]
    assert asyncio.run(get_tandoor_recipe(settings(), "anything")) == DEMO_RECIPE

    remote = settings(tandoor_url="https://tandoor.example/", tandoor_token="secret")
    first_response = FakeResponse(
        {
            "results": [
                {"id": 7, "name": "", "description": None, "image": "img", "servings": 3}
            ]
        }
    )
    second_response = FakeResponse({"id": 7, "name": "Suppe"})
    fake_http.responses = [first_response, second_response]

    rows = asyncio.run(list_tandoor_recipes(remote, "suppe"))
    recipe = asyncio.run(get_tandoor_recipe(remote, "7"))

    assert rows == [
        {"id": 7, "name": "Unbenanntes Rezept", "description": "", "image": "img", "servings": 3}
    ]
    assert recipe["name"] == "Suppe"
    assert fake_http.calls[0][2]["params"] == {"page_size": 30, "query": "suppe"}
    assert fake_http.calls[0][2]["headers"] == {"Authorization": "Bearer secret"}
    assert first_response.raise_called and second_response.raise_called


def test_openfoodfacts_maps_response_and_uses_cache(fake_http, monkeypatch):
    integrations._off_cache.clear()
    fake_http.responses = [
        FakeResponse(
            {
                "status": "success",
                "product": {
                    "code": "42",
                    "product_name_de": "Haferdrink",
                    "brands": "Marke",
                    "nutriments": {"energy-kcal_100g": 50},
                },
            }
        )
    ]
    monkeypatch.setattr(integrations.time, "monotonic", lambda: 100)

    first = asyncio.run(lookup_openfoodfacts(settings(), "42"))
    second = asyncio.run(lookup_openfoodfacts(settings(), "42"))

    assert first == second
    assert first["name"] == "Haferdrink"
    assert first["nutrition"]["kcal_per_100g"] == 50
    assert len(fake_http.calls) == 1


def test_openfoodfacts_missing_product_raises(fake_http):
    integrations._off_cache.clear()
    fake_http.responses = [FakeResponse({"status": "failure"})]

    with pytest.raises(LookupError, match="nicht gefunden"):
        asyncio.run(lookup_openfoodfacts(settings(), "missing"))


@pytest.mark.parametrize(
    ("text", "expected"),
    [("6 x Packung", 6), ("x 3 Packung", 3), ("ohne Multiplikator", None)],
)
def test_receipt_multiplier(text, expected):
    assert _receipt_multiplier(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Mehl 1,5 kg", (1500, False)),
        ("Nudeln 500 g", (500, False)),
        ("Milch 1 l", (1000, True)),
        ("Drink 250 ml", (250, True)),
        ("keine Menge", (None, False)),
    ],
)
def test_package_mass_parsing(text, expected):
    assert _package_mass_g(text) == expected


def test_receipt_without_openai_is_manual():
    result, status = extract_receipt(settings(), b"image", "image/jpeg")
    assert status == "manual"
    assert result["lines"] == []
    assert result["warnings"]


def test_receipt_openai_failure_falls_back(monkeypatch):
    def fail(**_kwargs):
        raise RuntimeError("offline")

    monkeypatch.setattr(integrations, "OpenAI", fail)
    result, status = extract_receipt(settings(openai_api_key="key"), b"image", "image/jpeg")
    assert status == "manual"
    assert "fehlgeschlagen" in result["warnings"][0]


def test_mcp_payload_supports_json_and_event_stream():
    assert _mcp_payload(FakeResponse({"result": 1})) == {"result": 1}
    event = FakeResponse(
        "event: message\ndata: {\"result\": 2}\n",
        content_type="text/event-stream; charset=utf-8",
    )
    assert _mcp_payload(event) == {"result": 2}


def test_sparky_validation_errors_and_export(fake_http, monkeypatch):
    with pytest.raises(RuntimeError, match="nicht konfiguriert"):
        asyncio.run(validate_sparky(settings(), "token"))
    assert asyncio.run(export_to_sparky(settings(), "token", "Essen", [])) == "skipped"

    remote = settings(sparky_url="https://sparky.example/")
    fake_http.responses = [
        FakeResponse({"result": {}}),
        FakeResponse({"result": {}}),
        FakeResponse({"result": {}}),
    ]

    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 7, 23)

    monkeypatch.setattr(integrations, "date", FixedDate)
    asyncio.run(validate_sparky(remote, "token"))
    result = asyncio.run(
        export_to_sparky(
            remote,
            "token",
            "Suppe",
            [{"grams": 200, "kcal": 100, "protein_g": 4, "carbs_g": 10, "fat_g": 2}],
        )
    )

    assert result == "sent"
    posted = [call[2]["json"] for call in fake_http.calls]
    assert posted[0]["method"] == "initialize"
    assert posted[1]["params"]["arguments"]["action"] == "create_food"
    assert posted[2]["params"]["arguments"]["action"] == "log_food"


def test_sparky_mcp_error_is_raised(fake_http):
    fake_http.responses = [FakeResponse({"error": {"message": "kaputt"}})]
    with pytest.raises(RuntimeError, match="kaputt"):
        asyncio.run(validate_sparky(settings(sparky_url="https://sparky.example"), "token"))


def test_scale_gateway_updates_monotonically_and_controls_mqtt(monkeypatch):
    clients = []

    class FakeMqttClient:
        def __init__(self, *args, **kwargs):
            clients.append(self)
            self.calls = []

        def username_pw_set(self, username, password):
            self.calls.append(("auth", username, password))

        def connect_async(self, host, port):
            self.calls.append(("connect", host, port))

        def loop_start(self):
            self.calls.append(("start",))

        def subscribe(self, topic, qos):
            self.calls.append(("subscribe", topic, qos))

        def loop_stop(self):
            self.calls.append(("stop",))

        def disconnect(self):
            self.calls.append(("disconnect",))

    monkeypatch.setattr("app.services.scale.mqtt.Client", FakeMqttClient)
    gateway = ScaleGateway(
        settings(
            mqtt_url="mqtt://broker.example:1884",
            mqtt_username="user",
            mqtt_password="pass",
        )
    )
    gateway.update(12.34, True, sequence=2)
    gateway.update(99, False, sequence=1)
    assert gateway.snapshot()["grams"] == 12.3

    gateway.start()
    client = clients[0]
    client.on_connect(client, None, None, 0, None)
    client.on_message(None, None, SimpleNamespace(payload=b'{"grams": 20, "sequence": 3}'))
    client.on_message(None, None, SimpleNamespace(payload=b"not-json"))
    gateway.stop()

    assert gateway.snapshot()["source"] == "mqtt"
    assert gateway.snapshot()["stable"] is False
    assert ("auth", "user", "pass") in client.calls
    assert ("connect", "broker.example", 1884) in client.calls
    assert ("subscribe", "scale/state", 1) in client.calls
    assert client.calls[-2:] == [("stop",), ("disconnect",)]


def test_event_hub_publish_and_unsubscribe():
    async def scenario():
        hub = EventHub()
        subscription = hub.subscribe()
        queue = await anext(subscription)
        hub.publish({"value": 1})
        assert await queue.get() == {"value": 1}
        for _ in range(queue.maxsize):
            queue.put_nowait({})
        hub.publish({"ignored": True})
        assert queue.qsize() == queue.maxsize
        await subscription.aclose()
        assert not hub.clients

    asyncio.run(scenario())


def test_secret_encryption_roundtrip_and_legacy_fallback(monkeypatch):
    monkeypatch.setattr(
        "app.services.security.get_settings",
        lambda: SimpleNamespace(
            integration_encryption_key="integration-key", session_secret="session"
        ),
    )
    encrypted = encrypt_secret("very-secret")

    assert encrypted != "very-secret"
    assert decrypt_secret(encrypted) == "very-secret"
    assert decrypt_secret(None) == ""
    assert decrypt_secret("legacy-plain-text") == "legacy-plain-text"
