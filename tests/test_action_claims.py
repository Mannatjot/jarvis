"""Qwen must never claim it did something on the PC when no tool ran.

From the user's log (during GTA): 'Volume 40 for you.' (Whisper for "volume 40 percent") went to Qwen,
which answered 'Setting the volume to 40%.' with 0 tool calls. The volume never changed.
"""

import pytest

from core.router import plan
from tests.fakes import FakeLLM, text_reply, tool_reply
from tests.test_memory import jarvis

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("reply", [
    "Setting the volume to 40%.",
    "I've set the volume to 40%.",
    "Okay, opening Spotify now.",
    "Done! I turned the volume down to 20.",
    "Sure. I'm launching Steam.",
])
async def test_a_claimed_action_without_a_tool_is_corrected(tmp_path, reply):
    j, _ = jarvis(tmp_path, FakeLLM(text_reply(reply)))
    try:
        r = await j.handle("please do the thing with the sound")
        assert "didn't" in r.text.lower() and "nothing ran" in r.text.lower(), r.text
        assert j.agent.conversation.messages()[-1]["content"] == r.text         # the history is corrected too
    finally:
        await j.aclose()


@pytest.mark.parametrize("reply", [
    "I can't control Bluetooth on your PC. You can turn it on from the Start menu.",
    "Opening hours for the museum are 9 to 5.",
    "The capital of Australia is Canberra.",
])
async def test_answers_that_claim_nothing_are_left_alone(tmp_path, reply):
    j, _ = jarvis(tmp_path, FakeLLM(text_reply(reply)))
    try:
        r = await j.handle("a question")
        assert r.text == reply
    finally:
        await j.aclose()


async def test_a_real_tool_call_keeps_the_answer(tmp_path):
    llm = FakeLLM(tool_reply(("set_volume", {"level": 40})), text_reply("Setting the volume to 40%."))
    j, _ = jarvis(tmp_path, llm)
    try:
        r = await j.handle("please do the thing with the sound")
        assert "nothing ran" not in r.text.lower() and "set_volume" in j._turn_tools
    finally:
        await j.aclose()


@pytest.mark.parametrize("text", ["Volume 40 for you.", "volume 40 per cent", "Jarvis, volume 40 present",
                                  "set the volume to 40 percentage"])
def test_misheard_percent_still_sets_the_volume(text):
    p = plan(text)
    assert p and [(a.tool, a.args) for a in p.actions] == [("set_volume", {"level": 40})]
