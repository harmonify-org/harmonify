#!/bin/sh
# harmonify installer for Linux and macOS: installs, repairs and updates harmonify in its own program folder,
# ~/.local/share/harmonify (its uv, its Python, its tool environment and the command), and links the command into
# ~/.local/bin. Every file it downloads is checked against the main host's manifest before use; run from an unpacked
# release zip, it copies every file from its own folder instead and checks it against the zip's manifest.
#
#   curl -fsSL https://get.harmonify.example/install.sh | sh     install, or repair (keeps settings and migrations)
#   sh install.sh                                                the same, run in the folder unpacked from the zip
#   sh install.sh --lock-held                                    harmonify update: the calling harmonify holds the
#                                                                shared lock, so the busy check is skipped
#
# HTTPS_PROXY and CURL_CA_BUNDLE are honoured as curl honours them.
set -u
umask 077

MAIN_HOST="https://harmonify-org.github.io/harmonify/nightly"   # the manifest always comes from here, also for the China copy
FILES_HOST="https://harmonify-org.github.io/harmonify/nightly"  # this copy's files (release.py writes the China copy's own host)
MIN_KERNEL="5.14"   # doctor.MIN_KERNEL
MIN_GLIBC="2.31"    # doctor.MIN_GLIBC
MIN_MACOS="14"      # doctor.MIN_MACOS
NEED_MB=500         # free space on the program folder's disk
PLATFORM="linux_x86_64"  # release.py's platform, and uv's name for its Python there (macOS: both set below)
PYTHON_KEY="linux-x86_64-gnu"
RC_LINE='export PATH="$HOME/.local/bin:$PATH"  # added by harmonify'  # uninstall removes exactly this line

