"""Stage 3b: variations of his real requests, plus invented ones the small model must hand to Claude.

Why (2026-12-01): after four daily fine-tunes the model got 69% of the synthetic test's tools right but 7% of the
real test's. The synthetic requests are written from tool schemas alone, so they are cleaner than real speech, and
every one of them is "call a tool": the model never saw an invented request it should escalate, while 65% of real
requests should be escalated. Real data grows slowly because he asks only so many things (Jashan: "there are only so
many requests I can ask it, get creative").

So each night Haiku takes a few real training requests that were not varied yet, with the answer the small model
should give, and writes reworded versions with the same answer: other words, filler, typos, speech-to-text style
(numbers as words, no punctuation), other plausible values. It also invents requests in the same voice that need
Claude (several steps, his own data, writing, opinions), labelled escalate.

Only training requests are used as seeds, and variations go to `variation_train.jsonl` only, so nothing from the
test set leaks into training. These requests already went to Claude when he asked them, and the export stage has
already dropped anything that looks like a secret; variations are checked again, and tool calls are checked
against the real schemas like the synthetic ones.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any

from sommus.brain import budget as spending
from sommus.brain import pin
from sommus.modeltrain import common, synth
from sommus.modeltrain.secrets import looks_secret

MAX_TOKENS = 4000
SYSTEM = (
    "You write training data for a small on-device model in a personal voice assistant. For each request the small "
    "model answers either with tool calls (simple, one or two steps, and it is sure) or with escalate (hand it to "
    "the main assistant: several steps, needs his own data or memory, writing, opinions, anything uncertain).\n"
    "You get real requests from one user with the correct answer for each, and the schemas of the tools they use. "
    "For each seed write varied rewordings a person would really say or type: casual, filler words, typos, "
    "speech-to-text style (numbers as words, no punctuation, run-on), shorter and longer, other plausible values. "
    "Keep each variation's answer type: a seed that escalates gives variations that escalate; a seed with tool "
    "calls gives variations with the matching calls (change argument values to match the new wording; use only the "
    "listed tools and argument names). Then invent extra requests in the same person's voice and life that must "
    "escalate. Never invent phone numbers, passwords, PINs, addresses or codes.\n"
    'Answer with JSON only: a list of {"request": str, "calls": [{"tool": str, "args": {...}}]} or '
    '{"request": str, "escalate": true}.'
)


@dataclass
class VariationResult(synth.SynthResult):
    seed_ids: list[str] = field(default_factory=list)


def pick_seeds(train: list[dict], done: set[str], how_many: int) -> list[dict]:
    """Seeds not varied yet, half with tool calls and half escalations when both exist, oldest first."""
    fresh = [ex for ex in train if ex.get("id") and ex["id"] not in done and ex.get("source") != "variation"]
    acting = [ex for ex in fresh if "calls" in common.target(ex)]
    handing = [ex for ex in fresh if "escalate" in common.target(ex)]
    picked: list[dict] = []
    while len(picked) < how_many and (acting or handing):
        for pool in (acting, handing):
            if pool and len(picked) < how_many:
                picked.append(pool.pop(0))
    return picked


def prompt(seeds: list[dict], tools: dict[str, dict], per_seed: int, invent: int) -> str:
    lines = [json.dumps({"request": ex["request"], "answer": common.target(ex)}, ensure_ascii=False) for ex in seeds]
    used = sorted({c["tool"] for ex in seeds for c in common.target(ex).get("calls", []) if c["tool"] in tools})
    return (
        f"Tools:\n{synth.schema_text(tools, used) or '(none)'}\n\nSeeds:\n" + "\n".join(lines) + "\n\n"
        f"Write {per_seed} variations of each seed, then invent {invent} new requests that must escalate."
    )


def validate(item: object, tools: dict[str, dict]) -> dict | None:
    """A clean variation, or None when it does not fit."""
    if not isinstance(item, dict) or not isinstance(item.get("request"), str):
        return None
    request = " ".join(item["request"].split())
    if not request or len(request) > 240 or looks_secret(request) or pin.mentions_pin(request):
        return None
    if item.get("escalate") is True and not item.get("calls"):
        return {"source": "variation", "request": request, "calls": []}
    checked = synth.validate({"request": request, "calls": item.get("calls")}, tools)
    if checked is None or len(checked["calls"]) > common.MAX_EASY_CALLS:
        return None
    return {**checked, "source": "variation"}


def generate(
    train: list[dict],
    tools: dict[str, dict],
    known_keys: set[str],
    done: set[str],
    *,
    client: Any = None,
    model: str,
    seeds_per_night: int,
    per_seed: int,
    invent: int,
    max_cost_usd: float,
    stamp: str = "",
) -> VariationResult:
    if seeds_per_night <= 0:
        return VariationResult(status="skipped", reason="variation_seeds_per_night is 0")
    seeds = pick_seeds(train, done, seeds_per_night)
    if not seeds:
        return VariationResult(status="skipped", reason="every real request has been varied already")
    if client is None:
        if not os.environ.get("ANTHROPIC_API_KEY"):
            return VariationResult(status="skipped", reason="no ANTHROPIC_API_KEY")
        import anthropic

        client = anthropic.Anthropic()
    result = VariationResult()
    result.targets = [ex["request"][:40] for ex in seeds]
    seen = set(known_keys)
    # Batches of 10 seeds keep each answer well under MAX_TOKENS.
    for start in range(0, len(seeds), 10):
        batch = seeds[start : start + 10]
        user = prompt(batch, tools, per_seed, max(1, invent * len(batch) // len(seeds)))
        worst = synth.estimate_usd(model, len(SYSTEM) + len(user), MAX_TOKENS)
        if result.cost_usd + worst > max_cost_usd:
            if start == 0:
                return VariationResult(status="skipped", reason=f"cost cap ${max_cost_usd:.2f} is below one batch")
            result.reason = f"stopped at the ${max_cost_usd:.2f} cap"
            break
        response = client.messages.create(
            model=model,
            max_tokens=MAX_TOKENS,
            system=SYSTEM,
            messages=[{"role": "user", "content": user}],
            **spending.small_job(model),
        )
        used_in = getattr(response.usage, "input_tokens", 0) or 0
        used_out = getattr(response.usage, "output_tokens", 0) or 0
        result.input_tokens += used_in
        result.output_tokens += used_out
        pin, pout = synth.price(model)
        result.cost_usd += (used_in * pin + used_out * pout) / 1_000_000
        result.seed_ids += [ex["id"] for ex in batch]
        text = "".join(getattr(b, "text", "") for b in response.content if getattr(b, "type", "") == "text")
        for item in synth.parse(text):
            result.generated += 1
            example = validate(item, tools)
            if example is None:
                result.invalid += 1
                continue
            k = common.key(example["request"])
            if k in seen:
                result.duplicate += 1
                continue
            seen.add(k)
            example["id"] = f"var-{stamp}-{len(result.examples)}"
            result.examples.append(example)
    return result


def tools_for(tools: dict[str, dict], train: list[dict]) -> dict[str, dict]:
    """The schemas the seeds' calls need. Server-side tools (vault, gmail, home, web) have no cached schema; their
    seeds still vary, and a variation calling one is kept only when it matches a seed call's tool and arg names."""
    found = dict(tools)
    for ex in train:
        for call in ex.get("calls") or []:
            if call["tool"] not in found:
                props = {arg: {} for arg in (call.get("args") or {})}
                found[call["tool"]] = {"description": "", "schema": {"type": "object", "properties": props}}
    return found
