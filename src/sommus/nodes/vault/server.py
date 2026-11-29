"""Vault node: Jashan's notes in ~/Documents/Jashans_Brain.

Everything is Markdown on disk, so this node is deliberately thin — search, read,
append, and a to-do shortcut, all scoped to the vault so paths stay short and
nothing outside it can be touched from here.
"""

from __future__ import annotations

import functools
import os
import re
import subprocess
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from sommus import supplements
from sommus.brain import diary, memory
from sommus.brain.campus import INBOX

VAULT = Path(os.environ.get("SOMMUS_VAULT_PATH", "~/Documents/Jashans_Brain")).expanduser()
TODO = "TODO.md"
SUPPLEMENT_LOG = "Nutrition/Supplement Log.md"
FOOD_LOGS = "Nutrition/Logs"
MEMORY = Path(os.environ.get("SOMMUS_MEMORY_PATH", str(VAULT / "Sommus Memory.md"))).expanduser()
DIARY = Path(os.environ.get("SOMMUS_DIARY_PATH", str(VAULT / "Sommus Diary.md"))).expanduser()
MAX_NOTE_CHARS = 20_000
# Longer notes return an outline first. read_note averaged 8.7k chars per call in the log — the
# most expensive read Sommus makes — and most questions only need one section of the note.
LONG_NOTE_CHARS = 6_000
SKIP = {".git", "Sources", ".obsidian", "node_modules"}

READ = ToolAnnotations(read_only_hint=True)
REVERSIBLE = ToolAnnotations(read_only_hint=False, destructive_hint=False)

server = MCPServer(
    "sommus-vault",
    instructions="Reads and writes Jashan's Markdown notes vault (courses, TODO, career, projects).",
    log_level="WARNING",
)


class VaultError(Exception):
    """An expected failure worth showing the model."""


def tool(annotations: ToolAnnotations) -> Callable:
    def decorator(fn: Callable) -> Callable:
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except VaultError as e:
                raise ToolError(str(e)) from e
            except Exception as e:  # never let a tool fail with no explanation
                raise ToolError(f"{type(e).__name__}: {e}") from e

        server.tool(annotations=annotations, structured_output=False)(wrapper)
        return fn

    return decorator


def _resolve(relative: str) -> Path:
    """Keep every path inside the vault, whatever the model passes."""
    candidate = (VAULT / relative.lstrip("/")).expanduser()
    try:
        resolved = candidate.resolve()
        resolved.relative_to(VAULT.resolve())
    except (ValueError, OSError) as e:
        raise VaultError(f"'{relative}' is outside the vault.") from e
    return resolved


def _notes() -> list[Path]:
    """Every note, with anything under an `Archive/` folder last: old copies shouldn't win a search."""
    notes = [p for p in sorted(VAULT.rglob("*.md")) if not any(part in SKIP for part in p.relative_to(VAULT).parts)]
    return sorted(notes, key=lambda p: "Archive" in p.relative_to(VAULT).parts)


@tool(READ)
def search_vault(query: str, limit: int = 12) -> str:
    """Search the notes vault for a word or phrase. Start here when asked about courses, plans or deadlines.

    Args:
        query: Text to look for, e.g. "MATH 115 midterm", "design team", "WARG".
        limit: How many matching lines to return (default 12).
    """
    if not VAULT.is_dir():
        raise VaultError(f"The vault isn't at {VAULT}.")
    hits = []
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    for note in _notes():
        try:
            lines = note.read_text(errors="replace").splitlines()
        except OSError:
            continue
        heads = None
        for number, line in enumerate(lines, 1):
            if pattern.search(line):
                heads = heads if heads is not None else _headings(lines)
                under = next((title for i, _, title in reversed(heads) if i < number - 1), "")
                where = f" [{under[:60]}]" if under else ""
                hits.append(f"{note.relative_to(VAULT)}:{number}{where}: {line.strip()[:200]}")
                if len(hits) >= limit:
                    return f"Matches for '{query}':\n" + "\n".join(hits) + "\n(more may exist)"
    if hits:
        return f"Matches for '{query}':\n" + "\n".join(hits)
    words = [w for w in re.findall(r"\w+", query.casefold()) if len(w) > 1]
    if len(words) > 1:
        return _all_words(query, words, limit)
    return f"Nothing in the vault mentions '{query}'."