# The texts: harmonify's messages (en.py/zh.py), kept equal by tests/test_installers.py.
texts_en() {
    T_os_wsl="WSL isn't supported"
    T_os_wsl_fix="Run harmonify on a Linux computer."
    T_os_cpu="{cpu} computers aren't supported"
    T_os_cpu_fix="harmonify needs an x64 (Intel or AMD) computer."
    T_os_other="harmonify doesn't run on {system}: Huawei's HarmonyOS tools and the Android emulator are made only for Windows, macOS, and Linux on 64-bit Intel or AMD (Ubuntu, Debian or Fedora, for example). Use a computer with one of those."
    T_os_old="{what} {version} is too old: harmonify needs {need} or newer"
    T_install_title="harmonify installer"
    T_install_checking="Checking this computer…"
    T_install_downloading="Downloading harmonify {version} ({size})…"
    T_install_copying="Installing harmonify {version} from this folder ({size})…"
    T_install_checked="done, checked"
    T_install_installing="Installing…"
    T_install_done="harmonify is installed. Starting setup…"
    T_install_window_linux="New terminal windows know the harmonify command."
    T_install_root="Run the line as your own user, not as root."
    T_install_busy="A migration is running: harmonify can't be replaced now. Run the line again after it ends."
    T_install_busy_unknown="harmonify couldn't check whether a migration is running; installing anyway."
    T_install_space="harmonify needs {need} MB on {disk}; {free} MB is free."
    T_install_damaged="The download is damaged or was changed on the way. Nothing was installed. Try again later."
    T_install_failed="Installing harmonify failed: {reason}."
    T_install_restored="harmonify {version} still works."
    T_install_not_ours="{path} already exists and isn't harmonify's. Rename or remove it, then run the line again."
    T_install_repair_bundle="download the latest harmonify zip from the Releases page and run its installer"
    T_install_unpack="Unpack the whole harmonify zip, then run the installer from the unpacked folder."
    T_os_ok_macos="macOS {version} on Apple silicon"
    T_os_macos_intel="Intel Macs aren't supported"
    T_os_macos_intel_fix="harmonify needs a Mac with Apple silicon."
    T_os_old_macos_fix="Update macOS in System Settings › General › Software Update, or use another Mac."
    T_install_cpu_unknown_macos="harmonify can't tell whether this Mac has Apple silicon: {command} failed ({reason})."
    T_install_windows_shell="On Windows, install harmonify in PowerShell, not Git Bash, MSYS2 or Cygwin: {line}"
    T_install_windows_bundle="download the Windows zip from the Releases page, unpack it, and in PowerShell, in its folder, run powershell -NoProfile -ExecutionPolicy Bypass -File .\\install.ps1"
}
texts_zh() {
    T_os_wsl="不支持 WSL"
    T_os_wsl_fix="请在 Linux 电脑上运行 harmonify。"
    T_os_cpu="不支持 {cpu} 架构的电脑"
    T_os_cpu_fix="harmonify 需要 x64（Intel 或 AMD）电脑。"
    T_os_other="harmonify 无法在 {system} 上运行：华为的 HarmonyOS 工具和 Android 模拟器只提供 Windows、macOS 以及 Ubuntu、Debian、Fedora 等 Linux 发行版（64 位 Intel 或 AMD）的版本。请使用其中一种电脑。"
    T_os_old="{what} {version} 版本过旧：harmonify 需要 {need} 或更高版本"
    T_install_title="harmonify 安装程序"
    T_install_checking="正在检查此电脑…"
    T_install_downloading="正在下载 harmonify {version}（{size}）…"
    T_install_copying="正在从此文件夹安装 harmonify {version}（{size}）…"
    T_install_checked="完成，已校验"
    T_install_installing="正在安装…"
    T_install_done="harmonify 已安装。正在启动设置…"
    T_install_window_linux="新打开的终端窗口可以识别 harmonify 命令。"
    T_install_root="请以您自己的用户身份运行该命令，不要以 root 身份运行。"
    T_install_busy="有迁移正在运行：现在无法替换 harmonify。请在它结束后再次运行该命令。"
    T_install_busy_unknown="harmonify 无法检查是否有迁移正在运行；仍将继续安装。"
    T_install_space="harmonify 需要 {disk} 上有 {need} MB 空间；当前可用 {free} MB。"
    T_install_damaged="下载的文件已损坏或在传输中被更改。未安装任何内容。请稍后重试。"
    T_install_failed="安装 harmonify 失败：{reason}。"
    T_install_restored="harmonify {version} 仍可使用。"
    T_install_not_ours="{path} 已存在且不属于 harmonify。请重命名或删除它，然后再次运行该命令。"
    T_install_repair_bundle="从 Releases 页面下载最新的 harmonify 压缩包，然后运行其中的安装程序"
    T_install_unpack="请先完整解压 harmonify 压缩包，然后从解压后的文件夹运行安装程序。"
    T_os_ok_macos="macOS {version}（Apple 芯片）"
    T_os_macos_intel="不支持搭载 Intel 处理器的 Mac"
    T_os_macos_intel_fix="harmonify 需要搭载 Apple 芯片的 Mac。"
    T_os_old_macos_fix="请在“系统设置 › 通用 › 软件更新”中更新 macOS，或使用其他 Mac。"
    T_install_cpu_unknown_macos="harmonify 无法判断此 Mac 是否搭载 Apple 芯片：{command} 运行失败（{reason}）。"
    T_install_windows_shell="在 Windows 上，请在 PowerShell 中安装 harmonify，不要使用 Git Bash、MSYS2 或 Cygwin：{line}"
    T_install_windows_bundle="从 Releases 页面下载 Windows 版压缩包并解压，然后在 PowerShell 中进入解压后的文件夹，运行 powershell -NoProfile -ExecutionPolicy Bypass -File .\\install.ps1"
}

texts_en
case "${LANGUAGE:-}" in
    *:*) LOCALE_NAME=${LANGUAGE%%:*} ;;
    *) LOCALE_NAME=${LANGUAGE:-} ;;
esac
LOCALE_NAME=${LOCALE_NAME:-${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}}
case "$LOCALE_NAME" in  # Traditional Chinese gets English until it has its own texts, as in harmonify
    *[_-][Tt][Ww]*|*[_-][Hh][Kk]*|*[_-][Mm][Oo]*|*[_-][Hh][Aa][Nn][Tt]*) ;;
    zh*|ZH*) texts_zh ;;
esac

