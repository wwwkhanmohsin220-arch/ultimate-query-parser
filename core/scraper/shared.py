# shared.py
import asyncio

# Global semaphore to limit concurrent browser instances
Global_scrape_semaphore = asyncio.Semaphore(4)