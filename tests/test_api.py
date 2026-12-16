"""Тести HTTP API (scripts/Api.py): стани попередження, маршрути, режим «лише читання»."""
import json
import sqlite3
import threading
import urllib.error
import urllib.request

import pytest

import Api
import processor
from conftest import DEVICE, T0, TOPIC, feed, make_ack, make_event, raw


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "api.db")


@pytest.fixture
def api_proc(db, clock, cfg, published):
    return processor.Processor(processor.Store(db), lambda t, p: published.append((t, p)), cfg, clock=clock)


def last_command_id(published):
    return published[-1][1]["command_id"]


# ------------------------------------------------------------ стан попередження
def test_state_without_commands_is_unknown(api_proc, db):
    assert Api.state(db, DEVICE) == {"warning": "unknown", "last_command": None}


def test_state_on_after_ack(api_proc, db, clock, published):
    feed(api_proc, clock, 60, 1.0)
    assert Api.state(db, DEVICE)["warning"] == "pending"            # команда надіслана, ACK ще немає
    api_proc.handle_ack(f"pzir/course/{DEVICE}/ack", make_ack(last_command_id(published)))
    state = Api.state(db, DEVICE)
    assert state["warning"] == "on" and state["last_command"]["action"] == "warning_on"


def test_state_off_after_second_ack(api_proc, db, clock, published):
    feed(api_proc, clock, 60, 1.0)
    api_proc.handle_ack(f"pzir/course/{DEVICE}/ack", make_ack(last_command_id(published)))
    feed(api_proc, clock, 180, 0.0)
    assert Api.state(db, DEVICE)["warning"] == "pending"
    api_proc.handle_ack(f"pzir/course/{DEVICE}/ack", make_ack(last_command_id(published)))
    assert Api.state(db, DEVICE)["warning"] == "off"


def test_state_unknown_when_ack_missing(api_proc, db, clock, published):
    feed(api_proc, clock, 60, 1.0)
    clock.advance(11)
    api_proc.sweep()
    assert Api.state(db, DEVICE)["warning"] == "unknown"


def test_state_unknown_when_device_rejected(api_proc, db, clock, published):
    feed(api_proc, clock, 60, 1.0)
    api_proc.handle_ack(f"pzir/course/{DEVICE}/ack", make_ack(last_command_id(published), "rejected"))
    assert Api.state(db, DEVICE)["warning"] == "unknown"


# ------------------------------------------------------------ дані
def test_latest_is_none_without_events(api_proc, db):
    assert Api.latest(db, DEVICE) is None


def test_latest_returns_last_event_of_each_sensor(api_proc, db, clock):
    feed(api_proc, clock, 5, 0.1, metric="current_1")
    clock.now = T0
    feed(api_proc, clock, 3, 0.2, metric="current_2")
    result = Api.latest(db, DEVICE)
    assert set(result) == {"current_1", "current_2"}
    assert result["current_1"]["value"] == 0.1 and result["current_2"]["value"] == 0.2


def test_events_are_chronological_and_limited(api_proc, db, clock):
    feed(api_proc, clock, 10, 0.1)
    rows = Api.events(db, DEVICE, 4)
    assert len(rows) == 4
    times = [r["observed_at"] for r in rows]
    assert times == sorted(times) and times[-1] == processor.iso(clock.now)


def test_data_of_other_device_is_not_returned(api_proc, db, clock):
    api_proc.handle_telemetry("pzir/course/other-dev/telemetry",
                              raw(make_event(1.0, at=clock.now, device="other-dev")))
    assert Api.latest(db, DEVICE) is None and Api.events(db, DEVICE, 10) == []


# ------------------------------------------------------------ маршрути
@pytest.mark.parametrize("target, status", [
    (f"/api/devices/{DEVICE}/state", 200),
    (f"/api/devices/{DEVICE}/latest", 200),
    (f"/api/devices/{DEVICE}/events", 200),
    (f"/api/devices/{DEVICE}/events?limit=1", 200),
    (f"/api/devices/{DEVICE}/events?limit=100", 200),
    (f"/api/devices/{DEVICE}/events?limit=0", 400),
    (f"/api/devices/{DEVICE}/events?limit=101", 400),
    (f"/api/devices/{DEVICE}/events?limit=abc", 400),
    (f"/api/devices/{DEVICE}/unknown", 404),
    ("/api/devices/bad id/state", 404),
    ("/api/devices/a%2Fb/state", 404),
    ("/api/devices/" + "x" * 32 + "/state", 404),
    ("/other", 404),
])
def test_route_status_codes(api_proc, db, target, status):
    assert Api.route(db, target)[0] == status


def test_database_is_opened_read_only(api_proc, db):
    with pytest.raises(sqlite3.OperationalError):
        Api.query(db, "INSERT INTO device_state VALUES ('x', 1, 'now')")


def test_http_server_end_to_end(api_proc, db, clock, published):
    feed(api_proc, clock, 60, 1.0)
    api_proc.handle_ack(f"pzir/course/{DEVICE}/ack", make_ack(last_command_id(published)))
    server = Api.make_server(db, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/") as r:
            assert r.status == 200 and "text/html" in r.headers["Content-Type"]
            assert "Попередження" in r.read().decode()
        with urllib.request.urlopen(f"{base}/api/devices/{DEVICE}/state") as r:
            assert json.loads(r.read())["warning"] == "on"
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(f"{base}/api/devices/{DEVICE}/events?limit=0")
        assert err.value.code == 400
    finally:
        server.shutdown()
        server.server_close()


def test_page_has_no_innerhtml_injection():
    assert "innerHTML" not in Api.PAGE and "textContent" in Api.PAGE
