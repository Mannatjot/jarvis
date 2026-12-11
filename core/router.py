"""Fast path for common commands: no AI model, answers in milliseconds.

Ported from the old web Jarvis's route(). Parsing is pure (plan() returns what to
do); Router.handle() then runs it through the same ToolRegistry as the AI, so the
same allowlist, permission checks and audit log apply. Anything not recognised
returns None and goes to the AI agent.

Commands can be chained: "open steam and set the volume to 30". If any part isn't
recognised, the whole sentence goes to the AI instead (it may be one name, like
"tom and jerry").
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from collections.abc import Callable
from typing import Any

from core.timers import parse_duration
from core.tool_registry import ToolRegistry
from tools.applications import SITES


@dataclass(frozen=True)
class Action:
    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    fallback: "Action | None" = None     # tried if this one fails ("open netflix": app, else website)


@dataclass(frozen=True)
class Plan:
    actions: tuple[Action, ...] = ()
    reply: str | None = None            # answered without any tool


_WAKE = re.compile(r"^(?:(?:hey|ok|okay|hi)\s+)?jarvis\b[\s,.:!-]*", re.I)
_POLITE = re.compile(r"\b(?:please|can you|could you|would you|will you|kindly|for me|jarvis)\b", re.I)
_SPLIT = re.compile(r"\s*(?:,(?!\s*\d)\s*(?:and\s+)?(?:then\s+)?|\s+and then\s+|\s+then\s+|\s+and\s+)\s*")


def normalize(text: str) -> str:
    s = _WAKE.sub("", text.strip())
    s = _POLITE.sub(" ", s.lower())
    s = re.sub(r"[?!.]+$", "", s)
    s = s.replace("’", "'")
    s = re.sub(r"^(\w+), ", r"\1 ", s.strip(" ,"))     # Whisper writes "Open, Spotify." for "open Spotify"
    return re.sub(r"\s+", " ", s).strip(" ,")


_FOLDER = re.compile(r"^(?:my |the )?(desktop|documents?|downloads?|screenshots|recycle bin|trash|home)(?: folder)?$"
                     r"|^(?:my |the )?(music|videos?|pictures|photos)(?: folder)$|^[a-z] drive$")
_APP_FIRST = {"spotify", "whatsapp", "netflix", "instagram", "discord", "telegram", "teams", "zoom", "steam",
              "chatgpt", "claude"}
_WEB_QUESTION = re.compile(
    r"(?:(?:on |in )?(?:the )?(?:web|internet|net)\b|online\b|it up\b|"
    r"(?:what|who|whom|whose|when|where|why|how|which|is|are|was|were|does|do|did|can|will|should)\b)")
_DOMAIN = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+(/\S*)?$")

_POWER = [
    (re.compile(r"^(shut ?down|turn off|power off|switch off)( (my|the|this))?( (pc|computer|laptop|system))?$"), "shutdown"),
    (re.compile(r"^(restart|reboot)( (my|the|this))?( (pc|computer|laptop|system))?$"), "restart"),
    (re.compile(r"^(go to sleep|sleep|sleep mode|hibernate|put (my |the |this )?(pc|computer|laptop) to sleep)$"), "sleep"),
    (re.compile(r"^(sign out|log ?out|log ?off|sign off)( of windows)?$"), "signout"),
]
_KEY_SHORTCUTS = [
    (r"^select (all|everything)$", "control a"), (r"^copy( (that|it|this))?$", "control c"),
    (r"^paste( (that|it|this|here))?$", "control v"), (r"^cut( (that|it|this))?$", "control x"),
    (r"^undo( (that|it|this))?$", "control z"), (r"^redo( (that|it|this))?$", "control y"),
    (r"^save( (it|this|that|the file|the document))?$", "control s"), (r"^(open )?(a )?new tab$", "control t"),
    (r"^close (the |this )?tab$", "control w"), (r"^(refresh|reload)( (the |this )?page)?$", "f5"),
]
_CLICK = r"(click|left click|double ?-?click|right ?-?click|tap)"
_SCROLL_AMOUNT = {"a lot": 8, "lots": 8, "way": 8, "more": 5, "a little": 1, "a bit": 1, "slightly": 1}


_FRESH = re.compile(
    r"\b(weather|forecast|temperature|raining|snowing|humid(ity)?|news|headlines?|price|prices|cost of|stock|shares?|"
    r"exchange rate|bitcoin|crypto|ethereum|score|scores|who won|who is winning|who's winning|won the|winner|"
    r"results?|latest|right now|currently|current|today'?s?|tonight|tomorrow|yesterday|this (week|month|year|season)|"
    r"last (night|week|month|year|season)|recent(ly)?|release date|come out|coming out|election|match|"
    r"standings|traffic|20[2-3]\d)\b")
_ASKING = re.compile(r"^(what|what's|whats|who|who's|whom|whose|when|where|why|how|which|is|are|was|were|does|do|did|"
                     r"will|can|should|tell me|give me|check|find out|look up|search (the )?(web|internet|online) for|"
                     r"look (it |this )?up)\b")
_LOCAL_FACTS = re.compile(r"\b(time is it|the time|what time|date|day is it|what day|my (pc|computer|laptop|battery|"
                          r"ram|cpu|disk|screen|files?|folder|volume)|volume|battery|timer|alarm|remind)\b")
_LOOKUP_PREFIX = re.compile(r"^(?:look (?:it |this )?up|search (?:the )?(?:web|internet|online)(?: for)?|find out|"
                            r"check|tell me|give me)(?: (?:on|in) (?:the )?(?:web|internet))?(?: online)?[\s:,-]*")


def web_question(text: str) -> str | None:
    """A question that needs fresh facts from the web (weather, news, prices, scores ...).
    Returns the search to run first, so the small model answers from real results instead of
    from memory. None for anything else."""
    s = normalize(text)
    if not s or _LOCAL_FACTS.search(s) or not _FRESH.search(s):
        return None
    if not (_ASKING.match(s) or text.strip().endswith("?")):
        return None
    q = _LOOKUP_PREFIX.sub("", s).strip(" :,-")
    return q[:200] or None


# ---------------------------------------------------------------- n8n: information and background jobs

_NUMBER_WORDS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen twenty".split())}
_NUM = r"(?:number |no\.? |#)?(\d+|" + "|".join(_NUMBER_WORDS) + ")"
_COIN = (r"(bitcoin|btc|ethereum|ether|eth|solana|sol|dogecoin|doge|xrp|ripple|cardano|ada|litecoin|ltc|bnb|"
         r"polkadot|tether|usdt|shiba inu|shib|tron|toncoin|avalanche|chainlink|polygon|pepe)")
_CUR = (r"(dollars?|usd|bucks?|rupees?|inr|rs|euros?|eur|pounds?|gbp|sterling|yen|jpy|yuan|cny|francs?|chf|"
        r"dirhams?|aed|riyals?|sar|ringgit|won|baht|pesos?|rand|lira|ruble|aud|cad|sgd)")
_ASK = r"(?:(?:can|could|would) you |please )?(?:tell me |check |give me |find out |show me |get me )?"
_WHEN = r"(?: (?:today|tonight|now|right now|currently|tomorrow|this week|this weekend))?"
_PLACE = r"(?: (?:here|outside|near me|around here)| (?:in|at|for|of|around) (?P<place>[a-z][a-z .'-]{1,40}?))?"
_TIME = r"(\d{1,2}(?:[:.]\d{2})?(?: ?[ap]\.? ?m\.?)?|noon|midnight)"
_DAYNAME = r"(?:mon|tues|wednes|thurs|fri|satur|sun)days?"
_DAYS = (rf"(day|daily|morning|evening|night|weekdays?|week ?days?|weekends?|work ?days?|"
         rf"{_DAYNAME}(?:(?:,| and| &|,? and)? {_DAYNAME})*)")
_URL = re.compile(r"https?://[^\s<>\"']+|\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:/[^\s<>\"']*)?", re.I)


def _wf(name: str, **inputs: str) -> tuple[str, dict]:
    return "run_workflow", {"name": name, "inputs": {k: v for k, v in inputs.items() if v}}


def _num(word: str) -> str:
    return _NUMBER_WORDS.get(word, word)


def _amount(text: str) -> str:
    """'45k' -> 45000, '1.5 lakh' -> 150000, '45,000' -> 45000."""
    m = re.fullmatch(r"([\d,]*\.?\d+) ?(k|thousand|lakh|lakhs|lac|million|m|crore)?", text.strip())
    if not m:
        return ""
    n = float(m[1].replace(",", ""))
    n *= {"k": 1e3, "thousand": 1e3, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "million": 1e6, "m": 1e6,
          "crore": 1e7}.get(m[2] or "", 1)
    return f"{n:.10g}"


def info_request(text: str) -> tuple[str, dict] | None:
    """Questions an n8n workflow answers better than a web search: weather, crypto prices,
    exchange rates, news, the briefing, the health check. Returns the run_workflow call."""
    s = normalize(text)
    s = re.sub(r"^(?:hey |ok |okay )+", "", s)
    if (m := re.fullmatch(_ASK + r"(?:(?:what(?:'s| is| was| will)|how(?:'s| is| was| will)) )?"
                          r"(?:the |today's |tomorrow's )?(?:current )?"
                          r"(?:weather|forecast|temperature|temp)(?: be)?(?: like| forecast| report| outside)?" + _WHEN +
                          _PLACE + _WHEN, s)) \
            or (m := re.fullmatch(r"(?:will|is) it (?:going to )?(?:rain|snow|be (?:hot|cold|sunny|cloudy|windy|"
                                  r"humid|raining))" + _WHEN + _PLACE + _WHEN, s)) \
            or (m := re.fullmatch(r"how (?:hot|cold|warm|humid) is it" + _WHEN + _PLACE + _WHEN, s)) \
            or (m := re.fullmatch(r"(?:do i need|should i (?:take|carry|bring)) an umbrella" + _WHEN + _PLACE + _WHEN, s)):
        place = (m["place"] or "").strip()
        if place in {"here", "my area", "my city", "home", "outside"}:
            place = ""
        return _wf("weather", place=place)

    if (m := re.fullmatch(_ASK + r"(?:(?:what(?:'s| is) )?(?:the )?(?:current |live |latest )?(?:price|value|rate) of |"
                          r"how much is (?:a |one |1 )?)" + _COIN + r"(?: worth)?" + _WHEN +
                          r"(?: in " + _CUR + r")?" + _WHEN, s)) \
            or (m := re.fullmatch(_ASK + r"(?:what(?:'s| is) )?(?:the )?(?:current |live |latest )?" + _COIN +
                                  r" (?:price|rate|value)" + _WHEN + r"(?: in " + _CUR + r")?" + _WHEN, s)):
        return _wf("crypto_price", coin=m[1], currency=m[2] or "")

    if (m := re.fullmatch(_ASK + r"(?:convert |change |how much is |how many \w+ is |what(?:'s| is) )?"
                          r"([\d,.]+ ?(?:k|thousand|lakh|million)?) ?" + _CUR + r" (?:to|in|into) " + _CUR +
                          r"(?: right now| today)?", s)):
        return _wf("exchange_rate", amount=_amount(m[1]), **{"from": m[2]}, to=m[3])
    if (m := re.fullmatch(_ASK + r"(?:what(?:'s| is) )?(?:the )?(?:current |today's |latest )?(?:exchange rate "
                          r"(?:of |for |from |between )?)?(?:the |one |1 |a )?" + _CUR +
                          r" (?:to|vs|versus|against|and|in) (?:the )?" + _CUR +
                          r"(?: exchange)?(?: rate)?(?: right now| today)?", s)) \
            or (m := re.fullmatch(_ASK + r"(?:what(?:'s| is) )?(?:the )?(?:current |today's )?" + _CUR +
                                  r" rate(?: in " + _CUR + r")?(?: right now| today)?", s)):
        return _wf("exchange_rate", **{"from": m[1]}, to=m[2] or "")

    if re.fullmatch(_ASK + r"(?:(?:what(?:'s| is|'re| are) )?(?:the |today's |the latest |the top |any )?"
                    r"(?:latest |top |breaking )?(?:news|headlines)(?: today| right now| for today)?|"
                    r"(?:what(?:'s| is) )?(?:happening|going on) in the world(?: today)?)", s):
        return _wf("news")
    if (m := re.fullmatch(_ASK + r"(?:(?:what(?:'s| is|'re| are) )?(?:the |any )?(?:latest |recent |top )?"
                          r"(?:news|headlines|updates?) (?:about|on|regarding|for|from)|what(?:'s| is) the latest (?:on|about|with)) "
                          r"(?:the )?(.{2,80})", s)):
        i = text.lower().replace("’", "'").find(m[1])
        return _wf("news", topic=text[i:i + len(m[1])] if i >= 0 else m[1])   # keep "SpaceX" as typed

    if re.fullmatch(_ASK + r"(?:brief me|(?:what(?:'s| is) )?(?:my |the |a |today's )?(?:daily |morning |evening )?"
                    r"(?:briefing|brief|rundown)(?: for today)?|start (?:my |the )?(?:day|briefing))", s):
        return _wf("briefing")
    if re.fullmatch(_ASK + r"(?:(?:run |do )?(?:a |the )?(?:health|system health|services) check|"
                    r"is everything (?:working|running|ok|okay|fine|up)|are (?:all )?(?:your |the )?services "
                    r"(?:running|working|up|ok)|check (?:your|jarvis'?s?|all) (?:health|services))", s):
        return _wf("health")
    return None

_DAYWORD = (r"(today|tonight|tomorrow|day after tomorrow|(?:next |this |coming )?(?:mon|tues|wednes|thurs|fri|satur|sun)day|"
            r"\d{1,2}(?:st|nd|rd|th)? (?:of )?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*|"
            r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]* \d{1,2}(?:st|nd|rd|th)?)")
_MAIL = r"(?:e-?mails?|mails?|gmail|inbox)"


def mail_summary_request(text: str) -> tuple[str, dict] | None:
    """'Summarise my latest email (from X)': JARVIS reads it with mail_read, then the model sums it up
    with no tools on offer (the email's words must not be able to make JARVIS do anything)."""
    s = normalize(text)
    m = re.fullmatch(r"(?:read|summari[sz]e|open|what does|what did|what's in|tell me about)(?: me)?(?: my| the)? "
                     r"(?:latest|last|newest|most recent|new|recent) (?:e-?mail|mail|message)(?: in my inbox)?"
                     r"(?: from (?P<a>.+?))?(?: say| about| says)?", s) \
        or re.fullmatch(r"(?:read|summari[sz]e|open)(?: me)?(?: the| my)?(?: latest| last| new)? (?:e-?mail|mail|message) "
                        r"from (?P<a>.+)", s) \
        or re.fullmatch(r"what did (?P<a>.+?) (?:e-?mail|mail|write|send) me(?: about)?", s)
    if not m:
        return None
    who = (m["a"] or "").strip()
    return "run_workflow", {"name": "mail_read", "inputs": {"from": who} if who else {}}


def _google_plan(s: str, original: str) -> Plan | None:
    def run(name: str, **inputs: str) -> Plan:
        tool, args = _wf(name, **inputs)
        return Plan((Action(tool, args),))

    if re.fullmatch(rf"(?:check|read|open)(?: my)? (?:new |unread )?{_MAIL}|(?:do i have|have i got|is there|are there|"
                    rf"any)(?: any)?(?: new| unread)? (?:e-?mails?|mails?)(?: today)?|what'?s in my inbox|how many "
                    rf"(?:unread |new )?(?:e-?mails?|mails?)(?: do i have| are there)?|(?:show|list)(?: me)? my "
                    rf"(?:unread |new )?{_MAIL}", s):
        return run("mail_check")

    if (m := re.fullmatch(rf"(?:what(?:'s| is) (?:on )?my (?:calendar|schedule|agenda)|(?:show|read|check)(?: me)? my "
                          rf"(?:calendar|schedule|agenda))(?: (?:for|on))?(?: {_DAYWORD})?", s)) \
            or (m := re.fullmatch(rf"(?:what do i have|what(?:'s| is) (?:on|happening|planned)|do i have (?:any(?:thing)?|"
                                  rf"any (?:meetings|events|plans|appointments))|any (?:meetings|events|plans|appointments)"
                                  rf"|what are my plans)(?: (?:on|for))? {_DAYWORD}", s)):
        return run("calendar", day=m[1] or "")
    if re.fullmatch(r"(?:when(?:'s| is)|what(?:'s| is)) my next (?:meeting|event|appointment|call)|what(?:'s| is) next on my "
                    r"(?:calendar|schedule)|(?:my )?next (?:meeting|event|appointment)", s):
        return run("calendar_next")

    add = r"(?:add|put|schedule|create|book)(?: an? (?:event|meeting|appointment) (?:called|named|for))?(?: an?)? (?P<title>.+?)"
    cal = r"(?: (?:to|on|in) (?:my |the )?calendar)?"
    dur = r"(?: for (?P<n>\d+|an?|one|two|three|half an) (?P<unit>minutes?|hours?|mins?))?"
    # "at 7 am tomorrow" is tried first, or the title would swallow the time
    if (m := re.fullmatch(rf"{add}{cal} at (?P<time>{_TIME[1:-1]})(?: (?:on|for))? (?P<date>{_DAYWORD[1:-1]}){dur}{cal}", s)) \
            or (m := re.fullmatch(rf"{add}{cal}(?: (?:on|for))? (?P<date>{_DAYWORD[1:-1]})(?: at (?P<time>{_TIME[1:-1]}))?{dur}{cal}", s)):
        minutes = ""
        if m["n"]:
            n = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "half an": 0.5}.get(m["n"]) or float(m["n"])
            minutes = str(int(n * 60 if m["unit"].startswith("h") else n))
        title = m["title"]
        i = original.lower().find(title)
        title = original[i:i + len(title)] if i >= 0 else title             # keep "Dentist" as typed
        return run("calendar_add", title=title, date=m["date"], time=m["time"] or "", minutes=minutes)
    return None


