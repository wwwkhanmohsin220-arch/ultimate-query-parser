import asyncio
from urllib.parse import quote_plus, urlparse, parse_qs
from typing import List, Dict, Any
from datetime import datetime
import re
import traceback
from .http import req_get
from .job_scrape import scrape_jobs_browser, scrape_jobs_static
from .price_scrape import scrape_with_browser, scrape_static_prices
from pathlib import Path
import json
from word2number import w2n
from .shared import Global_scrape_semaphore

# ---------------- CLEANING FUNCTIONS ---------------- #

def load_metadata_keywords() -> dict:
    metadata_path = Path(__file__).parent.parent / "data" / "metadata_keyword.json"
    try:
        with open(metadata_path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        print(f"❌ Failed to load metadata keywords: {e}")
    return {}

metadata_keywords = load_metadata_keywords()

def extract_limit(entities: Dict[str, Any], default_limit: int = 5) -> int:
    if not entities or "numbers" not in entities:
        return default_limit
    numbers = entities.get("numbers", [])
    if not numbers:
        return default_limit
    if isinstance(numbers, list) and numbers:
        number_str = numbers[0]
    else:
        return default_limit

    try:
        if isinstance(number_str, str) and number_str.isdigit():
            return int(number_str)
        elif isinstance(number_str, str):
            return w2n.word_to_num(number_str)
        else:
            return default_limit
    except (ValueError, Exception):
        print("couldnt convert we failed u")
        return default_limit

def extract_limit_from_url(url: str, default: int = None) -> int:
    """Try to extract a numeric limit from query params or common URL/path patterns."""
    try:
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        for key in ('limit', 'size', 'count', 'per_page', 'page_size', 'num', 'n'):
            if key in qs and qs[key]:
                try:
                    return int(qs[key][0])
                except Exception:
                    pass
        # common path patterns: e.g. -10-jobs, /page/10, trailing number
        m = re.search(r'-(\d+)(?:-jobs|$)', url)
        if m:
            return int(m.group(1))
        m = re.search(r'/(?:page|p)/(\d+)', url)
        if m:
            return int(m.group(1))
        m = re.search(r'(\d+)(?=[^\d]*$)', url)  # trailing number
        if m:
            return int(m.group(1))
    except Exception:
        pass
    return default

def location_finder(query_text):
    match = re.search(r"\b(in|within|at|near)\s+(\w+)", query_text.lower())
    if match:
        found_location = match.group(2)
        return found_location
    return "remote"

def cleaning_function(query_text: str, metadata_fields: List[str], location_results=None, limit:int =None) -> str:
    print(f"🔍 [CLEANING] Original: '{query_text}'")
    print(f"🔍 [CLEANING] Metadata fields: {metadata_fields}")
    
    words = query_text.lower().split()
    
    important_short_terms = {
        'ai', 'ml', 'dl', 'it', 'ui', 'ux', 'js', 'ts', 'c#', 'php',
        'hr', 'qa', 'dev', 'ops', 'sql', 'api', 'aws', 'gcp', 'ceo'
    }
    
    noise_words = {
        'the', 'a', 'an', 'and', 'or', 'but', 'in', 'on', 'at', 'to', 'for',
        'of', 'with', 'by', 'is', 'are', 'was', 'were', 'be', 'been', 'being',
        'links', 'link', 'only', 'just', 'url', 'salary', 'price', 'cost', 'if',
        'jobs', 'job', 'high','give', 'me', 'looking', 'search', 'find', 'show', 'list',
        'available', 'open', 'position', 'positions', 'role', 'roles','whats the'
    }
    
    # ✅ FIXED: Convert metadata_keywords dict to flat set
    all_metadata_keywords = set()
    if metadata_keywords:
        for domain_keywords in metadata_keywords.values():
            if isinstance(domain_keywords, list):
                all_metadata_keywords.update([kw.lower() for kw in domain_keywords])
    
    # helper: detect numeric tokens (digits, ordinals, or word-numbers)
    def is_number_token(tok: str) -> bool:
        t = re.sub(r'[^\w-]', '', tok or "").lower()
        if not t:
            return False
        # match digits and ordinals like 5, 5th
        if re.match(r'^\d+(st|nd|rd|th)?$', t):
            return True
        # try converting word-numbers ("five", "twenty one")
        try:
            # w2n accepts multi-word strings; guard short tokens only
            w2n.word_to_num(t)
            return True
        except Exception:
            return False

    # Collect numeric tokens found in the user query (remove them even if limit detection failed)
    numeric_tokens_in_query = {w for w in words if is_number_token(w)}

    # Preserve numeric tokens that are clearly used as limits for job queries,
    # e.g. '15 jobs', 'jobs 15', '15 positions' — treat these as the requested limit
    preserved_numbers = set()
    try:
        low_q = query_text.lower()
        # number before job keyword: '15 jobs'
        preserved_numbers.update(re.findall(r"\b(\d+)\b\s*(?=\s*(?:jobs?|positions?|roles?)\b)", low_q))
        # number after job keyword: 'jobs 15'
        preserved_numbers.update(re.findall(r"(?<=\b(?:jobs?|positions?|roles?)\s)\b(\d+)\b", low_q))
    except Exception:
        preserved_numbers = set()

    if preserved_numbers:
        print(f"🔍 [CLEANING] Preserving numeric limits from query: {preserved_numbers}")

    # Remove preserved numbers from the numeric removal set so they stay in the cleaned query
    numeric_tokens_in_query = {tok for tok in numeric_tokens_in_query if tok not in preserved_numbers}

    # If the query explicitly contains the limit near job keywords (e.g. '15 jobs', 'jobs 15'),
    # preserve that numeric token so we don't strip the user's desired limit.
    keep_limit_token = False
    try:
        if limit is not None:
            # patterns: '15 jobs', 'jobs 15', '15 job', 'job 15'
            patt = re.compile(rf'\b({limit})\b\s+(?:jobs?|positions?|roles?)|\b(?:jobs?|positions?|roles?)\s+\b({limit})\b', flags=re.IGNORECASE)
            if patt.search(query_text):
                keep_limit_token = True
    except Exception:
        keep_limit_token = False
    
    # ✅ FIXED: Combine all removal criteria, avoid adding "None"
    # Don't remove the explicit limit token if it's adjacent to job keywords
    limit_tokens = ({str(limit)} if (limit is not None and not keep_limit_token) else set())
    all_words_to_remove = set(metadata_fields) | noise_words | all_metadata_keywords | limit_tokens | numeric_tokens_in_query
    if location_results:
        location_words = set(location_results.lower().split())
        all_words_to_remove |= location_words 
    
    cleaned_words = []
    for word in words:
        # keep important short terms or words not in removal set
        if word in important_short_terms or word not in all_words_to_remove:
            cleaned_words.append(word)
            current_query = " ".join(cleaned_words)
            print(f"🔍 [CLEANING] Added '{word}' → '{current_query}'")
        else:
            print(f"🔍 [CLEANING] Skipped '{word}' (metadata/noise/number)")
    
    # Join AFTER loop
    final_query = " ".join(cleaned_words)
    # remove any remaining standalone digits or ordinals and collapse spaces
    final_query = re.sub(r'\b\d+(st|nd|rd|th)?\b', '', final_query)
    final_query = re.sub(r'\s+', ' ', final_query).strip()
    print(f"🔍 [CLEANING] Final: '{final_query}'")
    return final_query

# ---------------- JOB STRATEGY ---------------- #

async def job_strategy(segment: Dict[str, Any]):
    async with Global_scrape_semaphore:
        print("🔒 [JOB_STRATEGY] Acquired semaphore - SEQUENTIAL MODE")
        
        query_text = segment.get("text", "")
        # ✅ FIXED: Get location from entities, not metadata_fields
        location_results = location_finder(query_text) or segment.get("entities",{}).get("location","remote")
        entities = segment.get("entities",{})
    
        metadata_fields = segment.get("metadata_fields", [])
        limit = extract_limit(entities, default_limit=5)
        print(f"limit is {limit}")
        
        cleaned_query = cleaning_function(query_text, metadata_fields, location_results, limit)
        print(f"[job_strategy] cleaned_query: '{cleaned_query}'")

        vendors = [
            {
                "name": "RemoteOK",
                "url": f"https://remoteok.com/remote-{quote_plus(cleaned_query)}-jobs",
                "dynamic": True,
                "priority": 1
            },
            {
                "name": "Indeed",
                "url": f"https://www.indeed.com/jobs?q={quote_plus(cleaned_query)}&l={quote_plus(location_results)}",
                "dynamic": True,
                "priority": 2
            },
            {
                "name": "LinkedIn",
                "url": f"https://www.linkedin.com/jobs/search/?keywords={quote_plus(cleaned_query)}&location={quote_plus(location_results)}",
                "dynamic": True,
                "priority": 3
            },
        ]

        # Sort vendors by priority
        vendors.sort(key=lambda x: x.get("priority", 99))
        # Allow vendor URL to override segment limit
        for v in vendors:
            v['limit'] = extract_limit_from_url(v['url'], default=limit)
        
        async def scrape_vendor(vendor, semaphore):
            try:
                print(f"🔗 [JOB_SCRAPER] Scraping: {vendor['url']}")
                effective_limit = vendor.get('limit', limit)
                if vendor["dynamic"]:
                    results = await scrape_jobs_browser(vendor["url"], limit=effective_limit, semaphore=semaphore)
                else:
                    results = await scrape_jobs_static(vendor["url"], limit=effective_limit)
                return {"vendor": vendor["name"], "url": vendor["url"], "results": results}
            except Exception as e:
                return {"vendor": vendor["name"], "url": vendor["url"], "error": str(e)}

        # SEQUENTIAL SCRAPING - One vendor at a time
        all_results = []
        for i, vendor in enumerate(vendors):
            print(f"🔄 [{i+1}/{len(vendors)}] Scraping {vendor['name']}...")
            
            result = await scrape_vendor(vendor, Global_scrape_semaphore)
            all_results.append(result)
            
            # Add delay between vendors (except after the last one)
            if i < len(vendors) - 1:
                delay = 4  # 4 seconds between job vendors
                print(f"⏳ Waiting {delay}s before next job vendor...")
                await asyncio.sleep(delay)
        
        print("🔓 [JOB_STRATEGY] Released semaphore")

        return {
            "domain": "job_search",
            "query": query_text,
            "timestamp": datetime.utcnow().isoformat(),
            "vendors": [v["name"] for v in vendors],
            "metadata_fields": metadata_fields, 
            "results": all_results,
        }

# ---------------- PRICE STRATEGY ---------------- #

async def price_strategy(segment: Dict[str, Any]):
    async with Global_scrape_semaphore:
        print("🔒 [PRICE_STRATEGY] Acquired semaphore - SEQUENTIAL MODE")
        
        try:
            query_text = segment.get("text", "")
            metadata_fields = segment.get("metadata_fields", [])
            entities = segment.get("entities", {})
            limit = extract_limit(entities, default_limit=3)
            print(f"limit is {limit}")
            
            cleaned_query = cleaning_function(query_text, metadata_fields, location_results=None, limit=limit)
            print(f"[price_strategy] cleaned_query: '{cleaned_query}'")

            vendors = [
                {
                    "name": "Daraz",
                    "url": f"https://www.daraz.pk/catalog/?q={quote_plus(cleaned_query)}",
                    "dynamic": True,
                    "priority": 1
                },
                {
                    "name": "Amazon",
                    "url": f"https://www.amazon.com/s?k={quote_plus(cleaned_query)}",
                    "dynamic": True,
                    "priority": 2
                }
            ]

            # Sort vendors by priority
            vendors.sort(key=lambda x: x.get("priority", 99))
            # Allow vendor URL to override segment limit
            for v in vendors:
                v['limit'] = extract_limit_from_url(v['url'], default=limit)
            
            async def scrape_vendor(vendor, semaphore):
                try:
                    print(f"🔗 [PRICE_SCRAPER] Scraping: {vendor['url']}")
                    effective_limit = vendor.get('limit', limit)
                    if vendor["dynamic"]:
                        results = await scrape_with_browser(vendor["url"], limit=effective_limit, semaphore=semaphore)
                    else:
                        results = await scrape_static_prices(vendor["url"], limit=effective_limit)
                    print(f"[PRICE_SCRAPER] {vendor['name']} returned {len(results)} results")
                    return {"vendor": vendor["name"], "url": vendor["url"], "results": results}
                except Exception as e:
                    print(f"[PRICE_SCRAPER] {vendor['name']} error: {str(e)}")
                    return {"vendor": vendor["name"], "url": vendor["url"], "error": str(e)}

            # SEQUENTIAL SCRAPING - One vendor at a time
            all_results = []
            for i, vendor in enumerate(vendors):
                print(f"🔄 [{i+1}/{len(vendors)}] Scraping {vendor['name']}...")
                
                result = await scrape_vendor(vendor, Global_scrape_semaphore)
                all_results.append(result)
                
                # Add delay between vendors (except after the last one)
                if i < len(vendors) - 1:
                    delay = 3  # 3 seconds between price vendors
                    print(f"⏳ Waiting {delay}s before next price vendor...")
                    await asyncio.sleep(delay)
            
            print(f"📊 [PRICE_STRATEGY] Final vendor count: {len(all_results)}")
            print("🔓 [PRICE_STRATEGY] Released semaphore")

            return {
                "domain": "price_search",
                "query": query_text,
                "timestamp": datetime.utcnow().isoformat(),
                "vendors": [v["name"] for v in vendors],
                "metadata_fields": metadata_fields, 
                "results": all_results,
            }
        except Exception as e:
            print(f"❌ [PRICE_STRATEGY] Critical error: {str(e)}")
            traceback.print_exc()
            print("🔓 [PRICE_STRATEGY] Released semaphore (error)")
            return {
                "domain": "price_search",
                "query": query_text,
                "error": str(e),
                "results": []
            }

# ---------------- DOMAIN REGISTRY ---------------- #

DOMAIN_HANDLERS = {
    "job_search": job_strategy,
    "price_search": price_strategy,
}

# ---------------- SEGMENT HANDLERS ---------------- #

async def handle_segment(segment: Dict[str, Any]):
    domain = segment.get("domain")
    handler = DOMAIN_HANDLERS.get(domain)
    if handler:
        return await handler(segment)
    return {"domain": domain, "query": segment.get("text", ""), "results": []}

async def handle_all_segments(segments: List[Dict[str, Any]]):
    """Process segments sequentially - job search first, then price search"""
    print("🔄 [HANDLE_SEGMENTS] Starting sequential processing...")
    
    # Separate job and price segments
    job_segments = [s for s in segments if s.get("domain") == "job_search"]
    price_segments = [s for s in segments if s.get("domain") == "price_search"]
    
    all_results = []
    
    # 🚀 PROCESS JOB SEARCH FIRST (most important)
    if job_segments:
        print("🚀 [HANDLE_SEGMENTS] Processing JOB segments first...")
        job_results = await asyncio.gather(*[handle_segment(s) for s in job_segments])
        all_results.extend(job_results)
        print("✅ [HANDLE_SEGMENTS] Job segments completed")
    
    # ⏳ Add delay between job and price searches
    if job_segments and price_segments:
        print("⏳ [HANDLE_SEGMENTS] Waiting 5 seconds before price search...")
        await asyncio.sleep(5)
    
    # 💰 PROCESS PRICE SEARCH SECOND
    if price_segments:
        print("💰 [HANDLE_SEGMENTS] Processing PRICE segments...")
        price_results = await asyncio.gather(*[handle_segment(s) for s in price_segments])
        all_results.extend(price_results)
        print("✅ [HANDLE_SEGMENTS] Price segments completed")
    
    print("🎯 [HANDLE_SEGMENTS] All segments processed sequentially")
    return all_results