def _all_words(query: str, words: list[str], limit: int) -> str:
    """No line has the exact phrase: notes holding every word, anywhere in them. "MATH 115 midterm" is
    usually written "MATH 115 — midterm Mon Oct 26" or split over a heading and a line."""
    found = []
    for note in _notes():
        try:
            text = note.read_text(errors="replace")
        except OSError:
            continue
        folded = text.casefold()
        if all(w in folded for w in words):
            lines, missing = text.splitlines(), set(words)
            while missing:  # the few lines that between them hold every word
                best = max(range(len(lines)), key=lambda i: sum(w in lines[i].casefold() for w in missing))
                missing -= {w for w in missing if w in lines[best].casefold()}
                found.append(f"{note.relative_to(VAULT)}:{best + 1}: {lines[best].strip()[:200]}")
            if len(found) >= limit:
                break
    if not found:
        return f"Nothing in the vault mentions '{query}'."
    return f"No line has '{query}' exactly; notes with all of its words:\n" + "\n".join(found)


HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


_STOP = set(
    "a an and are as at be but by did do does for from had has have how i if in is it its me my of on or our so "
    "that the their them then there these they this to was we were what when where which who why will with you "
    "your about any can could should would just also than into been being".split()
)


def _stem(word: str) -> str:
    """Rough English stemming, enough that "decided" meets "decide" and "glasses" meets "glass"."""
    for end in ("ing", "edly", "ed", "es", "s", "ly"):
        if len(word) > len(end) + 2 and word.endswith(end):
            return word[: -len(end)]
    return word


def _terms(text: str) -> list[str]:
    return [_stem(w) for w in re.findall(r"[a-z0-9]+", text.casefold()) if w not in _STOP and len(w) > 1]


def _sections() -> list[tuple[str, str, str]]:
    """(note path, heading trail, text) for every section of every note: what ask_vault ranks."""
    found = []
    for note in _notes():
        try:
            lines = note.read_text(errors="replace").splitlines()
        except OSError:
            continue
        rel = str(note.relative_to(VAULT))
        heads = _headings(lines)
        starts = [0] + [i for i, _, _ in heads] + [len(lines)]
        titles = [""] + [t for _, _, t in heads]
        for k in range(len(starts) - 1):
            body = "\n".join(lines[starts[k] : starts[k + 1]]).strip()
            if body:
                found.append((rel, titles[k], body))
    return found


def rank_sections(
    question: str, sections: list[tuple[str, str, str]], top: int = 5
) -> list[tuple[float, str, str, str]]:
    """BM25 over sections, with the note's name and the heading counted extra: the parts of his notes that answer
    a question best, even when it's worded differently from the note."""
    import math
    from collections import Counter

    wanted = list(dict.fromkeys(_terms(question)))
    if not wanted or not sections:
        return []
    docs = [Counter(_terms(f"{path} {title} {title} {body}")) for path, title, body in sections]
    lengths = [sum(d.values()) for d in docs]
    average = sum(lengths) / len(lengths) or 1
    n = len(docs)
    df = {t: sum(1 for d in docs if t in d) for t in wanted}
    scored = []
    for (path, title, body), d, length in zip(sections, docs, lengths, strict=True):
        score = 0.0
        for t in wanted:
            if t in d:
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                score += idf * d[t] * 2.2 / (d[t] + 1.2 * (0.25 + 0.75 * length / average))
        if score > 0:
            scored.append((score, path, title, body))
    scored.sort(key=lambda r: r[0], reverse=True)
    return scored[:top]


