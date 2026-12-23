"""People Sommus knows: names, faces and voices, learnt on the spot ("this is my sister"), kept on this Mac only.

Each person has a name, a permission level (owner / known / guest), when they consented, and a few embeddings:
face vectors (an InsightFace-type model, run locally by the camera adapter) and voice vectors (WeSpeaker, the
model `speaker.py` and `voicedb.py` already use). No photos or recordings are kept, only the numbers, and nothing
here is ever uploaded. "Forget my sister" deletes her row and every vector.

Recognition is open-set: the nearest enrolled person counts only above a threshold, and research on few-sample
face recognition says a plain threshold is the weak spot (arXiv 2311.00400, 1705.01567). So the threshold is
calibrated on data, not guessed: `calibrate()` takes genuine scores (a person vs their own samples) and impostor
scores (vs everyone else, plus negative faces) and picks the lowest threshold whose false-accept rate is under the
target. Every confirmed sighting adds a sample (up to `MAX_SAMPLES`, oldest out), so it keeps learning.

Levels decide what a person may ask for (`GUEST_TOOLS`), enforced in brain/loop.py, never in the prompt.
"""

from __future__ import annotations

import json
import re
import secrets
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np

LEVELS = ("owner", "known", "guest")
MAX_SAMPLES = 20  # per person and kind; a new confirmed sighting pushes the oldest out
DEFAULT_THRESHOLD = {"face": 0.45, "voice": 0.62}  # until calibrate() has run on real data; see the docstring
# A guest may ask for these and nothing else: music, sound, lights, the fan, the time and weather. Never email,
# messages, files, the shell, the screen, or anything the PIN guards.
GUEST_TOOLS = frozenset({
    "media_control", "get_now_playing", "set_volume", "get_volume", "set_mute", "plug_on", "plug_off",
    "plug_status", "ble_plug_on", "ble_plug_off", "ble_plug_status", "set_brightness", "get_brightness",
    "web_weather", "weather", "run_scene",
})  # fmt: skip


def _unit(vector) -> np.ndarray:
    v = np.asarray(vector, dtype=np.float32).ravel()
    n = float(np.linalg.norm(v))
    return v / n if n else v


@dataclass
class Person:
    id: str
    name: str
    level: str = "known"
    consent: str = ""  # when they agreed to be remembered (ISO time); "" = not asked yet
    added: str = ""
    last_seen: str = ""
    aliases: list[str] = field(default_factory=list)  # "sister", "Didi"

    def called(self, words: str) -> bool:
        said = words.strip().lower()
        return said == self.name.lower() or said in (a.lower() for a in self.aliases)


@dataclass(frozen=True)
class Recognition:
    person: Person | None  # None: a stranger (or nobody enrolled yet)
    score: float  # best similarity found, 0..1-ish (cosine)
    kind: str  # "face", "voice" or "both"
    threshold: float

    @property
    def known(self) -> bool:
        return self.person is not None


