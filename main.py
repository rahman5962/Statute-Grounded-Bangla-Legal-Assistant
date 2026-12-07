"""FastAPI application for the statute-grounded legal assistant."""

import csv
import hashlib
import importlib.util
import io
import json
import logging
import os
import re
import secrets
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, AsyncIterator, Literal

from dotenv import load_dotenv

load_dotenv()

from fastapi import Cookie, FastAPI, File, Form, HTTPException, Query, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from pypdf import PdfReader
from backend.pdf_ocr import dominant_domains, domain_score_map
from pypdf.errors import PdfReadError

try:
    import certifi
except ImportError:
    certifi = None

BASE_DIR = Path(__file__).resolve().parent
BACKEND_DIR = BASE_DIR / "backend"
VECTOR_STORE_SCRIPT = BACKEND_DIR / "scripts" / "03_vector_store.py"
FRONTEND_INDEX = BASE_DIR / "frontend" / "index.html"

sys.path.insert(0, str(BACKEND_DIR))

from auth import authenticate_user, register_user, validate_user_input
from case_advisor import (
    build_case_action_plan,
    classify_case_type,
    summarize_source,
)
from document_export import build_case_plan_docx
from document_processing import (
    DocumentProcessingError,
    chunk_pdf_pages,
    extract_pdf_pages,
)
from database import (
    add_bookmark,
    delete_bookmark,
    delete_uploaded_document,
    delete_uploaded_documents_for_conversation,
    delete_uploaded_source,
    delete_user_session,
    get_audit_trail,
    get_db_connection,
    get_session_user_id,
    get_uploaded_document,
    get_uploaded_document_by_hash,
    get_source_by_id,
    get_user_documents,
    get_user_sources,
    get_user_bookmarks,
    init_db,
    log_audit_trail,
    save_uploaded_document,
    save_uploaded_source,
    save_user_session,
)
from domain_guard import (
    DOMAIN_LABELS,
    DOMAIN_SEMANTIC_ANCHORS,
    MAX_COSINE_DISTANCE,
    OUT_OF_SCOPE_PDF_MESSAGE,
    domains_in_text,
    inspect_domain_text,
    validate_pdf_domain,
)
from query_normalizer import normalize_query
from web_search import search_web

logger = logging.getLogger(__name__)

def _load_local_env() -> None:
    env_path = BASE_DIR / ".env"
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))

_load_local_env()

Domain = Literal["labour_law", "consumer_rights", "cyber_law", "all"]