@tool(READ)
def ask_vault(question: str, sections: int = 5) -> str:
    """Find the parts of Jashan's notes that answer a question, even when worded differently ("what did I decide
    about the glasses?", "when is my MATH 115 final?", "what's the plan for the voice satellite?"). Returns the best
    matching sections with their text; answer from them and say which note it came from. Prefer this over
    search_vault for questions; search_vault is for an exact word or phrase.

    Args:
        question: His question, in his words.
        sections: How many sections to return (default 5).
    """
    if not VAULT.is_dir():
        raise VaultError(f"The vault isn't at {VAULT}.")
    best = rank_sections(question, _sections(), max(1, min(sections, 10)))
    if not best:
        return f"Nothing in the vault matches '{question}'."
    parts = []
    for _score, path, title, body in best:
        text = body if len(body) <= 900 else body[:900] + " …"
        parts.append(f"## {path}" + (f" › {title}" if title else "") + f"\n{text}")
    return "\n\n".join(parts)


def _headings(lines: list[str]) -> list[tuple[int, int, str]]:
    """(line index, level, title) for every Markdown heading outside code fences."""
    found, fenced = [], False
    for i, line in enumerate(lines):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and (m := HEADING.match(line)):
            found.append((i, len(m.group(1)), m.group(2)))
    return found


def _outline(path: str, text: str) -> str:
    """A long note's table of contents plus its opening, instead of the whole thing."""
    lines = text.splitlines()
    heads = _headings(lines)
    ends = [start for start, _, _ in heads[1:]] + [len(lines)]
    toc = [
        f"{'  ' * (level - 1)}- {title}  ({sum(len(line) + 1 for line in lines[start:end]) / 1000:.1f}k chars)"
        for (start, level, title), end in zip(heads, ends, strict=True)
    ]
    intro = "\n".join(lines[: heads[0][0]] if heads else lines).strip()[:1500]
    return (
        f"{path} is long ({len(text):,} chars), so here is its outline. Call read_note again with "
        f'section="<heading words>" to read one part, or section="all" for everything.\n\n'
        + (intro + "\n\n" if intro else "")
        + "\n".join(toc)
    )


def _section(path: str, text: str, section: str) -> str:
    """The first heading containing `section` (any case) and everything under it, down to the next
    heading of the same or a higher level."""
    lines = text.splitlines()
    heads = _headings(lines)
    wanted = section.casefold().strip()
    matches = [h for h in heads if wanted in h[2].casefold()]
    if not matches and heads:
        # The model guesses headings ("Feature ideas / backlog", "voice recognition"): 4 misses in one evening
        # (2026-11-26), each a wasted call. Take the heading sharing the most words, if it shares any.
        words = set(_terms(section))
        best = max(heads, key=lambda h: (len(words & set(_terms(h[2]))), -h[0]))
        if words & set(_terms(best[2])):
            matches = [best]
    if not matches:
        titles = ", ".join(title for _, _, title in heads[:40])
        raise VaultError(f"No heading in {path} contains '{section}'. Headings: {titles}")
    start, level, _ = matches[0]
    end = next((i for i, lvl, _ in heads if i > start and lvl <= level), len(lines))
    body = "\n".join(lines[start:end]).strip()
    others = [title for _, _, title in matches[1:6]]
    note = f"\n\n(Other headings matching '{section}': {', '.join(others)})" if others else ""
    return body[:MAX_NOTE_CHARS] + ("\n[truncated]" if len(body) > MAX_NOTE_CHARS else "") + note


@tool(READ)
def read_note(path: str, section: str = "") -> str:
    """Read a note. Paths are relative to the vault, e.g. "TODO.md", "Career/Goals.md".

    Long notes come back as an outline first; then read just the part you need with `section`.

    Args:
        path: Relative path to the note, or a folder to list.
        section: Words from a heading, e.g. "Weekend" or "MATH 115", to read only that part.
            "all" returns the whole note. Leave empty for short notes or to get a long note's outline.
    """
    note = _resolve(path)
    if note.is_dir():
        return "\n".join(sorted(p.name + ("/" if p.is_dir() else "") for p in note.iterdir()))
    if not note.exists():
        close = [str(p.relative_to(VAULT)) for p in _notes() if path.casefold() in p.name.casefold()][:8]
        raise VaultError(f"No note at '{path}'." + (f" Did you mean: {', '.join(close)}?" if close else ""))
    text = note.read_text(errors="replace")
    if section.strip() and section.strip().casefold() != "all":
        return _section(path, text, section)
    if not section.strip() and len(text) > LONG_NOTE_CHARS and _headings(text.splitlines()):
        return _outline(path, text)
    return text[:MAX_NOTE_CHARS] + ("\n[truncated]" if len(text) > MAX_NOTE_CHARS else "")


