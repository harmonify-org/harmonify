"""Setup steps 4 (the AI, its tool and its sign-in), 5 (consent to send the code) and 6 (the acknowledgement of what
the AI can do). harmonify uses the customer's own tool and sign-in: setup works the login out live,
offers the tool's own login command, and asks the danger question for a pay-per-use key as migrate does. It never
reads, stores or passes on a login."""

from __future__ import annotations

import os
import subprocess
import sys

from harmonify import config, consent, terminal
from harmonify.ai import backend
from harmonify.messages import t
from harmonify.setup import Ctx, Outcome, Step, position
from harmonify.setup.basics import _error

MENU = backend.NAMES  # GPT first and the default; only the AIs that work are listed


def _install(b: backend.Backend) -> bool:
    """The AI tool's official installer, attached to this terminal, then the tool looked up again at its installer's
    place (this window doesn't see the new PATH). False when it still isn't found."""
    from harmonify.system import network

    if not terminal.confirm(t("setup.ai.install_ask", tool=b.tool, provider=b.provider), default=True):
        return False
    subprocess.run(b.installer(), env=network.child_env(dict(os.environ)))
    if b.program() is None:  # a stop: no screen follows, so the installer's output stays
        terminal.note(t("setup.ai.not_found", tool=b.tool, n=position(4)), err=True)
        return False
    terminal.go_on()  # the next screen would clear the installer's output
    return True


def _login(b: backend.Backend) -> backend.Login:
    """The company layers' refusals (GPT, as `config ai gpt` checks them), then the live login; a refusal or "can't
    check" raises its keyed ConfigError."""
    from harmonify.cli import config as config_cli

    config_cli._gate(b)
    return b.live(fresh=True)