DOMAIN_MAX_SECTIONS: dict[str, tuple[int, str]] = {
    "labour_law": (353, "বাংলাদেশ শ্রম আইন, ২০০৬"),
    "consumer_rights": (82, "ভোক্তা অধিকার সংরক্ষণ আইন, ২০০৯"),
    "cyber_law": (51, "সাইবার সুরক্ষা আইন, ২০২৬"),
    "all": (353, "সংশ্লিষ্ট আইনসমূহ"),
}
BENGALI_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
SECTION_REFERENCE_PATTERN = re.compile(r"ধারা\s*([০-৯0-9]+[ক-হ]?)")
OUT_OF_SCOPE_MESSAGE = (
    "দুঃখিত, আমাদের সংকলিত ৫০৮টি আইনি ধারার (বাংলাদেশ শ্রম আইন ২০০৬, "
    "ভোক্তা অধিকার সংরক্ষণ আইন ২০০৯ এবং সাইবার সুরক্ষা আইন ২০২৬) মধ্যে "
    "আপনার প্রশ্নের বিষয়ে কোনো তথ্য নেই। অনুগ্রহ করে এই তিনটি আইনের "
    "আওতাভুক্ত কোনো প্রশ্ন করুন অথবা নিচের সাধারণ প্রশ্নগুলো (FAQ) থেকে নির্বাচন করুন।"
)
CHAT_REPLY = (
    "হ্যালো! আমি আইনসাথী, বাংলাদেশের নির্বাচিত আইনি তথ্য খুঁজে পেতে আপনার "
    "সহায়ক। আমি বাংলাদেশ শ্রম আইন ২০০৬, ভোক্তা অধিকার সংরক্ষণ আইন ২০০৯ "
    "এবং সাইবার সুরক্ষা আইন ২০২৬-এর সংকলিত ধারার ভিত্তিতে উত্তর দিই। "
    "আপনি স্বাভাবিক বাংলায় লিখে বা bn-BD ভয়েস ইনপুটে প্রশ্ন করতে পারেন।"
)
CHAT_INTENTS = (
    "হ্যালো", "হাই", "সালাম", "আসসালামু আলাইকুম",
    "তুমি কে", "আপনি কে", "কিভাবে সাহায্য করতে পারো", "কীভাবে সাহায্য করতে পারো",
    "কিভাবে সাহায্য করবেন", "কীভাবে সাহায্য করবেন", "hello", "hi", "hey",
    "who are you", "what can you do", "how can you help", "help", "assalamu alaikum",
    "salam", "tumi ke", "apni ke", "kivabe help", "kibhabe help",
)
SEARCH_STOPWORDS = {
    "আমি", "আমার", "আপনি", "কি", "কী", "কেন", "কিভাবে", "কীভাবে", "কত",
    "হবে", "হয়", "হয়", "করলে", "করিবার", "করে", "করতে", "করব", "করবো",
    "করণীয়", "করণীয়", "অনুযায়ী", "অনুযায়ী", "কোন", "কোনো", "জন্য",
    "সম্পর্কে", "নিয়ম", "নিয়ম", "আইন", "ধারা", "বলুন", "পারে", "পাবো",
}
GENERIC_RELEVANCE_TERMS = {
    "শ্রম", "শ্রমিক", "কর্মচারী", "ভোক্তা", "পণ্য", "সাইবার", "অনলাইন",
    "ইন্টারনেট", "আইডি", "আইন", "আইনের", "বাংলাদেশ", "ধারা", "হিসাব",
    "সুরক্ষা", "সুরক্ষা আইন",
    "করনীয়", "করণীয়", "করণীয়", "ব্যবস্থা", "কীভাবে", "কিভাবে",
    "দণ্ড", "দন্ড", "শাস্তি", "জরিমানা", "penalty", "punishment", "fine",
}
TOPIC_RELEVANCE_RULES = (
    (
        "overtime",
        ("ওভারটাইম", "অধিকাল", "overtime", "extra hours", "অতিরিক্ত কাজ"),
        ("অধিকাল", "ওভারটাইম", "overtime"),
    ),
    (
        "expired_product",
        ("মেয়াদোত্তীর্ণ", "মেয়াদোত্তীর্ণ", "মেয়াদ উত্তীর্ণ", "মেয়াদ উত্তীর্ণ", "expired"),
        ("মেয়াদোত্তীর্ণ", "মেয়াদোত্তীর্ণ", "মেয়াদ উত্তীর্ণ", "মেয়াদ উত্তীর্ণ", "expired"),
    ),
    (
        "undelivered_product",
        (
            "পণ্য সরবরাহ করেনি",
            "পণ্য সরবরাহ করা হয়নি",
            "পণ্য সরবরাহ করা হয়নি",
            "পণ্য পাইনি",
            "ভুল পণ্য",
            "ভুল পণ্য পাঠালে",
            "অন্য পণ্য পাঠিয়েছে",
            "অন্য পণ্য পাঠিয়েছে",
            "অন্য পণ্য পাঠালে",
            "ছবি দেখিয়ে অন্য পণ্য",
            "ছবি দেখিয়ে অন্য পণ্য",
            "পণ্য পৌঁছায়নি",
            "পণ্য পৌঁছায়নি",
            "ডেলিভারি দেয়নি",
            "ডেলিভারি দেয়নি",
            "বিক্রেতা যোগাযোগ বন্ধ",
            "যোগাযোগ বন্ধ",
            "যোগাযোগ করছে না",
            "seller stopped responding",
            "seller stopped contact",
            "not been delivered",
            "not delivered",
            "failed to deliver",
            "seller failed to deliver",
            "not as described",
            "wrong product",
            "different product than pictured",
            "different product from the picture",
            "delivered a different product",
            "delivers a different product",
            "undelivered",
            "delivery not received",
            "promised delivery",
            "refused to return",
            "refund refused",
            "refused refund",
        ),
        (
            "প্রতিশ্রুত পণ্য বা সেবা যথাযথভাবে বিক্রয় বা সরবরাহ না করিবার দণ্ড",
        ),
    ),
    (
        "cyber_fraud",
        (
            "প্রতারণা", "প্রতারিত", "ওটিপি", "otp", "বিকাশ", "নগদ",
            "মোবাইল ব্যাংকিং", "টাকা চুরি", "চাকরির বিজ্ঞাপন দিয়ে টাকা",
            "চাকরির বিজ্ঞাপন দিয়ে টাকা", "চাকরির নামে টাকা",
            "ভুয়া ওয়েবসাইট", "ভুয়া ওয়েবসাইট", "ব্যাংকের তথ্য সংগ্রহ",
            "ইলেকট্রনিক লেনদেন", "অননুমোদিত লেনদেন",
            "অনুমতি ছাড়া লেনদেন", "অনুমতি ছাড়া লেনদেন",
            "online job scam", "online job fraud", "fake website",
            "fraud", "scam", "phishing",
        ),
        ("প্রতারণা", "fraud", "scam", "phishing"),
    ),
    (
        "cyber_hacking",
        (
            "হ্যাক", "অননুমোদিত প্রবেশ", "অনুপ্রবেশ", "বে-আইনি প্রবেশ",
            "বেআইনি প্রবেশ", "তথ্য চুরি", "তথ্য চুরি করেছে",
            "অনুমতি ছাড়া প্রবেশ", "অনুমতি ছাড়া প্রবেশ",
            "অবৈধভাবে প্রবেশ", "মোবাইল ফোনে প্রবেশ",
            "unauthorized phone access",
            "accessed my computer without permission",
            "accessed my mobile phone without permission",
            "accessed my phone without permission",
            "unauthorized computer access",
            "unauthorized access to my computer",
            "someone accessed my computer without permission",
            "access to my computer without authorization",
            "unauthorized computer entry",
            "কম্পিউটারে প্রবেশ",
            "অনুমতি ছাড়া কম্পিউটারে প্রবেশ",
            "অনুমতি ছাড়া কম্পিউটারে প্রবেশ",
            "unauthorized access to my mobile phone",
            "viewed my files without permission",
            "database theft", "data theft", "hack", "hacking",
            "unauthorized access",
        ),
        (
            "কম্পিউটার, ডিজিটাল ডিভাইস",
        ),
    ),
    (
        "cyber_blackmail",
        (
            "ব্ল্যাকমেইল", "সেক্সটর্শন", "রিভেঞ্জ পর্ন",
            "যৌন হয়রানি", "যৌন হয়রানি", "অন্তরঙ্গ ছবি",
            "অশ্লীল ছবি", "যৌন উদ্দীপক ছবি",
            "ছবি ছড়িয়ে দেওয়ার ভয়", "ছবি ছড়িয়ে দেওয়ার ভয়",
            "sexual deepfake", "deepfake porn", "sexually explicit image",
            "blackmail", "sextortion", "revenge porn",
            "intimate photos", "threatening to publish my intimate photos",
            "threatening to publish intimate photos",
            "demanding money to publish my photos",
        ),
        ("ব্ল্যাকমেইল", "সেক্সটর্শন", "রিভেঞ্জ পর্ন", "যৌন হয়রানি", "যৌন হয়রানি", "blackmail", "sextortion"),
    ),
    (
        "cyber_identity_fraud",
        (
            "আমার নামে fake", "আমার নামে ভুয়া", "আমার নামে ভুয়া",
            "ভুয়া অ্যাকাউন্ট", "ভুয়া অ্যাকাউন্ট", "নকল অ্যাকাউন্ট",
            "fake account", "fake facebook", "পরিচয় ব্যবহার করে প্রতারণা",
            "পরিচয় ব্যবহার করে প্রতারণা", "identity theft", "impersonation",
        ),
        ("সাইবার স্পেসে জালিয়াতির অপরাধ",),
    ),
    (
        "cyber_digital_forgery",
        (
            "digital signature", "ডিজিটাল স্বাক্ষর", "ডিজিটাল স্বাক্ষর জাল",
            "digital document forgery", "জাল ডিজিটাল ডকুমেন্ট",
        ),
        ("সাইবার স্পেসে জালিয়াতির অপরাধ",),
    ),
    (
        "cyber_hate",
        (
            "ধর্মীয় বিদ্বেষ", "ধর্মীয় বিদ্বেষ", "ধর্মীয় ঘৃণা", "ধর্মীয় ঘৃণা",
            "জাতিগত বিদ্বেষ", "সাম্প্রদায়িক সহিংসতা", "সাম্প্রদায়িক সহিংসতা",
            "hate speech", "religious hatred", "ethnic hatred",
        ),
        ("ধর্মীয় বা জাতিগত বিষয়ে সহিংসতা", "ধর্মীয় বা জাতিগত বিষয়ে ঘৃণা"),
    ),
    (
        "cyber_procedure",
        (
            "সাইবার অপরাধের অভিযোগ", "সাইবার অপরাধের শিকার",
            "সাইবার মামলার আপিল", "সাইবার অপরাধের বিচার",
            "cyber crime complaint", "cyber case appeal",
            "file a complaint if i become a victim of a cybercrime",
            "complaint if i become a victim of a cybercrime",
        ),
        ("মামলা দায়ের ও অপরাধ বিচারার্থ গ্রহণ", "অপরাধের বিচার ও আপিল"),
    ),
    (
        "cyber_critical_infrastructure",
        (
            "গুরুত্বপূর্ণ তথ্য পরিকাঠামো", "গুরুত্বপূর্ণ তথ্য অবকাঠামো",
            "গুরুত্বপূর্ণ সরকারি তথ্য পরিকাঠামো",
            "critical information infrastructure", "critical infrastructure",
        ),
        ("গুরুত্বপূর্ণ তথ্য পরিকাঠামো",),
    ),
    (
        "cyber_terrorism",
        ("সাইবার সন্ত্রাস", "cyber terrorism", "cyberterrorism"),
        ("সাইবার সন্ত্রাসী কার্য সংঘটনের অপরাধ",),
    ),
    (
        "cyber_e_transaction",
        (
            "অননুমোদিত ই-ট্রানজেকশন", "অনুমতি ছাড়া লেনদেন",
            "অনুমতি ছাড়া লেনদেন", "অননুমোদিত লেনদেন",
            "ওটিপি নিয়ে টাকা চুরি", "ওটিপি নিয়ে টাকা চুরি",
            "ওটিপি নিয়ে", "ওটিপি নিয়ে", "otp নিয়ে", "otp নিয়ে",
            "অ্যাকাউন্ট থেকে ইলেকট্রনিক লেনদেন",
            "অনুমতি ছাড়া আমার অ্যাকাউন্ট",
            "অনুমতি ছাড়া আমার অ্যাকাউন্ট",
            "unauthorized e-transaction", "unauthorized payment",
            "unauthorized electronic transaction",
            "electronic transaction without my permission",
            "electronic transaction without permission",
            "using my account without my permission",
            "using my account without permission",
            "money from my account without permission",
            "account transaction without my permission",
            "obtaining my bkash otp",
            "stole money from my account by obtaining my bkash otp",
        ),
        ("আইনানুগ কর্তৃত্ব বহির্ভূত ই-ট্রানজেকশনের অপরাধ",),
    ),
    (
        "cyber_computer_damage",
        (
            "কম্পিউটারের তথ্য মুছে", "ডাটাবেজ থেকে তথ্য মুছে",
            "ডেটাবেজ থেকে তথ্য মুছে", "ফাইল নষ্ট", "ফাইল মুছে",
            "গুরুত্বপূর্ণ তথ্য মুছে", "তথ্য মুছে দিয়েছে", "তথ্য মুছে দিয়েছে",
            "ওয়েবসাইট হ্যাক করে তথ্য মুছে", "ওয়েবসাইট হ্যাক করে তথ্য মুছে",
            "সেবা বন্ধ করে দিয়েছে", "সেবা বন্ধ করে দিয়েছে",
            "malware", "data destruction", "computer system damage",
            "deletes computer data", "deleting computer data",
            "deleted computer data", "computer data deletion",
            "deletes data from a computer", "erases computer data",
        ),
        ("কম্পিউটার, কম্পিউটার সিস্টেম ও সাইবার স্পেসের ভৌত অবকাঠামো",),
    ),
    (
        "cyber_investigation",
        (
            "সাইবার অপরাধ তদন্তের দায়িত্ব", "সাইবার অপরাধ তদন্তের দায়িত্ব",
            "তদন্তের দায়িত্ব কার", "তদন্তের দায়িত্ব কার",
            "তদন্তকারী অফিসার", "যৌথ তদন্ত", "তদন্তের সময়সীমা",
            "তদন্তের সময়সীমা", "cybercrime investigation",
            "cybercrime investigation team", "joint investigation",
            "joint investigation team", "team formed to investigate cybercrime",
        ),
        ("তদন্ত",),
    ),
    (
        "cyber_search_seizure",
        (
            "মোবাইল জব্দ", "কম্পিউটার জব্দ", "ডিভাইস জব্দ",
            "mobile device জব্দ", "computer or mobile device",
            "device জব্দ", "তল্লাশি ও জব্দ", "search and seizure",
            "seize a device", "seize mobile phones", "seize mobile phone",
            "seize computers", "seize a computer", "police seize",
            "seizure of mobile phones", "seizure of computers",
            "can the police seize",
        ),
        ("তল্লাশি ও জব্দ", "বেআইনি প্রবেশ বা অনুপ্রবেশ বা হ্যাকিং"),
    ),
    (
        "cyber_forensics",
        (
            "ডিজিটাল ফরেনসিক", "digital forensic", "forensic lab",
            "digital forensic laboratory", "role of a digital forensic lab",
        ),
        ("ডিজিটাল ফরেনসিক ল্যাব", "মান নিয়ন্ত্রণ"),
    ),
    (
        "cyber_evidence",
        (
            "ডিজিটাল প্রমাণ", "স্ক্রিনশট প্রমাণ", "স্ক্রিনশট কি প্রমাণ",
            "প্রমাণ হিসেবে ব্যবহার", "screenshot", "screenshot as evidence",
            "digital evidence",
        ),
        ("তথ্য সংরক্ষণ", "সাক্ষ্যগত মুল্য"),
    ),
    (
        "cyber_extraterritorial",
        (
            "বিদেশে বসে", "বিদেশ থেকে", "বিদেশে অবস্থান",
            "বিদেশে থাকা ব্যক্তি", "foreign country", "outside bangladesh",
            "residing abroad", "while residing abroad",
            "commits a cybercrime abroad",
        ),
        ("আইনের অতিরাষ্ট্রিক প্রয়োগ",),
    ),
    (
        "cyber_evidence_preservation",
        (
            "তথ্য-উপাত্ত সংরক্ষণ", "তথ্য উপাত্ত সংরক্ষণ",
            "ডিজিটাল প্রমাণ সংরক্ষণ", "digital evidence preservation",
            "preserve digital evidence", "preserving digital information",
            "preserve digital information", "preservation of digital information",
            "preserving digital information during cyber investigation",
            "preserve electronic information for investigation",
            "ডিজিটাল তথ্য তদন্তের জন্য সংরক্ষণ",
        ),
        ("তথ্য সংরক্ষণ",),
    ),
    (
        "consumer_adulteration",
        ("ভেজাল", "adulterat"),
        ("ভেজাল", "adulterat"),
    ),
    (
        "counterfeit_product",
        ("নকল পণ্য", "counterfeit", "fake product"),
        ("পণ্যের নকল", "নকল প্রস্তুত", "counterfeit", "fake product"),
    ),
    (
        "weight_tampering",
        (
            "ওজনে কারচুপি", "বাটখারায় কারচুপি", "deceptive weight",
            "weight tampering", "manipulates weighing measurements",
            "manipulated weighing measurements", "tampered weighing scales",
            "manipulates the weighing scale", "manipulates weighing",
        ),
        ("ওজনে কারচুপির দণ্ড", "বাটখারা বা ওজন পরিমাপক যন্ত্রে কারচুপির দণ্ড"),
    ),
    (
        "underweight_product",
        (
            "কম ওজন",
            "ওজন কম",
            "ওজনে কম",
            "কম ওজনে",
            "প্রতিশ্রুত ওজন",
            "ওজনের চেয়ে কম",
            "ওজনের চেয়ে কম",
            "গ্রাম দিয়েছে",
            "গ্রাম দিয়েছে",
            "কেজির বদলে",
            "short weight",
            "less than the promised quantity",
            "less than promised quantity",
            "received less than promised",
            "short quantity",
        ),
        ("ওজনে কারচুপির দণ্ড",),
    ),
    (
        "overpricing",
        (
            "অধিক মূল্যে", "বেশি দাম", "অতিরিক্ত দাম", "দামের চেয়ে বেশি",
            "দামের চেয়ে বেশি", "বিলে অতিরিক্ত চার্জ",
            "বিলের সঙ্গে অতিরিক্ত চার্জ", "একই পণ্যের জন্য আলাদা দাম",
            "আলাদা ক্রেতার কাছ থেকে আলাদা দাম", "overprice",
            "বিলের সময় বেশি টাকা", "বিলের সময় বেশি টাকা",
            "মেনুতে এক দাম", "menu price mismatch",
            "overcharge", "different price for buyers",
            "more than the printed price", "above the printed price",
            "more than mrp", "above mrp", "over the mrp",
            "charged extra over mrp", "গায়ে লেখা দামের বেশি",
            "প্যাকেটের গায়ে লেখা দামের বেশি",
            "charges more than the printed price",
            "higher than the printed price",
            "more than the listed price",
            "charges more than the menu price",
            "more than the price listed on its menu",
            "above menu price",
        ),
        ("মূল্যের অধিক", "অধিক মূল্যে", "বেশি দাম", "overprice", "overcharge"),
    ),
    (
        "missing_price_label",
        (
            "মূল্য লেখা নেই", "দাম লেখা নেই", "মূল্য উল্লেখ নেই",
            "মূল্য লেখা না থাকলে", "দাম লেখা না থাকলে",
            "মূল্যের তালিকা নেই", "price not displayed", "price tag missing",
            "fails to display a price list",
            "does not display a price list",
            "not display a price list",
            "price list is not displayed",
            "no price list displayed",
            "price list display", "display price list",
            "price list is missing from display",
            "দোকানে মূল্য তালিকা প্রদর্শন",
        ),
        ("মূল্যের তালিকা প্রদর্শন না করিবার দণ্ড",),
    ),
    (
        "false_product_information",
        (
            "মিথ্যা বিজ্ঞাপন", "ভুল বিজ্ঞাপন", "মিথ্যা তথ্য", "ভুল তথ্য",
            "তথ্য গোপন", "false advertising", "misleading advertisement",
            "false information about a product",
            "advertisement provides false information",
            "misleading product information",
        ),
        ("মিথ্যা বিজ্ঞাপন দ্বারা ক্রেতা",),
    ),
    (
        "defective_product",
        (
            "পণ্য ত্রুটিপূর্ণ", "পণ্যের ত্রুটি", "পণ্য নষ্ট", "নষ্ট পণ্য",
            "ত্রুটি পাওয়া গেলে", "ত্রুটি পাওয়া গেলে", "ত্রুটি পেলে",
            "মোবাইল নষ্ট", "ফোন নষ্ট", "কয়েক দিনের মধ্যে নষ্ট",
            "কয়েক দিনের মধ্যে নষ্ট",
            "ওয়ারেন্টি থাকা সত্ত্বেও", "ওয়ারেন্টি থাকা সত্ত্বেও",
            "ওয়ারেন্টি দিতে অস্বীকার", "ওয়ারেন্টি দিতে অস্বীকার",
            "ত্রুটিপূর্ণ পণ্য", "defective product", "product defect",
            "warranty refused",
            "refuse to provide warranty service",
            "refuses to provide warranty service",
            "warranty service refused",
            "refusal of warranty service",
            "warranty service denied",
        ),
        ("পণ্যের ত্রুটি পরীক্ষা", "দেওয়ানী প্রতিকার", "দেওয়ানী প্রতিকার"),
    ),
    (
        "consumer_complaint",
        (
            "ভোক্তা অধিকার লঙ্ঘিত", "ভোক্তা অধিকার লঙ্ঘন",
            "ভোক্তা অধিদপ্তরে অভিযোগ", "ভোক্তা অধিকার অধিদপ্তর",
            "ভোক্তা অধিকার অভিযোগ", "অভিযোগ করতে কি কোনো ফি",
            "অভিযোগ করার জন্য কি কোনো ফি", "complaint fee",
            "অভিযোগকারী জরিমানার অংশ", "জরিমানার টাকার অংশ",
            "অভিযোগকারী কি জরিমানার কোনো অংশ", "fine share",
            "complainant get any portion",
            "consumer complaint",
            "consumer rights are violated",
            "my consumer rights were violated",
            "where should i file a complaint",
            "file a consumer rights complaint",
            "fee for filing a complaint",
            "filing fee for a consumer complaint",
            "fee for filing a consumer complaint",
            "complainant entitled to receive any portion of the imposed fine",
            "complainant receive a portion of the fine",
        ),
        (
            "অভিযোগ",
            "অভিযোগ এবং জরিমানার টাকায় অভিযোগকারীর অংশ",
            "অভিযোগ এবং জরিমানার টাকায় অভিযোগকারীর অংশ",
        ),
    ),
    (
        "consumer_limitation",
        (
            "ভোক্তা অভিযোগের সময়সীমা", "ভোক্তা অভিযোগের সময়সীমা",
            "অভিযোগ করার সময়সীমা", "অভিযোগ করার সময়সীমা",
            "অভিযোগ দায়েরের সময়সীমা", "অভিযোগ দায়েরের সময়সীমা",
            "অভিযোগের সময়সীমা", "অভিযোগের সময়সীমা",
            "কত দিনের মধ্যে অভিযোগ", "within how many days to complain",
            "consumer complaint deadline", "consumer complaint time limit",
            "time limit for filing a consumer rights complaint",
            "deadline for filing a consumer complaint",
            "within how many days can i file a consumer complaint",
        ),
        ("তামাদি",),
    ),
    (
        "consumer_food_safety",
        (
            "খাবারে নিষিদ্ধ দ্রব্য", "খাদ্যে নিষিদ্ধ দ্রব্য",
            "ক্ষতিকর উপাদান", "খাবারে ক্ষতিকর", "food adulteration",
            "harmful ingredients", "prohibited substances in food",
            "mixing prohibited substances into food",
            "mix prohibited substances into food",
            "prohibited substances mixed into food",
        ),
        ("খাদ্য পণ্যে নিষিদ্ধ দ্রব্যের মিশ্রণের দণ্ড", "ভেজাল পণ্য বা ঔষধ বিক্রয়ের দণ্ড"),
    ),
    (
        "stale_food",
        ("বাসি খাবার", "পচা খাবার", "stale food", "spoiled food"),
        ("সেবা গ্রহীতার জীবন বা নিরাপত্তা বিপন্নকারী কার্য",),
    ),
    (
        "wage_payment_deadline",
        (
            "বেতন কত দিনের মধ্যে", "কত দিনের মধ্যে বেতন",
            "মজুরি কত দিনের মধ্যে", "মজুরী কত দিনের মধ্যে",
            "কত দিনের মধ্যে মজুরি", "কত দিনের মধ্যে মজুরী",
            "বেতন পরিশোধের সময়", "বেতন পরিশোধের সময়সীমা",
            "মজুরি পরিশোধের সময়", "মজুরী পরিশোধের সময়",
            "salary payment deadline", "wage payment deadline",
            "within how many days must a worker's wages be paid",
            "within how many days must wages be paid",
            "when must a worker's wages be paid",
            "when are workers' wages paid",
            "wages be paid",
        ),
        ("মজুরী পরিশোধের সময়",),
    ),
    (
        "wage_deductions",
        (
            "বেতন কেটে", "বেতন কাট", "বেতন থেকে কর্তন", "মজুরি কেটে",
            "মজুরী কেটে", "মজুরি কর্তন", "মজুরী কর্তন", "ইচ্ছামতো বেতন",
            "ইচ্ছামত বেতন", "salary deduction", "deduct salary",
            "deduct wages",
            "deducting wages from a worker's salary",
            "legally permitted reasons for deducting wages",
            "permitted reasons for wage deductions",
            "permitted wage deductions",
            "deductions from a worker's wages",
            "what can be deducted from wages",
        ),
        ("মজুরী হইতে কর্তনযোগ্য বিষয়াদি", "মজুরী হইতে অন্যান্য কর্তন"),
    ),
    (
        "minimum_wage",
        (
            "ন্যূনতম মজুরি", "ন্যূনতম মজুরী", "নিম্নতম মজুরি",
            "নিম্নতম মজুরী", "ন্যূনতম বেতন", "minimum wage",
            "minimum wages",
        ),
        (
            "নিম্নতম মজুরী বোর্ড প্রতিষ্ঠা",
            "নিম্নতম মজুরী হারের সুপারিশ",
            "নিম্নতম মজুরী হার ঘোষণা",
            "নিম্নতম মজুরী হারের পর্যায়ক্রমিক পর্যালোচনা",
            "নিম্নতম মজুরী প্রত্যেক মালিকের উপর",
            "নিম্নতম মজুরী হারের কম হারে মজুরী প্রদান নিষিদ্ধ",
        ),
    ),
    (
        "sick_leave",
        ("অসুস্থতাজনিত ছুটি", "অসুস্থ হলে", "পীড়া-ছুটি", "sick leave", "sick leave days"),
        ("পীড়া-ছুটি",),
    ),
    (
        "casual_leave",
        ("নৈমিত্তিক ছুটি", "casual leave"),
        ("নৈমিত্তিক ছুটি",),
    ),
    (
        "annual_leave",
        ("বাৎসরিক ছুটি", "বার্ষিক ছুটি", "annual leave", "earned leave"),
        ("মজুরীসহ বাৎসরিক ছুটি",),
    ),
    (
        "weekly_holiday",
        ("সাপ্তাহিক ছুটি", "weekly holiday", "weekly day off"),
        ("সাপ্তাহিক ছুটি", "ক্ষতিপূরণমূলক সাপ্তাহিক ছুটি"),
    ),
    (
        "festival_holiday",
        (
            "উৎসব ছুটি", "সরকারি ছুটির দিনে", "সরকারী ছুটির দিনে",
            "festival holiday", "festival holiday wages",
            "wages during festival holidays", "paid festival holiday",
            "festival leave pay", "উৎসবের ছুটির মজুরি",
            "উৎসব ছুটিতে বেতন", "উৎসবের ছুটি", "ছুটির মজুরির নিয়ম",
        ),
        ("উৎসব ছুটি", "ছুটি অথবা বন্ধের সময়ের মজুরী হিসাব"),
    ),
    (
        "working_hours",
        (
            "দৈনিক কর্মঘণ্টা", "দৈনিক কর্মঘন্টা", "কর্মঘণ্টা",
            "কর্মঘন্টা", "দিনে ১২ ঘণ্টা", "দিনে ১২ ঘন্টা",
            "দৈনিক কত ঘণ্টা", "দৈনিক কত ঘন্টা", "১২ ঘণ্টা কাজ",
            "১২ ঘন্টা কাজ", "working hours", "daily work hours",
            "working hour limits", "daily and weekly working hours",
            "daily and weekly working hour limits",
            "daily work hour limit", "weekly work hour limit",
        ),
        (
            "দৈনিক কর্মঘণ্টা", "সাপ্তাহিক কর্মঘণ্টা",
            "কর্ম সময়ের সমপ্রসারণ",
        ),
    ),
    (
        "leave_cancellation",
        ("ছুটি বাতিল", "ছুটি বন্ধ করে", "leave cancelled", "cancel annual leave"),
        ("ছুটি",),
    ),
    (
        "workplace_safety",
        (
            "কর্মক্ষেত্রে নিরাপত্তা", "কারখানার নিরাপত্তা", "আগুন লাগলে",
            "অগ্নিকাণ্ড", "অগ্নিকান্ড", "বিপজ্জনক পরিবেশ",
            "fire safety", "workplace safety", "unsafe workplace",
            "prevent fires in a factory", "preventing fires in a factory",
            "factory fire prevention", "factory building safety",
            "safety of factory buildings", "building and machinery safety",
            "factory machinery safety",
            "prevent fires in a factory",
            "factory buildings and machinery safety",
            "আগুন লাগা ঠেকাতে", "আগুন লাগা প্রতিরোধ",
            "who is responsible for factory building safety",
            "employer responsible for machinery safety",
            "responsibility for building and machinery safety",
            "building or machinery safety responsibility",
            "কারখানার ভবন ও যন্ত্রপাতির নিরাপত্তার দায়িত্ব",
        ),
        ("ভবন ও যন্ত্রপাতির নিরাপত্তা", "অগ্নিকান্ড সম্পর্কে সতর্কতা অবলম্বন"),
    ),
    (
        "resignation",
        (
            "চাকরি ছেড়ে", "চাকরি ছেড়ে", "চাকরি ছাড়তে", "চাকরি ছাড়তে",
            "চাকরি থেকে পদত্যাগ", "পদত্যাগ", "ইস্তফা", "resign", "resignation",
        ),
        ("শ্রমিক কর্তৃক চাকুরীর অবসান",),
    ),
    (
        "final_settlement",
        (
            "চাকরি ছাড়ার পর পাওনা", "চাকরি ছাড়ার পর পাওনা",
            "চাকরি থেকে অব্যাহতি পাওয়ার পর", "চাকরি থেকে অব্যাহতি পাওয়ার পর",
            "চূড়ান্ত পাওনা", "চূড়ান্ত পাওনা", "final settlement",
            "final dues", "final dues after termination",
            "final dues be paid", "payment of final dues",
            "final dues after termination of employment",
        ),
        ("শ্রমিকের চূড়ান্ত পাওনা পরিশোধের মেয়াদ",),
    ),
    (
        "labour_grievance",
        (
            "শ্রমিকের অভিযোগ", "মালিকের অন্যায় আচরণ", "মালিকের অন্যায় আচরণ",
            "শ্রমিকের সাথে অন্যায়", "শ্রমিকের সঙ্গে অন্যায়",
            "শ্রমিকের সাথে অন্যায়", "শ্রমিকের অধিকার লঙ্ঘিত",
            "অভিযোগের সময়সীমা", "অভিযোগের সময়সীমা",
            "labour grievance", "labor grievance",
            "worker complaint procedure", "worker file a complaint",
            "file a complaint against the employer",
            "how to file a worker complaint",
            "worker follow to file a complaint",
            "worker to file a complaint",
            "how does a worker raise a grievance",
            "worker grievance procedure",
            "employee complaint process",
            "অভিযোগ জানানোর পদ্ধতি",
        ),
        ("অভিযোগ পদ্ধতি",),
    ),
    (
        "disciplinary_action",
        (
            "disciplinary action", "disciplinary procedure",
            "before taking disciplinary action",
            "procedure before disciplinary action",
        ),
        ("শাস্তির পদ্ধতি",),
    ),
    (
        "unpaid_wages",
        (
            "বকেয়া মজুরি",
            "বকেয়া মজুরী",
            "বকেয়া বেতন",
            "মজুরি দেয়নি",
            "মজুরী দেয়নি",
            "বেতন দেয়নি",
            "বেতন দিচ্ছে না",
            "মজুরি দিচ্ছে না",
            "মজুরী দিচ্ছে না",
            "বেতন পাচ্ছি না",
            "মজুরি পাচ্ছি না",
            "মজুরী পাচ্ছি না",
            "ওভারটাইমের টাকা না দিলে",
            "ওভারটাইমের টাকা দেয়নি",
            "ওভারটাইমের টাকা দেয়নি",
            "overtime wages unpaid",
            "বেতন আটকে",
            "মজুরি আটকে",
            "মজুরী আটকে",
            "বেতন পরিশোধ হয়নি",
            "মজুরি পরিশোধ হয়নি",
            "মজুরী পরিশোধ হয়নি",
            "salary had not been paid",
            "salary has not been paid",
            "salary was not paid",
            "salary has been unpaid",
            "salary not paid",
            "salary is not being paid",
            "missing salary",
            "not received salary",
            "not paid my salary",
            "not paid my wages",
            "employer has not paid",
            "employer hasn't paid",
            "employer did not pay",
            "employer didn't pay",
            "employer doesn't pay",
            "employer does not pay",
            "has not paid my salary",
            "hasn't paid my salary",
            "did not pay my salary",
            "didn't pay my salary",
            "does not pay my salary",
            "doesn't pay my salary",
            "unpaid wage",
            "unpaid wages",
            "unpaid salary",
            "outstanding wages",
            "recover outstanding wages",
            "salary unpaid for two months",
            "wages unpaid for two months",
            "salary withheld",
            "wages withheld",
        ),
        (
            "মজুরী হইতে কর্তন বা মজুরী বিলম্বে পরিশোধ",
            "মজুরি হইতে কর্তন বা মজুরি বিলম্বে পরিশোধ",
            "unpaid wage",
        ),
    ),
    (
        "termination_without_cause",
        (
            "কোনো কারণ ছাড়াই", "কোনো কারণ ছাড়াই",
            "কারণ ছাড়াই চাকরি", "কারণ ছাড়াই চাকরি",
            "চাকরি থেকে বাদ", "without cause", "without reason",
            "without a valid reason",
            "dismissed without a valid reason",
            "dismisses a worker without a valid reason",
        ),
        ("বরখাস্ত, ইত্যাদি ব্যতীত",),
    ),
    (
        "termination",
        (
            "চাকরিচ্যুত", "বরখাস্ত", "চাকুরি হইতে অপসারণ",
            "termination", "dismissal",
        ),
        (
            "চাকরিচ্যুত",
            "চাকরি থেকে বাদ",
            "কারণ ছাড়াই চাকরি",
            "কারণ ছাড়াই চাকরি",
            "বিনা কারণে চাকরিচ্যুত",
            "বরখাস্ত",
            "চাকুরি হইতে অপসারণ",
            "শাস্তির পদ্ধতি",
            "অসদাচরণ এবং দণ্ড-প্রাপ্তির ক্ষেত্রে শাস্তি",
            "বরখাস্ত, ইত্যাদি ব্যতীত",
            "termination",
            "dismissal",
        ),
    ),
    (
        "illegal_lockout",
        ("লকআউট", "লক-আউট", "lockout", "illegal lockout"),
        ("লক-আউট", "বেআইনী ধর্মঘট", "illegal lockout"),
    ),
    (
        "workplace_accident",
        (
            "কর্মস্থলের দুর্ঘটনা", "শ্রমিকের দুর্ঘটনা", "কর্মস্থলে আহত",
            "কাজের সময় আহত", "কর্মস্থলে আঘাত", "workplace accident",
            "দুর্ঘটনায় আহত", "দুর্ঘটনায় আহত", "কারখানায় আহত",
            "কারখানায় আহত", "কর্মস্থলে দুর্ঘটনা",
            "workplace injury", "injured at work",
        ),
        (
            "ক্ষতিপূরণ প্রদানের জন্য মালিকের দায়িত্ব",
            "ক্ষতিপূরণ পরিমাণ",
            "মজুরী হিসাবের পদ্ধতি",
        ),
    ),
    (
        "maternity",
        ("মাতৃত্ব", "প্রসূতি", "maternity"),
        (
            "প্রসূতি কল্যাণ সুবিধা প্রাপ্তির অধিকার",
            "প্রসূতি কল্যাণ সুবিধা পরিশোধ সংক্রান্ত পদ্ধতি",
        ),
    ),
    (
        "appeal",
        ("আপিল", "আপীল", "appeal"),
        ("আপিল", "আপীল", "appeal"),
    ),
    (
        "civil_remedy",
        ("দেওয়ানি প্রতিকার", "দেওয়ানি প্রতিকার", "civil remedy"),
        ("দেওয়ানি প্রতিকার", "দেওয়ানি প্রতিকার", "civil remedy"),
    ),
)
TOPIC_RETRIEVAL_QUERIES = {
    "overtime": "শ্রমিক অধিকাল কাজের ভাতা",
    "expired_product": "ভোক্তা অধিকার মেয়াদোত্তীর্ণ পণ্য বিক্রি",
    "undelivered_product": "প্রতিশ্রুত পণ্য বা সেবা যথাযথভাবে বিক্রয় বা সরবরাহ না করিবার দণ্ড",
    "cyber_fraud": "সাইবার স্পেসে প্রতারণার অপরাধ",
    "cyber_hacking": "কম্পিউটার ডিজিটাল ডিভাইস বেআইনি প্রবেশ দণ্ড",
    "cyber_blackmail": "সাইবার ব্ল্যাকমেইলিং যৌন হয়রানি",
    "cyber_identity_fraud": "সাইবার স্পেসে জালিয়াতির অপরাধ ও দণ্ড সাইবার স্পেসে প্রতারণার অপরাধ",
    "cyber_digital_forgery": "সাইবার স্পেসে জালিয়াতির অপরাধ ও দণ্ড",
    "cyber_hate": "সাইবার স্পেসে ধর্মীয় বা জাতিগত বিষয়ে সহিংসতা ঘৃণা বিদ্বেষ",
    "cyber_procedure": "সাইবার সুরক্ষা আইন মামলা দায়ের ও অপরাধ বিচারার্থ গ্রহণ অপরাধের বিচার ও আপিল",
    "cyber_evidence_preservation": "সাইবার সুরক্ষা আইন তথ্য সংরক্ষণ ডিজিটাল প্রমাণ",
    "cyber_critical_infrastructure": "গুরুত্বপূর্ণ তথ্য পরিকাঠামোতে বে-আইনি প্রবেশ বা হ্যাকিং",
    "cyber_terrorism": "সাইবার সন্ত্রাসী কার্য সংঘটনের অপরাধ ও দণ্ড",
    "cyber_e_transaction": "আইনানুগ কর্তৃত্ব বহির্ভূত ই-ট্রানজেকশনের অপরাধ ও দণ্ড",
    "cyber_computer_damage": "কম্পিউটার সিস্টেম ও সাইবার স্পেসের ভৌত অবকাঠামোর ক্ষতিসাধন",
    "cyber_investigation": "সাইবার অপরাধ তদন্ত দল গঠন তদন্তকারী অফিসার",
    "cyber_search_seizure": "সাইবার আইনে তল্লাশি ও জব্দ",
    "cyber_forensics": "ডিজিটাল ফরেনসিক ল্যাব এবং ডিজিটাল ফরেনসিক ল্যাবের মান নিয়ন্ত্রণ",
    "cyber_evidence": "তথ্য সংরক্ষণ ও সাক্ষ্যগত মুল্য",
    "cyber_extraterritorial": "সাইবার আইনের অতিরাষ্ট্রিক প্রয়োগ",
    "consumer_adulteration": "ভেজাল পণ্য ঔষধ বিক্রয়",
    "counterfeit_product": "নকল পণ্য প্রস্তুত উৎপাদন",
    "weight_tampering": "ওজনে কারচুপি বাটখারা ওজন",
    "underweight_product": "প্রতিশ্রুত ওজন অপেক্ষা কম পণ্য সরবরাহ",
    "overpricing": "অধিক মূল্যে পণ্য বিক্রয় ভোক্তা",
    "missing_price_label": "মূল্যের তালিকা প্রদর্শন না করিবার দণ্ড",
    "false_product_information": "মিথ্যা বিজ্ঞাপন দ্বারা ক্রেতা সাধারণকে প্রতারিত করিবার দণ্ড",
    "defective_product": "পণ্যের ত্রুটি পরীক্ষা দেওয়ানী প্রতিকার",
    "consumer_complaint": "ভোক্তা অধিকার অভিযোগ জরিমানার টাকায় অভিযোগকারীর অংশ",
    "consumer_limitation": "ভোক্তা অধিকার অভিযোগ কারণ উদ্ভব ৩০ দিনের মধ্যে",
    "consumer_food_safety": "খাদ্য পণ্যে নিষিদ্ধ দ্রব্যের মিশ্রণের দণ্ড",
    "stale_food": "সেবা গ্রহীতার জীবন বা নিরাপত্তা বিপন্নকারী কার্য",
    "unpaid_wages": "শ্রমিকের বকেয়া মজুরি বিলম্বে পরিশোধ",
    "wage_payment_deadline": "মজুরী পরিশোধের সময়",
    "wage_deductions": "মজুরী হইতে কর্তনযোগ্য বিষয়াদি মজুরী হইতে অন্যান্য কর্তন",
    "minimum_wage": "নিম্নতম মজুরী বোর্ড প্রতিষ্ঠা নিম্নতম মজুরী হার ঘোষণা",
    "sick_leave": "শ্রমিক পীড়া-ছুটি",
    "casual_leave": "শ্রমিক নৈমিত্তিক ছুটি",
    "annual_leave": "শ্রমিক মজুরীসহ বাৎসরিক ছুটি",
    "weekly_holiday": "শ্রমিক সাপ্তাহিক ছুটি ক্ষতিপূরণমূলক সাপ্তাহিক ছুটি",
    "festival_holiday": "শ্রমিক উৎসব ছুটি",
    "working_hours": "শ্রমিক দৈনিক কর্মঘণ্টা সাপ্তাহিক কর্মঘণ্টা",
    "leave_cancellation": "শ্রম আইনে ছুটি বাতিলের বিধান",
    "workplace_safety": "শ্রমিক ভবন যন্ত্রপাতির নিরাপত্তা অগ্নিকান্ড সম্পর্কে সতর্কতা",
    "resignation": "শ্রমিক কর্তৃক চাকুরীর অবসান",
    "final_settlement": "শ্রমিকের চূড়ান্ত পাওনা পরিশোধের মেয়াদ",
    "labour_grievance": "শ্রম আইন শ্রমিকের অভিযোগ পদ্ধতি",
    "disciplinary_action": "শ্রমিক শাস্তির পদ্ধতি",
    "termination_without_cause": "বরখাস্ত ইত্যাদি ব্যতীত মালিক কর্তৃক শ্রমিকের চাকুরীর অবসান",
    "termination": "শ্রমিক বরখাস্ত নোটিশ শাস্তির পদ্ধতি",
    "illegal_lockout": "শ্রমিক বেআইনি লকআউট শ্রম আইন",
    "workplace_accident": "শ্রমিক কর্মস্থলে দুর্ঘটনা ক্ষতিপূরণ",
    "maternity": "প্রসূতি কল্যাণ সুবিধা প্রাপ্তির অধিকার",
    "appeal": "আইনি আপিল",
    "civil_remedy": "দেওয়ানি প্রতিকার ক্ষতিপূরণ",
}
TOPIC_RULE_DOMAINS = {
    "overtime": frozenset({"labour_law"}),
    "expired_product": frozenset({"consumer_rights"}),
    "undelivered_product": frozenset({"consumer_rights"}),
    "cyber_fraud": frozenset({"cyber_law"}),
    "cyber_hacking": frozenset({"cyber_law"}),
    "cyber_blackmail": frozenset({"cyber_law"}),
    "cyber_identity_fraud": frozenset({"cyber_law"}),
    "cyber_digital_forgery": frozenset({"cyber_law"}),
    "cyber_hate": frozenset({"cyber_law"}),
    "cyber_procedure": frozenset({"cyber_law"}),
    "cyber_evidence_preservation": frozenset({"cyber_law"}),
    "cyber_critical_infrastructure": frozenset({"cyber_law"}),
    "cyber_terrorism": frozenset({"cyber_law"}),
    "cyber_e_transaction": frozenset({"cyber_law"}),
    "cyber_computer_damage": frozenset({"cyber_law"}),
    "cyber_investigation": frozenset({"cyber_law"}),
    "cyber_search_seizure": frozenset({"cyber_law"}),
    "cyber_forensics": frozenset({"cyber_law"}),
    "cyber_evidence": frozenset({"cyber_law"}),
    "cyber_extraterritorial": frozenset({"cyber_law"}),
    "consumer_adulteration": frozenset({"consumer_rights"}),
    "counterfeit_product": frozenset({"consumer_rights"}),
    "weight_tampering": frozenset({"consumer_rights"}),
    "underweight_product": frozenset({"consumer_rights"}),
    "overpricing": frozenset({"consumer_rights"}),
    "missing_price_label": frozenset({"consumer_rights"}),
    "false_product_information": frozenset({"consumer_rights"}),
    "defective_product": frozenset({"consumer_rights"}),
    "consumer_complaint": frozenset({"consumer_rights"}),
    "consumer_limitation": frozenset({"consumer_rights"}),
    "consumer_food_safety": frozenset({"consumer_rights"}),
    "stale_food": frozenset({"consumer_rights"}),
    "unpaid_wages": frozenset({"labour_law"}),
    "wage_payment_deadline": frozenset({"labour_law"}),
    "wage_deductions": frozenset({"labour_law"}),
    "minimum_wage": frozenset({"labour_law"}),
    "sick_leave": frozenset({"labour_law"}),
    "casual_leave": frozenset({"labour_law"}),
    "annual_leave": frozenset({"labour_law"}),
    "weekly_holiday": frozenset({"labour_law"}),
    "festival_holiday": frozenset({"labour_law"}),
    "working_hours": frozenset({"labour_law"}),
    "leave_cancellation": frozenset({"labour_law"}),
    "workplace_safety": frozenset({"labour_law"}),
    "resignation": frozenset({"labour_law"}),
    "final_settlement": frozenset({"labour_law"}),
    "labour_grievance": frozenset({"labour_law"}),
    "disciplinary_action": frozenset({"labour_law"}),
    "termination_without_cause": frozenset({"labour_law"}),
    "termination": frozenset({"labour_law"}),
    "illegal_lockout": frozenset({"labour_law"}),
    "workplace_accident": frozenset({"labour_law"}),
    "maternity": frozenset({"labour_law"}),
    "appeal": frozenset({"labour_law", "cyber_law"}),
    "civil_remedy": frozenset({"consumer_rights"}),
}
ACTION_PROCEDURE_SECTIONS = {
    ("cyber_law", "40"): {
        "cyber_fraud",
        "cyber_hacking",
        "cyber_blackmail",
        "cyber_identity_fraud",
        "cyber_digital_forgery",
        "cyber_hate",
        "cyber_critical_infrastructure",
        "cyber_terrorism",
        "cyber_e_transaction",
        "cyber_computer_damage",
        "cyber_investigation",
        "cyber_search_seizure",
        "cyber_evidence",
        "cyber_extraterritorial",
    },
    (
        "consumer_rights",
        "66",
    ): {
        "expired_product",
        "undelivered_product",
        "consumer_adulteration",
        "consumer_food_safety",
        "counterfeit_product",
        "defective_product",
        "stale_food",
        "weight_tampering",
        "underweight_product",
        "overpricing",
    },
    ("consumer_rights", "60"): {
        "expired_product",
        "undelivered_product",
        "consumer_adulteration",
        "consumer_food_safety",
        "counterfeit_product",
        "defective_product",
        "stale_food",
        "weight_tampering",
        "underweight_product",
        "overpricing",
        "consumer_complaint",
        "consumer_limitation",
    },
    ("consumer_rights", "76"): {
        "expired_product",
        "undelivered_product",
        "consumer_adulteration",
        "consumer_food_safety",
        "counterfeit_product",
        "defective_product",
        "stale_food",
        "weight_tampering",
        "underweight_product",
        "overpricing",
        "consumer_complaint",
    },
}
SECTION_SCOPE_REQUIREMENTS = {
    ("consumer_rights", "76"): (
        "অভিযোগকারী জরিমানার অংশ",
        "জরিমানার টাকার অংশ",
        "জরিমানার টাকায় অভিযোগকারীর অংশ",
        "অভিযোগকারী কি জরিমানার কোনো অংশ",
        "fine share",
        "part of the fine",
        "any portion of the fine",
        "any portion of the imposed fine",
        "complainant entitled to receive any portion",
    ),
    ("cyber_law", "17"): (
        "গুরুত্বপূর্ণ তথ্য পরিকাঠামো",
        "গুরুত্বপূর্ণ তথ্য অবকাঠামো",
        "গুরুত্বপূর্ণ সরকারি তথ্য পরিকাঠামো",
        "critical information infrastructure",
        "critical infrastructure",
        "cii",
    ),
}
ACTION_INTENT_MARKERS = (
    "করণীয়",
    "করণীয়",
    "কী করতে পারি",
    "কি করতে পারি",
    "কী করতে পারে",
    "কি করতে পারে",
    "কী করতে পারবেন",
    "কি করতে পারবেন",
    "কী করা যায়",
    "কি করা যায়",
    "কী করা যায়",
    "কি করা যায়",
    "কী করা যাবে",
    "কি করা যাবে",
    "কী করতে হবে",
    "কি করতে হবে",
    "আইনি ব্যবস্থা",
    "আইনগত ব্যবস্থা",
    "ব্যবস্থা নিতে পারি",
    "টাকা ফেরত",
    "refund",
    "কোথায় অভিযোগ",
    "কোথায় অভিযোগ",
    "অভিযোগ করতে হবে",
    "অভিযোগ করতে পারি",
    "অভিযোগ করতে পারে",
    "কী প্রমাণ",
    "কি প্রমাণ",
    "প্রমাণ রাখতে",
    "কি করব",
    "কী করব",
    "কি করবো",
    "কী করবো",
    "কী পদক্ষেপ",
    "কোন পদক্ষেপ",
    "আইনি নোটিশ",
    "প্রতিকার",
    "শাস্তি",
    "দণ্ড",
    "দন্ড",
    "জরিমানা",
    "কী ব্যবস্থা",
    "কি ব্যবস্থা",
    "ব্যবস্থা আছে",
    "ক্ষতিপূরণ",
    "কীভাবে চাই",
    "কিভাবে চাই",
    "what should i do",
    "what can i do",
    "how do i file",
    "how to complain",
    "what steps",
    "legal notice",
    "where can i complain",
    "file a complaint",
    "remedy",
    "punishment",
    "penalty",
    "fine",
    "what measures",
    "what action",
    "compensation",
)

