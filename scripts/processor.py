"""Обробник телеметрії (варіант 17: енергоспоживання макета).

Підписується на телеметрію й ACK, перевіряє контракт, пише події в SQLite
(дедуплікація за event_id), рахує інтеграл струму за ковзне вікно (А·год),
за правилом з гістерезисом видає команду warning_on / warning_off і
відстежує її стан: created -> sent -> applied | expired.

Запуск:
    python processor.py --host 192.168.0.102
    python processor.py --host 192.168.0.102 --limit-ah 0.5 --db telemetry.db
"""
import argparse
import json
import logging
import math
import re
import sqlite3
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

log = logging.getLogger("processor")

# ---------------------------------------------------------------- контракт
ALLOWED_METRICS = {"current_1", "current_2"}
ALLOWED_UNITS = {"A"}
ALLOWED_SOURCES = {"simulated", "modeled_adc", "sensor"}
REQUIRED_FIELDS = (
    "schema_version", "event_id", "device_id",
    "observed_at", "metric", "value", "unit", "source",
)
MAX_PAYLOAD_BYTES = 512
TELEMETRY_RE = re.compile(r"^pzir/course/([A-Za-z0-9_-]+)/telemetry$")
ACK_RE = re.compile(r"^pzir/course/([A-Za-z0-9_-]+)/ack$")
ACK_STATUSES = {"applied", "rejected"}


@dataclass
class Config:
    limit_ah: float = 1.0        # поріг інтеграла за вікно, А·год
    hysteresis: float = 0.9      # скасування, коли інтеграл < limit * hysteresis
    window_s: int = 3600         # ковзне вікно інтегрування
    max_gap_s: int = 60          # проміжки між подіями довші за це не інтегруються
    command_ttl_s: int = 10      # час життя команди
    max_age_s: int = 600         # старіші події відхиляються
    max_future_s: int = 60       # події «з майбутнього» відхиляються
    max_abs_current: float = 30  # фізично можливий діапазон, А


