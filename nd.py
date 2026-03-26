#!/usr/bin/env python3
"""
Fast Jameda Scraper (profiles + ALL reviews) — batch-of-10 from URL list file

What this version fixes (without changing your outputs/columns):
- Always opens the "Bewertungen (X)" tab before trying to load reviews
- Loads reviews deterministically:
  * reads TOTAL review count (X) from the tab / page
  * clicks the REAL "Mehr anzeigen" for reviews until the loaded count stops growing
  * scrolls to trigger lazy-load and to keep the button in view
  * retries when the page shows "Es ist ein Fehler aufgetreten..."
- Runs ONLY 10 URLs per run from a text file (one URL per line), after skipping already-scraped URLs

Outputs (same files/columns as your script):
- {outdir}/doctors.csv
- {outdir}/reviews.csv
- {outdir}/doctors_reviews_joined.csv
(+ optional xlsx with --xlsx)

Run examples:
  python scraper.py --use-10 --urls-file urls_final.txt
  python scraper.py --use-10 --urls-file urls_final.txt --concurrency 32
  python scraper.py --use-10 --urls-file urls_final.txt --batch-size 32 --xlsx
"""

import argparse, asyncio, hashlib, os, random, re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse, urlunparse

import pandas as pd
from bs4 import BeautifulSoup
from playwright.async_api import async_playwright, Browser, BrowserContext, Page, Route

# =============================================================================
# CONFIG
# =============================================================================

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/122.0.0.0 Safari/537.36"
)

DEFAULT_URLS_FILE = "urls_final.txt"   # 1 URL per line
DEFAULT_BATCH_SIZE = 32

NAV_TIMEOUT_MS = 60_000
CLICK_TIMEOUT_MS = 12_000

DEFAULT_OUTDIR = "jameda_data_fast_fixed"
DEFAULT_CONCURRENCY = 32 # safer + more stable than 10 for “all reviews”
MIN_DELAY, MAX_DELAY = 0.05, 0.25

DATE_RE = re.compile(r"(\d{1,2})\.\s+([A-Za-zÄÖÜäöüß]+)\.?\s+(\d{4})")
GERMAN_MONTHS = {
    "januar":"01","februar":"02","märz":"03","maerz":"03","april":"04","mai":"05","juni":"06","juli":"07",
    "august":"08","september":"09","oktober":"10","november":"11","dezember":"12",
    "jan":"01","feb":"02","mär":"03","mae":"03","mrz":"03","apr":"04","jun":"06","jul":"07","aug":"08",
    "sep":"09","okt":"10","nov":"11","dez":"12",
}

SKIP_LINES = [
    "erfahrungsberichte","bewertungen","bewerten","filter","arten der","telefonnummer","problem melden",
    "termin verifiziert","verifizierung","telefonnummer verifiziert","nützlich","nicht nützlich","mehr erfahren",
    "überprüfen","echtheit","patient:innen","sms-code","vertrauenswürdigkeit","wir überprüfen","stammen",
    "kontakt mit dem arzt","gebucht haben","bestätigt","verifizierungsstufen","hinzugefügt","zurücksetzen",
    "akzeptieren","cookie","datenschutz","jetzt anmelden","kommentieren sie",
    "sie sind bereits mit einem anderen account",
]

_DE_ADDR = re.compile(r"(?P<street>.+?)(?:,\s*|\s+)(?P<plz>\d{5})\s+(?P<city>[A-Za-zÄÖÜäöüß\-\s]+)$")

REV_DATE_LOCATOR = r'text=/\b\d{1,2}\.\s+[A-Za-zÄÖÜäöüß]+\.?\s+\d{4}\b/'
ERR_LOCATOR = r'text=/Es ist ein Fehler aufgetreten/i'

# =============================================================================
# SMALL UTILS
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
        df = pd.read_csv(doctors_csv, usecols=["url"])
        return set(df["url"].dropna().astype(str).map(canonicalize_url))
    except Exception:
        return set()

# =============================================================================
# STATIC PARSING
# =============================================================================

