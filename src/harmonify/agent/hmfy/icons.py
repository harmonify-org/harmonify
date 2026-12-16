"""Icons an app takes from its platform's own set, by name.

iOS: an SF Symbol becomes the HarmonyOS symbol that shows the same: the one of the same name where there is one
(`data/harmonyos-symbols.txt`, the names in the HarmonyOS 6.1.1 SDK's sysResource.js), or a partner under another
name (PARTNERS). One with neither is drawn as a picture on the Mac (ios.sf_symbol), or is the AI's to draw where that
isn't possible: another symbol that only sounds close shows the wrong thing.

Android: a Material icon is Apache 2.0, so the app gets Google's own picture, from
`data/material-design-icons-svg-0.14.15.tgz` (the npm package @material-design-icons/svg as published, SHA-256
ad2e66e3...46202ed; its LICENSE is inside)."""

from __future__ import annotations

import functools
import re
import tarfile
from pathlib import Path

DATA = Path(__file__).with_name("data")
MATERIAL = DATA / "material-design-icons-svg-0.14.15.tgz"
# An SF Symbol whose HarmonyOS partner has another name. Each pair was looked at on a HarmonyOS phone (API 26): names
# alone mislead (HarmonyOS's `more` is a grid of squares, `seal` a rubber stamp, `bird_ball` a shuttlecock). A partner
# shows the same thing, not something near it: a bare question mark has none (HarmonyOS's sits in a circle).
PARTNERS = {
    "gear": "gearshape", "square.and.arrow.up": "share", "globe": "worldclock", "safari": "compass_circle",
    "photo": "picture", "photo.fill": "picture_fill", "bubble.left": "message", "bubble.right": "message",
    "bubble.left.fill": "message_fill", "bubble.right.fill": "message_fill",
    "bubble.left.and.bubble.right": "message_on_message", "chart.bar": "histogram", "chart.bar.fill": "histogram_fill",
    "tray": "inbox", "tag": "label", "scissors": "cut", "pencil": "pencil_line", "mappin": "local",
    "mappin.and.ellipse": "local", "location": "location_up", "line.3.horizontal.decrease": "funnel",
    "slider.horizontal.3": "slider_horizontal_2", "arrow.triangle.2.circlepath": "arrow_2_circlepath",
    "arrow.forward": "arrow_right", "arrow.backward": "arrow_left", "arrow.uturn.backward": "undo",
    "arrow.uturn.left": "undo", "arrow.uturn.forward": "redo", "arrow.uturn.right": "redo", "storefront": "store",
    "storefront.fill": "store_fill", "zzz": "sleep",
    "cup.and.saucer": "cup", "cup.and.saucer.fill": "cup_fill", "sunrise": "sunrise_fill",
    "person.crop.circle": "person_crop_circle_fill",
    "person.3.sequence": "person_3", "square.stack.3d.up": "square_stack_3d", "doc.on.doc": "doc_text_on_doc_text",
    "doc.on.doc.fill": "doc_filled_on_doc", "document.on.document": "doc_text_on_doc_text",
}
NOT_THE_SAME = frozenset({"seal", "seal.fill"})  # SF Symbols whose name HarmonyOS has for another picture
STYLES = {"Default": "filled", "Filled": "filled", "Outlined": "outlined", "Rounded": "round", "Sharp": "sharp",
          "TwoTone": "two-tone"}
MATERIAL_USE = re.compile(r"\bIcons\.(?:AutoMirrored\.)?(Default|Filled|Outlined|Rounded|Sharp|TwoTone)\.(\w+)")
SF_USE = re.compile(r"\bsystem(?:Name|Image)\s*:\s*([^),\n]*)")  # the argument: a literal, or a choice between literals
SF_NAME = re.compile(r'"([a-z0-9]+(?:\.[a-z0-9]+)*)"')


@functools.cache
def harmony_symbols() -> frozenset[str]:
    return frozenset((DATA / "harmonyos-symbols.txt").read_text(encoding="utf-8").split())


def harmony_symbol(sf_name: str) -> str:
    """The HarmonyOS symbol for an SF Symbol's name, "" when none is known."""
    name = PARTNERS.get(sf_name, sf_name.replace(".", "_"))
    return name if name in harmony_symbols() and sf_name not in NOT_THE_SAME else ""


def sf_names(swift: str) -> set[str]:
    """The SF Symbol names a Swift file shows: the literals in a `systemName:` or `systemImage:` argument, never the
    other texts of its line (a label's own title)."""
    return {n for argument in SF_USE.findall(swift) for n in SF_NAME.findall(argument)}


def material_file(style: str, name: str) -> str:
    """Icons.Filled.ArrowBack -> package/filled/arrow_back.svg, the set's own file name."""
    snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Za-z])(?=[0-9])", "_", name.lstrip("_")).lower()
    return f"package/{STYLES[style]}/{snake}.svg"


def material_svgs(wanted: set[str]) -> dict[str, bytes]:
    """The set's pictures for these file names (material_file), in one pass over the archive."""
    out: dict[str, bytes] = {}
    if not wanted:
        return out
    with tarfile.open(MATERIAL) as tar:
        for member in tar:
            if member.name in wanted and member.isfile() and (f := tar.extractfile(member)) is not None:
                out[member.name] = f.read()
    return out
