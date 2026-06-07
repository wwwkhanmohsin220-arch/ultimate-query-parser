from typing import List, Dict, Any
from urllib.parse import urlparse, urljoin
from bs4 import BeautifulSoup
from .http import req_get
from patchright.async_api import async_playwright
import re
import traceback
import asyncio
from .shared import Global_scrape_semaphore as scrape_semaphore

# -----------------------------
# Helpers
# -----------------------------
async def goto_with_retry(page, url, tries=2, timeout=45000):
    last = None
    for i in range(tries):
        try:
            await page.goto(url, timeout=timeout, wait_until="domcontentloaded")
            await page.wait_for_timeout(2000)
            return
        except Exception as e:
            last = e
            await asyncio.sleep(1.0)
            try:
                await page.goto(url, timeout=timeout, wait_until="load")
                await page.wait_for_timeout(2000)
                return
            except Exception as e2:
                last = e2
                await asyncio.sleep(1.0)
    raise last

def smart_extractor(card, selectors: list, fallback_keywords: list = []) -> str:
    """Try CSS selectors; fallback to class-name keywords."""
    for sel in selectors:
        try:
            if not sel or not isinstance(sel, str):
                continue
            el = card.select_one(sel)
            if el:
                txt = el.get_text(strip=True)
                if txt:
                    return txt
        except Exception:
            continue

    # fallback: class keywords
    try:
        if hasattr(card, "find_all"):
            for tag in card.find_all(True):
                classes = tag.get("class") or []
                if not classes:
                    continue
                class_str = " ".join(map(str, classes)).lower()
                for kw in fallback_keywords:
                    if isinstance(kw, str) and kw.lower() in class_str:
                        txt = tag.get_text(strip=True)
                        if txt:
                            return txt
    except Exception:
        pass

    return ""

def extract_price_value(price_text: str):
    if not price_text:
        return "", ""
    s = str(price_text).replace("\xa0", " ").strip()
    # remove common noise words
    s = re.sub(r'\b(was|now|only|save|off|original|sale|buy|from|starting)\b', '', s, flags=re.IGNORECASE)

    # find currency token anywhere
    cur_match = re.search(r'(PKR|Rs\.?|USD|\$|EUR|€|GBP|£|AED|INR|₹|JPY|¥|CNY|₨)', s, re.IGNORECASE)
    currency = cur_match.group(0).upper() if cur_match else ""

    # extract the first number-like token allowing commas and decimals
    num_match = re.search(r'(\d{1,3}(?:[,\s]\d{3})*(?:\.\d+)?|\d+\.\d+|\d+)', s.replace('\u00A0', ' '))
    if not num_match:
        return "", currency
    raw_num = num_match.group(0)
    # normalize separators
    value_norm = raw_num.replace(",", "").replace(" ", "")
    return value_norm, currency


def is_noise_title(title: str) -> bool:
    if not title:
        return True
    low = title.lower()
    noise_patterns = [
        r'check each product page',
        r'price and other details may vary',
        r'price may vary',
        r'check product page',
        r'now what else do you need',
        r'for other buying options',
        r'price and other details',
        r'click to see price',
        r'price not available',
    ]
    for p in noise_patterns:
        if re.search(p, low):
            return True
    # very short or clearly navigation text
    if len(low) < 20 and not re.search(r'\d', low):
        return True
    return False