# ---------------------------------------------------------------- memory

_PREFERENCE = re.compile(r"\b(i (?:really )?(?:like|love|prefer|enjoy|hate|dislike|don't like|do not like|want|always|never|"
                         r"usually)|my fav(?:ou)?rite|call me|i'm into|i am into)\b")
_TASK = re.compile(r"\b(i'?m working on|i am working on|working on|deadline|due (?:on|by|this|next|tomorrow|today)|"
                   r"my (?:project|exam|assignment|thesis|report|presentation)|i have (?:an? )?(?:exam|meeting|test|interview))\b")
_ACTION_START = (r"(?:open|play|lock|turn|set|start|close|pause|resume|stop|show|mute|unmute|search|run|take|switch|go|"
                 r"read|check|tell|what|minimi[sz]e|maximi[sz]e|launch|put|volume|skip|next|previous|brief|give)")


def memory_kind(text: str) -> str:
    t = text.lower()
    return "preference" if _PREFERENCE.search(t) else "task" if _TASK.search(t) else "fact"


def history_request(text: str) -> tuple[str, dict] | None:
    """'What did we do yesterday?': recall that day's log, then the model sums it up (no tools on offer)."""
    s = normalize(text)
    m = re.fullmatch(r"what (?:did|have) (?:we|i|you) (?:do|done|talk about|talked about|discuss|discussed|say|said|work on|"
                     r"worked on)(?: (?:on|during))?(?: (?P<day>.+))?|what happened(?: (?:on|during))? (?P<day2>.+)|"
                     r"(?:summari[sz]e|recap)(?: what we did)?(?: on)? (?P<day3>yesterday|today|last week|this week|"
                     r"(?:last )?(?:mon|tues|wednes|thurs|fri|satur|sun)day)", s)
    if not m:
        return None
    day = (m["day"] or m["day2"] or m["day3"] or "today").strip()
    return "recall", {"day": day}


