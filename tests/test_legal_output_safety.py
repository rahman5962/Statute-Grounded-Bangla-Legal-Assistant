from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

import main  # noqa: E402
from case_advisor import build_case_action_plan, summarize_source  # noqa: E402


def statute(section_number: str, title: str, content: str) -> dict[str, Any]:
    return {
        "section_number": section_number,
        "section_title": title,
        "content": content,
        "domain": "labour_law",
    }


def test_english_question_set_matches_supported_domains_and_topics() -> None:
    dataset = json.loads(
        (ROOT / "tests" / "data" / "english_legal_question_test_set.json").read_text(
            encoding="utf-8"
        )
    )

    assert len(dataset["questions"]) == 60
    failures = []
    for case in dataset["questions"]:
        decision = main.inspect_domain_text(case["query"])
        if not decision.allowed or case["domain"] not in decision.domains:
            failures.append(
                f"{case['id']}: domain {decision.domains!r}, expected {case['domain']}"
            )
        matched_topics = {
            name
            for name, _ in main._matched_topic_rules(case["query"])
        }
        if case["topic"] not in matched_topics:
            failures.append(
                f"{case['id']}: topics {sorted(matched_topics)!r}, "
                f"expected {case['topic']}"
            )
    assert not failures, "\n".join(failures)


def test_english_specific_topics_prioritize_their_statutory_sections() -> None:
    seizure_query = (
        "Can the police seize mobile phones or computers during a cybercrime investigation?"
    )
    seizure_topics = {
        name for name, _ in main._matched_topic_rules(seizure_query, {"cyber_law"})
    }
    assert "cyber_search_seizure" in seizure_topics
    assert "cyber_investigation" not in seizure_topics

    joint_query = "Can a joint investigation team be formed to investigate cybercrimes?"
    joint_selected = main._select_relevant_statutes(
        joint_query,
        [
            {
                **statute("৩১", "তদন্ত, ইত্যাদি", "যৌথ তদন্ত দল গঠন"),
                "domain": "cyber_law",
            },
            {
                **statute("৩২", "তদন্তের সময়সীমা, ইত্যাদি", "তদন্তের সময়সীমা"),
                "domain": "cyber_law",
            },
            {
                **statute("৩৩", "তদন্তকারী অফিসারের ক্ষমতা", "তদন্ত"),
                "domain": "cyber_law",
            },
            {
                **statute("৩৮", "তদন্তে সহায়তা", "তদন্তে সহায়তা"),
                "domain": "cyber_law",
            },
        ],
    )
    assert {item["section_number"] for item in joint_selected} == {"৩১", "৩২", "৩৩"}

    forensics_selected = main._select_relevant_statutes(
        "What is the role of a digital forensic laboratory?",
        [
            {
                **statute("১০", "ডিজিটাল ফরেনসিক ল্যাব", "ডিজিটাল ফরেনসিক ল্যাব প্রতিষ্ঠা"),
                "domain": "cyber_law",
            },
            {
                **statute("১১", "ডিজিটাল ফরেনসিক ল্যাবের মান নিয়ন্ত্রণ", "ল্যাবের মান নিয়ন্ত্রণ"),
                "domain": "cyber_law",
            },
            {
                **statute("৩৫১", "বিধি প্রণয়নের ক্ষমতা", "শ্রম বিধি"),
                "domain": "labour_law",
            },
        ],
    )
    assert {item["section_number"] for item in forensics_selected} == {"১০", "১১"}

    hacking_results = [
        {
            **statute("১৮", "কম্পিউটার, ডিজিটাল ডিভাইস, কম্পিউটার সিস্টেমে বে-আইনি প্রবেশ",
                      "অনুমতি ছাড়া প্রবেশ"),
            "domain": "cyber_law",
        },
        {
            **statute("৩৫", "বে-আইনি প্রবেশ বা অনুপ্রবেশ বা হ্যাকিং",
                      "তল্লাশি ও জব্দ"),
            "domain": "cyber_law",
        },
    ]
    hacking_selected = main._select_relevant_statutes(
        "Someone accessed my computer without permission. Which legal section applies?",
        hacking_results,
    )
    assert [item["section_number"] for item in hacking_selected] == ["১৮"]

    consumer_results = [
        {
            **statute("৬০", "অভিযোগ", "কারণ উদ্ভবের ৩০ দিনের মধ্যে অভিযোগ করতে হবে"),
            "domain": "consumer_rights",
        },
        {
            **statute("৬১", "তামাদি", "অভিযোগ দায়েরের পর ৯০ দিনের সময়সীমা"),
            "domain": "consumer_rights",
        },
    ]
    consumer_selected = main._select_relevant_statutes(
        "What is the time limit for filing a consumer rights complaint?",
        consumer_results,
    )
    assert {item["section_number"] for item in consumer_selected} == {"৬০", "৬১"}


