# AI Usage Tracker: team setup

Each Claude Code session you finish (and each Codex run started through `codex-purpose`)
sends a small report to the team dashboard. The report says which account the session used,
what the work was for, and how many tokens it took. It holds **counts only**: no prompts,
no code, no file contents.

Setup takes about 5 minutes per Mac.

## What you need

- A Mac with **Claude Code** signed in, and/or **Codex**
- **git** and **python3** (`python3 --version` should print 3.9 or newer)
- Two things from Cresswell, sent to you privately:
  1. **Dashboard address**: currently `https://nexxa-ai-usage-tracker.nexxa-ai-usage-tracker.workers.dev`
  2. **Report key**: a long secret string. Don't post it in a group chat or commit it anywhere.
- Access to the GitHub repo `Cresswell-0301/ai-accounts`. Ask Cresswell to add you if the clone fails.

## Quick install (no git clone)

One command downloads the reporter into `~/.ai-purpose` and installs it:

```bash
curl -fsSL https://nexxa-ai-usage-tracker.nexxa-ai-usage-tracker.workers.dev/install.sh | bash -s -- --key PASTE_KEY_HERE
```

Then skip to step 3. To update later, run the same command again. Steps 1–2 below are the
alternative for anyone who prefers a git clone.

## 1. Get the code

```bash
git clone https://github.com/Cresswell-0301/ai-accounts ~/.ai-accounts
```

If you already have it:

```bash
git -C ~/.ai-accounts pull
```

## 2. Install the reporter

Check first what it will change (this changes nothing):

```bash
~/.ai-accounts/bin/ai-purpose-install --dry-run
```

Then install it, with your address and key:

```bash
~/.ai-accounts/bin/ai-purpose-install --url https://nexxa-ai-usage-tracker.nexxa-ai-usage-tracker.workers.dev --key PASTE_KEY_HERE
```

The installer:
- saves the address and key in `~/.ai-purpose.conf` (only you can read it);
- adds the `/purpose` command to Claude Code;
- adds an end-of-session hook to `~/.claude/settings.json`. It backs that file up first, keeps
  your other settings, and doesn't add the hook twice if you run it again.

**Using more than one Claude profile** (a `CLAUDE_CONFIG_DIR` folder)? Run the install once for
each profile:

```bash
~/.ai-accounts/bin/ai-purpose-install --config-dir ~/.claude-work --url ADDRESS --key KEY
```

## 3. Tag your work

The purpose is chosen in this order:

1. **`/purpose testing`** typed in a Claude Code session. It applies to that session, and to later
   sessions in the same folder until you change it. Type `/purpose` with nothing after it to see the
   current purpose.
2. **A `.ai-purpose` file** in the project folder (or any folder above it), with the purpose on its
   first line:
   ```bash
   echo development > ~/projects/my-app/.ai-purpose
   ```
3. Otherwise the work shows as **untagged**.

Use the team's shared names so the dashboard groups them together:

| Purpose | Use it for |
|---|---|
| `development` | building new features |
| `fix` | fixing bugs, errors, broken things |
| `testing` | writing or running tests, QA, UAT |
| `review` | code review, PR checks |
| `docs` | writing documents, specs, reports |
| `research` | exploring, reading, prototypes |

**Or let it decide:** `echo auto > ~/.ai-purpose` makes every untagged session pick one of
these from what it did (ran tests → testing, read PRs → review, edited docs → docs, changed
code for something broken → fix, other code changes → development, only read → research).

A purpose is lowercase letters, numbers and `-` only, up to 32 characters.

## 4. Codex (optional)

Codex can't report on its own, so start it through the wrapper:

```bash
~/.ai-accounts/bin/codex-purpose
```

It accepts every `codex` argument. To make it the default, add this line to `~/.zshrc`:

```bash
alias codex="$HOME/.ai-accounts/bin/codex-purpose"
```

## 5. Check it works

1. Open Claude Code in a project, type `/purpose testing`, ask it anything, then exit.
2. Open the dashboard address. Your account's row should show a bar in the
   **Used on (this week)** column.

If nothing shows up:
- **`~/.ai-purpose-queue.jsonl` exists** → the dashboard couldn't be reached, or the key is wrong.
  Check the address opens in a browser, then run the install again with the right `--url` / `--key`.
- **No queue file** → check the hook is installed:
  `grep ai-purpose-hook ~/.claude/settings.json` should print a line.

## When the dashboard address changes

The current address is temporary and changes whenever Cresswell's Mac restarts. When you get a
new one, run the install again with the new `--url`. Nothing is lost while the address is wrong:
reports wait in `~/.ai-purpose-queue.jsonl` and are sent after your next session ends.

## Uninstall

```bash
~/.ai-accounts/bin/ai-purpose-install --uninstall
```

## Questions

- **Can others see my prompts or code?** No. Only account email, purpose, project folder name,
  token counts, session length and the account's limit reading (used %, renew time) are sent.
  No sign-in token is ever sent.
- **What does "↑ reported" on a row mean?** That row's weekly limit and renew time came from your
  Mac's report, because it was newer than the dashboard's own reading. Reports keep a row current
  even when the dashboard Mac can't read that account itself. Already installed? Run the install
  command again to get this.
- **Will it slow down or break Claude Code?** No. It runs once after a session ends, gives up after
  5 seconds, and never blocks the session.
- **Why are the token numbers so big?** They include cached context, which Claude rereads on every
  turn. Compare the percentages between purposes, not the raw totals.
