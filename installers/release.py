"""Builds the release folder each install host serves, from the repository:

  .venv/bin/python installers/release.py OUT [--main URL] [--cn URL] [--python X.Y.Z] [--inputs DIR]
                                             [--platform linux_x86_64|win_amd64|macos_arm64 ...] [--wheel FILE | --version V]
                                             [--tag TAG] [--zip DIR]

OUT/main/ (and OUT/cn/ with --cn) each hold install.sh, install.ps1, manifest.json and files/: the harmonify wheel,
every dependency wheel per platform (the uv.lock pins, binary wheels only), uv's archive and the pinned Python
archive per platform (uv's own file names), and the host's own copies of the two scripts. The manifest is the same
on every host and names every file with its size and SHA-256; the scripts fetch it from the main host only.

--inputs is a cache of what the release downloads (the wheels and Python from the addresses uv.lock and uv name,
uv's archives from uv's releases): a file already there is used as it is, so the operator can place one there.

The wheel is built from a copy of the repository with --main as update.MAIN_HOST (harmonify update's manifest host),
and --version as its version; a --wheel built before must name the same main host.

--tag is the release tag, vX.Y.Z, vX.Y.Z-canary.N, vX.Y.Z-nightly.YYYYMMDD or vX.Y.Z-beta.N: it must name the wheel's
version (X.Y.Z, X.Y.Z.devN, X.Y.ZaYYYYMMDD, X.Y.ZbN), checked before anything is downloaded. --zip, with exactly one
--platform and no --cn, writes DIR/harmonify-<version>-<platform>.zip with the contents of OUT/main and this
checkout's README.md and docs/ beside the installer."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PLACEHOLDER = "https://get.harmonify.example"
PYTHON = (REPO / ".python-version").read_text(encoding="utf-8").strip()  # the Python harmonify runs on and is tested with; uv
# installs it from the release's own copy
if not re.fullmatch(r"\d{1,3}\.\d{1,3}\.\d{1,3}", PYTHON):  # install.sh reads the manifest's python as x.y.z only
    sys.exit(f".python-version must be a full x.y.z version, not {PYTHON!r}")
PLATFORMS = {  # ours -> (uv's archive, uv's Python key suffix, marker environment)
    "linux_x86_64": ("uv-x86_64-unknown-linux-gnu.tar.gz", "linux-x86_64-gnu",
                     {"sys_platform": "linux", "platform_system": "Linux", "os_name": "posix",
                      "platform_machine": "x86_64"}),
    "win_amd64": ("uv-x86_64-pc-windows-msvc.zip", "windows-x86_64-none",
                  {"sys_platform": "win32", "platform_system": "Windows", "os_name": "nt",
                   "platform_machine": "AMD64"}),
    "macos_arm64": ("uv-aarch64-apple-darwin.tar.gz", "macos-aarch64-none",
                    {"sys_platform": "darwin", "platform_system": "Darwin", "os_name": "posix",
                     "platform_machine": "arm64"}),
}
CPYTHON = {"implementation_name": "cpython", "platform_python_implementation": "CPython"}
HOST = re.compile(r"https://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]*[A-Za-z0-9._~-])?")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")  # what the scripts accept as a file name


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def entry(platform: str, role: str, path: Path, dir: str = "", files: str = "") -> dict[str, object]:
    """One manifest line: the scripts read exactly this key order."""
    if not NAME.fullmatch(path.name):
        raise SystemExit(f"release.py: {path.name!r} isn't a file name the installers accept")
    return {"platform": platform, "role": role, "name": path.name, "size": path.stat().st_size,
            "sha256": _sha256(path), "dir": dir, "files": files}


def script(name: str, main: str, files: str) -> str:
    """The installer script `name` with its two host constants set."""
    text = (REPO / "installers" / name).read_text(encoding="utf-8")
    if name.endswith(".sh"):
        consts = {"MAIN_HOST": main, "FILES_HOST": files}
        for const, value in consts.items():
            text, n = re.subn(rf'^{const}="[^"]*"', f'{const}="{value}"', text, flags=re.M)
            assert n == 1, const
    else:
        for const, value in {"$MainHost": main, "$FilesHost": files}.items():
            text, n = re.subn(rf"^{re.escape(const)} = '[^']*'", f"{const} = '{value}'", text, flags=re.M)
            assert n == 1, const
    return text


def write(out: Path, version: str, python: str, inputs: dict[str, list[tuple[str, Path, str]]], main: str,
          cn: str | None = None) -> None:
    """Writes OUT/main (and OUT/cn): `inputs` per platform is (role, file, dir) for uv, python and each wheel."""
    hosts = {"main": main, **({"cn": cn} if cn else {})}
    for url in hosts.values():
        if not HOST.fullmatch(url):
            raise SystemExit(f"release.py: {url!r} isn't an https address without a trailing slash")
    lines: list[dict[str, object]] = []
    staged: dict[str, Path] = {}  # name -> the file every host serves
    for platform, items in inputs.items():
        for role, path, dir in items:
            lines.append(entry(platform, role, path, dir))
            staged[path.name] = path
    scripts: dict[str, dict[str, str]] = {}
    for host, url in hosts.items():
        scripts[host] = {}
        for platform, name in (("linux_x86_64", "install.sh"), ("win_amd64", "install.ps1"),
                               ("macos_arm64", "install.sh")):
            if platform not in inputs:
                continue
            text = script(name, main, url)
            scripts[host][name] = text
            tmp = out / ".scripts" / host / name
            tmp.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(text.encode("utf-8"))
            lines.append(entry(platform, "installer", tmp, files=url))
    manifest = "\n".join(["{", '"format": 1,', f'"version": {json.dumps(version)},', f'"python": {json.dumps(python)},',
                          '"files": [', ",\n".join(json.dumps(line) for line in lines), "]", "}"]) + "\n"
    json.loads(manifest)  # the layout the scripts read is still JSON
    for host in hosts:
        folder = out / host
        (folder / "files").mkdir(parents=True, exist_ok=True)
        for name, path in staged.items():
            shutil.copyfile(path, folder / "files" / name)
        for name, text in scripts[host].items():
            (folder / name).write_bytes(text.encode("utf-8"))
            (folder / "files" / name).write_bytes(text.encode("utf-8"))
        (folder / "manifest.json").write_text(manifest, encoding="utf-8")
    shutil.rmtree(out / ".scripts")


def tag_version(tag: str) -> str:
    """The version a release tag names, in the wheel's form (PEP 440): vX.Y.Z is X.Y.Z, vX.Y.Z-canary.N X.Y.Z.devN,
    vX.Y.Z-nightly.YYYYMMDD X.Y.ZaYYYYMMDD and vX.Y.Z-beta.N X.Y.ZbN."""
    m = re.fullmatch(r"v(\d+\.\d+\.\d+)(?:-(canary|beta)\.([1-9]\d*)|-(nightly)\.(\d{8}))?", tag)
    if not m:
        raise SystemExit(f"release.py: the tag {tag!r} isn't vX.Y.Z, vX.Y.Z-canary.N, vX.Y.Z-nightly.YYYYMMDD or"
                         " vX.Y.Z-beta.N")
    suffix = {"canary": f".dev{m[3]}", "beta": f"b{m[3]}", "nightly": f"a{m[5]}", None: ""}
    return m[1] + suffix[m[2] or m[4]]


def bundle_zip(folder: Path, version: str, platform: str, dest: Path) -> Path:
    """Write the platform's install bundle: the license and the customer guide at the zip root."""
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / f"harmonify-{version}-{platform}.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name in ("README.md", "LICENSE", "NOTICE"):
            z.write(REPO / name, name)
        z.write(REPO / "src/harmonify/THIRD_PARTY_NOTICES.md", "THIRD_PARTY_NOTICES.md")  # NOTICE points here
        for f in sorted([*(REPO / "docs").glob("*.md"), *(REPO / "docs/zh-CN").glob("*.md")]):
            z.write(f, f.relative_to(REPO).as_posix())
        for f in sorted(p for p in folder.rglob("*") if p.is_file()):
            z.write(f, f.relative_to(folder).as_posix())
    return path


