#!/usr/bin/env python3
"""
Jameda Scraper (profiles + reviews) — batch loop from URL list file

Main fixes:
- robust page readiness detection
- debug screenshot/html on failed pages
- async-safe sleeps only
- protected CSV writes
- clearer logging
- safer defaults for Jameda
"""

import argparse
import asyncio
import hashlib
import os
import random
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse, urlunparse

import pandas as pd
from bs4 import BeautifulSoup
from playwright.async_api import (
    async_playwright,
    Browser,
    BrowserContext,
    Page,
    Route,
    TimeoutError as PlaywrightTimeoutError,
)

# =============================================================================
# CONFIG
# =============================================================================

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:123.0) Gecko/20100101 Firefox/123.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.1 Safari/605.1.15",
]

DEFAULT_URLS_FILE = "urls_final.txt"
DEFAULT_BATCH_SIZE = 2
DEFAULT_OUTDIR = "jameda_data_fast_fixed"
DEFAULT_CONCURRENCY = 1

NAV_TIMEOUT_MS = 90_000
CLICK_TIMEOUT_MS = 15_000

MIN_DELAY = 6.0
MAX_DELAY = 14.0

DATE_RE = re.compile(r"(\d{1,2})\.\s+([A-Za-zÄÖÜäöüß]+)\.?\s+(\d{4})")
GERMAN_MONTHS = {
    "januar": "01",
    "februar": "02",
    "märz": "03",
    "maerz": "03",
    "april": "04",
    "mai": "05",
    "juni": "06",
    "juli": "07",
    "august": "08",
    "september": "09",
    "oktober": "10",
    "november": "11",
    "dezember": "12",
    "jan": "01",
    "feb": "02",
    "mär": "03",
    "mae": "03",
    "mrz": "03",
    "apr": "04",
    "jun": "06",
    "jul": "07",
    "aug": "08",
    "sep": "09",
    "okt": "10",
    "nov": "11",
    "dez": "12",
}

SKIP_LINES = [
    "erfahrungsberichte",
    "bewertungen",
    "bewerten",
    "filter",
    "arten der",
    "telefonnummer",
    "problem melden",
    "termin verifiziert",
    "verifizierung",
    "telefonnummer verifiziert",
    "nützlich",
    "nicht nützlich",
    "mehr erfahren",
    "überprüfen",
    "echtheit",
    "patient:innen",
    "sms-code",
    "vertrauenswürdigkeit",
    "wir überprüfen",
    "stammen",
    "kontakt mit dem arzt",
    "gebucht haben",
    "bestätigt",
    "verifizierungsstufen",
    "hinzugefügt",
    "zurücksetzen",
    "akzeptieren",
    "cookie",
    "datenschutz",
    "jetzt anmelden",
    "kommentieren sie",
    "sie sind bereits mit einem anderen account",
]

_DE_ADDR = re.compile(
    r"(?P<street>.+?)(?:,\s*|\s+)(?P<plz>\d{5})\s+(?P<city>[A-Za-zÄÖÜäöüß\-\s]+)$"
)

REV_DATE_LOCATOR = r'text=/\b\d{1,2}\.\s+[A-Za-zÄÖÜäöüß]+\.?\s+\d{4}\b/'
ERR_LOCATOR = r'text=/Es ist ein Fehler aufgetreten/i'


# =============================================================================
# HELPERS
# =============================================================================

def clean_text(s: str) -> str:
    s = (s or "").replace("\u00ad", "")
    return re.sub(r"\s+", " ", s).strip()


def stable_hash(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:24]


def canonicalize_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    p = urlparse(url)
    p = p._replace(fragment="", query="")
    return urlunparse(p)


def is_jameda(url: str) -> bool:
    try:
        return urlparse(url).netloc.lower().endswith("jameda.de")
    except Exception:
        return False


def jitter() -> float:
    return random.uniform(MIN_DELAY, MAX_DELAY)


def get_random_ua() -> str:
    return random.choice(USER_AGENTS)


def make_soup(html: str) -> BeautifulSoup:
    try:
        return BeautifulSoup(html, "lxml")
    except Exception:
        return BeautifulSoup(html, "html.parser")


