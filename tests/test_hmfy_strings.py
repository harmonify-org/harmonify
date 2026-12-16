import json
import plistlib
import shutil
from pathlib import Path

import pytest

from harmonify.agent.hmfy import strings as s
from harmonify.agent.hmfy.strings import BASE, Lang
from harmonify.system import files


@pytest.mark.parametrize("folder,want", [
    ("values", BASE), ("values-de", Lang("de")), ("values-pt-rBR", Lang("pt", "", "BR")),
    ("values-b+es+419", Lang("es", "", "419")), ("values-b+sr+Latn", Lang("sr", "Latn")),
    ("values-zh-rTW", Lang("zh", "", "TW")), ("values-iw", Lang("he")), ("values-in", Lang("id")),
    ("values-ji", Lang("yi")), ("values-mcc310-en", "carrier-specific"),
    ("values-night", "not a language folder"), ("values-sw600dp", "not a language folder"),
    ("values-v21", "not a language folder"), ("values-car", "not a language folder"), ("values-fil", Lang("fil")),
    ("values-de-night", "language plus another qualifier"), ("values-de-v21", "language plus another qualifier")])
def test_android_folders_map_to_languages(folder, want):
    assert s.android_folder(folder) == want


def test_names_and_harmonyos_folders():
    assert [s.tag(x) for x in (Lang("pt", "", "BR"), Lang("es", "", "419"), Lang("sr", "Latn"), BASE)] == \
        ["pt-BR", "es-419", "sr-Latn", "base"]
    assert [s.harmony_name(x) for x in (Lang("pt", "", "BR"), Lang("es", "", "419"), Lang("he"))] == \
        ["pt_BR", "es_419", "he"]
    assert s.harmony_folder("zh_Hant") == Lang("zh", "Hant") and s.harmony_folder("iw") == Lang("he", old="iw")
    assert s.harmony_folder("dark") is None and s.harmony_folder("base") == BASE


def test_placeholders_compare_by_meaning():
    p = s.placeholders
    assert p("%s") == p("%1$s") and p("%1$s %2$d") == p("%2$d ... %1$s") and p("%x") == p("%d")
    assert p("%d") != p("%s") and p("%.1f") != p("%f") and p("%1$s and %2$s") != p("%1$s")
    assert p("100%% done") == [] and p("a%nb") == []


def test_region_and_script_matching():
    es_ES, pt_PT, zh_TW, zh_Hant = Lang("es", "", "ES"), Lang("pt", "", "PT"), Lang("zh", "", "TW"), Lang("zh", "Hant")
    assert s.match(Lang("es"), [es_ES]) == (es_ES, "found as es_ES")
    assert s.match(Lang("pt", "", "BR"), [pt_PT])[0] is None
    assert s.match(Lang("zh"), [zh_TW])[0] is None              # zh is Hans, zh_TW is Hant
    assert s.match(Lang("zh", "", "TW"), [zh_Hant]) == (zh_Hant, "")
    assert s.match(Lang("sr"), [Lang("sr", "Latn")])[0] is None  # sr is Cyrl
    assert s.match(Lang("uz", "Latn"), [Lang("uz")])[0] == Lang("uz")  # no likely script known: agrees
    iw = Lang("he", old="iw")
    assert s.match(Lang("he"), [iw]) == (iw, "found as iw; HarmonyOS qualifiers use ISO 639 codes: he")
    assert s.match(Lang("es"), [es_ES, Lang("es")]) == (Lang("es"), "")  # the exact folder before a regional one


FIX = Path(__file__).parent / "fixtures/strings"


def _line(out: str, start: str) -> str:
    return next(x for x in out.splitlines() if x.startswith(start))


def test_a_fixture_app_end_to_end():
    out = s.run(FIX / "source", FIX / "migrated", [])
    assert out.splitlines()[0].startswith("compared: 2 source res folders (")
    assert "3 languages; migrated:" in out.splitlines()[0]
    assert _line(out, "base: ").endswith("all present")      # modules unioned on both sides; app_name expected in base
    assert _line(out, "pt-BR (values-pt-rBR -> pt_BR)").endswith("no pt_BR folder in ./migrated")
    assert _line(out, "fr (values-fr -> fr)").endswith("1 missing: note_saved")
    de = _line(out, "de (values-de -> de)")
    assert "placeholder differs 1: greeting (source %1$s, migrated %d)" in de  # read through the xliff:g element
    assert "plural forms missing 1: notes_count (migrated lacks one)" in de
    assert de.endswith("; 1 same as base: note_deleted")  # left in English where the source translates it
    assert "untranslated" not in de and "app_name" not in de and "ok_alias" not in out and "welcome" not in out
    assert "values-sw600dp" in _line(out, "not compared:") and "complete" not in out
    detail = s.run(FIX / "source", FIX / "migrated", ["de"])
    assert "Hallo %d" in detail and "Hallo %1$s" in detail      # every finding with both values
    with pytest.raises(SystemExit):
        s.run(FIX / "source", FIX / "migrated", ["xx"])


def test_never_complete_without_a_comparison(tmp_path):
    src, mig = tmp_path / "source", tmp_path / "migrated"
    (src / "app/src/main/res/values-fr").mkdir(parents=True)
    mig.mkdir()
    out = s.run(src, mig, [])
    assert out.splitlines()[0] == "no strings found under ./source: nothing compared" and "complete" not in out
    (src / "app/src/main/res/values").mkdir()
    (src / "app/src/main/res/values/strings.xml").write_text('<resources><string name="a">A</string></resources>')
    (src / "app/src/main/res/values-de").mkdir()
    (src / "app/src/main/res/values-de/strings.xml").write_text('<resources><string name="a">B</string></resources>')
    (src / "app/src/main/res/values-fr/strings.xml").write_text("<resources><string name=")  # unparseable
    out = s.run(src, mig, [])
    assert "no base folder in ./migrated" in out and "no de folder in ./migrated" in out
    assert "values-fr/strings.xml" in _line(out, "not compared:") and "complete" not in out
    assert s.run(src, mig, ["de"]).splitlines()[2] == "1 keys to add, from values-de"  # a count, not each key