_vector_collection = None
_document_collection = None
_vector_store_module = None
_vector_collection_lock = threading.Lock()
_vector_store_module_lock = threading.Lock()
MAX_SOURCE_FILE_BYTES = 20 * 1024 * 1024
MAX_SOURCE_PAGES = 100
MAX_EXTRACTED_TEXT_CHARS = 250_000
SOURCE_CHUNK_SIZE = 1200
SOURCE_CHUNK_OVERLAP = 160
MAX_DOCUMENT_FILE_BYTES = 20 * 1024 * 1024
MAX_DOCUMENT_PAGES = 100
MAX_DOCUMENT_UPLOADS = 5
MAX_DOCUMENT_ANALYSIS_CHUNKS = 10_000
DOCUMENT_UPLOAD_DIR = BACKEND_DIR / "data" / "user_documents"
ADMIN_LAW_UPLOAD_DIR = BACKEND_DIR / "data" / "admin_laws"
DOCUMENT_RETRIEVAL_COUNT = 5
MIN_DOCUMENT_SIMILARITY = 0.48
DOCUMENT_SESSION_COOKIE = "ainsathi_session"
DOCUMENT_SESSION_TTL_SECONDS = 7 * 24 * 60 * 60
DOCUMENT_QUERY_TRANSLATIONS = {
    "শেষ কর্মদিবস": "last working day final workday",
    "কর্মদিবস": "working day workday",
    "নোটিশ": "notice",
    "তারিখ": "date",
    "বেতন": "salary wages pay",
    "মজুরি": "wage salary payment",
    "চাকরিচ্যুতি": "termination dismissal",
    "বরখাস্ত": "dismissal fired",
    "কর্মচারী": "employee staff",
    "নিয়োগ": "employment job",
    "রসিদ": "receipt invoice",
    "পণ্য": "product goods",
    "মেয়াদোত্তীর্ণ": "expired product",
    "ভেজাল": "adulteration contaminated",
    "নকল": "counterfeit fake",
    "ওজন": "weight",
    "প্রতারণা": "fraud scam",
    "হ্যাক": "hacking unauthorized access",
    "ক্ষতিপূরণ": "compensation damages",
    "salary slip": "বেতন স্লিপ payroll statement",
    "payslip": "বেতন স্লিপ payroll statement",
    "gratuity": "গ্র্যাচুইটি final settlement",
    "overtime": "অধিকাল অতিরিক্ত কাজের মজুরি",
    "grievance": "অভিযোগ শ্রমিক অভিযোগ পদ্ধতি",
    "complaint": "অভিযোগ grievance",
    "invoice": "ইনভয়েস রসিদ bill",
    "refund": "টাকা ফেরত refund",
    "warranty": "ওয়ারেন্টি guarantee",
    "receipt": "রসিদ invoice",
    "mrp": "গায়ে লেখা দাম printed price",
    "price list": "মূল্যের তালিকা displayed price",
    "rotten": "পচা বাসি খাবার stale food",
    "wrong item": "ভুল পণ্য wrong product",
    "otp": "ওটিপি one-time password",
    "transaction ID": "লেনদেন নম্বর transaction reference",
    "transaction id": "লেনদেন নম্বর transaction reference",
    "screenshot": "স্ক্রিনশট digital evidence",
    "digital evidence": "ডিজিটাল প্রমাণ screenshot",
    "fir": "এফআইআর police complaint",
    "gd": "জিডি general diary police report",
    "general diary": "জিডি police complaint",
    "pin": "পিন password account security",
    "nagad": "নগদ mobile financial service",
    "bkash": "বিকাশ mobile financial service",
    "blackmail": "ব্ল্যাকমেইল online threat",
    "threatening": "হুমকি online harassment",
    "unauthorized access": "অননুমোদিত প্রবেশ hacking",
    "computer access": "কম্পিউটারে প্রবেশ computer system",
    "digital information": "ডিজিটাল তথ্য data preservation",
    "preservation": "তথ্য সংরক্ষণ evidence preservation",
    "investigation": "তদন্ত cyber investigation",
    "factory fire": "কারখানার অগ্নি নিরাপত্তা fire safety",
    "machinery safety": "যন্ত্রপাতির নিরাপত্তা machinery protection",
    "festival holiday": "উৎসব ছুটি festival wages",
    "notice period": "নোটিশের সময়সীমা termination notice",
    "pay cut": "বেতন কর্তন wage deduction",
    "salary": "বেতন মজুরি wages",
    "wages": "মজুরি salary payment",
    "overcharge": "অতিরিক্ত দাম overpricing",
    "printed price": "গায়ে লেখা দাম MRP",
    "shopkeeper": "দোকানদার বিক্রেতা",
}
DOCUMENT_SUMMARY_MARKERS = (
    "কী তথ্য আছে",
    "কি তথ্য আছে",
    "কী আছে",
    "কি আছে",
    "কী ঘটেছে",
    "কি ঘটেছে",
    "সারসংক্ষেপ",
    "সংক্ষেপে",
    "what information",
    "what is in this pdf",
    "what happened",
    "summarize",
    "summary",
    "overview",
)


