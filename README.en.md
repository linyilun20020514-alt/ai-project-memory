# ai-project-memory

> Let the next agent pick up exactly where the last one left off.

An **Agent Skill** that gives AI coding agents durable, verifiable *project memory*: what was done, what was verified, what is left, and the next step. Survive session loss, model switches and tool switches. It is not a chat-transcript backup and not a knowledge base.

[中文](./README.md) · [MIT License](./LICENSE) · v3.4.1 · Python 3.9+ · stdlib only

## What it solves

Halfway through a long task, the session ends or you switch agents:

- progress lives only in chat history, so the next session starts from zero;
- "I think we edited that file" — which line, was it verified, who accepted it?;
- two agents on the same project keep separate notes that overwrite or contradict each other.

`ai-project-memory` records work facts as **verifiable, append-only local records**. The next agent runs `start`, reads the checkpoint, re-checks the real files, and continues.

## What it is not

- **Not a chat backup** — without host hooks it cannot capture unsaved chat.
- **Not a knowledge base / RAG** — no embeddings, no document ingestion.
- **Not cloud sync / collaboration** — fully local, no network calls, no daemon, no database server.
- **Not a vault / DLP** — memory is **local plaintext**; the sensitive-content filter is heuristic. Never store credentials or personal data.
- **Not an autopilot** — it remembers and hands off; it never runs `git commit/push` or external actions for you.

## How it works

```
you say "continue"
      │
      ▼
apm.py start --project ROOT      ← read-only: checkpoint, rules, pending items
      │
      ├─ user only asked for status → report and stop (awaiting_user)
      │
      ▼
re-check goal / files / rules → continue the authorized work
      │
      ▼
apm.py note --project ROOT       ← append a record + receipt; history is never overwritten
      │
      ▼
next agent → same `start` picks it up
```

- **Record format**: strict JSON records (format 3) stored as `工作区索引/历史/H*.md` or segmented containers (container 4); each record carries a hash chain to its predecessor plus an independent receipt.
- **Write path is conservative**: pre-write validation, cross-process lock, base re-read under lock, atomic publish, read-back verify. Mismatch → `conflict`, never a silent overwrite.
- **Layered reads**: only current rules + current task snapshot by default; history is searched on demand.
- **Sensitive filter**: suspected business numbers, personal data or credentials are rejected with the offending field named.

## Install

This is an [Agent Skills](https://docs.claude.com/en/docs/claude-code/skills) skill (`SKILL.md` + `agents/openai.yaml`).

Copy the `ai-project-memory/` directory from this repo into your host's skills directory, e.g.:

```text
~/.claude/skills/ai-project-memory/
~/.codex/skills/ai-project-memory/
~/.workbuddy/skills/ai-project-memory/
```

> **Keep the skill directory pristine.** `scripts/release.py` validates a strict whitelist (43 files + `assets/release.json`); an extra `README.md` or `.git` inside it fails with "未登记" (unregistered). That is why the repo root holds the README/LICENSE and the skill lives intact in `ai-project-memory/`.

## Quick start

Let `SKILL_DIR` be the installed skill and `ROOT` your project root (absolute path).

```bash
python -B -X utf8 "$SKILL_DIR/scripts/release.py" verify      # verified 3.4.1 43
python -B -X utf8 "$SKILL_DIR/scripts/apm.py" init --project "$ROOT"
python -B -X utf8 "$SKILL_DIR/scripts/apm.py" start --project "$ROOT" --brief
python -B -X utf8 "$SKILL_DIR/scripts/apm.py" note --project "$ROOT" --req-json request.json
python -B -X utf8 "$SKILL_DIR/scripts/apm.py" enable --project "$ROOT"   # append managed block to AGENTS.md
python -B -X utf8 "$SKILL_DIR/scripts/apm.py" disable --project "$ROOT"  # symmetric removal
```

Typical usage is conversational: tell the agent "enable project memory", "save the progress", "switch agent and continue", "continue". The agent reads `SKILL.md` and calls these commands for you.

## Commands

`scripts/apm.py` is the daily entry point (uniform JSON envelope; `ok=false` or a non-zero exit means not confirmed):

| Command | Writes | Purpose |
| --- | --- | --- |
| `start` / `status` / `resume` | no | read the current branch projection; `--brief` is compact |
| `init` | yes | initialize an empty project (segmented container), idempotent |
| `note` / `save` / `checkpoint` | yes | save one record, returns id / receipt / base |
| `enable` / `disable` | yes | append / remove the managed block in `AGENTS.md` (`--dry-run` previews) |
| `search` | no | search verified history |
| `handoff` | no | render a bounded Markdown handoff |
| `verify` / `doctor` | no | integrity checks and health report (never auto-deletes) |
| `backup` / `restore` | yes | back up memory bytes / restore into a new directory |
| `compact` / `migrate` | no | read-only plan; `--apply --destination NEW` writes a new copy |

See [`ai-project-memory/references/apm-v3.md`](./ai-project-memory/references/apm-v3.md) for full semantics.

## Where the data lives

Memory lives **inside your project** under `工作区索引/` (local plaintext, never uploaded automatically):

```text
<your project>/
└── 工作区索引/
    ├── 续接规则-3.4.1.md          ← archival rules for the agent
    ├── 历史/                      ← records (H*.md or segmented container)
    └── AWM/                       ← project.json, v3-identity.json, segments/ …
```

Because it is plaintext, syncing, sharing or committing a project affects privacy. This repo's `.gitignore` ignores `工作区索引/`; decide for your own project.

## Tests

```bash
cd ai-project-memory
python -B -X utf8 scripts/selftest.py
```

389 tests cover record format, hash chain, receipts, fault injection, Windows ACLs, cache, branch identity and legacy repair. Full run takes ~7–8 min on Windows; single modules via `cd scripts && python -B -X utf8 -m unittest test_guard`. CI runs on Ubuntu 22.04 and Windows with Python 3.9 and 3.12. Six >512-byte `TEMP` cases are Windows-only (SQLite's Unix VFS caps database paths at 512 bytes); `test_database_temp_long_ascii` still runs everywhere.

## Compatibility

- Python 3.9+, stdlib only; Windows / macOS / Linux.
- Works with Agent Skills-compatible hosts (Claude Code, Codex, WorkBuddy, …).
- Version 3.4.1; reads legacy records from 1.5.0 onward (format 3 / container 4).
- Git usage is read-only (`symbolic-ref` / `rev-parse` / `for-each-ref` / `ls-files`); it never runs `git add/commit/push`.

## Repository layout

```text
ai-project-memory/                ← repo root
├── README.md / README.en.md
├── LICENSE                       ← MIT
├── .gitignore / .gitattributes
├── .github/workflows/verify.yml  ← CI: manifest verify + tests
└── ai-project-memory/            ← the skill itself (43 files, untouched)
    ├── SKILL.md
    ├── agents/openai.yaml
    ├── assets/ references/ scripts/
```

## Design trade-offs

- **Conservative by default**: memory is only written when the user asks; `disable` removes only its own managed block.
- **Local first**: no network calls (a test asserts no socket use); no auto commit/upload.
- **Fail loud on conflicts**: returns `conflict` / `recovery_required` rather than guessing.
- **Append-only and reversible**: `compact` / `migrate` create new copies; `restore` never overwrites in place.

## Name collision note

Other projects share similar names (e.g. `AI888995/ai-project-memory`, the skill of the same name in `tudoumashu/ai-memory-skillpack`). This is an independent implementation focused on verifiable append-only records with hash-chained receipts and cross-agent handoff.

## License

MIT © 2026 linyilun20020514-alt. Issues and PRs welcome.
