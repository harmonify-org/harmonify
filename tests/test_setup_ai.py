import subprocess
import sys

import pytest

from harmonify import config, consent, setup, terminal
from harmonify.ai import backend as ai_backend, claude_code, codex
from harmonify.setup import ai
from harmonify.system import network


def test_consent_never_defaults_to_yes_and_no_records_nothing(monkeypatch, capsys):
    """Consent asks with nothing selected and no timeout; No or Esc records nothing, so the next migrate asks again."""
    config.set_value("ai", "claude")
    monkeypatch.setattr(setup, "STEPS", [s for s in ai.STEPS if s.n == 5])
    for answer in (1, None):  # No, Esc
        asked = []
        monkeypatch.setattr(terminal, "menu", lambda title, options, **kw: asked.append(kw) or answer)
        assert setup.run_setup() == 1
        assert asked and all(kw["default"] is None and kw.get("timeout") is None for kw in asked)
        assert not consent.given("anthropic", "consent") and "5" not in setup.markers()
        assert not (config.config_path() / "consent").exists()
        assert "send your code to Anthropic" in capsys.readouterr().err


def test_setup_saves_the_text_it_showed_before_recording(monkeypatch):
    config.set_value("ai", "gpt")
    config.set_value("gpt_own_skills", "on")
    shown, real = {}, consent.record
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: shown.update(k) or 0)

    def record(provider, which):
        saved = config.config_path() / "consent" / f"openai-v{consent.VERSIONS['openai'][0]}.txt"
        body = saved.read_text(encoding="utf-8")
        assert all(p in body for p in shown["why"]) and consent.text("openai", "consent") in body
        real(provider, which)

    monkeypatch.setattr(consent, "record", record)
    step = next(s for s in ai.STEPS if s.n == 5)
    assert step.run(setup.Ctx(again=False, from_command=None)) == "done" and consent.given("openai", "consent")
    assert shown["default"] is None and shown["more"] == consent.text("openai", "consent")
    assert any("OpenAI" in p for p in shown["why"]) and "your own Codex skills load too" in shown["more"]


def test_sign_in_runs_the_tools_own_login_as_the_customer_then_asks_before_billing_a_key(tmp_path, monkeypatch,
                                                                                         capsys):
    """Sign-in runs the tool's own login in the customer's environment through harmonify's proxy; a key login asks first."""
    logins = iter([ai_backend.Login(False),
                   ai_backend.Login(True, "api_key_env", source="env", name="CODEX_API_KEY")])
    questions, menus, started = [], [], []
    monkeypatch.setattr(codex.Codex, "program", lambda self: tmp_path / "codex")
    monkeypatch.setattr(codex.Codex, "checks", lambda self, m: codex.Limits([], [], {}))  # the company layers: nothing pinned here
    monkeypatch.setattr(codex.Codex, "login", lambda self: next(logins))
    # GPT, skills No (recommended), Sign in
    monkeypatch.setattr(terminal, "menu", lambda title, options, **kw: menus.append(title) or 0)
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    monkeypatch.setattr(terminal, "confirm", lambda q, **kw: questions.append(q) or False)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "own-codex"))  # the customer's own Codex folder
    monkeypatch.setenv("DISPLAY", ":0")  # a desktop: the browser login (a headless Linux one gets --device-auth)
    monkeypatch.setattr(network, "proxy_env", lambda: {"HTTPS_PROXY": "http://u:proxy-pw@proxy:3128"})

    real = subprocess.run

    def run(argv, env=None, **kw):  # what reached the login, never the environment itself
        if argv[0] == "/usr/bin/security":  # macOS's certificates for the tools' bundle
            return real(argv, env=env, **kw)
        started.append((argv[1:], env is not None and env.get("CODEX_HOME") == str(tmp_path / "own-codex"),
                        env is not None and "proxy-pw" in env.get("HTTPS_PROXY", "")))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", run)
    assert ai.ai_step(setup.Ctx(again=False, from_command=None)) == "stop"
    assert started == [(["login"], True, True)]  # the customer's own folder, harmonify's proxy, nothing on argv
    assert "skills" in menus[1] and menus[2] == "Sign in to Codex" and config.get("gpt_own_skills")[0] == "off"
    assert len(questions) == 1 and "CODEX_API_KEY" in questions[0]
    assert "this migration" not in questions[0]  # setup's own wording: no migration yet
    assert "Nothing was billed" in capsys.readouterr().err


