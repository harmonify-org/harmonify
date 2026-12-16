import os
import shlex
import select
import time

import pytest

from harmonify import config, consent, terminal
from harmonify.ai import backend as ai_backend, claude_code
from harmonify.agent.hmfy import locks
from harmonify.messages import t
from harmonify.migration import index

from test_migrate import Harness, project, tree
from test_terminal import ask, fake_keys

HINT = "Enter"  # the key line, shown once the question is drawn


@pytest.mark.posix  # a real pty
def test_only_a_choice_answers_and_a_no_records_nothing(tmp_path):
    """No default and no timeout: Enter and Esc leave the question waiting with nothing recorded; a no records
    nothing; a yes records the text's version."""
    def enter_esc_then_no(fd, pid, screen):
        os.write(fd, b"\r\x1b")
        # Keep draining while we verify no answer: macOS's small pty buffer can otherwise block a redraw and leave
        # Escape unread until the later "2", making it an Alt-2 sequence instead of a choice.
        until = time.monotonic() + 2
        while (left := until - time.monotonic()) > 0:
            if select.select([fd], [], [], min(0.05, left))[0]:
                assert os.read(fd, 4096)
        assert os.waitpid(pid, os.WNOHANG)[0] == 0 and not consent._file().exists()  # still asking
        os.write(fd, b"2")

    call, pre = 'consent.ask("openai", "consent")', "from harmonify import consent"
    answer, same, screen = ask(tmp_path, call, HINT, enter_esc_then_no, pre=pre)
    assert (answer, same) == (False, True) and not consent._file().exists(), screen
    def yes(fd, pid, screen):  # returns None: a true value would tell `ask` the pty is closed, and it would stop reading
        os.write(fd, b"1")

    answer, _, screen = ask(tmp_path, call, HINT, yes, pre=pre)
    assert answer is True and consent.given("openai", "consent") and consent.status("openai") is None, screen