def test_one_migrated_folder_serves_two_source_languages(tmp_path):
    src, mig = tmp_path / "source", tmp_path / "migrated"
    for q in ("values", "values-zh-rHK", "values-zh-rTW"):
        (src / "a/src/main/res" / q).mkdir(parents=True)
        (src / "a/src/main/res" / q / "strings.xml").write_text('<resources><string name="a">A</string></resources>')
    for q in ("base", "zh_Hant"):
        (mig / "entry/src/main/resources" / q / "element").mkdir(parents=True)
        (mig / "entry/src/main/resources" / q / "element/string.json").write_text(
            '{"string": [{"name": "a", "value": "A"}]}')
    out = s.run(src, mig, [])
    assert out.splitlines()[0].endswith("1 folder") and _line(out, "complete (2): ") == "complete (2): zh-HK, zh-TW"
    (src / "a/src/main/res/values-zh-rTW/strings.xml").write_text(f'<resources><string name="b">{"x" * 500}</string></resources>')
    assert max(map(len, s.run(src, mig, ["zh-TW"]).splitlines())) == 300  # a long text is cut, as hmfy grep does



def test_a_text_that_keeps_androids_own_syntax_isnt_complete(tmp_path):
    """Android syntax it drops at build (escapes, whole-text quotes, style tags) left in a migrated text is a finding;
    the source's own CDATA tags and resource references are not."""
    src, mig = tmp_path / "source", tmp_path / "migrated"
    xml = ('<resources><string name="ask">New game\\?</string><string name="score">"Mistakes %1$d/%2$d"</string>'
           '<string name="hi">Hi <b>you</b></string><string name="own"><![CDATA[Hi <a href="#">you</a>]]></string>'
           '<string name="gap">a\\u00A0b</string><string name="dont">Don\\\'t</string><string name="two">1\\n2</string>'
           '<string name="said">\\"Hi\\"</string><string name="wrap">Line\\?\n        more</string>'
           '<string name="kept">"a  b\\?"</string><string name="emoji">\\uD83E\\uDDD8 Om</string>'
           '<string name="at">\\@%1$s reported</string><string name="ref">@string/hi</string>'
           '<string name="flow">One\n        two</string><string name="pn">%1$s%n%2$s</string>'
           '<string name="br"><![CDATA[one<br/>two]]></string><string name="pct">100% natural\n        food</string>'
           '<plurals name="n"><item quantity="one">\\@one</item><item quantity="other">%d</item></plurals></resources>')
    for q in ("values", "values-hu"):
        (src / "app/src/main/res" / q).mkdir(parents=True)
        (src / "app/src/main/res" / q / "strings.xml").write_text(xml)
    copied = {"ask": "New game\\?", "score": '"Mistakes %1$d/%2$d"', "hi": "Hi <b>you</b>",
              "own": 'Hi <a href="#">you</a>', "gap": "a\\u00A0b", "dont": "Don't", "two": "1\\n2", "said": '"Hi"',
              "wrap": "Line\\?\n        more", "kept": '"a  b\\?"', "emoji": "\\uD83E\\uDDD8 Om", "at": "@%1$d\u00a0reportat",
              "ref": "Hi <b>you</b>", "flow": "One\n        two",
              "pn": "%1$s\n%2$s", "br": "one\ntwo", "pct": "100% natural\n        food"}
    for q in ("base", "hu"):
        _element(mig, q, json.dumps({"string": [{"name": k, "value": v} for k, v in copied.items()], "plural": [
            {"name": "n", "value": [{"quantity": "one", "value": "\\@one"}, {"quantity": "other", "value": "%d"}]}]}))
    out = s.run(src, mig, [])
    assert _line(out, "hu ") == ("hu (values-hu -> hu): placeholder differs 1: at (source %1$s, migrated %1$d); "
                                 "source syntax left 10: ask, score, gap, two, wrap, ...; markup left 1: hi")
    assert "complete" not in out and "source syntax left 10" in _line(out, "base:")
    detail = s.run(src, mig, ["hu"])
    detail.encode("utf-8")  # a lone surrogate (half of an emoji written as two \u escapes) can't be printed
    for line in ['source syntax left: ask: migrated "New game\\\\?", as Android shows it "New game?"',
                 'source syntax left: two: migrated "1\\\\n2", as Android shows it "1\\n2"',  # one line each
                 'source syntax left: gap: migrated "a\\\\u00A0b", as Android shows it "a\\u00a0b"',  # not a plain space
                 'source syntax left: wrap: migrated "Line\\\\?\\n        more", as Android shows it "Line? more"',
                 'source syntax left: kept: migrated "\\"a  b\\\\?\\"", as Android shows it "a  b?"',
                 'source syntax left: flow: migrated "One\\n        two", as Android shows it "One two"',
                 'source syntax left: pct: migrated "100% natural\\n        food", as Android shows it "100% natural food"',
                 'source syntax left: emoji: migrated "\\\\uD83E\\\\uDDD8 Om", as Android shows it " Om"',
                 'placeholder differs: at: source "@%1$s reported", migrated "@%1$d\\u00a0reportat"']:
        assert line in detail.splitlines()
    assert "as Android shows it" not in _line(detail, "markup left: hi: ")
    fixed = {**copied, "ask": "New game?", "score": "Mistakes %1$d/%2$d", "hi": "Hi you", "gap": "a b",
             "two": "1\n2", "wrap": "Line? more", "kept": "a  b?", "emoji": " Om", "at": "@%1$s\u00a0reportat", "flow": "One two",
             "pct": "100% natural food"}
    for q in ("base", "hu"):
        shutil.rmtree(mig / "entry/src/main/resources" / q)
        _element(mig, q, json.dumps({"string": [{"name": k, "value": v} for k, v in fixed.items()], "plural": [
            {"name": "n", "value": [{"quantity": "one", "value": "@one"}, {"quantity": "other", "value": "%d"}]}]}))
    assert _line(s.run(src, mig, []), "complete") == "complete (1): hu"


