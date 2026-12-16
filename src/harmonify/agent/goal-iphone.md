
## The original runs on the user's own iPhone

In this run the original app runs on an iPhone plugged into this computer, not in an iOS Simulator.
Where the text above says the iOS Simulator, it means this iPhone, except for what follows.

- Use only the original app: never open Settings or another app, and never tap
  outside the original (the home screen, notifications, Control Center). `hmfy src-launch` starts only the original.
- `hmfy src-setting night on|off` and `hmfy src-setting locale <tag>` work as above; the language is the app's own,
  the phone's stays. harmonify sets dark mode back at the run's end.
- `hmfy src-setting permission <service> grant|revoke` can only reset the app's answer here: iOS ends the app and
  asks again the next time the app needs it. Start the app, reach that point, and answer iOS's question in
  `hmfy src-ui` ("Allow" or "Don't Allow"). The services: `calendar`, `camera`, `contacts`, `contacts-limited`,
  `location`, `location-always`, `media-library`, `microphone`, `photos`, `photos-add`, `reminders`.
- `hmfy src-log`, `hmfy src-setting location` and `hmfy src-push` are the Simulator's only: on the iPhone they are
  refused, and a row only one of them could check closes as the text above says for a refused command.
- `hmfy src-trigger-work` lists the original's background tasks; `hmfy src-trigger-work TASK_ID` starts the app
  again and has iOS run one now.
- Test files go in the app's own folder, shown as On My iPhone > the app's name in Files and in the app's picker.
- Your developer team signed the original, so it runs without push notifications, iCloud and its extensions (share,
  widgets, ...). Close a row that needs one of them
  `hmfy verdict <id> "blocked: phone: <what> isn't available on the iPhone for this run"`.
- The iPhone uses its own network: close a row that needs Wi-Fi or mobile data off
  `hmfy verdict <id> "blocked: phone: no network switch on the iPhone"`.
- harmonify deletes the original, its data and what it saved in the keychain when the run ends; `hmfy src-fresh`
  does the same and installs it again (a first start).
