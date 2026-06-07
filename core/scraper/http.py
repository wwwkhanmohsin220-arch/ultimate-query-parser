import time,os
from requests_cache import CachedSession
from typing import Optional,Dict,List,Any
from urllib.parse import urlparse


UA=os.getenv("SCRAPER_UA") or (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0 Safari/537.36 "
    "(compatible; JobScraper/0.2; +mailto:you@example.com)"
)


def base_headers(ua:Optional[str]=None,lang:str="en-US,en;q=0.9") -> Dict[str,str]:
    return {
        "User-Agent": ua or UA,
        "Accept": "text/html,application/json,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": lang,
        "Accept-Encoding": "gzip, deflate, br",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
    }
# Per-domain header overrides:
# Some APIs (e.g. Greenhouse, Lever, SmartRecruiters) expect specific headers like
# "Accept: application/json" or custom "Origin" values to return proper JSON responses.
# DOMAIN_OVERRIDES lets req_get() automatically apply the right headers based on hostname,
# keeping scraper code clean and avoiding repeated header logic.

DOMAIN_OVERRIDES: Dict[str, Dict[str, str]] = {
    # 🧑‍💼 JOB/ATS APIs
    "boards-api.greenhouse.io": {"Accept": "application/json"},
    "api.lever.co": {"Accept": "application/json"},
    "api.smartrecruiters.com": {
        "Accept": "application/json",
        "Referer": "https://www.smartrecruiters.com",
    },
    "jobs.ashbyhq.com": {"Accept": "application/json"},

    # 🛍️ E-COMMERCE APIs
    "fakestoreapi.com": {"Accept": "application/json"},
    "dummyjson.com": {"Accept": "application/json"},
    "api.bestbuy.com": {
        "Accept": "application/json",
        "Referer": "https://www.bestbuy.com",
    },
    "api.ebay.com": {"Accept": "application/json"},
    "api.openai-store.com": {"Accept": "application/json"},

    # 🌦️ WEATHER APIs
    "api.openweathermap.org": {
        "Accept": "application/json",
        # "Authorization": f"Bearer {os.getenv('WEATHER_API_KEY')}",  # optional
    },
    "api.weatherapi.com": {"Accept": "application/json"},
    "api.met.no": {
        "User-Agent": "JobScraper/0.2 (contact: you@example.com)",
        "Accept": "application/json",
    },

    # 📰 NEWS / INFO APIs
    "newsapi.org": {
        "Accept": "application/json",
        # "Authorization": f"Bearer {os.getenv('NEWS_API_KEY')}",
    },
    "content.guardianapis.com": {"Accept": "application/json"},
}
domain_overrides=DOMAIN_OVERRIDES


s=CachedSession(
    "http_cache",expire_after=300,url_expire_after={
          r".*/sitemap.*": 3600,
        r".*/careers.*": 600,
        r".*/product/.*": 120,
    }
)


def req_get(url:str,headers:Optional[Dict[str,Any]]=None,params=None,Timeout:int=20,retries:int=5):
    h=base_headers()
    host=(urlparse(url).hostname or "").lower()
    if host in domain_overrides:
        h.update(domain_overrides[host])
    if headers:
        h.update(headers)
    backoff=1.0

    for attempt in range(retries):
        r=s.get(url,params=params,headers=h,timeout=Timeout)
        if r.status_code in(429,500,502,503,504):
            time.sleep(backoff)
            backoff*=2
            continue
        if r.status_code==200:
            try:

                data=r.json()
                if not data:
                    s.cache.delete_url(r.url)
            except Exception:
                if not r.text.strip():
                    s.cache.delete_url(r.url)
        

        r.raise_for_status()
        return r
    r.raise_for_status()
    return r


