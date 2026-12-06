"""Multi-Domain Statute-Grounded Vector Store & Hybrid Metadata Search Engine.

Domains:
  1. Bangladesh Labour Act, 2006 (375 Sections)
  2. Consumer Rights Protection Act, 2009 (82 Sections)
  3. Cyber Protection Act, 2026 (51 Sections)

Unified Collection: bd_legal_multi_domain_2026 (Total: 508 Sections)
Author: Prarthona Biswas Puja (241-35-187) / Sazim Rahman
Module: ChromaDB Vector Indexing & Semantic Retrieval (FR-02 & FR-03)
"""

import hashlib
import json
from contextlib import contextmanager
import errno
import os
import threading
import time
from pathlib import Path
import chromadb
from chromadb.utils import embedding_functions

# প্রজেক্ট ফাইল পাথ কনফিগারেশন
SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
PROCESSED_DIR = PROJECT_ROOT / "backend" / "data" / "processed"

LABOUR_CHUNKS_FILE = PROCESSED_DIR / "labour_act_chunks.json"
NEW_DOMAINS_FILE = PROCESSED_DIR / "new_domains_chunks.json"
CHROMA_DB_DIR = PROJECT_ROOT / "backend" / "data" / "chroma_db"

COLLECTION_NAME = "bd_legal_multi_domain_2026"
DOCUMENT_COLLECTION_NAME = "uploaded_pdf_documents"
EMBEDDING_MODEL_NAME = (
    "intfloat/multilingual-e5-base"
)
FALLBACK_EMBEDDING_MODEL_NAME = (
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
)
_client = None
_embedding_function = None
_document_embedding_function = None
_active_embedding_model_name = None
_initialization_lock = threading.Lock()
_index_lock = threading.Lock()


@contextmanager
def _cross_process_index_lock():
    """Serialize initial builds across API workers and the CLI builder."""
    CHROMA_DB_DIR.mkdir(parents=True, exist_ok=True)
    lock_path = CHROMA_DB_DIR / ".statute_index.lock"
    with _index_lock, lock_path.open("a+b") as lock_file:
        lock_file.seek(0, 2)
        if lock_file.tell() == 0:
            lock_file.write(b"\0")
            lock_file.flush()
        lock_file.seek(0)
        if os.name == "nt":
            import msvcrt

            while True:
                try:
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EDEADLOCK):
                        raise
                    time.sleep(0.1)
            try:
                yield
            finally:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _get_client():
    global _client
    if _client is None:
        with _initialization_lock:
            if _client is None:
                CHROMA_DB_DIR.mkdir(parents=True, exist_ok=True)
                _client = chromadb.PersistentClient(path=str(CHROMA_DB_DIR))
    return _client


def _get_embedding_function():
    global _active_embedding_model_name, _embedding_function
    if _embedding_function is None:
        with _initialization_lock:
            if _embedding_function is None:
                try:
                    _embedding_function = (
                        embedding_functions.SentenceTransformerEmbeddingFunction(
                            model_name=EMBEDDING_MODEL_NAME
                        )
                    )
                    _active_embedding_model_name = EMBEDDING_MODEL_NAME
                except Exception as exc:
                    print(
                        f"[!] Could not load {EMBEDDING_MODEL_NAME}; "
                        f"falling back to {FALLBACK_EMBEDDING_MODEL_NAME}: {exc}"
                    )
                    _embedding_function = (
                        embedding_functions.SentenceTransformerEmbeddingFunction(
                            model_name=FALLBACK_EMBEDDING_MODEL_NAME
                        )
                    )
                    _active_embedding_model_name = FALLBACK_EMBEDDING_MODEL_NAME
    return _embedding_function


def _get_document_embedding_function():
    global _document_embedding_function
    if _document_embedding_function is None:
        with _initialization_lock:
            if _document_embedding_function is None:
                _document_embedding_function = (
                    embedding_functions.SentenceTransformerEmbeddingFunction(
                        model_name=FALLBACK_EMBEDDING_MODEL_NAME
                    )
                )
    return _document_embedding_function


