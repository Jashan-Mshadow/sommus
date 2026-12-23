import pytest
from mcp import Client

from sommus.nodes.laptop import macos
from sommus.nodes.laptop.server import server

EXPECTED_TIERS = {
    "get_battery": "read",
    "who_is_here": "read",
    "get_audio_output": "read",
    "list_embedded_files": "read",
    "find_contact": "read",
    "read_messages": "read",
    "list_contacts": "read",
    "read_pdf": "read",
    "save_browser_tab": "reversible",
    "run_shell": "destructive",
    "list_page_links": "read",
    "click_page_link": "reversible",
    "compose_email": "reversible",
    "click": "reversible",
    "wait": "read",
    "list_browser_tabs": "read",
    "read_browser_tab": "read",
    "focus_browser_tab": "reversible",
    "close_browser_tabs": "reversible",
    "type_text": "reversible",
    "screenshot": "read",
    "download_url": "reversible",
    "send_message": "destructive",
    "get_brightness": "read",
    "set_brightness": "reversible",
    "get_wifi": "read",
    "set_wifi": "destructive",
    "press_keys": "reversible",
    "get_now_playing": "read",
    "list_shortcuts": "read",
    "run_shortcut": "reversible",
    "create_reminder": "reversible",
    "list_reminders": "read",
    "get_clipboard": "read",
    "set_clipboard": "reversible",
    "find_files": "read",
    "read_file": "read",
    "append_to_file": "reversible",
    "open_file": "reversible",
    "get_volume": "read",
    "list_apps": "read",
    "set_volume": "reversible",
    "set_mute": "reversible",
    "open_app": "reversible",
    "open_url": "reversible",
    "media_control": "reversible",
    "notify": "reversible",
    "announce": "reversible",
    "ble_plug_on": "reversible",
    "ble_plug_off": "reversible",
    "ble_plug_status": "read",
    "set_quiet": "reversible",
    "lock_screen": "reversible",
    "list_people": "read",
    "forget_person": "destructive",
    "sleep_display": "reversible",
    "quit_app": "destructive",
    "sleep_computer": "destructive",
    # windows: moving them is undone by moving them back
    "list_windows": "read",
    "snap_window": "reversible",
    "move_window": "reversible",
    "move_window_to_display": "reversible",
    "minimize_window": "reversible",
    "hide_app": "reversible",
    "arrange_side_by_side": "reversible",
    # Terminal: typing into a tab runs commands, so it sits with run_shell
    "list_terminal_tabs": "read",
    "read_terminal": "read",
    "send_to_terminal": "destructive",
    "open_terminal": "destructive",
    "close_terminal_tab": "destructive",
    # screen-aware (screen.py)
    "read_screen": "read",
    "look_at_screen": "read",
    "find_on_screen": "read",
    "click_text": "reversible",
    "type_into": "reversible",
}


async def test_every_tool_declares_the_expected_tier():
    from sommus.brain.permissions import tier_from_annotations

    async with Client(server) as client:
        tools = (await client.list_tools()).tools
    assert {t.name: tier_from_annotations(t.annotations).value for t in tools} == EXPECTED_TIERS
    assert all(t.description for t in tools)


async def test_action_errors_reach_the_model_as_readable_tool_errors():
    async with Client(server) as client:
        result = await client.call_tool("open_url", {"url": "file:///etc/passwd"})
    assert result.is_error
    assert "Only http:// and https://" in result.content[0].text


async def test_set_volume_reports_new_state(monkeypatch):
    scripts = []

    def fake_osascript(*lines, argv=()):
        scripts.append(lines)
        return "output volume:30, input volume:50, alert volume:100, output muted:false"

    monkeypatch.setattr(macos, "_osascript", fake_osascript)
    async with Client(server) as client:
        result = await client.call_tool("set_volume", {"level": 30})
    assert result.content[0].text == "Volume 30%."
    assert scripts[0] == ("set volume output volume 30 without output muted",)


async def test_protected_apps_cannot_be_quit(monkeypatch):
    monkeypatch.setenv("SOMMUS_PROTECT_APPS", "Terminal,Claude")
    monkeypatch.setattr(macos, "running_apps", lambda: [macos.RunningApp("Terminal", 1), macos.RunningApp("Notes", 2)])
    async with Client(server) as client:
        result = await client.call_tool("quit_app", {"name": "Terminal"})
    assert result.is_error and "protected" in result.content[0].text


async def test_list_apps_marks_protected_apps(monkeypatch):
    monkeypatch.setenv("SOMMUS_PROTECT_APPS", "Terminal")
    monkeypatch.setattr(macos, "running_apps", lambda: [macos.RunningApp("Terminal", 1), macos.RunningApp("Notes", 2)])
    monkeypatch.setattr(macos, "frontmost_app", lambda: "Notes")
    async with Client(server) as client:
        result = await client.call_tool("list_apps", {})
    assert "Terminal (protected, can't be quit)" in result.content[0].text
    assert "Notes," in result.content[0].text or "Notes." in result.content[0].text


