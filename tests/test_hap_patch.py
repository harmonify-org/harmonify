import json
import zipfile

import pytest

from harmonify.migration import hap_patch


def test_as_update_lowers_the_version_in_a_copy_only(tmp_path):
    hap = tmp_path / "entry-default-unsigned.hap"
    with zipfile.ZipFile(hap, "w") as z:
        z.writestr("module.json", json.dumps({"app": {"versionCode": 7, "versionName": "1.2",
                                                     "minCompatibleVersionCode": 7}}))
        z.writestr("pack.info", json.dumps({"summary": {"app": {"version": {"code": 7, "name": "1.2"}}}}))
        z.writestr(zipfile.ZipInfo("resources.index"), b"\0raw", compress_type=zipfile.ZIP_STORED)
    before = hap.read_bytes()
    assert hap_patch.lower_version(hap, tmp_path / "low.hap") == 6
    with zipfile.ZipFile(tmp_path / "low.hap") as z:
        assert json.loads(z.read("module.json"))["app"]["versionCode"] == 6
        assert json.loads(z.read("module.json"))["app"]["minCompatibleVersionCode"] == 6
        assert json.loads(z.read("pack.info"))["summary"]["app"]["version"]["code"] == 6
        assert z.getinfo("resources.index").compress_type == zipfile.ZIP_STORED
    assert hap.read_bytes() == before


def test_a_copy_without_a_version_to_lower_is_refused(tmp_path):
    for i, entries in enumerate(({"module.json": {"app": {"versionCode": 0}}, "pack.info": {}},
                                 {"module.json": {"app": {"versionCode": 7}}})):
        hap = tmp_path / f"{i}.hap"
        with zipfile.ZipFile(hap, "w") as z:
            for name, data in entries.items():
                z.writestr(name, json.dumps(data))
        with pytest.raises(ValueError):
            hap_patch.lower_version(hap, tmp_path / f"{i}-low.hap")
