"""Тести обробника (scripts/processor.py): перевірка подій, дедуплікація,
інтеграл, правило з гістерезисом, життєвий цикл команди, відновлення."""
import copy
import json
import logging
import math
import logging
from datetime import timedelta

import pytest

import processor
from conftest import ACK_TOPIC, DEVICE, T0, TOPIC, feed, make_ack, make_event, raw


# ------------------------------------------------------------ перевірка події
log = logging.getLogger("tests")


def reject_reason(event_or_raw, cfg, clock, topic=TOPIC, what=None):
    """Повертає причину відмови. Якщо вказано what, друкує в журнал: що подали -> чому відхилено."""
    data = event_or_raw if isinstance(event_or_raw, bytes) else raw(event_or_raw)
    event, error = processor.validate_event(topic, data, cfg, clock.now)
    assert event is None
    if what:
        log.info("ВІДХИЛЕНО | подано: %s | причина: %s", what, error)
    return error


def test_valid_event_is_accepted(cfg, clock):
    event, error = processor.validate_event(TOPIC, raw(make_event(0.5, at=clock.now)), cfg, clock.now)
    assert error is None and event["value"] == 0.5


@pytest.mark.parametrize("mutate, fragment", [
    (lambda e: e.pop("event_id"), "відсутні поля"),
    (lambda e: e.update(schema_version=2), "schema_version"),
    (lambda e: e.update(device_id="other-dev"), "device_id"),
    (lambda e: e.update(metric="power"), "metric"),
    (lambda e: e.update(unit="mA"), "unit"),
    (lambda e: e.update(source="manual"), "source"),
    (lambda e: e.update(event_id=""), "event_id"),
    (lambda e: e.update(event_id=123), "event_id"),
    (lambda e: e.update(value="abc"), "не є числом"),
    (lambda e: e.update(value=True), "не є числом"),
    (lambda e: e.update(value=None), "не є числом"),
    (lambda e: e.update(value=30.01), "поза діапазоном"),
    (lambda e: e.update(value=-31), "поза діапазоном"),
    (lambda e: e.update(observed_at="2026-12-01T12:00:00"), "часом із зоною"),
    (lambda e: e.update(observed_at="вчора"), "часом із зоною"),
    (lambda e: e.update(observed_at=12345), "часом із зоною"),
])
def test_invalid_field_is_rejected(mutate, fragment, cfg, clock):
    event = make_event(at=clock.now)
    before = copy.deepcopy(event)
    mutate(event)
    changed = {k: event.get(k, "<видалено>") for k in set(before) | set(event)
               if before.get(k, "<немає>") != event.get(k, "<видалено>")}
    assert fragment in reject_reason(event, cfg, clock, what=f"змінено {changed}")


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_value_is_rejected(value, cfg, clock):
    text = raw(make_event(at=clock.now)).decode().replace('"value": 0.05', f'"value": {value}')
    assert "скінченним" in reject_reason(text.encode(), cfg, clock, what=f"value = {value}")


@pytest.mark.parametrize("payload, fragment", [
    (b"not json", "JSON"),
    (b"\xff\xfe", "JSON"),
    (b"[1, 2, 3]", "JSON-об'єкт"),
    (b"x" * 513, "великий"),
])
def test_malformed_payload_is_rejected(payload, fragment, cfg, clock):
    shown = repr(payload) if len(payload) < 20 else f"{payload[:12]!r}... ({len(payload)} байт)"
    assert fragment in reject_reason(payload, cfg, clock, what=shown)


def test_wrong_topic_is_rejected(cfg, clock):
    assert "тема" in reject_reason(make_event(at=clock.now), cfg, clock, topic="pzir/course/x/other",
                                   what="тема pzir/course/x/other замість pzir/course/current-17/telemetry")


def test_event_age_boundaries(cfg, clock):
    ok_old = make_event(at=clock.now - timedelta(seconds=cfg.max_age_s))
    too_old = make_event(at=clock.now - timedelta(seconds=cfg.max_age_s + 1))
    ok_future = make_event(at=clock.now + timedelta(seconds=cfg.max_future_s))
    too_future = make_event(at=clock.now + timedelta(seconds=cfg.max_future_s + 1))
    assert processor.validate_event(TOPIC, raw(ok_old), cfg, clock.now)[1] is None
    assert processor.validate_event(TOPIC, raw(ok_future), cfg, clock.now)[1] is None
    assert "прострочена" in reject_reason(too_old, cfg, clock, what=f"подія старша на {cfg.max_age_s + 1} с (межа {cfg.max_age_s} с)")
    assert "майбутньому" in reject_reason(too_future, cfg, clock, what=f"подія з майбутнього на {cfg.max_future_s + 1} с (межа {cfg.max_future_s} с)")


