# Installing harmonify

harmonify installs into its own folder and adds its command to your PATH. Setup asks before it changes anything
else on your computer. harmonify brings its own Python, so you don't need one. Installing again over an existing
harmonify repairs it and keeps your settings, signing files and migrations.

Each release zip includes `README.md` and the `docs/` folder beside the installer. You can read the guide offline.

- [Before you start](#before-you-start)
- [The one-line installer](#the-one-line-installer)
- [Windows](#windows)
- [Linux](#linux)
- [macOS](#macos)
- [After installing: setup](#after-installing-setup)
- [Updating](#updating)
- [Uninstalling](#uninstalling)

## Before you start

| | Windows | Linux | macOS |
|---|---|---|---|
| System | Windows 10 22H2 (build 19045) or Windows 11 | kernel 5.14 and glibc 2.31 or newer (Ubuntu, Debian, Fedora and others) | macOS 14 Sonoma or newer |
| Processor | x64 (Intel or AMD) | x64 (Intel or AMD) | Apple silicon |
| Apps you can migrate | Android | Android | Android and iOS |

On every computer:

- **Memory:** 8 GB or more is recommended. A migration builds both apps and may run an emulator.
- **Disk:** 500 MB for harmonify itself. A migration needs at least 5 GB free when it starts, and harmonify's
  downloads (Huawei's tools, Java, the Android SDK and emulator) take several GB more.
- **Your own account:** install and run harmonify as yourself, not as root or administrator.
- **Internet:** harmonify downloads tools and your app's packages. A company proxy works if it is an `http://`
  proxy, and a network that inspects HTTPS works with your company's root certificate (`.cer`, `.crt` or `.pem`).
  Setup asks for both.

Not supported: WSL, Intel Macs, ARM computers running Windows or Linux.

## The one-line installer

One command downloads the newest beta, the release we recommend, and installs it.

Linux and macOS, in a terminal (on Linux, do steps 1 and 2 of [Linux](#linux) first):

```sh
curl -fsSL https://harmonify-org.github.io/harmonify/beta/install.sh | sh
```

Windows, in **PowerShell** (not as administrator):

```powershell
irm https://harmonify-org.github.io/harmonify/beta/install.ps1 | iex
```

It installs into the same folders as the zip does, and setup starts by itself. The notes for your system below
apply here too.

Each channel has its own address. For a nightly release, which has the newest changes, is tested less than a beta
and may break, put `nightly` in place of `beta`.

Use the zip for your system instead if your network can't reach that address or the computer has no internet.
On the Releases page, pick the newest release named **Beta**: nightly releases may be listed above it.

## Windows

1. Download the Windows zip (`harmonify-<version>-win_amd64.zip`) from the [harmonify Releases page](https://github.com/harmonify-org/harmonify/releases).
2. Unpack the whole zip (right-click it, **Extract All**).
3. Open **PowerShell** (not as administrator), go to the unpacked folder and run:

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
   ```

4. When it says "harmonify is installed", setup starts by itself.

harmonify installs into `%LOCALAPPDATA%\Programs\harmonify` and adds itself to your Path. Open a new
**Windows Terminal** or **PowerShell** window to use the `harmonify` command. Git Bash, MSYS2 and Cygwin
aren't supported.

harmonify keeps its settings and migrations in `%ProgramData%\Harmonify` (hidden in File Explorer; paste the path
into its address bar to open it).

Good to know:

- **Smart App Control.** If it is on, Windows may block harmonify, its tools or the apps it builds, because they are
  new to Windows. The installer asks whether to go on. You can turn it off in **Windows Security › App & browser
  control**.
- **Git for Windows.** Setup offers to download a copy for harmonify alone if you don't have it.
- **Long paths.** Setup offers to turn on Windows' long paths, which some deep Android projects need. Windows asks
  for admin rights.
- **Android emulator.** The emulator needs Windows Hypervisor Platform and virtualisation turned on in your
  computer's BIOS or UEFI. Setup offers to turn on Windows Hypervisor Platform (admin rights, then a restart).
  You don't need this with a real Android phone.
- **Windows Update** can restart the computer during a long migration. Set your active hours in its settings.

## Linux

1. Install **bubblewrap**, harmonify's sandbox. If you will use Claude, also install **socat**:

   ```sh
   sudo apt install bubblewrap socat     # Debian, Ubuntu
   sudo dnf install bubblewrap socat     # Fedora
   ```

   harmonify runs no migration without its sandbox.
2. Make sure a **password store** is running: GNOME Keyring, or KeePassXC with its Secret Service turned on.
   harmonify keeps your signing passwords only there. Most desktops have one already.
3. Download the Linux zip (`harmonify-<version>-linux_x86_64.zip`) from the [harmonify Releases page](https://github.com/harmonify-org/harmonify/releases) and unpack it.
4. In a terminal, in the unpacked folder, run (as yourself, not with sudo):

   ```sh
   sh install.sh
   ```

5. When it says "harmonify is installed", setup starts by itself.

harmonify installs into `~/.local/share/harmonify`, links the command into `~/.local/bin` and adds that folder to
your shell's PATH. New terminal windows know the `harmonify` command.

Settings go in `~/.harmonify`, migrations in `~/HarmonifyProjects` (setup lets you pick another folder). Use a
folder on a local Linux disk (ext4, btrfs, xfs), not a network share or a FAT or exFAT drive.

During setup, harmonify asks for your admin password once or twice: for a USB rule that lets it reach your phones,
and for a rule that lets the Android emulator use `/dev/kvm`. You may need to log out and in afterwards; setup
tells you when.

## macOS

1. Download the macOS zip (`harmonify-<version>-macos_arm64.zip`) from the [harmonify Releases page](https://github.com/harmonify-org/harmonify/releases) and unpack it.
2. In **Terminal**, in the unpacked folder, run:

   ```sh
   sh install.sh
   ```

3. When it says "harmonify is installed", setup starts by itself.

harmonify installs into `~/.local/share/harmonify` and links the command into `~/.local/bin`. Settings go in
`~/.harmonify`, migrations in `~/HarmonifyProjects`. Use a folder on a local APFS or Mac OS Extended disk.

For iOS apps, install **Xcode** from the App Store (free, about 3 GB) and open it once to accept its licence.
Setup then offers to download the iOS Simulator (several GB more). Setup asks which apps you migrate (Android, iOS
or both) and sets up only what they need.

For notifications when harmonify needs you, run it in iTerm2, Ghostty or kitty. Apple's Terminal can't show them,
so harmonify rings the bell instead.

## After installing: setup

The installer starts `harmonify setup`. You can also run it yourself at any time:

```sh
harmonify setup
```

Setup saves each answer at once: if you stop (Esc or Ctrl+C), the next `harmonify setup` continues at the first step you haven't finished.
`harmonify migrate` also runs any required step you skipped before it starts.

Have these ready:

- **Your AI.** A Claude or ChatGPT account: setup installs Claude Code or Codex with its maker's official installer if
  you don't have it, then opens the sign-in page in your browser. Or [your own AI
  service](./guide.md#your-own-ai-service): its address, the model's name and your key.
- **Huawei's Command Line Tools.** Sign in to Huawei's Download Center
  ([global](https://developer.huawei.com/consumer/en/download/command-line-tools-for-hmos) or
  [China](https://developer.huawei.com/consumer/cn/download/command-line-tools-for-hmos)), download the latest
  Command Line Tools zip for your computer, and drag it into the terminal when setup asks. If DevEco Studio is
  installed, setup can use its tools instead. (You need DevEco Studio anyway, once, to make your signing key, unless harmonify makes your signing files.)
- **Your HarmonyOS phone** and a data USB cable. Setup shows the phone's device ID, which you need for the signing
  profile.
- **Signing files.** harmonify can make them with your Huawei ID (accounts registered in mainland China, Hong Kong
  or Macau, with identity verification), or you bring your own. See [Signing files](guide.md#signing-files) in the
  user guide.

At the end, setup shows a summary: what is ready, and anything that still needs you before your first migration.

## Updating

Run:

```sh
harmonify update
```

If harmonify was installed from a zip, `harmonify update` tells you to download the latest zip instead. Unpack it
and run its installer the same way as the first time. This keeps your settings, signing files and migrations.

harmonify can't be replaced while a migration runs. Update after it ends.

To see which version you have:

```sh
harmonify --version
```

A beta or nightly release says so after its version, for example `harmonify 0.48.0 Beta`.

## Uninstalling

```sh
harmonify uninstall
```

It lists what it will delete (harmonify itself, its downloaded tools, its settings and its copies of your signing
files, and its saved passwords in your password store) and asks before deleting anything. It offers to save your signing files to a folder first, in case
harmonify's copies are the only ones left.

It keeps your migrations: their folders, with your migrated HarmonyOS projects and reports, stay where they are.
If you install harmonify again, pick the same migrations folder in setup and stopped migrations can be continued.

At the end, it lists what it left on the computer and how to remove each item if you want: for example Claude
Code or Codex (uninstall them as their own guide says), the Linux USB rule, or Windows features harmonify turned
on.
