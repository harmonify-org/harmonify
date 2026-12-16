# AGENTS.md

Notes for a coding agent working on a harmonify checkout. The developer you work for can override any of them. If one
gets in the way of the task, say so and get their yes before you break it.

## What harmonify is

A command-line tool that migrates Android and iOS apps to HarmonyOS on the user's own computer (Windows or Linux on x64,
or a Mac with Apple silicon; iOS apps only on the Mac). It drives the user's own Claude Code or Codex (with Claude, GPT
or the user's own AI service) until the new app is built, signed, installed on a HarmonyOS phone and checked against the
original, then writes a report that says plainly what works, what differs and what it couldn't check. Four promises:

1. Correct migration first, as fast and cheap as possible. A change to the run is judged on quality, time and token
   cost, as pass or fail: the verdicts in `features.json`, reopened rows, the final build and install.
2. Safe on the user's computer. Nothing reaches an AI provider before consent. The agent never holds signing files or
   passwords (the relay signs and installs for it), secrets never reach logs, reports or prompts, and files the AI may
   not read (key stores, private keys, credential files, secret values) are left out of its copy. Everything the AI
   runs or builds runs in a sandbox made from the system's own protection, with harmonify's deny rules on top of each
   AI tool's own defaults: it changes only its migration's folder and can't see saved logins, SSH keys or signing
   files. No sandbox, no AI. Only on older Windows do its commands keep internet access.
3. Every system and every app: three systems, Android and iOS, apps of any size and style. Most bugs are changes that
   work on the one path someone tried and fail on the others.
4. Reliable and transparent. A migration survives an update, a closed window, a lost phone or network: it continues
   where it stopped, and saved settings and migrations upgrade on their own. The screen and the report show only what
   harmonify itself saw, and say plainly what it couldn't do or check instead of guessing.

## Setup and checks

- `uv sync --locked` installs (Python 3.12+). `uv run harmonify ...` runs the checkout, only with a scratch settings
  folder (below). Continue a stopped migration with `harmonify migrate <folder name>` (or `<project folder>
  --continue`); the project folder alone always starts a new one. `python -I -m harmonify.report <migration folder>`
  only rebuilds the report. A second checkout is a `git worktree` outside the system temp folder, deleted after.
- While you work, run ruff and only the test files beside your change, with a fresh `--basetemp` on a disk with room
  (a full temp disk can make loop tests pass without running; work folders are left read-only). On Linux cap real
  memory, never with `ulimit -v` (it stops Codex's and Java's tools; macOS refuses it). `-n 4 --dist worksteal`
  runs them in parallel.

  ```sh
  uvx ruff@0.17.3 check .
  B=$HOME/.cache/pytest-$$; systemd-run --user --scope -q -p MemoryMax=4G -p MemorySwapMax=0 uv run pytest -q tests/test_<touched>.py --basetemp=$B
  chmod -R u+w $B; rm -rf $B
  ```

- The full gate, once at the end: `uv sync --locked && uvx ruff@0.17.3 check . && uv run pytest -q --tb=line`. If
  your report depends on a long run you started, wait for it to finish; don't hand back "still running".
