"""Симулятор двох датчиків (source=simulated): норма, перевищення, відновлення.

    python scripts\\simulator.py
"""
import argparse
import json
import time
import uuid
from datetime import datetime, timezone

# (режим, тривалість у секундах, струм 1, струм 2)
SCENARIO = [
    ("норма", 15, 0.05, 0.05),
    ("перевищення", 40, 1.0, 0.5),
    ("відновлення", 60, 0.0, 0.0),
]
TOPIC = "pzir/course/current-17/telemetry"


def make_event(metric, value):
    return {
        "schema_version": 1, "event_id": str(uuid.uuid4()), "device_id": "current-17",
        "observed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "metric": metric, "value": value, "unit": "A", "source": "simulated",
    }


def main():
    import paho.mqtt.client as mqtt

    p = argparse.ArgumentParser(description="Симулятор телеметрії")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=1883)
    a = p.parse_args()

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="pzir-simulator")
    client.connect(a.host, a.port)
    client.loop_start()

    def send(payload):
        client.publish(TOPIC, payload, qos=1).wait_for_publish(5)

    for mode, seconds, i1, i2 in SCENARIO:
        print(f"--- {mode}: {seconds} с, I1={i1} A, I2={i2} A")
        for _ in range(seconds):
            for metric, value in (("current_1", i1), ("current_2", i2)):
                send(json.dumps(make_event(metric, value)))
            time.sleep(1)

    print("--- дубль і некоректне значення")
    event = json.dumps(make_event("current_1", 0.0))
    send(event)
    send(event)
    send(json.dumps(make_event("current_1", "abc")))

    client.loop_stop()
    client.disconnect()


if __name__ == "__main__":
    main()