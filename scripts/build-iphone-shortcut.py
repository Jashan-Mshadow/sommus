"""Build the Sommus iPhone Shortcut as a file, so it never has to be put together by hand in the Shortcuts app.

Hand-building docs/IPHONE.md's twelve branches went wrong: from Nov 5 to 28 the server handed the phone three
"play the playlist" actions and an alarm, and none of them ran (no /phone/done ever arrived). This writes the whole
Version 2 Shortcut (Dictate -> /ask with v=2 -> one branch per action -> speak the reply) and signs it with macOS's
`shortcuts sign`, so it imports on the iPhone with one tap (AirDrop it, then Add Shortcut).

    uv run --no-sync python -I scripts/build-iphone-shortcut.py            # -> data/Sommus.shortcut (signed)
    uv run --no-sync python -I scripts/build-iphone-shortcut.py --unsigned  # the plain plist, for a look

The action vocabulary matches src/sommus/phone_more.py VOCABULARY; add a branch here when one is added there.
"""

from __future__ import annotations

import argparse
import plistlib
import subprocess
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = "http://100.101.226.81:8780"
OBJ = "￼"  # where a variable sits inside a text field
SLEEP_FOCUS = {"Identifier": "com.apple.sleep.sleep-mode", "DisplayString": "Sleep"}
DND_FOCUS = {"Identifier": "com.apple.donotdisturb.mode.default", "DisplayString": "Do Not Disturb"}


def new_id() -> str:
    return str(uuid.uuid4()).upper()


# ---------------------------------------------------------------- how Shortcuts encodes values


def output(uid: str, name: str) -> dict:
    return {"Type": "ActionOutput", "OutputUUID": uid, "OutputName": name}


REPEAT_ITEM = {"Type": "Variable", "VariableName": "Repeat Item"}


def attachment(ref: dict) -> dict:
    """A whole field set to one variable (a dictionary, a list, media)."""
    return {"Value": ref, "WFSerializationType": "WFTextTokenAttachment"}


def text(*parts: str | dict) -> dict:
    """A text field: plain strings and variables (dicts from output()) in order."""
    string, ranges = "", {}
    for part in parts:
        if isinstance(part, dict):
            ranges[f"{{{len(string)}, 1}}"] = part
            string += OBJ
        else:
            string += part
    value: dict = {"string": string}
    if ranges:
        value["attachmentsByRange"] = ranges
    return {"Value": value, "WFSerializationType": "WFTextTokenString"}


def json_body(fields: list[tuple[str, int, dict]]) -> dict:
    """Request Body JSON: (key, item type, value) with item type 0 = Text, 3 = Number."""
    items = [{"WFItemType": kind, "WFKey": text(key), "WFValue": value} for key, kind, value in fields]
    return {"Value": {"WFDictionaryFieldValueItems": items}, "WFSerializationType": "WFDictionaryFieldValue"}


class Builder:
    def __init__(self):
        self.actions: list[dict] = []

    def add(self, identifier: str, **params) -> str:
        uid = params.pop("UUID", None) or new_id()
        full = identifier if identifier.startswith("com.") else f"is.workflow.actions.{identifier}"
        self.actions.append({"WFWorkflowActionIdentifier": full, "WFWorkflowActionParameters": {"UUID": uid, **params}})
        return uid

    def value(self, key: str, source: dict, name: str | None = None) -> dict:
        """Get Dictionary Value `key` from `source`; returns a reference to the result."""
        uid = self.add(
            "getvalueforkey",
            WFGetDictionaryValueType="Value",
            WFDictionaryKey=key,
            WFInput=attachment(source),
            CustomOutputName=name or key.capitalize(),
        )
        return output(uid, name or key.capitalize())

    def if_(self, subject: dict, condition: int, compare: str = "") -> str:
        """If `subject` ... (4 = is, 99 = contains, 100 = has any value). Returns the group id for else/end."""
        group = new_id()
        params = {
            "GroupingIdentifier": group,
            "WFControlFlowMode": 0,
            "WFCondition": condition,
            "WFInput": {"Type": "Variable", "Variable": attachment(subject)},
        }
        if compare:
            params["WFConditionalActionString"] = compare
        self.add("conditional", **params)
        return group

    def otherwise(self, group: str) -> None:
        self.add("conditional", GroupingIdentifier=group, WFControlFlowMode=1)

    def end_if(self, group: str) -> None:
        self.add("conditional", GroupingIdentifier=group, WFControlFlowMode=2)


# ---------------------------------------------------------------- the Shortcut


