import json
import shutil

import pytest

from harmonify import config, terminal
from harmonify.messages import t
from harmonify.cli import start
from harmonify.migration import index, layout, records, secrets
from harmonify.migration.secrets import Account
from harmonify.system import secret_store

from test_index import make


def ledger():
    try:
        return json.loads(config.config_file().read_text()).get("secret_names", [])
    except FileNotFoundError:
        return []


def test_secrets_go_with_the_last_copy_and_a_failed_delete_finishes_later(monkeypatch):
    """The test account goes with its migration's last copy; an unreachable store keeps the entry for the next remove."""
    config.config_dir()
    a = make("Cool_20261024-100000")
    mid = layout.open(a.folder)[1]["id"]
    entry_name = secrets.name(mid, secrets.ACCOUNT)
    secret_store.put(entry_name, json.dumps({"user": "tester", "password": "secret-1"}))  # saved before the server
    assert secrets.get_accounts(mid) == [Account("tester", "secret-1", "")]
    given = [Account("tester@example.com", "p@ss w0rd", "https://new.example")]
    secrets.put_accounts(mid, given)
    assert secrets.get_accounts(mid) == given
    # given again on a continue that stopped before its record was written: the server saved with it wins
    old = {"id": mid, "answers": {"test_account": "given", "test_server": "https://old.example"}}
    assert start.ask_continue(a, old, "OpenAI") == (start.account_answers("given", given), given)
    assert start.ask_continue(a, {"id": mid, "answers": start.account_answers("given", given)}, "OpenAI") == ({}, given)
    assert entry_name in ledger()

    b = layout.Migration(a.folder.with_name("Cool_20261024-100001"))  # a copy: the same id
    shutil.copytree(a.folder, b.folder)
    by_folder = {e.folder: e for e in index.entries()}
    index.delete(by_folder[a.folder])
    assert secrets.has_account(mid) and entry_name in ledger()  # the copy still needs it

    def unreachable(name):
        raise secret_store.SecretStoreError("The password store could not be written: DBusException.")

    fake_remove = secret_store._remove  # conftest's fake store
    monkeypatch.setattr(secret_store, "_remove", unreachable)
    with pytest.raises(config.ConfigError) as e:
        index.delete(by_folder[b.folder])
    assert e.value.key == "remove.secrets_failed" and not b.folder.exists()
    [left] = index.views()
    assert left.state == "missing" and secrets.has_account(mid) and entry_name in ledger()

    monkeypatch.setattr(secret_store, "_remove", fake_remove)  # reachable again
    index.delete(left.entry, folder=False)
    assert index.views() == [] and not secrets.has_account(mid) and entry_name not in ledger()



def test_the_ledger_names_an_entry_before_its_value(monkeypatch):
    """The ledger lists a name before its value is written, so a failure never leaves a value uninstall can't find."""
    def refused(name, value):
        raise secret_store.SecretStoreError("The password store could not be written: DBusException.")

    monkeypatch.setattr(secret_store, "_write", refused)
    with pytest.raises(secret_store.SecretStoreError):
        secrets.put_accounts("abc", [Account("tester", "secret-1")])
    assert secrets.name("abc", secrets.ACCOUNT) in ledger()


def test_several_test_accounts_each_get_an_entry_and_go_together():
    """Each account gets its own entry, read back in order; giving fewer later or forgetting deletes the rest."""
    config.config_dir()
    mid = "abc"
    three = [Account("reader", "pass-1", "", "NewsBlur"), Account("admin", "pass-2", "https://a.example", "admin"),
             Account("x" * 200, "y" * 200, "https://" + "s" * 192, "管" * 200)]  # the longest each field takes
    secrets.put_accounts(mid, three)
    assert secrets.get_accounts(mid) == three
    assert [n for n in ledger() if n.startswith("migration-abc-")] == [
        "migration-abc-test-account", "migration-abc-test-account-2", "migration-abc-test-account-3"]
    secrets.put_accounts(mid, three[:1])
    assert secrets.get_accounts(mid) == three[:1] and len([n for n in ledger() if "abc-test" in n]) == 1
    secrets.put_accounts(mid, three[:2])
    secrets.forget(mid)
    assert secrets.get_accounts(mid) == [] and not [n for n in ledger() if "abc-test" in n]