def get_vector_collection():
    """ChromaDB ক্লায়েন্ট এবং মাল্টিলিঙ্গুয়াল বাংলা এম্বেডিং ফাংশন ইনিশিয়ালাইজ করে।"""
    return _get_client().get_or_create_collection(
        name=COLLECTION_NAME,
        embedding_function=_get_embedding_function(),
        metadata={"hnsw:space": "cosine"},
    )


def get_document_collection():
    """Return a separate, privacy-filtered collection for uploaded PDF chunks."""
    return _get_client().get_or_create_collection(
        name=DOCUMENT_COLLECTION_NAME,
        embedding_function=_get_document_embedding_function(),
        metadata={"hnsw:space": "cosine"},
    )


def _query_text(text: str) -> str:
    return f"query: {text}" if _active_embedding_model_name == EMBEDDING_MODEL_NAME else text


def load_all_chunks():
    """৩টি আইনি ডোমেইনের চাঙ্ক ফাইলগুলো লোড করে মেটাডাটা স্ট্যান্ডার্ডাইজ করে।"""
    all_chunks = []

    # ১. বাংলাদেশ শ্রম আইন, ২০০৬ (৩৭৫টি ধারা)
    if not LABOUR_CHUNKS_FILE.exists():
        raise FileNotFoundError(f"[!] শ্রম আইনের চাঙ্ক ফাইল পাওয়া যায়নি: {LABOUR_CHUNKS_FILE}")

    with open(LABOUR_CHUNKS_FILE, "r", encoding="utf-8") as f:
        labour_chunks = json.load(f)
        for c in labour_chunks:
            if not c.get("domain"):
                c["domain"] = "labour_law"
            if not c.get("domain_bn"):
                c["domain_bn"] = "শ্রম আইন, ২০০৬"
        all_chunks.extend(labour_chunks)
        print(f"[+] শ্রম আইন, ২০০৬ লোড হয়েছে: {len(labour_chunks)}টি ধারা")

    # ২. নতুন ডোমেইনসমূহ: ভোক্তা অধিকার সংরক্ষণ আইন (৮২টি ধারা) + সাইবার সুরক্ষা আইন (৫১টি ধারা)
    if not NEW_DOMAINS_FILE.exists():
        raise FileNotFoundError(f"[!] নতুন ডোমেইনের চাঙ্ক ফাইল পাওয়া যায়নি: {NEW_DOMAINS_FILE}")

    with open(NEW_DOMAINS_FILE, "r", encoding="utf-8") as f:
        new_chunks = json.load(f)
        for c in new_chunks:
            if not c.get("domain"):
                c["domain"] = "general"
            if not c.get("domain_bn"):
                c["domain_bn"] = "সাধারণ আইন"
        all_chunks.extend(new_chunks)
        print(f"[+] নতুন ডোমেইনসমূহ লোড হয়েছে: {len(new_chunks)}টি ধারা")

    print(f"[*] সর্বমোট লোডকৃত ধারা: {len(all_chunks)}টি")
    return all_chunks


def _statute_record_id(domain, chunk_id, content):
    """Return a stable ID that changes only when a statute's text changes."""
    content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return f"{domain}_{chunk_id}_{content_hash}"

def _stored_statute_text(content):
    return (
        f"passage: {content}"
        if _active_embedding_model_name == EMBEDDING_MODEL_NAME
        else content
    )

def _expected_statute_records(chunks):
    records = {}
    for idx, chunk in enumerate(chunks):
        content = str(chunk.get("content") or "").strip()
        if not content:
            continue
        domain = str(chunk.get("domain") or "labour_law")
        chunk_id = str(chunk.get("id") or f"sec_{idx}")
        record_id = _statute_record_id(domain, chunk_id, content)
        metadata = _statute_metadata(chunk, domain)
        stored_content = _stored_statute_text(content)
        existing = records.get(record_id)
        if existing and existing != (stored_content, metadata):
            raise ValueError(
                f"Conflicting statute records produce the same index ID: {record_id}"
            )
        records[record_id] = (stored_content, metadata)
    return records

