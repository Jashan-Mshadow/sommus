"""Read a log on one of Jashan's Macs through its `sommus node` (tailnet + node token): the nightly review uses it for
the Air's voice log, where requests that never reached the server (Gemini didn't call a tool, a call dropped as
overheard) are the only record.

    uv run --no-sync python scripts/mac-log.py                  # today's voice log on the Air, one line per utterance
    uv run --no-sync python scripts/mac-log.py --mac pro        # the Pro instead
    uv run --no-sync python scripts/mac-log.py --day 2026-11-28 --raw
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
LOG = "~/Documents/03_Technical_and_Projects/Active_Repos/sommus/data/voice.log"


async def tail(host: str, lines: int) -> str:
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client

    headers = {"Authorization": f"Bearer {os.environ['SOMMUS_NODE_TOKEN']}"}
    http = create_mcp_http_client(headers=headers, timeout=httpx2.Timeout(10.0, read=60.0))
    async with http, Client(streamable_http_client(f"http://{host}:8790/laptop/mcp", http_client=http)) as client:
        result = await client.call_tool("run_shell", {"command": f"tail -n {lines} {LOG}"})
    return "\n".join(b.text for b in result.content if hasattr(b, "text"))


def main() -> None:
    load_dotenv(ROOT / ".env")
    from sommus import config

    parser = argparse.ArgumentParser()
    parser.add_argument("--mac", default="air", help="air (default) or a name from [deploy] macs")
    parser.add_argument("--day", default=date.today().isoformat())
    parser.add_argument("--lines", type=int, default=3000)
    parser.add_argument("--raw", action="store_true")
    args = parser.parse_args()
    settings = config.deploy()
    host = settings["mac_host"] if args.mac == "air" else settings["macs"][args.mac]
    for line in asyncio.run(tail(host, args.lines)).splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not str(entry.get("at", "")).startswith(args.day):
            continue
        if args.raw:
            print(line)
            continue
        text = (entry.get("text") or entry.get("transcript") or "")[:90]
        tools = ",".join(entry.get("tools") or [])
        print(f"{str(entry.get('at', ''))[11:19]} | {text} | {entry.get('outcome', '')} | {tools}")


if __name__ == "__main__":
    main()
