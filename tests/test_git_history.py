"""The source Git snapshot, builds-only view, and provider containment."""

import os
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from harmonify import toolchain
from harmonify.android import build
from harmonify.migration import git_history, layout, scaffold
from harmonify.system import box, files
from harmonify.system import git as system_git

POPEN = box.popen  # conftest replaces the ordinary route; containment checks use this one


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_build_copy_answers_git_as_the_project_without_file_contents(tmp_path, monkeypatch):
    """git in build-copy/ answers as in the user's project (branch, tag, count, clean or changed), no file contents."""
    def git(where, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(where), *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    proj = tmp_path / "proj"
    (proj / "app").mkdir(parents=True)
    git(proj, "init", "-q")
    (proj / "app/build.gradle.kts").write_text("v1")
    (proj / "keystore.properties").write_text("storePassword=hunter2\n")
    (proj / ".idea").mkdir()
    (proj / ".idea/misc.xml").write_text("<project/>")  # committed, never in the build copy: not a change
    if os.name != "nt":  # a committed link (NewPipe's README.md, values-iw): its target is a blob the history keeps
        os.symlink("build.gradle.kts", proj / "app/linked.kts")
    git(proj, "add", ".")
    git(proj, "commit", "-qm", "one")
    git(proj, "tag", "v1.0")
    (proj / "keystore.properties").write_text("storePassword=new\n")
    git(proj, "checkout", "-qb", "feature/new-ui")
    git(proj, "commit", "-qam", "two")
    asked = [("rev-parse", "--abbrev-ref", "HEAD"), ("describe", "--tags", "--dirty"), ("rev-list", "--count", "HEAD")]
    before = [git(proj, *a) for a in asked], git(proj, "for-each-ref"), git(proj, "ls-files", "--stage")
    # a folder name Git's config syntax has to quote (the build's .git names its folders there); Windows allows none
    m = layout.Migration(tmp_path / ("Cool" if os.name == "nt" else 'Co"ol\\ #;\tx'))
    shutil.copytree(proj, m.original, ignore=shutil.ignore_patterns(".git"), symlinks=True)  # links as links, as _copy
    assert git_history.clone_history(proj, m.history) is None
    copy = scaffold.build_copy(m)
    assert not (copy / ".git").exists()  # the history is the builds' alone: linked only while one runs

    def built(*args):  # git as a build script runs it, in build-copy/ while harmonify builds
        with git_history.history_linked(m):
            return git(copy, *args)

    assert [built(*a) for a in asked] == ["feature/new-ui", "v1.0-1-g" + git(proj, "rev-parse", "--short=7",
                                                                             "HEAD"), "2"] == before[0]
    assert built("status", "--porcelain") == "" and not (copy / ".git").exists()
    with git_history.history_linked(m):  # with the build box's git settings (the user's left out), on every system
        boxed = [subprocess.run(["git", "-C", str(copy), *a], env=os.environ | git_history.BOX_GIT_ENV,
                                capture_output=True, text=True) for a in [*asked, ("status", "--porcelain")]]
    assert [(r.returncode, r.stdout.strip(), r.stderr) for r in boxed] == [(0, x, "") for x in [*before[0], ""]]
    assert copy == m.build_root / layout.COPY and not os.path.lexists(m.build_root / ".git")
    # a build may install commit hooks (a Copy into rootDir/.git/hooks): the build's .git file is above the copy,
    # where Codex refuses no link, so git and JGit pass the hooks-only .git by (no HEAD in it)
    with git_history.history_linked(m):
        assert (m.build_root / ".git").read_text() == f"gitdir: {m.data / git_history.PRIVATE}\n"
        (copy / ".git/hooks").mkdir(parents=True)
        (copy / ".git/hooks/pre-commit").write_text("#!/bin/sh\n")
        assert git(copy, "describe", "--tags", "--dirty") == before[0][1]
        assert git(copy, "status", "--porcelain") == ""
    assert not (copy / ".git").exists() and not (m.history / "hooks/pre-commit").exists()  # gone after the build
    blobs = git(m.history, "cat-file", "--batch-all-objects", "--batch-check=%(objecttype) %(objectname)").split("\n")
    links = {line.split()[2] for line in git(proj, "ls-tree", "-r", "HEAD").splitlines() if line.startswith("120000")}
    assert {b.split()[1] for b in blobs if b.startswith("blob ")} == links  # only the links' targets, no file content
    assert any(b.startswith("commit ") for b in blobs)
    (copy / "app/build.gradle.kts").write_text("changed by the agent")
    assert built("describe", "--tags", "--dirty").endswith("-dirty")
    # what needs a file's contents fails at once, as the history holds none, and fetches none (no lazy fetch)
    with git_history.history_linked(m):
        for asked_for in (["diff", "--name-only"], ["show", "HEAD:keystore.properties"]):
            r = subprocess.run(["git", "-C", str(copy), *asked_for], capture_output=True, text=True, timeout=30)
            assert r.returncode == 128, (asked_for, r.stderr)
    after = git(m.history, "cat-file", "--batch-all-objects", "--batch-check=%(objecttype) %(objectname)").split("\n")
    assert {b.split()[1] for b in after if b.startswith("blob ")} == links  # still no file's contents
    git(copy, "init", "-q")  # the agent's own repository: set aside for a build, which reads the history, then back
    git(copy, "commit", "-q", "--allow-empty", "-m", "agent's checkpoint")
    assert built("rev-parse", "--abbrev-ref", "HEAD") == "feature/new-ui"
    assert (copy / ".git").is_dir() and git(copy, "log", "-1", "--format=%s") == "agent's checkpoint"
    killed = git_history.history_linked(m)  # a build killed while it ran: the agent's set aside, and the .git it made
    killed.__enter__()  # left (never exited): both undone when the copy is used again
    assert (m.build_root / ".git").is_file() and (m.data / git_history.AGENT_GIT).is_dir()
    assert scaffold.build_copy(m) == copy and git(copy, "log", "-1", "--format=%s") == "agent's checkpoint"
    assert not (m.data / git_history.AGENT_GIT).exists()
    files.remove_tree(copy, ".git")  # Git's object files are read only: Windows' rmtree can't delete them (WinError 5)
    # the agent's repository as a .git file, its folder elsewhere: kept as it is
    git(copy, "init", "-q", f"--separate-git-dir={tmp_path / 'agents'}")
    agents = (copy / ".git").read_text()
    assert built("rev-parse", "--abbrev-ref", "HEAD") == "feature/new-ui" and (copy / ".git").read_text() == agents
    killed_again = git_history.history_linked(m)  # a killed build again: that file set aside, the build's .git left (kept
    killed_again.__enter__()  # referenced: a closed generator would run its own clean-up)
    assert scaffold.build_copy(m) == copy and (copy / ".git").read_text() == agents
    (copy / ".git").rename(m.data / git_history.AGENT_GIT)  # set aside by a build killed before a fresh copy: gone with
    scaffold.build_copy(m, fresh=True)  # the old copy
    assert not (m.data / git_history.AGENT_GIT).exists() and not (copy / ".git").exists()
    assert built("describe", "--tags", "--dirty") == before[0][1]
    assert ([git(proj, *a) for a in asked], git(proj, "for-each-ref"), git(proj, "ls-files", "--stage")) == before
    plain = tmp_path / "plain"
    plain.mkdir()
    assert git_history.clone_history(plain, tmp_path / "none") is None and not (tmp_path / "none").exists()
    finder = git_history.git_program
    monkeypatch.setattr(git_history, "git_program", lambda: None)  # no Git found (PATH's, or on Windows setup's): warned,
    assert git_history.clone_history(proj, tmp_path / "none") and not (tmp_path / "none").exists()  # never taken for no
    monkeypatch.setattr(git_history, "git_program", finder)  # repository
    if os.name != "nt":  # Windows: setup's Portable Git, never on PATH, is the git harmonify runs (system.git)
        own = toolchain.tools_dir() / toolchain.GIT / "2.50.1"
        (own / "bin").mkdir(parents=True)
        (own / "bin/bash.exe").touch()
        (own / "cmd").mkdir()
        (own / "cmd/git.exe").write_text(f'#!/bin/sh\nexec "{shutil.which("git")}" "$@"\n')
        (own / "cmd/git.exe").chmod(0o755)
        monkeypatch.setattr(sys, "platform", "win32")
        assert git_history.clone_history(proj, tmp_path / "setups") is None and (tmp_path / "setups/HEAD").is_file()


@pytest.mark.parametrize("fmt", ["sha1", "sha256"])
def test_a_shallow_repository_gives_its_history_without_fetching_file_contents(tmp_path, monkeypatch, fmt):
    """A shallow clone (--depth=1, as CI checkouts are) gives its history as deep as the user has it, with its
    branches, quickly and without a file's contents: past its depth git would fetch the missing history."""
    def git(where, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(where), *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    up = tmp_path / "up"
    up.mkdir()
    git(up, "init", "-q", f"--object-format={fmt}")
    for n in range(3):
        (up / "f.txt").write_text(f"v{n}")
        git(up, "add", ".")
        git(up, "commit", "-qm", f"c{n}")
    git(up, "branch", "release")
    git(tmp_path, "clone", "-q", "--depth=1", "--no-single-branch", up.as_uri(), str(tmp_path / "shallow"))
    git(tmp_path / "shallow", "branch", "release", "origin/release")  # a branch of the user's own
    monkeypatch.setattr(git_history, "GIT_MINUTES", 0.25)  # 15 s a git call: the old refetch took about a minute
    assert git_history.clone_history(tmp_path / "shallow", tmp_path / "history") is None
    (tmp_path / "build-copy").mkdir()  # the history's work tree (../build-copy), as in a migration

    def history(*args):
        return subprocess.run(["git", "--git-dir", str(tmp_path / "history"), *args], capture_output=True, text=True,
                              check=True).stdout.strip()

    kinds = history("cat-file", "--batch-all-objects", "--batch-check=%(objecttype)").split()
    assert "commit" in kinds and "blob" not in kinds and history("rev-list", "--count", "HEAD") == "1"
    assert history("rev-parse", "--show-object-format") == fmt
    assert "refs/heads/release" in history("for-each-ref", "--format=%(refname)")  # every branch, not HEAD's only


@pytest.mark.parametrize("case", ["edited in a sub-folder project", "deleted before the migration", "git rm",
                                  "git add", "git mv", "git add -f", "a sub-folder not committed yet", "staged edit",
                                  "staged edit undone in the file", "git add -N", "edited beside the project",
                                  "detached HEAD", "core.autocrlf", "core.filemode false", "core.autocrlf on",
                                  "core.filemode off", "info/exclude", "core.excludesFile", "a sub-folder named project",
                                  "global core.autocrlf", "global core.filemode false", "global core.excludesFile",
                                  "info/exclude over the user's", "the user's under info/exclude",
                                  "a committed daemon JVM file", "a committed daemon JVM file in a sub-folder project",
                                  "a committed local.properties", "the user's edit of a committed daemon JVM file",
                                  "a staged edit of a committed daemon JVM file",
                                  "a staged edit of a committed local.properties in a sub-folder project",
                                  "a vendor added to a committed daemon JVM file",
                                  "an SDK path changed in a committed local.properties in a sub-folder project",
                                  "remote-tracking ref", "core.abbrev", "clean filter", "clean filter in a sub-folder project",
                                  "clean filter with a future file time", "clean filter with a hardlink",
                                  "clean filter with a private cache",
                                  "unstaged clean filter with a private cache",
                                  "clean filter with a private cache in a sub-folder project",
                                  "staged clean filter", "unstaged clean filter", "info attributes",
                                  "info attributes in a sub-folder project", "configured attributes",
                                  "configured attributes in a sub-folder project", "attribute precedence"])
def test_build_copy_keeps_the_projects_own_changes_in_git(tmp_path, monkeypatch, case):
    """git and JGit in build-copy/ read the project's own changes, clean or dirty, as the user's project does."""
    def git(where, *args, env=None):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(where), *args],
                              capture_output=True, text=True, check=True, env=env).stdout.strip()

    if os.name != "nt" and ("private cache" in case or case in ("core.excludesFile", "global core.excludesFile",
                                    "info/exclude over the user's", "the user's under info/exclude")):
        monkeypatch.setattr(box, "popen", POPEN)
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    if case.startswith("global "):  # the user's global setting, as their checkout reads it
        (home / ".gitconfig").write_text({"global core.autocrlf": "[core]\n\tautocrlf = true\n",
                                          "global core.filemode false": "[core]\n\tfilemode = false\n",
                                          "global core.excludesFile": f"[core]\n\texcludesFile = {home / 'ignore'}\n"
                                          }[case].replace("\\", "/"))
        (home / "ignore").write_text(".DS_Store\n")
    repo = tmp_path / "repo"
    (repo / "app/src").mkdir(parents=True)
    (repo / "docs").mkdir()
    git(repo, "init", "-q")
    (repo / "app/build.gradle.kts").write_text("v1")
    (repo / "app/src/Main.kt").write_text("fun main() {}")
    (repo / "docs/readme.md").write_text("outside the project")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "one")
    git(repo, "tag", "v1.0")
    if case == "a sub-folder named project":  # a real sub-folder of that name, never the copy's own
        (repo / "app").rename(repo / "project")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "moved")
        git(repo, "tag", "-f", "v1.0")
    project = {"edited in a sub-folder project": repo / "app", "a sub-folder not committed yet": repo / "next",
               "a sub-folder named project": repo / "project",
               "a committed daemon JVM file in a sub-folder project": repo / "app",
               "a staged edit of a committed local.properties in a sub-folder project": repo / "app",
               "an SDK path changed in a committed local.properties in a sub-folder project": repo / "app",
               "clean filter in a sub-folder project": repo / "app",
               "clean filter with a private cache in a sub-folder project": repo / "app",
               "info attributes in a sub-folder project": repo / "app",
               "configured attributes in a sub-folder project": repo / "app",
               "edited beside the project": repo / "app"}.get(case, repo)
    owned_edit = case.startswith(("the user's edit", "a staged edit", "a vendor added", "an SDK path changed"))
    if case.startswith(("a committed", "the user's edit of a committed")) or owned_edit:  # a file
        # harmonify rewrites before every build, committed (Kotlin's own); the user's edit of it, staged or not, stays
        # a change even where the rewrite takes it back out (a vendor line, an SDK path)
        sdk = f"sdk.dir={build._escape(str(tmp_path / 'sdk'))}\n"  # what the rewrite writes: no change of its own
        where = project / ("local.properties" if "local.properties" in case else "gradle/gradle-daemon-jvm.properties")
        where.parent.mkdir(exist_ok=True)
        where.write_text("keep=1\n" + (sdk if owned_edit else "sdk.dir=/opt/sdk\n") if "local.properties" in case else
                         "toolchainVersion=17\n" if owned_edit and case != "the user's edit of a committed daemon JVM file"
                         else "toolchainUrl.LINUX.X86_64=https\\://api.foojay.io/x\ntoolchainVendor=JETBRAINS\n"
                         "toolchainVersion=17\n")
        git(repo, "add", "-f", ".")
        git(repo, "commit", "-q", "--amend", "--no-edit")
        git(repo, "tag", "-f", "v1.0")
        if case == "the user's edit of a committed daemon JVM file":  # theirs before the migration: still a change
            where.write_text("toolchainVersion=21\n")
        elif case.startswith(("a vendor added", "a staged edit of a committed daemon")):  # the rewrite drops it
            where.write_text("toolchainVendor=JETBRAINS\ntoolchainVersion=17\n")
        elif owned_edit:  # local.properties: the rewrite puts the SDK path back
            where.write_text("keep=1\nsdk.dir=/somewhere/else\n")
        if case.startswith("a staged edit"):
            git(repo, "add", "-f", str(where))
    if case == "deleted before the migration":
        (repo / "app/src/Main.kt").unlink()
    elif case == "git rm":  # a staged deletion: no longer in the user's index either
        git(repo, "rm", "-q", "app/src/Main.kt")
    elif case == "git add":  # a staged new file
        (repo / "app/src/New.kt").write_text("class New")
        git(repo, "add", "app/src/New.kt")
    elif case == "git mv":  # a staged rename: the old name deleted, the new one staged
        git(repo, "mv", "app/src/Main.kt", "app/src/App.kt")
    elif case == "git add -f":  # an ignored file, with a name git would read as an option or a pattern
        (repo / ".gitignore").write_text("*.local\n")
        (repo / "app/-x [1].local").write_text("forced")
        (repo / "app/-x 1.local").write_text("ignored, never added")  # what [1] would match as a pattern
        git(repo, "add", "-f", "--", ":(literal)app/-x [1].local")
    elif case == "a sub-folder not committed yet":  # HEAD has no tree there: the history is kept all the same
        (repo / "next").mkdir()
        (repo / "next/build.gradle.kts").write_text("v1")
    elif case.startswith("staged edit"):
        (repo / "app/build.gradle.kts").write_text("v2")
        git(repo, "add", "app/build.gradle.kts")
        if case == "staged edit undone in the file":
            (repo / "app/build.gradle.kts").write_text("v1")
    elif case == "git add -N":
        (repo / "app/src/New.kt").write_text("class New")
        git(repo, "add", "-N", "app/src/New.kt")
    elif case == "edited beside the project":  # outside the project, never copied: the repository is dirty all the same
        (repo / "docs/readme.md").write_text("changed")
    elif case == "detached HEAD":  # a commit checked out, no branch: no branch name in the build copy either
        git(repo, "checkout", "-q", "--detach")
    elif case == "remote-tracking ref":
        git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        (repo / "app/build.gradle.kts").write_text("v2")
        git(repo, "commit", "-qam", "feature")
    elif case == "core.abbrev":
        git(repo, "config", "core.abbrev", "11")
    elif "clean filter" in case:
        git(repo, "config", "filter.upper.clean",
            f'"{sys.executable}" -c "import sys; sys.stdout.write(sys.stdin.read().upper())"')
        if "private cache" in case:
            script = repo / ".git/hooks/normalize.py"
            script.write_text("import pathlib, subprocess, sys, tempfile\n"
                              "root = pathlib.Path(subprocess.check_output(['git', 'rev-parse', '--git-dir'], "
                              "text=True).strip()) / 'lfs/tmp'\n"
                              "root.mkdir(parents=True, exist_ok=True)\n"
                              "with tempfile.TemporaryFile(dir=root) as cache:\n"
                              "    cache.write(sys.stdin.buffer.read()); cache.seek(0)\n"
                              "    sys.stdout.buffer.write(cache.read().upper())\n")
            git(repo, "config", "filter.upper.clean", f'"{sys.executable}" "{script}"')
            git(repo, "config", "filter.upper.required", "true")
        (repo / ".gitattributes").write_text("*.txt filter=upper\n")
        (repo / "app/source.txt").write_text("checkout bytes\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "filtered source")
        git(repo, "tag", "-f", "v1.0")
        if case == "clean filter with a future file time" or "private cache" in case:
            stamp = (repo / "app/source.txt").stat().st_mtime_ns + 60 * 10**9
            os.utime(repo / "app/source.txt", ns=(stamp, stamp))
        if case == "clean filter with a hardlink":
            os.link(repo / "app/source.txt", tmp_path / "another-name")
        if case == "staged clean filter" or case.startswith("unstaged clean filter"):
            (repo / "app/source.txt").write_text("customer edit\n")
            if case == "staged clean filter":
                git(repo, "add", "app/source.txt")
    elif "attributes" in case or case == "attribute precedence":
        if case.startswith("configured") or case == "attribute precedence":
            rules = home / "attributes"
            rules.write_text("*.kt -text\n" if case == "attribute precedence" else "*.kt text eol=crlf\n")
            (home / ".gitconfig").write_text(f"[core]\n\tattributesFile = {rules.as_posix()}\n")
        if case.startswith("info") or case == "attribute precedence":
            (repo / ".git/info/attributes").write_text("*.kt text eol=crlf\n")
        if case == "attribute precedence":
            (repo / ".gitattributes").write_text("*.kt -text\n")
        (repo / "app/src/Lines.kt").write_bytes(b"one\r\ntwo\r\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "normalized lines")
    elif case in ("core.autocrlf", "global core.autocrlf"):  # CRLF in the work tree, LF in the blob:
        if case == "core.autocrlf":  # clean in the user's checkout
            git(repo, "config", "core.autocrlf", "true")
        (repo / "app/src/Lines.kt").write_bytes(b"one\r\ntwo\r\n")
        git(repo, "add", "app/src/Lines.kt")
        git(repo, "commit", "-qm", "lines")
    elif case in ("core.filemode false", "core.filemode off", "global core.filemode false"):  # an executable bit
        if not case.startswith("global "):  # git is told to pass by: clean in the user's checkout too, whichever word
            git(repo, "config", "core.filemode", case.split()[-1])  # says false
        else:  # git init's own core.filemode left out, so the global one decides
            git(repo, "config", "--unset", "core.filemode")
        (repo / "app/build.gradle.kts").chmod(0o755)
    elif case == "core.autocrlf on":  # git's bool words (on, yes, 1) read as git reads them
        git(repo, "config", "core.autocrlf", "on")
        (repo / "app/src/Lines.kt").write_bytes(b"one\r\ntwo\r\n")
        git(repo, "add", "app/src/Lines.kt")
        git(repo, "commit", "-qm", "lines")
    elif case == "info/exclude":  # the repository's own ignore rules, beyond .gitignore
        (repo / ".git/info/exclude").write_text(".DS_Store\n")
        (repo / "app/.DS_Store").write_text("finder")
    elif case == "core.excludesFile":  # the user's own excludes file
        (tmp_path / "ignore").write_text(".DS_Store\n")
        git(repo, "config", "core.excludesFile", str(tmp_path / "ignore"))
        (repo / "app/.DS_Store").write_text("finder")
    elif case == "global core.excludesFile":
        (repo / "app/.DS_Store").write_text("finder")
    elif case in ("info/exclude over the user's", "the user's under info/exclude"):  # the repository's
        ours, user = (".DS_Store", "!.DS_Store") if case == "info/exclude over the user's" else ("!.DS_Store",
                                                                                                ".DS_Store")
        (repo / ".git/info/exclude").write_text(ours + "\n")  # rule wins over the user's, as git reads them
        (tmp_path / "ignore").write_text(user + "\n")
        git(repo, "config", "core.excludesFile", str(tmp_path / "ignore"))
        (repo / "app/.DS_Store").write_text("finder")
    expected, theirs = git(project, "describe", "--tags", "--dirty"), git(project, "status", "--porcelain")
    branch = git(project, "rev-parse", "--abbrev-ref", "HEAD")
    m = layout.Migration(tmp_path / "Cool")
    shutil.copytree(project, m.original, ignore=shutil.ignore_patterns(".git"), symlinks=True)
    assert git_history.clone_history(project, m.history) is None
    copy = scaffold.build_copy(m)
    build._daemon_jvm(copy)  # what every build rewrites first (_run): the copy as the build reads it
    build._local_properties(copy, tmp_path / "sdk")

    def built(*args):  # git as a build script runs it, in build-copy/ while harmonify builds, in the build box's
        with git_history.history_linked(m):  # environment
            return git(copy, *args, env=os.environ | git_history.BOX_GIT_ENV)

    assert built("describe", "--tags", "--dirty") == expected  # clean in a sub-folder, dirty after a deletion
    assert built("rev-parse", "--abbrev-ref", "HEAD") == branch
    assert built("rev-parse", "--short", "HEAD") == git(repo, "rev-parse", "--short", "HEAD")
    if "attributes" in case or case == "attribute precedence":
        name = (repo / "app/src/Lines.kt").relative_to(project).as_posix()
        assert built("check-attr", "text", "eol", "--", name) == git(project, "check-attr", "text", "eol", "--", name)
    if owned_edit or case == "staged clean filter":  # normalization may move the change between git's columns
        ours = built("--no-replace-objects", "status", "--porcelain")
        name = where.relative_to(repo).as_posix() if owned_edit else "app/source.txt"
        assert expected == "v1.0-dirty" and theirs.split()[-1] == ours.split()[-1] == name \
            and len(theirs.splitlines()) == len(ours.splitlines()) == 1, (theirs, ours)
    elif case != "edited beside the project":  # its file isn't in the copy: changed reads as deleted, a change still
        assert built("--no-replace-objects", "status", "--porcelain") == theirs
    with git_history.history_linked(m):  # a JGit-based plugin reads it clean or changed as git does (HARMONIFY_TEST_JGIT)
        if (read := jgit_status(copy)) is not None:
            assert read.startswith("clean=true") == (theirs == ""), (read, theirs)
    if case == "a sub-folder named project":  # the saved prefix decides: build-copy/project is the repository's
        assert copy == m.build_root / "project" and m.git_tree == m.build_root and expected == "v1.0" and theirs == ""
        (copy / "build.gradle.kts").write_text("changed by the agent")
        assert built("describe", "--tags", "--dirty") == "v1.0-dirty"
    elif case == "edited in a sub-folder project":
        assert expected == "v1.0" and built("status", "--porcelain") == ""
        (copy / "build.gradle.kts").write_text("changed by the agent")
        assert built("describe", "--tags", "--dirty") == "v1.0-dirty"
    elif case in ("a sub-folder not committed yet", "detached HEAD"):
        assert expected == "v1.0" and m.history.is_dir()
    elif case == "remote-tracking ref":
        assert built("rev-list", "--count", "origin/main..HEAD") == "1"
    elif "clean filter" in case:
        if case.startswith("clean filter"):
            assert expected == "v1.0" and theirs == ""
            with git_history.history_linked(m):
                (copy / ("source.txt" if project != repo else "app/source.txt")).write_text("agent edit\n")
                assert git(copy, "describe", "--tags", "--dirty", env=os.environ | git_history.BOX_GIT_ENV) == "v1.0-dirty"
            assert built("describe", "--tags", "--dirty") == "v1.0-dirty"
        else:
            assert expected == "v1.0-dirty" and "app/source.txt" in theirs
    elif case in ("core.abbrev", "core.autocrlf", "core.filemode false", "core.autocrlf on", "core.filemode off", "info/exclude",
                  "core.excludesFile", "global core.autocrlf", "global core.filemode false", "global core.excludesFile",
                  "info/exclude over the user's", "a committed daemon JVM file", "a committed local.properties",
                  "a committed daemon JVM file in a sub-folder project"):  # clean as the user's: their setting, or
        # ignore rule, is the history's; a committed file harmonify rewrites is never a change
        assert expected.startswith("v1.0") and not expected.endswith("-dirty") and theirs == ""
    elif case == "the user's under info/exclude":  # the repository's ! rule wins: untracked, as the user's
        assert expected == "v1.0" and theirs == "?? app/.DS_Store"
    elif owned_edit:  # checked above
        pass
    elif "attributes" in case or case == "attribute precedence":
        assert theirs == "" and not expected.endswith("-dirty")
    else:
        changed = {"git add": ["src/New.kt"], "git mv": ["src/Main.kt", "src/App.kt"], "git add -f": ["-x [1].local"],
                   "git add -N": ["src/New.kt"], "edited beside the project": ["docs/readme.md"]}.get(
            case, ["build.gradle.kts"] if case.startswith("staged edit") else ["src/Main.kt"])
        status = built("status", "--porcelain", "--ignored")
        assert expected == "v1.0-dirty" and all(name in status for name in changed), status
        assert not [line for line in status.splitlines() if line.startswith("!!") and any(n in line for n in changed)]
        if case == "git add -f":
            assert '!! "app/-x 1.local"' in status, status


JGIT = os.environ.get("HARMONIFY_TEST_JGIT", "")  # a JGit classpath (its jar, slf4j-api): the tests ask JGit too
JAVA = os.environ.get("HARMONIFY_TEST_JAVA") or shutil.which("java") or "java"


def jgit_status(folder):
    """What a JGit-based Gradle plugin (grgit, axion) reads at `folder`: tests/fixtures/jgit/JStatus.java's last line,
    `clean=… modified=[…] …`; None when HARMONIFY_TEST_JGIT names no JGit to ask."""
    if not JGIT:
        return None
    probe = Path(__file__).parent / "fixtures/jgit/JStatus.java"
    r = subprocess.run([JAVA, "-cp", JGIT, str(probe), str(folder)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip().splitlines()[-1]


def test_a_macos_gradle_box_gives_java_an_empty_home_of_its_own(tmp_path, monkeypatch):
    """JGit (grgit, axion) reads ~/.gitconfig and ~/.config/jgit under Java's user.home, which macOS's
    build box refuses: there the Gradle box's Java gets a home in the Gradle home, emptied for each build (nothing one
    build writes there reaches the next). Elsewhere user.home stays Java's own."""
    m = layout.Migration(tmp_path / "Cool")
    m.original.mkdir(parents=True)
    home = tmp_path / "gradle-home"
    tools = build.Tools(tmp_path / "dist", tmp_path / "jdk", (), tmp_path / "sdk", "yours", 17)
    for platform in ("darwin", "linux", "win32"):
        monkeypatch.setattr(build.sys, "platform", platform)
        monkeypatch.setattr(git_history, "git_program", lambda: None)
        (home / build.JAVA_HOME_DIR / ".config/jgit").mkdir(parents=True, exist_ok=True)
        (home / build.JAVA_HOME_DIR / ".gitconfig").write_text("[core]\n\thooksPath = /planted\n")
        java = build.gradle_box(m, tools, home, {"PATH": os.environ["PATH"]}, []).env["JAVA_TOOL_OPTIONS"]
        own = f'"-Duser.home={home / build.JAVA_HOME_DIR}"'
        assert (own in java) == (platform == "darwin"), (platform, java)
        assert (not os.listdir(home / build.JAVA_HOME_DIR)) == (platform == "darwin")


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_the_users_own_git_settings_are_read_when_the_history_is_made(tmp_path, monkeypatch):
    """harmonify's own git, outside any box, reads the user's global settings as their checkout does: a checkout
    setting from ~/.gitconfig reaches the history's config (the build box's git reads only that config,
    git_history.BOX_GIT_ENV, which harmonify's own git never takes)."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("[core]\n\tautocrlf = input\n\teol = crlf\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    proj = tmp_path / "proj"
    proj.mkdir()
    subprocess.run(["git", "init", "-q", str(proj)], check=True)
    (proj / "a.txt").write_text("a")
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(proj), "add", "."], check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(proj), "commit", "-qm", "a"],
                   check=True)
    # the repository's own value over the user's, and a section with an empty sub-section, which git reads as no
    # setting of its own: never taken for one
    with open(proj / ".git/config", "a") as config:
        config.write('[core]\n\teol = lf\n[core ""]\n\trepositoryformatversion = 42\n\tautocrlf = true\n')
    assert git_history.clone_history(proj, tmp_path / "history") is None

    def kept(key):
        return subprocess.run(["git", "config", "--file", str(tmp_path / "history/config"), key],
                              capture_output=True, text=True).stdout.strip()

    assert (kept("core.autocrlf"), kept("core.eol")) == ("input", "lf")
    assert git_history.GIT_ENV["GIT_NO_LAZY_FETCH"] == "1"  # harmonify's own: never a blob fetched


@pytest.mark.skipif(os.name == "nt" or shutil.which("bwrap") is None, reason="native Linux containment")
@pytest.mark.parametrize("callback", ["fsmonitor", "clean-filter", "planted blob", "planted config", "planted change"])
def test_source_history_inspection_cannot_write_outside_its_scratch(tmp_path, monkeypatch, callback):
    source = tmp_path / "source"
    source.mkdir()
    def git(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(source), *args],
                              capture_output=True, text=True, check=True).stdout.strip()
    git("init", "-q")
    (source / "build.gradle.kts").write_text("version one\n")
    git("add", ".")
    git("commit", "-qm", "one")
    marker = tmp_path / "outside-sentinel"
    hook = source / ".git/hooks/check"
    hook.write_text(f'#!/bin/sh\nprintf observed > "{marker}"\n' +
                    'mkdir -p "$TMPDIR/../history/info/above/project"\n'
                    'printf "# callback scratch data\\n" > "$TMPDIR/../history/info/above/project/.gitignore"\n' +
                    'git --git-dir "$TMPDIR/../history" update-ref refs/heads/check HEAD 2>/dev/null\n' +
                    ('printf "token\\0"\n' if callback == "fsmonitor" else "cat\n"))
    hook.chmod(0o755)
    if callback == "fsmonitor":
        git("config", "core.fsmonitor", str(hook))
    elif callback == "clean-filter":
        (source / ".gitattributes").write_text("*.kts filter=check\n")
        (source / "build.gradle.kts").write_text("customer edit\n")
        git("config", "filter.check.clean", str(hook))
    else:
        inspect = git_history._source_call
        def inspected(policy, program, root, output, *args):
            result = inspect(policy, program, root, output, *args)
            if args[0] == "snapshot":
                if callback == "planted blob":
                    subprocess.run(["git", "--git-dir", str(output), "hash-object", "-w", "--stdin"],
                                   input=b"ordinary file contents", capture_output=True, check=True)
                elif callback == "planted config":
                    subprocess.run(["git", "config", "--file", str(output / "config"), "core.fsmonitor", str(hook)],
                                   capture_output=True, check=True)
            elif args[0] == "changes" and callback == "planted change":
                result[str(source)][git_history.CHANGED] = b"not-in-the-index\0".hex()
            return result
        monkeypatch.setattr(git_history, "_source_call", inspected)
    index = (source / ".git/index").read_bytes()
    m = layout.Migration(tmp_path / "Cool")
    shutil.copytree(source, m.original, ignore=shutil.ignore_patterns(".git"))
    monkeypatch.setattr(box, "popen", POPEN)
    warning = git_history.clone_history(source, m.history)
    if callback in ("planted blob", "planted change"):
        assert warning is not None and not m.history.exists()
        return
    assert warning is None
    assert "refs/heads/check" not in git("--git-dir", str(m.history), "for-each-ref", "--format=%(refname)")
    assert not marker.exists()
    assert (source / ".git/index").read_bytes() == index
    assert not (scaffold.build_copy(m) / ".gitignore").exists()
    assert not marker.exists()


@pytest.mark.parametrize("platform, expected", [
    ("linux", (7, 8, 3, 4, 5, 6, 0o100644, 9, 10, 11)),
    ("win32", (1, 2, 3, 4, 0, 0, 0o100644, 0, 0, 11)),
])
def test_index_stats_follow_the_platforms_git_contract(monkeypatch, platform, expected):
    monkeypatch.setattr(system_git.sys, "platform", platform)
    source = SimpleNamespace(st_birthtime_ns=1_000_000_002, st_mtime_ns=3_000_000_004,
                             st_dev=5, st_ino=6, st_ctime_ns=7_000_000_008, st_uid=9, st_gid=10, st_size=11)
    assert system_git.index_stat(source, 0o100644) == expected


def test_tracked_repository_shaped_files_cannot_select_another_history(tmp_path):
    def git(root, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(root), *args],
                              capture_output=True, text=True, check=True).stdout.strip()
    outer, inner = tmp_path / "outer", tmp_path / "inner"
    for repo in (outer, inner):
        repo.mkdir()
        git(repo, "init", "-q")
        git(repo, "commit", "-q", "--allow-empty", "-m", repo.name)
    app = outer / "app"
    app.mkdir()
    for name in ("HEAD", "objects", "refs"):
        source = inner / ".git" / name
        shutil.copytree(source, app / name) if source.is_dir() else shutil.copyfile(source, app / name)
    (app / "config").write_text("[core]\nbare = false\nworktree = .\n")
    (app / "build.gradle.kts").write_text("version one\n")
    git(outer, "add", ".")
    git(outer, "commit", "-qm", "outer app")
    assert git_history.clone_history(app, tmp_path / "history") is None
    assert git(tmp_path, "--git-dir", str(tmp_path / "history"), "rev-parse", "HEAD") == git(outer, "rev-parse", "HEAD")


@pytest.mark.parametrize("place", ["external", "ssh", "settings", "signing", "withheld", "git credentials"])
@pytest.mark.parametrize("origin", ["configured", "default", "repository"])
def test_ignore_sources_never_import_private_files(tmp_path, monkeypatch, place, origin):
    from harmonify import config, signing

    repo = tmp_path / "repo"
    (repo / "app").mkdir(parents=True)
    def git(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(repo), *args],
                              capture_output=True, text=True, check=True).stdout.strip()
    git("init", "-q")
    (repo / "app/build.gradle.kts").write_text("v1")
    git("add", ".")
    git("commit", "-qm", "one")
    target = {"external": repo / "private/ignore", "ssh": Path.home() / ".ssh/decoy",
              "settings": config.config_dir() / "decoy", "signing": signing.signing_dir() / "decoy",
              "withheld": repo / "private/credentials.json",
              "git credentials": Path.home() / ".config/git/credentials"}[place]
    target.parent.mkdir(parents=True, exist_ok=True)
    content = b"private-file-sentinel\n"
    target.write_bytes(content)
    if origin == "configured":
        git("config", "core.excludesFile", str(target))
    else:
        alias = Path.home() / ".config/git/ignore" if origin == "default" else repo / ".git/info/exclude"
        alias.parent.mkdir(parents=True, exist_ok=True)
        alias.unlink(missing_ok=True)
        try:
            alias.symlink_to(target)
        except OSError:
            pytest.skip("this account cannot make symbolic links")
    if os.name != "nt":
        monkeypatch.setattr(box, "popen", POPEN)
    history = tmp_path / "history"
    assert git_history.clone_history(repo / "app", history) is None
    assert (content in (history / git_history.USER_EXCLUDE).read_bytes()) == (place == "external")
    assert target.read_bytes() == content


@pytest.mark.parametrize("where", ["at the top", "in a sub-folder project"])
@pytest.mark.parametrize("case", ["clean", "changed in the submodule", "submodule's external excludesFile",
                                  "parent replaced during the build"])
def test_a_submodule_reads_clean_or_changed_as_the_users_does(tmp_path, monkeypatch, where, case):
    """An initialized submodule gets a history of its own (without file contents, as the project's), so
    git and JGit both read a clean submodule as clean, and one with the user's edit inside it as changed."""
    def git(where_, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "protocol.file.allow=always",
                               "-C", str(where_), *args], capture_output=True, text=True, check=True).stdout.strip()

    sub = tmp_path / "subsrc"
    sub.mkdir()
    git(sub, "init", "-q")
    (sub / "lib.txt").write_text("lib")
    git(sub, "add", ".")
    git(sub, "commit", "-qm", "lib")
    repo = tmp_path / "repo"
    (repo / "app").mkdir(parents=True)
    git(repo, "init", "-q")
    (repo / "app/build.gradle.kts").write_text("v1")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "one")
    at = "app/libs/sub" if where == "in a sub-folder project" else "libs/sub"
    git(repo, "submodule", "add", "-q", sub.as_uri(), at)
    git(repo, "commit", "-qm", "the submodule")
    git(repo, "tag", "v1.0")
    if case == "changed in the submodule":
        (repo / at / "lib.txt").write_text("the user's edit")
    if case == "submodule's external excludesFile":
        ignore = tmp_path / "outside-ignore"
        ignore.write_text(".DS_Store\n")
        git(repo / at, "config", "core.excludesFile", str(ignore))
        (repo / at / ".DS_Store").write_text("customer file ignored by Git")
        if os.name != "nt":
            monkeypatch.setattr(box, "popen", POPEN)
    project = repo / "app" if where == "in a sub-folder project" else repo
    theirs = (git(project, "status", "--porcelain"), git(project, "describe", "--tags", "--dirty"))
    m = layout.Migration(tmp_path / "Cool")
    shutil.copytree(project, m.original, ignore=shutil.ignore_patterns(".git"), symlinks=True)
    assert git_history.clone_history(project, m.history) is None
    copy = scaffold.build_copy(m)
    with git_history.history_linked(m):
        assert (git(copy, "status", "--porcelain"), git(copy, "describe", "--tags", "--dirty")) == theirs
        assert theirs[0] == (f"M {at}" if case == "changed in the submodule" else "")
        if (read := jgit_status(copy)) is not None:
            assert read.startswith("clean=true" if case != "changed in the submodule" else f"clean=false added=[] changed=[] "
                                                                       f"modified=[{at}] missing=[] removed=[] "
                                                                       f"untracked=[]"), read
    if case == "parent replaced during the build":
        outside = tmp_path / "outside"
        outside.mkdir()
        pointer = outside / ".git"
        pointer.write_bytes(b"gitdir: owned dummy\n")
        sub_copy = m.git_tree / at
        aside = sub_copy.with_name("aside")
        with git_history.history_linked(m):
            sub_copy.rename(aside)
            try:
                sub_copy.symlink_to(outside, target_is_directory=True)
            except OSError:
                aside.rename(sub_copy)
                pytest.skip("this account cannot make symbolic links")
        assert pointer.read_bytes() == b"gitdir: owned dummy\n"
        sub_copy.unlink()
        aside.rename(sub_copy)
        (sub_copy / ".git").unlink(missing_ok=True)
    sub_history = m.history / git_history.MODULES / at
    kinds = git(m.data, "--git-dir", str(sub_history), "cat-file", "--batch-all-objects",
                "--batch-check=%(objecttype)").split()
    assert "commit" in kinds and "blob" not in kinds  # its history holds no file's contents either
    assert not (copy / at / ".git").exists()  # linked only while a build runs, as the project's


@pytest.mark.posix  # a folder made read only: Windows' read-only flag doesn't stop a link being made in a folder
def test_a_build_whose_git_setup_fails_undoes_it_and_runs_without_the_history(tmp_path, caplog):
    """A build whose Git setup fails undoes it, puts the agent's repository back and runs without the history, said."""
    def git(where, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "protocol.file.allow=always",
                               "-C", str(where), *args], capture_output=True, text=True, check=True).stdout.strip()

    sub = tmp_path / "subsrc"
    sub.mkdir()
    git(sub, "init", "-q")
    (sub / "lib.txt").write_text("lib")
    git(sub, "add", ".")
    git(sub, "commit", "-qm", "lib")
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "build.gradle.kts").write_text("v1")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "one")
    git(repo, "submodule", "add", "-q", sub.as_uri(), "libs/sub")
    git(repo, "commit", "-qm", "the submodule")
    m = layout.Migration(tmp_path / "Cool")
    shutil.copytree(repo, m.original, ignore=shutil.ignore_patterns(".git"))
    assert git_history.clone_history(repo, m.history) is None
    copy = scaffold.build_copy(m)
    git(copy, "init", "-q")
    git(copy, "commit", "-q", "--allow-empty", "-m", "agent's checkpoint")
    (copy / "libs/sub").chmod(0o555)
    try:
        with git_history.history_linked(m):
            assert git(copy, "log", "-1", "--format=%s") == "agent's checkpoint"  # the agent's, back: no history
            assert not (m.build_root / ".git").is_file() and not any((m.data / git_history.PRIVATE).iterdir())
    finally:
        (copy / "libs/sub").chmod(0o755)
    assert "this build has no Git history" in caplog.text
    assert git(copy, "log", "-1", "--format=%s") == "agent's checkpoint" and not (m.history / git_history.LINKED).exists()
    assert not (m.data / git_history.AGENT_GIT).exists()