def test_overtime_search_excludes_accident_and_audit_sections() -> None:
    results = [
        statute("১৬৯", "মারাত্মক দুর্ঘটনার ক্ষেত্রে শ্রম আদালতের ক্ষমতা", "দুর্ঘটনার ক্ষতিপূরণ"),
        statute("১০৮", "অধিকাল কর্মের জন্য অতিরিক্ত ভাতা", "অধিকাল কাজের জন্য দ্বিগুণ হারে ভাতা"),
        statute("৩২১", "হিসাব ও নিরীক্ষা", "বোর্ডের হিসাব নিরীক্ষা"),
    ]

    selected = main._select_relevant_statutes(
        "শ্রম আইন অনুযায়ী অতিরিক্ত কাজের ওভারটাইম ভাতা কীভাবে হিসাব হবে?",
        results,
    )

    assert [item["section_number"] for item in selected] == ["১০৮"]


def test_wage_withholding_selects_wage_claim_not_injury_compensation() -> None:
    results = [
        statute("১৫৫", "ক্ষতিপূরণ বন্টন", "মৃত শ্রমিকের জখমজনিত ক্ষতিপূরণ"),
        statute(
            "১৩২",
            "মজুরী হইতে কর্তন বা মজুরী বিলম্বে পরিশোধের কারণে উত্থিত দাবী",
            "অনাদায়ী বা বিলম্বিত মজুরি আদায়ের জন্য শ্রম আদালতে দরখাস্ত",
        ),
        statute("১৪৭", "শ্রম আদালতে দরখাস্ত", "দুর্ঘটনাজনিত ক্ষতিপূরণের দরখাস্ত"),
        statute("২১৩", "শ্রম আদালতে দরখাস্ত", "শ্রমিক সংগঠন সংক্রান্ত দরখাস্ত"),
    ]

    selected = main._select_relevant_statutes(
        "শ্রমিকের বেতন আটকে রাখলে কীভাবে আইনি প্রতিকার পাওয়া যাবে?",
        results,
    )

    assert [item["section_number"] for item in selected] == ["১৩২"]


def test_english_unpaid_salary_pdf_fact_selects_wage_claim_section() -> None:
    results = [
        statute(
            "১৩২",
            "মজুরী হইতে কর্তন বা মজুরী বিলম্বে পরিশোধের কারণে উত্থিত দাবী",
            "অনাদায়ী বা বিলম্বিত মজুরি আদায়ের জন্য শ্রম আদালতে দরখাস্ত",
        ),
        statute("১৫৫", "ক্ষতিপূরণ বন্টন", "মৃত শ্রমিকের জখমজনিত ক্ষতিপূরণ"),
    ]

    selected = main._select_relevant_statutes(
        "এই PDF-এ কী ঘটেছে, প্রাসঙ্গিক আইন কী বলে? "
        "The October salary had not been paid and the employee asked payroll.",
        results,
    )

    assert [item["section_number"] for item in selected] == ["১৩২"]


def test_english_unpaid_salary_question_retrieves_wage_claim_section(
    monkeypatch,
) -> None:
    relevant = {
        **statute(
            "১৩২",
            "মজুরী হইতে কর্তন বা মজুরী বিলম্বে পরিশোধের কারণে উত্থিত দাবী",
            "অনাদায়ী বা বিলম্বিত মজুরি আদায়ের জন্য শ্রম আদালতে দরখাস্ত",
        ),
        "domain_bn": "বাংলাদেশ শ্রম আইন, ২০০৬",
        "act_name": "বাংলাদেশ শ্রম আইন, ২০০৬",
        "legal_status": "Active",
        "confidence": 80,
    }

    class LabourCollection:
        def count(self) -> int:
            return 1

        def query(self, **kwargs):
            assert kwargs["query_texts"] == [
                f"query: {main.TOPIC_RETRIEVAL_QUERIES['unpaid_wages']}"
            ]
            return {
                "documents": [[relevant["content"]]],
                "metadatas": [[relevant]],
                "distances": [[0.2]],
            }

    monkeypatch.setattr(main, "get_vector_collection", LabourCollection)
    result = main._run_search(
        main.SearchRequest(
            query="My employer has not paid my salary. What legal remedy do I have?",
            domain="all",
        ),
        log_success=False,
    )

    assert result["status"] == "success"
    assert result["results"][0]["section_number"] == "১৩২"


def test_specific_online_fraud_signal_beats_incidental_employment_details() -> None:
    decision = main.inspect_domain_text(
        "একজন কর্মচারী চাকরিজীবী হিসেবে অনলাইন প্রতারণার অভিযোগ করেছেন।"
    )

    assert decision.domain == "cyber_law"
    assert set(decision.domains) == {"cyber_law", "labour_law"}


def test_search_routes_a_clear_domain_mismatch_to_the_matching_law(monkeypatch) -> None:
    relevant = {
        **statute(
            "১৩৮",
            "নিম্নতম মজুরী বোর্ড প্রতিষ্ঠা",
            "নিম্নতম মজুরী বোর্ড প্রতিষ্ঠা ও শ্রমিকের ন্যূনতম মজুরি নির্ধারণ",
        ),
        "domain": "labour_law",
        "act_name": "বাংলাদেশ শ্রম আইন, ২০০৬",
    }

    class LabourCollection:
        def count(self) -> int:
            return 1

        def query(self, **kwargs):
            assert kwargs["where"] == {"domain": "labour_law"}
            return {
                "documents": [[relevant["content"]]],
                "metadatas": [[relevant]],
                "distances": [[0.2]],
            }

    monkeypatch.setattr(main, "get_vector_collection", LabourCollection)
    result = main._run_search(
        main.SearchRequest(
            query="শ্রমিকের ন্যূনতম মজুরি কে নির্ধারণ করে?",
            domain="cyber_law",
        ),
        log_success=False,
    )

    assert result["status"] == "success"
    assert result["domain_routed_from"] == "cyber_law"
    assert result["domain_routed_to"] == "labour_law"
    assert result["results"][0]["section_number"] == "১৩৮"


