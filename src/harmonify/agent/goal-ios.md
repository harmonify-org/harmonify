The iOS texts of goal.md, inventory-goal.md and inspect-goal.md: each block goes where its {name} is
(source_platform.words). goal-android.md has the same names.

<!-- look -->
- Look: where the source uses iOS's stock UI, use the HarmonyOS stock equivalent: an alert (`UIAlertController`,
  `.alert`) → `AlertDialog`, an action sheet or `.confirmationDialog` → `ActionSheet`, a switch (`UISwitch`, `Toggle`)
  → `Toggle`, a date or time picker → `DatePicker` / `TimePicker` (or their dialogs), a wheel picker → `TextPicker`,
  a segmented control → `SegmentButton`, a slider → `Slider`, a search bar (`.searchable`) → `Search`, a menu or
  context menu → `Menu` / `bindContextMenu`, a sheet → `bindSheet`, a tab bar (`UITabBarController`, `TabView`) →
  `Tabs`, a navigation bar → `Navigation`'s title bar, a list (`UITableView`, `List`) → `List`. Where the source app
  has its own design (colours, icons, shapes, sizes, fonts), match the source's design. Use the source's own strings
  (`.strings`, `.stringsdict`, `.xcstrings`), colours and images by their names (asset catalogs; `hmfy resources`; convert a PDF
  image it lists as not converted to SVG or to an equivalent). An SF Symbol (`systemName:`) has no file in the app:
  `hmfy resources` lists each with the HarmonyOS symbol that shows the same (`SymbolGlyph($r('sys.symbol.NAME'))`) or,
  where HarmonyOS has none, a picture harmonify drew of it (`Image($r('app.media.sf_NAME'))`, tinted with `fillColor`).
  Use the one it lists, never another symbol that only sounds close.

<!-- glass_where -->
where a bar, menu, sheet or dialog of the original is translucent glass (iOS 26's Liquid Glass on its stock
  parts, or glass the app draws itself)

<!-- glass_where_none -->
where a bar, menu, sheet or dialog of the original is translucent glass (iOS 26's Liquid Glass on its stock
  parts when the app's lowest iOS is 26 or newer, or glass its source draws itself: `glassEffect`, a `.glass` button
  style, `UIGlassEffect`)

<!-- behaviour -->
- Real behaviour, not stand-ins: SwiftUI views and UIKit view controllers become ArkUI pages and components, and what
  the app uses from iOS becomes HarmonyOS's own kit (not a third-party library where a kit does it): Core Data,
  SwiftData or SQLite → `relationalStore`, `UserDefaults` / `@AppStorage` → `preferences`, the Keychain → `asset`
  (Asset Store Kit), `URLSession` → `http` (Network Kit) or `rcp` (Remote Communication Kit), files → the app's files
  dir, local notifications → `notificationManager`, Face ID / Touch ID → `userAuth`, `WKWebView` → `Web`, haptics →
  `vibrator`. Data is stored the way the source stores it, sharing goes through the system share (`systemShare`), file,
  folder and photo choices through the system pickers (`picker`, `photoAccessHelper`), and so on.

<!-- debug -->
Keep the source's debug/release split. Code, pages and settings that exist only in the iOS app's Debug configuration
(`#if DEBUG`, a Debug-only build setting, a file only the Debug configuration builds) exist only in the HarmonyOS
app's debug build: guard them with `BuildProfile.DEBUG`, imported the way Huawei's guide "Obtaining Build Parameters"
gives for that module (in `entry`: `import BuildProfile from 'BuildProfile'`).

<!-- services -->
## Apple-only services

Migrate an Apple-only service (MapKit, Sign in with Apple, push notifications, StoreKit purchases, Core Location,
CloudKit, HealthKit, ...) or a cloud SDK's service (Firebase, ...) to the HarmonyOS one (Map Kit, Account Kit, Push Kit,
IAP Kit, Location Kit, Cloud Foundation Kit, Health Service Kit, ...). Put each key or ID the user must supply in
one clearly named constant, resource or config entry with a comment containing `harmonify: needs you`.

<!-- source_device -->
- `hmfy src-launch <bundle ID>`, `hmfy src-ui`, `hmfy src-screenshot screenshots/s.png`, `hmfy src-tap X Y`,
  ... do the same with the original app, installed in the iOS Simulator (an iPhone harmonify made for this run). It
  is a Debug build. `hmfy src-ui` prints each element of the screen tree with its type (`Button`, `StaticText`,
  `TextField`, `Switch`, `Cell`, ...), `text=` its value (a field's text, a switch's 0 or 1), `resource-id=` its
  accessibility identifier, `content-desc=` its accessibility label (for a label or a button, usually the text it
  shows), its flags and its bounds. Bounds are screenshot pixels, and so are the coordinates `hmfy src-tap` and the
  other `src-` gestures take: a place you read on a `hmfy src-screenshot` is the place you tap. The two devices have
  different screen sizes: compare by layout and proportion, not by pixel.
