"""Setup step 3: region, download servers and proxy (each question saves its own keys)."""

from __future__ import annotations

from harmonify.setup import Ctx, Outcome, Step


def region(ctx: Ctx) -> Outcome:
    """China download servers, the proxy (with its login when it asks for one), and the company certificate only
    when even this computer's trusted certificates fail a download server (a network that inspects HTTPS)."""
    from harmonify.system import network

    if not (network.ask_china() and network.ask_proxy()):
        return "skipped"
    if "untrusted" in network.probe_all(network.download_hosts()).values():
        network.ask_certificate()
    return "done"


STEPS = [Step(3, "setup.step.3", region)]