def _norm_heading(s: str) -> str:
    return clean_text(s).lower()

def extract_section_after_heading(soup: BeautifulSoup, variants: List[str], max_chars: int = 12000) -> str:
    vset = {_norm_heading(v) for v in variants}
    hs = []
    for h in soup.find_all(re.compile(r"^h[2-6]$")):
        if _norm_heading(h.get_text(" ", strip=True)) in vset:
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
        if getattr(el, "name", None) in {"script","style","noscript"}:
            continue
        if getattr(el, "get_text", None):
            t = clean_text(el.get_text(" ", strip=True))
            if not t:
                continue
            tl = t.lower()
            if tl in {"mehr über uns","mehr über mich","mehr anzeigen","mehr lesen"}:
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
    for sel in ['[data-test="specialties"] li', ".doctor-specialties li", ".c-profile__specialties li"]:
        li = soup.select_one(sel)
        if li:
            specialty = clean_text(li.get_text(" ", strip=True))
            if specialty:
                break

    about_me = extract_section_after_heading(soup, ["Über mich","Ueber mich"])
    about_us = extract_section_after_heading(soup, ["Über uns","Ueber uns","Über die Praxis","Meine Praxis und mein Team"])
    services = extract_section_after_heading(soup, ["Leistungen","Leistungen & Kosten"])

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

        mon_num = GERMAN_MONTHS.get(mon) or GERMAN_MONTHS.get(mon.replace("ä","ae").replace("ö","oe").replace("ü","ue"))
        if not mon_num:
            continue
        iso_date = f"{year:04d}-{mon_num}-{day:02d}"

        body_start = 0 if i == 0 else matches[i-1].end()
        body = text[body_start:dm.start()][-6000:]
        meta = text[dm.end():(matches[i+1].start() if i < len(matches)-1 else len(text))]

        lines = [l.strip() for l in body.split("\n") if l.strip()]
        cleaned = []
        for line in lines:
            ll = line.lower()
            if any(s in ll for s in SKIP_LINES):
                continue
            if line in {"×","•","-","–","* * *"}:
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
            if ml in {"×","•","-","–","* * *"}:
                continue
            meta_keep.append(ml.replace("•","").strip())
        reviewer_meta = " | ".join(meta_keep[:4]) if meta_keep else ""

        rating = ratings[i] if i < len(ratings) else None
        out.append({
            "review_date": iso_date,
            "review_rating": rating,
            "review_text": review_text,
            "reviewer_meta": reviewer_meta,
        })

    dedup = {}
    for r in out:
        k = (r["review_date"], (r["review_text"] or "")[:240])
        if k not in dedup:
            dedup[k] = r
    return list(dedup.values())

# =============================================================================
# PLAYWRIGHT HELPERS
# =============================================================================