def extract_price_from_title(title: str):
    """Try to extract a price candidate from the title text.
    Prefer explicit 'price is Rs. 29' constructs; otherwise fall back to first currency match.
    Returns (value_norm, currency) or ("", "").
    """
    if not title:
        return "", ""
    low = title
    # prefer explicit 'price is' patterns
    m = re.search(r'(?:price\s*(?:is|:)?\s*)([A-Za-z₹$€£¥₨\.]?\s*[\d,\.]+)', low, flags=re.IGNORECASE)
    if m:
        return extract_price_value(m.group(1))

    # try 'Rs. 29' like patterns anywhere
    cur_match = re.search(r'(PKR|Rs\.?|INR|₹|USD|\$|EUR|€|GBP|£|JPY|¥|CNY|₨)\s*[\d,\.]+', low, flags=re.IGNORECASE)
    if cur_match:
        return extract_price_value(cur_match.group(0))

    # try any standalone number with 'rs' nearby
    num_match = re.search(r'([\d,\.]+)\s*(rs|pkr|inr)?', low, flags=re.IGNORECASE)
    if num_match:
        # if there's no explicit currency, prefer empty currency but return number
        return num_match.group(1).replace(',', ''), ''

    return "", ""

def normalize_price(raw: Dict[str, Any], source: str) -> Dict[str, Any]:
    title = (raw.get("title") or "").strip()
    price_text = (raw.get("price") or "").strip()
    price_value, currency = extract_price_value(price_text)

    # Fallback: if no price found, try extracting from title unless title is noisy
    if not price_value and title and not is_noise_title(title):
        pv, cur = extract_price_from_title(title)
        if pv:
            price_value, currency = pv, (cur or currency)
    return {
        "title": title,
        "price": price_text,
        "link": ((raw.get("link") or raw.get("url") or "")).strip(),
        "price_value": price_value,
        "currency": (currency or raw.get("currency") or "").strip(),
        "source": (source or "").strip(),
    }

async def robust_playwright_launch(p, max_attempts=2):
    """Robust browser launch with connection recovery"""
    for attempt in range(max_attempts):
        try:
            browser = await p.chromium.launch(
                headless=True,
                timeout=30000,
                args=[
                    "--no-sandbox",
                    "--disable-blink-features=AutomationControlled",
                    "--disable-dev-shm-usage",
                    "--disable-accelerated-2d-canvas",
                    "--no-first-run",
                    "--disable-gpu",
                    "--single-process"
                ]
            )
            return browser
        except Exception as e:
            if attempt == max_attempts - 1:
                raise
            print(f"[PRICE_BROWSER] Browser launch attempt {attempt + 1} failed: {e}")
            await asyncio.sleep(2 ** attempt)

async def wait_for_product_content(page, host):
    """Wait for product-related content to load"""
    product_selectors = {
        "daraz": ['.gridItem--Yd0sa', '[data-qa-locator="product-item"]', '.c5TXIP'],
        "amazon": ['[data-component-type="s-search-result"]', '.s-result-item'],
        "generic": ['[class*="product"]', '[class*="item"]', '[class*="card"]']
    }
    
    selectors = product_selectors.get(host, product_selectors["generic"])
    
    for selector in selectors:
        try:
            await page.wait_for_selector(selector, timeout=15000, state="attached")
            return True
        except Exception:
            continue
    
    return False

# -----------------------------
# Dynamic browser scraper
# -----------------------------

