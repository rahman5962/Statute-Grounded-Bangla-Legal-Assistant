"""Normalize Bangla, English, and Banglish legal queries."""

from __future__ import annotations

import json
import os
import re
import urllib.request
from collections import Counter


_TOKEN_MAP: dict[str, tuple[str, str, str]] = {}


def _add(domain: str, tokens: str, bangla: str, english: str) -> None:
    for token in tokens.split():
        _TOKEN_MAP[token.casefold()] = (bangla, english, domain)


_add("labour_law", "beton salary wages wage pay", "বেতন", "salary wages")
_add("labour_law", "mas month months mash", "মাস", "month months")
_add("labour_law", "bokeya due arrears unpaid", "বকেয়া", "unpaid arrears")
_add("labour_law", "chakri job employment", "চাকরি", "employment job")
_add("labour_law", "chakurijibi worker employee staff", "শ্রমিক কর্মচারী", "worker employee")
_add("labour_law", "malik employer boss company", "মালিক", "employer")
_add("labour_law", "chhatai chatai fired terminated terminate termination dismissal", "ছাঁটাই বরখাস্ত", "termination dismissal")
_add("labour_law", "ছাঁটাই বরখাস্ত", "ছাঁটাই বরখাস্ত", "termination dismissal")
_add("labour_law", "notice noticeperiod", "নোটিশ", "notice")
_add("labour_law", "mojuri mojuriha wagepay", "মজুরি", "wages")
_add("labour_law", "betonkat paycut deduction deduct", "বেতন কর্তন", "wage deduction")
_add("labour_law", "কর্তন", "মজুরি কর্তন", "wage deduction")
_add("labour_law", "late deri latecoming", "দেরি", "late")
_add("labour_law", "overtime otiriktohours extra", "অধিকাল অতিরিক্ত কাজ", "overtime extra hours")
_add("labour_law", "chhuti chuti leave holiday", "ছুটি", "leave holiday")
_add("labour_law", "utsob festival eid puja", "উৎসব ছুটি", "festival holiday")
_add("labour_law", "kormoghonta hours shift", "কর্মঘণ্টা", "working hours")
_add("labour_law", "factory karkhana karkhana", "কারখানা", "factory")
_add("labour_law", "agun fire agnikando", "আগুন অগ্নিকাণ্ড", "fire")
_add("labour_law", "nirapotta safety", "নিরাপত্তা", "safety")
_add("labour_law", "jontropati machinery machine", "যন্ত্রপাতি", "machinery")
_add("labour_law", "ovijog obhijog complaint grievance", "অভিযোগ", "complaint grievance")
_add("labour_law", "ovijogpoddhoti", "অভিযোগ পদ্ধতি", "complaint procedure")
_add("labour_law", "gratuity grati", "গ্র্যাচুইটি", "gratuity")
_add("labour_law", "overtimepay overtimewage", "অধিকাল মজুরি", "overtime wages")
_add("labour_law", "salaryslip payslip payslip", "বেতন স্লিপ", "salary slip")
_add("labour_law", "bonus bonus", "বোনাস", "bonus")
_add("labour_law", "maternity maternityleave", "মাতৃত্বকালীন ছুটি", "maternity leave")
_add("labour_law", "pension retirement", "অবসর", "retirement")
_add("labour_law", "compensation khotipuron", "ক্ষতিপূরণ", "compensation")
_add("labour_law", "dismissed dismissal", "বরখাস্ত", "dismissal")
_add("labour_law", "resign resignation podotag", "পদত্যাগ", "resignation")
_add("labour_law", "tradeunion union", "ট্রেড ইউনিয়ন", "trade union")
_add("labour_law", "strike dhormoghot", "ধর্মঘট", "strike")
_add("labour_law", "lockout lockout", "লকআউট", "lockout")
_add("labour_law", "wage wage", "মজুরি", "wages")
_add("labour_law", "kormochari", "কর্মচারী", "employee")
_add("labour_law", "chukti contract", "চুক্তি", "employment contract")
_add("labour_law", "shrom shromik", "শ্রম শ্রমিক", "labour worker")
_add("labour_law", "abedon application", "আবেদন", "application")
_add("labour_law", "mimangsha settlement", "নিষ্পত্তি", "settlement")
_add("labour_law", "factoryowner", "কারখানা মালিক", "factory owner")
_add("labour_law", "workplace kormosthol", "কর্মস্থল", "workplace")
_add("labour_law", "injured ahoto", "আহত", "injured")
_add("labour_law", "accident durghotona", "দুর্ঘটনা", "accident")
_add("labour_law", "payday", "বেতন দিবস", "payday")
_add("labour_law", "wageboard", "মজুরি বোর্ড", "wage board")
_add("labour_law", "overtimecalculation", "অধিকাল হিসাব", "overtime calculation")
_add("labour_law", "shasti disciplinary", "শাস্তি", "disciplinary")