- Tests follow [CONTRIBUTING.md, Tests](CONTRIBUTING.md#tests): few, written from the requirement before the code.

## Layout and how a run works

Under `src/harmonify/`: `cli/` (a module per command; exit 0 ok, 1 failed, 2 usage, 130 Ctrl+C), `setup/`,
`consent.py`, `config.py` (settings, one locked writer), `doctor.py`, `update.py`, `uninstall.py`; `migration/` (one
run; only `layout.py` knows the folder layout); `ai/` (the `claude_code` and `codex` backends behind one small
interface); `agent/` (`hmfy`, `harmonify-build`: standard library only, started isolated by `src/harmonify_tools`);
`android/`, `ios/`; `devices/` (`hdc`, `adb`, `simctl`); `toolchain/` (downloaded tools, pinned and checked);
`report/` (plain facts, every HTML value escaped); `messages/` (English and Chinese, `printable()` for untrusted
text); `terminal/`; `system/` (OS probes and services); `templates/` (the app template). Also `installers/`, `tests/`.

`setup` saves each answer at once in the settings folder (`~/.harmonify`, Windows `%ProgramData%\Harmonify\settings`,
or `$HARMONIFY_CONFIG_DIR`). `migrate` makes or continues `<migrations_dir>/<App>_<YYYYMMDD-HHMMSS>/` with a read-only
copy of the source app (the original), runs the original beside the HarmonyOS phone, has read-only sessions write the
feature list (`features.json`), then runs rounds (one session of `--ai claude` or `gpt` each) toward `GOAL.md` until
`JOURNAL.md` says DONE, judged from harmonify's own facts, never the agent's words. The agent works through `hmfy`; the
relay signs and installs. At the end harmonify builds, installs and checks the app itself and writes the report.

## Rules on a shared machine

- Other agents, migrations, Gradle daemons, VMs and phones may share this computer. Stop only a process whose PID
  you saved when you started it, never one found by name, path or folder (`pkill -f`, `pgrep | kill`, `taskkill /IM`).
  For your Gradle, `gradle --stop` with its `GRADLE_USER_HOME`, then check no Java of yours is left.
- Never write the real state: the settings and migrations folders, the OS password store, the AI tools' logins and
  settings, your harness's data. Any harmonify code outside pytest writes it. For a real run, point
  `HARMONIFY_CONFIG_DIR` at a folder private to you, outside the system temp folder, whose `config.json` sets
  `migrations_dir` inside it, and check the migration folder lands there first. A Claude run is refused while
  `ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN` or `CLAUDE_CODE_USE_*` is set: use Codex, or unset them for that one
  command. Never change the developer's own setup.
- Builds and migrations take several GB of memory each: check free memory first, and ask when it is short. A run that
  must outlive your session runs detached (Linux: `systemd-run --user --unit=<name> --collect --same-dir <cmd>`).
- Every phone command takes that phone's lock; never take a phone someone else's run is using. Never read or print
  signing files, key stores, `.env` files, AI tool logins or the environment.
- On any machine but the developer's own: record its state, work in one dated probe folder, log every change outside
  it, undo and compare at the end, and ask before anything you can't undo.

## Before you call it done

Go through every path the change can reach and say which mattered: the entry points (`migrate`, `setup`, `config`,
`doctor`, `status`/`list`, `install`, the live screen, a pause's offers); Windows, Linux and macOS, with the installers,
`update` and `uninstall`; Claude Code and Codex (each with its own files, errors and tested versions, consent per
provider; "not supported" is an answer); Android and iOS (own reader, build, device, anchors, goal text); the agent's
side (`hmfy`, `harmonify-build`, always in English); a Chinese twin in `messages/zh.py` for every new English text in
`messages/en.py`; old saves upgrading silently (one an older harmonify can't read is a breaking change); a way back
(what turns on turns off and shows in `config` and `doctor`; a pause has a resume); Ctrl+C, a kill or a lost phone or
network halfway, then `harmonify migrate <name>` (a setup step's marker is written only after its saves landed); the
report and end screen; docs that became wrong. Then:

- Check on several apps of different size and style, and on the real phone, system or AI tool when behavior depends
  on it. Measure every claim (correctness, speed, tokens) with a run you made and try to break it; never "this should
  work". Say what you ran, where, what you saw, and what you couldn't reach.
- Review your diff as if someone else wrote it: special cases, symptom patches, system code in shared code, needless
  tests, wasted tokens. Fix what you find; say what you left and why. Never present a partial result as complete.

## Text the AI reads

The goal texts in `src/harmonify/agent/`, the settings under `ai/claude_code`, the arguments in `ai/codex`, the output
and help of `hmfy` and `harmonify-build`, and the relay's replies decide quality, time and cost. Before changing them,
or what the AI is asked or how often, measure a real run before and after on all three; saving tokens at a loss of
quality is rejected. A fix for a model behavior shows a run where it happened before and not after. Use the stand-in
model for Claude Code route checks, and the cheapest model that still shows the behavior.

## Code style

- Solve the real problem with the least code a reader can follow. Old code earns no protection for being old, and new
  layers need a present reason. Do what the developer meant, and only that: no speculative features, settings or
  "later" hooks.
- Refactor first, in its own commit, then change behavior. One kind of work per part (screens, domain, storage, the
  system), each with a small stable interface and one reason to change; what changes together lives together. One home
  per piece of knowledge, not per similar line. Depend on contracts, prefer composition, talk only to near neighbours,
  fail fast, make illegal states unrepresentable, write code easy to delete, and extend only where change came twice.
  When two of these collide, pick the one that cuts future cost here; break one when judgment says so.
- Keep the hard parts in the AI backends, the platform readers and `harmonify.system`. The run decides from harmonify's
  own records; screens only show what they are given. Code for one system goes in `harmonify.system` or a module named
  for it, and source-platform logic stays apart from shared logic.
- Fix root causes and be able to explain them: a retry, fallback, broad `except` or string replace that hides an error
  is a symptom patch, and a fix that makes only one test app pass is the wrong fix.
- Security matters most where harmonify meets the user's computer: what the agent can reach and run, the relay,
  secrets, consent, downloads. Inferred types over annotations where Python allows; avoid `Any`. Comments only for
  what the code can't show (a limit, an outside tool's quirk, a rule that must hold), at most four lines, no
  narration or history. Plain words, no invented terms.

## Screens and docs

- The screen never claims what harmonify didn't see ("Now" comes from tool uses and harmonify's own steps). Screens are
  short and fit 80 columns; answered questions shrink to one ✓ line, warnings that matter stay, background goes behind
  `?`, questions redraw only their own lines. Say "HarmonyOS" (never "HarmonyOS NEXT"); no em dashes for users. Texts
  in `messages/` help the user do a task or decide, calmly, without implementation details or contributor tooling; a
  small screen change needs no new help text.
- Most changes need no doc change. Docs are `README.md`, `docs/`, `CONTRIBUTING.md`, `SECURITY.md`, help, messages and
  module docstrings (what the module owns, and the reasons its code can't show). Customer docs use the words of
  `messages/en.py`. Don't repeat the code; a reason that matters in one place is a comment there. When a written rule
  changes, change or delete that text instead of adding another.
