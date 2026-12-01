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


def resolve_purpose(cwd, session_start_epoch=None, transcript=None):
    """(a) /purpose override newer than session start, (b) nearest .ai-purpose,
    (c) worked out from the session itself (classify). A file that says "auto" means (c)."""
    p = explicit_purpose(cwd, session_start_epoch)
    if p:
        return p
    return classify(transcript) if transcript else "untagged"


TEST_RE = re.compile(r"\b(vitest|jest|pytest|playwright|cypress|mocha|go test|cargo test|phpunit|rspec|"
                     r"npm (run )?test|pnpm (run )?test|yarn test|nx run \S+:(test|e2e)|test:e2e|\.spec\.|\.test\.)", re.I)
REVIEW_RE = re.compile(r"\b(gh pr (view|diff|review|checks)|review-pr|audit-pr|code-review|/review|git diff|git log)", re.I)
REVIEW_ASK = re.compile(r"\b(review|audit|check (this|the) pr|is .* ready to merge)\b", re.I)
FIX_ASK = re.compile(r"\b(fix|fixed|fixing|bug|bugs|error|errors|broken|crash|crashes|not working|doesn'?t work|failing|fails|regression|hotfix|issue)\b", re.I)
BUILD_ASK = re.compile(r"\b(add|build|create|implement|new feature|feature|make it|support)\b", re.I)
FIX_CMD = re.compile(r"git commit[^\n]*-m\s*['\"]?(fix|hotfix)", re.I)
TEST_ASK = re.compile(r"\b(test|testing|qa|uat|retest|reproduce)\b", re.I)
DOC_EXT = (".md", ".mdx", ".txt", ".rst", ".docx", ".adoc")
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit", "apply_patch"}
READ_TOOLS = {"Read", "Grep", "Glob", "WebSearch", "WebFetch", "Agent", "Task"}


def _new_counts():
    return {"test": 0, "review": 0, "edit_code": 0, "edit_doc": 0, "read": 0, "ask_test": 0,
            "ask_review": 0, "ask_fix": 0, "ask_build": 0, "fix_commit": 0}


