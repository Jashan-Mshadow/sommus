"""Campus engine: class and deadline answers from a schedule file, with no model."""

import tomllib
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from sommus.brain import campus, fastpath

ZONE = ZoneInfo("America/Toronto")
RAW = tomllib.loads("""
term_start = 2026-09-08
term_end = 2026-12-08
breaks = [{ from = 2026-10-12, to = 2026-10-16 }]
weekly = [
  { course = "ECE 150", kind = "LEC", day = "Mon", start = 08:30:00, end = 09:20:00, room = "E7 5353" },
  { course = "MATH 117", kind = "LEC", day = "Mon", start = 11:30:00, end = 12:20:00, room = "E7 5353" },
  { course = "MATH 117", kind = "TUT", day = "Mon", start = 14:30:00, end = 16:20:00, room = "DWE 3517" },
]
once = [
  { course = "ECE 198", kind = "LAB", date = 2026-09-23, start = 08:30:00, end = 10:20:00, room = "E2 1792" },
  { course = "MATH 115", kind = "EXAM", date = 2026-10-26, start = 20:00:00, room = "TBA" },
]
deadlines = [
  { what = "ECE 150 Project 1", due = 2026-09-29T22:00:00 },
  { what = "ECE 105 Assignment 1", due = 2026-09-20T23:59:00 },
]
""")
# Starts late and pauses around the midterm (one TOML inline table can't wrap, so it's added here).
RAW["weekly"].append(
    {"course": "MATH 115", "kind": "TUT", "day": "Tue", "start": time(14, 30), "end": time(16, 20),
     "room": "DWE 3516", "first": date(2026, 9, 22), "skip": [{"from": date(2026, 10, 21), "to": date(2026, 10, 27)}]}
)  # fmt: skip
SCHEDULE = campus.Schedule(RAW)


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=ZONE)


def test_weekly_slots_respect_first_date_skips_and_breaks():
    assert [s.course for s in SCHEDULE.on(date(2026, 9, 15))] == []  # MATH 115 TUT starts Sept 22
    assert [s.course for s in SCHEDULE.on(date(2026, 9, 22))] == ["MATH 115"]
    assert SCHEDULE.on(date(2026, 10, 13)) == []  # reading week
    assert SCHEDULE.on(date(2026, 10, 27)) == []  # skipped around the midterm
    assert [s.kind for s in SCHEDULE.on(date(2026, 10, 26))] == ["LEC", "LEC", "TUT", "EXAM"]
    assert SCHEDULE.on(date(2026, 12, 14)) == []  # after term


def test_next_class_later_today_with_countdown():
    assert campus.next_class(SCHEDULE, at("2026-09-21 07:50")) == (
        "Next is ECE 150 lecture at 8:30 AM in E7 5353, in 40 minutes."
    )


def test_next_class_mentions_the_one_you_are_in():
    out = campus.next_class(SCHEDULE, at("2026-09-21 11:45"))
    assert out.startswith("You're in MATH 117 lecture until 12:20 PM. Next is MATH 117 tutorial at 2:30 PM")


def test_next_class_skips_the_weekend_and_reading_week():
    assert "Monday at 8:30 AM: ECE 150 lecture" in campus.next_class(SCHEDULE, at("2026-09-19 15:00"))
    assert "Monday, October 19" in campus.next_class(SCHEDULE, at("2026-10-09 17:00"))


def test_today_lists_only_what_is_left():
    out = campus.day_summary(SCHEDULE, date(2026, 9, 21), at("2026-09-21 10:00"))
    assert out == "2 more today: 11:30 AM MATH 117 lecture in E7 5353; 2:30 PM MATH 117 tutorial in DWE 3517."
    done = campus.day_summary(SCHEDULE, date(2026, 9, 21), at("2026-09-21 17:00"))
    assert done.startswith("You're done for today.") and "tomorrow at 2:30 PM" in done