def append_rows_csv(path: str, rows: List[Dict[str, Any]]) -> None:
    if not rows:
        return
    df = pd.DataFrame(rows)
    header = not os.path.exists(path)
    df.to_csv(path, mode="a", header=header, index=False, encoding="utf-8-sig")


def load_done_urls(doctors_csv: str) -> set:
    if not os.path.exists(doctors_csv):
        return set()
    try:
        df = pd.read_csv(doctors_csv, usecols=["url", "scrape_status"])
        df = df[df["scrape_status"].astype(str).str.lower().isin({"ok", "partial"})]
        return set(df["url"].dropna().astype(str).map(canonicalize_url))
    except Exception:
        try:
            df = pd.read_csv(doctors_csv, usecols=["url"])
            return set(df["url"].dropna().astype(str).map(canonicalize_url))
        except Exception:
            return set()


def load_urls_from_csv(csv_path: str, url_col: str) -> List[str]:
    encodings = ["utf-16", "utf-8-sig", "utf-8", "latin-1", "cp1252"]
    df = None
    for enc in encodings:
        try:
            df = pd.read_csv(csv_path, encoding=enc)
            break
        except Exception:
            continue
    if df is None:
        raise ValueError(f"Could not read CSV: {csv_path}")
    if url_col not in df.columns:
        raise ValueError(f"Missing url column '{url_col}'")

    urls = []
    seen = set()
    for v in df[url_col].astype(str).tolist():
        u = canonicalize_url(v)
        if not u or u.lower() in {"nan", "none"}:
            continue
        if not is_jameda(u):
            continue
        if u in seen:
            continue
        seen.add(u)
        urls.append(u)
    return urls


