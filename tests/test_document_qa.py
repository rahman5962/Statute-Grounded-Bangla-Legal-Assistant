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
import document_processing  # noqa: E402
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

    def upsert(
        self,
        *,
        ids: list[str],
        documents: list[str],
        metadatas: list[dict[str, Any]],
    ) -> None:
        for item_id, text, metadata in zip(ids, documents, metadatas):
            self.records[item_id] = (text, metadata)

    def count(self) -> int:
        return len(self.records)

    def get(
        self,
        *,
        where: dict[str, Any] | None = None,
        limit: int,
        include: list[str],
    ) -> dict[str, list[Any]]:
        matching = [
            (item_id, text, metadata)
            for item_id, (text, metadata) in self.records.items()
            if self._matches(metadata, where)
        ][:limit]
        return {
            "ids": [item[0] for item in matching],
            "documents": [item[1] for item in matching],
            "metadatas": [item[2] for item in matching],
        }

    def query(
        self,
        *,
        query_texts: list[str],
        n_results: int,
        where: dict[str, Any] | None = None,
        include: list[str],
    ) -> dict[str, list[list[Any]]]:
        ignored = {"the", "and", "for", "with", "what", "is", "of", "a", "to"}
        terms = set(re.findall(r"[a-z0-9]+", query_texts[0].casefold())) - ignored
        ranked = []
        for item_id, (text, metadata) in self.records.items():
            if not self._matches(metadata, where):
                continue
            text_terms = set(re.findall(r"[a-z0-9]+", text.casefold())) - ignored
            overlap = len(terms & text_terms)
            ranked.append((overlap, item_id, text, metadata))
        ranked.sort(key=lambda item: (-item[0], item[1]))
        selected = ranked[:n_results]
        distances = [0.15 if item[0] else 0.95 for item in selected]
        return {
            "ids": [[item[1] for item in selected]],
            "documents": [[item[2] for item in selected]],
            "metadatas": [[item[3] for item in selected]],
            "distances": [distances],
        }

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


def create_text_pdf(pages: list[str]) -> bytes:
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_reference = writer._add_object(font)
    for text in pages:
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject(
            {
                NameObject("/Font"): DictionaryObject(
                    {NameObject("/F1"): font_reference}
                )
            }
        )
        escaped_text = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        content = DecodedStreamObject()
        content.set_data(
            f"BT /F1 12 Tf 50 750 Td ({escaped_text}) Tj ET".encode("ascii")
        )
        page[NameObject("/Contents")] = writer._add_object(content)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def test_extraction_uses_ocr_for_garbled_bengali_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    garbled_text = " ".join(["অভি যোগ দা খি ল ফ র ম"] * 20)
    ocr_text = " ".join(["অনলাইন প্রতারণা অভিযোগটি যাচাই করুন"] * 12)

    class FakePage:
        def extract_text(self) -> str:
            return garbled_text

    class FakeReader:
        def __init__(self, content: io.BytesIO, strict: bool) -> None:
            self.is_encrypted = False
            self.pages = [FakePage()]

    monkeypatch.setattr(document_processing, "PdfReader", FakeReader)
    monkeypatch.setattr(
        document_processing,
        "_ocr_page",
        lambda content, page_number: ocr_text,
    )

    page_count, pages = document_processing.extract_pdf_pages(
        b"%PDF-1.4",
        max_pages=1,
    )

    assert page_count == 1
    assert pages == [(1, ocr_text)]


@pytest.fixture
def document_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(main, "DOCUMENT_UPLOAD_DIR", tmp_path / "documents")
    monkeypatch.setattr(
        main,
        "search_web",
        lambda query: {
            "status": "no_results",
            "message": "No test web results.",
            "citations": [],
        },
    )
    collection = MemoryDocumentCollection()
    monkeypatch.setattr(main, "get_document_collection", lambda: collection)
    with TestClient(main.app) as client:
        yield client, collection, tmp_path


def register_and_login(client: TestClient, suffix: str) -> int:
    email = f"{suffix}@example.test"
    password = "test-password-123"
    response = client.post(
        "/api/register",
        json={
            "full_name": f"Test {suffix}",
            "email": email,
            "password": password,
            "confirm_password": password,
        },
    )
    assert response.status_code == 200
    response = client.post(
        "/api/login",
        json={"email": email, "password": password},
    )
    assert response.status_code == 200
    assert "ainsathi_session" in response.cookies
    return int(response.json()["user"]["id"])


