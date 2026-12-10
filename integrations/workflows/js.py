"""JavaScript pieces for the n8n Code nodes, shared by build.py.

Placeholders filled in by scripts/setup_n8n.py from the settings:
  __HOME__ (home city), __COUNTRY__ (news region, e.g. IN), __CURRENCY__ (e.g. inr), __PHONE_TOPIC__.
Everything external is keyless and public: Open-Meteo (weather), Frankfurter (ECB exchange rates),
CoinGecko (crypto), Google News RSS (headlines), ntfy.sh (phone push, only if switched on).
"""

SETTINGS = r"""
const HOME = '__HOME__'.trim();
const COUNTRY = ('__COUNTRY__'.trim() || 'US').toUpperCase();
const CURRENCY = ('__CURRENCY__'.trim() || 'usd').toLowerCase();
const PHONE_TOPIC = '__PHONE_TOPIC__'.trim();
const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));
const http = async (opts) => {          // free services limit how often they're asked: one retry on 429
  try { return await this.helpers.httpRequest({ timeout: 12000, ...opts }); }
  catch (e) {
    if (!/429/.test(String(e?.httpCode || e?.message))) throw e;
    await sleep(2500);
    return await this.helpers.httpRequest({ timeout: 12000, ...opts });
  }
};
const body = ($input.first().json.body || {});
const str = (v) => String(v ?? '').trim();
const r0 = (n) => Math.round(Number(n));
const money = (n, cur) => {
  const v = Number(n);
  const digits = v >= 100 ? 0 : v >= 1 ? 2 : 6;
  return `${v.toLocaleString('en-US', { maximumFractionDigits: digits })} ${String(cur).toUpperCase()}`;
};
"""

WEATHER = r"""
const WMO = {0:'clear sky',1:'mainly clear',2:'partly cloudy',3:'overcast',45:'fog',48:'icy fog',51:'light drizzle',
  53:'drizzle',55:'heavy drizzle',56:'freezing drizzle',57:'freezing drizzle',61:'light rain',63:'rain',65:'heavy rain',
  66:'freezing rain',67:'freezing rain',71:'light snow',73:'snow',75:'heavy snow',77:'snow grains',80:'light showers',
  81:'showers',82:'heavy showers',85:'snow showers',86:'heavy snow showers',95:'thunderstorms',96:'thunderstorms with hail',
  99:'thunderstorms with heavy hail'};
async function weather(place) {
  const geo = await http({ url: 'https://geocoding-api.open-meteo.com/v1/search',
                           qs: { name: place, count: 1, language: 'en', format: 'json' }, json: true });
  const g = (geo.results || [])[0];
  if (!g) return { ok: false, say: `I couldn't find a place called ${place}.` };
  const w = await http({ url: 'https://api.open-meteo.com/v1/forecast', json: true, qs: {
    latitude: g.latitude, longitude: g.longitude, timezone: 'auto', forecast_days: 2,
    current: 'temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m',
    daily: 'temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code' } });
  const c = w.current, d = w.daily;
  const say = `In ${g.name} it's ${r0(c.temperature_2m)}°C, feels like ${r0(c.apparent_temperature)}, ` +
    `${WMO[c.weather_code] || 'mixed'}, humidity ${c.relative_humidity_2m}%. ` +
    `Today ${r0(d.temperature_2m_max[0])}° high and ${r0(d.temperature_2m_min[0])}° low, ` +
    `${d.precipitation_probability_max[0] ?? 0}% chance of rain. ` +
    `Tomorrow ${WMO[d.weather_code[1]] || 'mixed'}, ${r0(d.temperature_2m_max[1])}° and ${r0(d.temperature_2m_min[1])}°, ` +
    `${d.precipitation_probability_max[1] ?? 0}% chance of rain.`;
  return { ok: true, place: [g.name, g.admin1, g.country].filter(Boolean).join(', '),
           current: c, daily: d, source: 'Open-Meteo', say };
}
"""

CURRENCIES = r"""
const CUR_NAMES = {dollar:'USD',dollars:'USD',usd:'USD',buck:'USD',bucks:'USD',rupee:'INR',rupees:'INR',inr:'INR',rs:'INR',
  euro:'EUR',euros:'EUR',eur:'EUR',pound:'GBP',pounds:'GBP',gbp:'GBP',sterling:'GBP',yen:'JPY',jpy:'JPY',yuan:'CNY',
  renminbi:'CNY',cny:'CNY',franc:'CHF',francs:'CHF',chf:'CHF',dirham:'AED',aed:'AED',riyal:'SAR',sar:'SAR',
  ringgit:'MYR',won:'KRW',baht:'THB',peso:'MXN',pesos:'MXN',real:'BRL',rand:'ZAR',lira:'TRY',ruble:'RUB'};
const curCode = (s) => { const k = str(s).toLowerCase().replace(/[^a-z]/g, ''); return CUR_NAMES[k] || k.toUpperCase(); };
async function fxRate(from, to) {
  const r = await http({ url: 'https://api.frankfurter.dev/v1/latest', qs: { base: from, symbols: to }, json: true });
  return { rate: (r.rates || {})[to], date: r.date };
}
"""

