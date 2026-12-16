"""The start questions of `harmonify migrate`, asked inline before the live screen opens: the test account when a
migration is made, and on a continue whatever is due again. A question comes with the code that honours its
answer. The record keeps only states (`record["answers"]`), never a secret value: the values it holds are each
test account's label and server (`test_accounts`), which the AI is told as they are."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from harmonify import config, messages, terminal
from harmonify.android import repos
from harmonify.android.withhold import Withheld
from harmonify.messages import Key, t
from harmonify.migration import fix, records, secrets
from harmonify.migration.layout import Migration
from harmonify.migration.secrets import Account
from harmonify.system import secret_store
from harmonify.terminal import blocks, keys

SHORT = 6  # under this harmonify can't mask a value (masking's minimum)
HIDDEN = "••••••"  # a password's ✓ line: never its length
_NO_ANSWER = object()


def _what(field: str) -> Key:
    return Key("start.what_user" if field == "user" else "start.what_password")


def _value(field: str, prompt: str, timeout: float | None, said: list[str]) -> str | None | object:
    """One value, checked as it is given, then its ✓ line; None for an empty user name (no account), "" for a password
    the user says the login doesn't have, _NO_ANSWER at the timeout. What it says besides goes in `said` too."""
    while True:
        # no answer: no account for now. The field goes once answered; an accepted value leaves its ✓ line
        typed = terminal.text(prompt, timeout=timeout, none=t("start.account_no")) if field == "user" else \
            terminal.secret(prompt, timeout=timeout, none=t("start.account_no"))
        if typed is None:
            return _NO_ANSWER
        if field == "user" and not typed:
            return None
        if not typed:  # asked, never assumed: Enter pressed too early must not save a login that can't sign in
            said.append(t("start.account_no_password"))
            yes = terminal.confirm(said[-1], default=False, esc_cancels=False, timeout=timeout, unanswered=None)
            if yes is None:
                return _NO_ANSWER
            if yes:
                return typed
            continue
        if (key := secrets.check_value(typed)) is None:
            if field == "user":
                terminal.answered(t("start.account_user_done"), typed)
            else:
                terminal.answered(t("start.account_password_done"), HIDDEN)
            if len(typed) < SHORT:
                said.append(t("start.account_short", what=_what(field)))
                blocks.say(said[-1])
            return typed
        said.append(t(key, what=_what(field)))
        blocks.say(said[-1])


def _account(timeout: float | None, chosen: str) -> tuple[str, Account | None]:
    """The user name, then the password twice, the server and what it's for; ("given", account), ("none", None) for an
    empty user name, or ("default", None) when a prompt times out. `chosen`: the answer on the test account question's
    ✓ line, printed just before; given with nothing else said (nor a Ctrl+Z), that line and the fields' become one,
    with the user name."""
    said: list[str] = []
    seen = keys.continued()
    user = _value("user", t("start.account_user"), timeout, said)
    if user is None or user is _NO_ANSWER:
        return ("none", None) if user is None else ("default", None)
    while True:
        password = _value("password", t("start.account_password"), timeout, said)
        if password is _NO_ANSWER:
            return "default", None
        if not password:
            return "given", Account(str(user), "", _server(timeout), _label(timeout))
        again = terminal.secret(t("start.account_again"), timeout=timeout, none=t("start.account_no"))
        if again is None:
            return "default", None
        if again == password:
            if not said and keys.continued() == seen:
                terminal.collapse([(t("start.account_done"), chosen), (t("start.account_user_done"), str(user)),
                                   (t("start.account_password_done"), HIDDEN)], t("start.account_done"), str(user))
            return "given", Account(str(user), str(password), _server(timeout), _label(timeout))
        said.append(t("start.account_mismatch"))
        blocks.say(said[-1])


def _server(timeout: float | None) -> str:
    """The server the app asks for before its login, "" when left empty or unanswered (the account is given all the
    same). Not a secret: its ✓ line shows it. One the phones can't be typed is refused and asked again."""
    while True:
        typed = terminal.text(t("start.account_server"), timeout=timeout, none=t("start.account_server_none"))
        server = (typed or "").strip()
        if not server:
            return ""
        if secrets.check_value(server) is None:
            terminal.answered(t("start.account_server_done"), server)
            return server
        blocks.say(t("start.account_server_bad"))


