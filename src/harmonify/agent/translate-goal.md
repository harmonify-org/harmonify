# Translate the report's texts

`TRANSLATE-TEXTS.json` holds texts from the report of an app's migration to HarmonyOS: feature names, what a feature
does, and notes on how the HarmonyOS app compares with the original. The app's owner reads the report in Simplified
Chinese. Translate each text (`en`) into Simplified Chinese.

- Keep as written: names in code, file paths, commands, class and API names, the app's and products' names, numbers,
  and the app's own on-screen words in quotes. Keep `backticks`, `**` marks and line breaks where they are.
- Translate only. Don't add, explain, shorten or correct anything, even a text that looks wrong. `******` is a hidden
  value: keep it as it is.
- Don't read other files or run commands: everything you need is in `TRANSLATE-TEXTS.json`.

The texts come in batches. Translate them batch by batch, in order, and write each batch's answer as soon as it is done:
`answer-<batch>.json` in the working folder, UTF-8: `{"texts": [{"id": "t1", "zh": "..."}, ...]}`, one entry for
each text of that batch, with its `id`.