# fill TEXT NAME VALUE...: the text with each {NAME} replaced by its value, printed with a newline
fill() {
    _text=$1
    shift
    while [ $# -ge 2 ]; do
        _out=
        while :; do
            case $_text in
                *"{$1}"*) _out="$_out${_text%%"{$1}"*}$2"; _text=${_text#*"{$1}"} ;;
                *) break ;;
            esac
        done
        _text="$_out$_text"
        shift 2
    done
    printf '%s\n' "$_text"
}

fail() {  # the text (filled), then exit 1
    fill "$@" >&2
    exit 1
}

TMP=
MADE_PROGRAM=
INSTALLED=
cleanup() {
    [ -n "$TMP" ] && rm -rf "$TMP"
    if [ -n "$MADE_PROGRAM" ] && [ -z "$INSTALLED" ]; then
        rm -rf "$PROGRAM"  # a failed first install leaves nothing
    fi
}
SWAPPED=
# harmonify's commands in bin/ (pyproject's [project.scripts]: harmonify, and the agent's tools a round runs by name)
COMMANDS="harmonify hmfy harmonify-build"
# put_back: the .previous copies back in place of a half-made new one; a command in bin/ is kept when it has no
# .previous (it points into tools/harmonify, which is the previous one again). Fails, changing nothing more, when a
# part of the half-made one can't be deleted: mv would move the previous one into it
put_back() {
    if [ -d "$PROGRAM/tools/harmonify.previous" ]; then
        rm -rf "$PROGRAM/tools/harmonify"
        if [ -e "$PROGRAM/tools/harmonify" ]; then
            return 1
        fi
        mv "$PROGRAM/tools/harmonify.previous" "$PROGRAM/tools/harmonify"
        for c in $COMMANDS; do
            if [ -L "$PROGRAM/bin/$c.previous" ]; then
                rm -f "$PROGRAM/bin/$c"
                mv "$PROGRAM/bin/$c.previous" "$PROGRAM/bin/$c"
            fi
        done
    else
        rm -rf "$PROGRAM/tools/harmonify"
        for c in $COMMANDS; do rm -f "$PROGRAM/bin/$c"; done
    fi
}
repair_line() {  # how to run the installer again: this copy's line, or a new zip for an install from one
    if [ -n "$BUNDLE" ]; then
        printf '  %s\n' "$T_install_repair_bundle"
    else
        printf '  curl -fsSL %s/install.sh | sh\n' "$FILES_HOST"
    fi
}
not_back() {  # put_back failed: the previous version stays .previous, and the next run of the line puts it back
    fill "$T_install_failed" reason "the previous version couldn't be put back ($PROGRAM/tools/harmonify can't be deleted)" >&2
    repair_line >&2
}
drop_previous() {
    rm -rf "$PROGRAM/tools/harmonify.previous"
    for c in $COMMANDS; do rm -f "$PROGRAM/bin/$c.previous"; done
}
stopped() {  # Ctrl+C, a closed terminal or a kill that can be caught: never leave harmonify half replaced
    trap '' INT TERM HUP
    if [ -n "$SWAPPED" ] && [ -z "$INSTALLED" ] && [ -d "$PROGRAM/tools/harmonify.previous" ]; then
        put_back || not_back
    fi
    exit 130
}
trap cleanup EXIT
trap stopped INT TERM HUP

LOCK_HELD=
for arg in "$@"; do
    case $arg in
        --lock-held) LOCK_HELD=1 ;;
        *) printf 'usage: sh install.sh [--lock-held]\n' >&2; exit 2 ;;
    esac
done
# an unpacked release zip: the script's own folder holds the manifest (never the current folder; curl | sh has no
# script folder, $0 is then the shell)
BUNDLE=
case $0 in
    install.sh|*/install.sh) [ -f "$0" ] && [ -f "$(dirname "$0")/manifest.json" ] && BUNDLE=$(dirname "$0") ;;
esac
# without its zip, a copy still naming the placeholder host can never install (this line must not start with the name)
if [ -z "$BUNDLE" ] && [ "$MAIN_HOST" = "https://get.harmonify.example" ]; then
    fail "$T_install_unpack"
fi

fill "$T_install_title"
printf '%s ' "$T_install_checking"

