"""Loads config.toml. Secrets never live here — they go in .env."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from sommus.brain.permissions import Tier

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class NodeConfig:
    name: str
    module: str  # launched as `python -m <module>` over stdio
    env: dict[str, str] = field(default_factory=dict)
    where: str = ""  # "mac" = needs the Mac (apps, screen, Claude Code); "" = runs wherever the brain runs
    url: str | None = None  # set on the server for Mac nodes: reached over the tailnet instead of launched
    # On the server, the same Mac node on Jashan's other Macs: (("pro", url), ...). Calls go there only when a
    # request names that Mac ("on my Pro"); otherwise `url` (the Air, the always-on Mac) gets them.
    other_macs: tuple[tuple[str, str], ...] = ()


def role() -> str:
    """'server' on the always-on machine (set in its systemd unit), 'mac' everywhere else."""
    return os.environ.get("SOMMUS_ROLE", "mac")


def deploy(path: Path | None = None) -> dict:
    """[deploy]: where the server and the Mac's node server listen (tailnet addresses)."""
    return {
        "server_host": "100.101.226.81",
        "api_port": 8780,
        "mac_host": "100.76.57.64",
        "mac_port": 8790,
        "telegram": "server",
        "macs": {},
        **section("deploy", path),
    }


def this_mac() -> str:
    """'' on the main Mac (the Air, which runs `sommus live`), else its name from [deploy] macs: SOMMUS_MAC=pro in
    the Pro's .env. That Mac only serves its tools (`sommus node`); it never runs live mode."""
    return os.environ.get("SOMMUS_MAC", "").strip().lower()


def own_host(path: Path | None = None) -> str:
    """The tailnet address this Mac's `sommus node` listens on."""
    settings = deploy(path)
    mac = this_mac()
    if not mac:
        return settings["mac_host"]
    macs = settings.get("macs", {})
    if mac not in macs:
        raise SystemExit(f"SOMMUS_MAC={mac} but [deploy] macs in config.toml has no '{mac}' address.")
    return macs[mac]


@dataclass(frozen=True)
class Config:
    name: str
    user: str
    model: str
    effort: str
    max_steps: int
    max_steps_hard: int
    web_search: bool
    nodes: tuple[NodeConfig, ...]
    overrides: dict[str, Tier]
    data_dir: Path
    ask_before_destructive: bool = False
    core_tools: tuple[str, ...] = ()
    history_turns: int = 12
    fast_path: bool = True
    pin_tools: tuple[str, ...] = ()  # personal tools that wait for the PIN
    unlock_minutes: float = 10
    memory_path: Path | None = None  # long-term facts Sommus writes itself (brain/memory.py)
    diary_path: Path | None = None  # what happened each day, written overnight (brain/diary.py)


def section(name: str, path: Path | None = None) -> dict:
    """A raw config table, for interfaces with their own settings (e.g. [voice])."""
    path = path or Path(os.environ.get("SOMMUS_CONFIG", ROOT / "config.toml"))
    return tomllib.loads(path.read_text()).get(name, {})


def load(path: Path | None = None) -> Config:
    path = path or Path(os.environ.get("SOMMUS_CONFIG", ROOT / "config.toml"))
    raw = tomllib.loads(path.read_text())
    assistant = raw["assistant"]
    remote = deploy(path)
    on_server = role() == "server"

    def node(n: dict) -> NodeConfig:
        where = n.get("where", "")
        url = None
        others: tuple[tuple[str, str], ...] = ()
        if on_server and where == "mac":
            url = f"http://{remote['mac_host']}:{remote['mac_port']}/{n['name']}/mcp"
            others = tuple(
                (mac, f"http://{host}:{remote['mac_port']}/{n['name']}/mcp")
                for mac, host in sorted(remote.get("macs", {}).items())
            )
        env = {k: os.path.expandvars(v) for k, v in n.get("env", {}).items()}
        return NodeConfig(n["name"], n["module"], env, where, url, others)

    remembered = raw.get("memory", {})
    memory_path = Path(remembered["path"]).expanduser() if remembered.get("path") else None
    diary_path = Path(remembered["diary"]).expanduser() if remembered.get("diary") else None

    return Config(
        name=assistant["name"],
        user=assistant["user"],
        model=assistant["model"],
        effort=assistant.get("effort", "medium"),
        max_steps=assistant.get("max_steps", 20),
        max_steps_hard=assistant.get("max_steps_hard", 60),
        web_search=assistant.get("web_search", True),
        core_tools=tuple(assistant.get("core_tools", [])),
        history_turns=assistant.get("history_turns", 12),
        fast_path=assistant.get("fast_path", True),
        nodes=tuple(node(n) for n in raw.get("nodes", [])),
        overrides={tool: Tier(tier) for tool, tier in raw.get("permissions", {}).items()},
        data_dir=Path(os.environ.get("SOMMUS_DATA_DIR") or ROOT / "data"),
        ask_before_destructive=raw.get("safety", {}).get("ask_before_destructive", False),
        pin_tools=tuple(raw.get("security", {}).get("pin_tools", [])),
        unlock_minutes=float(raw.get("security", {}).get("unlock_minutes", 10)),
        memory_path=memory_path,
        diary_path=diary_path,
    )