def test_upload_retrieval_citations_and_scoped_deletion(document_client) -> None:
    client, collection, tmp_path = document_client
    conversation_id = "chat-test-12345"
    pdf = create_text_pdf(
        [
            "Project Overview. This report introduces a local research project.",
            "Project Objective. The project objective is to help students understand climate risks.",
        ]
    )

    assert client.get(
        "/api/documents",
        params={"user_id": 1, "conversation_id": conversation_id},
    ).status_code == 401
    assert client.get(
        "/api/documents/00000000-0000-4000-8000-000000000001/file",
        params={"user_id": 1, "conversation_id": conversation_id},
    ).status_code == 401
    user_id = register_and_login(client, "primary")

    uploaded = client.post(
        "/api/documents/upload",
        data={"user_id": user_id, "conversation_id": conversation_id},
        files={"file": ("research.pdf", pdf, "application/pdf")},
    )
    assert uploaded.status_code == 200, uploaded.text
    document = uploaded.json()["document"]
    assert document["filename"] == "research.pdf"
    assert document["page_count"] == 2
    assert document["size_bytes"] == len(pdf)
    assert document["processing_status"] == "ready"
    assert (tmp_path / "documents" / str(user_id) / f"{document['document_id']}.pdf").exists()

    preview = client.get(
        f"/api/documents/{document['document_id']}/file",
        params={"user_id": user_id, "conversation_id": conversation_id},
    )
    assert preview.status_code == 200
    assert preview.headers["content-type"] == "application/pdf"
    assert preview.headers["content-disposition"].startswith("inline;")
    assert preview.content == pdf
    wrong_conversation_preview = client.get(
        f"/api/documents/{document['document_id']}/file",
        params={"user_id": user_id, "conversation_id": "chat-other-12345"},
    )
    assert wrong_conversation_preview.status_code == 404

    with TestClient(main.app) as other_client:
        other_user_id = register_and_login(other_client, "preview-owner")
        unauthorized_preview = other_client.get(
            f"/api/documents/{document['document_id']}/file",
            params={"user_id": other_user_id, "conversation_id": conversation_id},
        )
        assert unauthorized_preview.status_code == 404

    duplicate = client.post(
        "/api/documents/upload",
        data={"user_id": user_id, "conversation_id": conversation_id},
        files={"file": ("research-copy.pdf", pdf, "application/pdf")},
    )
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True
    assert duplicate.json()["document"]["document_id"] == document["document_id"]

    second_pdf = create_text_pdf(
        ["Research Method. The project uses a survey to collect student feedback."]
    )
    second_upload = client.post(
        "/api/documents/upload",
        data={"user_id": user_id, "conversation_id": conversation_id},
        files={"file": ("methods.pdf", second_pdf, "application/pdf")},
    )
    assert second_upload.status_code == 200, second_upload.text
    second_document = second_upload.json()["document"]

    listed = client.get(
        "/api/documents",
        params={"user_id": user_id, "conversation_id": conversation_id},
    )
    assert {
        item["document_id"] for item in listed.json()
    } == {document["document_id"], second_document["document_id"]}
    other_conversation = client.get(
        "/api/documents",
        params={"user_id": user_id, "conversation_id": "chat-other-12345"},
    )
    assert other_conversation.json() == []

    answer = client.post(
        "/api/documents/ask",
        json={
            "query": "What is the project objective?",
            "user_id": user_id,
            "conversation_id": conversation_id,
            "document_ids": [document["document_id"]],
        },
    )
    assert answer.status_code == 200, answer.text
    citation = answer.json()["document_citations"][0]
    assert citation["filename"] == "research.pdf"
    assert citation["page_number"] == 2
    assert "help students understand climate risks" in citation["excerpt"]

    follow_up = client.post(
        "/api/documents/ask",
        json={
            "query": "Explain the previous point in more detail.",
            "user_id": user_id,
            "conversation_id": conversation_id,
            "document_ids": [document["document_id"]],
            "history": [{"query": "What is the project objective?"}],
        },
    )
    assert follow_up.status_code == 200
    assert follow_up.json()["document_citations"][0]["page_number"] == 2
    assert follow_up.json()["document_citations"][0]["document_id"] == document["document_id"]

    unsupported = client.post(
        "/api/documents/ask",
        json={
            "query": "Explain the history of volcanoes.",
            "user_id": user_id,
            "conversation_id": conversation_id,
            "document_ids": [document["document_id"]],
        },
    )
    assert unsupported.status_code == 200
    assert unsupported.json()["status"] == "needs_verification"
    assert unsupported.json()["document_citations"] == []

    cross_conversation = client.post(
        "/api/documents/ask",
        json={
            "query": "What is the project objective?",
            "user_id": user_id,
            "conversation_id": "chat-other-12345",
            "document_ids": [document["document_id"]],
        },
    )
    assert cross_conversation.status_code == 404

    second_user_id = register_and_login(client, "secondary")
    cross_user = client.post(
        "/api/documents/ask",
        json={
            "query": "What is the project objective?",
            "user_id": second_user_id,
            "conversation_id": conversation_id,
            "document_ids": [document["document_id"]],
        },
    )
    assert cross_user.status_code == 404

    client.post(
        "/api/login",
        json={"email": "primary@example.test", "password": "test-password-123"},
    )
    deleted = client.delete(
        f"/api/documents/{document['document_id']}",
        params={"user_id": user_id, "conversation_id": conversation_id},
    )
    assert deleted.status_code == 200, deleted.text
    assert collection.records
    assert not (tmp_path / "documents" / str(user_id) / f"{document['document_id']}.pdf").exists()
    assert (tmp_path / "documents" / str(user_id) / f"{second_document['document_id']}.pdf").exists()
    deleted_conversation = client.delete(
        f"/api/documents/conversations/{conversation_id}",
        params={"user_id": user_id},
    )
    assert deleted_conversation.status_code == 200
    assert deleted_conversation.json()["deleted_count"] == 1
    assert not collection.records
    assert not (tmp_path / "documents" / str(user_id) / f"{second_document['document_id']}.pdf").exists()
    assert client.post("/api/logout").status_code == 200
    assert client.get(
        "/api/documents",
        params={"user_id": user_id, "conversation_id": conversation_id},
    ).status_code == 401