def test_more_test_accounts_are_asked_while_the_user_says_yes(monkeypatch):
    """After a given account, "another?" until no; the record keeps each label and server in order."""
    answers = iter([True, True, False])
    monkeypatch.setattr(terminal, "confirm", lambda question, **k: next(answers))
    given = iter([("given", Account("a", "p", "", "NewsBlur")), ("given", Account("b", "q", "https://s", ""))])
    monkeypatch.setattr(start, "_account", lambda timeout, chosen: next(given))
    state, accounts = start.ask_account("OpenAI")
    assert state == "given" and [a.user for a in accounts] == ["a", "b"]
    assert start.account_answers(state, accounts) == {"test_account": "given", "test_server": "",
                                                      "test_accounts": [{"label": "NewsBlur", "server": ""},
                                                                        {"label": "", "server": "https://s"}]}
    answers = iter([True, True])
    given = iter([("given", Account("a", "p")), ("none", None)])
    assert start.ask_account("OpenAI") == ("given", [Account("a", "p")])
    answers = iter([False])
    assert start.ask_account("OpenAI") == ("none", [])  # no account: never "another?"


def test_what_is_asked():
    """Only what Android's text input can type is taken, and a continue asks only what is due."""
    every = "".join(map(chr, range(0x20, 0x7F)))  # printable ASCII, %s " \ $ and the space included
    assert secrets.check_account(every, every) is None and secrets.check_account("a%sb", '"\\$ x') is None
    for user, password in (("测试", "secret-1"), ("tab\there", "secret-1"), ("tester", "new\nline"),
                           ("x" * 201, "secret-1")):
        assert secrets.check_account(user, password), (user, password)
    assert secrets.check_account("demo", "") is None  # a login with no password
    stored, missing = (lambda: True), (lambda: False)
    assert start.due({"test_account": "default"}, stored) == "timed"
    assert start.due(None, stored) == "timed"  # made before the question existed
    assert start.due({"test_account": "given"}, missing) == "untimed"
    assert start.due({"test_account": "given"}, stored) is None
    assert start.due({"test_account": "none"}, missing) is None


def test_a_continued_finish_reads_the_account_quietly(monkeypatch):
    """A continued finish reads the account for its mask and scan without a question, and not at all after the scan."""
    monkeypatch.setattr(terminal, "is_interactive", lambda: False)  # any question raises NotATerminal
    m = make("Cool_20261024-100000")
    mid = layout.open(m.folder)[1]["id"]
    assert start.finish_accounts(m) == []  # forgotten already (killed after the forget)
    secrets.put_accounts(mid, [Account("tester", "secret-1")])
    assert start.finish_accounts(m) == [Account("tester", "secret-1")]
    records.append(m, "secret-scan", sync=True, found=[], checked=2)
    assert start.finish_accounts(m) == []
    records.append(m, "fix", sync=True)  # --fix: its finish scans again, with the account
    assert start.finish_accounts(m) == [Account("tester", "secret-1")]


def test_the_account_prompts(monkeypatch, capsys):
    """Refused values and mismatches are asked again; a timeout is no answer, and an empty password needs a yes."""
    def script(*answers):
        it = iter(answers)
        monkeypatch.setattr(terminal, "text", lambda prompt, **k: next(it))
        monkeypatch.setattr(terminal, "secret", lambda prompt, **k: next(it))
        monkeypatch.setattr(terminal, "confirm", lambda question, **k: next(it))

    script("测试", "tester@example.com", "", False, "abc", "abd", "pass1", "pass1", " https://demo.example.org/stable ",
           "")
    given = Account("tester@example.com", "pass1", "https://demo.example.org/stable")
    assert start._account(60, "Yes") == ("given", given)
    # the server is copied to the record: the AI and the report read it there
    with monkeypatch.context() as mp:
        mp.setattr(start, "ask_account", lambda provider: ("given", [given]))
        assert start.ask_new("OpenAI")[0] == {"test_account": "given", "test_server": "https://demo.example.org/stable",
                                              "test_accounts": [{"label": "", "server": "https://demo.example.org/stable"}]}
    out = capsys.readouterr().out
    assert out.count("can't type this user name") == 1 and "differ" in out
    assert "fewer than 6 characters" in out
    script("demo", "", True, "https://demo.example.org/stable", None)  # no password: still a server, a label
    assert start._account(60, "Yes") == ("given", Account("demo", "", "https://demo.example.org/stable"))
    script("demo", "", None)
    assert start._account(60, "Yes") == ("default", None)
    script("")
    assert start._account(60, "Yes") == ("none", None)
    script("tester", "secret-1", None)
    assert start._account(60, "Yes") == ("default", None)
    for server in ("", None):  # left empty, or left to time out: the account is given all the same
        script("tester", "secret-1", "secret-1", server, server)
        assert start._account(60, "Yes") == ("given", Account("tester", "secret-1"))
    long = "https://a.example/" + "x" * 230  # refused and asked again, never cut short
    script("tester", "secret-1", "secret-1", long, "服务器.example", "https://a.example", " 管理员 admin ")
    assert start._account(60, "Yes") == ("given", Account("tester", "secret-1", "https://a.example", "管理员 admin"))