def test_consumer_remedy_query_adds_only_its_related_procedure_section() -> None:
    results = [
        {
            **statute(
                "৫১",
                "মেয়াদ উত্তীর্ণ কোন পণ্য বা ঔষধ বিক্রয় করিবার দণ্ড",
                "মেয়াদোত্তীর্ণ পণ্য বিক্রয়",
            ),
            "domain": "consumer_rights",
        },
        {
            **statute("৬৬", "দেওয়ানী প্রতিকার", "দেওয়ানী প্রতিকারের বিধান"),
            "domain": "consumer_rights",
        },
        {
            **statute("৪০", "অধিক মূল্যে বিক্রয় করিবার দণ্ড", "পণ্যের মূল্য"),
            "domain": "consumer_rights",
        },
    ]

    selected = main._select_relevant_statutes(
        "মেয়াদোত্তীর্ণ পণ্য বিক্রি করলে কী প্রতিকার পাওয়া যায়?",
        results,
    )

    assert [item["section_number"] for item in selected] == ["৫১", "৬৬"]


def test_plain_language_underweight_query_selects_weight_penalty_section() -> None:
    results = [
        {
            **statute(
                "২৭",
                "দোকান সাময়িকভাবে বন্ধের নির্দেশ",
                "ভোক্তা অধিকার বিরোধী কার্য",
            ),
            "domain": "consumer_rights",
        },
        {
            **statute(
                "৪৬",
                "ওজনে কারচুপির দণ্ড",
                "প্রতিশ্রুত ওজন অপেক্ষা কম পণ্য সরবরাহ",
            ),
            "domain": "consumer_rights",
        },
        {
            **statute(
                "৪৭",
                "বাটখারা বা ওজন পরিমাপক যন্ত্রে কারচুপির দণ্ড",
                "ওজন পরিমাপের যন্ত্রে কারচুপি",
            ),
            "domain": "consumer_rights",
        },
        {
            **statute(
                "৭৬",
                "অভিযোগ এবং জরিমানার টাকায় অভিযোগকারীর অংশ",
                "অভিযোগ দায়ের",
            ),
            "domain": "consumer_rights",
        },
        {
            **statute("৬৬", "দেওয়ানী প্রতিকার", "দেওয়ানী প্রতিকারের বিধান"),
            "domain": "consumer_rights",
        },
    ]

    selected = main._select_relevant_statutes(
        "একটি দোকান ১ কেজি পণ্যের দাম নিয়েছে, কিন্তু মেপে ৯০০ গ্রাম দিয়েছে। "
        "ভোক্তা অধিকার সংরক্ষণ আইন অনুযায়ী কী ধরনের অধিকার লঙ্ঘন হতে পারে? "
        "করণীয় এবং কী প্রমাণ রাখা উচিত বলুন।",
        results,
    )

    assert [item["section_number"] for item in selected] == ["৪৬", "৬৬"]


def test_cyber_query_selects_fraud_and_hacking_not_blackmail() -> None:
    results = [
        {
            **statute(
                "১৮",
                "কম্পিউটার, ডিজিটাল ডিভাইস, কম্পিউটার সিস্টেমে বে-আইনি প্রবেশ",
                "কম্পিউটার বা ডিজিটাল ডিভাইসে অননুমোদিত প্রবেশ",
            ),
            "domain": "cyber_law",
        },
        {
            **statute("৩৪", "পরোয়ানার মাধ্যমে তল্লাশি ও জব্দ", "কম্পিউটারে বেআইনি প্রবেশ ও হ্যাকিং"),
            "domain": "cyber_law",
        },
        {
            **statute(
                "৩৫",
                "বেআইনি প্রবেশ বা অনুপ্রবেশ বা হ্যাকিং এর ক্ষেত্রে পরোয়ানা ব্যতিরেকে তল্লাশি, জব্দ ও গ্রেফতার",
                "বেআইনি প্রবেশ বা হ্যাকিংয়ের ক্ষেত্রে তল্লাশি ও জব্দ",
            ),
            "domain": "cyber_law",
        },
        {
            **statute(
                "১৭",
                "গুরুত্বপূর্ণ তথ্য পরিকাঠামোতে বে-আইনি প্রবেশ বা হ্যাকিং, ইত্যাদির দণ্ড",
                "গুরুত্বপূর্ণ তথ্য পরিকাঠামোতে অননুমোদিত প্রবেশ",
            ),
            "domain": "cyber_law",
        },
        {
            **statute("২৫", "ব্ল্যাকমেইলিং ও যৌন হয়রানি", "ব্ল্যাকমেইলিং বা যৌন হয়রানি"),
            "domain": "cyber_law",
        },
        {
            **statute("৪০", "মামলা দায়ের ও অপরাধ বিচারার্থ গ্রহণ", "অভিযোগ গ্রহণ ও তদন্তের পদ্ধতি"),
            "domain": "cyber_law",
        },
        {
            **statute("২২", "সাইবার স্পেসে প্রতারণার অপরাধ ও দণ্ড", "সাইবার স্পেসে প্রতারণার অপরাধ"),
            "domain": "cyber_law",
        },
    ]

    selected = main._select_relevant_statutes(
        "অনলাইনে প্রতারণা ও আইডি হ্যাক হলে কী করণীয়?",
        results,
    )

    assert {item["section_number"] for item in selected} == {"১৮", "২২", "৪০"}
    assert main._select_relevant_statutes(
        "গুরুত্বপূর্ণ তথ্য পরিকাঠামোতে হ্যাকিং",
        [results[3]],
    ) == [results[3]]


