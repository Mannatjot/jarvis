"""JARVIS's own browser: Playwright driving the installed Chrome with a separate profile
(data/browser-profile), so your normal Chrome profile, logins and history are never touched.

Pages are handled through the DOM (element text, labels, links), not screen positions.
Every interactive element on a page gets a number (data-jarvis-id) when the page is read.

Downloads are cancelled unless one was approved through the download tool. Pages that
show a "prove you're human" check are reported, never solved.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import socket
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote_plus, unquote, urlparse

log = logging.getLogger(__name__)

_HUMAN_CHECK = re.compile(r"(?i)captcha|are you a robot|not a robot|verify you are human|confirm .{0,30}human|"
                          r"unusual traffic|bots use|security check to access|press and hold")
DOWNLOAD_EXT = {".exe", ".msi", ".zip", ".rar", ".7z", ".iso", ".apk", ".dmg", ".bat", ".cmd", ".ps1", ".scr",
                ".jar", ".torrent", ".tar", ".gz", ".img", ".vhd", ".appx", ".msix"}


@dataclass
class PageInfo:
    url: str
    title: str
    human_check: bool = False
    note: str = ""


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str


@dataclass
class Element:
    id: int
    tag: str
    kind: str                 # link, button, input, select, textarea, ...
    text: str
    href: str = ""
    submit: bool = False      # clicking it submits a form
    in_form: bool = False
    form_method: str = ""
    form_search: bool = False  # a GET search form: submitting only runs a search
    sensitive: bool = False   # password, card, one-time code ...
    download: bool = False


@dataclass
class PageText:
    info: PageInfo
    text: str
    truncated: bool = False


@dataclass
class Tab:
    index: int
    title: str
    url: str
    current: bool = False


def host_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def _private_ip(ip) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return not ip.is_global or ip.is_multicast       # home network, this PC, carrier NAT (Tailscale), multicast


def is_private_url(url: str, resolve: bool = True) -> bool:
    """localhost, this PC's services, the home network: never opened by the AI's request.

    Browsers read 127.1, 2130706433, 0x7f000001 and 0177.0.0.1 as 127.0.0.1, and a public name can point
    home (127.0.0.1.nip.io): addresses are parsed the way browsers do and names are looked up.
    The lookup can take seconds: from async code call it through asyncio.to_thread, or with resolve=False."""
    h = unquote(host_of(url)).lower().rstrip(".")
    if not h or h == "localhost" or h.endswith((".localhost", ".local", ".internal", ".lan", ".home.arpa")):
        return True
    h = h.strip("[]")
    try:
        return _private_ip(ipaddress.ip_address(h))
    except ValueError:
        pass
    if re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)(?:\.(?:0x[0-9a-f]+|[0-9]+)){0,3}", h):
        try:                                                    # numeric IPv4 in a browser's shorthand
            return _private_ip(ipaddress.IPv4Address(socket.inet_aton(h)))
        except OSError:
            return True                                         # a number no one can read: refuse it
    if not resolve:
        return False
    try:
        infos = socket.getaddrinfo(h, None)
    except (OSError, UnicodeError):
        return False                                            # no such name: nothing to reach
    return any(_private_ip(ipaddress.ip_address(i[4][0].split("%")[0])) for i in infos)


# Runs in the page. Numbers the visible interactive elements and describes them.
_SNAPSHOT_JS = r"""
(limit) => {
  const vis = el => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none';
  };
  const label = el => {
    const t = (el.labels && el.labels[0] && el.labels[0].innerText) || el.getAttribute('aria-label') ||
              el.placeholder || el.title || el.name || el.id || '';
    return t.trim();
  };
  const SENS = /pass(word)?|cvv|cvc|card.?(num|no)|credit|debit|otp|one.?time|pin\b|ssn|aadhaar|pan.?(card|no)|iban|routing|account.?(num|no)/i;
  const out = [];
  let i = 0;
  document.querySelectorAll('[data-jarvis-id]').forEach(e => e.removeAttribute('data-jarvis-id'));
  const els = document.querySelectorAll(
    'a[href], button, input:not([type=hidden]), select, textarea, [role=button], [role=link], [role=tab], [role=menuitem], [role=checkbox], summary');
  for (const el of els) {
    if (!vis(el)) continue;
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    let kind = tag === 'a' ? 'link' : tag === 'input' ? (['submit','button','reset','image'].includes(type) ? 'button' : (type || 'text') + ' box')
             : tag === 'textarea' ? 'text box' : tag === 'select' ? 'dropdown' : (el.getAttribute('role') || tag);
    let text = (tag === 'input' || tag === 'textarea' || tag === 'select') ? label(el)
             : (el.innerText || el.textContent || el.value || el.getAttribute('aria-label') || el.title || '').trim();
    if (tag === 'input' && ['submit','button'].includes(type)) text = el.value || label(el);
    text = text.replace(/\s+/g, ' ').slice(0, 80);
    if (!text && kind === 'link') continue;
    const form = el.form || el.closest('form');
    const method = form ? (form.getAttribute('method') || 'get').toLowerCase() : '';
    const searchish = form ? (form.getAttribute('role') === 'search' || /search/i.test(form.action || '') ||
       !!form.querySelector('input[type=search], input[name=q], input[name=query], input[name=search], input[name=s], input[name=k], input[name=p]')) : false;
    const submit = !!form && ((tag === 'button' && (!type || type === 'submit')) || (tag === 'input' && (type === 'submit' || type === 'image')));
    const ac = (el.getAttribute('autocomplete') || '').toLowerCase();
    const sensitive = type === 'password' || ac.startsWith('cc-') || ['one-time-code','current-password','new-password'].includes(ac)
                      || SENS.test([el.name, el.id, el.placeholder, label(el)].join(' '));
    const href = tag === 'a' ? el.href : '';
    i += 1;
    el.setAttribute('data-jarvis-id', String(i));
    out.push({id: i, tag, kind, text, href, submit, in_form: !!form, form_method: method,
              form_search: !!form && method === 'get' && searchish && !form.querySelector('input[type=password]'),
              sensitive, download: tag === 'a' && el.hasAttribute('download')});
    if (out.length >= limit) break;
  }
  return out;
}
"""

_MAIN_TEXT_JS = r"""
() => {
  const pick = document.querySelector('article') || document.querySelector('main') || document.querySelector('[role=main]') || document.body;
  const clone = pick.cloneNode(true);
  clone.querySelectorAll('script,style,noscript,svg,nav,footer,header,aside,form,iframe').forEach(e => e.remove());
  return (clone.innerText || '').replace(/\n{3,}/g, '\n\n').trim();
}
"""


class BrowserBackend:
    def __init__(self, profile_dir: Path, downloads_dir: Path, *, browser: str = "brave", executable: str = "",
                 headless: bool = False, nav_timeout: float = 25.0, block_private: bool = False):
        self.profile_dir, self.downloads_dir = profile_dir, downloads_dir
        self.browser, self.executable, self.headless = browser, executable, headless
        self.using = ""                      # which browser actually started
        self.nav_timeout_ms = int(nav_timeout * 1000)
        self._pw = None
        self._ctx = None
        self._page = None
        self._lock = asyncio.Lock()
        self._allow_download = False
        self.cancelled_downloads: list[str] = []
        # pages on this PC or the home network are never loaded, even when a site redirects there
        self.block_private = block_private
        self.blocked: list[str] = []

    # ------------------------------------------------------------ lifecycle

    async def _ensure(self):
        if self._ctx is not None:
            if self._page is None or self._page.is_closed():
                live = [p for p in self._ctx.pages if not p.is_closed()]
                self._page = live[-1] if live else await self._ctx.new_page()
            return self._page
        from playwright.async_api import async_playwright
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self._pw = await async_playwright().start()
        name, how = pick_browser(self.browser, self.executable)
        try:
            self._ctx = await self._pw.chromium.launch_persistent_context(
                str(self.profile_dir), headless=self.headless, accept_downloads=True,
                no_viewport=not self.headless, args=["--no-first-run", "--no-default-browser-check"], **how)
        except Exception:
            await self._pw.stop()
            self._pw = None
            raise
        self.using = name
        log.info("browser started: %s (%s)", name, how)
        self._ctx.set_default_navigation_timeout(self.nav_timeout_ms)
        self._ctx.set_default_timeout(10000)
        if self.block_private:
            await self._ctx.route("**/*", self._guard)
        self._ctx.on("page", self._on_page)
        for p in self._ctx.pages:
            self._watch(p)
        self._page = self._ctx.pages[0] if self._ctx.pages else await self._ctx.new_page()
        return self._page

    async def _guard(self, route) -> None:
        """Every page load (a link, a redirect, a script): refused if it would land on this PC or the home
        network; nor may a page's own requests (fetch, pictures, websockets) go there."""
        req = route.request
        if req.resource_type == "document":
            private = await asyncio.to_thread(is_private_url, req.url)
        else:                                  # fetch, pictures, websockets: by address, no lookup each time
            private = is_private_url(req.url, resolve=False)
        if private:
            self.blocked = [*self.blocked[-49:], req.url]
            log.info("blocked a page on this PC or the home network: %s", req.url)
            await route.abort("blockedbyclient")
            return
        await route.continue_()

    def _on_page(self, page) -> None:
        self._watch(page)
        self._page = page                    # a link opened a new tab: follow it

    def _watch(self, page) -> None:
        page.on("download", self._on_download)

    async def _on_download(self, download) -> None:
        if self._allow_download:
            return                           # the approved download tool handles it
        self.cancelled_downloads.append(download.url)
        log.info("cancelled an unapproved download: %s", download.url)
        try:
            await download.cancel()
        except Exception:
            pass

    async def close(self) -> None:
        try:
            if self._ctx is not None:
                await self._ctx.close()
        finally:
            self._ctx = self._page = None
            if self._pw is not None:
                await self._pw.stop()
                self._pw = None

    @property
    def started(self) -> bool:
        return self._ctx is not None

    @property
    def current_url(self) -> str:
        return self._page.url if self._page is not None and not self._page.is_closed() else ""

    # ------------------------------------------------------------ pages

    async def _info(self, page, note: str = "") -> PageInfo:
        title = await page.title()
        try:
            sample = await page.evaluate("() => (document.body && document.body.innerText || '').slice(0, 3000)")
        except Exception:
            sample = ""
        return PageInfo(page.url, title, bool(_HUMAN_CHECK.search(title) or _HUMAN_CHECK.search(sample)), note)

    async def _settle(self, page) -> None:
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=self.nav_timeout_ms)
            await page.wait_for_load_state("networkidle", timeout=2500)
        except Exception:
            pass                             # busy pages never go idle; what loaded is enough

    async def goto(self, url: str) -> PageInfo:
        async with self._lock:
            page = await self._ensure()
            await page.goto(url, wait_until="domcontentloaded")
            await self._settle(page)
            return await self._info(page)

    async def search(self, query: str, limit: int = 5) -> tuple[PageInfo, list[SearchResult]]:
        async with self._lock:
            page = await self._ensure()
            await page.goto(f"https://www.bing.com/search?q={quote_plus(query)}", wait_until="domcontentloaded")
            await self._settle(page)
            try:
                await page.wait_for_selector("li.b_algo h2", timeout=6000)
            except Exception:
                pass
            # textContent, not innerText: Brave leaves innerText empty for these headings
            rows = await page.eval_on_selector_all("li.b_algo", """(els, n) => els.slice(0, n).map(e => ({
                title: ((e.querySelector('h2') || {}).textContent || ''),
                url: (e.querySelector('h2 a') || {}).href || '',
                snippet: ((e.querySelector('.b_caption p, p') || {}).textContent || '').slice(0, 300)}))""", limit)
            clean = lambda s: re.sub(r"\s+", " ", s).strip()
            return await self._info(page), [SearchResult(clean(r["title"]), real_url(r["url"]), clean(r["snippet"]))
                                            for r in rows if r["url"]]

    async def wiki_hits(self, limit: int = 5) -> list[SearchResult]:
        """The results on a Wikipedia search page that is open now."""
        async with self._lock:
            page = await self._ensure()
            rows = await page.eval_on_selector_all(".mw-search-result", """(els, n) => els.slice(0, n).map(e => ({
                title: ((e.querySelector('.mw-search-result-heading a') || {}).textContent || ''),
                url: (e.querySelector('.mw-search-result-heading a') || {}).href || '',
                snippet: ((e.querySelector('.searchresult') || {}).textContent || '').slice(0, 300)}))""", limit)
            return [SearchResult(re.sub(r"\s+", " ", r["title"]).strip(), r["url"], re.sub(r"\s+", " ", r["snippet"]).strip())
                    for r in rows if r["url"]]

    async def read(self, max_chars: int) -> PageText:
        async with self._lock:
            page = await self._ensure()
            text = await page.evaluate(_MAIN_TEXT_JS)
            text = re.sub(r"[ \t ﻿]+", " ", text)
            text = re.sub(r"\s*\n\s*", "\n", text).strip()
            return PageText(await self._info(page), text[:max_chars], len(text) > max_chars)

    async def elements(self, limit: int = 60) -> list[Element]:
        async with self._lock:
            page = await self._ensure()
            return [Element(**e) for e in await page.evaluate(_SNAPSHOT_JS, limit)]

    async def find(self, target: str, kinds: tuple[str, ...] = ()) -> Element | None:
        """An element by its number or its visible text/label."""
        els = await self.elements(200)
        if kinds:
            els = [e for e in els if any(k in e.kind for k in kinds)]
        t = target.strip().lower().lstrip("#")
        if t.isdigit():
            return next((e for e in els if e.id == int(t)), None)
        t = re.sub(r"\s+(button|link|tab|box|field)$", "", t)
        for test in (lambda e: e.text.lower() == t, lambda e: e.text.lower().startswith(t),
                     lambda e: re.search(rf"\b{re.escape(t)}\b", e.text.lower()) is not None):
            hit = next((e for e in els if test(e)), None)
            if hit:
                return hit
        return None

    async def click(self, el: Element) -> PageInfo:
        async with self._lock:
            page = await self._ensure()
            before, url = len(self.cancelled_downloads), page.url
            await page.locator(f'[data-jarvis-id="{el.id}"]').first.click(timeout=8000)
            await self._settle(self._page)
            for _ in range(5):                   # a download starts without leaving the page, a moment later
                if len(self.cancelled_downloads) > before or self._page.url != url:
                    break
                await asyncio.sleep(0.1)
            note = "It tried to start a download, which I cancelled." if len(self.cancelled_downloads) > before else ""
            return await self._info(self._page, note)

    async def fill(self, el: Element, text: str, enter: bool) -> PageInfo:
        async with self._lock:
            page = await self._ensure()
            loc = page.locator(f'[data-jarvis-id="{el.id}"]').first
            if el.kind == "dropdown":
                await loc.select_option(label=text)
            else:
                await loc.fill(text, timeout=8000)
            if enter:
                await loc.press("Enter")
                await self._settle(self._page)
            return await self._info(self._page)

    async def download(self, el: Element) -> Path:
        async with self._lock:
            page = await self._ensure()
            self._allow_download = True
            try:
                async with page.expect_download(timeout=60000) as info:
                    await page.locator(f'[data-jarvis-id="{el.id}"]').first.click(timeout=8000)
                d = await info.value
                self.downloads_dir.mkdir(parents=True, exist_ok=True)
                target = unique_path(self.downloads_dir / safe_name(d.suggested_filename))
                await d.save_as(target)
                return target
            finally:
                self._allow_download = False

    async def back(self) -> PageInfo:
        async with self._lock:
            page = await self._ensure()
            await page.go_back(wait_until="domcontentloaded")
            await self._settle(page)
            return await self._info(page)

    async def tabs(self) -> list[Tab]:
        async with self._lock:
            await self._ensure()
            live = [p for p in self._ctx.pages if not p.is_closed()]
            return [Tab(i + 1, (await p.title())[:60], p.url, p is self._page) for i, p in enumerate(live)]

    async def switch_tab(self, index: int) -> PageInfo | None:
        async with self._lock:
            await self._ensure()
            live = [p for p in self._ctx.pages if not p.is_closed()]
            if not 1 <= index <= len(live):
                return None
            self._page = live[index - 1]
            await self._page.bring_to_front()
            return await self._info(self._page)

    async def close_tab(self, index: int | None) -> bool:
        async with self._lock:
            await self._ensure()
            live = [p for p in self._ctx.pages if not p.is_closed()]
            page = self._page if index is None else (live[index - 1] if 1 <= index <= len(live) else None)
            if page is None:
                return False
            if len(live) == 1:
                await page.goto("about:blank")   # keep the window; an empty tab instead
            else:
                await page.close()
                self._page = None
            return True


