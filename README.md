<h1 align="center">harmonify</h1>

<p align="center">Turn your Android or iOS app into a HarmonyOS app.</p>

<p align="center">
  <a href="./docs/install.md"><strong>Install</strong></a> ·
  <a href="./docs/guide.md">User guide</a> ·
  <a href="./docs/faq.md">FAQ</a> ·
  <a href="./docs/troubleshooting.md">Troubleshooting</a> ·
  <a href="./docs/README.md">All docs</a>
  <br>
  <a href="./docs/zh-CN/install.md"><strong>安装</strong></a> ·
  <a href="./docs/zh-CN/guide.md">用户指南</a> ·
  <a href="./docs/zh-CN/faq.md">常见问题</a> ·
  <a href="./docs/zh-CN/troubleshooting.md">故障排查</a> ·
  <a href="./docs/zh-CN/index.md">全部文档</a> ·
  <a href="./docs/zh-CN/README.md">中文介绍</a>
</p>

harmonify migrates your Android or iOS app to HarmonyOS, using the AI coding tool you already have.

You give it your app's project folder. It works on a copy, so your own project is never changed, and drives the AI you
choose (Claude, GPT, or any model from your own AI service) for hours on its own until the new app is built, signed and
installed on your HarmonyOS phone. While it works, it runs your original app beside the new one and checks each feature
on both. With your consent, your app's code goes to your AI provider, as when you use that tool yourself; the AI works
in a sandbox and never receives your signing files or their passwords. At the end you have an ordinary ArkTS project you
can open in DevEco Studio, and a report in English or Chinese that says plainly what works, what differs and what
harmonify couldn't check.

## What you need

- A computer: Windows 10 (22H2) or 11 on x64, Linux on x64, or a Mac with Apple silicon on macOS 14 or newer. iOS
  apps migrate only on the Mac. 8 GB of memory or more, and a few GB of free disk for each migration.
- A HarmonyOS phone running HarmonyOS 6.0.1 (API 21) or newer, ideally a spare test phone without a screen lock, and
  a USB cable that carries data. Older Huawei phones with HarmonyOS 2 to 4 don't work. harmonify can also use a
  HarmonyOS emulator, but we don't recommend it for now.
- For an Android app, a real Android phone (recommended) or harmonify's own Android emulator. For an iOS app, Xcode
  from the App Store; the app runs in harmonify's own iOS Simulator, or on a test iPhone.
- An AI to do the work: a Claude or ChatGPT account, or [your own AI service](./docs/guide.md#your-own-ai-service) (a
  cloud model service, a company gateway or a model on your own computer). The work counts against your plan or API key.
- A [Huawei developer account](https://developer.huawei.com/consumer/en/), for Huawei's HarmonyOS tools and the
  signing files that let the app install on your phone. If the account has identity verification, harmonify can make
  the signing files for you; otherwise you use DevEco Studio, Huawei's free development tool, once to make your
  signing key.
- Your app's source code: a native Android project (Kotlin or Java, Views or Jetpack Compose), or a native iOS Xcode
  project or Swift Playgrounds app (Swift or Objective-C). Flutter, React Native and Compose Multiplatform screens
  aren't supported. harmonify builds the original app from it. You can also give the app you already have built (an
  Android app's APK, App Bundle or set of APKs, an iOS app's `.ipa`, `.app` or Xcode archive, the last two zipped or not), and
  harmonify runs that instead of building.

## Install

One command installs the newest beta, the release we recommend. Linux and macOS:

```sh
curl -fsSL https://harmonify-org.github.io/harmonify/beta/install.sh | sh
```

Windows, in PowerShell:

```powershell
irm https://harmonify-org.github.io/harmonify/beta/install.ps1 | iex
```

Or download the newest Beta zip for your computer from the
[Releases page](https://github.com/harmonify-org/harmonify/releases), unpack it, and run its installer:

| Computer | In the unpacked folder |
| --- | --- |
| Windows (PowerShell) | `powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1` |
| Linux, macOS | `sh install.sh` |

The installer starts `harmonify setup`, which walks you through the rest: the AI and your consent, Huawei's tools,
Java, your phones and your signing files. [Installing harmonify](./docs/install.md) has the details for each system.

## Your first migration

```sh
harmonify migrate ~/Projects/MyApp
```

Keep the window open and the phones plugged in and unlocked. harmonify asks a few questions, then works on its own
and rings when it needs you. To stop, press Ctrl+C twice. To continue later, use the migration's name:

```sh
harmonify migrate MyApp_20261117-093000
```

When it finishes, open the report in the migration folder and try the app on your phone.

## Commands

| Command | What it does |
|---|---|
| `harmonify setup` | Set up harmonify on this computer |
| `harmonify migrate <folder>` | Start a new migration of the Android or iOS app in that folder |
| `harmonify migrate <name>` | Continue that migration |
| `harmonify chat <name>` | Work on a migration's open issues with the AI |
| `harmonify status [<name>]` | One migration in detail, or the list |
| `harmonify config` | All settings |
| `harmonify doctor` | Check that everything harmonify needs is in place |
| `harmonify help [<command>]` | Show help for harmonify or one command |

The user guide has [all commands](./docs/guide.md#all-commands) and [all settings](./docs/guide.md#settings).

## Help and questions

Run `harmonify doctor` first: it checks everything harmonify needs and says how to fix each problem. Then see
[Troubleshooting](./docs/troubleshooting.md) and the [FAQ](./docs/faq.md).

- Found a bug? Use the [bug report form](https://github.com/harmonify-org/harmonify/issues/new?template=bug_report.yml).
- A question, or a migration result to share? Post in
  [Discussions](https://github.com/harmonify-org/harmonify/discussions).
- A security problem? Report it privately, as
  [SECURITY.md](https://github.com/harmonify-org/harmonify/blob/main/SECURITY.md) says, never in an issue.

[CONTRIBUTING.md](https://github.com/harmonify-org/harmonify/blob/main/CONTRIBUTING.md) says how to report problems well and
how to build harmonify yourself.

## License

harmonify is licensed under the [Apache License 2.0](https://github.com/harmonify-org/harmonify/blob/main/LICENSE).

harmonify is an independent project. It is not affiliated with or endorsed by Huawei, Anthropic or OpenAI.
HarmonyOS is a trademark of Huawei.