# --- what a real release gathers ----------------------------------------------------------------------------------


GITHUB_FILE = re.compile(r"https://github\.com/([\w-][\w.-]*/[\w-][\w.-]*)/releases/download/(\w[\w.+-]*)/([^/?#]+)")
API = "https://api.github.com/"


def _open(url: str):
    """urlopen with harmonify's User-Agent (urllib's own is refused). With GH_TOKEN (CI), a GitHub release's file is
    fetched through the API: the release page's download link answered 504 to anonymous callers often enough to fail
    builds. The token goes to api.github.com only: an unredirected header,
    since urllib copies the others to the storage host the API redirects a download to."""
    request = urllib.request.Request(url, headers={"User-Agent": "harmonify-release"})
    if (token := os.environ.get("GH_TOKEN")) and (m := GITHUB_FILE.fullmatch(url)):
        tags = urllib.request.Request(f"{API}repos/{m[1]}/releases/tags/{m[2]}", headers=request.headers)
        tags.add_unredirected_header("Authorization", f"Bearer {token}")
        with urllib.request.urlopen(tags, timeout=60) as r:
            assets = json.load(r)["assets"]
        name = urllib.parse.unquote(m[3])
        asset = next((a["url"] for a in assets if a["name"] == name), "")
        if not asset.startswith(API):
            raise SystemExit(f"release.py: the {m[1]} release {m[2]} has no file {name}")
        request = urllib.request.Request(asset, headers=request.headers | {"Accept": "application/octet-stream"})
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    return urllib.request.urlopen(request, timeout=60)