CRYPTO = r"""
const COINS = {btc:'bitcoin',bitcoin:'bitcoin',eth:'ethereum',ether:'ethereum',ethereum:'ethereum',sol:'solana',
  solana:'solana',doge:'dogecoin',dogecoin:'dogecoin',xrp:'ripple',ripple:'ripple',ada:'cardano',cardano:'cardano',
  bnb:'binancecoin',ltc:'litecoin',litecoin:'litecoin',dot:'polkadot',polkadot:'polkadot',usdt:'tether',tether:'tether',
  trx:'tron',tron:'tron',ton:'the-open-network',shib:'shiba-inu',avax:'avalanche-2',link:'chainlink',
  matic:'polygon-ecosystem-token',polygon:'polygon-ecosystem-token',pepe:'pepe'};
async function coinId(name) {
  const k = str(name).toLowerCase();
  if (COINS[k]) return { id: COINS[k], name: k.length <= 5 ? k.toUpperCase() : k[0].toUpperCase() + k.slice(1) };
  const s = await http({ url: 'https://api.coingecko.com/api/v3/search', qs: { query: k }, json: true });
  const c = (s.coins || [])[0];
  return c ? { id: c.id, name: c.name } : null;
}
async function coinPrices(ids, cur) {
  return await http({ url: 'https://api.coingecko.com/api/v3/simple/price', json: true,
                      qs: { ids: ids.join(','), vs_currencies: cur, include_24hr_change: 'true' } });
}
"""

NEWS = r"""
const decode = (s) => s.replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, '$1').replace(/&amp;/g, '&').replace(/&lt;/g, '<')
  .replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#39;|&apos;/g, "'").replace(/<[^>]+>/g, '').trim();
const tag = (xml, t) => { const m = xml.match(new RegExp(`<${t}[^>]*>([\\s\\S]*?)</${t}>`)); return m ? decode(m[1]) : ''; };
async function news(topic, n) {
  const qs = { hl: `en-${COUNTRY}`, gl: COUNTRY, ceid: `${COUNTRY}:en` };
  if (topic) qs.q = `${topic} when:2d`;
  const xml = String(await http({ url: topic ? 'https://news.google.com/rss/search' : 'https://news.google.com/rss', qs }));
  return [...xml.matchAll(/<item>([\s\S]*?)<\/item>/g)].slice(0, n).map((m) => {
    const source = tag(m[1], 'source'), title = tag(m[1], 'title');
    const t = source && title.endsWith(' - ' + source) ? title.slice(0, -(source.length + 3)) : title;
    return { title: t.replace(/[\s.]+$/, ''),
             source, link: tag(m[1], 'link'), date: tag(m[1], 'pubDate') };
  });
}
"""

BRIEFING = r"""
async function briefing() {
  const now = $now;
  const part = now.hour < 12 ? 'Good morning' : now.hour < 17 ? 'Good afternoon' : 'Good evening';
  const parts = [`${part}. It's ${now.toFormat('cccc d LLLL')}.`];
  if (HOME) {
    try { const w = await weather(HOME); if (w.ok) parts.push(w.say); } catch (e) { parts.push("I couldn't get the weather."); }
  }
  try {
    const items = await news('', 4);
    const end = (t) => /[.!?…]$/.test(t) ? t : t + '.';
    if (items.length) parts.push('Top headlines: ' + items.map((i) => end(i.title)).join(' '));
  } catch (e) { parts.push("I couldn't get the headlines."); }
  return parts.join(' ');
}
"""