def _label(timeout: float | None) -> str:
    """What the account is for (a service, a role), "" when left empty or unanswered: the AI is told it, so it tries
    each account where it belongs. Not a secret: its ✓ line shows it."""
    label = messages.printable(terminal.text(t("start.account_label"), timeout=timeout,
                                             none=t("start.account_label_none")) or "").strip()[:secrets.MAX_CHARS]
    if label:
        terminal.answered(t("start.account_label_done"), label)
    return label


def account_answers(state: str, accounts: list[Account]) -> dict[str, object]:
    """The record's answers for a test account question's answer. Given accounts always set `test_accounts` (each
    one's label and server) and `test_server` (the first's, "" for none), so accounts given again replace those
    given before."""
    if not accounts:
        return {"test_account": state}
    return {"test_account": state, "test_server": accounts[0].server,
            "test_accounts": [{"label": a.label, "server": a.server} for a in accounts]}


def _said(state: str) -> None:
    if state == "none":
        blocks.say(t("start.account_none"))
    elif state == "default":
        blocks.say(t("start.account_later"))


def ask_account(provider: str) -> tuple[str, list[Account]]:
    """The timed test account question: (the answer's state, the accounts given). `provider`: the run's AI's."""
    timeout = config.question_timeout()
    yes = terminal.confirm(t("start.account_ask"), default=False, details=t("start.account_why", provider=provider),
                           esc_cancels=False, timeout=timeout, unanswered=None, warn=[t("start.account_warn")],
                           yes=t("start.account_yes"), done=t("start.account_done"),
                           answers=(t("term.yes"), t("start.account_done.none")))
    state, account = ("default", None) if yes is None else _account(timeout, t("term.yes")) if yes else ("none", None)
    if yes is not False:  # a plain no: its ✓ line says it
        _said(state)
    return state, _more([account] if account is not None else [], timeout)


def _more(accounts: list[Account], timeout: float | None) -> list[Account]:
    """After a given account, further ones while the user says yes (no answer: no); none after no account."""
    while accounts and terminal.confirm(t("start.account_another"), default=False, esc_cancels=False, timeout=timeout,
                                        details=t("start.account_another_why"), done=t("start.account_another_done"),
                                        answers=(t("term.yes"), t("term.no"))):
        state, account = _account(timeout, t("term.yes"))
        if account is None:
            break
        accounts.append(account)
    return accounts


def ask_service(found: tuple[str, ...], provider: str, switching: bool = False) -> str:
    """May the AI read the project's service settings files (asked only when there are some): "allowed", "refused" or
    "default" (no answer). Asked when the migration is made (its source/ is made once), and again for the new company
    when --ai switches one that allowed them (`switching`: a no keeps the migration on its AI)."""
    files = terminal.printable(", ".join(found))
    yes = terminal.confirm(t("start.service_ask"), default=False, esc_cancels=False,
                           details=t("start.service_why", files=files, provider=provider),
                           timeout=config.question_timeout(), unanswered=None,
                           warn=[t("start.service_warn", files=files, provider=provider)], done=t("start.service_done"),
                           answers=(t("start.service_done.allowed"),
                                    t("start.service_done.not_switched" if switching else "start.service_done.kept")))
    return "allowed" if yes else "refused" if yes is False else "default"


def ask_new(provider: str, withheld: Withheld | None = None) -> tuple[dict[str, object], list[Account]]:
    """A new migration's questions: the answers for `scaffold.create` and the accounts (put by the caller once the
    migration has its id). `withheld`: the project's scan, for the service settings question."""
    state, accounts = ask_account(provider)
    answers = account_answers(state, accounts)
    if withheld is not None and withheld.service:
        answers["service_configs"] = ask_service(withheld.service, provider)
    return answers, accounts


def due(answers: object, stored: Callable[[], bool]) -> str | None:
    """What a continue asks about the test account: "timed" (never answered, or no answer last time), "untimed" (given
    but gone from the password store: only the user can fix it, so no timeout), else None."""
    state = answers.get("test_account", "default") if isinstance(answers, dict) else "default"
    if state == "given":
        return None if stored() else "untimed"
    return None if state == "none" else "timed"