async def test_run_shell_returns_output_and_exit_code():
    async with Client(server) as client:
        ok = await client.call_tool("run_shell", {"command": "echo hello"})
        failed = await client.call_tool("run_shell", {"command": "exit 3"})
    assert ok.content[0].text.strip() == "hello"
    assert "Exit code 3" in failed.content[0].text


async def test_run_shell_refuses_sudo():
    async with Client(server) as client:
        result = await client.call_tool("run_shell", {"command": "sudo whoami"})
    assert result.is_error and "sudo" in result.content[0].text


async def test_run_shell_stops_a_hanging_command():
    async with Client(server) as client:
        result = await client.call_tool("run_shell", {"command": "sleep 5", "timeout": 0.5})
    assert result.is_error and "was stopped" in result.content[0].text


def test_typing_refuses_when_sommus_own_terminal_is_in_front(monkeypatch):
    """A poem meant for Google Docs was typed into Sommus's prompt and read back as requests."""
    from sommus.nodes.laptop import macos, server

    monkeypatch.setattr(macos, "frontmost_app", lambda: "Terminal")
    monkeypatch.setattr(macos, "protected_apps", lambda: {"terminal", "claude"})
    monkeypatch.setattr(macos, "type_text", lambda text, press_return: len(text))
    with pytest.raises(macos.ActionError, match="that's where Sommus itself runs"):
        server.type_text("a poem")


def test_typing_focuses_the_app_it_was_given_first(monkeypatch):
    from sommus.nodes.laptop import macos, server

    opened = []
    monkeypatch.setattr(macos, "open_app", opened.append)
    monkeypatch.setattr(macos, "frontmost_app", lambda: "Google Chrome")
    monkeypatch.setattr(macos, "protected_apps", lambda: {"terminal"})
    monkeypatch.setattr(macos, "type_text", lambda text, press_return: len(text))
    monkeypatch.setattr(server.time, "sleep", lambda _: None)
    assert "Typed 6 characters" in server.type_text("a poem", app="Google Chrome")
    assert opened == ["Google Chrome"]


def test_reminder_list_name_never_becomes_applescript(monkeypatch):
    """A list name with a quote in it used to be pasted into the script: arbitrary AppleScript, no PIN."""
    from sommus.nodes.laptop import apps

    seen = {}

    def fake_osascript(*lines, argv=(), timeout=10):
        seen["script"], seen["argv"] = " ".join(lines), argv
        return ""

    monkeypatch.setattr(apps, "_osascript", fake_osascript)
    evil = 'x" & (do shell script "touch /tmp/pwned") & "'
    apps.create_reminder("buy milk", None, evil)

    assert "do shell script" not in seen["script"]
    assert "item 2 of argv" in seen["script"]
    assert seen["argv"] == ("buy milk", evil)


def test_a_download_name_can_never_leave_its_folder(tmp_path, monkeypatch):
    from sommus.nodes.laptop import files

    written = []

    def fake_run(args, timeout=10):
        target = args[args.index("-o") + 1]
        written.append(target)
        open(target, "wb").write(b"%PDF-1.7")
        return ""

    monkeypatch.setattr(files, "_run", fake_run)
    saved = files.download_url("https://example.com/x.pdf", str(tmp_path), "../../.zshrc")
    assert saved.parent == tmp_path and saved.name == "zshrc"


def test_tabs_close_from_the_highest_index_down(monkeypatch):
    """Closing 1.2 first would renumber 1.5 to 1.4 and close the wrong tab."""
    from sommus.nodes.laptop import browser

    tabs = [browser.Tab(1, i, f"tab {i}", f"https://x/{i}") for i in range(1, 7)] + [browser.Tab(2, 1, "Netflix", "n")]
    scripts = []
    monkeypatch.setattr(browser, "list_tabs", lambda: tabs)
    monkeypatch.setattr(browser, "_script", lambda body, timeout=20: scripts.append(body) or "")
    closed = browser.close_tabs(["1.2", "1.5", "Netflix", "1.2"])

    assert scripts == ["close tab 1 of window 2", "close tab 5 of window 1", "close tab 2 of window 1"]
    assert [t.title for t in closed] == ["tab 2", "tab 5", "Netflix"]


async def test_run_shell_stops_a_background_child_that_holds_the_pipe():
    """A child that outlives its shell used to keep run_shell waiting well past the timeout."""
    import time

    started = time.monotonic()
    async with Client(server) as client:
        result = await client.call_tool("run_shell", {"command": "sleep 30 & sleep 30", "timeout": 0.5})
    assert result.is_error and "was stopped" in result.content[0].text
    assert time.monotonic() - started < 10