def test_rejected_event_has_no_side_effects(proc, store, published, clock):
    result = proc.handle_telemetry(TOPIC, raw(make_event("abc", at=clock.now)))
    assert result.startswith("rejected")
    assert store.latest_observed(DEVICE) is None
    assert published == []


# ------------------------------------------------------------ дедуплікація
def test_duplicate_event_is_ignored(proc, store, published, clock):
    event = make_event(1.0, at=clock.now)
    assert proc.handle_telemetry(TOPIC, raw(event)) == "stored"
    assert proc.handle_telemetry(TOPIC, raw(event)) == "duplicate"
    rows = store.window_points(DEVICE, "current_1", T0 - timedelta(hours=1), T0 + timedelta(hours=1))
    assert len(rows) == 1


def test_duplicate_does_not_trigger_second_command(proc, published, clock):
    results = feed(proc, clock, 60, 1.0)
    assert sum(r.startswith("stored+warning_on") for r in results) == 1
    last = make_event(1.0, at=clock.now)
    assert proc.handle_telemetry(TOPIC, raw(last)) == "stored"      # нова подія, команди немає
    assert proc.handle_telemetry(TOPIC, raw(last)) == "duplicate"   # дубль, дій немає
    assert len(published) == 1


# ------------------------------------------------------------ інтеграл
def pts(*pairs):
    return [(T0 + timedelta(seconds=s), i) for s, i in pairs]


def test_integral_constant_current_one_hour():
    points = pts(*[(s, 1.0) for s in range(0, 3601, 10)])
    assert processor.integrate_ah(points, 60) == pytest.approx(1.0)


def test_integral_trapezoid_ramp():
    # лінійне зростання 0 → 2 А за 3600 с: площа трапеції = 1 А·год
    assert processor.integrate_ah(pts((0, 0.0), (3600 - 0, 2.0)), 4000) == pytest.approx(1.0)


def test_integral_uses_absolute_value():
    assert processor.integrate_ah(pts((0, -1.0), (3600, -1.0)), 4000) == pytest.approx(1.0)


def test_integral_skips_gaps_longer_than_limit():
    points = pts((0, 1.0), (10, 1.0), (200, 1.0), (210, 1.0))   # проміжок 190 с > 60 с
    assert processor.integrate_ah(points, 60) == pytest.approx(20 / 3600)


def test_integral_gap_boundary_is_included():
    assert processor.integrate_ah(pts((0, 1.0), (60, 1.0)), 60) == pytest.approx(60 / 3600)


def test_integral_sorts_points_and_ignores_zero_interval():
    points = pts((20, 1.0), (0, 1.0), (10, 1.0), (10, 1.0))
    assert processor.integrate_ah(points, 60) == pytest.approx(20 / 3600)


def test_integral_of_empty_or_single_point_is_zero():
    assert processor.integrate_ah([], 60) == 0.0
    assert processor.integrate_ah(pts((0, 5.0)), 60) == 0.0


def test_channels_are_summed(proc, store, clock):
    for metric in ("current_1", "current_2"):
        feed(proc, clock, 30, 1.0, metric=metric)
        clock.now = T0
    start, end = T0, T0 + timedelta(seconds=30)
    total = sum(processor.integrate_ah(store.window_points(DEVICE, m, start, end), 60)
                for m in ("current_1", "current_2"))
    assert total == pytest.approx(2 * 29 / 3600)


# ------------------------------------------------------------ правило
@pytest.mark.parametrize("alarm, integral, expected", [
    (False, 0.0, None),
    (False, 1.0, None),            # строго більше ліміту
    (False, 1.0001, "warning_on"),
    (True, 2.0, None),             # вже ввімкнено
    (True, 0.95, None),            # зона гістерезису
    (True, 0.9, None),             # строго менше за 90 %
    (True, 0.8999, "warning_off"),
    (False, 0.5, None),
])
def test_decide(alarm, integral, expected):
    assert processor.decide(alarm, integral, 1.0, 0.9) == expected


