"""Спільні фікстури. Тести працюють без брокера, плати та реального часу:
обробник отримує підмінені функцію публікації й годинник."""
import json
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import processor  # noqa: E402

DEVICE = "current-17"
TOPIC = f"pzir/course/{DEVICE}/telemetry"
ACK_TOPIC = f"pzir/course/{DEVICE}/ack"
T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)


class Clock:
    """Керований годинник: now() повертає задане значення."""
    def __init__(self, start=T0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


def make_event(value=0.05, metric="current_1", at=T0, device=DEVICE,
               source="simulated", **over):
    event = {
        "schema_version": 1, "event_id": str(uuid.uuid4()), "device_id": device,
        "observed_at": processor.iso(at), "metric": metric, "value": value,
        "unit": "A", "source": source,
    }
    event.update(over)
    return event


def raw(event):
    return json.dumps(event).encode()


def make_ack(command_id, status="applied", device=DEVICE):
    return json.dumps({"command_id": command_id, "device_id": device,
                       "status": status}).encode()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def published():
    return []


@pytest.fixture
def cfg():
    # малий ліміт і мінутне вікно: сценарії перевірки займають десятки секунд
    return processor.Config(limit_ah=0.01, window_s=60)


@pytest.fixture
def store(tmp_path):
    return processor.Store(str(tmp_path / "test.db"))


@pytest.fixture
def proc(store, published, cfg, clock):
    return processor.Processor(store, lambda topic, payload: published.append((topic, payload)),
                               cfg, clock=clock)


def feed(proc, clock, seconds, value, metric="current_1", step=1):
    """Подає події щокроку step секунд; повертає результати обробки."""
    results = []
    for _ in range(0, seconds, step):
        clock.advance(step)
        results.append(proc.handle_telemetry(TOPIC, raw(make_event(value, metric, clock.now))))
    return results
