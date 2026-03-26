#!/usr/bin/env python3
"""Debug script to diagnose review scraping issues on a specific URL"""

import asyncio
import re
import sys
import os
from playwright.async_api import async_playwright
from bs4 import BeautifulSoup

# Fix Windows terminal encoding
if sys.platform == "win32":
    os.environ["PYTHONIOENCODING"] = "utf-8"

URLS = [
    "https://www.jameda.de/michael-ulbrich-2/kardiologe-hausarzt-internist/kempten",
    "https://www.jameda.de/corinna-nees/allgemeinmediziner-hausarzt/oberhausen-rheinhausen",
    "https://www.jameda.de/debarati-mandal/allgemeinmediziner-hausarzt/nierstein",
    "https://www.jameda.de/michael-ulbrich-2/kardiologe-hausarzt-internist/kempten",
    "https://www.jameda.de/gesundheitseinrichtungen/kardiologische-und-internistische-praxis-nierstein-dr-med-rafael-laskowski-und-kollegen",
    "https://www.jameda.de/nils-moehle/internist-hausarzt-notfallmediziner/heilbronn",
    "https://www.jameda.de/gesundheitseinrichtungen/hausarztpraxis-vusal-mansimov-facharzt-fuer-innere-medizin",
    "https://www.jameda.de/marc-benninghaus/allgemeinmediziner-akupunkteur-arzt/konstanz",
    "https://www.jameda.de/andreas-tosch/hausarzt-allgemeinmediziner/giengen-an-der-brenz",
    "https://www.jameda.de/gesundheitseinrichtungen/innermed-gemeinschaftspraxis-lutz-ehmsen-und-matthias-kress",
    "https://www.jameda.de/gesundheitseinrichtungen/mvz-fuer-ganzheitl-diagnostik-therapie",
    "https://www.jameda.de/peter-haas-3/internist-haematologe-internistischer-onkologe-hausarzt/freiburg",
    "https://www.jameda.de/monika-stuetz/hausarzt-chirotherapeut-allgemeinmediziner/bretten",
    "https://www.jameda.de/ali-ibrahim-3/hausarzt-internist/villingen-schwenningen",
    "https://www.jameda.de/inga-jopp-2/hausarzt/baden-baden",
    "https://www.jameda.de/gesundheitseinrichtungen/avi-medical-mvz-stuttgart-feuerbach",
    "https://www.jameda.de/stephan-schroth/tierarzt-hausarzt/stuttgart",
    "https://www.jameda.de/gesundheitseinrichtungen/gomedicus-hausarztpraxis-reutlingen-degerschlacht",
    "https://www.jameda.de/gesundheitseinrichtungen/dr-med-kurt-haefner-dr-med-andreas-schmitt-und-kirsten-haefner",
    "https://www.jameda.de/gesundheitseinrichtungen/gomedicus-hausarzt-bisingen",
    "https://www.jameda.de/katharina-rahmanian/hausarzt/offenburg",
    "https://www.jameda.de/annette-wuerthner/allgemeinmediziner-hausarzt/freiburg",
    "https://www.jameda.de/christoph-zeh/internist-notfallmediziner-hausarzt/altbach",
    "https://www.jameda.de/volker-goetz/allgemeinmediziner-hausarzt/pfullingen",
    "https://www.jameda.de/mirjam-holz-2/hausarzt-akupunkteur-allgemeinmediziner/langenargen",
    "https://www.jameda.de/gesundheitseinrichtungen/gomedicus-hausarzt-grosselfingen",
    "https://www.jameda.de/hanns-rauscher/allgemeinmediziner-hausarzt/reutlingen",
    "https://www.jameda.de/wolfram-egle/internist-notfallmediziner-hausarzt/ammerbuch",
    "https://www.jameda.de/philipp-schwebius/allgemeinmediziner-hausarzt/herxheim",
    "https://www.jameda.de/marco-wenzel-2/internist-notfallmediziner-hausarzt/wendlingen-am-neckar",
    "https://www.jameda.de/manische-delgoscha/hausarzt-internist-geriatrie-altersheilkunde/esslingen",
    "https://www.jameda.de/gesundheitseinrichtungen/go-medicus-zollernalb-mvz-gmbh-hausarzt-rangendingen",
    "https://www.jameda.de/gesundheitseinrichtungen/go-medicus-zollernalb-mvz-gmbh-hausarztpraxis-reutlingen-2",
    "https://www.jameda.de/luca-goetz/allgemeinmediziner-hausarzt/pfullingen",
    "https://www.jameda.de/albina-matthies/frauenarzt-gynaekologe/mannheim",
    "https://www.jameda.de/axel-bansbach/frauenarzt-gynaekologe/stuttgart",
    "https://www.jameda.de/oliver-wilhelm/frauenarzt-gynaekologe/stuttgart",
    "https://www.jameda.de/susanne-fischer/frauenarzt-gynaekologe-akupunkteur/waibstadt",
    "https://www.jameda.de/kuebra-genc/frauenarzt-gynaekologe/backnang",
    "https://www.jameda.de/ingrid-geberth/frauenarzt-gynaekologe-akupunkteur/heidelberg",
    "https://www.jameda.de/erika-binder/frauenarzt-gynaekologe/stuttgart",
    "https://www.jameda.de/renate-franta/frauenarzt-gynaekologe/wertingen",
    "https://www.jameda.de/barbara-dieling-mavridis/frauenarzt-gynaekologe/augsburg",
    "https://www.jameda.de/nina-grintschuk/frauenarzt-gynaekologe-psychoanalyse/mainz",
    "https://www.jameda.de/dagmar-paul-agrawala/frauenarzt-gynaekologe/kist",
]

