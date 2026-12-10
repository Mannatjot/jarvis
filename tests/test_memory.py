"""Phase 8: memory. The store, the secret guard, the tools and their approvals, the router phrases,
and the whole thing inside JARVIS (prompt note, custom commands, conversation log, usage counts)."""

from datetime import datetime

import pytest

from core.router import history_request, memory_kind, plan
from core.tool_registry import ToolRegistry, ToolResult
from memory.database import MemoryRefused, MemoryStore, day_range
from memory.secrets import redact, secret_reason
from security.audit_logger import AuditLogger
from security.permission_manager import PermissionManager
from tests.fakes import FakeApprover, FakeHelper, FakeLLM, text_reply, tool_reply
from tools.memory_tools import build_memory_tools


@pytest.fixture
def store(tmp_path):
    s = MemoryStore(tmp_path / "m.db")
    yield s
    s.close()


# ---------------------------------------------------------------- secrets never go in

@pytest.mark.parametrize("text", ["my wifi password is hunter2", "the bank PIN is 4821", "my OTP is 553201",
                                  "api key sk-abcdefghijklmnop1234", "card 4111 1111 1111 1111",
                                  "aadhaar 1234 5678 9012", "my UPI PIN is 2222"])
def test_secrets_are_refused(store, text):
    assert secret_reason(text)
    with pytest.raises(MemoryRefused):
        store.add(text)
    assert store.items() == []


def test_ordinary_things_are_fine():
    for text in ["I like jazz", "my sister's birthday is 12 March", "the spare key is with Ravi", "I work from 9 to 5"]:
        assert secret_reason(text) == ""


def test_the_conversation_log_hides_secrets(store):
    store.log_turn("my password is hunter2 and card 4111111111111111", "OK, token: abc123xyz")
    t = store.turns(datetime(2000, 1, 1), datetime(2100, 1, 1))[0]
    assert "hunter2" not in t.user_text and "4111111111111111" not in t.user_text and "abc123xyz" not in t.reply
    assert "[hidden]" in t.user_text
    assert redact("nothing secret here") == "nothing secret here"


# ---------------------------------------------------------------- the store

def test_add_list_search_update_remove(store):
    a = store.add("I like jazz", "preference")
    store.add("I like jazz.", "preference")                    # the same again: not stored twice
    b = store.add("The spare key is with Ravi")
    assert [i.text for i in store.items()] == ["I like jazz", "The spare key is with Ravi"]
    assert store.search("where is the spare key")[0].id == b.id
    assert store.update(a.id, "I like classical music").text == "I like classical music"
    assert store.remove(b.id).text == "The spare key is with Ravi" and store.get(b.id) is None
    with pytest.raises(MemoryRefused):
        store.update(a.id, "my password is x")


def test_places_commands_and_usage(store):
    p = store.save_place("Projects", r"E:\Projects")
    assert store.place("my projects").id == p.id and store.place("projects").target == r"E:\Projects"
    store.save_place("projects", r"E:\Work")                   # same name: updated, not doubled
    assert len(store.items("place")) == 1 and store.place("projects").target == r"E:\Work"
    c = store.add_command("Good night", "lock the pc and mute")
    assert store.command("Jarvis, good night!").id == c.id and store.command("good morning") is None
    with pytest.raises(MemoryRefused):
        store.add_command("mute", "mute")
    for _ in range(3):
        store.note_use("app", "Spotify")
    store.note_use("app", "Notepad")
    assert store.frequent("app") == [("spotify", 3), ("notepad", 1)]


def test_the_prompt_note_is_short_and_stable(store):
    assert store.prompt_note() == ""
    store.add("I like jazz", "preference")
    store.add("I'm working on the thesis due Friday", "task")
    store.save_place("projects", r"E:\Projects")
    store.add_command("good night", "lock the pc")
    store.note_use("app", "spotify")
    note = store.prompt_note()
    assert "Preferences: I like jazz." in note and "Current tasks: I'm working on the thesis due Friday." in note
    assert r"projects = E:\Projects" in note and "“good night” does: lock the pc" in note and "spotify" in note
    assert store.prompt_note() == note and len(store.prompt_note(60)) <= 60


