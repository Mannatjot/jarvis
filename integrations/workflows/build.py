"""Builds the n8n workflow files in this folder. Run after changing a workflow, then load them into
n8n with scripts/setup_n8n.py:

  .venv\\Scripts\\python.exe integrations\\workflows\\build.py

Every webhook checks the X-Jarvis-Token header (the "JARVIS token" credential). Notifications go to
JARVIS's inbox (__JARVIS_INBOX__), and to your phone instead if JARVIS isn't running and phone push
is on. Lists (routines, watched pages, price alerts) are kept in each workflow's own n8n storage
($getWorkflowStaticData), so they survive restarts. Background checks don't save their executions,
so n8n's database doesn't fill up with one run a minute.
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from integrations.workflows.js import (BRIEFING, CRYPTO, CURRENCIES, GOOGLE, GOOGLE_RESULT, NEWS,  # noqa: E402
                                       PHONE_FALLBACK, SAFE_URL, SETTINGS, WEATHER, wrap)

OUT = Path(__file__).resolve().parent
CRED = {"httpHeaderAuth": {"id": "jarvisToken00001", "name": "JARVIS token"}}
GOOGLE_CRED = {"oAuth2Api": {"id": "jarvisGoogleAuth", "name": "JARVIS Google"}}
QUIET = {"saveDataSuccessExecution": "none", "saveManualExecutions": False}


def uid(seed: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "jarvis/" + seed))


class Flow:
    def __init__(self, wid: str, name: str, quiet: bool = False):
        self.wid, self.name, self.quiet = wid, name, quiet
        self.nodes: list[dict] = []
        self.conns: dict = {}
        self.row = 0

    def node(self, name, type_, ver, params, x, y=None, **extra) -> str:
        n = {"parameters": params, "id": uid(self.wid + name), "name": name, "type": "n8n-nodes-base." + type_,
             "typeVersion": ver, "position": [x, self.row if y is None else y], **extra}
        self.nodes.append(n)
        return name

    def link(self, a: str, b: str, output: int = 0) -> None:
        outs = self.conns.setdefault(a, {"main": []})["main"]
        while len(outs) <= output:
            outs.append([])
        outs[output].append({"node": b, "type": "main", "index": 0})

    def chain(self, *names: str) -> None:
        for a, b in zip(names, names[1:]):
            self.link(a, b)

    # ---- building blocks

    def webhook(self, path: str, js: str) -> None:
        """POST /webhook/<path> -> Code (returns {ok, say, ...}) -> respond with it."""
        hook = self.node(f"Webhook {path}", "webhook", 2, {
            "httpMethod": "POST", "path": path, "authentication": "headerAuth",
            "responseMode": "responseNode", "options": {}}, 0, webhookId=uid("hook-" + path), credentials=CRED)
        code = self.node(f"Code {path}", "code", 2, {"jsCode": wrap(js)}, 240)
        resp = self.node(f"Respond {path}", "respondToWebhook", 1.1, {"respondWith": "firstIncomingItem", "options": {}}, 480)
        self.chain(hook, code, resp)
        self.row += 220

    def notify(self, source: str, x: int, y: int | None = None) -> str:
        """Each item's json.text goes to JARVIS; if that fails, to the phone (when switched on)."""
        tell = self.node(f"Tell JARVIS ({source})", "httpRequest", 4.2, {
            "method": "POST", "url": "__JARVIS_INBOX__/notify", "authentication": "genericCredentialType",
            "genericAuthType": "httpHeaderAuth", "sendBody": True, "specifyBody": "json",
            "jsonBody": "={{ JSON.stringify({ text: $json.text, source: 'n8n' }) }}",
            "options": {"timeout": 10000}}, x, y, credentials=CRED, onError="continueErrorOutput")
        phone = self.node(f"Phone instead ({source})", "code", 2,
                          {"jsCode": PHONE_FALLBACK.replace("__SOURCE__", source)}, x + 240,
                          (self.row if y is None else y) + 120)
        self.link(source, tell)
        self.link(tell, phone, output=1)
        return tell

    def ticker(self, label: str, interval: dict, js: str) -> None:
        """Schedule -> Code (returns [{text}] to announce, or []) -> notify."""
        trig = self.node(f"Every {label}", "scheduleTrigger", 1.2, {"rule": {"interval": [interval]}}, 0)
        code = self.node(f"Check ({label})", "code", 2, {"jsCode": js}, 240)
        self.link(trig, code)
        self.notify(code, 480)
        self.row += 260

    def save(self, file: str) -> None:
        settings = {"executionOrder": "v1", **(QUIET if self.quiet else {})}
        data = [{"id": self.wid, "name": self.name, "active": False, "nodes": self.nodes, "connections": self.conns,
                 "settings": settings, "pinData": {}, "tags": []}]
        (OUT / file).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def say(text_js: str, **extra) -> str:
    more = "".join(f", {k}: {v}" for k, v in extra.items())
    return f"return [{{ json: {{ ok: true, say: {text_js}{more} }} }}];"


def fail(text: str) -> str:
    return f"return [{{ json: {{ ok: false, say: {json.dumps(text)} }} }}];"


# ============================================================ the starter workflows

def ping():
    f = Flow("jarvisPing000001", "JARVIS Ping")
    f.webhook("jarvis-ping", "return [{ json: { ok: true, say: 'n8n is working.', time: $now.toISO() } }];")
    f.save("ping.json")