async def scrape_with_browser(url: str, limit: int = 5, semaphore=None) -> List[Dict[str, Any]]:
    # Use provided semaphore or fallback to shared semaphore
    if semaphore is None:
        semaphore = scrape_semaphore

    print(f"🔍 [PRICE_SEMAPHORE_DEBUG] Using semaphore with value: {getattr(semaphore, '_value', 'unknown')}")

    host = (urlparse(url).hostname or "").lower()
    results: List[Dict[str, Any]] = []

    if not url.startswith(('http://', 'https://')):
        url = 'https://' + url

    # Acquire semaphore for the entire scraping session
    async with semaphore:
        print(f"[price_scraper_debug] Starting scrape for {url}")

        for global_attempt in range(2):
            browser = None
            try:
                async with async_playwright() as p:
                    browser = await robust_playwright_launch(p)
                    context = await browser.new_context(
                        user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                                    "Chrome/122.0.0.0 Safari/537.36"),
                        viewport={"width": 1920, "height": 1080}
                    )

                    # Better resource blocking using async handler
                    async def _route_handler(route):
                        try:
                            if route.request.resource_type in {"image", "font", "media"}:
                                await route.abort()
                            else:
                                await route.continue_()
                        except Exception:
                            try:
                                await route.continue_()
                            except Exception:
                                pass

                    # --- FIX: await registration in async wrapper ---
                    await context.route("**/*", _route_handler)

                    page = await context.new_page()
                    page.set_default_timeout(25000)
                    page.set_default_navigation_timeout(40000)

                    try:
                        await goto_with_retry(page, url, timeout=40000, tries=2)

                        # remove overlays and cookie banners quickly
                        try:
                            await page.evaluate("""() => {
                                document.querySelectorAll('.cookie-consent, .cookie-banner, .popup, .overlay, .dismiss, .modal, .subscribe, .banner, .login-prompt').forEach(el => el.remove());
                                document.querySelectorAll('[style*="position:fixed"], [style*="position: absolute"]').forEach(el => { try { el.style.display = 'none'; } catch(e){}});
                            }""")
                        except Exception:
                            pass

                        # slow scroll to trigger lazy-loaded prices
                        try:
                            await page.evaluate("""async () => {
                                const height = Math.max(document.body.scrollHeight || 2000, window.innerHeight);
                                const step = Math.max(Math.floor(height / 6), 300);
                                for (let y = 0; y < height; y += step) {
                                    window.scrollTo(0, y);
                                    await new Promise(r => setTimeout(r, 300));
                                }
                                window.scrollTo(0, 0);
                            }""")
                        except Exception:
                            pass

                        # wait briefly for product nodes
                        await page.wait_for_timeout(1200)

                        # Attempt JS-based extraction from page (more reliable than only using soup)
                        try:
                            if "daraz" in host:
                                js_res = await page.evaluate("""() => {
                                    const out = [];
                                    const cards = Array.from(document.querySelectorAll('[data-qa-locator="product-item"], .gridItem--Yd0sa, [data-qa-locator="product"]'));
                                    cards.forEach(card => {
                                        try {
                                            const titleEl = card.querySelector('[data-qa-locator="product-title"], .c16H9d, .title, a[title]') || card.querySelector('a');
                                            const priceEl = card.querySelector('.c13VH6, .c3gUW0, .c3KeDq, [class*="price"], [data-price], [itemprop="price"]');
                                            const linkEl = card.querySelector('a[href]');
                                            const title = titleEl ? titleEl.innerText.trim() : '';
                                            let price = '';
                                            if (priceEl) {
                                                price = priceEl.innerText.trim() || priceEl.getAttribute('data-price') || priceEl.getAttribute('content') || '';
                                            }
                                            const link = linkEl ? (linkEl.href || linkEl.getAttribute('href')) : '';
                                            if (title) out.push({title, price, link});
                                        } catch(e){}
                                    });
                                    return out.slice(0, 30);
                                }""")
                            elif "amazon" in host:
                                # Ensure common price nodes are present before extracting
                                try:
                                    await page.wait_for_selector('.a-price .a-offscreen, .a-price-whole, .a-offscreen', timeout=5000)
                                except Exception:
                                    # allow fallback extraction even if wait fails
                                    pass

                                js_res = await page.evaluate("""() => {
                                    const out = [];
                                    const cards = Array.from(document.querySelectorAll('[data-component-type="s-search-result"], .s-result-item'));
                                    cards.forEach(card => {
                                        try {
                                            if (card.querySelector('.s-sponsored-label-info-icon')) return;
                                            const titleEl = card.querySelector('h2 a span, .a-size-medium.a-color-base.a-text-normal, .a-text-normal');
                                            // prefer offscreen price (Amazon renders visible price into an offscreen span)
                                            let priceEl = card.querySelector('.a-price .a-offscreen') || card.querySelector('.a-color-price') || card.querySelector('.a-offscreen');
                                            // fallback compose whole + fraction
                                            if (!priceEl) {
                                                const whole = card.querySelector('.a-price-whole');
                                                const frac = card.querySelector('.a-price-fraction');
                                                if (whole) {
                                                    const wholeText = whole.innerText.trim();
                                                    const fracText = frac ? ('.' + frac.innerText.trim()) : '';
                                                    priceEl = { innerText: wholeText + fracText };
                                                }
                                            }
                                            const linkEl = card.querySelector('h2 a.a-link-normal, a.a-link-normal.s-no-outline, h2 a');
                                            const title = titleEl ? titleEl.innerText.trim() : '';
                                            const price = priceEl ? (priceEl.innerText || (priceEl.textContent || '')).trim() : '';
                                            let link = '';
                                            if (linkEl) link = linkEl.href || linkEl.getAttribute('href') || '';
                                            // normalize relative links
                                            if (link && link.startsWith('/')) link = 'https://www.amazon.com' + link;
                                            if (title) out.push({title, price, link});
                                        } catch(e){}
                                    });
                                    return out.slice(0, 30);
                                }""")
                            else:
                                js_res = await page.evaluate("""() => {
                                    const out = [];
                                    const cards = Array.from(document.querySelectorAll('[class*="product"], [class*="item"], [class*="card"], a[href*="/product/"], a[href*="/p/"]'));
                                    cards.forEach(card => {
                                        try {
                                            const title = (card.innerText || '').trim().split('\\n')[0];
                                            const priceEl = card.querySelector('[class*="price"], [itemprop="price"], [data-price]') || card;
                                            const price = priceEl ? (priceEl.innerText || '').trim() : '';
                                            const linkEl = card.querySelector('a[href]');
                                            const link = linkEl ? (linkEl.href || linkEl.getAttribute('href')) : '';
                                            if (title && title.length > 5) out.push({title, price, link});
                                        } catch(e){}
                                    });
                                    return out.slice(0, 30);
                                }""")
                            # js_res is list of dicts {title, price, link}
                        except Exception:
                            js_res = []

                        # use JS extraction results if any
                        if js_res and isinstance(js_res, list):
                            for item in js_res:
                                if len(results) >= limit:
                                    break
                                title = (item.get('title') or '').strip()
                                price = (item.get('price') or '').strip()
                                link = (item.get('link') or '').strip()
                                if title:
                                    results.append({"title": title, "price": price, "link": link, "currency": "PKR" if "daraz" in host else "USD", "source": host})

                        # --- PRODUCT-PAGE FOLLOWUP: try a small number of detail-page fetches
                        try:
                            missing_items = [r for r in results if not (r.get("price") and any(ch.isdigit() for ch in r.get("price"))) and r.get("link")]
                            fetch_limit = 2
                            if missing_items and fetch_limit > 0:
                                for mi in missing_items[:fetch_limit]:
                                    detail_page = None
                                    try:
                                        detail_page = await context.new_page()
                                        await goto_with_retry(detail_page, mi["link"], timeout=30000, tries=2)
                                        await detail_page.wait_for_timeout(1200)
                                        try:
                                            await detail_page.evaluate("""() => {
                                                document.querySelectorAll('.cookie-consent, .cookie-banner, .popup, .overlay, .dismiss, .modal').forEach(el => el.remove());
                                            }""")
                                        except Exception:
                                            pass
                                        price_selectors = [
                                            '[data-price]', '[data-qa-locator="product-price"]', '[itemprop="price"]',
                                            '.pdp-price', '.pdp-price_price', '.price', '.price__amount', '.a-offscreen', '.a-price .a-offscreen'
                                        ]
                                        page_html = await detail_page.content()
                                        page_soup = BeautifulSoup(page_html, "html.parser")
                                        found_price_text = ""
                                        for sel in price_selectors:
                                            node = page_soup.select_one(sel)
                                            if node:
                                                found_price_text = node.get_text(" ", strip=True) or node.get("data-price") or node.get("content") or ""
                                                if found_price_text:
                                                    break
                                        if not found_price_text:
                                            try:
                                                js_val = await detail_page.evaluate("""(sels) => {
                                                    for (const s of sels) {
                                                        try {
                                                            const el = document.querySelector(s);
                                                            if (el) return (el.innerText || el.textContent || el.getAttribute('data-price') || '').trim();
                                                        } catch(e){}
                                                    }
                                                    return '';
                                                }""", price_selectors)
                                                if js_val:
                                                    found_price_text = js_val
                                            except Exception:
                                                pass
                                        if found_price_text:
                                            mi["price"] = found_price_text.strip()
                                        await detail_page.close()
                                    except Exception:
                                        try:
                                            if detail_page:
                                                await detail_page.close()
                                        except Exception:
                                            pass
                                        continue
                        except Exception:
                            pass

                        # Success - break global retry loop
                        if results:
                            print(f"✅ [PRICE_BROWSER] Found {len(results)} products on {host}")
                            break

                    except Exception as e:
                        print(f"[PRICE_BROWSER] Page processing attempt {global_attempt + 1} failed: {repr(e)}")
                        if global_attempt == 1:
                            raise
                        await asyncio.sleep(2 ** global_attempt)

            except Exception as e:
                print(f"[PRICE_BROWSER] Global attempt {global_attempt + 1} failed: {repr(e)}")
                if global_attempt == 1:
                    # Fallback to static scraping
                    try:
                        print("[PRICE_BROWSER] Falling back to static scraping...")
                        static_results = await scrape_static_prices(url, limit)
                        return [normalize_price(p, host) for p in static_results]
                    except Exception as static_err:
                        return [{"error": f"All methods failed: {type(static_err).__name__}: {static_err}"}]
                await asyncio.sleep(2 ** global_attempt)
            finally:
                if browser:
                    await browser.close()

    print(f"[price_scraping_debug] Final results count :{len(results)}")
    for i,result in enumerate(results):
        print(f"[price_scrape_debug] result {i} : {result.get('title','No title')} - price='{result.get('price','')}'")

    normalized = [normalize_price(p, host) for p in results]
    # Filter out clearly noisy titles that also lack price information
    filtered = [r for r in normalized if not (is_noise_title(r.get('title','')) and not r.get('price_value'))]
    return filtered[:limit]