async def goto(page: Page, url: str) -> None:
    # Robust navigation: try a few times, prefer networkidle, then ensure page has main heading
    attempts = 3
    for i in range(attempts):
        try:
            await page.goto(url, wait_until="networkidle", timeout=NAV_TIMEOUT_MS)
            try:
                await page.wait_for_load_state("networkidle", timeout=10_000)
            except Exception:
                pass
            # Ensure main heading is present before continuing
            try:
                await page.wait_for_selector("h1", timeout=15_000)
            except Exception:
                # still proceed to allow popup dismissal, but log via exception path
                pass
            return
        except Exception:
            if i + 1 == attempts:
                # last attempt: raise so caller can handle
                raise
            await page.wait_for_timeout(500 + 200 * i)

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
        # More aggressive attempts using JS removal and clicking via text matching
        for _ in range(5):
                try:
                        await page.evaluate("""
                                () => {
                                    // Remove common cookie/banner overlays
                                    document.querySelectorAll('#onetrust-consent-sdk, .onetrust-pc-dark-filter, #onetrust-button-group-parent, .ot-sdk-container, .ot-fade-in').forEach(el => {
                                        try { el.remove(); } catch(e) {}
                                    });

                                    // Click accept buttons if present
                                    const buttons = document.querySelectorAll('button, a, [role="button"]');
                                    for (const btn of buttons) {
                                        try {
                                            const text = (btn.textContent || '').toLowerCase();
                                            if (text.includes('alle akzeptieren') || text.includes('accept all') || text.includes('zustimmen') || text.includes('akzeptieren') || text.includes('zustimmen')) {
                                                btn.click();
                                                break;
                                            }
                                        } catch(e) {}
                                    }
                                }
                        """)
                except Exception:
                        pass

                # Try clicking common role-based accept buttons as fallback
                clicked = False
                for pat in [
                        re.compile(r"(alle\s+akzeptieren|akzeptieren|zustimmen|einverstanden)", re.I),
                        re.compile(r"(accept\s+all|accept|agree|consent)", re.I),
                        re.compile(r"^verstanden$", re.I),
                        re.compile(r"^(ok|okay)$", re.I),
                        re.compile(r"(schließen|schliessen|close)", re.I),
                ]:
                        try:
                                if await _click_first_by_role(page, "button", pat):
                                        clicked = True
                                        await page.wait_for_timeout(120)
                        except Exception:
                                continue

                await page.wait_for_timeout(200)

                if not clicked:
                        break

async def wait_profile_ready(page: Page) -> None:
    await page.wait_for_selector("h1", timeout=15_000)

async def open_reviews_tab(page: Page) -> None:
    """
    Ensures the reviews section is mounted.
    Tries nav tab first: 'Bewertungen (X)'.
    """
    await dismiss_popups(page)

    # try a few times (sometimes overlays intercept)
    for _ in range(3):
        try:
            tab = page.locator('a:has-text("Bewertungen")').first
            if await tab.count() > 0:
                await tab.click(timeout=CLICK_TIMEOUT_MS, force=True)
                await page.wait_for_timeout(200)
                await dismiss_popups(page)
                break
        except Exception:
            pass
        await page.wait_for_timeout(150)

    # scroll down to force lazy-load of reviews area
    for _ in range(8):
        try:
            await page.mouse.wheel(0, 1200)
        except Exception:
            pass
        await page.wait_for_timeout(120)

async def get_total_reviews_expected(page: Page) -> int:
    """
    Reads expected total reviews from:
    - nav tab 'Bewertungen (34)'
    - or any 'XX Bewertungen'
    """
    await dismiss_popups(page)

    # 1) From tab like "Bewertungen (34)"
    try:
        txt = await page.locator('a:has-text("Bewertungen")').first.inner_text(timeout=2000)
        m = re.search(r"\((\d+)\)", txt or "")
        if m:
            return int(m.group(1))
    except Exception:
        pass

    # 2) From plain "34 Bewertungen"
    try:
        body_txt = await page.locator("body").inner_text(timeout=4000)
        m = re.search(r"\b(\d+)\s+Bewertungen\b", body_txt or "", re.I)
        if m:
            return int(m.group(1))
    except Exception:
        pass

    return 0

async def find_reviews_root(page: Page):
    """
    Reviews root container. Robust:
    - look for headings with Bewertungen/Erfahrungen
    - else use first date element and climb
    """
    for pat in [
        re.compile(r"^\s*Bewertungen", re.I),
        re.compile(r"^\s*Erfahrungen\s*$", re.I),
        re.compile(r"^\s*Erfahrungsberichte", re.I),
        re.compile(r"^\s*Patientenerfahrungen", re.I),
    ]:
        try:
            h = page.locator("h1, h2, h3, h4", has_text=pat).first
            if await h.count() > 0:
                c = h.locator("xpath=ancestor::*[self::section or self::div][1]").first
                if await c.count() > 0:
                    return c
        except Exception:
            pass

    try:
        d = page.locator(REV_DATE_LOCATOR).first
        if await d.count() > 0:
            c = d.locator("xpath=ancestor::*[self::section or self::div][2]").first
            if await c.count() > 0:
                return c
    except Exception:
        pass

    return page.locator("body")