@pytest.mark.parametrize("platform,display", [("linux", ":0"), ("win32", "")])
def test_codex_sign_in_says_the_browser_opens_first(tmp_path, monkeypatch, platform, display):
    """Nothing opens unasked: the sign-in screen says the tool opens its page in the browser before Sign in runs it."""
    logins, started, screens = iter([ai_backend.Login(False), ai_backend.Login(True, "subscription")]), [], []
    monkeypatch.setattr(sys, "platform", platform)  # sys itself: setup/ai.py may stop importing it
    monkeypatch.setenv("DISPLAY", display)
    monkeypatch.setattr(codex.Codex, "program", lambda self: tmp_path / "codex")
    monkeypatch.setattr(codex.Codex, "checks", lambda self, m: codex.Limits([], [], {}))
    monkeypatch.setattr(codex.Codex, "login", lambda self: next(logins))
    monkeypatch.setattr(codex.Codex, "sign_in_env", lambda self: {})  # no Windows trust store off Windows
    monkeypatch.setattr(network, "child_env", lambda base, certificates=True: base)
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: screens.append((title, k.get("why"))) or 0)
    monkeypatch.setattr(subprocess, "run",
                        lambda argv, **k: started.append(argv[1:]) or subprocess.CompletedProcess(argv, 0))
    assert ai._sign_in(codex.Codex()) == "done"
    assert started == [["login"]]
    assert any("Codex opens its sign-in page in your browser" in " ".join(why or ()) for _, why in screens)


def test_acknowledgement_waits_for_the_sign_in_and_later_kinds_are_migrates(tmp_path, monkeypatch, capsys):
    """The acknowledgement waits for a sign-in; after setup, a new sign-in or kind is asked by migrate, never setup."""
    config.set_value("ai", "claude")
    monkeypatch.setattr(claude_code.ClaudeCode, "program", lambda self: tmp_path / "claude")
    monkeypatch.setattr(setup, "STEPS", list(ai.STEPS))
    monkeypatch.setitem(ai_backend._LIVE, "claude", ai_backend.Login(False))
    monkeypatch.setattr(terminal, "confirm", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("asked")))
    step = next(s for s in ai.STEPS if s.n == 6)
    assert step.run(setup.Ctx(again=False, from_command=None)) == "done"
    assert "claude auth login" in capsys.readouterr().out and not consent._file().exists()
    monkeypatch.setitem(ai_backend._LIVE, "claude", ai_backend.Login(True, "subscription"))
    consent.record("anthropic", "consent")
    consent.record("anthropic", "ack")
    for n in (4, 5, 6):
        setup.mark(n)
    monkeypatch.setitem(ai_backend._LIVE, "claude", ai_backend.Login(True, "api_key_env", source="env",
                                                                     name="ANTHROPIC_API_KEY"))
    assert setup.complete() and not consent.given("anthropic", "ack")


def test_both_tools_sign_in_trusting_the_company_root(tmp_path, monkeypatch):
    """Behind an inspecting proxy, both tools' logins trust the company root through their own CA variables."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    from harmonify.system import trust
    from test_trust import _cert

    ca = _cert("company proxy CA", ec.generate_private_key(ec.SECP256R1()), ca=True)
    (tmp_path / "corp.der").write_bytes(ca.public_bytes(serialization.Encoding.DER))
    config.config_dir()
    trust.save_company(tmp_path / "corp.der")
    pem = ca.public_bytes(serialization.Encoding.PEM)
    monkeypatch.setattr(trust, "_system_roots", lambda: b"")
    monkeypatch.setattr(codex.Codex, "checks", lambda self, m: codex.Limits([], [], {}))
    monkeypatch.setattr(terminal, "confirm", lambda q, **kw: True)
    monkeypatch.setattr(terminal, "menu", lambda *a, **kw: 0)  # Sign in, then Go on past the terms
    for cls, names in ((claude_code.ClaudeCode, ["NODE_EXTRA_CA_CERTS"]),
                       (codex.Codex, ["CODEX_CA_CERTIFICATE", "SSL_CERT_FILE"])):
        logins, envs = iter([ai_backend.Login(False), ai_backend.Login(True, "subscription")]), []
        monkeypatch.setattr(cls, "program", lambda self: tmp_path / "tool")
        monkeypatch.setattr(cls, "login", lambda self: next(logins))
        monkeypatch.setattr(subprocess, "run",
                            lambda argv, env=None, **kw: envs.append(env) or subprocess.CompletedProcess(argv, 0))
        assert ai._sign_in(cls()) == "done"
        assert len(envs) == 1 and all(pem in open(envs[0][n], "rb").read() for n in names), cls