def _sign_in(b: backend.Backend) -> Outcome | None:
    """The login worked out live; signed out, the tool's own login is offered, saying first that it opens a page,
    run in the customer's own environment (it signs in the home the runs use) with harmonify's proxy and certificates
    from step 3 (the tool's own certificate variables too: Backend.sign_in_env); a pay-per-use key gets migrate's
    danger question. "done" or "stop", None to pick another AI. "Do this later" still finishes the step: step 6 and
    migrate say it again."""
    from harmonify.cli import migrate as migrate_cli
    from harmonify.cli.uninstall import ACCOUNTS
    from harmonify.system import network

    while True:
        try:
            login = _login(b)
        except config.ConfigError as e:
            terminal.note(_error(e), err=True)
            i = terminal.menu("", [t("setup.ai.retry"), t("setup.ai.other"), t("setup.ai.stop")], default=0)
            if i == 0:
                continue
            return None if i == 1 else "stop"
        if login.ok:
            break
        why = [t("setup.ai.sign_in_why", account=ACCOUNTS.get(b.name, b.provider), tool=b.tool),
               t("setup.ai.browser", tool=b.tool)]
        i = terminal.menu(t("setup.ai.sign_in_ask", tool=b.tool), [t("setup.ai.sign_in"), t("setup.later")],
                          default=0, why=why)
        if i is None:
            return "stop"
        if i == 1:
            return "done"
        device = b.name == "gpt" and sys.platform.startswith("linux") and not (
            os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
        done = subprocess.run(b.login_command(device), env=network.child_env(dict(os.environ)) | b.sign_in_env())
        if done.returncode != 0:
            terminal.go_on()  # the tool's own error stays readable until the next screen clears it
    if login.both:  # a subscription and an environment key: the customer picks, the subscription first
        options = [t("ai.how.subscription_plain"), t("ai.how.api_key_env", name=b.login_var("api_key_env"))]
        i = terminal.menu(t("setup.ai.login_choice", tool=b.tool, name=b.login_var("api_key_env")),
                          [o[:1].upper() + o[1:] for o in options], default=1 if b.key_chosen() else 0)
        if i is None:
            return "stop"
        config.set_value(f"{b.name}_login", config.LOGIN_CHOICES[i])
        try:
            login = b.live(fresh=True)
        except config.ConfigError as e:
            terminal.note(_error(e), err=True)
            return "stop"
    try:
        # setup's yes isn't kept: each new migration asks it again
        migrate_cli._danger(b, None, "setup.ai.key_danger")
    except config.ConfigError as e:
        terminal.note(_error(e), err=True)
        return "stop"
    terminal.note(t("setup.ai.ready", tool=b.tool, kind=b.how_words(login.how, login.source, login.plan)))
    if sys.platform == "darwin":  # an AI round's git or python3 may open Apple's install dialog
        terminal.note(t("setup.ai.devtools.macos"))
    if login.how not in backend.KEY_KINDS and terminal.menu(t("setup.ai.terms"), [t("setup.go_on")]) is None:
        return "stop"
    return "done"


def ai_step(ctx: Ctx) -> Outcome:
    while True:
        current = config.get("ai")[0]
        i = terminal.menu(t("setup.ai.ask"), [t(f"config.value.{n}") for n in MENU],
                          default=MENU.index(current) if current in MENU else 0)
        if i is None:
            return "stop"
        ai = MENU[i]
        if ai == "custom":  # its own questions, consent and test; saved only once they passed
            from harmonify.cli import custom_flow

            if not custom_flow.run():  # Esc or a failed test: nothing changed, pick again
                continue
            config.set_value("ai", ai)
            if sys.platform == "darwin":  # an AI round's git or python3 may open Apple's install dialog
                terminal.note(t("setup.ai.devtools.macos"))
            return "done"  # each migration asks about its billing itself
        config.set_value("ai", ai)
        b = backend.get(ai)
        if b.program() is None and not _install(b):
            return "stop"
        more = [t("setup.ai.own_tool", tool=b.tool),
                *([t("setup.ai.codex_agents_md"), t("setup.ai.codex_sandbox" + consent.old_windows()), *consent.tip()]
                  if ai == "gpt" else []),
                t("setup.ai.skills_which", which=b.own_skills_words())]
        keep = terminal.menu(t("setup.ai.skills_ask", tool=b.tool),
                             [t("term.recommended", option=t("term.no")), t("term.yes")],
                             default=1 if b.own_skills() else 0, why=[t("setup.ai.skills_why", tool=b.tool)],
                             more="\n\n".join(more))
        if keep is None:
            return "stop"
        config.set_value(f"{ai}_own_skills", "on" if keep else "off")  # per AI; the consent names it when on
        if (outcome := _sign_in(b)) is not None:
            return outcome


def _ai_holds() -> bool:
    """The AI is chosen and its tool found (no program started)."""
    return bool(config.value("ai")) and backend.get(config.get("ai")[0]).program() is not None


def _ai_answer() -> str:
    return t(f"config.value.{config.get('ai')[0]}")


def _ai() -> backend.Backend:
    return backend.get(config.get("ai")[0])


def _agreement(which: consent.Which):
    """Step 5 (`consent`) or 6 (`ack`) for the provider of step 4's AI: short points with the full text behind `?`,
    nothing selected and no timeout; on yes the text shown is saved, then recorded. No or Esc ends setup, recording
    nothing. The acknowledgement names the live sign-in, so while signed out it waits for migrate, which asks it
    before the AI starts."""
    def run(ctx: Ctx) -> Outcome:
        b = _ai()
        provider = b.consent_id
        try:
            if which == "ack" and not b.live().ok:
                command = b.customer_login_text()
                terminal.note(t("setup.ack.later", tool=b.tool, command=command), keep=[command])
                return "done"
            if ctx.again and consent.given(provider, which):  # a re-run: the current text was agreed to already
                return "done"
            if consent.ask_setup(provider, which):
                path = consent.save_shown(provider, which)  # before the record: a recorded yes always has its text
                consent.record(provider, which)
                terminal.note(t("setup.consent.saved", path=terminal.short_path(path)))
                return "done"
        except config.ConfigError as e:  # the live login refused, or can't be told
            terminal.note(_error(e), err=True)
            return "stop"
        terminal.note(t("setup.consent.no", provider=b.provider), err=True)
        return "stop"

    return run


STEPS = [
    Step(4, "setup.step.4", ai_step, check=_ai_holds, required=True, answer=_ai_answer),
    # a newer text after an update makes the step unfinished: the next migrate asks again first
    Step(5, "setup.step.5", _agreement("consent"), check=lambda: consent.given(_ai().consent_id, "consent"),
         required=True),
    # no live check: a newer text or another sign-in is asked by migrate itself, right after its danger question
    Step(6, "setup.step.6", _agreement("ack"), required=True),
]