def test_search_abstains_when_one_requested_cyber_issue_has_no_matching_section() -> None:
    results = [
        {
            **statute("৩৪", "তল্লাশি ও জব্দ", "কম্পিউটারে বেআইনি প্রবেশ ও হ্যাকিং"),
            "domain": "cyber_law",
        }
    ]

    assert not main._select_relevant_statutes(
        "অনলাইন প্রতারণা ও আইডি হ্যাক হলে কী করণীয়?",
        results,
    )


def test_cyber_topic_matching_ignores_unrelated_body_mentions() -> None:
    results = [
        {
            **statute("২৩", "সাইবার সন্ত্রাসী কার্য সংঘটনের অপরাধ ও দণ্ড", "সন্ত্রাসী উদ্দেশ্যের শর্তে পরিচয় গোপন করে প্রতারণা"),
            "domain": "cyber_law",
        }
    ]

    assert not main._select_relevant_statutes("সাইবার স্পেসে প্রতারণা", results)


def test_chunk_parser_does_not_attach_next_heading_to_previous_section() -> None:
    parse_lines_to_chunks = runpy.run_path(
        str(ROOT / "backend/scripts/01_scrape_new_domains.py")
    )["parse_lines_to_chunks"]
    long_heading = (
        "বেআইনি প্রবেশ বা অনুপ্রবেশ বা হ্যাকিং এর ক্ষেত্রে "
        "পরোয়ানা ব্যতিরেকে তল্লাশি, জব্দ ও গ্রেফতার"
    )
    assert len(long_heading) > 90
    chunks = parse_lines_to_chunks(
        [
            "প্রথম ধারার শিরোনাম",
            "১। প্রথম ধারার মূল বিধান",
            long_heading,
            long_heading,
            "২। দ্বিতীয় ধারার মূল বিধান",
        ],
        "cyber_law",
        "সাইবার আইন",
        "পরীক্ষামূলক আইন",
    )

    assert chunks[0]["section_title"] == "প্রথম ধারার শিরোনাম"
    assert long_heading not in chunks[0]["content"]
    assert chunks[1]["section_title"] == long_heading


def test_simple_calculation_question_does_not_get_a_generic_case_plan() -> None:
    assert not main._requests_action_plan(
        "শ্রম আইন অনুযায়ী ওভারটাইম ভাতা কীভাবে হিসাব হবে?"
    )
    assert main._requests_action_plan(
        "অনলাইনে প্রতারণা ও আইডি হ্যাক হলে কী করণীয়?"
    )


def test_case_plan_does_not_infer_forum_deadline_or_irrelevant_documents() -> None:
    analysis = build_case_action_plan(
        "ওভারটাইম ভাতা কীভাবে হিসাব হবে?",
        [
            {
                **statute(
                    "১০৮",
                    "অধিকাল কর্মের জন্য অতিরিক্ত ভাতা",
                    "অধিকাল কাজের জন্য দ্বিগুণ হারে ভাতা।",
                ),
                "domain": "labour_law",
                "domain_bn": "বাংলাদেশ শ্রম আইন, ২০০৬",
                "act_name": "বাংলাদেশ শ্রম আইন, ২০০৬",
            }
        ],
    )

    assert analysis["case_type_bn"] == "কর্মঘণ্টা/ছুটি/অধিকাল-সংক্রান্ত"
    assert "চাকরিচ্যুতির নোটিশ" not in " ".join(analysis["required_documents"])
    assert not analysis["step_by_step_plan"][2]["statute_ref"]
    assert not analysis["step_by_step_plan"][3]["statute_ref"]
    assert "নিশ্চিত" in analysis["step_by_step_plan"][3]["description"]


