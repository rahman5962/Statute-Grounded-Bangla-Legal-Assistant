from __future__ import annotations

import io
import re
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

import database  # noqa: E402
import main  # noqa: E402


class MemoryDocumentCollection:
    def __init__(self) -> None:
        self.records: dict[str, tuple[str, dict[str, Any]]] = {}

    @staticmethod
    def _matches(metadata: dict[str, Any], where: dict[str, Any]) -> bool:
        if "$and" in where:
            return all(
                MemoryDocumentCollection._matches(metadata, item)
                for item in where["$and"]
            )
        return all(
            value.get("$in", []) and metadata.get(key) in value["$in"]
            if isinstance(value, dict)
            else metadata.get(key) == value
            for key, value in where.items()
        )

    def count(self) -> int:
        return len(self.records)

    def get(
        self,
        *,
        where: dict[str, Any],
        limit: int,
        include: list[str],
    ) -> dict[str, list[Any]]:
        matching = [
            (text, metadata)
            for text, metadata in self.records.values()
            if self._matches(metadata, where)
        ][:limit]
        return {
            "documents": [item[0] for item in matching],
            "metadatas": [item[1] for item in matching],
        }

    def upsert(
        self,
        *,
        ids: list[str],
        documents: list[str],
        metadatas: list[dict[str, Any]],
    ) -> None:
        for item_id, text, metadata in zip(ids, documents, metadatas):
            self.records[item_id] = (text, metadata)

    def delete(
        self,
        *,
        where: dict[str, Any] | None = None,
        ids: list[str] | None = None,
    ) -> None:
        for item_id, (_, metadata) in list(self.records.items()):
            if (ids and item_id in ids) or (
                where and self._matches(metadata, where)
            ):
                del self.records[item_id]


class MemoryStatuteCollection:
    sections = [
        {
            "domain": "labour_law",
            "domain_bn": "বাংলাদেশ শ্রম আইন, ২০০৬",
            "act_name": "Bangladesh Labour Act, 2006",
            "section_number": "১০৮",
            "section_title": "Overtime and working hours",
            "legal_status": "Active",
            "content": "Workers are entitled to additional wages for overtime work.",
            "terms": {"overtime", "working", "hours", "wages", "additional"},
        },
        {
            "domain": "labour_law",
            "domain_bn": "বাংলাদেশ শ্রম আইন, ২০০৬",
            "act_name": "Bangladesh Labour Act, 2006",
            "section_number": "২৬",
            "section_title": "Termination of employment",
            "legal_status": "Active",
            "content": "Employment termination and notice provisions.",
            "terms": {"employment", "termination", "dismissal", "notice", "worker"},
        },
        {
            "domain": "consumer_rights",
            "domain_bn": "ভোক্তা অধিকার সংরক্ষণ আইন, ২০০৯",
            "act_name": "Consumer Rights Protection Act, 2009",
            "section_number": "৪০",
            "section_title": "Selling above printed price",
            "legal_status": "Active",
            "content": "A seller must not charge above the printed price.",
            "terms": {"consumer", "retailer", "mrp", "printed", "price", "overcharge"},
        },
        {
            "domain": "consumer_rights",
            "domain_bn": "ভোক্তা অধিকার সংরক্ষণ আইন, ২০০৯",
            "act_name": "Consumer Rights Protection Act, 2009",
            "section_number": "৪৫",
            "section_title": "Failure to deliver promised goods",
            "legal_status": "Active",
            "content": "A seller must deliver the promised product or service.",
            "terms": {"consumer", "seller", "failed", "delivery", "undelivered", "refund"},
        },
        {
            "domain": "cyber_law",
            "domain_bn": "সাইবার সুরক্ষা আইন, ২০২৬",
            "act_name": "Cyber Security Act, 2026",
            "section_number": "১৮",
            "section_title": "Unauthorized access to a computer system",
            "legal_status": "Active",
            "content": "Unauthorized access and hacking of a computer account.",
            "terms": {"cyber", "unauthorized", "computer", "access", "account", "hacking"},
        },
    ]

    def __init__(self) -> None:
        self.queries: list[str] = []
        self.searched_domains: set[str] = set()

    def count(self) -> int:
        return len(self.sections)

    def query(
        self,
        *,
        query_texts: list[str],
        n_results: int,
        include: list[str],
        where: dict[str, Any] | None = None,
    ) -> dict[str, list[list[Any]]]:
        self.queries.append(query_texts[0])
        self.searched_domains.update(section["domain"] for section in self.sections)
        ignored = {"the", "and", "for", "with", "what", "is", "of", "a", "to"}
        query_terms = set(re.findall(r"[a-z0-9]+", query_texts[0].casefold())) - ignored
        ranked = []
        for section in self.sections:
            overlap = len(query_terms & section["terms"])
            similarity = 0.85 if overlap >= 2 else 0.30 if overlap else 0.05
            ranked.append((similarity, section))
        ranked.sort(key=lambda item: (-item[0], item[1]["section_number"]))
        selected = ranked[:n_results]
        return {
            "documents": [[section["content"] for _, section in selected]],
            "metadatas": [
                [
                    {key: value for key, value in section.items() if key != "terms"}
                    for _, section in selected
                ]
            ],
            "distances": [[1.0 - score for score, _ in selected]],
        }