def load_urls_from_txt(txt_path: str) -> List[str]:
    urls: List[str] = []
    seen = set()
    with open(txt_path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            u = canonicalize_url(line)
            if not u or u.lower() in {"nan", "none"}:
                continue
            if not is_jameda(u):
                continue
            if u in seen:
                continue
            seen.add(u)
            urls.append(u)
    return urls


def load_scraped_urls(csv_path: str) -> set:
    if not os.path.exists(csv_path):
        return set()
    encodings = ["utf-16", "utf-8-sig", "utf-8", "latin-1", "cp1252"]
    df = None
    for enc in encodings:
        try:
            df = pd.read_csv(csv_path, encoding=enc)
            break
        except Exception:
            continue
    if df is None or "url" not in df.columns:
        return set()
    return set(df["url"].dropna().astype(str).map(canonicalize_url))


# =============================================================================
# HTML PARSING
# =============================================================================

def extract_section_after_heading(
    soup: BeautifulSoup, variants: List[str], max_chars: int = 12000
) -> str:
    vset = {clean_text(v).lower() for v in variants}
    hs = []
    for h in soup.find_all(re.compile(r"^h[2-6]$")):
        if clean_text(h.get_text(" ", strip=True)).lower() in vset:
            hs.append(h)
    if not hs:
        return ""
    h = hs[-1]
    level = int(h.name[1])
    parts: List[str] = []
    for el in h.next_elements:
        if el == h:
            continue
        if getattr(el, "name", None) and re.match(r"^h[2-6]$", el.name or ""):
            if int(el.name[1]) <= level:
                break
        if getattr(el, "name", None) in {"script", "style", "noscript"}:
            continue
        if getattr(el, "get_text", None):
            t = clean_text(el.get_text(" ", strip=True))
            if not t:
                continue
            tl = t.lower()
            if tl in {"mehr über uns", "mehr über mich", "mehr anzeigen", "mehr lesen"}:
                continue
            parts.append(t)
        if sum(len(p) for p in parts) >= max_chars:
            break
    return clean_text(" ".join(parts))[:max_chars]


def parse_profile_static(html: str) -> Dict[str, Any]:
    soup = make_soup(html)
    h1 = soup.select_one("h1")
    name = clean_text(h1.get_text(" ", strip=True)) if h1 else ""

    specialty = ""
    for sel in [
        '[data-test="specialties"] li',
        ".doctor-specialties li",
        ".c-profile__specialties li",
    ]:
        li = soup.select_one(sel)
        if li:
            specialty = clean_text(li.get_text(" ", strip=True))
            if specialty:
                break

    about_me = extract_section_after_heading(soup, ["Über mich", "Ueber mich"])
    about_us = extract_section_after_heading(
        soup,
        ["Über uns", "Ueber uns", "Über die Praxis", "Meine Praxis und mein Team"],
    )
    services = extract_section_after_heading(soup, ["Leistungen", "Leistungen & Kosten"])

    return {
        "name": name,
        "specialty": specialty,
        "about_me": about_me,
        "about_us": about_us,
        "services_details": services,
        "soup": soup,
    }


def parse_reviews_from_html(html: str) -> List[Dict[str, Any]]:
    soup = make_soup(html)

    ratings: List[float] = []
    for el in soup.find_all(attrs={"data-score": True}):
        try:
            ratings.append(float(str(el.get("data-score")).replace(",", ".")))
        except Exception:
            pass

    text = soup.get_text(separator="\n", strip=True)
    if not text:
        return []

    matches = list(DATE_RE.finditer(text))
    if not matches:
        return []

    out: List[Dict[str, Any]] = []
    for i, dm in enumerate(matches):
        day = int(dm.group(1))
        mon = dm.group(2).lower().strip()
        year = int(dm.group(3))
        mon_num = GERMAN_MONTHS.get(mon) or GERMAN_MONTHS.get(
            mon.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
        )
        if not mon_num:
            continue

        iso_date = f"{year:04d}-{mon_num}-{day:02d}"

        body_start = 0 if i == 0 else matches[i - 1].end()
        body = text[body_start:dm.start()][-6000:]
        meta = text[dm.end():(matches[i + 1].start() if i < len(matches) - 1 else len(text))]

        lines = [l.strip() for l in body.split("\n") if l.strip()]
        cleaned = []
        for line in lines:
            ll = line.lower()
            if any(s in ll for s in SKIP_LINES):
                continue
            if line in {"×", "•", "-", "–", "* * *"}:
                continue
            cleaned.append(line)

        review_text = clean_text(" ".join(cleaned))
        if len(review_text) < 20:
            continue

        meta_lines = [l.strip() for l in meta.split("\n") if l.strip()]
        meta_keep = []
        for ml in meta_lines[:10]:
            mll = ml.lower()
            if any(s in mll for s in SKIP_LINES):
                continue
            if ml in {"×", "•", "-", "–", "* * *"}:
                continue
            meta_keep.append(ml.replace("•", "").strip())

        reviewer_meta = " | ".join(meta_keep[:4]) if meta_keep else ""
        rating = ratings[i] if i < len(ratings) else None

        out.append(
            {
                "review_date": iso_date,
                "review_rating": rating,
                "review_text": review_text,
                "reviewer_meta": reviewer_meta,
            }
        )

    dedup = {}
    for r in out:
        k = (r["review_date"], (r["review_text"] or "")[:240])
        if k not in dedup:
            dedup[k] = r
    return list(dedup.values())


# =============================================================================
# PLAYWRIGHT UTILITIES
# =============================================================================

async def goto(page: Page, url: str) -> None:
    await page.goto(url, wait_until="load", timeout=NAV_TIMEOUT_MS)
    await page.wait_for_timeout(random.randint(1200, 2500))


async def _click_first_by_role(page: Page, role: str, name_re: re.Pattern) -> bool:
    try:
        loc = page.get_by_role(role, name=name_re)
        if await loc.count() > 0:
            await loc.first.click(timeout=CLICK_TIMEOUT_MS)
            return True
    except Exception:
        return False
    return False


async def dismiss_popups(page: Page) -> None:
    for _ in range(5):
        clicked = False

        for pat in [
            re.compile(r"(alle\s+akzeptieren|akzeptieren|zustimmen|einverstanden)", re.I),
            re.compile(r"(accept\s+all|accept|agree|consent)", re.I),
        ]:
            if await _click_first_by_role(page, "button", pat):
                clicked = True
                await page.wait_for_timeout(300)

        if await _click_first_by_role(page, "button", re.compile(r"^verstanden$", re.I)):
            clicked = True
            await page.wait_for_timeout(300)

        for pat in [
            re.compile(r"^(ok|okay)$", re.I),
            re.compile(r"(schließen|schliessen|close)", re.I),
        ]:
            if await _click_first_by_role(page, "button", pat):
                clicked = True
                await page.wait_for_timeout(300)

        try:
            await page.evaluate(
                """
                () => {
                  const sels = [
                    '#onetrust-consent-sdk','.onetrust-pc-dark-filter',
                    '#onetrust-button-group-parent','.ot-sdk-container','.ot-fade-in'
                  ];
                  sels.forEach(sel => document.querySelectorAll(sel).forEach(el => {
                    try { el.style.display='none'; el.remove(); } catch(e) {}
                  }));
                }
                """
            )
        except Exception:
            pass

        if not clicked:
            break


async def page_looks_blocked(page: Page) -> bool:
    try:
        title = (await page.title()).lower()
    except Exception:
        title = ""

    try:
        body = (await page.locator("body").inner_text(timeout=4000)).lower()
    except Exception:
        return True

    blocked_signals = [
        "zu viele anfragen",
        "ungewöhnlicher verkehr",
        "access denied",
        "forbidden",
        "captcha",
        "robot",
        "temporarily unavailable",
        "bitte versuchen sie es später erneut",
        "verify you are human",
        "cloudflare",
    ]

    combined = f"{title}\n{body}"
    return any(s in combined for s in blocked_signals)


async def wait_profile_ready(page: Page, url: str, outdir: str) -> None:
    candidate_selectors = [
        "h1",
        "main",
        '[data-test="profile-header"]',
        '[class*="profile"]',
        '[class*="doctor"]',
        "article",
    ]

    for sel in candidate_selectors:
        try:
            loc = page.locator(sel).first
            await loc.wait_for(state="attached", timeout=5000)
            return
        except Exception:
            pass

    try:
        body_text = await page.locator("body").inner_text(timeout=4000)
        body_text_l = (body_text or "").lower()
        signals = [
            "bewertungen",
            "über mich",
            "leistungen",
            "sprechzeiten",
            "adresse",
            "telefonnummer",
            "facharzt",
            "orthopäde",
            "hausarzt",
            "frauenarzt",
        ]
        if any(s in body_text_l for s in signals):
            return
    except Exception:
        pass

    safe_name = stable_hash(url)
    debug_dir = os.path.join(outdir, "_debug")
    os.makedirs(debug_dir, exist_ok=True)

    try:
        await page.screenshot(path=os.path.join(debug_dir, f"{safe_name}.png"), full_page=True)
    except Exception:
        pass

    try:
        html = await page.content()
        with open(os.path.join(debug_dir, f"{safe_name}.html"), "w", encoding="utf-8") as f:
            f.write(html)
    except Exception:
        pass

    try:
        title = await page.title()
    except Exception:
        title = ""

    raise RuntimeError(f"Profile content not detected. Title={title!r} URL={url}")


async def open_reviews_tab(page: Page) -> None:
    await dismiss_popups(page)

    for _ in range(3):
        try:
            tab = page.locator('a:has-text("Bewertungen")').first
            if await tab.count() > 0:
                await tab.click(timeout=CLICK_TIMEOUT_MS, force=True)
                await page.wait_for_timeout(random.randint(400, 900))
                await dismiss_popups(page)
                return
        except Exception:
            pass
        await page.wait_for_timeout(random.randint(200, 500))


async def get_total_reviews_expected(page: Page) -> int:
    await dismiss_popups(page)

    try:
        txt = await page.locator('a:has-text("Bewertungen")').first.inner_text(timeout=2500)
        m = re.search(r"\((\d+)\)", txt or "")
        if m:
            return int(m.group(1))
    except Exception:
        pass

    try:
        body_txt = await page.locator("body").inner_text(timeout=4000)
        m = re.search(r"\b(\d+)\s+Bewertungen\b", body_txt or "", re.I)
        if m:
            return int(m.group(1))
    except Exception:
        pass

    return 0


async def click_mehr_lesen(page: Page, max_clicks: int) -> None:
    for _ in range(max_clicks):
        await dismiss_popups(page)
        try:
            btn = page.locator(
                'button:has-text("Mehr lesen"), a:has-text("Mehr lesen"), '
                'button:has-text("mehr lesen"), a:has-text("mehr lesen")'
            )
            if await btn.count() == 0:
                break

            await btn.first.scroll_into_view_if_needed(timeout=2500)
            await page.wait_for_timeout(random.randint(150, 350))
            await btn.first.click(timeout=CLICK_TIMEOUT_MS, force=True)
            await page.wait_for_timeout(random.randint(250, 650))
        except Exception:
            break


async def click_load_more_reviews(page: Page, max_clicks: int, expected_total: int) -> int:
    async def count_reviews() -> int:
        try:
            return await page.locator(REV_DATE_LOCATOR).count()
        except Exception:
            return 0

    last_count = await count_reviews()
    stagnant_rounds = 0

    for _ in range(max_clicks):
        if expected_total and last_count >= expected_total:
            break

        prev_height = await page.evaluate("document.body.scrollHeight")
        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        await page.wait_for_timeout(random.randint(700, 1400))

        clicked = await page.evaluate(
            """
            () => {
                const real = document.querySelector('[data-id="load-more-opinions"]');
                if (real) { real.click(); return true; }

                const cands = Array.from(document.querySelectorAll('button, a, div[role="button"]'));
                for (const el of cands.reverse()) {
                    const t = (el.innerText || '').toLowerCase();
                    if (t.includes('mehr anzeigen') && !t.includes('stellungnahmen')) {
                        el.click();
                        return true;
                    }
                }
                return false;
            }
            """
        )

        if clicked:
            try:
                await page.wait_for_response(
                    lambda r: "opinions" in r.url.lower() and r.status == 200,
                    timeout=6000,
                )
            except Exception:
                pass

        await page.wait_for_timeout(random.randint(500, 1200))

        new_height = await page.evaluate("document.body.scrollHeight")
        current_count = await count_reviews()

        if current_count > last_count:
            last_count = current_count
            stagnant_rounds = 0
        else:
            stagnant_rounds += 1

        if stagnant_rounds >= 3 and new_height == prev_height:
            break

    return last_count


async def extract_addresses(page: Page) -> List[Dict[str, str]]:
    await dismiss_popups(page)

    blocks = await page.evaluate(
        r"""
        () => {
            const sels = [
              'address',
              '[data-test*="adress"]','[data-test*="address"]',
              '[class*="address"]','[id*="address"]',
              '.c-address','.profile-address'
            ];
            const out = [];
            const seen = new Set();

            function pickLinks(root){
              let phone = '', website = '';
              for (const a of root.querySelectorAll('a[href]')) {
                const href = (a.getAttribute('href') || '').trim();
                if (href.startsWith('tel:') && !phone) phone = href.replace('tel:', '').trim();
                if ((href.startsWith('http://') || href.startsWith('https://')) && !website) {
                  if (!href.toLowerCase().includes('jameda.de')) website = href;
                }
              }
              return {phone, website};
            }

            for (const sel of sels) {
              for (const el of document.querySelectorAll(sel)) {
                const txt = (el.innerText || '').trim();
                if (!txt || txt.length < 12) continue;
                const key = txt.slice(0, 200);
                if (seen.has(key)) continue;
                seen.add(key);
                const links = pickLinks(el);
                out.push({txt, phone: links.phone, website: links.website});
                if (out.length >= 8) return out;
              }
            }
            return out;
        }
        """
    )

    def parse_address_lines(lines: List[str]) -> Tuple[str, str, str]:
        for raw in lines:
            line = clean_text(raw)
            m = _DE_ADDR.match(line)
            if m:
                street = m.group("street").strip().rstrip(",")
                plz = m.group("plz").strip()
                city = clean_text(m.group("city"))
                return street, plz, city
        return "", "", ""

    out = []
    for b in blocks or []:
        txt = (b.get("txt") or "").strip()
        lines = [l for l in txt.split("\n") if l.strip()]
        street, plz, city = parse_address_lines(lines)

        if not street:
            for line in lines:
                if re.search(r"\d", line) and any(ch.isalpha() for ch in line) and len(line) <= 140:
                    if "tel" in line.lower():
                        continue
                    street = clean_text(line).rstrip(",")
                    break

        if street or (b.get("phone") or "").strip():
            out.append(
                {
                    "street": street,
                    "zip": plz,
                    "city": city,
                    "phone": (b.get("phone") or "").strip(),
                    "website": (b.get("website") or "").strip(),
                }
            )

    out.sort(key=lambda a: 0 if (a["street"] and a["zip"] and a["city"]) else 1)
    return out


# =============================================================================
# SCRAPING
# =============================================================================

async def _scrape_one_attempt(
    browser: Browser,
    url: str,
    max_more: int,
    max_mehr_lesen: int,
    outdir: str,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], int, int]:
    url = canonicalize_url(url)
    provider_id = stable_hash(url)
    ua = get_random_ua()

    context_opts = {
        "user_agent": ua,
        "viewport": {"width": 1400, "height": 900},
        "locale": "de-DE",
        "service_workers": "block",
    }

    context: BrowserContext = await browser.new_context(**context_opts)
    await context.set_extra_http_headers({
        "Accept-Language": "de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7",
        "Upgrade-Insecure-Requests": "1",
    })

    async def route_handler(route: Route) -> None:
        try:
            rt = route.request.resource_type
            if rt in {"image", "media", "font"}:
                await route.abort()
            else:
                await route.continue_()
        except Exception:
            try:
                await route.continue_()
            except Exception:
                pass

    await context.route("**/*", route_handler)
    page = await context.new_page()

    try:
        await goto(page, url)
        await dismiss_popups(page)
        await page.wait_for_timeout(random.randint(800, 1800))

        if await page_looks_blocked(page):
            raise RuntimeError("Blocked page detected immediately after navigation")

        await wait_profile_ready(page, url, outdir)
        await dismiss_popups(page)
        await page.wait_for_timeout(random.randint(500, 1200))

        html = await page.content()
        parsed = parse_profile_static(html)

        try:
            addrs = await extract_addresses(page)
        except Exception:
            addrs = []

        await open_reviews_tab(page)

        if await page_looks_blocked(page):
            raise RuntimeError("Blocked page detected after opening reviews tab")

        expected_total = await get_total_reviews_expected(page)
        loaded_final = await click_load_more_reviews(page, max_more, expected_total)
        await click_mehr_lesen(page, max_mehr_lesen)

        html2 = await page.content()
        reviews = parse_reviews_from_html(html2)

        primary = {"street": "", "zip": "", "city": ""}
        if addrs:
            primary = addrs[0]

        scrape_status = "ok"
        if expected_total > 0 and len(reviews) == 0:
            scrape_status = "partial"

        doc_row = {
            "provider_id": provider_id,
            "name": parsed["name"],
            "specialty": parsed["specialty"],
            "is_health_center": ("/gesundheitseinrichtungen/" in url),
            "about_me": (parsed["about_me"] or "")[:2000],
            "about_us": (parsed["about_us"] or "")[:12000],
            "services_details": (parsed["services_details"] or "")[:12000],
            "num_addresses": len(addrs),
            "primary_street": primary.get("street", ""),
            "primary_zip_code": primary.get("zip", ""),
            "primary_city": primary.get("city", ""),
            "expected_reviews": expected_total,
            "loaded_reviews_dom": loaded_final,
            "num_reviews_extracted": len(reviews),
            "scrape_status": scrape_status,
            "url": url,
            "scraped_at": datetime.now().isoformat(),
        }

        review_rows = [
            {
                "provider_id": provider_id,
                "review_date": r.get("review_date"),
                "review_rating": r.get("review_rating"),
                "review_text": r.get("review_text"),
                "reviewer_meta": r.get("reviewer_meta"),
            }
            for r in reviews
        ]

        return doc_row, review_rows, expected_total, loaded_final

    finally:
        try:
            await page.close()
        except Exception:
            pass
        try:
            await context.close()
        except Exception:
            pass