_ON_DRIVE = r"(?: on (?:my |the )?(?:[a-z] drive|drive [a-z]|[a-z]:|pc|computer|laptop|drives?|disks?))?"
_SYSTEM = [
    ("ram", r"(?:how much )?(?:ram|memory) (?:am i using|is (?:being )?used|is in use)|"
            r"(?:what(?:'s| is) )?(?:my |the )?(?:ram|memory) usage|how much ram(?: do i have| is free| is left)?"),
    ("cpu", r"(?:what(?:'s| is) )?(?:my |the )?(?:cpu|processor) (?:usage|load)|how busy is (?:my |the )?(?:cpu|processor)"),
    ("vram", r"how much (?:vram|video memory|gpu memory)(?: is| do i have)?(?: available| free| left| used)?|"
             r"(?:what(?:'s| is) )?(?:my |the )?(?:vram|video memory) usage"),
    ("gpu", r"(?:what(?:'s| is) )?(?:my |the )?(?:gpu|graphics card) (?:usage|load)|how busy is (?:my |the )?(?:gpu|graphics card)"),
    ("battery", r"(?:what(?:'s| is) )?(?:my |the )?battery(?: level| percentage| status| life| left| remaining)?|"
                r"how much battery(?: is| do i have)?(?: left| remaining)?"),
    ("disk", r"how much (?:disk |storage |free )?space (?:do i have|is left|is free|is there)" + _ON_DRIVE + "|"
             r"(?:free|disk) space" + _ON_DRIVE + r"|how full (?:are|is) (?:my |the )?(?:drives?|disks?)"),
    # "which apps are running / open" stays list_windows (the windows you have open)
    ("apps", r"(?:which|what) (?:applications|apps|programs) are using the most (?:memory|ram)|"
             r"what(?:'s| is) running(?: on (?:my |the )?(?:pc|computer|laptop))?"),
    ("all", r"(?:system|pc|computer) status|how(?:'s| is) (?:my |the )?(?:pc|computer|laptop|system) doing"),
]