def test_other_day_has_finish_time_and_hides_tba_rooms():
    out = campus.day_summary(SCHEDULE, date(2026, 10, 26), at("2026-10-25 12:00"))
    assert out.startswith("Tomorrow: 8:30 AM ECE 150 lecture")
    assert "8 PM MATH 115 midterm." in out and "TBA" not in out


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("where's my next class", "Next is MATH 117 lecture at 11:30 AM"),
        ("when is my next lecture", "Next is MATH 117 lecture"),
        ("what classes do I have tomorrow", "Tomorrow: 2:30 PM MATH 115 tutorial"),
        ("any more classes today", "2 more today"),
        ("what's my first class on monday", "Your first class today is ECE 150 lecture at 8:30 AM"),
        ("classes on tuesday", "Tomorrow:"),
    ],
)
def test_answers_by_question(text, expected):
    assert expected in campus.answer(SCHEDULE, fastpath.words(text), at("2026-09-21 09:40"))


def test_due_this_week_and_on_a_day():
    now = at("2026-09-19 12:00")
    assert campus.due_summary(SCHEDULE, now) == "Due soon: ECE 105 Assignment 1, tomorrow."
    assert campus.due_answer(SCHEDULE, fastpath.words("what's due tomorrow"), now) == (
        "Due tomorrow: ECE 105 Assignment 1."
    )
    assert campus.due_answer(SCHEDULE, fastpath.words("anything due today"), now) == "Nothing due today."
    later = at("2026-09-27 09:00")
    assert "ECE 150 Project 1, Tuesday at 10 PM" in campus.due_answer(SCHEDULE, ["due"], later)


def test_today_json_shape(tmp_path):
    todo = tmp_path / "TODO.md"
    todo.write_text("# TODO\n\n## Weekend\n- [ ] 1. ECE 190 video [[Notes|here]]\n- [x] done\n\n## Later\n- [ ] no\n")
    data = campus.write_today(SCHEDULE, at("2026-09-21 07:00"), tmp_path / "today.json", todo)
    assert (tmp_path / "today.json").exists()
    assert data["date"] == "2026-09-21" and len(data["classes_today"]) == 3
    assert data["next_class"]["course"] == "ECE 150" and data["next_class"]["kind"] == "lecture"
    assert data["open_tasks"] == ["ECE 190 video Notes"]


CAMPUS = lambda kind, tokens: f"{kind}:{' '.join(tokens)}"  # noqa: E731


@pytest.mark.parametrize(
    ("text", "intent"),
    [
        ("where's my next class", "campus"),
        ("What classes do I have today?", "campus"),
        ("what are my classes tomorrow", "campus"),
        ("when does my first lecture start tomorrow", "campus"),
        ("do I have any labs on wednesday", "campus"),
        ("what's due this week", "due"),
        ("anything due tomorrow", "due"),
        ("deadlines", "due"),
    ],
)
def test_fast_path_claims_class_and_deadline_questions(text, intent):
    found = fastpath.match(text, campus=CAMPUS)
    assert found is not None and found.intent == intent and found.local is not None


@pytest.mark.parametrize(
    "text",
    [
        "what's on my calendar this week",  # personal calendar: Claude Code reads Google
        "am I free tomorrow afternoon",
        "cancel my classes",
        "what classes should i take next term",
        "when is my math 115 midterm",
        "email my prof that the assignment is due tomorrow",
        "why is the deadline so early",
    ],
)
def test_fast_path_leaves_everything_else(text):
    found = fastpath.match(text, campus=CAMPUS)
    assert found is None or found.intent not in {"campus", "due"}


# ------------------------------------------------------------------ "the rest of today and tomorrow"

AGENDA = campus.Schedule(
    tomllib.loads("""
term_start = 2026-09-08
term_end = 2026-12-08
weekly = [
  { course = "ECE 150", kind = "LEC", day = "Mon", start = 08:30:00, end = 09:20:00, room = "E7 5353" },
  { course = "MATH 117", kind = "TUT", day = "Mon", start = 14:30:00, end = 16:20:00, room = "DWE 3517" },
  { course = "ECE 105", kind = "LEC", day = "Tue", start = 10:30:00, end = 11:20:00, room = "RCH 101" },
]
deadlines = [
  { what = "Early quiz", due = 2026-09-21T09:00:00 },
  { what = "ECE 150 Lab 2", due = 2026-09-21T22:00:00 },
  { what = "ECE 105 Assignment 2", due = 2026-09-22T23:59:00 },
  { what = "Far away", due = 2026-09-30T23:59:00 },
]
""")
)
TODAY_AND_TOMORROW = ["whats", "on", "my", "to", "do", "list", "for", "the", "rest", "of", "today", "and", "tomorrow"]