def build() -> dict:
    b = Builder()
    heard = output(
        b.add("dictatetext", WFDictateTextStopListening="After Pause", WFSpeechLanguage="en-US"), "Dictated Text"
    )
    asked_id = b.add(
        "downloadurl",
        WFURL=f"{SERVER}/ask",
        WFHTTPMethod="POST",
        WFHTTPBodyType="JSON",
        ShowHeaders=False,
        WFJSONValues=json_body([("text", 0, text(heard)), ("v", 3, text("2"))]),
    )
    answer = output(asked_id, "Contents of URL")

    # Hard sleep's wake/sleep answers come as the single `action`, never in `actions`: nothing to do for them.
    actions = b.value("actions", answer, "Phone Actions")
    loop = new_id()
    b.add("repeat.each", GroupingIdentifier=loop, WFControlFlowMode=0, WFInput=attachment(actions))

    def flag(name: str) -> str:
        """If the action carries is_<name> (phone_more.tagged). "If <text> is <word>" came in blank on the phone
        (2026-11-28), so every branch checks "has any value" on a flag instead: no typed-in word to lose."""
        return b.if_(b.value(f"is_{name}", REPEAT_ITEM, f"Is {name.replace('_', ' ')}"), 100)

    def branch(name: str, body) -> None:
        group = flag(name)
        body()
        b.end_if(group)

    def key(name: str) -> dict:
        return b.value(name, REPEAT_ITEM, name.capitalize())

    branch("flashlight_on", lambda: b.add("flashlight", WFFlashlightSetting="On"))
    branch("flashlight_off", lambda: b.add("flashlight", WFFlashlightSetting="Off"))

    def send_text():
        to, message = key("to"), key("message")
        # Show When Run stays on: he taps Send, which is the confirmation for a message.
        b.add("sendmessage", WFSendMessageContent=text(message), WFSendMessageActionRecipients=text(to),
              ShowWhenRun=True)  # fmt: skip

    branch("text", send_text)

    def alarm():
        at = key("time")
        dates = output(b.add("detect.date", WFInput=attachment(at)), "Dates")
        b.add(
            "com.apple.mobiletimer-framework.MobileTimerIntents.MTCreateAlarmIntent",
            dateComponents=text(dates),
            ShowWhenRun=True,
        )
        # Tell Sommus the alarm was really made, so it stops saying "it may not ring".
        b.add("downloadurl", WFURL=f"{SERVER}/phone/done", WFHTTPMethod="POST", WFHTTPBodyType="JSON",
              WFJSONValues=json_body([("action", 0, text("alarm"))]))  # fmt: skip

    branch("alarm", alarm)

    def music():
        g = flag("pause")
        b.add("pausemusic", WFPlayPauseBehavior="Pause")
        b.end_if(g)
        g = flag("next")
        b.add("skipforward")
        b.end_if(g)
        g = flag("previous")
        b.add("skipback", WFSkipBackBehavior="Previous Song")
        b.end_if(g)
        g = flag("play_named")  # "play my gym playlist": that playlist from his library
        what = key("what")
        playlist = output(b.add("get.playlist", WFPlaylistName=text(what)), "Playlist")
        b.add("playmusic", WFMediaItems=attachment(playlist), WFPlayMusicActionShuffle="Off")
        b.end_if(g)
        g = flag("play_plain")
        b.add("pausemusic", WFPlayPauseBehavior="Play")
        b.end_if(g)

    branch("music", music)

    def focus(on: bool):
        def body():
            g = flag("sleep")
            b.add("dnd.set", Enabled=on, FocusModes=SLEEP_FOCUS)
            b.otherwise(g)
            b.add("dnd.set", Enabled=on, FocusModes=DND_FOCUS)
            b.end_if(g)

        return body

    branch("focus_on", focus(True))
    branch("focus_off", focus(False))

    def open_link(field: str):
        def body():
            b.add("openurl", WFInput=attachment(key(field)))

        return body

    branch("open_app", open_link("url"))  # the server sends the app's link (phone_more.APP_LINKS)
    branch("open_url", open_link("url"))
    branch("navigate", open_link("url"))  # an Apple Maps directions link

    def timer():
        seconds = key("seconds")
        b.add("timer.start", WFDuration={"Value": {"Magnitude": attachment(seconds), "Unit": "sec"},
                                         "WFSerializationType": "WFQuantityFieldValue"})  # fmt: skip

    branch("timer", timer)
    branch("volume", lambda: b.add("setvolume", WFVolume=text(key("fraction"))))
    branch("brightness", lambda: b.add("setbrightness", WFBrightness=text(key("fraction"))))

    def run_shortcut():
        name, given = key("name"), key("input")
        b.add("runworkflow", WFWorkflowName=text(name), WFInput=text(given), WFShowWorkflow=False)

    branch("shortcut", run_shortcut)
    b.add("repeat.each", GroupingIdentifier=loop, WFControlFlowMode=2)

    reply = b.value("reply", answer, "Reply")
    b.add("speaktext", WFText=text(reply))

    return {
        "WFWorkflowName": "Sommus",
        "WFWorkflowClientVersion": "2607.0.2",
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowIcon": {"WFWorkflowIconStartColor": 4282601983, "WFWorkflowIconGlyphNumber": 59511},
        "WFWorkflowImportQuestions": [],
        "WFWorkflowTypes": ["Watch"],
        "WFWorkflowInputContentItemClasses": ["WFStringContentItem"],
        "WFQuickActionSurfaces": [],
        "WFWorkflowHasShortcutInputVariables": False,
        "WFWorkflowActions": b.actions,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--unsigned", action="store_true")
    parser.add_argument("--out", default=str(ROOT / "data" / "Sommus.shortcut"))
    args = parser.parse_args()
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    plain = out.with_name(out.stem + "-unsigned.shortcut")  # `shortcuts sign` refuses an input not named .shortcut
    plain.write_bytes(plistlib.dumps(build(), fmt=plistlib.FMT_BINARY))
    if args.unsigned:
        print(plain)
        return
    done = subprocess.run(
        ["shortcuts", "sign", "--mode", "anyone", "--input", str(plain), "--output", str(out)],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0 or not out.exists():
        sys.exit(f"shortcuts sign failed: {done.stderr.strip() or done.stdout.strip()}")
    print(out)


if __name__ == "__main__":
    main()