# Use first URL for debugging
URL = URLS[0]

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
NAV_TIMEOUT_MS = 60_000
CLICK_TIMEOUT_MS = 12_000

REV_DATE_LOCATOR = r'text=/\b\d{1,2}\.\s+[A-Za-zÄÖÜäöüß]+\.?\s+\d{4}\b/'

async def dismiss_popups(page):
    """Dismiss popups and accept cookies"""
    for attempt in range(5):  # More aggressive attempts
        try:
            # Try to find and click cookie accept button
            await page.evaluate("""
                () => {
                  // Remove cookie banner overlays
                  document.querySelectorAll('#onetrust-consent-sdk, .onetrust-pc-dark-filter, #onetrust-button-group-parent, .ot-sdk-container, .ot-fade-in').forEach(el => {
                    try { el.remove(); } catch(e) {}
                  });
                  
                  // Find and click accept all cookies button
                  const buttons = document.querySelectorAll('button, a, [role="button"]');
                  for (const btn of buttons) {
                    const text = btn.textContent.toLowerCase();
                    if (text.includes('alle akzeptieren') || text.includes('accept all') || text.includes('zustimmen')) {
                      btn.click();
                      break;
                    }
                  }
                }
            """)
        except:
            pass
        await page.wait_for_timeout(200)


