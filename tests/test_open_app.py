import json

from harmonify.agent.hmfy.harmonyos import installed_bundles, main_ability


def dump(main, entry, abilities):
    """`bm dump -n` prints the bundle name, then the bundle's JSON."""
    mods = [{"moduleName": entry, "mainElementName": main,
             "abilityInfos": [{"name": n, "moduleName": entry, "visible": v, "type": 1} for n, v in abilities]}]
    return "com.x:\n" + json.dumps({"mainEntry": entry, "hapModuleInfos": mods})


def test_main_ability_short_and_qualified_names():
    # Files lists its main ability by the plain name; Photos by a short name whose real name is qualified
    assert main_ability(dump("MainAbility", "phone", [("MainAbility", True)])) == ("phone", "MainAbility")
    photos = dump("MainAbility", "phone_photos", [("CastAbility", False), ("com.huawei.hmos.photos.MainAbility", True)])
    assert main_ability(photos) == ("phone_photos", "com.huawei.hmos.photos.MainAbility")


def test_main_ability_none_for_unknown_or_hidden():
    assert main_ability("error: failed to get information and the parameters may be wrong.") is None
    assert main_ability(dump("MainAbility", "m", [("MainAbility", False)])) is None


def test_installed_bundles_filter():
    out = "ID: 100:\n\tcom.huawei.hmos.files\n\tcom.huawei.hmos.photos\n\tcom.huawei.hmos.filemanager\n"
    assert installed_bundles(out, "") == ["com.huawei.hmos.filemanager", "com.huawei.hmos.files", "com.huawei.hmos.photos"]
    assert installed_bundles(out, "FILE") == ["com.huawei.hmos.filemanager", "com.huawei.hmos.files"]
