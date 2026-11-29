"""A second Mac (the M5 Pro): "... on my Pro" sends that request's Mac tools there; everything else stays on the Air."""

import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from sommus import config, devices
from sommus.brain import nodes
from sommus.brain.nodes import NodeHub, plain_error
from sommus.brain.permissions import Policy

REVERSIBLE = ToolAnnotations(read_only_hint=False, destructive_hint=False)


@pytest.mark.parametrize(
    ("text", "mac", "rest"),
    [
        ("turn the volume up on my pro", "pro", "turn the volume up"),
        ("Open Chrome on the MacBook Pro", "pro", "Open Chrome"),
        ("what's my pro's battery", "pro", "what's my battery"),
        ("mute my MacBook Pro", "pro", "mute"),
        ("lock the screen on my Air", "", "lock the screen"),  # the Air is the default Mac
        ("turn the volume up", "", "turn the volume up"),
    ],
)
def test_a_request_that_names_the_pro_is_for_the_pro(text, mac, rest):
    assert devices.which_mac(text) == (mac, rest)


@pytest.mark.parametrize(
    "text",
    [
        "what are the pros and cons of this",  # "pros" is not the Mac
        "I want to go pro at chess",
        "is the iPhone Pro worth it",
        "on my pro",  # nothing left to do: the model gets the whole sentence
    ],
)
def test_other_uses_of_pro_are_left_alone(text):
    assert devices.which_mac(text) == ("", text)


def test_an_unknown_mac_is_not_a_target():
    assert devices.which_mac("open Chrome on my pro", macs=()) == ("", "open Chrome on my pro")


def laptop(label: str) -> tuple[MCPServer, list[str]]:
    ran: list[str] = []
    mac = MCPServer("laptop", log_level="WARNING")

    @mac.tool(annotations=REVERSIBLE, structured_output=False)
    def set_volume(level: int) -> str:
        """Volume."""
        ran.append(f"{label} {level}")
        return f"{label} volume {level}"

    return mac, ran


class FakeRemote:
    """Stands in for RemoteNode: asleep while `client` is None."""

    def __init__(self, client=None):
        self.client = client
        self.error = ""

    async def connected(self, wait: float = 0):
        return self.client

    def drop(self) -> None:
        self.client = None


async def test_the_pro_gets_the_call_only_when_the_request_names_it():
    air_server, air_ran = laptop("air")
    pro_server, pro_ran = laptop("pro")
    async with NodeHub((), Policy()) as hub, Client(air_server) as air, Client(pro_server) as pro:
        hub._remote["laptop"] = FakeRemote(air)
        hub._register("laptop", (await air.list_tools()).tools)
        hub._other_macs[("pro", "laptop")] = FakeRemote(pro)
        assert hub.other_macs() == {"pro"}

        assert (await hub.call("set_volume", {"level": 30})).text == "air volume 30"
        token = nodes.TARGET_MAC.set("pro")
        try:
            assert (await hub.call("set_volume", {"level": 60})).text == "pro volume 60"
        finally:
            nodes.TARGET_MAC.reset(token)
        assert (await hub.call("set_volume", {"level": 10})).text == "air volume 10"
    assert air_ran == ["air 30", "air 10"] and pro_ran == ["pro 60"]


async def test_an_asleep_pro_says_so_and_never_falls_back_to_the_air():
    air_server, air_ran = laptop("air")
    async with NodeHub((), Policy()) as hub, Client(air_server) as air:
        hub._remote["laptop"] = FakeRemote(air)
        hub._register("laptop", (await air.list_tools()).tools)
        hub._other_macs[("pro", "laptop")] = FakeRemote(None)
        token = nodes.TARGET_MAC.set("pro")
        try:
            result = await hub.call("set_volume", {"level": 60})
        finally:
            nodes.TARGET_MAC.reset(token)
    assert result.is_error and "MacBook Pro" in result.text
    assert (
        plain_error(result.text) == "I can't reach your MacBook Pro right now. Is it awake, with sommus node running?"
    )
    assert air_ran == []


async def test_server_tools_ignore_the_target_mac():
    home = MCPServer("home", log_level="WARNING")

    @home.tool(annotations=REVERSIBLE, structured_output=False)
    def plug_on(name: str = "") -> str:
        """Plug."""
        return "Lamp's on."

    async with NodeHub((), Policy()) as hub:
        await hub.add("home", Client(home))
        token = nodes.TARGET_MAC.set("pro")
        try:
            assert (await hub.call("plug_on", {})).text == "Lamp's on."
        finally:
            nodes.TARGET_MAC.reset(token)


CONFIG = """
[assistant]
name = "Sommus"
user = "Jashan"
model = "claude-sonnet-5-5"

[deploy]
mac_host = "100.76.57.64"
mac_port = 8790
macs = { pro = "100.118.209.89" }

[[nodes]]
name = "laptop"
where = "mac"
module = "sommus.nodes.laptop.server"

[[nodes]]
name = "home"
module = "sommus.nodes.home.server"
"""


