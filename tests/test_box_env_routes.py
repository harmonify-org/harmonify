"""Per route: every box harmonify starts for a tool gets main's environment for that tool but for the written list
(box.DIFFERENCES), on this OS. Codex's rounds and the Windows box add theirs."""

import os
import sys
from pathlib import Path

import pytest
from box_env import check, pair

from harmonify.migration import layout
from harmonify.migration import git_history
from harmonify.system import box

MAIN = {"PATH": "/opt/tool/bin:/usr/local/bin:/usr/bin:/bin", "LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8",
        "TERM": "xterm-256color", "USER": "u", "SHELL": "/bin/zsh", "HOME": "/home/u", "TMPDIR": "/tmp",
        "JAVA_HOME": "/opt/jdk", "ANDROID_HOME": "/opt/android", "SSL_CERT_FILE": "/etc/ssl/cert.pem",
        "HTTPS_PROXY": "http://u:pw@proxy.corp:8080", "NO_PROXY": "corp", "ANTHROPIC_API_KEY": "sk-secret"}


def _pair(main, policy):
    try:
        return pair(main, policy)
    except NotImplementedError:  # the Windows box says its own (its lane)
        pytest.skip("this OS's box doesn't give its environment yet")


def _migration(tmp_path: Path) -> layout.Migration:
    m = layout.Migration(tmp_path / "App_20261110-120000")
    for root in (m.original, m.build_copy, m.work):
        (root / "app").mkdir(parents=True, exist_ok=True)
        (root / "settings.gradle").write_text("include ':app'\n")
    (m.work / "migrated").mkdir()
    m.records.mkdir(parents=True)
    layout.write_record(m, {"format": layout.FORMAT, "id": "x", "app": "App", "created": "2026-11-10T12:00:00Z"})
    return m


def test_claude_codes_commands_get_the_rounds_own_environment(tmp_path, monkeypatch):
    """Claude Code's command box gets the session's PATH, locale and terminal, own home and temp, no proxy or key."""
    from harmonify.ai import backend, claude_code
    from harmonify.system import env as system_env
    from harmonify.system.box import launcher

    monkeypatch.setattr(claude_code, "OWN_SANDBOX", False)  # harmonify's box: Windows', the fallback elsewhere
    m = _migration(tmp_path)
    for kind in ("migrate", "build-fix"):
        env = claude_code.ClaudeCode()._base_env(m, kind)
        policy = launcher.load(Path(env[launcher.VAR]).read_bytes())
        assert policy.data == m.data
        main = {k: v for k, v in env.items() if k not in ("CLAUDE_CODE_SHELL_PREFIX", launcher.VAR)}
        check(*_pair(main | {"ANTHROPIC_API_KEY": "sk-secret"}, policy))  # the session's key: never a command's
        assert policy.env["PATH"] == env["PATH"]
        own = MAIN | {"HARMONIFY_AGENT": str(system_env.agent_file(m.data, kind))}
        check(*_pair(own, backend.round_box(m, kind, own)))  # main's names, whatever they are


def test_a_gradle_build_gets_mains_environment_with_its_repository_logins(tmp_path, monkeypatch):
    from harmonify.android import build

    m = _migration(tmp_path)
    tools = build.Tools(tmp_path / "dist", tmp_path / "jdk", (), tmp_path / "sdk", "harmonify", 17)
    main = MAIN | {"MAVEN_PASSWORD": "repo-secret"}
    # the one exception to main's PATH: on Windows the build gets setup's Git first on it (never on PATH
    # itself), asserted below on its own; none here, so the environment check stays strict on every system
    monkeypatch.setattr(git_history, "git_program", lambda: None)
    boxed, main = _pair(main, build.gradle_box(m, tools, tmp_path / "home", main, []))
    check(boxed, main, keep_secrets=True)
    assert boxed["MAVEN_PASSWORD"] == "repo-secret" and boxed["JAVA_HOME"] == "/opt/jdk"
    # build-copy/.git names harmonify-data/git, which a build script that runs git reads; never written
    policy = build.gradle_box(m, tools, tmp_path / "home", main, [])
    assert m.history in policy.ro and not any(m.history.is_relative_to(p) for p in policy.rw)
    git = tmp_path / "PortableGit/cmd/git.exe"  # Windows: setup's Git, never on PATH, found first by the build too
    monkeypatch.setattr(git_history, "git_program", lambda: git)
    monkeypatch.setattr(sys, "platform", "win32")
    policy = build.gradle_box(m, tools, tmp_path / "home", main, [])
    assert policy.env["PATH"].split(os.pathsep)[0] == str(git.parent) and git.parent.parent in policy.ro


def test_a_harmonyos_build_gets_mains_environment(tmp_path):
    from harmonify.toolchain import hvigor

    env = hvigor.box_env(MAIN, tmp_path / ".harmonify")
    for net in ((), ("ohpm.openharmony.cn",)):  # the build, and ohpm's fetch
        check(*_pair(MAIN, box.Policy(env=env, net="fetch" if net else "none", hosts=net, loopback=True)))


def test_an_ios_build_gets_mains_environment(tmp_path, monkeypatch):
    from harmonify.ios import build as ios_build
    from harmonify.toolchain import xcode

    monkeypatch.setattr(xcode, "downloaded_toolchains", lambda developer: (("metal.1", str(tmp_path / "mnt")),))
    for hosts in ((), ("github.com",)):
        policy = ios_build.box_policy(tmp_path / "copy", tmp_path / "dd", tmp_path / "home", "/X", MAIN, hosts, None)
        check(*_pair(MAIN, policy))