class People:
    """The store: `data/people/people.json` (names, levels, consent) and one `<id>.npz` of vectors per person."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.index = self.folder / "people.json"
        self.people: dict[str, Person] = {}
        self.thresholds = dict(DEFAULT_THRESHOLD)
        self._vectors: dict[str, dict[str, list[np.ndarray]]] = {}
        self._load()

    # -- storage

    def _load(self) -> None:
        try:
            data = json.loads(self.index.read_text())
        except (OSError, ValueError):
            return
        self.thresholds.update(data.get("thresholds", {}))
        for row in data.get("people", []):
            person = Person(**row)
            self.people[person.id] = person
            vectors = {"face": [], "voice": []}
            path = self.folder / f"{person.id}.npz"
            if path.exists():
                with np.load(path) as saved:
                    for kind in vectors:
                        if kind in saved:
                            vectors[kind] = [row for row in saved[kind]]
            self._vectors[person.id] = vectors

    def _save(self, person_id: str | None = None) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.folder.chmod(0o700)
        body = {"thresholds": self.thresholds, "people": [asdict(p) for p in self.people.values()]}
        temp = self.index.with_suffix(".tmp")
        temp.write_text(json.dumps(body, indent=1))
        temp.replace(self.index)
        for pid in [person_id] if person_id else list(self.people):
            vectors = self._vectors.get(pid, {})
            arrays = {k: np.stack(v) for k, v in vectors.items() if v}
            path = self.folder / f"{pid}.npz"
            if arrays:
                np.savez(path, **arrays)
            else:
                path.unlink(missing_ok=True)

    # -- people

    def find(self, words: str) -> Person | None:
        """By name or alias: "Didi", "sister", "my sister"."""
        words = re.sub(r"^(?:my|the)\s+", "", words.strip(), flags=re.I)
        return next((p for p in self.people.values() if p.called(words)), None)

    def enroll(
        self,
        name: str,
        *,
        level: str = "known",
        face=None,
        voice=None,
        aliases: list[str] | None = None,
        consented: bool = True,
        now: datetime | None = None,
    ) -> Person:
        """Add someone (or a sample to someone already known by that name). `consented`: Sommus said out loud that
        it is remembering them and nobody said no."""
        if level not in LEVELS:
            raise ValueError(f"level must be one of {LEVELS}")
        now = now or datetime.now()
        person = self.find(name)
        if person is None:
            person = Person(
                id=secrets.token_hex(4), name=name.strip(), level=level, added=now.isoformat(timespec="seconds")
            )
            self.people[person.id] = person
            self._vectors[person.id] = {"face": [], "voice": []}
        person.level = level
        if consented and not person.consent:
            person.consent = now.isoformat(timespec="seconds")
        for alias in aliases or []:
            if alias.lower() not in (a.lower() for a in person.aliases) and alias.lower() != person.name.lower():
                person.aliases.append(alias)
        self._add(person, face, voice, now)
        return person

    def learn_faces(self, name: str, vectors: list, level: str = "owner", now: datetime | None = None) -> Person:
        """A fresh set of looks for someone, in place of the old ones (their voice samples stay)."""
        if not vectors:
            raise ValueError("no looks to learn from")
        person = self.enroll(name, level=level, now=now)
        self._vectors[person.id]["face"] = [_unit(v) for v in vectors[-MAX_SAMPLES:]]
        self._save(person.id)
        return person

    def forget_faces(self, words: str) -> Person | None:
        person = self.find(words)
        if person is not None:
            self._vectors[person.id]["face"] = []
            self._save(person.id)
        return person

    def _add(self, person: Person, face, voice, now: datetime) -> None:
        for kind, vector in (("face", face), ("voice", voice)):
            if vector is None:
                continue
            samples = self._vectors[person.id][kind]
            samples.append(_unit(vector))
            del samples[:-MAX_SAMPLES]
        person.last_seen = now.isoformat(timespec="seconds")
        self._save(person.id)

    def confirm(self, person: Person, face=None, voice=None, now: datetime | None = None) -> None:
        """A sighting someone confirmed (he named them, or the match was well clear of the threshold): learn from
        it, so recognition gets better with use."""
        self._add(person, face, voice, now or datetime.now())

    def forget(self, words: str) -> Person | None:
        """Delete a person: name, level, consent and every vector. Returns who was forgotten."""
        person = self.find(words)
        if person is None:
            return None
        del self.people[person.id]
        self._vectors.pop(person.id, None)
        (self.folder / f"{person.id}.npz").unlink(missing_ok=True)
        self._save()
        return person

    def samples(self, person: Person, kind: str) -> list[np.ndarray]:
        return list(self._vectors.get(person.id, {}).get(kind, []))

    # -- recognising

    def score(self, person: Person, kind: str, vector) -> float:
        """Best cosine similarity of `vector` to this person's samples (0 when there are none)."""
        samples = self._vectors.get(person.id, {}).get(kind, [])
        if not samples or vector is None:
            return 0.0
        return float(np.max(np.stack(samples) @ _unit(vector)))

    def recognize(self, face=None, voice=None) -> Recognition:
        """The best match above the calibrated threshold. With both a face and a voice, both must agree on the
        same person, or the stronger one alone must clear its threshold by a margin."""
        best: dict[str, tuple[Person | None, float]] = {}
        for kind, vector in (("face", face), ("voice", voice)):
            if vector is None:
                continue
            scored = [(p, self.score(p, kind, vector)) for p in self.people.values()]
            best[kind] = max(scored, key=lambda pair: pair[1], default=(None, 0.0))
        if not best:
            return Recognition(None, 0.0, "none", 0.0)
        passed = {k: pair for k, pair in best.items() if pair[0] is not None and pair[1] >= self.thresholds[k]}
        if len(best) == 2 and len(passed) == 2 and passed["face"][0] is passed["voice"][0]:
            person = passed["face"][0]
            return Recognition(person, min(passed["face"][1], passed["voice"][1]), "both", self.thresholds["face"])
        if len(best) == 2 and len(passed) == 2:  # face and voice disagree: trust neither
            return Recognition(None, 0.0, "both", self.thresholds["face"])
        for kind, (person, value) in passed.items():
            margin = 0.05 if len(best) == 2 else 0.0  # the other signal didn't pass: be stricter with this one
            if value >= self.thresholds[kind] + margin:
                return Recognition(person, value, kind, self.thresholds[kind])
        kind, (_, value) = max(best.items(), key=lambda item: item[1][1])
        return Recognition(None, value, kind, self.thresholds[kind])

    # -- calibrating

    def calibrate(self, kind: str, negatives: list | None = None, target_far: float = 0.01) -> Calibration:
        """Pick the threshold for `kind` from the enrolled samples (leave-one-out genuine scores) and impostor scores
        against everyone else plus `negatives` (faces or voices of people never enrolled). Saves it."""
        genuine, impostor = [], []
        everyone = {p.id: self._vectors.get(p.id, {}).get(kind, []) for p in self.people.values()}
        for pid, samples in everyone.items():
            for i, sample in enumerate(samples):
                others = [s for j, s in enumerate(samples) if j != i]
                if others:
                    genuine.append(float(np.max(np.stack(others) @ sample)))
                rest = [s for qid, qs in everyone.items() if qid != pid for s in qs]
                if rest:
                    impostor.append(float(np.max(np.stack(rest) @ sample)))
        for negative in negatives or []:
            n = _unit(negative)
            scores = [float(np.max(np.stack(s) @ n)) for s in everyone.values() if s]
            if scores:
                impostor.append(max(scores))
        result = calibrate(genuine, impostor, target_far)
        if result.threshold is not None:
            self.thresholds[kind] = result.threshold
            self._save()
        return result