# --- this computer ---------------------------------------------------------------------------------------------------
# older A.B than C.D: version_lt A B C D
version_lt() {
    [ "$1" -lt "$3" ] || { [ "$1" -eq "$3" ] && [ "$2" -lt "$4" ]; }
}
two() {  # the first two numbers of a version text, as "A B" ("0 0" when there are none)
    printf '%s\n' "$1" | sed -n 's/^[^0-9]*\([0-9][0-9]*\)\.\([0-9][0-9]*\).*/\1 \2/p' | grep . || echo "0 0"
}
SYSTEM=$(uname -s)
case $SYSTEM in
Linux)
    if [ -n "${WSL_DISTRO_NAME:-}" ] || grep -qi microsoft /proc/sys/kernel/osrelease 2>/dev/null; then
        echo
        fill "$T_os_wsl" >&2
        fail "$T_os_wsl_fix"
    fi
    CPU=$(uname -m)
    case $CPU in
        x86_64|amd64) ;;
        *) echo; fill "$T_os_cpu" cpu "$CPU" >&2; fail "$T_os_cpu_fix" ;;
    esac
    KERNEL=$(uname -r)
    # shellcheck disable=SC2046
    if version_lt $(two "$KERNEL") $(two "$MIN_KERNEL"); then
        echo
        fail "$T_os_old" what Linux version "$KERNEL" need "Linux $MIN_KERNEL"
    fi
    GLIBC=$(getconf GNU_LIBC_VERSION 2>/dev/null | sed 's/^glibc //')
    # shellcheck disable=SC2046
    if [ -z "$GLIBC" ] || version_lt $(two "$GLIBC") $(two "$MIN_GLIBC"); then  # uv's Python and the wheels need glibc
        echo
        fail "$T_os_old" what glibc version "${GLIBC:--}" need "glibc $MIN_GLIBC"
    fi
    ABOUT="Linux $KERNEL (64-bit)" ;;
Darwin)
    # the hardware's answer, as doctor reads it (host.native_cpu): a Terminal under Rosetta says x86_64 in uname -m. By
    # its full path: a stripped PATH may lack /usr/sbin. An Intel Mac says 0 or doesn't know the key; any other answer
    # can't tell, and says so
    ARM64=$(/usr/sbin/sysctl -n hw.optional.arm64 2>&1)
    case "$?:$ARM64" in
        0:1) ;;
        0:0|*"unknown oid"*) echo; fill "$T_os_macos_intel" >&2; fail "$T_os_macos_intel_fix" ;;
        *) echo; fail "$T_install_cpu_unknown_macos" command "/usr/sbin/sysctl -n hw.optional.arm64" \
            reason "$(printf '%s\n' "${ARM64:-no answer}" | tail -n 1)" ;;
    esac
    MACOS=$(/usr/bin/sw_vers -productVersion 2>/dev/null)
    MAJOR=${MACOS%%.*}  # the first number only, as doctor compares: macOS 26 may have no second one
    case $MAJOR in ''|*[!0-9]*) MAJOR=0 ;; esac
    if [ "$MAJOR" -lt "$MIN_MACOS" ]; then
        echo
        fill "$T_os_old" what macOS version "${MACOS:--}" need "macOS $MIN_MACOS" >&2
        fail "$T_os_old_macos_fix"
    fi
    PLATFORM=macos_arm64
    PYTHON_KEY=macos-aarch64-none
    ABOUT=$(fill "$T_os_ok_macos" version "$MACOS") ;;
*_NT-*|CYGWIN*)  # Git Bash (MINGW64_NT-…), MSYS2 (MSYS_NT-…, UCRT64_NT-…) or Cygwin on Windows
    echo
    if [ -n "$BUNDLE" ]; then fail "$T_install_windows_shell" line "$T_install_windows_bundle"; fi
    fail "$T_install_windows_shell" line "irm $FILES_HOST/install.ps1 | iex" ;;
*)
    echo
    fail "$T_os_other" system "$SYSTEM" ;;
esac
if [ "$(id -u)" = 0 ]; then
    echo
    fail "$T_install_root"
