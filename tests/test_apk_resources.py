import struct
import zipfile
from pathlib import Path

import pytest

from harmonify.agent.hmfy import resources
from harmonify.android import apk_resources

A = "{http://schemas.android.com/apk/res/android}"
# built by aapt2 8.1.4 from: colours brand #336699 (night #F0F0F0), veil #80112233, alias @color/brand, paper
# @android:color/white; dimens gap 12dp, title 20sp, pull -3dp, half 0.5dp; drawable ic_star (a vector whose first path
# fills @color/veil, evenOdd, and a group moved 2 right holding a path stroked #102030, 2 wide, round cap); a 1x1
# drawable-xxhdpi/photo.png
APK = Path(__file__).parent / "fixtures" / "resources.apk"


def test_a_built_apps_values_read_as_its_source_wrote_them():
    t = apk_resources.Table(APK)
    assert [t.colour(n) for n in ("brand", "veil", "alias", "paper", "nope")] == \
        ["#FF336699", "#80112233", "#FF336699", "#FFFFFFFF", None]
    # the night value where it differs: its own, or the one of the colour it refers to
    assert [t.colour(n, night=True) for n in ("brand", "veil", "alias")] == ["#FFF0F0F0", None, "#FFF0F0F0"]
    assert [t.size(n) for n in ("gap", "title", "pull", "half", "nope")] == ["12dp", "20sp", "-3dp", "0.5dp", None]
    name, data = t.drawable("photo")
    assert name.endswith(".png") and data.startswith(b"\x89PNG")


def test_a_built_apps_vector_reads_like_its_source_file():
    t = apk_resources.Table(APK)
    root = t.element(t.drawable("ic_star")[1])
    filled, group = list(root)
    assert (root.tag, root.get(A + "viewportWidth"), root.get(A + "width")) == ("vector", "24", "24dp")
    assert (filled.get(A + "fillColor"), filled.get(A + "fillType"), filled.get(A + "pathData")) == \
        ("#80112233", "evenOdd", "M12,2 L2,22 L22,22 z")
    assert (group.tag, group.get(A + "translateX"), group[0].get(A + "strokeLineCap"), group[0].get(A + "strokeWidth")) == \
        ("group", "2", "round", "2")
    assert b'fill="#112233"' in resources.vector_svg(root, {})  # the converter takes it as it takes a source file


@pytest.mark.parametrize("damage", [
    lambda d: d[:len(d) // 2],  # cut in half
    lambda d: d[:4] + struct.pack("<I", 1 << 30) + d[8:],  # a chunk larger than the file
    lambda d: b"",
])
def test_a_damaged_resource_table_is_refused_not_followed(tmp_path, damage):
    with zipfile.ZipFile(APK) as z:
        table = z.read("resources.arsc")
    bad = tmp_path / "bad.apk"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("resources.arsc", damage(table))
    assert apk_resources.table(bad) is None