@dataclass(frozen=True)
class Calibration:
    threshold: float | None
    far: float  # false accepts: strangers taken for someone known, at this threshold
    frr: float  # false rejects: known people taken for strangers
    genuine: int
    impostor: int

    def describe(self) -> str:
        if self.threshold is None:
            return f"Not enough data to calibrate ({self.genuine} genuine, {self.impostor} impostor scores)."
        return (
            f"Threshold {self.threshold:.3f}: {self.far:.1%} of strangers accepted, {self.frr:.1%} of known people "
            f"missed ({self.genuine} genuine, {self.impostor} impostor scores)."
        )


MIN_SCORES = 5


def calibrate(genuine: list[float], impostor: list[float], target_far: float = 0.01) -> Calibration:
    """The lowest threshold that keeps the false-accept rate at or under `target_far` (strangers are the costly
    mistake: a false accept lets a stranger act as someone known)."""
    if len(genuine) < MIN_SCORES or len(impostor) < MIN_SCORES:
        return Calibration(None, 0.0, 0.0, len(genuine), len(impostor))
    imp = np.sort(np.asarray(impostor))
    gen = np.asarray(genuine)
    # Accept when score >= t. Allowed impostor accepts: floor(target * n).
    allowed = int(np.floor(target_far * len(imp)))
    threshold = float(imp[len(imp) - allowed - 1]) + 1e-6 if allowed < len(imp) else float(imp[0])
    far = float(np.mean(imp >= threshold))
    frr = float(np.mean(gen < threshold))
    return Calibration(round(threshold, 4), far, frr, len(gen), len(imp))


def tool_allowed(level: str | None, tool: str) -> bool:
    """May a person at `level` have this tool run? The owner (or nobody identified: the PIN still guards personal
    tools) may; a guest only the low-risk set."""
    if level in (None, "owner", "known"):
        return True
    return tool in GUEST_TOOLS
