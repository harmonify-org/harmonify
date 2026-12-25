# Contributing to harmonify

Thank you for your interest in harmonify. Here is how you can help.

## We don't accept pull requests

Pull requests are turned off. A small team writes and tests every change across Windows, Linux, macOS, Claude Code,
Codex, Android and iOS before a release, and we can't do that for outside code. What helps us most is a clear bug
report, a migration result, or an idea with the app that shows the need.

## Reporting a bug

Use the [Bug report form](https://github.com/harmonify-org/harmonify/issues/new?template=bug_report.yml). One problem per
issue, and search the existing issues first. Include:

- the harmonify version, as `harmonify --version` prints it;
- your system and its version, and the computer's processor (x64, or Apple silicon);
- your AI (Claude, GPT or your own AI service, and the model) and the source app's platform (Android or iOS);
- the output of `harmonify doctor`;
- what you did, what you expected, and the exact message;
- for a migration, the output of `harmonify status <name>`. It also shows where the migration's log is.

Never include secrets: harmonify never needs your signing passwords, keys or AI logins in a report. The migration
folder holds your app's source code, screenshots and logs, so don't attach it as it is.

## Sharing a migration result

We'd like to hear how a migration went, good or bad. Post it in
[Discussions, Show and tell](https://github.com/harmonify-org/harmonify/discussions/categories/show-and-tell): the app,
harmonify's version, the AI tool and model, how long it ran, and what the report said. Share results only for
public apps, whose source code anyone can already read.

## Ideas and questions

- An idea or a missing capability: the
  [Feature request form](https://github.com/harmonify-org/harmonify/issues/new?template=feature_request.yml).
- A question: [Discussions, Q&A](https://github.com/harmonify-org/harmonify/discussions/categories/q-a).
- A docs page that is wrong or missing, a broken link, or an out-of-date dependency: the
  [Docs or upkeep form](https://github.com/harmonify-org/harmonify/issues/new?template=upkeep.yml).

## Security

Never report a security problem in an issue or a discussion. [SECURITY.md](SECURITY.md) says how to report it
privately.

## Building and testing locally

You need [uv](https://docs.astral.sh/uv/). Python is 3.12 or newer.

```sh
uv sync --locked
uvx ruff@0.17.3 check . && uv run pytest -q --tb=line
```

`uv run harmonify ...` runs your checkout. It reads and writes the same settings and migrations as an installed
harmonify, so give it a scratch settings folder first: [AGENTS.md](AGENTS.md) says how, along with the rest of how
the code is laid out and the rules for working on it.

## How we judge changes

harmonify turns someone else's code into a working HarmonyOS app, on someone else's computer. Every change is weighed
against that, in this order:

1. **The migrated app.** A change that touches a run is measured on real apps of different size and style, before and
   after: how many features end up checked and matching the original, how many had to be reopened after they were
   marked done, whether the final build, signing and install succeed, and how much time and AI usage the run took. A
   change that saves time or tokens but lowers quality is rejected.
2. **Safety on your computer.** Nothing reaches an AI provider before you consent. The AI never holds your signing
   files or passwords, secrets never reach logs, reports or the AI, and everything the AI runs stays in a sandbox
   that can change only its own migration. A change that weakens any of this doesn't ship.
3. **Every setup it can reach.** Windows, Linux and macOS; Claude Code and Codex, with Claude, GPT or your own AI
   service; Android and iOS; every entry point to the same behavior. Most bugs work on the path someone tried and fail
   on another one, so a change is checked on each path it touches, and on a real phone or system when the behavior
   depends on it.
4. **Root causes and real numbers.** A fix explains why something broke; a retry, broad fallback or string replace
   that only hides the error isn't one. Claims about correctness, speed or cost come from runs we made, and when
   harmonify can't do or check something, the screen and the report say so plainly.
5. **Nothing breaks for people already using it.** Saved settings and migrations upgrade on their own, a stopped
   migration continues where it stopped, and anything you can turn on, you can see and turn off again.

[AGENTS.md](AGENTS.md) has the detailed rules a change is checked against.

## Tests

### Testing

- Write a unit's tests before its code, from the requirement. Tests written afterwards tend to repeat what the code
  does.
- A real run is the main proof of a complex feature: a real migration, a real install, a real command on the system
  it targets. Pick a medium-to-hard case, not the simplest one that passes.
- Every real run ends with something a human can re-run: a recording for a screen, a script with fixed output for
  the rest.
- For isolated units, list every way it could fail before writing code. Keep focused tests only for real logic plus
  one workflow-level check.
- Expected values come from an independent source (requirement, bug report, worked example), never from restating
  the implementation.
- Add a test only for a bug nothing else would catch, and only when users would hit it badly enough to need a hotfix,
  or when it guards security, someone's data, or a run that would get stuck. Most changes need no new test.
- Tests never touch the real home folder, real AI logins, real phones or the network: use the fixtures in
  `tests/conftest.py`.

### Banned tests

- Tautological: expected value derived from the same logic, or a stub asserting what it was told to return.
- Change-detector: source/import scans, counts of things, markup snapshots, private-collaborator or call-shape
  assertions, constant-contains-substring checks.
- Exact wording assertions, unless the wording is an approved requirement.
- Speed: no assertion on elapsed time, CPU time or a ratio of them. It fails on a busy computer and passes on a fast
  one. Measure the gain and put the numbers in the pull request. A test that hangs fails at pytest's own limit
  (`faulthandler_timeout` in `pyproject.toml`), so it needs none of its own.
- A new test for a bug that an existing test should have caught: fix or extend that test instead. A new one is for
  behavior nothing covers yet.

### Keep a test only if it

1. Proves behavior from an approved requirement or bug
2. Catches a user- or caller-visible failure
3. Has an expected result independent of the implementation
4. Uses a public interface or stable seam
5. Survives refactors
6. Sits at the lowest stable seam without duplicating nearby coverage

If any fail, delete it. Prefer deleting to rewriting. Extend or merge existing tests before adding new ones.

### Writing and running them

- Grow an existing test before writing a new one: if a test or table already covers the behavior, add a row or a
  check to it. A new test is for a case nothing covers yet.
- Test each case once, at the lowest level where it fails on `main`, not again in a wrapper or at every caller.
- What proves a bug fix depends on the bug. A bug in logic, data, state or a protocol gets a test that fails before
  the fix. A purely visual terminal bug (spacing, alignment, colour) is proven by before and after captures, without
  a test. A fix nobody can see comes with its test and a short transcript of a run.
- Windows is the slowest system to test on. A test that only fakes a Mac, or checks the same words, patterns or logic
  on every system, is marked `@pytest.mark.posix` when it is slow: Linux and macOS run it.
- Tests don't sleep or poll: they wait for the event, reply or record that shows the step happened. If a test only
  passes with a timeout, the test is wrong. A test that sometimes fails gets fixed, not run again until it passes.
- Probes and experiments go under the checkout's `tests/`, where the autouse `isolate` fixture keeps config private.
  When a test fails only on one computer, look for a leaked environment variable first and fix the isolation in
  `tests/conftest.py`, never the developer's environment.

### Test data

A toy app is a bad test. Use real apps instead of hand-built ones:

- The proof of a feature is a real run on a medium-to-hard app. Real open-source apps give real Gradle files, plists
  and `.strings` that hand-built inputs miss.
- A new parser of real-world files is checked against several real apps' files. "Wrong on a real app's files" is a
  blocker.
- Copy apps into your scratch folder instead of linking to them. Nothing goes the other way: results never land back
  in the real settings or projects folder.
- To check Claude Code's own route (its permissions and settings) without a login or cost, point it at a scripted
  stand-in model on 127.0.0.1 with a scratch `CLAUDE_CONFIG_DIR`, so nothing lands in the developer's `~/.claude`.

## Releases

harmonify comes in three channels:

- **Beta** is the release we recommend. Each beta passed our release checks on Windows, Linux and macOS. On the
  Releases page it is a GitHub pre-release.
- **Nightly** has the newest changes. It is tested less than a beta and may break.
- **Stable** is a beta that passed our full testing, marked Latest on the Releases page. There is no stable release
  yet.

`harmonify --version` says which one you have: a beta or nightly names itself after the version, as in
`harmonify 0.48.0 Beta`.

Versions follow [Semantic Versioning](https://semver.org). harmonify is still below 1.0, so a change that breaks
something you rely on (a command, a setting, or saved data an older harmonify can't read) raises the minor version.

## License

harmonify is licensed under the [Apache License 2.0](LICENSE). The release zips also contain other projects' work
under their own licenses: see [THIRD_PARTY_NOTICES.md](src/harmonify/THIRD_PARTY_NOTICES.md).
