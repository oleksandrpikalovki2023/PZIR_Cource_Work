"""Ручна перевірка LED: надсилає одну команду платі.

    python scripts\\test_command.py on
    python scripts\\test_command.py off
"""
import json
import sys
import uuid
from datetime import datetime, timedelta, timezone

import paho.mqtt.publish as publish

state = sys.argv[1] if len(sys.argv) > 1 else "on"
host = sys.argv[2] if len(sys.argv) > 2 else "127.0.0.1"
now = datetime.now(timezone.utc)
fmt = "%Y-%m-%dT%H:%M:%SZ"
cmd = {
    "command_id": "cmd-" + uuid.uuid4().hex[:12],
    "action": "warning_" + state,
    "issued_at": now.strftime(fmt),
    "expires_at": (now + timedelta(seconds=10)).strftime(fmt),
}
publish.single("pzir/course/current-17/command", json.dumps(cmd), qos=1, hostname=host)
print("надіслано:", cmd)