def text_stats():
    f = Flow("jarvisTextStats1", "JARVIS Text Stats")
    f.webhook("jarvis-text-stats", r"""
const text = String(($input.first().json.body || {}).text || '');
const words = text.match(/[\p{L}\p{N}']+/gu) || [];
const sentences = text.split(/[.!?]+/).filter(s => s.trim()).length;
const stop = new Set(['the','and','that','this','with','from','have','for','are','was','were','you','your','but','not',
  'they','their','them','there','then','than','what','when','which','will','would','could','should','about','into',
  'also','just','been','its',"it's"]);
const counts = {};
for (const w of words) { const k = w.toLowerCase(); if (k.length > 3 && !stop.has(k)) counts[k] = (counts[k] || 0) + 1; }
const top = Object.entries(counts).sort((a, b) => b[1] - a[1]).slice(0, 5).map(([w]) => w);
const minutes = Math.max(1, Math.round(words.length / 200));
const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
const say = `That text has ${plural(words.length, 'word')} in ${plural(sentences, 'sentence')}, about ${plural(minutes, 'minute')} to read.`
  + (top.length ? ` Most used words: ${top.slice(0, 3).join(', ')}.` : '');
return [{ json: { ok: true, words: words.length, characters: text.length, sentences, top_words: top, say } }];""")
    f.save("text_stats.json")


def reminder():
    f = Flow("jarvisReminder01", "JARVIS Reminder")
    hook = f.node("Webhook", "webhook", 2, {"httpMethod": "POST", "path": "jarvis-reminder", "authentication": "headerAuth",
                                            "responseMode": "responseNode", "options": {}}, 0,
                  webhookId=uid("hook-jarvis-reminder"), credentials=CRED)
    check = f.node("Check", "code", 2, {"jsCode": r"""
const b = $input.first().json.body || {};
const message = String(b.message || '').trim().slice(0, 300);
const seconds = Math.round(Number(b.seconds));
if (!message || !Number.isFinite(seconds) || seconds < 1 || seconds > 86400) {
  return [{ json: { ok: false, say: 'The reminder needs a message and a time between 1 second and 24 hours.' } }];
}
const when = seconds < 120 ? `${seconds} seconds` : `${Math.round(seconds / 60)} minutes`;
return [{ json: { ok: true, message, seconds, text: `Reminder: ${message}`, say: `OK, n8n will remind you in ${when}.` } }];"""}, 240)
    resp = f.node("Respond", "respondToWebhook", 1.1, {"respondWith": "firstIncomingItem", "options": {}}, 480)
    only = f.node("Only if OK", "code", 2, {"jsCode": "return $input.all().filter(i => i.json.ok);   // a bad request stops here"}, 720)
    wait = f.node("Wait", "wait", 1.1, {"amount": "={{ $json.seconds }}", "unit": "seconds"}, 960, webhookId=uid("wait-reminder"))
    f.chain(hook, check, resp, only, wait)
    f.notify(wait, 1200)
    f.save("reminder.json")


# ============================================================ information: weather, money, news, briefing

def info():
    f = Flow("jarvisInfo000001", "JARVIS Info")
    f.webhook("jarvis-weather", SETTINGS + WEATHER + r"""
const place = str(body.place) || HOME;
if (!place) return [{ json: { ok: false, say: "Which place? Tell me a city, or set home_place under [n8n] in JARVIS's settings." } }];
return [{ json: await weather(place) }];""")
    f.webhook("jarvis-exchange-rate", SETTINGS + CURRENCIES + r"""
const from = curCode(body.from || 'USD'), to = curCode(body.to || CURRENCY);
const amount = Number(str(body.amount).replace(/,/g, '') || 1);
if (!Number.isFinite(amount) || amount <= 0) return [{ json: { ok: false, say: 'How much should I convert?' } }];
const { rate, date } = await fxRate(from, to);
if (!rate) return [{ json: { ok: false, say: `I don't have a rate from ${from} to ${to}.` } }];
const say = `${money(amount, from)} is ${money(amount * rate, to)}` + (amount !== 1 ? ` (1 ${from} = ${rate} ${to})` : '')
  + `, European Central Bank rate of ${date}.`;
return [{ json: { ok: true, from, to, amount, rate, result: amount * rate, date, source: 'Frankfurter (ECB)', say } }];""")
    f.webhook("jarvis-crypto-price", SETTINGS + CRYPTO + r"""
const coin = await coinId(body.coin || 'bitcoin');
if (!coin) return [{ json: { ok: false, say: `I don't know a coin called ${str(body.coin)}.` } }];
const cur = str(body.currency).toLowerCase() || CURRENCY;
const curs = [...new Set([cur, 'usd'])];
const p = (await coinPrices([coin.id], curs.join(',')))[coin.id];
if (!p || p[cur] === undefined) return [{ json: { ok: false, say: `I couldn't get a price for ${coin.name}.` } }];
const ch = p[`${cur}_24h_change`];
const also = cur !== 'usd' && p.usd !== undefined ? ` (${money(p.usd, 'usd')})` : '';
const say = `${coin.name} is ${money(p[cur], cur)}${also}` + (ch !== undefined ? `, ${ch >= 0 ? 'up' : 'down'} ${Math.abs(ch).toFixed(1)}% in 24 hours` : '') + ', from CoinGecko.';
return [{ json: { ok: true, coin: coin.id, prices: p, source: 'CoinGecko', say } }];""")
    f.webhook("jarvis-news", SETTINGS + NEWS + r"""
const topic = str(body.topic).slice(0, 100);
const items = await news(topic, 5);
if (!items.length) return [{ json: { ok: false, say: `I found no recent news${topic ? ' about ' + topic : ''}.` } }];
const say = (topic ? `Latest on ${topic}: ` : 'Top headlines: ') + items.map((i) => `${i.title} (${i.source}).`).join(' ');
return [{ json: { ok: true, topic, items, source: 'Google News', say } }];""")
    f.webhook("jarvis-briefing", SETTINGS + WEATHER + NEWS + BRIEFING + r"""
return [{ json: { ok: true, say: await briefing() } }];""")
    f.save("info.json")