def _system_plan(s: str) -> Plan | None:
    """'How much RAM am I using', 'battery', 'what's running': straight to the read-only monitor."""
    for what, pattern in _SYSTEM:
        if re.fullmatch(_ASK + r"(?:" + pattern + r")", s):
            return Plan((Action("system_status", {"what": what}),))
    return None


def _memory_plan(s: str, original: str) -> Plan | None:
    def run(tool: str, **args) -> Plan:
        return Plan((Action(tool, args),))

    def orig(part: str) -> str:            # the same words with the user's own capitals
        i = original.lower().replace("’", "'").find(part)
        return original[i:i + len(part)] if i >= 0 else part

    # places: "remember this folder as projects", "remember E:\Projects as projects"
    if (m := re.fullmatch(r"(?:remember|save|bookmark|note) (?:this|the current|the open|my current) "
                          r"(?P<what>location|folder|place|directory|page|site|website|tab)(?: as (?P<name>.+))?", s)):
        what = {"page": "page", "site": "page", "website": "page", "tab": "page"}.get(m["what"], "folder" if m["what"] in
                                                                                       ("folder", "directory") else "location")
        return run("remember_place", name=m["name"] or "", what=what)
    if (m := re.search(r"(?:remember|save|bookmark) (?P<target>[a-z]:\\.*?|https?://\S+) as (?P<name>.+)$", original, re.I)):
        return run("remember_place", name=m["name"].strip(" .\"'"), target=m["target"].strip(" \"'"))

    # look at memory
    if re.fullmatch(r"what (?:do|else do) you (?:remember|know)(?: about me)?|what have you (?:remembered|saved)(?: about me)?|"
                    r"(?:show|list|read|tell)(?: me)? (?:my |all |all my |your )?memor(?:y|ies)|what's in your memory", s):
        return run("list_memories")
    if re.fullmatch(r"(?:what|which) (?:places|folders) (?:do you remember|have you saved|have i saved)|(?:show|list)(?: me)?"
                    r" (?:my )?saved (?:places|folders)|(?:show|list)(?: me)? my places", s):
        return run("list_memories", kind="place")
    if re.fullmatch(r"(?:what|which) (?:custom )?commands (?:do i have|have i made|have i set up)|(?:show|list)(?: me)? (?:my )?"
                    r"(?:custom )?commands", s):
        return run("list_memories", kind="command")

    # change and forget (both ask yes/no, showing exactly what goes)
    if (m := re.fullmatch(rf"(?:change|update|edit) (?:memory |item )?{_NUM} to (?P<x>.+)", s)):
        return run("update_memory", number=int(_num(m[1])), text=orig(m["x"]))
    if re.fullmatch(r"forget (?:that|it|this|the last one|that one|this one|(?:this|that) (?:preference|memory|fact|place|command))", s):
        return run("forget_memory", which="last")
    if (m := re.fullmatch(rf"(?:forget|delete|remove) (?:memory|item|place|command)? ?{_NUM}", s)):
        return run("forget_memory", which=_num(m[1]))
    if (m := re.fullmatch(r"forget (?:that |about |the )?(?P<x>.+)", s)):
        return run("forget_memory", which=m["x"])

    # custom commands: "when I say good night, lock the pc"
    if (m := re.fullmatch(r"when i say (?P<p>[^,]+?), ?(?:then |please |you should |jarvis )?(?P<a>.+)", s)) \
            or (m := re.fullmatch(rf"when i say (?P<p>.+?) (?:then |please |you should )?(?P<a>{_ACTION_START}\b.+)", s)):
        return run("add_command", phrase=m["p"].strip(" \"'“”"), does=orig(m["a"]))

    if (m := re.fullmatch(r"(?:from now on,? |and )?(?:please |pls )?call me (?P<x>[a-z][a-z .'-]{0,30}?)(?: from now on| please)?", s)):
        return run("remember", text=f"Call me {orig(m['x']).strip()}", kind="preference")

    # "my sister's name is Priya, please keep that in mind": the thing comes first
    if (m := re.fullmatch(r"(?:by the way,? |btw,? |fyi,? |just so you know,? )?(?P<x>.{3,300}?)[,.;:!-]* (?:so )?(?:please |pls |and )?"
                          r"(?:keep (?:that|this|it) in mind|remember (?:that|this|it)|don't forget (?:that|this|it)|"
                          r"make a note of (?:that|this|it)|note (?:that|this|it) down|save (?:that|this) to (?:your )?memory)", s)):
        text = orig(m["x"]).strip(" ,.")
        return run("remember", text=text, kind=memory_kind(text))

    # remember something: "remember that I like jazz". "Remember to ..." is left to the AI (maybe a reminder).
    if (m := re.fullmatch(r"(?:remember|note|keep in mind|don't forget)(?: that)? (?P<x>(?!to )(?!this\b).+)", s)):
        text = orig(m["x"])
        return run("remember", text=text, kind=memory_kind(text))
    if (m := re.fullmatch(r"(?:remember|note) (?:this|that)[:,]? (?P<x>.+)", s)):
        text = orig(m["x"])
        return run("remember", text=text, kind=memory_kind(text))
    return None


