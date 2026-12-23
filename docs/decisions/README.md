# Decision records

Short write-ups of the choices that shaped Sommus: the context, what was decided, and what it cost.
The numbers behind them are in [MEASUREMENTS.md](../MEASUREMENTS.md) (regenerate with `sommus stats`).

| # | Decision |
|---|---|
| [1](0001-nodes-are-mcp-servers.md) | Every device is an MCP server ("node") |
| [2](0002-permission-tiers-and-pin.md) | Safety lives in code: permission tiers plus a PIN for personal actions |
| [3](0003-sonnet-at-low-effort.md) | Sonnet 5 at low effort, chosen by measurement |
| [4](0004-no-local-llm.md) | No local LLM for the brain |
| [5](0005-one-model-with-a-budget-guard.md) | One model plus a monthly budget guard, instead of per-request routing |
| [6](0006-fast-path-and-campus-engine.md) | Answer everyday requests without a model |
| [7](0007-outside-content-cannot-trigger-outward-actions.md) | Outside content can't trigger outward actions on its own |
| [8](0008-short-lived-cache-for-the-conversation.md) | Cache the conversation only while it's live, for five minutes |
| [9](0009-hearing-from-across-the-room.md) | Hearing from across the room: a name hint for Whisper, Smart Turn, and a voice log |
| [10](0010-live-voice-on-gemini.md) | Live voice on Gemini Live, with Sommus keeping the wake word, the tools and the PIN |
| [11](0011-a-nightly-diary-instead-of-mem0.md) | Long-term memory is a nightly diary distilled from the log, not Mem0 |
| [12](0012-small-mac-actions-wait-for-the-mac.md) | Small Mac actions wait for the Mac to wake; nothing else does |
| [13](0013-echo-cancellation-steps-aside-for-media.md) | Echo cancellation steps aside while another app plays sound |
| [14](0014-own-model-nightly.md) | Own small model: nightly data pipeline now, the fine-tune when the hardware exists |
| [15](0015-voice-id-shadow-database.md) | Voice ID starts as a shadow database |
| [16](0016-events-not-clocks.md) | Events instead of clocks: how nudges work today, the event bus, the attention step, retiring fixed slots |
| [17](0017-phrases-before-pins-and-night-quiet.md) | Sleep phrases are checked before PINs; night means no sound on the Mac |
| [18](0018-learning-on-the-spot.md) | Learning on the spot: facts saved at once and confirmed in a few words |
| [19](0019-people-and-the-stranger-protocol.md) | People learnt on the spot (local embeddings, calibrated threshold) and the stranger protocol |
| [20](0020-stress-from-context-opt-in.md) | A stress guess from context, opt-in, never from one sentence |
| [21](0021-camera-adapter-local-yolo.md) | The camera adapter: local YOLO (51 fps on the M5), a tracker, rules to events |
| [22](0022-gemini-live-sees-but-proactive-audio-does-not-filter.md) | Gemini Live can see at 1 fps; its proactive audio answered 5 of 5 lines not meant for it |
| [23](0023-talk-fast-path-early-tool-start.md) | Talk starts quick tools at once through the fast path: 2.39 s to 0.63 s |
| [24](0024-local-vision-with-mlx-vlm.md) | A frame can be described on the Mac (Qwen3-VL-2B 0.2-0.3 s); library versions to review |
| [25](0025-speaks-first-in-its-own-words.md) | Sommus starts conversations, words its own nudges, ignores the room in local mode; Haiku 5.5 for the brain |
| [26](0026-his-face-from-the-macs-webcam.md) | His face learnt from the Mac's webcam (YuNet + SFace, on the CPU); a laptop only knows him, never greets strangers |
| [27](0027-amphionlive-waits-for-the-m5.md) | AmphionLive (open full-duplex voice) can't run on the 8 GB Air; a trial script for the M5 Pro |
