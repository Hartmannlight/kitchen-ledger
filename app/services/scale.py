from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from urllib.parse import urlparse

import paho.mqtt.client as mqtt

from app.config import Settings


@dataclass
class ScaleState:
    grams: float = 0
    stable: bool = True
    connected: bool = False
    source: str = "simulator"
    sequence: int = 0
    updated_at: str = ""


class ScaleGateway:
    """Thread-safe scale state; MQTT messages and the demo simulator share one contract."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._state = ScaleState(updated_at=datetime.now(timezone.utc).isoformat())
        self._lock = threading.Lock()
        self._client: mqtt.Client | None = None

    def snapshot(self) -> dict:
        with self._lock:
            return asdict(self._state)

    def update(self, grams: float, stable: bool, source: str = "simulator", sequence: int | None = None):
        with self._lock:
            if sequence is not None and sequence <= self._state.sequence:
                return
            self._state = ScaleState(
                grams=round(float(grams), 1),
                stable=bool(stable),
                connected=True,
                source=source,
                sequence=sequence if sequence is not None else self._state.sequence + 1,
                updated_at=datetime.now(timezone.utc).isoformat(),
            )

    def start(self):
        if not self.settings.mqtt_url:
            return
        parsed = urlparse(self.settings.mqtt_url)
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="kitchen-ledger")
        if self.settings.mqtt_username:
            client.username_pw_set(self.settings.mqtt_username, self.settings.mqtt_password)

        def on_connect(client, _userdata, _flags, reason_code, _properties):
            if reason_code == 0:
                client.subscribe(self.settings.mqtt_topic, qos=1)

        def on_message(_client, _userdata, message):
            try:
                data = json.loads(message.payload.decode("utf-8"))
                self.update(data["grams"], data.get("stable", False), "mqtt", data.get("sequence"))
            except (ValueError, KeyError, TypeError, json.JSONDecodeError):
                return

        client.on_connect = on_connect
        client.on_message = on_message
        client.connect_async(parsed.hostname or "localhost", parsed.port or 1883)
        client.loop_start()
        self._client = client

    def stop(self):
        if self._client:
            self._client.loop_stop()
            self._client.disconnect()


class EventHub:
    def __init__(self):
        self.clients: set[asyncio.Queue] = set()

    async def subscribe(self):
        queue: asyncio.Queue = asyncio.Queue(maxsize=20)
        self.clients.add(queue)
        try:
            yield queue
        finally:
            self.clients.discard(queue)

    def publish(self, event: dict):
        for queue in list(self.clients):
            if not queue.full():
                queue.put_nowait(event)