def test_wage_claim_plan_identifies_labour_law_subject_and_statutory_process() -> None:
    analysis = build_case_action_plan(
        "শ্রমিকের বেতন আটকে রাখলে কীভাবে আইনি প্রতিকার পাওয়া যাবে?",
        [
            {
                **statute(
                    "১৩২",
                    "মজুরী হইতে কর্তন বা মজুরী বিলম্বে পরিশোধের কারণে উত্থিত দাবী",
                    "মজুরি না দেওয়া বা বিলম্বের জন্য শ্রম আদালতে দরখাস্ত করা যায়। "
                    "দরখাস্ত বারো মাসের মধ্যে করতে হয়; যথেষ্ট কারণ থাকলে পরে গ্রহণ হতে পারে। "
                    "আদালত শুনানি শেষে পাওনা দিতে এবং কিছু ক্ষেত্রে ২৫ শতাংশ ক্ষতিপূরণ দিতে পারে।",
                ),
                "domain": "labour_law",
                "domain_bn": "বাংলাদেশ শ্রম আইন",
                "act_name": "বাংলাদেশ শ্রম আইন, ২০০৬",
            }
        ],
    )

    assert "বকেয়া/বিলম্বিত মজুরি" in analysis["legal_search_subject_bn"]
    assert analysis["case_type_bn"] == "মজুরি/বকেয়া পাওনা-সংক্রান্ত"
    assert "শ্রম আদালত" in analysis["step_by_step_plan"][1]["description"]
    assert "১২ মাস" in analysis["step_by_step_plan"][2]["description"]
    assert "২৫%" in analysis["step_by_step_plan"][3]["description"]


def test_case_analysis_classifies_primary_retrieved_sections() -> None:
    cases = [
        (
            "labour_law",
            "১৩২",
            "মজুরী হইতে কর্তন বা মজুরী বিলম্বে পরিশোধের কারণে উত্থিত দাবী",
            "মজুরি/বকেয়া পাওনা-সংক্রান্ত",
        ),
        (
            "labour_law",
            "১১৭",
            "মজুরীসহ বাৎসরিক ছুটি",
            "কর্মঘণ্টা/ছুটি/অধিকাল-সংক্রান্ত",
        ),
        (
            "consumer_rights",
            "৫১",
            "মেয়াদ উত্তীর্ণ কোন পণ্য বা ঔষধ বিক্রয় করিবার দণ্ড",
            "ফৌজদারি অপরাধ/দণ্ডসংক্রান্ত",
        ),
        (
            "consumer_rights",
            "৬২",
            "পণ্যের ত্রুটি পরীক্ষা",
            "ভোক্তা দেওয়ানি প্রতিকার/ক্ষতিপূরণ-সংক্রান্ত",
        ),
        (
            "consumer_rights",
            "৭৬",
            "অভিযোগ এবং জরিমানার টাকায় অভিযোগকারীর অংশ",
            "ভোক্তা অভিযোগ/জরিমানা বণ্টন-সংক্রান্ত",
        ),
        (
            "cyber_law",
            "২২",
            "সাইবার স্পেসে প্রতারণার অপরাধ ও দণ্ড",
            "ফৌজদারি অপরাধ/দণ্ডসংক্রান্ত",
        ),
        (
            "cyber_law",
            "৩৪",
            "পরোয়ানার মাধ্যমে তল্লাশি ও জব্দ",
            "সাইবার তদন্ত/তল্লাশি/জব্দ-সংক্রান্ত",
        ),
        (
            "cyber_law",
            "৪১",
            "অপরাধের বিচার ও আপিল",
            "সাইবার অভিযোগ/বিচার/আপিল-প্রক্রিয়াসংক্রান্ত",
        ),
        (
            "cyber_law",
            "১০",
            "ডিজিটাল ফরেনসিক ল্যাব",
            "ডিজিটাল ফরেনসিক-সংক্রান্ত",
        ),
    ]

    for domain, section, title, expected in cases:
        result = main.classify_case_type(
            [{**statute(section, title, title), "domain": domain}]
        )
        assert result == expected


def test_case_analysis_uses_primary_cyber_section_for_category() -> None:
    cases = [
        (
            "৪১",
            "অপরাধের বিচার ও আপিল",
            "২২",
            "সাইবার অভিযোগ/বিচার/আপিল-প্রক্রিয়াসংক্রান্ত",
        ),
        (
            "৩৬",
            "ডিজিটাল প্রমাণ",
            "১৮",
            "ডিজিটাল প্রমাণ/তথ্য সংরক্ষণ-সংক্রান্ত",
        ),
        (
            "৩৫",
            "তল্লাশি ও জব্দ",
            "১৮",
            "সাইবার তদন্ত/তল্লাশি/জব্দ-সংক্রান্ত",
        ),
    ]

    for primary, primary_title, secondary, expected in cases:
        result = main.classify_case_type(
            [
                {
                    **statute(primary, primary_title, primary_title),
                    "domain": "cyber_law",
                },
                {
                    **statute(secondary, "অপরাধ ও দণ্ড", "অপরাধ ও দণ্ড"),
                    "domain": "cyber_law",
                },
            ]
        )

        assert result == expected


