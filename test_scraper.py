import asyncio
from core.scraper import strategies_vendor

async def test_dynamic_scrapers():
    print("🔹 Testing dynamic (browser) scrape from LinkedIn...")
    linkedin_results = await strategies_vendor.scrape_jobs_browser("https://www.linkedin.com/jobs/search/?keywords=python%20developer")
    if linkedin_results:
        print("✅ LinkedIn Results:")
        for r in linkedin_results[:5]:
            print(r)
    else:
        print("❌ No LinkedIn results found.")

    print("\n🔹 Testing dynamic (browser) scrape from Indeed...")
    indeed_results = await strategies_vendor.scrape_jobs_browser("https://pk.indeed.com/jobs?q=python+developer&l=Lahore")
    if indeed_results:
        print("✅ Indeed Results:")
        for r in indeed_results[:5]:
            print(r)
    else:
        print("❌ No Indeed results found.")

    print("\n🔹 Testing dynamic (browser) scrape from Daraz...")
    daraz_results = await strategies_vendor.scrape_with_browser("https://www.daraz.pk/catalog/?q=android+phone")
    if daraz_results:
        print("✅ Daraz Results:")
        for r in daraz_results[:5]:
            print(r)
    else:
        print("❌ No Daraz results found.")

    print("\n🔹 Testing dynamic (browser) scrape from Amazon...")
    amazon_results = await strategies_vendor.scrape_with_browser("https://www.amazon.com/s?k=android+phone")
    if amazon_results:
        print("✅ Amazon Results:")
        for r in amazon_results[:5]:
            print(r)
    else:
        print("❌ No Amazon results found.")


async def test_static_scraper():
    print("\n🔹 Testing static scrape (Example: OLX)...")
    static_results = await strategies_vendor.scrape_static_prices("https://www.olx.com.pk/items/q-laptop")
    if static_results:
        print("✅ Static Results:")
        for r in static_results[:5]:
            print(r)
    else:
        print("❌ No static OLX results found.")


async def main():
    print("🚀 Starting Scraper Tests...\n")
    await test_dynamic_scrapers()
    await test_static_scraper()
    print("\n✅ All scraper tests completed.")


if __name__ == "__main__":
    asyncio.run(main())