@tool(READ)
def list_notes(folder: str = "") -> str:
    """List the notes in the vault, or in one folder.

    Args:
        folder: Optional folder, e.g. "Career" or "Portfolio/Projects".
    """
    root = _resolve(folder) if folder else VAULT.resolve()
    # Compare path parts, not a string prefix: "Career" must not match "Career Fair/" (issue #5).
    notes = [p for p in _notes() if p.resolve().is_relative_to(root)]
    return f"{len(notes)} notes:\n" + "\n".join(str(p.relative_to(VAULT)) for p in notes[:120])


@tool(REVERSIBLE)
def append_to_note(path: str, text: str) -> str:
    """Add lines to the end of a note, creating it if needed.

    Args:
        path: Relative path, e.g. "Portfolio/Projects/Sommus — Build Plan.md".
        text: Markdown to append.
    """
    note = _resolve(path)
    note.parent.mkdir(parents=True, exist_ok=True)
    existing = note.read_text() if note.exists() else ""
    with note.open("a") as f:
        if existing and not existing.endswith("\n"):
            f.write("\n")
        f.write(text.rstrip() + "\n")
    # Read it back before saying so: Sommus once said "added and committed" about lines that weren't there
    # (2026-11-26). Only a result that says "verified" means the note holds the text.
    if text.rstrip() not in note.read_text():
        raise VaultError(f"Wrote to {path}, but the text isn't there when read back. Nothing was saved.")
    return f"Added {len(text.splitlines())} line(s) to {path} (verified: the note now holds them)."


@tool(REVERSIBLE)
def log_supplements(items: str, note: str = "via Sommus", scheduled: str = "") -> str:
    """Record supplements Jashan has taken just now: one row each in Nutrition/Supplement Log.md.
    Skips ones already logged today. Use this, not append_to_note, for "I took my creatine".

    Args:
        items: Comma-separated, e.g. "creatine, magnesium" (also multivitamin, hair gummies, fish oil, k2+d3).
        note: A short note for the log's last column.
        scheduled: Comma-separated items still expected today, so the reply can say what is left (optional).
    """
    names = [supplements.canon(part) for part in re.split(r"[,;]", items) if part.strip()]
    unknown = [n for n in names if n not in supplements.ALIASES]
    if unknown or not names:
        raise VaultError(
            f"Unknown supplement: {', '.join(unknown) or 'none given'}. Known: {', '.join(supplements.ALIASES)}."
        )
    path = _resolve(SUPPLEMENT_LOG)
    if not path.exists():
        raise VaultError(f"{SUPPLEMENT_LOG} doesn't exist in the vault.")
    now = datetime.now()
    text = path.read_text()
    already = supplements.taken_on(text, now.date())
    fresh = [n for n in dict.fromkeys(names) if n not in already]
    if fresh:
        rows = "".join(f"| {now.date().isoformat()} | {now:%H:%M} | {n} | {note.replace('|', '/')} |\n" for n in fresh)
        path.write_text(text + ("" if text.endswith("\n") else "\n") + rows)
    said = f"Logged {supplements.say_names(fresh)}." if fresh else "Those were already logged today."
    if fresh and (dup := [n for n in dict.fromkeys(names) if n in already]):
        said += f" {supplements.say_names(dup).capitalize()} was already logged."
    if scheduled.strip():
        left = supplements.missing([part for part in scheduled.split(",") if part.strip()], already | set(fresh))
        said += f" Still to take today: {supplements.say_names(left)}." if left else " That's everything for today."
    return said