# ---------------------------------------------------------------- час
def parse_ts(text: str) -> datetime:
    """RFC 3339 з часовою зоною -> aware datetime у UTC."""
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("немає часової зони")
    return dt.astimezone(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- чиста логіка
def validate_event(topic: str, raw: bytes, cfg: Config, now: datetime):
    """Повертає (подія, None) або (None, причина відхилення)."""
    if len(raw) > MAX_PAYLOAD_BYTES:
        return None, "payload занадто великий"
    m = TELEMETRY_RE.match(topic)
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
    if not math.isfinite(value):
        return None, "value не є скінченним числом"
    if abs(value) > cfg.max_abs_current:
        return None, f"value поза діапазоном (±{cfg.max_abs_current} A)"

    try:
        observed = parse_ts(event["observed_at"])
    except (ValueError, AttributeError):
        return None, "observed_at не є коректним часом із зоною"
    age = (now - observed).total_seconds()
    if age > cfg.max_age_s:
        return None, f"прострочена подія ({int(age)} с)"
    if age < -cfg.max_future_s:
        return None, "час події у майбутньому"

    event["_observed"] = observed
    return event, None


def integrate_ah(points, max_gap_s: float) -> float:
    """Інтеграл |I| методом трапецій за (datetime, A), результат у А·год.

    Проміжки довші за max_gap_s не інтегруються (пропуск не є «нормою»).
    """
    pts = sorted(points, key=lambda p: p[0])
    total_as = 0.0
    for (t0, i0), (t1, i1) in zip(pts, pts[1:]):
        dt = (t1 - t0).total_seconds()
        if dt <= 0 or dt > max_gap_s:
            continue
        total_as += (abs(i0) + abs(i1)) / 2 * dt
    return total_as / 3600.0


def decide(alarm_on: bool, integral_ah: float, limit_ah: float, hysteresis: float):
    """Строге перевищення вмикає; нижче limit*hysteresis вимикає."""
    if not alarm_on and integral_ah > limit_ah:
        return "warning_on"
    if alarm_on and integral_ah < limit_ah * hysteresis:
        return "warning_off"
    return None


# ---------------------------------------------------------------- сховище
SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    event_id    TEXT PRIMARY KEY,
    device_id   TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    received_at TEXT NOT NULL,
    metric      TEXT NOT NULL,
    value       REAL NOT NULL,
    unit        TEXT NOT NULL,
    source      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_device_time ON events(device_id, observed_at);
CREATE TABLE IF NOT EXISTS commands (
    command_id TEXT PRIMARY KEY,
    device_id  TEXT NOT NULL,
    action     TEXT NOT NULL,
    status     TEXT NOT NULL,
    issued_at  TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    ack_at     TEXT
);
CREATE TABLE IF NOT EXISTS device_state (
    device_id  TEXT PRIMARY KEY,
    alarm      INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);
"""


class Store:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    def insert_event_once(self, ev: dict, received_at: str) -> bool:
        with self.lock:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?,?,?)",
                (ev["event_id"], ev["device_id"], iso(ev["_observed"]),
                 received_at, ev["metric"], float(ev["value"]),
                 ev["unit"], ev["source"]))
            self.conn.commit()
            return cur.rowcount == 1

    def latest_observed(self, device_id: str):
        with self.lock:
            row = self.conn.execute(
                "SELECT MAX(observed_at) FROM events WHERE device_id=?",
                (device_id,)).fetchone()
        return parse_ts(row[0]) if row and row[0] else None

    def window_points(self, device_id: str, metric: str,
                      start: datetime, end: datetime):
        with self.lock:
            rows = self.conn.execute(
                "SELECT observed_at, value FROM events "
                "WHERE device_id=? AND metric=? "
                "AND observed_at>=? AND observed_at<=? "
                "ORDER BY observed_at", (device_id, metric, iso(start), iso(end))).fetchall()
        return [(parse_ts(t), v) for t, v in rows]

    def get_alarm(self, device_id: str) -> bool:
        with self.lock:
            row = self.conn.execute(
                "SELECT alarm FROM device_state WHERE device_id=?",
                (device_id,)).fetchone()
        return bool(row[0]) if row else False

    def set_alarm(self, device_id: str, alarm: bool, ts: str) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT INTO device_state VALUES (?,?,?) "
                "ON CONFLICT(device_id) DO UPDATE SET alarm=excluded.alarm, "
                "updated_at=excluded.updated_at", (device_id, int(alarm), ts))
            self.conn.commit()

    def save_command(self, device_id: str, cmd: dict, status: str) -> None:
        with self.lock:
            self.conn.execute(
                "INSERT INTO commands (command_id, device_id, action, status, "
                "issued_at, expires_at) VALUES (?,?,?,?,?,?)",
                (cmd["command_id"], device_id, cmd["action"], status,
                 cmd["issued_at"], cmd["expires_at"]))
            self.conn.commit()

    def get_command(self, command_id: str):
        with self.lock:
            row = self.conn.execute(
                "SELECT command_id, device_id, action, status, issued_at, "
                "expires_at, ack_at FROM commands WHERE command_id=?",
                (command_id,)).fetchone()
        if not row:
            return None
        keys = ("command_id", "device_id", "action", "status",
                "issued_at", "expires_at", "ack_at")
        return dict(zip(keys, row))

    def set_command_status(self, command_id: str, status: str, ack_at=None) -> None:
        with self.lock:
            self.conn.execute(
                "UPDATE commands SET status=?, ack_at=COALESCE(?, ack_at) "
                "WHERE command_id=?", (status, ack_at, command_id))
            self.conn.commit()

    def commands_with_status(self, status: str):
        with self.lock:
            rows = self.conn.execute(
                "SELECT command_id, device_id, action, issued_at, expires_at "
                "FROM commands WHERE status=?", (status,)).fetchall()
        return [dict(zip(("command_id", "device_id", "action",
                          "issued_at", "expires_at"), r)) for r in rows]


# ---------------------------------------------------------------- обробник
class Processor:
    def __init__(self, store: Store, publish, cfg: Config, clock=None):
        self.store = store
        self.publish = publish            # publish(topic, dict) -> None, кидає виняток при збої
        self.cfg = cfg
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    # --- телеметрія
    def handle_telemetry(self, topic: str, raw: bytes) -> str:
        now = self.clock()
        event, error = validate_event(topic, raw, self.cfg, now)
        if error:
            log.warning("ВІДХИЛЕНО (%s): %r", error, raw)
            return f"rejected: {error}"

        if not self.store.insert_event_once(event, iso(now)):
            log.info("дубль event_id=%s проігноровано", event["event_id"][:8])
            return "duplicate"

        dev = event["device_id"]
        latest = self.store.latest_observed(dev)
        start = latest - timedelta(seconds=self.cfg.window_s)
        # кожен датчик інтегрується окремо, потім результати додаються
        integral = sum(
            integrate_ah(self.store.window_points(dev, metric, start, latest),
                         self.cfg.max_gap_s)
            for metric in sorted(ALLOWED_METRICS))
        log.info("%s %s=%.3f A  інтеграл за %d с = %.4f А·год (поріг %.4f)",
                 dev, event["metric"], event["value"], self.cfg.window_s, integral, self.cfg.limit_ah)

        alarm = self.store.get_alarm(dev)
        action = decide(alarm, integral, self.cfg.limit_ah, self.cfg.hysteresis)
        if not action:
            return "stored"

        self.store.set_alarm(dev, action == "warning_on", iso(now))
        cmd_id = self.issue_command(dev, action)
        return f"stored+{action}:{cmd_id}"

    # --- команди
    def issue_command(self, device_id: str, action: str) -> str:
        now = self.clock()
        cmd = {
            "command_id": "cmd-" + uuid.uuid4().hex[:12],
            "action": action,
            "issued_at": iso(now),
            "expires_at": iso(now + timedelta(seconds=self.cfg.command_ttl_s)),
        }
        self.store.save_command(device_id, cmd, "created")   # спочатку фіксуємо
        self._send(device_id, cmd)
        return cmd["command_id"]

    def _send(self, device_id: str, cmd: dict) -> None:
        try:
            self.publish(f"pzir/course/{device_id}/command", cmd)
        except Exception as e:                              # лишається 'created'
            log.error("не вдалося опублікувати %s: %s (буде повтор)",
                      cmd["command_id"], e)
            return
        self.store.set_command_status(cmd["command_id"], "sent")
        log.info("команда %s %s -> %s (діє до %s)", cmd["command_id"],
                 cmd["action"], device_id, cmd["expires_at"])

    def recover(self) -> None:
        """Після перезапуску/відновлення зв'язку: догнати незавершені команди."""
        now = self.clock()
        for c in self.store.commands_with_status("created"):
            if parse_ts(c["expires_at"]) <= now:
                self.store.set_command_status(c["command_id"], "expired")
                log.warning("команда %s прострочена до відправки", c["command_id"])
            else:
                self._send(c["device_id"], {k: c[k] for k in
                           ("command_id", "action", "issued_at", "expires_at")})

    def sweep(self) -> int:
        """Позначає команди без ACK до дедлайну як expired (стан «невідомо»)."""
        now = self.clock()
        n = 0
        for c in self.store.commands_with_status("sent"):
            if parse_ts(c["expires_at"]) <= now:
                self.store.set_command_status(c["command_id"], "expired")
                log.warning("немає ACK на %s (%s): стан пристрою НЕВІДОМИЙ",
                            c["command_id"], c["device_id"])
                n += 1
        return n

    # --- ACK
    def handle_ack(self, topic: str, raw: bytes) -> str:
        m = ACK_RE.match(topic)
        if not m:
            return "rejected: невідома тема"
        if len(raw) > MAX_PAYLOAD_BYTES:
            return "rejected: payload занадто великий"
        try:
            ack = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            log.warning("ACK: некоректний JSON %r", raw)
            return "rejected: некоректний JSON"
        if (not isinstance(ack, dict) or not isinstance(ack.get("command_id"), str)
                or ack.get("device_id") != m.group(1)
                or ack.get("status") not in ACK_STATUSES):
            log.warning("ACK відхилено: %r", raw)
            return "rejected: невірний ACK"

        cmd = self.store.get_command(ack["command_id"])
        if not cmd or cmd["device_id"] != ack["device_id"]:
            log.warning("ACK на невідому команду %s", ack["command_id"])
            return "rejected: невідомий command_id"
        if cmd["status"] == "applied":
            return "duplicate"

        ack_at = iso(self.clock())
        if ack["status"] == "applied":
            self.store.set_command_status(cmd["command_id"], "applied", ack_at)
            note = " (після дедлайну)" if cmd["status"] == "expired" else ""
            log.info("ACK %s: applied%s", cmd["command_id"], note)
            return "applied"
        self.store.set_command_status(cmd["command_id"], "rejected", ack_at)
        log.warning("пристрій відхилив команду %s", cmd["command_id"])
        return "rejected_by_device"


# ---------------------------------------------------------------- MQTT
def main() -> None:
    import paho.mqtt.client as mqtt

    p = argparse.ArgumentParser(description="Обробник телеметрії (варіант 17)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=1883)
    p.add_argument("--db", default="telemetry.db")
    p.add_argument("--limit-ah", type=float, default=Config.limit_ah)
    p.add_argument("--window-s", type=int, default=Config.window_s)
    p.add_argument("--max-gap-s", type=int, default=Config.max_gap_s)
    p.add_argument("--ttl-s", type=int, default=Config.command_ttl_s)
    p.add_argument("--max-age-s", type=int, default=Config.max_age_s)
    args = p.parse_args()

    cfg = Config(limit_ah=args.limit_ah, window_s=args.window_s,
                 max_gap_s=args.max_gap_s, command_ttl_s=args.ttl_s,
                 max_age_s=args.max_age_s)
    logging.basicConfig(level=logging.INFO, datefmt="%H:%M:%S",
                        format="%(asctime)s %(levelname)s %(message)s")

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id="pzir-processor", clean_session=False)

    def publish(topic, payload):
        info = client.publish(topic, json.dumps(payload), qos=1)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise ConnectionError(mqtt.error_string(info.rc))

    proc = Processor(Store(args.db), publish, cfg)

    def on_connect(c, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            log.error("не вдалося підключитися: %s", reason_code)
            return
        log.info("підключено до %s:%d", args.host, args.port)
        c.subscribe([("pzir/course/+/telemetry", 1), ("pzir/course/+/ack", 1)])
        proc.recover()

    def on_message(c, userdata, msg):
        try:
            if msg.topic.endswith("/telemetry"):
                proc.handle_telemetry(msg.topic, msg.payload)
            elif msg.topic.endswith("/ack"):
                proc.handle_ack(msg.topic, msg.payload)
        except Exception:
            log.exception("помилка обробки повідомлення з %s", msg.topic)

    client.on_connect = on_connect
    client.on_message = on_message
    client.on_disconnect = lambda c, u, f, rc, p: log.warning("відключено: %s", rc)
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    client.connect_async(args.host, args.port, keepalive=30)
    client.loop_start()

    try:
        while True:
            time.sleep(1)
            proc.sweep()
    except KeyboardInterrupt:
        print("\nЗупинено.")
    finally:
        client.loop_stop()
        client.disconnect()


if __name__ == "__main__":
    main()