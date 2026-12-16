
## This run finishes the migration in an app that already exists

`./migrated` is not a starter page: it is the user's own HarmonyOS app, and it already does part of what the {os} app
does. This run finishes the migration in it: everything the {os} app has that it doesn't have yet or has differently,
to the same standard as the goal above. That it is partly done lowers nothing. Where this section and the text above disagree, this section wins.
- Keep their code. Follow its structure, naming, state management and navigation as they are: the "V2 only" and
  `Navigation` rules above are for code in a project that has neither yet, so never convert what is there. Change an
  existing file only as far as a feature needs it, and don't reformat, rename, move or delete what works.
- Keep the app's name, version, SDK versions, dependencies and build files as they are (step 1's name and version are
  theirs already).{bundle}
- Start with `hmfy build`, install the app and learn it: what it does and how it is built. Write that in `JOURNAL.md`.
- Rows closed `blocked: existing`, if any, are harmonify's: its code check found them in the app as you got it. Don't try
  them on the phones and leave their code alone, unless another row's fix needs it.
- Any other row the app already handles: check it on the phone against the original like any other row. When it works
  without a change of yours, close it with `hmfy verdict <id> "works: existing: <what you checked>"`. When it is
  there but differs from the original, fix it in their code. When it is missing, build it.
- When `hmfy build` fails on a line of their code that needs a newer API, put the version check it names around that
  line and change nothing else there; write each such line in `JOURNAL.md`.
- What the HarmonyOS app has and the {os} app doesn't: leave it alone.{left_out}
