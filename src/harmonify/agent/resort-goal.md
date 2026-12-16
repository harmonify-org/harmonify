# Sort blocked reasons again

`RESORT-ROWS.json` holds why features of an app's migration to HarmonyOS couldn't be checked, as an earlier version
of the migration wrote it. Back then one category, `account`, held a login, a key or an ID, and also things that
reach real people, need setup in AppGallery Connect or wait for someone's server. Give each reason today's category:

- `account: login`: a login only the user can give (an account, a password, a sign-in).
- `account: key: <name>`: a key or an ID only the user has, named as the reason or the code names it, never its value,
  e.g. `account: key: MAPS_API_KEY`.
- `real`: checking it would reach real people or cost money: an SMS code, an order, a payment, a real message.
- `agc: <service>`: a service or capability the user must switch on, set up or apply for in AppGallery Connect,
  named as Huawei does, e.g. `agc: Push Kit`.
- `backend: <server>`: a server only the original app's developer has or can change, e.g. `backend: purchase server`.
- `other`: none of these, or nothing is missing any more.

A name is at most 60 characters and has no `: ` in it. `******` is a hidden value: keep it as it is.

Don't read other files or run commands: everything you need is in `RESORT-ROWS.json`. Write `answer.json` in the
working folder, UTF-8: `{"reasons": [{"id": "r1", "sort": "account: login"}, ...]}`, one entry for each reason,
with its `id`. Write only the category and its name: harmonify keeps the reason's own words.