def test_android_syntax_is_checked_for_android_sources_only(tmp_path):
    out = _ios(tmp_path, {"A/en.lproj/Localizable.strings": '"go" = "**Go**";\n"ask" = "Ask?";',
                          "A/de.lproj/Localizable.strings": '"go" = "**Weiter**";\n"ask" = "Frage?";'},
               {"string": [{"name": "go", "value": "<b>Go</b>"}, {"name": "ask", "value": '"Ask\\?"'}]},
               {"string": [{"name": "go", "value": "<b>Weiter</b>"}, {"name": "ask", "value": '"Frage\\?"'}]})
    assert "all present" in _line(out, "base: ") and "complete (1): de" in out


def _plural(one: str, other: str) -> str:
    return ('<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict><key>files_count</key><dict>'
            "<key>NSStringLocalizedFormatKey</key><string>%#@n@</string><key>n</key><dict>"
            "<key>NSStringFormatSpecTypeKey</key><string>NSStringPluralRuleType</string>"
            "<key>NSStringFormatValueTypeKey</key><string>ld</string>"
            f"<key>one</key><string>{one}</string><key>other</key><string>{other}</string></dict></dict></dict></plist>")


def _element(mig: Path, folder: str, doc: str) -> None:
    (mig / "entry/src/main/resources" / folder / "element").mkdir(parents=True)
    (mig / "entry/src/main/resources" / folder / "element/string.json").write_text(doc)


def test_an_ios_app_end_to_end(tmp_path):
    """.lproj .strings (UTF-16, comments, a SwiftUI-style sentence key), .stringsdict and a String Catalog; the
    development language is the base, and a key is paired by its name or else by its base text."""
    src, mig = tmp_path / "source", tmp_path / "migrated"
    (src / "App.xcodeproj").mkdir(parents=True)
    (src / "App.xcodeproj/project.pbxproj").write_text("developmentRegion = en;\n")
    for d in ("App/en.lproj", "App/de.lproj", "App/Base.lproj", "App/Settings.bundle/en.lproj", "AppTests/de.lproj"):
        (src / d).mkdir(parents=True)
    (src / "App/en.lproj/Localizable.strings").write_bytes(
        '/* greeting */\n"Welcome back, %@!" = "Welcome back, %@!";\n// a title\n"settings.title" = "Settings";\n'
        '"quote" = "Say \\"hi\\"\\n";\n'.encode("utf-16"))
    (src / "App/de.lproj/Localizable.strings").write_text(
        '"Welcome back, %@!" = "Willkommen, %@!";\n"settings.title" = "Einstellungen";\n"quote" = "Sag \\"hallo\\"";')
    (src / "App/en.lproj/Localizable.stringsdict").write_text(_plural("%ld file", "%ld files"))
    (src / "App/de.lproj/Localizable.stringsdict").write_text(_plural("%ld Datei", "%ld Dateien"))
    (src / "App/Base.lproj/Main.storyboard").write_text("<document/>")
    (src / "App/de.lproj/Main.strings").write_text('"abc-12.text" = "Hallo";')
    (src / "App/Settings.bundle/en.lproj/Root.strings").write_text('"x" = "y";')
    (src / "AppTests/de.lproj/Localizable.strings").write_text('"t" = "u";')
    (src / "App/Catalog.xcstrings").write_text(json.dumps({"sourceLanguage": "en", "strings": {
        "Hello": {"localizations": {"fr": {"stringUnit": {"state": "translated", "value": "Bonjour"}}}},
        "Internal": {"shouldTranslate": False}}}))
    _element(mig, "base", json.dumps({
        "string": [{"name": "welcome_back", "value": "Welcome back, %s!"}, {"name": "settings_title", "value": "Settings"},
                   {"name": "quote", "value": 'Say "hi"\n'}, {"name": "hello", "value": "Hello"}],
        "plural": [{"name": "files_count", "value": [{"quantity": "one", "value": "%d file"},
                                                      {"quantity": "other", "value": "%d files"}]}]}))
    _element(mig, "de", json.dumps({
        "string": [{"name": "welcome_back", "value": "Willkommen, %d!"}, {"name": "quote", "value": 'Sag "hallo"'}],
        "plural": [{"name": "files_count", "value": [{"quantity": "other", "value": "%d Dateien"}]}]}))
    # Xcode's stale keys, a key in both .strings and .stringsdict, and InfoPlist.strings's Apple keys: no false missing
    catalog = json.loads((src / "App/Catalog.xcstrings").read_text())
    catalog["strings"]["Old screen"] = {"extractionState": "stale"}
    (src / "App/Catalog.xcstrings").write_text(json.dumps(catalog))
    (src / "App/de.lproj/Localizable.strings").write_text(
        (src / "App/de.lproj/Localizable.strings").read_text() + '\n"files_count" = "%ld Dateien";')
    (src / "App/en.lproj/InfoPlist.strings").write_text('"CFBundleDisplayName" = "MyApp";')
    out = s.run(src, mig, [], ios=True)
    assert _line(out, "base: ") == "base: 4 strings, 1 plurals, 0 arrays; all present"  # en.lproj and the catalog's en
    de = _line(out, "de (de.lproj -> de)")
    assert "1 missing: settings_title" in de                     # a key that is a name: dots as _
    assert "placeholder differs 1: welcome_back (source %s, migrated %d)" in de  # paired by its English text, %@ is %s
    assert "plural forms missing 1: files_count (migrated lacks one)" in de
    assert _line(out, "fr (Catalog.xcstrings[fr] -> fr)").endswith("no fr folder in ./migrated")
    skipped = _line(out, "not compared:")
    assert "App/de.lproj/Main.strings (storyboard texts)" in skipped and "App/Settings.bundle (the iOS Settings app's)" in skipped
    assert "App/en.lproj/InfoPlist.strings (the app name" in skipped and "Old" not in out
    assert "Internal" not in out and "AppTests" not in out
    assert 'missing: settings_title: "Einstellungen"' in s.run(src, mig, ["de"], ios=True)
    assert s.run(src, mig, []).startswith("no strings found under ./source")  # an Android migration reads values*/ only


