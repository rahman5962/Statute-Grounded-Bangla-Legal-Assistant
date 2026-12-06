"""Citation-preserving Google web search for supplementary legal context."""

import json
import logging
import os
from http.client import HTTPException
from urllib.error import URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)

SEARCH_URL = "https://www.googleapis.com/customsearch/v1"
SEARCH_TIMEOUT_SECONDS = 4
MAX_WEB_RESULTS = 3
API_KEY_ENV = "GOOGLE_SEARCH_API_KEY"
ENGINE_ID_ENV = "GOOGLE_SEARCH_ENGINE_ID"


def _parse_search_results(payload: object) -> list[dict[str, str]]:
    if not isinstance(payload, dict):
        return []
    items = payload.get("items")
    if not isinstance(items, list):
        return []

    citations: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        title = item.get("title")
        url = item.get("link")
        snippet = item.get("snippet")
        if (
            not isinstance(title, str)
            or not title.strip()
            or not isinstance(url, str)
            or urlparse(url).scheme not in {"http", "https"}
        ):
            continue
        citations.append(
            {
                "title": " ".join(title.split())[:300],
                "url": url,
                "snippet": " ".join(snippet.split())[:1200]
                if isinstance(snippet, str)
                else "",
            }
        )
        if len(citations) >= MAX_WEB_RESULTS:
            break
    return citations


def _fetch_search_results(
    query: str,
    api_key: str,
    engine_id: str,
) -> list[dict[str, str]]:
    params = urlencode(
        {
            "key": api_key,
            "cx": engine_id,
            "q": query,
            "num": MAX_WEB_RESULTS,
            "fields": "items(title,link,snippet)",
        }
    )
    request = Request(
        f"{SEARCH_URL}?{params}",
        headers={
            "Accept": "application/json",
            "User-Agent": "StatuteGroundedLegalAssistant/1.0",
        },
    )
    with urlopen(request, timeout=SEARCH_TIMEOUT_SECONDS) as response:
        if response.status != 200:
            raise URLError(f"Search provider returned HTTP {response.status}")
        payload = json.loads(response.read().decode("utf-8", errors="replace"))
    return _parse_search_results(payload)


def search_web(query: str) -> dict[str, object]:
    """Search the public web with the question only; callers must not pass PDF text."""
    api_key = os.getenv(API_KEY_ENV)
    engine_id = os.getenv(ENGINE_ID_ENV)
    if not api_key or not engine_id:
        return {
            "status": "unavailable",
            "message": (
                "ইন্টারনেট অনুসন্ধান কনফিগার করা নেই। GOOGLE_SEARCH_API_KEY এবং "
                "GOOGLE_SEARCH_ENGINE_ID সেট করুন; স্থানীয় আইন/PDF অনুসন্ধান সচল আছে।"
            ),
            "citations": [],
        }

    try:
        citations = _fetch_search_results(query.strip(), api_key, engine_id)
    except (
        HTTPException,
        TimeoutError,
        URLError,
        OSError,
        json.JSONDecodeError,
    ) as exc:
        logger.warning(
            "Supplementary web search unavailable (%s)",
            type(exc).__name__,
        )
        return {
            "status": "unavailable",
            "message": (
                "ইন্টারনেট অনুসন্ধান এই মুহূর্তে পাওয়া যায়নি। স্থানীয় আইন/PDF "
                "সূত্রগুলো আলাদাভাবে দেখুন।"
            ),
            "citations": [],
        }

    if not citations:
        return {
            "status": "no_results",
            "message": "সাধারণ ওয়েবে এই প্রশ্নের জন্য কোনো ফল পাওয়া যায়নি।",
            "citations": [],
        }
    return {
        "status": "success",
        "message": (
            "সাধারণ ওয়েবের তথ্য স্বতন্ত্রভাবে যাচাই করা হয়নি; আইনি সিদ্ধান্তের আগে "
            "সরকারি আইন/মূল নথির সঙ্গে মিলিয়ে নিন।"
        ),
        "citations": citations,
    }
