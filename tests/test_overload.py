"""Наскрізний тест сценарію 2 (перевищення ліміту) на РЕАЛЬНІЙ платі.

На відміну від tests/test_processor.py тут немає підробленого годинника й
підробленої публікації. Шлях той самий, що в роботі системи:

    датчик ACS712 -> ESP32 -> MQTT-брокер -> обробник (Processor з processor.py)
        -> команда warning_on -> ESP32 вмикає GPIO2 -> ACK applied -> база даних

Тест триває стільки, скільки потрібно, щоб інтеграл РЕАЛЬНИХ показань
перевищив ліміт (десятки секунд - хвилини), тому він повільний.

Ліміт навмисно знижено (за замовчуванням 0,0002 А·год за вікно 60 с), щоб
перевищення виникло від реального струму датчика (шум або підключене
навантаження) без довгого очікування. Якщо підключити навантаження (лампа,
фен тощо), перевищення настане швидше. Задати власний ліміт:

    $env:E2E_LIMIT_AH = "0.0005"
    pytest tests\\test_overload.py -v -s

Не запускайте цей тест одночасно з processor.py: обидва видавали б команди.
Потрібні: брокер, увімкнена плата. Інакше тест пропускається (skip).
"""
import json
import os
import tempfile
import time
from datetime import datetime, timezone

import paho.mqtt.client as mqtt
import pytest

import processor

HOST = os.environ.get("BROKER_HOST", "127.0.0.1")
PORT = int(os.environ.get("BROKER_PORT", "1883"))
DEVICE = os.environ.get("DEVICE_ID", "current-17")
LIMIT_AH = float(os.environ.get("E2E_LIMIT_AH", "0.0002"))
WINDOW_S = int(os.environ.get("E2E_WINDOW_S", "60"))
TIMEOUT_S = int(os.environ.get("E2E_TIMEOUT_S", "180"))

TELEMETRY = f"pzir/course/{DEVICE}/telemetry"
ACK = f"pzir/course/{DEVICE}/ack"


def wait_for(predicate, timeout, step=0.2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


@pytest.fixture(scope="module")
def pipeline():
    cfg = processor.Config(limit_ah=LIMIT_AH, window_s=WINDOW_S)
    db = os.path.join(tempfile.mkdtemp(), "e2e.db")
    seen = {"telemetry": 0, "last_value": None}

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="pzir-e2e-test")

    def publish(topic, payload):
        info = client.publish(topic, json.dumps(payload), qos=1)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise ConnectionError(mqtt.error_string(info.rc))

    proc = processor.Processor(processor.Store(db), publish, cfg)   # реальний годинник

    def on_connect(c, userdata, flags, reason_code, properties):
        c.subscribe([(TELEMETRY, 1), (ACK, 1)])

    def on_message(c, userdata, msg):
        if msg.topic == TELEMETRY:
            seen["telemetry"] += 1
            try:
                seen["last_value"] = json.loads(msg.payload).get("value")
            except ValueError:
                pass
            proc.handle_telemetry(msg.topic, msg.payload)
        elif msg.topic == ACK:
            proc.handle_ack(msg.topic, msg.payload)

    client.on_connect = on_connect
    client.on_message = on_message
    try:
        client.connect(HOST, PORT, keepalive=30)
    except OSError as e:
        pytest.skip(f"брокер {HOST}:{PORT} недоступний: {e}")
    client.loop_start()

    if not wait_for(lambda: seen["telemetry"] > 0, timeout=30):
        client.loop_stop()
        pytest.skip(f"плата {DEVICE} не надсилає телеметрію")

    # відомий початковий стан: LED вимкнено
    off_id = proc.issue_command(DEVICE, "warning_off")
    wait_for(lambda: proc.store.get_command(off_id)["status"] == "applied", timeout=15)
    proc.store.set_alarm(DEVICE, False, processor.iso(datetime.now(timezone.utc)))

    yield proc, seen

    off_id = proc.issue_command(DEVICE, "warning_off")          # залишаємо LED вимкненим
    wait_for(lambda: proc.store.get_command(off_id)["status"] == "applied", timeout=15)
    client.loop_stop()
    client.disconnect()


def warning_on_commands(proc):
    with proc.store.lock:
        rows = proc.store.conn.execute(
            "SELECT command_id FROM commands WHERE action='warning_on'").fetchall()
    return [r[0] for r in rows]


def test_real_overload_turns_warning_on(pipeline):
    proc, seen = pipeline
    started = time.monotonic()

    triggered = wait_for(lambda: proc.store.get_alarm(DEVICE) is True, timeout=TIMEOUT_S)
    elapsed = time.monotonic() - started
    assert triggered, (
        f"за {TIMEOUT_S} с інтеграл не перевищив ліміт {LIMIT_AH} А·год "
        f"(останнє значення {seen['last_value']} А). Підключіть навантаження "
        f"або збільшіть E2E_TIMEOUT_S / зменшіть E2E_LIMIT_AH.")

    ids = warning_on_commands(proc)
    assert len(ids) == 1, f"очікувалась одна команда warning_on, отримано {len(ids)}"

    cmd_id = ids[0]
    assert wait_for(lambda: proc.store.get_command(cmd_id)["status"] == "applied", timeout=15), \
        f"ACK applied не отримано, статус: {proc.store.get_command(cmd_id)['status']}"

    cmd = proc.store.get_command(cmd_id)
    latency = (processor.parse_ts(cmd["ack_at"]) - processor.parse_ts(cmd["issued_at"])).total_seconds()
    assert latency <= 10, f"ACK надійшов за {latency:.0f} с (строк дії команди 10 с)"

    print(f"\n[e2e] подій отримано: {seen['telemetry']}, "
          f"перевищення ліміту {LIMIT_AH} А·год через {elapsed:.0f} с, "
          f"команда {cmd_id}: {cmd['status']}, ACK через {latency:.0f} с, "
          f"останнє значення {seen['last_value']} А")
    print("[e2e] Подивіться на плату: світлодіод на GPIO2 має горіти.")
    time.sleep(5)       # щоб можна було зробити фото світлодіода