def test_ios_strings_files_and_specifiers():
    assert s.strings_file(b'a = "x";\n"b";\n"c" = "\\U00e9\\t";') == {"a": "x", "b": "b", "c": "\u00e9\t"}
    assert s.strings_file(plistlib.dumps({"k": "v"})) == {"k": "v"}
    for bad in (b'"a" = "x"', b'"a" = = "x";', b'"a = "x";', b"/* open"):
        with pytest.raises(ValueError):
            s.strings_file(bad)
    assert s.java_specs("%1$@ %ld %lld %u %.2f %% %@") == "%1$s %d %d %d %.2f %% %s"
    assert s.placeholders(s.java_specs("%2$@ %1$ld")) == s.placeholders("%2$s %1$d")


def _ios(tmp_path, files: dict[str, str | bytes], base: dict, de: dict | None = None) -> str:
    src, mig = tmp_path / "source", tmp_path / "migrated"
    for rel, data in files.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_bytes(data if isinstance(data, bytes) else data.encode())
    _element(mig, "base", json.dumps(base))
    if de is not None:
        _element(mig, "de", json.dumps(de))
    return s.run(src, mig, [], ios=True)


def test_ios_pairing_never_hides_a_missing_text(tmp_path):
    """Two name keys with one English text stay two keys; one table's key never overwrites another table's."""
    out = _ios(tmp_path, {"A/en.lproj/Localizable.strings": '"open_action" = "Open"; "door_state" = "Open";',
                          "A/de.lproj/Localizable.strings": '"open_action" = "Öffnen"; "door_state" = "Offen";',
                          "A/en.lproj/Home.strings": '"title" = "Home";', "A/de.lproj/Home.strings": '"title" = "Start";',
                          "A/en.lproj/Settings.strings": '"title" = "Settings";',
                          "A/de.lproj/Settings.strings": '"title" = "Einstellungen";'},
               {"string": [{"name": "open_action", "value": "Open"}, {"name": "title", "value": "Home"}]},
               {"string": [{"name": "open_action", "value": "Öffnen"}, {"name": "title", "value": "Start"}]})
    assert "2 missing: door_state, Settings_title" in _line(out, "base: ") and "complete" not in out
    assert "2 missing: door_state, Settings_title" in _line(out, "de (de.lproj -> de)")
    # one migrated text serves two source keys only when they have the same text in every language
    out = _ios(tmp_path / "2", {"A/en.lproj/Localizable.strings": '"alert.ok" = "OK"; "button.ok" = "OK";',
                                "A/de.lproj/Localizable.strings": '"alert.ok" = "OK"; "button.ok" = "OK";'},
               {"string": [{"name": "ok", "value": "OK"}]}, {"string": [{"name": "ok", "value": "OK"}]})
    assert "all present" in _line(out, "base: ") and "complete (1): de" in out
    out = _ios(tmp_path / "3", {"A/en.lproj/Localizable.strings": '"Open" = "Open"; "Open it" = "Open";',
                                "A/de.lproj/Localizable.strings": '"Open" = "Öffnen"; "Open it" = "Öffne es";'},
               {"string": [{"name": "open", "value": "Open"}]}, {"string": [{"name": "open", "value": "Öffnen"}]})
    assert "1 missing: Open_it" in _line(out, "base: ")  # their German differs: one key can't serve both


def test_ios_plurals_variations_and_odd_files(tmp_path):
    plural = _plural("%d file", "%d files").replace("<string>%#@n@</string>", "<string>%@ has %#@n@</string>")
    catalog = {"sourceLanguage": "en", "strings": {"connect": {"localizations": {"en": {"variations": {"device": {
        "iphone": {"stringUnit": {"value": "Connect %@"}}, "other": {"stringUnit": {"value": "Connect"}}}}}}}}}
    out = _ios(tmp_path, {"A/en.lproj/Localizable.stringsdict": plural, "A/C.xcstrings": json.dumps(catalog),
                          "A/en.lproj/Xml.strings": plistlib.dumps({"smile": "x"}).decode().replace("UTF-8", "UTF-16").encode("utf-16"),
                          "A/en.lproj/Emoji.strings": '"smile2" = "Smile \\UD83D\\UDE00";'},
               {"string": [{"name": "connect", "value": "Connect %s"}, {"name": "smile", "value": "x"},
                           {"name": "smile2", "value": "Smile \U0001F600"}],
                "plural": [{"name": "files_count", "value": [{"quantity": "one", "value": "%s has %d file"},
                                                             {"quantity": "other", "value": "%s has %d files"}]}]})
    assert _line(out, "base: ") == "base: 3 strings, 1 plurals, 0 arrays; all present" and "not compared" not in out, out
    assert s.strings_file('"k" = "\\UD83D\\UDE00 \\UD83D";'.encode()) == {"k": "\U0001F600 \ufffd"}


def test_ios_specifiers_take_linear_time():
    import time

    start = time.monotonic()
    text = s.java_specs("%" + "0" * (1 << 20) + "!")
    s.placeholders(text)
    assert time.monotonic() - start < 2  # was quadratic: minutes