def morning_briefing():
    """Scheduled. Switched on by setup_n8n.py only when briefing_time is set in the settings."""
    f = Flow("jarvisMorning001", "JARVIS Morning Briefing")
    trig = f.node("Every morning", "scheduleTrigger", 1.2,
                  {"rule": {"interval": [{"field": "days", "triggerAtHour": 8, "triggerAtMinute": 0}]}}, 0, 0)
    manual = f.node("Run now", "manualTrigger", 1, {}, 0, 200)
    code = f.node("Briefing", "code", 2, {"jsCode": SETTINGS + WEATHER + NEWS + BRIEFING + r"""
return [{ json: { text: await briefing() } }];"""}, 240, 0)
    f.link(trig, code)
    f.link(manual, code)
    f.notify(code, 480, 0)
    f.save("morning_hello.json")


# ============================================================ routines: repeating reminders

ROUTINE_LIB = r"""
const sd = $getWorkflowStaticData('global');
sd.items = sd.items || []; sd.next = sd.next || 1;
const DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'];
function parseTime(s) {
  s = str(s).toLowerCase().replace(/(\d)\.(\d)/, '$1:$2').replace(/\./g, '').replace(/\s+/g, ' ');
  if (s === 'noon') return '12:00';
  if (s === 'midnight') return '00:00';
  const m = s.match(/^(\d{1,2})(?:[:h](\d{2}))?\s*(am|pm)?$/);
  if (!m) return null;
  let h = +m[1], mi = +(m[2] || 0);
  if (m[3] === 'pm' && h < 12) h += 12;
  if (m[3] === 'am' && h === 12) h = 0;
  return h > 23 || mi > 59 ? null : `${String(h).padStart(2, '0')}:${String(mi).padStart(2, '0')}`;
}
function parseDays(s) {
  s = str(s).toLowerCase();
  if (!s || /daily|every ?day|all|each day/.test(s)) return DAYS.slice();
  if (/weekday|work ?day/.test(s)) return DAYS.slice(0, 5);
  if (/weekend/.test(s)) return ['sat', 'sun'];
  return DAYS.filter((d) => new RegExp('\\b' + d).test(s));
}
const clock = (t) => { const [h, m] = t.split(':').map(Number); return `${h % 12 || 12}:${String(m).padStart(2, '0')} ${h < 12 ? 'AM' : 'PM'}`; };
function when(r) {
  const d = r.days.join(',');
  const days = d === DAYS.join(',') ? 'every day' : d === 'mon,tue,wed,thu,fri' ? 'every weekday'
    : d === 'sat,sun' ? 'every weekend' : 'every ' + r.days.map((x) => x[0].toUpperCase() + x.slice(1)).join(', ');
  return `${days} at ${clock(r.time)}`;
}
"""


def routines():
    f = Flow("jarvisRoutines01", "JARVIS Routines", quiet=True)
    f.webhook("jarvis-routine-add", SETTINGS + ROUTINE_LIB + r"""
const text = str(body.text).replace(/^(to|that)\s+/i, '').slice(0, 200);
const time = parseTime(body.time), days = parseDays(body.days);
if (!text) return [{ json: { ok: false, say: 'What should the routine remind you about?' } }];
if (!time) return [{ json: { ok: false, say: 'I need a time, like 9:30 or 6 pm.' } }];
if (!days.length) return [{ json: { ok: false, say: 'On which days? Say every day, weekdays, weekends or the day names.' } }];
if (sd.items.length >= 50) return [{ json: { ok: false, say: 'You already have 50 routines. Remove one first.' } }];
const r = { id: sd.next++, text, time, days };
sd.items.push(r);
return [{ json: { ok: true, routine: r, say: `OK. ${when(r)[0].toUpperCase() + when(r).slice(1)}, I'll remind you to ${text}.` } }];""")
    f.webhook("jarvis-routines", SETTINGS + ROUTINE_LIB + r"""
if (!sd.items.length) return [{ json: { ok: true, routines: [], say: 'You have no routines.' } }];
return [{ json: { ok: true, routines: sd.items,
  say: 'Your routines: ' + sd.items.map((r) => `number ${r.id}, ${when(r)}: ${r.text}`).join('; ') + '.' } }];""")
    f.webhook("jarvis-routine-remove", SETTINGS + ROUTINE_LIB + r"""
const n = parseInt(str(body.number).replace(/\D/g, ''), 10);
const i = sd.items.findIndex((r) => r.id === n);
if (i < 0) return [{ json: { ok: false, say: `There's no routine number ${str(body.number)}.` } }];
const [r] = sd.items.splice(i, 1);
return [{ json: { ok: true, say: `Removed the routine to ${r.text}, ${when(r)}.` } }];""")
    f.ticker("minute", {"field": "minutes", "minutesInterval": 1}, r"""
const str = (v) => String(v ?? '').trim();
""" + ROUTINE_LIB + r"""
const key = $now.toFormat('yyyy-MM-dd HH:mm'), hhmm = $now.toFormat('HH:mm'), dow = $now.toFormat('ccc').toLowerCase();
const due = sd.items.filter((r) => r.time === hhmm && r.days.includes(dow) && r.last !== key);
due.forEach((r) => { r.last = key; });
return due.map((r) => ({ json: { text: `Reminder: ${r.text}.` } }));""")
    f.save("routines.json")


# ============================================================ page watch

WATCH_LIB = r"""
const sd = $getWorkflowStaticData('global');
sd.items = sd.items || []; sd.next = sd.next || 1;
const label = (w) => w.label || hostOf(w.url).replace(/^www\./, '');
async function fetchText(url) {
  return pageText(await this.helpers.httpRequest({ url, timeout: 20000,
    headers: { 'User-Agent': 'JARVIS page watch (personal, checks every 30 minutes)' } }));
}
"""


