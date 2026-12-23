"""Frames from a webcam (its number), an RTSP URL or a video file, at `fps`, downscaled to `width`. In memory only."""

from __future__ import annotations

import time
from collections.abc import Iterator


def frames(
    source: int | str, fps: float = 2.0, width: int = 640, realtime: bool | None = None
) -> Iterator[tuple[float, object]]:
    """(seconds since start, BGR frame) at about `fps`. A file is read as fast as asked for unless `realtime`; a
    stream (rtsp://) is always real time and reconnects are left to the caller."""
    import cv2

    capture = cv2.VideoCapture(source)
    if not capture.isOpened():
        kind = "the webcam" if isinstance(source, int) else "a stream" if "://" in source else "a file"
        raise RuntimeError(f"Can't open the video source ({kind}).")
    stream = isinstance(source, int) or "://" in source
    realtime = stream if realtime is None else realtime
    native = capture.get(cv2.CAP_PROP_FPS) or 25.0
    step = max(1, round(native / fps)) if not stream else 1
    index, last, start = 0, -1e9, time.monotonic()
    try:
        while True:
            if not capture.grab():  # decoding is left for the frames that are used
                return
            t = time.monotonic() - start if stream else index / native
            index += 1
            if stream:
                if t - last < 1 / fps:
                    continue
            elif (index - 1) % step:
                continue
            ok, frame = capture.retrieve()
            if not ok:
                return
            last = t
            height, w = frame.shape[:2]
            if w > width:
                frame = cv2.resize(frame, (width, round(height * width / w)), interpolation=cv2.INTER_AREA)
            if realtime and not stream:
                if (wait := start + t - time.monotonic()) > 0:
                    time.sleep(wait)
            yield t, frame
    finally:
        capture.release()
