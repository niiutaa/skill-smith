# skill-smith

Finds corrections you keep repeating to Claude, ChatGPT, Codex and other AI apps and turns them into permanent rules. Every rule needs your approval first. It is an [Agent Skill](https://agentskills.io) for macOS, Windows and Linux.

If you have told Claude "no, use pnpm" in two different sessions, it proposes one line for that project's `CLAUDE.md`, with the dates, your quotes and an exact diff.

## Where it learns from, and where rules go

| App | Your past messages | Your rules |
|---|---|---|
| Claude Code | Found automatically | Written to `CLAUDE.md`, `AGENTS.md`, rules or a skill |
| Codex | Found automatically | Written to `AGENTS.md` |
| Claude chat | From a data export | You paste them into Settings > Your Claude (or Account) > Instructions |
| ChatGPT | From a data export | You paste them into Settings > Personalization > Custom instructions |
| Other AI apps | From a chat saved as JSON messages with `role` and `content` | You paste them into that app's custom instructions |

A correction made in two different apps counts as the same correction. One approval can cover several apps.

## Install

You need a [license](#license) to install and use skill-smith. It needs Python 3.9 or newer and nothing else. On Windows, get it from [python.org](https://www.python.org/downloads/) if `py` or `python` doesn't run.

These commands work in a Mac or Linux terminal and in Windows PowerShell.

**Claude Code**

```bash
git clone https://github.com/niiutaa/skill-smith.git "$HOME/.claude/skills/skill-smith"
```

**Codex**, and other apps that read the shared `.agents/skills` folder

```bash
git clone https://github.com/niiutaa/skill-smith.git "$HOME/.agents/skills/skill-smith"
```

**Claude chat and ChatGPT**: download [skill-smith.zip](https://github.com/niiutaa/skill-smith/raw/main/dist/skill-smith.zip), don't unpack it, and upload it where the app adds skills:
- Claude: Customize > Skills > + > Create skill > Upload a skill. Newer versions: Plugins > Add. Code execution must be turned on.
- ChatGPT: Skills > Add > Upload from your computer, if your plan offers it.

## Use

In Claude Code, type the commands below. In Codex, write `$skill-smith` instead of `/skill-smith`. In a chat app, attach your data export and write "use skill-smith".

| Command | What it does |
|---|---|
| `/skill-smith` | Scans new messages and proposes up to 5 rules. You approve, edit, reject or postpone each one |
| `/skill-smith all` | The same, without the size limit for one scan |
| `/skill-smith import FILE` | The same, including an export from a chat app |
| `/skill-smith review` | Lists active rules, shows whether you still had to repeat the correction, and flags stale, conflicting or ineffective ones |
| `/skill-smith undo` | Reverses the last applied change |
| `/skill-smith undo RULE` | Reverses one rule and leaves the others in place |

It runs only when you ask for it.

For Claude chat and ChatGPT, request a data export in the app's settings. You get a `.zip` or `conversations.json`. A newer export only adds new messages.

**In a chat app, keep the memory file.** Chat apps delete files after the chat, so skill-smith ends by giving you `skill-smith-memory.json`. Attach it next time, or it won't remember what it read and what you decided. The same file moves its memory between computers: ask it to "pack" on one and "unpack" on the other.

## How it works

Scripts do what has to be exact: extracting your messages, redacting, counting, backups, undo. The AI does what needs judgement: deciding what counts as a correction, grouping, and wording the rule.

- A rule is proposed after the same correction in 2 separate sessions, or once if you said it should always apply.
- Every quote is checked against what you typed. Pasted text, code blocks, quoted text, tool output and subagent messages don't count as evidence.
- Each scan reads the newest sessions first, up to about 144,000 characters, and the next scan continues with older ones. It reads only your own words, and looks up what the AI did before a message only when it might be a correction. That keeps usage low: about 1,000 messages fit in one scan.
- Go-aheads such as "yes, do it", runs started by scripts, and the same text sent again after a failed session are not counted.
- Messages are tracked one by one, so resumed sessions are picked up and forked copies aren't counted twice.
- A rejected or undone rule comes back only if you make the correction again.
- Only `CLAUDE.md`, `CLAUDE.local.md`, `AGENTS.md`, `.claude/rules/` and `SKILL.md` files can be written. Settings and hooks can't.
- Undo restores the original bytes, and tells you what to remove from a chat app. If you edited the file since, only the rule is taken out and your edits stay. If you edited the rule itself, it stops and shows you the difference first.

## Privacy

- The skill makes no network requests of its own, and transcripts are only read. The ledger, scan state and backups stay in `~/.claude/skill-smith/`, readable only by you (on Windows, that depends on your user folder being private, which is the default).
- **The AI reads the extracted messages to judge them**, so they go to the company behind the app you run it in, such as Anthropic or OpenAI. That includes messages you wrote in the other apps.
- Secrets and personal data with a recognisable shape (keys, passwords, emails, phone and card numbers, and so on) in English and Russian are redacted before the AI sees them and again before anything is saved. **Names and other free-form details can't be detected this way.** The AI is told to leave them out, so check the wording before you approve it.
- The memory file holds your redacted quotes, rules and shortened folder paths. Treat it as private.
- Backups are exact copies of your rules files and are not redacted.

## Limits

- These apps' formats are not official interfaces and can change. If the script doesn't recognise one, it stops or lists the files it skipped.
- **The ChatGPT reader has only been tested on synthetic data**, built from the commonly documented export format, and so has the one for other AI apps. The other three were checked against real data.
- The scripts are tested automatically on Windows, macOS and Linux. Running the whole skill inside Codex, Claude chat and ChatGPT has not been tested yet: only that Codex finds it, and that the uploadable package works from an empty folder with a real Claude export.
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

After changing `SKILL.md` or a script, rebuild the uploadable package with `python3 tools/package.py`.

## License

Copyright (c) 2026 Nikita. All rights reserved.

skill-smith is not free software. You may read the code here, but any use, personal or commercial, needs a paid license or written permission, and so does copying, modifying or redistributing it. See [LICENSE](LICENSE), and [open an issue](https://github.com/niiutaa/skill-smith/issues) to get a license.
