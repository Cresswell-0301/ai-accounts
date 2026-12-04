"""Shared helpers for ai-purpose-hook and codex-purpose (Python 3 stdlib only)."""
import sys, hashlib, json, os, re, time, urllib.request
from datetime import datetime, timezone, timedelta, time as dtime

# Every request goes out under our own name. Cloudflare's workers.dev edge refuses Python's
# default signature ("Python-urllib/3.x", error 1010), so with it no report or update got through.
_opener = urllib.request.build_opener()
_opener.addheaders = [("User-Agent", "ai-purpose-reporter/1")]
urllib.request.install_opener(_opener)

HOME = os.path.expanduser("~")
QUEUE = os.path.join(HOME, ".ai-purpose-queue.jsonl")
ACCOUNT_LOG = os.path.join(HOME, ".ai-purpose-accounts.log")     # when each Claude profile switched account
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


# A command that RUNS tests. Naming a spec file (git commit, cat, sed -n, grep) is not running one,
# and neither is reading a runner's config (vitest.config.ts), so a runner name must not be followed
# by "." "-" or "/". Checked per command piece, with quoted text removed, see _runs_tests.
TEST_RE = re.compile(r"(\b(vitest|jest|pytest|mocha|phpunit|rspec)\b(?![.\-/])|\bplaywright test\b|\bcypress run\b|"
                     r"\bgo test\b|\bcargo test\b|\b(npm|pnpm|yarn)\b(\s+-{1,2}[\w-]+(\s+[^-\s]\S*)?)*( run)? test(:\S+)?\b|"
                     r"\bnx run \S+:(test|e2e)\b|\bnx (test|e2e) |\bnx (affected|run-many)\b[^\n|;&]*\s(-t|--targets?)[ =]?\S*\b(test|e2e)\b|"
                     r"\btest:e2e\b)", re.I)
# installing a runner or asking its version is not a run
NOT_A_RUN_ARGS = re.compile(r"\b(npm|pnpm|yarn|bun|pip3?|brew)\s+(\S+\s+)?(add|install|i|remove|uninstall)\b|--version\b", re.I)
QUOTED = re.compile(r"\"[^\"\n]*\"|'[^'\n]*'")
PIECE_SPLIT = re.compile(r"&&|\|\||[;|\n]")
# a piece led by one of these reads or watches; a runner name in it is an argument, not a run
NOT_A_RUN = {"grep", "egrep", "fgrep", "rg", "pgrep", "pkill", "ps", "echo", "printf", "cat", "ls", "find",
             "which", "sed", "awk", "head", "tail", "git", "gh", "less", "wc", "lsof", "kill", "until", "while"}
# A shell command that changes a file (with the dedicated edit tools off, much editing happens this way).
SED_INPLACE = r"\bsed\b[^\n;|&]*?\s(-[a-zA-Z]*i\b|--in-place)|\bperl\s+-[a-zA-Z]*i"
SHELL_EDIT = re.compile(SED_INPLACE + r"|\bgit apply\b|\bpatch\s+-p|>|\btee\s|\.write_text\(|\bopen\(")
SHELL_VAR = re.compile(r"(?:^|[\s;&(])([A-Za-z_]\w*)=(\"[^\"\n]*\"|'[^'\n]*'|[^\s;&|)]+)")
REDIRECT = re.compile(r"(?<![0-9&<>=\-])>{1,2}\s*([^\s<>|&;()]+)")
TEE = re.compile(r"\btee\s+(?:-a\s+)?([^\s<>|&;()]+)")
PY_WRITE = re.compile(r"\bopen\(\s*(['\"])([^'\"]+)\1\s*,\s*['\"][wa]|Path\(\s*(['\"])([^'\"]+)\3\s*\)\.write_text\(")
INPLACE = re.compile(r"(" + SED_INPLACE + r")[^\n;&|]*")
FILE_TOKEN = re.compile(r"[\w./~@$-]+\.(\w{1,6})\b")
CODE_EXT = {"py", "ts", "tsx", "js", "jsx", "mjs", "cjs", "go", "rs", "java", "rb", "php", "sql", "sh",
            "swift", "kt", "css", "scss", "html", "json", "yml", "yaml", "toml", "graphql", "gql", "vue", "svelte"}