_add("consumer_rights", "dokan dokane shop store", "দোকান", "shop store")
_add("consumer_rights", "dokandar seller shopkeeper", "দোকানদার বিক্রেতা", "shopkeeper seller")
_add("consumer_rights", "bhejal adulterated adulteration fake", "ভেজাল", "adulterated")
_add("consumer_rights", "ponno product goods item", "পণ্য", "product goods")
_add("consumer_rights", "dam price cost taka", "দাম মূল্য", "price")
_add("consumer_rights", "mrp", "গায়ে লেখা দাম", "printed price MRP")
_add("consumer_rights", "beshi extra overcharge overpricing", "অতিরিক্ত দাম", "overpricing overcharge")
_add("consumer_rights", "khabar food", "খাবার", "food")
_add("consumer_rights", "pacha rotten spoiled stale", "পচা বাসি", "rotten stale")
_add("consumer_rights", "meyad expiry expired", "মেয়াদোত্তীর্ণ", "expired")
_add("consumer_rights", "nokol counterfeit", "নকল", "counterfeit")
_add("consumer_rights", "ojon weight", "ওজন", "weight")
_add("consumer_rights", "kom low", "কম", "low")
_add("consumer_rights", "bhul wrong vul", "ভুল", "wrong")
_add("consumer_rights", "delivery delivered deliveryman", "ডেলিভারি", "delivery")
_add("consumer_rights", "refund takaferot", "টাকা ফেরত", "refund")
_add("consumer_rights", "warranty guarantee warenti", "ওয়ারেন্টি", "warranty")
_add("consumer_rights", "invoice bill receipt", "ইনভয়েস রসিদ", "invoice receipt")
_add("consumer_rights", "price-list pricelist", "মূল্যের তালিকা", "price list")
_add("consumer_rights", "dokaner shopkeeper", "দোকানদার", "shopkeeper")
_add("consumer_rights", "consumer customer buyer", "ভোক্তা ক্রেতা", "consumer")
_add("consumer_rights", "ovijog consumercomplaint", "অভিযোগ", "complaint")
_add("consumer_rights", "khotipuron damages", "ক্ষতিপূরণ", "damages")
_add("consumer_rights", "package packet packet", "প্যাকেট", "package")
_add("consumer_rights", "expirydate", "মেয়াদ", "expiry date")
_add("consumer_rights", "foodpoisoning", "খাদ্যে বিষক্রিয়া", "food poisoning")
_add("consumer_rights", "adulteration", "ভেজাল", "adulteration")
_add("consumer_rights", "fakecopy duplicate", "নকল", "counterfeit")
_add("consumer_rights", "quantity poriman", "পরিমাণ", "quantity")
_add("consumer_rights", "onlineorder ecommerce", "অনলাইন অর্ডার", "online order")
_add("consumer_rights", "misleading falseadvertisement", "মিথ্যা বিজ্ঞাপন", "misleading advertisement")
_add("consumer_rights", "warrantycard", "ওয়ারেন্টি কার্ড", "warranty card")
_add("consumer_rights", "pricehike", "দাম বৃদ্ধি", "price increase")
_add("consumer_rights", "khuchra retail", "খুচরা", "retail")
_add("consumer_rights", "pharmacy oshudh medicine", "ওষুধ", "medicine")
_add("consumer_rights", "productdefect", "পণ্যের ত্রুটি", "product defect")
_add("consumer_rights", "wrongitem", "ভুল পণ্য", "wrong item")
_add("consumer_rights", "notdelivered", "সরবরাহ করেনি", "not delivered")
_add("consumer_rights", "foodseller", "খাদ্য বিক্রেতা", "food seller")