def watch():
    f = Flow("jarvisWatch00001", "JARVIS Page Watch", quiet=True)
    f.webhook("jarvis-watch-add", SETTINGS + SAFE_URL + WATCH_LIB + r"""
const url = str(body.url), contains = str(body.contains).slice(0, 100);
const problem = badUrl(url);
if (problem) return [{ json: { ok: false, say: problem } }];
if (sd.items.length >= 20) return [{ json: { ok: false, say: 'You already watch 20 pages. Remove one first.' } }];
if (sd.items.some((w) => w.url === url && w.contains === contains)) return [{ json: { ok: false, say: 'I already watch that page.' } }];
const text = await fetchText.call(this, url);
const w = { id: sd.next++, url, contains, hash: hash(text), seen: contains ? text.toLowerCase().includes(contains.toLowerCase()) : false,
            label: str(body.label).slice(0, 60), fails: 0, notified: 0 };
sd.items.push(w);
const now = w.seen ? ` It already shows “${contains}” now.` : '';
return [{ json: { ok: true, watch: w, say: contains
  ? `OK, I'll check ${label(w)} every 30 minutes and tell you when it shows “${contains}”.${now}`
  : `OK, I'll check ${label(w)} every 30 minutes and tell you when it changes.` } }];""")
    f.webhook("jarvis-watches", SETTINGS + SAFE_URL + WATCH_LIB + r"""
if (!sd.items.length) return [{ json: { ok: true, watches: [], say: "You're not watching any pages." } }];
return [{ json: { ok: true, watches: sd.items, say: 'Watched pages: ' + sd.items.map((w) =>
  `number ${w.id}, ${label(w)}` + (w.contains ? ` for “${w.contains}”` : ' for changes')).join('; ') + '.' } }];""")
    f.webhook("jarvis-watch-remove", SETTINGS + SAFE_URL + WATCH_LIB + r"""
const n = parseInt(str(body.number).replace(/\D/g, ''), 10);
const i = sd.items.findIndex((w) => w.id === n);
if (i < 0) return [{ json: { ok: false, say: `There's no watched page number ${str(body.number)}.` } }];
const [w] = sd.items.splice(i, 1);
return [{ json: { ok: true, say: `Stopped watching ${label(w)}.` } }];""")
    f.ticker("30 minutes", {"field": "minutes", "minutesInterval": 30}, r"""
const str = (v) => String(v ?? '').trim();
""" + SAFE_URL + WATCH_LIB + r"""
const out = [], now = Date.now();
for (const w of sd.items) {
  if (badUrl(w.url)) continue;
  let text;
  try { text = await fetchText.call(this, w.url); w.fails = 0; }
  catch (e) { w.fails = (w.fails || 0) + 1; if (w.fails === 3) out.push({ json: { text: `I can't reach ${label(w)} any more.` } }); continue; }
  if (w.contains) {
    const present = text.toLowerCase().includes(w.contains.toLowerCase());
    if (present && !w.seen) out.push({ json: { text: `${label(w)} now shows “${w.contains}”.` } });
    w.seen = present;
  } else {
    const h = hash(text);
    if (h !== w.hash && now - (w.notified || 0) > 3 * 3600 * 1000) {   // at most every 3 hours per page
      out.push({ json: { text: `${label(w)} has changed.` } });
      w.notified = now;
    }
    w.hash = h;
  }
}
return out;""")
    f.save("watch.json")


# ============================================================ price alerts

ALERT_LIB = r"""
const sd = $getWorkflowStaticData('global');
sd.items = sd.items || []; sd.next = sd.next || 1;
const describe = (a) => `${a.label} ${a.direction} ${money(a.price, a.currency)}`;
async function currentPrices(items) {
  const prices = {};
  const coins = items.filter((a) => a.kind === 'coin');
  if (coins.length) {
    const p = await coinPrices([...new Set(coins.map((a) => a.coin))], [...new Set(coins.map((a) => a.currency))].join(','));
    for (const a of coins) prices[a.id] = (p[a.coin] || {})[a.currency];
  }
  for (const a of items.filter((x) => x.kind === 'fx')) {
    try { prices[a.id] = (await fxRate(a.from, a.currency.toUpperCase())).rate; } catch (e) {}
  }
  return prices;
}
"""


