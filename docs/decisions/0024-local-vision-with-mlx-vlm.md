# 0024: describing a frame can stay on the Mac (mlx-vlm), and library versions to review

2026-12-15 (plan finding 6). `scripts/local_vlm_spike.py`, optional extra `vision` (`mlx-vlm` 0.8.4), weights in
`data/hf` (HF_HOME). Same still frame as the Gemini spike (0022), three questions, M5 Pro:

| Model (local, MLX) | Weights | Load (first time, incl. download) | Answer, warm | Quality |
|---|---|---|---|---|
| SmolVLM-256M-Instruct bf16 | 0.5 GB | 44 s | 0.34 to 0.35 s (first 2.55 s) | right, terse |
| Qwen3-VL-2B-Instruct 4-bit | 1.7 GB | 160 s | 0.20 to 0.30 s (first 2.70 s) | right, detailed |
| Gemini 3.8 Live (cloud, for reference) | none | none | 0.90 to 0.98 s to first audio | right, named the people |

**Decision:** "what's on the camera / what am I holding" can be answered locally, faster than Live and with no
frame leaving the Mac. Qwen3-VL-2B 4-bit is the pick if memory allows (the Pro, not the 8 GB Air). Text answers
need a voice (talk's Pocket TTS) to be spoken. Not wired in yet.

**Library versions** (installed → latest on PyPI, 2026-12-15): anthropic 1.5.0 → **2.21.0** (major),
google-genai 2.25.0 → **3.9.0** (major), mlx-audio 0.5.4 → 0.6.11, pipecat-ai 1.17.0 → 1.18.0, parakeet-mlx
0.8.0 → 0.8.2, mlx-whisper 0.4.3 (latest). Changelogs not read tonight; the two majors need a careful upgrade
session, not an overnight one.