_add("cyber_law", "hack hacked hacking", "হ্যাক", "hacking")
_add("cyber_law", "computer কম্পিউটার", "কম্পিউটার", "computer")
_add("cyber_law", "unauthorized unauthorizedaccess", "অননুমোদিত প্রবেশ", "unauthorized access")
_add("cyber_law", "access প্রবেশ", "প্রবেশ", "access")
_add("cyber_law", "blackmail ব্ল্যাকমেইল", "ব্ল্যাকমেইল", "blackmail")
_add("cyber_law", "threatening threat threaten humki", "হুমকি", "threatening")
_add("cyber_law", "online online internet", "অনলাইন", "online")
_add("cyber_law", "id account account", "আইডি অ্যাকাউন্ট", "account")
_add("cyber_law", "otp", "ওটিপি", "OTP")
_add("cyber_law", "bkash bKash", "বিকাশ", "bKash")
_add("cyber_law", "nagad nagod", "নগদ", "Nagad")
_add("cyber_law", "pin password passcode", "পিন", "PIN")
_add("cyber_law", "churi stolen theft", "চুরি", "theft")
_add("cyber_law", "taka money transaction", "টাকা লেনদেন", "money transaction")
_add("cyber_law", "gone harano missing", "হারানো", "missing")
_add("cyber_law", "screenshot স্ক্রিনশট", "স্ক্রিনশট", "screenshot")
_add("cyber_law", "evidence proman", "প্রমাণ", "evidence")
_add("cyber_law", "digital digital", "ডিজিটাল", "digital")
_add("cyber_law", "information data data", "তথ্য উপাত্ত", "digital information data")
_add("cyber_law", "preserve preservation rakkha", "সংরক্ষণ", "preservation")
_add("cyber_law", "investigation tadonto", "তদন্ত", "investigation")
_add("cyber_law", "cyber সাইবার", "সাইবার", "cyber")
_add("cyber_law", "fraud scam phishing", "প্রতারণা", "fraud")
_add("cyber_law", "fake website", "ভুয়া ওয়েবসাইট", "fake website")
_add("cyber_law", "social media facebook messenger", "সামাজিক মাধ্যম", "social media")
_add("cyber_law", "private personal ব্যক্তিগত", "ব্যক্তিগত", "personal")
_add("cyber_law", "photo image chobi", "ছবি", "image")
_add("cyber_law", "publish post", "প্রকাশ", "publish")
_add("cyber_law", "harassment bullying", "হয়রানি", "harassment")
_add("cyber_law", "accountpassword", "অ্যাকাউন্ট পাসওয়ার্ড", "account password")
_add("cyber_law", "transactionid", "লেনদেন নম্বর", "transaction ID")
_add("cyber_law", "fir gd thana police", "থানা", "police complaint")
_add("cyber_law", "blackmailing", "ব্ল্যাকমেইল", "blackmail")
_add("cyber_law", "digitalevidence", "ডিজিটাল প্রমাণ", "digital evidence")
_add("cyber_law", "data breach", "তথ্য ফাঁস", "data breach")
_add("cyber_law", "cybercrime", "সাইবার অপরাধ", "cybercrime")
_add("cyber_law", "financial wallet", "মোবাইল ব্যাংকিং", "mobile wallet")
_add("cyber_law", "stole steal", "চুরি", "stolen")