def _matched_topic_rules(
    query: str,
    domains: set[str] | None = None,
    *,
    llm_query: str | None = None,
    normalization: dict[str, str | None] | None = None,
) -> list[tuple[str, tuple[str, ...]]]:
    query_normalization = normalization or normalize_query(
        query, llm_query=llm_query
    )
    normalized_query = re.sub(
        r"\s+",
        " ",
        " ".join(
            (
                query,
                str(query_normalization.get("text_bn") or ""),
                str(query_normalization.get("text_en") or ""),
            )
        ).casefold(),
    )
    matched_rules = [
        (name, statute_markers)
        for name, query_markers, statute_markers in TOPIC_RELEVANCE_RULES
        if (
            domains is None
            or bool(TOPIC_RULE_DOMAINS.get(name, frozenset()).intersection(domains))
        )
        and any(marker in normalized_query for marker in query_markers)
    ]
    if any(
        name in {"final_settlement", "termination_without_cause", "disciplinary_action"}
        for name, _ in matched_rules
    ):
        matched_rules = [
            (name, markers)
            for name, markers in matched_rules
            if name != "termination"
        ]
    if any(
        name in {"cyber_search_seizure", "cyber_evidence_preservation"}
        for name, _ in matched_rules
    ):
        matched_rules = [
            (name, markers)
            for name, markers in matched_rules
            if name != "cyber_investigation"
        ]
    if any(
        marker in normalized_query
        for marker in (
            "joint investigation",
            "joint investigation team",
            "যৌথ তদন্ত",
        )
    ):
        matched_rules = [
            (
                name,
                (
                    (
                        "তদন্ত, ইত্যাদি",
                        "তদন্তের সময়সীমা",
                        "তদন্তের সময়সীমা",
                        "তদন্তকারী অফিসারের ক্ষমতা",
                    )
                    if name == "cyber_investigation"
                    else markers
                ),
            )
            for name, markers in matched_rules
        ]
    if any(name == "cyber_critical_infrastructure" for name, _ in matched_rules):
        matched_rules = [
            (name, markers)
            for name, markers in matched_rules
            if name != "cyber_hacking"
        ]
    return matched_rules


def _normalized_topic_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.casefold()).strip()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    init_db()
    yield


app = FastAPI(
    title="Statute-Grounded Bangla Legal Assistant API",
    version="1.0.0",
    lifespan=lifespan,
)

cors_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "*").split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class RegisterRequest(BaseModel):
    full_name: Annotated[str, Field(min_length=1, max_length=200)]
    email: Annotated[str, Field(min_length=3, max_length=320)]
    password: Annotated[str, Field(min_length=1, max_length=128)]
    confirm_password: Annotated[str, Field(min_length=1, max_length=128)]
    role: Literal["citizen", "lawyer", "student"] = "citizen"


class LoginRequest(BaseModel):
    email: Annotated[str, Field(min_length=1, max_length=320)]
    password: Annotated[str, Field(min_length=1, max_length=128)]


class SearchRequest(BaseModel):
    query: Annotated[str, Field(min_length=1, max_length=3000)]
    domain: Domain = "all"
    top_k: int = Field(default=3, ge=1, le=6)
    user_id: int | None = Field(default=None, ge=1)


class CaseAnalysisRequest(BaseModel):
    query: Annotated[str, Field(min_length=1, max_length=3000)]
    domain: Domain = "all"
    top_k: int = Field(default=3, ge=1, le=6)
    user_id: int = Field(ge=1)
    source_id: int | None = Field(default=None, ge=1)


class CasePlanExportRequest(BaseModel):
    query: Annotated[str, Field(min_length=1, max_length=3000)]
    user_id: int = Field(ge=1)
    analysis: dict[str, Any]


class DocumentHistoryTurn(BaseModel):
    query: Annotated[str, Field(min_length=1, max_length=3000)]
    document_ids: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(
        default_factory=list,
        max_length=MAX_DOCUMENT_UPLOADS,
    )


class DocumentAskRequest(BaseModel):
    query: Annotated[str, Field(min_length=1, max_length=3000)]
    user_id: int = Field(ge=1)
    conversation_id: Annotated[str, Field(min_length=8, max_length=128)]
    document_ids: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(
        default_factory=list,
        max_length=MAX_DOCUMENT_UPLOADS,
    )
    history: list[DocumentHistoryTurn] = Field(default_factory=list, max_length=4)


class DocumentCaseAnalysisRequest(DocumentAskRequest):
    domain: Domain = "all"
    top_k: int = Field(default=3, ge=1, le=6)


class DraftRequest(BaseModel):
    query: Annotated[str, Field(min_length=1, max_length=3000)]
    domain: Domain
    document_type: Literal["legal_notice", "complaint"] = "complaint"
    applicant_name: Annotated[str, Field(min_length=1, max_length=200)] = (
        "আবেদনকারীর নাম"
    )
    user_id: int | None = Field(default=None, ge=1)


class BookmarkRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    user_id: int = Field(ge=1)
    domain_bn: Annotated[str, Field(min_length=1, max_length=200)]
    act_name: Annotated[str, Field(min_length=1, max_length=300)]
    section_number: Annotated[str, Field(min_length=1, max_length=40)]
    section_title: Annotated[str, Field(min_length=1, max_length=500)]
    content: Annotated[str, Field(min_length=1, max_length=20000)]
    legal_status: Annotated[str, Field(min_length=1, max_length=100)]


def get_vector_collection():
    """Load and verify the statute index on first use, repairing it if needed."""
    global _vector_collection
    if _vector_collection is None:
        with _vector_collection_lock:
            if _vector_collection is None:
                vector_store = _get_vector_store_module()
                _vector_collection = vector_store.ensure_vector_store()
    return _vector_collection


def _get_vector_store_module():
    global _vector_store_module
    if _vector_store_module is None:
        with _vector_store_module_lock:
            if _vector_store_module is None:
                spec = importlib.util.spec_from_file_location(
                    "statute_vector_store", VECTOR_STORE_SCRIPT
                )
                if spec is None or spec.loader is None:
                    raise RuntimeError(
                        f"Unable to load vector-store module: {VECTOR_STORE_SCRIPT}"
                    )
                module = importlib.util.module_from_spec(spec)
                sys.modules[spec.name] = module
                spec.loader.exec_module(module)
                _vector_store_module = module
    return _vector_store_module


def get_document_collection():
    """Load the isolated uploaded-document collection when required."""
    global _document_collection
    if _document_collection is None:
        with _vector_collection_lock:
            if _document_collection is None:
                _document_collection = (
                    _get_vector_store_module().get_document_collection()
                )
    return _document_collection


def _include_web_search(result: dict[str, object], query: str) -> dict[str, object]:
    result["web_search"] = search_web(query)
    return result


def _result_message(result: object, default: str) -> str:
    if isinstance(result, dict):
        message = result.get("message")
        return str(message) if message else default
    if isinstance(result, (tuple, list)) and len(result) > 1:
        return str(result[1])
    return default


def _validation_outcome(result: object) -> tuple[bool, str]:
    if isinstance(result, (tuple, list)) and len(result) >= 2:
        return bool(result[0]), str(result[1])
    if isinstance(result, dict):
        valid = result.get("valid", result.get("status") == "success")
        return bool(valid), _result_message(result, "ইনপুট যাচাই করা যায়নি।")
    if isinstance(result, bool):
        return result, "ইনপুট যাচাই করা যায়নি।"
    if isinstance(result, str):
        return not result, result or "ভ্যালিডেশন সফল।"
    return False, "ইনপুট যাচাই করা যায়নি।"


def _registration_outcome(result: object) -> tuple[bool, str]:
    if isinstance(result, dict):
        succeeded = result.get("status") == "success" or result.get("success") is True
        return succeeded, _result_message(result, "নিবন্ধন ব্যর্থ হয়েছে।")
    if isinstance(result, (tuple, list)) and result:
        return bool(result[0]), _result_message(result, "নিবন্ধন ব্যর্থ হয়েছে।")
    return False, "নিবন্ধন ব্যর্থ হয়েছে।"


def _login_user(result: object) -> dict[str, object] | None:
    user: object = None
    if isinstance(result, dict):
        if result.get("status") != "success" and result.get("success") is not True:
            return None
        user = result.get("user")
        if user is None and "id" in result:
            user = result
    elif isinstance(result, (tuple, list)) and len(result) > 1 and result[0] is True:
        user = result[1]

    if not isinstance(user, dict):
        return None
    user_id = user.get("id", user.get("user_id"))
    full_name = user.get("full_name", user.get("name"))
    email = user.get("email")
    if user_id is None or not full_name or not email:
        return None
    return {
        "id": user_id,
        "full_name": str(full_name),
        "email": str(email),
        "role": str(user.get("role") or "citizen"),
    }


def _require_user(user_id: int) -> str:
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT role, is_blocked FROM users WHERE id = ?", (user_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        raise HTTPException(status_code=404, detail="ব্যবহারকারী পাওয়া যায়নি।")
    if int(row["is_blocked"] or 0) == 1:
        raise HTTPException(status_code=403, detail="এই অ্যাকাউন্টটি ব্লক করা হয়েছে।")
    return str(row["role"] or "citizen")


def _require_document_session(user_id: int, token: str | None) -> None:
    if not token:
        raise HTTPException(
            status_code=401,
            detail="ব্যক্তিগত PDF ব্যবহারের জন্য আবার লগইন করুন।",
        )
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    session_user_id = get_session_user_id(token_hash)
    if session_user_id != user_id:
        raise HTTPException(
            status_code=401,
            detail="লগইন সেশনটি অবৈধ বা মেয়াদোত্তীর্ণ। আবার লগইন করুন।",
        )


def _normalized_legal_status(value: object) -> str:
    source = str(value or "").lower()
    if not source.strip():
        return "Unknown"
    if any(term in source for term in ("repeal", "বিলুপ্ত", "রহিত")):
        return "Repealed"
    if any(term in source for term in ("amend", "সংশোধ")):
        return "Amended"
    return "Active"


def _confidence(distance: object) -> float:
    try:
        value = float(distance)
    except (TypeError, ValueError):
        return 0.0
    return round(max(0.0, min(100.0, (1.0 - value) * 100)), 1)


def _is_chat_intent(query: str) -> bool:
    normalized = re.sub(r"[^\w]+", " ", query.casefold()).strip()
    padded_query = f" {normalized} "
    return any(
        f" {re.sub(r'[^\w]+', ' ', intent.casefold()).strip()} " in padded_query
        for intent in CHAT_INTENTS
    )


def _search_terms(text: str) -> set[str]:
    normalized = text.casefold().replace("মেয়াদোত্তীর্ণ", "মেয়াদ উত্তীর্ণ")
    normalized = normalized.replace("মেয়াদোত্তীর্ণ", "মেয়াদ উত্তীর্ণ")
    terms: set[str] = set()
    for token in re.findall(r"[\u0980-\u09FF]+|[a-z0-9]+", normalized):
        if token in SEARCH_STOPWORDS:
            continue
        if token in {"ওভারটাইম", "overtime"}:
            token = "অধিকাল"
        elif token in {"হ্যাকিং", "হ্যাক", "হ্যাকড"}:
            token = "হ্যাক"
        elif token in {"প্রতারণার", "প্রতারণায়", "প্রতারণায়"}:
            token = "প্রতারণা"
        elif token in {"অনলাইনে", "অনলাইন"}:
            token = "অনলাইন"
        elif token.startswith("পণ্য"):
            token = "পণ্য"
        elif token.startswith("বিক্র"):
            token = "বিক্রয়"
        elif token.startswith(("দণ্ড", "দন্ড", "শাস্তি")):
            token = "দণ্ড"
        terms.add(token)
    return terms


def _title_relevance(query: str, section_title: object) -> int:
    return len(_search_terms(query) & _search_terms(str(section_title or "")))


def _normalize_section_number(value: object) -> str | None:
    match = re.match(r"\s*([০-৯0-9]+[ক-হ]?)", str(value or ""))
    if match is None:
        return None
    return match.group(1).translate(BENGALI_DIGITS).casefold()


def _requests_action_plan(query: str) -> bool:
    normalized = re.sub(r"\s+", " ", query.casefold())
    return any(marker in normalized for marker in ACTION_INTENT_MARKERS)


def _section_scope_matches(statute: dict[str, Any], query: str) -> bool:
    section_number = _normalize_section_number(statute.get("section_number"))
    if section_number is None:
        return False
    requirements = SECTION_SCOPE_REQUIREMENTS.get(
        (str(statute.get("domain") or ""), section_number)
    )
    if requirements is None:
        return True
    normalized_query = query.casefold()
    return any(marker in normalized_query for marker in requirements)


def _select_relevant_statutes(
    query: str,
    statutes: list[dict[str, Any]],
    normalization: dict[str, str | None] | None = None,
) -> list[dict[str, Any]]:
    candidate_domains = {
        str(statute.get("domain") or "")
        for statute in statutes
        if statute.get("domain")
    }
    matched_rules = _matched_topic_rules(
        query,
        candidate_domains or None,
        normalization=normalization,
    )
    explicit_section = SECTION_REFERENCE_PATTERN.search(query)
    if explicit_section:
        requested_number = _normalize_section_number(explicit_section.group(1))
        exact = [
            statute
            for statute in statutes
            if _normalize_section_number(statute.get("section_number"))
            == requested_number
        ]
        if exact:
            for _, markers in matched_rules:
                if not any(
                    any(
                        _normalized_topic_text(marker)
                        in _normalized_topic_text(
                            str(statute.get("section_title") or "")
                        )
                        for marker in markers
                    )
                    for statute in exact
                ):
                    return []
            return exact
        return []

    if matched_rules:
        topic_matches: dict[str, list[dict[str, Any]]] = {
            name: [] for name, _ in matched_rules
        }
        for statute in statutes:
            title = _normalized_topic_text(
                str(statute.get("section_title") or "")
            )
            if not _section_scope_matches(statute, query):
                continue
            for name, statute_markers in matched_rules:
                if str(statute.get("domain") or "") not in TOPIC_RULE_DOMAINS.get(
                    name, frozenset()
                ):
                    continue
                if any(
                    _normalized_topic_text(marker) in title
                    for marker in statute_markers
                ):
                    topic_matches[name].append(statute)
        if any(not matches for matches in topic_matches.values()):
            return []
        selected: list[dict[str, Any]] = []
        for matches in topic_matches.values():
            for statute in matches:
                if statute not in selected:
                    selected.append(statute)
        if _requests_action_plan(query):
            matched_topic_names = {name for name, _ in matched_rules}
            for statute in statutes:
                section_number = _normalize_section_number(
                    statute.get("section_number")
                )
                if section_number is None:
                    continue
                required_topics = ACTION_PROCEDURE_SECTIONS.get(
                    (str(statute.get("domain") or ""), section_number), set()
                )
                if (
                    matched_topic_names.intersection(required_topics)
                    and _section_scope_matches(statute, query)
                    and statute not in selected
                ):
                    selected.append(statute)
        return selected

    query_terms = _search_terms(query) - GENERIC_RELEVANCE_TERMS
    if not query_terms:
        return []
    selected_with_scores: list[tuple[int, int, float, dict[str, Any]]] = []
    for statute in statutes:
        if not _section_scope_matches(statute, query):
            continue
        title_terms = _search_terms(str(statute.get("section_title") or ""))
        content_terms = _search_terms(str(statute.get("content") or ""))
        title_hits = len(query_terms & title_terms)
        content_hits = len(query_terms & content_terms)
        if title_hits >= 2 or (title_hits >= 1 and content_hits >= 1):
            selected_with_scores.append(
                (
                    title_hits,
                    content_hits,
                    float(statute.get("confidence") or 0.0),
                    statute,
                )
            )
    selected_with_scores.sort(
        key=lambda item: (-item[0], -item[1], -item[2])
    )
    return [item[3] for item in selected_with_scores]


def _out_of_scope(request: SearchRequest, query: str) -> dict[str, object]:
    log_audit_trail(
        request.user_id,
        query,
        "কোনো প্রাসঙ্গিক ধারা পাওয়া যায়নি",
        "No Info (Out of Scope)",
        OUT_OF_SCOPE_MESSAGE,
    )
    return {
        "status": "out_of_scope",
        "heading": "এই বিষয়ে কোনো তথ্য নেই",
        "message": OUT_OF_SCOPE_MESSAGE,
        "results": [],
    }


def _needs_verification(
    request: SearchRequest, query: str, source_only: bool = False
) -> dict[str, object]:
    message = (
        "আপলোড করা PDF-এ প্রশ্নটির সঙ্গে মেলে এমন পাঠ্যাংশ পাওয়া যায়নি। "
        "তাই PDF-ভিত্তিক বিশ্লেষণ অনুমান করে তৈরি করা হয়নি। নির্দিষ্ট পৃষ্ঠা বা "
        "বিষয় উল্লেখ করে আবার চেষ্টা করুন।"
        if source_only
        else "প্রশ্নের প্রতিটি আইনি বিষয়কে সমর্থন করে এমন পর্যাপ্ত নির্দিষ্ট ধারা "
        "পাওয়া যায়নি। অনুমানভিত্তিক উত্তর দেওয়া হয়নি। প্রশ্নটি একটি বিষয়, "
        "ঘটনার প্রয়োজনীয় তথ্য এবং প্রযোজ্য আইন উল্লেখ করে আবার লিখুন; মূল আইন "
        "বা আইনজীবীর মাধ্যমে যাচাই করুন।"
    )
    log_audit_trail(
        request.user_id,
        query,
        "যথেষ্ট প্রাসঙ্গিক আইনি প্রমাণ পাওয়া যায়নি",
        "Needs Verification",
        message,
    )
    return {
        "status": "needs_verification",
        "heading": "আরও যাচাই প্রয়োজন",
        "message": message,
        "results": [],
    }