@tool(READ)
def supplements_today(scheduled: str = "") -> str:
    """What Jashan has logged taking today in Nutrition/Supplement Log.md, and what's still to take. For "have I
    logged my supplements?", "what have I taken today?", "did I take my creatine?".

    Args:
        scheduled: Comma-separated items expected today (optional), so the answer can say what's left.
    """
    path = _resolve(SUPPLEMENT_LOG)
    if not path.exists():
        raise VaultError(f"{SUPPLEMENT_LOG} doesn't exist in the vault.")
    taken = supplements.taken_on(path.read_text(), datetime.now().date())
    said = f"Logged today: {supplements.say_names(sorted(taken))}." if taken else "Nothing logged today yet."
    if scheduled.strip():
        left = supplements.missing([part for part in scheduled.split(",") if part.strip()], taken)
        said += f" Still to take: {supplements.say_names(left)}." if left else " That's everything for today."
    return said


@tool(READ)
def todays_log(day: str = "", last: int = 40) -> str:
    """What Sommus did today (or on `day`): each request, the tools it ran, and its reply, from the vault's daily
    Sommus Log. For "what did we talk about today?", "what did I ask you earlier?", "did you already add that?".

    Args:
        day: YYYY-MM-DD (default today).
        last: How many of the most recent lines to return (default 40).
    """
    when = day.strip() or datetime.now().date().isoformat()
    path = _resolve(f"Sommus Log/{when}.md")
    if not path.exists():
        return f"No Sommus log for {when} yet."
    lines = [line for line in path.read_text().splitlines() if line.strip()]
    return "\n".join(lines[-max(5, min(last, 200)) :])


@tool(REVERSIBLE)
def log_food(text: str) -> str:
    """Note something Jashan ate in today's food log (Nutrition/Logs/YYYY-MM-DD.md). It only adds a line:
    macro totals are NOT updated, so don't claim they are. Use this, not append_to_note, for "I had the X".

    Args:
        text: What he ate, in his words, e.g. "mac and cheese bowl v2, 1 kiwi".
    """
    now = datetime.now()
    note = _resolve(f"{FOOD_LOGS}/{now.date().isoformat()}.md")
    line = f"- {now:%H:%M} ate (noted by Sommus, macros not totalled yet): {text.strip()}\n"
    note.parent.mkdir(parents=True, exist_ok=True)
    if note.exists():
        body = note.read_text()
        note.write_text(body + ("" if body.endswith("\n") else "\n") + line)
    else:
        head = (
            f"---\ndate: {now.date().isoformat()}\nweekday: {now:%A}\nstatus: eaten\ntags: [log]\n---\n"
            f"# {now:%a} {now.date().isoformat()}\n\n"
        )
        note.write_text(head + line)
    return "Noted in today's food log. The macros aren't totalled yet."


@tool(REVERSIBLE)
def add_todo(text: str) -> str:
    """Add an item to the running to-do list.

    Args:
        text: The task, e.g. "print resumes before the career fair".
    """
    note = _resolve(TODO)
    if not note.exists():
        raise VaultError(f"{TODO} doesn't exist in the vault.")
    item = f"- [ ] {text.strip()} *(added {datetime.now():%Y-%m-%d})*"
    note.write_text(with_inbox_item(note.read_text(), item))
    return f"Added to {TODO}: {text.strip()}"


@tool(REVERSIBLE)
def complete_todo(words: str, note: str = "") -> str:
    """Mark a to-do done when Jashan says he finished, submitted or handed in something ("I'm done project 3
    for ECE 150"). Ticks the matching open item and adds it to today's row of the Done table. If nothing on the
    list matches, it still records the win in the Done table.

    Args:
        words: A few words that pick out the item, e.g. "ECE 150 project 3".
        note: Optional detail to keep, e.g. "public tests 8/8".
    """
    path = _resolve(TODO)
    if not path.exists():
        raise VaultError(f"{TODO} doesn't exist in the vault.")
    text, today = path.read_text(), datetime.now().strftime("%Y-%m-%d")
    updated, done, matches = finish_item(text, words, note, today)
    if len(matches) > 1:
        options = "; ".join(matches[:5])
        raise VaultError(f"{len(matches)} open items match '{words}': {options}. Use more specific words.")
    path.write_text(updated)
    closed = ""
    schedule = _resolve(SCHEDULE)
    if schedule.exists():
        text, deadline = finish_deadline(schedule.read_text(), words)
        if deadline:
            schedule.write_text(text)
            closed = f" The deadline '{deadline}' is marked done, so it's off the 'due soon' list."
    if matches:
        return f"Ticked off in {TODO}: {done}.{closed}"
    return f"Nothing open matched '{words}', so it's recorded in the Done table: {done}.{closed}"