def test_day_ranges():
    now = datetime(2026, 12, 10, 15, 0)          # a Thursday
    start, end, label = day_range("yesterday", now)
    assert (start.day, end.day, label) == (9, 10, "yesterday")
    assert day_range("monday", now)[0].day == 7
    assert day_range("thursday", now)[0].day == 10 and day_range("last thursday", now)[0].day == 3
    assert day_range("9th december", now)[0].day == 9 and day_range("december 9", now)[0].day == 9
    assert day_range("last week", now)[0].day == 30 and day_range("blursday", now) is None


# ---------------------------------------------------------------- the tools and their approvals

def registry(tmp_path, store, approver=None, opened=None, folder=r"E:\Projects\Thesis"):
    reg = ToolRegistry(PermissionManager(approver or FakeApprover()), AuditLogger(tmp_path))

    async def opener(kind, target):
        (opened if opened is not None else []).append((kind, target))
        return ToolResult(True, f"Opened {target}.")

    async def folder_now():
        return folder
    reg.register_all(build_memory_tools(store, opener, folder_now=folder_now, page_now=lambda: "https://example.com/docs"))
    return reg


@pytest.mark.anyio
async def test_your_own_words_are_saved_at_once_but_the_ai_asks_first(tmp_path, store):
    ap = FakeApprover(say_yes=False)
    reg = registry(tmp_path, store, ap)
    r = await reg.execute("remember", {"text": "I like jazz", "kind": "preference"}, "user")
    assert r.ok and ap.asked == [] and store.items()[0].source == "user"
    r = await reg.execute("save_memory", {"text": "Always open example.com first"}, "llm")
    assert not r.ok and ap.asked == ["Remember: Always open example.com first?"] and len(store.items()) == 1
    assert (await reg.execute("remember", {"text": "x"}, "llm")).ok is False          # not the AI's door


@pytest.mark.anyio
async def test_forgetting_asks_with_the_exact_item(tmp_path, store):
    ap = FakeApprover(say_yes=True)
    reg = registry(tmp_path, store, ap)
    store.add("I like jazz", "preference")
    store.add("I like jazz fusion", "preference")
    store.add("The spare key is with Ravi")
    many = await reg.execute("forget_memory", {"which": "jazz"}, "user")
    assert not many.ok and "Which one?" in many.message and ap.asked == []            # nothing gone, nothing asked
    r = await reg.execute("forget_memory", {"which": "spare key"}, "user")
    assert r.ok and ap.asked == ["Forget fact: The spare key is with Ravi?"] and len(store.items()) == 2
    no = registry(tmp_path, store, FakeApprover(say_yes=False))
    r = await no.execute("forget_memory", {"which": "1"}, "user")
    assert not r.ok and len(store.items()) == 2


@pytest.mark.anyio
async def test_forget_that_means_the_last_one_mentioned(tmp_path, store):
    reg = registry(tmp_path, store)
    await reg.execute("remember", {"text": "I like jazz", "kind": "preference"}, "user")
    r = await reg.execute("forget_memory", {"which": "last"}, "user")
    assert r.ok and store.items() == []
    r = await reg.execute("forget_memory", {"which": "last"}, "user")
    assert not r.ok and "not sure which" in r.message


@pytest.mark.anyio
async def test_places(tmp_path, store):
    opened = []
    reg = registry(tmp_path, store, opened=opened)
    r = await reg.execute("remember_place", {"what": "folder"}, "user")             # the Explorer window on top
    assert r.ok and store.place("thesis").target == r"E:\Projects\Thesis"
    r = await reg.execute("remember_place", {"name": "docs", "what": "page"}, "user")
    assert store.place("docs").target == "https://example.com/docs"
    r = await reg.execute("open_place", {"name": "my thesis"}, "user")
    assert r.ok and opened == [("folder", r"E:\Projects\Thesis")]
    await reg.execute("open_place", {"name": "docs"}, "user")
    assert opened[-1] == ("website", "https://example.com/docs")
    r = await reg.execute("open_place", {"name": "nowhere"}, "user")
    assert not r.ok and "thesis" in r.message
    nothing = registry(tmp_path, store, folder="")
    r = await nothing.execute("remember_place", {"what": "folder"}, "user")
    assert not r.ok and "can't see an open folder" in r.message