def test_migrate_asks_until_given_for_this_provider_text_version_and_login_kind(tmp_path, monkeypatch, capsys):
    """migrate asks consent and acknowledgement once per provider, text version and login kind; a no makes nothing."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    consent._file().unlink()
    consent.record("openai", "consent")  # another provider's consent counts for nothing here (the AI is claude)
    consent.record("openai", "ack")
    defaults, no_to = [], set()
    monkeypatch.setattr(terminal, "confirm", lambda q, **k: migrate.asked.append(q) or defaults.append(
        (k["default"], k.get("timeout"))) or not any(q.startswith(n) for n in no_to))
    proj = project(tmp_path / "Cool")
    quoted = f'"{proj}"' if os.name == "nt" else shlex.quote(str(proj))  # double quotes on Windows
    merged, accept = "Before this migration", "Do you understand and accept this?"  # agreed to before: not "first"

    def nothing_made():
        assert tree(migrate.top) == [] and index.entries() == []
        assert locks.held(config.config_path() / "locks" / config.SHARED_LOCK) is None

    no_to.add(merged)
    code, out = migrate(proj)
    assert code == 1 and "harmonify sends nothing to Anthropic without your consent" in out, out
    assert f"To answer again: harmonify migrate {quoted}" in " ".join(out.split()), out  # the command run
    assert migrate.asked == [merged] and defaults == [(None, None)] and not consent.given("anthropic", "consent")
    nothing_made()

    # an API key from the environment, the consent given before: the danger question comes first, then the
    # acknowledgement naming the key
    consent.record("anthropic", "consent")
    monkeypatch.setitem(ai_backend._LIVE, "claude", ai_backend.Login(True, "api_key_env", source="env",
                                                                       name="ANTHROPIC_API_KEY"))
    no_to, migrate.asked[:] = {accept}, []
    code, out = migrate(proj)
    assert code == 1 and "without your consent" in out, out
    assert migrate.asked == [t("ai.key_danger.ask"), accept]
    assert consent.given("anthropic", "consent") and not consent.given("anthropic", "ack")
    nothing_made()
    text = consent.text("anthropic", "ack")
    assert "(an API key from your environment, ANTHROPIC_API_KEY, billed per use)" in text
    assert "plan's terms" not in text  # the subscription line is for subscriptions only
    assert "passed to Claude Code unchanged and never stored" in text and "a sandbox that this computer enforces" in text
    assert "a second AI session fixes it" in text  # the build-fix agent's clause

    no_to, migrate.asked[:] = set(), []
    code, out = migrate(proj)
    assert code == 0 and len(migrate.runs) == 1 and migrate.asked[1:] == [accept], (out, migrate.asked)
    assert consent.given("anthropic")

    migrate.asked.clear()
    code, out = migrate(proj, "--continue")  # continued with the same kind: nothing asked again
    assert code == 0 and migrate.asked == [], migrate.asked

    monkeypatch.setitem(ai_backend._LIVE, "claude", ai_backend.Login(True, "subscription"))  # signed in another way
    code, out = migrate(proj, "--continue")
    assert code == 0 and migrate.asked == [accept] and consent.given("anthropic"), migrate.asked
    assert "never stored" not in consent.text("anthropic", "ack")
    assert "Your plan's terms apply to this use" in consent.text("anthropic", "ack")

    c, a = consent.VERSIONS["anthropic"]
    monkeypatch.setitem(consent.VERSIONS, "anthropic", (c, a + 1))  # an update changed what the AI can do
    migrate.asked.clear()
    code, out = migrate(proj, "--continue")
    assert code == 0 and migrate.asked == [accept] and consent.status("anthropic")[:2] == (c, a + 1)

    monkeypatch.setitem(consent.VERSIONS, "anthropic", (c, a + 2))
    no_to.add(accept)
    name, runs = migrate.runs[0][0].name, len(migrate.runs)
    # a declined continue names the command run, never a new start
    for args, typed in (((name,), name), ((str(proj), "--continue"), f"{quoted} --continue")):
        code, out = migrate(*args)
        said = f"To answer again: harmonify migrate {typed}"
        assert code == 1 and said in " ".join(out.split()) and len(migrate.runs) == runs, out


def test_first_run_asks_one_merged_consent_and_records_both(tmp_path, monkeypatch, capsys):
    """A first run asks one merged consent screen and its "I agree" records both texts."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    shown = {}
    monkeypatch.setattr(terminal, "confirm", lambda q, **k: migrate.asked.append(q) or shown.setdefault(q, k) and True)
    for login, words, merged in (
            ("subscription", "your own Claude Code and your Claude plan", "Before your first migration"),
            ("api_key_env", "your own Claude Code, billed to your API key", "Before this migration")):
        consent._file().unlink()
        monkeypatch.setitem(ai_backend._LIVE, "claude", ai_backend.Login(True, login, source="env", name="KEY"))
        migrate.asked.clear()
        shown.clear()
        code, out = migrate(project(tmp_path / "Cool"))  # a new migration, then the same one continued
        assert code == 0 and migrate.asked[0] == merged and migrate.asked.count(merged) == 1, (out, migrate.asked)
        assert t("ack.ask") not in migrate.asked and consent.question("anthropic", "consent") not in migrate.asked
        assert words in shown[merged]["warn"][1] and shown[merged]["default"] is None
        assert consent.text("anthropic", "consent") in shown[merged]["details"]
        assert consent.text("anthropic", "ack") in shown[merged]["details"]
        assert consent.given("anthropic") and consent._versions("anthropic")["ack_login"] == login