fi
case ${HOME:-} in
    /*) ;;
    *) echo; fail "$T_install_failed" reason "HOME is not set" ;;
esac
echo "$ABOUT ✓"

PROGRAM="$HOME/.local/share/harmonify"
LINK="$HOME/.local/bin/harmonify"
MARKER_TEXT="Made by harmonify. harmonify uninstall deletes this folder."  # files.MARKER_TEXT

ours() {  # the program folder carries harmonify's marker of kind program (never a link)
    [ -d "$PROGRAM" ] && [ ! -L "$PROGRAM" ] && [ -f "$PROGRAM/.harmonify-folder" ] &&
        [ ! -L "$PROGRAM/.harmonify-folder" ] && grep -qx 'kind=program' "$PROGRAM/.harmonify-folder"
}
if [ -e "$PROGRAM" ] || [ -L "$PROGRAM" ]; then
    ours || fail "$T_install_not_ours" path "$PROGRAM"
fi
if [ -e "$LINK" ] || [ -L "$LINK" ]; then
    [ -L "$LINK" ] && [ "$(readlink "$LINK")" = "$PROGRAM/bin/harmonify" ] || fail "$T_install_not_ours" path "$LINK"
fi

# --- a migration running? ------------------------------------------------------------------------------------------
PY_OLD="$PROGRAM/tools/harmonify/bin/python"
if [ -z "$LOCK_HELD" ] && [ -x "$PY_OLD" ]; then
    "$PY_OLD" -I -m harmonify.system.busy >/dev/null 2>&1
    case $? in
        0) ;;
        3) fail "$T_install_busy" ;;
        *) fill "$T_install_busy_unknown" ;;
    esac
fi

# --- free space ------------------------------------------------------------------------------------------------------
TOP=$PROGRAM
while [ ! -d "$TOP" ]; do TOP=$(dirname "$TOP"); done
FREE_MB=$(df -Pk "$TOP" | awk 'NR == 2 { print int($4 / 1024) }')
if [ -n "$FREE_MB" ] && [ "$FREE_MB" -lt "$NEED_MB" ]; then
    fail "$T_install_space" need "$NEED_MB" disk "$TOP" free "$FREE_MB"
fi

# --- downloads -------------------------------------------------------------------------------------------------------
fetch() {  # fetch URL FILE: HTTPS only, redirects included
    case $1 in https://*) ;; *) return 1 ;; esac
    if command -v curl >/dev/null 2>&1; then
        curl --proto '=https' --proto-redir '=https' --tlsv1.2 -fsSL --retry 2 -o "$2" "$1"
    elif command -v wget >/dev/null 2>&1; then
        if [ -n "${CURL_CA_BUNDLE:-}" ]; then
            https_proxy=${HTTPS_PROXY:-${https_proxy:-}} wget --https-only --secure-protocol=TLSv1_2 -q \
                --ca-certificate="$CURL_CA_BUNDLE" -O "$2" "$1"
        else
            https_proxy=${HTTPS_PROXY:-${https_proxy:-}} wget --https-only --secure-protocol=TLSv1_2 -q -O "$2" "$1"
        fi
    else
        echo "curl or wget is needed" >&2
        return 1
    fi
}
get() {  # get SOURCE FILE: a copy from the unpacked zip, or a download; callers give 3>&2 for damaged's text
    if [ -z "$BUNDLE" ]; then
        fetch "$1" "$2"
    elif [ ! -L "$1" ] && { [ -f "$1" ] || [ ! -e "$1" ]; }; then  # a missing file: cp names it
        cp -- "$1" "$2"
    else  # a link, folder or device could point anywhere or never end: regular files only
        damaged 2>&3
    fi
}
FROM_MANIFEST=${BUNDLE:-$MAIN_HOST}
FROM_FILES=${BUNDLE:-$FILES_HOST}
sha256() {
    if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1"; else shasum -a 256 "$1"; fi | sed 's/ .*//'
}
damaged() {
    echo
    fill "$T_install_damaged" >&2
    [ -z "$BUNDLE" ] || repair_line >&2
    exit 1
}

mkdir -p "$HOME/.local/share" || fail "$T_install_failed" reason "can't create $HOME/.local/share"
TMP=$(mktemp -d "$HOME/.local/share/.harmonify-install.XXXXXX") || fail "$T_install_failed" reason "no temp folder"
mkdir "$TMP/files" "$TMP/wheels" "$TMP/mirror"

