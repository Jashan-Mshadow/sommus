"""Which device does a request that several could do: plain code, no model.

"Play music" or "set a timer" can happen on the Mac, on the server or on the iPhone. The device Jashan is talking
from goes first (the iPhone for /ask, the Mac for live mode); then the Mac, the server's own tools, and the phone
last, since it can only act while he is using the Action Button. A device that isn't available right now (the Mac
asleep, the phone not in use) is passed over. When none of them is, the request keeps its first choice, so the
reply is that device's own "couldn't reach it" instead of a guess.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable, Iterable

from sommus.brain.fastpath import Match

DEFAULT_ORDER = ("mac", "home", "server", "phone")
LABELS = {"mac": "Mac", "phone": "Phone", "home": "Home", "server": "Sommus"}


def order(here: str = "") -> list[str]:
    """The devices to try, the one he's talking from first."""
    return ([here] if here else []) + [d for d in DEFAULT_ORDER if d != here]


def device_of(node: str | None, mac_nodes: Iterable[str]) -> str:
    """'mac', 'phone', 'home' (the plugs) or 'server' for the node that owns a tool."""
    if node == "phone":
        return "phone"
    if node in set(mac_nodes):
        return "mac"
    if node == "home":
        return "home"
    return "server"


def pick(options: dict[str, Match], here: str, available: Callable[[str], bool]) -> Match | None:
    for device in order(here):
        if device in options and available(device):
            return options[device]
    return None


# "Turn the volume up on my Pro", "open Chrome on the MacBook Pro", "what's my Pro's battery": which of Jashan's Macs a
# request is for. Only the phrase is taken out, so the fast path and the model see a plain Mac request. The Air is
# the default Mac, so naming it just removes the phrase.
_MAC_PHRASE = re.compile(
    r"\s*,?\s*\b(?:on|to|from|for|with|in|using)\s+(?:my|the)\s+(?:mac\s*book\s+|mac\s+)?(pro|air)\b(?:\s+laptop)?"
    r"|\s*\bmy\s+(?:mac\s*book\s+)?(pro|air)(?:'s|s')"
    r"|\s*\b(?:the\s+|my\s+)?mac\s*book\s+(pro|air)\b(?:'s)?",
    re.IGNORECASE,
)


EVERY_MAC = "*"
_BOTH_MACS = re.compile(r"\b(?:both|all)\s+(?:of\s+)?(?:my\s+|the\s+)?(?:macs|macbooks|laptops|computers)\b", re.I)
_BOTH = re.compile(r"\bboth\b|\ball\s+(?:of\s+)?(?:my\s+|the\s+)?(?:macs|macbooks|laptops)\b", re.I)


_BOTH_PHRASE = re.compile(
    r"\s*,?\s*\b(?:on|for|of|from|in)\s+(?:both|all)\s+(?:of\s+)?(?:my\s+|the\s+)?(?:macs|macbooks|laptops|computers)\b",
    re.I,
)


def without_every_mac(text: str) -> str:
    """ "what's the battery on both my Macs" → "what's the battery": the fast path only claims plain requests
    (with the phrase left in, it went to Sonnet at $0.14, 2026-11-28)."""
    rest = re.sub(r"\s{2,}", " ", _BOTH_PHRASE.sub("", text)).strip()
    return rest or text


def every_mac(text: str, mac_tool: bool) -> bool:
    """ "On both my Macs" always; a bare "both" ("set the brightness of both of them to 90%") only when the tool is
    a Mac tool, where it can only mean the two Macs."""
    return bool(_BOTH_MACS.search(text) or (mac_tool and _BOTH.search(text)))


def which_mac(text: str, macs: Iterable[str] = ("pro",)) -> tuple[str, str]:
    """('pro', the request without "on my Pro") when it names one of the other Macs; ('', text) otherwise."""
    found = _MAC_PHRASE.search(text)
    if not found:
        return "", text
    name = next(g for g in found.groups() if g).lower()
    filler = " my " if found.group(2) else " "  # "my Pro's battery" → "my battery"
    rest = (text[: found.start()] + filler + text[found.end() :]).strip()
    rest = re.sub(r"\s{2,}", " ", rest)
    if name == "air":
        return "", rest or text
    if name not in set(macs) or not rest:
        return "", text
    return name, rest


TIMER_TITLE = re.compile(r"^Timer \((\d+(?:\.\d+)?) (min|hr)\)$")


def _timer_seconds(quick: Match) -> int | None:
    found = TIMER_TITLE.match(str(quick.args.get("title", "")))
    if not found:
        return None
    return round(float(found[1]) * (3600 if found[2] == "hr" else 60))


def _echo(result: str) -> str:
    return result


def options_for(quick: Match) -> dict[str, Match]:
    """The same request on each device that can do it; one entry means only one device can."""
    phone = None
    if quick.intent in ("play_pause", "next", "previous") and quick.tool == "media_control":
        wanted = str(quick.args.get("action", "play"))
        control = {"pause": "pause", "next": "next", "previous": "previous"}.get(wanted, "play")
        phone = Match(quick.intent, "phone_music", {"control": control}, phrase=_echo)
        return {"mac": quick, "phone": phone}
    if quick.intent == "open_app" and quick.tool == "open_app":
        phone = Match("open_app", "phone_open", {"app": quick.args.get("name", "")}, phrase=_echo)
        return {"mac": quick, "phone": phone}
    if quick.intent == "timer" and (seconds := _timer_seconds(quick)):
        phone = Match("timer", "phone_timer", {"seconds": seconds}, phrase=_echo)
        # set_reminder is the server's (a Telegram ping); without a server it falls back to the Mac's Reminders.
        return {"server": quick, "phone": phone}
    return {}


def route(quick: Match, here: str, available: Callable[[str], bool]) -> Match:
    """`quick` moved to the device that should do it, or unchanged."""
    options = options_for(quick)
    if len(options) < 2:
        return quick
    chosen = pick(options, here, available)
    if chosen is None or chosen is quick:
        return quick
    return dataclasses.replace(chosen, fallback=None, fallback_args=None)


def macs_node(others: Iterable[str]):
    """`use_mac`: lets the model pick which Mac the next Mac tools in this request run on. The switch itself happens
    in NodeHub.call (the tool's own server runs in another task, where the choice wouldn't stick)."""
    from mcp.server.mcpserver import MCPServer
    from mcp.types import ToolAnnotations

    names = ", ".join(sorted(others))
    server = MCPServer("macs", log_level="WARNING")

    @server.tool(
        description=(
            f"Jashan has two Macs: the Air (the default, at his desk, always on) and {names} (his daily laptop). "
            "Mac tools (battery, volume, brightness, apps, windows, files, screen) run on the Air unless you call "
            "this first. Call use_mac alone, then the Mac tool; the choice lasts for the rest of this request. "
            'To compare both Macs: use_mac("air"), the tool, use_mac("pro"), the tool. To do the same thing on both: '
            'use_mac("both"), then the tool once. `mac`: "air", "pro" or "both".'
        ),
        annotations=ToolAnnotations(read_only_hint=True),
        structured_output=False,
    )
    def use_mac(mac: str) -> str:
        return mac  # NodeHub.call replaces this with the real answer

    return server