def test_an_unreadable_store_is_not_called_a_lost_account(monkeypatch):
    """On continue, a locked store says so; only an account really gone from the store is called lost."""
    def locked(name):
        raise secret_store.SecretStoreError("The password store could not be read: locked.")

    titles = []
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: titles.append(k["note"]) or 1)  # continue without
    m = make("Cool_20261024-100000")
    record = {"id": layout.open(m.folder)[1]["id"], "answers": {"test_account": "given"}}
    monkeypatch.setattr(secret_store, "get", locked)
    assert start.ask_continue(m, record, "OpenAI") == ({"test_account": "none"}, [])
    monkeypatch.setattr(secret_store, "get", lambda name: None)  # gone
    start.ask_continue(m, record, "OpenAI")
    assert titles == [t("secrets.store_unreadable"), t("start.account_missing", name=m.name)]


def test_forgetting_what_was_never_saved_never_reaches_the_store(monkeypatch):
    """Removing or finishing a migration with no test account never reaches the password store."""
    def unreachable(*a):
        raise AssertionError("the password store was used")

    monkeypatch.setattr(secret_store, "_remove", unreachable)
    monkeypatch.setattr(secret_store, "backend", unreachable)
    config.config_dir()
    m = make("Cool_20261024-100000")
    secrets.forget(layout.open(m.folder)[1]["id"])
    [entry] = index.entries()
    index.delete(entry)
    assert index.views() == [] and not m.folder.exists()


def test_the_start_questions_name_the_runs_own_provider(monkeypatch):
    """A GPT run's test account and service settings questions say OpenAI, never Anthropic."""
    said: list[str] = []
    monkeypatch.setattr(start.terminal, "confirm", lambda *a, **k: said.append(k["details"]) or False)
    start.ask_account("OpenAI")
    start.ask_service(("app/google-services.json",), "OpenAI")
    assert len(said) == 2 and all("OpenAI" in s and "Anthropic" not in s for s in said)


def test_the_clear_offer_clears_only_harmonifys_apps_and_defaults_to_keep(monkeypatch, capsys):
    """At done, the clear offer clears only apps proven harmonify's on connected phones, defaults to keep, asks once."""
    from harmonify.cli import clear_offer
    from harmonify.devices import matching, phone_state
    from harmonify.migration import installs

    config.config_dir()
    ran, asked, answers = [], [], []
    updated = {("hm1", "com.cool"): "111", ("hm2", "com.cool"): "999", ("hm3", "com.cool"): "111"}  # hm2: user's

    def shell(device, command):
        if command.startswith("bm dump -n "):
            return f'"updateTime": {updated.get((device.serial, command.split()[-1]), "")}'
        ran.append((device.serial, command))
        return "clean bundle data files successfully.\n" if command.startswith("bm clean") else "Success\n"

    def confirm(question, **k):
        if not asked:  # DevEco installs the user's own build on hm1 while the question waits
            updated["hm1", "com.cool"] = "222"
        asked.append(k)
        return answers.pop(0)

    monkeypatch.setattr(phone_state, "_shell", shell)
    monkeypatch.setattr(matching, "listed", lambda kind, details=True, udids=False: [
        matching.Device(kind, s, matching.READY[kind]) for s in {"harmonyos": ("hm1", "hm2", "hm3"),
                                                                 "android": ("emulator-5554",)}[kind]])
    monkeypatch.setattr(terminal, "confirm", confirm)

    def migration(name, typed=True):
        m = make(name)
        for serial in ("hm1", "hm2", "hm3"):
            installs.remember("harmonyos", serial, "com.cool", m.name, "111")
        records.append(m, "original-app", installed=True, device="emulator", why="")
        if typed:
            for phone, serial, app in (("harmonyos", "hm1", "com.cool"), ("harmonyos", "hm1", "com.user.notes"),
                                       ("harmonyos", "hm2", "com.cool"), ("android", "emulator", "com.cool.debug"),
                                       ("android", "phone9", "com.cool")):
                records.append(m, "account", phone=phone, serial=serial, field="user", app=app, ok=True)
        return m

    m = migration("Cool_20261024-100000")
    answers.append(True)
    clear_offer.ask(m)
    assert asked[0]["default"] is False and asked[0]["unanswered"] is None
    assert ran == [("hm3", "bm clean -n com.cool -d")]
    out = capsys.readouterr().out
    assert "com.user.notes" in out and "phone9" in out and out.count("Log out of") == 2  # hm1's notes, hm2's build
    assert "Didn't clear com.cool on the HarmonyOS phone hm1" in out and "emulator" not in out
    assert [r["answer"] for r in records.read(m) if r["type"] == "clear-offer"] == ["clear"]
    clear_offer.ask(m)  # asked once
    assert len(asked) == 1

    updated["hm1", "com.cool"] = "111"
    m = migration("Cool_20261024-100001")
    ran.clear()
    answers += [None, False]
    clear_offer.ask(m)  # no answer: kept, nothing recorded, so asked again
    assert not ran and not [r for r in records.read(m) if r["type"] == "clear-offer"]
    clear_offer.ask(m)
    assert len(asked) == 3 and not ran
    assert [r["answer"] for r in records.read(m) if r["type"] == "clear-offer"] == ["keep"]

    records.append(m, "fix", sync=True)  # --fix: asked again only when the fix run typed the account again
    clear_offer.ask(m)
    assert len(asked) == 3
    records.append(m, "account", phone="harmonyos", serial="hm1", field="user", app="com.cool", ok=True)
    answers.append(False)
    clear_offer.ask(m)
    assert len(asked) == 4 and not ran

    clear_offer.ask(migration("Cool_20261024-100002", typed=False))  # no test account typed: never asked
    assert len(asked) == 4 and not ran


