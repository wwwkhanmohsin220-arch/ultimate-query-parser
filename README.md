# Ultimate Query Parser

Ultimate Query Parser is a Flask-based natural-language query parser and scraper router. It corrects user queries, detects domains such as jobs or products, extracts metadata fields, and routes segmented requests to vendor scraping strategies.

## Features

- Natural-language query correction
- Domain and metadata extraction
- Query segmentation for multi-intent requests
- Flask `/query` API endpoint
- Vendor scraping strategy layer
- Small local keyword and vocabulary dictionaries
- Optional n8n integration through HTTP requests

## Setup

1. Create and activate a virtual environment.
2. Install dependencies:

```powershell
pip install -r requirements.txt
```

3. Optional: copy `.env.example` to `.env` and fill only the credentials you need.
4. Run the API:

```powershell
python main.py
```

The app starts a Flask server and exposes:

- `GET /`
- `POST /query` with JSON body `{ "query": "..." }`

## Private Files

The repo intentionally excludes local runtime data and secrets:

- `.env`
- `env/`, `venv/`, `.venv/`
- `http_cache.sqlite`
- `core/secrets/`
- `.vscode/`
- `__pycache__/`
- `core/tempCodeRunnerFile.py`