async def scrape_one(
    browser: Browser,
    url: str,
    max_more: int,
    max_mehr_lesen: int,
    outdir: str,
) -> Optional[Tuple[Dict[str, Any], List[Dict[str, Any]]]]:
    url = canonicalize_url(url)
    if not url or not is_jameda(url):
        return None

    backoff = 1.5

    for attempt in range(3):
        try:
            doc_row, review_rows, expected_total, loaded_final = await _scrape_one_attempt(
                browser, url, max_more, max_mehr_lesen, outdir
            )

            if expected_total and loaded_final < expected_total:
                doc_row2, review_rows2, _, loaded_final2 = await _scrape_one_attempt(
                    browser, url, max_more, max_mehr_lesen, outdir
                )
                if loaded_final2 > loaded_final:
                    return doc_row2, review_rows2

            return doc_row, review_rows

        except Exception as e:
            msg = str(e).lower()
            retryable = any(
                x in msg
                for x in [
                    "429",
                    "rate",
                    "timeout",
                    "blocked",
                    "captcha",
                    "access denied",
                    "forbidden",
                    "navigation",
                    "profile content not detected",
                ]
            )
            if retryable:
                wait_time = backoff * random.uniform(5, 12)
                print(f"[RETRY] {url} | attempt {attempt + 1}/3 | wait {wait_time:.1f}s | {repr(e)}")
                await asyncio.sleep(wait_time)
                backoff *= 2
                continue

            print(f"[FAIL-NONRETRY] {url} | {repr(e)}")
            raise

    return None