def test_ctrl_c_ends_the_clear_question_but_never_the_forget(monkeypatch):
    """Ctrl+C ends the done screen's clear question, but a second one can't cut short deleting the test account."""
    import signal

    from harmonify.cli import clear_offer, migrate
    from harmonify.migration import agent_loop

    forgot = []

    def question(m):
        raise KeyboardInterrupt  # the first Ctrl+C, at the question

    def forget(mid):
        signal.raise_signal(signal.SIGINT)  # the second one, while the store is slow (Windows' Ctrl+C is SIGINT too)
        forgot.append(mid)

    before = {s: signal.getsignal(s) for s in agent_loop.SIGNALS}
    monkeypatch.setattr(clear_offer, "ask", question)
    monkeypatch.setattr(secrets, "forget", forget)
    m = make("Cool_20261024-100000")
    try:
        with pytest.raises(KeyboardInterrupt):
            migrate.offer_then_forget(m, layout.open(m.folder)[1])
    finally:
        for s, handler in before.items():
            signal.signal(s, handler)
    assert forgot == [layout.open(m.folder)[1]["id"]]


def test_the_report_names_what_each_test_account_was_for():
    """The report names what each test account was for and its server; without a label nothing is invented."""
    from harmonify.report import facts

    config.config_dir()
    m = make("Feeds_20261208-100000")
    base = json.loads(m.record_file.read_text())
    layout.write_record(m, base | {"answers": {"test_account": "given", "test_server": "https://a.example"}})
    assert facts._account_row(m).lines == ["You gave a test account; the AI never had it typed.",
                                           "The server you gave for it: https://a.example"]
    layout.write_record(m, base | {"answers": {"test_account": "given", "test_accounts": [
        {"label": "NewsBlur", "server": ""}, {"label": "", "server": "https://rss.example"}]}})
    records.append(m, "account", phone="harmonyos", serial="hm1", field="user", app="com.feeds", ok=True, n=2)
    row = facts._account_row(m)
    assert row.lines[1:] == ["1. NewsBlur", "2. no use given, server https://rss.example"]
    assert row.lines[0].startswith("You gave 2 test accounts. The AI had harmonify type them 1 times, into: ")
    assert "Change their passwords now" in row.action


def test_hmfy_type_account_takes_which_account_last(monkeypatch):
    """`hmfy type-account user X Y [N]` and `hmfy src-type-account user [N]`: N goes to harmonify as `n`; without it
    nothing is sent (account 1); a number below 1 or an extra word is refused before anything is asked."""
    from harmonify.agent.hmfy import harmonyos

    asked = []
    monkeypatch.setattr(harmonyos, "_ask", lambda request, **a: asked.append(a) or (True, "typed"))
    harmonyos.type_account("harmonyos", ["user", "10", "20", "2"])
    harmonyos.type_account("harmonyos", ["password", "10", "20"])
    harmonyos.type_account("android", ["user", "3"])
    assert asked == [{"phone": "harmonyos", "field": "user", "x": 10, "y": 20, "n": 2},
                     {"phone": "harmonyos", "field": "password", "x": 10, "y": 20},
                     {"phone": "android", "field": "user", "n": 3}]
    for phone, a in (("harmonyos", ["user", "10", "20", "0"]), ("android", ["user", "1", "2"]),
                     ("harmonyos", ["user", "10", "20", "2", "3"])):
        with pytest.raises(SystemExit):
            harmonyos.type_account(phone, a)
    assert len(asked) == 3