def _n8n_plan(s: str, original: str) -> Plan | None:
    """Phrases for the n8n background jobs, matched on the whole sentence ("every monday and
    friday" must not be split at "and")."""
    def run(name: str, **inputs: str) -> Plan:
        tool, args = _wf(name, **inputs)
        return Plan((Action(tool, args),))

    # routines: repeating reminders
    if (m := re.fullmatch(rf"(?:remind me|set (?:a |up a )?(?:daily |repeating )?reminder)(?: to)? (?P<what>.+?) "
                          rf"(?:every|each|on) {_DAYS} at {_TIME}", s)) \
            or (m := re.fullmatch(rf"(?:remind me|set (?:a )?reminder) (?:every|each|on) {_DAYS} at {_TIME} "
                                  rf"(?:to|about|that) (?P<what>.+)", s)) \
            or (m := re.fullmatch(rf"(?:every|each|on) {_DAYS} at {_TIME},? remind me (?:to|about|that) (?P<what>.+)", s)) \
            or (m := re.fullmatch(rf"(?:remind me|set (?:a |up a )?reminder)(?: to)? (?P<what>.+?) at {_TIME} "
                                  rf"(?:every|each|on) {_DAYS}", s)):
        g = m.groupdict()
        days_time = [x for x in m.groups() if x and x != g["what"]]
        days, when = (days_time[0], days_time[1]) if not re.match(r"\d|noon|midnight", days_time[0]) \
            else (days_time[1], days_time[0])
        days = "every day" if days in {"day", "daily", "morning", "evening", "night"} else days
        return run("routine_add", text=g["what"], time=when, days=days)
    if re.fullmatch(r"(?:list|show|what are|read)(?: me)?(?: all)? my (?:routines|repeating reminders|daily reminders)|"
                    r"what (?:routines|repeating reminders) do i have|my routines", s):
        return run("routines")
    if (m := re.fullmatch(rf"(?:remove|delete|cancel|stop|drop) (?:the |my )?routine {_NUM}", s)):
        return run("routine_remove", number=_num(m[1]))

    # page watch
    url_m = _URL.search(original)
    if url_m and (m := re.fullmatch(r"(?:watch|monitor|keep an eye on|track)(?: the)?(?: page| site| website)? (\S+)"
                                    r"(?: (?:for|until it (?:says|shows|has)) (?P<what>.+))?|"
                                    r"(?:tell|let|notify|alert) me(?: know)? (?:when|if) (\S+) (?:changes|is updated|"
                                    r"updates|(?:says|shows|contains|has|mentions) (?P<what2>.+))", s)):
        url = url_m.group(0).rstrip(".,!?;:)")
        if not re.match(r"https?://", url, re.I):
            url = "https://" + url
        what = (m["what"] or m["what2"] or "").strip(" \"'“”")
        return run("watch_add", url=url, contains=what)
    if re.fullmatch(r"(?:what|which) (?:pages|sites|websites) are you (?:watching|monitoring|tracking)|"
                    r"(?:list|show)(?: me)? (?:my |the )?(?:watched (?:pages|sites)|page watches|watches)", s):
        return run("watches")
    if (m := re.fullmatch(rf"(?:stop watching|stop monitoring|unwatch|remove (?:the )?(?:page )?watch) "
                          rf"(?:the )?(?:page |site )?{_NUM}", s)):
        return run("watch_remove", number=_num(m[1]))

    # price alerts
    price = r"([\d,]*\.?\d+ ?(?:k|thousand|lakh|lakhs|lac|million|crore)?)"
    if (m := re.fullmatch(rf"(?:alert|tell|notify|ping|warn) me(?: know)? (?:when|if) (?:the )?(?P<asset>[a-z][a-z /]*?)"
                          rf"(?: price| rate)? (?:goes |gets |is |drops |falls |dips |rises |climbs |moves |trades )?"
                          rf"(?P<dir>above|over|below|under|past|beyond) {price}(?: (?P<cur>{_CUR[1:-1]}))?", s)) \
            or (m := re.fullmatch(rf"let me know (?:when|if) (?:the )?(?P<asset>[a-z][a-z /]*?)(?: price| rate)? "
                                  rf"(?:goes |gets |is |drops |falls |dips |rises |climbs )?(?P<dir>above|over|below|under) "
                                  rf"{price}(?: (?P<cur>{_CUR[1:-1]}))?", s)) \
            or (m := re.fullmatch(rf"(?:alert|tell|notify|warn) me (?:when|if) (?:the )?(?P<asset>[a-z][a-z /]*?)(?: price| rate)? "
                                  rf"(?P<dir>drops|falls|dips|rises|climbs|crosses|hits|reaches) (?:to )?{price}"
                                  rf"(?: (?P<cur>{_CUR[1:-1]}))?", s)):
        asset, cur = m["asset"].strip(), m["cur"] or ""
        down = m["dir"] in {"below", "under", "drops", "falls", "dips"}
        if re.fullmatch(_CUR, asset) and cur:             # "the dollar goes above 95 rupees"
            asset, cur = f"{asset} to {cur}", ""
        amount = _amount(m[3])                           # groups: asset, dir, price, cur
        return run("alert_add", asset=asset, direction="below" if down else "above", price=amount, currency=cur)
    if re.fullmatch(r"(?:list|show|what are)(?: me)? (?:all )?(?:my |the )?(?:price )?alerts|"
                    r"what (?:price )?alerts do i have|my price alerts", s):
        return run("alerts")
    if (m := re.fullmatch(rf"(?:remove|delete|cancel|stop|drop) (?:the |my )?(?:price )?alert {_NUM}", s)):
        return run("alert_remove", number=_num(m[1]))

    # your own phone (ntfy). Only "my phone": messages to other people are refused elsewhere.
    if (m := re.fullmatch(r"(?:send|push|text) (?:a )?(?:message |note |notification )?to my phone(?: saying| that|:)? (.+)|"
                          r"(?:send|push) (.+?) to my phone|(?:notify|ping) my phone(?: with| saying)?:? (.+)", s)):
        said = next(g for g in m.groups() if g)
        i = original.lower().find(said)
        return run("phone", text=original[i:i + len(said)] if i >= 0 else said)
    return None


