import time, warnings
from pathlib import Path
warnings.filterwarnings("ignore")
from fastapi.testclient import TestClient
import main

c = TestClient(main.app)
email, pw = "e2e_check@example.test", "test-password-123"
r = c.post("/api/register", json={"full_name": "E2E Check", "email": email,
                                  "password": pw, "confirm_password": pw})
print("register:", r.status_code, "(400 = already exists, ok)")
r = c.post("/api/login", json={"email": email, "password": pw})
assert r.status_code == 200, r.text
uid = int(r.json()["user"]["id"])

base = Path.home() / "Desktop/my-pdfs"
cases = [
    ("grievance_form_labour_law_filled.pdf", "labour_law"),
    ("grievance_form_online_fraud_filled.pdf", "cyber_law"),
    ("ecommerce_consumer_complaint_en.pdf", "consumer_rights"),
    ("worker_dues_invoice_labour_act.pdf", "labour_law"),
    ("unrelated_recipe.pdf", "NONE"),
    ("unrelated_cricket_report.pdf", "NONE"),
]
for name, expect in cases:
    conv = "e2e-%s-%d" % (name[:10], int(time.time()))
    up = c.post("/api/documents/upload",
                data={"user_id": uid, "conversation_id": conv},
                files={"file": (name, (base / name).read_bytes(), "application/pdf")})
    print("\n===", name, "| expect:", expect, "| upload:", up.status_code)
    if up.status_code != 200:
        print("  upload error:", up.text[:200]); continue
    doc_id = up.json()["document"]["document_id"]
    an = c.post("/api/documents/analyze-case", json={
        "query": "এই PDF-এ কী ঘটেছে, প্রাসঙ্গিক আইন কী বলে, আর আমার করণীয় কী?",
        "domain": "all", "user_id": uid,
        "conversation_id": conv, "document_ids": [doc_id]})
    if an.status_code != 200:
        print("  analyze error:", an.status_code, an.text[:200]); continue
    res = an.json()
    print("  heading:", res.get("heading"), "| domain:", res.get("detected_domain_bn"))
    for s in (res.get("statute_citations") or [])[:3]:
        print("   -", s.get("domain"), "sec", s.get("section_number"), s.get("section_title", "")[:45])
    print("  domains in answer:", sorted((res.get("applicable_statutes_by_domain") or {}).keys()))