_BROWSER_PATHS = {
    "brave": [r"%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe",
              r"%ProgramFiles(x86)%\BraveSoftware\Brave-Browser\Application\brave.exe",
              r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"],
    "chrome": [r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
               r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
               r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"],
    "edge": [r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
             r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"],
}


def find_browser(name: str) -> str | None:
    import os
    for p in _BROWSER_PATHS.get(name, []):
        full = os.path.expandvars(p)
        if "%" not in full and Path(full).exists():
            return full
    return None


def pick_browser(name: str, executable: str = "") -> tuple[str, dict]:
    """Which browser to launch, as Playwright arguments. Brave is driven through its exe
    (it is Chromium inside); Chrome and Edge through Playwright's channels. Falls back to
    Chrome, then Edge, then Playwright's own Chromium."""
    import os
    if executable:
        return name, {"executable_path": executable}
    order = [name] + [n for n in ("chrome", "edge") if n != name]
    for n in order:
        if n == "chromium":
            break
        exe = find_browser(n)
        if exe:
            if n != name:
                log.warning("%s not found; using %s instead", name, n)
            return n, ({"executable_path": exe} if n == "brave" else {"channel": "msedge" if n == "edge" else n})
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path(__file__).resolve().parents[1] / ".runtime" / "playwright"))
    return "chromium", {}


def real_url(url: str) -> str:
    """Bing result links go through bing.com/ck/a?...&u=a1<base64>; return the real address."""
    import base64
    from urllib.parse import parse_qs
    p = urlparse(url)
    if p.netloc.endswith("bing.com") and p.path.startswith("/ck/"):
        u = parse_qs(p.query).get("u", [""])[0]
        if u.startswith("a1"):
            try:
                b = u[2:]
                return base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)).decode("utf-8", "replace")
            except Exception:
                pass
    return url


def is_download(el: Element) -> bool:
    """A link that plainly downloads a file: a download attribute or a file-type ending."""
    return el.download or (bool(el.href) and Path(urlparse(el.href).path).suffix.lower() in DOWNLOAD_EXT)


def safe_name(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "download"
    return name[:150]


def unique_path(p: Path) -> Path:
    """Never overwrite: 'file.zip' -> 'file (2).zip' if it exists."""
    if not p.exists():
        return p
    for n in range(2, 1000):
        q = p.with_name(f"{p.stem} ({n}){p.suffix}")
        if not q.exists():
            return q
    raise FileExistsError(p)