def _click_mode(word: str) -> str:
    return "double" if word.startswith("double") else "right" if word.startswith("right") else "left"


def _desktop(s: str, original: str) -> Plan | None:
    """Windows, screen reading, clicking, scrolling, the mouse and paths."""
    m: re.Match | None
    if re.fullmatch(r"(what|which) (windows|apps|programs) (are )?(open|running)( right now)?|"
                    r"list (the |all |open )*(windows|apps)|show (me )?(the |all )?open windows", s):
        return _one("list_windows")
    if re.fullmatch(r"(what('s| is) on|read|describe|read out) (my |the |this )?(screen|window)( in front)?|"
                    r"what('s| is) (on )?(my |the )?screen", s):
        return _one("read_screen")
    if (m := re.fullmatch(r"(?:read|describe|read out) (?:the |my )?(.+?) window", s)):
        return _one("read_screen", window=m[1])

    if (m := re.fullmatch(r"scroll (up|down)(?: (a lot|lots|way|more|a little|a bit|slightly|\d{1,2})(?: times)?)?"
                          r"(?: (?:in|on) (?:the |my )?(.+?)(?: app| window)?)?", s)):
        amount = _SCROLL_AMOUNT.get(m[2] or "", None) or (min(10, max(1, int(m[2]))) if (m[2] or "").isdigit() else 3)
        args = {"direction": m[1], "amount": amount}
        if m[3]:
            args["window"] = m[3]
        return _one("scroll", **args)

    pos = r"(?:at |on |to )?(?:x )?(\d{1,5})(?:,| and| by| x)? ?(?:y )?(\d{1,5})"
    if (m := re.fullmatch(rf"{_CLICK} {pos}", s)):
        return _one("mouse", action={"left": "click"}.get(_click_mode(m[1]), _click_mode(m[1])),
                    x=int(m[2]), y=int(m[3]))
    if (m := re.fullmatch(rf"move (?:the )?(?:mouse|cursor|pointer) {pos}", s)):
        return _one("mouse", action="move", x=int(m[1]), y=int(m[2]))
    if (m := re.fullmatch(rf"{_CLICK}( (here|it|there|that))?", s)):
        return _one("mouse", action={"left": "click"}.get(_click_mode(m[1]), _click_mode(m[1])))
    if (m := re.fullmatch(rf"{_CLICK} (?:on )?(?:the )?(.+)", s)):
        mode, rest = _click_mode(m[1]), m[2]
        name_of = lambda t: re.sub(r" (button|tab|menu|link|icon|option)$", "", t).strip()
        whole = Action("click_control", {"name": name_of(rest), "button": mode})
        if (mm := re.fullmatch(r"(.+) (?:in|on) (?:the |my )?(.+?)(?: app| window)?", rest)) and \
                len(mm[2].split()) <= 3:
            # "click save in notepad"; if notepad isn't open, try "save in notepad" as one name
            return _one("click_control", fallback=whole, name=name_of(mm[1]), window=mm[2], button=mode)
        return Plan((whole,))

    if (m := re.match(r"^(?:open|show|go to) ([a-z]:[\\/].*)$", s)):
        raw = re.search(r"(?i)[a-z]:[\\/].*$", original)
        return _one("open_path", path=(raw[0] if raw else m[1]).strip().strip("\"'"))
    return None


_TYPE_APPS = {"notepad", "word", "wordpad", "chrome", "edge", "brave", "whatsapp", "discord", "excel", "onenote",
              "sticky notes", "vs code", "visual studio code", "teams", "outlook", "telegram", "google docs"}


def _split_type_target(what: str) -> tuple[str, str | None]:
    """'Hello world into Notepad' -> ('Hello world', 'notepad'). 'into X' always names the
    app; 'in X' / 'on X' only for known apps or 'X app/window' ('type I am in love' stays text)."""
    m = re.fullmatch(r"(?is)(.+?)\s+(into|in|on)\s+(?:the\s+|my\s+)?([\w .+-]{2,40}?)(\s+(?:app|window))?[\s.!?]*", what)
    if not m:
        return what, None
    app = m[3].strip().lower()
    if m[2].lower() == "into" or m[4] or app in _TYPE_APPS:
        return m[1].strip(), app
    return what, None


def _one(tool: str, fallback: Action | None = None, **args) -> Plan:
    return Plan((Action(tool, args, fallback),))


def _open_target(target: str) -> Plan | None:
    target = re.sub(r"^(the|my) ", "", target)
    target = re.sub(r" (website|site|app|application|program)$", "", target).strip()
    if not target or " and " in target:          # "open chrome and spotify" / "tom and jerry": let the AI decide
        return None
    if _FOLDER.match(target):
        return _one("open_folder", name=target)
    key = re.sub(r"[^a-z0-9 ]", "", target).strip()
    site = SITES.get(target) or SITES.get(key) or SITES.get(key.replace(" ", ""))
    dotted = target.replace(" dot ", ".")
    if not site and _DOMAIN.match(dotted):
        site = "https://" + dotted
    if site and key.replace(" ", "") not in _APP_FIRST:
        return _one("open_website", url=site)
    web = Action("open_website", {"url": site}) if site else None
    return _one("open_app", fallback=web, name=target)


