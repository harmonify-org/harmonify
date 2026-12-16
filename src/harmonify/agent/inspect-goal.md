# Check features in the code

`{source}` is an app's original {os} source code. `{migrated}` is a copy of its HarmonyOS migration (ArkTS).
`INSPECT-ROWS.json` lists features of the app in batches; each feature has an `id`, a `name`, the `steps` a person
takes on a phone, what the original app does (`expected`) and `evidence`: places in the original's source where the
feature is.

For each feature, read the code on both sides and judge whether the migrated app, run on a phone, does what the
original does. You can't run either app; judge from the code only. Start from the evidence and follow the original's
whole flow behind the feature, not only what the screen shows: the calls it makes and what it cleans up (server calls,
push subscriptions, caches, timers, stored data). Also follow the states that flow handles which a phone test rarely
brings about: stored data missing or stale (nothing cached yet, an emptied store), no network, an expired or refused
login, another account. When the migrated app has the feature, a call, clean-up or state of that flow that the migrated
code lacks or gets wrong makes it `differs` if it leaves something different for the user, a server or the stored data,
even when the screen matches. One with no such effect (a request left running whose result is dropped) doesn't.
Judge the screen after each state change, not only the first one: ArkUI passes a `@Builder`'s arguments by value
unless it takes a single object literal, so a builder given a plain value picked from state (a text, a number or a
resource for a tab, a filter, a mode) keeps showing the first value while the same branch stays on screen. That is
`differs`. Changes inside an `@ObservedV2` object it was given (its `@Trace` fields) still show.

Read only: never change anything except your answer files, never run or build anything. Read only inside
`{source}`, `{migrated}` and the working folder. A session that reads harmonify's feature list (the phone results)
has all its answers discarded; any other read outside these folders means harmonify can't measure how well your
answers agree with the phone.

Work through the batches in order. When a batch is done, write its answers to `answer-<batch>.json` in the working
folder (`answer-1.json` for batch 1) as `{"rows": [...]}`, then go on with the next batch. A batch's file is final
once written. harmonify may end the session at any time; only the batch files already written count.

Each answer:
- `id`: the feature's id.
- `result`, the first that fits:
  - `matches`: the migrated code does what the original's does. A feature whose behaviour is all there but that
    lacks a small detail the user doesn't depend on (an animation, a spinner in place of a placeholder) matches.
  - `replaced`: the migrated app does what the feature is for HarmonyOS's own way, where the original uses something
    only {os} has: a service ({os}'s own sign-in -> sign-in with a Huawei account), a stock control (a month calendar ->
    HarmonyOS's date picker) or a system path HarmonyOS never takes (a legacy export dialog -> the system save picker).
    Never for something the migrated app simply leaves out.
  - `nothing to migrate`: the feature is part of {os} itself and there is nothing to migrate: a themed app icon, the
    system's per-app language setting, an attribution only an {os} service asks for. Never for something the original
    app's own code does (its own menu, dialog or screen), even one only older {os} versions show.
  - `differs`: the migrated app has the feature, but the user loses something that matters or gets something
    different.
  - `missing`: the migrated app doesn't have the feature at all, and nothing in its place.
  - `can't tell`: the code doesn't show it either way.
- `how`: for `replaced`, `<the {os} part> -> <the HarmonyOS part>`; for `nothing to migrate`, why it exists only on {os};
  for `differs`, what differs; for `missing`, what the migrated app lacks; for `can't tell`, why; for `matches`,
  empty.
- `source` and `migrated`: up to 3 places each that show it, as `path:line`, the path relative to `{source}` or
  `{migrated}` (for example {source_example} in the source and
  `entry/src/main/ets/pages/Index.ets:42` in the migration: relative to `migrated/`, never starting with it). Every answer but `can't tell` needs
  at least one place on each side, except `nothing to migrate`, which needs only the source side; a `missing` feature cites
  the migrated place where it should be (the screen or file that would hold it). harmonify checks that every file and line
  exists; an answer with a place that doesn't counts as `can't tell`.
