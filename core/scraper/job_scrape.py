from typing import List, Dict, Any
from urllib.parse import urlparse, urljoin
from bs4 import BeautifulSoup
from .http import req_get
from datetime import datetime
from patchright.async_api import async_playwright
from difflib import get_close_matches
import traceback
import asyncio
from .shared import Global_scrape_semaphore as scrape_semaphore
import os
from pathlib import Path

# ---------------- LinkedIn storage / login helpers ---------------- #
LINKEDIN_STORAGE = Path(__file__).parent.parent / "secrets" / "linkedin_state.json"

async def _save_storage_state(context, path: str):
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        await context.storage_state(path=path)
        print(f"✅ [LINKEDIN] Saved storage state to {path}")
    except Exception as e:
        print(f"❌ [LINKEDIN] Failed to save storage state: {e}")

async def programmatic_linkedin_login(context, email: str, password: str, storage_path: str = None) -> bool:
    """
    Attempt programmatic LinkedIn login in the given context.
    Returns True if login appears successful and storage state was saved (if storage_path provided).
    """
    try:
        page = await context.new_page()
        await page.goto("https://www.linkedin.com/login", wait_until="domcontentloaded", timeout=30000)
        await page.wait_for_timeout(1000)
        # Fill username
        try:
            await page.fill('input[id="username"], input[name="session_key"], input[name="username"]', email)
            await page.fill('input[id="password"], input[name="session_password"]', password)
        except Exception:
            # Try alternate selectors
            await page.evaluate(f'''() => {{
                document.querySelector('input[id="username"]')?.value = "{email}";
                document.querySelector('input[id="password"]')?.value = "{password}";
            }}''')
        # Click submit
        try:
            await page.click('button[type="submit"], button[aria-label*="Sign in"], button[aria-label*="Sign In"]')
        except Exception:
            # fallback: press Enter on password field
            try:
                await page.press('input[type="password"]', 'Enter')
            except Exception:
                pass

        # wait for navigation or UI change
        await page.wait_for_timeout(4000)
        # Heuristics: no password input and url not containing /login
        cur = (page.url or "").lower()
        pw = await page.query_selector("input[type=password]")
        if "/login" not in cur and not pw:
            print("✅ [LINKEDIN] Login appears successful.")
            if storage_path:
                await _save_storage_state(context, storage_path)
            await page.close()
            return True
        else:
            print(f"❌ [LINKEDIN] Login check failed: url={cur}, password_input_present={bool(pw)}")
            await page.screenshot(path="linkedin_login_attempt.png").catch(lambda e: None) if hasattr(page, "screenshot") else None
            await page.close()
            return False
    except Exception as e:
        print(f"❌ [LINKEDIN] Programmatic login exception: {e}")
        return False

# ---------------- existing helpers / scrapers ---------------- #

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

def smart_extract(card, selectors: list, fallback_keywords: list = []) -> str:
    # Try explicit CSS selectors first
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

    # Fuzzy fallback on class names
    try:
        if hasattr(card, "find_all"):
            for tag in card.find_all(True):
                classes = tag.get("class") or []
                if not classes:
                    continue
                for keyword in fallback_keywords:
                    if not isinstance(keyword, str):
                        continue
                    close = get_close_matches(
                        keyword.lower(), [str(c).lower() for c in classes], n=1, cutoff=0.6
                    )
                    if close:
                        txt = tag.get_text(strip=True)
                        if txt:
                            return txt
    except Exception:
        pass

    # Text contains any of the keywords
    try:
        for text in getattr(card, "stripped_strings", []):
            s = str(text)
            if any(isinstance(word, str) and word.lower() in s.lower() for word in fallback_keywords):
                return s
    except Exception:
        pass

    return ""

def _normalize_job(raw: Dict[str, Any], source: str) -> Dict[str, Any]:
    return {
        "title": (raw.get("title") or "").strip(),
        "company": (raw.get("company") or "").strip(),
        "location": (raw.get("location") or "").strip(),
        "link": ((raw.get("link") or raw.get("url") or "")).strip(),
        "source": source,
    }

