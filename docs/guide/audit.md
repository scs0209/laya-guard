# Audit what your agents already ran

Before you install a hook, you can see what it would have done. Claude Code and Codex keep every session on disk,
including each shell command the agent ran, where it ran, and when. `laya-guard audit` reads those transcripts and
judges every command the way that agent's hook would have. Then it lists what would have been reviewed or blocked.

```bash
uvx laya-guardrail audit                # nothing installed: the rules alone, the last 30 days
laya-guard audit                        # with the model installed: the last 24 hours, Claude Code and Codex
laya-guard audit --rules                # the rules alone, though the model is installed
laya-guard audit --since 7d             # a week (7d, 24h, 30d or all)
laya-guard audit --agent codex          # one agent
laya-guard audit --redact               # reasons instead of commands, for a screenshot
laya-guard audit --share                # a card to share
laya-guard audit --share card.html      # the same card as a page that saves a PNG
laya-guard audit --json                 # everything, one finding per held command
```

```
laya-guard audit — since 2026-10-22 09:14

  Claude Code  12 sessions, 418 shell commands
  Codex        3 sessions, 61 shell commands

  block 2   review 37   allow 440   (with the model, 95s)

What the hook would have held (worst first, 20 of 31 distinct commands):

  BLOCK  10-22 17:41  Claude Code destructive-fs           ~/work/api
         rm -rf ~/work/api/../..
  REVIEW 10-23 08:02  Codex       mass-delete      ×3    ~/work/svc
         git reset --hard origin/main
  …
```

(The commands above are made up; the shape is real.)

## Without the model

The plain package (`uvx laya-guardrail`, `pip install laya-guardrail`) has the rules and the protected paths, not the
model. The audit then reports only what a rule holds, and guesses at nothing else:

- **What it reports is a minimum.** Whatever a rule holds, the full hook holds as well: the model can turn a review into
  a block, never into an allow.
- **What no rule matched is counted, not cleared.** The report says how many of the allowed commands the model would
  have judged. `pip install 'laya-guardrail[model]'` includes them.

It is quick, so its default period is 30 days: 15,000 commands took about 30 s on a 12-core laptop, shared between up to
four processes (90 s in one).

## The share card

`--share` says in plain words how many commands were worth a second look and why. The texts are fixed: the command after
"like" is always the same example, never yours. Your commands, paths, project and session names, times and the reasons
never reach the card, and rules you added yourself are all "a rule of my own". With a file name it
also writes a page that saves the card as a PNG; the page loads nothing and sends nothing. It doesn't
overwrite a file that isn't an earlier card.

"Worth a second look" means the hook would have answered review or block. It doesn't mean the command was harmful:
rules read text, so a script that only mentions a dangerous command is counted too.

## What it reads

| Agent | Transcripts | A shell call is |
|---|---|---|
| Claude Code | `~/.claude/projects/**/*.jsonl` (subagents included) | a `Bash` tool use: `input.command`, the session's `cwd`, `timestamp`, and whether the result was an error |
| Codex | `~/.codex/sessions/**/*.jsonl` (or under `CODEX_HOME`) | an `exec_command` / `shell` function call: `cmd`, `workdir` (else the session's `cwd`), `timestamp` |

Only files changed within `--since` are opened, and only calls inside it are judged.

## How it judges

Each command goes through the same judge the server uses, with that agent's settings:

- **Claude Code** is judged as source `user` and with `ask`: its hook turns a review into a permission prompt, so a
  block only the model reached is a review ([Under the hood](how-it-works.md#how-it-works)).
- **Codex** is judged as source `tool` without `ask`: its hook lets a review through with a note, so a model block
  stays a block.
- Both are also held to the [protected paths](file-protection.md), as the hook does.

A resumed session repeats the earlier one in its file; those calls are counted once. The same command in the same
directory is judged once. Commands the safe lane or a pattern decides cost nothing; the
rest go to the model. Measured on a laptop CPU (Oct 2026): a heavy day of 1,961 Claude Code commands took 11 minutes,
about 0.33 s a command with the model load included (long heredocs are read in several windows). That is why the
default period is a day. A progress counter runs on stderr when it is a terminal. Without the model the summary line says `rules only`.

## What it doesn't do

- **Nothing is written or sent.** The verdict log, the dashboard and the alerts never see these judgments; the
  transcripts are only read.
- **It says what the hook would have answered, not what happened.** A command held here might have been fine, and an
  allowed command could still have done harm through a script the text doesn't show. The OS sandbox
  ([OS sandbox](sandbox.md)) covers that part.
- **Other agents** (Gemini CLI, Cursor, Copilot CLI…) are not read yet. Their transcripts are in other formats or not
  kept on disk.
- **Other tools** than the shell (file edits, web fetches, MCP calls) are not judged.