SCHEDULE = "Courses/schedule.toml"
DEADLINE = re.compile(r'^(\s*\{\s*what\s*=\s*"([^"]+)".*?)(\s*\},?\s*)$')


def finish_deadline(text: str, words: str) -> tuple[str, str]:
    """Mark the one upcoming-or-recent deadline whose name has every word as done = true. ('', '') when none
    or several match, so a vague phrase never closes the wrong one."""
    wanted = [w for w in _words(_short_names(words)) if w not in FILLER]
    lines, hits = text.split("\n"), []
    for i, line in enumerate(lines):
        m = DEADLINE.match(line)
        if m and "done" not in line:
            name = _words(_short_names(m.group(2)))
            if wanted and all(w in name for w in wanted):
                hits.append((i, m))
    if len(hits) != 1:
        return text, ""
    i, m = hits[0]
    lines[i] = f"{m.group(1)}, done = true{m.group(3)}"
    return "\n".join(lines), m.group(2)


OPEN_ITEM = re.compile(r"^(\s*[-*] )\[ \] (.*)$")


def _plain(item: str) -> str:
    item = re.sub(r"\[\[([^]|]+)(\|[^]]+)?]]", r"\1", item)
    item = re.sub(r"\s*\*\(added [\d-]+\)\*", "", item)
    return re.sub(r"[*_`~]", "", item).strip()


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


FILLER = {"for", "the", "a", "an", "my", "i", "im", "done", "finished", "with", "of", "and", "submitted", "it"}


def _short_names(text: str) -> str:
    """'project 3' -> 'P3', 'assignment 2' -> 'A2': how course work is written in his notes."""
    text = re.sub(r"\bproject\s*#?\s*(\d+)", r"P\1", text, flags=re.I)
    return re.sub(r"\bassignment\s*#?\s*(\d+)", r"A\1", text, flags=re.I)


def finish_item(text: str, words: str, note: str, today: str) -> tuple[str, str, list[str]]:
    """(new text, what was recorded, the open items that matched). Every word must appear in the item; numbers
    like "3" also match "P3". Nothing changes when several items match."""
    wanted = [w for w in _words(_short_names(words)) if w not in FILLER]
    lines = text.rstrip("\n").split("\n")
    found = []
    for i, line in enumerate(lines):
        if m := OPEN_ITEM.match(line):
            have = _words(_plain(m.group(2)))
            joined = " ".join(have)
            if wanted and all(
                w in have or any(h.endswith(w) and h[: -len(w)].isalpha() for h in have) or (len(w) > 3 and w in joined)
                for w in wanted
            ):
                found.append((i, m))
    if len(found) > 1:
        return text, "", [_plain(m.group(2)) for _, m in found]
    extra = f" ({note.strip()})" if note.strip() else ""
    if found:
        i, m = found[0]
        lines[i] = f"{m.group(1)}[x] {m.group(2)} *(done {today}{extra and ': ' + note.strip()})*"
        done = _plain(m.group(2))
    else:
        done = words.strip()
    done_text = (done[:90].rstrip() + "…" if len(done) > 90 else done) + extra
    lines = _with_done_row(lines, today, done_text)
    return "\n".join(lines) + "\n", done_text, [_plain(m.group(2)) for _, m in found]


def _with_done_row(lines: list[str], today: str, what: str) -> list[str]:
    """Add `what` to today's row of the "## Done" table (newest row first), making the row or table if needed."""
    what = what.replace("|", "/")
    start = next((i for i, line in enumerate(lines) if line.strip().startswith("## Done")), None)
    if start is None:
        return [*lines, "", "## Done (recent)", "| Date | What |", "|---|---|", f"| {today} | {what} |"]
    for i in range(start + 1, len(lines)):
        if lines[i].startswith(f"| {today} |"):
            lines[i] = lines[i].rstrip().rstrip("|").rstrip() + f" · {what} |"
            return lines
        if lines[i].startswith("## "):
            break
    header = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("|---")), None)
    if header is None:
        lines[start + 1 : start + 1] = ["| Date | What |", "|---|---|", f"| {today} | {what} |"]
    else:
        lines.insert(header + 1, f"| {today} | {what} |")
    return lines


