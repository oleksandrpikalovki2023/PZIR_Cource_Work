"""HTTP API та веб-сторінка поверх бази processor.py (лише стандартна бібліотека).

    python scripts\\api.py --db telemetry.db
    http://127.0.0.1:8000
"""
import argparse
import json
import re
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROUTE = re.compile(r"^/api/devices/([A-Za-z0-9_-]{1,31})/(latest|events|state)$")

PAGE = """<!doctype html>
<html lang="uk"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Енергоспоживання макета</title>
<style>
body{font-family:system-ui,sans-serif;max-width:800px;margin:24px auto;padding:0 16px}
table{border-collapse:collapse;width:100%;margin:8px 0 24px}
th,td{border:1px solid #ccc;padding:4px 8px;text-align:left;font-size:14px}
#state{font-size:22px;font-weight:600}
</style>
<h1>Пристрій current-17</h1>
<p>Попередження: <span id="state">…</span></p>
<p id="command"></p>
<h2>Останні значення</h2><table id="latest"></table>
<h2>Історія</h2><table id="events"></table>
<script>
const base = "/api/devices/current-17/";
const cols = ["metric","value","unit","source","observed_at","received_at"];
function fill(id, rows) {
  const t = document.getElementById(id); t.replaceChildren();
  const head = t.insertRow();
  cols.forEach(c => head.appendChild(document.createElement("th")).textContent = c);
  rows.forEach(r => { const tr = t.insertRow();
    cols.forEach(c => tr.insertCell().textContent = r[c]); });
}
async function get(p) {
  const r = await fetch(base + p);
  if (!r.ok) throw new Error(r.status);
  return r.json();
}
async function refresh() {
  try {
    const [s, l, e] = await Promise.all([get("state"), get("latest"), get("events?limit=30")]);
    const names = {on:"УВІМКНЕНО", off:"вимкнено", unknown:"НЕВІДОМО", pending:"очікує ACK"};
    document.getElementById("state").textContent = names[s.warning];
    const c = s.last_command;
    document.getElementById("command").textContent = c
      ? `Остання команда: ${c.action}, статус ${c.status}, ${c.issued_at}, id ${c.command_id}`
      : "Команд ще не було";
    fill("latest", l ? Object.values(l) : []);
    fill("events", e.slice().reverse());
  } catch (err) {
    document.getElementById("state").textContent = "немає даних (" + err.message + ")";
  }
}
refresh(); setInterval(refresh, 2000);
</script></html>"""


def query(db, sql, args=()):
    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(sql, args).fetchall()]


def latest(db, dev):
    """Остання подія кожного датчика або None, якщо подій ще немає."""
    result = {}
    for metric in ("current_1", "current_2"):
        rows = query(db, "SELECT * FROM events WHERE device_id=? AND metric=? "
                         "ORDER BY observed_at DESC, rowid DESC LIMIT 1", (dev, metric))
        if rows:
            result[metric] = rows[0]
    return result or None


def events(db, dev, limit):
    """До limit останніх подій у часовому порядку."""
    rows = query(db, "SELECT * FROM events WHERE device_id=? "
                     "ORDER BY observed_at DESC, rowid DESC LIMIT ?", (dev, limit))
    return rows[::-1]


def state(db, dev):
    """Стан попередження лише за підтвердженням пристрою."""
    rows = query(db, "SELECT * FROM commands WHERE device_id=? "
                     "ORDER BY rowid DESC LIMIT 1", (dev,))
    cmd = rows[0] if rows else None
    if cmd is None:
        warning = "unknown"
    elif cmd["status"] == "applied":
        warning = "on" if cmd["action"] == "warning_on" else "off"
    elif cmd["status"] in ("created", "sent"):
        warning = "pending"
    else:                                   # expired, rejected
        warning = "unknown"
    return {"warning": warning, "last_command": cmd}


def route(db, target):
    """Повертає (HTTP статус, тіло)."""
    url = urlparse(target)
    m = ROUTE.match(url.path)
    if not m:
        return 404, {"error": "not found"}
    dev, what = m.groups()
    if what == "latest":
        return 200, latest(db, dev)
    if what == "state":
        return 200, state(db, dev)
    try:
        limit = int(parse_qs(url.query).get("limit", ["30"])[0])
    except ValueError:
        limit = 0
    if not 1 <= limit <= 100:
        return 400, {"error": "limit must be 1..100"}
    return 200, events(db, dev, limit)


def make_server(db, host, port):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/":
                status, ctype, body = 200, "text/html", PAGE
            else:
                try:
                    status, data = route(db, self.path)
                except sqlite3.Error as e:
                    status, data = 503, {"error": str(e)}
                ctype, body = "application/json", json.dumps(data, ensure_ascii=False)
            raw = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer((host, port), Handler)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="API та сторінка (варіант 17)")
    p.add_argument("--db", default="telemetry.db")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    a = p.parse_args()
    print(f"Відкрийте http://{a.host}:{a.port}")
    try:
        make_server(a.db, a.host, a.port).serve_forever()
    except KeyboardInterrupt:
        pass