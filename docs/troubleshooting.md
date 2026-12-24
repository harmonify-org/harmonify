# Troubleshooting

Start here:

```sh
harmonify doctor
```

It checks everything harmonify needs (this computer, the password store, the HarmonyOS tools and signing, Java,
the AI, the phones, the network, notifications) and says how to fix each problem it finds. Press **C** to copy a
prompt that asks your own AI agent (Claude Code, Codex or another) to fix the problems on this computer with you.

Every message harmonify shows ends with what to do. If one doesn't, or the fix doesn't work, see
[Reporting a problem](#reporting-a-problem).

- [Installing and starting](#installing-and-starting)
- [The sandbox](#the-sandbox)
- [Phones](#phones)
- [Signing](#signing)
- [Downloads and network](#downloads-and-network)
- [Your app](#your-app)
- [During a migration](#during-a-migration)
- [Disk space](#disk-space)
- [Reporting a problem](#reporting-a-problem)

## Installing and starting

**"harmonify: command not found" right after installing.** The window you installed from doesn't know the command
yet. Open a new terminal window (on Windows: Windows Terminal or PowerShell).

**"Run harmonify as your own user" or "not as administrator".** Everything harmonify makes would belong to root or
the administrator. Open a normal terminal window and run it from there.

**"Setup isn't finished".** Run `harmonify setup`: it continues at the first step you haven't finished.

**"There is no password store to keep your passwords" (Linux).** Install GNOME Keyring, or KeePassXC with its Secret
Service turned on, log out and in, then run `harmonify setup`. On a Mac, open Keychain Access and check that your
login keychain is there and unlocked.

**Windows: Smart App Control blocked a program.** Turn Smart App Control off in **Windows Security › App & browser
control**, then try again.

**Windows: "builds in deep folders can fail".** Turn on long paths: run `harmonify setup` and accept the long paths
question, or ask your IT department.

**A folder "has characters that Android and HarmonyOS builds can't handle".** The build tools need paths with
English letters, digits, spaces and `- _ . ( ) @` only, and the tool folder's path can't have a space at all. Pick another
folder: `harmonify config migrations_dir <folder>` or `harmonify config tools_dir <folder>`.

## The sandbox

harmonify runs the AI's commands only inside its sandbox. If the sandbox can't start, no migration starts.

- **Linux: "bubblewrap (bwrap) isn't installed".** Install it: `sudo apt install bubblewrap` (Debian, Ubuntu) or
  `sudo dnf install bubblewrap` (Fedora). With Claude, also install `socat`.
- **Windows: "Windows didn't let this sign-in make a desktop for its sandbox"**, or a message about Windows' SSH
  server. Run harmonify from a terminal on your Windows desktop, at the screen or through Remote Desktop.
- **"harmonify's sandbox didn't pass its check on this computer".** Update harmonify and your system, then run
  `harmonify doctor`. If it still fails, report the message.

## Phones

**The phone doesn't show up.**

1. Try another cable or USB port: some cables only charge.
2. Check that USB debugging is on in the phone's Developer options.
3. Unlock the phone and tap **Trust** or **Allow** when it asks.
4. Close DevEco Studio and Android Studio: they take over the phone connection.

**Windows: the HarmonyOS phone shows with a warning in Device Manager.** Right-click it › **Update driver** ›
**Browse my computer** › **Let me pick** › **Universal Serial Bus devices** › **WinUsb Device**. No admin rights on
this computer? Ask your IT department.

**Windows: the Android phone isn't reached.** Its USB driver is missing. Install it from your phone maker's
website, then plug the phone in again.

**"Another program is using the phone connection".** Close DevEco Studio or Android Studio, then run
`harmonify doctor`.

**Linux: harmonify can't reach the phones.** Setup installs a USB rule for this and asks for your admin password.
Run `harmonify setup`; log out and in if it says so.

**The Android emulator can't start.**

- Windows: turn on **Windows Hypervisor Platform** in "Turn Windows features on or off", and virtualisation
  (Intel VT-x or AMD SVM) in your computer's BIOS or UEFI settings, then restart.
- Linux: run `harmonify setup`: it installs the rule that lets you use `/dev/kvm`. Log out and in if it still fails.
- If this computer is itself a virtual machine, the emulator may not run there. Use a real Android phone:
  `harmonify config android_device phone`.

**The migration waits for a phone that is connected.** It uses only phones you confirmed as migration phones, and
only a HarmonyOS phone that is in the app's signing profile. The pause says which one it waits for and why.

## Signing

**"The HarmonyOS phone isn't in the profile".** Add the phone's device ID (shown in the message) to the debug
profile in AppGallery Connect, download the profile again, and give it: `harmonify config signing_files`. During a
migration, give it right in the pause. If harmonify made your signing files, plug the phone in and choose **Make
them for me** again.

**"Huawei makes signing files this way only for accounts..."** harmonify can make signing files only for Huawei
accounts registered in mainland China, Hong Kong or Macau that have identity verification. Complete the
verification in AppGallery Connect and try again, or choose **Choose my own files** and make them yourself.

**"The certificate expired" or "The profile expired".** Make a new one in AppGallery Connect, then
`harmonify config signing_files`.

**"The certificate doesn't belong to the key".** The certificate was made from another key's request. Give the key
store you made the certificate request with, or request a new certificate with this key's `.csr`.

**"Huawei's signing tool can't read non-English characters in a password".** Use a key store whose passwords have
only English letters, digits and symbols.

**"This profile is for another app".** With a profile for each app, each migration needs a profile made for its own
bundle name, which harmonify shows.

See [Signing files](guide.md#signing-files) for how to make them.

## Downloads and network

**"isn't reachable".** Check your internet connection and proxy. harmonify can use only an `http://` proxy (not
SOCKS or `https://`): `harmonify config proxy http://<host>:<port>`. If the proxy needs a login:
`harmonify config proxy_login`.

**In mainland China.** Turn on download servers inside China: `harmonify config china_servers on`.

**"sent a certificate this computer doesn't trust".** Your network inspects HTTPS. Ask your IT department to
install the company root certificate on this computer, or give its file:
`harmonify config company_certificate <file>`.

**"The proxy needs a Windows domain login".** harmonify can't give one. Run a local tool that logs in for you (px on
Windows, cntlm on Linux or macOS), then `harmonify config proxy http://127.0.0.1:<its port>`.

**HarmonyOS tools: "too old", "damaged" or "npm doesn't work".** Download the latest Command Line Tools zip for this
computer again from Huawei's Download Center
([global](https://developer.huawei.com/consumer/en/download/command-line-tools-for-hmos) or
[China](https://developer.huawei.com/consumer/cn/download/command-line-tools-for-hmos)). The two sites can offer
different versions: take the newer. Then run `harmonify setup` and, at the HarmonyOS tools step, choose "Use a zip I
downloaded".

## Your app

**"isn't an Android project".** Give the folder with `settings.gradle` (or `settings.gradle.kts`), or a folder
inside the project.

**"is a Flutter app", "a React Native app" or "uses Compose Multiplatform screens".** harmonify migrates native
Android and iOS apps only. A shared Kotlin Multiplatform module beside native Android screens is fine.

**"is an iOS app: iOS apps migrate on a Mac with Apple silicon only".** Run the migration on a Mac.

**"this Mac is set up for Android apps only" (or iOS only).** `harmonify config source_apps both`.

**"is an app package (APK)" or "is an iOS app package".** harmonify needs the source code. Give the project folder,
and the APK or `.ipa` with `--app FILE` if you have it.

**The original app doesn't build.** The AI fixes the build in harmonify's copy of your project without asking, unless
`harmonify config fix_original_build` is `no`. You can also give the app already built with `--app FILE` (an APK, App Bundle or set of APKs, or an iOS app's `.ipa`, `.app` or Xcode archive). Without either,
harmonify compares with the source code only, which checks less. For an iOS app, the AI can fix the build only with Xcode 27 or later (it needs macOS 26.6 or later).

**Windows: "differ only in upper and lower case" or "Windows can't store this name".** Windows can't keep those
files apart. Rename one of them in your project, then try again.

## During a migration

**It stopped: "your plan's usage limit is reached".** harmonify waits for the limit to reset and goes on by itself.
If you stopped it, continue it later with `harmonify migrate <name>`.

**It stopped: "Claude Code (or Codex) is logged out".** Sign in again with the command it shows, then continue:
`harmonify migrate <name>`.

**"The AI stopped making progress".** Two rounds in a row changed nothing, or three in a row checked no new feature.
Look at the report's **Needs your setup** and **What to do next**. You can finish the app by hand, or start a new
migration from the beginning with a higher effort: `harmonify config claude_effort high` (or `gpt_effort`), then
`harmonify migrate <project folder>`. A new migration takes about as long as the first one.

**"The final build failed".** The project and the report are kept. Fix the errors in the project (in DevEco Studio,
or any editor), then `harmonify install <name>`.

**The phones disconnect during a migration.** Don't open Android Studio or DevEco Studio while a migration runs.
Check the cable, and that the phone doesn't sleep or lock.

**It was interrupted** (the window closed, the computer restarted). Continue it: `harmonify migrate <name>`. Progress
up to that point is kept. On Windows, set Windows Update's active hours so it doesn't restart during a migration.

## Disk space

A migration needs at least 5 GB free to start, and builds use several GB more. To free space:

```sh
harmonify cache            # what harmonify downloaded, and what uses it
harmonify cache clean      # delete what no unfinished migration uses
harmonify list             # your migrations
harmonify remove <name>    # delete one
```

Use `harmonify remove` rather than deleting folders by hand: File Explorer can fail on deep build folders, and
harmonify also forgets its records of the migration.

## Reporting a problem

Report it with the [bug report form](https://github.com/harmonify-org/harmonify/issues/new?template=bug_report.yml).
Include:

- the version: `harmonify --version`;
- your system (Windows, Linux or macOS, and its version) and your AI (Claude, GPT or your own AI service);
- what you did, what you expected, and the exact message;
- the output of `harmonify doctor`;
- for a migration: `harmonify status <name>`. It also shows where the migration's log is.

Remove secrets first. harmonify never needs your signing passwords, keys or AI logins in a report. The migration
folder holds your source code, screenshots and logs: don't send it as it is.

A security problem: report it privately, through
[GitHub's private vulnerability reporting](https://github.com/harmonify-org/harmonify/security/advisories/new), never in an
issue.