def with_inbox_item(text: str, item: str) -> str:
    """The note with `item` at the end of its inbox section, made above "## Done" if it's missing.
    Appending to the end of the file put new items under the Done table, where nothing read them."""
    lines = text.rstrip("\n").split("\n")
    if INBOX in lines:
        at = lines.index(INBOX) + 1
        while at < len(lines) and not lines[at].startswith("## "):
            at += 1
        while lines[at - 1].strip() == "":
            at -= 1
        lines.insert(at, item)
    else:
        done = next((i for i, line in enumerate(lines) if line.strip().startswith("## Done")), len(lines))
        lines[done:done] = [INBOX, "", item, ""]
    return "\n".join(lines) + "\n"


@tool(REVERSIBLE)
def commit_vault(message: str = "Update notes") -> str:
    """Save the vault's changes to git. Do this after writing notes so nothing is lost.

    Args:
        message: Short summary of what changed (optional: "Update notes" if left out).
    """
    if not (VAULT / ".git").is_dir():
        raise VaultError("The vault isn't a git repository.")

    def git(*args: str) -> subprocess.CompletedProcess:
        # A timeout: a git stuck on a hook, a signing or credential prompt used to hang this node, and every
        # vault tool with it.
        try:
            return subprocess.run(["git", "-C", str(VAULT), *args], capture_output=True, text=True, timeout=30)
        except subprocess.TimeoutExpired:
            raise VaultError(f"git {args[0]} took over 30 s and was stopped; try again in a minute.") from None

    if not git("status", "--porcelain").stdout.strip():
        return "Nothing to commit — the vault is already up to date."
    for args in (["add", "-A"], ["commit", "-m", message]):
        result = git(*args)
        if result.returncode != 0:
            raise VaultError(f"git {args[0]} failed: {result.stderr.strip()}")
    return f"Committed: {message}"


@tool(REVERSIBLE)
def remember(fact: str) -> str:
    """Save a lasting fact about Jashan so it's known in every future conversation.

    Args:
        fact: One short sentence, e.g. "Gym days are Monday, Wednesday and Friday at 7 AM".
    """
    try:
        return memory.remember(MEMORY, fact)
    except memory.MemoryError as e:
        raise VaultError(str(e)) from e


@tool(REVERSIBLE)
def forget(words: str) -> str:
    """Remove a remembered fact, or a line of the diary, that's wrong, out of date or unwanted.

    Args:
        words: Words from the fact or diary line, e.g. "gym days" — or a diary date like "2026-10-12" to drop
            that whole day.
    """
    try:
        return memory.forget(MEMORY, words)
    except memory.MemoryError as fact_error:
        if not str(fact_error).startswith("No remembered fact"):
            raise VaultError(str(fact_error)) from fact_error
    try:
        return diary.forget(DIARY, words)
    except memory.MemoryError as e:
        raise VaultError(str(e)) from e


@tool(READ)
def list_memories() -> str:
    """Everything Jashan has asked to be remembered, plus the diary's open follow-ups."""
    known = memory.facts(MEMORY)
    out = "\n".join(f"- {f}" for f in known) if known else "Nothing remembered yet."
    follow = diary.open_follow_ups(diary.entries(DIARY), datetime.now().date())
    if follow:
        out += "\n\nDiary follow-ups:\n" + "\n".join(f"- {f.text} (from {e.day:%a %b %-d})" for e, f in follow)
    return out


@tool(READ)
def recall_diary(query: str = "") -> str:
    """What happened on an earlier day, from Sommus's diary (written each night from the conversations).

    Args:
        query: A day ("yesterday", "monday", "2026-10-12") or words ("interview", "physics midterm").
            Empty for the last few days.
    """
    return diary.search(DIARY, query, datetime.now().date())


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
