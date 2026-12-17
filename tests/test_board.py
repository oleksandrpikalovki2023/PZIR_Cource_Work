"""Тести реальної плати (ESP32) через MQTT-брокер.

Потрібні: запущений брокер, увімкнена й підключена до нього плата.
Якщо брокер недоступний або плата мовчить — тести пропускаються (skip),
тому звичайний `pytest` без обладнання не ламається.

    pytest tests/test_board.py -v
    BROKER_HOST=192.168.0.10 DEVICE_ID=current-17 pytest tests/test_board.py -v
"""
import json
import os
import queue
import re
import uuid
from datetime import datetime, timedelta, timezone

import paho.mqtt.client as mqtt
import pytest

HOST = os.environ.get("BROKER_HOST", "127.0.0.1")
PORT = int(os.environ.get("BROKER_PORT", "1883"))
DEVICE = os.environ.get("DEVICE_ID", "current-17")
TELEMETRY = f"pzir/course/{DEVICE}/telemetry"
COMMAND = f"pzir/course/{DEVICE}/command"
ACK = f"pzir/course/{DEVICE}/ack"

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
FMT = "%Y-%m-%dT%H:%M:%SZ"


class Board:
    """Клієнт, що слухає телеметрію й ACK та надсилає команди платі."""

    def __init__(self):
        self.telemetry = queue.Queue()
        self.acks = queue.Queue()
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self.client.on_connect = lambda c, u, f, rc, p: (
            c.subscribe(TELEMETRY, qos=1), c.subscribe(ACK, qos=1))
        self.client.on_message = self._on_message

    def _on_message(self, client, userdata, msg):
        try:
            data = json.loads(msg.payload)
        except ValueError:
            return
        (self.telemetry if msg.topic == TELEMETRY else self.acks).put(data)

    def start(self):
        self.client.connect(HOST, PORT, keepalive=30)
        self.client.loop_start()

    def stop(self):
        self.client.loop_stop()
        self.client.disconnect()

    def send(self, action="warning_on", command_id=None, ttl=10):
        now = datetime.now(timezone.utc)
        cmd = {
            "command_id": command_id or "test-" + uuid.uuid4().hex[:12],
            "action": action,
            "issued_at": now.strftime(FMT),
            "expires_at": (now + timedelta(seconds=ttl)).strftime(FMT),
        }
        self.client.publish(COMMAND, json.dumps(cmd), qos=1)
        return cmd

    def wait_ack(self, command_id, timeout=10):
        """Чекає ACK саме на цю команду; інші ACK ігнорує."""
        deadline = datetime.now() + timedelta(seconds=timeout)
        while datetime.now() < deadline:
            try:
                ack = self.acks.get(timeout=0.5)
            except queue.Empty:
                continue
            if ack.get("command_id") == command_id:
                return ack
        return None

    def wait_telemetry(self, timeout=30):
        try:
            return self.telemetry.get(timeout=timeout)
        except queue.Empty:
            return None


@pytest.fixture(scope="module")
def board():
    b = Board()
    try:
        b.start()
    except OSError as e:
        pytest.skip(f"брокер {HOST}:{PORT} недоступний: {e}")
    # плата має бути онлайн: або шле телеметрію, або відповідає на команду
    probe = b.send("warning_off")
    if b.wait_ack(probe["command_id"], timeout=15) is None and b.wait_telemetry(15) is None:
        b.stop()
        pytest.skip(f"плата {DEVICE} не відповідає")
    yield b
    b.send("warning_off")      # залишаємо LED вимкненим
    b.stop()


# ------------------------------------------------------------------ телеметрія
def test_board_publishes_valid_telemetry(board):
    event = board.wait_telemetry(timeout=30)
    assert event is not None, "телеметрії немає"
    assert event["schema_version"] == 1
    assert event["device_id"] == DEVICE
    assert event["metric"] == "current_1"
    assert event["unit"] == "A"
    assert event["source"] == "sensor"
    assert isinstance(event["value"], (int, float)) and not isinstance(event["value"], bool)
    assert -30 <= event["value"] <= 30, "значення поза діапазоном ACS712-30A"
    assert TS_RE.match(event["observed_at"])
    assert UUID_RE.match(event["event_id"])


def test_telemetry_timestamp_is_fresh(board):
    """Час на платі синхронізований (SNTP): розбіжність із ПК невелика."""
    event = board.wait_telemetry(timeout=30)
    assert event is not None
    observed = datetime.strptime(event["observed_at"], FMT).replace(tzinfo=timezone.utc)
    assert abs((datetime.now(timezone.utc) - observed).total_seconds()) < 30


def test_event_ids_are_unique(board):
    a, b = board.wait_telemetry(30), board.wait_telemetry(30)
    assert a is not None and b is not None
    assert a["event_id"] != b["event_id"]


# ---------------------------------------------------------------------- команди
@pytest.mark.parametrize("action", ["warning_on", "warning_off"])
def test_valid_command_is_applied(board, action):
    cmd = board.send(action)
    ack = board.wait_ack(cmd["command_id"])
    assert ack is not None, "ACK не отримано"
    assert ack["status"] == "applied"
    assert ack["device_id"] == DEVICE
    assert TS_RE.match(ack["ack_at"])


def test_duplicate_command_is_acked_but_not_reapplied(board):
    cmd = board.send("warning_on")
    first = board.wait_ack(cmd["command_id"])
    assert first and first["status"] == "applied"

    board.send("warning_on", command_id=cmd["command_id"])
    second = board.wait_ack(cmd["command_id"])
    assert second is not None, "на дубль немає повторного ACK"
    assert second["status"] == "applied"
    assert second["ack_at"] == first["ack_at"], "дубль виконано вдруге"


def test_expired_command_is_rejected(board):
    cmd = board.send("warning_on", ttl=-5)
    ack = board.wait_ack(cmd["command_id"])
    assert ack is not None
    assert ack["status"] == "rejected"


def test_unknown_action_is_rejected(board):
    cmd = board.send("self_destruct")
    ack = board.wait_ack(cmd["command_id"])
    assert ack is not None
    assert ack["status"] == "rejected"


def test_command_without_expiry_is_rejected(board):
    command_id = "test-" + uuid.uuid4().hex[:12]
    board.client.publish(COMMAND, json.dumps({"command_id": command_id, "action": "warning_on"}), qos=1)
    ack = board.wait_ack(command_id)
    assert ack is not None
    assert ack["status"] == "rejected"