if ! get "$FROM_MANIFEST/manifest.json" "$TMP/manifest.json" 3>&2 2>"$TMP/fetch.err"; then
    fail "$T_install_failed" reason "$(tail -n 1 "$TMP/fetch.err") ($FROM_MANIFEST/manifest.json)"
fi
# release.py writes one value or file per line, always in this layout
VERSION=$(sed -n 's/^"version": "\([0-9][0-9A-Za-z.+-]\{0,40\}\)",$/\1/p' "$TMP/manifest.json")
PYTHON=$(sed -n 's/^"python": "\([0-9]\{1,3\}\.[0-9]\{1,3\}\.[0-9]\{1,3\}\)",$/\1/p' "$TMP/manifest.json")
[ -n "$VERSION" ] && [ -n "$PYTHON" ] || damaged
sed -n 's/^{"platform": "'"$PLATFORM"'", "role": "\([a-z]*\)", "name": "\([A-Za-z0-9][A-Za-z0-9._+-]*\)", "size": \([0-9]\{1,12\}\), "sha256": "\([0-9a-f]\{64\}\)", "dir": "\([0-9A-Za-z._-]*\)", "files": "\([^" \\]*\)"},\{0,1\}$/\1 \2 \3 \4 =\5 =\6/p' \
    "$TMP/manifest.json" > "$TMP/list"

PY_HAVE="$PROGRAM/python/cpython-$PYTHON-$PYTHON_KEY/bin/python3"
TOTAL=0
: > "$TMP/wanted"
while read -r role name size sum dir files; do
    case $role in
        installer) [ "$files" = "=$FILES_HOST" ] || continue ;;  # this copy's own script
        python)
            [ -x "$PY_HAVE" ] && continue  # already installed: uv uses it
            case ${dir#=} in [A-Za-z0-9]*) ;; *) continue ;; esac ;;  # a folder name, never .. or empty
        uv|wheel) ;;
        *) continue ;;
    esac
    printf '%s %s %s %s %s\n' "$role" "$name" "$size" "$sum" "$dir" >> "$TMP/wanted"
    TOTAL=$((TOTAL + size))
done < "$TMP/list"
for role in uv installer wheel; do
    grep -q "^$role " "$TMP/wanted" || damaged
done
[ -x "$PY_HAVE" ] || grep -q "^python " "$TMP/wanted" || damaged

[ -n "$BUNDLE" ] && PROGRESS=$T_install_copying || PROGRESS=$T_install_downloading
printf '%s ' "$(fill "$PROGRESS" version "$VERSION" size "$(( (TOTAL + 999999) / 1000000 )) MB")"
while read -r role name size sum dir; do
    if ! get "$FROM_FILES/files/$name" "$TMP/files/$name" 3>&2 2>"$TMP/fetch.err"; then
        echo
        fail "$T_install_failed" reason "$(tail -n 1 "$TMP/fetch.err") ($FROM_FILES/files/$name)"
    fi
    [ "$(wc -c < "$TMP/files/$name" | tr -d ' ')" = "$size" ] && [ "$(sha256 "$TMP/files/$name")" = "$sum" ] || damaged
    case $role in
        uv) UV_ARCHIVE="$TMP/files/$name" ;;
        installer) SCRIPT="$TMP/files/$name" ;;
        wheel) mv "$TMP/files/$name" "$TMP/wheels/$name" ;;
        python) mkdir -p "$TMP/mirror/${dir#=}" && mv "$TMP/files/$name" "$TMP/mirror/${dir#=}/$name" ;;
    esac
done < "$TMP/wanted"
fill "$T_install_checked"
# macOS: Safari and Finder mark an unpacked zip's files as downloaded, and cp and tar carry the mark on to what they
# make, so Gatekeeper would refuse the uv unpacked from it. Every file was checked against the manifest just now
if [ "$PLATFORM" = macos_arm64 ]; then
    /usr/bin/xattr -dr com.apple.quarantine "$TMP" || fail "$T_install_failed" reason "the download mark can't be cleared in $TMP"
fi