def test_the_server_knows_each_mac_node_on_the_pro_too(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text(CONFIG)
    monkeypatch.setenv("SOMMUS_ROLE", "server")
    cfg = config.load(path)
    by_name = {n.name: n for n in cfg.nodes}
    assert by_name["laptop"].url == "http://100.76.57.64:8790/laptop/mcp"
    assert by_name["laptop"].other_macs == (("pro", "http://100.118.209.89:8790/laptop/mcp"),)
    assert by_name["home"].other_macs == ()


def test_each_mac_serves_on_its_own_address(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text(CONFIG)
    monkeypatch.delenv("SOMMUS_MAC", raising=False)
    assert config.own_host(path) == "100.76.57.64"
    monkeypatch.setenv("SOMMUS_MAC", "pro")
    assert config.this_mac() == "pro" and config.own_host(path) == "100.118.209.89"
    monkeypatch.setenv("SOMMUS_MAC", "mini")
    with pytest.raises(SystemExit):
        config.own_host(path)


async def test_voice_tool_calls_go_to_the_mac_his_words_name(tmp_path):
    """Gemini Live calls get_battery itself; "on my MacBook Pro" in what he said must still send it to the Pro
    (2026-11-28: three asks in a row read the Air's battery)."""
    from fakes import FakeModel
    from fakes import config as test_config

    from sommus.brain.loop import Brain
    from sommus.brain.store import Store

    air_server, air_ran = laptop("air")
    pro_server, pro_ran = laptop("pro")
    async with NodeHub((), Policy()) as hub, Client(air_server) as air, Client(pro_server) as pro:
        hub._remote["laptop"] = FakeRemote(air)
        hub._register("laptop", (await air.list_tools()).tools)
        hub._other_macs[("pro", "laptop")] = FakeRemote(pro)
        brain = Brain(test_config(tmp_path), hub, Store(tmp_path / "t.db"), client=FakeModel(), voice=True)
        on_pro = await brain.call_tool("set_volume", {"level": 40}, "set the volume to 40 on my MacBook Pro")
        on_air = await brain.call_tool("set_volume", {"level": 20}, "set the volume to 20")
    assert on_pro.text == "pro volume 40" and on_air.text == "air volume 20"
    assert pro_ran == ["pro 40"] and air_ran == ["air 20"]
    assert nodes.TARGET_MAC.get() == ""  # nothing leaks into the next request


async def test_the_model_can_pick_a_mac_mid_request_and_compare_both():
    """ "What's the difference between my Air's and Pro's battery": Claude said the Pro wasn't a device it had."""
    air_server, _ = laptop("air")
    pro_server, _ = laptop("pro")
    async with Client(air_server) as air, Client(pro_server) as pro, NodeHub((), Policy()) as hub:
        hub._remote["laptop"] = FakeRemote(air)
        hub._register("laptop", (await air.list_tools()).tools)
        hub._other_macs[("pro", "laptop")] = FakeRemote(pro)
        await hub.add("macs", Client(devices.macs_node(hub.other_macs())))
        token = nodes.TARGET_MAC.set("")
        try:
            assert (await hub.call("set_volume", {"level": 1})).text == "air volume 1"
            assert (await hub.call("use_mac", {"mac": "pro"})).text == "Mac tools now go to the MacBook Pro."
            assert (await hub.call("set_volume", {"level": 2})).text == "pro volume 2"
            assert (await hub.call("use_mac", {"mac": "MacBook Air"})).text == "Mac tools now go to the MacBook Air."
            assert (await hub.call("set_volume", {"level": 3})).text == "air volume 3"
            assert (await hub.call("use_mac", {"mac": "mini"})).is_error
        finally:
            nodes.TARGET_MAC.reset(token)


@pytest.mark.parametrize(
    ("text", "mac_tool", "every"),
    [
        ("Can you set the brightness of both of them back to 90%?", True, True),
        ("turn the volume down on both my Macs", False, True),
        ("mute all my laptops", False, True),
        ("both of them are due tomorrow", False, False),  # not a Mac tool: "both" is something else
    ],
)
def test_both_means_every_mac(text, mac_tool, every):
    assert devices.every_mac(text, mac_tool) is every


async def test_both_runs_the_tool_on_each_mac_and_says_each_result(tmp_path):
    """22:17: "set the brightness of both of them back to 90%" did only the Air."""
    from fakes import FakeModel
    from fakes import config as test_config

    from sommus.brain.loop import Brain
    from sommus.brain.store import Store

    air_server, air_ran = laptop("air")
    pro_server, pro_ran = laptop("pro")
    async with Client(air_server) as air, Client(pro_server) as pro, NodeHub((), Policy()) as hub:
        hub._remote["laptop"] = FakeRemote(air)
        hub._register("laptop", (await air.list_tools()).tools)
        hub._other_macs[("pro", "laptop")] = FakeRemote(pro)
        brain = Brain(test_config(tmp_path), hub, Store(tmp_path / "t.db"), client=FakeModel(), voice=True)
        result = await brain.call_tool("set_volume", {"level": 90}, "set the volume of both of them back to 90")
        hub._other_macs[("pro", "laptop")] = FakeRemote(None)  # the Pro asleep
        half = await brain.call_tool("set_volume", {"level": 5}, "both of them to 5")
    assert result.text == "MacBook Air: air volume 90\nMacBook Pro: pro volume 90"
    assert air_ran == ["air 90", "air 5"] and pro_ran == ["pro 90"]
    assert half.text == "MacBook Air: air volume 5\nMacBook Pro: not reachable right now." and not half.is_error