def _run_search(
    request: SearchRequest,
    context_text: str = "",
    log_success: bool = True,
    conversational_intents: bool = True,
    use_context_for_retrieval: bool = False,
    normalization: dict[str, str | None] | None = None,
) -> dict[str, object]:
    query = request.query.strip()
    requested_domain = request.domain
    if not query:
        raise HTTPException(status_code=400, detail="অনুসন্ধানের জন্য প্রশ্ন লিখুন।")
    if request.user_id is not None:
        _require_user(request.user_id)

    if conversational_intents and _is_chat_intent(query):
        return {"status": "chat", "message": CHAT_REPLY, "results": []}

    query_normalization = normalization or normalize_query(query)
    expanded_query = " ".join(
        part
        for part in (
            query,
            str(query_normalization.get("text_bn") or ""),
            str(query_normalization.get("text_en") or ""),
        )
        if part
    )
    has_section_reference = SECTION_REFERENCE_PATTERN.search(query) is not None
    preferred_domain = request.domain if request.domain != "all" else None
    query_decision = inspect_domain_text(
        expanded_query,
        preferred_domain=preferred_domain,
        allow_section_reference=has_section_reference,
    )
    if query_decision.reason == "selected_domain_mismatch":
        detected_domain = inspect_domain_text(
            expanded_query,
            allow_section_reference=has_section_reference,
        )
        if (
            detected_domain.allowed
            and detected_domain.domain is not None
            and len(detected_domain.domains) == 1
            and not detected_domain.blocked_topics
        ):
            request = request.model_copy(
                update={"domain": detected_domain.domain}
            )
            preferred_domain = request.domain
            query_decision = inspect_domain_text(
                expanded_query,
                preferred_domain=preferred_domain,
                allow_section_reference=has_section_reference,
            )
    if (
        query_decision.reason == "no_supported_domain_signal"
        and not query_decision.blocked_topics
        and query_normalization.get("domain_hint") in DOMAIN_SEMANTIC_ANCHORS
    ):
        hinted_domain = str(query_normalization["domain_hint"])
        if preferred_domain is None or preferred_domain == hinted_domain:
            query_decision = inspect_domain_text(
                DOMAIN_SEMANTIC_ANCHORS[hinted_domain][0],
                preferred_domain=hinted_domain,
                allow_section_reference=has_section_reference,
            )

    selected_domain_semantic_fallback = bool(
        preferred_domain
        and query_decision.reason == "no_supported_domain_signal"
        and not query_decision.blocked_topics
    )
    selected_topic_match = bool(
        preferred_domain
        and _matched_topic_rules(
            expanded_query,
            {preferred_domain},
            normalization=query_normalization,
        )
        and not query_decision.blocked_topics
    )
    if query_decision.reason not in {"supported_domain", "explicit_section_reference"}:
        if not (
            context_text
            and query_decision.reason == "no_supported_domain_signal"
            and not query_decision.blocked_topics
        ) and not (
            selected_topic_match
            and query_decision.reason == "no_supported_domain_signal"
        ) and not selected_domain_semantic_fallback:
            return _out_of_scope(request, query)

    scope_text = " ".join(
        part for part in (expanded_query, context_text) if part
    ).strip()
    scope_decision = query_decision
    if query_decision.reason == "no_supported_domain_signal" and context_text:
        scope_decision = inspect_domain_text(
            scope_text,
            preferred_domain=preferred_domain,
            allow_section_reference=has_section_reference,
        )
    if (
        scope_decision.reason == "no_supported_domain_signal"
        and not scope_decision.blocked_topics
        and query_normalization.get("domain_hint") in DOMAIN_SEMANTIC_ANCHORS
    ):
        hinted_domain = str(query_normalization["domain_hint"])
        if preferred_domain is None or preferred_domain == hinted_domain:
            scope_decision = inspect_domain_text(
                DOMAIN_SEMANTIC_ANCHORS[hinted_domain][0],
                preferred_domain=hinted_domain,
                allow_section_reference=has_section_reference,
            )
    if (
        selected_domain_semantic_fallback
        and scope_decision.reason == "no_supported_domain_signal"
        and not scope_decision.blocked_topics
    ):
        scope_decision = inspect_domain_text(
            DOMAIN_SEMANTIC_ANCHORS[preferred_domain][0],
            preferred_domain=preferred_domain,
            allow_section_reference=has_section_reference,
        )
    if not scope_decision.allowed and not (
        selected_topic_match
        and scope_decision.reason == "no_supported_domain_signal"
        and not scope_decision.blocked_topics
    ):
        return _out_of_scope(request, query)
    search_domains = (
        {request.domain}
        if request.domain != "all"
        else set(scope_decision.domains)
    )
    if not search_domains:
        return _out_of_scope(request, query)

    retrieval_query = expanded_query
    relevance_query = expanded_query
    if context_text and use_context_for_retrieval:
        relevance_query = f"{expanded_query}\n{context_text}"[:3000]
        topic_queries = [
            TOPIC_RETRIEVAL_QUERIES[name]
            for name, _ in _matched_topic_rules(
                relevance_query,
                search_domains,
                normalization=query_normalization,
            )
            if name in TOPIC_RETRIEVAL_QUERIES
        ]
        retrieval_query = " ".join(dict.fromkeys(topic_queries)) or relevance_query
    elif (
        context_text
        and query_decision.reason == "no_supported_domain_signal"
        and not has_section_reference
    ):
        selected_domain = request.domain
        retrieval_query = (
            DOMAIN_SEMANTIC_ANCHORS[selected_domain][0]
            if selected_domain in DOMAIN_SEMANTIC_ANCHORS
            else context_text[:3000]
        )
    elif (
        query_decision.reason == "no_supported_domain_signal"
        and not has_section_reference
    ):
        selected_domain = request.domain
        retrieval_query = (
            expanded_query
            if selected_domain_semantic_fallback
            else (
                DOMAIN_SEMANTIC_ANCHORS[selected_domain][0]
                if selected_domain in DOMAIN_SEMANTIC_ANCHORS
                else expanded_query
            )
        )
    else:
        topic_queries = [
            TOPIC_RETRIEVAL_QUERIES[name]
            for name, _ in _matched_topic_rules(
                relevance_query,
                search_domains,
                normalization=query_normalization,
            )
            if name in TOPIC_RETRIEVAL_QUERIES
        ]
        if topic_queries:
            retrieval_query = " ".join(dict.fromkeys(topic_queries))

    query_kwargs: dict[str, object] = {
        "query_texts": [f"query: {retrieval_query[:2992]}"],
        "include": ["documents", "metadatas", "distances"],
    }
    if len(search_domains) == 1:
        query_kwargs["where"] = {"domain": next(iter(search_domains))}
    elif search_domains:
        query_kwargs["where"] = {"domain": {"$in": sorted(search_domains)}}

    try:
        collection = get_vector_collection()
        query_kwargs["n_results"] = collection.count()
        raw_results = collection.query(**query_kwargs)
    except Exception as exc:
        logger.exception("Vector search failed")
        raise HTTPException(
            status_code=503,
            detail="আইনি অনুসন্ধান সেবা বর্তমানে পাওয়া যাচ্ছে না। পরে আবার চেষ্টা করুন।",
        ) from exc

    documents_by_query = raw_results.get("documents") or []
    metadatas_by_query = raw_results.get("metadatas") or []
    distances_by_query = raw_results.get("distances") or []
    documents = documents_by_query[0] if documents_by_query else []
    metadatas = metadatas_by_query[0] if metadatas_by_query else []
    distances = distances_by_query[0] if distances_by_query else []
    if not documents:
        if (
            scope_decision.allowed
            or selected_topic_match
            or selected_domain_semantic_fallback
        ):
            return _needs_verification(request, query)
        return _out_of_scope(request, query)

    # Exact title matching below is stronger than the cross-lingual distance cutoff.
    topic_match = bool(
        _matched_topic_rules(
            relevance_query,
            search_domains,
            normalization=query_normalization,
        )
    )
    ranked_results: list[tuple[int, float, dict[str, object]]] = []
    for index, document in enumerate(documents):
        document = str(document).removeprefix("passage: ")
        metadata = metadatas[index] if index < len(metadatas) else {}
        distance = distances[index] if index < len(distances) else 2.0
        metadata = metadata or {}
        domain = str(metadata.get("domain") or "")
        section_number = str(metadata.get("section_number") or "")
        normalized_section_number = _normalize_section_number(section_number)
        if normalized_section_number is None:
            continue
        numeric_section = int(re.match(r"[0-9]+", normalized_section_number).group())
        if (
            (
                float(distance) > MAX_COSINE_DISTANCE
                and not topic_match
            )
            or domain not in DOMAIN_LABELS
            or domain not in search_domains
            or numeric_section < 1
            or not document
        ):
            continue
        status = _normalized_legal_status(metadata.get("legal_status"))
        result = {
            "domain": domain,
            "domain_bn": metadata.get("domain_bn", ""),
            "act_name": metadata.get("act_name", ""),
            "chapter": metadata.get("chapter", ""),
            "section_number": section_number,
            "section_title": metadata.get("section_title", ""),
            "legal_status": status,
            "source_legal_status": metadata.get("legal_status", ""),
            "amendment_provenance": metadata.get("amendment_provenance", ""),
            "content": document,
            "confidence": _confidence(distance),
        }
        ranked_results.append(
            (
                _title_relevance(retrieval_query, metadata.get("section_title")),
                float(distance),
                result,
            )
        )

    if not ranked_results:
        if (
            scope_decision.allowed
            or selected_topic_match
            or selected_domain_semantic_fallback
        ):
            return _needs_verification(request, query)
        return _out_of_scope(request, query)

    ranked_results.sort(
        key=(
            (lambda candidate: (-candidate[0], candidate[1]))
            if topic_match
            else (lambda candidate: (candidate[1], -candidate[0]))
        )
    )
    candidates = [candidate[2] for candidate in ranked_results]
    relevant_results = (
        _select_relevant_statutes(
            relevance_query, candidates, normalization=query_normalization
        )
        if topic_match
        else candidates
    )
    if not relevant_results:
        return _needs_verification(request, query)
    if (
        request.domain == "all"
        and re.search(r"ধারা\s*[০-৯0-9]+", query)
        and len({str(item.get("domain") or "") for item in relevant_results}) > 1
    ):
        return _needs_verification(request, query)
    results = relevant_results[: request.top_k]
    confidence = float(results[0]["confidence"])
    if request.user_id is not None and log_success:
        top = results[0]
        log_audit_trail(
            request.user_id,
            query,
            f"ধারা {top['section_number']}: {top['section_title']}",
            str(top["legal_status"]),
            str(top["content"]),
        )

    response: dict[str, object] = {
        "status": "success",
        "confidence": confidence,
        "results": results,
    }
    if request.domain != requested_domain:
        response["domain_routed_from"] = requested_domain
        response["domain_routed_to"] = request.domain
    return response


def _chunk_pdf_pages(page_texts: list[tuple[int, str]]) -> list[dict[str, object]]:
    chunks: list[dict[str, object]] = []
    for page_number, page_text in page_texts:
        start = 0
        while start < len(page_text):
            end = min(start + SOURCE_CHUNK_SIZE, len(page_text))
            if end < len(page_text):
                boundary = page_text.rfind(" ", start, end)
                if boundary > start + SOURCE_CHUNK_SIZE // 2:
                    end = boundary
            text = page_text[start:end].strip()
            if text:
                chunks.append({"page_number": page_number, "text": text})
            if end >= len(page_text):
                break
            start = max(start + 1, end - SOURCE_CHUNK_OVERLAP)
    return chunks


def _source_metadata(source: dict[str, object]) -> dict[str, object]:
    return {
        key: source[key]
        for key in (
            "id",
            "filename",
            "detected_domain",
            "detected_domain_bn",
            "page_count",
            "created_at",
        )
    }


def _audit_case_analysis(
    user_id: int, query: str, analysis: dict[str, object]
) -> None:
    citations = analysis.get("statute_citations") or []
    citation_refs = [
        f"ধারা {citation.get('section_number')}: {citation.get('section_title')}"
        for citation in citations
        if isinstance(citation, dict)
    ]
    log_audit_trail(
        user_id,
        query,
        " | ".join(citation_refs) or "আইনি সূত্র সংরক্ষিত হয়নি",
        f"Case Analysis: {analysis.get('case_type_bn', 'Unknown')}",
        json.dumps(analysis, ensure_ascii=False),
    )


@app.get("/")
def serve_frontend() -> FileResponse:
    if not FRONTEND_INDEX.is_file():
        raise HTTPException(status_code=404, detail="Frontend page was not found.")
    return FileResponse(FRONTEND_INDEX, media_type="text/html")


@app.post("/api/register")
def api_register(request: RegisterRequest) -> dict[str, str]:
    if request.password != request.confirm_password:
        raise HTTPException(
            status_code=400, detail="পাসওয়ার্ড এবং নিশ্চিতকরণ পাসওয়ার্ড মিলছে না।"
        )
    valid, validation_message = _validation_outcome(
        validate_user_input(
            request.full_name.strip(), request.email.strip(), request.password
        )
    )
    if not valid:
        raise HTTPException(status_code=400, detail=validation_message)

    succeeded, message = _registration_outcome(
        register_user(
            request.full_name.strip(),
            request.email.strip(),
            request.password,
            request.role,
        )
    )
    if not succeeded:
        raise HTTPException(status_code=400, detail=message)
    return {"status": "success", "message": message}


@app.post("/api/login")
def api_login(request: LoginRequest, response: Response) -> dict[str, object]:
    admin_email = os.getenv("ADMIN_EMAIL", "sabi@gmail.com").strip().lower()
    admin_password = os.getenv("ADMIN_PASSWORD", "123456789")
    if request.email.strip().lower() == admin_email and secrets.compare_digest(request.password, admin_password):
        conn = get_db_connection()
        try:
            row = conn.execute("SELECT id FROM users WHERE email = ?", (admin_email,)).fetchone()
            if row is None:
                import bcrypt
                hashed = bcrypt.hashpw(admin_password.encode(), bcrypt.gensalt()).decode()
                cursor = conn.execute("INSERT INTO users (full_name,email,hashed_password,role) VALUES (?,?,?,'admin')", ("Administrator", admin_email, hashed))
                admin_id = cursor.lastrowid
            else:
                admin_id = row["id"]
                conn.execute("UPDATE users SET role='admin' WHERE id=?", (admin_id,))
            conn.commit()
        finally:
            conn.close()
        user = {"id": admin_id, "full_name": "Administrator", "email": admin_email, "role": "admin"}
    else:
        result = authenticate_user(request.email.strip(), request.password)
        user = _login_user(result)
    if user is None:
        message = _result_message(result, "ইমেইল অথবা পাসওয়ার্ড সঠিক নয়।")
        raise HTTPException(status_code=401, detail=message)
    session_token = secrets.token_urlsafe(32)
    save_user_session(
        hashlib.sha256(session_token.encode("utf-8")).hexdigest(),
        int(user["id"]),
        time.time() + DOCUMENT_SESSION_TTL_SECONDS,
    )
    response.set_cookie(
        DOCUMENT_SESSION_COOKIE,
        session_token,
        max_age=DOCUMENT_SESSION_TTL_SECONDS,
        httponly=True,
        secure=os.getenv("COOKIE_SECURE", "false").lower() == "true",
        samesite="strict",
        path="/api",
    )
    return {"status": "success", "user": user}


@app.get("/api/admin/users")
def api_admin_users(user_id: Annotated[int, Query(ge=1)]) -> dict[str, object]:
    if _require_user(user_id) != "admin":
        raise HTTPException(status_code=403, detail="শুধু অ্যাডমিন ব্যবহারকারী দেখতে পারবেন।")
    conn = get_db_connection()
    try:
        rows = conn.execute(
            "SELECT id, full_name, email, role, is_blocked, created_at FROM users ORDER BY created_at DESC, id DESC"
        ).fetchall()
    finally:
        conn.close()
    return {"users": [dict(row) for row in rows]}


@app.post("/api/admin/users/{target_user_id}/block")
def api_admin_set_user_blocked(
    target_user_id: int,
    user_id: Annotated[int, Query(ge=1)],
    blocked: Annotated[bool, Query()] = True,
) -> dict[str, object]:
    if _require_user(user_id) != "admin":
        raise HTTPException(status_code=403, detail="শুধু অ্যাডমিন ব্যবহারকারী পরিচালনা করতে পারবেন।")
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT role FROM users WHERE id = ?", (target_user_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="ব্যবহারকারী পাওয়া যায়নি।")
        if str(row["role"] or "") == "admin":
            raise HTTPException(status_code=403, detail="অ্যাডমিন অ্যাকাউন্ট ব্লক করা যায় না।")
        conn.execute("UPDATE users SET is_blocked = ? WHERE id = ?", (1 if blocked else 0, target_user_id))
        conn.commit()
    finally:
        conn.close()
    if blocked:
        conn = get_db_connection()
        try:
            conn.execute("DELETE FROM user_sessions WHERE user_id = ?", (target_user_id,))
            conn.commit()
        finally:
            conn.close()
    return {"status": "success", "message": "ব্যবহারকারী ব্লক করা হয়েছে।" if blocked else "ব্যবহারকারী পুনরায় সক্রিয় করা হয়েছে।", "blocked": blocked}


def _gemini_answer(query: str, statutes: list[dict[str, object]]) -> tuple[str | None, str]:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None, "Gemini API key is not configured."

    evidence = "\n\n".join(
        f"আইন: {item.get('act_name')} | ধারা {item.get('section_number')}: {item.get('section_title')}\n{item.get('content')}"
        for item in statutes
    )
    if evidence:
        prompt = (
            "Answer the user's question in clear Bangla. Use the supplied Bangladesh statute evidence first. "
            "Do not invent law, facts, deadlines, or citations. Cite relevant act and section numbers. "
            "Give general information, not a definitive legal opinion.\n\n"
            f"প্রশ্ন: {query}\n\nআইনের প্রাপ্ত অংশ:\n{evidence}"
        )
        source_label = "Gemini answer grounded in retrieved statute passages."
    else:
        prompt = (
            "Answer the user's question in clear Bangla. No local statute evidence was found. "
            "Do not claim that a Bangladesh legal rule is verified unless you clearly distinguish general knowledge "
            "from a statute citation. Suggest seeking a qualified lawyer for case-specific Bangladesh law.\n\n"
            f"প্রশ্ন: {query}"
        )
        source_label = "Gemini general answer: no matching local statute was found."

    configured_model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
    models = list(dict.fromkeys((configured_model, "gemini-3.5-flash-lite", "gemini-3-flash-preview", "gemini-2.5-flash-lite")))
    body = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 1200},
    }).encode()
    ssl_context = ssl.create_default_context(cafile=certifi.where()) if certifi else ssl.create_default_context()

    last_error = ""
    for model in models:
        if not model:
            continue
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=25, context=ssl_context) as response:
                payload = json.loads(response.read().decode())
            candidates = payload.get("candidates") or []
            if not candidates:
                continue
            parts = candidates[0].get("content", {}).get("parts") or []
            answer = " ".join(str(part.get("text", "")).strip() for part in parts if part.get("text")).strip()
            if answer:
                return answer, source_label
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, KeyError, IndexError, ValueError) as exc:
            last_error = str(exc)
            logger.warning("Gemini model %s failed: %s", model, exc)

    return None, f"Gemini is unavailable: {last_error}" if last_error else "Gemini returned an empty answer."


@app.post("/api/logout")
def api_logout(
    response: Response,
    session_token: Annotated[
        str | None, Cookie(alias=DOCUMENT_SESSION_COOKIE)
    ] = None,
) -> dict[str, str]:
    if session_token:
        delete_user_session(hashlib.sha256(session_token.encode("utf-8")).hexdigest())
    response.delete_cookie(
        DOCUMENT_SESSION_COOKIE,
        httponly=True,
        secure=os.getenv("COOKIE_SECURE", "false").lower() == "true",
        samesite="strict",
        path="/api",
    )
    return {"status": "success", "message": "লগআউট সম্পন্ন হয়েছে।"}


@app.post("/api/search")
def api_search(request: SearchRequest) -> dict[str, object]:
    if request.user_id is not None and _require_user(request.user_id) == "admin":
        raise HTTPException(status_code=403, detail="অ্যাডমিন অ্যাকাউন্টটি শুধুমাত্র সিস্টেম মেইনটেন্যান্সের জন্য।")
    result = _run_search(request, log_success=False)
    if result.get("status") != "success":
        if result.get("status") in {"out_of_scope", "needs_verification"}:
            answer, answer_source = _gemini_answer(request.query, [])
            result["generated_answer"] = answer
            result["answer_source"] = answer_source
        return result
    results = result.get("results") or []
    result["case_type_bn"] = classify_case_type(results)
    answer, answer_source = _gemini_answer(request.query, results)
    result["generated_answer"] = answer
    result["answer_source"] = answer_source
    if request.user_id is not None:
        if _requests_action_plan(request.query):
            analysis = build_case_action_plan(request.query, results)
            result.update(analysis)
            _audit_case_analysis(request.user_id, request.query, analysis)
        else:
            top = results[0]
            log_audit_trail(
                request.user_id,
                request.query,
                " | ".join(
                    f"ধারা {item.get('section_number')}: {item.get('section_title')}"
                    for item in results
                ),
                str(top.get("legal_status") or "Unknown"),
                str(top.get("content") or ""),
            )
    elif _requests_action_plan(request.query):
        result.update(build_case_action_plan(request.query, results))
    return _include_web_search(result, request.query)


@app.post("/api/admin/laws/upload")
async def api_admin_upload_law(
    file: Annotated[UploadFile, File()],
    domain: Annotated[str, Form()],
    user_id: Annotated[int, Form(gt=0)],
) -> dict[str, object]:
    if _require_user(user_id) != "admin":
        raise HTTPException(status_code=403, detail="শুধু অ্যাডমিন আইন আপলোড করতে পারবেন।")
    if domain not in {"labour_law", "consumer_rights", "cyber_law"}:
        raise HTTPException(status_code=400, detail="আইনের ক্ষেত্র নির্বাচন করুন।")
    filename = (file.filename or "law.pdf").replace("\\", "/").rsplit("/", 1)[-1]
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="শুধুমাত্র PDF গ্রহণ করা হবে।")
    content = await file.read(MAX_SOURCE_FILE_BYTES + 1)
    if len(content) > MAX_SOURCE_FILE_BYTES or not content.startswith(b"%PDF-"):
        raise HTTPException(status_code=400, detail="PDF ফাইলটি অবৈধ বা ২০ MB-এর বেশি।")
    try:
        page_count, pages = extract_pdf_pages(content, max_pages=MAX_SOURCE_PAGES)
    except DocumentProcessingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    chunks = chunk_pdf_pages(f"law_{uuid.uuid4().hex}", filename, pages)
    if not chunks:
        raise HTTPException(status_code=400, detail="PDF থেকে কোনো লেখা পাওয়া যায়নি; OCR করা PDF দিন।")
    labels = {"labour_law":"বাংলাদেশ শ্রম আইন", "consumer_rights":"ভোক্তা অধিকার আইন", "cyber_law":"সাইবার আইন"}
    collection = get_vector_collection()
    ids, documents, metadatas = [], [], []
    for i, chunk in enumerate(chunks):
        ids.append(str(chunk["chunk_id"]))
        documents.append(str(chunk["text"]))
        metadatas.append({
            "domain": domain, "domain_bn": labels[domain], "act_name": filename,
            "chapter": "", "section_number": str(i + 1),
            "section_title": str(chunk.get("section_title") or f"{filename} · পৃষ্ঠা {chunk.get('page_number')}"),
            "legal_status": "সক্রিয় (Active)", "amendment_provenance": f"Admin uploaded PDF · page {chunk.get('page_number')}",
        })
    for start in range(0, len(ids), 100):
        collection.upsert(ids=ids[start:start+100], documents=documents[start:start+100], metadatas=metadatas[start:start+100])

    ADMIN_LAW_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    stored_filename = f"{uuid.uuid4().hex}.pdf"
    (ADMIN_LAW_UPLOAD_DIR / stored_filename).write_bytes(content)
    conn = get_db_connection()
    try:
        conn.execute(
            "INSERT INTO uploaded_admin_laws (user_id, filename, stored_filename, domain, page_count, chunk_count, chunk_ids) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, filename, stored_filename, domain, page_count, len(ids), json.dumps(ids, ensure_ascii=False)),
        )
        conn.commit()
    finally:
        conn.close()
    return {"status":"success","message":f"{len(chunks)}টি অংশ RAG-এ যুক্ত হয়েছে।","filename":filename,"pages":page_count,"chunks":len(chunks)}


