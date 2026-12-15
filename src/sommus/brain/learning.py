"""Learning from what Jashan says, the moment he says it (the Jarvis goal A, 2026-12-15).

"Remember that my gym days changed to Tuesday", "from now on call me J", "I don't like it when you read out links":
saved at once with the vault's `remember` tool, confirmed in a few natural words ("Got it."), and in the prompt from
the next turn on (the memory file is part of the cached prompt's key). No model call: $0 and instant. Anything less
clear still reaches the model, whose prompt says to remember lasting facts and confirm the same way.

Also here, all free: "what do you know about me" lists the remembered facts, "forget that" removes the last one
learned, "forget my gym days" removes the matching one, and a correction ("no, I meant the other tab") is kept as a
training example for his own model (data/training/corrections.jsonl) before the model handles it as usual.
"""

from __future__ import annotations

import json
import random
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sommus.brain.fastpath import Match

_LEAD = r"^\W*(?:(?:hey|yo|ok(?:ay)?|so|oh|alright)[\s,]+)*(?:sommus|somis|sommis)?[\s,]*(?:(?:can|could)\s+you\s+)?"
_LEAD += r"(?:please\s+)?"
REMEMBER = re.compile(
    _LEAD
    + r"(?:remember|note|keep in mind|don'?t forget|make a note)(?:\s+(?:that|this))?[\s,:]+(?P<fact>.+?)[.!\s]*$",
    re.I,
)
FROM_NOW_ON = re.compile(
    _LEAD + r"(?:from now on|going forward|in future|in the future)[\s,:]+(?P<fact>.+?)[.!\s]*$", re.I
)
DISLIKE = re.compile(
    _LEAD
    + r"i (?:really |just )?(?:don'?t|do not|hate it|hate|can'?t stand it)\s+(?:like\s+)?(?:it\s+)?"
    + r"(?:when|that) you (?P<what>.+?)[.!\s]*$",
    re.I,
)
KNOW_ME = re.compile(
    _LEAD
    + r"what (?:do|did) you (?:know|remember|learn(?:ed)?) about me|what have you (?:learned|learnt|remembered) "
    + r"about me|what do you have on me|tell me what you know about me",
    re.I,
)
FORGET_THAT = re.compile(
    _LEAD + r"(?:actually[\s,]+)?forget (?:that|what i (?:just )?(?:said|told you)|the last thing(?: i said)?)[.!\s]*$",
    re.I,
)
FORGET_WORDS = re.compile(_LEAD + r"forget (?:about )?(?:that )?(?P<words>(?:my|the|about) .+?)[.!\s]*$", re.I)
CORRECTION = re.compile(
    r"^\W*(?:no|nope|nah|wait|not that)[\s,!.]+(?:no[\s,!.]+)?(?:i (?:meant|said|wanted|asked)|that'?s not what i "
    r"(?:meant|said|asked|wanted)|not (?:that|the)|the other)",
    re.I,
)
# "Remember to buy milk" is a reminder; "remember when we..." or "remember what I said?" is a question.
NOT_A_FACT = re.compile(
    r"^(?:to |when |what |how |if |who |where |why |which |the time |me |it\b|this\??$|that\??$)", re.I
)
MIN_FACT_WORDS = 3
PEOPLE_WORDS = {
    "sister", "brother", "friend", "mom", "mum", "dad", "cousin", "roommate", "girlfriend", "boyfriend", "partner",
    "classmate", "teammate", "guest", "aunt", "uncle", "grandma", "grandpa", "face", "voice", "me", "him", "her",
}  # fmt: skip

ACKS = ("Got it.", "Okay, got it.", "Noted.", "Right, I'll remember that.", "Understood.", "Got it, sir.")
ALREADY = ("I already knew that.", "Already noted.", "That one I had.")
FORGOT = ("Okay, forgotten.", "Gone.", "Done, I've forgotten it.")

_KEEP = {"can", "will", "would", "should", "could", "might", "must", "had", "did", "may", "shall", "need", "used"}
_ADVERB = r"(?:usually|always|never|really|often|sometimes|now|also|only|still|just)"


def _conjugate(verb: str) -> str:
    """'go' -> 'goes', 'study' -> 'studies', 'like' -> 'likes'; modals stay ('can', 'will')."""
    low = verb.lower()
    if low in _KEEP or low.endswith("ed"):
        return verb
    if re.search(r"[^aeiou]y$", low):
        return verb[:-1] + "ies"
    if re.search(r"(?:s|sh|ch|x|z|o)$", low):
        return verb + "es"
    return verb + "s"


def third_person(text: str, user: str = "Jashan") -> str:
    """'my gym days are Tuesday' -> "Jashan's gym days are Tuesday"; 'I don't like X' -> "Jashan doesn't like X".
    "you" stays: the memory sits in Sommus's own prompt, where "you" is Sommus."""
    rules = (
        (r"\b(?:I am|I'm|Im)\b", f"{user} is"),
        (r"\b(?:I've|I have)\b", f"{user} has"),
        (r"\bI (?:don't|dont)\b", f"{user} doesn't"),
        (r"\bI do not\b", f"{user} does not"),
        (r"\bI do\b", f"{user} does"),
        (r"\bI was\b", f"{user} was"),
        (r"\bI'd\b", f"{user} would"),
        (r"\bI'll\b", f"{user} will"),
    )
    fact = text
    for pattern, replacement in rules:
        fact = re.sub(pattern, replacement, fact, flags=re.I)
    fact = re.sub(
        rf"\bI\s+((?:{_ADVERB}\s+)*)([a-z]+)\b",
        lambda m: f"{user} {m.group(1)}{_conjugate(m.group(2))}",
        fact,
        flags=re.I,
    )
    fact = re.sub(r"\b(?:my|mine)\b", f"{user}'s", fact, flags=re.I)
    fact = re.sub(r"\bmyself\b", "himself", fact, flags=re.I)
    fact = re.sub(r"\bme\b", user, fact, flags=re.I)
    fact = fact.strip()
    return fact[:1].upper() + fact[1:]