- iOS has no back key: `hmfy src-back` is refused. Go back as a user does, with the app's back button or a swipe right
  from the screen's left edge (`hmfy src-swipe 5 1200 600 1200`). On HarmonyOS the system back (`hmfy back`) must do
  what that button or swipe does on the same screen; once you have seen both, close such a row
  `hmfy verdict <id> "works: native: iOS back button -> HarmonyOS system back"`.
- A command iOS has nothing for is refused with the reason (`hmfy src-start` opens the app, or a link with
  `hmfy src-start --uri <link>`). A row only such a command could check closes as
  `blocked: tool: <that command>: <the reason it gave>` (run it first).
- The original went back to the home screen: `hmfy src-log` shows its crash in this Simulator (the reason and its own
  code's place; iOS writes it up to 20 s after the crash). A crash in its own code: name that file and line in the
  row's result.
- `hmfy src-setting location <lat>,<lon>` puts the Simulator at a place; `hmfy src-setting location route <lat>,<lon>
  <lat>,<lon>... [--speed M]` moves it along a route at M metres a second (default 1.4, walking);
  `hmfy src-setting location off` clears it. `hmfy src-push <file.json>` sends the original a push notification
  (the file under `screenshots/`: `{"aps": {"alert": {"title": "...", "body": "..."}}}`, the payload its push code
  reads); allow its notifications first, as a user does. Try these before you block a row for what the Simulator
  lacks.
- When WebDriverAgent doesn't answer, a command says so. A row you then block as `blocked: tool: <that command>`
  stays open until a later round, which may find WebDriverAgent started again (`hmfy verdict` says so): run that
  command again in that round, then give the row the result it shows.

<!-- source_device_none -->
- This run has no original app: it couldn't be built or installed, so every `hmfy src-` command is refused, and that
  refusal is never a reason to block a row. Check each row on the HarmonyOS phone against the original's source code
  instead: `hmfy features <id>` shows the row's steps, what the original does (`expected`) and where in `./source`
  (`evidence`); read that code, run the steps on the HarmonyOS phone, and give `works` when the phone does what the
  source says, else `differs: <how>`. Where this goal says both phones or both screens, it means the HarmonyOS phone
  and the source code. Block a row only when it can't be checked on the HarmonyOS phone either. A rule in this
  goal that blocks a row for what the iOS Simulator lacks doesn't apply here: check that row on the HarmonyOS phone.

<!-- compare -->
run the same steps in the
   original app in the iOS Simulator

<!-- compare_none -->
read in `./source` what the
   original app does in the same steps

<!-- draghold -->
- `hmfy draghold X1 Y1 X2 Y2 [HOLD_MS]` checks that a list scrolls on its own while an item is dragged past its edge.
  It can't hold the item still: it long-presses, then moves the item to X2 Y2 slowly over HOLD_MS, and the list
  scrolls while the item is near its edge. So start it near the edge: an item far from it, first `hmfy drag` it to a
  row next to the edge, then `hmfy draghold` from there to just past the edge. On the original,
  `hmfy src-draghold X1 Y1 X2 Y2 [HOLD_MS]` long-presses the item, drags it to X2 Y2 and holds it there (default
  3000 ms). Look at the screen before and after.

<!-- better -->
  - `works: better: <what the iOS side lacks>`: HarmonyOS does what the feature should, and the original falls
    short in the iOS Simulator: its iOS version lacks something the feature needs, or the original itself gets it
    wrong (name the file and line). It counts as working. Never use it for a difference HarmonyOS makes
    (`differs: platform: <why>`) or for something you haven't built yet.

<!-- native -->
  - `"works: native: <iOS stock part> -> <HarmonyOS stock part>"`, always in quotes (`>` is a shell redirect), e.g.
    `hmfy verdict L003 "works: native: iOS alert -> HarmonyOS AlertDialog"`: the original uses one of iOS's own stock
    parts (the launch screen, a stock alert or action sheet, a system picker, the back button and its edge swipe), and
    the migration uses HarmonyOS's own stock equivalent on purpose. It counts as working. It needs a `hmfy screenshot`
    and a `hmfy src-screenshot` since the last install or verdict, and the original app in the iOS Simulator: without
    it, give `works` or `differs`. A screen the app designed itself is never `native`: it must look like the original.
    Behaviour with no stock part involved is plain `works`. Not for something HarmonyOS can't provide the same way.

<!-- phone_settings -->
- On the phones: no uninstalling other apps. You may change a phone setting when a check
  needs it (the language, dark mode, font size, animations, a permission, ...): on HarmonyOS in the Settings
  app (`hmfy open-app`); in the iOS Simulator with `hmfy src-setting`, which changes dark mode, the language, the location (Tools) and the
  app's permissions only: `hmfy src-setting night on|off`, `hmfy src-setting locale <tag>` (it restarts the app) and
  `hmfy src-setting permission <service> grant|revoke`, the services `calendar`, `contacts`, `contacts-limited`,
  `location`, `location-always`, `photos`, `photos-add`, `media-library`, `microphone`, `motion`, `reminders` and
  `siri`; else in its Settings app (`hmfy src-launch com.apple.Preferences`). harmonify deletes the iOS Simulator when
  the run ends, but set a setting back after its check, as below. The iOS Simulator uses this computer's network: close a row
  that needs Wi-Fi or mobile data off `hmfy verdict <id> "blocked: phone: no network switch in the iOS Simulator"`.

<!-- slow_motion -->
  The iOS Simulator's animations can't be slowed down: film the original's with a burst
  (`hmfy src-gestures --burst ...`, see Tools).

<!-- rotate_source -->
The original can't be turned yet: judge that side
  from its source code (the orientations its Info.plist allows); the row is not blocked for that.

<!-- placeholder -->
`text`

<!-- get_folder -->
`phone-files/ios/`

<!-- backup -->
the iCloud backup of its files, and the files it keeps out of it

<!-- id_name -->
bundle ID

<!-- on_device -->
in the iOS Simulator

<!-- os -->
iOS

<!-- list_read -->
Read everything in the source that affects what a user sees or does: screens, their Swift or Objective-C code,
storyboards and XIBs, SwiftUI views, table and collection view cells, touch and gesture handling, menus, alerts and
sheets, settings (`UserDefaults`, `@AppStorage`, a Settings bundle), animation and transition code, asset catalogs,
colours and fonts, texts and their translations, Info.plist (how the app opens from outside: URL schemes, document
types, what it shares), data storage, files, backup and import, first-launch and version-update code.

<!-- per_app_language -->
only if the app ships more than one language (iOS shows that setting for such an app)

<!-- back_rule -->

- going back: iOS has no back key, so a row for it names the app's back button or its swipe right from the screen's
  left edge, and what that does (on HarmonyOS the system back must do the same);

<!-- source_example -->
`Weather/Views/ContentView.swift:42`

<!-- src_keys -->
`hmfy src-key` (home, enter,
  tab and backspace only), `hmfy src-stop-app` and `hmfy src-start` do the same on the original.
- `hmfy open-uri 'URI'` opens a link as a user's tap does: the phone picks the app. Use it, not `hmfy start --uri`,
  for "a link opens the app", then look at the screen; on the original, `hmfy src-start --uri 'URI'` opens one of the
  app's own link schemes through the iOS Simulator. In the URI write `'` as `%27`, `"` as `%22`, a space as `%20`.
  Success can mean only that a choose-an-app dialog opened: pick the app, with "Just once" if it asks, never "Always".
  A link may open another app: look, never call, send or buy. An http(s) link the original opens only as a universal
  link: `hmfy verdict <id> "blocked: other: the iOS Simulator opens it in Safari"`.

<!-- src_burst -->
`hmfy src-screenshot --burst screenshots/s
  launch <bundle ID>` (or one gesture, but not back) does the same on the original.

<!-- src_gestures -->
  `hmfy src-gestures --burst screenshots/sg "..."` does the same on the original (no back step: iOS has no back
  key).

<!-- reader -->
on iOS `hmfy src-ui` shows a
  label as `content-desc` and a value as `text`: VoiceOver reads the label, then the value.

<!-- launcher_code -->
code of the app's first screen

<!-- launcher_screen -->
app's first screen's

<!-- launcher_name -->
app name

<!-- src_fingers -->
 In the iOS Simulator:
  `hmfy src-gestures "fingers ..."`.

<!-- src_mkdir -->
 On the original, test files go in the iOS Simulator's On My iPhone, where the app's
  file picker and the Files app find them. The iOS Simulator has no `hmfy src-mkdir` yet (`hmfy src-put-file` makes
  its folders), and it has no `hmfy src-rm-file` yet.

<!-- strings_syntax -->