def _decide(n):
    edits = n["edit_code"] + n["edit_doc"]
    # testing only when running tests is what the work mostly WAS, not a check after building
    if n["test"] >= 2 and n["test"] >= 2 * max(1, n["edit_code"]) or (n["ask_test"] and n["test"] >= 1 and not n["edit_code"]):
        return "testing"
    if (n["review"] >= 2 or n["ask_review"]) and n["edit_code"] <= max(1, n["review"] // 3):
        return "review"
    if edits and n["edit_doc"] >= 0.7 * edits:
        return "docs"
    if n["edit_code"]:
        if n["fix_commit"] or n["ask_fix"] > n["ask_build"]:
            return "fix"
        return "development"
    if n["ask_test"] and n["test"]:
        return "testing"
    if n["read"] or n["review"]:
        return "research"
    return None


def _is_ask(e):
    """A real typed request (not a tool result, command wrapper or hook text)."""
    if e.get("type") not in ("user", "user_message") and (e.get("payload") or {}).get("type") != "user_message":
        return None
    m = e.get("message") or e.get("payload") or {}
    c = m.get("content", m.get("message", "")) if isinstance(m, dict) else ""
    txt = c if isinstance(c, str) else " ".join(x.get("text", "") for x in c if isinstance(x, dict) and x.get("type") == "text") if isinstance(c, list) else ""
    txt = txt.strip()
    return txt if txt and not txt.startswith("<") else None


def split_by_purpose(path):
    """{purpose: [tokens_in, tokens_out]} for a Claude transcript, each request (a typed message and
    the work after it) labelled on its own. A request with no clear signal takes the label of the
    one before it. Nothing here leaves this Mac; only the words and totals are reported."""
    segs, cur = [], None
    usage, owner = {}, {}
    try:
        with open(path, errors="replace") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                if _is_ask(e) is not None or cur is None:
                    cur = {"n": _new_counts(), "ids": []}
                    segs.append(cur)
                _scan(e, cur["n"], 0)
                m = e.get("message") if e.get("type") == "assistant" else None
                if isinstance(m, dict) and isinstance(m.get("usage"), dict):
                    k = m.get("id") or e.get("uuid")
                    usage[k] = m["usage"]
                    if k not in owner:
                        owner[k] = len(segs) - 1
    except Exception:
        return {}
    out, prev = {}, None
    labels = []
    for sg in segs:
        lab = _decide(sg["n"]) or prev
        labels.append(lab)
        prev = lab or prev
    first = next((l for l in labels if l), "untagged")
    for k, u in usage.items():
        lab = labels[owner[k]] or first
        tin = int(u.get("input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0) \
            + int(u.get("cache_read_input_tokens") or 0)
        a = out.setdefault(lab, [0, 0])
        a[0] += tin
        a[1] += int(u.get("output_tokens") or 0)
    return out


def classify(path):
    """One word for a whole run (used for Codex): the purpose with the most tokens."""
    sp = split_by_purpose(path)
    if sp:
        return max(sp, key=lambda k: sum(sp[k]))
    n = _new_counts()
    try:
        with open(path, errors="replace") as f:
            for line in f:
                try:
                    _scan(json.loads(line), n, 0)
                except Exception:
                    pass
    except Exception:
        return "untagged"
    return _decide(n) or "untagged"


def _cmd_text(x):
    if isinstance(x, str):
        try:
            x = json.loads(x)
        except Exception:
            return x
    if isinstance(x, dict):
        c = x.get("command") or x.get("cmd") or ""
        return " ".join(c) if isinstance(c, list) else str(c)
    return ""


def _scan(o, n, depth):
    if depth > 8:
        return
    if isinstance(o, list):
        for v in o:
            _scan(v, n, depth + 1)
        return
    if not isinstance(o, dict):
        return
    t = o.get("type")
    name = o.get("name")
    if t in ("tool_use", "function_call", "custom_tool_call") and name:
        inp = o.get("input") if "input" in o else o.get("arguments")
        if name in EDIT_TOOLS:
            fp = (inp or {}).get("file_path", "") if isinstance(inp, dict) else str(inp or "")
            n["edit_doc" if fp.lower().endswith(DOC_EXT) else "edit_code"] += 1
        elif name in READ_TOOLS:
            n["read"] += 1
        else:
            cmd = _cmd_text(inp)
            if "apply_patch" in cmd or "*** Begin Patch" in str(inp):
                n["edit_doc" if re.search(r"\.(md|mdx|txt)\b", str(inp)) and not re.search(r"\.(py|ts|tsx|js|go|rs|java|rb|php|sql)\b", str(inp)) else "edit_code"] += 1
            if TEST_RE.search(cmd):
                n["test"] += 1
            if REVIEW_RE.search(cmd):
                n["review"] += 1
            if FIX_CMD.search(cmd):
                n["fix_commit"] += 1
        return
    if o.get("role") == "user" or t in ("user_message",):
        c = o.get("content", o.get("message", ""))
        txt = c if isinstance(c, str) else " ".join(x.get("text", "") for x in c if isinstance(x, dict)) if isinstance(c, list) else ""
        if txt and not txt.lstrip().startswith("<"):
            if TEST_ASK.search(txt):
                n["ask_test"] += 1
            if REVIEW_ASK.search(txt):
                n["ask_review"] += 1
            n["ask_fix"] += len(FIX_ASK.findall(txt))
            n["ask_build"] += len(BUILD_ASK.findall(txt))
    for v in o.values():
        if isinstance(v, (dict, list)):
            _scan(v, n, depth + 1)


def explicit_purpose(cwd, session_start_epoch=None):
    """A purpose the person set (/purpose or a .ai-purpose file), or None for 'work it out'."""
    p = _explicit_purpose(cwd, session_start_epoch)
    return p if p and p != "auto" else None


def _explicit_purpose(cwd, session_start_epoch=None):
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
    return None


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