def alerts():
    f = Flow("jarvisAlerts0001", "JARVIS Price Alerts", quiet=True)
    f.webhook("jarvis-alert-add", SETTINGS + CURRENCIES + CRYPTO + ALERT_LIB + r"""
const asset = str(body.asset), direction = /below|under|less|drop|fall|down/i.test(str(body.direction)) ? 'below' : 'above';
const price = Number(str(body.price).replace(/[,\s]/g, ''));
if (!asset || !Number.isFinite(price) || price <= 0) return [{ json: { ok: false, say: 'Tell me what to watch and the price, like bitcoin below 45000.' } }];
if (sd.items.length >= 30) return [{ json: { ok: false, say: 'You already have 30 price alerts. Remove one first.' } }];
let pair = asset.toLowerCase().match(/^([a-z]+)\s*(?:\/|to|in)\s*([a-z]+)$/);
const one = asset.toLowerCase().replace(/^the\s+/, '');
if (!pair && CUR_NAMES[one.replace(/[^a-z]/g, '')] && !COINS[one]) pair = [one, one, CURRENCY];   // "the dollar"
let a;
if (pair && curCode(pair[1]).length === 3 && curCode(pair[2]).length === 3 && !COINS[pair[1]]) {
  a = { kind: 'fx', from: curCode(pair[1]), currency: curCode(pair[2]).toLowerCase(), label: `${curCode(pair[1])} to ${curCode(pair[2])}` };
} else {
  const coin = await coinId(asset);
  if (!coin) return [{ json: { ok: false, say: `I don't know what ${asset} is.` } }];
  a = { kind: 'coin', coin: coin.id, currency: str(body.currency).toLowerCase() ? curCode(body.currency).toLowerCase() : CURRENCY, label: coin.name };
}
Object.assign(a, { id: sd.next, direction, price });
const now = (await currentPrices([a]))[a.id];
if (now === undefined) return [{ json: { ok: false, say: `I couldn't get a price for ${a.label}.` } }];
if (direction === 'below' ? now < price : now > price)
  return [{ json: { ok: false, say: `${a.label} is already ${direction} that: it's ${money(now, a.currency)} now.` } }];
sd.next++;
sd.items.push(a);
const note = a.kind === 'fx' ? ' Exchange rates update once a day.' : '';
return [{ json: { ok: true, alert: a, say: `OK, I'll tell you when ${a.label} goes ${a.direction} ${money(a.price, a.currency)}. It's ${money(now, a.currency)} now.${note}` } }];""")
    f.webhook("jarvis-alerts", SETTINGS + CURRENCIES + CRYPTO + ALERT_LIB + r"""
if (!sd.items.length) return [{ json: { ok: true, alerts: [], say: 'You have no price alerts.' } }];
return [{ json: { ok: true, alerts: sd.items, say: 'Price alerts: ' + sd.items.map((a) => `number ${a.id}, ${describe(a)}`).join('; ') + '.' } }];""")
    f.webhook("jarvis-alert-remove", SETTINGS + CURRENCIES + CRYPTO + ALERT_LIB + r"""
const n = parseInt(str(body.number).replace(/\D/g, ''), 10);
const i = sd.items.findIndex((a) => a.id === n);
if (i < 0) return [{ json: { ok: false, say: `There's no price alert number ${str(body.number)}.` } }];
const [a] = sd.items.splice(i, 1);
return [{ json: { ok: true, say: `Removed the alert for ${describe(a)}.` } }];""")
    f.ticker("5 minutes", {"field": "minutes", "minutesInterval": 5}, SETTINGS + CURRENCIES + CRYPTO + ALERT_LIB + r"""
if (!sd.items.length) return [];
let prices;
try { prices = await currentPrices(sd.items); } catch (e) { return []; }
const out = [];
sd.items = sd.items.filter((a) => {
  const now = prices[a.id];
  if (now === undefined || !(a.direction === 'below' ? now < a.price : now > a.price)) return true;
  out.push({ json: { text: `Price alert: ${a.label} is ${money(now, a.currency)}, ${a.direction} your ${money(a.price, a.currency)}.` } });
  return false;                                  // each alert fires once
});
return out;""")
    f.save("alerts.json")


# ============================================================ health watch

HEALTH_LIB = r"""
async function up(url) {
  try { await this.helpers.httpRequest({ url, timeout: 6000 }); return true; } catch (e) { return false; }
}
const CHECKS = { 'Ollama (the AI model)': 'http://host.docker.internal:11434/api/version',
                 'SearXNG (web search)': 'http://host.docker.internal:8888/healthz',
                 'the internet': 'https://www.gstatic.com/generate_204' };
async function status() {
  const s = {};
  for (const [name, url] of Object.entries(CHECKS)) s[name] = await up.call(this, url);
  return s;
}
"""


def health():
    f = Flow("jarvisHealth0001", "JARVIS Health Watch", quiet=True)
    f.webhook("jarvis-health", SETTINGS + HEALTH_LIB + r"""
const s = await status.call(this);
const down = Object.keys(s).filter((k) => !s[k]);
const say = down.length ? `Not working: ${down.join(', ')}. Everything else, and n8n, is fine.`
                        : 'Everything is running: the AI model, web search, n8n and the internet.';
return [{ json: { ok: true, status: s, say } }];""")
    f.ticker("5 minutes", {"field": "minutes", "minutesInterval": 5}, HEALTH_LIB + r"""
const sd = $getWorkflowStaticData('global');
sd.down = sd.down || {};
const s = await status.call(this), out = [];
for (const [name, ok] of Object.entries(s)) {
  if (!ok && !sd.down[name]) { sd.down[name] = Date.now(); out.push({ json: { text: `Heads up: ${name} stopped answering.` } }); }
  if (ok && sd.down[name]) { delete sd.down[name]; out.push({ json: { text: `${name} is back.` } }); }
}
return out;""")
    f.save("health.json")


# ============================================================ phone push (ntfy.sh), off unless switched on

def phone():
    f = Flow("jarvisPhone00001", "JARVIS Phone")
    f.webhook("jarvis-phone", SETTINGS + r"""
if (!PHONE_TOPIC) return [{ json: { ok: false, say: "Phone notifications aren't switched on. Set phone = true under [n8n] and run setup_n8n.py." } }];
const text = str(body.text).slice(0, 1000);
if (!text) return [{ json: { ok: false, say: 'What should I send to your phone?' } }];
await http({ method: 'POST', url: `https://ntfy.sh/${PHONE_TOPIC}`, body: text, headers: { Title: 'JARVIS', Tags: 'robot' } });
return [{ json: { ok: true, say: 'Sent to your phone.' } }];""")
    f.save("phone.json")


# ============================================================ Gmail and Google Calendar (read, drafts, add events; never send)

def google_http(f: Flow, name: str, x: int, method: str = "GET") -> str:
    """A Google API call signed with the JARVIS Google credential, then a step that hands on the
    answer's body or { error: { status, message } }. The URL (and body) come from the item before.
    Returns the name of that second step, which later Code nodes read."""
    params = {"method": method, "url": "={{ $json.url }}", "authentication": "genericCredentialType",
              "genericAuthType": "oAuth2Api",
              "options": {"timeout": 20000, "response": {"response": {"fullResponse": True, "neverError": True}}}}
    if method == "POST":
        params.update(sendBody=True, specifyBody="json", jsonBody="={{ JSON.stringify($json.body) }}")
    call = f.node("Call " + name, "httpRequest", 4.2, params, x, f.row + 80, credentials=GOOGLE_CRED,
                  onError="continueRegularOutput")
    result = f.node(name, "code", 2, {"jsCode": GOOGLE_RESULT}, x + 110)
    f.link(call, result)
    return result


