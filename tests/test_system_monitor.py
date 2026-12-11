"""System monitoring: RAM, CPU, GPU, VRAM, battery, disks and running apps, read-only and instant."""

import subprocess
from collections import namedtuple

import pytest

from core.router import plan
from tools import system_monitor as sm

pytestmark = pytest.mark.anyio
GB = 1024 ** 3


def test_say_ram():
    vm = namedtuple("vm", "total available percent")(16 * GB, 6.2 * GB, 61.3)
    assert sm.say_ram(vm) == "RAM: 9.8 of 16 GB used (61%)."


def test_say_cpu():
    assert sm.say_cpu(12.4) == "CPU: 12%."


def test_gpu_info_and_words():
    out = "NVIDIA GeForce RTX 4050 Laptop GPU, 3, 4618, 6141\n"
    run = lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=out)
    g = sm.gpu_info(run)
    assert (g.util, g.used_mb, g.total_mb) == (3, 4618, 6141)
    assert sm.say_gpu(g) == "GPU: 3% busy, video memory 4.5 of 6 GB used, 1.5 GB free."
    assert sm.say_vram(g) == "Video memory: 4.5 of 6 GB used, 1.5 GB free."


@pytest.mark.parametrize("run", [
    lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("nvidia-smi")),
    lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("nvidia-smi", 3)),
    lambda *a, **k: subprocess.CompletedProcess(a, 9, stdout="", stderr="no devices"),
    lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout="garbage\n"),
])
def test_no_gpu_info(run):
    assert sm.gpu_info(run) is None
    assert sm.say_gpu(None) == "I can't read the GPU (no NVIDIA driver answered)."


def test_gpu_query_is_hidden_and_bounded():
    seen = {}

    def run(args, **kw):
        seen.update(kw, args=args)
        return subprocess.CompletedProcess(args, 0, stdout="X, 1, 2, 3\n")

    sm.gpu_info(run)
    assert seen["args"][0] == "nvidia-smi" and seen["timeout"] <= 3
    assert seen["creationflags"] & subprocess.CREATE_NO_WINDOW


@pytest.mark.parametrize("battery, words", [
    (None, "This PC has no battery."),
    (namedtuple("b", "percent power_plugged secsleft")(71.4, True, -2), "Battery: 71%, plugged in."),
    (namedtuple("b", "percent power_plugged secsleft")(100, True, -2), "Battery: 100%, plugged in."),
    (namedtuple("b", "percent power_plugged secsleft")(38, False, 5400), "Battery: 38%, about 1 hour 30 minutes left."),
    (namedtuple("b", "percent power_plugged secsleft")(38, False, -1), "Battery: 38%, on battery."),
])
def test_say_battery(battery, words):
    assert sm.say_battery(battery) == words


def test_say_disks():
    assert sm.say_disks([("C:\\", 120 * GB, 475 * GB), ("E:\\", 300.5 * GB, 931 * GB), ("D:\\", 0.8 * GB, 475 * GB)]) == \
        "Free space: C: 120 GB of 475 GB, E: 300.5 GB of 931 GB, D: 819 MB of 475 GB."
    assert sm.say_disks([]) == "I couldn't read any drives."


def test_top_apps_groups_by_name():
    P = namedtuple("P", "info")
    procs = [P({"name": "chrome.exe", "memory_info": namedtuple("m", "rss")(900 * 1024 ** 2)}),
             P({"name": "chrome.exe", "memory_info": namedtuple("m", "rss")(700 * 1024 ** 2)}),
             P({"name": "Spotify.exe", "memory_info": namedtuple("m", "rss")(400 * 1024 ** 2)}),
             P({"name": "System Idle Process", "memory_info": namedtuple("m", "rss")(0)}),
             P({"name": None, "memory_info": None})]
    apps = sm.top_apps(lambda attrs: procs)
    assert apps[:2] == [("chrome", 1600 * 1024 ** 2), ("Spotify", 400 * 1024 ** 2)]
    assert sm.say_apps(apps) == "Using the most memory: chrome 1.6 GB, Spotify 400 MB."


def test_tool_registers_and_is_read_only():
    from config.permissions import TOOL_POLICY, Risk
    (tool,) = sm.build_monitor_tools()
    assert tool.name == "system_status" and TOOL_POLICY["system_status"].risk is Risk.SAFE
    assert TOOL_POLICY["system_status"].llm


