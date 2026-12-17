"""Вимірює затримки на реальній платі й формує текст розділу 4.4.

    python measure_latency.py            (processor.py зупинити, плата увімкнена)
"""
import json
import queue
import statistics
import time
import uuid
from datetime import datetime, timedelta, timezone

import paho.mqtt.client as mqtt

HOST, PORT, COUNT = "127.0.0.1", 1883, 20
BASE = "pzir/course/current-17/"
FMT = "%Y-%m-%dT%H:%M:%SZ"

acks, events = queue.Queue(), []


def on_connect(c, userdata, flags, reason_code, properties):
    c.subscribe([(BASE + "ack", 1), (BASE + "telemetry", 1)])


def on_message(c, userdata, msg):
    now = time.perf_counter()
    data = json.loads(msg.payload)
    if msg.topic.endswith("/ack"):
        acks.put((now, data))
    else:
        events.append(now)


client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
client.on_connect, client.on_message = on_connect, on_message
client.connect(HOST, PORT)
client.loop_start()
time.sleep(2)


def measure(action):
    """Час від публікації команди до отримання ACK applied, мс (або None)."""
    now = datetime.now(timezone.utc)
    command_id = "lat-" + uuid.uuid4().hex[:12]
    command = {"command_id": command_id, "action": action,
               "issued_at": now.strftime(FMT),
               "expires_at": (now + timedelta(seconds=10)).strftime(FMT)}
    start = time.perf_counter()
    client.publish(BASE + "command", json.dumps(command), qos=1)
    while time.perf_counter() - start < 10:
        try:
            received, ack = acks.get(timeout=0.2)
        except queue.Empty:
            continue
        if ack.get("command_id") == command_id and ack.get("status") == "applied":
            return (received - start) * 1000
    return None


results = []
for i in range(COUNT):
    ms = measure("warning_on" if i % 2 == 0 else "warning_off")
    print(f"{i + 1:2}/{COUNT}: " + (f"{ms:.0f} мс" if ms is not None else "немає ACK"))
    if ms is not None:
        results.append(ms)
    time.sleep(1)

measure("warning_off")
client.loop_stop()
client.disconnect()

gaps = [(b - a) * 1000 for a, b in zip(events, events[1:])]
if not results or not gaps:
    raise SystemExit("Замало даних: перевірте, чи плата увімкнена й підключена.")


def row(name, values):
    return (f"{name} | {len(values)} | {min(values):.0f} мс | "
            f"{statistics.median(values):.0f} мс | {max(values):.0f} мс")


text = f"""4.4. Виміряні затримки

Затримки виміряно на комп’ютері, де працює MQTT-брокер. Тестовий скрипт
надсилав платі команди warning_on та warning_off і фіксував час від публікації
команди до отримання підтвердження applied. Одночасно вимірювався інтервал між
повідомленнями телеметрії. Результати наведено в таблиці 4.3.

Таблиця 4.3 – Виміряні затримки

Інтервал | Вимірювань | Мін. | Медіана | Макс.
{row("Публікація команди → отримання ACK", results)}
{row("Інтервал між повідомленнями телеметрії", gaps)}

Із {COUNT} надісланих команд підтверджено {len(results)}. Медіанний час повного
циклу команди становить {statistics.median(results):.0f} мс, максимальний –
{max(results):.0f} мс при строку дії команди 10 с. Виміряний час включає передавання
команди через брокер, її обробку на платі та повернення підтвердження.
"""
print("\n" + text)
with open("section_4_4.txt", "w", encoding="utf-8") as f:
    f.write(text)