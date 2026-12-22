# skill-smith

A [Claude Code](https://code.claude.com/docs) skill that finds corrections you keep repeating across sessions and turns them into permanent rules. Every rule needs your approval first.

If you have told Claude "no, use pnpm" in two different sessions, it proposes one line for that project's `CLAUDE.md`, with the dates, your quotes and an exact diff.

## Install

```bash
git clone https://github.com/niiutaa/skill-smith.git ~/.claude/skills/skill-smith
```

Needs Python 3.9 or newer and nothing else. Developed against Claude Code 2.1.339 on macOS.

## Use

| Command | What it does |
|---|---|
| `/skill-smith` | Scans new messages and proposes up to 5 rules. You approve, edit, reject or postpone each one |
| `/skill-smith review` | Lists active rules and flags stale, conflicting or ineffective ones |
| `/skill-smith undo` | Reverses the last applied change |

It runs only when you type the command.

## How it works

Scripts do what has to be exact: extracting your messages, redacting, counting, backups, undo. Claude does what needs judgement: deciding what counts as a correction, grouping, and wording the rule.

- A rule is proposed after the same correction in 2 separate sessions, or once if you said it should always apply.
- Every quote is checked against what you typed. Pasted text, code blocks, quoted text, tool output and subagent messages don't count as evidence.
- Messages are tracked one by one, so resumed sessions are picked up and forked copies aren't counted twice.
- A rejected or undone rule comes back only if you make the correction again.
- Only `CLAUDE.md`, `CLAUDE.local.md`, `AGENTS.md`, `.claude/rules/` and `SKILL.md` files can be written. Settings and hooks can't.
- Undo restores the original bytes. If you edited the file since, it stops and shows you the difference first.

## Privacy

- The skill makes no network requests of its own, and transcripts are only read. The ledger, scan state and backups stay in `~/.claude/skill-smith/`, readable only by you.
- **Claude reads the extracted messages to judge them**, so they go to the model like anything else in a session.
- Secrets and personal data with a recognisable shape (keys, passwords, emails, phone and card numbers, and so on) are redacted before Claude sees them and again before anything is saved. **Names and other free-form details can't be detected this way.** Claude is told to leave them out, so check the wording before you approve it.
- Backups are exact copies of your rules files and are not redacted.

## Limits

- Claude Code's transcript format is internal and can change. If the script doesn't recognise it, it stops or lists the files it skipped.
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
