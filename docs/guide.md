# harmonify user guide

- [How a migration works](#how-a-migration-works)
- [Setup](#setup)
- [Signing files](#signing-files)
- [Phones](#phones)
- [Starting a migration](#starting-a-migration)
- [While it runs](#while-it-runs)
- [Stopping and continuing](#stopping-and-continuing)
- [When it finishes](#when-it-finishes)
- [Fixing what is left](#fixing-what-is-left)
- [The report](#the-report)
- [After the migration](#after-the-migration)
- [Managing migrations](#managing-migrations)
- [Settings](#settings)
- [All commands](#all-commands)
- [Your code, the AI and the phones](#your-code-the-ai-and-the-phones)
- [Time and cost](#time-and-cost)

New to harmonify? Install it first: [Installing harmonify](install.md).

## How a migration works

1. harmonify copies your project into a new migration folder. Your own folder is never changed.
2. It builds your original app, or takes the app you give with `--app` (an APK, App Bundle or set of APKs, or an iOS app's `.ipa`, `.app` or Xcode archive), and runs it on your Android phone, on its Android emulator, or (for an iOS app) in
   its own iOS Simulator or on a test iPhone. If the original won't build, the AI fixes the build in its copy. If it
   still can't be built, harmonify asks you to stop and fix what the build needs, or to go on with the source code
   only.
3. It makes a list of the app's features from the source code. Separate read-only AI sessions (with the same
   AI provider) make it, so the AI that does the work doesn't grade itself.
4. The AI works in rounds: it writes the HarmonyOS app, builds it, installs it on your HarmonyOS phone, and checks
   each feature against the original on both phones. It goes on until every feature on the list has a verdict, or
   until it stops making progress.
5. harmonify does its own final build, signs the app, installs it on your HarmonyOS phone, checks the code, and
   writes the report.

A migration takes hours. You don't need to watch it: harmonify rings and shows a notification when it needs you.

## Setup

```sh
harmonify setup
```

Setup asks one thing at a time and saves each answer at once. Esc skips an optional step or stops setup; the next
`harmonify setup` continues at the first unfinished step. Run it again later to change an answer: it shows your
current answers as the defaults.

The steps, in order (some appear only on some computers, so the numbers you see may differ):

| Step | What it asks or does |
|---|---|
| Language | English or 中文. harmonify also uses it for its messages and report. |
| Git for Windows | Windows only. Downloads a copy for harmonify alone if you don't have Git. |
| Your apps | Mac only. Android apps, iOS apps or both: harmonify sets up only what they need. |
| Download servers | Whether you're in mainland China (harmonify then uses download servers there), your proxy, if you need one, and your company's root certificate, if your network inspects HTTPS. |
| AI | Claude (through Claude Code), GPT (through Codex), or [your own AI service](#your-own-ai-service). Installs the tool if needed and signs you in. |
| Your code and the AI | What the AI provider receives. harmonify sends nothing without your consent. |
| What the AI can do | How the AI works on your computer and phones. You accept it once. |
| HarmonyOS tools | Huawei's Command Line Tools: drag in the zip you downloaded. |
| Java | Picks a Java that fits the HarmonyOS tools, or offers to download one. |
| Xcode | Mac, iOS apps only. Checks Xcode and offers to download the iOS Simulator. |
| Android device | A real Android phone (recommended) or harmonify's Android emulator. Not asked for iOS apps only. |
| HarmonyOS device | Connects your HarmonyOS phone and shows its device ID for your signing profile. |
| Signing files | harmonify makes them with your Huawei ID, or you give your own key store, certificate and debug profile (see [Signing files](#signing-files)). |
| Signing in DevEco Studio | Windows and Mac. Whether harmonify adds your signing files to each finished project (see [After the migration](#after-the-migration)). |
| Where migrations go | The folder for migrations. Fixed on Windows. |
| During a migration | Question timeout, notifications, keeping the computer awake, downloading without asking. |
| Summary | What is ready, and what still needs you. |

Not ready for a step? Skip it and come back: `harmonify migrate` runs any required step you're missing before it
starts.

## Signing files

A HarmonyOS app installs on a phone only when it is signed. harmonify signs the app with **debug** signing files
from your Huawei developer account. harmonify can make them for you, or you make them yourself with DevEco Studio
and AppGallery Connect. Either way there are three files:

| File | What it is | Where it comes from |
|---|---|---|
| Key store (`.p12`) | Your private key, protected by a password | DevEco Studio makes it |
| Certificate (`.cer`) | Huawei's debug certificate for that key | AppGallery Connect |
| Profile (`.p7b`) | Which app and which phones the app may be installed on | AppGallery Connect |

### Letting harmonify make them

In setup's signing step, or with `harmonify config signing_files`, choose **Make them for me**. harmonify downloads
Huawei's DevEco CLI (about 150 MB with the Node.js it runs on) and opens your browser so you sign in with your
Huawei ID. DevEco CLI then makes the three files for the HarmonyOS phone that is plugged in. harmonify never sees
your password, and the sign-in ends when the files are made. Signing in accepts
[DevEco CLI's privacy statement](https://legal.cloud.huawei.com/terms/scope/huawei/deveco-cli/privacy-statement.htm).

- It works only for Huawei accounts registered in mainland China, Hong Kong or Macau that have identity
  verification. Huawei refuses other accounts: harmonify says why, and you make the files yourself (below).
- Every migrated app gets the same bundle name, so migrated apps replace each other on the phone.
- The files are for testing on your phone. To publish an app you need your own release certificate and profile.
- For another phone, or when the files expire, choose **Make them for me** again.

### Making them yourself

1. **Key and certificate request.** In DevEco Studio: **Build › Generate Key and CSR**. Note both passwords.
   This makes the key store (`.p12`) and a certificate request (`.csr`).
2. **Certificate.** In [AppGallery Connect](https://developer.huawei.com/consumer/en/doc/app/agc-help-debug-cert-0000002283256797),
   request a debug certificate, upload the `.csr`, and download the certificate (`.cer`). Certificates last a year
   for verified accounts (only 14 days otherwise). An account can have only 3 debug certificates.
3. **Device.** Register your HarmonyOS phone's device ID (UDID) in AppGallery Connect. Setup shows the device ID at
   its HarmonyOS device step. `harmonify config signing_files` shows it too when the phone is connected.
4. **App and profile.** Give harmonify the key store and certificate first (below): when it then asks for the
   profile, it shows the bundle name to use and your phone's device ID. You can stop there and come back with
   `harmonify config signing_files`. Create an app in AppGallery Connect with that bundle name, then
   [request a debug profile](https://developer.huawei.com/consumer/en/doc/app/agc-help-debug-profile-0000002248181278)
   for your certificate and your phone, and download it (`.p7b`).

### Giving them to harmonify

Setup's signing step, or at any time:

```sh
harmonify config signing_files
```

Drag each file into the terminal (or type its path) and type the passwords. harmonify checks that the files belong
together, that they haven't expired, and that your phone is in the profile. It keeps its own copy of the files and
keeps the passwords in your system's password store, never in a file.

harmonify then asks how apps get their profile:

- **One profile for all apps** (recommended): you make one profile once, and every migrated app uses its bundle
  name. Migrated apps replace each other on the phone.
- **A profile for each app:** for every migration, you make an app and a debug profile in AppGallery Connect, and
  harmonify asks for it when the migration starts.

When a certificate or profile expires, or you add a phone, run `harmonify config signing_files` again. A migration
that hits a signing problem pauses and lets you give the new file right there.

## Phones

**HarmonyOS phone.** Use a real phone, a spare test phone without a screen lock: the AI sees and taps the whole
screen, and its screenshots go to your AI provider. harmonify can also use a HarmonyOS emulator, but we don't
recommend it for now.

1. Open **Settings › About phone** and tap the build number 7 times.
2. Turn on **USB debugging** in Developer options.
3. Plug it in and tap **Trust** on the phone.

**Android phone** (for Android apps). We recommend a real phone. The same three steps; on the phone, allow USB debugging. Some makers need one
more switch: Xiaomi, Redmi and POCO need "Install via USB" and "USB debugging (Security settings)"; OPPO, realme and
OnePlus need "Disable permission monitoring"; vivo and iQOO need "Install via USB".

**No Android phone?** Choose harmonify's Android emulator in setup, or later with
`harmonify config android_device emulator`. It needs virtualisation on this computer. Features that need real
hardware (camera, Bluetooth, NFC, fingerprint, sensors) may not work on the emulator.

**iOS apps** run in an iOS Simulator that harmonify makes for each migration and deletes at its end. To use a test
iPhone instead, plug it in, turn on Developer Mode (Settings > Privacy & Security), sign in to your Apple Account
in Xcode, then run `harmonify config ios_device`. The AI sees and taps the whole screen there, and its screenshots go
to your AI provider, so use a test iPhone, not your own. harmonify installs the original under its own name and, at
the end of each migration, deletes it with what it saved on the phone, your test account too. A small harmonify app
stays on the iPhone so it keeps trusting your developer team; `harmonify config ios_device simulator` removes it.
With a free Apple developer team, an iPhone runs at most 3 of your own apps at once, and the team can add only 10 new
apps a week. harmonify signs the original without some features, such as push notifications, iCloud, widgets and
share extensions, so they don't work there. The AI can't grant permissions on the iPhone, only reset them so the app
asks again. Keep the iPhone unlocked and plugged in during a migration.

Phones aren't showing up? Try another cable or USB port (some cables only charge), check that USB debugging is on,
and tap Trust or Allow on the phone. Close DevEco Studio and Android Studio: they take over the phone connection.

The first time harmonify would use a phone, for a migration or for making signing files, it asks you to confirm it
as a migration phone. It only ever uses confirmed phones. To forget one: `harmonify config migration_phones remove <serial>`.

## Starting a migration

```sh
harmonify migrate <your project folder>
```

Give the folder of your Android project (the one with `settings.gradle` or `settings.gradle.kts`) or of your iOS app
(the one with its Xcode project or workspace, or a Swift Playgrounds app's `.swiftpm` folder). A zip of the project
works too: harmonify asks before unpacking it into the migration, and your zip isn't changed. If the folder holds
several apps, harmonify asks which one. You can also give the app already built with `--app FILE`: an Android
app's APK, its App Bundle (`.aab`, made into one APK with Google's bundletool, which harmonify downloads the first
time) or a set of APKs (`.apks`, `.xapk` or `.apkm`, installed together; one with expansion files (OBB) can't be
used), or for an iOS app an `.ipa`, a `.app` or an Xcode archive (`.xcarchive`), the last two zipped or not. harmonify then runs
that app instead of building your project. A Simulator build runs in the iOS Simulator; a development or ad-hoc `.ipa` runs on your iPhone when
it is set up (`harmonify config ios_device`), signed with your Apple team as harmonify's own build is. An App Store or
TestFlight download is encrypted and can't be used.

Options:

| Option | What it does |
|---|---|
| `--ai claude`, `--ai gpt` or `--ai custom` | Which AI this new migration uses (the default is your setting `ai`); on a migration you continue, the AI it uses from now on |
| `--app FILE` | The original app, built: an APK, App Bundle (`.aab`) or set of APKs (`.apks`, `.xapk`, `.apkm`), or an iOS app's `.ipa`, `.app` or Xcode archive (`.xcarchive`), the last two zipped or not. harmonify runs it instead of building your project, for example when the project doesn't build on this computer. `--apk FILE`, its older name, still works. |
| `--continue` | Continue this app's unfinished migration instead of starting a new one |
| `--skip-existing` | With `--into`: don't try on the phones the features a code check finds already in your HarmonyOS app |
| `--into FOLDER` | Start from your own HarmonyOS project in that folder instead of an empty app (see [Starting from your own HarmonyOS app](#starting-from-your-own-harmonyos-app)) |

Before the work starts, harmonify asks a few questions:

- **Your consent**, if you haven't given it for this AI provider yet (see [Your code, the AI and the phones](#your-code-the-ai-and-the-phones)).
- **A test account**, if the app needs a login for some features. Use an account made for testing, not your own.
  harmonify keeps it in the password store and types it into the apps itself when the AI asks, so the AI never gets it
  in writing. If the app first asks which server to sign in to (as self-hosted media, file or social apps do), give that
  server too: it isn't a secret, so the AI is told it and types it itself, and the report names it. If the app has
  more than one login (several services it syncs with, or users with different roles), say what each account is
  for and give the next one when harmonify asks for another: the AI is told what each is for, never the values.
  Without a test account, features behind a login aren't checked.
- **Service settings files** (such as `google-services.json`), if your project has them: whether the AI may read
  them. If you say no, they are kept out of the AI's copy and the report lists them.
- **Codex fast mode** (GPT only, when your Codex supports it): the model answers faster and uses more of your plan.
- **A signing profile**, if you chose a profile for each app.

Then it shows a summary (project, original app, phones, migration folder) and starts.

If your original app doesn't build, the AI fixes the build in harmonify's copy without asking first. To turn this off,
run `harmonify config fix_original_build no`: a failed build then leaves the migration comparing with the source code
only.

Each migration gets its own folder in your migrations folder, named after the app and the time it started, such as
`MyApp_20261117-093000`. That name is how you refer to it in other commands.

### Starting from your own HarmonyOS app

If you already have a HarmonyOS version of the app that does part of what the original does, harmonify can finish
the migration in it:

```sh
harmonify migrate <your project folder> --into <your HarmonyOS project folder>
```

harmonify copies your HarmonyOS project into the migration and works on the copy. Your own folder is never changed.
The AI keeps your code and its style. It is a full migration, to the same standard as one from an empty app: every
screen, feature and behaviour of the original is on the list. One your app already has is left as it is, one that
differs is fixed in your code, and one that is missing is built. Each is checked on the phones. The report says how
many working features were already in your app, by the AI's own account.

What to know:

- **Every feature is tried on the phones**, also what your app already has. That is how harmonify finds a
  feature of yours that looks right in the code but isn't on the screen.
- **You can leave those out.** harmonify asks at the start whether to try them too; no answer means every
  feature is tried. If you say no, a code check reads your app against the original before the AI starts, and a
  feature it finds already there is not tried on the phones. It uses less of your AI plan. The risk: a fault in a
  skipped feature stays unfound, most of all one that only shows on the screen. The report lists every skipped
  feature as checked in the source code only. `--skip-existing` answers the question ahead of time.
- **Which projects.** A native HarmonyOS project in ArkTS whose app module is named `entry` and sits in the `entry`
  folder, kept in a folder of its own (not inside your Android or iOS project). Flutter and React Native apps aren't
  supported. harmonify builds the `default` product.
- **It must build first.** harmonify builds your project once before any AI work. If that build fails, it shows
  the errors and stops, and no AI is used. The build reaches only Huawei's package registry, so a project that
  needs a private registry or its own build plugin doesn't build here.
- **Your versions stay.** The lowest HarmonyOS version your app supports, its dependencies and its build settings
  are kept. Code that needs a newer HarmonyOS version than your lowest one is put behind a version check, in
  your own code too.
- **Signing.** If your project names its own signing files and they are on this computer, harmonify asks whether
  to sign with them. If you say yes and they work, nothing about your app's identity changes. Otherwise harmonify
  signs with the signing files you gave it. If that profile is for another bundle name, harmonify uses that name
  in its copy and tells you.
- **Files kept from the AI.** Key stores, private keys and files with passwords are left out of the AI's copy, so
  they aren't in the migrated project either. The report lists them: copy them back from your project.
- **Formatting.** The code isn't reformatted at the end, so a comparison with your project shows only what changed.

## While it runs

The screen shows the steps done so far, how long it has run, and the features working, in progress and still to
do, by the AI's own count. Under that, **Features** lists every feature with its result, and **Activity** lists
what the AI did, newest last, taken from what it actually does (building, installing, comparing a screen on both
phones, writing code...). While a step talks to the AI, a line under it says what the AI does now: waiting for
its reply, thinking, exploring, coding, building or testing, retrying with the service's answer (for example
`Retrying 4/5 · 503 Service Unavailable`) or reconnecting. **?** shows the error the AI tool last retried.

- **↑↓** choose a feature and show what its result says. **Esc** goes back.
- **←→** switch to the **Time** page (where the time went, the pace, what held the run up) and the **Tokens** page
  (how many tokens the AI used, by kind and by round). **↑↓** scroll those pages in a small window.
- **S** opens a line to tell the AI something, for example "skip the widget, do the search first". **Enter** sends
  it now: the AI reads it at its next step and goes on with it in mind. **Tab** keeps it until the AI ends the round
  it is in. The line closes when the message is sent. **Esc** empties the line, and closes it when it is empty.
  Each message shows **✓ read** once the AI has it. With an AI tool that can't take a message while it works (an
  older Codex, or one signed in through the system's keychain), the AI gets it when its next round starts, and
  the message then shows **✓ given to the AI**. A migration doesn't finish while a message still waits: the AI
  gets one more round for it. The line goes away once the rounds are over (the final build and the report).

Keep in mind:

- Keep the window open, the phones plugged in and unlocked, and the computer on power.
- Don't open Android Studio or DevEco Studio during a migration: they can disconnect the phones.
- harmonify keeps the computer awake (setting `keep_awake`).
- The AI may open other apps and change settings on the phones while it tests. harmonify sets back the screen
  settings and the settings it knows the AI changed, and removes the test files the AI put on the phones, at the end.

### When it needs you

Some problems pause the migration until they are solved. The screen says what is wrong and what to do, and
harmonify rings and shows a notification. Many fix themselves and harmonify goes on by itself:

| Pause | What to do |
|---|---|
| Your AI plan's usage limit is reached | Nothing: harmonify waits for the reset and goes on. |
| No internet, or the AI service is busy | Nothing: harmonify checks again by itself. |
| A phone was disconnected | Plug it in again with USB debugging on. |
| A phone is locked with a PIN | Unlock it. Better: remove the screen lock on test phones. |
| The phone isn't in the signing profile, or the profile expired | Give an updated profile right there. Files harmonify made are made again. |
| The phone already has an app with the same name | Uninstall it, or let harmonify replace it. |
| The phone is out of storage | Free some space on it. |

A question that nobody answers takes its safe answer after a while (5 minutes by default; setting
`question_timeout`), so an unattended run doesn't wait forever.

## Stopping and continuing

Press **Ctrl+C twice** to stop. Progress is saved. A closed window, a crash or a shutdown also keeps progress up to
that point.

If the computer slept or lost its network anyway, look at the window first: if harmonify shows a pause, it says what
it waits for and goes on by itself once that is fixed. If harmonify has stopped, continue it as below.

To continue, use the migration's name:

```sh
harmonify migrate MyApp_20261117-093000
```

or the project folder with `--continue`:

```sh
harmonify migrate ~/Projects/MyApp --continue
```

`harmonify migrate <project folder>` alone always starts a **new** migration, from the beginning. If the app has an
unfinished one, harmonify starts the new one anyway and prints the command that would have continued the old one.

If your project changed since the migration started, harmonify tells you which files changed and asks whether to
continue with its saved copy of your code or start a new migration.

Running `harmonify` alone lists your unfinished migrations with the command to continue each.

## When it finishes

The end screen says how it went:

- **On your HarmonyOS phone:** the app is built, signed and installed. Try it.
- **Migrated, but the final build failed:** the project and the report are kept. Fix the errors (see
  [After the migration](#after-the-migration)), then run `harmonify install <name>`.
- **Stopped:** by you, or by harmonify with the reason (for example your AI tool logged out). Progress is saved,
  and the screen says what to do before you continue.
- **The AI stopped making progress:** two rounds in a row changed nothing, or three in a row checked no new
  feature. You can finish by hand, run `harmonify chat` (below), or start again with a higher effort setting.

It also lists what needs you (from the AI's notes), and then:

- offers to **clear the data** of the apps it installed on the phones, which logs the test account out of them;
- if you gave a **test account**, reminds you to change its password: the AI may have seen it on the screen;
- warns about **secret values** (such as keys) it found in the migrated project, so you can remove them before you
  share or publish it.

## Fixing what is left

When a migration finishes with features still open, harmonify asks whether to work on them now. It asks the same
when you open a finished migration later (`harmonify migrate MyApp_20261117-093000`):

- **Chat with the AI**: you work through the open issues with the AI, one at a time (below).
- **Automatically**: harmonify works through what it can without asking you (further below).
- Or leave it as it is. To put the app on the phone again: `harmonify install MyApp_20261117-093000`.

### With the AI, one issue at a time

```sh
harmonify chat MyApp_20261117-093000
```

The screen lists the open issues at the left: each feature the migration left blocked or different, with features
blocked for the same reason as one row (Space opens it). The features that work are at the end, under **All other
features**. Opening the list needs no phone and changes nothing in your project. On a migration made by an older
harmonify, it first reads again why some features were blocked, in a short AI session, when you've already agreed
to that AI's use and nothing else needs asking; otherwise it does that once you start work on an issue.

Choose an issue and you see what the migration said about it and what the code check found. Then:

- **Type what you want** in your own words: a question, a plan first, or the change itself. The AI does what the
  message asks: it answers, writes the ways to go on, or changes the code and checks it on the phones. While it
  works on an issue, what you type there reaches it at its next step.
- **Make a plan**: the AI studies the issue in the code and on the phones and writes what it found and the ways to
  go on. No code is changed until you say yes to one, or tell it in your own words how you want it. **Ctrl+A** asks
  for a plan for every open issue; it asks first, because that can take a while.
- **+ New issue**: describe a problem of your own (what you did, what you saw, what you expected). Add a
  screenshot's path if you have one.
- Type in a feature that works to report a problem with it: it counts as open again at once. Choose **Leave it
  as it is** before any change to the code is kept, and it counts as it did before.
- **Ctrl+R** when you fixed something yourself: the AI checks it again on the phones without changing code.
- For features behind a login, give a test account on its card. It takes the place of the first account you gave
  (the others stay). The AI never sees it.

The phones take one issue at a time; the rest wait in line. A fix is tried once: if the feature still differs, the
issue comes back to you with what was seen. While you are still in the session, **Ctrl+U** takes the last fix of an
issue back. If your AI plan's usage limit is reached, the work waits and goes on by itself; you can keep reading
and typing meanwhile.

The AI's work starts the first time you ask for it: harmonify then checks the phones and the signing files as a
migration does, and builds your original app again if it had built it.

**Ctrl+C twice** leaves. harmonify builds the app once more, installs it, checks the code again, updates the report
and brings the changes into `<App>-HarmonyOS`. Your project stays in that folder the whole time, as the AI works on
a copy, so you can keep it open in DevEco Studio. If you changed a file the AI changed too, harmonify keeps your
version in a folder beside it and says where. Your other changes stay, and as harmonify's final build ran without
them, it tells you to build the app again. If you stop the AI in the middle of a fix, what it had changed is taken
back. If the final build fails, `<App>-HarmonyOS` stays as it was, the AI's work stays inside the migration and the
build is the first issue next time. The report gets a **Follow-up** section with what was agreed and the
result of each issue; its time and tokens are counted there, not in the migration's totals.

harmonify can't give the AI a video yet (add screenshots instead), and it can't supply a service key the app needs
at build time; only a test account.

### Automatically

When a migration has finished with features that differ, weren't checked or weren't tried, the AI can work through
them by itself: choose **Automatically** when harmonify asks, or press **Ctrl+F** in the issue list
(`harmonify chat MyApp_20261117-093000`). It asks first, because that can take a while.

On a migration that hasn't finished yet (stopped, or waiting for your usage limit or your phone), `harmonify chat`
first asks what you want. **Continue the migration** (recommended) goes on where it stopped and works on every
feature as usual; run `harmonify chat` once it has finished. **Fix the open features now** does what is described
below straight away.

The automatic run works only on the open features and leaves the ones that work as they are:

1. On a migration made by an older harmonify, it first reads again why some features were blocked, in a short AI
   session without the phones, so each waits for what it really needs.
2. It names the features only you can unblock. For those behind a login it asks for a test account, if the
   migration has none. For those that wait for a service or capability to be set up in AppGallery Connect, it asks
   whether that is done now, and checks them again only on a yes.
3. Features that run only in the release build, or wait for a key or an ID only you have, stay as they are, as
   harmonify can't check them yet.
4. If harmonify built your original app, it builds it again from your project (or the zip you started from), as it
   was deleted when the migration finished. If the project has moved, is gone, or has changed since the migration
   started, the fix run compares with the source code only and says so.
5. The AI works on the open features.
6. Before it ends, the AI checks the main features that worked again (on both phones, or on the HarmonyOS phone when
   the original app couldn't be built), so a fix that broke one is caught.
7. The report lists what the fix run fixed, what is still open, what it left as it was, and anything that worked
   before and changed.

Your project stays in `<App>-HarmonyOS` while it runs and gets the changes at the end, as when you work with the
AI yourself.

To fix with another AI than the migration ran on, add `--ai`, for example when your Claude usage limit has run out:

```sh
harmonify chat MyApp_20261117-093000 --ai gpt
```

- If you haven't agreed yet to send the code to that AI's provider, harmonify asks first.
- If you let the AI read your project's service settings files, it asks that again for the new provider. With No,
  the migration stays on its AI.
- The live screen says the AI changed.
- The fix run, and every run of that migration after it, use that AI and its settings. The report counts each
  round's usage from that round's own AI.

`--ai` works on any continue too: for example `harmonify migrate MyApp_20261117-093000 --ai gpt`
continues a run that stopped on your Claude usage limit.

`harmonify chat` refuses when the finished `<App>-HarmonyOS` folder holds files the AI may not see (key stores,
`.env` files, properties files holding passwords or tokens and the like; move them out first), and while the
previous finish is still pending.

## The report

`MIGRATION-REPORT.html` is at the top of the migration folder. Open it in any browser. It is in the language
harmonify had when the migration started, and so is everything the AI writes to you (feature names, reasons, what it
needs from you), on harmonify's screens too: changing the language later doesn't change an existing migration. The
migrated app itself is never translated.

At the top are up to four numbers, each a share of all the features found in your app:

- **Migrated:** features that work on the phone or differ there, plus those the source code check found in the
  migrated code.
- **Match the original:** features that work on the phone, plus those the source code check says match.
- **Seen working on the phone:** features that work on the phone.
- **Not migrated:** features the source code check found missing from the migrated code, each named in the feature
  list. Shown only when the check could answer that.

Each feature counts once: the phone's result first, then the source code check's. The source code check is the AI
reading the code, not a run on the phone, so it never counts in "seen working on the phone". Features neither could
check are in neither "migrated" nor "not migrated". Features the source code check found nothing to migrate for
(something only the original's system has) are left out, as duplicates are: the table counts them and the feature list names them.

A feature the AI marked on the phone as something HarmonyOS can't provide the same way (CarPlay, for example) is read
by the source code check too, and counts where the check puts it: missing, differing, matching when it was done
HarmonyOS's own way, or left out with nothing to migrate, as for a feature the phone couldn't reach. When the check
only says it matches, or gives no answer, it still counts as differing on the phone.

The table under the numbers says what wasn't checked and why, what the phone could reach, what the source code check
read, how many features were HarmonyOS limits and where they went, and how the main features did.

The feature list, main features first, groups every feature by its verdict:

| Verdict | Meaning |
|---|---|
| Works | Works like the original, checked on the phone |
| Better | Better than the original |
| HarmonyOS design | Follows HarmonyOS's own design instead of copying the original, checked on the phone; **Code only: HarmonyOS design** when the source code check found it |
| Code only: matches / differs | Couldn't be run on the phone; the source code was compared instead |
| Phone and code | Part of it works on the phone, and the source code check matched the rest |
| Not migrated | Couldn't be run on the phone, and the source code check found it missing from the migrated code |
| Nothing to migrate | The source code check found nothing in the original to migrate (for example a setting only the original's system has); left out of the numbers |
| Differs | Doesn't work like the original |
| Partly checked | Only part of it could be checked |
| Not checked | Couldn't be checked, with the reason (for example it needs a login, or the test phone lacks the hardware) |
| Built, not checked | The AI marked it as built, and the run ended before it was checked |
| Not tried | The run ended before it got there |

Open a feature to see how it compares on both systems.

The rest of the report: **What to do next**, **Needs your setup** (keys and services the app needs from you, such
as its own AppGallery settings), **How the run ended**, **Time and tokens** per round, **Source app size** (with the
original app's own colours, images, sizes, fonts and icons, and how many of them the new app uses), **Your data**
(which files were kept from the AI), and **What this report doesn't check**.

A run that stops before the migration's first round, after the AI worked on making your original app build, gets a
shorter report: the time and tokens so far, the AI's changes to your app's build, and how to continue.

## After the migration

The migrated project is in the migration folder, in `<App>-HarmonyOS`. It is an ordinary HarmonyOS project:

- **Open it in DevEco Studio** (Windows and Mac; there is no DevEco Studio for Linux) to change and build it there.
  It needs your signing files:
  - If you said yes to **Signing in DevEco Studio** in setup (or ran `harmonify config project_signing on`), they
    are already set up in the project, and it builds as it is on this computer. Your key files stay in harmonify's
    own folder, not in the project, and your signing passwords are also saved there in DevEco Studio's own format.
    Someone you send the project to adds their own signing files, and so do you after uninstalling harmonify.
  - If not, add them under **File › Project Structure › Signing Configs** (use your own copies, not harmonify's:
    harmonify deletes its copies when they are replaced or it is uninstalled).
- **Or edit it in any editor** and let harmonify build, sign and install it again:

  ```sh
  harmonify install MyApp_20261117-093000
  ```

  With several HarmonyOS phones connected, harmonify asks which one, or use `--device <serial>`.

harmonify formats the project's code before it finishes: one statement per line, the way DevEco Studio shows it.
For a migration finished with an older harmonify, run `harmonify format <name>`. It builds the app before and after
and changes only the code's layout.

Your app may need things only you can give it, such as its own AppGallery Connect settings or API keys for its
services. The report's **Needs your setup** section lists them.

The migration folder also holds screenshots, your source code and logs. Don't share it as it is; share the
`<App>-HarmonyOS` project instead, after removing any secret values the end screen warned about.

## Managing migrations

| Command | What it does |
|---|---|
| `harmonify list` | Every migration, newest first, with its state |
| `harmonify list <app>` | Only that app's migrations |
| `harmonify status` | The running migration in detail, else the list |
| `harmonify status <name>` | One migration: its AI, phones, time, features, report and how to continue it |
| `harmonify remove <name>` | Deletes a migration's folder and harmonify's records of it (asks first) |
| `harmonify cache` | What harmonify downloaded, and what uses it |
| `harmonify cache clean` | Deletes the downloads no unfinished migration uses (asks first) |

`harmonify remove` on a finished migration also deletes your migrated HarmonyOS project and any changes you made
to it. Copy the project elsewhere first if you want to keep it.

## Settings

```sh
harmonify config                    # all settings (a menu in a terminal)
harmonify config <key>              # one setting
harmonify config <key> <value>      # change it
harmonify config reset <key>        # back to the default
```

Each setting shows where its value comes from: the default, found on this computer, or set by you. Most settings
can't be changed while a migration runs. `harmonify help config` lists every setting with its values, as the table
below does.

| Setting | Values | What it is |
|---|---|---|
| `ai` | `gpt`, `claude`, `custom` | The AI that migrates your apps, through its own tool on this computer. `custom` is [your own AI service](#your-own-ai-service). |
| `gpt_login` | `subscription`, `api_key` | Which sign-in a run uses when both a subscription and an API key are there. |
| `gpt_own_skills` | `on`, `off` | Whether your own skills load in harmonify's runs. |
| `gpt_model` | a model name the AI offers | The model the AI tool uses for new migrations. |
| `gpt_effort` | `low`, `medium`, `high`, `xhigh`, `max` | How hard the model thinks. Higher is slower and uses more of your plan. |
| `gpt_fast` | `on`, `off` | Runs Codex's sessions on its fast tier: the model answers about 1.2 to 1.5 times faster, and it uses more of your plan. |
| `claude_login` | `subscription`, `api_key` | Which sign-in a run uses when both a subscription and an API key are there. |
| `claude_own_skills` | `on`, `off` | Whether your own skills load in harmonify's runs. |
| `claude_model` | a model name the AI offers | The model the AI tool uses for new migrations. |
| `claude_effort` | `low`, `medium`, `high`, `xhigh`, `max` | How hard the model thinks. Higher is slower and uses more of your plan. |
| `custom_url` | no value: it asks its questions | The address your service gives for this format. |
| `custom_format` | no value: it asks its questions | The kind of address: it decides whether Codex or Claude Code runs your service. |
| `custom_model` | no value: it asks its questions | The model the AI tool uses for new migrations. |
| `custom_effort` | no value: it asks its questions | How hard your service's model thinks, among the levels the service offers. Tested before it is saved. |
| `custom_key` | no value: it asks its questions | The key your service gave you, kept in this computer's password store. |
| `source_apps` | `android`, `ios`, `both` | Which apps you migrate on this Mac: harmonify sets up and checks only what they need. Mac only. |
| `android_device` | `phone`, `emulator` | Where the original Android app runs during a migration. |
| `ios_device` | `simulator`; no value: sets up your iPhone | Where the original iOS app runs during a migration: harmonify's own iOS Simulator, or your iPhone. Mac only. |
| `migration_phones` | `remove <serial>` | Phones you confirmed for migrations. |
| `signing_files` | no value: it asks its questions | Your certificate and key, which sign the migrated apps for your phones. |
| `profile_mode` | `shared`, `per_app` | One signing profile for all your apps, or a profile for each app. |
| `project_signing` | `on`, `off` | Adds your signing files to each finished project, so it builds and runs in DevEco Studio as it is. Your signing passwords are then also saved on this computer in DevEco Studio's own format. Your key files stay outside the project. Windows and Mac. |
| `migrations_dir` | a folder (not on Windows) | Where new migrations are saved. Can't be changed on Windows. |
| `tools_dir` | a folder (not on Windows) | Where harmonify keeps the tools it downloads. Can't be changed on Windows. |
| `harmonyos_tools_dir` | a folder | Huawei's HarmonyOS command line tools, which build the migrated app. |
| `java_home` | a folder | The Java the HarmonyOS and Android builds run on. |
| `android_sdk_dir` | a folder | The Android SDK, which builds and runs the original Android app. |
| `git_dir` | a folder | The Git for Windows whose Git Bash the AI runs its commands in. Windows only. |
| `china_servers` | `on`, `off` | Downloads from servers in China, which are faster there. |
| `proxy` | `http://host:port`, `none` | The proxy harmonify and the AI tool use to reach the internet. |
| `proxy_login` | no value: it asks its questions | The user name and password your proxy asks for. |
| `company_certificate` | a certificate file (PEM or DER) | Your company's root certificate, for a network that inspects secure connections. |
| `language` | `en`, `zh` | The language harmonify uses with you. |
| `question_timeout` | 1 to 60 (minutes), `off` | How long a question waits during a migration before harmonify takes its suggested answer. |
| `auto_download` | `on`, `off` | Downloads the tools a migration needs without asking first. |
| `fix_original_build` | `yes`, `no` | Whether the AI fixes the Android or iOS build when it fails. harmonify doesn't ask at a migration's start; with `no`, a failed build leaves the migration comparing with the source code only. |
| `keep_awake` | `on`, `off` | Keeps the computer from sleeping while a migration runs. |
| `notifications` | `on`, `off` | The terminal bell and desktop notifications during a migration. |

## All commands

Type each command after `harmonify`: `harmonify <command> [arguments]`. For example, `harmonify help migrate` shows everything about `migrate`; `harmonify migrate --help` shows the same.

| Command | What it does |
|---|---|
| `setup` | Set up harmonify on this computer |
| `migrate <folder>` | Start a new migration of the Android or iOS app in that folder |
| `migrate <name>` | Continue that migration |
| `chat <name>` | Work on a migration's open issues with the AI: one at a time, or all of them by itself ([guide](#fixing-what-is-left)) |
| `list [<app>]` | Your migrations, newest first, or only that app's |
| `status [<name>]` | One migration in detail; with no name, the running one, else the list |
| `install [<name>]` | Build a migration's HarmonyOS project again and install it on a phone |
| `format <name>` | Make the code of a migration finished with an older harmonify easier to read |
| `remove <name>` | Delete a migration: its folder and harmonify's records of it (asks first) |
| `cache` | What harmonify downloaded, and what uses it |
| `cache clean` | Delete the downloads no unfinished migration uses |
| `config` | All settings (a menu in a terminal) |
| `config <key> [<value>]` | Show one setting, or change it ([settings and their values](#settings)) |
| `config reset <key>` | Set a setting back to its default |
| `config migration_phones remove <serial>` | Forget a confirmed migration phone |
| `doctor` | Check that everything harmonify needs is in place |
| `update` | Update harmonify |
| `uninstall` | Remove harmonify's own files and settings |
| `help [<command>]` | Show help for harmonify or one command, for example `harmonify help migrate` |
| `--version` | Show the harmonify version |

| Option | Example | What it does |
|---|---|---|
| `--ai <name>` | `harmonify migrate ~/Projects/MyApp --ai gpt` | The AI this migration uses: `claude`, `gpt` or `custom` |
| `--app <file>` | `harmonify migrate ~/Projects/MyApp --app path/to/app.apk` | Run this app (an APK, `.aab`, `.apks`, `.xapk`, `.apkm`, `.ipa`, `.app` or `.xcarchive`) instead of building the app |
| `--continue` | `harmonify migrate ~/Projects/MyApp --continue` | Continue the app's unfinished migration, not a new one |
| `--into <folder>` | `harmonify migrate ~/Projects/MyApp --into ~/Projects/MyHarmonyApp` | Start from your own HarmonyOS project instead of an empty app ([more](#starting-from-your-own-harmonyos-app)) |
| `--skip-existing` | `harmonify migrate ~/Projects/MyApp --into ~/Projects/MyHarmonyApp --skip-existing` | With `--into`: don't try on the phones the features a code check finds already in your app |
| `--device <serial>` | `harmonify install MyApp_20261117-093000 --device ABC123` | The HarmonyOS phone to install on |
| `--help` or `-h` | `harmonify migrate --help` | Any command's help |

## Your code, the AI and the phones

**What the AI provider receives.** To do the migration, your AI provider (Anthropic for Claude, OpenAI for GPT, or your
own AI service) receives your app's code and test results, including screenshots and logs from the phones, as when you
use Claude Code or Codex yourself. What the provider keeps follows your account's settings and its privacy policy. The
AI can also look up documentation on the web. harmonify sends nothing before you agree, and asks again for each
provider.

**What stays on your computer.** Everything the AI runs, and every build of its code, stays in a sandbox that your
computer enforces (bubblewrap on Linux, Apple's sandbox on macOS, Windows' own on Windows; with GPT, Codex's own
sandbox for the AI's commands). Inside it, the AI:

- can't change your files outside the migration folder, or your original app;
- can't see your saved logins, passwords, SSH keys or signing files;
- can't go online (builds can still fetch the packages your app needs). On older versions of Windows, the AI's
  commands keep their internet access; everything else stays protected.

If the sandbox can't start, harmonify doesn't start the AI.

**Secrets in your project.** Key stores, private keys, environment and credential files (such as `.env`), and
service settings files (unless you allow them) are kept out of the AI's copy of your project, and secret-looking
values in `.properties`, `.xcconfig` and `Info.plist` files are replaced. harmonify lists them when the migration
starts, and the report lists them too. harmonify can't find secrets written in your code itself: they
are sent with the code, so change any you have there. Your signing files and their passwords never reach the
AI: harmonify signs and installs the app for it. Your test account is typed by harmonify, never given to the AI in
writing, though it may appear on the phones' screens.

**On the phones.** harmonify tells the AI never to send real messages, make payments or create accounts. These are
instructions to the AI, not a guarantee, which is why test phones and a test account work best.

**Your AI tool.** harmonify uses your own Claude Code or Codex with your own sign-in, or with your own AI service's key.
It doesn't change their settings or sign you out. Your MCP servers, hooks and plugins are left out of harmonify's runs.

### Your own AI service

If you have API access to another model (a cloud model service, a company gateway, or a model running on your own
computer), choose **Your own AI service** in setup or `harmonify config`. harmonify asks for:

- **The kind of address.** OpenAI Responses (harmonify then runs it with Codex) or Anthropic Messages (with Claude
  Code). A service that only offers Chat Completions can't be used: ask it for one of these two addresses.
- **The address**, the **model's name** and the **key**, if the service needs one. The key is kept in this
  computer's password store. Only harmonify and the AI tool use it, and only for this service. The AI's own commands
  never see it.

harmonify then asks for your consent to send your code to that address, and asks how hard the model should think:
the service's default, or one of the effort levels the service lists for the model. When it lists none, harmonify asks
for each level with a tiny request and offers those the service reports back. When it reports none, no level is sent
and the service's default applies, with Codex and Claude Code alike. harmonify then tests it through the AI tool at that level, with no project data: the key, a tool call and one
test picture. If the service refuses the level, choose another one or the default. A model that can't call tools, or
a service that refuses pictures, can't be used. A model that doesn't read the picture can be used only if you accept
that the app's screens won't be checked reliably against the original.

harmonify hasn't tested these models, so the result may be weaker than with Claude or GPT, and the report says so.
Billing follows your agreement with that service. A migration keeps its service and effort level; to change the
address, the model or the key, type `harmonify config custom_url`, and to change only the effort level,
`harmonify config custom_effort`. `harmonify config reset custom_key` deletes the saved key.

## Time and cost

A migration runs for hours, on its own: larger apps take longer. It uses your AI plan or API key the whole time.

- **On a subscription**, the migration counts against your plan's usage limits. When a limit is reached, harmonify
  waits for it to reset and goes on. Check that your plan's terms allow this kind of unattended use.
- **On an API key**, every migration is billed to that key by use, and harmonify sets no spending limit. The screen
  shows an estimated cost while it runs; your provider's bill is what counts. harmonify asks before each new
  migration billed to an API key.
- **On your own AI service**, that service bills you, if it charges per use. harmonify shows token counts but no
  cost, because it doesn't know the service's prices. It asks before each new migration.

The report's **Time and tokens** section shows each round's time and token use.
