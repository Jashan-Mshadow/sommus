"""Frames → detector → tracker → rules → the event bus. Measures what it costs: frames per second processed and
detector milliseconds per frame (`stats`).

    uv run --extra camera python -m sommus.nodes.camera.adapter <video file or rtsp url> [--model yolo11n.pt]
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import time
from dataclasses import dataclass, field

from sommus import events
from sommus.nodes.camera.rules import Rules
from sommus.nodes.camera.tracks import Tracker


@dataclass
class Stats:
    frames: int = 0
    detect_ms: list[float] = field(default_factory=list)
    started: float = field(default_factory=time.monotonic)
    labels: dict[str, int] = field(default_factory=dict)

    def describe(self, model: str, device: str) -> str:
        wall = time.monotonic() - self.started
        median = statistics.median(self.detect_ms) if self.detect_ms else 0.0
        top = ", ".join(f"{k} {v}" for k, v in sorted(self.labels.items(), key=lambda kv: -kv[1])[:6])
        slowest = max(self.detect_ms or [0])
        return (
            f"{model} on {device}: {self.frames} frames in {wall:.1f} s ({self.frames / wall:.1f} fps), "
            f"detector median {median:.0f} ms, max {slowest:.0f} ms. Seen: {top or 'nothing'}."
        )


class CameraAdapter:
    def __init__(self, bus: events.EventBus, detector, tracker: Tracker | None = None, rules: Rules | None = None):
        self.bus, self.detector = bus, detector
        self.tracker, self.rules = tracker or Tracker(), rules or Rules()
        self.stats = Stats()
        self.enabled = True  # the hard off switch

    async def feed(self, t: float, frame) -> list[events.Event]:
        if not self.enabled:
            return []
        start = time.monotonic()
        found = await asyncio.to_thread(self.detector, frame)
        self.stats.detect_ms.append((time.monotonic() - start) * 1000)
        self.stats.frames += 1
        for d in found:
            self.stats.labels[d.label] = self.stats.labels.get(d.label, 0) + 1
        published = self.rules.step(t, self.tracker.update(t, found))
        for event in published:
            await self.bus.publish(event)
        return published

    async def run(self, source: str, fps: float = 2.0, width: int = 640) -> None:
        from sommus.nodes.camera.frames import frames

        for t, frame in frames(source, fps=fps, width=width):
            await self.feed(t, frame)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source")
    parser.add_argument("--model", default="yolo11n.pt")
    parser.add_argument("--fps", type=float, default=30.0, help="sample rate; high = measure the ceiling")
    args = parser.parse_args()
    from sommus.nodes.camera.detector import Detector

    bus = events.EventBus()
    bus.subscribe(events.Event, lambda e: print(e.describe()))
    detector = Detector(args.model)
    adapter = CameraAdapter(bus, detector)
    asyncio.run(adapter.run(args.source, fps=args.fps))
    print(adapter.stats.describe(detector.name, detector.device))


if __name__ == "__main__":
    main()