_PHRASES: tuple[tuple[str, str, str, str], ...] = (
    ("dey nai", "বেতন দেয়নি", "unpaid wages salary", "labour_law"),
    ("dichhe na", "বেতন দিচ্ছে না", "unpaid wages salary", "labour_law"),
    ("diche na", "বেতন দিচ্ছে না", "unpaid wages salary", "labour_law"),
    ("2 mas", "দুই মাস", "two months", "labour_law"),
    ("two months", "দুই মাস", "two months", "labour_law"),
    ("without notice", "নোটিশ ছাড়া", "termination without notice", "labour_law"),
    ("ছাঁটাই", "চাকরি থেকে ছাঁটাই", "termination dismissal", "labour_law"),
    ("pay for being late", "দেরির জন্য বেতন কর্তন", "wage deduction for lateness", "labour_law"),
    ("pay cut", "বেতন কর্তন", "wage deduction", "labour_law"),
    ("salary slip", "বেতন স্লিপ", "salary slip", "labour_law"),
    ("festival holiday", "উৎসব ছুটি", "festival holiday wages", "labour_law"),
    ("fire safety", "অগ্নি নিরাপত্তা", "factory fire safety", "labour_law"),
    ("building and machinery safety", "ভবন ও যন্ত্রপাতির নিরাপত্তা", "building machinery safety", "labour_law"),
    ("complaint procedure", "অভিযোগ পদ্ধতি", "worker complaint grievance procedure", "labour_law"),
    ("grievance", "অভিযোগ পদ্ধতি", "worker complaint grievance procedure", "labour_law"),
    ("mrp", "গায়ে লেখা দাম", "printed price overpricing MRP", "consumer_rights"),
    ("printed price", "গায়ে লেখা দাম", "printed price MRP overpricing", "consumer_rights"),
    ("গায়ে লেখা দাম", "গায়ে লেখা দাম", "printed price MRP overpricing", "consumer_rights"),
    ("গায়ে লেখা দাম", "গায়ে লেখা দাম", "printed price MRP overpricing", "consumer_rights"),
    ("price list", "মূল্যের তালিকা", "display price list", "consumer_rights"),
    ("rotten", "পচা বাসি", "rotten stale food", "consumer_rights"),
    ("stale", "বাসি", "stale food", "consumer_rights"),
    ("বাসি", "বাসি", "stale food", "consumer_rights"),
    ("wrong item", "ভুল পণ্য", "wrong product undelivered", "consumer_rights"),
    ("wrong product", "ভুল পণ্য", "wrong product undelivered", "consumer_rights"),
    ("ভুল জিনিস", "ভুল পণ্য", "wrong product undelivered", "consumer_rights"),
    ("refund", "টাকা ফেরত", "refund consumer complaint", "consumer_rights"),
    ("invoice", "রসিদ", "invoice receipt consumer", "consumer_rights"),
    ("overpriced", "অতিরিক্ত দাম", "overpricing printed price", "consumer_rights"),
    ("threatening me online", "অনলাইনে হুমকি", "cyber blackmail threatening", "cyber_law"),
    ("threatening online", "অনলাইনে হুমকি", "cyber blackmail threatening", "cyber_law"),
    ("stolen pin", "চুরি হওয়া পিন", "stolen PIN OTP unauthorized transaction", "cyber_law"),
    ("pin was stolen", "পিন চুরি", "stolen PIN OTP unauthorized transaction", "cyber_law"),
    ("money gone", "টাকা চুরি", "stolen money unauthorized transaction", "cyber_law"),
    ("unauthorized computer access", "কম্পিউটারে অননুমোদিত প্রবেশ", "unauthorized computer access", "cyber_law"),
    ("digital information preservation", "ডিজিটাল তথ্য সংরক্ষণ", "digital information preservation cyber investigation", "cyber_law"),
    ("digital evidence", "ডিজিটাল প্রমাণ", "digital evidence screenshot preservation", "cyber_law"),
    ("screenshot", "স্ক্রিনশট", "screenshot digital evidence", "cyber_law"),
    ("transaction id", "লেনদেন নম্বর", "transaction ID digital evidence", "cyber_law"),
    ("fir", "এফআইআর", "FIR cyber complaint", "cyber_law"),
    ("gd", "জিডি", "general diary cyber complaint", "cyber_law"),
)

