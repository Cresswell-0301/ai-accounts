#!/usr/bin/env bash
# Local end-to-end test of the dashboard Worker's offline mode (snapshot + report queue).
#
#   bash /Users/nexflo/.ai-accounts/worker/test-offline.sh
#
# LOCAL ONLY: `wrangler dev --local` (miniflare/workerd) and `wrangler kv ... --local`, both on a
# throwaway --persist-to dir under /private/tmp/claude-501/. Never --remote, never deploy.
# CLOUDFLARE_* credentials in the environment are unset for this run.
#
# Env overrides: OPORT (fake origin, 18977), WPORT (wrangler dev, 18978), IPORT (inspector, 18979),
# KEEP_TMP=1 keeps the temp dir even when everything passes.
set -u

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR" || exit 2
OPORT=${OPORT:-18977}
WPORT=${WPORT:-18978}
IPORT=${IPORT:-18979}
W="$DIR/node_modules/.bin/wrangler"
BASE=/private/tmp/claude-501
mkdir -p "$BASE"
TMP=$(mktemp -d "$BASE/worker-offline-test.XXXXXX") || exit 2
STATE="$TMP/state"          # wrangler dev and wrangler kv both use --persist-to "$STATE"
OLOG="$TMP/origin-reports.log"
WLOG="$TMP/wrangler-dev.log"
KVERR="$TMP/kv-cli.err"
: >"$OLOG"

# ---- safety: nothing in this run can reach the real Cloudflare account ----
unset CLOUDFLARE_API_TOKEN CLOUDFLARE_API_KEY CLOUDFLARE_EMAIL CLOUDFLARE_ACCOUNT_ID CF_API_TOKEN CF_ACCOUNT_ID
export XDG_CONFIG_HOME="$TMP/xdg"   # belt and braces: point wrangler config lookups at an empty dir
export WRANGLER_SEND_METRICS=false
export CI=1                         # no interactive prompts

NPASS=0
NFAIL=0
ORIGIN_PID=""
DEV_PID=""

pass() { echo "PASS  $1"; NPASS=$((NPASS + 1)); }
fail() { echo "FAIL  $1 -- $2"; NFAIL=$((NFAIL + 1)); }
info() { echo "....  $*"; }

# Kill a process and all its descendants (wrangler -> esbuild/workerd).
tree_pids() { local p=$1 c; echo "$p"; for c in $(pgrep -P "$p" 2>/dev/null); do tree_pids "$c"; done; }
kill_tree() {
  local p=$1 pids
  [ -n "$p" ] || return 0
  pids=$(tree_pids "$p")
  kill $pids 2>/dev/null
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    kill -0 $pids 2>/dev/null || return 0
    sleep 0.3
  done
  kill -9 $pids 2>/dev/null
  return 0
}

cleanup() {
  local rc=$?
  kill_tree "$ORIGIN_PID"
  kill_tree "$DEV_PID"
  if [ "$NFAIL" -eq 0 ] && [ "$rc" -eq 0 ] && [ "${KEEP_TMP:-0}" != 1 ]; then
    rm -rf "$TMP"
  else
    echo "logs kept in $TMP (wrangler-dev.log, origin-reports.log, kv-cli.err)"
  fi
}
trap cleanup EXIT
trap 'exit 130' INT TERM

port_listening() { lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }

start_origin() {
  python3 -I "$DIR/fake-origin.py" "$OPORT" "$OLOG" </dev/null >"$TMP/origin.out" 2>&1 &
  ORIGIN_PID=$!
  for _ in $(seq 1 50); do
    curl -s -o /dev/null --max-time 1 "http://127.0.0.1:$OPORT/data.json" && return 0
    kill -0 "$ORIGIN_PID" 2>/dev/null || break
    sleep 0.1
  done
  echo "fake origin did not start:"; cat "$TMP/origin.out"; return 1
}

stop_origin() {
  kill_tree "$ORIGIN_PID"
  wait "$ORIGIN_PID" 2>/dev/null
  ORIGIN_PID=""
  for _ in $(seq 1 30); do port_listening "$OPORT" || return 0; sleep 0.1; done
  return 1
}