async def test_tool_answers_each_part():
    (tool,) = sm.build_monitor_tools(reader=sm.SystemReader(
        vm=lambda: namedtuple("vm", "total available percent")(16 * GB, 8 * GB, 50),
        cpu=lambda: 7.0,
        gpu=lambda: sm.Gpu("RTX", 2, 1000, 6141),
        battery=lambda: None,
        disks=lambda: [("C:\\", 100 * GB, 200 * GB)],
        apps=lambda: [("chrome", GB)]))
    for what, words in [("ram", "RAM: 8 of 16 GB"), ("cpu", "CPU: 7%"), ("gpu", "GPU: 2% busy"),
                        ("vram", "Video memory"), ("battery", "no battery"), ("disk", "C: 100 GB of 200 GB"),
                        ("apps", "chrome 1 GB")]:
        r = await tool.handler(tool.params(what=what))
        assert r.ok and words in r.message, (what, r.message)
    r = await tool.handler(tool.params())
    assert all(w in r.message for w in ("CPU", "RAM", "GPU", "no battery"))


async def test_a_failing_reading_is_said_not_raised():
    def broken():
        raise PermissionError("access denied")
    (tool,) = sm.build_monitor_tools(reader=sm.SystemReader(cpu=broken))
    r = await tool.handler(tool.params(what="cpu"))
    assert not r.ok and "couldn't read" in r.message.lower()


@pytest.mark.parametrize("text, what", [
    ("how much RAM am I using", "ram"), ("how much ram do i have", "ram"), ("Jarvis, RAM usage", "ram"), ("what's my memory usage", "ram"),
    ("how much memory is being used", "ram"), ("what is my CPU usage", "cpu"), ("CPU usage", "cpu"),
    ("how busy is the processor", "cpu"), ("what's my GPU usage", "gpu"), ("GPU usage?", "gpu"),
    ("how much VRAM is available", "vram"), ("how much video memory is free", "vram"),
    ("how much battery is left", "battery"), ("battery", "battery"), ("what's my battery level", "battery"),
    ("how much disk space do I have", "disk"), ("how much space is left on my drives", "disk"),
    ("free space on C drive", "disk"), ("free space on drive e", "disk"), ("how much space is left on my PC", "disk"),
    ("what's running", "apps"), ("what's running on my pc", "apps"), ("what apps are using the most memory", "apps"),
    ("which programs are using the most ram", "apps"),
    ("system status", "all"), ("how is my PC doing", "all"), ("how's the computer doing", "all"),
])
def test_router_sends_questions_straight_to_the_monitor(text, what):
    p = plan(text)
    assert p is not None and p.actions == (sm_action(what),), (text, p)


def sm_action(what):
    from core.router import Action
    return Action("system_status", {"what": what})


@pytest.mark.parametrize("text", ["what do you remember", "show my memories", "remember that I like tea",
                                  "open task manager", "close chrome", "what's playing",
                                  "free space on c drive and open chrome", "free space on my phone",
                                  "how much space is left on my google drive", "free space on youtube"])
def test_other_requests_are_not_monitoring(text):
    p = plan(text)
    assert p is None or all(a.tool != "system_status" for a in p.actions)


@pytest.mark.live
def test_real_readings_work_on_this_pc():
    r = sm.SystemReader()
    vm = r.vm()
    assert vm.total > 0 and 0 <= r.cpu() <= 100 and r.disks()
    assert sm.say_apps(r.apps()).startswith("Using the most memory")


async def test_jarvis_answers_without_the_ai(tmp_path):
    from tests.fakes import FakeLLM
    from tests.test_memory import jarvis
    llm = FakeLLM()                                   # any AI call would fail: no scripted replies
    j, _ = jarvis(tmp_path, llm)
    try:
        j.game_mode = "GTA5"                          # works during a game, with the GPU left alone
        r = await j.handle("Jarvis, how much RAM am I using?", channel="voice")
        assert r.via == "router" and r.text.startswith("RAM:") and llm.requests == []
        assert any(s["function"]["name"] == "system_status" for s in j.registry.llm_schemas())
    finally:
        await j.aclose()


@pytest.mark.parametrize("text", ["which apps are running", "what apps are open", "which programs are running",
                                  "what programs are open", "what apps are open right now"])
def test_open_apps_still_lists_windows(text):
    p = plan(text)
    assert p is not None and [a.tool for a in p.actions] == ["list_windows"], (text, p)
