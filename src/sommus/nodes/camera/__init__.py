"""The room camera, no hardware needed to develop it: frames from an RTSP URL (the Tapo C220's `stream2`) or a
local video file, a local detector (YOLO), a small tracker, and rules that turn tracks into events (events.py).

Privacy: frames live in memory only, one at a time; nothing is written to disk and nothing leaves the Mac. Only
tracks (a label, a box, a time) reach the rules, and only events (text) leave this package. The stranger snapshot
(stranger.py) is the one exception, to Jashan's own Telegram. Off switch: `[camera] enabled = false`.
"""