async def robust_playwright_launch(p, max_attempts=2, headless=True):
    """Robust browser launch with connection recovery"""
    for attempt in range(max_attempts):
        try:
            browser = await p.chromium.launch(
                headless=headless,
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
            print(f"[JOB_BROWSER] Browser launch attempt {attempt + 1} failed: {e}")
            await asyncio.sleep(2 ** attempt)

async def wait_for_any_selectors(page, selectors, timeout=15000):
    """Wait for any of multiple selectors to appear"""
    for selector in selectors:
        try:
            await page.wait_for_selector(selector, timeout=timeout, state="attached")
            return True
        except Exception:
            continue
    return False

async def wait_for_job_content(page, host):
    """Wait for job-related content to load"""
    job_selectors = {
        "linkedin": [
            ".jobs-search__results-list", 
            ".base-card", 
            "[data-entity-urn*='job']",
            "li.jobs-search-results__list-item"
        ],
        "indeed": [
            "#mosaic-provider-jobcards", 
            "div.job_seen_beacon", 
            "div.jobsearch-SerpJobCard",
            "[data-tn-component='organicJob']"
        ],
        "generic": [
            "[class*='job']", 
            "[class*='career']", 
            "a[href*='job']", 
            "a[href*='career']",
            "[class*='vacancy']"
        ]
    }
    
    selectors = job_selectors.get(host, job_selectors["generic"])
    return await wait_for_any_selectors(page, selectors, timeout=20000)

async def scrape_jobs_static(url: str, limit: int = 5) -> List[Dict[str, Any]]:
    try:
        r = req_get(url)
    except Exception as e:
        return [{"error": f"Request failed: {str(e)}"}]

    soup = BeautifulSoup(r.text, "html.parser")
    base_url = r.url or url
    host = (urlparse(base_url).hostname or "").lower()

    jobs: List[Dict[str, Any]] = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        text = a.get_text(strip=True)
        if not text:
            continue
        path = urlparse(href).path.lower()
        if any(x in path for x in ["/job", "/career", "/position", "/vacancy"]):
            link = href if href.startswith("http") else urljoin(base_url, href)
            jobs.append({
                "title": text,
                "company": "",
                "location": "",
                "link": link,
            })
            if len(jobs) >= limit:
                break

    return [_normalize_job(j, host) for j in jobs]


async def scrape_jobs_browser(url: str, limit: int = 5, semaphore=None) -> List[Dict[str, Any]]:
    print(f"🔍 [DEBUG_SCRAPE_JOBS] URL: {url}")
    print(f"🔍 [DEBUG_SCRAPE_JOBS] Host: {(urlparse(url).hostname or '').lower()}")
    print(f"🔍 [DEBUG_SCRAPE_JOBS] Limit: {limit}")
    
    # Use provided semaphore or fallback to shared semaphore
    if semaphore is None:
        semaphore = scrape_semaphore
    
    print(f"🔍 [SEMAPHORE_DEBUG] Using semaphore with value: {getattr(semaphore, '_value', 'unknown')}")
    
    async with semaphore:  # ✅ FIXED: Use the passed semaphore
        host = (urlparse(url).hostname or "").lower()
        results: List[Dict[str, Any]] = []

        # Enhanced URL validation
        if not url.startswith(('http://', 'https://')):
            url = 'https://' + url

        for global_attempt in range(3):  # Global retry loop
            browser = None
            try:
                async with async_playwright() as p:
                    # If programmatic headful login explicitly requested via env, launch headful,
                    # otherwise run headless for scraping (login attempt will be tried headless first).
                    headful_login = os.getenv("LINKEDIN_LOGIN_HEADFUL", "0") == "1"
                    browser = await robust_playwright_launch(p, headless=not headful_login)
                    
                    # Determine storage state path (env overrides default)
                    storage_file = os.getenv("LINKEDIN_STORAGE_PATH")
                    if not storage_file and LINKEDIN_STORAGE.exists():
                        storage_file = str(LINKEDIN_STORAGE)

                    context_kwargs = dict(
                        user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                                    "Chrome/122.0.0.0 Safari/537.36"),
                        viewport={"width": 1366, "height": 768},
                        locale="en-US",
                        timezone_id="America/New_York",
                        extra_http_headers={  # ✅ MOVED INSIDE THE CONTEXT CREATION
                            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
                            "Accept-Language": "en-US,en;q=0.9",
                            "Accept-Encoding": "gzip, deflate, br",
                            "DNT": "1",
                            "Connection": "keep-alive",
                            "Upgrade-Insecure-Requests": "1",
                            "Sec-Fetch-Dest": "document",
                            "Sec-Fetch-Mode": "navigate",
                            "Sec-Fetch-Site": "none",
                        }
                    )

                    # Create context, prefer storage state when present
                    if storage_file:
                        try:
                            context = await browser.new_context(storage_state=storage_file, **context_kwargs)
                            print(f"🔐 [LINKEDIN] Reusing storage state: {storage_file}")
                        except Exception as e:
                            print(f"⚠️ [LINKEDIN] Failed to load storage state {storage_file}: {e}")
                            context = await browser.new_context(**context_kwargs)
                    else:
                        context = await browser.new_context(**context_kwargs)

                    # Add stealth init script
                    await context.add_init_script("""
                        // Remove webdriver property
                        delete navigator.__proto__.webdriver;
                        
                        // Mock plugins
                        Object.defineProperty(navigator, 'plugins', {
                            get: () => [1, 2, 3, 4, 5],
                        });
                        
                        // Mock languages
                        Object.defineProperty(navigator, 'languages', {
                            get: () => ['en-US', 'en'],
                        });
                    """)

                    # Smarter resource blocking
                    await context.route("**/*", lambda route: (
                        route.abort() if route.request.resource_type in {"image", "font", "media"} else route.continue_()
                    ))

                    # If LinkedIn and no storage file, try programmatic login if credentials provided
                    if "linkedin" in host and not storage_file:
                        email = os.getenv("LINKEDIN_EMAIL")
                        password = os.getenv("LINKEDIN_PASSWORD")
                        if email and password:
                            print("🔐 [LINKEDIN] Attempting programmatic login with provided credentials...")
                            logged_in = await programmatic_linkedin_login(context, email, password, storage_path=str(LINKEDIN_STORAGE))
                            if logged_in:
                                # If login worked, continue; otherwise proceed but will detect sign-in modal later
                                print("🔐 [LINKEDIN] Programmatic login success; continuing scraping")
                            else:
                                if headful_login:
                                    print("🔐 [LINKEDIN] Programmatic login failed even in headful mode, consider manual storage creation.")
                                else:
                                    print("🔐 [LINKEDIN] Programmatic login failed; set LINKEDIN_LOGIN_HEADFUL=1 to try headful login or create storage manually.")

                    page = await context.new_page()
                    page.set_default_timeout(30000)
                    page.set_default_navigation_timeout(45000)

                    try:
                        await goto_with_retry(page, url, tries=2, timeout=45000)
                        
                        # ✅ LINKEDIN SPECIFIC DEBUGGING + ATTEMPT TO BYPASS SIGN-IN MODAL
                        if "linkedin" in host:
                            page_title = await page.title()
                            print(f"🔍 [LINKEDIN_DEBUG] Page title: {page_title}")
                            print(f"🔍 [LINKEDIN_DEBUG] Current URL: {page.url}")

                            # quick helper to try closing modal/overlay
                            async def try_close_linkedin_modal(p):
                                # common close selectors
                                close_selectors = [
                                    'button[aria-label="Close"]',
                                    'button.artdeco-modal__dismiss',
                                    '.artdeco-modal__dismiss',
                                    'button[aria-label="Dismiss"]',
                                    '.signin-modal button',
                                    '.auth-wall button',
                                    '.modal__content button',
                                    '.close-icon', '.close'
                                ]
                                for sel in close_selectors:
                                    try:
                                        el = await p.query_selector(sel)
                                        if el:
                                            await el.click()
                                            await p.wait_for_timeout(800)
                                    except Exception:
                                        continue

                                # try pressing Escape
                                try:
                                    await p.keyboard.press("Escape")
                                    await p.wait_for_timeout(500)
                                except Exception:
                                    pass

                                # remove modal/backdrop DOM nodes as a last resort
                                try:
                                    await p.evaluate("""() => {
                                        const selectors = ['.profile-login', '.auth-wall', '.signin-modal', '.modal__content', '.artdeco-modal', '.authwall'];
                                        selectors.forEach(s => {
                                            document.querySelectorAll(s).forEach(el => el.remove());
                                        });
                                        // remove overlays/backdrops
                                        document.querySelectorAll('[class*="overlay"], [class*="backdrop"]').forEach(el => el.remove());
                                    }""")
                                    await p.wait_for_timeout(600)
                                except Exception:
                                    pass

                            # If a modal is present try to close/bypass it first
                            password_input = await page.query_selector("input[type=password]")
                            modal = await page.query_selector(".profile-login, .auth-wall, .signin-modal, .modal__content")
                            if password_input or modal:
                                print("⚠️ [LINKEDIN_DEBUG] Sign-in modal detected — attempting automated dismissal")
                                await try_close_linkedin_modal(page)
                                # re-evaluate presence
                                password_input = await page.query_selector("input[type=password]")
                                modal = await page.query_selector(".profile-login, .auth-wall, .signin-modal, .modal__content")
                                if password_input or modal:
                                    # still blocked — save screenshot for debugging then abort
                                    print("❌ [LINKEDIN_DEBUG] Modal still present after dismissal attempts, aborting LinkedIn scrape")
                                    try:
                                        await page.screenshot(path="linkedin_blocked.png")
                                        print("📸 [LINKEDIN_DEBUG] Screenshot saved as linkedin_blocked.png")
                                    except Exception as screenshot_error:
                                        print(f"📸 [LINKEDIN_DEBUG] Could not take screenshot: {screenshot_error}")
                                    await page.close()
                                    await context.close()
                                    await browser.close()
                                    return []
                                else:
                                    print("✅ [LINKEDIN_DEBUG] Modal removed — continuing scraping")
                            else:
                                print("🔍 [LINKEDIN_DEBUG] No sign-in modal detected")
                        
                        # Wait for job content with improved detection
                        content_found = await wait_for_job_content(page, host)
                        if not content_found:
                            print(f"[JOB_BROWSER] No job content detected on {host}, proceeding anyway...")

                        await page.wait_for_timeout(3000)  # Allow final JS execution

                        html = await page.content()
                        soup = BeautifulSoup(html, "html.parser")

                        # Site-specific selectors
                        if "linkedin" in host:
                            cards = soup.select(".base-card, li.jobs-search-results__list-item, [data-entity-urn*='job']")
                            sel_title = ["h3", "a.job-card-list__title", ".base-search-card__title"]
                            sel_company = ["h4", ".base-search-card__subtitle", ".base-search-card__info"]
                            sel_location = [".job-search-card__location", ".job-search-card__location"]
                            sel_link = "a.base-card__full-link, a.job-card-container__link"

                        elif "indeed" in host:
                            cards = soup.select("div.job_seen_beacon, div.jobsearch-SerpJobCard, [data-tn-component='organicJob']")
                            sel_title = ["h2.jobTitle", "span[title]", "a.jcs-JobTitle"]
                            sel_company = ["span.companyName", "[data-company-name]"]
                            sel_location = ["div.companyLocation", "pre[class*='location']","span[class*='location']","div[class*='location']"]
                            sel_link = "a[data-jk], a.jcs-JobTitle, h2.jobTitle a"

                        else:
                            cards = soup.select("a[href*='job'], [class*='job'], [class*='career']")
                            sel_title = ["h2", "h3", "h4", ".title", ".job-title"]
                            sel_company = [".company", ".employer", ".organization"]
                            sel_location = [".location", ".address", ".place"]
                            sel_link = "a"

                        # Fallback if no cards found with specific selectors
                        if not cards:
                            cards = soup.find_all(["div", "li", "article", "section"])
                            if not cards:
                                cards = soup.find_all("a", href=True)

                        for card in cards[:limit * 3]:  # Collect more for filtering
                            try:
                                title = smart_extract(card, sel_title, ["developer", "engineer", "manager", "analyst", "specialist"])
                                company = smart_extract(card, sel_company, ["company", "organization", "employer"])
                                location = smart_extract(card, sel_location, ["remote", "lahore", "karachi", "islamabad", "location"])

                                link = ""
                                try:
                                    if isinstance(sel_link, str):
                                        link_tag = card.select_one(sel_link)
                                    else:
                                        # Find any link in the card
                                        link_tag = card.select_one("a[href]")
                                    
                                    if link_tag and link_tag.get("href"):
                                        href = link_tag["href"]
                                        if href.startswith("/"):
                                            link = urljoin(f"https://{host}", href)
                                        elif href.startswith("http"):
                                            link = href
                                        else:
                                            link = urljoin(url, href)
                                except Exception:
                                    pass

                                # Only add if we have meaningful data
                                if title or company or (link and "job" in link.lower()):
                                    results.append({
                                        "title": title or "",
                                        "company": company or "",
                                        "location": location or "",
                                        "link": link or "",
                                        "source": host
                                    })
                            except Exception:
                                continue

                        # Fallback: anchors with job-related keywords
                        if len(results) < 2:
                            for a in soup.find_all("a", href=True):
                                if len(results) >= limit:
                                    break
                                href_lower = a["href"].lower()
                                text = a.get_text(strip=True)
                                
                                if any(keyword in href_lower for keyword in ["job", "career", "vacancy", "position"]) and text:
                                    link = a["href"]
                                    if not link.startswith("http"):
                                        link = urljoin(url, link)
                                    
                                    results.append({
                                        "title": text,
                                        "company": "",
                                        "location": "",
                                        "link": link,
                                        "source": host
                                    })

                        # Success - break global retry loop
                        if results:
                            break

                    except Exception as e:
                        print(f"[JOB_BROWSER] Page processing attempt {global_attempt + 1} failed: {repr(e)}")
                        if global_attempt == 2:  # Last attempt
                            raise
                        await asyncio.sleep(2 ** global_attempt)

            except Exception as e:
                print(f"[JOB_BROWSER] Global attempt {global_attempt + 1} failed: {repr(e)}")
                if global_attempt == 2:  # Final attempt failed
                    # Fallback to static scraping
                    try:
                        print("[JOB_BROWSER] Falling back to static scraping...")
                        static_results = await scrape_jobs_static(url, limit)
                        return [_normalize_job(j, host) for j in static_results]
                    except Exception as static_err:
                        return [{"error": f"All methods failed: {type(static_err).__name__}: {static_err}"}]
                
                await asyncio.sleep(3 ** global_attempt)  # Exponential backoff
            finally:
                if browser:
                    await browser.close()

        # Dedupe by link
        if results:
            seen = set()
            uniq = []
            for r in results:
                link = (r.get("link") or "").strip()
                if not link or link in seen:
                    continue
                seen.add(link)
                uniq.append(r)
            results = uniq
        # Before returning, add:
            print(f"✅ [JOB_SCRAPER] Returning {len(results)} jobs for {host}")
            for i, job in enumerate(results[:3]):  # Show first 3
                print(f"   Job {i}: {job.get('title', 'No title')} - {job.get('company', 'No company')}")
        return [_normalize_job(j, host) for j in results[:limit]]