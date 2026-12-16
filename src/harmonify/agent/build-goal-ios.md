# Make the iOS debug build succeed

This folder is harmonify's copy of an iOS app's Xcode project. harmonify needs its debug build for the iOS
Simulator to run the original app beside the HarmonyOS migration. The build failed. Make it succeed with as few
changes as possible.

- Build only with harmonify-build build. harmonify runs xcodebuild for you: the app's scheme, Debug, for the iOS
  Simulator, signed to run locally (no Apple Account, no team, no profile). Never run xcodebuild, swift or xcrun
  yourself.
- A build can take many minutes. Give the command a timeout of at least 10 minutes. If it prints
  BUILD RUNNING, run harmonify-build wait until it prints BUILD OK or BUILD FAILED.
- After each build, read the errors it printed (path:line:column: error: ...); the full output is in
  .harmonify/build-output.txt.
- Change as little as possible: project and build settings first, code only where the build needs it (an API
  that changed in a newer SDK, for example). Keep the app's behaviour, its bundle identifier, its schemes and its
  targets. A file you can't list may be kept from you, not missing: decide from the build's error, never from
  what you can see.
- Never run pod install, carthage or any other dependency tool, and never install one (Homebrew, gem, curl).
- Never remove, stub out or replace a dependency (a Swift package, a CocoaPod) because it can't be downloaded or
  isn't installed: write CANNOT BUILD instead. The build doesn't wait for the network: when a package can't be
  fetched, say so in BUILD-JOURNAL.md and stop. If the build says harmonify stopped it (the disk), stop.
- Some files are kept from you (certificates, provisioning profiles, credentials, service config files). They
  are here for the build; don't try to read them.
- harmonify-build files [DIR] [GLOB] lists files; harmonify-build grep REGEX [DIR...] searches them. For a
  pattern that holds a double quote ("), write it to BUILD-PATTERN.txt and run
  harmonify-build grep --file BUILD-PATTERN.txt [DIR...]: some shells drop or change a double quote inside an argument.
- Keep BUILD-JOURNAL.md short: what you tried, what failed, what is next. Each session reads it first.
- If the build can't be made to work within these rules, write this as the first line of BUILD-JOURNAL.md:
  CANNOT BUILD: <the reason in one sentence>
