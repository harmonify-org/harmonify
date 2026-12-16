# FAQ

## Does harmonify change my project?

No. harmonify works on a copy in the migration folder. Your own project folder is never changed.
[How a migration works](./guide.md#how-a-migration-works)

## What does the AI provider see?

Your app's code and test results, including screenshots and logs from the phones, as when you use Claude Code or
Codex yourself. Nothing is sent before you agree. Key stores, private keys, credential files and (unless you allow
them) service settings files are kept out of the AI's copy, and your signing files and their passwords never reach it.
Secrets written in your code itself are sent with the code. [Your code, the AI and the phones](./guide.md#your-code-the-ai-and-the-phones)

## Can the AI damage my computer?

Everything the AI runs, and every build of its code, stays in a sandbox your computer enforces. It can change files
only in the migration folder, and it can't see your saved logins, passwords, SSH keys or signing files. If the
sandbox can't start, harmonify doesn't start the AI. [Your code, the AI and the phones](./guide.md#your-code-the-ai-and-the-phones)

## How long does a migration take?

Hours, on its own, and a large app can run for more than a day. You don't need to
watch it: harmonify rings and shows a notification when it needs you. [While it runs](./guide.md#while-it-runs)

## What does it cost?

The migration runs on your own AI: your Claude or ChatGPT account, or your own AI service. On a subscription it counts
against your plan's usage limits; when a limit is reached, harmonify waits for the reset and goes on. On an API key it
is billed by use, with no spending limit from harmonify, and the screen shows an estimated cost. [Time and
cost](./guide.md#time-and-cost)

## Can I use another model, or one on my own computer?

Yes, if it has an OpenAI Responses or an Anthropic Messages address: choose **Your own AI service** and enter the
address, the model's name and your key. harmonify hasn't tested these models, so the result may be weaker than with
Claude or GPT. [Your own AI service](./guide.md#your-own-ai-service)

## Does my AI plan allow this?

harmonify can't answer that for your provider. It runs your AI tool on its own, unattended, for hours. Check that
your plan's terms allow this kind of use. [Time and cost](./guide.md#time-and-cost)

## Do I need a real HarmonyOS phone?

We recommend one, running HarmonyOS 6.0.1 (API 21) or newer. Older Huawei phones with HarmonyOS 2 to 4 don't work.
Use a spare test phone without a screen lock: the AI sees and taps the whole screen, and may open other apps and
change settings while it tests. harmonify can also use a HarmonyOS emulator, but we don't recommend it for now.
[Phones](./guide.md#phones)

## Do I need an Android phone?

We recommend a real one. Without it, harmonify's own Android emulator can run the original app, if this computer
supports virtualisation. Features that need real hardware, such as the camera, Bluetooth or NFC, may not work on the
emulator. [Phones](./guide.md#phones)

## Can I migrate an iOS app on Windows or Linux?

No. iOS apps migrate only on a Mac with Apple silicon, where Xcode and the iOS Simulator run.
[Installing harmonify](./install.md#macos)

## Which apps can harmonify migrate?

Native apps: Android in Kotlin or Java (Views or Jetpack Compose), and iOS in Swift or Objective-C. Flutter, React
Native and Compose Multiplatform screens aren't supported. [What you need](../README.md#what-you-need)

## I already have a HarmonyOS version of my app. Can harmonify finish it?

Yes. Give it with `--into`: harmonify copies your HarmonyOS project, keeps your code and finishes the
migration in it: every screen, feature and behaviour of the original that yours doesn't have yet. It takes native ArkTS projects that build on this computer.
[Starting from your own HarmonyOS app](./guide.md#starting-from-your-own-harmonyos-app)

## Is the migrated app finished?

Read the report: it says which features work like the original, which differ, and which harmonify couldn't check,
and why. Features behind a login are checked only if you gave a test account. Expect to test it yourself and finish
what the report lists. [The report](./guide.md#the-report)

## Can I publish the migrated app directly?

It depends on the app. Read the report first: it says which features work like the original, which differ and which
harmonify couldn't check. Finish what it lists and test the app yourself. To publish, open the project in DevEco
Studio and sign it with your release certificate and profile from AppGallery Connect: harmonify signs with debug
signing files (your own, or the ones it made for you), which install only on the phones in the debug profile.
[After the migration](./guide.md#after-the-migration)

## Can I change the app after the migration?

Yes. It is an ordinary HarmonyOS project in `<App>-HarmonyOS`. You can change it in two ways:

- **In DevEco Studio** (Windows and Mac; there is no DevEco Studio for Linux). If you said yes to **Signing in
  DevEco Studio** in setup, your signing files are already set up in the project and it builds as it is.
- **In any editor**, on every system. Then run `harmonify install <name>` to build, sign and install it again.

[After the migration](./guide.md#after-the-migration)

## What if the migration stops?

Progress is saved, whether you pressed Ctrl+C, the window closed or the computer restarted. Continue it with
`harmonify migrate <name>`. `harmonify migrate <project folder>` alone starts a new migration from the beginning.
[Stopping and continuing](./guide.md#stopping-and-continuing)

## Can I use the computer while it runs?

Yes, but keep the window open, the phones plugged in and unlocked, and the computer on power. Don't open Android
Studio or DevEco Studio: they can disconnect the phones. Builds take several GB of memory.
[While it runs](./guide.md#while-it-runs)

## Does harmonify work in mainland China?

harmonify can use download servers inside mainland China, which are much faster there: say so in setup, or run
`harmonify config china_servers on`. Your AI tool still needs to reach its provider.
[Downloads and network](./troubleshooting.md#downloads-and-network)

## Is harmonify made by Huawei?

No. harmonify is an independent project. It is not affiliated with or endorsed by Huawei, Anthropic or OpenAI.
HarmonyOS is a trademark of Huawei.

## Where do I report a problem or ask a question?

Run `harmonify doctor` first, then see [Troubleshooting](./troubleshooting.md). If that doesn't help:

- report a problem with the
  [bug report form](https://github.com/harmonify-org/harmonify/issues/new?template=bug_report.yml);
- ask a question in [Discussions](https://github.com/harmonify-org/harmonify/discussions);
- report a security problem through
  [private vulnerability reporting](https://github.com/harmonify-org/harmonify/security/advisories/new), never in an issue.

[Reporting a problem](./troubleshooting.md#reporting-a-problem)
