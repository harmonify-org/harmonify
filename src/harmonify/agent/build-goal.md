# Make the Android debug build succeed

This folder is harmonify's copy of an Android app's project. harmonify needs its debug APK to run the
original app beside the HarmonyOS migration. The build failed. Make it succeed with as few changes as possible.

- Build only with harmonify-build build. harmonify runs Gradle for you, with the user's Gradle settings
  and repository access. Never run gradle or ./gradlew yourself: they have neither.
- A build can take many minutes. Give the command a timeout of at least 10 minutes. If it prints
  BUILD RUNNING, run harmonify-build wait until it prints BUILD OK or BUILD FAILED.
- After each build, read the errors it printed; the full output is in .harmonify/build-output.txt.
- Change as little as possible: build files first, code only where the build needs it. Keep the app's
  behaviour, its application ID, its variants and its signing setup. One exception: when the build's error says a
  signing config the debug build uses can't work because its key store or a password is missing (a key store
  not found, a password not set), point only the debug build type at Android's built-in debug signing config,
  and write that in BUILD-JOURNAL.md. A file you can't list may be kept from you, not missing: decide from the
  build's error, never from what you can see.
- Never remove, stub out or replace a dependency because it can't be downloaded. If the build says
  harmonify is asking the user (access, a licence, the network, the disk), stop.
- Some files are kept from you (key stores, credentials, service config files). They are here for the build;
  don't try to read them.
- harmonify-build files [DIR] [GLOB] lists files; harmonify-build grep REGEX [DIR...] searches them. For a
  pattern that holds a double quote ("), write it to BUILD-PATTERN.txt and run
  harmonify-build grep --file BUILD-PATTERN.txt [DIR...]: some shells drop or change a double quote inside an argument.
- Keep BUILD-JOURNAL.md short: what you tried, what failed, what is next. Each session reads it first.
- If the build can't be made to work within these rules, write this as the first line of BUILD-JOURNAL.md:
  CANNOT BUILD: <the reason in one sentence>