def _statute_metadata(chunk, domain):
    return {
        "domain": domain,
        "domain_bn": str(chunk.get("domain_bn") or ""),
        "act_name": str(chunk.get("act_name") or ""),
        "chapter": str(chunk.get("chapter") or ""),
        "section_number": str(chunk.get("section_number") or ""),
        "section_title": str(chunk.get("section_title") or ""),
        "legal_status": str(chunk.get("legal_status") or "সক্রিয় (Active)"),
        "amendment_provenance": str(chunk.get("amendment_provenance") or "মূল আইন"),
    }


def _indexed_statute_records(collection):
    result = collection.get(include=["documents", "metadatas"])
    ids = result.get("ids") or []
    documents = result.get("documents") or []
    metadatas = result.get("metadatas") or []
    return {
        record_id: (document, metadata or {})
        for record_id, document, metadata in zip(ids, documents, metadatas)
    }


def ensure_vector_store():
    """Load a complete statute index or build/repair it from the checked-in corpus."""
    chunks = load_all_chunks()
    with _cross_process_index_lock():
        _get_embedding_function()
        expected_records = _expected_statute_records(chunks)
        if not expected_records:
            raise ValueError("Statute corpus contains no indexable records")
        collection = get_vector_collection()
        indexed_records = _indexed_statute_records(collection)
        if indexed_records != expected_records:
            print(
                "[*] Statute index is missing or incomplete; "
                "building it from the checked-in corpus..."
            )
            collection = _build_vector_store(collection, chunks)
            indexed_records = _indexed_statute_records(collection)
        if indexed_records != expected_records:
            missing = len(expected_records.keys() - indexed_records.keys())
            stale = len(indexed_records.keys() - expected_records.keys())
            changed = sum(
                indexed_records.get(record_id) != record
                for record_id, record in expected_records.items()
                if record_id in indexed_records
            )
            raise RuntimeError(
                "Statute index verification failed "
                f"(missing={missing}, stale={stale}, changed={changed})"
            )
        return collection


def build_vector_store():
    """Build and verify the persistent statute index from the checked-in corpus."""
    with _cross_process_index_lock():
        return _build_vector_store()


def _build_vector_store(collection=None, all_chunks=None):
    """৩টি আইনি ডোমেইনের সর্বমোট ৫০৮টি ধারা মেটাডাটাসহ ChromaDB-তে ইনডেক্স করে।"""
    all_chunks = all_chunks if all_chunks is not None else load_all_chunks()

    collection = collection or get_vector_collection()
    expected_records = _expected_statute_records(all_chunks)
    if not expected_records:
        raise ValueError("Statute corpus contains no indexable records")

    BATCH_SIZE = 100
    indexed_records = _indexed_statute_records(collection)
    new_or_changed = {
        record_id: record
        for record_id, record in expected_records.items()
        if indexed_records.get(record_id, (None, None))[0] != record[0]
    }
    metadata_only = {
        record_id: record[1]
        for record_id, record in expected_records.items()
        if record_id in indexed_records
        and indexed_records[record_id][0] == record[0]
        and indexed_records[record_id][1] != record[1]
    }

    if new_or_changed:
        print(f"[*] এম্বেডিং মডেল: {EMBEDDING_MODEL_NAME} ...")
    else:
        print("[*] No statute text changes; skipping embedding generation.")

    changed_items = list(new_or_changed.items())
    for i in range(0, len(changed_items), BATCH_SIZE):
        batch = changed_items[i : i + BATCH_SIZE]
        collection.upsert(
            ids=[record_id for record_id, _ in batch],
            documents=[record[0] for _, record in batch],
            metadatas=[record[1] for _, record in batch],
        )
        print(
            f"  -> ইনডেক্সিং সম্পন্ন: {min(i + BATCH_SIZE, len(changed_items))}/"
            f"{len(changed_items)}"
        )

    metadata_items = list(metadata_only.items())
    for i in range(0, len(metadata_items), BATCH_SIZE):
        batch = metadata_items[i : i + BATCH_SIZE]
        collection.update(
            ids=[record_id for record_id, _ in batch],
            metadatas=[metadata for _, metadata in batch],
        )

    stale_ids = set(indexed_records) - set(expected_records)
    stale_ids = list(stale_ids)
    for i in range(0, len(stale_ids), BATCH_SIZE):
        collection.delete(ids=stale_ids[i : i + BATCH_SIZE])

    indexed_records = _indexed_statute_records(collection)
    indexed_ids = set(indexed_records)
    changed_records = sum(
        indexed_records.get(record_id) != record
        for record_id, record in expected_records.items()
        if record_id in indexed_records
    )
    if indexed_records != expected_records:
        raise RuntimeError(
            "Statute index verification failed after build "
            f"(missing={len(set(expected_records) - indexed_ids)}, "
            f"stale={len(indexed_ids - set(expected_records))}, "
            f"changed={changed_records})"
        )

    print("\n" + "=" * 65)
    print("✅ মাল্টি-ডোমেইন ChromaDB ভেক্টর ডেটাবেজ সফলভাবে তৈরি ও সংরক্ষিত হয়েছে!")
    print(f"📁 ডেটাবেজ পাথ: {CHROMA_DB_DIR}")
    print(f"🏷️  কালেকশন নাম: {COLLECTION_NAME}")
    print(f"📊 মোট ইনডেক্সকৃত রেকর্ড: {collection.count()}")
    print("=" * 65)
    return collection