def put(mid: str, accounts: list[Account]) -> None:
    """Keeps newly given accounts; a store that can't be written is said, and the run still uses them."""
    try:
        secrets.put_accounts(mid, accounts)
    except secret_store.SecretStoreError as e:
        blocks.say(t("start.account_store_failed", error=e))
    else:
        blocks.say(t("start.account_saved" if len(accounts) == 1 else "start.accounts_saved"))


def ask_continue(m: Migration, record: dict[str, object], provider: str) -> tuple[dict[str, object], list[Account]]:
    """Re-offers what is due and puts newly given accounts. Returns the answers to write (in `prepare`, under the run
    lock) and the accounts for the run, read from the store once, while the user is here (a locked store prompts now,
    not mid-run). A store that can't be read says so and offers the same choice as missing accounts. Not called while
    a continued finish is pending."""
    mid = str(record.get("id", ""))
    answers = record.get("answers")
    accounts: list[Account] = []
    unreadable = False
    if isinstance(answers, dict) and answers.get("test_account") == "given":
        try:
            accounts = secrets.get_accounts(mid)  # []: missing or damaged
        except secret_store.SecretStoreError:
            unreadable = True
    asked = due(answers, lambda: bool(accounts))
    if asked is None:
        # the store's entries are written first: a stop before the record leaves the record's labels and servers old
        stale = accounts and secrets.test_accounts(record) != [{"label": a.label, "server": a.server} for a in accounts]
        return (account_answers("given", accounts) if stale else {}), accounts
    if asked == "timed":
        state, accounts = ask_account(provider)
    else:
        why = t("secrets.store_unreadable") if unreadable else t("start.account_missing", name=m.name)
        give = terminal.menu(t("start.account_again_ask"), [t("start.account_give"), t("start.account_without")],
                             default=0, esc_cancels=False, note=why, done=t("start.account_done"),
                             answers=(t("start.account_give"), t("start.account_done.none")))
        state, account = _account(None, t("start.account_give")) if give == 0 else ("none", None)
        if state == "none" and give == 0:  # a plain "without": its ✓ line says it
            blocks.say(t("start.account_none"))
        accounts = _more([account] if account is not None else [], None)
    if accounts:
        put(mid, accounts)
    return account_answers(state, accounts), accounts


def finish_accounts(m: Migration) -> list[Account]:
    """For a continued finish: the test accounts read quietly, with no question (missing or an unreadable store =
    none), when the secret scan hasn't run yet, so the mask and the scan still include them."""
    if any(r.get("type") == "secret-scan" for r in fix.this_run(records.read(m))):  # a fix run scans again
        return []
    try:
        return secrets.get_accounts(str(config._load(m.record_file).get("id", "")))
    except (secret_store.SecretStoreError, config.ConfigError):
        return []


def ask_repositories(root: Path, app: str, have: dict[str, str],
                     again: frozenset[str] = frozenset()) -> tuple[str | None, dict[str, str]]:
    """The private repositories' logins harmonify can supply and doesn't hold, each timed, typed hidden. `root`:
    original/ (or the project as given); `have`: the answers stored before; `again`: names asked whatever holds them.
    Returns the answers' state ("given", "skipped", "default"; None when nothing was asked) and the new values (put by
    the caller once the migration has its id)."""
    found = repos.private(root)
    pending = repos.to_ask(found, have, again)
    if not pending:
        return None, {}
    timeout = config.question_timeout()
    given: dict[str, str] = {}
    unanswered = skipped = False
    for repo, names in pending:
        blocks.say(t("repos.intro", app=terminal.printable(app), host=repo.host))
        for name in names:
            value = terminal.secret(t("repos.ask", name=name), timeout=timeout)
            if value is None:
                unanswered = True
            elif value:
                given[name] = value
            else:
                skipped = True
    if unanswered or skipped:
        blocks.say(t("repos.skipped"))
    return ("given" if given else "default" if unanswered else "skipped"), given


def put_repositories(mid: str, have: dict[str, str], given: dict[str, str]) -> None:
    """Keeps newly given logins with the earlier ones; a store that can't be written says why (the build then asks
    again when a repository refuses it)."""
    if not given:
        return
    try:
        secrets.put_repositories(mid, have | given)
    except secret_store.SecretStoreError as e:
        blocks.say(str(e))
