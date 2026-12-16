"""The Android project's repositories: which hosts its Gradle files name, which of them need a login and the names
that login is read from (Gradle properties, environment variables), and which of the user's own Gradle properties its
build files read. Always computed from `original/` (or the project as given), once per start, never from the
agent-writable `build-copy/`."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from harmonify.android.project import SKIP, _Code, _read
from harmonify.android.withhold import _properties
from harmonify.system.files import is_link

ALWAYS_LOGIN = ("maven.pkg.github.com", "pkgs.dev.azure.com")
# the public repositories every Android build reaches (google(), mavenCentral(), gradlePluginPortal())
PUBLIC = ("dl.google.com", "maven.google.com", "repo.maven.apache.org", "repo1.maven.org", "plugins.gradle.org",
          "plugins-artifacts.gradle.org")
BUILD_NAMES = ("gradle.properties",)
BUILD_SUFFIXES = (".gradle", ".gradle.kts", ".versions.toml")
CODE_SUFFIXES = (".kt", ".kts", ".java", ".groovy", ".gradle")  # inside buildSrc and included builds
LIMIT = 5000
_Q = r"""["']([^"'$]+)["']"""
PROPERTY = re.compile(r"(?:providers\.gradleProperty|(?:(?<![\w.])|\b(?:project|rootProject)\.)"
                      rf"(?:findProperty|property|getProperty|hasProperty))\s*\(\s*{_Q}")
EXTRA = re.compile(rf"(?:\bextra|\b(?:project\.|rootProject\.)?properties)\s*\[\s*{_Q}\s*\]")
ENV = re.compile(rf"(?:System\.getenv|providers\.environmentVariable)\s*\(\s*{_Q}")
URL = re.compile(r"""["'](https?://[^"'\s$]+)["']""")


@dataclass(frozen=True)
class Repo:
    host: str  # host, or host:port
    names: tuple[tuple[str, str], ...]  # ("property" | "env", name) its login is read from
    fillable: bool  # every way its login is read is one harmonify can supply
    file: str  # the build file reading it, relative with /


@dataclass(frozen=True)
class Creds:
    """The logins and settings one start gives the Android builds, chosen once from `original/`."""
    props: dict[str, str] = field(repr=False)  # repository logins read as Gradle properties (step-0 answers)
    env: dict[str, str] = field(repr=False)  # repository logins read from the environment
    repos: tuple[Repo, ...] = ()


def _walk(root: Path) -> list[Path]:
    """The build files: every *.gradle(.kts), gradle.properties and version catalog, and the code of buildSrc and of
    the included builds; never through a link, never build outputs."""
    out: list[Path] = []
    included = {"buildSrc"} | set(re.findall(r"""includeBuild\s*\(?\s*["']([^"']+)["']""",
                                             _read(root / "settings.gradle.kts") + _read(root / "settings.gradle")))
    code_roots = [Path(os.path.normpath(root / i)) for i in included]
    for top, dirs, names in os.walk(root):
        # a junction too (Windows): os.walk enters one, and a junction to C:\ would read the whole drive's build files
        dirs[:] = [d for d in dirs if d not in SKIP and d != "build" and not is_link(os.path.join(top, d))]
        here = Path(top)
        in_code = any(here == c or c in here.parents for c in code_roots)
        for n in names:
            if n in BUILD_NAMES or n.endswith(BUILD_SUFFIXES) or n.startswith("settings.") or \
                    (in_code and n.endswith(CODE_SUFFIXES)):
                p = here / n
                if not p.is_symlink():
                    out.append(p)
                    if len(out) >= LIMIT:
                        return out
    return sorted(out)


def _host(url: str) -> str:
    u = urlsplit(url)
    try:
        port = u.port
    except ValueError:
        port = None
    host = (u.hostname or "").lower()
    return f"{host}:{port}" if host and port and port not in (80, 443) else host


def _maven(code: _Code) -> list[tuple[str, _Code | None]]:
    """(url, its block or None) of each `maven { … }` / `maven("…")` / `maven(url = "…")` repository."""
    out: list[tuple[str, _Code | None]] = []
    for body in code.blocks("maven"):
        if m := URL.search(body.text):
            out.append((m[1], body))
    for m in code.find(r"(?<![\w.])maven\s*\(\s*(?:url\s*=\s*)?(?:uri\s*\(\s*)?[\"']"):
        if u := URL.match(code.text, m.end() - 1):
            out.append((u[1], None))
    return out


def _credential_names(block: _Code) -> tuple[list[tuple[str, str]], bool]:
    """The names a repository's credentials read, and whether every read is one harmonify can fill."""
    names: list[tuple[str, str]] = []
    fillable = True
    typed = block.find(r"credentials\s*\(\s*PasswordCredentials")
    named = re.search(r"""(?<![\w.])name\s*(?:=\s*|\s+)["']([\w-]+)["']""", block.text)
    if typed and named:  # Gradle reads <name>Username and <name>Password itself
        names += [("property", named[1] + "Username"), ("property", named[1] + "Password")]
    for cb in block.blocks("credentials"):
        for line in cb.text.splitlines():
            m = re.match(r"\s*(?:username|password|value)\b\s*(?:=|\(|\s)\s*(.+)$", line)
            if not m:
                continue
            expr = m[1]
            found = [("property", n) for n in PROPERTY.findall(expr) + EXTRA.findall(expr)] + \
                [("env", n) for n in ENV.findall(expr)]
            literal = re.fullmatch(r"""\s*["'][^"'$]*["']\s*\)?\s*""", expr)
            if not found and not literal:
                fillable = False
            names += [f for f in found if f not in names]
    return names, fillable


def private(root: Path) -> list[Repo]:
    """The repositories that need a login: those whose Gradle block has credentials, and the always-login hosts
    (GitHub Packages, Azure Artifacts) even without any (then nothing can fill them)."""
    out: list[Repo] = []
    for path in _walk(root):
        if not path.name.endswith((".gradle", ".gradle.kts", ".kt", ".kts", ".groovy")):
            continue
        code = _Code(_read(path))
        for url, block in _maven(code):
            host = _host(url)
            has = block is not None and bool(block.find(r"(?<![\w.])credentials\b"))
            if not host or not (has or host.split(":")[0] in ALWAYS_LOGIN):
                continue
            names, fillable = _credential_names(block) if has and block is not None else ([], False)
            out.append(Repo(host, tuple(names), fillable and bool(names), path.relative_to(root).as_posix()))
    return out


def hosts(root: Path, *, box: bool = False) -> list[str]:
    """Every repository host the project's Gradle files name (with a port when it isn't the default). `box`: as the
    build box's proxy takes them, a plain-http repository as "http://name:port"."""
    found: list[str] = []
    for path in _walk(root):
        if path.name.endswith((".gradle", ".gradle.kts", ".kt", ".kts", ".groovy")):
            for url, _ in _maven(_Code(_read(path))):
                h = _host(url)
                if h and box and urlsplit(url).scheme.lower() == "http":
                    h = f"http://{h}" if ":" in h else f"http://{h}:80"
                if h and h not in found:
                    found.append(h)
    return found


def user_home() -> Path:
    """The user's Gradle home: GRADLE_USER_HOME, else ~/.gradle. Only ever read."""
    v = os.environ.get("GRADLE_USER_HOME")
    return Path(v) if v and os.path.isabs(v) else Path.home() / ".gradle"


def user_properties() -> dict[str, str]:
    """The user's own gradle.properties, as Java reads it ({} when missing)."""
    return {k: v for k, v, _ in _properties(_read(user_home() / "gradle.properties").replace("�", "?")) if k}


def to_ask(repos: list[Repo], have: dict[str, str], again: frozenset[str] = frozenset()) -> list[tuple[Repo, list[str]]]:
    """Each fillable repository with the names harmonify doesn't hold yet: not in the user's gradle.properties (for a
    property), not in harmonify's environment (for a variable), not in `have` (answers stored before). `again`: names
    asked whatever holds them (a refused host's, after an `access` fallback)."""
    user = user_properties()
    out = []
    for r in repos:
        if not r.fillable:
            continue
        missing = [n for kind, n in r.names if n in again or n not in have and (
            n not in user if kind == "property" else not os.environ.get(n))]
        if missing:
            out.append((r, list(dict.fromkeys(missing))))
    return out


def creds(root: Path, stored: dict[str, str]) -> Creds:
    """This start's logins for the Android builds, from `root` (`original/`) only: the stored answers for
    property names, and for environment names a stored answer (given because the environment's was missing or
    refused), else harmonify's environment."""
    repos = tuple(private(root))
    props, env = {}, {}
    for r in repos:
        for kind, n in r.names:
            if kind == "property" and n in stored:
                props[n] = stored[n]
            elif kind == "env" and (v := stored.get(n) or os.environ.get(n)):
                env[n] = v
    return Creds(props, env, repos)