def test_only_the_stale_half_is_asked(tmp_path, monkeypatch, capsys):
    """One text out of date (a version bump here): only its own short screen, at its own place; the other half and
    the merged screen aren't shown."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    shown = {}
    monkeypatch.setattr(terminal, "confirm", lambda q, **k: migrate.asked.append(q) or shown.setdefault(q, k) and True)
    agree, accept = consent.question("anthropic", "consent"), t("ack.ask")
    c, a = consent.VERSIONS["anthropic"]
    for versions, asked, gone in (((c, a + 1), accept, agree), ((c + 1, a + 1), agree, accept)):
        monkeypatch.setitem(consent.VERSIONS, "anthropic", versions)
        migrate.asked.clear()
        code, out = migrate(project(tmp_path / "Cool"))
        assert code == 0 and asked in migrate.asked and gone not in migrate.asked, (out, migrate.asked)
        assert t("consent.merged.title") not in migrate.asked
        which = "ack" if asked == accept else "consent"
        assert shown[asked]["details"] == consent.text("anthropic", which) and shown[asked]["warn"]
        assert consent.given("anthropic")


def test_declining_the_merged_consent_starts_nothing(tmp_path, monkeypatch, capsys):
    migrate = Harness(tmp_path, monkeypatch, capsys)
    consent._file().unlink()
    monkeypatch.setattr(terminal, "confirm", lambda q, **k: migrate.asked.append(q) and False)
    proj = project(tmp_path / "Cool")
    quoted = f'"{proj}"' if os.name == "nt" else shlex.quote(str(proj))  # double quotes on Windows
    code, out = migrate(proj)
    assert code == 1 and migrate.asked == [t("consent.merged.title")], migrate.asked
    assert t("consent.declined", provider="Anthropic", command=f"harmonify migrate {quoted}") in " ".join(out.split())
    assert tree(migrate.top) == [] and index.entries() == [] and not consent._file().exists()


def test_a_later_acknowledgement_keeps_the_consent_date(monkeypatch):
    """The acknowledgement is asked again on a login change: the date doctor and the report give for the consent
    stays the day it was given."""
    import json

    monkeypatch.setattr(consent, "_kind", lambda provider: "subscription")
    consent.record("openai", "consent")
    data = json.loads(consent._file().read_text())
    data["providers"]["openai"]["consent_when"] = "2026-01-02T03:04:05Z"
    consent._file().write_text(json.dumps(data))
    consent.record("openai", "ack")
    assert consent.status("openai")[2] == "2026-01-02T03:04:05Z"


@pytest.mark.parametrize("language", ["en", "zh"])
@pytest.mark.parametrize("login,key", [("subscription", "consent.merged.works.gpt"),
                                       ("api_key_env", "consent.merged.works.gpt.key")])
def test_merged_gpt_consent_uses_the_approved_login_text(monkeypatch, language, login, key):
    from harmonify import messages

    config.set_value("language", language)
    messages.language.cache_clear()
    monkeypatch.setitem(ai_backend._LIVE, "gpt", ai_backend.Login(True, login, source="env", name="KEY"))
    shown = {}

    def confirm(question, **kwargs):
        shown.update(kwargs)
        return False

    monkeypatch.setattr(terminal, "confirm", confirm)
    assert consent.ask_merged("openai") is False
    assert shown["warn"][1] == t(key, tool="Codex", account="ChatGPT")
    assert shown["details"] == consent.text("openai", "consent") + "\n\n" + consent.text("openai", "ack")


# provider, which -> (text version, sha256 of every English variant it can show: points + full text)
# The consents gained one line (what is typed and attached in the interactive fix mode also goes to the provider)
# with no raise, by decision: customers who accepted aren't asked again for it
PINNED = {
    ("openai", "consent"): (5, "4cec923b5209b0e5d791aba96ea57773a8e2199017f5f2ae3e6f8132c87950e3"),
    ("openai", "ack"): (7, "d6c3d541b8316254a94b0709fefba5695b95c88774ace4994caf555079233d99"),
    ("anthropic", "consent"): (4, "fba3c25034ae68d82ac7b84d2133816c2d93203cd01bc49e2d92529318deef90"),
    ("anthropic", "ack"): (6, "7d32da5df429030192e882ae5740c2e46e86a29ed014813439ba314c92ba6e54")}


def test_shown_texts_are_pinned_to_their_versions(monkeypatch):
    """consent.py's rule: a change to what a text says (its points included) raises its version."""
    import hashlib
    from harmonify import messages
    config.set_value("language", "en")  # the English texts only: zh drafts get native fixes without a version
    messages.language.cache_clear()
    for (provider, which), (version, digest) in PINNED.items():
        variants = []
        for skills, login in (("off", "subscription"), ("on", "api_key_env")):
            config.set_value(f"{consent.AI[provider]}_own_skills", skills)
            monkeypatch.setitem(ai_backend._LIVE, consent.AI[provider], ai_backend.Login(True, login, source="env",
                                                                                         name="KEY"))
            variants += [*consent.points(provider, which), consent.text(provider, which)]
        shown = "\n".join(variants).replace(str(claude_code.own_home() / "skills"), "<skills folder>")
        now = hashlib.sha256(shown.encode()).hexdigest()  # the folder differs per run and OS: never hashed
        current = consent.VERSIONS[provider][which == "ack"]
        assert current == version, f"{provider} {which}: the version moved: pin the new text's digest here"
        assert now == digest, f"{provider} {which}: the text changed: raise its version, then pin the new digest"