def fact_from(text: str, user: str = "Jashan") -> str | None:
    """The fact to keep, in the third person, when `text` clearly states one. None when it doesn't."""
    if m := REMEMBER.match(text):
        said = m.group("fact").strip()
        if NOT_A_FACT.match(said) or said.endswith("?") or len(said.split()) < MIN_FACT_WORDS:
            return None
        return third_person(said, user)
    if m := FROM_NOW_ON.match(text):
        said = m.group("fact").strip()
        if said.endswith("?") or len(said.split()) < 2:
            return None
        # An instruction to Sommus: "call me J" -> "From now on, call Jashan J".
        return "From now on, " + third_person(said, user)[:1].lower() + third_person(said, user)[1:]
    if m := DISLIKE.match(text):
        what = m.group("what").strip()
        if len(what.split()) < 2:
            return None
        return f"{user} doesn't like it when you {third_person(what, user)[:1].lower()}{third_person(what, user)[1:]}"
    return None


@dataclass
class Learner:
    """What the brain needs to learn in a conversation: the last fact learned (for "forget that") and a phrasebook
    that never repeats the same "got it" twice in a row."""

    user: str = "Jashan"
    last: str | None = None
    rng: random.Random | None = None

    def __post_init__(self):
        self._last_ack: dict[str, str] = {}
        self.rng = self.rng or random.Random()

    def pick(self, kind: str, options: Sequence[str]) -> str:
        choices = [o for o in options if o != self._last_ack.get(kind)] or list(options)
        said = self.rng.choice(choices)
        self._last_ack[kind] = said
        return said

    def confirm(self, result: str) -> str:
        if result.startswith("Remembered: "):
            self.last = result.removeprefix("Remembered: ").rstrip(".")
            return self.pick("ack", ACKS)
        if result.startswith("Already remembered"):
            return self.pick("already", ALREADY)
        return result  # memory full, or a secret refused: say why

    def forgot(self, result: str) -> str:
        if result.startswith("Forgot: "):
            self.last = None
            return self.pick("forgot", FORGOT)
        return result

    def saw_tool(self, name: str, output: str, is_error: bool) -> None:
        """The model used `remember` itself: "forget that" right after should remove that fact too."""
        if name == "remember" and not is_error and output.startswith("Remembered: "):
            self.last = output.removeprefix("Remembered: ").rstrip(".")

    def match(self, text: str, spoken: bool = False) -> Match | None:
        """A free fast-path match, or None to let everything else (and the model) have it."""
        if fact := fact_from(text, self.user):
            return Match("learn", "remember", {"fact": fact}, phrase=self.confirm)
        if KNOW_ME.match(text):
            return Match("what_i_know", "list_memories", {}, phrase=lambda r: say_known(r, spoken))
        if FORGET_THAT.match(text):
            if not self.last:
                return None  # nothing learned in this conversation: the model works out what "that" is
            return Match("forget_last", "forget", {"words": self.last}, phrase=self.forgot)
        if m := FORGET_WORDS.match(text):
            words = re.sub(r"^(?:about|my|the)\s+", "", m.group("words").strip(), flags=re.I)
            if set(words.lower().split()) & PEOPLE_WORDS:
                return None  # "forget my sister" is a person (the Mac's people store): the model picks forget_person
            if len(words.split()) >= 1 and not words.endswith("?"):
                return Match("forget", "forget", {"words": words}, phrase=self.forgot)
        return None


def say_known(listing: str, spoken: bool, limit: int = 6) -> str:
    """`list_memories` output, as an answer. Spoken: the newest few, and how many more there are."""
    remembered = listing.split("\n\nDiary follow-ups:")[0]
    facts = [line[2:].strip() for line in remembered.splitlines() if line.startswith("- ")]
    if not facts:
        return "Nothing yet. Tell me something worth remembering and I'll keep it."
    if not spoken:
        return f"Here's what I've learned ({len(facts)}):\n" + "\n".join(f"- {f}" for f in facts)
    newest = facts[-limit:][::-1]
    more = len(facts) - len(newest)
    tail = f" And {more} more; ask on Telegram for the full list." if more > 0 else ""
    return "The latest things I know: " + "; ".join(newest) + "." + tail


def is_correction(text: str) -> bool:
    return bool(CORRECTION.match(text))


def keep_correction(
    data_dir: Path, earlier: str, reply: str, correction: str, looks_secret: Callable[[str], bool] | None = None
) -> bool:
    """A training example for his own model: what he asked, what Sommus did, and how he corrected it. Nothing
    secret-looking is kept. Returns whether it was written."""
    if not earlier or not correction:
        return False
    if looks_secret is None:
        from sommus.modeltrain.secrets import looks_secret
    if any(looks_secret(t) for t in (earlier, reply, correction)):
        return False
    path = Path(data_dir) / "training" / "corrections.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {"at": datetime.now().isoformat(timespec="seconds"), "asked": earlier, "reply": reply[:500],
           "correction": correction}  # fmt: skip
    with path.open("a") as f:
        f.write(json.dumps(row) + "\n")
    return True