def _download(url: str, dest: Path, sha256: str | None) -> Path:
    if dest.exists():
        return dest
    if not url.startswith("https://"):
        raise SystemExit(f"release.py: not an https address: {url}")
    part = dest.with_name(dest.name + ".part")
    print(f"downloading {url}", file=sys.stderr)
    with _open(url) as r, open(part, "wb") as f:
        shutil.copyfileobj(r, f)
    if sha256 and _sha256(part) != sha256:
        part.unlink()
        raise SystemExit(f"release.py: {url} doesn't match its checksum")
    part.rename(dest)
    return dest


def _marker(text: str, env: dict[str, str]) -> bool:
    """A marker of `a == 'x'` / `a != 'x'` terms joined by and/or (no parentheses): anything else is refused, so a new
    kind of marker in uv.lock can't silently drop or add a dependency."""
    def term(t: str) -> bool:
        m = re.fullmatch(r"\s*(\w+)\s*(==|!=)\s*'([^']*)'\s*", t)
        if not m or m[1] not in env:
            raise SystemExit(f"release.py can't evaluate the marker {text!r}")
        return (env[m[1]] == m[3]) == (m[2] == "==")
    return any(all(term(t) for t in part.split(" and ")) for part in text.split(" or "))


def _rank(wheel: str, platform: str, minor: int) -> int:
    """How well a wheel fits CPython 3.<minor> on `platform`: 0 doesn't, higher is more specific."""
    from harmonify import doctor

    pys, abis, plats = wheel.removesuffix(".whl").split("-")[-3:]

    def plat_ok(p: str) -> bool:
        if p == "any":
            return True
        if platform == "win_amd64":
            return p == "win_amd64"
        if platform == "macos_arm64":  # built for a macOS at or below the oldest harmonify runs on
            m = re.fullmatch(r"macosx_(\d+)_(\d+)_(arm64|universal2)", p)
            return m is not None and (int(m[1]), int(m[2])) <= (*doctor.MIN_MACOS, 0)
        old = {"manylinux1_x86_64": 5, "manylinux2010_x86_64": 12, "manylinux2014_x86_64": 17}
        m = re.fullmatch(r"manylinux_2_(\d+)_x86_64", p)
        glibc = int(m[1]) if m else old.get(p)
        return glibc is not None and glibc <= doctor.MIN_GLIBC[1]

    if not any(plat_ok(p) for p in plats.split(".")):
        return 0
    best = 0
    for py in pys.split("."):
        for abi in abis.split("."):
            if abi == f"cp3{minor}" and py == f"cp3{minor}":
                best = max(best, 3)
            elif abi == "abi3" and (m := re.fullmatch(r"cp3(\d+)", py)) and int(m[1]) <= minor:
                best = max(best, 2)
            elif abi == "none" and py in ("py3", f"cp3{minor}"):
                best = max(best, 1)
    return best