@pytest.mark.parametrize("provider,which", [("openai", "consent"), ("anthropic", "consent"), ("openai", "ack"),
                                            ("anthropic", "ack")])
def test_every_point_is_on_the_screen(monkeypatch, provider, which):
    """Points are never cut to fit (the too-tall rule keeps a why block of more than 2 lines whole)."""
    config.set_value(f"{consent.AI[provider]}_own_skills", "on")  # the longest consent
    monkeypatch.setitem(ai_backend._LIVE, consent.AI[provider], ai_backend.Login(True, "subscription"))
    frames = fake_keys(monkeypatch, ["1"])
    with terminal.framed("harmonify setup  ·  5 of 14  ·  Your code and the AI", "Esc: stop setup (continue later)"):
        consent.ask_setup(provider, which)
    shown = " ".join(" ".join(frames[0]).split())
    assert all(" ".join(point.split()) in shown for point in consent.points(provider, which))


OLD_WINDOWS = ("On this version of Windows, the AI's commands keep their internet access. Everything else stays "
               "protected: it can't change your documents, your other projects or your original app, and your "
               "saved logins, passwords, SSH keys and signing files stay hidden from it.")
UPDATE_TIP = "Tip: the latest Windows update adds an internet block for the AI's commands too."
OLD_WINDOWS_ZH = ("在此版本的 Windows 上，AI 运行的命令仍可联网。其他保护不变：它无法更改您的文档、您的其他项目或您的原始应用，"
                  "您保存的登录信息、密码、SSH 密钥和签名文件对它不可见。")
UPDATE_TIP_ZH = "提示：最新的 Windows 更新也会为 AI 运行的命令加上联网限制。"


@pytest.mark.parametrize("provider,ai", [("anthropic", "claude"), ("openai", "gpt")])
@pytest.mark.parametrize("lang,words,tip,blocked", [("en", OLD_WINDOWS, UPDATE_TIP, "go online"),
                                                ("zh", OLD_WINDOWS_ZH, UPDATE_TIP_ZH, "不能联网")])
def test_older_windows_says_the_commands_keep_their_internet(monkeypatch, provider, ai, lang, words, tip, blocked):
    """On older Windows every sandbox text says the AI's commands keep their internet, with the update tip."""
    import sys

    from harmonify import messages
    from harmonify.system.box import mxc, windows  # noqa: F401  (imported as on this OS, before win32 is faked)

    config.set_value("language", lang)
    messages.language.cache_clear()
    monkeypatch.setitem(ai_backend._LIVE, ai, ai_backend.Login(True, "subscription"))
    shown = {}
    monkeypatch.setattr(terminal, "confirm", lambda q, **k: shown.update(k) and False)

    def screens():
        consent.ask_merged(provider)
        return consent.text(provider, "ack"), consent.points(provider, "ack"), shown["warn"]

    elsewhere = screens()
    assert not consent.tip() and blocked in elsewhere[0]
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(mxc, "available", lambda: (True, ""))
    assert screens() == elsewhere  # a Windows with process containers: no network for the commands
    monkeypatch.setattr(mxc, "available", lambda: (False, "no process containers"))
    full, points, warn = screens()
    assert words in full and tip in full and blocked not in full
    for lines in (points, warn):
        assert any(words in x for x in lines) and any(tip in x for x in lines)
        assert not any(blocked in x for x in lines)
    assert words in t("setup.ai.codex_sandbox" + consent.old_windows())


def test_a_custom_services_consent_is_its_hosts_alone():
    """Your own AI service: the consent names the host the code goes to, so another host asks again while
    another model or path on the same host doesn't."""
    from dataclasses import replace

    from harmonify.ai import custom

    a = custom.Service("https://a.example.com/v1", "responses", "glm-x")
    custom.save(a, "")
    host_a = ai_backend.get("custom").consent_id
    consent.record(host_a, "consent")
    assert consent.given(host_a, "consent")
    custom.save(replace(a, model="glm-y", url="https://a.example.com/openai/v1"), "")
    assert consent.given(ai_backend.get("custom").consent_id, "consent")
    custom.save(replace(a, url="https://b.example.com/v1"), "")
    assert not consent.given(ai_backend.get("custom").consent_id, "consent")
    assert not consent.given("anthropic", "consent") and not consent.given("openai", "consent")  # nor Claude's or GPT's