def test_plain_search_response_always_includes_case_analysis(monkeypatch) -> None:
    result_statute = {
        **statute("১৩৮", "নিম্নতম মজুরী বোর্ড প্রতিষ্ঠা", "মজুরি বোর্ড"),
        "domain": "labour_law",
        "domain_bn": "শ্রম আইন",
        "act_name": "বাংলাদেশ শ্রম আইন, ২০০৬",
        "confidence": 80.0,
    }
    monkeypatch.setattr(
        main,
        "_run_search",
        lambda request, log_success=False: {
            "status": "success",
            "results": [result_statute],
        },
    )

    response = main.api_search(
        main.SearchRequest(
            query="শ্রমিকের ন্যূনতম মজুরি কে নির্ধারণ করে?",
            domain="labour_law",
        )
    )

    assert response["case_type_bn"] == "ন্যূনতম মজুরি-সংক্রান্ত"
    assert "step_by_step_plan" not in response


def test_pdf_summary_omits_pages_without_query_evidence() -> None:
    assert summarize_source(
        [{"page_number": 1, "text": "অন্য একটি বিষয়ে সাধারণ আলোচনা"}],
        "ওভারটাইম ভাতা",
    ) == []


def test_plain_bangla_unpaid_wage_query_selects_wage_claim_and_action_plan() -> None:
    wage_claim = {
        **statute(
            "১৩২",
            "মজুরী হইতে কর্তন বা মজুরী বিলম্বে পরিশোধের কারণে উত্থিত দাবী",
            "বিলম্বিত মজুরি আদায়ের আবেদন",
        ),
    }
    unrelated = statute("১৫১", "ক্ষতিপূরণ পরিমাণ", "দুর্ঘটনায় ক্ষতিপূরণ")
    query = "আমার মালিক গত দুই মাস ধরে বেতন দিচ্ছে না। আমি কী করতে পারি?"

    assert main._select_relevant_statutes(query, [wage_claim, unrelated]) == [wage_claim]
    assert main._requests_action_plan(query)


def test_wage_deadline_and_deduction_queries_select_their_exact_topics() -> None:
    deadline = statute("১২৩", "মজুরী পরিশোধের সময়", "মজুরি প্রদানের সময়সীমা")
    deduction = statute("১২৫", "মজুরী হইতে কর্তনযোগ্য বিষয়াদি", "বৈধ কর্তনের তালিকা")
    other_deduction = statute("১৩০", "মজুরী হইতে অন্যান্য কর্তন", "অন্যান্য কর্তন")
    unrelated = statute("১১১", "কাজের সময়ের নোটিশ", "কর্মঘণ্টার নোটিশ")

    assert main._select_relevant_statutes(
        "শ্রমিকের বেতন কত দিনের মধ্যে পরিশোধ করতে হয়?",
        [deadline, unrelated],
    ) == [deadline]
    assert main._select_relevant_statutes(
        "মালিক কি ইচ্ছামতো শ্রমিকের বেতন কেটে রাখতে পারে?",
        [deduction, other_deduction, unrelated],
    ) == [deduction, other_deduction]


def test_resignation_and_no_cause_termination_use_normalized_exact_titles() -> None:
    resignation = statute(
        "২৭", "শ্রমিক  কর্তৃক চাকুরীর অবসান", "শ্রমিক লিখিত নোটিশ দিয়ে ইস্তফা দিতে পারেন"
    )
    termination = statute(
        "২৬",
        "বরখাস্ত, ইত্যাদি ব্যতীত অন্যভাবে মালিক কর্তৃক শ্রমিকের চাকুরীর অবসান",
        "কারণ ছাড়া স্থায়ী শ্রমিকের চাকরির অবসানের বিধান",
    )
    disciplinary = statute("২৪", "শাস্তির পদ্ধতি", "অসদাচরণের শাস্তি")

    assert main._select_relevant_statutes(
        "একজন শ্রমিক নিজে চাকরি ছেড়ে দিতে চাইলে কী নিয়ম অনুসরণ করবে?",
        [resignation, termination],
    ) == [resignation]
    assert main._select_relevant_statutes(
        "মালিক কোনো কারণ ছাড়াই শ্রমিককে চাকরি থেকে বাদ দিতে পারে কি?",
        [termination, disciplinary],
    ) == [termination]


def test_wrong_product_delivery_selects_consumer_supply_provision() -> None:
    supply = {
        **statute(
            "৪৫",
            "প্রতিশ্রুত পণ্য বা সেবা যথাযথভাবে বিক্রয় বা সরবরাহ না করিবার দণ্ড",
            "প্রতিশ্রুত পণ্য সরবরাহের বিধান",
        ),
        "domain": "consumer_rights",
    }
    unrelated = {
        **statute("৪৯", "দৈর্ঘ্য পরিমাপের কার্যে কারচুপির দণ্ড", "পণ্যের দৈর্ঘ্য"),
        "domain": "consumer_rights",
    }

    assert main._select_relevant_statutes(
        "অনলাইনে এক পণ্যের ছবি দেখিয়ে অন্য পণ্য পাঠালে কী ব্যবস্থা নেওয়া যায়?",
        [supply, unrelated],
    ) == [supply]


