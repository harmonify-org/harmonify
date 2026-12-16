
## This run fixes what is left

This app was migrated before; this run finishes it. `./migrated` is that migration's app and `JOURNAL.md` its notes.
- Work on the open rows only (`hmfy features`). Rows blocked last time for a reason this setup can now get past are
  open again: `hmfy features <id>` shows their last results. Try each one again; block it again only when it still
  can't be checked here.
- Rows that are `works` or `differs: platform` are done: leave their code alone unless a fix needs it, and when it
  does, write in `JOURNAL.md` which done rows the change touches.
- When every row is closed, harmonify names in `JOURNAL.md` the rows that worked before this run to check again
  {recheck_where}. Give each its result again: `works` when it still works, else `differs: <how>`, and fix it.