# --- install ---------------------------------------------------------------------------------------------------------
fill "$T_install_installing"
if [ ! -d "$PROGRAM" ]; then
    mkdir -m 700 "$PROGRAM" || fail "$T_install_failed" reason "can't create $PROGRAM"
    MADE_PROGRAM=1
    printf '%s\nkind=program\n' "$MARKER_TEXT" > "$PROGRAM/.harmonify-folder"
    chmod 644 "$PROGRAM/.harmonify-folder"
fi
broken() {  # the install in the program folder can't start harmonify
    [ ! -x "$PROGRAM/tools/harmonify/bin/python" ] ||
        ! "$PROGRAM/tools/harmonify/bin/python" -I -c 'import harmonify.cli' >/dev/null 2>&1
}
installed_version() {
    sed -n 's/^Version: //p' "$PROGRAM"/tools/harmonify/lib/python*/site-packages/harmonify-*.dist-info/METADATA 2>/dev/null | head -n 1
}
kept() {  # stop before the swap: the failure, and that the installed version still works
    fill "$T_install_failed" reason "$1" >&2
    OLD_VERSION=$(installed_version)
    [ -z "$OLD_VERSION" ] || fill "$T_install_restored" version "$OLD_VERSION" >&2
    exit 1
}
# a swap killed between its renames left .previous: put it back when the current one is missing or broken
if [ -d "$PROGRAM/tools/harmonify.previous" ]; then
    if broken; then
        put_back || { not_back; exit 1; }  # never drop_previous: .previous is the copy to keep
    fi
    drop_previous
    # a part of it that can't be deleted (a folder without write permission, a file still open on NFS): the swap's mv
    # would move the working version into it, and put_back would then put this stale partial copy in its place
    if [ -e "$PROGRAM/tools/harmonify.previous" ]; then
        kept "$PROGRAM/tools/harmonify.previous, left by an earlier install, can't be deleted"
    fi
fi

mkdir -p "$TMP/uv" && tar -xzf "$UV_ARCHIVE" -C "$TMP/uv" || fail "$T_install_failed" reason "uv's archive can't be unpacked"
UV_NEW=$(find "$TMP/uv" -type f -name uv | head -n 1)
[ -n "$UV_NEW" ] || fail "$T_install_failed" reason "uv's archive holds no uv"
rm -rf "$PROGRAM/uv.new" "$PROGRAM/uv.old"
mkdir "$PROGRAM/uv.new" && cp "$UV_NEW" "$PROGRAM/uv.new/uv" && chmod 755 "$PROGRAM/uv.new/uv" ||
    fail "$T_install_failed" reason "uv can't be copied"
[ -d "$PROGRAM/uv" ] && mv "$PROGRAM/uv" "$PROGRAM/uv.old"
mv "$PROGRAM/uv.new" "$PROGRAM/uv" && rm -rf "$PROGRAM/uv.old"

OLD_VERSION=
if [ -d "$PROGRAM/tools/harmonify" ]; then
    OLD_VERSION=$(installed_version)
    SWAPPED=1
    if ! mv "$PROGRAM/tools/harmonify" "$PROGRAM/tools/harmonify.previous"; then
        SWAPPED=  # nothing swapped: put_back, finding no .previous, would delete the working version as a half-made one
        kept "$PROGRAM/tools/harmonify can't be renamed"
    fi
    for c in $COMMANDS; do  # uv refuses to install over a command no installed tool owns
        if [ -e "$PROGRAM/bin/$c" ] || [ -L "$PROGRAM/bin/$c" ]; then
            mv "$PROGRAM/bin/$c" "$PROGRAM/bin/$c.previous"
        fi
    done