def test_document_question_sends_only_the_question_to_web_search(
    document_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = document_client
    user_id = register_and_login(client, "web-search-privacy")
    conversation_id = "chat-web-search-12345"
    uploaded = client.post(
        "/api/documents/upload",
        data={"user_id": user_id, "conversation_id": conversation_id},
        files={
            "file": (
                "private-case.pdf",
                create_text_pdf(["Private incident details not sent to web search."]),
                "application/pdf",
            )
        },
    )
    assert uploaded.status_code == 200, uploaded.text
    document_id = uploaded.json()["document"]["document_id"]
    sent_queries: list[str] = []
    monkeypatch.setattr(
        main,
        "search_web",
        lambda query: sent_queries.append(query)
        or {"status": "no_results", "message": "No results.", "citations": []},
    )
    query = "What is the incident date?"

    answer = client.post(
        "/api/documents/ask",
        json={
            "query": query,
            "user_id": user_id,
            "conversation_id": conversation_id,
            "document_ids": [document_id],
        },
    )

    assert answer.status_code == 200, answer.text
    assert sent_queries == [query]
    assert "Private incident details" not in sent_queries[0]


def test_follow_up_context_is_not_reused_across_documents() -> None:
    history = [
        main.DocumentHistoryTurn(
            query="What is the project objective?",
            document_ids=["document-a"],
        )
    ]

    same_document_query = main._document_search_query(
        "Explain the previous point in more detail.",
        history,
        ["document-a"],
    )
    different_document_query = main._document_search_query(
        "Explain the previous point in more detail.",
        history,
        ["document-b"],
    )

    assert "What is the project objective?" in same_document_query
    assert "What is the project objective?" not in different_document_query


def test_bangla_question_retrieves_matching_facts_from_english_pdf(document_client) -> None:
    client, _, _ = document_client
    user_id = register_and_login(client, "bilingual")
    conversation_id = "chat-bilingual-123"
    uploaded = client.post(
        "/api/documents/upload",
        data={"user_id": user_id, "conversation_id": conversation_id},
        files={
            "file": (
                "employment-record.pdf",
                create_text_pdf(
                    [
                        "Dismissal notice received: 10 November 2026. "
                        "Last working day stated in the notice: 25 November 2026."
                    ]
                ),
                "application/pdf",
            )
        },
    )
    assert uploaded.status_code == 200, uploaded.text
    document_id = uploaded.json()["document"]["document_id"]

    answer = client.post(
        "/api/documents/ask",
        json={
            "query": "নোটিশের তারিখ ও শেষ কর্মদিবস কী?",
            "user_id": user_id,
            "conversation_id": conversation_id,
            "document_ids": [document_id],
        },
    )

    assert answer.status_code == 200, answer.text
    result = answer.json()
    assert result["status"] == "success"
    assert result["document_citations"][0]["page_number"] == 1
    assert "10 November 2026" in result["document_citations"][0]["excerpt"]
    assert "25 November 2026" in result["document_citations"][0]["excerpt"]

    summary = client.post(
        "/api/documents/ask",
        json={
            "query": "এই PDF-এ কী তথ্য আছে?",
            "user_id": user_id,
            "conversation_id": conversation_id,
            "document_ids": [document_id],
        },
    )
    assert summary.status_code == 200, summary.text
    assert summary.json()["status"] == "success"
    assert summary.json()["document_citations"][0]["page_number"] == 1


def test_upload_rejects_non_pdf_and_scanned_pdf_without_ocr(document_client) -> None:
    client, _, _ = document_client
    user_id = register_and_login(client, "validation")
    conversation_id = "chat-validation-123"

    invalid_mime = client.post(
        "/api/documents/upload",
        data={"user_id": user_id, "conversation_id": conversation_id},
        files={"file": ("fake.pdf", b"%PDF-1.4 invalid", "text/plain")},
    )
    assert invalid_mime.status_code == 400
    assert "MIME" in invalid_mime.json()["detail"]

    corrupted = client.post(
        "/api/documents/upload",
        data={"user_id": user_id, "conversation_id": conversation_id},
        files={"file": ("broken.pdf", b"not a pdf", "application/pdf")},
    )
    assert corrupted.status_code == 400

    scanned = client.post(
        "/api/documents/upload",
        data={"user_id": user_id, "conversation_id": conversation_id},
        files={"file": ("scan.pdf", create_text_pdf([""]), "application/pdf")},
    )
    assert scanned.status_code == 400
    assert "OCR" in scanned.json()["detail"] or "পাঠ্য" in scanned.json()["detail"]


def test_uploaded_case_pdf_is_analyzed_against_selected_statutes(
    document_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = document_client
    user_id = register_and_login(client, "case-analysis")
    conversation_id = "chat-case-analysis-123"
    uploaded = client.post(
        "/api/documents/upload",
        data={"user_id": user_id, "conversation_id": conversation_id},
        files={
            "file": (
                "consumer-case.pdf",
                create_text_pdf(
                    [
                        "The seller sold an expired consumer product to the buyer. "
                        "The consumer kept a receipt."
                    ]
                ),
                "application/pdf",
            )
        },
    )
    assert uploaded.status_code == 200, uploaded.text
    document_id = uploaded.json()["document"]["document_id"]
    statute = {
        "domain": "consumer_rights",
        "domain_bn": "ভোক্তা-অধিকার সংরক্ষণ আইন, ২০০৯",
        "act_name": "ভোক্তা-অধিকার সংরক্ষণ আইন, ২০০৯",
        "section_number": "৪৫",
        "section_title": "ভোক্তা অধিকার সংক্রান্ত বিধান",
        "legal_status": "কার্যকর",
        "content": "পরীক্ষার জন্য প্রাসঙ্গিক আইনি বিধান।",
        "confidence": 0.87,
    }

    def fake_search(
        request: main.SearchRequest,
        context_text: str = "",
        log_success: bool = True,
        conversational_intents: bool = True,
        use_context_for_retrieval: bool = False,
    ) -> dict[str, object]:
        assert request.domain == "consumer_rights"
        assert "expired consumer product" in context_text
        assert use_context_for_retrieval
        return {"status": "success", "results": [statute], "confidence": 0.87}

    monkeypatch.setattr(main, "_run_search", fake_search)
    analysis = client.post(
        "/api/documents/analyze-case",
        json={
            "query": "What should I do about this expired consumer product?",
            "domain": "all",
            "user_id": user_id,
            "conversation_id": conversation_id,
            "document_ids": [document_id],
        },
    )

    assert analysis.status_code == 200, analysis.text
    result = analysis.json()
    assert result["status"] == "success"
    assert result["source_summary"][0]["page_number"] == 1
    assert result["source_summary"][0]["document_id"] == document_id
    assert result["source_summary"][0]["excerpt"].startswith("The seller sold")
    assert result["statute_citations"][0]["section_number"] == "৫১"
    assert result["step_by_step_plan"]


def test_employment_pdf_auto_selects_labour_law_for_bangla_question(
    document_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = document_client
    user_id = register_and_login(client, "employment-analysis")
    conversation_id = "chat-employment-analysis-123"
    uploaded = client.post(
        "/api/documents/upload",
        data={"user_id": user_id, "conversation_id": conversation_id},
        files={
            "file": (
                "employment-record.pdf",
                create_text_pdf(
                    [
                        "Employee Rafiq Hasan. Employer Example Garments Ltd. "
                        "Job title Sewing operator. Monthly basic salary BDT 18,000. "
                        "Dismissal notice received: 10 November 2026. "
                        "Last working day stated in the notice: 25 November 2026."
                    ]
                ),
                "application/pdf",
            )
        },
    )
    assert uploaded.status_code == 200, uploaded.text
    document_id = uploaded.json()["document"]["document_id"]
    statute = {
        "domain": "labour_law",
        "domain_bn": "বাংলাদেশ শ্রম আইন, ২০০৬",
        "act_name": "বাংলাদেশ শ্রম আইন, ২০০৬",
        "section_number": "২৬",
        "section_title": "চাকুরীর অবসান",
        "legal_status": "কার্যকর",
        "content": "পরীক্ষার জন্য প্রাসঙ্গিক শ্রম আইনি বিধান।",
        "confidence": 0.85,
    }

    def fake_search(
        request: main.SearchRequest,
        context_text: str = "",
        log_success: bool = True,
        conversational_intents: bool = True,
        use_context_for_retrieval: bool = False,
    ) -> dict[str, object]:
        assert request.domain == "labour_law"
        assert "10 November 2026" in context_text
        assert use_context_for_retrieval
        return {"status": "success", "results": [statute], "confidence": 0.85}

    monkeypatch.setattr(main, "_run_search", fake_search)
    analysis = client.post(
        "/api/documents/analyze-case",
        json={
            "query": "নোটিশের তারিখ ও শেষ কর্মদিবস কী?",
            "domain": "all",
            "user_id": user_id,
            "conversation_id": conversation_id,
            "document_ids": [document_id],
        },
    )

    assert analysis.status_code == 200, analysis.text
    result = analysis.json()
    assert result["status"] == "success"
    assert result["detected_domain_bn"] == "শ্রম আইন, ২০০৬"
    assert result["source_summary"][0]["page_number"] == 1
    assert "25 November 2026" in result["source_summary"][0]["excerpt"]


def test_generic_pdf_case_question_uses_document_facts_to_select_law(
    document_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = document_client
    user_id = register_and_login(client, "generic-case-analysis")
    conversation_id = "chat-generic-case-123"
    uploaded = client.post(
        "/api/documents/upload",
        data={"user_id": user_id, "conversation_id": conversation_id},
        files={
            "file": (
                "employment-record.pdf",
                create_text_pdf(
                    [
                        "Employee Rafiq Hasan. Employer Example Garments Ltd. "
                        "Dismissal notice received: 10 November 2026. "
                        "The notice does not record a reason for dismissal."
                    ]
                ),
                "application/pdf",
            )
        },
    )
    assert uploaded.status_code == 200, uploaded.text
    document_id = uploaded.json()["document"]["document_id"]
    statute = {
        "domain": "labour_law",
        "domain_bn": "বাংলাদেশ শ্রম আইন, ২০০৬",
        "act_name": "বাংলাদেশ শ্রম আইন, ২০০৬",
        "chapter": "নিয়োগ ও চাকুরীর শর্তাবলী",
        "section_number": "২৪",
        "section_title": "শাস্তির পদ্ধতি",
        "legal_status": "সক্রিয়",
        "amendment_provenance": "পরীক্ষার তথ্য",
    }

    class MemoryLegalCollection:
        seen_queries: list[str] = []

        def count(self) -> int:
            return 1

        def query(
            self,
            *,
            query_texts: list[str],
            n_results: int,
            where: dict[str, object] | None = None,
            include: list[str],
        ) -> dict[str, list[list[object]]]:
            assert where in (None, {"domain": "labour_law"})
            self.seen_queries.append(query_texts[0])
            return {
                "documents": [["ধারা ২৪: শাস্তির পদ্ধতি"]],
                "metadatas": [[statute]],
                "distances": [[0.2]],
            }

    monkeypatch.setattr(main, "get_vector_collection", MemoryLegalCollection)
    analysis = client.post(
        "/api/documents/analyze-case",
        json={
            "query": "এই PDF-এ কী ঘটেছে, প্রাসঙ্গিক আইন কী বলে, আর আমার করণীয় কী?",
            "domain": "all",
            "user_id": user_id,
            "conversation_id": conversation_id,
            "document_ids": [document_id],
        },
    )

    assert analysis.status_code == 200, analysis.text
    assert any("শ্রমিক বরখাস্ত নোটিশ" in q for q in MemoryLegalCollection.seen_queries), MemoryLegalCollection.seen_queries
    result = analysis.json()
    assert result["status"] == "success"
    assert result["detected_domain_bn"] == "বাংলাদেশ শ্রম আইন, ২০০৬"
    assert "Dismissal notice" in result["source_summary"][0]["excerpt"]
    assert result["statute_citations"][0]["section_number"] == "২৪"


def test_case_analysis_uses_domain_signals_outside_initial_citations(
    document_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, collection, _ = document_client
    user_id = register_and_login(client, "document-domain-context")
    conversation_id = "chat-domain-context-123"
    uploaded = client.post(
        "/api/documents/upload",
        data={"user_id": user_id, "conversation_id": conversation_id},
        files={
            "file": (
                "multi-page-complaint.pdf",
                create_text_pdf(
                    [
                        "Employee profile: the complainant is a factory worker "
                        "with a full-time job.",
                        "Online fraud incident: an attacker accessed the "
                        "complainant's mobile wallet and transferred funds.",
                    ]
                ),
                "application/pdf",
            )
        },
    )
    assert uploaded.status_code == 200, uploaded.text
    document_id = uploaded.json()["document"]["document_id"]
    original_query = collection.query

    def query_with_topic_context(
        *,
        query_texts: list[str],
        n_results: int,
        where: dict[str, object] | None = None,
        include: list[str],
    ) -> dict[str, list[list[object]]]:
        if "সাইবার স্পেসে" not in query_texts[0]:
            return original_query(
                query_texts=query_texts,
                n_results=n_results,
                where=where,
                include=include,
            )
        retrieved = collection.get(
            where=where,
            limit=collection.count(),
            include=["documents", "metadatas"],
        )
        matching = [
            (item_id, text, metadata)
            for item_id, text, metadata in zip(
                retrieved["ids"],
                retrieved["documents"],
                retrieved["metadatas"],
            )
            if "online fraud" in text.casefold()
        ][:n_results]
        return {
            "ids": [[item[0] for item in matching]],
            "documents": [[item[1] for item in matching]],
            "metadatas": [[item[2] for item in matching]],
            "distances": [[0.15] * len(matching)],
        }

    monkeypatch.setattr(collection, "query", query_with_topic_context)
    statute = {
        "domain": "cyber_law",
        "domain_bn": "সাইবার সুরক্ষা আইন, ২০২৬",
        "act_name": "সাইবার সুরক্ষা আইন, ২০২৬",
        "section_number": "২২",
        "section_title": "সাইবার স্পেসে প্রতারণা",
        "legal_status": "কার্যকর",
        "content": "পরীক্ষার জন্য প্রাসঙ্গিক সাইবার আইনি বিধান।",
        "confidence": 0.85,
    }

    def fake_search(
        request: main.SearchRequest,
        context_text: str = "",
        log_success: bool = True,
        conversational_intents: bool = True,
        use_context_for_retrieval: bool = False,
    ) -> dict[str, object]:
        assert request.domain == "cyber_law"
        assert "Online fraud incident" in context_text
        assert use_context_for_retrieval
        return {"status": "success", "results": [statute], "confidence": 0.85}

    monkeypatch.setattr(main, "_run_search", fake_search)
    analysis = client.post(
        "/api/documents/analyze-case",
        json={
            "query": "What law applies to the employee complaint?",
            "domain": "all",
            "user_id": user_id,
            "conversation_id": conversation_id,
            "document_ids": [document_id],
        },
    )

    assert analysis.status_code == 200, analysis.text
    result = analysis.json()
    assert result["status"] == "success", result
    assert result["detected_domain_bn"] == "সাইবার আইন"
    assert any("Online fraud incident" in item["excerpt"] for item in result["source_summary"])


def test_worker_dues_pdf_ignores_weak_consumer_signal(
    document_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = document_client
    user_id = register_and_login(client, "worker-dues-analysis")
    conversation_id = "chat-worker-dues-123"
    complaint_text = (
        "Statement of dues under the Bangladesh Labour Act, 2006. "
        "Unpaid wages: BDT 36,000. Overtime due: BDT 4,500. "
        "Termination notice and wages in lieu of notice are listed. "
        "Gratuity is outstanding. Invoice table includes Unit Price BDT 1.00."
    )
    uploaded = client.post(
        "/api/documents/upload",
        data={"user_id": user_id, "conversation_id": conversation_id},
        files={
            "file": (
                "worker-dues-invoice.pdf",
                create_text_pdf([complaint_text]),
                "application/pdf",
            )
        },
    )
    assert uploaded.status_code == 200, uploaded.text
    document_id = uploaded.json()["document"]["document_id"]
    statutes = [
        {
            "domain": "labour_law",
            "domain_bn": "বাংলাদেশ শ্রম আইন, ২০০৬",
            "act_name": "বাংলাদেশ শ্রম আইন, ২০০৬",
            "section_number": section_number,
            "section_title": section_title,
            "legal_status": "কার্যকর",
            "content": f"পরীক্ষার জন্য প্রাসঙ্গিক শ্রম আইনি বিধান, ধারা {section_number}।",
            "confidence": 0.85,
        }
        for section_number, section_title in (
            ("১০৮", "অধিকাল কর্মের জন্য অতিরিক্ত ভাতা"),
            (
                "১৩২",
                "মজুরী হইতে কর্তন বা মজুরী বিলম্বে পরিশোধের কারণে উত্থিত দাবী",
            ),
            ("২৬", "চাকুরীর অবসান"),
            ("২৪", "শাস্তির পদ্ধতি"),
            ("২৩", "শাস্তি"),
        )
    ]

    class MemoryLegalCollection:
        def count(self) -> int:
            return len(statutes)

        def query(
            self,
            *,
            query_texts: list[str],
            n_results: int,
            where: dict[str, object] | None = None,
            include: list[str],
        ) -> dict[str, list[list[object]]]:
            assert where in (None, {"domain": "labour_law"})
            selected = statutes[:n_results]
            return {
                "documents": [
                    [
                        f"ধারা {item['section_number']}: {item['section_title']}"
                        for item in selected
                    ]
                ],
                "metadatas": [[*selected]],
                "distances": [[0.2] * len(selected)],
            }

    monkeypatch.setattr(main, "get_vector_collection", MemoryLegalCollection)
    analysis = client.post(
        "/api/documents/analyze-case",
        json={
            "query": "এই PDF-এ কী ঘটেছে, প্রাসঙ্গিক আইন কী বলে, আর আমার করণীয় কী?",
            "domain": "all",
            "top_k": 5,
            "user_id": user_id,
            "conversation_id": conversation_id,
            "document_ids": [document_id],
        },
    )

    assert analysis.status_code == 200, analysis.text
    result = analysis.json()
    assert result["status"] == "success", result
    assert result["detected_domain_bn"] == "বাংলাদেশ শ্রম আইন, ২০০৬"
    cited_sections = {
        citation["section_number"] for citation in result["statute_citations"]
    }
    assert {"১০৮", "১৩২"} <= cited_sections


def test_english_ecommerce_complaint_pdf_matches_non_delivery_sections(
    document_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = document_client
    user_id = register_and_login(client, "consumer-delivery-case")
    conversation_id = "chat-consumer-delivery-123"
    complaint_text = (
        "SMART GADGET BD Online Store. Invoice No INV-2026-9941. "
        "Order date October 05, 2026. Customer paid BDT 8500 in full via bKash. "
        "The seller promised delivery within 3 working days by October 08, 2026. "
        "After 35 days, the product has not been delivered. "
        "The seller refused to return the money and blocked the customer's phone number."
    )
    uploaded = client.post(
        "/api/documents/upload",
        data={"user_id": user_id, "conversation_id": conversation_id},
        files={
            "file": (
                "ecommerce-consumer-complaint.pdf",
                create_text_pdf([complaint_text]),
                "application/pdf",
            )
        },
    )
    assert uploaded.status_code == 200, uploaded.text
    document_id = uploaded.json()["document"]["document_id"]
    statutes = [
        {
            "domain": "consumer_rights",
            "domain_bn": "ভোক্তা অধিকার আইন",
            "act_name": "ভোক্তা অধিকার সংরক্ষণ আইন, ২০০৯",
            "chapter": "ভোক্তা অধিকার বিরোধী কার্য",
            "section_number": "৪৫",
            "section_title": (
                "প্রতিশ্রুত পণ্য বা সেবা যথাযথভাবে বিক্রয় বা সরবরাহ না করিবার দণ্ড"
            ),
            "legal_status": "সক্রিয়",
            "amendment_provenance": "পরীক্ষার তথ্য",
        },
        {
            "domain": "consumer_rights",
            "domain_bn": "ভোক্তা অধিকার আইন",
            "act_name": "ভোক্তা অধিকার সংরক্ষণ আইন, ২০০৯",
            "chapter": "প্রতিকার",
            "section_number": "৬৬",
            "section_title": "দেওয়ানী প্রতিকার",
            "legal_status": "সক্রিয়",
            "amendment_provenance": "পরীক্ষার তথ্য",
        },
    ]

    class MemoryLegalCollection:
        seen_queries: list[str] = []

        def count(self) -> int:
            return len(statutes)

        def query(
            self,
            *,
            query_texts: list[str],
            n_results: int,
            where: dict[str, object] | None = None,
            include: list[str],
        ) -> dict[str, list[list[object]]]:
            assert where in (None, {"domain": "consumer_rights"})
            self.seen_queries.append(query_texts[0])
            return {
                "documents": [
                    [
                        "ধারা ৪৫: প্রতিশ্রুত পণ্য বা সেবা সরবরাহ না করিবার দণ্ড",
                        "ধারা ৬৬: দেওয়ানী প্রতিকার",
                    ]
                ],
                "metadatas": [[*statutes]],
                "distances": [[0.2, 0.2]],
            }

    monkeypatch.setattr(main, "get_vector_collection", MemoryLegalCollection)
    analysis = client.post(
        "/api/documents/analyze-case",
        json={
            "query": "এই PDF-এ কী ঘটেছে, প্রাসঙ্গিক আইন কী বলে, আর আমার করণীয় কী?",
            "domain": "all",
            "user_id": user_id,
            "conversation_id": conversation_id,
            "document_ids": [document_id],
        },
    )

    assert analysis.status_code == 200, analysis.text
    assert any("প্রতিশ্রুত পণ্য" in q for q in MemoryLegalCollection.seen_queries), MemoryLegalCollection.seen_queries
    result = analysis.json()
    assert result["status"] == "success", result
    assert result["detected_domain_bn"] == "ভোক্তা অধিকার আইন"
    assert "product has not been delivered" in result["source_summary"][0]["excerpt"]
    assert [
        citation["section_number"] for citation in result["statute_citations"]
    ] == ["৪৫", "৬৬"]
    assert any("প্রতিশ্রুত ডেলিভারির তারিখ" in item for item in result["required_documents"])