def create_text_pdf(text: str) -> bytes:
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_reference = writer._add_object(font)
    page = writer.add_blank_page(width=612, height=792)
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_reference})}
    )
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    content = DecodedStreamObject()
    content.set_data(f"BT /F1 12 Tf 50 750 Td ({escaped}) Tj ET".encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(content)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def register_and_login(client: TestClient) -> int:
    password = "test-password-123"
    response = client.post(
        "/api/register",
        json={
            "full_name": "PDF Test",
            "email": "pdf-any-document@example.test",
            "password": password,
            "confirm_password": password,
        },
    )
    assert response.status_code == 200
    response = client.post(
        "/api/login",
        json={"email": "pdf-any-document@example.test", "password": password},
    )
    assert response.status_code == 200
    return int(response.json()["user"]["id"])


@pytest.fixture
def pdf_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(main, "DOCUMENT_UPLOAD_DIR", tmp_path / "documents")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    documents = MemoryDocumentCollection()
    statutes = MemoryStatuteCollection()
    monkeypatch.setattr(main, "get_document_collection", lambda: documents)
    monkeypatch.setattr(main, "get_vector_collection", lambda: statutes)
    web_queries: list[str] = []
    monkeypatch.setattr(
        main,
        "search_web",
        lambda query: web_queries.append(query)
        or {"status": "no_results", "message": "", "citations": []},
    )
    with TestClient(main.app) as client:
        yield client, documents, statutes, web_queries


@pytest.mark.parametrize(
    ("filename", "text", "domain", "questions"),
    [
        (
            "payslip.pdf",
            "PAYSLIP Employee worked overtime hours. Employer did not pay overtime "
            "wages. Monthly salary excludes extra working hours.",
            "labour_law",
            [
                "Is unpaid overtime allowed?",
                "আমার ওভারটাইমের বেতন দেয়নি, কী করব?",
            ],
        ),
        (
            "termination.pdf",
            "TERMINATION NOTICE Your employment is terminated without notice. "
            "The employer dismisses the worker immediately.",
            "labour_law",
            [
                "Can they terminate me without notice?",
                "নোটিশ ছাড়া আমাকে চাকরি থেকে বাদ দিয়েছে, কী করব?",
            ],
        ),
        (
            "receipt.pdf",
            "SHOP RECEIPT MRP printed price 100 taka. The shop charged 150 taka, "
            "an extra 50 taka over the printed price.",
            "consumer_rights",
            [
                "Can the shop charge above the printed price?",
                "দোকান গায়ে লেখা দামের বেশি টাকা নিয়েছে, কী করব?",
            ],
        ),
        (
            "delivery.pdf",
            "ORDER STATUS Delivery failed. The seller sent a wrong item instead "
            "of the ordered product. Refund requested.",
            "consumer_rights",
            [
                "What can I do about the wrong item and failed delivery?",
                "ডেলিভারিতে ভুল জিনিস দিয়েছে, এখন কী করব?",
            ],
        ),
        (
            "bank-sms.pdf",
            "BANK SMS ALERT My online account was hacked by unauthorized access. "
            "An unknown transaction transferred money from the account.",
            "cyber_law",
            [
                "What should I do about unauthorized access and missing money?",
                "আমার অনলাইন অ্যাকাউন্টে অননুমোদিত প্রবেশ করে টাকা নিয়েছে, কী করব?",
            ],
        ),
        (
            "recipe.pdf",
            "RECIPE Mix flour, eggs, milk, sugar, and butter in a bowl. Bake the "
            "mixture until golden and serve with fruit.",
            "",
            [
                "What can I cook from this recipe?",
                "এই রেসিপিতে কী রান্না করা যায়?",
            ],
        ),
    ],
)
def test_any_pdf_uses_semantic_statutes_and_page_citations(
    pdf_client,
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
    text: str,
    domain: str,
    questions: list[str],
) -> None:
    client, documents, statutes, web_queries = pdf_client
    user_id = register_and_login(client)
    conversation_id = f"chat-{filename.replace('.', '-')}-123"
    uploaded = client.post(
        "/api/documents/upload",
        data={"user_id": user_id, "conversation_id": conversation_id},
        files={"file": (filename, create_text_pdf(text), "application/pdf")},
    )
    assert uploaded.status_code == 200, uploaded.text
    document_id = uploaded.json()["document"]["document_id"]
    original_normalize = main.normalize_query
    llm_inputs: list[str] = []

    def capture_normalization(query: str, *, llm_query: str | None = None):
        if llm_query:
            llm_inputs.append(llm_query)
            assert llm_query == query
        return original_normalize(query, llm_query=llm_query)

    monkeypatch.setattr(main, "normalize_query", capture_normalization)
    assert documents.count() > 0
    for query in questions:
        previous_query_count = len(statutes.queries)
        response = client.post(
            "/api/documents/analyze-case",
            json={
                "query": query,
                "domain": "all",
                "user_id": user_id,
                "conversation_id": conversation_id,
                "document_ids": [document_id],
            },
        )
        assert response.status_code == 200, response.text
        result = response.json()
        assert len(statutes.queries) >= previous_query_count + 3
        assert statutes.searched_domains == {
            "labour_law",
            "consumer_rights",
            "cyber_law",
        }
        assert result["status"] == "success"
        assert result["source_summary"]
        assert result["source_summary"][0]["filename"] == filename
        assert result["source_summary"][0]["page_number"] == 1
        if domain:
            assert any(item["domain"] == domain for item in result["results"])
            assert result["statute_citations"]
            assert result["statute_citations"][0]["pdf_trigger"]["page_number"] == 1
            assert result["statute_citations"][0]["pdf_trigger"]["filename"] == filename
            assert result["step_by_step_plan"]
            if re.search(r"[\u0980-\u09FF]", query):
                assert "নথিতে পাওয়া" in result["message"]
            else:
                assert "Relevant information" in result["message"]
        else:
            assert result["results"] == []
            assert result["statute_citations"] == []
            assert "No clear match" in result["message"]
            assert "স্পষ্ট মিল পাওয়া যায়নি" in result["message"]
    assert llm_inputs == questions
    assert web_queries == []
