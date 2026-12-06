import io, re, time, textwrap, warnings
from pathlib import Path
warnings.filterwarnings("ignore")
from fpdf import FPDF
from PIL import Image, ImageDraw, ImageFont, ImageFilter
from fastapi.testclient import TestClient
import main

OUT = Path("e2e_pdfs"); OUT.mkdir(exist_ok=True)

def text_pdf(name, text):
    pdf = FPDF(); pdf.add_page(); pdf.set_font("Helvetica", size=12)
    pdf.multi_cell(0, 8, text); pdf.output(str(OUT / name))

def scanned_pdf(name, text):
    img = Image.new("L", (1240, 1754), 255)
    d = ImageDraw.Draw(img)
    font = None
    for p in ("/System/Library/Fonts/Supplemental/Arial.ttf",
              "/System/Library/Fonts/Helvetica.ttc"):
        try: font = ImageFont.truetype(p, 30); break
        except Exception: pass
    font = font or ImageFont.load_default()
    y = 120
    for line in textwrap.wrap(text, 62):
        d.text((90, y), line, fill=0, font=font); y += 46
    img = img.rotate(1.5, fillcolor=255).filter(ImageFilter.GaussianBlur(0.9))
    img.save(str(OUT / name), "PDF", resolution=150)

text_pdf("new_labour_maternity.pdf",
 "Maternity leave complaint. I work as a sewing operator at Rupa Garments Ltd. "
 "I informed my employer of my pregnancy and applied for sixteen weeks maternity leave "
 "under the Bangladesh Labour Act 2006. The employer refused the leave, did not pay any "
 "maternity benefit, and terminated my employment without notice. My monthly wage is "
 "BDT 12,000 and I have worked there for four years. The factory has more than 500 workers. " * 2)
text_pdf("new_consumer_expired_medicine.pdf",
 "Consumer complaint. On 3 November 2026 I bought a bottle of cough syrup from Green Life "
 "Pharmacy for BDT 180. The expiry date printed on the bottle was March 2026, so the medicine "
 "was already expired when the shopkeeper sold it to me. My child became sick after taking it. "
 "The seller refused to give a refund and denied selling it. I have the receipt and photos "
 "of the bottle. I want to complain under consumer rights protection law. " * 2)
text_pdf("new_cyber_blackmail.pdf",
 "Online blackmail report. An unknown person hacked my Facebook account and stole my private "
 "photos. He now threatens on Messenger to publish them unless I pay BDT 50,000 through bKash. "
 "He also created a fake profile using my name and photo and sends abusive messages to my "
 "relatives. I have screenshots of the threats with date and time, and the profile URL. "
 "I want to file a cyber crime complaint with the cyber security authority. " * 2)
text_pdf("new_unrelated_land_dispute.pdf",
 "Land dispute notice. The sale deed for plot 45, mouza Savar, was registered in 2015. "
 "The mutation of khatian and payment of land development tax are pending. My neighbour "
 "claims the boundary wall is on his land and the tenant refuses to vacate the house despite "
 "the eviction notice. Please prepare a partition suit before the civil court and obtain "
 "a survey map from the settlement office. " * 2)
scanned_pdf("new_scanned_labour.pdf",
 "Statement of unpaid wages. My employer Delta Apparels Ltd has not paid my wages for three "
 "months. Overtime allowance and festival bonus are also due. I was dismissed without notice "
 "and the employer refuses to pay gratuity and final settlement under the Bangladesh Labour "
 "Act 2006. I worked as a machine operator for six years. I request payment of all dues.")

base = Path.home() / "Desktop/my-pdfs"
cases = [
 (base/"grievance_form_labour_law_filled.pdf", "labour_law"),
 (base/"grievance_form_online_fraud_filled.pdf", "cyber_law"),
 (base/"ecommerce_consumer_complaint_en.pdf", "consumer_rights"),
 (base/"worker_dues_invoice_labour_act.pdf", "labour_law"),
 (OUT/"new_labour_maternity.pdf", "labour_law"),
 (OUT/"new_consumer_expired_medicine.pdf", "consumer_rights"),
 (OUT/"new_cyber_blackmail.pdf", "cyber_law"),
 (OUT/"new_scanned_labour.pdf", "labour_law"),
 (OUT/"new_unrelated_land_dispute.pdf", "NONE"),
 (base/"unrelated_recipe.pdf", "NONE"),
 (base/"unrelated_cricket_report.pdf", "NONE"),
]

c = TestClient(main.app)
email, pw = "e2e_check@example.test", "test-password-123"
c.post("/api/register", json={"full_name": "E2E Check", "email": email,
                              "password": pw, "confirm_password": pw})
r = c.post("/api/login", json={"email": email, "password": pw})
assert r.status_code == 200, r.text
uid = int(r.json()["user"]["id"])

QUERIES = ["এই PDF-এ কী ঘটেছে, প্রাসঙ্গিক আইন কী বলে, আর আমার করণীয় কী?"]
summary = []
for path, expect in cases:
    conv = "e2e-%s-%d" % (re.sub(r"\W", "", path.stem)[:12], int(time.time() * 1000))
    up = c.post("/api/documents/upload", data={"user_id": uid, "conversation_id": conv},
                files={"file": (path.name, path.read_bytes(), "application/pdf")})
    print("\n===", path.name, "| expect:", expect, "| upload:", up.status_code)
    if up.status_code != 200:
        print("  upload error:", up.text[:160])
        summary.append((path.name, expect, "-", "UPLOAD-REJECT" if expect == "NONE" else "FAIL"))
        continue
    doc_id = up.json()["document"]["document_id"]
    an = c.post("/api/documents/analyze-case", json={
        "query": QUERIES[0], "domain": "all", "user_id": uid,
        "conversation_id": conv, "document_ids": [doc_id]})
    if an.status_code != 200:
        print("  analyze error:", an.status_code, an.text[:160])
        summary.append((path.name, expect, "-", "FAIL")); continue
    res = an.json()
    cites = res.get("statute_citations") or []
    top = cites[0]["domain"] if cites else "NONE"
    doms = sorted({x["domain"] for x in cites})
    print("  heading:", res.get("heading"), "| top:", top, "| domains:", doms)
    for s in cites[:4]:
        print("   -", s["domain"], "sec", s["section_number"], (s.get("section_title") or "")[:45])
    print("  step plan items:", len(res.get("step_by_step_plan") or []),
          "| required docs:", len(res.get("required_documents") or []))
    if top != expect: verdict = "FAIL"
    elif len(doms) > 1: verdict = "WARN(extra domain)"
    else: verdict = "PASS"
    summary.append((path.name, expect, top, verdict))

print("\n\n########## SUMMARY ##########")
for n, e, t, v in summary:
    print("%-42s expect=%-16s got=%-16s %s" % (n, e, t, v))