@app.get("/api/admin/laws")
def api_admin_list_laws(user_id: Annotated[int, Query(ge=1)]) -> dict[str, object]:
    if _require_user(user_id) != "admin":
        raise HTTPException(status_code=403, detail="শুধু অ্যাডমিন আইন তালিকা দেখতে পারবেন।")
    conn = get_db_connection()
    try:
        rows = conn.execute(
            "SELECT id, filename, domain, page_count, chunk_count, created_at FROM uploaded_admin_laws ORDER BY created_at DESC, id DESC"
        ).fetchall()
    finally:
        conn.close()
    return {"laws": [dict(row) for row in rows]}


@app.delete("/api/admin/laws/{law_id}")
def api_admin_delete_law(law_id: int, user_id: Annotated[int, Query(ge=1)]) -> dict[str, object]:
    if _require_user(user_id) != "admin":
        raise HTTPException(status_code=403, detail="শুধু অ্যাডমিন আইন মুছতে পারবেন।")
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT stored_filename, chunk_ids FROM uploaded_admin_laws WHERE id = ?",
            (law_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="আপলোডকৃত আইন পাওয়া যায়নি।")
        ids = json.loads(row["chunk_ids"] or "[]")
        conn.execute("DELETE FROM uploaded_admin_laws WHERE id = ?", (law_id,))
        conn.commit()
    finally:
        conn.close()
    if ids:
        get_vector_collection().delete(ids=ids)
    stored_file = ADMIN_LAW_UPLOAD_DIR / str(row["stored_filename"])
    if stored_file.is_file():
        stored_file.unlink()
    return {"status": "success", "message": "আইন PDF ও RAG অংশ মুছে ফেলা হয়েছে।"}


def _document_metadata(document: dict[str, Any]) -> dict[str, object]:
    metadata = {
        key: document[key]
        for key in (
            "document_id",
            "filename",
            "size_bytes",
            "page_count",
            "created_at",
        )
    }
    metadata["processing_status"] = "ready"
    return metadata


def _document_path(user_id: int, document_id: str) -> Path:
    return DOCUMENT_UPLOAD_DIR / str(user_id) / f"{document_id}.pdf"


def _validate_conversation_id(conversation_id: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", conversation_id):
        raise HTTPException(status_code=422, detail="কথোপকথনের ID সঠিক নয়।")


@app.post("/api/documents/upload")
async def api_upload_document(
    file: Annotated[UploadFile, File()],
    user_id: Annotated[int, Form(gt=0)],
    conversation_id: Annotated[str, Form(min_length=8, max_length=128)],
    session_token: Annotated[
        str | None, Cookie(alias=DOCUMENT_SESSION_COOKIE)
    ] = None,
) -> dict[str, object]:
    _require_document_session(user_id, session_token)
    _require_user(user_id)
    _validate_conversation_id(conversation_id)
    filename = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not filename or not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="শুধুমাত্র PDF ফাইল আপলোড করুন।")
    if (file.content_type or "").lower() not in {
        "application/pdf",
        "application/x-pdf",
        "application/octet-stream",
    }:
        raise HTTPException(
            status_code=400,
            detail="ফাইলের MIME type PDF নয়। বৈধ PDF ফাইল নির্বাচন করুন।",
        )
    documents = get_user_documents(user_id, conversation_id)
    if len(documents) >= MAX_DOCUMENT_UPLOADS:
        raise HTTPException(
            status_code=413,
            detail=f"একটি কথোপকথনে সর্বোচ্চ {MAX_DOCUMENT_UPLOADS}টি PDF যোগ করা যায়।",
        )

    try:
        content = await file.read(MAX_DOCUMENT_FILE_BYTES + 1)
    finally:
        await file.close()
    if len(content) > MAX_DOCUMENT_FILE_BYTES:
        raise HTTPException(
            status_code=413,
            detail="PDF ফাইলটি ২০ MB-এর বেশি; ছোট ফাইল আপলোড করুন।",
        )

    try:
        page_count, page_texts = extract_pdf_pages(
            content,
            max_pages=MAX_DOCUMENT_PAGES,
        )
    except DocumentProcessingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    content_sha256 = hashlib.sha256(content).hexdigest()
    duplicate = get_uploaded_document_by_hash(
        user_id,
        conversation_id,
        content_sha256,
    )
    if duplicate is not None:
        return {
            "status": "success",
            "message": "এই PDF আগে থেকেই এই কথোপকথনে যুক্ত আছে।",
            "duplicate": True,
            "document": _document_metadata(duplicate),
        }

    document_id = str(uuid.uuid4())
    chunks = chunk_pdf_pages(document_id, filename, page_texts)
    if not chunks:
        raise HTTPException(
            status_code=400,
            detail="PDF থেকে কোনো অনুসন্ধানযোগ্য লেখা তৈরি করা যায়নি।",
        )

    document_path = _document_path(user_id, document_id)
    chunk_ids = [str(chunk["chunk_id"]) for chunk in chunks]
    collection = None
    try:
        document_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(document_path.parent, 0o700)
        descriptor = os.open(
            document_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
        with os.fdopen(descriptor, "wb") as stored_pdf:
            stored_pdf.write(content)
        collection = get_document_collection()
        collection.upsert(
            ids=chunk_ids,
            documents=[str(chunk["text"]) for chunk in chunks],
            metadatas=[
                {
                    "document_id": document_id,
                    "user_id": user_id,
                    "conversation_id": conversation_id,
                    "filename": filename,
                    "page_number": int(chunk["page_number"]),
                    "section_title": str(chunk["section_title"]),
                    "chunk_index": int(chunk["chunk_index"]),
                }
                for chunk in chunks
            ],
        )
        document = save_uploaded_document(
            document_id=document_id,
            user_id=user_id,
            conversation_id=conversation_id,
            filename=filename,
            content_sha256=content_sha256,
            size_bytes=len(content),
            page_count=page_count,
        )
    except Exception as exc:
        logger.exception("PDF document indexing failed for user %s", user_id)
        try:
            if collection is not None:
                collection.delete(ids=chunk_ids)
        except Exception:
            logger.exception("Failed to clean up partial PDF index for user %s", user_id)
        try:
            document_path.unlink(missing_ok=True)
        except OSError:
            logger.exception("Failed to remove partial PDF file for user %s", user_id)
        try:
            delete_uploaded_document(document_id, user_id, conversation_id)
        except Exception:
            logger.exception("Failed to remove partial PDF metadata for user %s", user_id)
        raise HTTPException(
            status_code=503,
            detail="PDF-এর লেখা সংরক্ষণ ও অনুসন্ধান-সূচিতে যোগ করা যায়নি। পরে আবার চেষ্টা করুন।",
        ) from exc

    return {
        "status": "success",
        "message": "PDF পড়া হয়েছে এবং এই কথোপকথনের জন্য প্রশ্ন করার উপযোগী।",
        "duplicate": False,
        "document": _document_metadata(document),
    }


@app.get("/api/documents")
def api_get_documents(
    user_id: Annotated[int, Query(ge=1)],
    conversation_id: Annotated[str, Query(min_length=8, max_length=128)],
    session_token: Annotated[
        str | None, Cookie(alias=DOCUMENT_SESSION_COOKIE)
    ] = None,
) -> list[dict[str, object]]:
    _require_document_session(user_id, session_token)
    _require_user(user_id)
    _validate_conversation_id(conversation_id)
    return [
        _document_metadata(document)
        for document in get_user_documents(user_id, conversation_id)
    ]


@app.get("/api/documents/{document_id}/file")
def api_get_document_file(
    document_id: Annotated[
        str, Field(min_length=36, max_length=36, pattern=r"^[a-f0-9-]{36}$")
    ],
    user_id: Annotated[int, Query(ge=1)],
    conversation_id: Annotated[str, Query(min_length=8, max_length=128)],
    session_token: Annotated[
        str | None, Cookie(alias=DOCUMENT_SESSION_COOKIE)
    ] = None,
) -> FileResponse:
    _require_document_session(user_id, session_token)
    _require_user(user_id)
    _validate_conversation_id(conversation_id)
    document = get_uploaded_document(document_id, user_id, conversation_id)
    if document is None:
        raise HTTPException(status_code=404, detail="এই কথোপকথনের PDF পাওয়া যায়নি।")
    path = _document_path(user_id, document_id)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="PDF ফাইলটি আর পাওয়া যাচ্ছে না।")
    return FileResponse(
        path,
        media_type="application/pdf",
        filename=str(document["filename"]),
        content_disposition_type="inline",
    )


@app.delete("/api/documents/{document_id}")
def api_delete_document(
    document_id: Annotated[
        str, Field(min_length=36, max_length=36, pattern=r"^[a-f0-9-]{36}$")
    ],
    user_id: Annotated[int, Query(ge=1)],
    conversation_id: Annotated[str, Query(min_length=8, max_length=128)],
    session_token: Annotated[
        str | None, Cookie(alias=DOCUMENT_SESSION_COOKIE)
    ] = None,
) -> dict[str, str]:
    _require_document_session(user_id, session_token)
    _require_user(user_id)
    _validate_conversation_id(conversation_id)
    document = get_uploaded_document(document_id, user_id, conversation_id)
    if document is None:
        raise HTTPException(status_code=404, detail="এই কথোপকথনের PDF পাওয়া যায়নি।")
    try:
        get_document_collection().delete(
            where={
                "$and": [
                    {"document_id": document_id},
                    {"user_id": user_id},
                    {"conversation_id": conversation_id},
                ]
            }
        )
        _document_path(user_id, document_id).unlink(missing_ok=True)
    except Exception as exc:
        logger.exception("PDF document deletion failed for user %s", user_id)
        raise HTTPException(
            status_code=503,
            detail="PDF এবং এর অনুসন্ধান-তথ্য সম্পূর্ণভাবে মুছে ফেলা যায়নি।",
        ) from exc
    if not delete_uploaded_document(document_id, user_id, conversation_id):
        raise HTTPException(
            status_code=503,
            detail="PDF-এর তথ্য ডেটাবেজ থেকে মুছে ফেলা যায়নি।",
        )
    return {"status": "success", "message": "PDF ও এর অনুসন্ধান-তথ্য মুছে ফেলা হয়েছে।"}


@app.delete("/api/documents/conversations/{conversation_id}")
def api_delete_conversation_documents(
    conversation_id: Annotated[str, Field(min_length=8, max_length=128)],
    user_id: Annotated[int, Query(ge=1)],
    session_token: Annotated[
        str | None, Cookie(alias=DOCUMENT_SESSION_COOKIE)
    ] = None,
) -> dict[str, object]:
    _require_document_session(user_id, session_token)
    _require_user(user_id)
    _validate_conversation_id(conversation_id)
    documents = get_user_documents(user_id, conversation_id)
    if not documents:
        return {
            "status": "success",
            "deleted_count": 0,
            "message": "এই কথোপকথনে কোনো PDF ছিল না।",
        }
    try:
        get_document_collection().delete(
            where={
                "$and": [
                    {"user_id": user_id},
                    {"conversation_id": conversation_id},
                ]
            }
        )
        for document in documents:
            _document_path(user_id, str(document["document_id"])).unlink(
                missing_ok=True
            )
    except Exception as exc:
        logger.exception(
            "PDF cleanup for conversation failed for user %s", user_id
        )
        raise HTTPException(
            status_code=503,
            detail="কথোপকথনের PDF ও অনুসন্ধান-তথ্য সম্পূর্ণভাবে মুছে ফেলা যায়নি।",
        ) from exc
    deleted = delete_uploaded_documents_for_conversation(
        user_id,
        conversation_id,
    )
    return {
        "status": "success",
        "deleted_count": len(deleted),
        "message": "কথোপকথনের PDF ও অনুসন্ধান-তথ্য মুছে ফেলা হয়েছে।",
    }


def _document_query_terms(text: str) -> set[str]:
    stopwords = {
        "the", "and", "for", "with", "what", "which", "where", "when",
        "this", "that", "from", "about", "does", "into", "have", "এর",
        "এবং", "করে", "কী", "কি", "কেন", "কিভাবে", "কীভাবে", "বলুন",
        "ব্যাখ্যা", "করুন", "হলো", "হয়", "হয়", "আছে", "থেকে",
    }
    return {
        token
        for token in re.findall(r"[\u0980-\u09FF]+|[a-z0-9]+", text.casefold())
        if len(token) > 2 and token not in stopwords
    }


def _document_search_query(
    query: str,
    history: list[DocumentHistoryTurn],
    document_ids: list[str],
) -> str:
    follow_up_markers = (
        "আগের", "উপরের", "ওটা", "এটা", "সেটা", "আরও বিস্তারিত",
        "আরো বিস্তারিত", "previous", "above", "that", "it", "more detail",
        "explain further",
    )
    if history and any(marker in query.casefold() for marker in follow_up_markers):
        previous_turn = history[-1]
        previous_document_ids = set(previous_turn.document_ids)
        if not previous_document_ids or previous_document_ids.intersection(document_ids):
            query = f"{previous_turn.query}\n{query}"
    normalized_query = query.casefold()
    expansions = {
        expansion
        for marker, expansion in DOCUMENT_QUERY_TRANSLATIONS.items()
        if marker in normalized_query
    }
    if any(marker in normalized_query for marker in DOCUMENT_SUMMARY_MARKERS):
        expansions.add("summary key facts main details overview contents")
    return f"{query}\n{' '.join(sorted(expansions))}" if expansions else query


def _is_document_summary_request(query: str) -> bool:
    normalized_query = query.casefold()
    return any(marker in normalized_query for marker in DOCUMENT_SUMMARY_MARKERS)


def _get_document_retrieval_scope(
    *,
    user_id: int,
    conversation_id: str,
    document_ids: list[str],
) -> tuple[list[dict[str, Any]], dict[str, object]]:
    documents = get_user_documents(user_id, conversation_id)
    if document_ids:
        requested_ids = set(document_ids)
        allowed_ids = {str(document["document_id"]) for document in documents}
        if not requested_ids.issubset(allowed_ids):
            raise HTTPException(
                status_code=404,
                detail="নির্বাচিত PDF এই ব্যবহারকারী বা কথোপকথনের নয়।",
            )
        documents = [
            document
            for document in documents
            if str(document["document_id"]) in requested_ids
        ]
    if not documents:
        raise HTTPException(
            status_code=404,
            detail="এই কথোপকথনে কোনো PDF যুক্ত নেই। আগে একটি PDF আপলোড করুন।",
        )

    where: dict[str, object] = {
        "$and": [
            {"user_id": user_id},
            {"conversation_id": conversation_id},
            {
                "document_id": {
                    "$in": [str(document["document_id"]) for document in documents]
                }
            },
        ]
    }
    return documents, where


def _retrieve_document_pages(
    *,
    user_id: int,
    conversation_id: str,
    document_ids: list[str],
) -> list[dict[str, object]]:
    _, where = _get_document_retrieval_scope(
        user_id=user_id,
        conversation_id=conversation_id,
        document_ids=document_ids,
    )
    try:
        collection = get_document_collection()
        collection_size = collection.count()
        if collection_size == 0:
            return []
        retrieved = collection.get(
            where=where,
            limit=min(collection_size, MAX_DOCUMENT_ANALYSIS_CHUNKS + 1),
            include=["documents", "metadatas"],
        )
    except Exception as exc:
        logger.exception("Document context retrieval failed for user %s", user_id)
        raise HTTPException(
            status_code=503,
            detail="আপলোডকৃত PDF-এর সম্পূর্ণ তথ্য যাচাই করা যাচ্ছে না। পরে আবার চেষ্টা করুন।",
        ) from exc

    texts = retrieved.get("documents") or []
    if len(texts) > MAX_DOCUMENT_ANALYSIS_CHUNKS:
        raise HTTPException(
            status_code=413,
            detail=(
                "নির্বাচিত PDF-গুলোর লেখা একসাথে বিশ্লেষণের সীমার বেশি। "
                "কম সংখ্যক বা ছোট PDF নির্বাচন করে আবার চেষ্টা করুন।"
            ),
        )
    metadatas = retrieved.get("metadatas") or []
    chunks = sorted(
        zip(metadatas, texts),
        key=lambda item: (
            str((item[0] or {}).get("document_id") or ""),
            int((item[0] or {}).get("page_number") or 0),
            int((item[0] or {}).get("chunk_index") or 0),
        ),
    )
    page_chunks: dict[tuple[str, int], list[tuple[dict[str, Any], str]]] = {}
    for metadata, text in chunks:
        metadata = metadata or {}
        page_key = (
            str(metadata.get("document_id") or ""),
            int(metadata.get("page_number") or 1),
        )
        page_chunks.setdefault(page_key, []).append(
            (metadata, str(text or "").removeprefix("passage: "))
        )

    pages: list[dict[str, object]] = []
    for (document_id, page_number), items in page_chunks.items():
        metadata = items[0][0]
        pages.append(
            {
                "document_id": document_id,
                "filename": str(metadata.get("filename") or "আপলোডকৃত PDF"),
                "page_number": page_number,
                "text": "\n".join(text for _, text in items),
            }
        )
    return pages


def _document_topic_citations(
    pages: list[dict[str, object]],
    topic_names: set[str],
) -> list[dict[str, object]]:
    query_markers = {
        name: markers
        for name, markers, _ in TOPIC_RELEVANCE_RULES
        if name in topic_names
    }
    citations: list[dict[str, object]] = []
    for page in pages:
        text = str(page.get("text") or "")
        matched_names = {
            name
            for name, _ in _matched_topic_rules(text, llm_query="")
            if name in topic_names
        }
        if not matched_names:
            continue

        normalized_text = text.casefold()
        positions = [
            normalized_text.find(marker.casefold())
            for name in matched_names
            for marker in query_markers.get(name, ())
            if normalized_text.find(marker.casefold()) >= 0
        ]
        excerpt_start = max(0, min(positions, default=0) - 400)
        if len(text) > 1200:
            excerpt_start = min(excerpt_start, len(text) - 1200)
        citations.append(
            {
                "document_id": str(page.get("document_id") or ""),
                "filename": str(page.get("filename") or "আপলোডকৃত PDF"),
                "page_number": int(page.get("page_number") or 1),
                "section_title": "",
                "excerpt": text[excerpt_start : excerpt_start + 1200],
                "similarity": None,
            }
        )
    return citations


