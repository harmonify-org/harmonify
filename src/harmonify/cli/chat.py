"""harmonify chat <NAME> [--ai AI]: the customer and the AI work on a migration's open issues. A finished
migration opens its list, where they type what they want (a question, a plan first, the change itself) and one key
has everything still open worked on without them; one that hasn't finished is continued or fixed as they choose. It
is `harmonify migrate`'s continue with that one choice made, so every start check, lock and consent is migrate's."""
from __future__ import annotations

from harmonify.cli import migrate


def run(args: list[str]) -> int:
    return migrate.run(args, chat=True)
