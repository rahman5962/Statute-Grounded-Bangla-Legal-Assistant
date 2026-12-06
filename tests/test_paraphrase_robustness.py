from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

import main  # noqa: E402
import query_normalizer  # noqa: E402
from query_normalizer import normalize_query  # noqa: E402


CASES = [
    ("labour_law", "boss ami 2 mas dhore beton dey nai ki korbo"),
    ("labour_law", "my employer fired me without notice"),
    ("labour_law", "can my company cut my pay for being late"),
    ("labour_law", "আমাকে ছাঁটাই করেছে নোটিশ ছাড়া"),
    ("labour_law", "gratuity kivabe hisab hoy"),
    ("labour_law", "উৎসবের ছুটির বেতন পাব কি"),
    ("labour_law", "who is responsible for factory fire safety"),
    ("labour_law", "কারখানার ভবন ও যন্ত্রপাতির নিরাপত্তার দায়িত্ব কার"),
    ("labour_law", "worker grievance procedure"),
    ("labour_law", "আমার বেতন দুই মাস ধরে আটকে রেখেছে"),
    ("consumer_rights", "shop sold me rotten fruit"),
    ("consumer_rights", "the shopkeeper took 50 taka extra over MRP"),
    ("consumer_rights", "ডেলিভারি ম্যান ভুল জিনিস দিয়েছে"),
    ("consumer_rights", "দোকানে প্যাকেটের গায়ে লেখা দামের বেশি চাইলো"),
    ("consumer_rights", "dokandar bhejal khabar bikri koreche"),
    ("consumer_rights", "the store sold expired medicine"),
    ("consumer_rights", "shop does not display a price list"),
    ("consumer_rights", "I received a defective item and the seller refused warranty"),
    ("consumer_rights", "আমার কেনা পণ্য নষ্ট, টাকা ফেরত চাই"),
    ("consumer_rights", "ওজনে কম দিয়েছে"),
    ("cyber_law", "someone is threatening me online"),
    ("cyber_law", "my nagad pin was stolen and money gone"),
    ("cyber_law", "unauthorized computer access"),
    ("cyber_law", "preserving digital information during cyber investigation"),
    ("cyber_law", "আমার ফেসবুক আইডি হ্যাক করেছে"),
    ("cyber_law", "কেউ OTP নিয়ে বিকাশ থেকে টাকা চুরি করেছে"),
    ("cyber_law", "someone used my account without permission"),
    ("cyber_law", "how do I preserve a screenshot as evidence"),
    ("cyber_law", "cybercrime FIR GD complaint"),
    ("cyber_law", "ডিজিটাল তথ্য সংরক্ষণ করে সাইবার তদন্ত"),
]


class _SemanticCollection:
    def __init__(self, domain: str, title: str, distance: float = 0.2) -> None:
        self.domain = domain
        self.title = title
        self.distance = distance
        self.query_text = ""

    def count(self) -> int:
        return 1

    def query(self, **kwargs):
        self.query_text = kwargs["query_texts"][0]
        assert kwargs["where"] == {"domain": self.domain}
        return {
            "documents": [["passage: grounded statute text"]],
            "metadatas": [[
                {
                    "domain": self.domain,
                    "domain_bn": self.domain,
                    "act_name": self.domain,
                    "chapter": "",
                    "section_number": "1",
                    "section_title": self.title,
                    "legal_status": "Active",
                    "source_legal_status": "Active",
                    "amendment_provenance": "",
                }
            ]],
            "distances": [[self.distance]],
        }


