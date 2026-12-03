import os
import re
import sys
import pandas as pd
import streamlit as st

# Add backend to path
sys.path.append(os.path.join(os.path.dirname(__file__), "backend"))
try:
    from backend.auth import (
        authenticate_user,
        register_user,
        validate_user_input,
    )
    from backend.database import init_db, get_audit_trail, log_audit_trail
except ImportError:
    from auth import (  # type: ignore[import-not-found]
        authenticate_user,
        register_user,
        validate_user_input,
    )
    from database import init_db, get_audit_trail, log_audit_trail  # type: ignore[import-not-found]

st.set_page_config(
    page_title="Statute-Grounded Bangla Legal Assistant",
    page_icon="⚖️",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Custom High-End Legal Tech CSS
st.markdown(
    """
<style>
    @import url('https://fonts.googleapis.com/css2?family=Hind+Siliguri:wght@400;500;600;700&display=swap');
    html, body, [class*="css"] {
        font-family: 'Hind Siliguri', sans-serif;
    }
    .main-header {
        background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%);
        padding: 24px 30px;
        border-radius: 14px;
        color: white;
        margin-bottom: 25px;
        box-shadow: 0 4px 20px rgba(0,0,0,0.25);
        border: 1px solid #334155;
    }
    .metric-box {
        background: #1e293b;
        border: 1px solid #334155;
        border-radius: 10px;
        padding: 16px;
        text-align: center;
        box-shadow: 0 2px 8px rgba(0,0,0,0.2);
    }
    .metric-value {
        font-size: 24px;
        font-weight: 700;
        color: #38bdf8;
    }
    .metric-label {
        font-size: 13px;
        color: #94a3b8;
        font-weight: 500;
    }
    .statute-card {
        background: #0f172a;
        border: 1px solid #334155;
        border-radius: 12px;
        padding: 22px;
        margin-bottom: 20px;
        box-shadow: 0 4px 12px rgba(0,0,0,0.2);
        border-left: 6px solid #38bdf8;
    }
    .statute-card.repealed {
        border-left: 6px solid #ef4444;
        background: #1a1016;
    }
    .statute-card.amended {
        border-left: 6px solid #f59e0b;
        background: #1f1a10;
    }
    .statute-body {
        background: #1e293b;
        padding: 16px;
        border-radius: 8px;
        line-height: 1.8;
        color: #f1f5f9;
        font-size: 15px;
        border: 1px solid #334155;
    }
    .badge {
        display: inline-block;
        padding: 4px 12px;
        border-radius: 9999px;
        font-size: 12px;
        font-weight: 600;
        margin-right: 8px;
    }
    .badge-active { background: #064e3b; color: #6ee7b7; border: 1px solid #059669; }
    .badge-repealed { background: #7f1d1d; color: #fca5a5; border: 1px solid #dc2626; }
    .badge-amended { background: #78350f; color: #fde68a; border: 1px solid #d97706; }
    .stButton>button {
        border-radius: 8px;
        font-weight: 600;
    }
</style>
""",
    unsafe_allow_html=True,
)

# Initialize Relational Database
init_db()

# State Management
if "authenticated" not in st.session_state:
    st.session_state["authenticated"] = False
if "user" not in st.session_state:
    st.session_state["user"] = None
if "auth_mode" not in st.session_state:
    st.session_state["auth_mode"] = "লগইন (Login)"
if "reg_success_msg" not in st.session_state:
    st.session_state["reg_success_msg"] = None


# Vector Store Loading with caching (Lazy loaded)
@st.cache_resource(show_spinner=False)
def load_vector_db():
    try:
        import importlib.util as _ilu
        _p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backend", "scripts", "03_vector_store.py")
        _spec = _ilu.spec_from_file_location("_vs_mod", _p)
        if _spec is not None and _spec.loader is not None:
            _mod = _ilu.module_from_spec(_spec)
            _spec.loader.exec_module(_mod)
            return _mod.get_vector_collection()
        st.error("Vector DB স্ক্রিপ্ট লোড করা যায়নি।")
        return None
    except Exception as e:
        st.error(f"Vector DB লোড হতে সমস্যা হয়েছে: {str(e)}")
        return None


# Helper to extract user ID cleanly from session dict or tuple
def get_current_user_id():
    user = st.session_state.get("user")
    if isinstance(user, dict):
        return user.get("id") or user.get("user_id")
    return None

def get_current_user_role():
    user = st.session_state.get("user")
    if isinstance(user, dict):
        return user.get("role", "citizen")
    return "citizen"


# Top-K default setting
top_k = 3

# SIDEBAR: Authentication & Controls
with st.sidebar:
    st.image("https://img.icons8.com/color/96/scales.png", width=64)
    st.markdown("### আইনি সহায়তা সিস্টেম")
    st.caption("বাংলাদেশ শ্রম আইন, ২০০৬ (সর্বশেষ সংশোধিত)")
    st.markdown("---")

    if not st.session_state["authenticated"]:
        modes = ["লগইন (Login)", "নিবন্ধন (Register)"]
        default_idx = modes.index(st.session_state["auth_mode"]) if st.session_state["auth_mode"] in modes else 0
        
        auth_mode = st.radio(
            "প্রবেশ করুন / একাউন্ট খুলুন", 
            modes, 
            index=default_idx,
            key="auth_radio_select"
        )
        st.session_state["auth_mode"] = auth_mode

        if st.session_state["reg_success_msg"]:
            st.success(st.session_state["reg_success_msg"])
            st.session_state["reg_success_msg"] = None

        if auth_mode == "লগইন (Login)":
            with st.form("login_form"):
                st.markdown("##### 🔑 লগইন")
                email_input = st.text_input("ইমেইল (Email)").strip()
                password_input = st.text_input("পাসওয়ার্ড", type="password")
                submit = st.form_submit_button("লগইন", use_container_width=True)

                if submit:
                    if not email_input or not password_input:
                        st.error("অনুগ্রহ করে ইমেইল এবং পাসওয়ার্ড উভয়ই পূরণ করুন।")
                    else:
                        res = authenticate_user(email_input, password_input)
                        if isinstance(res, dict) and res.get("status") == "success":
                            st.session_state["authenticated"] = True
                            st.session_state["user"] = res.get("user")
                            st.rerun()
                        elif isinstance(res, tuple) and res[0] is True:
                            st.session_state["authenticated"] = True
                            st.session_state["user"] = res[1]
                            st.rerun()
                        else:
                            err_msg = res.get("message") if isinstance(res, dict) else (res[1] if isinstance(res, tuple) else "ইমেইল বা পাসওয়ার্ড সঠিক নয়।")
                            st.error(err_msg)
        else:
            with st.form("register_form"):
                st.markdown("##### 📝 নতুন একাউন্ট")
                r_name = st.text_input("পুরো নাম").strip()
                r_email = st.text_input("ইমেইল").strip()
                r_password = st.text_input(
                    "পাসওয়ার্ড (কমপক্ষে ৮ অক্ষর)", type="password"
                )
                r_password_confirm = st.text_input(
                    "পাসওয়ার্ড নিশ্চিত করুন (Confirm Password)", type="password"
                )
                r_role = st.selectbox("আপনার ভূমিকা (Role)", ["citizen", "lawyer", "student"])
                r_submit = st.form_submit_button(
                    "নিবন্ধন সম্পন্ন করুন", use_container_width=True
                )

                if r_submit:
                    if r_password != r_password_confirm:
                        st.error("উভয় পাসওয়ার্ড হুবহু এক হতে হবে!")
                    else:
                        val_res = validate_user_input(r_name, r_email, r_password)
                        is_valid = True
                        val_msg = ""
                        if isinstance(val_res, tuple):
                            is_valid, val_msg = val_res[0], val_res[1]
                        elif isinstance(val_res, str) and val_res:
                            is_valid = False
                            val_msg = val_res

                        if not is_valid:
                            st.error(val_msg)
                        else:
                            res = register_user(r_name, r_email, r_password, r_role)
                            is_registered = False
                            err_or_success = ""
                            
                            if isinstance(res, dict):
                                if res.get("status") == "success":
                                    is_registered = True
                                else:
                                    err_or_success = res.get("message", "নিবন্ধন ব্যর্থ হয়েছে।")
                            elif isinstance(res, tuple):
                                is_registered = res[0]
                                err_or_success = res[1]

                            if is_registered:
                                st.session_state["reg_success_msg"] = "✅ নিবন্ধন সফল হয়েছে! অনুগ্রহ করে লগইন করুন।"
                                st.session_state["auth_mode"] = "লগইন (Login)"
                                st.rerun()
                            else:
                                st.error(err_or_success)
    else:
        st.markdown(f"**স্বাগতম,** `{st.session_state['user'].get('full_name')}`")
        st.caption(f"ইমেইল: {st.session_state['user'].get('email')}")
        st.caption(f"রোল: {str(get_current_user_role()).upper()}")

        st.markdown("---")
        st.markdown("##### ⚙️ অনুসন্ধান সেটিংস")
        top_k = st.slider("প্রাসঙ্গিক ধারার সংখ্যা (Top-K):", min_value=1, max_value=5, value=3)

        if st.button("🚪 লগআউট", use_container_width=True):
            st.session_state["authenticated"] = False
            st.session_state["user"] = None
            st.session_state["auth_mode"] = "লগইন (Login)"
            st.rerun()

    st.markdown("---")
    st.markdown("**প্রজেক্ট টিম:**")
    st.markdown("- **Ashikur Rahman Sazim** (Backend & Auth)")
    st.markdown("- **Prarthona Biswas Puja** (Vector DB & Chunking)")
    st.markdown("- **Ani** (UI/UX & Hybrid RAG)")

# MAIN CONTENT
st.markdown(
    """
<div class='main-header'>
    <h2 style='margin:0; font-size:26px;'>⚖️ Statute-Grounded Bangla Legal Assistant</h2>
    <p style='margin:5px 0 0 0; opacity:0.85; font-size:14px;'>বাংলাদেশ শ্রম আইন, ভোক্তা-অধিকার সংরক্ষণ আইন এবং সাইবার সুরক্ষা আইনের নির্ভুল আইনি অনুসন্ধান সিস্টেম</p>
</div>
""",
    unsafe_allow_html=True,
)

# System Metric Cards
c1, c2, c3, c4 = st.columns(4)
with c1:
    st.markdown(
        "<div class='metric-box'><div class='metric-value'>৫০৮টি</div><div class='metric-label'>মোট সংকলিত ধারা</div></div>",
        unsafe_allow_html=True,
    )
with c2:
    st.markdown(
        "<div class='metric-box'><div class='metric-value'>১০০%</div><div class='metric-label'>স্ট্যাটিউট গ্রাউন্ডেড</div></div>",
        unsafe_allow_html=True,
    )
with c3:
    st.markdown(
        "<div class='metric-box'><div class='metric-value'>৩টি আইন</div><div class='metric-label'>শ্রম, ভোক্তা ও সাইবার ডোমেইন</div></div>",
        unsafe_allow_html=True,
    )
with c4:
    st.markdown(
        "<div class='metric-box'><div class='metric-value'>User-Isolated</div><div class='metric-label'>নিরাপদ অডিট লগিং</div></div>",
        unsafe_allow_html=True,
    )

st.markdown("<br>", unsafe_allow_html=True)

# Guard: Check authentication
if not st.session_state["authenticated"]:
    st.info(
        "💡 সিস্টেমের অনুসন্ধান সুবিধা ও ব্যক্তিগত অডিট ট্রেইল দেখতে অনুগ্রহ করে বামপাশের সাইডবার থেকে লগইন করুন।"
    )
    st.stop()

# TABS
tab_search, tab_pdf, tab_audit = st.tabs([
    "🔍 আইনি অনুসন্ধান (Dynamic AI Search)",
    "📄 PDF বিশ্লেষণ (PDF + আইন মিলিয়ে দেখুন)",
    "📊 আমার ডেটাবেজ হিস্ট্রি (Audit Trail)",
])

with tab_search:
    st.markdown("##### 💬 আপনার আইনি প্রশ্ন বা সমস্যাটি বাংলায় লিখুন:")
    
    # ১. বাংলাদেশ শ্রম আইন, ২০০৬ এর সুনির্দিষ্ট পরিভাষা
    LABOUR_CONCEPTS = [
        r"শ্রম", r"শ্রমিক", r"কর্মচারী", r"কর্মকর্তা", r"মালিক", r"চাকরি", r"চাকুরী", r"বেতন", r"মজুরি", r"মজুরী", 
        r"ওভারটাইম", r"অতিরিক্ত\s*কাজ", r"ছুটি", r"নৈমিত্তিক", r"অসুস্থতাজনিত", r"বার্ষিক\s*ছুটি", r"মাতৃত্ব", r"প্রসূতি", 
        r"কল্যাণ", r"বরখাস্ত", r"ছাঁটাই", r"অপসারণ", r"ডিসচার্জ", r"লে-অফ", r"গ্র্যাচুইটি", r"প্রভিডেন্ট\s*ফান্ড", 
        r"কারখানা", r"শিল্প\s*প্রতিষ্ঠান", r"ট্রেড\s*ইউনিয়ন", r"ট্রেড\s*ইউনিয়ন", r"কর্মঘণ্টা", r"কর্মঘন্টা", r"পেশাগত\s*স্বাস্থ্য", 
        r"পেশাগত\s*নিরাপত্তা", r"কর্মক্ষেত্রে\s*দুর্ঘটনা", r"শ্রম\s*আদালত", r"শ্রম\s*ট্রাইব্যুনাল", r"শ্রম\s*আইন", r"মালিক-শ্রমিক",
        r"ভাতা", r"হাজিরা", r"অপ্রশিক্ষিত", r"শিক্ষানবিস"
    ]

    # ২. ভোক্তা-অধিকার সংরক্ষণ আইন, ২০০৯ এর সুনির্দিষ্ট পরিভাষা
    CONSUMER_CONCEPTS = [
        r"ভোক্তা", r"ক্রেতা", r"বিক্রেতা", r"দোকান", r"দোকানদার", r"পণ্য", r"দ্রব্য", r"সেবা", r"মূল্য", r"চড়াদাম", 
        r"চড়া\s*দাম", r"অতিরিক্ত\s*দাম", r"বেশি\s*দাম", r"ওজন", r"বাটখারা", r"ভেজাল", r"নকল", r"মেয়াদোত্তীর্ণ", 
        r"মেয়াদ\s*উত্তীর্ণ", r"মেয়াদ\s*শেষ", r"পচা", r"বাসি", r"ফরমালিন", r"বিজ্ঞাপন", r"মিথ্যা\s*বিজ্ঞাপন", r"রশিদ", 
        r"ক্যাশ\s*মেমো", r"ভোক্তা\s*অধিকার", r"ওজনে\s*কম", r"ওজন\s*কম", r"খাবারে\s*ভেজাল", r"ঔষধ", r"ওষুধ", r"ভোক্তা\s*আইন",
        r"ওজন\s*কারচুপি", r"মজুতদারি", r"কালোবাজারি"
    ]

    # ৩. সাইবার সুরক্ষা আইন, ২০২৬ / ২০২৩ এর সুনির্দিষ্ট পরিভাষা
    CYBER_CONCEPTS = [
        r"সাইবার", r"কম্পিউটার", r"মোবাইল", r"স্মার্টফোন", r"ডিজিটাল", r"ইন্টারনেট", r"অনলাইন", r"হ্যাকিং", r"হ্যাক", 
        r"আইডি\s*হ্যাক", r"ফেসবুক", r"সোশ্যাল\s*মিডিয়া", r"সোশ্যাল\s*মিডিয়া", r"ডাটা", r"তথ্যপ্রযুক্তি", r"পাসওয়ার্ড", 
        r"পাসওয়ার্ড", r"ওটিপি", r"ফিশিং", r"ম্যালওয়্যার", r"ম্যালওয়্যার", r"ভাইরাস", r"অনলাইন\s*প্রতারণা", r"ব্ল্যাকমেইল", 
        r"সাইবার\s*বুলিং", r"পর্নোগ্রাফি", r"স্প্যাম", r"অননুমোদিত\s*প্রবেশ", r"সিআইআই", r"ডিজিটাল\s*নিরাপত্তা", 
        r"সাইবার\s*সুরক্ষা", r"সাইবার\s*অপরাধ", r"অ্যাকাউন্ট\s*হ্যাক", r"সাইবার\s*আইন", r"সাইবার\s*ট্রাইব্যুনাল"
    ]

    # বাইরের সকল অপ্রাসঙ্গিক বিষয় (রান্না, খেলা, আবহাওয়া, রাজনীতি, ফৌজদারি বা পারিবারিক আইন যা এই ৩টি আইনের বিষয় নয়)
    IRRELEVANT_PATTERNS = [
        r"রান্না", r"রেসিপি", r"বিরিয়ানি", r"বিরিয়ানি", r"পোলাও", r"খাবার\s*বানান", r"পাক\s*করা",
        r"ক্রিকেট", r"ফুটবল", r"বিশ্বকাপ", r"খেলোয়াড়", r"খেলোয়াড়", r"খেলাধুল", r"মেসি", r"রোনালদো",
        r"আবহাওয়া", r"আবহাওয়া", r"বৃষ্টি\s*হবে", r"তাপমাত্রা", r"ঝড়\s*বৃষ্টি",
        r"সিনেমা", r"মুভি", r"গান\s*শোন", r"নাটক", r"নায়ক", r"নায়ক", r"নায়িকা", r"নায়িকা",
        r"কেমন\s*আছো", r"কেমন\s*আছেন", r"তোমার\s*নাম\s*কি", r"কি\s*করছো", r"কি\s*করো", r"ভাল\s*আছো",
        r"খুন", r"হত্যা", r"ধর্ষণ", r"ডাকাতি", r"চুরি\s*করা", r"বিবাহ", r"বিয়ে", r"তালাক", r"দেনমোহর", 
        r"জমি\s*রেজিস্ট্রি", r"দলিল", r"পাসপোর্ট", r"ড্রাইভিং\s*লাইসেন্স", r"ট্রাফিক\s*আইন", r"ভোট", r"নির্বাচন",
        r"রাজধানী", r"ইতিহাস", r"ভূগোল", r"বিজ্ঞান"
    ]

    LABOUR_REGEX = re.compile("|".join(LABOUR_CONCEPTS), re.IGNORECASE)
    CONSUMER_REGEX = re.compile("|".join(CONSUMER_CONCEPTS), re.IGNORECASE)
    CYBER_REGEX = re.compile("|".join(CYBER_CONCEPTS), re.IGNORECASE)
    IRRELEVANT_REGEX = re.compile("|".join(IRRELEVANT_PATTERNS), re.IGNORECASE)

    col_dom1, col_dom2 = st.columns([2, 1])
    with col_dom1:
        domain_choice = st.selectbox(
            "অনুসন্ধানের আইনি ক্ষেত্র (Domain Filter):",
            options=["all", "labour_law", "consumer_rights", "cyber_law"],
            format_func=lambda x: {
                "all": "🌐 সকল আইন (শ্রম আইন, ভোক্তা অধিকার ও সাইবার আইন)",
                "labour_law": "👷 বাংলাদেশ শ্রম আইন, ২০০৬",
                "consumer_rights": "🛒 ভোক্তা-অধিকার সংরক্ষণ আইন, ২০০৯",
                "cyber_law": "💻 সাইবার সুরক্ষা আইন, ২০২৬",
            }[x],
        )
    with col_dom2:
        st.caption("ℹ️ অনুমোদিত ৩টি আইন ব্যতিরেকে অন্য কোনো সাধারণ বা অসংলগ্ন বিষয়ে সিস্টেম উত্তর প্রদান করবে না।")

    with st.form("search_form"):
        query_input = st.text_area(
            "প্রশ্ন বা ঘটনা ইনপুট দিন:",
            placeholder="উদাহরণ:\n- কোনো কর্মীকে হঠাৎ চাকরি থেকে বাদ দিলে কী ক্ষতিপূরণ দিতে হবে?\n- মেয়াদোত্তীর্ণ পণ্য বিক্রি করলে কত টাকা জরিমানা ও কী দণ্ড হবে?\n- ফেসবুক বা অনলাইন অ্যাকাউন্ট হ্যাকিং হলে কোন ধারায় মামলা করা যায়?",
            height=100
        )
        col_btn1, col_btn2 = st.columns([5, 1])
        search_clicked = col_btn1.form_submit_button("🔍 আইনি বিশ্লেষণ ও ধারা খুঁজুন", type="primary", use_container_width=True)
        clear_clicked = col_btn2.form_submit_button("রিসেট", use_container_width=True)

    if clear_clicked:
        st.rerun()

    current_uid = get_current_user_id()

    if search_clicked and query_input.strip():
        q = query_input.strip()

        # ধাপ ১: স্পষ্টভাবে ৩টি আইনের বাইরের অসংলগ্ন বিষয় সনাক্তকরণ
        bad_match = IRRELEVANT_REGEX.search(q)
        if bad_match:
            bad_kw = bad_match.group(0)
            st.error(
                f"🚨 **আইনি সতর্কতা (Strict Domain Guardrail):**\n\n"
                f"আপনার প্রশ্নে সিস্টেম বহির্ভূত বিষয় চিহ্নিত হয়েছে: **'{bad_kw}'**।\n\n"
                "এই সিস্টেমটি **শুধুমাত্র** নিচের ৩টি নির্দিষ্ট আইনের জন্য নির্ধারিত:\n"
                "১. 👷 **বাংলাদেশ শ্রম আইন, ২০০৬**\n"
                "২. 🛒 **ভোক্তা-অধিকার সংরক্ষণ আইন, ২০০৯**\n"
                "৩. 💻 **সাইবার সুরক্ষা আইন, ২০২৬**\n\n"
                "এই ৩টি আইনের আওতাভুক্ত নয় এমন কোনো প্রশ্নের উত্তর প্রদান করা হবে না।"
            )
            log_audit_trail(
                current_uid,
                q,
                f"[{bad_kw}] Rejected - Out of Domain",
                "Rejected",
            )
            st.stop()

        # ধাপ ২: প্রশ্নটি ৩টি আইনি বিষয়ের মধ্যে পড়ে কি না তা নিখুঁতভাবে যাচাই
        matched_domains = []
        if LABOUR_REGEX.search(q):
            matched_domains.append("labour_law")
        if CONSUMER_REGEX.search(q):
            matched_domains.append("consumer_rights")
        if CYBER_REGEX.search(q):
            matched_domains.append("cyber_law")

        has_section = bool(re.search(r"ধারা\s*([০-৯0-9]+)", q))

        if not matched_domains and not has_section:
            st.error(
                "🚨 **আইনি সতর্কতা (Strict Domain Guardrail):**\n\n"
                "আপনার প্রশ্নটি অনুমোদিত ৩টি আইনের (শ্রম আইন, ভোক্তা অধিকার আইন, সাইবার সুরক্ষা আইন) আওতাভুক্ত নয়।\n\n"
                "অনুগ্রহ করে শুধুমাত্র এই ৩টি আইনের সুনির্দিষ্ট ধারা বা আইনি বিষয়বস্তু নিয়ে প্রশ্ন করুন। অন্য কোনো বিষয়ের উত্তর সিস্টেম প্রদান করবে না।"
            )
            log_audit_trail(
                current_uid,
                q,
                "Rejected - Out of Domain (No Legal Match)",
                "Rejected",
            )
            st.stop()

        # ধাপ ৩: ব্যবহারকারী কোনো নির্দিষ্ট আইন সিলেক্ট করলে ডোমেইন মিসম্যাচ গার্ডরেইল
        if domain_choice != "all" and matched_domains and not has_section:
            if domain_choice not in matched_domains:
                domain_titles = {
                    "labour_law": "বাংলাদেশ শ্রম আইন, ২০০৬",
                    "consumer_rights": "ভোক্তা-অধিকার সংরক্ষণ আইন, ২০০৯",
                    "cyber_law": "সাইবার সুরক্ষা আইন, ২০২৬"
                }
                st.error(
                    f"🚨 **আইনি ডোমেইন সতর্কতা:**\n\n"
                    f"আপনি নির্বাচন করেছেন: **'{domain_titles.get(domain_choice)}'**।\n"
                    f"কিন্তু আপনার প্রশ্নটি অন্য বিষয়ের সাথে সম্পর্কিত। অনুগ্রহ করে নির্বাচিত আইনের সাথে মিল রেখে প্রশ্ন করুন অথবা ড্রপডাউন থেকে 'সকল আইন' সিলেক্ট করুন।"
                )
                log_audit_trail(
                    current_uid,
                    q,
                    f"Rejected - Domain Mismatch ({domain_choice})",
                    "Rejected",
                )
                st.stop()

        # ধাপ ৩: ডোমেইন অনুযায়ী সর্বোচ্চ ধারা সংখ্যা যাচাই (Out-of-range statutes)
        sec_num_match = re.search(r"ধারা\s*([০-৯0-9]+)", q)
        if sec_num_match:
            raw_n = sec_num_match.group(1)
            bengali_digits = {
                "০": "0", "১": "1", "২": "2", "৩": "3", "৪": "4",
                "৫": "5", "৬": "6", "৭": "7", "৮": "8", "৯": "9",
            }
            norm_n = int("".join(bengali_digits.get(ch, ch) for ch in raw_n))

            domain_max = {
                "labour_law": (353, "বাংলাদেশ শ্রম আইন, ২০০৬"),
                "consumer_rights": (82, "ভোক্তা-অধিকার সংরক্ষণ আইন, ২০০৯"),
                "cyber_law": (51, "সাইবার সুরক্ষা আইন, ২০২৬"),
                "all": (353, "অনুমোদিত আইনি ডোমেইন"),
            }
            max_sec, domain_name = domain_max.get(domain_choice, (353, "অনুমোদিত আইনি ডোমেইন"))

            if norm_n > max_sec:
                st.error(
                    f"🚨 **আইনি সতর্কতা:** {domain_name}-এ **ধারা {raw_n}** নামে"
                    f" কোনো ধারার অস্তিত্ব নেই (সর্বোচ্চ ধারা সংখ্যা: {max_sec})। সিস্টেম কোনো"
                    " কাল্পনিক বা হ্যালুসিনেটেড তথ্য প্রদান করবে না।"
                )
                log_audit_trail(
                    current_uid,
                    q,
                    f"ধারা {raw_n} [Out of Range: >{max_sec}]",
                    "Rejected",
                )
                st.stop()

        # Lazy load vector collection only when query runs
        collection = load_vector_db()

        if collection is not None:
            chosen_k = top_k
            
            # নিখুঁত ডোমেইন ফিল্টারিং ও অটো-রাউটিং (Intelligent Domain Routing)
            target_domain_filter = None
            if domain_choice != "all":
                target_domain_filter = domain_choice
            elif len(matched_domains) == 1:
                target_domain_filter = matched_domains[0]

            dom_display_names = {
                "labour_law": "বাংলাদেশ শ্রম আইন, ২০০৬",
                "consumer_rights": "ভোক্তা-অধিকার সংরক্ষণ আইন, ২০০৯",
                "cyber_law": "সাইবার সুরক্ষা আইন, ২০২৬",
                None: "সকল অনুমোদিত ৩টি আইন"
            }
            dom_label = dom_display_names.get(target_domain_filter, "সকল অনুমোদিত ৩টি আইন")

            with st.spinner(f"আইনি ভেক্টর স্পেসে অনুসন্ধান করা হচ্ছে ({dom_label})..."):
                query_kwargs = {
                    "query_texts": [q],
                    "n_results": chosen_k,
                    "include": ["documents", "metadatas", "distances"],
                }
                if target_domain_filter:
                    query_kwargs["where"] = {"domain": target_domain_filter}

                results = collection.query(**query_kwargs)

            if results and results.get("documents") and len(results["documents"][0]) > 0:
                docs = results["documents"][0]
                metas = results["metadatas"][0]
                distances = results["distances"][0]

                best_distance = distances[0]
                confidence_percent = round(max(0.0, 1.0 - (best_distance / 2.0)) * 100, 1)

                # থ্রেশহোল্ড ফিক্স: বৈধ আইনি অনুসন্ধানের জন্য ফলাফল প্রদর্শন
                if confidence_percent < 25.0:
                    st.warning(
                        "⚠️ আপনার প্রশ্নের সাথে সুনির্দিষ্ট কোনো ধারার পর্যাপ্ত মিল পাওয়া যায়নি। অনুগ্রহ করে আরও স্পষ্ট আইনি পরিভাষা ব্যবহার করুন।"
                    )
                else:
                    st.success(f"✅ আইনি রেফারেন্স পাওয়া গেছে (কনফিডেন্স স্কোর: {confidence_percent:.0f}%) | অনুসন্ধান ক্ষেত্র: {dom_label}")

                    for i, (doc, meta) in enumerate(zip(docs, metas)):
                        sec_num = meta.get("section_number", "N/A")
                        sec_title = meta.get("section_title", "আইনি ধারা")
                        status = meta.get("legal_status", "Active")
                        amendment = meta.get("amendment_provenance", "মূল শ্রম আইন, ২০০৬")

                        card_class = "statute-card"
                        badge_html = "<span class='badge badge-active'>সক্রিয় (Active)</span>"

                        if "repeal" in str(status).lower() or "বিলুপ্ত" in str(status):
                            card_class += " repealed"
                            badge_html = "<span class='badge badge-repealed'>⚠️ বিলুপ্ত (Repealed)</span>"
                        elif "amend" in str(status).lower() or "সংশোধিত" in str(status):
                            card_class += " amended"
                            badge_html = "<span class='badge badge-amended'>🔄 সংশোধিত (Amended)</span>"

                        domain_tag = meta.get("domain_bn", "আইনি ডোমেইন")
                        act_tag = meta.get("act_name", "বাংলাদেশ আইন")

                        st.markdown(
                            f"""
                            <div class='{card_class}'>
                                <div style='display:flex; justify-content:space-between; align-items:center; margin-bottom:10px;'>
                                    <span style='font-size:12px; font-weight:700; color:#38bdf8; background:#1e293b; padding:4px 10px; border-radius:6px; border:1px solid #334155;'>
                                        🏛️ {domain_tag} | {act_tag}
                                    </span>
                                    <div>{badge_html}</div>
                                </div>
                                <h3 style='margin:4px 0 10px 0; font-size:18px; color:#f1f5f9;'>ধারা {sec_num}: {sec_title}</h3>
                                <div style='color:#94a3b8; font-size:13px; margin-bottom:12px;'>
                                    📜 <b>সূত্র ও সংশোধনী ইতিহাস:</b> {amendment}
                                </div>
                                <div class='statute-body'>
                                    {doc}
                                </div>
                            </div>
                            """,
                            unsafe_allow_html=True,
                        )

                        if i == 0:
                            log_audit_trail(
                                current_uid,
                                q,
                                f"ধারা {sec_num}: {sec_title}",
                                status,
                            )
            else:
                st.warning("কোনো তথ্য পাওয়া যায়নি।")

with tab_pdf:
    st.markdown("##### 📄 PDF আপলোড করুন — আইনি বিশ্লেষণ পাবেন")
    st.caption(
        "শ্রম, ভোক্তা অধিকার বা সাইবার আইন সম্পর্কিত যেকোনো PDF (অভিযোগ, চুক্তিপত্র, ঘটনার বিবরণ) "
        "আপলোড করুন। সিস্টেম PDF ভালো করে পড়বে এবং সংশ্লিষ্ট আইনের ধারা মিলিয়ে সম্পূর্ণ বিশ্লেষণ দেবে।"
    )

    st.markdown("---")

    # ডোমেইন সিলেকশন
    pdf_domain = st.selectbox(
        "কোন আইন অনুযায়ী বিশ্লেষণ করতে চান?",
        options=["all", "labour_law", "consumer_rights", "cyber_law"],
        format_func=lambda x: {
            "all": "🌐 সকল আইন (স্বয়ংক্রিয়ভাবে নির্ধারণ করবে)",
            "labour_law": "👷 বাংলাদেশ শ্রম আইন, ২০০৬",
            "consumer_rights": "🛒 ভোক্তা-অধিকার সংরক্ষণ আইন, ২০০৯",
            "cyber_law": "💻 সাইবার সুরক্ষা আইন, ২০২৬",
        }[x],
        key="pdf_domain_select",
    )

    # PDF আপলোড
    uploaded_file = st.file_uploader(
        "PDF ফাইল আপলোড করুন (সর্বোচ্চ ২০ MB, ১০০ পৃষ্ঠা)",
        type=["pdf"],
        key="pdf_uploader",
    )

    # প্রশ্ন ইনপুট
    pdf_question = st.text_area(
        "PDF সম্পর্কে আপনার প্রশ্ন বা বিষয়টি লিখুন:",
        placeholder=(
            "উদাহরণ:\n"
            "- এই নথিতে আমার কী আইনি অধিকার লঙ্ঘিত হয়েছে?\n"
            "- এই চুক্তিতে কোন শ্রম আইনের ধারা প্রযোজ্য?\n"
            "- এই অভিযোগের ভিত্তিতে কোন আইনে মামলা করা যাবে?"
        ),
        height=90,
        key="pdf_question_input",
    )

    analyse_btn = st.button("🔍 PDF বিশ্লেষণ ও আইনি ধারা খুঁজুন", type="primary", use_container_width=True, key="pdf_analyse_btn")

    if analyse_btn:
        if uploaded_file is None:
            st.error("⚠️ অনুগ্রহ করে একটি PDF ফাইল আপলোড করুন।")
        elif not pdf_question.strip():
            st.error("⚠️ অনুগ্রহ করে আপনার প্রশ্ন বা বিষয়টি লিখুন।")
        else:
            pdf_bytes = uploaded_file.read()
            pdf_name = uploaded_file.name

            # ── ধাপ ১: PDF পড়া ──
            with st.spinner(f"📖 '{pdf_name}' পড়া হচ্ছে..."):
                try:
                    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "backend"))
                    from backend.document_processing import extract_pdf_pages, chunk_pdf_pages, DocumentProcessingError
                    total_pages, pages = extract_pdf_pages(pdf_bytes, max_pages=100)
                    chunks = chunk_pdf_pages("pdf_realtime", pdf_name, pages)
                    extracted_text = " ".join(text for _, text in pages)
                except Exception as exc:
                    try:
                        from document_processing import extract_pdf_pages, chunk_pdf_pages, DocumentProcessingError  # type: ignore
                        total_pages, pages = extract_pdf_pages(pdf_bytes, max_pages=100)
                        chunks = chunk_pdf_pages("pdf_realtime", pdf_name, pages)
                        extracted_text = " ".join(text for _, text in pages)
                    except Exception as exc2:
                        st.error(f"❌ PDF পড়া যায়নি: {exc2}")
                        st.stop()

            st.success(f"✅ PDF সফলভাবে পড়া হয়েছে — মোট **{total_pages}টি পৃষ্ঠা**, **{len(chunks)}টি অংশ** বিশ্লেষণের জন্য প্রস্তুত।")

            # ── ধাপ ২: PDF থেকে প্রাসঙ্গিক অংশ বের করা ──
            q_pdf = pdf_question.strip()
            combined_query = q_pdf + " " + extracted_text[:1500]

            # সংশ্লিষ্ট PDF chunk খোঁজা (টোকেন ওভারল্যাপ)
            import re as _re
            _ignored = {"এই", "সেই", "নথি", "নথিতে", "অনুযায়ী", "কী", "কি", "করণীয়", "কিভাবে", "বলুন", "জানতে", "পারি"}
            _q_tokens = {t for t in _re.findall(r"[\u0980-\u09FF]+|[a-z0-9]+", q_pdf.casefold()) if len(t) > 2 and t not in _ignored}

            scored_chunks = []
            for ch in chunks:
                txt = ch.get("text", "")
                _c_tokens = set(_re.findall(r"[\u0980-\u09FF]+|[a-z0-9]+", txt.casefold()))
                score = len(_q_tokens & _c_tokens)
                if score > 0:
                    scored_chunks.append((score, ch))

            scored_chunks.sort(key=lambda x: x[0], reverse=True)
            top_chunks = [ch for _, ch in scored_chunks[:5]]

            # যদি কোনো মিল না পাওয়া যায়, প্রথম ৩টি chunk নিন
            if not top_chunks and chunks:
                top_chunks = chunks[:3]

            # ── ধাপ ৩: ভেক্টর DB-তে আইনের ধারা খোঁজা ──
            with st.spinner("⚖️ সংশ্লিষ্ট আইনের ধারা অনুসন্ধান করা হচ্ছে..."):
                collection = load_vector_db()
                law_results = None
                if collection is not None:
                    try:
                        query_kwargs = {
                            "query_texts": [combined_query[:800]],
                            "n_results": top_k,
                            "include": ["documents", "metadatas", "distances"],
                        }
                        if pdf_domain != "all":
                            query_kwargs["where"] = {"domain": pdf_domain}
                        law_results = collection.query(**query_kwargs)
                    except Exception as e:
                        st.warning(f"⚠️ ভেক্টর DB অনুসন্ধানে সমস্যা: {e}")

            # ── ধাপ ৪: ফলাফল প্রদর্শন ──
            st.markdown("---")
            st.markdown("### 📋 বিশ্লেষণ ফলাফল")

            # ৪ক: PDF থেকে প্রাসঙ্গিক অংশ
            st.markdown("#### 📄 PDF-এর প্রাসঙ্গিক অংশসমূহ")
            if top_chunks:
                for ch in top_chunks:
                    pg = ch.get("page_number", "?")
                    sec = ch.get("section_title", "")
                    text_preview = ch.get("text", "")[:600]
                    header = f"পৃষ্ঠা {pg}" + (f" — {sec}" if sec else "")
                    with st.expander(f"📃 {header}", expanded=(top_chunks.index(ch) == 0)):
                        st.markdown(
                            f"<div class='statute-body' style='font-size:14px;'>{text_preview}{'...' if len(ch.get('text','')) > 600 else ''}</div>",
                            unsafe_allow_html=True,
                        )
            else:
                st.info("PDF থেকে প্রশ্নের সাথে সরাসরি মিলে এমন অংশ পাওয়া যায়নি। নিচে সম্পর্কিত আইনের ধারা দেখুন।")

            # ৪খ: সংশ্লিষ্ট আইনের ধারা
            st.markdown("#### ⚖️ সংশ্লিষ্ট আইনের ধারাসমূহ")
            if law_results and law_results.get("documents") and len(law_results["documents"][0]) > 0:
                docs = law_results["documents"][0]
                metas = law_results["metadatas"][0]
                distances = law_results["distances"][0]

                best_distance = distances[0]
                confidence_percent = round(max(0.0, 1.0 - (best_distance / 2.0)) * 100, 1)

                if confidence_percent < 20.0:
                    st.warning("⚠️ PDF-এর বিষয়বস্তুর সাথে নির্দিষ্ট ধারার পর্যাপ্ত মিল পাওয়া যায়নি। প্রশ্নটি আরও স্পষ্ট করুন।")
                else:
                    st.success(f"✅ সংশ্লিষ্ট ধারা পাওয়া গেছে (মিল: {confidence_percent:.0f}%)")
                    for i, (doc, meta) in enumerate(zip(docs, metas)):
                        sec_num = meta.get("section_number", "N/A")
                        sec_title = meta.get("section_title", "আইনি ধারা")
                        status = meta.get("legal_status", "Active")
                        amendment = meta.get("amendment_provenance", "")
                        domain_tag = meta.get("domain_bn", "আইনি ডোমেইন")
                        act_tag = meta.get("act_name", "বাংলাদেশ আইন")

                        card_class = "statute-card"
                        badge_html = "<span class='badge badge-active'>সক্রিয় (Active)</span>"
                        if "repeal" in str(status).lower() or "বিলুপ্ত" in str(status):
                            card_class += " repealed"
                            badge_html = "<span class='badge badge-repealed'>⚠️ বিলুপ্ত (Repealed)</span>"
                        elif "amend" in str(status).lower() or "সংশোধিত" in str(status):
                            card_class += " amended"
                            badge_html = "<span class='badge badge-amended'>🔄 সংশোধিত (Amended)</span>"

                        st.markdown(
                            f"""
                            <div class='{card_class}'>
                                <div style='display:flex; justify-content:space-between; align-items:center; margin-bottom:10px;'>
                                    <span style='font-size:12px; font-weight:700; color:#38bdf8; background:#1e293b; padding:4px 10px; border-radius:6px; border:1px solid #334155;'>
                                        🏛️ {domain_tag} | {act_tag}
                                    </span>
                                    <div>{badge_html}</div>
                                </div>
                                <h3 style='margin:4px 0 10px 0; font-size:18px; color:#f1f5f9;'>ধারা {sec_num}: {sec_title}</h3>
                                {"<div style='color:#94a3b8; font-size:13px; margin-bottom:12px;'>📜 <b>সূত্র ও সংশোধনী ইতিহাস:</b> " + amendment + "</div>" if amendment else ""}
                                <div class='statute-body'>
                                    {doc}
                                </div>
                            </div>
                            """,
                            unsafe_allow_html=True,
                        )

                    # অডিট লগ
                    log_audit_trail(
                        get_current_user_id(),
                        f"[PDF: {pdf_name}] {q_pdf}",
                        f"ধারা {metas[0].get('section_number','?')}: {metas[0].get('section_title','')}",
                        metas[0].get("legal_status", "Active"),
                    )
            else:
                if collection is None:
                    st.warning("⚠️ ভেক্টর ডেটাবেজ লোড হয়নি। আইনের ধারা দেখানো যাচ্ছে না। প্রথমে `03_vector_store.py` রান করুন।")
                else:
                    st.info("এই PDF-এর বিষয়বস্তুর সাথে সংশ্লিষ্ট কোনো ধারা পাওয়া যায়নি।")

            # ৪গ: পরামর্শমূলক সারসংক্ষেপ
            st.markdown("---")
            st.markdown("#### 💡 আইনি পরামর্শ")
            st.info(
                "📌 উপরে প্রদর্শিত ধারাগুলো শুধুমাত্র তথ্যপূর্ণ রেফারেন্স। "
                "আপনার নির্দিষ্ট পরিস্থিতিতে কোন ধারা প্রযোজ্য হবে তা নিশ্চিত করতে "
                "একজন আইনজীবীর পরামর্শ নিন। এই সিস্টেম আইনি মতামত নয়, "
                "আইনি তথ্য সহায়তা প্রদান করে।"
            )