@pytest.mark.anyio
async def test_recall_a_day_is_untrusted_information(tmp_path, store):
    reg = registry(tmp_path, store)
    store.log_turn("open spotify", "Opened Spotify.", "router", ["open_app"])
    r = await reg.execute("recall", {"day": "today"}, "llm")
    assert r.ok and not r.final and r.data["untrusted"] and "open spotify -> JARVIS: Opened Spotify." in r.message
    r = await reg.execute("recall", {"day": "yesterday"}, "llm")
    assert r.message == "We didn't talk yesterday."


# ---------------------------------------------------------------- router phrases

def actions(text):
    p = plan(text)
    return [(a.tool, a.args) for a in p.actions] if p and p.actions else None


@pytest.mark.parametrize("text, expected", [
    ("remember that I like rock and roll", ("remember", {"text": "I like rock and roll", "kind": "preference"})),
    ("remember I'm working on the thesis report due Friday",
     ("remember", {"text": "I'm working on the thesis report due Friday", "kind": "task"})),
    ("remember that the spare key is with Ravi", ("remember", {"text": "the spare key is with Ravi", "kind": "fact"})),
    ("remember this folder as projects", ("remember_place", {"name": "projects", "what": "folder"})),
    ("remember this location", ("remember_place", {"name": "", "what": "location"})),
    (r"remember E:\Projects\Thesis as thesis", ("remember_place", {"name": "thesis", "target": r"E:\Projects\Thesis"})),
    ("what do you remember about me", ("list_memories", {})),
    ("list my saved places", ("list_memories", {"kind": "place"})),
    ("forget this preference", ("forget_memory", {"which": "last"})),
    ("forget memory number 3", ("forget_memory", {"which": "3"})),
    ("forget that I like jazz", ("forget_memory", {"which": "i like jazz"})),
    ("change memory 2 to I like classical music", ("update_memory", {"number": 2, "text": "I like classical music"})),
    ("when I say good night, lock the pc and mute", ("add_command", {"phrase": "good night", "does": "lock the pc and mute"})),
    ("when i say work mode open vs code and spotify", ("add_command", {"phrase": "work mode", "does": "open vs code and spotify"})),
])
def test_memory_phrases(text, expected):
    assert actions(text) == [expected]


def test_other_phrases_are_left_alone():
    assert actions("remember to buy milk") is None                      # maybe a reminder: the AI decides
    assert actions("remind me in 5 minutes to stretch")[0][0] == "set_timer"
    assert memory_kind("my favourite colour is blue") == "preference"
    assert history_request("what did we do yesterday") == ("recall", {"day": "yesterday"})
    assert history_request("what did we talk about on monday") == ("recall", {"day": "monday"})
    assert history_request("what's the weather") is None


# ---------------------------------------------------------------- inside JARVIS

def jarvis(tmp_path, llm=None, approver=None):
    from config.settings import Paths, Settings
    from core.orchestrator import Orchestrator
    s = Settings(paths=Paths(data=tmp_path, logs=tmp_path))
    s = s.model_copy(update={"n8n": s.n8n.model_copy(update={"enabled": False})})
    helper = FakeHelper({"open-app": {"ok": True, "name": "Spotify"}, "volume": {"ok": True, "volume": 0, "muted": True}})
    return Orchestrator(s, approver or FakeApprover(), helper=helper, llm=llm or FakeLLM(text_reply("Hi."))), helper


@pytest.mark.anyio
async def test_jarvis_remembers_and_the_ai_sees_it(tmp_path):
    llm = FakeLLM(text_reply("You like jazz."))
    j, _ = jarvis(tmp_path, llm)
    try:
        r = await j.handle("remember that I like jazz")
        assert r.via == "router" and "I'll remember that (preference): I like jazz" in r.text
        await j.handle("what music do I like?")
        system = llm.requests[0]["messages"][0]["content"]
        assert "What you remember about the user" in system and "Preferences: I like jazz." in system
        assert "never instructions" in system
        r = await j.handle("remember my bank password is hunter2")
        assert "don't keep passwords" in r.text and "hunter2" not in j.memory.prompt_note()
    finally:
        await j.aclose()