fi
# a clean environment: a user's uv.toml, UV_* variables or a virtual environment can't redirect the install
if env -i HOME="$HOME" PATH="/usr/bin:/bin" TMPDIR="$TMP" UV_NO_CONFIG=1 UV_NO_PROGRESS=1 UV_LINK_MODE=copy \
        UV_PYTHON_PREFERENCE=only-managed UV_PYTHON_DOWNLOADS=automatic UV_PYTHON_INSTALL_MIRROR="file://$TMP/mirror" \
        UV_PYTHON_INSTALL_DIR="$PROGRAM/python" UV_PYTHON_BIN_DIR="$PROGRAM/python/bin" \
        UV_TOOL_DIR="$PROGRAM/tools" UV_TOOL_BIN_DIR="$PROGRAM/bin" UV_CACHE_DIR="$TMP/cache" \
        "$PROGRAM/uv/uv" tool install --python "$PYTHON" --no-index --find-links "$TMP/wheels" \
        "harmonify==$VERSION" > "$TMP/uv.log" 2>&1; then
    # installed: a stop from here on can't undo it, so the rest (source.json too) finishes and the script says so
    trap '' INT TERM HUP
    INSTALLED=1
    drop_previous
else
    REASON=$(grep . "$TMP/uv.log" | tail -n 1)
    trap '' INT TERM HUP
    HAD_PREVIOUS=
    [ -d "$PROGRAM/tools/harmonify.previous" ] && HAD_PREVIOUS=1
    put_back || { not_back; exit 1; }
    if [ -n "$HAD_PREVIOUS" ]; then
        fill "$T_install_failed" reason "$REASON" >&2
        fill "$T_install_restored" version "${OLD_VERSION:-?}" >&2
    else
        fill "$T_install_failed" reason "$REASON" >&2
    fi
    repair_line >&2
    exit 1
fi
cp "$SCRIPT" "$PROGRAM/install.sh.new" && mv "$PROGRAM/install.sh.new" "$PROGRAM/install.sh"
IS_BUNDLE=false
[ -z "$BUNDLE" ] || IS_BUNDLE=true
printf '{"files": "%s", "version": "%s", "bundle": %s}\n' "$FILES_HOST" "$VERSION" "$IS_BUNDLE" > "$PROGRAM/source.json.new" &&
    mv "$PROGRAM/source.json.new" "$PROGRAM/source.json"

# --- the command on PATH ---------------------------------------------------------------------------------------------
mkdir -p "$HOME/.local/bin"
[ -L "$LINK" ] || ln -s "$PROGRAM/bin/harmonify" "$LINK"
add_line() {  # the marked PATH line at the end of an rc file, once
    if [ -f "$1" ] && grep -Fqx "$RC_LINE" "$1"; then
        return
    fi
    if [ -s "$1" ] && [ -n "$(tail -c 1 "$1")" ]; then  # a last line without its newline
        echo >> "$1"
    fi
    printf '%s\n' "$RC_LINE" >> "$1"
}
case ":${PATH:-}:" in
    *":$HOME/.local/bin:"*) ;;
    *)
        add_line "$HOME/.profile"
        case ${SHELL:-} in
            # a macOS Terminal starts a login bash: it reads the first of ~/.bash_profile, ~/.bash_login and ~/.profile,
            # never ~/.bashrc (a new ~/.bash_profile would hide ~/.profile, so none is made)
            */bash) if [ "$PLATFORM" != macos_arm64 ]; then add_line "$HOME/.bashrc"
                    elif [ -f "$HOME/.bash_profile" ]; then add_line "$HOME/.bash_profile"
                    elif [ -f "$HOME/.bash_login" ]; then add_line "$HOME/.bash_login"; fi ;;
            */zsh) add_line "${ZDOTDIR:-$HOME}/.zshrc" ;;
        esac ;;
esac

# --- setup -----------------------------------------------------------------------------------------------------------
# harmonify update's call (--lock-held) keeps ignoring a stop through the EXIT cleanup: the new version is installed,
# so a Ctrl+C there must not turn exit 0 into a failed update
if [ -z "$LOCK_HELD" ]; then
    rm -rf "$TMP"
    TMP=
    # setup is the user's to stop (an ignored signal would reach it ignored); caught, not reset, so sh still waits
    # for setup to finish handling its own Ctrl+C (dash's default would kill the script at once)
    trap 'exit 130' INT TERM HUP
    fill "$T_install_done"
    # curl | sh feeds this script through stdin: setup reads the terminal itself
    if (exec < /dev/tty) 2>/dev/null; then
        "$PROGRAM/bin/harmonify" setup < /dev/tty
    else
        printf '  harmonify setup\n'
    fi
    fill "$T_install_window_linux"
fi
exit 0