def test_classes_that_are_over_are_not_left_today():
    said = campus.agenda(AGENDA, at("2026-09-21 13:00"), TODAY_AND_TOMORROW)  # a Monday, after the 8:30 lecture
    assert "ECE 150 lecture" not in said and "MATH 117 tutorial in DWE 3517" in said
    assert "Early quiz" not in said  # due at 9, already past
    assert "Due today: ECE 150 Lab 2 at 10 PM" in said
    assert "due tomorrow: ECE 105 Assignment 2" in said and "Far away" not in said
    assert "Tomorrow: 10:30 AM ECE 105 lecture in RCH 101." in said


def test_a_class_in_progress_is_said_to_be_on_now_and_a_finished_day_is_empty():
    assert "on now until 4:20 PM" in campus.agenda(AGENDA, at("2026-09-21 15:00"), ["rest", "of", "today"])
    said = campus.agenda(AGENDA, at("2026-09-21 21:00"), ["rest", "of", "today"])
    assert said.startswith("No classes left today.") and "Lab 2" in said
    assert campus.agenda(AGENDA, at("2026-09-21 23:00"), ["today"]).endswith("Nothing due today.")


def test_tomorrow_alone_skips_today():
    said = campus.agenda(AGENDA, at("2026-09-21 13:00"), ["tomorrow"])
    assert "left today" not in said and "MATH 117" not in said and "ECE 105 lecture" in said


TABLE_NOTE = """# TODO

## 📅 The next 7 days

| When | What |
|---|---|
| **Tue Dec 22 - Tue Dec 29** | break, no hardware: robot branch, **LeetCode** (later). Plan: [[Break (Dec 22)]] |
| **Wed Dec 30** | home, hardware available |
| **Coming up** | something closes Jan 6 |

## 🎓 School
- [x] **Done thing**
- [ ] **ECE 150 Project 4 IOU (Nov 23):** a long story about why. Next: more of it.
- [ ] **MATH 115:** read chapter 2. Then the rest

## Non-school
- [ ] **LeetCode (NeetCode):** Two Sum next
- [ ] Later: try the switch (sim2real)
- [ ] Message a friend

## 📥 Inbox
- [ ] fix phone_timer *(added 2026-11-28)*

## Done (recent)
- [ ] never read
"""


def test_a_table_first_section_gives_todays_plan_then_every_other_open_task_by_name(tmp_path):
    """Read as ticks only, this shape gave an empty list: "what's on my list" missed nearly everything."""
    todo = tmp_path / "TODO.md"
    todo.write_text(TABLE_NOTE)
    rest = [
        "ECE 150 Project 4 IOU",
        "MATH 115: read chapter 2",
        "Later: try the switch",
        "Message a friend",
    ]
    ranked, added = campus.task_sections(todo, date(2026, 12, 23))
    assert ranked == ["robot branch", "LeetCode", *rest]
    assert added == ["fix phone_timer"]
    assert campus.task_sections(todo, date(2026, 12, 30))[0][:2] == ["home", "hardware available"]
    # a day the table doesn't cover still has a list
    assert campus.task_sections(todo, date(2027, 1, 3))[0] == [
        *rest[:2],
        "LeetCode: Two Sum next",
        *rest[2:],
    ]
    assert campus.task_sections(todo, date(2026, 12, 23), backlog=False)[0] == ["robot branch", "LeetCode"]


def test_a_planned_row_can_cross_new_year():
    row = "| Tue Dec 29 - Mon Jan 4 | rest: books, films |"
    assert campus.planned(row, date(2026, 12, 31)) == ["books", "films"]
    assert campus.planned(row, date(2027, 1, 4)) == ["books", "films"]
    assert campus.planned(row, date(2027, 1, 5)) == []
    assert campus.planned("| When | What |", date(2027, 1, 4)) == []