def _retrieve_document_citations(
    *,
    query: str,
    user_id: int,
    conversation_id: str,
    document_ids: list[str],
    history: list[DocumentHistoryTurn],
) -> list[dict[str, object]]:
    _, where = _get_document_retrieval_scope(
        user_id=user_id,
        conversation_id=conversation_id,
        document_ids=document_ids,
    )
    search_query = _document_search_query(query, history, document_ids)
    summary_request = _is_document_summary_request(query)
    try:
        collection = get_document_collection()
        collection_size = collection.count()
        if collection_size == 0:
            retrieved: dict[str, Any] = {}
        elif summary_request:
            retrieved = collection.get(
                where=where,
                limit=min(DOCUMENT_RETRIEVAL_COUNT, collection_size),
                include=["documents", "metadatas"],
            )
        else:
            retrieved = collection.query(
                query_texts=[search_query[:3000]],
                n_results=min(DOCUMENT_RETRIEVAL_COUNT, collection_size),
                where=where,
                include=["documents", "metadatas", "distances"],
            )
    except Exception as exc:
        logger.exception("Document retrieval failed for user %s", user_id)
        raise HTTPException(
            status_code=503,
            detail="আপলোডকৃত PDF থেকে তথ্য খোঁজা যাচ্ছে না। পরে আবার চেষ্টা করুন।",
        ) from exc

    if summary_request:
        found_documents = retrieved.get("documents") or []
        found_metadatas = retrieved.get("metadatas") or []
        found_distances = [None] * len(found_documents)
    else:
        document_queries = retrieved.get("documents") or []
        metadata_queries = retrieved.get("metadatas") or []
        distance_queries = retrieved.get("distances") or []
        found_documents = document_queries[0] if document_queries else []
        found_metadatas = metadata_queries[0] if metadata_queries else []
        found_distances = distance_queries[0] if distance_queries else []
    query_terms = _document_query_terms(search_query)
    citations: list[tuple[int, int, dict[str, object]]] = []
    seen_chunks: set[str] = set()
    for text, metadata, distance in zip(
        found_documents,
        found_metadatas,
        found_distances,
    ):
        text = str(text or "").removeprefix("passage: ")
        metadata = metadata or {}
        similarity = 1.0 - float(distance) if distance is not None else None
        overlap_terms = query_terms & _document_query_terms(text)
        if (
            not summary_request
            and similarity is not None
            and similarity < MIN_DOCUMENT_SIMILARITY
            and (not query_terms or len(overlap_terms) / len(query_terms) < 0.25)
        ):
            continue
        unique_chunk = (
            str(metadata.get("document_id")),
            str(metadata.get("page_number")),
            str(metadata.get("chunk_index")),
        )
        unique_key = "|".join(unique_chunk)
        if unique_key in seen_chunks:
            continue
        seen_chunks.add(unique_key)
        page_number = int(metadata.get("page_number") or 1)
        citations.append(
            (
                page_number,
                int(metadata.get("chunk_index") or 0),
                {
                "document_id": str(metadata.get("document_id") or ""),
                "filename": str(metadata.get("filename") or "আপলোডকৃত PDF"),
                "page_number": page_number,
                "section_title": str(metadata.get("section_title") or ""),
                "excerpt": text[:1200],
                "similarity": (
                    round(max(0.0, min(1.0, similarity)), 3)
                    if similarity is not None
                    else None
                ),
                },
            )
        )
    if summary_request:
        citations.sort(key=lambda item: (item[0], item[1]))
    return [citation for _, _, citation in citations]


@app.post("/api/documents/ask")
def api_ask_document(
    request: DocumentAskRequest,
    session_token: Annotated[
        str | None, Cookie(alias=DOCUMENT_SESSION_COOKIE)
    ] = None,
) -> dict[str, object]:
    _require_document_session(request.user_id, session_token)
    _require_user(request.user_id)
    _validate_conversation_id(request.conversation_id)
    citations = _retrieve_document_citations(
        query=request.query,
        user_id=request.user_id,
        conversation_id=request.conversation_id,
        document_ids=request.document_ids,
        history=request.history,
    )
    if not citations:
        result = {
            "status": "needs_verification",
            "message": (
                "আপলোডকৃত PDF-এ এই প্রশ্নের উত্তর খুঁজে পাওয়া যায়নি। PDF-এর "
                "প্রাসঙ্গিক অংশ দিন বা নথিতে থাকা তথ্য সম্পর্কে প্রশ্ন করুন।"
            ),
            "document_citations": [],
        }
        return _include_web_search(result, request.query)

    result = {
        "status": "success",
        "message": (
            "আপলোডকৃত PDF-এ প্রশ্নটির সঙ্গে সম্পর্কিত অংশ পাওয়া গেছে। নিচের "
            "উদ্ধৃতিগুলোই নথিভিত্তিক উত্তর; নথিতে নেই এমন তথ্য যোগ করা হয়নি।"
        ),
        "document_citations": citations,
    }
    return _include_web_search(result, request.query)


def _pdf_case_evidence_passages(
    pages: list[dict[str, object]],
    query: str,
    normalization: dict[str, str | None],
) -> list[dict[str, object]]:
    query_text = " ".join(
        part
        for part in (
            query,
            str(normalization.get("text_bn") or ""),
            str(normalization.get("text_en") or ""),
        )
        if part
    )
    query_terms = _document_query_terms(query_text)
    passages: list[dict[str, object]] = []
    passage_order = 0
    for page in pages:
        page_text = str(page.get("text") or "")
        useful_lines = []
        for line in page_text.splitlines():
            clean_line = re.sub(r"\s+", " ", line).strip()
            if (
                len(clean_line) < 8
                or re.fullmatch(r"[\W\d_]+", clean_line)
                or re.fullmatch(
                    r"(?i)(page\s+\d+|confidential|continued|draft)",
                    clean_line,
                )
            ):
                continue
            useful_lines.append(clean_line)
        if not useful_lines and page_text.strip():
            useful_lines.append(page_text.strip())
        words = " ".join(useful_lines).split()
        current_words: list[str] = []
        current_length = 0
        chunks: list[str] = []
        for word in words:
            added_length = len(word) + (1 if current_words else 0)
            if current_words and current_length + added_length > 400:
                chunks.append(" ".join(current_words))
                current_words = []
                current_length = 0
            current_words.append(word)
            current_length += len(word) + (1 if len(current_words) > 1 else 0)
        if current_words:
            chunks.append(" ".join(current_words))
        for chunk in chunks:
            expanded = normalize_query(chunk, llm_query="")
            expanded_text = " ".join(
                part
                for part in (
                    chunk,
                    str(expanded.get("text_bn") or ""),
                    str(expanded.get("text_en") or ""),
                )
                if part
            )
            passages.append(
                {
                    "document_id": str(page.get("document_id") or ""),
                    "filename": str(page.get("filename") or "আপলোডকৃত PDF"),
                    "page_number": int(page.get("page_number") or 1),
                    "text": chunk,
                    "expanded_text": expanded_text,
                    "order": passage_order,
                    "relevance": len(
                        query_terms & _document_query_terms(expanded_text)
                    ),
                }
            )
            passage_order += 1

    if not passages:
        return []
    first_page = min(int(passage["page_number"]) for passage in passages)
    opening = next(
        passage
        for passage in passages
        if int(passage["page_number"]) == first_page
    )
    ranked = sorted(
        (passage for passage in passages if passage is not opening),
        key=lambda passage: (
            -int(passage["relevance"]),
            int(passage["order"]),
        ),
    )
    selected = [opening, *ranked[:5]]
    query_bn = str(normalization.get("text_bn") or "")
    query_en = str(normalization.get("text_en") or "")
    evidence_queries: list[dict[str, object]] = []
    for passage in selected:
        passage_text = str(passage["text"])
        expanded_text = str(passage["expanded_text"])
        evidence_queries.append(
            {
                **passage,
                "evidence_query": "\n".join(
                    part
                    for part in (
                        query,
                        query_bn,
                        query_en,
                        passage_text,
                        expanded_text,
                    )
                    if part
                )[:2992],
            }
        )
    target_count = min(6, max(3, len(evidence_queries)))
    variant_prefixes = (
        "Document evidence relevant to the question:",
        "Find statute provisions related to these documented facts:",
    )
    variant_index = 0
    while len(evidence_queries) < target_count:
        passage = selected[variant_index % len(selected)]
        prefix = variant_prefixes[variant_index % len(variant_prefixes)]
        passage_text = str(passage["text"])
        expanded_text = str(passage["expanded_text"])
        evidence_queries.append(
            {
                **passage,
                "evidence_query": "\n".join(
                    part
                    for part in (
                        prefix,
                        passage_text,
                        expanded_text,
                        query,
                        query_bn,
                        query_en,
                    )
                    if part
                )[:2992],
            }
        )
        variant_index += 1
    return evidence_queries


def _pdf_case_language(query: str) -> str:
    if re.search(r"[\u0980-\u09FF]", query):
        return "bn"
    if re.search(
        r"\b(?:ami|amar|amake|amra|ki|kivabe|kibhabe|koto|korbo|hobe|dibe|"
        r"dise|nai|ache|ase|hoise|hocche|keno|kothay|dokan|beton|chakri|"
        r"mas|bokeya|chhatai|dokandar|bhejal|mojuri|ovijog)\b",
        query.casefold(),
    ):
        return "bn"
    return "en"


def _pdf_case_action_plan(
    plan: dict[str, Any],
    domain: str,
    language: str,
    statutes: list[dict[str, Any]],
) -> dict[str, Any]:
    if language == "bn":
        return plan
    references = [
        f"{statute.get('act_name') or statute.get('domain_bn')}, section "
        f"{statute.get('section_number')}"
        for statute in statutes
    ]
    documents = {
        "labour_law": (
            "Employment contract or appointment letter, payslips, attendance and "
            "working-hour records, and related messages."
        ),
        "consumer_rights": (
            "Receipt or order invoice, payment record, product/package images, "
            "and communications with the seller."
        ),
        "cyber_law": (
            "Timestamped screenshots, original URLs or account IDs, transaction "
            "records, security alerts, and platform complaints."
        ),
    }.get(domain, "Preserve the original document and all related records.")
    checklist = {
        "labour_law": [
            "Preserve employment, pay, attendance, and communication records.",
            "Compare the dates, hours, and payments in the PDF with the cited provisions.",
            "Verify the applicable complaint process and authority against the full law.",
            "Check relevant deadlines and remedies promptly with a qualified adviser.",
        ],
        "consumer_rights": [
            "Preserve the receipt, product or order details, payment record, and seller communications.",
            "Compare the price, product, or delivery facts in the PDF with the cited provisions.",
            "Verify the applicable consumer complaint process against the full law.",
            "Check available remedies and deadlines promptly with a qualified adviser.",
        ],
        "cyber_law": [
            "Preserve original messages, URLs, timestamps, account alerts, and transaction records.",
            "Keep digital evidence unchanged and compare the documented events with the cited provisions.",
            "Verify the applicable reporting and investigation process against the full law.",
            "Secure affected accounts and promptly confirm deadlines and next steps with a qualified adviser.",
        ],
    }.get(domain, [
        "Preserve the original document and related evidence.",
        "Compare the documented facts with the cited provisions.",
        "Verify the applicable process against the full law.",
        "Confirm deadlines and next steps with a qualified adviser.",
    ])
    refs = references[:5]
    return {
        **plan,
        "required_documents": [documents],
        "step_by_step_plan": [
            {
                "step_number": index,
                "title": f"Step {index}",
                "description": description,
                "statute_ref": refs if index in {2, 3} else [],
            }
            for index, description in enumerate(checklist, start=1)
        ],
    }