def test_ios_catalog_plural_with_another_argument(tmp_path):
    """Xcode writes a plural beside another argument as a substitution; a table's key is the same in every language."""
    def loc(text, one, other):
        return {"stringUnit": {"value": text}, "substitutions": {"arg2": {"argNum": 2, "formatSpecifier": "lld",
                "variations": {"plural": {"one": {"stringUnit": {"value": one}}, "other": {"stringUnit": {"value": other}}}}}}}
    catalog = {"sourceLanguage": "en", "strings": {"%@ has %lld files": {"localizations": {
        "en": loc("%1$@ has %#@arg2@", "%arg file", "%arg files"), "de": loc("%1$@ hat %#@arg2@", "%arg Datei", "%arg Dateien")}}}}
    plural = [{"quantity": "one", "value": "%1$s has %2$d file"}, {"quantity": "other", "value": "%1$s has %2$d files"}]
    out = _ios(tmp_path, {"A/L.xcstrings": json.dumps(catalog), "A/en.lproj/Home.strings": '"title" = "Home";',
                          "A/en.lproj/Settings.strings": '"title" = "Settings";',
                          "A/de.lproj/Settings.strings": '"title" = "Einstellungen";'},
               {"string": [{"name": "title", "value": "Home"}, {"name": "Settings_title", "value": "Settings"}],
                "plural": [{"name": "has_files", "value": plural}]},
               {"string": [{"name": "Settings_title", "value": "Einstellungen"}],
                "plural": [{"name": "has_files", "value": [{"quantity": "one", "value": "%1$s hat %2$d Datei"},
                                                           {"quantity": "other", "value": "%1$s hat %2$d Dateien"}]}]})
    assert _line(out, "base: ") == "base: 2 strings, 1 plurals, 0 arrays; all present", out
    assert _line(out, "complete (1): ") == "complete (1): de", out


def test_ios_positional_plurals_infoplist_catalogs_and_name_clashes(tmp_path):
    plural = _plural("%1$d file", "%1$d files").replace("<string>%#@n@</string>", "<string>%2$@ has %1$#@n@</string>")
    sub = {"stringUnit": {"value": "%1$@, %2$#@r@"}, "substitutions": {"r": {"argNum": 2, "formatSpecifier": "lld",
           "variations": {"plural": {"one": {"stringUnit": {"value": "%arg report"}}, "other": {"stringUnit": {"value": "%arg reports"}}}}}}}
    out = _ios(tmp_path, {"A/en.lproj/Localizable.stringsdict": plural,
                          "A/L.xcstrings": json.dumps({"sourceLanguage": "en", "strings": {"%@, %lld reports": {"localizations": {"en": sub}}}}),
                          "A/InfoPlist.xcstrings": json.dumps({"sourceLanguage": "en", "strings": {"NSCameraUsageDescription": {}}}),
                          "A/en.lproj/Other.strings": '"account.title" = "Account"; "account_title" = "Profile";'},
               {"string": [{"name": "account_title", "value": "Profile"}],
                "plural": [{"name": "files_count", "value": [{"quantity": "one", "value": "%2$s has %1$d file"},
                                                             {"quantity": "other", "value": "%2$s has %1$d files"}]},
                           {"name": "reports", "value": [{"quantity": "one", "value": "%1$s, %2$d report"},
                                                         {"quantity": "other", "value": "%1$s, %2$d reports"}]}]})
    assert _line(out, "base: ") == "base: 2 strings, 2 plurals, 0 arrays; 1 missing: account_title_2", out  # not hidden
    assert "A/InfoPlist.xcstrings (the app name and permission texts" in _line(out, "not compared:")
    assert 'missing: account_title_2: "Account"' in s.run(tmp_path / "source", tmp_path / "migrated", ["base"], ios=True)


def test_ios_real_app_shapes(tmp_path):
    """OneBusAway's "Inside %1$@ and %2$#@count@" (forms "%d more": argument 2); IceCubes' catalog key that is a
    plural in English and a string in Korean (HarmonyOS: one plural resource, Korean's text its `other`)."""
    inside = _plural("%d more", "%d more").replace("files_count", "inside_more").replace(
        "<string>%#@n@</string>", "<string>Inside %1$@ and %2$#@n@</string>")
    catalog = {"sourceLanguage": "en", "strings": {"others %lld": {"localizations": {
        "en": {"variations": {"plural": {"one": {"stringUnit": {"value": "%lld other"}},
                                         "other": {"stringUnit": {"value": "%lld others"}}}}},
        "ko": {"stringUnit": {"value": "%lld명"}}}}}}
    forms = [{"quantity": "one", "value": "Inside %1$s and %2$d more"}, {"quantity": "other", "value": "Inside %1$s and %2$d more"}]
    out = _ios(tmp_path, {"A/en.lproj/Localizable.stringsdict": inside, "A/L.xcstrings": json.dumps(catalog)},
               {"plural": [{"name": "inside_more", "value": forms},
                           {"name": "others__lld", "value": [{"quantity": "one", "value": "%d other"},
                                                             {"quantity": "other", "value": "%d others"}]}]})
    (tmp_path / "migrated/entry/src/main/resources/ko/element").mkdir(parents=True)
    (tmp_path / "migrated/entry/src/main/resources/ko/element/string.json").write_text(json.dumps(
        {"plural": [{"name": "others__lld", "value": [{"quantity": "other", "value": "%d명"}]}]}))
    out = s.run(tmp_path / "source", tmp_path / "migrated", [], ios=True)
    assert _line(out, "base: ") == "base: 0 strings, 2 plurals, 0 arrays; all present", out
    assert _line(out, "complete (1): ") == "complete (1): ko", out