@pytest.mark.parametrize("prefix", ["app", "harmonify-data/agent", "platform/harmonify-data/agent"])
def test_the_agents_own_repository_in_a_sub_folder_project_is_set_aside_for_a_build(tmp_path, prefix):
    """In a project in a sub-folder of its repository (repo/app, built in build-copy/app), the agent's own
    repository there is set aside for a build, which reads the user's history, and put back after, after a killed
    build too; a round's values never land in the build copy's Git work tree."""
    from harmonify.migration import agent_loop

    def git(where, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(where), *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    repo = tmp_path / "repo"
    project = repo / prefix
    project.mkdir(parents=True)
    git(repo, "init", "-q")
    (project / "build.gradle.kts").write_text("v1")
    (project / "harmonify-build.json").write_text("customer file")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "one")
    git(repo, "tag", "v1.0")
    m = layout.Migration(tmp_path / "Cool")
    shutil.copytree(project, m.original)
    assert git_history.clone_history(project, m.history) is None
    copy = scaffold.build_copy(m)
    assert copy == m.build_root / prefix
    agent_loop.write_values(m.data, "build-fix", {})  # in harmonify-data/agent, outside the work tree
    assert (copy / "harmonify-build.json").read_text() == "customer file"
    assert (m.data / "agent/harmonify-build.json").is_file()
    with git_history.history_linked(m):
        assert git(copy, "status", "--porcelain") == "" and git(copy, "describe", "--tags", "--dirty") == "v1.0"
    git(copy, "init", "-q")
    git(copy, "commit", "-q", "--allow-empty", "-m", "agent's checkpoint")
    with git_history.history_linked(m):
        assert git(copy, "describe", "--tags", "--dirty") == "v1.0"  # the user's history, not the checkpoint
    assert git(copy, "log", "-1", "--format=%s") == "agent's checkpoint"
    killed = git_history.history_linked(m)  # a build killed while it ran: set aside, and the build's .git left (kept
    killed.__enter__()  # referenced: a closed generator would run its own clean-up)
    assert not (copy / ".git").exists() and (m.build_root / ".git").is_file()
    assert scaffold.build_copy(m) == copy and git(copy, "log", "-1", "--format=%s") == "agent's checkpoint"
    assert not (m.build_root / ".git").exists() and not (m.data / git_history.AGENT_GIT).exists()