SAFE_URL = r"""
// n8n's Code sandbox has no URL class, so web addresses are taken apart by hand
const hostOf = (u) => { const m = String(u).match(/^https?:\/\/(?:[^@\/?#]*@)?(\[[^\]]+\]|[^\/:?#]+)/i); return m ? m[1].toLowerCase() : ''; };
function badUrl(u) {
  u = String(u).trim();
  if (!/^https?:\/\//i.test(u)) return 'Only http and https web addresses can be watched.';
  if (/^https?:\/\/[^\/?#]*@/i.test(u)) return 'That is not a plain web address.';
  const h = hostOf(u).replace(/^\[|\]$/g, '');
  if (!h || !h.includes('.') && !h.includes(':')) return 'That is not a web address.';
  if (h === 'localhost' || /\.(localhost|local|internal|lan|home\.arpa)$/.test(h) || h.includes('docker') ||
      /^(127\.|10\.|0\.|169\.254\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(h) || /^\d+$/.test(h) ||
      h === '::1' || /^(fc|fd|fe80)/.test(h) || h.startsWith('::ffff:'))
    return 'Pages on this PC or the home network cannot be watched.';
  return '';
}
const pageText = (html) => String(html).replace(/<(script|style|noscript)[\s\S]*?<\/\1>/gi, ' ').replace(/<[^>]+>/g, ' ')
  .replace(/&nbsp;/g, ' ').replace(/&amp;/g, '&').replace(/\s+/g, ' ').trim().slice(0, 200000);
const hash = (s) => { let h = 5381; for (let i = 0; i < s.length; i++) h = ((h << 5) + h + s.charCodeAt(i)) | 0; return (h >>> 0).toString(16); };
"""

# when the JARVIS inbox can't be reached (JARVIS not running) and phone push is on, send it there instead
PHONE_FALLBACK = r"""
const PHONE_TOPIC = '__PHONE_TOPIC__'.trim();
if (!PHONE_TOPIC) return [];
const out = [];
const sent = $('__SOURCE__').all();          // the items that were meant for JARVIS, in the same order
for (let i = 0; i < $input.all().length; i++) {
  const text = String(((sent[i] || {}).json || {}).text || '').slice(0, 1000);
  if (!text) continue;
  await this.helpers.httpRequest({ method: 'POST', url: `https://ntfy.sh/${PHONE_TOPIC}`, body: text,
                                   headers: { Title: 'JARVIS', Tags: 'robot' }, timeout: 12000 });
  out.push({ json: { phoned: true } });
}
return out;
"""


def wrap(body: str) -> str:
    """Every webhook Code node answers with ok/say, even when something throws. error: true marks a
    failed data service (not a bad request), so JARVIS can try a web search instead."""
    return ("try {\n" + body.strip() + "\n} catch (e) {\n"
            "  const busy = /429/.test(String(e?.httpCode || e?.message));\n"
            "  return [{ json: { ok: false, error: true, say: busy ? 'That data service is busy, try again in a minute.'\n"
            "    : 'That didn\\'t work: ' + String(e.message || e).slice(0, 160) } }];\n}")


# ---------------------------------------------------------------- Google: Gmail and Calendar
# Every Google call goes through an HTTP Request node signed with the "JARVIS Google" OAuth credential;
# these Code nodes only build the request (into json.url / json.body) and word the answer.
# There is deliberately nothing here that sends email: drafts only.