with tab_audit:
    current_uid = get_current_user_id()
    current_role = get_current_user_role()

    if current_role == "admin":
        st.markdown("#### 📊 সার্বজনীন সিস্টেম অডিট ট্রেইল (Admin Audit View)")
        st.caption("অ্যাডমিন হিসেবে সিস্টেমের সমস্ত ব্যবহারকারীর আইনি অনুসন্ধানের হিস্ট্রি প্রদর্শিত হচ্ছে।")
    else:
        st.markdown("#### 📊 আমার অনুসন্ধানের রেকর্ড (Personal Audit History)")
        st.caption("আপনার একাউন্ট থেকে সম্পন্ন করা সমস্ত আইনি অনুসন্ধান ও সংশ্লিষ্ট ধারার রেকর্ড এখানে সংরক্ষিত রয়েছে।")

    logs = get_audit_trail(user_id=current_uid, role=current_role, limit=50)
    if logs:
        df = pd.DataFrame(logs)
        df.columns = [
            "লগ আইডি",
            "ব্যবহারকারী",
            "অনুসন্ধান প্রশ্ন",
            "রিট্রিভড ধারা",
            "আইনি স্ট্যাটাস",
            "সময়",
        ]
        st.dataframe(df, use_container_width=True)

        # CSV Export
        csv = df.to_csv(index=False).encode("utf-8")
        st.download_button(
            label="📥 আমার অডিট হিস্ট্রি CSV ডাউনলোড করুন",
            data=csv,
            file_name=f"audit_logs_{st.session_state['user'].get('email', 'user')}.csv",
            mime="text/csv",
            use_container_width=True,
        )
    else:
        st.info("আপনার একাউন্টে এখনও কোনো অনুসন্ধানের রেকর্ড সংরক্ষিত হয়নি।")