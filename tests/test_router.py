import pytest

from core.router import Action, Router, normalize, plan
from core.tool_registry import ToolRegistry
from security.audit_logger import AuditLogger
from security.permission_manager import PermissionManager
from tests.fakes import FakeApprover, FakeHelper
from tools.applications import build_tools


def acts(text):
    p = plan(text)
    assert p is not None, f"not routed: {text!r}"
    return [(a.tool, a.args) for a in p.actions]


def test_normalize():
    assert normalize("Hey Jarvis, could you please OPEN Spotify?") == "open spotify"
    assert normalize("jarvis: volume 30!") == "volume 30"


@pytest.mark.parametrize("text,expected", [
    ("open spotify", [("open_app", {"name": "spotify"})]),
    ("launch the steam app", [("open_app", {"name": "steam"})]),
    ("open downloads", [("open_folder", {"name": "downloads"})]),
    ("open my documents folder", [("open_folder", {"name": "documents folder"})]),
    ("open d drive", [("open_folder", {"name": "d drive"})]),
    ("open youtube", [("open_website", {"url": "https://www.youtube.com"})]),
    ("go to github.com", [("open_website", {"url": "https://github.com"})]),
    ("volume 30", [("set_volume", {"level": 30})]),
    ("set the volume to 75 percent", [("set_volume", {"level": 75})]),
    ("max volume", [("set_volume", {"level": 100})]),
    ("turn it up a lot", [("change_volume", {"direction": "up", "step": 25})]),
    ("quieter", [("change_volume", {"direction": "down", "step": 10})]),
    ("mute", [("mute", {"muted": True})]),
    ("unmute the sound", [("mute", {"muted": False})]),
    ("what's the volume", [("get_volume", {})]),
    ("pause the music", [("media_control", {"action": "pause"})]),
    ("resume", [("media_control", {"action": "play"})]),
    ("skip this song", [("media_control", {"action": "next"})]),
    ("previous track", [("media_control", {"action": "previous"})]),
    ("what's playing", [("now_playing", {})]),
    ("play believer by imagine dragons", [("play", {"query": "believer by imagine dragons", "kind": "any"})]),
    ("play gta 5 game", [("play", {"query": "gta 5", "kind": "game"})]),
    ("play the song shape of you", [("play", {"query": "shape of you", "kind": "song"})]),
    ("play lofi on spotify", [("play", {"query": "lofi", "kind": "song"})]),
    ("play believer on youtube", [("web_search", {"query": "believer", "site": "youtube"})]),
    ("search for best laptops 2026", [("web_search", {"query": "best laptops 2026", "site": "google"})]),
    ("look up python on wikipedia", [("web_search", {"query": "python", "site": "wikipedia"})]),
    ("search for how to tie a tie on youtube", [("web_search", {"query": "how to tie a tie", "site": "youtube"})]),
    ("set a timer for 5 minutes", [("set_timer", {"seconds": 300, "label": ""})]),
    ("remind me in 10 minutes to check the oven", [("set_timer", {"seconds": 600, "label": "check the oven"})]),
    ("remind me to stretch in an hour", [("set_timer", {"seconds": 3600, "label": "stretch"})]),
    ("cancel all timers", [("cancel_timers", {})]),
    ("take a screenshot", [("screenshot", {})]),
    ("minimise this window", [("window_control", {"action": "minimize"})]),
    ("close this window", [("close_window", {})]),
    ("show desktop", [("show_desktop", {})]),
    ("copy that", [("press_keys", {"keys": "control c"})]),
    ("press enter", [("press_keys", {"keys": "enter"})]),
    ("close notepad", [("close_app", {"name": "notepad"})]),
    # Whisper puts a comma after the verb; these went to Qwen, which OPENED Spotify for "close, Spotify"
    ("Open, Spotify.", [("open_app", {"name": "spotify"})]),
    ("close, Spotify.", [("close_app", {"name": "spotify"})]),
    ("Stop playing song.", [("media_control", {"action": "pause"})]),
    ("stop playing the music", [("media_control", {"action": "pause"})]),
    ("stop playing this song", [("media_control", {"action": "pause"})]),
    ("lock my pc", [("lock_pc", {})]),
    ("shut down the computer", [("power", {"action": "shutdown"})]),
    ("restart", [("power", {"action": "restart"})]),
    ("cancel shutdown", [("cancel_shutdown", {})]),
    ("switch to chrome", [("switch_to", {"name": "chrome"})]),
])
def test_single_commands(text, expected):
    assert acts(text) == expected


def test_type_keeps_case_and_isnt_split():
    assert acts("Jarvis type Salt and Pepper, Inc.") == [("type_text", {"text": "Salt and Pepper, Inc."})]


@pytest.mark.parametrize("text,expected", [
    ("type hello world into notepad", {"text": "hello world", "window": "notepad"}),
    ("Type Dear Sam in Word", {"text": "Dear Sam", "window": "word"}),
    ("type see you soon in the whatsapp app", {"text": "see you soon", "window": "whatsapp"}),
    ("type I am in love", {"text": "I am in love"}),
    ("type meet me on monday", {"text": "meet me on monday"}),
])
def test_type_into_an_app(text, expected):
    assert acts(text) == [("type_text", expected)]


def test_chained_commands():
    assert acts("open spotify and set the volume to 30") == [("open_app", {"name": "spotify"}),
                                                             ("set_volume", {"level": 30})]
    assert acts("pause the music, then lock my pc") == [("media_control", {"action": "pause"}), ("lock_pc", {})]


def test_one_name_with_and_goes_to_play():
    assert acts("play rock and roll") == [("play", {"query": "rock and roll", "kind": "any"})]


@pytest.mark.parametrize("text", [
    "open chrome and spotify",          # two apps: the AI splits it
    "open tom and jerry",               # or one app name: the AI decides
    "what is the capital of france",
    "tell me a joke",
    "how much ram do i have",
    "can you delete my downloads folder",
    "look up on the web: what is the tallest building in the world?",   # questions: the AI searches, answers
    "look up who won the champions league",
    "search the web for the weather in delhi",
    "look it up online",
    "",
])
def test_left_to_the_ai(text):
    assert plan(text) is None


def test_messaging_refused_without_tools():
    p = plan("send a message to mom")
    assert p.reply and "won't send" in p.reply and p.actions == ()


def test_time_answered_directly():
    assert plan("what time is it").reply.startswith("It's ")


def test_netflix_tries_app_then_website():
    (a,) = plan("open netflix").actions
    assert a.tool == "open_app" and a.fallback == Action("open_website", {"url": "https://www.netflix.com"})


@pytest.mark.anyio
async def test_router_runs_through_registry_with_fallback(tmp_path):
    helper = FakeHelper({"open-app": {"ok": False, "error": "not-found", "suggest": []}})
    reg = ToolRegistry(PermissionManager(FakeApprover()), AuditLogger(tmp_path))
    reg.register_all(build_tools(helper))
    reply = await Router(reg).handle("open netflix")
    assert reply == "Opened netflix.com."
    assert [c[0] for c in helper.calls] == ["open-app", "open-url"]
    assert all(e["source"] == "user" for e in reg.audit.tail())