@pytest.mark.parametrize(("domain", "query"), CASES)
def test_plain_language_queries_return_their_legal_domain(
    monkeypatch: pytest.MonkeyPatch,
    domain: str,
    query: str,
) -> None:
    normalized = normalize_query(query, llm_query="")
    topics = main._matched_topic_rules(
        query,
        {domain},
        normalization=normalized,
    )
    matching_markers = [
        marker
        for _, markers in topics
        for marker in markers
    ]
    title = " ".join(matching_markers) or f"{domain} statute"
    monkeypatch.setattr(
        main,
        "get_vector_collection",
        lambda: _SemanticCollection(domain, title),
    )

    result = main._run_search(
        main.SearchRequest(query=query, domain="all"),
        log_success=False,
        normalization=normalized,
    )

    assert result["status"] == "success"
    assert result["results"][0]["domain"] == domain


def test_unrelated_question_abstains_without_vector_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        main,
        "get_vector_collection",
        lambda: pytest.fail("unrelated questions must not search a legal domain"),
    )

    result = main._run_search(
        main.SearchRequest(query="who won the cricket match", domain="all"),
        log_success=False,
    )

    assert result["status"] != "success"
    assert result["results"] == []


def test_unrelated_question_in_selected_domain_abstains_after_semantic_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[bool] = []

    def query_collection():
        calls.append(True)
        return _SemanticCollection("labour_law", "Employment benefits", 0.9)

    monkeypatch.setattr(main, "get_vector_collection", query_collection)

    result = main._run_search(
        main.SearchRequest(
            query="who won the cricket match",
            domain="labour_law",
        ),
        log_success=False,
    )

    assert calls == [True]
    assert result["status"] != "success"
    assert result["results"] == []


def test_unmatched_legal_paraphrase_uses_semantic_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    query = "my employer withheld compensation for my family"
    collection = _SemanticCollection("labour_law", "Employment benefits", 0.4)
    monkeypatch.setattr(
        main,
        "get_vector_collection",
        lambda: collection,
    )

    result = main._run_search(
        main.SearchRequest(query=query, domain="all"),
        log_success=False,
    )

    assert result["status"] == "success"
    assert result["results"][0]["domain"] == "labour_law"
    assert collection.query_text.startswith("query: ")
    assert "ক্ষতিপূরণ" in collection.query_text


def test_unmatched_legal_paraphrase_abstains_above_distance_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    query = "my employer withheld compensation for my family"
    monkeypatch.setattr(
        main,
        "get_vector_collection",
        lambda: _SemanticCollection("labour_law", "Employment benefits", 0.9),
    )

    result = main._run_search(
        main.SearchRequest(query=query, domain="all"),
        log_success=False,
    )

    assert result["status"] != "success"
    assert result["results"] == []


def test_optional_llm_receives_only_the_user_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_query = "my employer withheld my salary"
    pdf_text = "PRIVATE PDF evidence: employee salary details"
    requests: list[tuple[bytes, float]] = []

    def fake_urlopen(request, timeout: float):
        requests.append((request.data, timeout))
        return io.BytesIO(
            json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "domain": "labour_law",
                                        "keywords_bn": ["বকেয়া মজুরি"],
                                        "keywords_en": ["unpaid wages"],
                                    }
                                )
                            }
                        }
                    ]
                }
            ).encode("utf-8")
        )

    monkeypatch.setenv("LLM_API_KEY", "test-token")
    monkeypatch.setattr(query_normalizer.urllib.request, "urlopen", fake_urlopen)

    result = normalize_query(
        f"{user_query}\n{pdf_text}",
        llm_query=user_query,
    )

    assert len(requests) == 1
    body, timeout = requests[0]
    assert user_query.encode() in body
    assert pdf_text.encode() not in body
    assert timeout == 5
    assert result["domain_hint"] == "labour_law"


def test_optional_llm_failure_falls_back_to_dictionary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_API_KEY", "test-token")

    def failed_request(*args, **kwargs):
        raise TimeoutError("test timeout")

    monkeypatch.setattr(query_normalizer.urllib.request, "urlopen", failed_request)

    result = normalize_query("boss amar beton dey nai")

    assert result["domain_hint"] == "labour_law"
    assert "বেতন" in result["text_bn"]