async def click_mehr_lesen(page: Page, root, max_clicks: int) -> None:
    """
    Expands truncated review texts.
    """
    for _ in range(max_clicks):
        await dismiss_popups(page)
        try:
            btn = root.locator(
                'button:has-text("Mehr lesen"), a:has-text("Mehr lesen"), '
                'button:has-text("mehr lesen"), a:has-text("mehr lesen")'
            )
            if await btn.count() == 0:
                break
            await btn.first.scroll_into_view_if_needed(timeout=2000)
            await page.wait_for_timeout(70)
            await btn.first.click(timeout=CLICK_TIMEOUT_MS, force=True)
            await page.wait_for_timeout(90)
        except Exception:
            break

async def click_load_more_reviews(page: Page, root, max_clicks: int, expected_total: int) -> None:
    """
    Exact replica of debug_reviews.py logic that successfully loads all reviews.
    Critically: uses PAGE-level locators, tries buttons in REVERSED order, waits 800ms after clicks.
    """
    stagnant = 0
    last = 0

    try:
        last = await page.locator(REV_DATE_LOCATOR).count()
    except Exception:
        last = 0

    for iteration in range(max_clicks):
        # Scroll to trigger lazy-load + bring button into view
        try:
            await page.mouse.wheel(0, 1600)
        except Exception:
            pass
        await page.wait_for_timeout(160)

        # Check for server error; recover by scroll + wait
        try:
            if await page.locator(ERR_LOCATOR).count() > 0:
                try:
                    await page.mouse.wheel(0, 900)
                except Exception:
                    pass
                await page.wait_for_timeout(350)
        except Exception:
            pass

        # Find buttons - PRIORITIZE load-more-opinions, fallback to text-based
        cands = page.locator('[data-id="load-more-opinions"]')
        n = await cands.count()

        if n == 0:
            cands = page.locator(
                'button:has-text("Mehr anzeigen"), a:has-text("Mehr anzeigen"), '
                'button:has-text("mehr anzeigen"), a:has-text("mehr anzeigen")'
            )
            n = await cands.count()

        if n == 0:
            stagnant += 1
            if stagnant >= 2:
                break
            continue

        # Try to click buttons in REVERSED order (like debug_reviews.py)
        clicked = False
        for idx in reversed(range(n)):
            try:
                cand = cands.nth(idx)
                t = await cand.inner_text(timeout=1000)

                # For load-more-opinions button, click directly
                # For others, skip if they mention "stellungnahmen"
                btn_id = await cand.get_attribute("data-id")
                should_click = btn_id == "load-more-opinions" or "stellungnahmen" not in t.lower()

                if should_click:
                    await cand.scroll_into_view_if_needed(timeout=2000)
                    await page.wait_for_timeout(100)
                    await cand.click(timeout=CLICK_TIMEOUT_MS, force=True)
                    clicked = True
                    break
            except Exception:
                continue

        if not clicked:
            break

        # CRITICAL: Wait 800ms for network settle (proven timing from debug_reviews.py)
        await page.wait_for_timeout(800)

        # Count using PAGE locator (not root-scoped)
        try:
            cur = await page.locator(REV_DATE_LOCATOR).count()
        except Exception:
            cur = last

        if cur > last:
            last = cur
            stagnant = 0
        else:
            stagnant += 1
            if stagnant >= 12:
                break

        if expected_total and cur >= expected_total:
            break

async def extract_addresses(page: Page) -> List[Dict[str,str]]:
    """
    Fast address extraction: target only address-ish containers.
    Avoid scanning generic <section> nodes.
    """
    await dismiss_popups(page)
    blocks = await page.evaluate(r"""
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
    """)

    def parse_address_lines(lines: List[str]) -> Tuple[str,str,str]:
        for raw in lines:
            line = clean_text(raw)
            m = _DE_ADDR.match(line)
            if m:
                street = m.group("street").strip().rstrip(",")
                plz = m.group("plz").strip()
                city = clean_text(m.group("city"))
                return street, plz, city
        return ("","","")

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
            out.append({
                "street": street,
                "zip": plz,
                "city": city,
                "phone": (b.get("phone") or "").strip(),
                "website": (b.get("website") or "").strip(),
            })
    out.sort(key=lambda a: 0 if (a["street"] and a["zip"] and a["city"]) else 1)
    return out