SCRATCH = re.compile(r"(^|/)(private/)?tmp/|scratchpad|/var/folders/|^/dev/")
REVIEW_RE = re.compile(r"\b(gh pr (view|diff|review|checks)|review-pr|audit-pr|code-review|/review|git diff|git log)", re.I)
# a review skill was invoked: the whole request is a review, whatever specs it runs as gates
REVIEW_SKILLS = {"review-pr", "audit-pr", "code-review", "security-review"}
# the skill's own load message, or the slash command typed alone; a request that merely names the
# skill's folder (say, to edit it) is not a review
REVIEW_SKILL = re.compile(r"(^Base directory for this skill:\s*\S*/skills/(review-pr|audit-pr|code-review|security-review)\b|"
                          r"^\s*/([\w-]+:)?(review-pr|audit-pr|code-review|security-review)\b)", re.I)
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
            "ask_review": 0, "ask_fix": 0, "ask_build": 0, "fix_commit": 0, "skill_review": 0, "cmd": 0}


def _lead_word(piece):
    """The program a command piece runs, past VAR=x assignments and env/time/nohup/sudo prefixes."""
    words = piece.split()
    i = 0
    while i < len(words):
        w = words[i]
        if re.match(r"^[A-Za-z_]\w*=", w) or w in ("time", "nohup", "sudo", "command", "exec"):
            i += 1
        elif w == "env":
            i += 1
            while i < len(words) and words[i].startswith("-"):
                i += 2 if words[i] in ("-u", "--unset") else 1
        else:
            return os.path.basename(w.lstrip("(!{"))
    return ""


def _runs_tests(cmd):
    """True when some piece of a shell command runs a test runner (not one that greps or watches for it)."""
    for piece in PIECE_SPLIT.split(QUOTED.sub('""', cmd)):
        if _lead_word(piece) not in NOT_A_RUN and TEST_RE.search(piece) and not NOT_A_RUN_ARGS.search(piece):
            return True
    return False


def _shell_edit(cmd):
    """'code', 'doc' or None: which kind of file a shell command writes. Only the write's own target
    counts; a target in /tmp, a scratchpad, /dev or behind a variable this command doesn't set is skipped."""
    if not SHELL_EDIT.search(cmd):
        return None
    sv = {m.group(1): m.group(2).strip("\"'") for m in SHELL_VAR.finditer(cmd)}
    expand = lambda t: re.sub(r"\$\{?(\w+)\}?", lambda m: sv.get(m.group(1), m.group(0)), t)
    targets = []                                        # (path, counts when its type is unknown)
    bare = QUOTED.sub('""', cmd)                        # a ">" inside quotes is text, not a redirect
    targets += [(m.group(1), False) for m in REDIRECT.finditer(bare)]
    targets += [(m.group(1), False) for m in TEE.finditer(bare)]
    targets += [(m.group(2) or m.group(4), False) for m in PY_WRITE.finditer(cmd)]
    for m in INPLACE.finditer(cmd):                     # sed -i / perl -pi: the files it is given
        args = QUOTED.sub("", m.group(0))
        found = [f.group(0) for f in FILE_TOKEN.finditer(args)]
        targets += [(f, True) for f in found] or [("", True)]
    if re.search(r"\bgit apply\b|\bpatch\s+-p", bare):
        targets.append(("", True))
    kinds = set()
    for path, unknown_counts in targets:
        path = expand(path)
        if "$" in path or "`" in path or (path and SCRATCH.search(path)):
            continue
        ext = os.path.splitext(path)[1].lower()
        if ext[1:] in CODE_EXT:
            kinds.add("code")
        elif ext in DOC_EXT:
            kinds.add("doc")
        elif unknown_counts:
            kinds.add("code")
    return "code" if "code" in kinds else "doc" if kinds else None