_DOMAIN_NAMES = {"labour_law", "consumer_rights", "cyber_law"}
_WORD_RE = re.compile(r"[\u0980-\u09FF]+|[a-z][a-z0-9'-]*|\d+", re.IGNORECASE)


def _contains_phrase(text: str, phrase: str) -> bool:
    if re.search(r"[a-z0-9]", phrase):
        return re.search(
            rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])",
            text,
        ) is not None
    return phrase in text


def _llm_expansion(query: str) -> dict[str, object] | None:
    api_key = os.getenv("LLM_API_KEY")
    if not api_key or not query.strip():
        return None

    payload = {
        "model": "gpt-4o-mini",
        "messages": [
            {
                "role": "system",
                "content": (
                    "Normalize this Bangladesh legal search query. Return JSON with "
                    "domain (labour_law, consumer_rights, cyber_law, or null), "
                    "keywords_bn (short array), and keywords_en (short array). "
                    "Do not answer the legal question."
                ),
            },
            {"role": "user", "content": query[:1000]},
        ],
        "response_format": {"type": "json_object"},
        "max_tokens": 120,
        "temperature": 0,
    }
    try:
        request = urllib.request.Request(
            "https://api.openai.com/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            data = json.loads(response.read().decode("utf-8"))
        content = data["choices"][0]["message"]["content"]
        result = json.loads(content)
        if not isinstance(result, dict):
            return None
        return result
    except Exception:
        return None


def normalize_query(q: str, *, llm_query: str | None = None) -> dict[str, str | None]:
    """Return Bangla/English expansions and a detected supported legal domain."""
    query = str(q or "").strip()
    lowered = query.casefold()
    bangla_tokens: list[str] = []
    english_tokens: list[str] = []
    domain_counts: Counter[str] = Counter()
    for token in _WORD_RE.findall(lowered):
        mapped = _TOKEN_MAP.get(token)
        if mapped is None:
            continue
        bangla, english, domain = mapped
        bangla_tokens.extend(bangla.split())
        english_tokens.extend(english.split())
        if domain in _DOMAIN_NAMES:
            domain_counts[domain] += 1

    for marker, bangla, english, domain in _PHRASES:
        if _contains_phrase(lowered, marker):
            bangla_tokens.extend(bangla.split())
            english_tokens.extend(english.split())
            domain_counts[domain] += 2

    llm_result = _llm_expansion(llm_query if llm_query is not None else query)
    if llm_result:
        domain = llm_result.get("domain")
        if domain in _DOMAIN_NAMES:
            domain_counts[str(domain)] += 5
        for key, target in (("keywords_bn", bangla_tokens), ("keywords_en", english_tokens)):
            values = llm_result.get(key)
            if isinstance(values, list):
                target.extend(
                    str(value).strip()[:80]
                    for value in values[:8]
                    if isinstance(value, str) and value.strip()
                )

    domain_hint = domain_counts.most_common(1)[0][0] if domain_counts else None
    text_bn = " ".join(dict.fromkeys(bangla_tokens)).strip()
    text_en = " ".join(dict.fromkeys(english_tokens)).strip()
    return {"text_bn": text_bn, "text_en": text_en, "domain_hint": domain_hint}
