import hashlib
import json
import os
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from harmonify.agent.hmfy import resources as r

MEDIA = "entry/src/main/resources/base/media"
BASE = "entry/src/main/resources/base/element"
DARK = "entry/src/main/resources/dark/element"


def _write(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _values(root: Path, rel: str, kind: str) -> dict[str, str]:
    return {e["name"]: e["value"] for e in json.loads((root / rel).read_text(encoding="utf-8"))[kind]}


def _android(tmp_path: Path) -> tuple[Path, Path]:
    src, mig = tmp_path / "source", tmp_path / "migrated"
    res = "app/src/main/res"
    _write(src, f"{res}/values/colors.xml", """<resources>
        <color name="brand">#369</color><color name="veil">#8123</color><color name="ink">#102030</color>
        <color name="glass">#80102030</color><color name="accent">@color/brand</color>
        <color name="brand_primary">#FF0000</color><color name="never_used">#000000</color></resources>""")
    _write(src, f"{res}/values-night/colors.xml",
           '<resources><color name="ink">#F0F0F0</color><color name="brand">#012</color></resources>')
    _write(src, f"{res}/values/dimens.xml", '<resources><dimen name="gap">12dp</dimen><dimen name="title">20sp</dimen></resources>')
    _write(src, f"{res}/drawable/ic_star.xml", """<vector xmlns:android="http://schemas.android.com/apk/res/android"
        android:width="24dp" android:height="24dp" android:viewportWidth="24" android:viewportHeight="24">
        <path android:fillColor="#80FF0000" android:pathData="M12,2 L2,22 L22,22 z"/>
        <path android:strokeColor="@color/ink" android:strokeWidth="2" android:pathData="M0,0 L24,24"/></vector>""")
    for folder, data in (("drawable-xxhdpi", b"\x89PNG\r\n\x1a\nxx"), ("drawable-night-xxhdpi", b"\x89PNG night"),
                         ("drawable-de-xxxhdpi", b"\x89PNG German, and denser")):
        (src / res / folder).mkdir(parents=True)
        (src / res / folder / "photo.png").write_bytes(data)
    _write(src, "app/src/main/java/Main.kt", """val a = R.color.brand; val b = R.color.veil; val c = R.color.ink
        val d = R.color.glass; val e = R.color.accent; val f = R.color.brand_primary
        val g = R.drawable.ic_star; val h = R.drawable.photo; val i = R.dimen.gap; val j = R.dimen.title""")
    _write(mig, f"{BASE}/color.json", json.dumps({"color": [{"name": "brand_primary", "value": "#1B6EF3"}]}))
    _write(mig, f"{BASE}/float.json", json.dumps({"float": [{"name": "body_size", "value": "16fp"}]}))
    _write(mig, "entry/src/main/ets/pages/Index.ets", "struct Index {}")
    return src, mig


def test_android_resources_become_harmonyos_ones(tmp_path):
    src, mig = _android(tmp_path)
    r.pack(src, mig, r.Scope(), fresh=True)
    # Android's four colour forms (#RGB, #ARGB, #RRGGBB, #AARRGGBB) as HarmonyOS's #AARRGGBB; a reference resolved
    colours = _values(mig, f"{BASE}/color.json", "color")
    assert {k: colours[k] for k in ("brand", "veil", "ink", "glass", "accent")} == {
        "brand": "#FF336699", "veil": "#88112233", "ink": "#FF102030", "glass": "#80102030", "accent": "#FF336699"}
    assert colours["brand_primary"] == "#FFFF0000"  # in a new project the source's value, not the template's of that name
    # the night value under the same name; a reference has its target's
    assert _values(mig, f"{DARK}/color.json", "color") == {"ink": "#FFF0F0F0", "brand": "#FF001122", "accent": "#FF001122"}
    assert _values(mig, f"{BASE}/float.json", "float") == {"body_size": "16fp", "gap": "12vp", "title": "20fp"}
    # the plain folder's picture, its night one beside it; a language's or a screen size's is no one's default
    assert (mig / MEDIA / "photo.png").read_bytes() == b"\x89PNG\r\n\x1a\nxx"
    assert (mig / "entry/src/main/resources/dark/media/photo.png").read_bytes() == b"\x89PNG night"
    svg = ET.fromstring((mig / MEDIA / "ic_star.svg").read_text(encoding="utf-8"))
    ns = "{http://www.w3.org/2000/svg}"
    assert svg.get("viewBox") == "0 0 24 24"
    filled, stroked = svg.findall(f"{ns}path")
    assert (filled.get("fill"), float(filled.get("fill-opacity")), filled.get("d")) == \
        ("#FF0000", pytest.approx(128 / 255, abs=0.01), "M12,2 L2,22 L22,22 z")
    assert (stroked.get("fill"), stroked.get("stroke"), stroked.get("stroke-width")) == ("none", "#102030", "2")
    # its stroke is @color/ink, which has a night value: the dark picture carries it
    night = ET.fromstring((mig / "entry/src/main/resources/dark/media/ic_star.svg").read_text(encoding="utf-8"))
    assert [p.get("stroke") for p in night.findall(f"{ns}path")] == [None, "#F0F0F0"]


def test_the_list_holds_what_the_source_uses_until_the_app_uses_it(tmp_path):
    src, mig = _android(tmp_path)
    r.pack(src, mig, r.Scope(), fresh=True)
    names = lambda closed=None: {(x.kind, x.name) for x in r.open_lines(src, mig, r.Scope(), closed or {})}  # noqa: E731
    assert ("colour", "never_used") not in names()  # the source itself never uses it
    assert {("colour", "brand"), ("image", "ic_star"), ("size", "gap")} <= names()
    _write(mig, "entry/src/main/ets/pages/Index.ets", "// later: $r('app.color.brand')\n/* Image($r('app.media.ic_star')) */")
    _write(mig, f"{BASE}/string.json", json.dumps({"string": [{"name": "hint", "value": "edit app.color.brand, $media:ic_star"}]}))
    assert {("colour", "brand"), ("image", "ic_star")} <= names()  # a comment uses nothing, nor do a text's words
    _write(mig, "entry/src/main/ets/pages/Index.ets", """Text("use $r('app.color.brand') for the brand"); Text(`or $r('app.media.ic_star') \\${$r('app.media.ic_star')}`)""")
    deep = '{"float": ' + "[" * 50000 + "]" * 50000 + "}"  # nested past any reader's limit: read as no use, not a stop
    _write(mig, "entry/src/main/resources/rawfile/deep.json", deep)
    sizes = (mig / f"{BASE}/float.json").read_text(encoding="utf-8")
    _write(mig, f"{BASE}/float.json", deep)
    assert ("size", "gap") in names()
    _write(mig, f"{BASE}/float.json", sizes)
    _write(mig, "entry/src/main/module.json5", """{ "$media:ic_star": 1 }""")
    assert {("colour", "brand"), ("image", "ic_star")} <= names()  # nor a call shown as a text, nor a reference as a key
    _write(mig, "entry/src/main/ets/pages/Index.ets",
           "Text('x').fontColor($r('app.color.brand')); Text(`${precise ? wide({ px: $r('app.float.gap') }) : `${fallback} vp`} wide`); "
           "Image($r(/* the star */ 'app.media.ic_star'))")
    _write(mig, "entry/src/main/module.json5", "{ module: { abilities: [{ icon: '$media:photo' }] } }  // the app's own, as JSON5")
    assert not {("colour", "brand"), ("image", "ic_star"), ("size", "gap"), ("image", "photo")} & names()
    assert ("colour", "veil") in names() and ("colour", "veil") not in names({"colour/veil": "the screen it tints is gone"})
    # one mapped to another name is settled only while the code still uses that name
    assert ("colour", "veil") not in names({"colour/veil": "used as app.color.brand"})
    assert ("colour", "veil") in names({"colour/veil": "used as app.color.gone"})


def test_ios_colour_sets_keep_their_dark_value(tmp_path):
    src, mig = tmp_path / "source", tmp_path / "migrated"
    (src / "App.xcodeproj").mkdir(parents=True)
    colour = lambda red, green, blue, **more: {"idiom": "universal", **more, "color": {  # noqa: E731
        "color-space": "srgb", "components": {"red": red, "green": green, "blue": blue, "alpha": "1.000"}}}
    dark = {"appearances": [{"appearance": "luminosity", "value": "dark"}]}
    _write(src, "App/Assets.xcassets/Brand Tint.colorset/Contents.json",
           json.dumps({"colors": [colour("0x10", "0x20", "0x30"), colour("1.000", "0.502", "0.000", **dark)]}))
    _write(src, "App/Assets.xcassets/Plain.colorset/Contents.json", json.dumps({"colors": [colour("255", "0", "128")]}))
    _write(src, "App/View.swift", 'let a = Color("Brand Tint"); let b = UIColor(named: "Plain")')
    _write(mig, "entry/src/main/ets/pages/Index.ets", "struct Index {}")
    r.pack(src, mig, r.Scope(True))
    assert _values(mig, f"{BASE}/color.json", "color") == {"Brand_Tint": "#FF102030", "Plain": "#FFFF0080"}
    assert _values(mig, f"{DARK}/color.json", "color") == {"Brand_Tint": "#FFFF8000"}


@pytest.mark.parametrize("path_data", ['M0,0"/><script>alert(1)</script><path d="', "M0,0 &#x26; L1,1"])
def test_a_vector_that_is_not_plain_path_data_is_left_for_the_ai(tmp_path, path_data):
    src, mig = _android(tmp_path)
    vector = src / "app/src/main/res/drawable/ic_star.xml"
    tree = ET.parse(vector)
    tree.getroot()[0].set("{http://schemas.android.com/apk/res/android}pathData", path_data)
    tree.write(vector)
    r.pack(src, mig, r.Scope())
    assert not (mig / MEDIA / "ic_star.svg").exists()
    assert ("image", "ic_star") in {(x.kind, x.name) for x in r.open_lines(src, mig, r.Scope(), {})}


@pytest.mark.skipif(os.name == "nt", reason="a link needs a privilege on Windows")
def test_a_linked_resource_file_is_not_followed(tmp_path):
    src, mig = _android(tmp_path)
    secret = tmp_path / "secret.png"
    secret.write_bytes(b"SECRET")
    photo = src / "app/src/main/res/drawable-xxhdpi/photo.png"
    photo.unlink()
    photo.symlink_to(secret)
    r.pack(src, mig, r.Scope())
    assert not (mig / MEDIA / "photo.png").exists()


def test_another_targets_assets_are_not_the_apps(tmp_path):
    src, mig = tmp_path / "source", tmp_path / "migrated"
    colour = {"colors": [{"idiom": "universal", "color": {"components": {"red": "0x10", "green": "0x20", "blue": "0x30"}}}]}
    for folder in ("iOS", "Mac"):
        _write(src, f"{folder}/Assets.xcassets/{folder}Tint.colorset/Contents.json", json.dumps(colour))
        _write(src, f"{folder}/View.swift", f'let a = Color("{folder}Tint")')
    _write(mig, "entry/src/main/ets/pages/Index.ets", "struct Index {}")
    keep = lambda rel: not rel.startswith("Mac/")  # noqa: E731  what the Xcode project says the app target builds
    r.pack(src, mig, r.Scope(True, keep), fresh=True)
    assert set(_values(mig, f"{BASE}/color.json", "color")) == {"iOSTint"}
    assert [x.name for x in r.open_lines(src, mig, r.Scope(True, keep), {})] == ["iOSTint"]


def test_an_ios_pdf_image_is_drawn_by_the_renderer_it_is_given(tmp_path):
    src, mig = tmp_path / "source", tmp_path / "migrated"
    _write(src, "App/Assets.xcassets/Logo.imageset/Contents.json", json.dumps(
        {"images": [{"filename": "logo.pdf"}], "properties": {"preserves-vector-representation": True}}))
    (src / "App/Assets.xcassets/Logo.imageset/logo.pdf").write_bytes(b"%PDF-1.4")
    _write(src, "App/View.swift", 'let a = UIImage(named: "Logo")')
    _write(mig, "entry/src/main/ets/pages/Index.ets", "struct Index {}")
    r.pack(src, mig, r.Scope(True))  # no renderer (not a Mac, or Xcode's compiler failed): the AI gets it by name
    assert [(x.name, x.ready) for x in r.open_lines(src, mig, r.Scope(True), {})] == [("Logo", False)]
    seen = []

    def draw(pdf: Path, png: Path, vector: bool) -> bool:
        seen.append((pdf.name, vector))
        png.write_bytes(b"\x89PNG drawn")
        return True

    assert r.pack(src, mig, r.Scope(True), pdf=draw)["image"] == 1 and seen == [("logo.pdf", True)]  # "keep vector data": drawn larger
    assert (mig / MEDIA / "Logo.png").read_bytes() == b"\x89PNG drawn"
    assert [(x.name, x.ready) for x in r.open_lines(src, mig, r.Scope(True), {})] == [("Logo", True)]


def test_the_tint_ios_applies_on_its_own_is_the_apps_colour(tmp_path):
    src, mig = tmp_path / "source", tmp_path / "migrated"
    indigo = {"colors": [{"idiom": "universal", "color": {"platform": "universal", "reference": "systemIndigoColor"}}]}
    _write(src, "App/Assets.xcassets/AccentColor.colorset/Contents.json", json.dumps(indigo))
    _write(src, "App/Assets.xcassets/Spare.colorset/Contents.json", json.dumps(indigo))
    _write(src, "App.xcodeproj/project.pbxproj", "buildSettings = {\n ASSETCATALOG_COMPILER_GLOBAL_ACCENT_COLOR_NAME = AccentColor;\n};")
    _write(src, "App/View.swift", 'TabView { Text("Birds") }')  # no code names the tint: iOS colours the chosen tab with it
    _write(mig, "entry/src/main/ets/pages/Index.ets", "struct Index {}")
    r.pack(src, mig, r.Scope(True), fresh=True)
    # Apple's indigo as iOS 27.2 draws it, by day and by night (read from UIColor.systemIndigo in the Simulator)
    assert _values(mig, f"{BASE}/color.json", "color")["AccentColor"] == "#FF6155F5"
    assert _values(mig, f"{DARK}/color.json", "color")["AccentColor"] == "#FF6D7CFF"
    assert [x.key for x in r.open_lines(src, mig, r.Scope(True), {})] == ["colour/AccentColor"]  # Spare is no one's
    _write(mig, "entry/src/main/ets/pages/Index.ets", "Tabs() {}.barSelectedColor($r('app.color.AccentColor'))")
    assert not r.open_lines(src, mig, r.Scope(True), {})


def test_what_an_ios_app_defines_in_code_becomes_lines(tmp_path):
    src, mig = tmp_path / "source", tmp_path / "migrated"
    _write(src, "App/Theme.swift", "extension Color {\n    static let brand = Color(red: 16 / 255, green: 32 / 255, blue: 48 / 255)\n}")
    _write(src, "App/View.swift", """Label("saved", systemImage: "star.fill").font(.headline).foregroundStyle(Color.brand)
        Image(systemName: on ? "gear" : "bird").accessibilityLabel("settings")""")
    _write(mig, "entry/src/main/ets/pages/Index.ets", "struct Index {}")
    r.pack(src, mig, r.Scope(True))
    assert _values(mig, f"{BASE}/color.json", "color")["brand"] == "#FF102030"
    assert _values(mig, f"{BASE}/float.json", "float")["text_headline"] == "17fp"  # Apple's Headline: 17 pt, semibold
    left = {x.key: x for x in r.open_lines(src, mig, r.Scope(True), {})}
    assert set(left) == {"colour/brand", "size/text_headline", "icon/star.fill", "icon/gear", "icon/bird"}
    assert "semibold" in left["size/text_headline"].note
    # an SF Symbol is never copied: the HarmonyOS symbol of the same name, a known partner, or the AI's own pick
    assert (left["icon/star.fill"].use, left["icon/gear"].use, left["icon/bird"].ready) == \
        ("sys.symbol.star_fill", "sys.symbol.gearshape", False)
    _write(mig, "entry/src/main/ets/pages/Index.ets", "SymbolGlyph($r('sys.symbol.star_fill')); SymbolGlyph($r('sys.symbol.gearshape'))")
    assert {x.key for x in r.open_lines(src, mig, r.Scope(True), {})} == {"colour/brand", "size/text_headline", "icon/bird"}


def test_what_an_android_app_defines_in_code_becomes_lines(tmp_path):
    src, mig = _android(tmp_path)
    _write(src, "app/src/main/java/Theme.kt", "val Seed = Color(0xFF102030)\nval Unused = Color(0xFF000000)")
    _write(src, "app/src/main/java/Screen.kt", "Icon(Icons.Filled.Settings, null, tint = Seed); Icon(Icons.AutoMirrored.Outlined.ArrowBack, null)")
    r.pack(src, mig, r.Scope())
    assert _values(mig, f"{BASE}/color.json", "color")["Seed"] == "#FF102030"
    # Google's own pictures (Apache 2.0), by the set's own file names
    assert all((mig / MEDIA / f"{n}.svg").read_bytes().startswith(b"<svg") for n in ("ic_filled_settings", "ic_outlined_arrow_back"))
    keys = {x.key for x in r.open_lines(src, mig, r.Scope(), {})}
    assert {"colour/Seed", "image/ic_filled_settings", "image/ic_outlined_arrow_back"} <= keys and "colour/Unused" not in keys


def test_what_a_library_brings_comes_from_the_built_app(tmp_path):
    src, mig = tmp_path / "source", tmp_path / "migrated"
    _write(src, "app/src/main/java/Main.kt",
           "val a = R.color.veil; val b = R.dimen.gap; val c = R.drawable.ic_star; val d = R.drawable.photo; val e = R.dimen.title")
    _write(mig, "entry/src/main/ets/pages/Index.ets", "struct Index {}")
    _write(mig, f"{BASE}/float.json", json.dumps({"float": [{"name": "title", "value": "99fp"}]}))  # the AI's own by now
    apk = Path(__file__).parent / "fixtures" / "resources.apk"  # test_apk_resources says what it holds
    assert r.pack(src, mig, r.Scope()) == {"colour": 0, "dark": 0, "size": 0, "image": 0, "font": 0, "icon": 0}  # no file defines them
    r.pack(src, mig, r.Scope(apk=apk), library=True)
    assert _values(mig, f"{BASE}/color.json", "color")["veil"] == "#80112233"
    assert _values(mig, f"{BASE}/float.json", "float") == {"title": "99fp", "gap": "12vp"}  # what is there is never replaced
    assert (mig / MEDIA / "ic_star.svg").read_bytes().startswith(b"<svg") and (mig / MEDIA / "photo.png").read_bytes().startswith(b"\x89PNG")
    listed = r.Scope(library=tuple(r.library(src, r.Scope(apk=apk))))  # what the record keeps: the built app may be gone
    assert {x.key for x in r.open_lines(src, mig, listed, {})} == \
        {"colour/veil", "size/gap", "size/title", "image/ic_star", "image/photo"}


def test_every_partner_is_a_harmonyos_symbol():
    from harmonify.agent.hmfy import icons

    assert not {v for v in icons.PARTNERS.values() if v not in icons.harmony_symbols()}
    assert icons.harmony_symbol("storefront") == "store" and icons.harmony_symbol("bird") == ""
    assert icons.harmony_symbol("seal") == ""  # HarmonyOS has the name, for a rubber stamp


@pytest.mark.parametrize("ready,target,why,refused", [
    (False, "sys.symbol.airplane", "", True),  # no HarmonyOS symbol shows a bird: another symbol needs its reason
    (False, "sys.symbol.airplane", "the original's icon is a plane seen from above", False),
    (False, "app.media.icon_bird", "", False),  # a picture of its own
    (True, "sys.symbol.star", "", False),  # a symbol with a partner, used under another name
])
def test_an_icon_no_symbol_shows_is_not_swapped_silently(ready, target, why, refused):
    line = r.Line("icon", "bird", "App/View.swift", ready, "")
    assert bool(r.map_refusal(line, target, why)) is refused


def test_an_sf_symbol_harmonyos_has_no_symbol_for_is_drawn_on_the_mac(tmp_path):
    src, mig = tmp_path / "source", tmp_path / "migrated"
    _write(src, "App/View.swift", """Label("Birds", systemImage: "bird"); Image(systemName: "star.fill"); Image(systemName: "no.such.symbol")
        Label("Plants", systemImage: "leaf")""")
    _write(mig, "entry/src/main/ets/pages/Index.ets", "struct Index {}")
    asked = []

    def trace(names: set[str]) -> dict[str, bytes]:  # ios.sf_symbol: what this Mac can draw
        asked.append(names)
        return {n: f"<svg id='{n}'/>".encode() for n in names if not n.startswith("no.such")}

    r.pack(src, mig, r.Scope(True), symbols=trace)
    # star.fill and leaf are HarmonyOS's own; each icon's filled one comes too: iOS fills an icon in a tab bar on its own
    assert asked == [{"bird", "bird.fill", "no.such.symbol", "no.such.symbol.fill"}]
    assert (mig / MEDIA / "sf_bird.svg").is_file() and not (mig / MEDIA / "sf_star_fill.svg").exists()
    left = {x.key: x for x in r.open_lines(src, mig, r.Scope(True), {})}
    assert set(left) == {"icon/bird", "icon/star.fill", "icon/no.such.symbol", "icon/leaf"}  # a filled one has no line of its own
    assert "app.media.sf_bird_fill" in left["icon/bird"].note and "sys.symbol.leaf_fill" in left["icon/leaf"].note
    assert "fill" not in left["icon/star.fill"].note
    # HarmonyOS's own symbol where it shows the same; else the picture the Mac drew of the original's; else the AI's own
    assert (left["icon/bird"].use, left["icon/star.fill"].use, left["icon/no.such.symbol"].ready) == \
        ("app.media.sf_bird", "sys.symbol.star_fill", False)
    (mig / MEDIA / "sf_star_fill.svg").write_bytes(b"<svg id='star.fill'/>")  # a migration made while every one was drawn
    digest = lambda n: hashlib.sha256(f"<svg id='{n}'/>".encode()).hexdigest()  # noqa: E731
    drawn = r.Scope(True, drawn=(("bird", digest("bird")), ("star.fill", digest("star.fill"))))  # as the record keeps them
    both = ["bird", "star.fill"]
    assert r.apple_icons(mig, drawn, {}) == both
    os.rename(mig / MEDIA / "sf_bird.svg", mig / MEDIA / "tab_birds.svg")  # the AI gave it another name: still Apple's
    assert r.apple_icons(mig, drawn, {}) == both
    (mig / MEDIA / "tab_birds.svg").write_bytes(b"<svg>recoloured</svg>")  # and changed it, mapping the line to it
    assert r.apple_icons(mig, drawn, {"icon/bird": "used as app.media.tab_birds"}) == both
    (mig / MEDIA / "tab_birds.svg").unlink()  # replaced by HarmonyOS's own: nothing of Apple's is left for it
    assert r.apple_icons(mig, drawn, {"icon/bird": "used as sys.symbol.leaf: the tab shows a leaf"}) == ["star.fill"]
    assert r.apple_icons(mig, drawn, {"icon/bird": "used as app.media.tab_birds"}) == ["star.fill"]  # a stale mapping
    (mig / MEDIA / "sf_bird.svg").write_bytes(b"<svg id='bird'/>")
    _write(mig, "entry/src/main/ets/pages/Index.ets", "Image($r('app.media.sf_bird')).fillColor(Color.Red); SymbolGlyph($r('sys.symbol.star_fill'))")
    keys = {x.key for x in r.open_lines(src, mig, r.Scope(True), {})}
    assert not {"icon/bird", "icon/star.fill"} & keys
    _write(mig, "entry/src/main/ets/pages/Index.ets", "SymbolGlyph($r('sys.symbol.leaf')); Image($r('app.media.sf_star_fill'))")
    keys = {x.key for x in r.open_lines(src, mig, r.Scope(True), {})}
    assert "icon/bird" in keys and "icon/star.fill" not in keys  # a drawn picture still settles its line; another symbol doesn't


@pytest.mark.skipif(os.name == "nt", reason="a link needs a privilege on Windows")
def test_nothing_is_written_through_a_link_planted_in_the_project(tmp_path):
    src, mig = _android(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.json").write_text("mine", encoding="utf-8")
    (mig / BASE / "color.json").unlink()
    (mig / BASE / "color.json").symlink_to(outside / "keep.json")  # as an AI round could leave it
    (mig / "entry/src/main/resources/base/media").symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        r.pack(src, mig, r.Scope())
    assert (outside / "keep.json").read_text(encoding="utf-8") == "mine" and sorted(os.listdir(outside)) == ["keep.json"]


def test_the_build_variants_own_resources_win_over_main(tmp_path):
    src, mig = _android(tmp_path)
    _write(src, "app/src/debug/res/values/colors.xml", '<resources><color name="brand">#000000</color></resources>')
    _write(src, "app/src/beta/res/values/colors.xml", '<resources><color name="brand">#111111</color></resources>')
    _write(src, "app/src/zeta/res/values/colors.xml", '<resources><color name="brand">#333333</color></resources>')  # sorts after main
    _write(src, "aaa/src/main/res/values/colors.xml", '<resources><color name="brand">#222222</color></resources>')  # another module
    _write(src, "app/src/pro/res/values/colors.xml", '<resources><color name="brand">#AAAAAA</color></resources>')  # not "prod"
    # Gradle's order: the variant, its build type, its flavours, main; and the migrated module before any other
    for variant, want in (("release", "#FF336699"), ("debug", "#FF000000"), ("freeDebug", "#FF000000"),
                          ("betaDebug", "#FF000000"), ("betaRelease", "#FF111111"), ("zetaRelease", "#FF333333"),
                          ("prodRelease", "#FF336699")):
        found = r.read(src, r.Scope(variant=variant, module_dir="app")).all.values()
        assert next(i.value for i in found if (i.kind, i.name) == ("colour", "brand")) == want, variant
    # two flavour dimensions: the first one's flavour before the second's, their combination before both
    brand = lambda v="freeArmRelease": next(  # noqa: E731
        i.value for i in r.read(src, r.Scope(variant=v, module_dir="app")).all.values() if (i.kind, i.name) == ("colour", "brand"))
    _write(src, "app/src/arm/res/values/colors.xml", '<resources><color name="brand">#444444</color></resources>')
    _write(src, "app/src/free/res/values/colors.xml", '<resources><color name="brand">#555555</color></resources>')
    assert brand() == "#FF555555"
    _write(src, "app/src/freeArm/res/values/colors.xml", '<resources><color name="brand">#666666</color></resources>')
    assert brand() == "#FF666666"
    # a flavour's own name may hold a capital: googlePlay is one flavour of the first dimension, not "google" and "play"
    _write(src, "app/src/demo/res/values/colors.xml", '<resources><color name="brand">#888888</color></resources>')
    _write(src, "app/src/googlePlay/res/values/colors.xml", '<resources><color name="brand">#777777</color></resources>')
    assert brand("googlePlayDemoRelease") == "#FF777777"
    # the build file says which flavours a variant has: "google" is another flavour of googlePlay's dimension
    _write(src, "app/src/google/res/values/colors.xml", '<resources><color name="brand">#999999</color></resources>')
    _write(src, "settings.gradle", "include ':app'")
    _write(src, "app/build.gradle", """plugins { id 'com.android.application' }
        android {
            flavorDimensions "store", "mode"
            productFlavors { google { dimension "store" }; googlePlay { dimension "store" }; demo { dimension "mode" } }
        }""")
    _write(src, "lib/src/main/res/values/colors.xml", '<resources><color name="tint">#CCCCCC</color></resources>')
    _write(src, "lib/src/google/res/values/colors.xml", '<resources><color name="tint">#DDDDDD</color></resources>')  # a library's own flavour
    record = {"module": ":app", "variant": "googlePlayDemoDebug", "resources": {}}
    assert next(i.value for i in r.read(src, r.scope(src, record)).all.values() if (i.kind, i.name) == ("colour", "tint")) == "#FFDDDDDD"
    _write(src, "lib/src/googlePlay/res/values/colors.xml", '<resources><color name="tint">#EEEEEE</color></resources>')  # the app's own
    assert next(i.value for i in r.read(src, r.scope(src, record)).all.values() if (i.kind, i.name) == ("colour", "tint")) == "#FFEEEEEE"
    assert next(i.value for i in r.read(src, r.scope(src, record)).all.values() if (i.kind, i.name) == ("colour", "brand")) == "#FF000000"
    (src / "app/src/debug/res/values/colors.xml").unlink()
    assert next(i.value for i in r.read(src, r.scope(src, record)).all.values() if (i.kind, i.name) == ("colour", "brand")) == "#FF777777"
    # the module is where the settings file puts it, not the folder of its name
    _write(src, "settings.gradle", "include ':app'\nproject(':app').projectDir = file('mobile')")
    _write(src, "mobile/build.gradle", "plugins { id 'com.android.application' }")
    _write(src, "mobile/src/main/res/values/colors.xml", '<resources><color name="brand">#BBBBBB</color></resources>')
    found = r.read(src, r.scope(src, {"module": ":app", "variant": "debug", "resources": {}})).all.values()
    assert next(i.value for i in found if (i.kind, i.name) == ("colour", "brand")) == "#FFBBBBBB"


def test_one_malformed_ios_asset_does_not_stop_the_others(tmp_path):
    src, mig = tmp_path / "source", tmp_path / "migrated"
    good = {"colors": [{"idiom": "universal", "color": {"components": {"red": "0x10", "green": "0x20", "blue": "0x30"}}}]}
    _write(src, "App/Assets.xcassets/Good.colorset/Contents.json", json.dumps(good))
    _write(src, "App/Assets.xcassets/NoList.colorset/Contents.json", '{"colors": null}')
    _write(src, "App/Assets.xcassets/NoLooks.colorset/Contents.json", '{"colors": [{"appearances": null, "color": 7}]}')
    _write(src, "App/Assets.xcassets/NoImages.imageset/Contents.json", '{"images": [null, {"filename": 3}], "properties": 1}')
    huge = {"colors": [{"color": {"components": {"red": "1.0e999", "green": "0", "blue": "0"}}}]}
    _write(src, "App/Assets.xcassets/Huge.colorset/Contents.json", json.dumps(huge))
    _write(src, "App/View.swift", 'Color("Good"); Color("NoList"); Color("NoLooks"); Image("NoImages")')
    _write(mig, "entry/src/main/ets/pages/Index.ets", "struct Index {}")
    r.pack(src, mig, r.Scope(True), fresh=True)
    assert _values(mig, f"{BASE}/color.json", "color")["Good"] == "#FF102030"


def test_a_custom_symbol_becomes_its_regular_shape(tmp_path):
    src, mig = tmp_path / "source", tmp_path / "migrated"
    template = """<svg xmlns="http://www.w3.org/2000/svg" width="3300" height="2200"><g id="Notes"><path d="M0 0L9 9Z"/></g>
      <g id="Symbols"><g id="Black-M" transform="matrix(1 0 0 1 2857 1126)"><path d="M0 0L500 0L500 -500Z"/></g>
      <g id="Regular-M" transform="matrix(1 0 0 1 1380.77 1126)"><path d="M10 -70L90 -70Q100 -40 90 -10L10 -10Z"/></g></g></svg>"""
    _write(src, "App/Assets.xcassets/fountain.fill.symbolset/fountain.fill.svg", template)
    _write(src, "App/Assets.xcassets/fountain.fill.symbolset/Contents.json", '{"symbols": [{"filename": "fountain.fill.svg"}]}')
    _write(src, "App/View.swift", 'Label("Backyards", image: "fountain.fill")')
    _write(mig, "entry/src/main/ets/pages/Index.ets", "struct Index {}")
    r.pack(src, mig, r.Scope(True), fresh=True)
    svg = ET.fromstring((mig / MEDIA / "fountain_fill.svg").read_text(encoding="utf-8"))
    assert svg.get("viewBox") == "10 -70 90 60"  # the regular, medium shape alone, in its own bounds
    assert [p.get("d") for p in svg] == ["M10 -70L90 -70Q100 -40 90 -10L10 -10Z"]
    assert [x.key for x in r.open_lines(src, mig, r.Scope(True), {})] == ["image/fountain_fill"]


@pytest.mark.skipif(os.name == "nt", reason="a link needs a privilege on Windows")
def test_code_reached_through_a_link_is_not_the_apps(tmp_path):
    src, mig = _android(tmp_path)
    r.pack(src, mig, r.Scope(), fresh=True)
    outside = tmp_path / "outside"
    _write(outside, "Uses.ets", "Text('x').fontColor($r('app.color.brand'))")
    (mig / "entry/src/main/ets/linked").symlink_to(outside, target_is_directory=True)
    (mig / "entry/src/main/ets/pages/Link.ets").symlink_to(outside / "Uses.ets")
    assert "colour/brand" in {x.key for x in r.open_lines(src, mig, r.Scope(), {})}
    _write(mig, "entry/src/main/ets/pages/Index.ets", "Text('x').fontColor($r('app.color.brand'))")
    assert "colour/brand" not in {x.key for x in r.open_lines(src, mig, r.Scope(), {})}
    (tmp_path / "elsewhere").symlink_to(mig, target_is_directory=True)  # the project folder itself a link: not read
    assert "colour/brand" in {x.key for x in r.open_lines(src, tmp_path / "elsewhere", r.Scope(), {})}


def test_an_ios_image_with_a_dark_variant_keeps_both(tmp_path):
    src, mig = tmp_path / "source", tmp_path / "migrated"
    look = lambda name, *value: {"filename": name, "scale": "3x", "idiom": "universal",  # noqa: E731
                                 **({"appearances": [{"appearance": "luminosity", "value": value[0]}]} if value else {})}
    # the dark file sorts and scales ahead of the light one, as in real catalogs (Focus's wordmark)
    _write(src, "App/Assets.xcassets/Wordmark.imageset/Contents.json", json.dumps({"images": [
        {"filename": "a_dark@3x.png", "scale": "3x", "idiom": "universal", "appearances": [{"appearance": "luminosity", "value": "dark"}]},
        {"filename": "z_light@2x.png", "scale": "2x", "idiom": "universal"}]}))
    _write(src, "App/Assets.xcassets/Account.imageset/Contents.json", json.dumps({"images": [look("account-dark.pdf", "dark"), look("account.pdf")]}))
    for name, data in (("Wordmark.imageset/a_dark@3x.png", b"\x89PNG dark"), ("Wordmark.imageset/z_light@2x.png", b"\x89PNG light"),
                       ("Account.imageset/account-dark.pdf", b"%PDF dark"), ("Account.imageset/account.pdf", b"%PDF light")):
        (src / "App/Assets.xcassets" / name).write_bytes(data)
    _write(src, "App/View.swift", 'Image("Wordmark"); Image("Account")')
    _write(mig, "entry/src/main/ets/pages/Index.ets", "struct Index {}")
    drew = []

    def draw(pdf: Path, png: Path, vector: bool) -> bool:
        drew.append((pdf.name, png.relative_to(mig).as_posix()))
        png.parent.mkdir(parents=True, exist_ok=True)
        png.write_bytes(b"\x89PNG")
        return True

    r.pack(src, mig, r.Scope(True), pdf=draw, fresh=True)
    dark = "entry/src/main/resources/dark/media"
    assert (mig / MEDIA / "Wordmark.png").read_bytes() == b"\x89PNG light" and (mig / dark / "Wordmark.png").read_bytes() == b"\x89PNG dark"
    assert sorted(drew) == [("account-dark.pdf", f"{dark}/Account.png"), ("account.pdf", f"{MEDIA}/Account.png")]


def test_day_and_night_pictures_are_each_taken_as_they_are(tmp_path):
    src, mig = _android(tmp_path)
    res, vector = "app/src/main/res", lambda d, fill: (  # noqa: E731
        f'<vector xmlns:android="http://schemas.android.com/apk/res/android" android:width="24dp" android:height="24dp" '
        f'android:viewportWidth="24" android:viewportHeight="24"><path android:fillColor="{fill}" android:pathData="{d}"/></vector>')
    _write(src, f"{res}/values/more.xml", '<resources><color name="mist">#445566</color></resources>')
    _write(src, f"{res}/values-night/more.xml", '<resources><color name="mist">@android:color/system_accent1_100</color></resources>')
    _write(src, f"{res}/drawable/brand.xml", vector("M1,1 L9,9 z", "#111111"))
    _write(src, f"{res}/drawable-night/brand.xml", vector("M2,2 L8,8 z", "#EEEEEE"))  # its own night drawing
    _write(src, f"{res}/drawable/fog.xml", vector("M3,3 L7,7 z", "@color/mist"))  # a night colour this can't resolve
    _write(src, f"{res}/drawable-night/photo.xml", vector("M4,4 L6,6 z", "#222222"))  # a vector for the night of a bitmap
    for folder in ("drawable-notnight", "drawable-night"):  # a day picture may say so itself
        _write(src, f"{res}/{folder}/moon.png", folder)
    for folder in ("drawable", "drawable-notnight"):  # the plain one is then the night's
        _write(src, f"{res}/{folder}/sun.png", folder)
    _write(src, f"{res}/values/dawn.xml", '<resources><color name="dawn">#222222</color></resources>')
    _write(src, f"{res}/values-notnight/dawn.xml", '<resources><color name="dawn">#111111</color><dimen name="gap">24dp</dimen></resources>')
    _write(src, "app/src/main/java/More.kt",
           "val a = R.drawable.brand; val b = R.drawable.fog; val c = R.drawable.moon; val d = R.drawable.sun; val e = R.color.dawn")
    r.pack(src, mig, r.Scope(), fresh=True)
    dark = mig / "entry/src/main/resources/dark/media"
    assert (mig / MEDIA / "moon.png").read_text() == "drawable-notnight" and (dark / "moon.png").read_text() == "drawable-night"
    assert (mig / MEDIA / "sun.png").read_text() == "drawable-notnight" and (dark / "sun.png").read_text() == "drawable"
    assert _values(mig, f"{BASE}/color.json", "color")["dawn"] == "#FF111111"
    assert _values(mig, "entry/src/main/resources/dark/element/color.json", "color")["dawn"] == "#FF222222"
    assert _values(mig, f"{BASE}/float.json", "float")["gap"] == "24vp"  # a size has one value: the day's
    assert b"M1,1 L9,9 z" in (mig / MEDIA / "brand.svg").read_bytes() and b"M2,2 L8,8 z" in (dark / "brand.svg").read_bytes()
    assert b'fill="#445566"' in (mig / MEDIA / "fog.svg").read_bytes() and not (dark / "fog.svg").exists()  # the day one is kept
    assert (mig / MEDIA / "photo.png").is_file() and b"M4,4 L6,6 z" in (dark / "photo.svg").read_bytes()


def test_an_ios_images_looks_may_be_of_different_kinds(tmp_path):
    src, mig = tmp_path / "source", tmp_path / "migrated"
    dark = [{"appearance": "luminosity", "value": "dark"}]
    sets = {"Mixed": [{"filename": "day.png"}, {"filename": "night.svg", "appearances": dark}],
            "Paper": [{"filename": "day.pdf"}, {"filename": "night.png", "appearances": dark}],
            "Ink": [{"filename": "day.png"}, {"filename": "night.pdf", "appearances": dark}]}
    for name, images in sets.items():
        _write(src, f"App/Assets.xcassets/{name}.imageset/Contents.json", json.dumps({"images": images}))
        for e in images:
            (src / f"App/Assets.xcassets/{name}.imageset" / e["filename"]).write_bytes(e["filename"].encode())
    _write(src, "App/View.swift", 'Image("Mixed"); Image("Paper"); Image("Ink")')
    _write(mig, "entry/src/main/ets/pages/Index.ets", "struct Index {}")

    def draw(pdf: Path, png: Path, vector: bool) -> bool:
        png.write_bytes(b"drawn from " + pdf.name.encode())
        return True

    r.pack(src, mig, r.Scope(True), pdf=draw, fresh=True)
    night = mig / "entry/src/main/resources/dark/media"
    found = {p.relative_to(mig / "entry/src/main/resources").as_posix(): p.read_bytes() for p in [*(mig / MEDIA).iterdir(), *night.iterdir()]
             if p.stem in sets}
    assert found == {"base/media/Mixed.png": b"day.png", "dark/media/Mixed.svg": b"night.svg",
                     "base/media/Paper.png": b"drawn from day.pdf", "dark/media/Paper.png": b"night.png",
                     "base/media/Ink.png": b"day.png", "dark/media/Ink.png": b"drawn from night.pdf"}