# req METHOD PATH [extra curl args...] -> sets CODE; body in $TMP/body, headers in $TMP/hdr
req() {
  local m=$1 p=$2
  shift 2
  : >"$TMP/body"; : >"$TMP/hdr"
  CODE=$(curl -sS -g -o "$TMP/body" -D "$TMP/hdr" -w '%{http_code}' --max-time 20 \
    -X "$m" "$@" "http://127.0.0.1:$WPORT$p" 2>"$TMP/curl.err") ||
    CODE="curl-error($(tr '\n' ' ' <"$TMP/curl.err" | head -c 150))"
}
snip() { head -c 160 "$TMP/body" | tr '\n\r' '  '; }
body_has() { grep -qF -- "$1" "$TMP/body"; }
served_from_snapshot() { tr -d '\r' <"$TMP/hdr" | grep -qi '^x-served-from: *snapshot *$'; }

# Local KV through the wrangler CLI, on the same persisted state wrangler dev uses.
kv() { "$W" kv "$@" --binding CFG --local --persist-to "$STATE" 2>>"$KVERR"; }

trigger_cron() {
  # %2A = '*', '+' = space -> cron "*/10 * * * *"
  local c
  c=$(curl -sS -g -o "$TMP/cron.body" -w '%{http_code}' --max-time 60 \
    "http://127.0.0.1:$WPORT/__scheduled?cron=*/10+*+*+*+*" 2>"$TMP/curl.err") || c="curl-error"
  echo "$c"
}

# q_keys -> prints the number of "q:" keys (or "ERR: ...")
q_keys() {
  kv key list --prefix "q:" | python3 -I -c '
import json, sys
raw = sys.stdin.read()
try:
    print(len(json.loads(raw)))
except Exception:
    print("ERR: " + raw.strip().replace("\n", " ")[:200])'
}

# ------------------------------------------------------------------------------------------------
echo "== worker offline harness (tmp: $TMP)"
if ! grep -q "scheduled" "$DIR/worker.js"; then
  info "NOTE: worker.js has no 'scheduled' handler yet; cron checks will fail"
fi
for p in "$OPORT" "$WPORT" "$IPORT"; do
  if port_listening "$p"; then echo "port $p is already in use; set OPORT/WPORT/IPORT"; exit 2; fi
done
[ -x "$W" ] || { echo "wrangler not found at $W"; exit 2; }

# ---- 1+2. fake origin, seed KV, wrangler dev ----
start_origin || exit 2
info "fake origin on :$OPORT (pid $ORIGIN_PID)"

# Seed BEFORE wrangler dev starts so the very first request already sees it. Reading it back proves
# the CLI writes to $STATE; GET / below proves wrangler dev reads the same $STATE.
kv key put origin "http://127.0.0.1:$OPORT" >/dev/null
got=$(kv key get origin)
if [ "$got" = "http://127.0.0.1:$OPORT" ]; then
  pass "seed: local KV 'origin' = $got"
else
  fail "seed: local KV 'origin'" "read back '$got' (see $KVERR)"
fi

"$W" dev --local --test-scheduled --ip 127.0.0.1 --port "$WPORT" --inspector-port "$IPORT" \
  --persist-to "$STATE" --show-interactive-dev-session=false </dev/null >"$WLOG" 2>&1 &
DEV_PID=$!
up=0
for _ in $(seq 1 120); do
  c=$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "http://127.0.0.1:$WPORT/__harness_probe" 2>/dev/null)
  if [ -n "$c" ] && [ "$c" != "000" ]; then up=1; break; fi
  kill -0 "$DEV_PID" 2>/dev/null || break
  sleep 0.5
done
if [ "$up" != 1 ]; then
  echo "wrangler dev did not come up on :$WPORT. Last log lines:"
  tail -30 "$WLOG"
  exit 2
fi
info "wrangler dev on :$WPORT (pid $DEV_PID)"