# =============================================================================
# OUTPUT
# =============================================================================

def rebuild_joined(outdir: str, write_xlsx: bool) -> None:
    doctors_csv = os.path.join(outdir, "doctors.csv")
    reviews_csv = os.path.join(outdir, "reviews.csv")

    if not os.path.exists(doctors_csv):
        return

    doctors_df = pd.read_csv(doctors_csv)

    if os.path.exists(reviews_csv):
        reviews_df = pd.read_csv(reviews_csv)
    else:
        reviews_df = pd.DataFrame(
            columns=["provider_id", "review_date", "review_rating", "review_text", "reviewer_meta"]
        )

    joined_df = doctors_df.merge(reviews_df, on="provider_id", how="left")

    joined_df.to_csv(
        os.path.join(outdir, "doctors_reviews_joined.csv"),
        index=False,
        encoding="utf-8-sig",
    )

    if write_xlsx:
        doctors_df.to_excel(os.path.join(outdir, "doctors.xlsx"), index=False)
        reviews_df.to_excel(os.path.join(outdir, "reviews.xlsx"), index=False)
        joined_df.to_excel(os.path.join(outdir, "doctors_reviews_joined.xlsx"), index=False)


# =============================================================================
# BATCH RUNNER
# =============================================================================

async def run_single_batch(
    args: argparse.Namespace,
    urls: List[str],
    batch_num: int,
) -> int:
    doctors_csv = os.path.join(args.outdir, "doctors.csv")
    reviews_csv = os.path.join(args.outdir, "reviews.csv")

    sem = asyncio.Semaphore(args.concurrency)
    write_lock = asyncio.Lock()
    completed_count = 0

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=args.headless,
            slow_mo=150,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
        )

        try:
            async def worker(u: str):
                nonlocal completed_count

                async with sem:
                    try:
                        print(f"[START] {u}")

                        res = await scrape_one(
                            browser=browser,
                            url=u,
                            max_more=args.max_more,
                            max_mehr_lesen=args.max_mehr_lesen,
                            outdir=args.outdir,
                        )

                        if not res:
                            print(f"[SKIP] No result returned: {u}")
                            return

                        doc_row, review_rows = res

                        async with write_lock:
                            append_rows_csv(doctors_csv, [doc_row])
                            append_rows_csv(reviews_csv, review_rows)

                        completed_count += 1
                        print(
                            f"[OK] {u} | extracted_reviews={len(review_rows)} "
                            f"| status={doc_row.get('scrape_status')}"
                        )

                    except PlaywrightTimeoutError as e:
                        print(f"[TIMEOUT] {u} | {repr(e)}")
                    except Exception as e:
                        print(f"[ERROR] {u} | {repr(e)}")
                    finally:
                        await asyncio.sleep(jitter())

            tasks = [asyncio.create_task(worker(u)) for u in urls]
            await asyncio.gather(*tasks)

        finally:
            try:
                await browser.close()
            except Exception:
                pass

    return completed_count


