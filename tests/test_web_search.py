from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

import main  # noqa: E402
import web_search  # noqa: E402


def test_search_results_reject_unsafe_links_and_limit_to_three() -> None:
    payload = {
        "items": [
            {
                "title": "Official law",
                "link": "https://example.com/law",
                "snippet": "A legal source.",
            },
            {"title": "Unsafe link", "link": "javascript:alert(1)"},
            {"title": "Second result", "link": "https://example.com/2"},
            {"title": "Third result", "link": "https://example.com/3"},
            {"title": "Fourth result", "link": "https://example.com/4"},
        ]
    }

    results = web_search._parse_search_results(payload)
    assert results == [
        {
            "title": "Official law",
            "url": "https://example.com/law",
            "snippet": "A legal source.",
        },
        {"title": "Second result", "url": "https://example.com/2", "snippet": ""},
        {"title": "Third result", "url": "https://example.com/3", "snippet": ""},
    ]


def test_search_api_returns_cited_web_results_for_the_question(monkeypatch) -> None:
    query = "ওভারটাইম কাজ করলে অতিরিক্ত মজুরি কীভাবে হিসাব হবে?"
    calls: list[str] = []
    statute_result = {
        "domain": "labour_law",
        "section_number": "১০৮",
        "section_title": "অধিকাল কর্মের জন্য অতিরিক্ত ভাতা",
        "content": "অধিকাল কর্মের জন্য অতিরিক্ত ভাতা।",
        "legal_status": "Active",
        "confidence": 80,
    }
    web_result = {
        "status": "success",
        "message": "সাধারণ ওয়েবের তথ্য স্বতন্ত্রভাবে যাচাই করা হয়নি।",
        "citations": [
            {
                "title": "Web source",
                "url": "https://example.com/law",
                "snippet": "Supplementary source excerpt.",
            }
        ],
    }
    monkeypatch.setattr(
        main,
        "_run_search",
        lambda request, **kwargs: {"status": "success", "results": [statute_result]},
    )
    monkeypatch.setattr(main, "classify_case_type", lambda results: "test")
    monkeypatch.setattr(
        main,
        "search_web",
        lambda text: calls.append(text) or web_result,
    )

    result = main.api_search(main.SearchRequest(query=query))

    assert calls == [query]
    assert result["web_search"] == web_result
    assert result["results"][0]["section_number"] == "১০৮"


def test_missing_google_credentials_are_reported(monkeypatch) -> None:
    monkeypatch.delenv(web_search.API_KEY_ENV, raising=False)
    monkeypatch.delenv(web_search.ENGINE_ID_ENV, raising=False)

    result = web_search.search_web("public legal question")

    assert result["status"] == "unavailable"
    assert web_search.API_KEY_ENV in result["message"]
    assert result["citations"] == []


def test_failed_web_search_is_returned_as_a_visible_warning(
    monkeypatch,
) -> None:
    monkeypatch.setenv(web_search.API_KEY_ENV, "test-key")
    monkeypatch.setenv(web_search.ENGINE_ID_ENV, "test-engine")

    def fail_search(
        query: str,
        api_key: str,
        engine_id: str,
    ) -> list[dict[str, str]]:
        raise TimeoutError("timed out")

    monkeypatch.setattr(
        web_search,
        "_fetch_search_results",
        fail_search,
    )

    result = web_search.search_web("public legal question")

    assert result["status"] == "unavailable"
    assert "ইন্টারনেট অনুসন্ধান" in result["message"]
    assert result["citations"] == []


def test_google_search_request_uses_query_and_configured_credentials(
    monkeypatch,
) -> None:
    requested_urls: list[str] = []

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_value, traceback):
            return None

        def read(self) -> bytes:
            return json.dumps(
                {
                    "items": [
                        {
                            "title": "Bangladesh law",
                            "link": "https://example.com/law",
                            "snippet": "Public search result.",
                        }
                    ]
                }
            ).encode()

    def open_request(request, timeout):
        requested_urls.append(request.full_url)
        return FakeResponse()

    monkeypatch.setattr(web_search, "urlopen", open_request)

    citations = web_search._fetch_search_results(
        "public legal question",
        "test-key",
        "test-engine",
    )

    params = parse_qs(urlsplit(requested_urls[0]).query)
    assert params == {
        "key": ["test-key"],
        "cx": ["test-engine"],
        "q": ["public legal question"],
        "num": ["3"],
        "fields": ["items(title,link,snippet)"],
    }
    assert citations == [
        {
            "title": "Bangladesh law",
            "url": "https://example.com/law",
            "snippet": "Public search result.",
        }
    ]
