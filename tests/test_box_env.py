"""A box's environment is main's for the same tool, minus the written list (box.DIFFERENCES). Each route's box is
checked in its own test, through box_env.check."""

import pytest
from box_env import check, differences, pair

from harmonify.system import box

MAIN = {"PATH": "/opt/tool/bin:/usr/bin:/bin", "LANG": "en_US.UTF-8", "TERM": "xterm", "USER": "u", "HOME": "/home/u",
        "TMPDIR": "/tmp", "ANTHROPIC_API_KEY": "sk-secret", "HTTPS_PROXY": "http://u:pw@proxy.corp:8080",
        "MAVEN_PASSWORD": "repo-secret", "JAVA_HOME": "/opt/jdk"}
OWN = {"HOME": "/box/home", "TMPDIR": "/box/home/tmp"}


def _pair(policy):
    try:
        return pair(MAIN, policy)
    except NotImplementedError:  # the Windows box says its own (its lane)
        pytest.skip("this OS's box doesn't give its environment yet")


@pytest.mark.parametrize("net", ["none", "fetch"])
def test_a_box_started_from_mains_environment_differs_only_by_the_written_list(net):
    policy = box.Policy(env=box.like_main(MAIN, OWN), net=net, hosts=("example.org",) if net == "fetch" else ())
    boxed, main = _pair(policy)
    check(boxed, main)
    assert boxed["PATH"] == MAIN["PATH"] and boxed["JAVA_HOME"] == "/opt/jdk" and boxed["HOME"] == "/box/home"
    assert "ANTHROPIC_API_KEY" not in boxed and "MAVEN_PASSWORD" not in boxed
    assert boxed.get("HTTPS_PROXY", "").startswith("http://127.0.0.1:") is (net == "fetch")  # harmonify's own only


def test_a_build_keeps_its_repository_logins_and_a_box_built_from_scratch_fails_the_check():
    boxed, main = _pair(box.Policy(env=box.like_main(MAIN, OWN, keep_secrets=True)))
    check(boxed, main, keep_secrets=True)
    assert boxed["MAVEN_PASSWORD"] == "repo-secret"
    with pytest.raises(AssertionError, match="ANTHROPIC_API_KEY"):
        check(boxed, main)  # a secret kept where the route didn't say so
    scratch, main = _pair(box.Policy(env={"PATH": "/usr/bin:/bin", **OWN}))  # a box built from scratch
    assert set(differences(scratch, main)) == {"JAVA_HOME", "LANG", "PATH", "TERM", "USER"}
    with pytest.raises(AssertionError, match="outside box.DIFFERENCES"):
        check(scratch, main)
    check(scratch, main, also={k: "a route's own, with why" for k in ("JAVA_HOME", "LANG", "PATH", "TERM", "USER")})


def test_the_written_list_names_its_classes():
    assert {box.difference(n) for n in ("TMPDIR", "https_proxy", "HOME", "JAVA_TOOL_OPTIONS", "SSH_AUTH_SOCK",
                                        "CLAUDE_CODE_OAUTH_TOKEN")} == {"temp", "proxy", "home", "box", "secrets"}
    assert not any(box.difference(n) for n in ("PATH", "LANG", "JAVA_HOME", "ANDROID_HOME", "SSL_CERT_FILE", "USER"))
    assert box.difference("SHLVL") == box.difference("__CF_USER_TEXT_ENCODING") == "box"