GOOGLE = r"""
const GMAIL = 'https://gmail.googleapis.com/gmail/v1/users/me';
const CAL = 'https://www.googleapis.com/calendar/v3/calendars/primary/events';
const enc = encodeURIComponent;
const query = (o) => Object.entries(o).filter(([, v]) => v !== undefined && v !== '')
  .map(([k, v]) => `${enc(k)}=${enc(v)}`).join('&');
const name = (from) => { const s = String(from || '').trim(); const m = s.match(/^"?([^"<]+?)"?\s*<[^>]+>$/); return (m ? m[1] : s).slice(0, 60); };
const stop = (t) => /[.!?…]$/.test(String(t).trim()) ? String(t).trim() : String(t).trim() + '.';
const header = (msg, h) => (((msg.payload || {}).headers || []).find((x) => x.name.toLowerCase() === h.toLowerCase()) || {}).value || '';
function googleProblem(r) {
  const e = r && r.error;
  if (!e) return '';
  if (!e.status) return "I couldn't reach Google. If you haven't yet, connect the JARVIS Google sign-in in n8n (localhost:5678, Credentials).";
  if (e.status === 401) return 'The Google sign-in has expired or was removed. Open n8n at localhost:5678, Credentials, JARVIS Google, and click Connect my account again.';
  if (e.status === 429) return 'Google is busy, try again in a minute.';
  if (e.status === 403) return 'Google refused: ' + e.message;
  return `Google said (${e.status}): ${e.message}`;
}
function parseTime(s) {
  s = str(s).toLowerCase().replace(/(\d)\.(\d)/, '$1:$2').replace(/\./g, '').replace(/\s+/g, ' ')
    .replace(/ in the morning$/, ' am').replace(/ in the (afternoon|evening)$| at night$| tonight$/, ' pm');
  if (s === 'noon') return '12:00';
  if (s === 'midnight') return '00:00';
  const m = s.match(/^(\d{1,2})(?:[:h](\d{2}))?\s*(am|pm)?$/);
  if (!m) return null;
  let h = +m[1], mi = +(m[2] || 0);
  if (m[3] === 'pm' && h < 12) h += 12;
  if (m[3] === 'am' && h === 12) h = 0;
  return h > 23 || mi > 59 ? null : `${String(h).padStart(2, '0')}:${String(mi).padStart(2, '0')}`;
}
const MONTHS = ['jan','feb','mar','apr','may','jun','jul','aug','sep','oct','nov','dec'];
function parseDay(s, future) {
  s = str(s).toLowerCase().replace(/[,.]/g, ' ').replace(/\b(on|the|of)\b/g, ' ').replace(/(\d)(st|nd|rd|th)\b/g, '$1')
    .replace(/\s+/g, ' ').trim();
  const today = $now.startOf('day');
  if (!s || s === 'today' || s === 'tonight' || s === 'this evening') return today;
  if (s === 'tomorrow') return today.plus({ days: 1 });
  if (s === 'day after tomorrow') return today.plus({ days: 2 });
  if (s === 'yesterday') return today.minus({ days: 1 });
  let m = s.match(/^(next |this |coming )?(mon|tue|wed|thu|fri|sat|sun)[a-z]*$/);
  if (m) {
    let d = (['mon','tue','wed','thu','fri','sat','sun'].indexOf(m[2]) + 1 - today.weekday + 7) % 7;
    if (d === 0 && m[1] === 'next ') d = 7;
    return today.plus({ days: d });
  }
  let y, mo, day;
  if ((m = s.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/))) [y, mo, day] = [+m[1], +m[2], +m[3]];
  else if ((m = s.match(/^(\d{1,2})[\/-](\d{1,2})(?:[\/-](\d{2,4}))?$/))) {
    [day, mo, y] = [+m[1], +m[2], m[3] ? +m[3] : 0];      // day/month, as in India ...
    if (mo > 12 && day <= 12) [day, mo] = [mo, day];      // ... unless it can only be month/day (12/18)
  }
  else if ((m = s.match(/^(\d{1,2}) ([a-z]{3})[a-z]*(?: (\d{4}))?$/))) [day, mo, y] = [+m[1], MONTHS.indexOf(m[2]) + 1, m[3] ? +m[3] : 0];
  else if ((m = s.match(/^([a-z]{3})[a-z]* (\d{1,2})(?: (\d{4}))?$/))) [mo, day, y] = [MONTHS.indexOf(m[1]) + 1, +m[2], m[3] ? +m[3] : 0];
  else return null;
  if (y && y < 100) y += 2000;
  let d = DateTime.fromObject({ year: y || today.year, month: mo, day }, { zone: $now.zone });
  if (!d.isValid) return null;
  if (!y && future && d < today) d = d.plus({ years: 1 });
  return d;
}
const dayName = (d) => { const t = $now.startOf('day'); const n = Math.round(d.startOf('day').diff(t, 'days').days);
  return n === 0 ? 'today' : n === 1 ? 'tomorrow' : n === -1 ? 'yesterday' : n > 1 && n < 7 ? d.toFormat('cccc') : d.toFormat('cccc d LLLL'); };
const clockOf = (d) => d.toFormat('h:mm a');
function eventLine(e) {
  const title = String(e.summary || '(no title)').slice(0, 80);
  if (e.start && e.start.date && !e.start.dateTime) return `all day: ${title}`;
  return `${clockOf(DateTime.fromISO(e.start.dateTime, { zone: $now.zone }))} ${title}`;
}
"""

# after every Google request node (which returns the full response and never throws on 4xx/5xx):
# the body, or { error: { status, message } }. No status means no request was made: not signed in, or offline.
GOOGLE_RESULT = r"""
return $input.all().map((i) => {
  const r = i.json || {};
  if (r.statusCode === undefined) return { json: { error: { status: 0, message: 'no response' } } };
  if (r.statusCode >= 400) {
    const b = r.body || {}, m = (b.error && (b.error.message || b.error.status)) || b.error_description || b.error || r.statusMessage;
    return { json: { error: { status: r.statusCode, message: String(typeof m === 'string' ? m : JSON.stringify(m)).slice(0, 200) } } };
  }
  return { json: r.body && typeof r.body === 'object' ? r.body : { value: r.body } };
});
"""