def dependency_wheels(platform: str, python: str, cache: Path) -> list[Path]:
    """The binary wheel of every uv.lock pin harmonify needs on `platform`, checked against the lock's hash."""
    pins = subprocess.run(["uv", "export", "--frozen", "--no-dev", "--no-emit-project", "--no-hashes", "--no-header",
                           "--no-annotate"], cwd=REPO, check=True, capture_output=True, text=True).stdout
    lock = tomllib.loads((REPO / "uv.lock").read_text(encoding="utf-8"))
    packages = {(p["name"], p["version"]): p for p in lock["package"]}
    env = {**PLATFORMS[platform][2], **CPYTHON}
    minor = int(python.split(".")[1])
    out = []
    for line in pins.splitlines():
        if not (line := line.strip()) or line.startswith("#"):
            continue
        pin, _, marker = line.partition(";")
        if marker and not _marker(marker, env):
            continue
        name, _, version = pin.strip().partition("==")
        wheels = [(r, w) for w in packages[(name, version)].get("wheels", [])
                  if (r := _rank(w["url"].rsplit("/", 1)[1], platform, minor))]
        if not wheels:
            raise SystemExit(f"release.py: no binary wheel of {name} {version} fits {platform}")
        w = max(wheels, key=lambda rw: rw[0])[1]
        name = urllib.parse.unquote(w["url"].rsplit("/", 1)[1])
        out.append(_download(w["url"], cache / name, w["hash"].removeprefix("sha256:")))
    return out


def python_downloads() -> list[dict[str, str]]:
    """Every Python download the uv running here knows: also older patches (uv lists only the newest of each minor
    version otherwise) and other machines' architectures (otherwise only this machine's)."""
    return json.loads(subprocess.run(["uv", "python", "list", "--only-downloads", "--all-platforms", "--all-arches",
                                      "--all-versions", "--output-format", "json"],
                                     check=True, capture_output=True, text=True).stdout)


def python_archive(platform: str, python: str, cache: Path) -> tuple[Path, str]:
    """uv's own Python archive for `python` on `platform` (the address the uv running here names), and the release
    folder uv's mirror layout puts it in."""
    key = f"cpython-{python}-{PLATFORMS[platform][1]}"
    url = next((e["url"] for e in python_downloads() if e["key"] == key), None)
    if url is None:
        raise SystemExit(f"release.py: this uv doesn't know {key}")
    tag, name = urllib.parse.unquote(urllib.parse.urlsplit(url).path).rsplit("/", 2)[-2:]
    # checked against the build's own sums on GitHub, another host than uv's download address: the Windows installer
    # unpacks the archive itself, so uv's built-in checksum never sees it
    sums = _text(f"https://github.com/astral-sh/python-build-standalone/releases/download/{tag}/SHA256SUMS")
    want = next((line.split()[0] for line in sums.splitlines() if line.split()[1:] == [name]), None)
    if want is None:
        raise SystemExit(f"release.py: {tag}'s SHA256SUMS doesn't list {name}")
    path = _download(url, cache / name, want)
    if _sha256(path) != want:  # also a copy the operator placed in the cache
        raise SystemExit(f"release.py: {path} doesn't match its checksum")
    return path, tag


def _text(url: str) -> str:
    with _open(url) as r:
        return r.read().decode()


def uv_archive(platform: str, cache: Path) -> Path:
    name = PLATFORMS[platform][0]
    if (cache / name).exists():
        return cache / name
    version = subprocess.run(["uv", "--version"], check=True, capture_output=True, text=True).stdout.split()[1]
    url = f"https://github.com/astral-sh/uv/releases/download/{version}/{name}"
    sha = _text(url + ".sha256").split()[0]
    return _download(url, cache / name, sha)


MAIN_LINE = re.compile(r'^MAIN_HOST = "[^"]*"', re.M)