async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False, slow_mo=500)  # Visible browser + slow down for visibility
        page = await browser.new_page(user_agent=USER_AGENT)
        
        try:
            print("="*80)
            print(f"DEBUGGING: {URL}")
            print("="*80)
            
            # Navigate
            print("\n[1] Navigating to page...")
            await page.goto(URL, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            await dismiss_popups(page)
            await page.wait_for_selector("h1", timeout=15_000)
            print("[OK] Page loaded")
            
            # Open reviews tab
            print("\n[2] Opening reviews tab...")
            for attempt in range(3):
                try:
                    tab = page.locator('a:has-text("Bewertungen")').first
                    if await tab.count() > 0:
                        await tab.click(timeout=CLICK_TIMEOUT_MS, force=True)
                        await page.wait_for_timeout(300)
                        await dismiss_popups(page)
                        break
                except:
                    pass
                await page.wait_for_timeout(150)
            
            # Get expected count
            print("\n[3] Reading expected review count...")
            expected = 0
            try:
                txt = await page.locator('a:has-text("Bewertungen")').first.inner_text(timeout=2000)
                m = re.search(r"\((\d+)\)", txt or "")
                if m:
                    expected = int(m.group(1))
                    print(f"[OK] Expected reviews from tab: {expected}")
            except Exception as e:
                print(f"[FAIL] Could not read from tab: {e}")
            
            # Scroll down
            print("\n[4] Scrolling to reviews section...")
            for _ in range(8):
                try:
                    await page.mouse.wheel(0, 1200)
                except:
                    pass
                await page.wait_for_timeout(100)
            
            # Check initial count
            print("\n[5] Checking initial review count...")
            try:
                initial_count = await page.locator(REV_DATE_LOCATOR).count()
                print(f"[OK] Initial reviews visible: {initial_count}")
            except Exception as e:
                print(f"[FAIL] Could not count: {e}")
                initial_count = 0
            
            # Click "Mehr anzeigen" multiple times with logging
            print("\n[6] Clicking 'Mehr anzeigen' buttons...")
            stagnant = 0
            last = initial_count
            
            for iteration in range(350):  # Increased iterations like main scraper
                # Scroll
                try:
                    await page.mouse.wheel(0, 1600)
                except:
                    pass
                await page.wait_for_timeout(160)
                
                # Check for server error
                try:
                    if await page.locator('text=/Es ist ein Fehler aufgetreten/i').count() > 0:
                        try:
                            await page.mouse.wheel(0, 900)
                        except:
                            pass
                        await page.wait_for_timeout(350)
                except:
                    pass
                
                # Find buttons - PRIORITIZE the load-more-opinions button (real reviews button)
                cands = page.locator('[data-id="load-more-opinions"]')
                n = await cands.count()
                
                if n == 0:
                    # Fallback to other selectors if data-id button not found
                    cands = page.locator(
                        'button:has-text("Mehr anzeigen"), a:has-text("Mehr anzeigen"), '
                        'button:has-text("mehr anzeigen"), a:has-text("mehr anzeigen")'
                    )
                    n = await cands.count()
                    print(f"  Iteration {iteration}: No load-more-opinions button, found {n} other 'Mehr anzeigen' buttons")
                else:
                    print(f"  Iteration {iteration}: Found {n} load-more-opinions button(s)")
                
                if n == 0:
                    stagnant += 1
                    if stagnant >= 2:
                        print(f"  Iteration {iteration}: No buttons found (stagnant x{stagnant}). Stopping.")
                        break
                    continue
                
                # Try to click
                clicked = False
                for idx in reversed(range(n)):
                    try:
                        cand = cands.nth(idx)
                        t = await cand.inner_text(timeout=1000)
                        is_visible = await cand.is_visible(timeout=1000)
                        print(f"    -> Button {idx}: text='{t[:50]}...', visible={is_visible}")
                        
                        # For load-more-opinions, don't filter by text
                        # For others, skip stellungnahmen
                        btn_id = await cand.get_attribute("data-id")
                        should_click = btn_id == "load-more-opinions" or "stellungnahmen" not in t.lower()
                        
                        if should_click:
                            await cand.scroll_into_view_if_needed(timeout=2000)
                            await page.wait_for_timeout(100)
                            print(f"    -> Clicking button {idx}...")
                            await cand.click(timeout=CLICK_TIMEOUT_MS, force=True)
                            clicked = True
                            print(f"    -> Click successful!")
                            break
                    except Exception as e:
                        print(f"    -> Button {idx} error: {e}")
                        continue
                
                if not clicked:
                    print(f"  Iteration {iteration}: Could not click button. Stopping.")
                    break
                
                # Wait and count
                await page.wait_for_timeout(800)
                try:
                    cur_count = await page.locator(REV_DATE_LOCATOR).count()
                    print(f"  Iteration {iteration}: Loaded {cur_count} reviews (target: {expected})")
                    
                    if cur_count > last:
                        last = cur_count
                        stagnant = 0
                    else:
                        stagnant += 1
                        if stagnant >= 12:
                            print(f"  [INFO] Reviews count stagnant (not growing). Stopping.")
                            break
                    
                    if expected and cur_count >= expected:
                        print(f"  [SUCCESS] REACHED TARGET!")
                        break
                except Exception as e:
                    print(f"  Iteration {iteration}: Could not count reviews: {e}")
            
            # Final count
            print("\n[7] Final review count...")
            try:
                final_count = await page.locator(REV_DATE_LOCATOR).count()
                print(f"[OK] Final count: {final_count}")
                print(f"[OK] Expected: {expected}")
                print(f"[OK] Match: {final_count >= expected}")
            except Exception as e:
                print(f"[FAIL] Could not count: {e}")
            
            # Debug: Inspect page structure
            print("\n[8] Inspecting page structure...")
            try:
                page_info = await page.evaluate("""
                    () => {
                        return {
                            allReviewElements: document.querySelectorAll('[class*="review"], [class*="bewertung"]').length,
                            dateElements: Array.from(document.querySelectorAll('*')).filter(e => /\\d{1,2}\\.\\s+[A-Za-zäöüß]+\\.?\\s+\\d{4}/.test(e.textContent)).length,
                            loadMoreButtons: Array.from(document.querySelectorAll('button, a')).filter(e => e.textContent.toLowerCase().includes('mehr anzeigen')).length,
                            pageHeight: document.body.scrollHeight,
                            windowHeight: window.innerHeight,
                            scrollPosition: window.scrollY,
                        };
                    }
                """)
                print(f"[OK] Page structure info:")
                for key, val in page_info.items():
                    print(f"     {key}: {val}")
            except Exception as e:
                print(f"[INFO] Could not inspect: {e}")
            
            # Debug: Search for "Mehr anzeigen" in page like Ctrl+F
            print("\n[9] Searching for 'Mehr anzeigen' on page (like Ctrl+F)...")
            try:
                search_result = await page.evaluate("""
                    () => {
                        const bodyText = document.body.innerText;
                        const matches = [];
                        let idx = 0;
                        const search = 'Mehr anzeigen';
                        while ((idx = bodyText.indexOf(search, idx)) !== -1) {
                            const context = bodyText.substring(Math.max(0, idx - 50), Math.min(bodyText.length, idx + search.length + 50));
                            matches.push(context);
                            idx += search.length;
                        }
                        
                        // Also find all clickable elements with "Mehr anzeigen"
                        const buttons = [];
                        document.querySelectorAll('button, a, [role="button"]').forEach((el, i) => {
                            if (el.textContent.toLowerCase().includes('mehr anzeigen')) {
                                buttons.push({
                                    index: i,
                                    tag: el.tagName,
                                    text: el.textContent.trim(),
                                    classes: el.className,
                                    visible: el.offsetHeight > 0 && el.offsetWidth > 0,
                                    clickable: el.offsetParent !== null
                                });
                            }
                        });
                        
                        return { textMatches: matches.length, buttonMatches: buttons };
                    }
                """)
                print(f"[OK] Found {search_result['textMatches']} text matches for 'Mehr anzeigen'")
                print(f"[OK] Found {len(search_result['buttonMatches'])} clickable elements with 'Mehr anzeigen':")
                for btn in search_result['buttonMatches']:
                    print(f"     - Tag: {btn['tag']}, Text: '{btn['text'][:50]}', Visible: {btn['visible']}, Clickable: {btn['clickable']}")
                    print(f"       Classes: {btn['classes'][:100]}")
            except Exception as e:
                print(f"[ERROR] Search failed: {e}")
            
            # Save HTML for inspection
            html = await page.content()
            with open(f"k:\\Scrapig\\debug_html_{URL.split('/')[-1]}.html", "w", encoding="utf-8") as f:
                f.write(html)
            print(f"\n[OK] Saved HTML to debug_html_{URL.split('/')[-1]}.html")
            
            print("\n" + "="*80)
            print("DEBUGGING COMPLETE - Keep browser open to inspect")
            print("="*80)
            
            # Keep browser open for inspection
            print("\nBrowser will stay open for 60 seconds. Watch the network activity and console.")
            await page.wait_for_timeout(60000)
            
        finally:
            await browser.close()

if __name__ == "__main__":
    asyncio.run(main())
