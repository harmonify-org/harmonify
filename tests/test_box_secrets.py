"""box.secrets(): the one list of secret places, as this account has them."""

import os
import sys
from pathlib import Path

import pytest

from harmonify.system import box


@pytest.mark.skipif(sys.platform == "win32", reason="links and modes: the POSIX names")
def test_the_secret_places_are_those_there_by_name_and_where_their_links_lead(tmp_path, monkeypatch):
    home, away = tmp_path / "home", tmp_path / "dotfiles"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh/id_ed25519").write_text("key")
    away.mkdir()
    (away / "ssh_config").write_text("Host x")
    (home / ".ssh/config").symlink_to(away / "ssh_config")  # a dotfiles manager's link at a secret folder's top
    (away / "aws").mkdir()
    (home / ".aws").symlink_to(away / "aws")  # the whole folder through a link
    (home / ".npmrc").write_text("//registry/:_authToken=x")
    (home / ".kube").mkdir(mode=0o000)  # can't be opened: left out
    (home / ".gnupg").symlink_to(tmp_path / "gone")  # a link to nothing: left out
    monkeypatch.setenv("HOME", str(home))
    for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(name, raising=False)
    try:
        got = set(box.secrets())
    finally:
        (home / ".kube").chmod(0o700)
    assert {home / ".ssh", away / "ssh_config", home / ".ssh/config", home / ".aws", away / "aws",
            home / ".npmrc"} <= got
    assert not {home / ".azure", home / ".gnupg", tmp_path / "gone"} & got
    if os.geteuid() != 0:  # root opens anything
        assert home / ".kube" not in got
    assert all(p.is_relative_to(home) or p.is_relative_to(away) for p in got), got  # nothing of the real account's


def test_every_os_names_the_same_classes():
    assert set(box.SECRETS) == {"all", "posix", "linux", "darwin", "win32"}
    assert "~/Library/Keychains" in box.SECRETS["darwin"]
    assert "%APPDATA%/Microsoft/Credentials" in box.SECRETS["win32"]


def test_every_migrations_private_folders_are_and_never_one_a_round_works_under(tmp_path):
    """Every migration's withheld folders (original, build copy, good build, records) are secret, never the folders a
    round works under."""
    import uuid

    from harmonify import config
    from harmonify.migration import index, layout

    def make(folder):
        m = layout.Migration(folder)
        m.records.mkdir(parents=True)
        layout.write_record(m, {"format": layout.FORMAT, "id": uuid.uuid4().hex, "app": "A",
                                "created": "2026-11-10T12:00:00Z"})
        for p in (m.original / "app/release.jks", m.records / "original-app.apk", m.work / "JOURNAL.md",
                  m.build_copy / "app/release.jks", m.data / "android-build/good.apk"):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("decoy")
        return m

    top = Path(os.path.realpath(config.private_dir(config.migrations_dir())))
    this, other = make(top / "A_20261110-120000"), make(top / "B_20261101-090000")
    away = make(Path(os.path.realpath(tmp_path)) / "moved" / "C_20261001-090000")  # moved out: only the index has it
    index.add(away, layout.open(away.folder)[1])
    stopped = layout.Migration(top / "D_20261109-090000")  # a scaffold stopped before its record: no index has it
    (stopped.original / "app").mkdir(parents=True)
    (stopped.original / "app/release.jks").write_text("decoy")
    private = lambda m: {m.original, m.build_copy, m.data / "android-build", m.records}  # noqa: E731
    got = set(box.secrets(keep=this.work))
    assert private(this) | private(other) | private(away) | {stopped.original} <= got
    assert not {top, this.folder, this.data, this.work, other.folder, other.data, other.work} & got
    # the customer's own HarmonyOS project a migration was made into, and a signing file it names elsewhere
    project, key = Path(os.path.realpath(tmp_path)) / "Notes", Path(os.path.realpath(tmp_path)) / "keys/release.p12"
    layout.write_record(other, layout.open(other.folder)[1] | {
        "into": {"project": str(project), "bundle": "com.mine.notes", "signing": [str(key)]}})
    assert {str(project), str(key)} <= set(box.private())
    got = set(box.secrets(keep=this.build_copy))  # a build-fix round's own folder
    assert this.build_copy not in got and this.original in got and other.build_copy in got


@pytest.mark.parametrize("kind, needs", [("migrate", {"agent", "relay"}), ("build-fix", {"agent", "relay-build"}),
                                         ("inventory", set())])
