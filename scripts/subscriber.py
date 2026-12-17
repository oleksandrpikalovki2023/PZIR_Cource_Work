"""Підписник на телеметрію IoT-пристроїв (pzir/course/<device_id>/telemetry).

Запуск:
    python subscriber.py --host 192.168.1.105
    python subscriber.py --host 127.0.0.1 --device current-17
"""
import argparse
import json
import re
import sys
from datetime import datetime, timezone

import paho.mqtt.client as mqtt

ALLOWED_METRICS = {"current_1", "current_2"}
ALLOWED_UNITS = {"A"}
ALLOWED_SOURCES = {"simulated", "modeled_adc", "sensor"}
REQUIRED_FIELDS = (
    "schema_version", "event_id", "device_id",
    "observed_at", "metric", "value", "unit", "source",
)
MAX_PAYLOAD_BYTES = 512
TOPIC_RE = re.compile(r"^pzir/course/([A-Za-z0-9_-]+)/telemetry$")


def validate(topic: str, raw: bytes) -> tuple[dict | None, str | None]:
    """Повертає (подія, None) або (None, причина відхилення)."""
    if len(raw) > MAX_PAYLOAD_BYTES:
        return None, "payload занадто великий"

    m = TOPIC_RE.match(topic)
    if not m:
        return None, f"невідома тема: {topic}"

    try:
        event = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, "некоректний JSON"
    if not isinstance(event, dict):
        return None, "payload не є JSON-об'єктом"

    missing = [f for f in REQUIRED_FIELDS if f not in event]
    if missing:
        return None, f"відсутні поля: {', '.join(missing)}"

    if event["schema_version"] != 1:
        return None, "непідтримувана schema_version"
    if event["device_id"] != m.group(1):
        return None, "device_id у темі не збігається з payload"
    if event["metric"] not in ALLOWED_METRICS:
        return None, f"невідома metric: {event['metric']}"
    if event["unit"] not in ALLOWED_UNITS:
        return None, f"невідома unit: {event['unit']}"
    if event["source"] not in ALLOWED_SOURCES:
        return None, f"невідомий source: {event['source']}"
    if not isinstance(event["event_id"], str) or not event["event_id"]:
        return None, "event_id має бути непорожнім рядком"

    value = event["value"]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None, "value не є числом"

    try:
        datetime.fromisoformat(event["observed_at"].replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None, "observed_at не є коректним часом"

    return event, None


def make_client(args) -> mqtt.Client:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id="pzir-subscriber")
    topic = f"pzir/course/{args.device}/telemetry"

    def on_connect(c, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            print(f"[!] Не вдалося підключитися: {reason_code}", file=sys.stderr)
            return
        print(f"[+] Підключено до {args.host}:{args.port}, підписка на {topic}")
        c.subscribe(topic, qos=1)

    def on_disconnect(c, userdata, flags, reason_code, properties):
        print(f"[-] Відключено ({reason_code}), очікую перепідключення...")

    def on_message(c, userdata, msg):
        received_at = datetime.now(timezone.utc).strftime("%H:%M:%S")
        text = msg.payload.decode("utf-8", errors="replace")
        event, error = validate(msg.topic, msg.payload)
        status = "OK" if not error else f"ВІДХИЛЕНО: {error}"
        print(f"[{received_at}] {msg.topic} [{status}]")
        print(text)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    return client


def main() -> None:
    p = argparse.ArgumentParser(description="MQTT-підписник телеметрії")
    p.add_argument("--host", default="127.0.0.1", help="адреса брокера")
    p.add_argument("--port", type=int, default=1883)
    p.add_argument("--device", default="+",
                   help="device_id або + для всіх пристроїв")
    args = p.parse_args()

    client = make_client(args)
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    try:
        client.connect(args.host, args.port, keepalive=30)
    except OSError as e:
        sys.exit(f"Не вдалося підключитися до {args.host}:{args.port}: {e}")

    try:
        client.loop_forever()
    except KeyboardInterrupt:
        print("\nЗупинено.")
    finally:
        client.disconnect()


if __name__ == "__main__":
    main()