def _decide(n):
    edits = n["edit_code"] + n["edit_doc"]
    if n["skill_review"]:
        return "review"
    # testing only when running tests is what the work mostly WAS, not a check after building: a
    # landing or merge that runs 16 specs among 255 commands is not a test session
    mostly_tests = n["test"] >= 0.25 * n["cmd"]
    if mostly_tests and (n["test"] >= 2 and n["test"] >= 2 * max(1, n["edit_code"])
                         or (n["ask_test"] and n["test"] >= 1 and not n["edit_code"])):
        return "testing"
    if (n["review"] >= 2 or n["ask_review"]) and n["edit_code"] <= max(1, n["review"] // 3):
        return "review"
    if edits and n["edit_doc"] >= 0.7 * edits:
        return "docs"
    if n["edit_code"]:
        if n["fix_commit"] or n["ask_fix"] > n["ask_build"]:
            return "fix"
        return "development"
    if n["ask_test"] and n["test"] and mostly_tests:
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


def message_records(path):
    """[(timestamp, purpose, tokens_in, tokens_out)] per assistant message of a Claude transcript,
    each request (a typed message and the work after it) labelled on its own. A request with no
    clear signal takes the label of the one before it."""
    segs, cur = [], None
    usage, owner, when = {}, {}, {}
    try:
        with open(path, errors="replace") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                if _is_ask(e) is not None or cur is None:
                    cur = {"n": _new_counts()}
                    segs.append(cur)
                _scan(e, cur["n"], 0)
                m = e.get("message") if e.get("type") == "assistant" else None
                if isinstance(m, dict) and isinstance(m.get("usage"), dict):
                    k = m.get("id") or e.get("uuid")
                    usage[k] = m["usage"]                      # last copy per id wins
                    if k not in owner:
                        owner[k] = len(segs) - 1
                        when[k] = parse_ts(e.get("timestamp") or "")
    except Exception:
        return []
    labels, prev = [], None
    for sg in segs:
        lab = _decide(sg["n"]) or prev
        labels.append(lab)
        prev = lab or prev
    first = next((l for l in labels if l), "untagged")
    out = []
    for k, u in usage.items():
        tin = int(u.get("input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0) \
            + int(u.get("cache_read_input_tokens") or 0)
        out.append((when.get(k), labels[owner[k]] or first, tin, int(u.get("output_tokens") or 0)))
    return out


def split_by_purpose(path):
    """{purpose: [tokens_in, tokens_out]} for a whole Claude transcript."""
    out = {}
    for _ts, lab, a, b in message_records(path):
        x = out.setdefault(lab, [0, 0])
        x[0] += a
        x[1] += b
    return out


def claude_account(config_dir=None):
    """(email, cachedUsageUtilization) of the account a Claude profile is signed in to now."""
    paths = ([os.path.join(config_dir, ".claude.json")] if config_dir else []) + [os.path.join(HOME, ".claude.json")]
    for p in paths:
        try:
            with open(p) as f:
                cj = json.load(f)
            em = (cj.get("oauthAccount") or {}).get("emailAddress")
            if em:
                return em.lower(), cj.get("cachedUsageUtilization")
        except Exception:
            pass
    return None, None


def _claude_token(config_dir=None):
    """This Mac's own Claude access token, read locally. It is only used to ask Anthropic for this
    account's usage; it is never sent to the dashboard."""
    import subprocess
    real = os.path.realpath(os.path.expanduser(config_dir or "~/.claude"))
    default = real == os.path.realpath(os.path.join(HOME, ".claude"))
    try:
        with open(os.path.join(real, ".credentials.json")) as f:          # Windows / Linux
            tok = (json.load(f).get("claudeAiOauth") or {})
            if tok.get("accessToken"):
                return tok
    except Exception:
        pass
    if os.name == "nt":
        return None
    svc = "Claude Code-credentials" if default else \
        "Claude Code-credentials-%s" % hashlib.sha256(real.encode()).hexdigest()[:8]
    try:
        r = subprocess.run(["security", "find-generic-password", "-s", svc, "-w"],
                           capture_output=True, text=True, timeout=8)
        if r.returncode == 0:
            return json.loads(r.stdout).get("claudeAiOauth") or None
    except Exception:
        pass
    return None


def fresh_usage(config_dir=None):
    """The account's current limits straight from Anthropic, in the same shape Claude Code caches
    them (so the dashboard reads both alike). None when there is no usable token."""
    tok = _claude_token(config_dir) or {}
    at = tok.get("accessToken")
    if not at or (tok.get("expiresAt") and tok["expiresAt"] / 1000 < time.time()):
        return None
    req = urllib.request.Request("https://api.anthropic.com/api/oauth/usage", headers={
        "Authorization": "Bearer " + at, "anthropic-beta": "oauth-2025-04-20", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            doc = json.loads(r.read().decode())
    except Exception:
        return None
    u = doc.get("utilization") or doc
    if not isinstance(u, dict) or not u:
        return None
    return {"utilization": u, "fetchedAtMs": int(time.time() * 1000)}


def mark_account(config_dir=None):
    """Note the signed-in account if it changed. Run on every prompt, so a switch mid-session is seen."""
    em, _ = claude_account(config_dir)
    if not em:
        return
    key = os.path.realpath(config_dir or os.path.join(HOME, ".claude"))
    last = None
    for ts, e, k in account_log():
        if k == key:
            last = e
    if last != em:
        with open(ACCOUNT_LOG, "a") as f:
            f.write("%d\t%s\t%s\n" % (time.time(), em, key))


def account_log():
    out = []
    try:
        with open(ACCOUNT_LOG) as f:
            for line in f:
                p = line.rstrip("\n").split("\t")
                if len(p) == 3:
                    out.append((float(p[0]), p[1], p[2]))
    except Exception:
        pass
    return out


def account_at(config_dir, current):
    """A function ts -> account for this profile: the last account noted at or before ts. Before the
    first note there is no record; the first account noted is the one that was signed in when the
    record began, so it stands for that time. (Not the account signed in now: re-sending last week
    after a switch would move all of it to the new account.)"""
    key = os.path.realpath(config_dir or os.path.join(HOME, ".claude"))
    tl = sorted((t, e) for t, e, k in account_log() if k == key)

    def f(ts):
        if ts is None or not tl:
            return current
        e = tl[0][1]
        for t, em in tl:
            if t <= ts.timestamp():
                e = em
            else:
                break
        return e or current
    return f


# ── Reporting periods (same schedule as the dashboard's saved updates) ──────────
# Monday 09:00 and every weekday 18:00, local time. A period runs from one of those to the next,
# so Mon 09:00 holds the weekend. Reports are cut per period, which makes a long session count in
# the periods its work actually happened in, and makes resending the same period harmless.
def _slot_times(day):
    wd = day.weekday()
    out = []
    if wd == 0:
        out.append(datetime.combine(day, dtime(9, 0)))
    if wd <= 4:
        out.append(datetime.combine(day, dtime(18, 0)))
    return out


def period_end(ts):
    """The schedule time that closes the period holding ts (a local naive datetime)."""
    d = ts.date()
    for i in range(0, 9):
        c = [x for x in _slot_times(d + timedelta(days=i)) if x >= ts]
        if c:
            return min(c)
    return ts


def period_reports(base, sid, records, explicit=None, account_fn=None):
    """Reports for one session cut by period and purpose. records: [(aware ts, purpose, in, out)].
    Each report id is <sid>@<period>:<purpose>; split_of/parts let the server drop parts that vanished."""
    buckets = {}
    for ts, lab, a, b in records:
        if ts is None:
            continue
        loc = ts.astimezone().replace(tzinfo=None)
        acct = account_fn(ts) if account_fn else base.get("account")
        pe = (period_end(loc), acct)
        bk = buckets.setdefault(pe, {"p": {}, "first": ts, "last": ts})
        x = bk["p"].setdefault(explicit or lab, [0, 0])
        x[0] += a
        x[1] += b
        bk["first"] = min(bk["first"], ts)
        bk["last"] = max(bk["last"], ts)
    out = []
    # every account in each period, so the server can drop a part filed under an account that no
    # longer holds any of it (e.g. last week re-sent after the account log began)
    accts = {}
    for pe, acct in buckets:
        accts.setdefault(pe, set()).add(str(acct or base.get("account")))
    for (pe, acct), bk in sorted(buckets.items(), key=lambda kv: (kv[0][0], str(kv[0][1]))):
        so = "%s@%s" % (sid, pe.strftime("%Y%m%d%H%M"))
        if acct != base.get("account"):
            so += "~" + str(acct)
        parts = sorted(bk["p"], key=lambda k: -sum(bk["p"][k]))
        for i, lab in enumerate(parts):
            a, b = bk["p"][lab]
            r = dict(base, account=acct or base.get("account"), purpose=lab, tokens_in=a, tokens_out=b, session=so + ":" + lab,
                     split_of=so, parts=parts, period_accounts=sorted(accts[pe]),
                     minutes=round((bk["last"] - bk["first"]).total_seconds() / 60, 2) if i == 0 else 0,
                     ended=bk["last"].astimezone().isoformat(timespec="seconds"))
            out.append(r)
    return out


def codex_records(path):
    """[(ts, None, in, out)] token deltas between a Codex rollout's cumulative token_count events."""
    out, prev = [], (0, 0)
    try:
        with open(path, errors="replace") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                p = e.get("payload") or {}
                tot = (p.get("info") or {}).get("total_token_usage") if p.get("type") == "token_count" else None
                if not tot:
                    continue
                cur = (int(tot.get("input_tokens") or 0), int(tot.get("output_tokens") or 0))
                if cur[0] < prev[0] or cur[1] < prev[1]:
                    prev = (0, 0)
                out.append((parse_ts(e.get("timestamp") or ""), None, cur[0] - prev[0], cur[1] - prev[1]))
                prev = cur
    except Exception:
        pass
    return out


def codex_rate_event(path):
    """The last limits reading in a Codex rollout, trimmed to limits + time."""
    ev = None
    try:
        with open(path, errors="replace") as f:
            for line in f:
                if '"rate_limits"' not in line:
                    continue
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                p = e.get("payload") or {}
                rl = p.get("rate_limits") or (p.get("info") or {}).get("rate_limits")
                if isinstance(rl, dict) and rl.get("primary"):
                    ev = {"timestamp": e.get("timestamp"), "payload": {"rate_limits": rl}}
    except Exception:
        pass
    return ev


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
            if cmd:
                n["cmd"] += 1
            if name == "Skill" and isinstance(inp, dict) and \
                    str(inp.get("skill") or "").split(":")[-1].lower() in REVIEW_SKILLS:
                n["skill_review"] += 1
            if "apply_patch" in cmd or "*** Begin Patch" in str(inp):
                n["edit_doc" if re.search(r"\.(md|mdx|txt)\b", str(inp)) and not re.search(r"\.(py|ts|tsx|js|go|rs|java|rb|php|sql)\b", str(inp)) else "edit_code"] += 1
            else:
                kind = _shell_edit(cmd) if cmd else None
                if kind:
                    n["edit_doc" if kind == "doc" else "edit_code"] += 1
            if _runs_tests(cmd):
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
            if REVIEW_SKILL.search(txt):
                n["skill_review"] += 1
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


# The files the dashboard serves at /client/, in its order: their hash is the version it offers.
CLIENT_FILES = ("bin/ai-purpose-hook", "bin/ai-purpose-set", "bin/ai_purpose_common.py",
                "bin/codex-purpose", "bin/ai-purpose-install", "bin/ai-purpose-tick", "commands/purpose.md")


def installed_version():
    """Same hash the dashboard's /client-version gives, over the files on this machine."""
    import hashlib
    root = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    h = hashlib.sha256()
    try:
        for rel in CLIENT_FILES:
            with open(os.path.join(root, *rel.split("/")), "rb") as f:
                h.update(rel.encode() + b"\0" + f.read())
    except OSError:
        return None
    return h.hexdigest()[:16]


def checkin(event, config_dir=None):
    """Tell the dashboard this reporter is alive and which version it runs (no usage in it)."""
    url, key = load_config()
    if not url or not key:
        return False
    em, _ = claude_account(config_dir)
    body = {"kind": "checkin", "event": event, "account": em or "unknown",
            "version": installed_version(), "platform": sys.platform, "at": iso_now()}
    try:
        return _post(url, key, body)
    except Exception:
        return False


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


# ── Self-update ───────────────────────────────────────────────────────────────
# A copy installed with the one-line installer (~/.ai-purpose) checks the dashboard at most every
# 6 hours; when the dashboard serves a newer reporter it downloads it and re-runs its own installer
# (same address and key), so hooks and the schedule follow too. A git clone is left to git.
UPDATE_STATE = os.path.join(HOME, ".ai-purpose-update")


def auto_update(force=False):
    import subprocess, sys, tempfile
    root = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    if os.path.isdir(os.path.join(root, ".git")):
        return False
    url, _key = load_config()
    if not url:
        return False
    try:
        st = json.load(open(UPDATE_STATE))
    except Exception:
        st = {}
    if not force and time.time() - st.get("checked", 0) < 6 * 3600:
        return False
    st["checked"] = time.time()
    try:
        with urllib.request.urlopen(url + "/client-version", timeout=5) as r:
            info = json.loads(r.read().decode())
        ver, files = info["version"], info["files"]
        new_url = str(info.get("url") or "").rstrip("/")
        if new_url.startswith("https://") and new_url != url.rstrip("/"):
            # the dashboard has a fixed address now: send there from here on
            try:
                conf = json.load(open(os.path.join(HOME, ".ai-purpose.conf")))
                conf["url"] = new_url
                fd = os.open(os.path.join(HOME, ".ai-purpose.conf"), os.O_WRONLY | os.O_TRUNC | os.O_CREAT, 0o600)
                with os.fdopen(fd, "w") as f:
                    json.dump(conf, f)
                url = new_url
            except Exception:
                pass
        if ver == st.get("version"):
            return False
        got = {}
        for rel in files:
            if ".." in rel or rel.startswith("/"):
                return False
            with urllib.request.urlopen(url + "/client/" + rel, timeout=10) as r:
                got[rel] = r.read()
        for rel, data in got.items():                  # all downloaded first, then swapped in
            dst = os.path.join(root, *rel.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dst))
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.chmod(tmp, 0o755 if rel.startswith("bin/") else 0o644)
            os.replace(tmp, dst)
        args = [sys.executable] + (["-X", "utf8"] if os.name == "nt" else []) + \
               [os.path.join(root, "bin", "ai-purpose-install")]
        subprocess.run(args, capture_output=True, timeout=120)
        dirs = []
        try:
            dirs = [l.strip() for l in open(os.path.join(HOME, ".ai-purpose-dirs")) if l.strip()]
        except Exception:
            pass
        for d in dirs:
            subprocess.run(args + ["--config-dir", d], capture_output=True, timeout=120)
        st["version"] = ver
        st["updated"] = time.time()
        return True
    except Exception:
        return False
    finally:
        try:
            with open(UPDATE_STATE, "w") as f:
                json.dump(st, f)
        except Exception:
            pass