# ---- 3. online ----
req GET /
if [ "$CODE" = 200 ] && body_has "LIVE DASH v1" && ! body_has "offline-banner" && ! served_from_snapshot; then
  pass "online GET / -> 200 live page, no banner, not from snapshot"
else
  fail "online GET /" "status=$CODE snapshot-header=$(served_from_snapshot && echo yes || echo no) body='$(snip)'"
fi

req POST /api/report -H "Authorization: Bearer testkey" -H "Content-Type: application/json" \
  --data '{"tool":"claude","session":"online1"}'
if [ "$CODE" = 200 ] && grep -q '"online1"' "$OLOG"; then
  pass "online POST /api/report -> 200, origin received it"
else
  fail "online POST /api/report" "status=$CODE body='$(snip)' origin-log='$(tr '\n' ' ' <"$OLOG" | head -c 200)'"
fi

# ---- 4. cron -> snapshot ----
c=$(trigger_cron)
if [ "$c" = 200 ]; then pass "cron #1 triggered (/__scheduled -> 200)"; else fail "cron #1 trigger" "status=$c body='$(head -c 200 "$TMP/cron.body")'"; fi
snapok=""
for _ in 1 2 3 4 5 6; do
  kv key get snap >"$TMP/snap.json"
  snapok=$(python3 -I -c '
import json, sys
try:
    s = json.load(open(sys.argv[1]))
except Exception as e:
    print("not JSON: " + open(sys.argv[1]).read()[:120].replace("\n", " ")); sys.exit()
p = s.get("pages") or {}
errs = []
if not isinstance(s.get("t"), (int, float)): errs.append("t missing/not a number")
for k in ("/", "/data.json", "/updates"):
    if not isinstance(p.get(k), dict) or "body" not in p[k] or "ct" not in p[k]: errs.append(k + " missing body/ct")
if "LIVE DASH v1" not in str((p.get("/") or {}).get("body", "")): errs.append("/ body lacks LIVE DASH v1")
print("ok" if not errs else "; ".join(errs))' "$TMP/snap.json")
  [ "$snapok" = ok ] && break
  sleep 1
done
if [ "$snapok" = ok ]; then pass "snapshot 'snap' saved with /, /data.json, /updates"; else fail "snapshot 'snap'" "$snapok"; fi

# ---- 5. offline ----
if stop_origin; then info "fake origin stopped (port $OPORT closed)"; else fail "stop origin" "port $OPORT still listening"; fi

t0=$(date +%s)
req GET /
t1=$(date +%s)
if [ "$CODE" = 200 ] && served_from_snapshot; then
  pass "offline GET / -> 200, X-Served-From: snapshot ($((t1 - t0))s)"
else
  fail "offline GET / status/header" "status=$CODE snapshot-header=$(served_from_snapshot && echo yes || echo no) ($((t1 - t0))s) body='$(snip)'"
fi
banner=$(python3 -I -c '
import re, sys
b = open(sys.argv[1], encoding="utf-8", errors="replace").read()
if "LIVE DASH v1" not in b: print("no LIVE DASH v1 in body"); sys.exit()
m = re.search(r"<body[^>]*>\s*<([a-zA-Z0-9]+)\b[^>]*\bid=[\"\x27]offline-banner[\"\x27][^>]*>(.*?)</\1>", b, re.S | re.I)
if not m: print("no element id=offline-banner right after <body>"); sys.exit()
print("ok" if "offline" in m.group(2).lower() else "banner text lacks \"offline\": " + m.group(2)[:80])' "$TMP/body")
if [ "$banner" = ok ]; then pass "offline GET / -> snapshot HTML with offline-banner right after <body>"; else fail "offline GET / banner" "$banner; body='$(snip)'"; fi

for path in /index.html /updates /updates/; do
  req GET "$path"
  if [ "$CODE" = 200 ] && served_from_snapshot && body_has "offline-banner"; then
    pass "offline GET $path -> 200 snapshot with banner"
  else
    fail "offline GET $path" "status=$CODE snapshot-header=$(served_from_snapshot && echo yes || echo no) body='$(snip)'"
  fi
done

req GET /data.json
dj=$(python3 -I -c '
import json, sys
try: d = json.load(open(sys.argv[1]))
except Exception: print("not JSON"); sys.exit()
print("ok" if d.get("dash") == "LIVE DASH v1" else "unexpected JSON")' "$TMP/body")
if [ "$CODE" = 200 ] && served_from_snapshot && [ "$dj" = ok ]; then
  pass "offline GET /data.json -> 200 snapshot JSON"
else
  fail "offline GET /data.json" "status=$CODE snapshot-header=$(served_from_snapshot && echo yes || echo no) json=$dj body='$(snip)'"
fi

req GET /install.sh
if [ "$CODE" = 503 ]; then pass "offline GET /install.sh -> 503"; else fail "offline GET /install.sh" "status=$CODE (want 503) body='$(snip)'"; fi

req POST /api/report -H "Authorization: Bearer testkey" -H "Content-Type: application/json" \
  --data '{"tool":"claude","session":"q1"}'
qj=$(python3 -I -c '
import json, sys
try: d = json.load(open(sys.argv[1]))
except Exception: print("not JSON"); sys.exit()
print("ok" if d.get("ok") is True and d.get("queued") is True else "body " + json.dumps(d))' "$TMP/body")
if [ "$CODE" = 202 ] && [ "$qj" = ok ]; then
  pass "offline POST /api/report (Bearer) -> 202 {ok:true,queued:true}"
else
  fail "offline POST /api/report (Bearer)" "status=$CODE $qj body='$(snip)'"
fi

req POST /api/report -H "Content-Type: application/json" --data '{"tool":"claude","session":"noauth"}'
if [ "$CODE" = 401 ]; then pass "offline POST /api/report without Authorization -> 401"; else fail "offline POST without Authorization" "status=$CODE (want 401) body='$(snip)'"; fi

python3 -I -c 'import sys; sys.stdout.write("{\"tool\":\"claude\",\"session\":\"big\",\"pad\":\"" + "x" * 70000 + "\"}")' >"$TMP/big.json"
req POST /api/report -H "Authorization: Bearer testkey" -H "Content-Type: application/json" --data-binary "@$TMP/big.json"
if [ "$CODE" = 413 ]; then pass "offline POST /api/report body > 65536 -> 413"; else fail "offline POST oversize body" "status=$CODE (want 413) body='$(snip)'"; fi

n=$(q_keys)
if [ "$n" = 1 ]; then pass "exactly 1 'q:' key queued (401/413 requests not queued)"; else fail "queued 'q:' keys" "count=$n (want 1)"; fi

# ---- 6. back online -> replay ----
start_origin || { fail "restart origin" "fake origin did not start"; exit 1; }
info "fake origin restarted (pid $ORIGIN_PID)"
c=$(trigger_cron)
if [ "$c" = 200 ]; then pass "cron #2 triggered (/__scheduled -> 200)"; else fail "cron #2 trigger" "status=$c body='$(head -c 200 "$TMP/cron.body")'"; fi
for _ in $(seq 1 20); do grep -q '"q1"' "$OLOG" && break; sleep 0.5; done
if grep -q '"q1"' "$OLOG"; then
  pass "queued report q1 replayed to origin (with Authorization)"
else
  fail "replay q1" "origin log has no q1: '$(tr '\n' ' ' <"$OLOG" | head -c 200)'"
fi
if grep -q '"noauth"\|"big"' "$OLOG"; then fail "rejected reports" "origin log contains noauth/big — they should never have been queued"; fi
n=""
for _ in 1 2 3 4 5; do n=$(q_keys); [ "$n" = 0 ] && break; sleep 1; done
if [ "$n" = 0 ]; then pass "no 'q:' keys remain after replay"; else fail "'q:' keys after replay" "count=$n (want 0)"; fi

echo "== $NPASS passed, $NFAIL failed"
[ "$NFAIL" -eq 0 ]