def test_harmonifys_own_folders_are_hidden_from_a_round_but_its_mailbox_and_values(tmp_path, kind, needs):
    """Every migration's tool values, mailboxes and AI tool folders are hidden from a round, but what it needs."""
    from harmonify import config
    from harmonify.migration import layout

    top = Path(os.path.realpath(config.private_dir(config.migrations_dir())))
    this, other = layout.Migration(top / "A_20261110-120000"), layout.Migration(top / "B_20261101-090000")
    for m in (this, other):
        for name in box.HARMONIFYS:
            (m.data / name).mkdir(parents=True)
    (this.data / "codex").rmdir()  # not there: left out
    got = set(box.private_to_harmonify(this.folder, kind))
    assert got == {this.data / n for n in box.HARMONIFYS if n not in needs | {"codex"}} | \
        {other.data / n for n in box.HARMONIFYS}
    assert not {this.work, this.inventory, this.build_copy} & got  # a round's own folder: never


@pytest.mark.parametrize("kind, check", [("inventory", True), ("inventory", False), ("migrate", True),
                                         ("build-fix", True)])
def test_the_list_and_the_agents_notes_are_hidden_from_the_code_check_alone(tmp_path, kind, check):
    """The feature list and the agent's journal and screenshots are hidden from the code check alone."""
    from harmonify import config
    from harmonify.migration import layout

    m = layout.Migration(Path(os.path.realpath(config.private_dir(config.migrations_dir()))) / "A_20261110-120000")
    (m.work / "screenshots").mkdir(parents=True)
    m.inventory.mkdir()
    m.sessions.mkdir(parents=True)
    layout.write_record(m, {"format": layout.FORMAT, "id": "a" * 32, "app": "A", "created": "2026-11-10T12:00:00Z"})
    for f in ("features.json", "features.before.json", "features.json.bad", "work/JOURNAL.md",
              "inventory/MAKER-ROWS.json"):
        (m.data / f).write_text("{}", encoding="utf-8")
    got = set(box.private_to_harmonify(m.folder, kind, check=check))
    hidden = {m.data / "features.json", m.data / "features.before.json", m.data / "features.json.bad",
              m.work / "JOURNAL.md", m.work / "screenshots"}
    assert got >= hidden if kind == "inventory" and check else not got & hidden
    assert m.inventory / "MAKER-ROWS.json" not in got
    assert m.records in set(box.secrets(keep=m.inventory))  # the agent's transcripts: hidden from every round


def test_the_code_checks_sandboxes_differ_from_a_list_passs_by_what_they_hide_alone(tmp_path):
    """Every sandbox of the code check's session is a list pass's but for CHECK_HIDDEN, nothing else."""
    import dataclasses
    import sys

    from harmonify import config
    from harmonify.ai import backend
    from harmonify.ai.claude_code import sandbox_settings
    from harmonify.ai.codex import sandbox
    from harmonify.migration import layout

    m = layout.Migration(Path(os.path.realpath(config.private_dir(config.migrations_dir()))) / "A_20261110-120000")
    (m.work / "screenshots").mkdir(parents=True)
    (m.work / "source").mkdir()
    m.inventory.mkdir()
    for f in ("features.json", "features.before.json", "features.json.bad", "work/JOURNAL.md"):
        (m.data / f).write_text("{}", encoding="utf-8")
    extra = {str(p) for p in box.private_to_harmonify(m.folder, "inventory", check=True)} - \
        {str(p) for p in box.private_to_harmonify(m.folder, "inventory")}
    assert {str(m.data / n) for n in box.CHECK_HIDDEN} <= extra

    lists, checks = (sandbox_settings(m, "inventory", c) for c in (False, True))
    assert set(checks["filesystem"].pop("denyRead")) - set(lists["filesystem"].pop("denyRead")) == extra
    assert checks == lists
    lists, checks = (sandbox.profile(m, "inventory", Path(sys.executable), m.inventory, c) for c in (False, True))
    assert {k: v for k, v in checks["filesystem"].items() if k not in lists["filesystem"]} == dict.fromkeys(extra, "deny")
    assert {k: checks["filesystem"][k] for k in lists["filesystem"]} == lists["filesystem"]
    main = {"PATH": os.environ.get("PATH", "")}
    lists, checks = (backend.round_box(m, "inventory", main, c) for c in (False, True))
    assert {str(p) for p in checks.hidden} - {str(p) for p in lists.hidden} == extra
    assert dataclasses.replace(checks, hidden=lists.hidden) == lists