async def run(args: argparse.Namespace) -> None:
    os.makedirs(args.outdir, exist_ok=True)

    doctors_csv = os.path.join(args.outdir, "doctors.csv")

    if args.urls:
        source_urls = list(args.urls)
    elif args.csv:
        source_urls = load_urls_from_csv(args.csv, args.url_col)
        if args.limit:
            source_urls = source_urls[: args.limit]
    else:
        source_urls = load_urls_from_txt(args.urls_file)

    source_urls = [canonicalize_url(u) for u in source_urls if canonicalize_url(u)]
    scraped_urls = load_scraped_urls(doctors_csv)
    source_urls = [u for u in source_urls if u not in scraped_urls]

    print("=" * 80)
    print("Jameda Scraper - Continuous Batch-Loop (Runs Until All URLs Processed)")
    print("=" * 80)
    print(f"Source URLs: {len(source_urls)}")
    print(f"Batch size: {args.batch_size}")
    print(f"CONCURRENCY: {args.concurrency}")
    print(f"OUTDIR: {args.outdir}")
    print(f"UA ROTATION: Enabled ({len(USER_AGENTS)} agents)")
    print("=" * 80)
    print()

    batch_num = 0

    while True:
        done = load_done_urls(doctors_csv)
        remaining_urls = [u for u in source_urls if u not in done]

        if not remaining_urls:
            print("✓ All URLs have been processed!")
            break

        batch_num += 1
        batch_urls = remaining_urls[: args.batch_size]

        print(
            f"[BATCH {batch_num:03d}] Starting "
            f"({len(batch_urls)} URLs, {len(remaining_urls)} total remaining)..."
        )

        completed = await run_single_batch(args, batch_urls, batch_num)

        done_updated = load_done_urls(doctors_csv)
        print(f"[BATCH {batch_num:03d}] Completed {completed} profiles")
        print(f"  Total progress: {len(done_updated)} doctors scraped")
        print()

        if len(done_updated) < len(source_urls):
            print(f"  Waiting {args.wait_between_batches}s before next batch...")
            await asyncio.sleep(args.wait_between_batches)

    rebuild_joined(args.outdir, args.xlsx)

    print("=" * 80)
    print("Scraping complete. Output files:")
    print(f"  - {os.path.join(args.outdir, 'doctors.csv')}")
    print(f"  - {os.path.join(args.outdir, 'reviews.csv')}")
    print(f"  - {os.path.join(args.outdir, 'doctors_reviews_joined.csv')}")
    print("=" * 80)


# =============================================================================
# CLI
# =============================================================================

def build_args() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser()
    ap.add_argument("--urls", nargs="*")
    ap.add_argument("--csv")
    ap.add_argument("--url-col", default="url")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--outdir", default=DEFAULT_OUTDIR)
    ap.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY)
    ap.add_argument("--headless", action=argparse.BooleanOptionalAction, default=True)
    ap.add_argument("--max-more", type=int, default=15)
    ap.add_argument("--max-mehr-lesen", type=int, default=25)
    ap.add_argument("--xlsx", action="store_true")
    ap.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    ap.add_argument("--urls-file", default=DEFAULT_URLS_FILE)
    ap.add_argument("--wait-between-batches", type=int, default=45)
    return ap


if __name__ == "__main__":
    asyncio.run(run(build_args().parse_args()))