import pytest

from harmonify import channel


@pytest.mark.parametrize("version, en, zh", [  # one build per channel
    ("0.48.0a20261215", "0.48.0 Nightly (2026-12-15)", "0.48.0 每夜版（2026-12-15）"),
    ("0.48.0b1", "0.48.0 Beta", "0.48.0 测试版"),
    ("0.48.0", "0.48.0", "0.48.0"),
    ("0.48.0.dev412", "0.48.0 development build", "0.48.0 开发版"),
    ("0.0.0.dev0", "development copy", "开发副本"),
    ("1.0.0rc1", "1.0.0rc1", "1.0.0rc1"),  # a form no channel makes: shown as it is
])
def test_the_version_says_its_channel_in_each_language(version, en, zh):
    assert (channel.label(version, "en"), channel.label(version, "zh")) == (en, zh)


def test_a_version_s_builds_come_before_it_and_after_the_one_before():
    ordered = ["0.47.3", "0.48.0.dev412", "0.48.0.dev413", "0.48.0a20261215", "0.48.0a20261216", "0.48.0b1",
               "0.48.0b2", "0.48.0", "0.48.1.dev1", "0.49.0"]
    assert sorted(reversed(ordered), key=channel.order) == ordered