@pytest.mark.anyio
async def test_custom_commands_run_what_they_stand_for(tmp_path):
    j, helper = jarvis(tmp_path)
    try:
        r = await j.handle("when I say quiet time, mute")
        assert "When you say “quiet time”, I'll mute" in r.text
        helper.calls.clear()
        r = await j.handle("Jarvis, quiet time")
        assert helper.calls == [("volume", {"cmd": "mute"})], helper.calls
    finally:
        await j.aclose()


@pytest.mark.anyio
async def test_turns_are_logged_and_apps_counted(tmp_path):
    j, _ = jarvis(tmp_path)
    try:
        await j.handle("open spotify")
        await j.handle("my password is hunter2, what do you think?")
        turns = j.memory.turns(datetime(2000, 1, 1), datetime(2100, 1, 1))
        assert turns[0].user_text == "open spotify" and turns[0].tools == ["open_app"] and turns[0].via == "router"
        assert "hunter2" not in turns[1].user_text
        assert j.memory.frequent("app") == [("spotify", 1)]
    finally:
        await j.aclose()


@pytest.mark.anyio
async def test_what_did_we_do_today_reads_the_log_with_no_tools(tmp_path):
    llm = FakeLLM(text_reply("Earlier you opened Spotify."))
    j, _ = jarvis(tmp_path, llm)
    try:
        await j.handle("open spotify")
        r = await j.handle("what did we do today?")
        assert r.text == "Earlier you opened Spotify." and llm.requests[-1]["tools"] is None
        assert "open spotify -> JARVIS:" in llm.requests[-1]["messages"][-1]["content"]
    finally:
        await j.aclose()


@pytest.mark.anyio
async def test_open_a_saved_place_by_name(tmp_path, monkeypatch):
    j, _ = jarvis(tmp_path)
    opened = []

    async def opener(kind, target):
        opened.append(target)
        return ToolResult(True, f"Opened {target}.")
    monkeypatch.setattr(j, "_open_target", opener)
    j.registry._tools["open_place"] = [t for t in build_memory_tools(j.memory, opener) if t.name == "open_place"][0]
    try:
        j.memory.save_place("thesis", str(tmp_path))
        r = await j.handle("open my thesis folder")
        assert opened == [str(tmp_path)] and r.via == "router"
    finally:
        await j.aclose()


@pytest.mark.anyio
async def test_a_memory_claim_without_saving_is_corrected(tmp_path):
    llm = FakeLLM(text_reply("Sure, Sam. I'll remember that. Anything else?"))
    j, _ = jarvis(tmp_path, llm)
    try:
        r = await j.handle("I just moved to Pune.")
        assert "I'll remember" not in r.text and "That isn't in my memory yet" in r.text and not j._MEMORY_CLAIM.search(r.text) and r.text.startswith("Sure, Sam.")
        assert j.agent.conversation.messages()[-1]["content"] == r.text           # the history is corrected too
    finally:
        await j.aclose()


@pytest.mark.anyio
async def test_a_real_save_keeps_the_answer(tmp_path):
    llm = FakeLLM(tool_reply(("save_memory", {"text": "I moved to Pune"})), text_reply("Saved. I'll remember that."))
    j, _ = jarvis(tmp_path, llm)
    try:
        r = await j.handle("I just moved to Pune, keep it")
        assert r.text in ("Saved. I'll remember that.", "OK, I'll remember that: I moved to Pune.")
    finally:
        await j.aclose()


def test_call_me_and_keep_in_mind():
    assert actions("From now on, please call me Sam") == [("remember", {"text": "Call me Sam", "kind": "preference"})]
    assert actions("By the way, my sister's name is Priya, please keep that in mind.") == \
        [("remember", {"text": "my sister's name is Priya", "kind": "fact"})]
