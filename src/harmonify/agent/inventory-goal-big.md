## A big app

This app has more places than fit 3 to a row: its list would need more rows than one pass keeps. Here a row may
carry up to {per_row} anchor ids in all (shared ones count too), still of one screen plus shared ones, and each
screen in `ANCHORS.txt` says about how many rows it gets. Follow those counts: put the places a person checks
together on that screen into one row (for example "move each of the six size sliders: the preview follows each"),
naming every part in `steps` and `expected`; such a row may take longer than three minutes. A pass keeps at most
{max_rows} rows: an answer with more is refused whole.