# =============================================================================
# SCRAPE ONE URL
# =============================================================================

async def scrape_one(browser: Browser, url: str, outdir: str,
                    max_more: int, max_mehr_lesen: int, keep_open: bool = False) -> Optional[Tuple[Dict[str,Any], List[Dict[str,Any]]]]:
    url = canonicalize_url(url)
    if not url or not is_jameda(url):
        return None

    provider_id = stable_hash(url)

    context: BrowserContext = await browser.new_context(
        user_agent=USER_AGENT,
        viewport={"width": 1400, "height": 900},
        locale="de-DE",
        service_workers="block",
    )

    async def route_handler(route: Route) -> None:
        try:
            rt = route.request.resource_type
            # Speed: abort heavy resources
            if rt in {"image","media","font","stylesheet"}:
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
        print(f"[INFO] Navigating to: {url}")
        await goto(page, url)
        await dismiss_popups(page)
        await wait_profile_ready(page)
        print("[INFO] Page ready")

        # Profile static parse
        html = await page.content()
        parsed = parse_profile_static(html)

        # Addresses
        try:
            addrs = await extract_addresses(page)
        except Exception:
            addrs = []

        # --- REVIEWS: deterministic open + count + load all ---
        await open_reviews_tab(page)
        expected_total = await get_total_reviews_expected(page)

        root = await find_reviews_root(page)
        initial_count = await root.locator(REV_DATE_LOCATOR).count()
        print(f"[DEBUG] Before click_load_more_reviews: {initial_count} reviews")
        await click_load_more_reviews(page, root, max_more, expected_total)
        final_count_before_mehr_lesen = await root.locator(REV_DATE_LOCATOR).count()
        print(f"[DEBUG] After click_load_more_reviews: {final_count_before_mehr_lesen} reviews")
        # re-root after loads
        root = await find_reviews_root(page)
        await click_mehr_lesen(page, root, max_mehr_lesen)

        # Final HTML parse for reviews
        html2 = await page.content()
        reviews = parse_reviews_from_html(html2)

        # Save debug HTML for inspection
        try:
            safe_name = provider_id
            debug_path = os.path.join(outdir, f"debug_html_{safe_name}.html")
            with open(debug_path, "w", encoding="utf-8") as f:
                f.write(html2)
            print(f"[DEBUG] Saved HTML snapshot to: {debug_path}")
        except Exception:
            pass

        # Primary address
        primary = {"street":"","zip":"","city":""}
        if addrs:
            primary = addrs[0]

        doc_row = {
            "provider_id": provider_id,
            "name": parsed["name"],
            "specialty": parsed["specialty"],
            "is_health_center": ("/gesundheitseinrichtungen/" in url),
            "about_me": (parsed["about_me"] or "")[:2000],
            "about_us": (parsed["about_us"] or "")[:12000],
            "services_details": (parsed["services_details"] or "")[:12000],
            "num_addresses": len(addrs),
            "primary_street": primary.get("street",""),
            "primary_zip_code": primary.get("zip",""),
            "primary_city": primary.get("city",""),
            "num_reviews_extracted": len(reviews),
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

        # If user requested visible run, keep the page open briefly for inspection
        if keep_open:
            try:
                print("[INFO] Keeping browser open for 60s for visible inspection...")
                await page.wait_for_timeout(60_000)
            except Exception:
                pass

        return doc_row, review_rows

    finally:
        try: await page.close()
        except Exception: pass
        try: await context.close()
        except Exception: pass

# =============================================================================
# JOIN REBUILD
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
        reviews_df = pd.DataFrame(columns=["provider_id","review_date","review_rating","review_text","reviewer_meta"])

    joined_df = doctors_df.merge(reviews_df, on="provider_id", how="left")
    joined_df.to_csv(os.path.join(outdir, "doctors_reviews_joined.csv"), index=False, encoding="utf-8-sig")

    if write_xlsx:
        doctors_df.to_excel(os.path.join(outdir, "doctors.xlsx"), index=False)
        reviews_df.to_excel(os.path.join(outdir, "reviews.xlsx"), index=False)
        joined_df.to_excel(os.path.join(outdir, "doctors_reviews_joined.xlsx"), index=False)

# =============================================================================
# URL LOADING
# =============================================================================

def load_urls_from_csv(csv_path: str, url_col: str) -> List[str]:
    encodings = ["utf-16","utf-8-sig","utf-8","latin-1","cp1252"]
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
        if not u or u.lower() in {"nan","none"}:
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
            if not u or u.lower() in {"nan","none"}:
                continue
            if not is_jameda(u):
                continue
            if u in seen:
                continue
            seen.add(u)
            urls.append(u)
    return urls

# =============================================================================
# RUN
# =============================================================================

async def run(args: argparse.Namespace) -> None:
    os.makedirs(args.outdir, exist_ok=True)
    doctors_csv = os.path.join(args.outdir, "doctors.csv")
    reviews_csv = os.path.join(args.outdir, "reviews.csv")

    # Choose URL source
    if args.urls:
        urls = list(args.urls)
    elif args.csv:
        urls = load_urls_from_csv(args.csv, args.url_col)
        if args.limit:
            urls = urls[:args.limit]
    else:
        urls = load_urls_from_txt(args.urls_file)

    urls = [canonicalize_url(u) for u in urls if canonicalize_url(u)]
    done = load_done_urls(doctors_csv)
    urls = [u for u in urls if u not in done]

    # batch-of-10 (or --batch-size)
    urls = urls[:args.batch_size]

    print("="*80)
    print("Jameda scraper (ALL reviews, stable) - RUN")
    print("="*80)
    print(f"Remaining URLs (THIS BATCH): {len(urls)} | Done URLs: {len(done)}")
    print(f"CONCURRENCY: {args.concurrency}")
    print(f"OUTDIR: {args.outdir}")

    if not urls:
        print("Nothing to do (batch is empty).")
        return

    # If user requested visible run, force headless off
    if getattr(args, "visible", False):
        args.headless = False

    sem = asyncio.Semaphore(args.concurrency)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=args.headless)
        try:
            async def worker(u: str):
                async with sem:
                    try:
                        res = await scrape_one(browser, u, args.outdir, args.max_more, args.max_mehr_lesen, getattr(args, 'visible', False))
                        if not res:
                            return
                        doc_row, review_rows = res
                        append_rows_csv(doctors_csv, [doc_row])
                        append_rows_csv(reviews_csv, review_rows)
                    finally:
                        await asyncio.sleep(jitter())

            tasks = [asyncio.create_task(worker(u)) for u in urls]
            await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            try: await browser.close()
            except Exception: pass

    rebuild_joined(args.outdir, args.xlsx)
    print("Done.")

def build_args() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser()
    ap.add_argument("--urls", nargs="*")
    ap.add_argument("--csv")
    ap.add_argument("--url-col", default="url")
    ap.add_argument("--limit", type=int)

    ap.add_argument("--outdir", default=DEFAULT_OUTDIR)
    ap.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY)
    ap.add_argument("--headless", action=argparse.BooleanOptionalAction, default=True)

    # review loading caps (kept from your script)
    ap.add_argument("--max-more", type=int, default=350)        # higher to ensure completeness
    ap.add_argument("--max-mehr-lesen", type=int, default=600)  # expand long texts

    ap.add_argument("--xlsx", action="store_true")

    # batch + txt source
    ap.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    ap.add_argument("--urls-file", default=DEFAULT_URLS_FILE)
    ap.add_argument("--visible", action="store_true", help="Run with visible browser (overrides headless)")

    return ap

if __name__ == "__main__":
    asyncio.run(run(build_args().parse_args()))