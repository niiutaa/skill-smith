# skill-smith

Finds corrections you keep repeating to Claude, ChatGPT and Codex and turns them into permanent rules. Every rule needs your approval first. It runs as a [Claude Code](https://code.claude.com/docs) skill.

If you have told Claude "no, use pnpm" in two different sessions, it proposes one line for that project's `CLAUDE.md`, with the dates, your quotes and an exact diff.

## Supported apps

| App | Your past messages | Your rules |
|---|---|---|
| Claude Code | Found automatically | Written to `CLAUDE.md`, `AGENTS.md`, rules or a skill |
| Codex | Found automatically | Written to `AGENTS.md` |
| Claude chat | From a data export | You paste them into Settings > Your Claude (or Account) > Instructions |
| ChatGPT | From a data export | You paste them into Settings > Personalization > Custom instructions |

A correction made in two different apps counts as the same correction. One approval can cover several apps.

For the chat apps, request a data export in the app's settings, then run `/skill-smith import FILE` with the `.zip` or `conversations.json` you receive. A newer export only adds new messages.

## Install

You need a [license](#license) to install and use skill-smith.

```bash
git clone https://github.com/niiutaa/skill-smith.git ~/.claude/skills/skill-smith
```

Needs Python 3.9 or newer and nothing else. Developed against Claude Code 2.1.339 on macOS.

## Use

| Command | What it does |
|---|---|
| `/skill-smith` | Scans new messages and proposes up to 5 rules. You approve, edit, reject or postpone each one |
| `/skill-smith all` | The same, without the size limit for one scan |
| `/skill-smith import FILE` | The same, including a Claude or ChatGPT export |
| `/skill-smith review` | Lists active rules and flags stale, conflicting or ineffective ones |
| `/skill-smith undo` | Reverses the last applied change |
| `/skill-smith undo RULE` | Reverses one rule and leaves the others in place |

It runs only when you type the command.

## How it works

Scripts do what has to be exact: extracting your messages, redacting, counting, backups, undo. Claude does what needs judgement: deciding what counts as a correction, grouping, and wording the rule.

- A rule is proposed after the same correction in 2 separate sessions, or once if you said it should always apply.
- Every quote is checked against what you typed. Pasted text, code blocks, quoted text, tool output and subagent messages don't count as evidence.
- Each scan reads the newest sessions first, up to about 144,000 characters, and the next scan continues with older ones. Plain go-aheads such as "yes, do it" are skipped to save usage.
- Messages are tracked one by one, so resumed sessions are picked up and forked copies aren't counted twice.
- A rejected or undone rule comes back only if you make the correction again.
- Only `CLAUDE.md`, `CLAUDE.local.md`, `AGENTS.md`, `.claude/rules/` and `SKILL.md` files can be written. Settings and hooks can't.
- Undo restores the original bytes, and tells you what to remove from a chat app. If you edited the file since, only the rule is taken out and your edits stay. If you edited the rule itself, it stops and shows you the difference first.

## Privacy

- The skill makes no network requests of its own, and transcripts are only read. The ledger, scan state and backups stay in `~/.claude/skill-smith/`, readable only by you.
- **Claude reads the extracted messages to judge them**, so they go to Anthropic like anything else in a session. That includes messages you wrote to ChatGPT or Codex.
- Secrets and personal data with a recognisable shape (keys, passwords, emails, phone and card numbers, and so on) in English and Russian are redacted before Claude sees them and again before anything is saved. **Names and other free-form details can't be detected this way.** Claude is told to leave them out, so check the wording before you approve it.
- Backups are exact copies of your rules files and are not redacted.

## Limits

- These apps' formats are not official interfaces and can change. If the script doesn't recognise one, it stops or lists the files it skipped.
- **The ChatGPT reader has only been tested on synthetic data**, built from the commonly documented export format. The other three were checked against real data.
- Codex compresses older sessions. Reading them needs Python 3.14, the `zstd` command, or `python3 -m pip install zstandard`. Otherwise the scan tells you how many it skipped.
- Rules in chat apps can't be checked automatically, so `review` asks you about them.
- Claude Code deletes terminal transcripts after 30 days by default, so run the skill at least monthly.
- Pastes are recognised by the tags the Claude desktop app adds. Elsewhere, only long pastes are caught (over 1,500 characters or 25 lines). A short untagged paste can look like typed text.

## Tests

```bash
python3 -m unittest discover tests
```

These cover the scripts using synthetic transcripts. To test Claude's judgement as well, install the skill, log in to the `claude` command and run the live test, which uses your account:

```bash
python3 tests/live_test.py
```

## License

Copyright (c) 2026 Nikita. All rights reserved.

skill-smith is not free software. You may read the code here, but any use, personal or commercial, needs a paid license or written permission, and so does copying, modifying or redistributing it. See [LICENSE](LICENSE), and [open an issue](https://github.com/niiutaa/skill-smith/issues) to get a license.