def test_ios_two_counts_storyboard_catalogs_and_lowercase_folders(tmp_path):
    """Signal's "%1$#@m@ and %2$#@s@" and a nested plural, Loop's mul.lproj storyboard catalog, Wikipedia's
    zh-hans.lproj and pt-br.lproj (and its qqq.lproj of notes to translators)."""
    def var(one, other):
        return ("<dict><key>NSStringFormatSpecTypeKey</key><string>NSStringPluralRuleType</string>"
                f"<key>NSStringFormatValueTypeKey</key><string>d</string><key>one</key><string>{one}</string>"
                f"<key>other</key><string>{other}</string></dict>")
    two = ('<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict>'
           "<key>memo</key><dict><key>NSStringLocalizedFormatKey</key><string>%1$#@m@ and %2$#@s@</string>"
           f"<key>m</key>{var('%d minute', '%d minutes')}<key>s</key>{var('%d second', '%d seconds')}</dict>"
           "<key>found</key><dict><key>NSStringLocalizedFormatKey</key><string>%#@n@</string>"
           f"<key>n</key>{var('%d result in %#@c@', '%d results in %#@c@')}<key>c</key>{var('%d chat', '%d chats')}</dict>"
           "</dict></plist>")
    board = {"sourceLanguage": "en", "strings": {"3kU-n2-fha.title": {"localizations": {
        "de": {"stringUnit": {"value": "Etikett"}}}}}}
    out = _ios(tmp_path, {"A/en.lproj/Localizable.stringsdict": two, "A/Base.lproj/Main.storyboard": "<document/>",
                          "A/mul.lproj/Main.xcstrings": json.dumps(board), "A/zh-hans.lproj/Localizable.strings": '"a" = "甲";',
                          "A/pt-br.lproj/Localizable.strings": '"a" = "A";', "A/qqq.lproj/Localizable.strings": '"a" = "note";',
                          "A/en.lproj/Localizable.strings": '"a" = "A";'},
               {"string": [{"name": "a", "value": "A"}],
                "plural": [{"name": "memo", "value": [{"quantity": "one", "value": "%1$d minute and %2$d second"},
                                                      {"quantity": "other", "value": "%1$d minutes and %2$d seconds"}]},
                           {"name": "found", "value": [{"quantity": "one", "value": "%d result in %d chat"},
                                                       {"quantity": "other", "value": "%d results in %d chats"}]}]})
    assert _line(out, "base: ") == "base: 1 strings, 2 plurals, 0 arrays; all present", out
    assert _line(out, "pt-BR (pt-br.lproj -> pt_BR)").endswith("no pt_BR folder in ./migrated")
    assert _line(out, "zh-Hans (zh-hans.lproj -> zh_Hans)").endswith("no zh_Hans folder in ./migrated")
    skipped = _line(out, "not compared:")
    assert "A/mul.lproj/Main.xcstrings (storyboard texts)" in skipped and "qqq.lproj (1 strings, not a language)" in skipped
    assert "3kU" not in out.replace(skipped, "") and "#" not in out, out


def test_ios_app_bundles_and_exact_script_folders(tmp_path):
    """Wikipedia: TUSafariActivity.bundle's texts are the app's; tg.lproj and tg-cyrl.lproj each get their own folder."""
    out = _ios(tmp_path, {"A/en.lproj/Localizable.strings": '"a" = "A"; "b" = "B";',
                          "A/TUSafariActivity.bundle/en.lproj/TUSafariActivity.strings": '"Open in Safari" = "Open in Safari";',
                          "A/TUSafariActivity.bundle/de.lproj/TUSafariActivity.strings": '"Open in Safari" = "In Safari öffnen";',
                          "A/tg.lproj/Localizable.strings": '"a" = "А";', "A/tg-cyrl.lproj/Localizable.strings": '"a" = "Б"; "b" = "В";'},
               {"string": [{"name": "a", "value": "A"}, {"name": "b", "value": "B"},
                           {"name": "Open_in_Safari", "value": "Open in Safari"}]})
    _element(tmp_path / "migrated", "tg", json.dumps({"string": [{"name": "a", "value": "А"}]}))
    _element(tmp_path / "migrated", "tg_Cyrl", json.dumps({"string": [{"name": "a", "value": "Б"}, {"name": "b", "value": "В"}]}))
    out = s.run(tmp_path / "source", tmp_path / "migrated", [], ios=True)
    assert _line(out, "base: ") == "base: 3 strings, 0 plurals, 0 arrays; all present", out
    assert _line(out, "de (de.lproj -> de)").endswith("no de folder in ./migrated")  # the bundle's German is compared
    assert _line(out, "complete (2): ") == "complete (2): tg, tg-Cyrl", out
    assert s.match(Lang("sr", "Latn"), [Lang("sr"), Lang("sr", "Latn")])[0] == Lang("sr", "Latn")  # Android's b+sr+Latn too


def test_ios_big_catalogs_empty_files_and_exports(tmp_path, monkeypatch):
    """Mastodon's 7.7 MB catalog is read (a catalog holds every language); Element's empty bs.lproj file is no language;
    an .xcloc export isn't the app's; a file over the cap says so."""
    big = {"sourceLanguage": "en", "strings": {f"k{i}": {"localizations": {"nl": {"stringUnit": {"value": "x" * 70}}}}
                                               for i in range(80_000)}}
    out = _ios(tmp_path, {"A/L.xcstrings": json.dumps(big), "A/bs.lproj/Localizable.strings": "/* empty */\n",
                          "A/App.xcloc/Source Contents/en.lproj/Localizable.strings": '"z" = "Z";'},
               {"string": [{"name": f"k{i}", "value": f"k{i}"} for i in range(80_000)]})
    assert (tmp_path / "source/A/L.xcstrings").stat().st_size > 5 << 20
    assert _line(out, "base: ").endswith("all present") and "nl (L.xcstrings[nl] -> nl)" in out, out[:500]
    assert "bs" not in out and "z" not in _line(out, "base: ") and "not compared" not in out
    monkeypatch.setattr(s, "MAX_XCSTRINGS", 1 << 20)
    assert "A/L.xcstrings (over 1 MB, not read)" in s.run(tmp_path / "source", tmp_path / "migrated", [], ios=True)


