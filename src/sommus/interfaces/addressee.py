"""Was that said to Sommus, or to someone else in the room?

Once awake, Sommus takes everything it hears as a request — so when Jashan turns to a friend
("Have you seen Jarvis from Iron Man? I'm building that"), it answered the friend's conversation.
A small, fast model now makes the call from what Sommus last said and what was just heard.

Measured 2026-12-22 on 32 lines, half of them what a lab group said around it on 2026-12-03: Haiku 5.5 let 3 of 16
room lines through and dropped none of his 16 requests, median 0.59 s, $0.00004 a check. Haiku 4.5 let 1 through but
dropped 7 of his ("what's my next class", "turn it down a bit"). It fails open: if the check errors or is slow, the
request runs.
Never called with a PIN in the text — the brain takes those before anything leaves the Mac.
"""

from __future__ import annotations

import asyncio
import re

import anthropic

from sommus.brain import budget as spending

MODEL = "claude-haiku-5-5"
TIMEOUT_SECONDS = 2.5

SYSTEM = """Sommus is a voice assistant listening in a room where {user} may also be talking to other people. \
Given what Sommus last said and the newest thing the microphone heard, decide whether that newest utterance \
was said TO Sommus (a request, question, answer or follow-up for the assistant) or to someone else in the room \
(chatting, reacting, explaining something to a friend, thinking out loud). Follow-ups like "and tomorrow?", \
"yes", "louder" or "thanks" count as said to Sommus when they fit what Sommus just said. Anything phrased as a \
request or question to a second person ("can you...", "what's my...", "tell me...", "open...") is for Sommus, \
even if {user} asked something like it a moment ago. Only answer no when the utterance is plainly part of a \
conversation with another person, or {user} thinking out loud. When unsure, answer yes. Answer with one word: \
yes or no."""

# Plainly a request: answered here, with no model call. It was any sentence starting with a question word or "can",
# because Haiku 4.5 dropped real ones; that let 7 of the 16 room lines above through unasked ("Is he even coming
# today?"). Haiku 5.5 doesn't drop them, so only what nobody says to a lab partner stays.
DIRECT_REQUEST = re.compile(
    r"^\s*(?:(?:can|could|would|will) you (?:please )?)?(?:"
    r"(?:tell|show|give|remind|wake) me\b|(?:open|play|pause|mute|unmute|skip|quit|lock)\b|"
    r"(?:turn|set) .*\b(?:volume|brightness|lamp|light|lights|fan|timer|alarm|music)\b|"
    r"(?:what|when|where|how)(?:'?s| is| are|s)? my\b)",
    re.IGNORECASE,
)


def clearly_a_request(text: str) -> bool:
    """A question or instruction aimed at a second person, short enough to be a command."""
    if len(text.split()) > 25:
        return False
    return bool(DIRECT_REQUEST.match(text.strip()))


async def said_to_sommus(client: anthropic.AsyncAnthropic, user: str, last_reply: str, heard: str) -> bool:
    if clearly_a_request(heard):
        return True
    try:
        response = await asyncio.wait_for(
            client.messages.create(
                model=MODEL,
                max_tokens=10,
                system=SYSTEM.format(user=user),
                messages=[
                    {
                        "role": "user",
                        "content": f"Sommus just said: {last_reply or '(nothing yet)'}\nNewest utterance: {heard}",
                    }
                ],
                **spending.small_job(MODEL),
            ),
            TIMEOUT_SECONDS,
        )
    except (TimeoutError, anthropic.APIError):
        return True  # a missed request is worse than an occasional stray reply
    answer = next((b.text for b in response.content if b.type == "text"), "yes")
    return not answer.strip().lower().startswith("no")