def google_hook(f: Flow, path: str, prepare: str, stages: list, fmt: str) -> None:
    """Webhook -> Prepare (checks the request, builds the Google URL) -> Google call(s) -> Format -> respond.
    A bad request is answered straight from Prepare. stages: "GET"/"POST" for a Google call, or JS
    for a Code node between calls."""
    lib = SETTINGS + GOOGLE
    hook = f.node(f"Webhook {path}", "webhook", 2, {
        "httpMethod": "POST", "path": path, "authentication": "headerAuth",
        "responseMode": "responseNode", "options": {}}, 0, webhookId=uid("hook-" + path), credentials=CRED)
    prep = f.node(f"Prepare {path}", "code", 2, {"jsCode": wrap(lib + prepare)}, 220)
    bad = f.node(f"Bad request {path}", "code", 2, {"jsCode": "return $input.all().filter(i => !i.json.url);"}, 440,
                 f.row + 160)
    bad_resp = f.node(f"Answer {path}", "respondToWebhook", 1.1, {"respondWith": "firstIncomingItem", "options": {}},
                      660, f.row + 160)
    good = f.node(f"Go {path}", "code", 2, {"jsCode": "return $input.all().filter(i => i.json.url);"}, 440)
    f.chain(hook, prep)
    f.link(prep, bad)
    f.link(prep, good)
    f.link(bad, bad_resp)
    last, x = good, 660
    for i, st in enumerate(stages):
        if st in ("GET", "POST"):
            n = google_http(f, f"Google {path} {i + 1}", x, st)
            f.link(last, "Call " + n)
        else:
            n = f.node(f"Step {path} {i + 1}", "code", 2, {"jsCode": wrap(lib + st)}, x)
            f.link(last, n)
        last, x = n, x + 260
    fmt_node = f.node(f"Format {path}", "code", 2, {"jsCode": wrap(lib + fmt)}, x)
    resp = f.node(f"Respond {path}", "respondToWebhook", 1.1, {"respondWith": "firstIncomingItem", "options": {}}, x + 220)
    f.link(last, fmt_node)
    f.link(fmt_node, resp)
    f.row += 360