def test_dev_region_uses_the_next_project_after_a_read_error(tmp_path, monkeypatch):
    for name, region in (("A", "en"), ("B", "es-419")):
        project = tmp_path / f"{name}.xcodeproj"
        project.mkdir()
        (project / "project.pbxproj").write_text(f'developmentRegion = "{region}";\n', encoding="utf-8")
    read_beneath = files.read_beneath

    def read(root, path, limit):
        if path.parent.name == "A.xcodeproj":
            raise OSError("read failed")
        return read_beneath(root, path, limit)

    monkeypatch.setattr(files, "read_beneath", read)
    assert s.dev_region(str(tmp_path), set()) == Lang("es", region="419")


def test_a_text_missing_from_the_matched_folder_falls_back_to_a_less_specific_one(tmp_path):
    """HarmonyOS takes a text missing from tg_Cyrl from tg, text by text, as Android does."""
    out = _ios(tmp_path, {"A/en.lproj/L.strings": '"a" = "A"; "b" = "B";',
                          "A/tg-Cyrl.lproj/L.strings": '"a" = "А"; "b" = "Б";'},
               {"string": [{"name": "a", "value": "A"}, {"name": "b", "value": "B"}]})
    mig = tmp_path / "migrated"
    _element(mig, "tg_Cyrl", json.dumps({"string": [{"name": "a", "value": "А"}]}))
    _element(mig, "tg", json.dumps({"string": [{"name": "b", "value": "Б"}]}))
    out = s.run(tmp_path / "source", mig, [], ios=True)
    assert "complete (1): tg-Cyrl" in out
    # sr_Cyrl_RS falls back to sr_Cyrl before sr. A regional text a fallback can't show is lost (Firefox's pt-PT and
    # pt-BR, no plain pt: pt's text is pt-PT's own; zh_Hans holds zh-CN's, before zh); the same text, numbered or not, shares the fallback
    out = _ios(tmp_path / "2", {"A/en.lproj/L.strings": '"a" = "A"; "n" = "%d items"; "bus" = "Bus"; "hi" = "Hi, %@";',
                                "A/sr-Cyrl-RS.lproj/L.strings": '"a" = "А"; "n" = "%d ставки";',
                                "A/pt-PT.lproj/L.strings": '"a" = "Á"; "bus" = "Autocarro %1$@"; "hi" = "Olá, %@";',
                                "A/pt-BR.lproj/L.strings": '"a" = "Á"; "bus" = "Ônibus %@"; "hi" = "Olá, %1$@";',
                                "A/zh-CN.lproj/L.strings": '"a" = "甲"; "bus" = "公交车";',
                                "A/zh-Hans-SG.lproj/L.strings": '"a" = "甲"; "bus" = "巴士";',
                                "A/zh.lproj/L.strings": '"a" = "甲"; "bus" = "巴士";'},
               {"string": [{"name": "a", "value": "A"}, {"name": "n", "value": "%d items"}, {"name": "bus", "value": "Bus"},
                           {"name": "hi", "value": "Hi, %s"}]})
    mig = tmp_path / "2/migrated"
    for folder, texts in {"sr_Cyrl_RS": {"a": "А"}, "sr_Cyrl": {"n": "%s ставки"}, "sr": {"n": "%d ставки"},
                          "pt": {"a": "Á!", "bus": "Autocarro %s", "hi": "Olá!, %s"},
                          "pt_PT": {"a": "Á", "hi": "Olá, %s"}, "pt_BR": {"n": "%d itens"},
                          "zh_Hans_SG": {"a": "甲"}, "zh_Hans": {"a": "甲", "bus": "公交车"}, "zh": {"a": "甲", "bus": "巴士"}}.items():
        _element(mig, folder, json.dumps({"string": [{"name": k, "value": v} for k, v in texts.items()]}))
    out = s.run(tmp_path / "2/source", mig, [], ios=True)
    assert "placeholder differs 1: n" in _line(out, "sr-Cyrl-RS ("), out
    assert _line(out, "pt-BR (").endswith("1 missing: bus") and _line(out, "zh-Hans-SG (").endswith("1 missing: bus")
    assert "complete (3): pt-PT, zh, zh-CN" in out, out
    shutil.rmtree(mig / "entry/src/main/resources/pt_PT")
    assert _line(s.run(tmp_path / "2/source", mig, [], ios=True), "pt-BR (").endswith("1 missing: bus")
    zh = [s.Lang("zh", "Hant"), s.Lang("zh"), s.Lang("zh", "Hant", "TW")]
    assert s.fallbacks(s.Lang("zh", "Hant", "TW"), zh) == [s.Lang("zh", "Hant")]  # zh is Hans: never Hant's fallback
    assert s.fallbacks(s.Lang("tg"), [s.Lang("tg", "Cyrl")]) == []  # a plain folder falls back to base only


def test_one_table_in_two_places_is_compared_once_and_its_other_texts_are_counted(tmp_path):
    """An app's and its widget's Localizable (or a tool's copy of it): the place with more English keys is compared;
    the other's different texts are named, never compared as keys of their own."""
    out = _ios(tmp_path, {"Widget/en.lproj/Localizable.strings": '"a" = "A"; "b" = "B";',
                          "Widget/de.lproj/Localizable.strings": '"a" = "Ä"; "b" = "Be";',
                          "App/en.lproj/Localizable.strings": '"a" = "A";',
                          "App/de.lproj/Localizable.strings": '"a" = "Ah";',
                          "App/fr.lproj/Localizable.strings": '"a" = "Á"; "b" = "Bé";',
                          "App/it.lproj/Localizable.strings": '"a" = "À"; "b" = "Bì";'},
               {"string": [{"name": "a", "value": "A"}, {"name": "b", "value": "B"}]},
               {"string": [{"name": "a", "value": "Ä"}, {"name": "b", "value": "Be"}]})
    assert "de" in _line(out, "complete (1): ")  # Widget: more English keys, though fewer keys in all and last by name
    assert "App's Localizable: 1 key with other texts than Widget's, which are compared" in out