# ------------------------------------------------------------ сценарії
def commands(published):
    return [p["action"] for _, p in published]


def test_normal_operation_gives_no_command(proc, published, clock):          # С1
    feed(proc, clock, 120, 0.05)
    assert published == []


def test_short_peak_gives_no_command(published, store, clock):               # С4
    proc = processor.Processor(store, lambda t, p: published.append((t, p)),
                               processor.Config(limit_ah=1.0, window_s=3600), clock=clock)
    feed(proc, clock, 5, 10.0)
    feed(proc, clock, 60, 0.05)
    assert published == []


def test_overload_issues_one_warning_on(proc, store, published, clock):      # С2
    results = feed(proc, clock, 90, 1.0)
    onset = next(i for i, r in enumerate(results, 1) if r.startswith("stored+warning_on"))
    assert 36 <= onset <= 38                                    # Q = t/3600 > 0.01 А·год
    assert commands(published) == ["warning_on"]
    topic, cmd = published[0]
    assert topic == f"pzir/course/{DEVICE}/command"
    assert processor.parse_ts(cmd["expires_at"]) - processor.parse_ts(cmd["issued_at"]) == timedelta(seconds=10)
    assert store.get_command(cmd["command_id"])["status"] == "sent"
    assert store.get_alarm(DEVICE) is True


def test_recovery_issues_warning_off_without_flapping(proc, published, clock):   # С3
    feed(proc, clock, 60, 1.0)
    feed(proc, clock, 180, 0.0)
    assert commands(published) == ["warning_on", "warning_off"]


def test_integral_inside_hysteresis_band_keeps_alarm(published, store, clock):
    proc = processor.Processor(store, lambda t, p: published.append((t, p)),
                               processor.Config(limit_ah=0.01, window_s=60), clock=clock)
    feed(proc, clock, 40, 1.0)                  # попередження ввімкнено
    feed(proc, clock, 3, 0.85)                  # інтеграл ≈ 0,0094: вище 90 % ліміту
    assert commands(published) == ["warning_on"]


# ------------------------------------------------------------ команди й ACK
def issue(proc, published):
    cmd_id = proc.issue_command(DEVICE, "warning_on")
    return cmd_id, published[-1][1]


def test_command_is_saved_as_created_before_publish(store, clock, cfg):
    seen = {}

    def publish(topic, payload):
        seen["status"] = store.get_command(payload["command_id"])["status"]

    processor.Processor(store, publish, cfg, clock=clock).issue_command(DEVICE, "warning_on")
    assert seen["status"] == "created"


def test_publish_failure_keeps_created_and_recover_resends(store, clock, cfg, published):
    online = {"up": False}

    def publish(topic, payload):
        if not online["up"]:
            raise ConnectionError("брокер недоступний")
        published.append((topic, payload))

    proc = processor.Processor(store, publish, cfg, clock=clock)
    cmd_id = proc.issue_command(DEVICE, "warning_on")
    assert store.get_command(cmd_id)["status"] == "created" and published == []
    online["up"] = True
    clock.advance(3)
    proc.recover()
    assert store.get_command(cmd_id)["status"] == "sent" and len(published) == 1


def test_recover_expires_command_that_missed_deadline(store, clock, cfg, published):
    def publish(topic, payload):
        raise ConnectionError

    proc = processor.Processor(store, publish, cfg, clock=clock)
    cmd_id = proc.issue_command(DEVICE, "warning_on")
    clock.advance(11)
    proc.recover()
    assert store.get_command(cmd_id)["status"] == "expired"


def test_ack_applied(proc, store, published, clock):
    cmd_id, _ = issue(proc, published)
    clock.advance(1)
    assert proc.handle_ack(ACK_TOPIC, make_ack(cmd_id)) == "applied"
    cmd = store.get_command(cmd_id)
    assert cmd["status"] == "applied" and cmd["ack_at"] == processor.iso(clock.now)


def test_ack_rejected_by_device(proc, store, published, clock):
    cmd_id, _ = issue(proc, published)
    assert proc.handle_ack(ACK_TOPIC, make_ack(cmd_id, "rejected")) == "rejected_by_device"
    assert store.get_command(cmd_id)["status"] == "rejected"