def test_the_account_typed_into_the_ios_simulator(monkeypatch, capsys):
    """An account typed into the run's iOS Simulator is never called logged in, and the offer lists no Android device."""
    from harmonify import messages
    from harmonify.cli import clear_offer, migrate
    from harmonify.devices import matching
    from harmonify.migration import installs
    from harmonify.report import facts

    config.config_dir()
    udid = "CCCCCCCC-0000-0000-0000-000000000001"
    m = make("Brew_20261105-100000")
    layout.write_record(m, json.loads(m.record_file.read_text()) | {"answers": {"test_account": "given"}})
    records.append(m, "account", phone="ios", serial=udid, field="password", app="com.example.Brew", ok=True)
    assert secrets.device_text("ios", udid, "en") == "the iOS Simulator"
    assert secrets.where_typed(m) == []  # deleted: logged in nowhere
    assert migrate._account_lines(m) == [messages.render("en", "end.account_typed_simulator")]
    assert "the iOS Simulator" in facts._account_row(m).lines[0]
    two = {"test_account": "given", "test_accounts": [{"label": "Admin"}, {"label": "Reader"}]}
    layout.write_record(m, json.loads(m.record_file.read_text()) | {"answers": two})
    assert migrate._account_lines(m) == [messages.render("en", "end.account_typed_simulator_many")]  # about both
    layout.write_record(m, json.loads(m.record_file.read_text()) | {"answers": {"test_account": "given"}})
    listed = []
    monkeypatch.setattr(matching, "listed", lambda kind, details=True, udids=False: listed.append(kind) or [])
    monkeypatch.setattr(terminal, "confirm", lambda *a, **k: pytest.fail("nothing to clear"))
    clear_offer.ask(m)
    assert listed == [] and capsys.readouterr().out == ""
    installs.remember("harmonyos", "hm1", "com.brew", m.name, "111")  # the migrated app: its phone only
    records.append(m, "account", phone="harmonyos", serial="hm1", field="user", app="com.brew", ok=True)
    assert migrate._account_lines(m) == [messages.render("en", "end.account_typed", where=secrets.where_text(
        [(secrets.device_text("harmonyos", "hm1", "en"), "com.brew")], "en"))]
    clear_offer.ask(m)
    assert listed == ["harmonyos"] and "iOS Simulator" not in capsys.readouterr().out


def test_the_account_typed_into_the_iphone():
    """An account typed into the customer's iPhone stays named there until the run's end clears it; a failed clear too."""
    from harmonify import messages
    from harmonify.cli import migrate

    config.config_dir()
    m = make("Brew_20261105-110000")
    layout.write_record(m, json.loads(m.record_file.read_text()) | {"answers": {"test_account": "given"}})
    records.append(m, "account", phone="iphone", serial="00008101-000A", field="password", app="Brew", ok=True)
    assert secrets.where_typed(m) == [("your iPhone", "Brew")]  # the run still going: logged in there
    records.append(m, "original-removed", wiped=False, removed=True, device="00008101-000A", bundle="Brew")  # the keychain clear failed
    assert secrets.where_typed(m) == [("your iPhone", "Brew")]
    assert migrate._account_lines(m) == [messages.render("en", "end.account_typed", where=secrets.where_text([("your iPhone", "Brew")]))]
    records.append(m, "original-removed", wiped=True, removed=True, device="another iPhone", bundle="Brew")
    assert secrets.where_typed(m) == [("your iPhone", "Brew")]  # the same app removed from another iPhone
    records.append(m, "original-removed", wiped=True, removed=True, device="00008101-000A", bundle="Brew")  # a continue's end
    assert secrets.where_typed(m) == [] and secrets.where_typed(m, deleted=True) == [("your iPhone", "Brew")]
    assert migrate._account_lines(m) == [messages.render("en", "end.account_typed_iphone")]
    # typed while another app was in front: removing the original clears nothing there
    records.append(m, "account", phone="iphone", serial="00008101-000A", field="password", app="Notes", ok=True)
    records.append(m, "original-removed", wiped=True, removed=True, device="00008101-000A", bundle="Brew")
    assert secrets.where_typed(m) == [("your iPhone", "Notes")]