def test_a_strings_key_with_no_english_text_is_its_own_base_text(tmp_path):
    """iOS shows such a key as itself, as a catalog does: the migrated base must have it."""
    out = _ios(tmp_path, {"A/en.lproj/L.strings": '"Hello" = "Hello";',
                          "A/de.lproj/L.strings": '"Hello" = "Hallo"; "Delete %@?" = "%@ löschen?";'},
               {"string": [{"name": "Hello", "value": "Hello"}]},
               {"string": [{"name": "Hello", "value": "Hallo"}]})
    assert "base: 2 strings" in out and "1 missing: Delete___" in _line(out, "base: ")
    # Firefox, Brave: the English is the code's default, unknown here: only its key is compared
    out = _ios(tmp_path / "2", {"A/de.lproj/L.strings": '"Downloads.Toast.Progress" = "%1$@/%2$@ heruntergeladen"; '
                                                        '"Downloads.Title" = "Downloads"; "Tabs.Count" = "%@ Tabs";'},
               {"string": [{"name": "Downloads_Toast_Progress", "value": "%1$s/%2$s downloaded"},
                           {"name": "Downloads_Title", "value": "Downloads"}, {"name": "Tabs_Count", "value": "%s tabs"}]},
               {"string": [{"name": "Downloads_Toast_Progress", "value": "%1$s/%2$s heruntergeladen"},
                           {"name": "Downloads_Title", "value": "Downloads"}, {"name": "Tabs_Count", "value": "%d Tabs"}]})
    assert _line(out, "base: ").endswith("all present"), out
    assert _line(out, "de (").endswith("placeholder differs 1: Tabs_Count (source %s, migrated %d)"), out  # German is known


def test_placeholder_numbering_alone_isnt_a_translation():
    """`%d` and `%1$d` are the same text: a migrated text kept as the base is not "same as base" for it."""
    assert s.numbered("%d of %s, %<s %%") == "%1$d of %2$s, %2$s %%"
    f = s.compare({("string", "n"): {"": "%1$d"}}, {("string", "n"): {"": "%d"}}, {("string", "n"): {"": "%d"}},
                  {("string", "n"): {"": "%d"}})
    assert f.same == []
    f = s.compare({("string", "n"): {"": "%1$d Elemente"}}, {("string", "n"): {"": "%d items"}},
                  {("string", "n"): {"": "%d items"}}, {("string", "n"): {"": "%d items"}})
    assert [n for n, *_ in f.same] == ["n"]  # a real translation left as the base text still is


def test_a_third_partys_texts_arent_the_apps(tmp_path):
    """A prebuilt framework's bundle, or one under ThirdParty/Vendor, isn't the app's to migrate."""
    out = _ios(tmp_path, {"A/en.lproj/L.strings": '"a" = "A";',
                          "Third Party Code/TUSafariActivity/X.bundle/en.lproj/T.strings": '"t" = "Open in Safari";',
                          "Kit/Sdk.xcframework/ios/Sdk.framework/Res.bundle/de.lproj/S.strings": '"s" = "S";'},
               {"string": [{"name": "a", "value": "A"}]})
    assert "base: 1 strings" in out and "complete" not in out
    assert "Third Party Code (a third party's)" in out and "Kit/Sdk.xcframework (a third party's)" in out


def test_a_real_english_text_beats_a_key_standing_in_for_it(tmp_path):
    """A key with English in one place only is never given the key as its base text from another;
    in one folder the later file wins, as iOS (en.lproj over Base.lproj)."""
    out = _ios(tmp_path, {"App/en.lproj/L.strings": '"x" = "X"; "y" = "Y";',
                          "App/de.lproj/L.strings": '"x" = "XX"; "y" = "YY"; "del" = "%@ löschen";',
                          "W/en.lproj/L.strings": '"del" = "Delete %@";',
                          "W/de.lproj/L.strings": '"del" = "%@ löschen";'},
               {"string": [{"name": "x", "value": "X"}, {"name": "y", "value": "Y"}, {"name": "del", "value": "Delete %s"}]},
               {"string": [{"name": "x", "value": "XX"}, {"name": "y", "value": "YY"}, {"name": "del", "value": "%s löschen"}]})
    assert "placeholder differs" not in out and "complete (1): de" in out
    side = s.read_ios(_write(tmp_path / "b", {"A/Base.lproj/L.strings": '"a" = "Old";', "A/en.lproj/L.strings": '"a" = "New";'}))
    assert side.tables[s.BASE]["string", "a"] == {"": "New"}
    assert s.THIRD_PARTY.fullmatch("Third Party Code") and not s.THIRD_PARTY.fullmatch("ThirdPartyLogin")


def _write(root, files: dict[str, str]):
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(data, encoding="utf-8")
    return root


def test_no_key_stands_in_for_english_that_couldnt_be_read(tmp_path):
    """An unreadable development-language file may hold the English: no key stands in for it."""
    out = _ios(tmp_path, {"A/en.lproj/L.strings": '"greet" = "Hello %@"',  # no ";": malformed
                          "A/de.lproj/L.strings": '"greet" = "Hallo %@";',
                          "W/de.lproj/L.strings": '"greet" = "Hallo %@";'},
               {"string": [{"name": "greet", "value": "Hello %s"}]},
               {"string": [{"name": "greet", "value": "Hallo %s"}]})
    assert "A/en.lproj/L.strings (unreadable)" in out and "placeholder differs" not in out
    assert s.numbered("50% off %d") == "50% off %1$d" == s.numbered("50% off %1$d")
    out = _ios(tmp_path / "2", {"A/en.lproj/L.strings": '"a" = "A";', "A/fr.lproj/L.strings": '"a" = "Ah"',
                                "A/de.lproj/L.strings": '"a" = "Ah"; "Delete" = "Löschen";'},
               {"string": [{"name": "a", "value": "A"}]})
    assert "1 missing: Delete" in _line(out, "base: ")  # an unreadable French file hides no English
    assert s.numbered("%<d") == s.numbered("%d")
    assert s.numbered("50%ige %d") == "50%ige %1$d" == s.numbered("50%ige %1$d")
