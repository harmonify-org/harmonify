The Android texts of goal.md, inventory-goal.md and inspect-goal.md: each block goes where its {name} is (source_platform.words).

<!-- look -->
- Look: where the source uses the platform's stock UI (stock dialogs, pickers, switches,
  menus), use the HarmonyOS stock equivalent. Where the source app has its own design
  (colours, icons, shapes, sizes, fonts), match the source's design. Use the source's own
  strings, colours, sizes and drawables by their names (`hmfy resources`; convert a drawable it lists as not
  converted to SVG or to an equivalent).

<!-- glass_where -->
where the original draws a bar, menu, sheet or dialog as translucent glass itself (Android's stock parts have
  none)

<!-- glass_where_none -->
where the source draws a bar, menu, sheet or dialog as translucent glass itself (Android's stock parts have
  none)

<!-- behaviour -->
- Real behaviour, not stand-ins: data stored the way the source stores it (Room/SQLite →
  `relationalStore`, SharedPreferences/DataStore → `preferences`, files → the app's files dir),
  sharing via the system share, file and folder choices via the system pickers, and so on.

<!-- debug -->
Keep the source's debug/release split. Code, pages and settings that exist only in the Android app's debug build
(the `debug` build type, `src/debug/`, `debugImplementation`, `if (BuildConfig.DEBUG)`) exist only in the HarmonyOS
app's debug build: guard them with `BuildProfile.DEBUG`, imported the way Huawei's guide "Obtaining Build Parameters"
gives for that module (in `entry`: `import BuildProfile from 'BuildProfile'`).

<!-- services -->
## Google-only services

Migrate a Google-only service (Maps, Firebase, Google sign-in, push, Play billing, Play services location, ...) to the
HarmonyOS one (Map Kit, Push Kit, Account Kit, IAP Kit, Location Kit, ...). Put each key or ID the user must supply in
one clearly named constant, resource or config entry with a comment containing `harmonify: needs you`.

<!-- source_device -->
- `hmfy src-launch <package>`, `hmfy src-ui`, `hmfy src-screenshot screenshots/s.png`, `hmfy src-tap X Y`,
  ... do the same with the original app, installed on an Android device (an emulator or a
  phone; `hmfy src-device` says which). It is a debug build: its package name may carry a
  suffix such as `.debug`. The two devices have
  different screen sizes: compare by layout and proportion, not by pixel.
  `hmfy src-trigger-work` lists the original's scheduled jobs; `hmfy src-trigger-work JOB_ID` runs one now.

<!-- source_device_none -->
- This run has no original app: it couldn't be built or installed, so every `hmfy src-` command is refused, and that
  refusal is never a reason to block a row. Check each row on the HarmonyOS phone against the original's source code
  instead: `hmfy features <id>` shows the row's steps, what the original does (`expected`) and where in `./source`
  (`evidence`); read that code, run the steps on the HarmonyOS phone, and give `works` when the phone does what the
  source says, else `differs: <how>`. Where this goal says both phones or both screens, it means the HarmonyOS phone
  and the source code. Block a row only when it can't be checked on the HarmonyOS phone either.

<!-- compare -->
run the same steps in the
   original app on the Android device

<!-- compare_none -->
read in `./source` what the
   original app does in the same steps

<!-- draghold -->
- `hmfy src-draghold X1 Y1 X2 Y2 [HOLD_MS]` long-presses an item on the Android device, drags it to X2 Y2 and holds
  it there (default 3000 ms): drag to just past a list's edge to check that the list scrolls on its own. Look at the
  screen before and after. On HarmonyOS, `hmfy draghold X1 Y1 X2 Y2 [HOLD_MS]` can't hold the item still: it
  long-presses, then moves the item to X2 Y2 slowly over HOLD_MS, and the list scrolls while the item is near its
  edge. So start it near the edge: an item far from it, first `hmfy drag` it to a row next to the edge, then
  `hmfy draghold` from there to just past the edge.

<!-- better -->
  - `works: better: <what the Android side lacks>`: HarmonyOS does what the feature should, and the original falls
    short on the Android device: its Android version lacks something the feature needs, or the original itself gets it
    wrong (name the file and line). It counts as working. Never use it for a difference HarmonyOS makes
    (`differs: platform: <why>`) or for something you haven't built yet.

<!-- native -->
  - `"works: native: <Android stock part> -> <HarmonyOS stock part>"`, always in quotes (`>` is a shell redirect), e.g.
    `hmfy verdict L003 "works: native: Android AlertDialog -> HarmonyOS AlertDialog"`: the original uses one of
    Android's own stock parts (the system splash, a stock dialog or sheet, a system picker), and the migration uses
    HarmonyOS's own stock equivalent on purpose. It counts as working. It needs a `hmfy screenshot` and a
    `hmfy src-screenshot` since the last install or verdict, and the original app on the Android device: without it,
    give `works` or `differs`. A screen the app designed itself is never `native`: it must look like the original.
    Behaviour with no stock part involved is plain `works`. Not for something HarmonyOS can't provide the same way.

<!-- phone_settings -->
- On the phones: no `monkey`, no uninstalling other apps. You may change a phone setting when a check
  needs it (the language, dark mode, font size, animations, a permission, ...): on HarmonyOS in the Settings
  app (`hmfy open-app`); on Android with `hmfy src-setting` (`hmfy src-settings TEXT` finds the key; harmonify
  also sets these back when the run ends), else in its Settings app (`hmfy src-launch com.android.settings`).
  On Android, Wi-Fi and mobile data on or off: `hmfy src-setting wifi on|off`, `hmfy src-setting data on|off`.

<!-- slow_motion -->
  To watch an animation slowly on Android: `hmfy src-setting global animator_duration_scale 5` (harmonify sets it
  back when the run ends; set it back to 1 after the check).

<!-- rotate_source -->
The original: `hmfy src-setting system accelerometer_rotation 0`, then
  `hmfy src-setting system user_rotation 1` (or `3`; `0` upright). harmonify sets both back when the run ends.

<!-- placeholder -->
`text` (View) or as a `TextView` inside it (Compose)

<!-- get_folder -->
`phone-files/android/`

<!-- backup -->
Android's backup rules

<!-- id_name -->
package name

<!-- on_device -->
on the Android device

<!-- os -->
Android

<!-- list_read -->
Read everything in the source that affects what a user sees or does: screens, their code and layouts, adapters and
list items, touch and gesture handling, menus, dialogs, settings and preferences, animation and transition code and
resources, styles and themes, texts and their translations, the manifest or app description (how the app opens from
outside, what it shares), data storage, files, backup and import, first-launch and version-update code.

<!-- per_app_language -->
only if the app declares its languages (a build file's `generateLocaleConfig = true` does too)

<!-- back_rule -->

<!-- source_example -->
`app/src/main/java/com/example/MainActivity.kt:42`

<!-- src_keys -->
`hmfy src-key`,
  `hmfy src-stop-app` and `hmfy src-start` do the same on the original.
- `hmfy open-uri 'URI'` opens a link as a user's tap does: the phone picks the app (`hmfy src-open-uri 'URI'` on the
  Android device). Use them, not `hmfy start --uri`, for "a link opens the app", then look at the screen. In the URI
  write `'` as `%27`, `"` as `%22`, a space as `%20`. Success can mean only that a choose-an-app dialog opened: pick
  the app, with "Just once" if it asks, never "Always". A link may open another app: look, never call, send or buy.
  A link the original opens only once its domain is verified (App Links): `hmfy verdict <id> "blocked: other: this build isn't the one the domain trusts"`.

<!-- src_burst -->
`hmfy src-screenshot --burst screenshots/s
  launch <package>` (or one gesture) does the same on the original.

<!-- src_gestures -->
  `hmfy src-gestures --burst screenshots/sg "..."` does the same on the original.

<!-- reader -->
on Android `hmfy src-ui` shows a
  label as `content-desc`, else the screen reader reads the `text`.

<!-- launcher_code -->
launcher code

<!-- launcher_screen -->
launcher screen's

<!-- launcher_name -->
launcher name

<!-- src_fingers -->
 On harmonify's Android emulator:
  `hmfy src-gestures "fingers ..."`. On another Android device: judge that side from its source code; the row is not
  blocked for that.

<!-- src_mkdir -->
 `hmfy src-mkdir`, `hmfy src-rm-file`: on the Android device.

<!-- strings_syntax -->
, Android's own syntax left in a text that the app
  would show (`\?`, `\'`, `\n`, `\u00A0`, quotes around it, a line break from the XML file's wrapping), and markup
  tags left in a text (`<b>`, `<a href>`, `<xliff:g>`; Android drops the tag or applies it as a style or link): keep
  the words, apply any style or link in code