def test_common_leave_and_workplace_safety_queries_select_related_sections() -> None:
    sick_leave = statute("১১৬", "পীড়া-ছুটি", "অসুস্থতাজনিত ছুটির বিধান")
    weekly_leave = statute("১০৩", "সাপ্তাহিক ছুটি", "সাপ্তাহিক বিশ্রাম")
    fire_safety = statute(
        "৬২",
        "অগ্নিকান্ড সম্পর্কে সতর্কতা অবলম্বন",
        "অগ্নিকাণ্ডে নিরাপত্তামূলক ব্যবস্থা",
    )
    unrelated = statute("১৩৯", "নিম্নতম মজুরী হারের সুপারিশ", "মজুরি")

    assert main._select_relevant_statutes(
        "শ্রমিক অসুস্থ হলে কত দিনের অসুস্থতাজনিত ছুটি পাবে?",
        [sick_leave, unrelated],
    ) == [sick_leave]
    assert main._select_relevant_statutes(
        "শ্রমিকের সাপ্তাহিক ছুটি না দিলে কী করা যাবে?",
        [weekly_leave, unrelated],
    ) == [weekly_leave]
    assert main._select_relevant_statutes(
        "কারখানায় আগুন লাগলে শ্রমিকের নিরাপত্তার জন্য কী ব্যবস্থা থাকা উচিত?",
        [fire_safety, unrelated],
    ) == [fire_safety]


def test_consumer_price_and_defective_product_queries_are_scoped() -> None:
    price_list = {
        **statute(
            "৩৮",
            "মূল্যের তালিকা প্রদর্শন না করিবার দণ্ড",
            "দোকানে মূল্যতালিকা প্রদর্শন করতে হবে",
        ),
        "domain": "consumer_rights",
    }
    defect_inspection = {
        **statute("৬২", "পণ্যের ত্রুটি পরীক্ষা", "পণ্যের ত্রুটি পরীক্ষা করা যাবে"),
        "domain": "consumer_rights",
    }
    civil_remedy = {
        **statute("৬৬", "দেওয়ানী প্রতিকার", "ক্ষতিগ্রস্ত ভোক্তার দেওয়ানি প্রতিকার"),
        "domain": "consumer_rights",
    }
    unrelated = {
        **statute("৪০", "মূল্যের অধিক মূল্যে বিক্রয়", "অতিরিক্ত দাম"),
        "domain": "consumer_rights",
    }

    assert main._select_relevant_statutes(
        "পণ্যের গায়ে কোনো মূল্য লেখা না থাকলে সেটি কেনা কি উচিত?",
        [price_list, unrelated],
    ) == [price_list]
    assert main._select_relevant_statutes(
        "পণ্য কেনার পর ত্রুটি পাওয়া গেলে টাকা ফেরত চাওয়া যাবে কি?",
        [defect_inspection, civil_remedy, unrelated],
    ) == [defect_inspection, civil_remedy]


def test_cyber_otp_theft_and_device_seizure_select_targeted_sections() -> None:
    results = [
        {
            **statute("২২", "সাইবার স্পেসে প্রতারণার অপরাধ ও দণ্ড", "সাইবার প্রতারণা"),
            "domain": "cyber_law",
        },
        {
            **statute(
                "২৪",
                "আইনানুগ কর্তৃত্ব বহির্ভূত ই-ট্রানজেকশনের অপরাধ ও দণ্ড",
                "অননুমোদিত ই-ট্রানজেকশন",
            ),
            "domain": "cyber_law",
        },
        {
            **statute("৩৪", "পরোয়ানার মাধ্যমে তল্লাশি ও জব্দ", "তল্লাশি ও জব্দ"),
            "domain": "cyber_law",
        },
        {
            **statute(
                "৩৫",
                "বেআইনি প্রবেশ বা অনুপ্রবেশ বা হ্যাকিং এর ক্ষেত্রে তল্লাশি ও জব্দ",
                "তল্লাশি ও জব্দ",
            ),
            "domain": "cyber_law",
        },
        {
            **statute("১৮", "কম্পিউটারে বে-আইনি প্রবেশ ও দণ্ড", "অননুমোদিত প্রবেশ"),
            "domain": "cyber_law",
        },
    ]

    otp_theft = main._select_relevant_statutes(
        "কেউ বিকাশের OTP নিয়ে আমার অ্যাকাউন্ট থেকে টাকা চুরি করেছে।",
        results,
    )
    device_seizure = main._select_relevant_statutes(
        "সাইবার অপরাধের তদন্তে পুলিশ Computer, Mobile বা Digital Device জব্দ করতে পারে কি?",
        results,
    )

    assert [item["section_number"] for item in otp_theft] == ["২২", "২৪"]
    assert [item["section_number"] for item in device_seizure] == ["৩৪", "৩৫"]