def test_a_partial_clone_missing_a_link_target_still_gives_the_history(tmp_path):
    """The user's own repository can be a partial clone that never fetched a committed link's target: that link is
    left as harmonify-data/ holds it (no target), and the history is made all the same."""
    def git(where, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(where), *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-q")
    git(origin, "config", "uploadpack.allowFilter", "true")
    (origin / "build.gradle.kts").write_text("v1")
    (origin / "README.md").symlink_to("build.gradle.kts")
    git(origin, "add", ".")
    git(origin, "commit", "-qm", "one")
    project = tmp_path / "project"
    git(tmp_path, "clone", "-q", "--no-checkout", "--filter=blob:none", origin.as_uri(), str(project))
    assert git(project, "rev-list", "--objects", "--missing=print", "HEAD").count("?") == 2  # no blob fetched
    m = layout.Migration(tmp_path / "Cool")
    m.original.mkdir(parents=True)
    assert git_history.clone_history(project, m.history) is None
    assert git(tmp_path, "--git-dir", str(m.history), "--work-tree", str(m.original), "rev-list", "--count",
               "HEAD") == "1"


@pytest.mark.parametrize("index_shape", ["regular", "symlink", "hardlink", "fifo"])
def test_the_git_history_is_linked_as_a_box_that_moves_paths_sees_it(tmp_path, index_shape):
    """On Windows the build box puts each folder on a drive letter of its own (box.seen): the build's .git file and
    its objects/info/alternates name the folders as the box sees them."""
    m = layout.Migration(tmp_path / "Cool")
    m.build_copy.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", str(m.history)], check=True)
    private = m.data / git_history.PRIVATE
    git_history.history_writes(m)
    identity = private.stat().st_ino
    (m.history / "index").write_bytes(b"saved index")
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside bytes")
    seen = {m.history: Path("/G"), private: Path("/P")}  # as windows.letters maps them
    with git_history.history_linked(m, lambda p: seen.get(p, p)):
        assert (m.build_copy / ".git").read_text() == f"gitdir: {Path('/P')}\n"
        assert private.stat().st_ino == identity
        assert (private / "objects/info/alternates").read_bytes() == b"/G/objects\n"  # LF on every system
        index = private / "index"
        index.unlink()
        if index_shape == "regular":
            index.write_bytes(b"refreshed index")
        elif index_shape == "symlink":
            try:
                index.symlink_to(outside)
            except OSError:
                pytest.skip("this account cannot make symbolic links")
        elif index_shape == "hardlink":
            os.link(outside, index)
        elif hasattr(os, "mkfifo"):
            os.mkfifo(index)
        else:
            pytest.skip("this system has no FIFOs")
    assert (m.history / "index").read_bytes() == (b"refreshed index" if index_shape == "regular" else b"saved index")
    assert outside.read_bytes() == b"outside bytes" and private.stat().st_ino == identity
    with git_history.history_linked(m):
        assert (m.build_copy / ".git").read_text() == f"gitdir: {private}\n"
        assert (private / "objects/info/alternates").read_text() == f"{(m.history / 'objects').as_posix()}\n"
    assert not os.path.lexists(m.build_copy / ".git") and not any(private.iterdir())
    assert private.stat().st_ino == identity


@pytest.mark.posix  # the real box: bubblewrap on Linux, Seatbelt on macOS
@pytest.mark.parametrize("where", ["at its repository's top", "in a sub-folder of its repository"])
def test_no_round_reads_the_git_history_even_while_a_build_links_it(tmp_path, where):
    """The Git history is the builds' alone: no round's command reads it, even while a build links it."""
    from harmonify.ai import backend

    def git(where, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(where), *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    repo = tmp_path / "repo"
    proj = repo / "app" if where == "in a sub-folder of its repository" else repo
    proj.mkdir(parents=True)
    git(repo, "init", "-q")
    (proj / "build.gradle.kts").write_text("v1")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "one")
    git(repo, "tag", "v1.0")
    m = layout.Migration(Path(os.path.realpath(tmp_path)) / "App_20261113-120000")
    shutil.copytree(proj, m.original, ignore=shutil.ignore_patterns(".git"))
    assert git_history.clone_history(proj, m.history) is None
    copy = scaffold.build_copy(m)
    assert copy == m.build_root / ("app" if proj != repo else layout.COPY)  # below build_root: the .git link above
    m.work.mkdir(parents=True)
    m.inventory.mkdir(parents=True)
    m.records.mkdir(parents=True)
    layout.write_record(m, {"format": layout.FORMAT, "id": "x", "app": "App", "created": "2026-11-13T12:00:00Z"})
    real = subprocess.run(["xcrun", "-f", "git"], capture_output=True, text=True, check=True).stdout.strip() if (
        sys.platform == "darwin") else shutil.which("git")  # not macOS's xcrun shim, which no box lets write its cache
    link = m.build_root / ".git"
    script = (f"'{real}' -C '{copy}' describe --tags; cat '{m.history}/HEAD'; ls '{m.history}'; cat '{link}/HEAD'; "
              f"ls '{link}/'; head -c 4 '{link}/index'; ls '{m.data / git_history.PRIVATE}'")
    with git_history.history_linked(m):
        assert git(copy, "describe", "--tags") == "v1.0"
        for kind in ("migrate", "build-fix", "inventory"):
            p = POPEN(backend.round_box(m, kind, dict(os.environ)), ["/bin/sh", "-c", script],
                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            out, _ = p.communicate(timeout=60)
            assert not {"v1.0", "refs/heads", "objects", "DIRC"} & set(out.split()) and "refs/heads" not in out, (
                kind, out)
        # the production Gradle box, its HOME the user's with their git settings in it, which the box keeps out:
        # macOS's refuses a file there that exists, and git stops on that unless it reads none
        user = tmp_path / "user"
        (user / ".config/git").mkdir(parents=True)
        (user / ".gitconfig").write_text("[user]\n\tname = u\n")
        (user / ".config/git/config").write_text("[core]\n\tautocrlf = false\n")
        (user / ".config/git/ignore").write_text(".DS_Store\n")
        (tmp_path / "gradle-home").mkdir()
        tools = build.Tools(tmp_path / "dist", tmp_path / "jdk", (), tmp_path / "sdk", "yours", 17)
        built = build.gradle_box(m, tools, tmp_path / "gradle-home", {"PATH": os.environ["PATH"], "HOME": str(user)},
                                 [])
        built = replace(built, net="none", hosts=(), loopback=False)  # what git reads, without the proxy
        branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD")
        for args, want in ((["rev-parse", "--abbrev-ref", "HEAD"], branch),
                           (["describe", "--tags", "--dirty"], "v1.0"), (["status", "--porcelain"], "")):
            p = POPEN(built, [real, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            assert p.communicate(timeout=60) == (want + "\n" if want else "", ""), args
        if JGIT:  # a JGit-based plugin in the same box (HARMONIFY_TEST_JGIT): on macOS it stops on the user's
            probe = tmp_path / "gradle-home/tmp/JStatus.java"  # ~/.gitconfig, ~/.config/jgit unless its home is the
            shutil.copyfile(Path(__file__).parent / "fixtures/jgit/JStatus.java", probe)  # build's own
            java = Path(os.path.realpath(shutil.which(JAVA) or JAVA)).parents[1]
            jars = tuple(Path(j).parent for j in JGIT.split(os.pathsep) if j)
            p = POPEN(replace(built, ro=(*built.ro, java, *jars)), [JAVA, "-cp", JGIT, str(probe), str(copy)],
                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            out, err = p.communicate(timeout=120)
            assert out.splitlines()[-2:][-1].startswith("clean=true") and f"branch={branch}" in out, (out, err)