def test_retrieval(collection):
    """৩টি ডোমেইনেই সিম্যান্টিক সার্চ এবং মেটাডাটা ফিল্টারিং যাচাই করার টেস্ট।"""
    print("\n🔍 [ডায়াগনস্টিক টেস্ট ১: শ্রম আইন]")
    q_labour = "শ্রমিকের অতিরিক্ত কাজের মজুরি বা ওভারটাইম ভাতা কীভাবে প্রদান করতে হবে?"
    res_labour = collection.query(query_texts=[_query_text(q_labour)], n_results=1, where={"domain": "labour_law"})
    if res_labour["ids"] and res_labour["ids"][0]:
        m = res_labour["metadatas"][0][0]
        dist = res_labour["distances"][0][0]
        print(f"   আইন: {m['domain_bn']} | ধারা: {m['section_number']} - {m['section_title']}")
        print(f"   সিমিলারিটি স্কোর: {round(1 - dist, 4)} | স্ট্যাটাস: {m['legal_status']}")

    print("\n🔍 [ডায়াগনস্টিক টেস্ট ২: ভোক্তা অধিকার আইন]")
    q_consumer = "ভেজাল পণ্য বা ওষুধ বিক্রির অভিযোগ ও দণ্ড সম্পর্কিত বিধান"
    res_consumer = collection.query(query_texts=[_query_text(q_consumer)], n_results=1, where={"domain": "consumer_rights"})
    if res_consumer["ids"] and res_consumer["ids"][0]:
        m = res_consumer["metadatas"][0][0]
        dist = res_consumer["distances"][0][0]
        print(f"   আইন: {m['domain_bn']} | ধারা: {m['section_number']} - {m['section_title']}")
        print(f"   সিমিলারিটি স্কোর: {round(1 - dist, 4)} | স্ট্যাটাস: {m['legal_status']}")

    print("\n🔍 [ডায়াগনস্টিক টেস্ট ৩: সাইবার সুরক্ষা / নিরাপত্তা আইন]")
    q_cyber = "অননুমোদিত প্রবেশ বা কম্পিউটার সিস্টেমে হ্যাকিং করার শাস্তি"
    res_cyber = collection.query(query_texts=[_query_text(q_cyber)], n_results=1, where={"domain": "cyber_law"})
    if res_cyber["ids"] and res_cyber["ids"][0]:
        m = res_cyber["metadatas"][0][0]
        dist = res_cyber["distances"][0][0]
        print(f"   আইন: {m['domain_bn']} | ধারা: {m['section_number']} - {m['section_title']}")
        print(f"   সিমিলারিটি স্কোর: {round(1 - dist, 4)} | স্ট্যাটাস: {m['legal_status']}")

    print("\n" + "=" * 65)


if __name__ == "__main__":
    col = build_vector_store()
    test_retrieval(col)