def test_duplicate_ack_is_ignored(proc, published):
    cmd_id, _ = issue(proc, published)
    proc.handle_ack(ACK_TOPIC, make_ack(cmd_id))
    assert proc.handle_ack(ACK_TOPIC, make_ack(cmd_id)) == "duplicate"


def test_no_ack_within_ttl_gives_unknown(proc, store, published, clock):     # С9
    cmd_id, _ = issue(proc, published)
    clock.advance(9)
    assert proc.sweep() == 0 and store.get_command(cmd_id)["status"] == "sent"
    clock.advance(1)                                                # рівно 10 с
    assert proc.sweep() == 1 and store.get_command(cmd_id)["status"] == "expired"
    assert proc.sweep() == 0                                        # повторно не чіпає


def test_late_ack_corrects_expired_command(proc, store, published, clock):
    cmd_id, _ = issue(proc, published)
    clock.advance(11)
    proc.sweep()
    assert proc.handle_ack(ACK_TOPIC, make_ack(cmd_id)) == "applied"
    assert store.get_command(cmd_id)["status"] == "applied"


@pytest.mark.parametrize("payload, topic", [
    (b"not json", ACK_TOPIC),
    (b"[]", ACK_TOPIC),
    (json.dumps({"command_id": "x", "device_id": DEVICE, "status": "applied"}).encode(), ACK_TOPIC),  # невідома команда
    (json.dumps({"device_id": DEVICE, "status": "applied"}).encode(), ACK_TOPIC),                      # без command_id
    (b"x" * 513, ACK_TOPIC),
    (b"{}", "pzir/course/current-17/other"),
])
def test_invalid_ack_is_rejected(proc, payload, topic):
    assert proc.handle_ack(topic, payload).startswith("rejected")


def test_ack_with_wrong_status_or_device_is_rejected(proc, store, published):
    cmd_id, _ = issue(proc, published)
    assert proc.handle_ack(ACK_TOPIC, make_ack(cmd_id, "done")).startswith("rejected")
    assert proc.handle_ack(ACK_TOPIC, make_ack(cmd_id, device="other")).startswith("rejected")
    assert store.get_command(cmd_id)["status"] == "sent"


def test_ack_from_other_device_cannot_confirm_command(proc, store, published):
    cmd_id, _ = issue(proc, published)
    result = proc.handle_ack("pzir/course/other/ack", make_ack(cmd_id, device="other"))
    assert result.startswith("rejected") and store.get_command(cmd_id)["status"] == "sent"


# ------------------------------------------------------------ відновлення
def test_state_and_history_survive_restart(tmp_path, clock, cfg):            # С7
    path = str(tmp_path / "restart.db")
    first_published = []
    first = processor.Processor(processor.Store(path), lambda t, p: first_published.append(p), cfg, clock=clock)
    feed(first, clock, 60, 1.0)
    assert commands([("", p) for p in first_published]) == ["warning_on"]

    second_published = []
    second = processor.Processor(processor.Store(path), lambda t, p: second_published.append(p), cfg, clock=clock)
    assert second.store.get_alarm(DEVICE) is True
    feed(second, clock, 30, 1.0)
    assert second_published == []                                  # повторного warning_on немає
    window = second.store.window_points(DEVICE, "current_1", clock.now - timedelta(seconds=60), clock.now)
    assert math.isclose(processor.integrate_ah(window, 60), 60 / 3600, rel_tol=0.02)

def test_foreign_device_id_is_rejected(proc, published, clock):
    """Подія з чужим device_id (у темі current-17, у payload other-dev) відхиляється."""
    assert proc.handle_telemetry(TOPIC, raw(make_event(0.05, at=clock.now))) == "stored"

    proc_log = logging.getLogger("processor")
    old_level = proc_log.level
    try:
        for i in range(60):               # 60 чужих подій по 1,0 А: якби їх прийняли, аварія б увімкнулась
            if i == 1:
                proc_log.setLevel(logging.ERROR)   # повний рядок відмови лише для першої події
            clock.advance(1)
            event = make_event(1.0, at=clock.now)
            event["device_id"] = "other-dev"
            result = proc.handle_telemetry(TOPIC, raw(event))
            assert result == "rejected: device_id у темі не збігається з payload"
    finally:
        proc_log.setLevel(old_level)

    assert published == []                # аварії немає, команд у брокер не надсилалось