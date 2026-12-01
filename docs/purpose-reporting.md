# Usage by purpose (client side)

Each finished Claude Code session, and each `codex` run started through
`codex-purpose`, is POSTed to `<url>/api/report` with `Authorization: Bearer <key>`:

    {tool, account, purpose, project, tokens_in, tokens_out, minutes, session, ended}

Re-sending a session replaces its earlier report, so the hook is also safe as a Stop hook.

## Install

    bin/ai-purpose-install --url https://HOST:PORT --key KEY   # or omit to be prompted
    bin/ai-purpose-install --dry-run                           # show the plan, change nothing
    bin/ai-purpose-install --config-dir ~/.claude-work         # a CLAUDE_CONFIG_DIR profile
    bin/ai-purpose-install --uninstall                         # remove the hook and /purpose

It writes `~/.ai-purpose.conf` (`{"url","key"}`, mode 600), copies `commands/purpose.md`
to `<config-dir>/commands/`, and adds `bin/ai-purpose-hook` under `hooks.SessionEnd` in
`<config-dir>/settings.json`. That file is backed up first (`settings.json.bak-ai-purpose-*`).
Running it again does not add a second copy. `AI_PURPOSE_URL` / `AI_PURPOSE_KEY` override the file.

## How the purpose is chosen (first match wins)

1. `/purpose <name>` in a session writes `~/.ai-purpose-override/<sha256(cwd)[:32]>`. It counts only
   if that file was written after the session's first transcript entry. So it applies to the session
   that set it, and to later sessions in that folder until the next `/purpose`.
   A session started before the override keeps its own tag.
2. The first line of the nearest `.ai-purpose` file, looking up from the session's cwd.
3. `untagged`.

A name must be lowercase `[a-z0-9-]{1,32}`. Anything else is ignored. `/purpose` with no
argument shows the override and the `.ai-purpose` that apply here.

## Codex

Run `bin/codex-purpose ...` (or alias `codex=codex-purpose`) instead of `codex`. It returns codex's own
exit code. Then it reports the newest `$CODEX_HOME/sessions/**/rollout-*.jsonl` changed during the run,
using the last `total_token_usage`. The account is the `email` claim from `auth.json`'s id_token.
Set `CODEX_BIN` if `codex` is not on PATH.

## Failure handling

The send times out after 5 s. A failed report goes to `~/.ai-purpose-queue.jsonl` (mode 600, one
entry per session). Every later run sends the queue first. The hook always exits 0 and writes
nothing to stdout. `AI_PURPOSE_DEBUG=1` prints the report to stderr.
