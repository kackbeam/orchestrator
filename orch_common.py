"""Helpers shared by orchestrator.py and webview.py (push defaults and ntfy sending).

No imports from either module, so both can use the same code without drift or an import cycle."""
import json
import os
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
NOTIFY_FILE = HERE / "notify.txt"

# Push choices: defaults, overridden per project by .orch/push.json.
PUSH_DEFAULTS = {"on": True, "events": {"question": True, "error": True, "done": True, "long": True,
                                        "loop": True, "budget": True},
                 "quiet": {"on": False, "from": "22:00", "to": "07:00", "allow": "urgent"}}


def ntfy_target():
    """The ntfy topic URL from ORCH_NTFY or notify.txt next to this file, or None."""
    v = os.environ.get("ORCH_NTFY", "").strip()
    if not v:
        try:
            lines = NOTIFY_FILE.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        v = next((l.strip() for l in lines if l.strip() and not l.strip().startswith("#")), "")
    if not v:
        return None
    return v.rstrip("/") if v.startswith("http") else "https://ntfy.sh/" + v


def ntfy_send(data, timeout=10):
    """POST a push message (a dict without "topic") to the ntfy target. Returns (ok, error)."""
    url = ntfy_target()
    if not url:
        return False, "push er ikke sat op"
    server, _, topic = url.rpartition("/")
    if not server:
        return False, f"ugyldig ntfy-adresse: {url}"
    body = json.dumps(dict(data, topic=topic)).encode()
    try:
        urllib.request.urlopen(urllib.request.Request(server + "/", data=body,
                                                      headers={"Content-Type": "application/json"}),
                               timeout=timeout).read()
        return True, None
    except Exception as e:
        return False, str(e)