def _clause(s: str, original: str) -> Plan | None:
    m: re.Match | None

    # never send messages or call people
    if re.match(r"^(send|message|text|e-?mail|mail|call|dial|ring|reply|post|tweet)\b", s):
        if re.search(r"\b(e-?mails?|mail|gmail)\b", s):
            return Plan(reply="I never send email myself. I can save it as a Gmail draft for you to check and "
                              "send: say \"draft an email to\" and who it's for.")
        return Plan(reply="I won't send messages, make calls or post anything myself. I can open the app, "
                          "and you can take it from there.")

    # time and date
    if re.fullmatch(r"(what('s| is) the )?time( is it)?( now)?|what time is it( now)?|time", s):
        return Plan(reply=f"It's {datetime.now().strftime('%I:%M %p').lstrip('0')}.")
    if re.fullmatch(r"(what('s| is) )?(the |today's )?date( today)?|what day is (it|today)( today)?", s):
        return Plan(reply=f"Today is {datetime.now().strftime('%A, %d %B %Y')}.")

    # timers and reminders
    if (m := re.fullmatch(r"remind me (?:in|after) (.+?) to (.+)", s)) or (m := re.fullmatch(r"remind me to (.+?) in (.+)", s)):
        dur, what = (m[1], m[2]) if s.startswith("remind me in") or s.startswith("remind me after") else (m[2], m[1])
        if (secs := parse_duration(dur)):
            return _one("set_timer", seconds=secs, label=what)
    if re.search(r"\b(timer|countdown)\b", s) and not re.search(r"\b(cancel|stop|clear|delete|how|what|which|list)\b", s):
        if (secs := parse_duration(s)):
            return _one("set_timer", seconds=secs, label="")
    if re.fullmatch(r"(cancel|stop|clear) (all )?(the |my )?(timers?|alarms?|reminders?)", s):
        return _one("cancel_timers")
    if re.fullmatch(r"(what|which|list|show)( are)?( my| the)? (timers?|reminders?)( are running| running)?|how long (is )?left( on (the|my) timer)?", s):
        return _one("list_timers")

    # music: pause / play / skip / what's playing
    if re.fullmatch(r"pause|stop|pause (the |this )?(music|song|track|spotify|video|it|playback)|"
                    r"stop (the )?(music|song|songs|track|playback|playing|spotify|video|it)|"
                    r"stop playing (the |this |my )?(music|song|songs|track|video|spotify)|turn off (the )?music", s):
        return _one("media_control", action="pause")
    if re.fullmatch(r"resume|unpause|continue|continue playing|play|play (the |some |my )?(music|songs|song|track|spotify|video|it)|"
                    r"resume (the )?(music|song|track|spotify|video|it|playback)|turn on (the )?music|start (the )?music", s):
        return _one("media_control", action="play")
    if re.fullmatch(r"next|skip|skip (it|this|this song|this one|this track|the song|song)|next (song|track|one|video)|"
                    r"play (the )?next( song| track| one)?|change (the )?song", s):
        return _one("media_control", action="next")
    if re.fullmatch(r"previous|go back|last song|previous (song|track|one|video)|play (the )?(previous|last) (song|track|one)|play that again", s):
        return _one("media_control", action="previous")
    if re.fullmatch(r"what('s| is) (playing|this song|the song|that song)|what song is (this|playing|that)|"
                    r"which song is (this|playing)|who (sings|sang) (this|that)( song)?|song name", s):
        return _one("now_playing")

    # volume
    if re.fullmatch(r"un ?mute( (the )?(sound|volume|audio|pc|computer|it))?", s):
        return _one("mute", muted=False)
    if re.fullmatch(r"mute( (the )?(sound|volume|audio|pc|computer|it))?", s):
        return _one("mute", muted=True)
    # Whisper hears "percent" as "per cent", "present", "percentage", even "for you"
    if (m := re.search(r"(?:volume|sound)(?: level)? (?:to |at |on )?(\d{1,3})"
                       r"(?: ?%| percent| per cent| percentage| present| for you| for cent)?$", s)) or \
       (m := re.match(r"(?:set|turn|change|put) (?:the )?(?:volume|sound) (?:to |at )?(\d{1,3})", s)):
        return _one("set_volume", level=min(100, int(m[1])))
    if re.search(r"\b(max|maximum|full) volume\b|volume (to )?(the )?(max|maximum|full)\b", s):
        return _one("set_volume", level=100)
    if re.fullmatch(r"what('s| is) the volume( level)?|volume level|how loud is it", s):
        return _one("get_volume")
    step = 25 if re.search(r"\b(a lot|much|way)\b", s) else 10
    if re.search(r"volume up|turn (it|the volume|the sound|the music) up|louder|increase (the )?(volume|sound)|raise (the )?volume", s):
        return _one("change_volume", direction="up", step=step)
    if re.search(r"volume down|turn (it|the volume|the sound|the music) down|quieter|softer|lower (the )?(volume|sound)|"
                 r"decrease (the )?(volume|sound)|reduce (the )?(volume|sound)", s):
        return _one("change_volume", direction="down", step=step)

    # play: a game if one is installed with that name, else Spotify
    if (m := re.fullmatch(r"(?:play|put on|start playing) (.+)", s)):
        q, kind = m[1].strip(), "any"
        if (mm := re.fullmatch(r"(.+?) (?:on|in) (?:youtube|yt|you tube)", q)):
            return _one("web_search", query=mm[1], site="youtube")
        if (mm := re.fullmatch(r"(.+?) (?:on|in|from) spotify", q)):
            q, kind = mm[1], "song"
        if (mm := re.fullmatch(r"(?:the |a )?(?:video )?game (.+)", q)) or (mm := re.fullmatch(r"(.+?) (?:the )?game", q)):
            q, kind = mm[1], "game"
        elif (mm := re.fullmatch(r"(?:the |a |some )?(?:song|track|music|album|playlist)s? (?:called |named |by )?(.+)", q)) or \
             (mm := re.fullmatch(r"(.+?) (?:song|songs|track|music)", q)):
            q, kind = mm[1], "song"
        q = re.sub(r"^(some|my|a few) ", "", q)
        return _one("play", query=q, kind=kind)

    # web search: "search for X" opens results in your browser. A question ("look up who won ...",
    # "search the web for what ...") goes to the AI, which searches in its own browser and answers.
    if (m := re.fullmatch(r"(?:search|look up|google)(?: for)? (.+?)(?: on (youtube|wikipedia|amazon|google))?", s)):
        if not m[2] and _WEB_QUESTION.match(m[1]):
            return None
        return _one("web_search", query=m[1], site=m[2] or "google")

    # n8n workflows
    if re.fullmatch(r"(?:list|show)(?: me)?(?: the| my| all)? (?:n8n )?(?:workflows|automations)|what (?:n8n )?"
                    r"(?:workflows|automations) (?:do you have|can you run|are there)", s):
        return _one("list_workflows")
    if re.fullmatch(r"(?:is n8n (?:working|running|up|ok)|test n8n|ping n8n|check n8n)", s):
        return _one("run_workflow", name="ping")
    if (m := re.fullmatch(r"(?:run|start|trigger) (?:the |my )?(?:n8n )?([a-z][a-z ]{1,30}?) (?:workflow|automation)", s)):
        return _one("run_workflow", name=m[1])

    # screen, windows, keyboard
    if re.fullmatch(r"((take|grab|capture|get)( me)? (a |the )?(screen ?shot|screen capture)|screen ?shot)", s):
        return _one("screenshot")
    if (desk := _desktop(s, original)):
        return desk
    for pattern, keys in _KEY_SHORTCUTS:
        if re.fullmatch(pattern, s):
            return _one("press_keys", keys=keys)
    if (m := re.fullmatch(r"(?:press|hit|push)(?: the)? (.+?)(?: key| button)?", s)):
        return _one("press_keys", keys=m[1])
    if re.match(r"^(type|dictate)\b", s):
        what = re.sub(r"(?is)^.*?\b(type|dictate)( out)?( this)?:?\s+", "", original, count=1).strip()
        if not what or what.lower() == s:
            return Plan(reply="What should I type?")
        text, window = _split_type_target(what)
        args = {"text": text, "window": window} if window else {"text": text}
        return _one("type_text", **args)
    if (m := re.fullmatch(r"(minimi[sz]e|maximi[sz]e|restore)( (this|that|the current|current|the))?( (window|app|application|screen))?( it)?", s)):
        action = "minimize" if m[1].startswith("mini") else "maximize" if m[1].startswith("maxi") else "restore"
        return _one("window_control", action=action)
    if re.fullmatch(r"close (this|that|the current|current)( (window|app|application|program|one))?|close it", s):
        return _one("close_window")
    if re.fullmatch(r"show( me)? (the )?desktop|minimi[sz]e (all|everything)( (the )?windows)?|go to (the )?desktop", s):
        return _one("show_desktop")

    # lock, power (asks first), cancel
    if re.fullmatch(r"lock( (my|the|this))?( (pc|computer|laptop|screen|system))?|lock it( up)?", s):
        return _one("lock_pc")
    if re.fullmatch(r"(cancel|abort|stop) (the )?(shut ?down|restart|reboot)", s):
        return _one("cancel_shutdown")
    for pattern, action in _POWER:
        if pattern.fullmatch(s):
            return _one("power", action=action)

    # switch to an app that's open (or open it)
    if (m := re.fullmatch(r"(?:switch|change|go back|jump|go) to (?:the )?(.+?)(?: app| window)?", s)) or \
       (m := re.fullmatch(r"(?:bring up|focus on|focus) (?:the )?(.+?)(?: app| window)?", s)):
        target = m[1]
        opened = _open_target(target)
        if SITES.get(target) or _DOMAIN.match(target):
            return opened
        fallback = opened.actions[0] if opened and len(opened.actions) == 1 else None
        return _one("switch_to", fallback=fallback, name=target)

    # close an app
    if (m := re.fullmatch(r"(?:close|quit|exit|kill) (.+)", s)):
        target = re.sub(r"^the ", "", m[1])
        target = re.sub(r" (app|window|application|program)$", "", target).strip()
        return _one("close_app", name=target) if target and " and " not in target else None

    # apps, games, folders, websites
    if (m := re.fullmatch(r"(?:open|launch|start|run) (.+)", s)):
        return _open_target(m[1])
    if (m := re.fullmatch(r"go to (.+)", s)):
        return _open_target(m[1])
    return None


