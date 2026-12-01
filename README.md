# ai-accounts

Local dashboard that tracks Claude Code and Codex usage across multiple accounts
on one machine. Runs as a web app on http://127.0.0.1:8787.

- `bin/ai-usage` — the tool + dashboard (Python stdlib only)
- `bin/ai-login` — helper to sign an account into its own profile
- `env.sh` — `claude-<acct>` / `codex-<acct>` launchers
- `deploy/` — LaunchAgent to run the dashboard at login

Credentials live in the macOS Keychain (Claude) or per-profile `auth.json`
(Codex) and are **never** part of this repo — see `.gitignore`.

## Sharing it on your WiFi

The LaunchAgent starts it with `--host 0.0.0.0`, so colleagues on the same network
can **view** it at `http://<hostname>.local:8787` (the Bonjour name survives the
IP changing when you switch networks; the raw IP does not).

- **View-only for everyone else.** Every control (add / remove / sign in /
  submit code / suggestion checkboxes) is accepted only from `127.0.0.1`; a
  request from any other address is refused. Do the controls on the host Mac.
- **http and https both work on the one port.** The server looks at the first byte
  of each connection (`0x16` = TLS) and answers either. `https://` shows a
  one-time "connection is not private" page because the certificate is
  self-signed — choose Advanced → Proceed. Without this, a browser that
  upgrades to `https://` hit a hard `ERR_SSL_PROTOCOL_ERROR` with nothing to click.
- The certificate and key are generated on first start into `tls/` (gitignored,
  key mode 600). Delete that folder to regenerate.
- The host Mac must be awake and on the same network as the viewer. On macOS
  defaults it idle-sleeps about a minute after the display turns off, and the
  dashboard is unreachable while it sleeps. **Optional:** a second LaunchAgent
  (`deploy/local.ai-accounts.keepawake.plist`) runs `caffeinate -i -s` to prevent
  that. It is NOT installed by default (the host owner removed it: it keeps the Mac
  awake and drains the battery), and it cannot beat a closed laptop lid. Install it
  only if you want the dashboard reachable all day; stop it with
  `launchctl bootout gui/$(id -u)/local.ai-accounts.keepawake`.
- **A busy Mac never makes the page hang.** The data is served from the last scan,
  and a stale cache is refreshed in the background (`RowCache`). Before this, the
  scan ran inside whichever request found the cache stale and held a global lock,
  so on a loaded Mac (a scan took 16 s at load average 25+) every viewer queued
  behind it and the site looked down. Now the load only delays how fresh the numbers
  are; Sync now, adding/removing an account and signing in still wait for a fresh scan.

## A Codex account whose sign-in has expired

Codex has no usage endpoint, so the dashboard asks each Codex account once an hour (a tiny
`codex exec`) and reads the `rate_limits` that come back. When a login has expired the
probe is refused (HTTP 401) and carries no numbers. The row then:

- **keeps its last good reading** instead of "no data" - found by searching back up to 800
  probes, not just the newest few - dimmed, and counted in the section's "N behind";
- explains itself on **hover** over the account name ("Sign-in expired. It is showing its
  last reading, 2d ago. ...");
- is left out of the "Use first" suggestion.

Only a refused login counts (401, "sign in again", an expired or revoked token). A one-off
network failure keeps the last reading but does not mark the row.

**To fix it:** click the sign-in icon on that row and sign in as that account in the page
that opens, then click the section's sync icon to take a reading now (otherwise the next
hourly probe does). The page reports "signed in" only once the new credential has actually
been written - not merely because the old one is still on disk.

## The "Free reset" column

Anthropic's **"Reset for free"** (a one-time limit refill, offered through 22 Oct 2026) is
shown only on claude.ai > Settings > Usage > "Limit resets". It is not in Claude Code and
not in the usage API this dashboard reads, and claude.ai refuses non-browser clients. So the
column shows a status the dashboard has **saved** per account (`.free-reset.json`,
gitignored): **Yes** (with "until 22 Oct"), **No**, or **?** (not checked yet).

- **Fill it:** sign in to claude.ai as the account in a normal Arc window (private windows
  are not scriptable), then run `bin/ai-free-reset-check`. It works out which dashboard
  account is signed in, reads the "Limit resets" text (read-only: one new tab, closed
  afterwards, nothing clicked) and saves Yes / No. It saves only a clearly recognised
  answer for exactly one matching account. `--dry-run` reads without saving.
- **Or set it by hand:** click the pill on the host Mac to cycle ? > Yes > No. Like every
  control, this works only from `127.0.0.1`; viewers on the WiFi see the status but cannot
  change it.
- A **No** never changes back (a reset is one-time). A **Yes** shows the card's own expiry
  ("expires Oct 23"), names the kind of reset in its tooltip (a **Full reset** or a **5-hour
  reset** - an account can hold one of each), and turns to "Expired" the day after that date.

## "Used on (this week)": usage by purpose

Each Mac's purpose hook POSTs one report per session to `/api/report` with
`Authorization: Bearer <key>`. The key is created on first start in
`~/.ai-accounts/.report-key` (mode 600, gitignored); copy it on this Mac with
`curl http://127.0.0.1:8787/api/report-key`. Body: `tool` (claude|codex),
`account` (email), `purpose`, `project`, `tokens_in`, `tokens_out`, `minutes`,
`session`, optional `ended` (ISO). A later report for the same session replaces
the earlier one. Reports live in `.reports.jsonl` (gitignored); the page shows
the last 7 days per account.

`/api/report` is the only write route accepted from other machines. Any request
carrying `Cf-Connecting-Ip`, `Cf-Ray`, `X-Forwarded-For` or `X-Forwarded-Host`
(e.g. via a Cloudflare tunnel) is treated as remote: no controls.
