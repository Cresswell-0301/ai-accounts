"""Shared helpers for ai-purpose-hook and codex-purpose (Python 3 stdlib only)."""
import hashlib, json, os, re, time, urllib.request
from datetime import datetime, timezone

HOME = os.path.expanduser("~")
QUEUE = os.path.join(HOME, ".ai-purpose-queue.jsonl")
OVERRIDE_DIR = os.path.join(HOME, ".ai-purpose-override")
PURPOSE_RE = re.compile(r"^[a-z0-9-]{1,32}$")


def clean_purpose(p):
    p = (p or "").strip().lower()
    return p if PURPOSE_RE.match(p) else None


def load_config():
    url, key = os.environ.get("AI_PURPOSE_URL"), os.environ.get("AI_PURPOSE_KEY")
    try:
        with open(os.path.join(HOME, ".ai-purpose.conf")) as f:
            c = json.load(f)
        url, key = url or c.get("url"), key or c.get("key")
    except Exception:
        pass
    return (url.rstrip("/") if url else None), key


def cwd_key(cwd):
    return hashlib.sha256(os.path.realpath(cwd).encode()).hexdigest()[:32]


def resolve_purpose(cwd, session_start_epoch=None):
    """(a) /purpose override newer than session start, (b) nearest .ai-purpose, (c) untagged."""
    try:
        path = os.path.join(OVERRIDE_DIR, cwd_key(cwd))
        if session_start_epoch is None or os.path.getmtime(path) >= session_start_epoch - 1:
            with open(path) as f:
                p = clean_purpose(f.readline())
            if p:
                return p
    except Exception:
        pass
    d = os.path.realpath(cwd or ".")
    while True:
        try:
            with open(os.path.join(d, ".ai-purpose")) as f:
                p = clean_purpose(f.readline())
            if p:
                return p
        except Exception:
            pass
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return "untagged"


def iso_now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def parse_ts(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def _post(url, key, body):
    req = urllib.request.Request(
        url + "/api/report", data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + (key or "")})
    with urllib.request.urlopen(req, timeout=5) as r:
        return 200 <= r.status < 300


def send_with_queue(report):
    """Send queued reports then this one; anything that fails goes (back) to the queue."""
    url, key = load_config()
    pending = []
    try:
        with open(QUEUE) as f:
            pending = [json.loads(l) for l in f if l.strip()]
    except Exception:
        pass
    if report:
        # same session replaces itself in the queue too
        pending = [p for p in pending if p.get("session") != report.get("session")] + [report]
    failed = []
    for i, p in enumerate(pending):
        ok = False
        if url and not failed:  # stop hammering once the server is down
            try:
                ok = _post(url, key, p)
            except Exception:
                ok = False
        if not ok:
            failed.append(p)
    try:
        if failed:
            tmp = QUEUE + ".tmp"
            with open(tmp, "w") as f:
                for p in failed[-5000:]:
                    f.write(json.dumps(p) + "\n")
            os.chmod(tmp, 0o600)
            os.replace(tmp, QUEUE)
        elif os.path.exists(QUEUE):
            os.remove(QUEUE)
    except Exception:
        pass
    return not failed