def google():
    f = Flow("jarvisGoogle0001", "JARVIS Gmail and Calendar", quiet=True)

    # ---- mail: unread count and who from
    google_hook(f, "jarvis-mail-check", r"""
return [{ json: { url: `${GMAIL}/messages?` + query({ q: 'in:inbox is:unread', maxResults: 50 }) } }];""", [
        "GET",
        r"""
const r = $input.first().json, problem = googleProblem(r);
const ids = (r.messages || []).slice(0, 5).map((m) => m.id);
if (problem || !ids.length) return [{ json: { url: `${GMAIL}/profile`, skip: true } }];   // harmless read, to reach Format
return ids.map((id) => ({ json: { url: `${GMAIL}/messages/${id}?format=metadata&metadataHeaders=From&metadataHeaders=Subject` } }));""",
        "GET"], r"""
const list = $('Google jarvis-mail-check 1').first().json, problem = googleProblem(list);
if (problem) return [{ json: { ok: false, say: problem } }];
const n = (list.messages || []).length, more = list.nextPageToken ? 'more than 50' : String(n);
if (!n) return [{ json: { ok: true, unread: 0, say: 'No unread emails in your inbox.' } }];
const mails = $input.all().map((i) => i.json).filter((m) => m.id && !m.error)
  .map((m) => ({ from: name(header(m, 'From')), subject: header(m, 'Subject').slice(0, 120) || '(no subject)' }));
const say = `You have ${more} unread email${n === 1 ? '' : 's'}. ` + mails.map((m) => `From ${m.from}: ${stop(m.subject)}`).join(' ')
  + (n > mails.length ? ` And ${list.nextPageToken ? 'many' : n - mails.length} more.` : '');
return [{ json: { ok: true, unread: n, mails, say } }];""")

    # ---- mail: the latest one (from someone / about something), for JARVIS to summarise
    google_hook(f, "jarvis-mail-read", r"""
const from = str(body.from).replace(/["()]/g, '').slice(0, 80), about = str(body.about).replace(/["()]/g, '').slice(0, 80);
const q = ['in:inbox', from && `from:(${from})`, about].filter(Boolean).join(' ');
return [{ json: { url: `${GMAIL}/messages?` + query({ q, maxResults: 1 }), from, about } }];""", [
        "GET",
        r"""
const r = $input.first().json, id = ((r.messages || [])[0] || {}).id;
if (googleProblem(r) || !id) return [{ json: { url: `${GMAIL}/profile`, skip: true } }];
return [{ json: { url: `${GMAIL}/messages/${id}?format=full` } }];""",
        "GET"], r"""
const list = $('Google jarvis-mail-read 1').first().json, problem = googleProblem(list);
const asked = $('Prepare jarvis-mail-read').first().json;
if (problem) return [{ json: { ok: false, say: problem } }];
if (!(list.messages || []).length) return [{ json: { ok: false, say: 'I found no email' + (asked.from ? ` from ${asked.from}` : '') + (asked.about ? ` about ${asked.about}` : '') + '.' } }];
const m = $input.first().json;
if (m.error) return [{ json: { ok: false, say: googleProblem(m) } }];
const b64 = (d) => Buffer.from(String(d || '').replace(/-/g, '+').replace(/_/g, '/'), 'base64').toString('utf8');
function find(part, type) {
  if (!part) return '';
  if (part.mimeType === type && part.body && part.body.data) return b64(part.body.data);
  for (const p of part.parts || []) { const t = find(p, type); if (t) return t; }
  return '';
}
let text = find(m.payload, 'text/plain');
if (!text) text = find(m.payload, 'text/html').replace(/<(script|style)[\s\S]*?<\/\1>/gi, ' ').replace(/<br\s*\/?>|<\/p>/gi, '\n')
  .replace(/<[^>]+>/g, ' ').replace(/&nbsp;/g, ' ').replace(/&amp;/g, '&').replace(/&#39;/g, "'").replace(/&quot;/g, '"');
text = (text || m.snippet || '').replace(/\r/g, '').replace(/\n{3,}/g, '\n\n').replace(/[ \t]+/g, ' ').trim().slice(0, 2000);
return [{ json: { ok: true, from: header(m, 'From').slice(0, 120), subject: header(m, 'Subject').slice(0, 200),
                  date: header(m, 'Date'), text } }];""")

    # ---- mail: save a draft. There is no send: the user sends it from Gmail themselves.
    google_hook(f, "jarvis-mail-draft", r"""
const to = str(body.to).slice(0, 200), subject = str(body.subject).replace(/[\r\n]+/g, ' ').slice(0, 200);
const text = str(body.body).slice(0, 8000);
if (!text) return [{ json: { ok: false, say: 'What should the email say?' } }];
const addr = /^[^\s@<>,;]+@[^\s@<>,;]+\.[a-z]{2,}$/i.test(to) ? to : '';
const word = (s) => /^[\x00-\x7f]*$/.test(s) ? s : `=?UTF-8?B?${Buffer.from(s, 'utf8').toString('base64')}?=`;
const mime = [addr ? `To: ${addr}` : '', `Subject: ${word(subject)}`, 'MIME-Version: 1.0',
              'Content-Type: text/plain; charset="UTF-8"', 'Content-Transfer-Encoding: base64', '',
              Buffer.from(text, 'utf8').toString('base64')].filter((l, i) => l || i > 2).join('\r\n');
const raw = Buffer.from(mime, 'utf8').toString('base64').replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
return [{ json: { url: `${GMAIL}/drafts`, body: { message: { raw } }, to, addr, subject } }];""", ["POST"], r"""
const r = $input.first().json, asked = $('Prepare jarvis-mail-draft').first().json, problem = googleProblem(r);
if (problem) return [{ json: { ok: false, say: problem } }];
const who = asked.addr ? ` to ${asked.addr}` : asked.to ? ` for ${asked.to} (add their address in Gmail)` : ' (with no recipient yet)';
return [{ json: { ok: true, draft: r.id, say: `Saved a draft${who} in Gmail${asked.subject ? `: ${asked.subject}` : ''}. I won't send it; open Gmail's Drafts to check and send it yourself.` } }];""")

    # ---- calendar: a day's events
    google_hook(f, "jarvis-calendar", r"""
const d = parseDay(body.day, false);
if (!d) return [{ json: { ok: false, say: `I didn't understand the day "${str(body.day)}". Try today, tomorrow, Friday or 12 December.` } }];
return [{ json: { day: d.toISODate(), url: `${CAL}?` + query({ timeMin: d.toISO(), timeMax: d.plus({ days: 1 }).toISO(),
                                                               singleEvents: 'true', orderBy: 'startTime', maxResults: 25 }) } }];""",
        ["GET"], r"""
const r = $input.first().json, problem = googleProblem(r);
if (problem) return [{ json: { ok: false, say: problem } }];
const d = DateTime.fromISO($('Prepare jarvis-calendar').first().json.day, { zone: $now.zone });
const events = (r.items || []).filter((e) => e.status !== 'cancelled');
const when = dayName(d), When = when[0].toUpperCase() + when.slice(1);
if (!events.length) return [{ json: { ok: true, events: [], say: `Nothing on your calendar ${/^\w+day$/.test(when) && when !== 'today' && when !== 'yesterday' ? 'on ' + when : when}.` } }];
const say = `${When} you have ${events.length} event${events.length === 1 ? '' : 's'}: ` + events.map(eventLine).join('; ') + '.';
return [{ json: { ok: true, events: events.map((e) => ({ title: e.summary, start: e.start, end: e.end, place: e.location })), say } }];""")

    # ---- calendar: the next event
    google_hook(f, "jarvis-calendar-next", r"""
return [{ json: { url: `${CAL}?` + query({ timeMin: $now.toISO(), timeMax: $now.plus({ days: 60 }).toISO(),
                                           singleEvents: 'true', orderBy: 'startTime', maxResults: 5 }) } }];""",
        ["GET"], r"""
const r = $input.first().json, problem = googleProblem(r);
if (problem) return [{ json: { ok: false, say: problem } }];
const e = (r.items || []).find((x) => x.status !== 'cancelled' && x.start && x.start.dateTime);
if (!e) return [{ json: { ok: true, say: 'Nothing with a set time on your calendar in the next 60 days.' } }];
const t = DateTime.fromISO(e.start.dateTime, { zone: $now.zone });
const mins = Math.round(t.diff($now, 'minutes').minutes);
const soon = mins <= 0 ? ', happening now' : mins < 90 ? `, in ${mins} minute${mins === 1 ? '' : 's'}` : '';
return [{ json: { ok: true, event: { title: e.summary, start: e.start, place: e.location },
  say: `Your next event is ${e.summary || '(no title)'}, ${dayName(t)} at ${clockOf(t)}${soon}` + (e.location ? `, at ${String(e.location).slice(0, 80)}` : '') + '.' } }];""")

    # ---- calendar: add an event (JARVIS asks yes/no first)
    google_hook(f, "jarvis-calendar-add", r"""
const title = str(body.title).replace(/[\r\n]+/g, ' ').slice(0, 150);
if (!title) return [{ json: { ok: false, say: 'What should the event be called?' } }];
const d = parseDay(body.date, true);
if (!d) return [{ json: { ok: false, say: `I didn't understand the date "${str(body.date)}". Try tomorrow, Friday or 12 December.` } }];
const place = str(body.place).slice(0, 150);
let ev, when;
if (str(body.time)) {
  const t = parseTime(body.time);
  if (!t) return [{ json: { ok: false, say: `I didn't understand the time "${str(body.time)}". Try 5 pm or 17:30.` } }];
  const [h, mi] = t.split(':').map(Number);
  const minutes = Math.min(Math.max(parseInt(str(body.minutes), 10) || 60, 5), 24 * 60);
  const start = d.set({ hour: h, minute: mi });
  if (start < $now.minus({ minutes: 5 })) return [{ json: { ok: false, say: `${dayName(start)} at ${clockOf(start)} has already passed.` } }];
  ev = { start: { dateTime: start.toISO(), timeZone: $now.zoneName }, end: { dateTime: start.plus({ minutes }).toISO(), timeZone: $now.zoneName } };
  when = `${dayName(start)} at ${clockOf(start)}`;
} else {
  ev = { start: { date: d.toISODate() }, end: { date: d.plus({ days: 1 }).toISODate() } };
  when = `${dayName(d)}, all day`;
}
return [{ json: { url: CAL, body: { summary: title, ...(place ? { location: place } : {}), ...ev }, title, when } }];""",
        ["POST"], r"""
const r = $input.first().json, asked = $('Prepare jarvis-calendar-add').first().json, problem = googleProblem(r);
if (problem) return [{ json: { ok: false, say: problem } }];
return [{ json: { ok: true, event: r.id, link: r.htmlLink, say: `Added ${asked.title} to your calendar, ${asked.when}.` } }];""")

    # ---- background: new important mail, and reminders before events (both switchable in the settings)
    trig = f.node("Every 5 minutes", "scheduleTrigger", 1.2, {"rule": {"interval": [{"field": "minutes", "minutesInterval": 5}]}}, 0)
    prep = f.node("Prepare checks", "code", 2, {"jsCode": SETTINGS + GOOGLE + r"""
const out = [];
if ('__MAIL_ALERTS__' === 'true')
  out.push({ json: { kind: 'mail', url: `${GMAIL}/messages?` + query({ q: 'in:inbox is:unread is:important newer_than:1d', maxResults: 10 }) } });
const ahead = Number('__EVENT_MINUTES__') || 0;
if (ahead > 0)
  out.push({ json: { kind: 'events', ahead, url: `${CAL}?` + query({ timeMin: $now.toISO(), timeMax: $now.plus({ minutes: ahead + 6 }).toISO(),
                                                                     singleEvents: 'true', orderBy: 'startTime', maxResults: 10 }) } });
return out;"""}, 220)
    call = google_http(f, "Google checks", 440)
    f.link(prep, "Call " + call)
    sort = f.node("What's new", "code", 2, {"jsCode": SETTINGS + GOOGLE + r"""
const sd = $getWorkflowStaticData('global');
sd.mail = sd.mail || null; sd.events = sd.events || {};
const asked = $('Prepare checks').all(), got = $input.all(), out = [];
for (let i = 0; i < got.length; i++) {
  const a = (asked[i] || {}).json || {}, r = got[i].json;
  if (r.error) continue;                                   // not connected or offline: stay quiet
  if (a.kind === 'mail') {
    const ids = (r.messages || []).map((m) => m.id);
    const first = sd.mail === null;                        // the first check only learns what's already there
    const seen = new Set(sd.mail || []);
    if (!first) for (const id of ids.filter((x) => !seen.has(x)).slice(0, 3))
      out.push({ json: { url: `${GMAIL}/messages/${id}?format=metadata&metadataHeaders=From&metadataHeaders=Subject` } });
    sd.mail = [...new Set([...ids, ...(sd.mail || [])])].slice(0, 200);
  }
  if (a.kind === 'events') {
    for (const e of r.items || []) {
      if (!e.start || !e.start.dateTime || e.status === 'cancelled') continue;
      const t = DateTime.fromISO(e.start.dateTime, { zone: $now.zone });
      const mins = Math.round(t.diff($now, 'minutes').minutes), key = e.id + '@' + e.start.dateTime;
      if (mins >= 0 && mins <= a.ahead && !sd.events[key]) {
        sd.events[key] = Date.now();
        out.push({ json: { text: `In ${mins} minute${mins === 1 ? '' : 's'}: ${e.summary || 'an event'}` + (e.location ? `, at ${String(e.location).slice(0, 60)}` : '') + '.' } });
      }
    }
    for (const [k, v] of Object.entries(sd.events)) if (Date.now() - v > 2 * 86400000) delete sd.events[k];
  }
}
return out;"""}, 660)
    split_ev = f.node("Event reminders", "code", 2, {"jsCode": "return $input.all().filter(i => i.json.text);"}, 880, f.row + 160)
    split_mail = f.node("New mail", "code", 2, {"jsCode": "return $input.all().filter(i => i.json.url);"}, 880)
    meta = google_http(f, "Google new mail", 1100)
    say_mail = f.node("Mail notice", "code", 2, {"jsCode": SETTINGS + GOOGLE + r"""
return $input.all().map((i) => i.json).filter((m) => m.id && !m.error)
  .map((m) => ({ json: { text: `New email from ${name(header(m, 'From'))}: ${stop(header(m, 'Subject').slice(0, 120) || '(no subject)')}` } }));"""}, 1320)
    f.link(trig, prep)
    f.link(call, sort)
    f.link(sort, split_ev)
    f.link(sort, split_mail)
    f.link(split_mail, "Call " + meta)
    f.link(meta, say_mail)
    f.notify(say_mail, 1540)
    f.row += 160
    f.notify(split_ev, 1100, f.row + 140)
    f.save("google.json")


ALL = [ping, text_stats, reminder, info, morning_briefing, routines, watch, alerts, health, phone, google]

if __name__ == "__main__":
    for build in ALL:
        build()
    print("built:", ", ".join(sorted(p.name for p in OUT.glob("*.json"))))