def build_wheel(main: str, version: str | None, out: Path) -> Path:
    """The harmonify wheel, built from a copy of the repository whose update.MAIN_HOST is `main`."""
    with tempfile.TemporaryDirectory(prefix="harmonify-release-") as tmp:
        src = Path(tmp) / "src"
        shutil.copytree(REPO, src, ignore=shutil.ignore_patterns(".venv", ".git", "__pycache__", ".pytest_cache",
                                                                  ".ruff_cache", "dist"))
        update = src / "src/harmonify/update.py"
        text, n = MAIN_LINE.subn(f'MAIN_HOST = "{main}"', update.read_text(encoding="utf-8"))
        if n != 1:
            raise SystemExit("release.py: update.py has no single MAIN_HOST line")
        update.write_text(text, encoding="utf-8")
        if version:
            py = src / "pyproject.toml"
            py.write_text(re.sub(r'^version = "[^"]*"', f'version = "{version}"', py.read_text(encoding="utf-8"),
                                 count=1, flags=re.M), encoding="utf-8")
        shutil.rmtree(out, ignore_errors=True)
        env = {k: v for k, v in os.environ.items() if k != "GH_TOKEN"}  # the build backend is PyPI's code: no token
        subprocess.run(["uv", "build", "--wheel", "--out-dir", str(out)], cwd=src, check=True, env=env)
    return next(out.glob("harmonify-*.whl"))


def wheel_main(wheel: Path) -> str | None:
    """The MAIN_HOST a built wheel's update.py names."""
    with zipfile.ZipFile(wheel) as z:
        m = MAIN_LINE.search(z.read("harmonify/update.py").decode("utf-8"))
    return m[0].split('"')[1] if m else None


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    a.add_argument("out", type=Path)
    a.add_argument("--main", default=PLACEHOLDER)
    a.add_argument("--cn")
    a.add_argument("--python", default=PYTHON)
    a.add_argument("--inputs", type=Path, default=REPO / "dist" / "release-inputs")
    a.add_argument("--platform", action="append", choices=list(PLATFORMS))
    g = a.add_mutually_exclusive_group()
    g.add_argument("--wheel", type=Path, help="a harmonify wheel built before (default: built now)")
    g.add_argument("--version", help="the version the wheel built now gets (default: pyproject's)")
    a.add_argument("--tag", help="the release tag, vX.Y.Z or with -canary.N, -nightly.YYYYMMDD or -beta.N: must"
                   " name the wheel's version")
    a.add_argument("--zip", type=Path, help="also write the one platform's folder as a zip into this folder")
    args = a.parse_args()
    if not HOST.fullmatch(args.main) or (args.cn and not HOST.fullmatch(args.cn)):
        raise SystemExit("release.py: --main and --cn are https addresses")
    if args.zip and (len(args.platform or []) != 1 or args.cn):
        raise SystemExit("release.py: --zip needs exactly one --platform and no --cn")
    tag_ver = tag_version(args.tag) if args.tag else None
    args.inputs.mkdir(parents=True, exist_ok=True)
    wheel = args.wheel
    if wheel is None:
        wheel = build_wheel(args.main, args.version, args.inputs / "build")
    elif wheel_main(wheel) != args.main:
        raise SystemExit(f"release.py: {wheel.name} names another main host than {args.main}; build it with --main")
    version = wheel.name.split("-")[1]
    if tag_ver is not None and tag_ver != version:
        raise SystemExit(f"release.py: the tag {args.tag} doesn't name {wheel.name}'s version {version}")
    inputs = {}
    for platform in args.platform or list(PLATFORMS):
        archive, tag = python_archive(platform, args.python, args.inputs)
        inputs[platform] = [("uv", uv_archive(platform, args.inputs), ""), ("python", archive, tag),
                            ("wheel", wheel, ""),
                            *(("wheel", w, "") for w in dependency_wheels(platform, args.python, args.inputs))]
    if args.out.exists():
        shutil.rmtree(args.out)
    write(args.out, version, args.python, inputs, args.main, args.cn)
    print(f"harmonify {version}: {args.out}")
    if args.zip:
        print(bundle_zip(args.out / "main", version, args.platform[0], args.zip))


if __name__ == "__main__":
    main()
