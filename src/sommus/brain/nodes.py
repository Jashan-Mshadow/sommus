"""Connects to every node (an MCP server) and routes tool calls to the right one."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import os
import sys
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2
from mcp import Client, StdioServerParameters, types
from mcp.client.stdio import get_default_environment
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

from sommus.brain.later import Later
from sommus.brain.permissions import Policy, Tier
from sommus.config import ROOT, NodeConfig

MAX_RESULT_CHARS = 10_000
REMOTE_WAIT_SECONDS = 4.0  # how long a tool call waits for an asleep Mac before saying so


RECHECK_SECONDS = 60.0  # how often a connected Mac's tool list is looked at again

# Which Mac this request's Mac tools go to: "" = the main Mac (the Air), or a name from [deploy] macs ("pro").
# Set by Brain.handle from the request's words ("on my Pro") for the length of that one request.
TARGET_MAC: contextvars.ContextVar[str] = contextvars.ContextVar("target_mac", default="")


class RemoteNode:
    """A node on another machine — the Mac's tools, seen from the server — over MCP on the tailnet.

    One task owns the connection, because an MCP client must close in the task that opened it, and it
    reopens the connection after the Mac sleeps or `sommus node` restarts. The tool list is cached on
    disk, so while the laptop is asleep the brain still knows its tools and can say "the Mac is asleep"
    instead of acting as if they never existed.
    """

    def __init__(self, name: str, url: str, token: str, cache: Path):
        self.name, self.url, self.token, self.cache = name, url, token, cache
        self.client: Client | None = None
        self.error = "not connected yet"
        self._ready = asyncio.Event()
        self._lost = asyncio.Event()
        self._retry = asyncio.Event()

    def cached_tools(self) -> list[types.Tool]:
        with contextlib.suppress(OSError, ValueError):
            return [types.Tool.model_validate(t) for t in json.loads(self.cache.read_text())]
        return []

    async def run(self, on_tools: Callable[[str, list[types.Tool]], None]) -> None:
        delay = 5.0
        while True:
            try:
                headers = {"Authorization": f"Bearer {self.token}"}
                http = create_mcp_http_client(headers=headers, timeout=httpx2.Timeout(8.0, read=300.0))
                async with http, Client(streamable_http_client(self.url, http_client=http)) as client:
                    tools = (await client.list_tools()).tools
                    self._keep(tools, on_tools)
                    self.client, self.error, delay = client, "", 5.0
                    self._lost.clear()
                    self._ready.set()
                    while not self._lost.is_set():
                        # Look again every minute: a restarted `sommus live` adds tools the old list lacks
                        # (the fan's Bluetooth tools went unseen, 2026-11-09), and a dead link shows up here.
                        with contextlib.suppress(TimeoutError):
                            await asyncio.wait_for(self._lost.wait(), RECHECK_SECONDS)
                            break
                        fresh = (await asyncio.wait_for(client.list_tools(), 15)).tools
                        if [t.name for t in fresh] != [t.name for t in tools]:
                            tools = fresh
                            self._keep(tools, on_tools)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.error = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
            finally:
                self.client = None
                self._ready.clear()
            self._retry.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._retry.wait(), delay)
            delay = min(delay * 2, 60.0)

    def _keep(self, tools: list[types.Tool], on_tools: Callable[[str, list[types.Tool]], None]) -> None:
        with contextlib.suppress(OSError):
            self.cache.parent.mkdir(parents=True, exist_ok=True)
            self.cache.write_text(json.dumps([t.model_dump(mode="json") for t in tools]))
        on_tools(self.name, tools)

    async def connected(self, wait: float = REMOTE_WAIT_SECONDS) -> Client | None:
        if self.client:
            return self.client
        self._retry.set()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._ready.wait(), wait)
        return self.client

    def drop(self) -> None:
        """A call failed: the connection is probably gone (the Mac slept). Reconnect."""
        self.client = None  # so the retry waits for a fresh connection instead of reusing the dead one
        self._ready.clear()
        self._lost.set()


@dataclass(frozen=True)
class ToolOutput:
    """What a tool produced: API content blocks, a text summary for logs, and whether it failed."""

    blocks: list[dict[str, Any]]
    text: str
    is_error: bool

    @classmethod
    def failure(cls, message: str) -> ToolOutput:
        return cls([{"type": "text", "text": message}], message, True)


@dataclass(frozen=True)
class NodeTool:
    node: str
    tool: types.Tool
    tier: Tier


def asleep(tool_name: str) -> ToolOutput:
    return ToolOutput.failure(
        f"{tool_name} runs on Jashan's MacBook, which isn't reachable right now (asleep, lid closed or "
        "offline). Tell him it'll work once the laptop is awake; don't try another tool for it."
    )


def other_mac_asleep(tool_name: str, mac: str) -> ToolOutput:
    label = MAC_LABELS.get(mac, mac)
    return ToolOutput.failure(
        f"{tool_name} was meant for Jashan's {label}, which isn't reachable right now (asleep, lid closed, or "
        f"`sommus node` isn't running there). Tell him; don't run it on another Mac instead."
    )


MAC_LABELS = {"pro": "MacBook Pro", "air": "MacBook Air"}


MAC_DOWN = "I can't reach your MacBook's tools right now. If you're on it, start Sommus live (or sommus node) there."


def plain_error(text: str) -> str:
    """A tool error said straight to Jashan (the fast path has no model to reword it): the asleep-Mac message is
    written for the model, so he gets a sentence meant for him instead."""
    if "isn't reachable right now" in text and "was meant for Jashan's" in text:
        label = text.split("was meant for Jashan's ", 1)[1].split(",", 1)[0]
        return f"I can't reach your {label} right now. Is it awake, with sommus node running?"
    if "isn't reachable right now" in text and "MacBook" in text:
        return MAC_DOWN
    if "isn't set up" in text or "Profile > Preferences" in text:
        return "That isn't set up yet."  # the setup steps are for the screen, never for his ears
    if text.startswith("Error executing tool"):
        return "That didn't work."
    if text.startswith("No tab matching"):
        return text.split("\n", 1)[0].replace("No tab matching", "No open tab matches")  # not every title read out
    return text


class NodeHub:
    def __init__(
        self,
        nodes: tuple[NodeConfig, ...],
        policy: Policy,
        cache_dir: Path | None = None,
        later: Later | None = None,
    ):
        self._node_configs = nodes
        self._policy = policy
        self._clients: dict[str, Client] = {}
        self._tools: dict[str, NodeTool] = {}
        self._remote: dict[str, RemoteNode] = {}
        self._other_macs: dict[tuple[str, str], RemoteNode] = {}  # (mac, node) → the same node on another Mac
        self._tasks: list[asyncio.Task] = []
        self._cache_dir = cache_dir or ROOT / "data" / "nodes"
        self.unreachable: dict[str, str] = {}  # node name → why
        self.later = later  # on the server: small Mac actions wait for the Mac instead of failing (later.py)
        self.caller: Any = None  # the Brain whose tool call is running: a scene runs its steps through it
        self._stack = AsyncExitStack()

    async def __aenter__(self) -> NodeHub:
        try:
            remote = [node for node in self._node_configs if node.url]
            if remote:  # all at once: one after another, an asleep Mac cost 6 s per node at startup
                await asyncio.gather(*(self._add_remote(node) for node in remote))
            for node in self._node_configs:
                if node.url:
                    continue
                params = StdioServerParameters(
                    command=sys.executable,
                    args=["-m", node.module],
                    env={**get_default_environment(), **node.env},
                )
                try:
                    await self.add(node.name, Client(params))
                except Exception as e:
                    # A device that's off or unplugged must not stop the brain: the rest
                    # of Sommus keeps working, and it says which node is missing.
                    self.unreachable[node.name] = str(e) or type(e).__name__
        except BaseException:
            await self._stack.aclose()
            raise
        return self

    async def __aexit__(self, *exc: object) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(BaseException):
                await task
        await self._stack.aclose()

    async def _add_remote(self, node: NodeConfig) -> None:
        remote = RemoteNode(node.name, node.url or "", os.environ.get("SOMMUS_NODE_TOKEN", ""),
                            self._cache_dir / f"{node.name}.json")  # fmt: skip
        self._remote[node.name] = remote
        self._register(node.name, remote.cached_tools())
        self._tasks.append(asyncio.create_task(remote.run(self._register)))
        for mac, url in node.other_macs:
            # The same tools, so its list isn't registered: the main Mac's names route here on request.
            other = RemoteNode(f"{node.name}@{mac}", url, os.environ.get("SOMMUS_NODE_TOKEN", ""),
                               self._cache_dir / f"{node.name}@{mac}.json")  # fmt: skip
            self._other_macs[(mac, node.name)] = other
            self._tasks.append(asyncio.create_task(other.run(lambda _name, _tools: None)))
        if await remote.connected(wait=6.0) is None:
            self.unreachable[node.name] = f"the Mac isn't reachable yet ({remote.error}); it connects when it wakes"

    def _register(self, name: str, tools: list[types.Tool]) -> None:
        """(Re)declare a remote node's tools: from the cache at start, then from the live list."""
        for tool in tools:
            owner = self._tools.get(tool.name)
            if owner and owner.node != name:
                continue  # a local node already defines it; the first one wins
            self._tools[tool.name] = NodeTool(name, tool, self._policy.tier_for(tool.name, tool.annotations))
        if tools and name in self._remote:
            self.unreachable.pop(name, None)

    async def call_on(self, node: str, tool_name: str, arguments: dict[str, Any]) -> ToolOutput:
        """Run a tool on one particular remote node, even when a local node shadows its name (the server
        copying the Mac's contacts through the Mac's own list_contacts)."""
        remote = self._remote.get(node)
        if remote is None:
            return ToolOutput.failure(f"No remote node '{node}'.")
        result = await self._call_remote(remote, tool_name, arguments)
        if result is None:
            return asleep(tool_name)
        text = "\n".join(b.text for b in result.content if isinstance(b, types.TextContent))
        return ToolOutput([{"type": "text", "text": text}], text, bool(result.is_error))

    def is_mac_tool(self, tool_name: str) -> bool:
        found = self._tools.get(tool_name)
        return found is not None and found.node in self._remote

    async def _on_every_mac(self, found: NodeTool, tool_name: str, arguments: dict[str, Any]) -> ToolOutput:
        """ "Both of them": the same Mac tool on the Air and on each other Mac, one line per Mac."""
        lines, failed = [], 0
        targets = [("air", self._remote[found.node])] + [
            (mac, remote) for (mac, node), remote in sorted(self._other_macs.items()) if node == found.node
        ]
        for mac, remote in targets:
            label = MAC_LABELS.get(mac, mac)
            result = await self._call_remote(remote, tool_name, arguments)
            if result is None:
                lines.append(f"{label}: not reachable right now.")
                failed += 1
                continue
            text = "\n".join(b.text for b in result.content if isinstance(b, types.TextContent)) or "(no output)"
            failed += bool(result.is_error)
            lines.append(text if text.startswith(f"{label}:") else f"{label}: {text}")  # get_battery names itself
        text = "\n".join(lines)
        return ToolOutput([{"type": "text", "text": text}], text, failed == len(targets))

    def _use_mac(self, mac: str) -> ToolOutput:
        """Point this request's Mac tools at another Mac. Runs in the brain's own task, so it sticks until
        Brain.handle resets it at the end of the request."""
        mac = mac.strip().lower().replace("macbook", "").strip()
        if mac in ("both", "all", "every", "*"):
            TARGET_MAC.set("*")
            text = "Mac tools now go to both Macs."
        elif mac in ("", "air", "main"):
            TARGET_MAC.set("")
            text = "Mac tools now go to the MacBook Air."
        elif mac in self.other_macs():
            TARGET_MAC.set(mac)
            text = f"Mac tools now go to the {MAC_LABELS.get(mac, mac)}."
        else:
            return ToolOutput.failure(f"No Mac called '{mac}'. Known: air, {', '.join(sorted(self.other_macs()))}.")
        return ToolOutput([{"type": "text", "text": text}], text, False)

    def other_macs(self) -> set[str]:
        return {mac for mac, _ in self._other_macs}

    def reachable(self, node: str) -> bool:
        remote = self._remote.get(node)
        return remote is None or remote.client is not None

    async def add(self, name: str, client: Client) -> None:
        """Connect a node. Public so tests can attach in-process servers."""
        await self._stack.enter_async_context(client)
        self._clients[name] = client
        for tool in (await client.list_tools()).tools:
            owner = self._tools.get(tool.name)
            # A tool on this machine beats a Mac tool of the same name: the server's own contacts work while the
            # Mac sleeps. Two local nodes defining one tool is still a mistake.
            if owner and owner.node not in self._remote:
                raise ValueError(f"Tool '{tool.name}' is defined by both '{owner.node}' and '{name}'.")
            self._tools[tool.name] = NodeTool(name, tool, self._policy.tier_for(tool.name, tool.annotations))

    @property
    def tools(self) -> list[NodeTool]:
        return sorted(self._tools.values(), key=lambda t: t.tool.name)

    def api_tools(self, core: tuple[str, ...] | set[str] = ()) -> list[dict[str, Any]]:
        """Tool definitions for the API, sorted so the prompt cache stays warm.

        When a core set is given, every other tool is marked defer_loading: it stays out of
        the prompt until tool search finds it, which is most of what a request costs.
        """
        tools = []
        for t in self.tools:
            if t.tier is Tier.BLOCKED:
                continue
            definition = {
                "name": t.tool.name,
                "description": t.tool.description or "",
                "input_schema": t.tool.input_schema,
            }
            if core and t.tool.name not in core:
                definition["defer_loading"] = True
            tools.append(definition)
        return tools

    def tier(self, tool_name: str) -> Tier | None:
        found = self._tools.get(tool_name)
        return found.tier if found else None

    async def call(self, tool_name: str, arguments: dict[str, Any]) -> ToolOutput:
        """Run a tool on whichever node owns it."""
        found = self._tools.get(tool_name)
        if found is None:
            return ToolOutput.failure(f"Unknown tool '{tool_name}'.")
        if tool_name == "use_mac" and found.node == "macs":
            return self._use_mac(str(arguments.get("mac", "")))
        mac = TARGET_MAC.get()
        if mac == "*" and found.node in self._remote:
            return await self._on_every_mac(found, tool_name, arguments)
        if mac and found.node in self._remote:
            other = self._other_macs.get((mac, found.node))
            if other is None:
                return ToolOutput.failure(f"Sommus doesn't know a Mac called '{mac}' (add it to [deploy] macs).")
            result = await self._call_remote(other, tool_name, arguments)
            if result is None:
                return other_mac_asleep(tool_name, mac)
        elif found.node in self._remote:
            result = await self._call_remote(self._remote[found.node], tool_name, arguments)
            if result is None:
                return self._wait_or_fail(found, arguments)
        else:
            try:
                result = await self._clients[found.node].call_tool(tool_name, arguments)
            except Exception as e:  # a crashed or disconnected node must not crash the brain
                return ToolOutput.failure(f"The {found.node} node failed: {e}")

        blocks: list[dict[str, Any]] = []
        texts: list[str] = []
        for block in result.content:
            if isinstance(block, types.TextContent):
                texts.append(block.text)
            elif isinstance(block, types.ImageContent):
                # Passed through as an image block, so the model actually sees it.
                blocks.append(
                    {"type": "image", "source": {"type": "base64", "media_type": block.mime_type, "data": block.data}}
                )
                texts.append(f"[{block.mime_type} image]")
        text = "\n".join(texts)
        if not text and result.structured_content is not None:
            text = json.dumps(result.structured_content)
        if len(text) > MAX_RESULT_CHARS:
            text = text[:MAX_RESULT_CHARS] + "\n[truncated]"
        text = text or "(no output)"
        if not blocks or any(t for t in texts if not t.startswith("[")):
            blocks.insert(0, {"type": "text", "text": text})
        return ToolOutput(blocks, text, bool(result.is_error))

    async def _call_remote(
        self, remote: RemoteNode, tool_name: str, arguments: dict[str, Any]
    ) -> types.CallToolResult | None:
        """The tool's result, or None when the Mac can't be reached."""
        if tool_name == "set_quiet":  # before the call: a goodnight counts here even when the Mac is asleep already
            from sommus import night

            with contextlib.suppress(OSError):
                night.note_quiet(arguments)
        for _ in range(2):
            client = await remote.connected()
            if client is None:
                return None
            try:
                return await client.call_tool(tool_name, arguments)
            except Exception as e:
                remote.drop()  # the Mac slept or its node server restarted: reconnect, then try once more
                remote.error = f"{type(e).__name__}: {e}"
        return None

    def _wait_or_fail(self, found: NodeTool, arguments: dict[str, Any]) -> ToolOutput:
        """The Mac is asleep: queue the call if it's a small reversible one that can happen later."""
        name = found.tool.name
        if self.later is None or found.tier is not Tier.REVERSIBLE or not self.later.can_wait(name):
            return asleep(name)
        self.later.add(found.node, name, arguments)
        hours = self.later.max_age.total_seconds() / 3600
        text = (
            f"Jashan's MacBook is asleep, so {name} is queued: it runs as soon as the laptop wakes (if that's "
            f"within {hours:g} hours), and he gets a Telegram message when it has. Tell him it's queued; don't "
            "try another tool for it."
        )
        return ToolOutput([{"type": "text", "text": text}], text, False)

    async def run_waiting(self) -> list[str]:
        """Run what waited for a Mac node that's reachable again. Returns what to tell Jashan."""
        if self.later is None:
            return []
        told = []
        for node in sorted(self.later.nodes()):
            remote = self._remote.get(node)
            if remote is None or remote.client is None:
                continue
            fresh, stale = self.later.take(node)
            done, failed = [], []
            for i, waiting in enumerate(fresh):
                result = await self._call_remote(remote, waiting.tool, waiting.args)
                if result is None:  # asleep again: the rest waits for next time
                    self.later.put_back(fresh[i:])
                    break
                if result.is_error:
                    reason = " ".join(b.text for b in result.content if isinstance(b, types.TextContent))
                    failed.append(f"{waiting.describe()}: {reason[:120]}")
                else:
                    done.append(waiting.describe())
            if done:
                told.append("Your MacBook woke up, so I did what was waiting: " + "; ".join(done) + ".")
            if failed:
                told.append("Waited for the MacBook but failed: " + "; ".join(failed))
            if stale:
                told.append("Dropped, the MacBook was asleep too long: " + "; ".join(w.describe() for w in stale) + ".")
        return told
