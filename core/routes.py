from flask import Blueprint, request, jsonify, current_app
from .scraper import strategies_vendor
from .integrate import QueryIntegrator
import asyncio
from urllib.parse import urlparse, urljoin
import re

main = Blueprint("main", __name__)

ALIAS_MAP = {
    "links": "link",
    "link": "link",
    "url": "link",
    "price": "item_price",
    "item": "item_price",
    "item_price": "item_price",
}

def normalize_metadata_fields(fields):
    """Normalize user-asked metadata (handles 'links only', 'just links', etc.)."""
    if not fields:
        return []
    norm = []
    for f in fields:
        if not isinstance(f, str):
            continue
        s = f.strip().lower()
        tokens = re.findall(r"[a-z_]+", s)
        mapped = [ALIAS_MAP.get(t, t) for t in tokens]
        # prefer canonical 'item_price' if any price-related token present
        if "item_price" in mapped:
            norm.append("item_price")
            continue
        if "link" in mapped:
            norm.append("link")
            continue
        norm.extend(mapped)
    out = []
    for x in norm:
        if x not in out:
            out.append(x)
    return out

def filter_job_items_by_fields(vendor_results, metadata_fields, domain: str = None):
    """Filter job items within vendor results based on requested metadata fields."""
    if not isinstance(vendor_results, list):
        return vendor_results
    
    filtered_vendors = []
    for vendor in vendor_results:
        if not isinstance(vendor, dict):
            filtered_vendors.append(vendor)
            continue
            
        # Copy vendor info
        filtered_vendor = {
            "vendor": vendor.get("vendor"),
            "url": vendor.get("url"),
        }
        
        # Filter the job items
        items = vendor.get("results", [])
        if not metadata_fields or not items:
            filtered_vendor["results"] = items
        else:
            filtered_items = []
            for item in items:
                if not isinstance(item, dict):
                    filtered_items.append(item)
                    continue
                
                # Include company only for job_search domain
                include_company = (domain == "job_search")
                if include_company:
                    filtered_item = {
                        "title": item.get("title", "No title"),
                        "company": item.get("company", "Company not specified"),
                    }
                else:
                    filtered_item = {
                        "title": item.get("title", "No title"),
                    }
                
                # Add requested metadata fields with fallback messages
                for field in metadata_fields:
                    if field == "link":
                        filtered_item["link"] = item.get("link", "No link available")
                    elif field == "salary":
                        filtered_item["salary"] = item.get("salary", "No salary information")
                    elif field == "location":
                        filtered_item["location"] = item.get("location", "Location not specified")
                    elif field == "item_price":
                        # scrapers use 'price' key internally — map to requested 'item_price'
                        filtered_item["item_price"] = item.get("price", item.get("item_price", "No price information"))
                    else:
                        # For any other field
                        filtered_item[field] = item.get(field, f"No {field} information")
                
                filtered_items.append(filtered_item)
            
            filtered_vendor["results"] = filtered_items
        
        filtered_vendors.append(filtered_vendor)
    
    return filtered_vendors

@main.route("/")
def home():
    return jsonify("welcome to query parser")

@main.route("/query", methods=["GET", "POST"])
def query():
    payload = request.get_json(silent=True) or {}
    user_query = payload.get("query") or request.form.get("query", "")

    if not user_query:
        return jsonify({"error": "query parameter required"}), 400

    # Initialize QueryIntegrator once
    integrator = getattr(current_app, "integrator", None)
    if integrator is None:
        integrator = QueryIntegrator()
        current_app.integrator = integrator

    result = integrator.integrate_all(user_query)
    print("🔍 [METADATA_DEBUG] Full integration result:")
    for i, segment in enumerate(result["segments"]):
        print(f"   Segment {i}:")
        print(f"     Domain: {segment.get('domain')}")
        print(f"     Text: {segment.get('text')}")
        print(f"     Metadata Fields: {segment.get('metadata_fields')}")
        print(f"     Entities: {segment.get('entities')}")

    all_results = asyncio.run(strategies_vendor.handle_all_segments(result["segments"]))
    final_result = {}

    for segment_results in all_results:
        domain = segment_results.get("domain")
        metadata_fields = segment_results.get("metadata_fields", [])
        
        print(f"🔍 [ROUTES] Processing {domain}:")
        print(f"   Metadata fields: {metadata_fields}")
        print(f"   Raw segment_results keys: {segment_results.keys()}")
    
        if "results" in segment_results:
            vendor_results = segment_results["results"]
            print(f"   Number of vendor results: {len(vendor_results)}")
            
            for i, vendor_result in enumerate(vendor_results):
                vendor_name = vendor_result.get('vendor', 'Unknown')
                items = vendor_result.get('results', [])
                print(f"   Vendor {i}: {vendor_name}")
                print(f"      Items found: {len(items)}")
                
                # Show detailed item info with metadata
                for j, item in enumerate(items[:3]):  # Show first 3
                    print(f"      Item {j}: {item.get('title', 'No title')}")
                    # Show all metadata fields for this item
                    for field in metadata_fields:
                        value = item.get(field, f"No {field} found")
                        print(f"         {field.capitalize()}: {value}")

        # Filter the results based on metadata fields
        raw_vendor_results = segment_results.get("results", [])
        filtered_vendors = filter_job_items_by_fields(raw_vendor_results, metadata_fields)
        
        final_result[domain] = {
            "query": segment_results.get("query", ""),
            "metadata_fields": metadata_fields,
            "vendors": filtered_vendors,
            "timestamp": segment_results.get("timestamp", "")
        }

    return jsonify({
        "query": result["corrected_query"],
        "segments": result["segments"],
        "results": final_result
    })