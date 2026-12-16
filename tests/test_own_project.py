"""A migration into the customer's own HarmonyOS project: which folders it takes, what its copy leaves out and gets back."""

import json
import os
import shutil
import stat

import pytest

from harmonify import config, terminal
from harmonify.android import project as project_reader
from harmonify.migration import layout, own_project, scaffold
from harmonify.toolchain import baseline, json5

from test_index import make
from test_install import CHOICE_FIRST, OWN
from test_migrate import FLUTTER, Harness, project
from test_wiring import tools_config

SIGNED = OWN % CHOICE_FIRST


def harmony(root, module="entry", profile=None, **files):
    """A native HarmonyOS project as DevEco Studio lays it out, its one app module in ./<module>."""
    files = {"build-profile.json5": profile or '{ "app": { "products": [ { "name": "default" } ] },\n'
                                               f'  "modules": [ {{ "name": "{module}", "srcPath": "./{module}" }} ] }}\n',
             "AppScope/app.json5": '{\n  "app": {\n    "bundleName": "com.mine.notes", // ours\n    "vendor": \'me\',\n  }\n}\n',
             f"{module}/src/main/module.json5": '{ "module": { "name": "%s", "type": "entry" } }\n' % module,
             "oh-package.json5": '{ "name": "notes", "dependencies": {} }\n'} | files
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return root


def test_a_native_harmonyos_project_is_taken_by_its_bundle_name(tmp_path):
    assert own_project.accept(harmony(tmp_path / "Notes")) == "com.mine.notes"


@pytest.mark.parametrize(("made", "key"), [
    (lambda top: top, "migrate.into_not_project"),  # an empty folder
    (lambda top: harmony(top / "ohos", **{"../pubspec.yaml": FLUTTER}), "migrate.into_shell"),  # a Flutter app's ohos/
    (lambda top: harmony(top, **{"oh-package.json5": '{ "dependencies": { "@rnoh/react-native-openharmony": "0.72.0" } }'}),
     "migrate.into_shell"),
    (lambda top: harmony(top, module="phone"), "migrate.into_no_entry"),
    # a member named twice: which one DevEco Studio and harmonify read isn't sure to be the same
    (lambda top: harmony(top, profile='{ "app": { "products": [ { "name": "default" } ] }, "app": { "products": [] },\n'
                                      '  "modules": [ { "name": "entry", "srcPath": "./entry" } ] }\n'),
     "migrate.into_not_project"),
    (lambda top: harmony(top, **{"AppScope/app.json5": '{ "app": { "bundleName": "com.mine.notes" },\n'
                                                       '  "app": { "bundleName": "com.other.notes" } }\n'}),
     "migrate.into_not_project"),
])
def test_a_folder_harmonify_cant_add_to_is_refused_with_its_reason(tmp_path, made, key):
    (tmp_path / "Given").mkdir()
    with pytest.raises(config.ConfigError) as e:
        own_project.accept(made(tmp_path / "Given"))
    assert e.value.key == key


def signed(product, *configs):
    """build-profile.json5 with these (name, material) signing configs, its default product choosing `product`."""
    return json.dumps({"app": {"signingConfigs": [{"name": n, "type": "HarmonyOS", "material": m} for n, m in configs],
                               "products": [{"name": "default"} | ({"signingConfig": product} if product else {})]},
                       "modules": [{"name": "entry", "srcPath": "./entry"}]})


def test_the_signing_files_a_project_names_are_found_whatever_they_are_called(tmp_path):
    """Every signing file a project's configs name is kept out of the AI's copy; one outside it is hidden in place."""
    away = tmp_path / "keys/release.p12"
    mine = {"storeFile": "sign/my.p12", "certpath": "sign/odd-name.cer", "profile": "sign/p.p7b"}
    given = harmony(tmp_path / "Notes", profile=signed("mine", ("mine", mine), ("store", {"storeFile": str(away)})),
                    **{"sign/my.p12": "x", "sign/odd-name.cer": "x", "sign/p.p7b": "x", "sign/material/ac/1": "x",
                       "../keys/release.p12": "x"})
    assert sorted(own_project.signing_files(given)) == ["sign/material", "sign/my.p12", "sign/odd-name.cer", "sign/p.p7b"]
    # with the material folder beside it, there or not yet: one made later is hidden from the next round too
    assert own_project.signing_outside(given) == [str(away.resolve()), str(away.resolve().parent / "material")]


def test_a_project_names_signing_by_the_config_its_default_product_chooses(tmp_path):
    material = {"storeFile": "sign/my.p12", "certpath": "sign/my.cer", "profile": "sign/p.p7b"}
    assert own_project.names_signing(harmony(tmp_path / "A", profile=signed("mine", ("mine", material)))) is True
    assert own_project.names_signing(harmony(tmp_path / "B", profile=signed(None, ("default", material)))) is False