def plan(text: str) -> Plan | None:
    """What to do for this sentence, or None to hand it to the AI."""
    s = normalize(text)
    if not s:
        return None
    if re.match(r"^(type|dictate)\b", s):      # "type salt and pepper" is one thing to type
        return _clause(s, text)
    if (job := _system_plan(s)) or (job := _n8n_plan(s, text)) or (job := _google_plan(s, text)) or \
            (job := _memory_plan(s, text)):
        return job
    parts = [p for p in _SPLIT.split(s) if p]
    if len(parts) > 1:
        plans = [_clause(p, p) for p in parts]
        if all(plans) and not any(p.reply for p in plans):
            return Plan(tuple(a for p in plans for a in p.actions))
        if any(plans):
            # some parts make sense alone, some don't: maybe it's one name ("play rock and roll")
            whole = _clause(s, text)
            return whole if whole and whole.actions and whole.actions[0].tool == "play" else None
    return _clause(s, text)


class Router:
    def __init__(self, registry: ToolRegistry, is_place: Callable[[str], bool] | None = None):
        self.registry = registry
        self.is_place = is_place          # a saved place ("open projects") wins over an app of that name

    async def handle(self, text: str) -> str | None:
        s = normalize(text)
        if self.is_place and (m := re.fullmatch(r"(?:open|go to|show me|take me to|show)(?: up)? (?:my |the )?(.+?)"
                                                 r"(?: folder| page| site| website)?", s)) and self.is_place(m[1]):
            return (await self.registry.execute("open_place", {"name": m[1]}, "user")).message
        p = plan(text)
        if p is None:
            return None
        if p.reply is not None:
            return p.reply
        messages = []
        for action in p.actions:
            result = await self.registry.execute(action.tool, action.args, "user")
            if not result.ok and action.fallback:
                fb = await self.registry.execute(action.fallback.tool, action.fallback.args, "user")
                result = fb if fb.ok else result
            messages.append(result.message)
        return " ".join(messages)