def _retrieve_pdf_case_statutes(
    *,
    evidence_passages: list[dict[str, object]],
    matched_topics: list[tuple[str, tuple[str, ...]]],
    allowed_domains: set[str] | None = None,
    domain_scores: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    try:
        collection = get_vector_collection()
        collection_size = collection.count()
        if collection_size == 0:
            return []
        candidates: dict[tuple[str, str], dict[str, Any]] = {}

        def add_results(
            raw_results: dict[str, Any],
            *,
            evidence_index: int | None = None,
            topic_markers: tuple[str, ...] = (),
        ) -> None:
            documents_by_query = raw_results.get("documents") or []
            metadatas_by_query = raw_results.get("metadatas") or []
            distances_by_query = raw_results.get("distances") or []
            documents = documents_by_query[0] if documents_by_query else []
            metadatas = metadatas_by_query[0] if metadatas_by_query else []
            distances = distances_by_query[0] if distances_by_query else []
            for document, metadata, distance in zip(
                documents, metadatas, distances
            ):
                metadata = metadata or {}
                domain = str(metadata.get("domain") or "")
                section_number = str(metadata.get("section_number") or "")
                section_match = re.match(r"[০-৯0-9]+", section_number)
                maximum = DOMAIN_MAX_SECTIONS.get(domain, (0, ""))[0]
                if (
                    domain not in DOMAIN_LABELS
                    or (
                        allowed_domains is not None
                        and domain not in allowed_domains
                    )
                    or section_match is None
                    or int(section_match.group().translate(BENGALI_DIGITS))
                    not in range(1, maximum + 1)
                ):
                    continue
                title = str(metadata.get("section_title") or "")
                if topic_markers and not any(
                    marker.casefold() in title.casefold()
                    for marker in topic_markers
                ):
                    continue
                try:
                    similarity = max(0.0, min(1.0, 1.0 - float(distance)))
                except (TypeError, ValueError):
                    continue
                key = (domain, section_number)
                entry = candidates.setdefault(
                    key,
                    {
                        "domain": domain,
                        "domain_bn": str(metadata.get("domain_bn") or ""),
                        "act_name": str(metadata.get("act_name") or ""),
                        "chapter": str(metadata.get("chapter") or ""),
                        "section_number": section_number,
                        "section_title": title,
                        "legal_status": _normalized_legal_status(
                            metadata.get("legal_status")
                        ),
                        "source_legal_status": metadata.get("legal_status", ""),
                        "amendment_provenance": metadata.get(
                            "amendment_provenance", ""
                        ),
                        "content": str(document or "").removeprefix("passage: "),
                        "max_similarity": 0.0,
                        "evidence_hits": set(),
                        "trigger": None,
                    },
                )
                if evidence_index is not None:
                    entry["max_similarity"] = max(
                        entry["max_similarity"],
                        similarity,
                    )
                if evidence_index is not None and similarity >= MIN_DOCUMENT_SIMILARITY:
                    entry["evidence_hits"].add(evidence_index)
                    trigger = evidence_passages[evidence_index]
                    current_trigger = entry.get("trigger")
                    if (
                        current_trigger is None
                        or similarity > current_trigger["similarity"]
                    ):
                        entry["trigger"] = {
                            "similarity": similarity,
                            "passage": trigger,
                        }

        for evidence_index, passage in enumerate(evidence_passages):
            raw_results = collection.query(
                query_texts=[f"query: {str(passage['evidence_query'])}"],
                n_results=collection_size,
                include=["documents", "metadatas", "distances"],
            )
            add_results(raw_results, evidence_index=evidence_index)

        for topic_name, statute_markers in matched_topics[:6]:
            topic_query = TOPIC_RETRIEVAL_QUERIES.get(topic_name)
            if not topic_query:
                continue
            raw_results = collection.query(
                query_texts=[f"query: {topic_query[:2992]}"],
                n_results=collection_size,
                include=["documents", "metadatas", "distances"],
            )
            add_results(raw_results, topic_markers=statute_markers)

        ranked: list[dict[str, Any]] = []
        for entry in candidates.values():
            score = entry["max_similarity"] + 0.1 * len(entry["evidence_hits"])
            if score < MIN_DOCUMENT_SIMILARITY:
                continue
            trigger = entry.get("trigger")
            if trigger is None:
                continue
            passage = trigger["passage"]
            entry["score"] = round(score, 4)
            entry["confidence"] = _confidence(1.0 - trigger["similarity"])
            entry["content"] = entry["content"][:800]
            entry["pdf_trigger"] = {
                "document_id": str(passage.get("document_id") or ""),
                "filename": str(passage.get("filename") or "আপলোডকৃত PDF"),
                "page_number": int(passage.get("page_number") or 1),
                "citation": f"Page {passage.get('page_number')}",
                "excerpt": str(passage.get("text") or "")[:600],
            }
            ranked.append(entry)
        boilerplate = ("রহিতকরণ", "হেফাজত", "সংজ্ঞা", "অনুদিত", "প্রবর্তন", "সংক্ষিপ্ত শিরোনাম")
        for entry in ranked:
            if any(word in entry["section_title"] for word in boilerplate):
                entry["score"] = round(entry["score"] - 0.15, 4)
        lead_domain = ""
        present = {entry["domain"] for entry in ranked}
        if present:
            totals = {
                d: sum(e["score"] for e in ranked if e["domain"] == d)
                for d in present
            }
            lead_domain = max(
                present,
                key=lambda d: ((domain_scores or {}).get(d, 0), totals[d]),
            )
        ranked.sort(
            key=lambda entry: (
                entry["domain"] != lead_domain,
                -entry["score"],
                entry["domain"],
                entry["section_number"],
            )
        )
        selected = ranked[:5]
        for entry in selected:
            entry.pop("max_similarity", None)
            entry.pop("evidence_hits", None)
            entry.pop("trigger", None)
        return selected
    except Exception as exc:
        logger.exception("PDF statute retrieval failed")
        raise HTTPException(
            status_code=503,
            detail="সূচিবদ্ধ আইন থেকে প্রাসঙ্গিক ধারা খোঁজা যাচ্ছে না। পরে আবার চেষ্টা করুন।",
        ) from exc


@app.post("/api/documents/analyze-case")
def api_analyze_document_case(
    request: DocumentCaseAnalysisRequest,
    session_token: Annotated[
        str | None, Cookie(alias=DOCUMENT_SESSION_COOKIE)
    ] = None,
) -> dict[str, object]:
    _require_document_session(request.user_id, session_token)
    _require_user(request.user_id)
    _validate_conversation_id(request.conversation_id)
    document_pages = _retrieve_document_pages(
        user_id=request.user_id,
        conversation_id=request.conversation_id,
        document_ids=request.document_ids,
    )
    document_pages = [
        page for page in document_pages if str(page.get("text") or "").strip()
    ]
    language = _pdf_case_language(request.query)
    if not document_pages:
        message = (
            "আপলোডকৃত PDF-এর লেখা পড়া যায়নি (স্ক্যান/OCR বা খালি পৃষ্ঠা হতে পারে); "
            "তাই কোনো আইনের ধারা অনুমান করা হয়নি।"
            if language == "bn"
            else "Could not read text from the uploaded PDF (it may be scanned or empty); "
            "no statute sections were inferred."
        )
        return {
            "status": "needs_verification",
            "heading": (
                "PDF-এর লেখা পাওয়া যায়নি"
                if language == "bn"
                else "PDF text unavailable"
            ),
            "message": message,
            "results": [],
            "source_summary": [],
            "statute_citations": [],
            "applicable_statutes_by_domain": {},
            "step_by_step_plan": [],
            "required_documents": [],
        }
    document_context = "\n\n".join(
        str(page.get("text") or "") for page in document_pages
    )
    query_normalization = normalize_query(
        request.query,
        llm_query=request.query,
    )
    document_normalization = normalize_query(
        f"{request.query}\n{document_context}",
        llm_query="",
    )
    matched_document_topics = _matched_topic_rules(
        f"{request.query}\n{document_context}",
        normalization=document_normalization,
    )
    evidence_passages = _pdf_case_evidence_passages(
        document_pages,
        request.query,
        query_normalization,
    )
    ranked_passages = sorted(
        evidence_passages,
        key=lambda passage: (
            -int(passage["relevance"]),
            int(passage["order"]),
        ),
    )
    source_summary = []
    seen_source_passages: set[tuple[str, int, str]] = set()
    for passage in ranked_passages:
        passage_key = (
            str(passage.get("document_id") or ""),
            int(passage.get("page_number") or 1),
            str(passage.get("text") or ""),
        )
        if passage_key in seen_source_passages:
            continue
        seen_source_passages.add(passage_key)
        source_summary.append(
            {
                "document_id": passage_key[0],
                "filename": str(passage.get("filename") or "আপলোডকৃত PDF"),
                "page_number": passage_key[1],
                "citation": (
                    f"পৃষ্ঠা নং {passage_key[1]}"
                    if language == "bn"
                    else f"Page {passage_key[1]}"
                ),
                "excerpt": passage_key[2][:600],
            }
        )
        if len(source_summary) == 3:
            break
    statutes = _retrieve_pdf_case_statutes(
        evidence_passages=evidence_passages,
        matched_topics=matched_document_topics,
        allowed_domains=dominant_domains(document_context),
        domain_scores=domain_score_map(document_context),
    )
    for statute in statutes:
        trigger = statute.get("pdf_trigger")
        if isinstance(trigger, dict):
            page_number = trigger.get("page_number")
            trigger["citation"] = (
                f"পৃষ্ঠা নং {page_number}"
                if language == "bn"
                else f"Page {page_number}"
            )
    if language == "bn":
        answer = "নথিতে পাওয়া প্রাসঙ্গিক তথ্য:\n" + "\n".join(
            f"“{item['excerpt']}” ({item['filename']}, পৃষ্ঠা {item['page_number']})"
            for item in source_summary
        )
    else:
        answer = "Relevant information stated in the document:\n" + "\n".join(
            f"“{item['excerpt']}” ({item['filename']}, page {item['page_number']})"
            for item in source_summary
        )

    statutes_by_domain: dict[str, list[dict[str, Any]]] = {}
    for statute in statutes:
        statutes_by_domain.setdefault(str(statute["domain"]), []).append(statute)
    domain_plans: dict[str, dict[str, Any]] = {}
    analyses: dict[str, dict[str, Any]] = {}
    for domain, domain_statutes in statutes_by_domain.items():
        analysis = build_case_action_plan(
            f"{request.query}\n{document_context[:8000]}",
            domain_statutes,
            source_summary=source_summary,
        )
        analyses[domain] = analysis
        localized_plan = _pdf_case_action_plan(
            analysis,
            domain,
            language,
            domain_statutes,
        )
        domain_plans[domain] = {
            "act_name": domain_statutes[0].get("act_name"),
            "statute_citations": domain_statutes,
            "step_by_step_plan": localized_plan["step_by_step_plan"],
            "required_documents": localized_plan["required_documents"],
        }

    no_match_en = (
        "No clear match with labour/consumer/cyber statutes in the indexed data."
    )
    no_match_bn = (
        "সূচিবদ্ধ তথ্যভাণ্ডারে শ্রম, ভোক্তা অধিকার বা সাইবার আইনের সঙ্গে "
        "স্পষ্ট মিল পাওয়া যায়নি।"
    )
    if statutes:
        primary_domain = str(statutes[0]["domain"])
        primary_statutes = statutes_by_domain[primary_domain]
        primary_plan = _pdf_case_action_plan(
            analyses[primary_domain],
            primary_domain,
            language,
            primary_statutes,
        )
        result: dict[str, object] = {
            **primary_plan,
            **{
                key: value
                for key, value in analyses[primary_domain].items()
                if key
                in (
                    "case_type_bn",
                    "legal_search_subject_bn",
                    "detected_domain_bn",
                    "act_name",
                    "disclaimer",
                )
            },
            "status": "success",
            "heading": (
                "প্রযোজ্য আইনের ধারা"
                if language == "bn"
                else "Applicable statute sections"
            ),
            "message": answer,
            "results": statutes,
            "source_summary": source_summary,
            "statute_citations": statutes,
            "applicable_statutes_by_domain": {
                domain: {
                    "act_name": items[0].get("act_name"),
                    "sections": items,
                }
                for domain, items in statutes_by_domain.items()
            },
            "domain_action_plans": domain_plans,
            "step_by_step_plan": primary_plan["step_by_step_plan"],
            "required_documents": primary_plan["required_documents"],
        }
        if language == "en":
            result["disclaimer"] = (
                "This checklist is informational, not legal advice. Verify the "
                "full current law and your facts before taking action."
            )
    else:
        result = {
            "status": "success",
            "heading": (
                "আরও যাচাই প্রয়োজন"
                if language == "bn"
                else "Further verification needed"
            ),
            "message": f"{answer}\n\n{no_match_bn}\n{no_match_en}",
            "results": [],
            "source_summary": source_summary,
            "statute_citations": [],
            "applicable_statutes_by_domain": {},
            "domain_action_plans": {},
            "step_by_step_plan": [],
            "required_documents": [],
            "disclaimer": (
                "No clear indexed provision matched; no legal rule was inferred."
                if language == "en"
                else "সূচিবদ্ধ ধারায় স্পষ্ট মিল নেই; তাই কোনো আইনি বিধান অনুমান করা হয়নি।"
            ),
        }
    audit_analysis = {
        key: value
        for key, value in result.items()
        if key not in {"source_summary", "results", "message"}
    }
    _audit_case_analysis(request.user_id, request.query, audit_analysis)
    return result


@app.post("/api/sources/upload", response_model=None)
async def api_upload_source(
    file: Annotated[UploadFile, File()],
    user_id: Annotated[int, Form(gt=0)],
    session_token: Annotated[
        str | None, Cookie(alias=DOCUMENT_SESSION_COOKIE)
    ] = None,
) -> dict[str, object] | JSONResponse:
    _require_document_session(user_id, session_token)
    _require_user(user_id)
    filename = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="শুধুমাত্র PDF ফাইল আপলোড করুন।")

    content = await file.read(MAX_SOURCE_FILE_BYTES + 1)
    if len(content) > MAX_SOURCE_FILE_BYTES:
        raise HTTPException(
            status_code=413,
            detail="PDF ফাইলটি ২০ MB-এর বেশি; ছোট ফাইল আপলোড করুন।",
        )
    if not content.lstrip().startswith(b"%PDF-"):
        raise HTTPException(status_code=400, detail="আপলোড করা ফাইলটি বৈধ PDF নয়।")

    try:
        reader = PdfReader(io.BytesIO(content), strict=False)
        if reader.is_encrypted and not reader.decrypt(""):
            raise HTTPException(
                status_code=400,
                detail="পাসওয়ার্ড-সুরক্ষিত PDF পড়া যায়নি; আনলক করা PDF আপলোড করুন।",
            )
        page_count = len(reader.pages)
        if not page_count:
            raise HTTPException(status_code=400, detail="PDF-এ কোনো পৃষ্ঠা নেই।")
        if page_count > MAX_SOURCE_PAGES:
            raise HTTPException(
                status_code=413,
                detail=f"একটি PDF-এ সর্বোচ্চ {MAX_SOURCE_PAGES}টি পৃষ্ঠা গ্রহণ করা যায়।",
            )

        page_texts: list[tuple[int, str]] = []
        total_characters = 0
        for page_number, page in enumerate(reader.pages, start=1):
            page_text = (page.extract_text() or "").strip()
            total_characters += len(page_text)
            if total_characters > MAX_EXTRACTED_TEXT_CHARS:
                raise HTTPException(
                    status_code=413,
                    detail="PDF থেকে নির্যাস করা লেখা ২৫০,০০০ অক্ষরের বেশি।",
                )
            if page_text:
                page_texts.append((page_number, page_text))
    except HTTPException:
        raise
    except (PdfReadError, OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("PDF extraction failed for %s: %s", filename, exc)
        raise HTTPException(
            status_code=400,
            detail="PDF পড়া যায়নি। ফাইলটি বৈধ ও খোলার উপযোগী কি না যাচাই করুন।",
        ) from exc

    if not page_texts:
        raise HTTPException(
            status_code=400,
            detail=(
                "PDF-এ নির্বাচনযোগ্য পাঠ্য পাওয়া যায়নি। স্ক্যান করা ছবির PDF হলে "
                "OCR করে পাঠ্য-সহ PDF আপলোড করুন।"
            ),
        )

    chunks = _chunk_pdf_pages(page_texts)
    extracted_text = "\n".join(
        f"পৃষ্ঠা নং {page_number}\n{text}" for page_number, text in page_texts
    )
    try:
        decision = validate_pdf_domain(
            extracted_text, chunks, get_vector_collection()
        )
    except Exception as exc:
        logger.exception("PDF domain validation failed")
        raise HTTPException(
            status_code=503,
            detail="আইনি ডোমেইন যাচাই সেবা বর্তমানে পাওয়া যাচ্ছে না। পরে আবার চেষ্টা করুন।",
        ) from exc

    if not decision.allowed or decision.domain is None or decision.domain_bn is None:
        log_audit_trail(
            user_id,
            f"PDF upload rejected: {filename}",
            "কোনো উৎস সংরক্ষণ করা হয়নি",
            "No Info (Out of Scope)",
            OUT_OF_SCOPE_PDF_MESSAGE,
        )
        return JSONResponse(
            status_code=400,
            content={
                "status": "out_of_scope",
                "message": OUT_OF_SCOPE_PDF_MESSAGE,
            },
        )

    source = save_uploaded_source(
        user_id,
        filename,
        decision.domain,
        decision.domain_bn,
        page_count,
        extracted_text,
        chunks,
    )
    return {
        "status": "success",
        "message": "PDF যাচাই করে আপনার ব্যক্তিগত উৎস নথিতে সংরক্ষণ করা হয়েছে।",
        "source": _source_metadata(source),
    }


@app.get("/api/sources")
def api_get_sources(
    user_id: Annotated[int, Query(ge=1)],
    session_token: Annotated[
        str | None, Cookie(alias=DOCUMENT_SESSION_COOKIE)
    ] = None,
) -> list[dict[str, object]]:
    _require_document_session(user_id, session_token)
    _require_user(user_id)
    return get_user_sources(user_id)


@app.delete("/api/sources/{source_id}")
def api_delete_source(
    source_id: int,
    user_id: Annotated[int, Query(ge=1)],
    session_token: Annotated[
        str | None, Cookie(alias=DOCUMENT_SESSION_COOKIE)
    ] = None,
) -> dict[str, str]:
    _require_document_session(user_id, session_token)
    _require_user(user_id)
    if not delete_uploaded_source(source_id, user_id):
        raise HTTPException(status_code=404, detail="উৎস নথিটি পাওয়া যায়নি।")
    return {"status": "success", "message": "উৎস PDF মুছে ফেলা হয়েছে।"}


@app.post("/api/analyze-case")
def api_analyze_case(
    request: CaseAnalysisRequest,
    session_token: Annotated[
        str | None, Cookie(alias=DOCUMENT_SESSION_COOKIE)
    ] = None,
) -> dict[str, object]:
    _require_document_session(request.user_id, session_token)
    _require_user(request.user_id)
    domain = request.domain
    source_summary: list[dict[str, Any]] = []
    source_context = ""
    source: dict[str, Any] | None = None

    if request.source_id is not None:
        source = get_source_by_id(request.source_id, request.user_id)
        if source is None:
            raise HTTPException(status_code=404, detail="উৎস নথিটি পাওয়া যায়নি।")
        source_domain = str(source["detected_domain"])
        if domain != "all" and domain != source_domain:
            return _out_of_scope(
                SearchRequest(
                    query=request.query,
                    domain=request.domain,
                    top_k=request.top_k,
                    user_id=request.user_id,
                ),
                request.query,
            )
        domain = source_domain
        source_check = inspect_domain_text(
            str(source["extracted_text"]),
            preferred_domain=source_domain,
        )
        if not source_check.allowed:
            return _out_of_scope(
                SearchRequest(
                    query=request.query,
                    domain=domain,
                    top_k=request.top_k,
                    user_id=request.user_id,
                ),
                request.query,
            )
        chunks = json.loads(str(source["chunks_json"]))
        source_summary = summarize_source(chunks, request.query)
        if not source_summary:
            return _needs_verification(
                SearchRequest(
                    query=request.query,
                    domain=request.domain,
                    top_k=request.top_k,
                    user_id=request.user_id,
                ),
                request.query,
                source_only=True,
            )
        source_context = "\n".join(
            f"{item['citation']}: {item['excerpt']}" for item in source_summary
        )

    search_request = SearchRequest(
        query=request.query,
        domain=domain,
        top_k=request.top_k,
        user_id=request.user_id,
    )
    result = _run_search(
        search_request,
        context_text=source_context,
        log_success=False,
        conversational_intents=False,
        use_context_for_retrieval=bool(source_context),
    )
    if result.get("status") != "success":
        if result.get("status") == "needs_verification":
            return _include_web_search(result, request.query)
        return result
    analysis = build_case_action_plan(
        request.query,
        result.get("results") or [],
        source_summary=source_summary,
    )
    result.update(analysis)
    if request.source_id is not None and source is not None:
        result["source"] = _source_metadata(source)
    _include_web_search(result, request.query)
    _audit_case_analysis(request.user_id, request.query, analysis)
    return result


@app.post("/api/export-case-plan")
def api_export_case_plan(
    request: CasePlanExportRequest,
    session_token: Annotated[
        str | None, Cookie(alias=DOCUMENT_SESSION_COOKIE)
    ] = None,
) -> StreamingResponse:
    _require_document_session(request.user_id, session_token)
    _require_user(request.user_id)
    try:
        content = build_case_plan_docx(request.query, request.analysis)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return StreamingResponse(
        io.BytesIO(content),
        media_type=(
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ),
        headers={
            "Content-Disposition": 'attachment; filename="ainsathi-case-plan.docx"'
        },
    )


@app.post("/api/generate-draft")
def api_generate_draft(
    request: DraftRequest,
    session_token: Annotated[
        str | None, Cookie(alias=DOCUMENT_SESSION_COOKIE)
    ] = None,
) -> dict[str, object]:
    if request.user_id is not None:
        _require_document_session(request.user_id, session_token)
    search_request = SearchRequest(
        query=request.query,
        domain=request.domain,
        top_k=3,
        user_id=request.user_id,
    )
    search_result = _run_search(search_request)
    results = search_result.get("results", [])
    if search_result.get("status") != "success" or not results:
        raise HTTPException(
            status_code=422,
            detail=search_result.get(
                "message", "খসড়া তৈরির জন্য প্রাসঙ্গিক আইনি ধারা পাওয়া যায়নি।"
            ),
        )

    statute = results[0]
    domain = str(statute["domain"])
    recipient = {
        "labour_law": "শ্রম অধিদপ্তর / সংশ্লিষ্ট শ্রম কর্তৃপক্ষ",
        "consumer_rights": "জাতীয় ভোক্তা-অধিকার সংরক্ষণ অধিদপ্তর",
        "cyber_law": "সাইবার ক্রাইম ইউনিট / নিকটস্থ থানা",
        "all": "সংশ্লিষ্ট কর্তৃপক্ষ",
    }[domain]
    subject_kind = (
        "আইনগত নোটিশ"
        if request.document_type == "legal_notice"
        else "লিখিত অভিযোগ"
    )
    title = (
        f"{subject_kind}: {statute['act_name']} এর ধারা "
        f"{statute['section_number']} অনুসারে"
    )
    draft = "\n".join(
        [
            "তারিখ: [তারিখ লিখুন]",
            "",
            "বরাবর",
            recipient,
            "[জেলা/কার্যালয়ের ঠিকানা]",
            "",
            f"বিষয়: {title}",
            "",
            "জনাব/জনাবা,",
            "",
            f"আমি {request.applicant_name.strip()}, নিম্নলিখিত ঘটনার বিষয়ে "
            "আপনার দপ্তরের প্রয়োজনীয় ব্যবস্থা প্রার্থনা করছি।",
            "",
            "ঘটনার বিবরণ:",
            request.query.strip(),
            "",
            "প্রাসঙ্গিক আইনি বিধান:",
            f"আইন: {statute['act_name'] or statute['domain_bn']}",
            f"ধারা {statute['section_number']}: {statute['section_title']}",
            f"আইনি অবস্থা: {statute['legal_status']}",
            "",
            "উদ্ধৃত আইনগত পাঠ:",
            str(statute["content"]),
            "",
            "অতএব, সংযুক্ত প্রমাণাদি বিবেচনা করে প্রযোজ্য আইন অনুযায়ী "
            "বিষয়টি তদন্ত ও প্রয়োজনীয় ব্যবস্থা গ্রহণের জন্য বিনীত অনুরোধ করছি।",
            "",
            "সংযুক্তি: [প্রাসঙ্গিক কাগজপত্র/স্ক্রিনশট/রসিদের তালিকা]",
            "",
            "বিনীত,",
            request.applicant_name.strip(),
            "[যোগাযোগের ঠিকানা ও ফোন নম্বর]",
            "[স্বাক্ষর]",
        ]
    )
    return {
        "status": "success",
        "draft": draft,
        "document_type": request.document_type,
        "recipient": recipient,
        "statute": statute,
        "disclaimer": (
            "এটি প্রাপ্ত আইনগত পাঠের ভিত্তিতে তৈরি একটি খসড়া; জমা দেওয়ার আগে "
            "তথ্য ও প্রযোজ্য আইন সংশ্লিষ্ট আইনজীবী বা কর্তৃপক্ষের মাধ্যমে যাচাই করুন।"
        ),
    }


@app.get("/api/audit-logs")
def api_audit_logs(
    user_id: Annotated[int, Query(ge=1)],
    limit: Annotated[int, Query(ge=1, le=1000)] = 50,
    session_token: Annotated[
        str | None, Cookie(alias=DOCUMENT_SESSION_COOKIE)
    ] = None,
) -> dict[str, object]:
    _require_document_session(user_id, session_token)
    role = _require_user(user_id)
    return {
        "logs": get_audit_trail(user_id=user_id, role=role, limit=limit),
        "role": role,
    }


def _csv_safe_value(value: object) -> str:
    text = "" if value is None else str(value)
    if text.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


@app.get("/api/audit-logs/csv")
def api_audit_logs_csv(
    user_id: Annotated[int, Query(ge=1)],
    session_token: Annotated[
        str | None, Cookie(alias=DOCUMENT_SESSION_COOKIE)
    ] = None,
) -> StreamingResponse:
    _require_document_session(user_id, session_token)
    role = _require_user(user_id)
    rows = get_audit_trail(user_id=user_id, role=role, limit=100000)
    columns = [
        "id",
        "user_name",
        "query_text",
        "retrieved_sections",
        "evidence_status",
        "created_at",
    ]
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: _csv_safe_value(row.get(key)) for key in columns})
    content = output.getvalue().encode("utf-8-sig")
    return StreamingResponse(
        iter([content]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="audit-logs.csv"'},
    )


@app.post("/api/bookmarks")
def api_add_bookmark(
    request: BookmarkRequest,
    session_token: Annotated[
        str | None, Cookie(alias=DOCUMENT_SESSION_COOKIE)
    ] = None,
) -> dict[str, str]:
    _require_document_session(request.user_id, session_token)
    _require_user(request.user_id)
    succeeded, message = add_bookmark(
        request.user_id,
        request.domain_bn,
        request.act_name,
        request.section_number,
        request.section_title,
        request.content,
        request.legal_status,
    )
    if not succeeded:
        raise HTTPException(status_code=409, detail=message)
    return {"status": "success", "message": message}


@app.get("/api/bookmarks")
def api_get_bookmarks(
    user_id: Annotated[int, Query(ge=1)],
    session_token: Annotated[
        str | None, Cookie(alias=DOCUMENT_SESSION_COOKIE)
    ] = None,
) -> list[dict[str, object]]:
    _require_document_session(user_id, session_token)
    _require_user(user_id)
    return get_user_bookmarks(user_id)


@app.delete("/api/bookmarks/{bookmark_id}")
def api_delete_bookmark(
    bookmark_id: int,
    user_id: Annotated[int, Query(ge=1)],
    session_token: Annotated[
        str | None, Cookie(alias=DOCUMENT_SESSION_COOKIE)
    ] = None,
) -> dict[str, str]:
    _require_document_session(user_id, session_token)
    _require_user(user_id)
    if not any(
        int(bookmark["id"]) == bookmark_id
        for bookmark in get_user_bookmarks(user_id)
    ):
        raise HTTPException(status_code=404, detail="বুকমার্কটি পাওয়া যায়নি।")
    delete_bookmark(bookmark_id, user_id)
    return {"status": "success", "message": "বুকমার্ক মুছে ফেলা হয়েছে।"}
