# 0021: the camera adapter runs a small YOLO locally; rules turn tracks into events

2026-12-15 (task 6). Before the Tapo C220 is set up, the adapter is built and measured on files.

**Decision:** `nodes/camera/`: frames from an RTSP URL or a file (OpenCV, sampled to `fps`, downscaled to 640 px
wide, in memory only), Ultralytics YOLO on the M5's GPU (MPS), an IoU tracker with a nearest-centre fallback (a
falling phone moves more than its own size between frames), and rules: someone came in (2 s in view) or left
(8 s gone); something dropped (near a person's hand band, then down faster than 0.6 frame heights per second into
the lower part of the frame, then still for 1.5 s; one that goes back up was picked up); a device on in an empty
room (plug watts plus no person for 2 min). Optional extra: `uv sync --extra camera`.

**Measured on the M5 Pro**, a 14 s 640x360 clip made from Ultralytics' bundled sample image (person 4 s, empty
10 s), sampling every frame: `yolo11n.pt` (COCO, 80 classes) 51 fps, 6 ms median per frame; `yoloe-11s-seg-pf.pt`
(YOLOE prompt-free, a large vocabulary that includes "glasses") 46 fps, 12 ms median, with some odd labels
("lipstick"). Both raised PersonEntered then PersonLeft. At the planned 2 fps the detector is idle 99% of the time.

**Ultralytics' defaults are not acceptable here:** it writes a settings file in `~/Library/Application Support`,
sends anonymous usage analytics (`sync`) and installs missing packages at run time. `detector.prepare()` keeps its
settings in `data/ultralytics/Ultralytics/`, sets `sync = false`, `YOLO_AUTOINSTALL=false`, and `YOLO_OFFLINE`
once weights are in `data/models/`. (During the first benchmark run `sync` was still on: one anonymous usage event
may have been sent. Fixed before the second run.)

**Not done:** no recorded clip of a real drop (the rule is tested on fake tracks only); no RTSP test (needs the
camera); no face embeddings yet (the stranger protocol needs an InsightFace-type model, which downloads ~300 MB and
whose licence is non-commercial: Jashan's call); the adapter isn't started by `sommus live` yet. YOLO-World and
prompted YOLOE need a CLIP text model that Ultralytics installs from git at run time: not done.