def test_cyber_photo_and_fake_account_queries_are_domain_scoped() -> None:
    cyber_photo = {
        **statute(
            "২৫",
            "যৌন হয়রানি, ব্ল্যাকমেইলিং বা অশ্লীল বিষয়বস্তু প্রকাশ সংক্রান্ত অপরাধ ও দণ্ড",
            "অশ্লীল বিষয়বস্তু প্রকাশ বা ব্ল্যাকমেইলিং",
        ),
        "domain": "cyber_law",
    }
    identity_fraud = {
        **statute("২১", "সাইবার স্পেসে জালিয়াতির অপরাধ ও দণ্ড", "ডিজিটাল জালিয়াতি"),
        "domain": "cyber_law",
    }
    fraud = {
        **statute("২২", "সাইবার স্পেসে প্রতারণার অপরাধ ও দণ্ড", "সাইবার প্রতারণা"),
        "domain": "cyber_law",
    }
    unrelated = {
        **statute("১৮", "কম্পিউটারে বে-আইনি প্রবেশ ও দণ্ড", "অননুমোদিত প্রবেশ"),
        "domain": "cyber_law",
    }
    photo_query = "কেউ আমার অন্তরঙ্গ ছবি প্রকাশের ভয় দেখিয়ে টাকা দাবি করছে।"
    fake_account_query = (
        "কেউ আমার নামে Fake Facebook Account খুলে মানুষের কাছে প্রতারণা করছে।"
    )

    assert main.inspect_domain_text(
        photo_query, preferred_domain="cyber_law"
    ).allowed
    assert main._select_relevant_statutes(
        photo_query, [cyber_photo, unrelated]
    ) == [cyber_photo]
    assert {
        item["section_number"]
        for item in main._select_relevant_statutes(
            fake_account_query,
            [identity_fraud, fraud, unrelated],
        )
    } == {"২১", "২২"}


def test_topic_retrieval_uses_statute_anchors_and_domain_scope() -> None:
    generic_photo_rules = main._matched_topic_rules(
        "কেউ আমার ব্যক্তিগত ছবি অনুমতি ছাড়া অনলাইনে প্রকাশ করলে কী করব?",
        {"cyber_law"},
    )
    explicit_blackmail_rules = main._matched_topic_rules(
        "কেউ আমার অন্তরঙ্গ ছবি প্রকাশের ভয় দেখিয়ে টাকা দাবি করছে।",
        {"cyber_law"},
    )

    assert "cyber_blackmail" not in {
        name for name, _ in generic_photo_rules
    }
    assert "cyber_blackmail" in {
        name for name, _ in explicit_blackmail_rules
    }
    assert "wage_payment_deadline" not in {
        name for name, _ in explicit_blackmail_rules
    }
    assert "প্রসূতি কল্যাণ সুবিধা" in main.TOPIC_RETRIEVAL_QUERIES["maternity"]


def test_exact_topic_match_keeps_relevant_section_below_embedding_cutoff(
    monkeypatch,
) -> None:
    relevant = {
        "section_number": "১২৩",
        "section_title": "মজুরী পরিশোধের সময়",
        "domain": "labour_law",
        "domain_bn": "বাংলাদেশ শ্রম আইন",
        "act_name": "বাংলাদেশ শ্রম আইন, ২০০৬",
        "chapter": "মজুরি",
        "legal_status": "সংশোধিত",
        "amendment_provenance": "",
    }
    unrelated = {
        **relevant,
        "section_number": "১১৬",
        "section_title": "পীড়া-ছুটি",
    }

    class LowSimilarityCollection:
        def count(self) -> int:
            return 2

        def query(self, **kwargs):
            assert kwargs["query_texts"] == [
                f"query: {main.TOPIC_RETRIEVAL_QUERIES['wage_payment_deadline']}"
            ]
            return {
                "documents": [["মজুরী পরিশোধের সময়", "পীড়া-ছুটি"]],
                "metadatas": [[relevant, unrelated]],
                "distances": [[0.59, 0.61]],
            }

    monkeypatch.setattr(main, "get_vector_collection", LowSimilarityCollection)
    result = main._run_search(
        main.SearchRequest(
            query="শ্রমিকের বেতন কত দিনের মধ্যে পরিশোধ করতে হয়?",
            domain="labour_law",
        ),
        log_success=False,
    )

    assert result["status"] == "success"
    assert [item["section_number"] for item in result["results"]] == ["১২৩"]


def test_selected_domain_allows_a_clearly_mapped_plain_language_query(
    monkeypatch,
) -> None:
    limitation = {
        "section_number": "৬১",
        "section_title": "তামাদি",
        "domain": "consumer_rights",
        "domain_bn": "ভোক্তা অধিকার আইন",
        "act_name": "ভোক্তা অধিকার সংরক্ষণ আইন, ২০০৯",
        "chapter": "পঞ্চম অধ্যায়",
        "legal_status": "Active",
        "amendment_provenance": "",
    }

    class LowSimilarityCollection:
        def count(self) -> int:
            return 1

        def query(self, **kwargs):
            assert kwargs["where"] == {"domain": "consumer_rights"}
            return {
                "documents": [["কারণ উদ্ভবের ৩০ দিনের মধ্যে অভিযোগ"]],
                "metadatas": [[limitation]],
                "distances": [[0.64]],
            }

    monkeypatch.setattr(main, "get_vector_collection", LowSimilarityCollection)
    result = main._run_search(
        main.SearchRequest(
            query="অভিযোগের সময়সীমা কত?",
            domain="consumer_rights",
        ),
        log_success=False,
    )

    assert result["status"] == "success"
    assert [item["section_number"] for item in result["results"]] == ["৬১"]