def test_the_copy_loses_its_signing_settings_and_the_finished_project_gets_them_back(tmp_path):
    """The AI and builds never see the signing settings; the finished project gets them back unless the bundle changed."""
    given = harmony(tmp_path / "Notes", profile=SIGNED)
    name = json.dumps("com.mine.notes")
    for n, (bundle, now) in enumerate(((None, "com.mine.notes"), ("com.mine.notes", "com.mine.notes"),
                                       ("com.signed.notes", "com.signed.notes"))):
        m = make(f"Notes_2026112{n}-100000")
        app = m.work / "migrated"
        shutil.copytree(given, app)
        (app / "entry/build").mkdir()
        assert own_project.prepare(m.data, app, bundle) == "com.mine.notes"
        assert json5.has_signing((app / "build-profile.json5").read_text(encoding="utf-8")) is False
        assert (app / "AppScope/app.json5").read_text(encoding="utf-8") == \
            (given / "AppScope/app.json5").read_text(encoding="utf-8").replace(name, json.dumps(now))
        assert not (app / "entry/build").exists()

        layout.write_record(m, layout.open(m.folder)[1] | {
            "into": {"project": str(given), "bundle": "com.mine.notes", "withheld": []}, "run": {"bundle": now}})
        own_project.give_back(m, app)
        back = (app / "build-profile.json5").read_text(encoding="utf-8")
        assert (back == SIGNED) if now == "com.mine.notes" else (json5.has_signing(back) is False)


@pytest.mark.parametrize("own_signing", [False, True])
def test_a_new_migration_starts_from_a_copy_without_the_projects_signing_files(tmp_path, monkeypatch, own_signing):
    """The AI's copy has no signing files, passwords folder, signing settings or links out; the original is unchanged."""
    # a real build needs the HarmonyOS tools: only what it learns, the lowest API the project's app package names
    monkeypatch.setattr(own_project, "first_build", lambda data, app: baseline.learned(data, 12))
    tools_config(tmp_path)
    top = tmp_path / "Notes"
    profile = signed("mine", ("mine", {"storeFile": str(top / "sign/my.p12")}))
    given = harmony(top, profile=profile, **{"sign/my.p12": "x", "sign/material/x": "x", "entry/fixed.ets": "x"})
    (given / "entry/fixed.ets").chmod(0o444)
    (tmp_path / "away.txt").write_text("x", encoding="utf-8")
    try:
        (given / "entry/away.txt").symlink_to(tmp_path / "away.txt")
    except OSError:  # Windows without the right to make links: the rest still holds
        pass
    read = project_reader.read(project(tmp_path / "Cool"))

    m, _ = scaffold.create(read, read.variants[0], None, "com.x", run={}, into=given, own_signing=own_signing)

    app = m.work / "migrated"
    assert (app / "AppScope/app.json5").is_file()
    assert not os.path.lexists(app / "sign/my.p12") and not os.path.lexists(app / "sign/material")
    assert json5.has_signing((app / "build-profile.json5").read_text(encoding="utf-8")) is False
    assert (app / "entry/fixed.ets").stat().st_mode & stat.S_IWUSR
    assert not os.path.lexists(app / "entry/away.txt")
    record = layout.open(m.folder)[1]
    assert record["into"]["bundle"] == "com.mine.notes"
    assert record.get("project_signing") == ("own" if own_signing else None)
    assert (given / "sign/my.p12").is_file() and (given / "sign/material/x").is_file()
    assert (given / "build-profile.json5").read_text(encoding="utf-8") == profile
    (given / "entry/fixed.ets").chmod(0o644)  # Windows can't delete a read-only file with the temp folder


@pytest.mark.parametrize(("args", "answer", "asked", "skips"), [
    ((), None, 1, False),  # the question left at its first answer: every feature tried on the phones
    ((), 1, 1, True),  # its second answer
    (("--skip-existing",), None, 0, True),  # answered ahead of time: not asked
])
def test_a_new_into_migration_records_whether_to_skip_what_the_app_already_has(tmp_path, monkeypatch, capsys, args,
                                                                                answer, asked, skips):
    """What the customer answered at the start is in the migration's own record, where a later continue reads it."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(own_project, "first_build", lambda data, app: baseline.learned(data, 12))
    menus = []  # this one-app project asks no other menu
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: menus.append(options) or (
        k["default"] if answer is None else answer))

    code, out = migrate(project(tmp_path / "Cool"), "--into", harmony(tmp_path / "Notes"), *args)

    assert code == 0 and len(migrate.runs) == 1, out
    assert [len(options) for options in menus] == [2] * asked
    record = layout.open(migrate.runs[0][0].folder)[1]
    assert record["into"].get("skip_existing") == (True if skips else None)
    assert own_project.skips(record) is skips