# -----------------------------
# Static scraper
# -----------------------------

async def scrape_static_prices(url: str, limit: int = 5) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    try:
        r = req_get(url)
    except Exception as e:
        return [{"error": f"Request failed: {str(e)}"}]

    soup = BeautifulSoup(r.text, "html.parser")
    base_url = r.url or url
    host = (urlparse(base_url).hostname or "").lower()

    # More specific selectors to avoid navigation links
    product_indicators = [
        'a[href*="/products/"]',
        'a[href*="/product/"]',
        'a[href*="/item/"]',
        'a[href*="/p/"]',
        '[class*="product-card"] a',
        '[class*="item-card"] a'
    ]

    for sel in product_indicators:
        for a in soup.select(sel):
            if len(results) >= limit:
                break
            text = a.get_text(strip=True)
            href = a.get("href", "")
            
            # Filter out navigation/help links
            if (text and len(text) > 15 and 
                not any(nav_word in text.lower() for nav_word in ['sell', 'help', 'contact', 'customer', 'center'])):
                
                results.append({
                    "title": text,
                    "price": "",
                    "link": urljoin(base_url, href),
                    "currency": "PKR" if "daraz" in host else "USD",
                    "source": host
                })
        if len(results) >= limit:
            break

    normalized = [normalize_price(p, host) for p in results]
    filtered = [r for r in normalized if not (is_noise_title(r.get('title','')) and not r.get('price_value'))]
    return filtered[:limit]