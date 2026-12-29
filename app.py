import base64
from datetime import datetime
import hashlib
import hmac
import json
import os
import sqlite3
import tempfile
from dateutil.relativedelta import relativedelta
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

LOGO_PATH = "data/tmf_logo.webp"
PAGE_ICON = LOGO_PATH if os.path.exists(LOGO_PATH) else "🏦"

st.set_page_config(
    page_title="Treasure Millions Finance - LMS",
    page_icon=PAGE_ICON,
    layout="wide",
)

DB_PATH = "data/tmf_database.db"

# ---------------------------------------------------------
# Hybrid Database Connector (Supabase PostgreSQL / SQLite Fallback)
# ---------------------------------------------------------
try:
    import psycopg2
    HAS_PG = True
except ImportError:
    HAS_PG = False

try:
    USE_PG = HAS_PG and ("DB_URL" in st.secrets)
except Exception:
    USE_PG = False


class PGCursorWrapper:
    def __init__(self, cur):
        self._cur = cur

    @property
    def lastrowid(self):
        try:
            return self._cur.fetchone()[0] if self._cur.description else None
        except Exception:
            return None

    def _convert_sql(self, sql: str) -> str:
        s = sql.replace("?", "%s")
        s = s.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY")
        if "INSERT OR REPLACE INTO system_settings" in s:
            s = (
                "INSERT INTO system_settings (setting_key, setting_value) "
                "VALUES (%s, %s) "
                "ON CONFLICT (setting_key) DO UPDATE SET setting_value = EXCLUDED.setting_value"
            )
        return s

    def execute(self, sql: str, params=None):
        s = self._convert_sql(sql)
        if params is not None:
            self._cur.execute(s, params)
        else:
            self._cur.execute(s)
        return self

    def executemany(self, sql: str, seq_of_params):
        s = self._convert_sql(sql)
        self._cur.executemany(s, seq_of_params)
        return self

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    @property
    def description(self):
        return self._cur.description


class PGConnWrapper:
    def __init__(self, dsn: str):
        self._conn = psycopg2.connect(dsn)

    def cursor(self):
        return PGCursorWrapper(self._conn.cursor())

    def execute(self, sql: str, params=None):
        cur = self.cursor()
        cur.execute(sql, params)
        return cur

    def commit(self):
        self._conn.commit()

    def close(self):
        return self._conn.close()

    # pd.read_sql_query() အတွက် PostgreSQL connection အစစ်ကို ပြန်ပေးရန်
    def __getattr__(self, name):
        return getattr(self._conn, name)


def get_db_conn():
    if USE_PG:
        return PGConnWrapper(st.secrets["DB_URL"])
    return sqlite3.connect(DB_PATH)



def get_logo_base64():
    if os.path.exists(LOGO_PATH):
        with open(LOGO_PATH, "rb") as f:
            return base64.b64encode(f.read()).decode("utf-8")
    return ""


LOGO_B64 = get_logo_base64()


# ---------------------------------------------------------
# User Authentication Helpers (SQLite + SHA-256 Hashing + HMAC Token)
# ---------------------------------------------------------
def hash_password(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


AUTH_SECRET = os.environ.get("TMF_AUTH_SECRET") or hashlib.sha256(
    f"TMF-LMS|{os.path.abspath(DB_PATH)}".encode("utf-8")
).hexdigest()


def make_auth_token(username: str, exp_ts: int) -> str:
    payload = f"{username}:{exp_ts}"
    sig = hmac.new(AUTH_SECRET.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{exp_ts}.{sig}"


def verify_auth_token(username: str, token: str):
    if not username or not token or "." not in token:
        return None
    exp_s, sig = token.split(".", 1)
    try:
        exp_ts = int(exp_s)
    except Exception:
        return None
    if int(datetime.now().timestamp()) > exp_ts:
        return None
    expected = hmac.new(
        AUTH_SECRET.encode("utf-8"), f"{username}:{exp_ts}".encode("utf-8"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None

    conn = get_db_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT username, role, is_active FROM users WHERE username=?",
        (username.strip(),),
    )
    row = cur.fetchone()
    conn.close()
    if row and row[2] == 1 and row[1] in ["maker", "checker", "admin"]:
        return {"username": row[0], "role": row[1]}
    return None


def create_sqlite_backup_bytes() -> bytes:
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        tmp_path = tmp.name
    try:
        src = get_db_conn()
        dst = sqlite3.connect(tmp_path)
        src.backup(dst)
        dst.close()
        src.close()
        with open(tmp_path, "rb") as f:
            return f.read()
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def init_users_table():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = get_db_conn()
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            username TEXT PRIMARY KEY,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL,
            full_name TEXT,
            is_active INTEGER DEFAULT 1,
            created_at TEXT
        )
        """
    )
    cur.execute("SELECT COUNT(*) FROM users")
    if cur.fetchone()[0] == 0:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
        defaults = [
            ("staff1", hash_password("123456"), "maker", "Staff 1", 1, now_str),
            ("manager", hash_password("tmf@2026"), "checker", "Manager", 1, now_str),
            ("admin", hash_password("tmf@2026"), "admin", "Admin (Maker & Checker)", 1, now_str),
        ]
        cur.executemany(
            "INSERT INTO users (username, password_hash, role, full_name, is_active, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            defaults,
        )
    else:
        cur.execute("UPDATE users SET role='admin' WHERE username='admin'")
    conn.commit()
    conn.close()


init_users_table()

MM_DIGITS = str.maketrans("၀၁၂၃၄၅၆၇၈၉", "0123456789")


def normalize_nrc(nrc: str) -> str:
    """Space ဖျက်၊ စာလုံးကြီးပြောင်း၊ မြန်မာဂဏန်းကို အင်္ဂလိပ်ဂဏန်းပြောင်းပြီး စစ်ရန်"""
    if not nrc:
        return ""
    return nrc.translate(MM_DIGITS).replace(" ", "").upper().strip()


AMOUNT_COLS = [
    "req_loan_amount",
    "req_market_value",
    "req_fsv",
    "loan_amount",
    "Total_Amount",
    "စုစုပေါင်း (MMK)",
    "principal_due",
    "interest_due",
    "total_due",
    "ending_balance",
    "dr_amount",
    "cr_principal",
    "cr_interest",
    "total_received",
    "opening_balance",
    "closing_balance",
    "Opening Balance",
    "Dr",
    "Cr",
    "Closing Balance",
    "principal_os",
    "overdue_principal",
    "overdue_interest",
    "total_overdue",
    "col_principal",
    "col_interest",
    "col_total",
    "အရင်း",
    "အတိုး",
    "စုစုပေါင်း",
    "လက်ကျန်အရင်း",
    "Principal O/S (MMK)",
    "Overdue Principal",
    "Overdue Interest",
    "Total Overdue",
    "အရင်း (Principal)",
    "အတိုး (Interest)",
    "စုစုပေါင်း (Total)",
]


def format_amounts_df(df: pd.DataFrame) -> pd.DataFrame:
    """DataFrame ထဲရှိ Amount column များအားလုံးကို 10,000,000.00 ပုံစံပြောင်းပေးရန်"""
    if df is None or df.empty:
        return df
    out = df.copy()
    for col in AMOUNT_COLS:
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce").apply(
                lambda x: f"{x:,.2f}" if pd.notna(x) else ""
            )
    return out


def parse_date_safe(val):
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return None
    s = str(val).strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%d-%m-%y", "%d-%m-%Y", "%d-%b-%y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s[:19], fmt).date()
        except Exception:
            pass
    return None


def classify_dpd(dpd: int) -> str:
    if dpd <= 0:
        return "Standard"
    elif dpd <= 30:
        return "Standard (Default)"
    elif dpd <= 60:
        return "Watch"
    elif dpd <= 90:
        return "Sub Standard"
    elif dpd <= 180:
        return "Doubtful (NPL)"
    else:
        return "Bad Debt (NPL)"


def log_audit(user: str, role: str, action: str, entity_type: str, entity_id: str, details: str = ""):
    """Process တိုင်းကို Audit Trail table ထဲတွင် အလိုအလျောက် မှတ်တမ်းတင်ရန်"""
    try:
        conn = get_db_conn()
        conn.execute(
            """
            INSERT INTO audit_trail (timestamp, username, role, action, entity_type, entity_id, details)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                str(user),
                str(role),
                str(action),
                str(entity_type),
                str(entity_id),
                str(details),
            ),
        )
        conn.commit()
        conn.close()
    except Exception:
        pass


def render_entity_audit_trail(entity_type: str, entity_id: str = "", title: str = "📜 Audit Trail (လုပ်ဆောင်မှု မှတ်တမ်း)"):
    """သက်ဆိုင်ရာ CIF / Loan Application / Loan / Collection အောက်တွင် Audit Trail ကို တိုက်ရိုက်ပြသရန်"""
    try:
        conn = get_db_conn()
        if entity_id:
            df = pd.read_sql_query(
                """
                SELECT timestamp AS 'အချိန်', username AS 'User', role AS 'Role',
                       action AS 'လုပ်ဆောင်ချက်', entity_id AS 'ID', details AS 'အသေးစိတ်'
                FROM audit_trail
                WHERE entity_type=? AND entity_id=?
                ORDER BY audit_id DESC
                """,
                conn,
                params=(entity_type, str(entity_id)),
            )
        else:
            df = pd.read_sql_query(
                """
                SELECT timestamp AS 'အချိန်', username AS 'User', role AS 'Role',
                       action AS 'လုပ်ဆောင်ချက်', entity_id AS 'ID', details AS 'အသေးစိတ်'
                FROM audit_trail
                WHERE entity_type=?
                ORDER BY audit_id DESC
                LIMIT 50
                """,
                conn,
                params=(entity_type,),
            )
        conn.close()
        with st.expander(f"{title} ({len(df)})", expanded=False):
            if df.empty:
                st.caption("မှတ်တမ်း မရှိသေးပါ။")
            else:
                st.dataframe(df, use_container_width=True, hide_index=True)
    except Exception:
        pass


def verify_login(username: str, password: str):
    conn = get_db_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT username, password_hash, role, is_active FROM users WHERE username=?",
        (username.strip(),),
    )
    row = cur.fetchone()
    conn.close()
    if row and row[3] == 1 and row[1] == hash_password(password):
        return {"username": row[0], "role": row[2]}
    return None


# ---------------------------------------------------------
# Login Security (HMAC-SHA256 Signed Token — No role in URL)
# ---------------------------------------------------------
if "logged_in" not in st.session_state:
    qp_user = st.query_params.get("u", "")
    qp_token = st.query_params.get("t", "")
    token_user = verify_auth_token(qp_user, qp_token)
    if token_user:
        st.session_state["logged_in"] = True
        st.session_state["current_user"] = token_user["username"]
        st.session_state["current_role"] = token_user["role"]
    else:
        st.session_state["logged_in"] = False
        st.session_state["current_user"] = ""
        st.session_state["current_role"] = ""

if not st.session_state["logged_in"]:
    watermark_css = ""
    if LOGO_B64:
        watermark_css = f"""
        .stApp::before {{
            content: "";
            position: fixed;
            inset: 0;
            background-image: url("data:image/webp;base64,{LOGO_B64}");
            background-repeat: repeat;
            background-size: 220px auto;
            background-position: center;
            opacity: 0.08;
            filter: brightness(0) invert(1);
            pointer-events: none;
            z-index: 0;
        }}
        .block-container {{
            position: relative;
            z-index: 1;
        }}
        """

    st.markdown(
        f"""
        <style>
        .stApp {{ background-color: #6b0f1a; }}
        {watermark_css}
        .block-container {{ max-width: 420px; padding-top: 5rem; }}
        [data-testid="stForm"] {{ border: none; background: transparent; padding: 0; }}
        div[data-baseweb="input"] {{
            border: 2px solid #f5d0d4 !important;
            border-radius: 10px !important;
            background-color: #ffffff !important;
        }}
        div[data-baseweb="input"] input {{ color: #4a0a11 !important; font-size: 16px !important; }}
        div[data-testid="stCheckbox"] label span {{ color: #ffffff !important; }}
        button[kind="primaryFormSubmit"] {{
            width: 100%;
            background-color: #ffffff !important;
            color: #6b0f1a !important;
            border: none !important;
            border-radius: 10px !important;
            font-size: 18px !important;
            font-weight: 700 !important;
            letter-spacing: 1px;
            padding: 0.55rem 1rem !important;
            margin-top: 0.5rem;
        }}
        button[kind="primaryFormSubmit"]:hover {{ background-color: #f5d0d4 !important; }}
        </style>
        """,
        unsafe_allow_html=True,
    )

    logo_img_html = (
        f'<img src="data:image/webp;base64,{LOGO_B64}" '
        'style="width:200px; height:auto; margin-bottom:14px; filter:brightness(0) invert(1);" />'
        if LOGO_B64
        else ""
    )

    login_header_html = (
        '<div style="text-align:center; margin-bottom:28px; display:flex; flex-direction:column; align-items:center;">'
        f"{logo_img_html}"
        '<div style="color:#ffffff; font-weight:800; font-size:40px; line-height:1.15; letter-spacing:1.5px; white-space:nowrap;">'
        "Treasure Millions Finance"
        "</div>"
        '<div style="color:#f5d0d4; font-weight:600; font-size:20px; line-height:1.3; margin-top:6px;">'
        "Loan Management System"
        "</div>"
        "</div>"
    )
    st.markdown(login_header_html, unsafe_allow_html=True)

    with st.form("login_form"):
        username = st.text_input("Username", placeholder="Username", label_visibility="collapsed")
        password = st.text_input("Password", type="password", placeholder="Password", label_visibility="collapsed")
        col_r, col_f = st.columns(2)
        with col_r:
            st.checkbox("Remember me", value=False)
        with col_f:
            st.markdown(
                "<div style='text-align:right; color:#f5d0d4; font-size:13px; padding-top:6px;'>Forgot password?</div>",
                unsafe_allow_html=True,
            )
        login_btn = st.form_submit_button("LOGIN", type="primary")
        if login_btn:
            user_info = verify_login(username, password)
            if user_info:
                exp_ts = int(datetime.now().timestamp()) + (12 * 3600)
                st.session_state["logged_in"] = True
                st.session_state["current_user"] = user_info["username"]
                st.session_state["current_role"] = user_info["role"]
                st.query_params["u"] = user_info["username"]
                st.query_params["t"] = make_auth_token(user_info["username"], exp_ts)
                if "r" in st.query_params:
                    del st.query_params["r"]
                log_audit(user_info["username"], user_info["role"], "LOGIN", "User", user_info["username"], "User logged in")
                st.rerun()
            else:
                st.error("Username / Password မှားယွင်းနေပါသည် (သို့) Account ပိတ်ထားပါသည်။")

    st.markdown(
        """
        <div style="text-align:center; margin-top:34px; padding:12px 16px; border-top:1px solid rgba(255,255,255,0.28); background:rgba(255,255,255,0.08); border-radius:10px;">
            <div style="color:#ffffff; font-size:14.5px; font-weight:700; letter-spacing:0.6px; margin-bottom:4px;">
                Developed by <span style="color:#fde68a; font-size:15.5px; font-weight:800;">Thu Yain Tun</span>
            </div>
            <div style="color:#ffffff; opacity:0.95; font-size:12.5px; font-weight:500; letter-spacing:0.3px;">
                © 2026 Treasure Millions Finance Co., Ltd. &nbsp;•&nbsp; <span style="background:rgba(255,255,255,0.18); padding:1px 7px; border-radius:6px; font-weight:700;">v1.0</span>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.stop()


CURRENT_USER = st.session_state["current_user"]
CURRENT_ROLE = st.session_state["current_role"]
IS_MAKER = CURRENT_ROLE in ["maker", "admin"]
IS_CHECKER = CURRENT_ROLE in ["checker", "admin"]
IDLE_TIMEOUT_SECONDS = 60 * 60  # စမ်းချင်ရင် 30 (စက္ကန့် ၃၀) လို့ ခဏပြောင်းကြည့်ပါ

now_ts = int(datetime.now().timestamp())

# အသုံးပြုသူက ခလုတ်နှိပ်/Page ပြောင်းချိန်တိုင်း last_activity_ts ကို အသစ်မှတ်မည်
if "last_activity_ts" not in st.session_state:
    st.session_state["last_activity_ts"] = now_ts


def check_and_logout_if_idle():
    cur_ts = int(datetime.now().timestamp())
    last_active = st.session_state.get("last_activity_ts", cur_ts)
    if (cur_ts - last_active) > IDLE_TIMEOUT_SECONDS:
        log_audit(
            CURRENT_USER,
            CURRENT_ROLE,
            "AUTO_LOGOUT",
            "User",
            CURRENT_USER,
            f"Session expired after {IDLE_TIMEOUT_SECONDS}s idle",
        )
        st.session_state["logged_in"] = False
        st.session_state["current_user"] = ""
        st.session_state["current_role"] = ""
        st.session_state.pop("last_activity_ts", None)
        st.query_params.clear()
        st.rerun(scope="app")


# ၁) Page အသစ်ပြောင်း/ခလုတ်နှိပ်ချိန်မှာ စစ်မည်
check_and_logout_if_idle()
st.session_state["last_activity_ts"] = now_ts


# ၂) ဘာမှမထိဘဲ ထိုင်နေလည်း ၁၀ စက္ကန့်တစ်ခါ သူ့အလိုလို စစ်ပြီး Logout ထုတ်ပေးမည်
@st.fragment(run_every=10)
def idle_watchdog():
    check_and_logout_if_idle()


idle_watchdog()


# ---------------------------------------------------------
# Dashboard CSS (Clean Light Banking UI + Left-Aligned Sidebar)
# ---------------------------------------------------------
st.markdown(
    """
    <style>
    section[data-testid="stSidebar"] {
        background-color: #eef2f6;
        border-right: 1px solid #cbd5e1;
        min-width: 245px !important;
        max-width: 265px !important;
    }
    section[data-testid="stSidebar"] .block-container {
        padding: 0.75rem 0.65rem 1.25rem 0.65rem !important;
    }

    section[data-testid="stSidebar"] [data-testid="stExpander"] {
        border: none !important;
        border-bottom: 1px solid #dde4ec !important;
        border-radius: 0 !important;
        background: transparent !important;
        margin-bottom: 2px !important;
    }
    section[data-testid="stSidebar"] [data-testid="stExpander"] summary {
        padding: 5px 4px !important;
        min-height: 28px !important;
        font-size: 12.5px !important;
        font-weight: 700 !important;
        color: #1e293b !important;
    }
    section[data-testid="stSidebar"] [data-testid="stExpanderDetails"] {
        padding: 0 0 4px 12px !important;
        border-left: 1px solid #cbd5e1 !important;
        margin-left: 8px !important;
    }

    section[data-testid="stSidebar"] .stButton > button {
        display: flex !important;
        justify-content: flex-start !important;
        align-items: center !important;
        text-align: left !important;
        width: 100% !important;
        border: none !important;
        border-radius: 4px !important;
        padding: 4px 8px !important;
        min-height: 28px !important;
        height: auto !important;
        margin: 1px 0 !important;
        font-size: 12.5px !important;
        font-weight: 500 !important;
        line-height: 1.3 !important;
        box-shadow: none !important;
        background: transparent !important;
        color: #334155 !important;
    }
    section[data-testid="stSidebar"] .stButton > button > div,
    section[data-testid="stSidebar"] .stButton > button [data-testid="stMarkdownContainer"],
    section[data-testid="stSidebar"] .stButton > button p {
        text-align: left !important;
        width: 100% !important;
        margin: 0 !important;
        justify-content: flex-start !important;
    }
    section[data-testid="stSidebar"] .stButton > button:hover {
        background-color: #dce6f1 !important;
        color: #6b0f1a !important;
    }
    section[data-testid="stSidebar"] .stButton > button[kind="primary"] {
        background-color: #6b0f1a !important;
        color: #ffffff !important;
        font-weight: 600 !important;
    }

    .kpi-card {
        padding: 16px 18px;
        border-radius: 14px;
        margin-bottom: 6px;
        box-shadow: 0 2px 6px rgba(15, 23, 42, 0.04);
    }
    .kpi-title { font-size: 13px; font-weight: 600; color: #475569; margin-bottom: 6px; }
    .kpi-value { font-size: 26px; font-weight: 800; color: #0f172a; margin: 0; }
    .kpi-sub { font-size: 12px; color: #64748b; margin-top: 4px; }
    .card-blue { background: linear-gradient(135deg, #e0f2fe 0%, #bae6fd 100%); }
    .card-pink { background: linear-gradient(135deg, #fce7f3 0%, #fbcfe8 100%); }
    .card-amber { background: linear-gradient(135deg, #fef3c7 0%, #fde68a 100%); }
    .card-green { background: linear-gradient(135deg, #dcfce7 0%, #bbf7d0 100%); }
    [data-testid="stMetricValue"] { font-size: 18px !important; font-weight: 700 !important; }
    [data-testid="stMetricLabel"] { font-size: 12.5px !important; }

    .ledger-card {
        background: #f8fafc;
        border: 1px solid #cbd5e1;
        border-radius: 10px;
        padding: 14px 18px;
        margin-bottom: 14px;
    }
    .ledger-table {
        width: 480px;
        max-width: 100%;
        border-collapse: collapse;
        font-size: 14px;
    }
    .ledger-table td {
        border: 1px solid #cbd5e1;
        padding: 6px 12px;
    }
    .ledger-table td.lbl {
        background: #dbeafe;
        font-weight: 700;
        color: #0f172a;
        width: 48%;
    }
    .ledger-table td.val {
        background: #ffffff;
        font-weight: 600;
        color: #1e293b;
        text-align: center;
    }
    .ledger-table td.val-amt {
        background: #ffffff;
        font-weight: 700;
        color: #0f172a;
        text-align: right;
    }
    .ledger-table tr.hi td.val {
        background: #fef3c7;
        font-weight: 800;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


# ---------------------------------------------------------
# Product, Collateral & CBM Annex Configuration
# ---------------------------------------------------------
PRODUCT_CONFIG = {
    "Hire Purchase": {
        "method": "EMI",
        "terms": {
            "3 Yr (36 Months)": {"months": 36, "rate": 24.0, "service_pct": 1.0},
            "4 Yr (48 Months)": {"months": 48, "rate": 25.0, "service_pct": 1.0},
            "5 Yr (60 Months)": {"months": 60, "rate": 26.0, "service_pct": 1.0},
        },
        "has_down_payment": True,
        "down_payments": ["40%", "50%"],
        "sale_commission_pct": 1.0,
    },
    "Staff Loan": {
        "method": "EMI",
        "terms": {
            "1.5 Yr (18 Months)": {"months": 18, "rate": 18.0, "service_pct": 1.0},
        },
        "has_down_payment": False,
        "sale_commission_pct": 0.0,
    },
    "Business Loan": {
        "method": "BULLET",
        "terms": {
            "1 Yr (12 Months)": {"months": 12, "rate": 24.0, "service_pct": 1.0},
            "2 Yr (24 Months)": {"months": 24, "rate": 26.0, "service_pct": 2.0},
            "3 Yr (36 Months)": {"months": 36, "rate": 28.0, "service_pct": 3.0},
        },
        "has_down_payment": False,
        "sale_commission_pct": 0.0,
    },
    "SME Financing (Secured)": {
        "method": "BULLET",
        "terms": {"1 Yr (12 Months)": {"months": 12, "rate": 18.0, "service_pct": 1.0}},
        "has_down_payment": False,
        "sale_commission_pct": 0.0,
    },
    "SME Financing (Unsecured)": {
        "method": "BULLET",
        "terms": {"1 Yr (12 Months)": {"months": 12, "rate": 24.0, "service_pct": 1.0}},
        "has_down_payment": False,
        "sale_commission_pct": 0.0,
    },
    "Agri Financing (Secured)": {
        "method": "BULLET",
        "terms": {"1 Yr (12 Months)": {"months": 12, "rate": 18.0, "service_pct": 1.0}},
        "has_down_payment": False,
        "sale_commission_pct": 0.0,
    },
    "Agri Financing (Unsecured)": {
        "method": "BULLET",
        "terms": {"1 Yr (12 Months)": {"months": 12, "rate": 24.0, "service_pct": 1.0}},
        "has_down_payment": False,
        "sale_commission_pct": 0.0,
    },
    "Invoice Financing": {
        "method": "BULLET",
        "terms": {
            "3 Months": {"months": 3, "rate": 24.0, "service_pct": 1.0},
            "4 Months": {"months": 4, "rate": 24.0, "service_pct": 1.0},
            "5 Months": {"months": 5, "rate": 24.0, "service_pct": 1.0},
            "6 Months": {"months": 6, "rate": 24.0, "service_pct": 1.0},
        },
        "has_down_payment": False,
        "sale_commission_pct": 0.0,
    },
    "Project Loan": {
        "method": "BULLET",
        "terms": {
            "1 Yr (12 Months)": {"months": 12, "rate": 28.0, "service_pct": 1.0},
            "2 Yr (24 Months)": {"months": 24, "rate": 28.0, "service_pct": 2.0},
            "3 Yr (36 Months)": {"months": 36, "rate": 28.0, "service_pct": 3.0},
            "4 Yr (48 Months)": {"months": 48, "rate": 28.0, "service_pct": 4.0},
            "5 Yr (60 Months)": {"months": 60, "rate": 28.0, "service_pct": 5.0},
        },
        "has_down_payment": False,
        "sale_commission_pct": 0.0,
    },
}

PRODUCT_PREFIX = {
    "Hire Purchase": "HP",
    "Staff Loan": "SL",
    "Business Loan": "BL",
    "SME Financing (Secured)": "SMES",
    "SME Financing (Unsecured)": "SMEU",
    "Agri Financing (Secured)": "AGRS",
    "Agri Financing (Unsecured)": "AGRU",
    "Invoice Financing": "INV",
    "Project Loan": "PRJ",
}

COLLATERAL_TYPES = [
    "Vehicle / Machinery (HP)",
    "Land & Building",
    "Gold / Jewelry",
    "Fixed Deposit / Cash",
    "Salary / Personal Guarantee",
    "Invoice / Receivable",
    "Unsecured (None)",
]

COLLECTION_CHANNELS = [
    "AYA YGN TMF (SS) - 40036198038",
    "AYA YGN TMF (SC) - 10004723661",
    "AYA YGN TMF (NS) - 20030373046",
    "AYA YGN TMF (NC) - 10004723650",
    "AYA YGN TMF (SS) - 40037292728",
    "AYA YGN TMF (SC) - 10004777442",
    "A Bank YGN TMF Spe (Saving) - 049053",
    "A Bank YGN TMF Spe (Current) - 039383",
    "A Bank YGN TMF (Saving) - 015760",
    "A Bank YGN TMF (Current) - 030783",
    "UAB YGN TMF (SS) - 027070100005134",
    "UAB YGN TMF (SC) - 027010100013739",
]

SECTOR_ROWS_P1 = [
    (1, "စိုက်ပျိုးရေးကဏ္ဍ"),
    (2, "မွေးမြူရေးကဏ္ဍ"),
    (3, "စက်မှုနှင့်ကုန်ထုတ်လုပ်မှုကဏ္ဍ (စက်ရုံ/အလုပ်ရုံ၊ ဆေးဝါး၊ စားသောက်ကုန်၊ အဝတ်အထည်စသည်ဖြင့်)"),
    (4, "ကုန်သွယ်မှုကဏ္ဍ"),
    (5, "သယ်ယူပို့ဆောင်ရေးကဏ္ဍ"),
    (6, "ဆောက်လုပ်ရေးကဏ္ဍ"),
    (7, "ခရီးသွားကဏ္ဍ"),
    (8, "ဝန်ဆောင်မှုကဏ္ဍ (ကျန်းမာရေး၊ ပညာရေး၊ ပုံနှိပ်လုပ်ငန်းစသည်ဖြင့်)"),
    (9, "စွမ်းအင်ကဏ္ဍ (စက်သုံးဆီ၊ ဆိုလာစသည်ဖြင့်)"),
    (10, "အသေးစား၊ အငယ်စားနှင့် အလတ်စား စီးပွားရေးလုပ်ငန်း (SME ကဏ္ဍ)"),
    (11, "ဝန်ထမ်းချေးငွေ"),
    (12, "အိမ်ရာချေးငွေ"),
    (13, "အထွေထွေ"),
]
SECTOR_LABELS_P1 = [label for _, label in SECTOR_ROWS_P1]

DEFAULT_PRODUCT_SECTOR = {
    "Staff Loan": "ဝန်ထမ်းချေးငွေ",
    "Invoice Financing": "ကုန်သွယ်မှုကဏ္ဍ",
    "Project Loan": "ဆောက်လုပ်ရေးကဏ္ဍ",
    "SME Financing (Secured)": "အသေးစား၊ အငယ်စားနှင့် အလတ်စား စီးပွားရေးလုပ်ငန်း (SME ကဏ္ဍ)",
    "SME Financing (Unsecured)": "အသေးစား၊ အငယ်စားနှင့် အလတ်စား စီးပွားရေးလုပ်ငန်း (SME ကဏ္ဍ)",
    "Agri Financing (Secured)": "စိုက်ပျိုးရေးကဏ္ဍ",
    "Agri Financing (Unsecured)": "စိုက်ပျိုးရေးကဏ္ဍ",
}


def get_default_sector_for_product(product_name: str) -> str:
    return DEFAULT_PRODUCT_SECTOR.get(product_name, "အထွေထွေ")


def resolve_sector_p1(loan_row: dict, app_row: dict) -> str:
    explicit = str(loan_row.get("sector_mmcb") or app_row.get("sector_mmcb") or "").strip()
    if explicit in SECTOR_LABELS_P1:
        return explicit
    prod = str(loan_row.get("loan_product") or "").lower()
    if "staff loan" in prod:
        return "ဝန်ထမ်းချေးငွေ"
    if "sme" in prod:
        return "အသေးစား၊ အငယ်စားနှင့် အလတ်စား စီးပွားရေးလုပ်ငန်း (SME ကဏ္ဍ)"
    if "agri" in prod:
        return "စိုက်ပျိုးရေးကဏ္ဍ"
    if "invoice" in prod:
        return "ကုန်သွယ်မှုကဏ္ဍ"
    if "project" in prod:
        return "ဆောက်လုပ်ရေးကဏ္ဍ"
    return "အထွေထွေ"


COLLATERAL_ROWS_P2 = [
    (1, "မြေနှင့် အဆောက်အအုံ"),
    (2, "ရွှေသား"),
    (3, "ဘဏ်ငွေစာရင်း"),
    (4, "အပေါင် (အိမ်၊ တိုက်ခန်းစသည်ဖြင့်)"),
    (5, "စက်ပစ္စည်း (လယ်ယာသုံးစက်ကိရိယာ၊ မီးစက်စသည်ဖြင့်)"),
    (6, "ကား (မော်တော်ကား၊ အငှားကား/တက္ကစီစသည်ဖြင့်)"),
    (7, "ယာဉ် (နှစ်ဘီး၊ သုံးဘီးစသည်ဖြင့်)"),
    (8, "လျှပ်စစ်ပစ္စည်း (မိုဘိုင်းဖုန်း၊ ကွန်ပျူတာ၊ ရေခဲသေတ္တာစသည်ဖြင့်)"),
    (9, "အစုရှယ်ယာ၊ ငွေချေးသက်သေခံလက်မှတ်နှင့် အစိုးရငွေတိုက်စာချုပ်များ"),
    (10, "လူပုဂ္ဂိုလ်နှင့် အဖွဲ့အစည်းအာမခံ"),
    (11, "အာမခံမဲ့"),
    (12, "အထွေထွေ"),
]


def map_collateral_to_p2(col_type: str) -> str:
    s = str(col_type or "").lower()
    if "vehicle" in s or "hp" in s:
        return "ကား (မော်တော်ကား၊ အငှားကား/တက္ကစီစသည်ဖြင့်)"
    if "land" in s or "building" in s:
        return "မြေနှင့် အဆောက်အအုံ"
    if "gold" in s:
        return "ရွှေသား"
    if "deposit" in s or "cash" in s:
        return "ဘဏ်ငွေစာရင်း"
    if "salary" in s or "guarantee" in s:
        return "လူပုဂ္ဂိုလ်နှင့် အဖွဲ့အစည်းအာမခံ"
    if "unsecured" in s:
        return "အာမခံမဲ့"
    return "အထွေထွေ"


MSME_OPTIONS = ["-", "မရှိ", "အသေးစား (Micro)", "အငယ်စား (Small)", "အလတ်စား (Medium)"]
RELATED_PARTY_OPTIONS = ["မရှိ", "ရှိ"]

DOC_FEE = 5000.00
STAMP_DUTY_PCT = 0.5

# ---------------------------------------------------------
# Myanmar Labels for Checker Queue & Forms
# ---------------------------------------------------------
CIF_FIELD_LABELS = {
    "id": "စာရင်းအမှတ် (Record ID)",
    "customer_code": "Customer ID",
    "aml_cft_checked": "AML/CFT စစ်ဆေးပြီး",
    "kyc_checked": "KYC စစ်ဆေးပြီး",
    "full_name": "အမည်အပြည့်အစုံ",
    "father_name": "အဖအမည်",
    "nrc_passport": "NRC / Passport အမှတ်",
    "dob": "မွေးသက္ကရာဇ်",
    "marital_status": "အိမ်ထောင် ရှိ/မရှိ",
    "phone_mobile": "ဖုန်းနံပါတ် (Mobile)",
    "phone_viber": "ဖုန်းနံပါတ် (Viber)",
    "email": "Email Address",
    "house_type": "နေထိုင်သည့်အိမ်အမျိုးအစား",
    "current_addr": "လက်ရှိနေရပ်လိပ်စာ",
    "permanent_addr": "အမြဲတမ်းနေရပ်လိပ်စာ",
    "job_type": "အလုပ်အကိုင်အမျိုးအစား",
    "emp_type": "ဝန်ထမ်းအမျိုးအစား (အစိုးရ/ပုဂ္ဂလိက)",
    "emp_name": "အလုပ်ရှင် / ကုမ္ပဏီ / ဌာနအမည်",
    "emp_office_addr": "ရုံးလိပ်စာ",
    "emp_position": "ရာထူး",
    "emp_dept": "ဌာန",
    "emp_service_years": "လုပ်သက်",
    "emp_salary": "လုပ်ခတစ်လစာ",
    "biz_name": "မှတ်ပုံတင်ထားသည့် လုပ်ငန်းအမည်",
    "biz_type": "လုပ်ငန်းအမျိုးအစား",
    "biz_license": "လုပ်ငန်းလိုင်စင်အမှတ်",
    "biz_years": "လုပ်ငန်းဆောင်ရွက်ခဲ့သည့် နှစ်ပေါင်း",
    "biz_staff_count": "ဝန်ထမ်းဦးရေ",
    "biz_annual_profit": "တစ်နှစ်အသားတင်အမြတ်",
    "status": "အခြေအနေ (Status)",
    "created_by": "ဖြည့်သွင်းသူ (Maker)",
}

APP_FIELD_LABELS = {
    "app_id": "လျှောက်လွှာအမှတ် (App ID)",
    "applicant_code": "လျှောက်ထားသူ (Customer ID)",
    "applicant_name": "လျှောက်ထားသူအမည်",
    "co_applicant_code": "ပူးတွဲလျှောက်ထားသူ (Customer ID)",
    "co_applicant_name": "ပူးတွဲလျှောက်ထားသူအမည်",
    "g1_code": "အာမခံသူ (၁) (Customer ID)",
    "g1_name": "အာမခံသူ (၁) အမည်",
    "g2_code": "အာမခံသူ (၂) (Customer ID)",
    "g2_name": "အာမခံသူ (၂) အမည်",
    "req_loan_product": "လျှောက်ထားသည့် ချေးငွေအမျိုးအစား",
    "sector_mmcb": "လုပ်ငန်းကဏ္ဍ (ပူးတွဲ - ၁)",
    "msme_category": "MSMEs အမျိုးအစား",
    "related_party_flag": "ဆက်နွယ်သူ (ရှိ/မရှိ)",
    "capital_excess_flag": "အဓိကမတည် ၁၀% ကျော်",
    "req_loan_amount": "လျှောက်ထားသည့် ချေးငွေပမာဏ (MMK)",
    "req_loan_term": "ချေးယူလိုသည့် သက်တမ်း",
    "req_collateral_type": "အာမခံအမျိုးအစား",
    "req_collateral_desc": "အာမခံပစ္စည်း အသေးစိတ်",
    "req_collateral_addr": "အာမခံလိပ်စာ (Collateral Address)",
    "req_market_value": "အာမခံပစ္စည်း ကာလပေါက်ဈေး (Market Value)",
    "req_fsv": "အတင်းအကျပ်ရောင်းချဈေး (FSV)",
    "ext_bank_name": "အခြားဘဏ်/အဖွဲ့အစည်းအမည်",
    "ext_loan_type": "အခြားချေးငွေအမျိုးအစား",
    "ext_loan_amount": "အခြားချေးငွေပမာဏ",
    "ext_monthly_pay": "လစဉ်ပေးသွင်းရသည့်ငွေ",
    "ext_balance": "ချေးငွေလက်ကျန်ပမာဏ",
    "ext_collateral": "ပေးအပ်ထားသည့် အာမခံပစ္စည်း",
    "status": "အခြေအနေ (Status)",
    "created_by": "ဖြည့်သွင်းသူ (Maker)",
    "created_at": "လျှောက်ထားသည့်ရက်စွဲ",
}

LOAN_FIELD_LABELS = {
    "loan_id": "ချေးငွေအမှတ် (Loan ID)",
    "app_id": "လျှောက်လွှာအမှတ် (App ID)",
    "loan_ac_no": "ချေးငွေစာရင်းအမှတ် (Loan A/C No.)",
    "approve_date": "ခွင့်ပြုရက်စွဲ (Approval Date)",
    "customer_id": "Customer ID",
    "customer_name": "လျှောက်ထားသူအမည်",
    "loan_product": "ချေးငွေအမျိုးအစား (Loan Product)",
    "sector_mmcb": "လုပ်ငန်းကဏ္ဍ (ပူးတွဲ - ၁)",
    "msme_category": "MSMEs အမျိုးအစား",
    "related_party_flag": "ဆက်နွယ်သူ (ရှိ/မရှိ)",
    "capital_excess_flag": "အဓိကမတည် ၁၀% ကျော်",
    "disbursement_date": "ငွေထုတ်ရက်စွဲ (Disbursement Date)",
    "maturity_date": "သက်တမ်းပြည့်ရက်စွဲ (Maturity Date)",
    "loan_amount": "ခွင့်ပြုချေးငွေပမာဏ (MMK)",
    "interest_rate_monthly": "လစဉ်အတိုးနှုန်း (%)",
    "tenor_months": "သက်တမ်း (လ)",
    "interest_method": "အတိုးတွက်ချက်မှုပုံစံ",
    "collateral_type": "အာမခံအမျိုးအစား",
    "collateral_desc": "အာမခံပစ္စည်း အသေးစိတ်",
    "collateral_addr": "အာမခံလိပ်စာ (Collateral Address)",
    "status": "အခြေအနေ (Status)",
    "created_by": "ဖြည့်သွင်းသူ (Maker)",
}


# ---------------------------------------------------------
# Database Setup & Auto-Migration (CIF + Edit Requests + Audit Trail + Collections)
# ---------------------------------------------------------
def ensure_column(cursor, table_name, col_name, col_def):
    if USE_PG:
        cursor.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name=%s",
            (table_name,),
        )
        existing = [row[0] for row in cursor.fetchall()]
    else:
        cursor.execute(f"PRAGMA table_info({table_name})")
        existing = [row[1] for row in cursor.fetchall()]
    if existing and col_name not in existing:
        cursor.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}")


def generate_next_customer_code(cursor):
    cursor.execute(
        "SELECT customer_code FROM customers WHERE customer_code LIKE 'C-%' ORDER BY customer_code DESC LIMIT 1"
    )
    row = cursor.fetchone()
    if not row or not row[0]:
        return "C-00001"
    try:
        num = int(row[0].split("-")[1]) + 1
    except Exception:
        num = 1
    return f"C-{num:05d}"


def generate_next_app_id():
    try:
        conn = get_db_conn()
        row = conn.execute(
            "SELECT app_id FROM loan_applications WHERE app_id LIKE 'APP-%' ORDER BY app_id DESC LIMIT 1"
        ).fetchone()
        conn.close()
        if not row or not row[0]:
            return "APP-00001"
        return f"APP-{int(row[0].split('-')[1]) + 1:05d}"
    except Exception:
        return "APP-00001"


def generate_and_save_schedule(cursor, loan_row):
    loan_id = loan_row["loan_id"]
    loan_ac_no = loan_row["loan_ac_no"]
    customer_name = loan_row["customer_name"]
    loan_amount = float(loan_row["loan_amount"])
    monthly_rate = float(loan_row["interest_rate_monthly"]) / 100.0
    months = int(loan_row["tenor_months"])
    method = str(loan_row["interest_method"])

    cursor.execute("DELETE FROM repayment_schedule WHERE loan_id=?", (loan_id,))

    try:
        start_date = datetime.strptime(str(loan_row["disbursement_date"]), "%d-%m-%y")
    except Exception:
        start_date = datetime.today()

    if "EMI" in method:
        emi_raw = (
            loan_amount
            * (monthly_rate * (1 + monthly_rate) ** months)
            / ((1 + monthly_rate) ** months - 1)
        )
        balance = round(loan_amount, 2)

        for i in range(1, months + 1):
            due_date = (start_date + relativedelta(months=i)).strftime("%Y-%m-%d")
            interest_amt = round(balance * monthly_rate, 2)

            if i < months:
                principal_amt = round(emi_raw - interest_amt, 2)
                total_amt = round(principal_amt + interest_amt, 2)
                balance = round(balance - principal_amt, 2)
            else:
                principal_amt = round(balance, 2)
                total_amt = round(principal_amt + interest_amt, 2)
                balance = 0.00

            cursor.execute(
                """
                INSERT INTO repayment_schedule (
                    loan_id, loan_ac_no, customer_name, installment_no,
                    due_date, principal_due, interest_due, total_due, ending_balance, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Unpaid')
                """,
                (
                    loan_id, loan_ac_no, customer_name, i, due_date,
                    principal_amt, interest_amt, total_amt, balance,
                ),
            )
    else:
        monthly_interest = loan_amount * monthly_rate
        for i in range(1, months + 1):
            due_date = (start_date + relativedelta(months=i)).strftime("%Y-%m-%d")
            interest_amt = monthly_interest
            if i < months:
                principal_amt = 0.00
                total_amt = interest_amt
                balance = loan_amount
            else:
                principal_amt = loan_amount
                total_amt = interest_amt + principal_amt
                balance = 0.00
            cursor.execute(
                """
                INSERT INTO repayment_schedule (
                    loan_id, loan_ac_no, customer_name, installment_no,
                    due_date, principal_due, interest_due, total_due, ending_balance, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Unpaid')
                """,
                (
                    loan_id, loan_ac_no, customer_name, i, due_date,
                    round(principal_amt, 2), round(interest_amt, 2),
                    round(total_amt, 2), round(balance, 2),
                ),
            )


def init_db():
    conn = get_db_conn()
    cursor = conn.cursor()

    if not USE_PG:
        cursor.execute("PRAGMA table_info(customers)")
        c_cols = [row[1] for row in cursor.fetchall()]
        if c_cols and "nrc_passport" not in c_cols:
            backup_name = f"customers_old_{datetime.now().strftime('%Y%m%d%H%M%S')}"
            cursor.execute(f"ALTER TABLE customers RENAME TO {backup_name}")

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS customers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_code TEXT UNIQUE,
            aml_cft_checked INTEGER DEFAULT 0,
            kyc_checked INTEGER DEFAULT 0,
            full_name TEXT NOT NULL,
            father_name TEXT,
            nrc_passport TEXT NOT NULL,
            dob TEXT,
            marital_status TEXT,
            phone_mobile TEXT,
            phone_viber TEXT,
            email TEXT,
            house_type TEXT,
            current_addr TEXT,
            permanent_addr TEXT,
            job_type TEXT,
            emp_type TEXT,
            emp_name TEXT,
            emp_office_addr TEXT,
            emp_position TEXT,
            emp_dept TEXT,
            emp_service_years TEXT,
            emp_salary TEXT,
            biz_name TEXT,
            biz_type TEXT,
            biz_license TEXT,
            biz_years TEXT,
            biz_staff_count TEXT,
            biz_annual_profit TEXT,
            status TEXT DEFAULT 'Pending',
            created_by TEXT,
            approved_by TEXT,
            approved_at TEXT,
            checker_remark TEXT
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS loan_applications (
            app_id TEXT PRIMARY KEY,
            applicant_code TEXT NOT NULL,
            applicant_name TEXT,
            co_applicant_code TEXT,
            co_applicant_name TEXT,
            g1_code TEXT,
            g1_name TEXT,
            g2_code TEXT,
            g2_name TEXT,
            req_loan_product TEXT,
            sector_mmcb TEXT DEFAULT 'အထွေထွေ',
            msme_category TEXT DEFAULT 'မရှိ',
            related_party_flag TEXT DEFAULT 'မရှိ',
            capital_excess_flag TEXT DEFAULT '-',
            req_loan_amount REAL,
            req_loan_term TEXT,
            req_collateral_type TEXT,
            req_collateral_desc TEXT,
            req_collateral_addr TEXT,
            req_market_value REAL DEFAULT 0,
            req_fsv REAL DEFAULT 0,
            ext_bank_name TEXT,
            ext_loan_type TEXT,
            ext_loan_amount TEXT,
            ext_monthly_pay TEXT,
            ext_balance TEXT,
            ext_collateral TEXT,
            status TEXT DEFAULT 'Pending',
            created_by TEXT,
            created_at TEXT,
            approved_by TEXT,
            approved_at TEXT,
            checker_remark TEXT
        )
        """
    )
    ensure_column(cursor, "loan_applications", "req_market_value", "REAL DEFAULT 0")
    ensure_column(cursor, "loan_applications", "req_fsv", "REAL DEFAULT 0")
    ensure_column(cursor, "loan_applications", "created_at", "TEXT")
    ensure_column(cursor, "loan_applications", "sector_mmcb", "TEXT DEFAULT 'အထွေထွေ'")
    ensure_column(cursor, "loan_applications", "msme_category", "TEXT DEFAULT 'မရှိ'")
    ensure_column(cursor, "loan_applications", "related_party_flag", "TEXT DEFAULT 'မရှိ'")
    ensure_column(cursor, "loan_applications", "capital_excess_flag", "TEXT DEFAULT '-'")
    ensure_column(cursor, "loan_applications", "req_collateral_addr", "TEXT")

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS customer_edit_requests (
            request_id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id INTEGER,
            customer_code TEXT,
            customer_name TEXT,
            changes_json TEXT,
            edit_reason TEXT,
            status TEXT DEFAULT 'Pending',
            requested_by TEXT,
            requested_at TEXT,
            approved_by TEXT,
            approved_at TEXT,
            checker_remark TEXT
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS app_loan_edit_requests (
            request_id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_type TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            entity_label TEXT,
            changes_json TEXT,
            edit_reason TEXT,
            status TEXT DEFAULT 'Pending',
            requested_by TEXT,
            requested_at TEXT,
            approved_by TEXT,
            approved_at TEXT,
            checker_remark TEXT
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS audit_trail (
            audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            username TEXT,
            role TEXT,
            action TEXT,
            entity_type TEXT,
            entity_id TEXT,
            details TEXT
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS loans (
            loan_id TEXT PRIMARY KEY,
            app_id TEXT,
            loan_ac_no TEXT,
            approve_date TEXT,
            customer_id TEXT,
            customer_name TEXT,
            loan_product TEXT,
            sector_mmcb TEXT DEFAULT 'အထွေထွေ',
            msme_category TEXT DEFAULT 'မရှိ',
            related_party_flag TEXT DEFAULT 'မရှိ',
            capital_excess_flag TEXT DEFAULT '-',
            disbursement_date TEXT,
            maturity_date TEXT,
            loan_amount REAL,
            interest_rate_monthly REAL,
            tenor_months INTEGER,
            interest_method TEXT,
            collateral_type TEXT,
            collateral_desc TEXT,
            collateral_addr TEXT,
            status TEXT DEFAULT 'Pending',
            created_by TEXT,
            approved_by TEXT,
            approved_at TEXT,
            checker_remark TEXT
        )
        """
    )
    ensure_column(cursor, "loans", "app_id", "TEXT")
    ensure_column(cursor, "loans", "sector_mmcb", "TEXT DEFAULT 'အထွေထွေ'")
    ensure_column(cursor, "loans", "msme_category", "TEXT DEFAULT 'မရှိ'")
    ensure_column(cursor, "loans", "related_party_flag", "TEXT DEFAULT 'မရှိ'")
    ensure_column(cursor, "loans", "capital_excess_flag", "TEXT DEFAULT '-'")
    ensure_column(cursor, "loans", "collateral_addr", "TEXT")
    ensure_column(cursor, "loans", "dpd_days", "INTEGER DEFAULT 0")
    ensure_column(cursor, "loans", "accrual_status", "TEXT DEFAULT 'ACCRUAL'")
    ensure_column(cursor, "loans", "accrued_interest_bal", "REAL DEFAULT 0")
    ensure_column(cursor, "loans", "suspended_interest_bal", "REAL DEFAULT 0")

    if not USE_PG:
        cursor.execute("PRAGMA table_info(repayment_schedule)")
        sched_cols = [row[1] for row in cursor.fetchall()]
        if sched_cols and ("contract_no" in sched_cols or "loan_id" not in sched_cols or "principal_due" not in sched_cols):
            cursor.execute("DROP TABLE IF EXISTS repayment_schedule_old")
            cursor.execute("ALTER TABLE repayment_schedule RENAME TO repayment_schedule_old")

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS repayment_schedule (
            schedule_id INTEGER PRIMARY KEY AUTOINCREMENT,
            loan_id TEXT,
            loan_ac_no TEXT,
            customer_name TEXT,
            installment_no INTEGER,
            due_date TEXT,
            principal_due REAL,
            interest_due REAL,
            total_due REAL,
            ending_balance REAL,
            status TEXT DEFAULT 'Unpaid',
            paid_date TEXT
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS collection_entries (
            col_id INTEGER PRIMARY KEY AUTOINCREMENT,
            loan_id TEXT NOT NULL,
            loan_ac_no TEXT NOT NULL,
            customer_id TEXT,
            customer_name TEXT,
            trx_date TEXT NOT NULL,
            trx_id TEXT,
            channel TEXT,
            installment_no INTEGER,
            dr_amount REAL DEFAULT 0,
            cr_principal REAL DEFAULT 0,
            cr_interest REAL DEFAULT 0,
            total_received REAL DEFAULT 0,
            remark TEXT,
            status TEXT DEFAULT 'Pending',
            created_by TEXT,
            created_at TEXT,
            approved_by TEXT,
            approved_at TEXT,
            checker_remark TEXT
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS loan_diary (
            diary_id INTEGER PRIMARY KEY AUTOINCREMENT,
            loan_id TEXT,
            loan_ac_no TEXT,
            customer_name TEXT,
            category TEXT NOT NULL,
            item_title TEXT,
            ref_no TEXT,
            amount REAL DEFAULT 0,
            due_date TEXT NOT NULL,
            status TEXT DEFAULT 'Active',
            remark TEXT,
            created_by TEXT,
            created_at TEXT
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS accrued_income_ledger (
            acc_id INTEGER PRIMARY KEY AUTOINCREMENT,
            loan_id TEXT NOT NULL,
            loan_ac_no TEXT NOT NULL,
            trx_date TEXT NOT NULL,
            entry_type TEXT NOT NULL,
            dr_amount REAL DEFAULT 0,
            cr_amount REAL DEFAULT 0,
            balance REAL DEFAULT 0,
            remark TEXT,
            created_by TEXT,
            created_at TEXT
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS iis_ledger (
            iis_id INTEGER PRIMARY KEY AUTOINCREMENT,
            loan_id TEXT NOT NULL,
            loan_ac_no TEXT NOT NULL,
            trx_date TEXT NOT NULL,
            entry_type TEXT NOT NULL,
            dr_amount REAL DEFAULT 0,
            cr_amount REAL DEFAULT 0,
            balance REAL DEFAULT 0,
            remark TEXT,
            created_by TEXT,
            created_at TEXT
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS gl_journal_entries (
            je_id INTEGER PRIMARY KEY AUTOINCREMENT,
            je_date TEXT NOT NULL,
            loan_id TEXT,
            loan_ac_no TEXT,
            event_type TEXT,
            dr_account TEXT NOT NULL,
            cr_account TEXT NOT NULL,
            amount REAL NOT NULL,
            narration TEXT,
            created_by TEXT,
            created_at TEXT
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS system_settings (
            setting_key TEXT PRIMARY KEY,
            setting_value TEXT
        )
        """
    )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS penalty_calculation_log (
            pen_id INTEGER PRIMARY KEY AUTOINCREMENT,
            loan_id TEXT NOT NULL,
            loan_ac_no TEXT NOT NULL,
            calc_date TEXT NOT NULL,
            base_type TEXT NOT NULL,
            base_amount REAL NOT NULL,
            rate_annual REAL NOT NULL,
            days INTEGER DEFAULT 1,
            penalty_amount REAL NOT NULL,
            formula_note TEXT,
            created_by TEXT,
            created_at TEXT
        )
        """
    )

    conn.commit()
    conn.close()


init_db()

def load_customers_df():
    try:
        conn = get_db_conn()
        raw_conn = conn._conn if USE_PG else conn
        df = pd.read_sql_query("SELECT * FROM customers ORDER BY COALESCE(customer_code, 'Z') ASC, id ASC", raw_conn)
        conn.close()
        return df
    except Exception as e:
        st.error(f"Load Customers Error: {e}")
        return pd.DataFrame()


def load_applications_df():
    try:
        conn = get_db_conn()
        df = pd.read_sql_query("SELECT * FROM loan_applications ORDER BY app_id ASC", conn)
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()


def load_customers_df():
    try:
        conn = get_db_conn()
        raw_conn = conn._conn if USE_PG else conn
        df = pd.read_sql_query("SELECT * FROM customers ORDER BY COALESCE(customer_code, 'Z') ASC, id ASC", raw_conn)
        conn.close()
        return df
    except Exception as e:
        st.error(f"Load Customers Error: {e}")
        return pd.DataFrame()


def load_applications_df():
    try:
        conn = get_db_conn()
        raw_conn = conn._conn if USE_PG else conn
        df = pd.read_sql_query("SELECT * FROM loan_applications ORDER BY app_id ASC", raw_conn)
        conn.close()
        return df
    except Exception as e:
        st.error(f"Load Applications Error: {e}")
        return pd.DataFrame()


def load_loans_df():
    try:
        conn = get_db_conn()
        raw_conn = conn._conn if USE_PG else conn
        df = pd.read_sql_query("SELECT * FROM loans ORDER BY loan_id ASC", raw_conn)
        conn.close()
        return df
    except Exception as e:
        st.error(f"Load Loans Error: {e}")
        return pd.DataFrame()


def load_collections_df():
    try:
        conn = get_db_conn()
        raw_conn = conn._conn if USE_PG else conn
        df = pd.read_sql_query("SELECT * FROM collection_entries ORDER BY col_id ASC", raw_conn)
        conn.close()
        return df
    except Exception as e:
        st.error(f"Load Collections Error: {e}")
        return pd.DataFrame()



def load_diary_df():
    try:
        conn = get_db_conn()
        df = pd.read_sql_query("SELECT * FROM loan_diary ORDER BY due_date ASC, diary_id DESC", conn)
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()


def load_accrued_ledger_df(loan_id: str = ""):
    try:
        conn = get_db_conn()
        if loan_id:
            df = pd.read_sql_query(
                "SELECT * FROM accrued_income_ledger WHERE loan_id=? ORDER BY trx_date ASC, acc_id ASC",
                conn,
                params=(str(loan_id),),
            )
        else:
            df = pd.read_sql_query("SELECT * FROM accrued_income_ledger ORDER BY acc_id DESC", conn)
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()


def load_iis_ledger_df(loan_id: str = ""):
    try:
        conn = get_db_conn()
        if loan_id:
            df = pd.read_sql_query(
                "SELECT * FROM iis_ledger WHERE loan_id=? ORDER BY trx_date ASC, iis_id ASC",
                conn,
                params=(str(loan_id),),
            )
        else:
            df = pd.read_sql_query("SELECT * FROM iis_ledger ORDER BY iis_id DESC", conn)
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()


def load_gl_journal_df():
    try:
        conn = get_db_conn()
        df = pd.read_sql_query("SELECT * FROM gl_journal_entries ORDER BY je_date DESC, je_id DESC", conn)
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()


def load_penalty_log_df(loan_id: str = ""):
    try:
        conn = get_db_conn()
        if loan_id:
            df = pd.read_sql_query(
                "SELECT * FROM penalty_calculation_log WHERE loan_id=? ORDER BY calc_date ASC, pen_id ASC",
                conn,
                params=(str(loan_id),),
            )
        else:
            df = pd.read_sql_query("SELECT * FROM penalty_calculation_log ORDER BY calc_date DESC, pen_id DESC", conn)
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()


def post_gl_entry(cursor, je_date, loan_id, loan_ac_no, event_type, dr_acc, cr_acc, amount, narration, user="SYSTEM_EOD"):
    amt = round(float(amount or 0.0), 2)
    if amt <= 0:
        return
    cursor.execute(
        """
        INSERT INTO gl_journal_entries (
            je_date, loan_id, loan_ac_no, event_type,
            dr_account, cr_account, amount, narration, created_by, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            je_date, str(loan_id), str(loan_ac_no), str(event_type),
            dr_acc, cr_acc, amt, narration, user,
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        ),
    )


def run_eod_accrual_and_iis(as_of_date, user: str, penalty_rate_annual: float = 3.5):
    """
    EOD Batch Job (New Logic - v10):
    1) Accrued Income (Dr): Due Date ကျော်လွန်ပြီး မဆပ်ရသေးသော (Unpaid) အရစ်များ၏ interest_due ကိုသာ
       Accrued Income Ledger & GL (1-1020 / 4-1010) သို့ တစ်ကြိမ်သာ Dr တင်မည်။
    2) NPL Trigger (DPD >= 90): မရသေးသော Accrued Interest ကို 4-1010 မှ Reverse လုပ်ပြီး IIS Ledger သို့ ရွှေ့မည်။
    3) Penalty (3.5% p.a.):
       - Accrued Income လက်ကျန် (ACCRUED_INT) နှင့် ပျက်ကွက်အရင်း (OVERDUE_PRIN) အပေါ်တွင် သီးခြားစီ တွက်ချက်မည်။
       - ဘယ် Ledger / GL ထဲမှ မထည့်ဘဲ `penalty_calculation_log` table ထဲတွင်သာ Bill/Log အဖြစ် သိမ်းဆည်းမည်။
    """
    df_del = build_delinquency_df(as_of_date)
    if df_del.empty:
        return 0, 0, 0.0, 0.0

    je_date_str = as_of_date.strftime("%Y-%m-%d")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db_conn()
    cur = conn.cursor()

    processed = 0
    npl_triggered = 0
    tot_accrued_dr = 0.0
    tot_penalty_log = 0.0

    for _, dr in df_del.iterrows():
        lid = str(dr["loan_id"])
        lac = str(dr["loan_ac_no"])
        dpd = int(dr["dpd"])
        overdue_principal = round(float(dr["overdue_principal"] or 0.0), 2)

        row = cur.execute(
            "SELECT accrual_status, accrued_interest_bal, suspended_interest_bal FROM loans WHERE loan_id=?",
            (lid,),
        ).fetchone()
        if not row:
            continue

        cur_status = str(row[0] or "ACCRUAL")
        acc_bal = round(float(row[1] or 0.0), 2)
        susp_bal = round(float(row[2] or 0.0), 2)

        # Determine exact NPL trigger date based on oldest unpaid due date + 90 days
        oldest_due_str = str(dr["oldest_due"]) if dr["oldest_due"] else ""
        oldest_dt = parse_date_safe(oldest_due_str)
        npl_trigger_dt = (oldest_dt + relativedelta(days=90)) if oldest_dt else None

        # 1) Unpaid installments whose due_date < as_of_date (past 23:59:59 of due date)
        unpaid_ov_insts = cur.execute(
            """
            SELECT installment_no, due_date, interest_due
            FROM repayment_schedule
            WHERE loan_id=? AND status!='Paid' AND due_date < ?
            ORDER BY installment_no ASC
            """,
            (lid, je_date_str),
        ).fetchall()

        for inst_no, d_date, i_due in unpaid_ov_insts:
            i_due_amt = round(float(i_due or 0.0), 2)
            if i_due_amt <= 0:
                continue
            marker = f"DUE_INT_INST_{inst_no}"
            already_acc = cur.execute(
                "SELECT COUNT(*) FROM accrued_income_ledger WHERE loan_id=? AND entry_type=?",
                (lid, marker),
            ).fetchone()[0]
            if already_acc > 0:
                continue

            # Accrued Income (Dr) always stays in Accrued Income Ledger until customer pays
            acc_bal = round(acc_bal + i_due_amt, 2)
            tot_accrued_dr += i_due_amt
            cur.execute(
                """
                INSERT INTO accrued_income_ledger (loan_id, loan_ac_no, trx_date, entry_type, dr_amount, cr_amount, balance, remark, created_by, created_at)
                VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
                """,
                (lid, lac, je_date_str, marker, i_due_amt, acc_bal, f"Unpaid Interest Inst #{inst_no} (Due: {d_date})", user, now_str),
            )

            # Check if THIS installment fell due ON OR AFTER the NPL trigger date (oldest_due + 90 days)
            inst_dt = parse_date_safe(d_date)
            is_inst_npl = (cur_status == "NON_ACCRUAL") or (
                npl_trigger_dt is not None and inst_dt is not None and inst_dt >= npl_trigger_dt
            )

            if not is_inst_npl:
                post_gl_entry(
                    cur, je_date_str, lid, lac, "ACCRUAL",
                    "1-1020 Accrued Interest Receivable", "4-1010 Interest Income",
                    i_due_amt, f"Overdue Installment #{inst_no} interest (Due: {d_date})", user,
                )
            else:
                # For NPL (accrued on/after day 90): keep Dr in Accrued Income, credit IIS instead of Interest Income
                susp_bal = round(susp_bal + i_due_amt, 2)
                post_gl_entry(
                    cur, je_date_str, lid, lac, "NPL_ACCRUAL",
                    "1-1020 Accrued Interest Receivable", "2-1050 Interest in Suspense (IIS)",
                    i_due_amt, f"NPL Overdue Installment #{inst_no} interest to IIS (Due: {d_date})", user,
                )
                cur.execute(
                    """
                    INSERT INTO iis_ledger (loan_id, loan_ac_no, trx_date, entry_type, dr_amount, cr_amount, balance, remark, created_by, created_at)
                    VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
                    """,
                    (lid, lac, je_date_str, marker, i_due_amt, susp_bal, f"NPL Suspended Interest Inst #{inst_no} (Due: {d_date})", user, now_str),
                )

        # 2) NPL Status Update at Day 90+
        # Only switch status to NON_ACCRUAL. Do NOT move prior Accrued Income balance into IIS.
        if dpd >= 90 and cur_status == "ACCRUAL":
            cur_status = "NON_ACCRUAL"
            npl_triggered += 1
        elif dpd < 90 and cur_status == "NON_ACCRUAL":
            cur_status = "ACCRUAL"

        # 3) Penalty 3.5% p.a. — DAY-BY-DAY ACCURATE BACKFILL
        if dpd > 0 and penalty_rate_annual > 0 and oldest_dt:
            cur_pen_d = oldest_dt + relativedelta(days=1)
            while cur_pen_d <= as_of_date:
                pen_d_str = cur_pen_d.strftime("%Y-%m-%d")

                # အဲဒီနေ့ (pen_d_str) အထိ Due ကျော်ပြီးသား Unpaid အရစ်များ၏ အတိုး/အရင်း ကိုသာ ပေါင်းမည်
                day_ov_row = cur.execute(
                    """
                    SELECT COALESCE(SUM(interest_due), 0), COALESCE(SUM(principal_due), 0)
                    FROM repayment_schedule
                    WHERE loan_id=? AND status!='Paid' AND due_date < ?
                    """,
                    (lid, pen_d_str),
                ).fetchone()
                day_int_base = round(float(day_ov_row[0] or 0.0), 2)
                day_prin_base = round(float(day_ov_row[1] or 0.0), 2)

                # 3a) Penalty on Accrued Interest as of pen_d_str
                if day_int_base > 0:
                    dup_int_pen = cur.execute(
                        "SELECT COUNT(*) FROM penalty_calculation_log WHERE loan_id=? AND calc_date=? AND base_type='ACCRUED_INT'",
                        (lid, pen_d_str),
                    ).fetchone()[0]
                    if dup_int_pen == 0:
                        pen_int_amt = round((day_int_base * (penalty_rate_annual / 100.0)) / 365.0, 2)
                        formula_i = f"{day_int_base:,.2f} × {penalty_rate_annual}% ÷ 365 = {pen_int_amt:,.2f}"
                        cur.execute(
                            """
                            INSERT INTO penalty_calculation_log (
                                loan_id, loan_ac_no, calc_date, base_type, base_amount,
                                rate_annual, days, penalty_amount, formula_note, created_by, created_at
                            ) VALUES (?, ?, ?, 'ACCRUED_INT', ?, ?, 1, ?, ?, ?, ?)
                            """,
                            (lid, lac, pen_d_str, day_int_base, penalty_rate_annual, pen_int_amt, formula_i, user, now_str),
                        )
                        tot_penalty_log += pen_int_amt

                # 3b) Penalty on Overdue Principal as of pen_d_str
                if day_prin_base > 0:
                    dup_prin_pen = cur.execute(
                        "SELECT COUNT(*) FROM penalty_calculation_log WHERE loan_id=? AND calc_date=? AND base_type='OVERDUE_PRIN'",
                        (lid, pen_d_str),
                    ).fetchone()[0]
                    if dup_prin_pen == 0:
                        pen_prin_amt = round((day_prin_base * (penalty_rate_annual / 100.0)) / 365.0, 2)
                        formula_p = f"{day_prin_base:,.2f} × {penalty_rate_annual}% ÷ 365 = {pen_prin_amt:,.2f}"
                        cur.execute(
                            """
                            INSERT INTO penalty_calculation_log (
                                loan_id, loan_ac_no, calc_date, base_type, base_amount,
                                rate_annual, days, penalty_amount, formula_note, created_by, created_at
                            ) VALUES (?, ?, ?, 'OVERDUE_PRIN', ?, ?, 1, ?, ?, ?, ?)
                            """,
                            (lid, lac, pen_d_str, day_prin_base, penalty_rate_annual, pen_prin_amt, formula_p, user, now_str),
                        )
                        tot_penalty_log += pen_prin_amt

                cur_pen_d = cur_pen_d + relativedelta(days=1)


        cur.execute(
            """
            UPDATE loans
            SET dpd_days=?, accrual_status=?, accrued_interest_bal=?, suspended_interest_bal=?
            WHERE loan_id=?
            """,
            (dpd, cur_status, acc_bal, susp_bal, lid),
        )
        processed += 1

    conn.commit()
    conn.close()
    return processed, npl_triggered, round(tot_accrued_dr, 2), round(tot_penalty_log, 2)


def auto_run_eod_catchup(penalty_rate_annual: float = 3.5):
    """App ဖွင့်တိုင်း/ရက်ကျော်တိုင်း EOD မ run ရသေးသော ရက်များကို အလိုအလျောက် တန်းပို့ပေးရန်"""
    today_d = datetime.today().date()
    conn = get_db_conn()
    row = conn.execute(
        "SELECT setting_value FROM system_settings WHERE setting_key='last_eod_date'"
    ).fetchone()
    conn.close()

    if not row or not row[0]:
        start_d = today_d
    else:
        last_d = parse_date_safe(row[0])
        if not last_d or last_d >= today_d:
            return 0
        start_d = last_d + relativedelta(days=1)

    ran_days = 0
    cur_d = start_d
    while cur_d <= today_d:
        run_eod_accrual_and_iis(cur_d, "AUTO_SYSTEM", penalty_rate_annual=penalty_rate_annual)
        cur_d = cur_d + relativedelta(days=1)
        ran_days += 1

    conn = get_db_conn()
    conn.execute(
        "INSERT OR REPLACE INTO system_settings (setting_key, setting_value) VALUES ('last_eod_date', ?)",
        (today_d.strftime("%Y-%m-%d"),),
    )
    conn.commit()
    conn.close()
    return ran_days


def build_master_diary_alerts(as_of_date) -> pd.DataFrame:
    """loans table က maturity_date နဲ့ loan_diary table က Insurance/Partial/License အားလုံးကို ပေါင်းစုတွက်ချက်ပေးရန်"""
    rows = []

    df_loans = load_loans_df()
    if not df_loans.empty:
        app_loans = df_loans[df_loans["status"] == "Approved"]
        for _, lr in app_loans.iterrows():
            md = parse_date_safe(lr.get("maturity_date"))
            if md:
                days_left = (md - as_of_date).days
                rows.append({
                    "source": "Loan Maturity (Auto)",
                    "diary_id": None,
                    "loan_id": str(lr["loan_id"]),
                    "loan_ac_no": str(lr["loan_ac_no"]),
                    "customer_name": str(lr["customer_name"]),
                    "category": "Loan Maturity",
                    "item_title": f"{lr['loan_product']} - သက်တမ်းပြည့်ရက်",
                    "ref_no": str(lr["loan_ac_no"]),
                    "amount": round(float(lr["loan_amount"] or 0.0), 2),
                    "due_date": md.strftime("%Y-%m-%d"),
                    "days_left": days_left,
                    "alert_level": (
                        "🔴 Overdue / Expired" if days_left < 0
                        else ("🟡 Due ≤ 30 Days" if days_left <= 30
                        else ("🔵 Due ≤ 60 Days" if days_left <= 60 else "🟢 Active"))
                    ),
                    "status": "Active",
                })

    df_d = load_diary_df()
    if not df_d.empty:
        active_d = df_d[df_d["status"] == "Active"]
        for _, dr in active_d.iterrows():
            dd = parse_date_safe(dr.get("due_date"))
            if dd:
                days_left = (dd - as_of_date).days
                rows.append({
                    "source": "Manual Diary",
                    "diary_id": int(dr["diary_id"]),
                    "loan_id": str(dr.get("loan_id") or ""),
                    "loan_ac_no": str(dr.get("loan_ac_no") or "-"),
                    "customer_name": str(dr.get("customer_name") or "-"),
                    "category": str(dr["category"]),
                    "item_title": str(dr.get("item_title") or ""),
                    "ref_no": str(dr.get("ref_no") or "-"),
                    "amount": round(float(dr.get("amount") or 0.0), 2),
                    "due_date": dd.strftime("%Y-%m-%d"),
                    "days_left": days_left,
                    "alert_level": (
                        "🔴 Overdue / Expired" if days_left < 0
                        else ("🟡 Due ≤ 30 Days" if days_left <= 30
                        else ("🔵 Due ≤ 60 Days" if days_left <= 60 else "🟢 Active"))
                    ),
                    "status": str(dr["status"]),
                })

    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows).sort_values(by=["days_left", "due_date"], ascending=[True, True])


def load_pending_counts():
    try:
        conn = get_db_conn()
        cur = conn.cursor()
        c_p = int(cur.execute("SELECT COUNT(*) FROM customers WHERE status='Pending'").fetchone()[0])
        a_p = int(cur.execute("SELECT COUNT(*) FROM loan_applications WHERE status='Pending'").fetchone()[0])
        l_p = int(cur.execute("SELECT COUNT(*) FROM loans WHERE status='Pending'").fetchone()[0])
        ce_p = int(cur.execute("SELECT COUNT(*) FROM customer_edit_requests WHERE status='Pending'").fetchone()[0])
        ale_p = int(cur.execute("SELECT COUNT(*) FROM app_loan_edit_requests WHERE status='Pending'").fetchone()[0])
        col_p = int(cur.execute("SELECT COUNT(*) FROM collection_entries WHERE status='Pending'").fetchone()[0])
        conn.close()
        return c_p, ce_p, a_p, l_p, ale_p, col_p
    except Exception:
        return 0, 0, 0, 0, 0, 0


def generate_next_loan_id():
    try:
        conn = get_db_conn()
        row = conn.execute(
            "SELECT loan_id FROM loans WHERE loan_id LIKE 'L-%' ORDER BY loan_id DESC LIMIT 1"
        ).fetchone()
        conn.close()
        if not row or not row[0]:
            return "L-00001"
        return f"L-{int(row[0].split('-')[1]) + 1:05d}"
    except Exception:
        return "L-00001"


def generate_next_loan_ac_no(product_name, tenor_months):
    prefix = PRODUCT_PREFIX.get(product_name, "LN")
    yrs = int(tenor_months // 12) if tenor_months >= 12 else f"{tenor_months}M"
    tag = f"{prefix}{yrs}"
    df = load_loans_df()
    if df.empty:
        return f"{tag}-00001"
    same_tag = df[df["loan_ac_no"].str.startswith(tag + "-", na=False)]
    num = len(same_tag) + 1
    return f"{tag}-{num:05d}"


def parse_ym_key(date_str: str) -> str:
    d = parse_date_safe(date_str)
    if d:
        return d.strftime("%Y-%m")
    return str(date_str or "").strip()[:7]


def build_monthly_reconciliation_df(month_key: str) -> pd.DataFrame:
    df_loans = load_loans_df()
    approved_loans = df_loans[df_loans["status"] == "Approved"].copy() if not df_loans.empty else pd.DataFrame()
    if approved_loans.empty:
        return pd.DataFrame()
    approved_loans = approved_loans.sort_values(by=["loan_ac_no", "loan_id"], ascending=[True, True])

    df_col = load_collections_df()
    approved_col = df_col[df_col["status"] == "Approved"].copy() if not df_col.empty else pd.DataFrame()
    if not approved_col.empty:
        approved_col["ym"] = approved_col["trx_date"].apply(parse_ym_key)

    rows = []
    for idx, (_, lr) in enumerate(approved_loans.iterrows(), start=1):
        lid = str(lr["loan_id"])
        loan_amt = round(float(lr["loan_amount"] or 0.0), 2)
        l_col = approved_col[approved_col["loan_id"] == lid] if not approved_col.empty else pd.DataFrame()

        before_col = l_col[l_col["ym"] < month_key] if not l_col.empty else pd.DataFrame()
        cur_col = l_col[l_col["ym"] == month_key] if not l_col.empty else pd.DataFrame()

        before_dr = float(before_col["dr_amount"].sum()) if not before_col.empty else 0.0
        before_cr = float(before_col["cr_principal"].sum()) if not before_col.empty else 0.0
        opening_bal = round(loan_amt + before_dr - before_cr, 2)

        dr_val = round(float(cur_col["dr_amount"].sum()), 2) if not cur_col.empty else 0.0
        cr_val = round(float(cur_col["cr_principal"].sum()), 2) if not cur_col.empty else 0.0
        closing_bal = round(opening_bal + dr_val - cr_val, 2)

        rows.append({
            "No.": idx,
            "Loan A/C No.": lr["loan_ac_no"],
            "Customer Name": lr["customer_name"],
            "Loan Product": lr["loan_product"],
            "opening_balance": opening_bal,
            "dr_amount": dr_val,
            "cr_principal": cr_val,
            "closing_balance": closing_bal,
        })
    return pd.DataFrame(rows)


def build_range_reconciliation_df(from_dt, to_dt) -> pd.DataFrame:
    df_loans = load_loans_df()
    approved_loans = df_loans[df_loans["status"] == "Approved"].copy() if not df_loans.empty else pd.DataFrame()
    if approved_loans.empty:
        return pd.DataFrame()
    approved_loans = approved_loans.sort_values(by=["loan_ac_no", "loan_id"], ascending=[True, True])

    df_col = load_collections_df()
    approved_col = df_col[df_col["status"] == "Approved"].copy() if not df_col.empty else pd.DataFrame()
    if not approved_col.empty:
        approved_col["parsed_dt"] = approved_col["trx_date"].apply(parse_date_safe)

    rows = []
    for idx, (_, lr) in enumerate(approved_loans.iterrows(), start=1):
        lid = str(lr["loan_id"])
        loan_amt = round(float(lr["loan_amount"] or 0.0), 2)
        l_col = approved_col[approved_col["loan_id"] == lid] if not approved_col.empty else pd.DataFrame()

        before_dr = 0.0
        before_cr = 0.0
        dr_val = 0.0
        cr_val = 0.0
        for _, cr in l_col.iterrows():
            td = cr["parsed_dt"]
            dv = float(cr["dr_amount"] or 0.0)
            cv = float(cr["cr_principal"] or 0.0)
            if from_dt and td and td < from_dt:
                before_dr += dv
                before_cr += cv
            elif (not from_dt or (td and td >= from_dt)) and (not to_dt or (td and td <= to_dt)):
                dr_val += dv
                cr_val += cv

        opening_bal = round(loan_amt + before_dr - before_cr, 2)
        closing_bal = round(opening_bal + dr_val - cr_val, 2)

        rows.append({
            "No.": idx,
            "Loan A/C No.": lr["loan_ac_no"],
            "Customer Name": lr["customer_name"],
            "Loan Product": lr["loan_product"],
            "opening_balance": opening_bal,
            "dr_amount": round(dr_val, 2),
            "cr_principal": round(cr_val, 2),
            "closing_balance": closing_bal,
        })
    return pd.DataFrame(rows)


def build_delinquency_df(as_of_date) -> pd.DataFrame:
    df_loans = load_loans_df()
    approved_loans = df_loans[df_loans["status"] == "Approved"].copy() if not df_loans.empty else pd.DataFrame()
    if approved_loans.empty:
        return pd.DataFrame()
    approved_loans = approved_loans.sort_values(by=["loan_ac_no", "loan_id"], ascending=[True, True])

    df_cust = load_customers_df()
    phone_map = {}
    if not df_cust.empty:
        for _, cr in df_cust.iterrows():
            if pd.notna(cr.get("customer_code")):
                phone_map[str(cr["customer_code"])] = str(cr.get("phone_mobile") or "-")

    conn = get_db_conn()
    df_sched_all = pd.read_sql_query("SELECT * FROM repayment_schedule ORDER BY loan_id ASC, installment_no ASC", conn)
    conn.close()

    df_col = load_collections_df()
    approved_col = df_col[df_col["status"] == "Approved"].copy() if not df_col.empty else pd.DataFrame()
    pending_col = df_col[df_col["status"] == "Pending"].copy() if not df_col.empty else pd.DataFrame()

    rows = []
    as_of_ym = as_of_date.strftime("%Y-%m")
    for _, lr in approved_loans.iterrows():
        lid = str(lr["loan_id"])
        loan_amt = round(float(lr["loan_amount"] or 0.0), 2)

        l_app_col = approved_col[approved_col["loan_id"] == lid] if not approved_col.empty else pd.DataFrame()
        l_pend_col = pending_col[pending_col["loan_id"] == lid] if not pending_col.empty else pd.DataFrame()

        dr_sum = float(l_app_col["dr_amount"].sum()) if not l_app_col.empty else 0.0
        cr_p_sum = float(l_app_col["cr_principal"].sum()) if not l_app_col.empty else 0.0
        principal_os = round(max(0.0, loan_amt + dr_sum - cr_p_sum), 2)

        ls = df_sched_all[df_sched_all["loan_id"] == lid].copy() if not df_sched_all.empty else pd.DataFrame()
        total_inst = len(ls)
        paid_inst = int((ls["status"] == "Paid").sum()) if not ls.empty else 0
        unpaid_df = ls[ls["status"] != "Paid"].copy() if not ls.empty else pd.DataFrame()
        rem_inst = len(unpaid_df)
        pending_inst_cnt = int(l_pend_col["installment_no"].nunique()) if not l_pend_col.empty else 0

        overdue_cnt = 0
        oldest_due_str = "-"
        next_due_str = "-"
        dpd = 0
        ov_p = 0.0
        ov_i = 0.0
        due_month_p = 0.0
        due_month_i = 0.0

        if not unpaid_df.empty:
            unpaid_df["parsed_due"] = unpaid_df["due_date"].apply(parse_date_safe)
            valid_unpaid = unpaid_df[unpaid_df["parsed_due"].notna()]
            if not valid_unpaid.empty:
                next_dt = valid_unpaid["parsed_due"].min()
                next_due_str = next_dt.strftime("%Y-%m-%d")

            ov_df = unpaid_df[unpaid_df["parsed_due"].notna() & (unpaid_df["parsed_due"] < as_of_date)]
            if not ov_df.empty:
                overdue_cnt = len(ov_df)
                oldest_dt = ov_df["parsed_due"].min()
                oldest_due_str = oldest_dt.strftime("%Y-%m-%d")
                dpd = max(0, (as_of_date - oldest_dt).days)
                ov_p = round(float(ov_df["principal_due"].sum()), 2)
                ov_i = round(float(ov_df["interest_due"].sum()), 2)

            unpaid_df["ym"] = unpaid_df["due_date"].apply(parse_ym_key)
            dm_df = unpaid_df[
                (unpaid_df["ym"] == as_of_ym)
                & unpaid_df["parsed_due"].notna()
                & (unpaid_df["parsed_due"] >= as_of_date)
            ]
            if not dm_df.empty:
                due_month_p = round(float(dm_df["principal_due"].sum()), 2)
                due_month_i = round(float(dm_df["interest_due"].sum()), 2)

        cls_name = classify_dpd(dpd)
        rows.append({
            "loan_id": lid,
            "loan_ac_no": lr["loan_ac_no"],
            "customer_id": lr["customer_id"],
            "customer_name": lr["customer_name"],
            "phone": phone_map.get(str(lr["customer_id"]), "-"),
            "loan_product": lr["loan_product"],
            "disbursement_date": lr["disbursement_date"],
            "principal_os": principal_os,
            "total_inst": total_inst,
            "paid_inst": paid_inst,
            "rem_inst": rem_inst,
            "progress": f"{paid_inst} / {total_inst}",
            "pending_cnt": pending_inst_cnt,
            "overdue_cnt": overdue_cnt,
            "next_due_date": next_due_str,
            "oldest_due": oldest_due_str,
            "dpd": dpd,
            "classification": cls_name,
            "overdue_principal": ov_p,
            "overdue_interest": ov_i,
            "total_overdue": round(ov_p + ov_i, 2),
            "due_month_principal": due_month_p,
            "due_month_interest": due_month_i,
            "due_month_total": round(due_month_p + due_month_i, 2),
        })
    return pd.DataFrame(rows)


def build_annex_reports(as_of_date, divisor: float = 1_000_000.0):
    df_del = build_delinquency_df(as_of_date)
    if df_del.empty:
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()

    df_cust = load_customers_df()
    nrc_map = {}
    if not df_cust.empty:
        for _, cr in df_cust.iterrows():
            if pd.notna(cr.get("customer_code")):
                nrc_map[str(cr["customer_code"])] = str(cr.get("nrc_passport") or "-")

    df_loans = load_loans_df()
    loan_meta = {str(r["loan_id"]): r.to_dict() for _, r in df_loans.iterrows()} if not df_loans.empty else {}

    df_apps = load_applications_df()
    app_meta = {str(r["app_id"]): r.to_dict() for _, r in df_apps.iterrows()} if not df_apps.empty else {}

    # As of Date အထိ Approved Collection များသာ ယူမည်
    df_col = load_collections_df()
    approved_col = df_col[df_col["status"] == "Approved"].copy() if not df_col.empty else pd.DataFrame()
    if not approved_col.empty:
        approved_col["parsed_dt"] = approved_col["trx_date"].apply(parse_date_safe)
        approved_col = approved_col[
            approved_col["parsed_dt"].notna() & (approved_col["parsed_dt"] <= as_of_date)
        ]

    unit_lbl = "ကျပ်သန်း" if divisor == 1_000_000.0 else "MMK"
    p3_rows = []
    p1_counts = {k: 0 for _, k in SECTOR_ROWS_P1}
    p1_os = {k: 0.0 for _, k in SECTOR_ROWS_P1}
    p2_counts = {k: 0 for _, k in COLLATERAL_ROWS_P2}
    p2_os = {k: 0.0 for _, k in COLLATERAL_ROWS_P2}

    for idx, (_, r) in enumerate(df_del.iterrows(), start=1):
        lid = str(r["loan_id"])
        lr = loan_meta.get(lid, {})
        aid = str(lr.get("app_id") or "")
        ar = app_meta.get(aid, {})

        sector_lbl = resolve_sector_p1(lr, ar)
        col_lbl = map_collateral_to_p2(lr.get("collateral_type", ""))

        loan_amt_mmk = float(lr.get("loan_amount") or 0.0)
        l_app_col = approved_col[approved_col["loan_id"] == lid] if not approved_col.empty else pd.DataFrame()

        dr_mmk = float(l_app_col["dr_amount"].sum()) if not l_app_col.empty else 0.0
        paid_p_mmk = float(l_app_col["cr_principal"].sum()) if not l_app_col.empty else 0.0
        paid_i_mmk = float(l_app_col["cr_interest"].sum()) if not l_app_col.empty else 0.0
        os_mmk = max(0.0, loan_amt_mmk + dr_mmk - paid_p_mmk)

        limit_val = round(loan_amt_mmk / divisor, 2)
        paid_p_val = round(paid_p_mmk / divisor, 2)
        paid_i_val = round(paid_i_mmk / divisor, 2)
        os_val = round(os_mmk / divisor, 2)
        fsv_val = round(float(ar.get("req_fsv") or 0.0) / divisor, 2)

        p1_counts[sector_lbl] = p1_counts.get(sector_lbl, 0) + 1
        p1_os[sector_lbl] = round(p1_os.get(sector_lbl, 0.0) + os_val, 2)

        p2_counts[col_lbl] = p2_counts.get(col_lbl, 0) + 1
        p2_os[col_lbl] = round(p2_os.get(col_lbl, 0.0) + os_val, 2)

        p3_rows.append({
            "စဉ်": idx,
            "လူပုဂ္ဂိုလ်နှင့် အဖွဲ့အစည်းအမည်": r["customer_name"],
            "နိုင်ငံသားစိစစ်ရေးကတ်အမှတ်နှင့် ကုမ္ပဏီမှတ်ပုံတင်နံပါတ်": nrc_map.get(str(r["customer_id"]), "-"),
            "စာရင်းအမှတ်": r["loan_ac_no"],
            "ကုမ္ပဏီခွဲ": "",
            "ချေးငွေအမျိုးအစား": r["loan_product"],
            "စတင်ထုတ်ချေးသည့်နေ့ရက်": r["disbursement_date"],
            "သက်တမ်းစေ့ရောက်မည့်နေ့ရက်": lr.get("maturity_date", "-"),
            "အတိုးနှုန်း": f"{float(lr.get('interest_rate_monthly') or 0.0) * 12:.0f}%",
            "ခွင့်ပြုချေးငွေပမာဏ (Limit)": f"{limit_val:,.2f}",
            "အရင်းပမာဏ": f"{paid_p_val:,.2f}",
            "အတိုးပမာဏ": f"{paid_i_val:,.2f}",
            "ချေးငွေလက်ကျန်": f"{os_val:,.2f}",
            "အာမခံအမျိုးအစား (MMCB_Format)": "-",
            "အာမခံအမျိုးအစား": lr.get("collateral_type", "-"),
            "အာမခံလိပ်စာ": lr.get("collateral_addr") or ar.get("req_collateral_addr") or lr.get("collateral_desc") or "-",
            "အာမခံပစ္စည်း အတင်းအကြပ်ရောင်းချဈေး": f"{fsv_val:,.2f}",
            "အာမခံတန်ဖိုးအပေါ်လျှော့နည်းမှုပမာဏ": "-",
            "ချေးငွေအမျိုးအစား (စံပြည့်သော၊ စောင့်ကြည့်ရန်လိုသော၊ စံမပြည့်သော၊ ရရန်မသေချာသော၊ ရလမ်းမရှိသော)": r["classification"],
            "အာမခံတန်ဖိုးလျှော့နည်းမှုအပေါ် လျာထားငွေပမာဏ": "-",
            "ပျက်ကွက်သည့်ရက်": r["oldest_due"] if r["dpd"] > 0 else "-",
            "MSMEs လုပ်ငန်းအမျိုးအစား": lr.get("msme_category") or ar.get("msme_category") or "-",
            "လုပ်ငန်းအမျိုးအစား (MMCB_Format)": "-",
            "လုပ်ငန်းအမျိုးအစား": sector_lbl,
            "ဆက်နွယ်သူသို့ ထုတ်ချေးငွေ (ရှိ မရှိ)": lr.get("related_party_flag") or ar.get("related_party_flag") or "မရှိ",
            "ဆက်နွယ်သူသို့ ထုတ်ချေးငွေရှိပါက ဆက်နွယ်မှုကို ဖော်ပြပါ (ရှယ်ယာရှင်၊ ဒါရိုက်တာစသည်)": "-",
            "အဓိကမတည်ငွေရင်း၏ ၁၀% နှင့်အထက် ကျော်လွန်၍ ပုဂ္ဂိုလ်တစ်ဦး သို့မဟုတ် မိတ်ဖက်အဖွဲ့အစည်း သို့မဟုတ် ဆက်နွယ်နေသည့် မိတ်ဖက်အဖွဲ့အစည်းသို့ ထုတ်ချေးငွေ": lr.get("capital_excess_flag") or ar.get("capital_excess_flag") or "-",
        })

    tot_p1_os = sum(p1_os.values())
    p1_rows = []
    for sno, slbl in SECTOR_ROWS_P1:
        cnt_v = p1_counts.get(slbl, 0)
        os_v = p1_os.get(slbl, 0.0)
        pct_s = f"{(os_v / tot_p1_os * 100.0):.0f}%" if tot_p1_os > 0 and os_v > 0 else "-"
        p1_rows.append({
            "စဉ်": sno,
            "လုပ်ငန်းကဏ္ဍအမျိုးအစား": slbl,
            "အရေအတွက်": cnt_v if cnt_v > 0 else "",
            f"ချေးငွေလက်ကျန် ({unit_lbl})": f"{os_v:,.2f}" if os_v > 0 else "",
            "ရာခိုင်နှုန်း": pct_s,
        })
    p1_rows.append({
        "စဉ်": "",
        "လုပ်ငန်းကဏ္ဍအမျိုးအစား": "စုစုပေါင်း",
        "အရေအတွက်": sum(p1_counts.values()),
        f"ချေးငွေလက်ကျန် ({unit_lbl})": f"{tot_p1_os:,.2f}",
        "ရာခိုင်နှုန်း": "100%" if tot_p1_os > 0 else "-",
    })

    tot_p2_os = sum(p2_os.values())
    p2_rows = []
    for cno, clbl in COLLATERAL_ROWS_P2:
        cnt_v = p2_counts.get(clbl, 0)
        os_v = p2_os.get(clbl, 0.0)
        pct_c = f"{(os_v / tot_p2_os * 100.0):.0f}%" if tot_p2_os > 0 and os_v > 0 else "-"
        p2_rows.append({
            "စဉ်": cno,
            "အာမခံအမျိုးအစား": clbl,
            "အရေအတွက်": cnt_v if cnt_v > 0 else "",
            f"ချေးငွေလက်ကျန် ({unit_lbl})": f"{os_v:,.2f}" if os_v > 0 else "",
            "ရာခိုင်နှုန်း": pct_c,
        })
    p2_rows.append({
        "စဉ်": "",
        "အာမခံအမျိုးအစား": "စုစုပေါင်း",
        "အရေအတွက်": sum(p2_counts.values()),
        f"ချေးငွေလက်ကျန် ({unit_lbl})": f"{tot_p2_os:,.2f}",
        "ရာခိုင်နှုန်း": "100%" if tot_p2_os > 0 else "-",
    })

    return pd.DataFrame(p1_rows), pd.DataFrame(p2_rows), pd.DataFrame(p3_rows)


def render_cbm_print_button(
    df: pd.DataFrame,
    title: str,
    subtitle: str,
    annex_label: str,
    unit_label: str,
    page_size: str = "A4 portrait",
    btn_label: str = "🖨️ Print Report",
    font_size: str = "11px",
):
    if df is None or df.empty:
        return

    ths = "".join([f"<th>{c}</th>" for c in df.columns])
    trs = []
    for _, row in df.iterrows():
        is_total = any(str(row.iloc[i]).strip() == "စုစုပေါင်း" for i in range(min(2, len(row))))
        tr_cls = ' class="totals-row"' if is_total else ""
        tds = []
        for col_idx, val in enumerate(row):
            v_str = "" if pd.isna(val) else str(val)
            col_name = str(df.columns[col_idx])
            if any(k in col_name for k in ["လက်ကျန်", "ပမာဏ", "ခွင့်ပြု", "FSV", "Market Value", "အရင်း", "အတိုး"]):
                align = "right"
            elif any(k in col_name for k in ["စဉ်", "အရေအတွက်", "ရာခိုင်နှုန်း", "အတိုးနှုန်း", "ရက်"]):
                align = "center"
            else:
                align = "left"
            tds.append(f'<td style="text-align:{align};">{v_str}</td>')
        trs.append(f"<tr{tr_cls}>{''.join(tds)}</tr>")

    table_html = f"<table><thead><tr>{ths}</tr></thead><tbody>{''.join(trs)}</tbody></table>"
    safe_id = hashlib.md5(f"{annex_label}_{subtitle}".encode("utf-8")).hexdigest()[:8]

    print_html = f"""
    <button onclick="printCbm_{safe_id}()" style="background:#6b0f1a; color:#fff; border:none; padding:9px 20px; border-radius:8px; font-size:14px; font-weight:600; cursor:pointer; margin-top:4px;">
        {btn_label}
    </button>
    <script>
    function printCbm_{safe_id}() {{
        var w = window.open('', '_blank', 'width=1100,height=750');
        w.document.write(`<!DOCTYPE html><html><head><title>{annex_label} - {title}</title>
        <style>
            @page {{ size: {page_size}; margin: 10mm; }}
            body {{ font-family:'Pyidaungsu','Segoe UI',Arial,sans-serif; color:#111827; font-size:{font_size}; margin:0; padding:8px; }}
            .annex {{ text-align:right; font-weight:700; font-size:{font_size}; margin-bottom:2px; }}
            .header {{ text-align:center; margin-bottom:8px; }}
            .header h3 {{ margin:2px 0; color:#6b0f1a; font-size:15px; }}
            .header p {{ margin:2px 0; font-size:12.5px; font-weight:600; }}
            .unit {{ text-align:right; font-weight:600; margin:4px 0 6px 0; }}
            table {{ width:100%; border-collapse:collapse; }}
            th, td {{ border:1px solid #334155; padding:4px 6px; vertical-align:middle; word-wrap:break-word; }}
            th {{ background:#e2e8f0; font-weight:700; text-align:center; }}
            .totals-row td {{ background:#f1f5f9; font-weight:700; border-top:2px solid #0f172a; }}
            @media print {{
                body {{ padding:0; }}
                th {{ -webkit-print-color-adjust:exact; print-color-adjust:exact; }}
                .totals-row td {{ -webkit-print-color-adjust:exact; print-color-adjust:exact; }}
            }}
        </style></head><body>
        <div class="annex">{annex_label}</div>
        <div class="header">
            <h3>Treasure Millions Finance Co., Ltd.</h3>
            <p>{subtitle}</p>
        </div>
        <div class="unit">{unit_label}</div>
        {table_html}
        </body></html>`);
        w.document.close();
        w.focus();
        setTimeout(function(){{ w.print(); }}, 450);
    }}
    </script>
    """
    components.html(print_html, height=56)


def render_collection_eslip(col_row):
    """Approved Collection Entry အတွက် Viber/Telegram ပို့ရန် (သို့) Print/PDF ထုတ်ရန် Official E-Slip"""
    col_id = int(col_row["col_id"])
    slip_no = f"TMF-REC-{col_id:06d}"
    trx_date = str(col_row.get("trx_date") or "-")
    trx_id = str(col_row.get("trx_id") or "0")
    channel = str(col_row.get("channel") or "-")
    loan_ac = str(col_row.get("loan_ac_no") or "-")
    cust_name = str(col_row.get("customer_name") or "-")
    inst_no = col_row.get("installment_no")
    inst_lbl = f"Installment No. {int(inst_no)}" if (pd.notna(inst_no) and int(inst_no) > 0) else "Manual / Adjustment"
    cr_p = float(col_row.get("cr_principal") or 0.0)
    cr_i = float(col_row.get("cr_interest") or 0.0)
    total_recv = round(cr_p + cr_i, 2)
    maker = str(col_row.get("created_by") or "-")
    checker = str(col_row.get("approved_by") or "-")
    remark = str(col_row.get("remark") or "-")

    logo_html = (
        f'<img src="data:image/webp;base64,{LOGO_B64}" style="height:46px; width:auto; margin-bottom:6px;" />'
        if LOGO_B64
        else ""
    )

    slip_html = f"""
    <div id="eslip_{col_id}" style="max-width:460px; margin:8px auto; padding:22px 24px; border:2px solid #6b0f1a; border-radius:12px; font-family:'Pyidaungsu','Segoe UI',Arial,sans-serif; background:#ffffff; color:#1e293b; box-shadow:0 4px 12px rgba(0,0,0,0.08);">
        <div style="text-align:center; border-bottom:1.5px dashed #cbd5e1; padding-bottom:12px; margin-bottom:14px;">
            {logo_html}
            <div style="font-size:17px; font-weight:800; color:#6b0f1a;">Treasure Millions Finance Co., Ltd.</div>
            <div style="font-size:12px; color:#64748b; font-weight:600; margin-top:2px;">ငွေလက်ခံပြေစာ (OFFICIAL E-SLIP / RECEIPT)</div>
        </div>
        <table style="width:100%; border-collapse:collapse; font-size:13px; margin-bottom:12px;">
            <tr><td style="padding:4px 0; color:#64748b;">Receipt No.</td><td style="padding:4px 0; text-align:right; font-weight:700;">{slip_no}</td></tr>
            <tr><td style="padding:4px 0; color:#64748b;">Payment Date</td><td style="padding:4px 0; text-align:right; font-weight:600;">{trx_date}</td></tr>
            <tr><td style="padding:4px 0; color:#64748b;">Trx ID / Ref</td><td style="padding:4px 0; text-align:right;">{trx_id}</td></tr>
            <tr><td style="padding:4px 0; color:#64748b;">Channel</td><td style="padding:4px 0; text-align:right; font-size:12px;">{channel}</td></tr>
            <tr><td colspan="2" style="border-bottom:1px solid #e2e8f0; padding:4px 0;"></td></tr>
            <tr><td style="padding:5px 0 3px 0; color:#64748b;">Loan A/C No.</td><td style="padding:5px 0 3px 0; text-align:right; font-weight:700; color:#6b0f1a;">{loan_ac}</td></tr>
            <tr><td style="padding:3px 0; color:#64748b;">Customer Name</td><td style="padding:3px 0; text-align:right; font-weight:700;">{cust_name}</td></tr>
            <tr><td style="padding:3px 0; color:#64748b;">Description</td><td style="padding:3px 0; text-align:right;">{inst_lbl}</td></tr>
        </table>
        <div style="background:#f8fafc; border:1px solid #e2e8f0; border-radius:8px; padding:10px 12px; margin-bottom:12px;">
            <table style="width:100%; border-collapse:collapse; font-size:13.5px;">
                <tr><td style="padding:3px 0;">အရင်းပေးသွင်းငွေ (Principal)</td><td style="text-align:right; font-weight:600;">{cr_p:,.2f} MMK</td></tr>
                <tr><td style="padding:3px 0;">အတိုးပေးသွင်းငွေ (Interest)</td><td style="text-align:right; font-weight:600;">{cr_i:,.2f} MMK</td></tr>
                <tr style="border-top:1.5px solid #cbd5e1;">
                    <td style="padding:6px 0 2px 0; font-weight:800; color:#6b0f1a;">စုစုပေါင်း (Total Paid)</td>
                    <td style="padding:6px 0 2px 0; text-align:right; font-weight:800; font-size:15px; color:#6b0f1a;">{total_recv:,.2f} MMK</td>
                </tr>
            </table>
        </div>
        <div style="font-size:11.5px; color:#64748b; line-height:1.5;">
            <div><strong>Remark:</strong> {remark}</div>
            <div><strong>Maker:</strong> {maker} &nbsp;|&nbsp; <strong>Approved By:</strong> {checker}</div>
            <div style="text-align:center; margin-top:10px; font-style:italic; color:#94a3b8;">
                This is a computer-generated E-Slip. Thank you for your payment.
            </div>
        </div>
    </div>
    <div style="text-align:center; margin-top:6px;">
        <button onclick="printSlip_{col_id}()" style="background:#6b0f1a; color:#fff; border:none; padding:8px 20px; border-radius:8px; font-size:13.5px; font-weight:600; cursor:pointer;">
            🖨️ Print / Save PDF E-Slip
        </button>
    </div>
    <script>
    function printSlip_{col_id}() {{
        var content = document.getElementById("eslip_{col_id}").outerHTML;
        var w = window.open("", "_blank", "width=520,height=680");
        w.document.write("<html><head><title>{slip_no}</title></head><body style='padding:16px;'>" + content + "</body></html>");
        w.document.close();
        w.focus();
        setTimeout(function() {{ w.print(); }}, 350);
    }}
    </script>
    """
    components.html(slip_html, height=680, scrolling=True)


# ---------------------------------------------------------
# Grouped Sidebar Navigation (With TMF Logo)
# ---------------------------------------------------------
if "menu" not in st.session_state:
    qp_page = st.query_params.get("p", "")
    st.session_state["menu"] = qp_page if qp_page else "📊 Overview"


def nav_btn(label: str, page_key: str, badge: int = 0):
    disp = f"{label} ({badge})" if badge > 0 else label
    is_active = st.session_state["menu"] == page_key
    if st.button(
        disp,
        key=f"nav_{page_key}",
        use_container_width=True,
        type="primary" if is_active else "secondary",
    ):
        st.session_state["menu"] = page_key
        st.query_params["p"] = page_key
        st.rerun()


with st.sidebar:
    sidebar_logo_html = (
        f'<img src="data:image/webp;base64,{LOGO_B64}" style="width:140px; height:auto; margin-bottom:6px;" />'
        if LOGO_B64
        else '<div style="font-size:24px; font-weight:800; color:#6b0f1a; letter-spacing:1px;">TMF</div>'
    )
    st.markdown(
        f"""
        <div style="text-align:center; padding: 6px 4px 12px 4px;">
            {sidebar_logo_html}
            <div style="font-size:13px; color:#6b0f1a; font-weight:700; line-height:1.2;">Treasure Millions Finance</div>
            <div style="font-size:11px; color:#64748b; font-weight:500;">Loan Management System</div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    nav_btn("📊 Overview", "📊 Overview")

    if IS_MAKER:
        with st.expander("👤 CIF Management (Entry / Edit)", expanded=True):
            nav_btn("➕ Customer Registration", "👤 Customer Registration (CIF)")
            nav_btn("✏️ Edit Customer (CIF)", "✏️ Edit Customer (CIF)")

        with st.expander("📝 Loan Management (Entry / Edit)", expanded=True):
            nav_btn("➕ Loan Application", "📝 Loan Application")
            nav_btn("✅ Loan Approval", "✅ Loan Approval")
            nav_btn("✏️ Edit Approved App / Loan", "✏️ Edit Approved App / Loan")

        with st.expander("💳 Collections (Entry)", expanded=True):
            nav_btn("➕ Collection Entry", "💳 Collection Entry")

    if IS_CHECKER:
        cnt_c, cnt_e, cnt_a, cnt_l, cnt_ale, cnt_col = load_pending_counts()
        tot_pending_chk = cnt_c + cnt_e + cnt_a + cnt_l + cnt_ale + cnt_col
        with st.expander("🛡️ Checker & Admin", expanded=True):
            nav_btn("🛡️ Checker Queue", "🛡️ Checker Queue", badge=tot_pending_chk)
            nav_btn("👤 User Management", "👤 User Management")
            nav_btn("⚙️ EOD & IIS GL Ledger", "⚙️ EOD & IIS GL Ledger")
            if not USE_PG:
                backup_bytes = create_sqlite_backup_bytes()
                backup_name = f"tmf_backup_{datetime.now().strftime('%Y%m%d_%H%M')}.db"
                st.download_button(
                    "💾 Backup DB (.db)",
                    data=backup_bytes,
                    file_name=backup_name,
                    mime="application/octet-stream",
                    key="sidebar_db_backup_btn",
                    use_container_width=True,
                )

    with st.expander("🛠️ Tools", expanded=False):
        nav_btn("📅 Repayment Schedule", "📅 Repayment Schedule")
        nav_btn("🧮 Loan Calculator", "🧮 Loan Calculator")

    with st.expander("📑 Reports & Lists", expanded=True):
        nav_btn("👥 Customer List (CIF)", "👥 Customer List (CIF)")
        nav_btn("📋 Loan Application List", "📋 Loan Application List")
        nav_btn("📃 Loan Approved List", "📃 Loan Approved List")
        nav_btn("🧾 Customer Ledger", "🧾 Customer Ledger")
        nav_btn("📒 Ledger Listing", "📒 Ledger Listing")
        nav_btn("📞 Collection Follow-up List", "📞 Collection Follow-up List")
        nav_btn("📅 Loan Diary & Alerts", "📅 Loan Diary & Alerts")
        nav_btn("📊 Loan Classification / Aging", "📊 Loan Classification / Aging")
        nav_btn("📜 Audit Trail", "📜 Audit Trail")
        nav_btn("📑 Reports Summary", "📑 Reports")

    with st.expander("🏛️ CBM Reports", expanded=True):
        nav_btn("🏭 Sector-wise Loan Portfolio", "🏛️ Sector-wise Loan Portfolio")
        nav_btn("🏠 Collateral-wise Loan Portfolio", "🏛️ Collateral-wise Loan Portfolio")
        nav_btn("📋 Loan Portfolio Register", "🏛️ Loan Portfolio Register")

    nav_btn("🔑 Change Password", "🔑 Change Password")

    st.divider()
    role_map = {"maker": "Maker (Staff)", "checker": "Checker (Manager)", "admin": "Admin (Maker & Checker)"}
    st.caption(f"User: **{CURRENT_USER}**  \nRole: **{role_map.get(CURRENT_ROLE, CURRENT_ROLE)}**")
    if st.button("Logout (ထွက်မည်)", key="sidebar_logout_btn", use_container_width=True):
        log_audit(CURRENT_USER, CURRENT_ROLE, "LOGOUT", "User", CURRENT_USER, "User logged out")
        st.session_state["logged_in"] = False
        st.session_state["current_user"] = ""
        st.session_state["current_role"] = ""
        st.query_params.clear()
        st.rerun()

menu = st.session_state["menu"]

# Auto-EOD Catch-Up: App ဖွင့်တိုင်း မ-run ရသေးသော ရက်များကို အလိုအလျောက် တန်းပို့ပေးမည်
try:
    _auto_days = auto_run_eod_catchup(penalty_rate_annual=3.5)
    if _auto_days > 0:
        log_audit("AUTO_SYSTEM", "system", "AUTO_EOD_CATCHUP", "EOD", datetime.today().strftime("%Y-%m-%d"), f"Auto-processed {_auto_days} day(s)")
except Exception:
    pass


# ---------------------------------------------------------
# Real-Time Auto-Refresh Fragment: Overview Dashboard
# ---------------------------------------------------------
@st.fragment(run_every=15)
def render_overview_realtime():
    df_cust = load_customers_df()
    df_apps = load_applications_df()
    df_loans = load_loans_df()
    pending_cif, pending_edits_c, pending_apps, pending_loans, pending_edits_al, pending_col = load_pending_counts()
    pending_edits = pending_edits_c + pending_edits_al
    total_pending = pending_cif + pending_edits + pending_apps + pending_loans + pending_col

    total_cif = int((df_cust["status"] == "Approved").sum()) if not df_cust.empty else 0
    rejected_cif = int((df_cust["status"] == "Rejected").sum()) if not df_cust.empty else 0
    rejected_apps = int((df_apps["status"] == "Rejected").sum()) if not df_apps.empty else 0
    rejected_loans = int((df_loans["status"] == "Rejected").sum()) if not df_loans.empty else 0
    total_rejected = rejected_cif + rejected_apps + rejected_loans

    approved_loans_df = df_loans[df_loans["status"] == "Approved"] if not df_loans.empty else pd.DataFrame()
    approved_count = len(approved_loans_df)
    total_disbursed = float(approved_loans_df["loan_amount"].sum()) if not approved_loans_df.empty else 0.0

    if "overview_tab" not in st.session_state:
        st.session_state["overview_tab"] = "Total CIF"

    k1, k2, k3, k4, k5 = st.columns(5)
    with k1:
        st.markdown(
            f"""
            <div class="kpi-card card-blue">
                <div class="kpi-title">Approved CIF</div>
                <div class="kpi-value">{total_cif}</div>
                <div class="kpi-sub">စုစုပေါင်း Customer ID</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        if st.button("View CIF", key="ov_btn_cif", use_container_width=True):
            st.session_state["overview_tab"] = "Total CIF"

    with k2:
        st.markdown(
            f"""
            <div class="kpi-card card-pink">
                <div class="kpi-title">Pending Approvals</div>
                <div class="kpi-value">{total_pending}</div>
                <div class="kpi-sub">CIF:{pending_cif} | Edit:{pending_edits} | App:{pending_apps} | Loan:{pending_loans} | Col:{pending_col}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        if st.button("View Pending", key="ov_btn_pending", use_container_width=True):
            st.session_state["overview_tab"] = "Pending Approvals"

    with k3:
        st.markdown(
            f"""
            <div class="kpi-card" style="background: linear-gradient(135deg, #fee2e2 0%, #fecaca 100%);">
                <div class="kpi-title">Rejected</div>
                <div class="kpi-value">{total_rejected}</div>
                <div class="kpi-sub">CIF:{rejected_cif} | App:{rejected_apps} | Loan:{rejected_loans}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        if st.button("View Rejected", key="ov_btn_rejected", use_container_width=True):
            st.session_state["overview_tab"] = "Rejected"

    with k4:
        st.markdown(
            f"""
            <div class="kpi-card card-amber">
                <div class="kpi-title">Approved Loans</div>
                <div class="kpi-value">{approved_count}</div>
                <div class="kpi-sub">ခွင့်ပြုပြီး ချေးငွေ</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        if st.button("View Approved Loans", key="ov_btn_approved", use_container_width=True):
            st.session_state["overview_tab"] = "Approved Loans"

    with k5:
        st.markdown(
            f"""
            <div class="kpi-card card-green">
                <div class="kpi-title">Total Disbursed</div>
                <div class="kpi-value">{total_disbursed:,.2f}</div>
                <div class="kpi-sub">စုစုပေါင်း ထုတ်ချေးငွေ (MMK)</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        if st.button("View Disbursed", key="ov_btn_disb", use_container_width=True):
            st.session_state["overview_tab"] = "Total Disbursed"

    df_alerts = build_master_diary_alerts(datetime.today().date())
    if not df_alerts.empty:
        urgent = df_alerts[df_alerts["days_left"] <= 30]
        if not urgent.empty:
            st.warning(
                f"🔔 **Diary Alert:** လာမည့် ရက် ၃၀ အတွင်း သက်တမ်းကုန်/ပေးသွင်းရမည့် ကိစ္စရပ် **{len(urgent)}** ခု ရှိနေပါသည် "
                f"(Overdue/Expired: **{int((urgent['days_left'] < 0).sum())}** ခု) — Sidebar မှ **📅 Loan Diary & Alerts** တွင် အသေးစိတ် ကြည့်ပါ။"
            )

    st.divider()
    active_tab = st.session_state["overview_tab"]

    if active_tab == "Total CIF":
        st.markdown("### Approved Customers (CIF)")
        df_ac = df_cust[df_cust["status"] == "Approved"] if not df_cust.empty else pd.DataFrame()
        if df_ac.empty:
            st.info("Approved CIF မရှိသေးပါ။")
        else:
            cols = [c for c in ["customer_code", "full_name", "nrc_passport", "phone_mobile", "job_type", "created_by", "approved_by"] if c in df_ac.columns]
            st.dataframe(df_ac[cols], use_container_width=True, hide_index=True)

    elif active_tab == "Pending Approvals":
        st.markdown("### Pending Approvals (စစ်ဆေးရန် စောင့်ဆိုင်းဆဲ)")
        p1, p2, p3 = st.columns(3)
        with p1:
            st.markdown("##### Pending CIF")
            df_pc = df_cust[df_cust["status"] == "Pending"] if not df_cust.empty else pd.DataFrame()
            if not df_pc.empty:
                st.dataframe(df_pc[["full_name", "nrc_passport", "created_by"]], use_container_width=True, hide_index=True)
            else:
                st.info("မရှိပါ")
        with p2:
            st.markdown("##### Pending Applications")
            df_pa = df_apps[df_apps["status"] == "Pending"] if not df_apps.empty else pd.DataFrame()
            if not df_pa.empty:
                st.dataframe(format_amounts_df(df_pa[["app_id", "applicant_name", "req_loan_product", "req_loan_amount"]]), use_container_width=True, hide_index=True)
            else:
                st.info("မရှိပါ")
        with p3:
            st.markdown("##### Pending Loans")
            df_pl = df_loans[df_loans["status"] == "Pending"] if not df_loans.empty else pd.DataFrame()
            if not df_pl.empty:
                st.dataframe(format_amounts_df(df_pl[["loan_id", "customer_name", "loan_product", "loan_amount"]]), use_container_width=True, hide_index=True)
            else:
                st.info("မရှိပါ")

    elif active_tab == "Rejected":
        st.markdown("### Rejected Records")
        r1, r2, r3 = st.columns(3)
        with r1:
            st.markdown("##### Rejected CIF")
            df_rc = df_cust[df_cust["status"] == "Rejected"] if not df_cust.empty else pd.DataFrame()
            if not df_rc.empty:
                st.dataframe(df_rc[["full_name", "nrc_passport", "checker_remark"]], use_container_width=True, hide_index=True)
            else:
                st.info("မရှိပါ")
        with r2:
            st.markdown("##### Rejected Applications")
            df_ra = df_apps[df_apps["status"] == "Rejected"] if not df_apps.empty else pd.DataFrame()
            if not df_ra.empty:
                st.dataframe(df_ra[["app_id", "applicant_name", "checker_remark"]], use_container_width=True, hide_index=True)
            else:
                st.info("မရှိပါ")
        with r3:
            st.markdown("##### Rejected Loans")
            df_rl = df_loans[df_loans["status"] == "Rejected"] if not df_loans.empty else pd.DataFrame()
            if not df_rl.empty:
                st.dataframe(df_rl[["loan_id", "customer_name", "checker_remark"]], use_container_width=True, hide_index=True)
            else:
                st.info("မရှိပါ")

    elif active_tab == "Approved Loans":
        st.markdown("### Approved Loans")
        if approved_loans_df.empty:
            st.info("ခွင့်ပြုပြီးသား ချေးငွေစာရင်း မရှိသေးပါ။")
        else:
            cols = [c for c in ["loan_id", "app_id", "loan_ac_no", "customer_id", "customer_name", "loan_product", "disbursement_date", "maturity_date", "loan_amount", "created_by", "approved_by"] if c in approved_loans_df.columns]
            st.dataframe(format_amounts_df(approved_loans_df[cols]), use_container_width=True, hide_index=True)

    elif active_tab == "Total Disbursed":
        st.markdown("### Total Disbursed Summary")
        if approved_loans_df.empty:
            st.info("ထုတ်ချေးထားသော ငွေစာရင်း မရှိသေးပါ။")
        else:
            summary_df = (
                approved_loans_df.groupby("loan_product", as_index=False)
                .agg(Loan_Count=("loan_id", "count"), Total_Amount=("loan_amount", "sum"))
                .rename(columns={"loan_product": "Loan Product", "Loan_Count": "အရေအတွက်", "Total_Amount": "စုစုပေါင်း (MMK)"})
            )
            st.dataframe(format_amounts_df(summary_df), use_container_width=True, hide_index=True)


# ---------------------------------------------------------
# Real-Time Auto-Refresh Fragment: Checker Queue (With Count Badges & Inline Audit)
# ---------------------------------------------------------
@st.fragment(run_every=15)
def render_checker_queue_realtime():
    cnt_c, cnt_e, cnt_a, cnt_l, cnt_ale, cnt_col = load_pending_counts()

    def tab_lbl(name: str, count: int) -> str:
        return f"🔴 {name} ({count})" if count > 0 else f"{name} (0)"

    tab_c, tab_e, tab_a, tab_l, tab_ale, tab_col = st.tabs([
        tab_lbl("CIF", cnt_c),
        tab_lbl("CIF Edits", cnt_e),
        tab_lbl("Loan Applications", cnt_a),
        tab_lbl("Loan Approvals", cnt_l),
        tab_lbl("App/Loan Edits", cnt_ale),
        tab_lbl("Collections", cnt_col),
    ])

    with tab_c:
        df_cust = load_customers_df()
        pending_c = df_cust[df_cust["status"] == "Pending"] if not df_cust.empty else pd.DataFrame()
        if pending_c.empty:
            st.info("စစ်ဆေးရန် CIF (Pending) မရှိပါ။")
        else:
            for _, row in pending_c.iterrows():
                cid = int(row["id"])
                with st.container(border=True):
                    st.markdown(f"**Pending CIF | {row['full_name']}** — `{row['nrc_passport']}` | Maker: **{row.get('created_by', '-')}**")
                    with st.expander("🔍 View Full CIF Details (Read-Only)"):
                        items = [
                            {"Field": CIF_FIELD_LABELS.get(c, c), "Value": ("စစ်ဆေးပြီး ✅" if str(row[c]) == "1" else "မစစ်ဆေးရသေး") if c in ["aml_cft_checked", "kyc_checked"] else ("-" if pd.isna(row[c]) or str(row[c]).strip() == "" else str(row[c]))}
                            for c in df_cust.columns if c not in ["approved_by", "approved_at", "checker_remark"]
                        ]
                        st.dataframe(pd.DataFrame(items), use_container_width=True, hide_index=True)
                    render_entity_audit_trail("CIF", str(cid), f"📜 CIF #{cid} Audit History")
                    remark = st.text_input("Checker Remark", key=f"crem_{cid}")
                    b1, b2, _ = st.columns([1, 1, 4])
                    with b1:
                        if st.button("✅ Approve CIF", key=f"capp_{cid}", type="primary", use_container_width=True):
                            conn = get_db_conn()
                            cur = conn.cursor()
                            nrc_norm = normalize_nrc(str(row["nrc_passport"]))
                            cur.execute(
                                "SELECT customer_code, full_name, nrc_passport FROM customers WHERE status='Approved' AND id!=?",
                                (cid,),
                            )
                            dup_app = None
                            for ar in cur.fetchall():
                                if normalize_nrc(ar[2]) == nrc_norm:
                                    dup_app = ar
                                    break
                            if dup_app:
                                conn.close()
                                st.error(f"Approve လုပ်လို့ မရပါ။ ဤ NRC သည် **{dup_app[0]} - {dup_app[1]}** အဖြစ် Approved ဖြစ်ပြီးသား ဖြစ်နေပါသည်။")
                            else:
                                new_code = generate_next_customer_code(cur)
                                cur.execute(
                                    "UPDATE customers SET status=?, customer_code=?, approved_by=?, approved_at=?, checker_remark=? WHERE id=?",
                                    ("Approved", new_code, CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M"), remark, cid),
                                )
                                conn.commit()
                                conn.close()
                                log_audit(CURRENT_USER, CURRENT_ROLE, "APPROVE_CIF", "CIF", new_code, f"Approved {row['full_name']} ({row['nrc_passport']}) | Remark: {remark}")
                                st.success(f"{row['full_name']} ကို **{new_code}** အဖြစ် Approve ပေးပြီးပါပြီ။")
                                st.rerun()
                    with b2:
                        if st.button("❌ Reject CIF", key=f"crej_{cid}", use_container_width=True):
                            conn = get_db_conn()
                            conn.execute(
                                "UPDATE customers SET status=?, customer_code=NULL, approved_by=?, approved_at=?, checker_remark=? WHERE id=?",
                                ("Rejected", CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M"), remark, cid),
                            )
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, "REJECT_CIF", "CIF", str(cid), f"Rejected {row['full_name']} | Remark: {remark}")
                            st.rerun()

    with tab_e:
        conn = get_db_conn()
        df_edits = pd.read_sql_query("SELECT * FROM customer_edit_requests WHERE status='Pending' ORDER BY request_id DESC", conn)
        conn.close()
        if df_edits.empty:
            st.info("စစ်ဆေးရန် CIF Edit Request မရှိပါ။")
        else:
            for _, erow in df_edits.iterrows():
                req_id = int(erow["request_id"])
                changes = json.loads(erow["changes_json"])
                with st.container(border=True):
                    st.markdown(f"**Edit #{req_id} | {erow['customer_code']} - {erow['customer_name']}**")
                    st.caption(f"Reason: **{erow['edit_reason']}** | Maker: **{erow['requested_by']}**")
                    diff = [{"Field": CIF_FIELD_LABELS.get(k, k), "Old": v["old"] or "-", "New": v["new"] or "-"} for k, v in changes.items()]
                    st.dataframe(pd.DataFrame(diff), use_container_width=True, hide_index=True)
                    render_entity_audit_trail("CIF", str(erow["customer_code"]), f"📜 {erow['customer_code']} Audit History")
                    remark = st.text_input("Checker Remark", key=f"erem_{req_id}")
                    b1, b2, _ = st.columns([1, 1, 4])
                    with b1:
                        if st.button("✅ Approve Edit", key=f"eapp_{req_id}", type="primary", use_container_width=True):
                            conn = get_db_conn()
                            cur = conn.cursor()
                            for col_name, vals in changes.items():
                                val_save = int(vals["new"]) if col_name in ["aml_cft_checked", "kyc_checked"] else vals["new"]
                                cur.execute(f"UPDATE customers SET {col_name}=? WHERE id=?", (val_save, int(erow["customer_id"])))
                            cur.execute(
                                "UPDATE customer_edit_requests SET status=?, approved_by=?, approved_at=?, checker_remark=? WHERE request_id=?",
                                ("Approved", CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M"), remark, req_id),
                            )
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, "APPROVE_CIF_EDIT", "CIF", str(erow["customer_code"]), f"Changes: {erow['changes_json']} | Remark: {remark}")
                            st.rerun()
                    with b2:
                        if st.button("❌ Reject Edit", key=f"erej_{req_id}", use_container_width=True):
                            conn = get_db_conn()
                            conn.execute(
                                "UPDATE customer_edit_requests SET status=?, approved_by=?, approved_at=?, checker_remark=? WHERE request_id=?",
                                ("Rejected", CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M"), remark, req_id),
                            )
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, "REJECT_CIF_EDIT", "CIF", str(erow["customer_code"]), f"Remark: {remark}")
                            st.rerun()

    with tab_a:
        df_apps = load_applications_df()
        pending_a = df_apps[df_apps["status"] == "Pending"] if not df_apps.empty else pd.DataFrame()
        if pending_a.empty:
            st.info("စစ်ဆေးရန် Loan Application (Pending) မရှိပါ။")
        else:
            for _, row in pending_a.iterrows():
                aid = row["app_id"]
                with st.container(border=True):
                    st.markdown(f"**{aid} | {row['applicant_code']} - {row['applicant_name']}** — {row['req_loan_product']} (**{float(row['req_loan_amount']):,.2f} MMK**)")
                    with st.expander("🔍 View Application Details (Read-Only)"):
                        items = [{"Field": APP_FIELD_LABELS.get(c, c), "Value": f"{float(row[c]):,.2f} MMK" if c in ["req_loan_amount", "req_market_value", "req_fsv"] and pd.notna(row[c]) else ("-" if pd.isna(row[c]) or str(row[c]).strip() == "" else str(row[c]))} for c in df_apps.columns if c not in ["approved_by", "approved_at", "checker_remark"]]
                        st.dataframe(pd.DataFrame(items), use_container_width=True, hide_index=True)
                    render_entity_audit_trail("LoanApplication", aid, f"📜 {aid} Audit History")
                    remark = st.text_input("Checker Remark", key=f"arem_{aid}")
                    b1, b2, _ = st.columns([1, 1, 4])
                    with b1:
                        if st.button("✅ Approve App", key=f"aapp_{aid}", type="primary", use_container_width=True):
                            conn = get_db_conn()
                            conn.execute(
                                "UPDATE loan_applications SET status=?, approved_by=?, approved_at=?, checker_remark=? WHERE app_id=?",
                                ("Approved", CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M"), remark, aid),
                            )
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, "APPROVE_APP", "LoanApplication", aid, f"Approved {row['applicant_name']} ({row['req_loan_product']}) | Remark: {remark}")
                            st.rerun()
                    with b2:
                        if st.button("❌ Reject App", key=f"arej_{aid}", use_container_width=True):
                            conn = get_db_conn()
                            conn.execute(
                                "UPDATE loan_applications SET status=?, approved_by=?, approved_at=?, checker_remark=? WHERE app_id=?",
                                ("Rejected", CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M"), remark, aid),
                            )
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, "REJECT_APP", "LoanApplication", aid, f"Rejected | Remark: {remark}")
                            st.rerun()

    with tab_l:
        df_loans = load_loans_df()
        pending_l = df_loans[df_loans["status"] == "Pending"] if not df_loans.empty else pd.DataFrame()
        if pending_l.empty:
            st.info("စစ်ဆေးရန် Loan Approval (Pending) မရှိပါ။")
        else:
            for _, row in pending_l.iterrows():
                lid = row["loan_id"]
                with st.container(border=True):
                    st.markdown(f"**{lid} ({row['loan_ac_no']}) | {row['customer_name']}** — {row['loan_product']} | **{float(row['loan_amount']):,.2f} MMK**")
                    with st.expander("🔍 View Full Loan Details (Read-Only)"):
                        items = [{"Field": LOAN_FIELD_LABELS.get(c, c), "Value": f"{float(row[c]):,.2f} MMK" if c == "loan_amount" else ("-" if pd.isna(row[c]) or str(row[c]).strip() == "" else str(row[c]))} for c in df_loans.columns if c not in ["approved_by", "approved_at", "checker_remark"]]
                        st.dataframe(pd.DataFrame(items), use_container_width=True, hide_index=True)
                    render_entity_audit_trail("Loan", lid, f"📜 {lid} Audit History")
                    remark = st.text_input("Checker Remark", key=f"lrem_{lid}")
                    b1, b2, _ = st.columns([1, 1, 4])
                    with b1:
                        if st.button("✅ Approve Loan", key=f"lapp_{lid}", type="primary", use_container_width=True):
                            conn = get_db_conn()
                            cur = conn.cursor()
                            cur.execute(
                                "UPDATE loans SET status=?, approved_by=?, approved_at=?, checker_remark=? WHERE loan_id=?",
                                ("Approved", CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M"), remark, lid),
                            )
                            generate_and_save_schedule(cur, row)
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, "APPROVE_LOAN", "Loan", lid, f"Approved {row['loan_ac_no']} ({float(row['loan_amount']):,.2f} MMK) | Remark: {remark}")
                            st.rerun()
                    with b2:
                        if st.button("❌ Reject Loan", key=f"lrej_{lid}", use_container_width=True):
                            conn = get_db_conn()
                            conn.execute(
                                "UPDATE loans SET status=?, approved_by=?, approved_at=?, checker_remark=? WHERE loan_id=?",
                                ("Rejected", CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M"), remark, lid),
                            )
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, "REJECT_LOAN", "Loan", lid, f"Rejected | Remark: {remark}")
                            st.rerun()

    with tab_ale:
        conn = get_db_conn()
        df_ale = pd.read_sql_query("SELECT * FROM app_loan_edit_requests WHERE status='Pending' ORDER BY request_id DESC", conn)
        conn.close()
        if df_ale.empty:
            st.info("စစ်ဆေးရန် Approved App/Loan Edit Request မရှိပါ။")
        else:
            for _, erow in df_ale.iterrows():
                req_id = int(erow["request_id"])
                etype = str(erow["entity_type"])
                eid = str(erow["entity_id"])
                changes = json.loads(erow["changes_json"])
                labels_map = APP_FIELD_LABELS if etype == "LoanApplication" else LOAN_FIELD_LABELS
                with st.container(border=True):
                    st.markdown(f"**Edit #{req_id} | {etype}: `{eid}` ({erow['entity_label']})**")
                    st.caption(f"Reason: **{erow['edit_reason']}** | Maker: **{erow['requested_by']}**")
                    diff = [{"Field": labels_map.get(k, k), "Old": v["old"] or "-", "New": v["new"] or "-"} for k, v in changes.items()]
                    st.dataframe(pd.DataFrame(diff), use_container_width=True, hide_index=True)
                    render_entity_audit_trail(etype, eid, f"📜 {eid} Audit History")
                    remark = st.text_input("Checker Remark", key=f"alerem_{req_id}")
                    b1, b2, _ = st.columns([1, 1, 4])
                    with b1:
                        if st.button("✅ Approve Edit", key=f"aleapp_{req_id}", type="primary", use_container_width=True):
                            conn = get_db_conn()
                            cur = conn.cursor()
                            tbl = "loan_applications" if etype == "LoanApplication" else "loans"
                            pk = "app_id" if etype == "LoanApplication" else "loan_id"
                            for col_name, vals in changes.items():
                                val_save = float(vals["new"]) if col_name in ["req_loan_amount", "req_market_value", "req_fsv", "loan_amount", "interest_rate_monthly"] else (int(vals["new"]) if col_name == "tenor_months" else vals["new"])
                                cur.execute(f"UPDATE {tbl} SET {col_name}=? WHERE {pk}=?", (val_save, eid))

                            if etype == "LoanApplication":
                                sync_map = {
                                    "sector_mmcb": "sector_mmcb",
                                    "msme_category": "msme_category",
                                    "related_party_flag": "related_party_flag",
                                    "capital_excess_flag": "capital_excess_flag",
                                    "req_collateral_addr": "collateral_addr",
                                }
                                for app_col, loan_col in sync_map.items():
                                    if app_col in changes:
                                        cur.execute(
                                            f"UPDATE loans SET {loan_col}=? WHERE app_id=?",
                                            (changes[app_col]["new"], eid),
                                        )

                            if etype == "Loan" and any(k in changes for k in ["loan_amount", "interest_rate_monthly", "tenor_months", "disbursement_date"]):
                                lrow_df = pd.read_sql_query("SELECT * FROM loans WHERE loan_id=?", conn, params=(eid,))
                                if not lrow_df.empty:
                                    generate_and_save_schedule(cur, lrow_df.iloc[0])
                            cur.execute(
                                "UPDATE app_loan_edit_requests SET status=?, approved_by=?, approved_at=?, checker_remark=? WHERE request_id=?",
                                ("Approved", CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M"), remark, req_id),
                            )
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, f"APPROVE_{etype.upper()}_EDIT", etype, eid, f"Changes: {erow['changes_json']} | Remark: {remark}")
                            st.rerun()

                    with b2:
                        if st.button("❌ Reject Edit", key=f"alerej_{req_id}", use_container_width=True):
                            conn = get_db_conn()
                            conn.execute(
                                "UPDATE app_loan_edit_requests SET status=?, approved_by=?, approved_at=?, checker_remark=? WHERE request_id=?",
                                ("Rejected", CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M"), remark, req_id),
                            )
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, f"REJECT_{etype.upper()}_EDIT", etype, eid, f"Remark: {remark}")
                            st.rerun()

    with tab_col:
        df_col = load_collections_df()
        pending_col = df_col[df_col["status"] == "Pending"] if not df_col.empty else pd.DataFrame()
        if pending_col.empty:
            st.info("စစ်ဆေးရန် Collection Entry (Pending) မရှိပါ။")
        else:
            for _, row in pending_col.iterrows():
                col_id = int(row["col_id"])
                lid = str(row["loan_id"])
                inst_no = row["installment_no"]
                with st.container(border=True):
                    st.markdown(
                        f"**COL #{col_id} | {row['loan_ac_no']} - {row['customer_name']}** | "
                        f"Date: `{row['trx_date']}` | Trx ID: `{row['trx_id'] or '0'}` | Channel: `{row['channel']}`"
                    )
                    c1, c2, c3, c4 = st.columns(4)
                    c1.metric("Installment No.", f"No. {int(inst_no)}" if pd.notna(inst_no) and int(inst_no) > 0 else "Manual")
                    c2.metric("Dr (MMK)", f"{float(row['dr_amount'] or 0.0):,.2f}")
                    c3.metric("Cr Principal (MMK)", f"{float(row['cr_principal'] or 0.0):,.2f}")
                    c4.metric("Cr Interest (MMK)", f"{float(row['cr_interest'] or 0.0):,.2f}")
                    if row.get("remark"):
                        st.caption(f"Remark: {row['remark']} | Maker: **{row.get('created_by', '-')}**")
                    render_entity_audit_trail("Collection", str(col_id), f"📜 Collection #{col_id} Audit History")
                    remark = st.text_input("Checker Remark", key=f"colrem_{col_id}")
                    b1, b2, _ = st.columns([1, 1, 4])
                    with b1:
                        if st.button("✅ Approve Collection", key=f"colapp_{col_id}", type="primary", use_container_width=True):
                            conn = get_db_conn()
                            cur = conn.cursor()
                            now_s = datetime.now().strftime("%Y-%m-%d %H:%M")
                            cur.execute(
                                "UPDATE collection_entries SET status=?, approved_by=?, approved_at=?, checker_remark=? WHERE col_id=?",
                                ("Approved", CURRENT_USER, now_s, remark, col_id),
                            )
                            if pd.notna(inst_no) and int(inst_no) > 0 and float(row["cr_principal"] or 0.0) > 0:
                                cur.execute(
                                    "UPDATE repayment_schedule SET status='Paid', paid_date=? WHERE loan_id=? AND installment_no=?",
                                    (row["trx_date"], lid, int(inst_no)),
                                )
                            cr_i_amt = float(row["cr_interest"] or 0.0)
                            if cr_i_amt > 0:
                                l_st = cur.execute(
                                    "SELECT accrual_status, accrued_interest_bal, suspended_interest_bal FROM loans WHERE loan_id=?",
                                    (lid,),
                                ).fetchone()
                                if l_st:
                                    ac_stat = str(l_st[0] or "ACCRUAL")
                                    ac_b = float(l_st[1] or 0.0)
                                    sp_b = float(l_st[2] or 0.0)
                                    now_dt = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                                    if ac_stat == "ACCRUAL":
                                        new_ac_b = round(max(0.0, ac_b - cr_i_amt), 2)
                                        post_gl_entry(
                                            cur, row["trx_date"], lid, row["loan_ac_no"], "INT_REPAYMENT",
                                            f"Cash / Bank ({row['channel']})", "1-1020 Accrued Interest Receivable",
                                            cr_i_amt, f"Collection #{col_id} interest payment", CURRENT_USER,
                                        )
                                        cur.execute(
                                            """
                                            INSERT INTO accrued_income_ledger (loan_id, loan_ac_no, trx_date, entry_type, dr_amount, cr_amount, balance, remark, created_by, created_at)
                                            VALUES (?, ?, ?, 'INT_PAYMENT', 0, ?, ?, ?, ?, ?)
                                            """,
                                            (lid, row["loan_ac_no"], row["trx_date"], cr_i_amt, new_ac_b, f"Collection #{col_id} approved", CURRENT_USER, now_dt),
                                        )
                                        cur.execute("UPDATE loans SET accrued_interest_bal=? WHERE loan_id=?", (new_ac_b, lid))
                                    else:
                                        new_sp_b = round(max(0.0, sp_b - cr_i_amt), 2)
                                        post_gl_entry(
                                            cur, row["trx_date"], lid, row["loan_ac_no"], "NPL_RECOVERY",
                                            f"Cash / Bank ({row['channel']})", "1-1021 Suspended Interest Receivable",
                                            cr_i_amt, f"NPL Collection #{col_id} cash recovery", CURRENT_USER,
                                        )
                                        post_gl_entry(
                                            cur, row["trx_date"], lid, row["loan_ac_no"], "NPL_INCOME_RECOG",
                                            "2-1050 Interest in Suspense (IIS)", "4-1010 Interest Income",
                                            cr_i_amt, f"NPL Collection #{col_id} cash-basis income recognition", CURRENT_USER,
                                        )
                                        cur.execute(
                                            """
                                            INSERT INTO iis_ledger (loan_id, loan_ac_no, trx_date, entry_type, dr_amount, cr_amount, balance, remark, created_by, created_at)
                                            VALUES (?, ?, ?, 'CASH_RECOVERY', 0, ?, ?, ?, ?, ?)
                                            """,
                                            (lid, row["loan_ac_no"], row["trx_date"], cr_i_amt, new_sp_b, f"Collection #{col_id} cash recovery", CURRENT_USER, now_dt),
                                        )
                                        cur.execute("UPDATE loans SET suspended_interest_bal=? WHERE loan_id=?", (new_sp_b, lid))
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, "APPROVE_COLLECTION", "Collection", str(col_id), f"{row['loan_ac_no']} Inst#{inst_no} CrP={float(row['cr_principal'] or 0.0):,.2f}")
                            st.rerun()
                    with b2:
                        if st.button("❌ Reject Collection", key=f"colrej_{col_id}", use_container_width=True):
                            conn = get_db_conn()
                            now_s = datetime.now().strftime("%Y-%m-%d %H:%M")
                            conn.execute(
                                "UPDATE collection_entries SET status=?, approved_by=?, approved_at=?, checker_remark=? WHERE col_id=?",
                                ("Rejected", CURRENT_USER, now_s, remark, col_id),
                            )
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, "REJECT_COLLECTION", "Collection", str(col_id), f"Remark: {remark}")
                            st.rerun()


# ---------------------------------------------------------
# PAGE: Overview Dashboard (Auto-refresh every 15s)
# ---------------------------------------------------------
if menu == "📊 Overview":
    st.title("Overview")
    render_overview_realtime()


# ---------------------------------------------------------
# PAGE: Customer Registration (CIF) - Real-Time NRC Check + Inline Audit Trail
# ---------------------------------------------------------
elif menu == "👤 Customer Registration (CIF)":
    st.title("Customer Registration (CIF)")
    st.caption("လျှောက်ထားသူ၊ ပူးတွဲလျှောက်ထားသူနှင့် အာမခံသူ တစ်ဦးချင်းစီကို တစ်ကြိမ်တည်း မှတ်ပုံတင်ပြီး Customer ID ထုတ်ယူပါ။")

    nrc_passport = st.text_input(
        "မှတ်ပုံတင်အမှတ် (NRC) သို့မဟုတ် ပတ်စ်ပို့အမှတ် (Passport) *",
        placeholder="ရိုက်ပြီး Enter ခေါက်ပါ (သို့) တခြားအကွက်ကို နှိပ်ပါ",
        key="rt_nrc_input",
    )
    nrc_clean = nrc_passport.strip()
    nrc_norm = normalize_nrc(nrc_clean)
    dup_nrc = None

    if nrc_norm:
        conn = get_db_conn()
        cur = conn.cursor()
        cur.execute(
            "SELECT customer_code, full_name, nrc_passport, status FROM customers WHERE status != 'Rejected'"
        )
        for r in cur.fetchall():
            if normalize_nrc(r[2]) == nrc_norm:
                dup_nrc = r
                break
        conn.close()

        if dup_nrc:
            st.error(
                f"⚠️ ဤ NRC/Passport ({nrc_clean}) သည် **{dup_nrc[1]}** "
                f"({dup_nrc[0] or 'Pending'} | Status: {dup_nrc[3]}) အဖြစ် စာရင်းသွင်းပြီးသား ဖြစ်ပါသည်။"
            )
        else:
            st.success("✅ ဤ NRC/Passport အမှတ်ဖြင့် စာရင်းသွင်းနိုင်ပါသည်။")

    with st.form("cif_form", clear_on_submit=False):
        c_chk1, c_chk2 = st.columns(2)
        with c_chk1:
            aml_cft = st.checkbox("AML/CFT စစ်ဆေးပြီး")
        with c_chk2:
            kyc = st.checkbox("KYC စစ်ဆေးပြီး")

        st.markdown("#### ၁။ ကိုယ်ရေးကိုယ်တာ အခြေခံအချက်အလက်များ (Personal Information)")
        c1, c2 = st.columns(2)
        with c1:
            full_name = st.text_input("အမည်အပြည့်အစုံ (မှတ်ပုံတင်/ပတ်စ်ပို့ပါအတိုင်း) *")
            marital_status = st.selectbox("အိမ်ထောင် ရှိ / မရှိ", ["Single", "Married"])
        with c2:
            father_name = st.text_input("အဖအမည်")
            dob = st.text_input("မွေးသက္ကရာဇ် (DD/MM/YYYY)")

        st.markdown("#### ၂။ ဆက်သွယ်ရန်နှင့် နေရပ်လိပ်စာ အချက်အလက်များ (Contact & Address)")
        c1, c2 = st.columns(2)
        with c1:
            phone_mobile = st.text_input("ဖုန်းနံပါတ် (Mobile) *")
            email = st.text_input("Email Address (ရှိပါက)")
            current_addr = st.text_area("လက်ရှိနေရပ်လိပ်စာ (အမှန်တကယ် နေထိုင်ရာလိပ်စာ)", height=75)
        with c2:
            phone_viber = st.text_input("ဖုန်းနံပါတ် (Viber)")
            house_type = st.selectbox("လက်ရှိနေထိုင်သည့် အိမ်အမျိုးအစား", ["ကိုယ်ပိုင်", "အငှား", "အခြား"])
            permanent_addr = st.text_area("အမြဲတမ်းနေရပ်လိပ်စာ (အိမ်ထောင်စုစာရင်းပါ လိပ်စာ)", height=75)

        st.markdown("#### ၃။ အလုပ်အကိုင်နှင့် ဝင်ငွေဆိုင်ရာ အချက်အလက်များ (Employment & Income)")
        job_type = st.radio("အလုပ်အကိုင်အမျိုးအစား", ["ဝန်ထမ်း", "လုပ်ငန်းရှင်"], horizontal=True)

        col_emp, col_biz = st.columns(2, border=True)
        with col_emp:
            st.markdown("##### ဝန်ထမ်းဖြစ်ပါက -")
            emp_type = st.radio("ဝန်ထမ်းအမျိုးအစား", ["-", "အစိုးရဝန်ထမ်း", "ပုဂ္ဂလိကဝန်ထမ်း"], horizontal=True)
            emp_name = st.text_input("အလုပ်ရှင် / ကုမ္ပဏီ / ဌာနအမည်")
            emp_office_addr = st.text_input("ရုံးလိပ်စာ")
            emp_position = st.text_input("ရာထူး")
            emp_dept = st.text_input("ဌာန")
            emp_service_years = st.text_input("လုပ်သက်")
            emp_salary = st.text_input("လုပ်ခတစ်လစာ")

        with col_biz:
            st.markdown("##### လုပ်ငန်းရှင်ဖြစ်ပါက -")
            biz_name = st.text_input("မှတ်ပုံတင်ထားသည့် လုပ်ငန်းအမည်")
            biz_type = st.text_input("လုပ်ငန်းအမျိုးအစား")
            biz_license = st.text_input("လုပ်ငန်းလိုင်စင်အမှတ်")
            biz_years = st.text_input("လုပ်ငန်းဆောင်ရွက်ခဲ့သည့် နှစ်ပေါင်း")
            biz_staff_count = st.text_input("ဝန်ထမ်းဦးရေ")
            biz_annual_profit = st.text_input("တစ်နှစ်အသားတင်အမြတ် (ခန့်မှန်း/အထောက်အထား)")

        st.divider()
        submit_cif = st.form_submit_button(
            "Submit CIF for Approval (Pending အဖြစ် သိမ်းမည်)",
            type="primary",
            disabled=(dup_nrc is not None),
        )

        if submit_cif:
            if not full_name.strip() or not nrc_clean:
                st.warning("ကျေးဇူးပြု၍ 'အမည်အပြည့်အစုံ' နှင့် 'NRC/Passport' ကို မဖြစ်မနေ ဖြည့်ပါ။")
            else:
                try:
                    conn = get_db_conn()
                    cur = conn.cursor()
                    cur.execute(
                        """
                        INSERT INTO customers (
                            aml_cft_checked, kyc_checked, full_name, father_name, nrc_passport,
                            dob, marital_status, phone_mobile, phone_viber, email,
                            house_type, current_addr, permanent_addr, job_type,
                            emp_type, emp_name, emp_office_addr, emp_position, emp_dept, emp_service_years, emp_salary,
                            biz_name, biz_type, biz_license, biz_years, biz_staff_count, biz_annual_profit,
                            status, created_by
                        ) VALUES (""" + ", ".join(["?"] * 29) + ")",
                        (
                            int(aml_cft), int(kyc), full_name.strip(), father_name.strip(), nrc_clean,
                            dob.strip(), marital_status, phone_mobile.strip(), phone_viber.strip(), email.strip(),
                            house_type, current_addr.strip(), permanent_addr.strip(), job_type,
                            emp_type, emp_name.strip(), emp_office_addr.strip(), emp_position.strip(), emp_dept.strip(), emp_service_years.strip(), emp_salary.strip(),
                            biz_name.strip(), biz_type.strip(), biz_license.strip(), biz_years.strip(), biz_staff_count.strip(), biz_annual_profit.strip(),
                            "Pending", CURRENT_USER,
                        ),
                    )
                    new_id = cur.lastrowid
                    conn.commit()
                    conn.close()
                    log_audit(CURRENT_USER, CURRENT_ROLE, "CREATE_CIF", "CIF", str(new_id), f"Submitted CIF for {full_name.strip()} ({nrc_clean})")
                    st.success(f"'{full_name.strip()}' ၏ CIF အချက်အလက်ကို **Pending** အဖြစ် သိမ်းဆည်းပြီးပါပြီ။")
                except Exception as e:
                    conn.close()
                    st.error(f"ဒေတာသိမ်းရာတွင် အမှားဖြစ်သွားပါသည်: {e}")

    st.divider()
    render_entity_audit_trail("CIF", "", "📜 CIF Audit Trail (မကြာသေးမီက လုပ်ဆောင်ချက်များ)")


# ---------------------------------------------------------
# PAGE: Edit Approved Customer (CIF) + Inline Audit Trail
# ---------------------------------------------------------
elif menu == "✏️ Edit Customer (CIF)":
    st.title("Edit Approved Customer (CIF)")
    df_cust = load_customers_df()
    approved_cust = df_cust[df_cust["status"] == "Approved"] if not df_cust.empty else pd.DataFrame()

    if approved_cust.empty:
        st.info("ပြင်ဆင်နိုင်သော Approved CIF မရှိသေးပါ။")
    else:
        cust_options = {
            f"{row['customer_code']} - {row['full_name']} ({row['nrc_passport']})": row
            for _, row in approved_cust.iterrows()
            if pd.notna(row.get("customer_code"))
        }
        selected_label = st.selectbox("ပြင်ဆင်လိုသည့် Customer ရွေးပါ *", list(cust_options.keys()))
        row = cust_options[selected_label]
        cid = int(row["id"])
        ccode = str(row["customer_code"])

        skip_cols = ["id", "customer_code", "status", "created_by", "approved_by", "approved_at", "checker_remark"]
        editable_cols = [c for c in df_cust.columns if c not in skip_cols]

        with st.form(f"edit_cif_form_{cid}"):
            st.markdown(f"**Customer ID:** `{ccode}` | **အမည်:** {row['full_name']}")
            edit_reason = st.text_input("ပြင်ဆင်ရသည့် အကြောင်းအရင်း (Edit Reason) *")
            st.divider()
            new_values = {}
            for i in range(0, len(editable_cols), 2):
                cols_pair = st.columns(2)
                for j, col_name in enumerate(editable_cols[i:i + 2]):
                    with cols_pair[j]:
                        label_mm = CIF_FIELD_LABELS.get(col_name, col_name)
                        cur_val = "" if pd.isna(row[col_name]) else str(row[col_name])
                        if col_name in ["aml_cft_checked", "kyc_checked"]:
                            new_values[col_name] = "1" if st.checkbox(label_mm, value=(str(cur_val) == "1"), key=f"ed_{cid}_{col_name}") else "0"
                        else:
                            new_values[col_name] = st.text_input(label_mm, value=cur_val, key=f"ed_{cid}_{col_name}")
            if st.form_submit_button("Submit Edit for Approval", type="primary"):
                changes = {}
                for col_name in editable_cols:
                    old_val = "" if pd.isna(row[col_name]) else str(row[col_name]).strip()
                    new_val = str(new_values[col_name]).strip()
                    if old_val != new_val:
                        changes[col_name] = {"old": old_val, "new": new_val}
                if not edit_reason.strip():
                    st.warning("ပြင်ဆင်ရသည့် အကြောင်းအရင်းကို မဖြစ်မနေ ဖြည့်ပါ။")
                elif not changes:
                    st.warning("ဘာအချက်အလက်မှ မပြောင်းလဲရသေးပါ။")
                else:
                    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
                    conn = get_db_conn()
                    conn.execute(
                        """
                        INSERT INTO customer_edit_requests (
                            customer_id, customer_code, customer_name, changes_json,
                            edit_reason, status, requested_by, requested_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (cid, ccode, str(row["full_name"]), json.dumps(changes, ensure_ascii=False), edit_reason.strip(), "Pending", CURRENT_USER, now_str),
                    )
                    conn.commit()
                    conn.close()
                    log_audit(CURRENT_USER, CURRENT_ROLE, "REQUEST_CIF_EDIT", "CIF", ccode, f"Reason: {edit_reason.strip()} | Changes: {json.dumps(changes, ensure_ascii=False)}")
                    st.success(f"**{ccode}** အတွက် ပြင်ဆင်ချက် **{len(changes)}** ခုကို Manager ထံ တင်ပြပြီးပါပြီ။")

        render_entity_audit_trail("CIF", ccode, f"📜 Audit Trail for {ccode}")


# ---------------------------------------------------------
# PAGE: Loan Application (Create + Edit/Delete Pending + Inline Audit Trail)
# ---------------------------------------------------------
elif menu == "📝 Loan Application":
    st.title("Loan Application")
    tab_new, tab_manage = st.tabs(["➕ New Loan Application", "✏️ Manage / Edit / Delete Pending"])

    df_cust = load_customers_df()
    approved_cust = df_cust[df_cust["status"] == "Approved"] if not df_cust.empty else pd.DataFrame()

    with tab_new:
        if approved_cust.empty:
            st.warning("Approved ဖြစ်ပြီးသား CIF မရှိသေးပါ။")
        else:
            cif_map = {
                f"{r['customer_code']} - {r['full_name']} ({r['nrc_passport']})": (r["customer_code"], r["full_name"])
                for _, r in approved_cust.iterrows()
                if pd.notna(r.get("customer_code"))
            }
            cif_labels = list(cif_map.keys())
            opt_labels = ["-- မရှိပါ (None) --"] + cif_labels

            with st.container(border=True):
                st.markdown("#### ၁။ ချေးငွေတွင် ပါဝင်သူများ (Select from Approved CIF)")
                c1, c2 = st.columns(2)
                with c1:
                    sel_applicant = st.selectbox("လျှောက်ထားသူ (Applicant) *", cif_labels, key="la_app")
                    sel_g1 = st.selectbox("အာမခံသူ (၁) (Guarantor 1)", opt_labels, key="la_g1")
                with c2:
                    sel_co = st.selectbox("ပူးတွဲလျှောက်ထားသူ (Co-Applicant)", opt_labels, key="la_co")
                    sel_g2 = st.selectbox("အာမခံသူ (၂) (Guarantor 2)", opt_labels, key="la_g2")

                st.markdown("#### ၂။ လျှောက်ထားသည့် ချေးငွေအသေးစိတ်")
                c1, c2, c3 = st.columns(3)
                with c1:
                    req_product = st.selectbox("Loan Product *", list(PRODUCT_CONFIG.keys()), key="la_prod")
                with c2:
                    req_amount = st.number_input("Requested Amount (MMK) *", min_value=0.0, value=10000000.0, step=100000.0, format="%.2f", key="la_amt")
                with c3:
                    req_term = st.selectbox(
                        "Term / Tenor *",
                        list(PRODUCT_CONFIG[req_product]["terms"].keys()),
                        key=f"la_term_{req_product}",
                    )

                def_sector = get_default_sector_for_product(req_product)
                sec_idx = SECTOR_LABELS_P1.index(def_sector) if def_sector in SECTOR_LABELS_P1 else len(SECTOR_LABELS_P1) - 1
                sc1, sc2, sc3, sc4 = st.columns([2, 1, 1, 1])
                with sc1:
                    req_sector = st.selectbox(
                        "လုပ်ငန်းကဏ္ဍ (ပူးတွဲ - ၁) *",
                        SECTOR_LABELS_P1,
                        index=sec_idx,
                        key=f"la_sec_{req_product}",
                    )
                with sc2:
                    req_msme = st.selectbox("MSMEs အမျိုးအစား", MSME_OPTIONS, index=1, key="la_msme")
                with sc3:
                    req_related = st.selectbox("ဆက်နွယ်သူ (ရှိ/မရှိ)", RELATED_PARTY_OPTIONS, index=0, key="la_rel")
                with sc4:
                    req_cap_excess = st.text_input("အဓိကမတည် ၁၀% ကျော်", value="-", key="la_cap")

                c1, c2 = st.columns(2)
                with c1:
                    req_col_type = st.selectbox("Collateral Type (အာမခံအမျိုးအစား)", COLLATERAL_TYPES, key="la_col_type")
                with c2:
                    req_col_desc = st.text_input("Collateral Description (အာမခံပစ္စည်း အသေးစိတ်)", key="la_col_desc")

                req_col_addr = st.text_input("Collateral Address (အာမခံလိပ်စာ)", key="la_col_addr")

                if req_col_type != "Unsecured (None)":
                    cv1, cv2 = st.columns(2)
                    with cv1:
                        req_market_value = st.number_input("Market Value (MMK)", min_value=0.0, value=0.0, step=100000.0, format="%.2f", key="la_mv")
                    with cv2:
                        req_fsv = st.number_input("FSV - Forced Sale Value (MMK)", min_value=0.0, value=0.0, step=100000.0, format="%.2f", key="la_fsv")
                else:
                    req_market_value = 0.0
                    req_fsv = 0.0

                st.markdown("#### ၃။ အခြားဘဏ်/အဖွဲ့အစည်းများထံမှ ချေးငွေရယူထားမှုအခြေအနေ (ရှိပါက)")
                c1, c2 = st.columns(2)
                with c1:
                    ext_bank = st.text_input("ဘဏ်/အဖွဲ့အစည်းအမည်", key="la_ext_bank")
                    ext_amt = st.text_input("ချေးငွေပမာဏ", key="la_ext_amt")
                    ext_bal = st.text_input("ချေးငွေလက်ကျန်ပမာဏ", key="la_ext_bal")
                with c2:
                    ext_type = st.text_input("ချေးငွေအမျိုးအစား", key="la_ext_type")
                    ext_pay = st.text_input("လစဉ်ပေးသွင်းရသည့်ငွေ", key="la_ext_pay")
                    ext_col = st.text_input("ပေးအပ်ထားသည့် အာမခံပစ္စည်း", key="la_ext_col")

                submit_app = st.button("Submit Loan Application (Pending အဖြစ် တင်မည်)", type="primary", use_container_width=True)
                if submit_app:
                    app_code, app_name = cif_map[sel_applicant]
                    co_code, co_name = cif_map[sel_co] if sel_co in cif_map else ("", "")
                    g1_code, g1_name = cif_map[sel_g1] if sel_g1 in cif_map else ("", "")
                    g2_code, g2_name = cif_map[sel_g2] if sel_g2 in cif_map else ("", "")
                    new_app_id = generate_next_app_id()

                    if req_amount <= 0:
                        st.warning("ချေးငွေပမာဏကို 0 ထက် ကြီးအောင် ထည့်ပါ။")
                    else:
                        conn = get_db_conn()
                        conn.execute(
                            """
                            INSERT INTO loan_applications (
                                app_id, applicant_code, applicant_name,
                                co_applicant_code, co_applicant_name,
                                g1_code, g1_name, g2_code, g2_name,
                                req_loan_product, sector_mmcb, msme_category, related_party_flag, capital_excess_flag,
                                req_loan_amount, req_loan_term,
                                req_collateral_type, req_collateral_desc, req_collateral_addr,
                                req_market_value, req_fsv,
                                ext_bank_name, ext_loan_type, ext_loan_amount,
                                ext_monthly_pay, ext_balance, ext_collateral,
                                status, created_by, created_at
                            ) VALUES (""" + ", ".join(["?"] * 30) + ")",
                            (
                                new_app_id, app_code, app_name, co_code, co_name, g1_code, g1_name, g2_code, g2_name,
                                req_product, req_sector, req_msme, req_related, req_cap_excess.strip(),
                                req_amount, req_term, req_col_type, req_col_desc.strip(), req_col_addr.strip(),
                                req_market_value, req_fsv,
                                ext_bank.strip(), ext_type.strip(), ext_amt.strip(), ext_pay.strip(), ext_bal.strip(), ext_col.strip(),
                                "Pending", CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            ),
                        )
                        conn.commit()
                        conn.close()
                        log_audit(CURRENT_USER, CURRENT_ROLE, "CREATE_APP", "LoanApplication", new_app_id, f"{app_code} - {app_name} | {req_product} | {req_sector} | {req_amount:,.2f} MMK")
                        st.success(f"**{new_app_id}** ({app_code} - {app_name}) ချေးငွေလျှောက်လွှာကို **Pending** အဖြစ် တင်သွင်းပြီးပါပြီ။")
                        st.rerun()

    with tab_manage:
        df_apps = load_applications_df()
        pending_apps = df_apps[df_apps["status"] == "Pending"] if not df_apps.empty else pd.DataFrame()
        if pending_apps.empty:
            st.info("ပြင်ဆင်/ဖျက်နိုင်သော Pending Loan Application မရှိပါ။")
        else:
            st.dataframe(format_amounts_df(pending_apps[["app_id", "applicant_code", "applicant_name", "req_loan_product", "req_loan_amount", "req_loan_term", "status"]]), use_container_width=True, hide_index=True)
            app_edit_map = {f"{r['app_id']} - {r['applicant_name']} ({r['req_loan_product']})": r for _, r in pending_apps.iterrows()}
            sel_e_app = app_edit_map[st.selectbox("ပြင်/ဖျက် လိုသည့် Pending Application ရွေးပါ", list(app_edit_map.keys()), key="la_edit_sel")]
            eid = sel_e_app["app_id"]

            with st.container(border=True):
                st.markdown(f"#### Edit `{eid}` ({sel_e_app['applicant_name']})")
                ec1, ec2, ec3 = st.columns(3)
                prod_list = list(PRODUCT_CONFIG.keys())
                p_idx = prod_list.index(sel_e_app["req_loan_product"]) if sel_e_app["req_loan_product"] in prod_list else 0
                with ec1:
                    e_prod = st.selectbox("Loan Product", prod_list, index=p_idx, key=f"ea_p_{eid}")
                with ec2:
                    e_amt = st.number_input("Requested Amount (MMK)", min_value=0.0, value=float(sel_e_app["req_loan_amount"] or 0.0), step=100000.0, format="%.2f", key=f"ea_a_{eid}")
                with ec3:
                    t_list = list(PRODUCT_CONFIG[e_prod]["terms"].keys())
                    t_idx = t_list.index(sel_e_app["req_loan_term"]) if sel_e_app["req_loan_term"] in t_list else 0
                    e_term = st.selectbox("Term / Tenor", t_list, index=t_idx, key=f"ea_t_{eid}_{e_prod}")

                cur_sec = str(sel_e_app.get("sector_mmcb") or get_default_sector_for_product(e_prod))
                es_idx = SECTOR_LABELS_P1.index(cur_sec) if cur_sec in SECTOR_LABELS_P1 else len(SECTOR_LABELS_P1) - 1
                es1, es2 = st.columns([2, 1])
                with es1:
                    e_sec = st.selectbox("လုပ်ငန်းကဏ္ဍ (ပူးတွဲ - ၁)", SECTOR_LABELS_P1, index=es_idx, key=f"ea_sec_{eid}")
                with es2:
                    cur_msme = str(sel_e_app.get("msme_category") or "မရှိ")
                    em_idx = MSME_OPTIONS.index(cur_msme) if cur_msme in MSME_OPTIONS else 1
                    e_msme = st.selectbox("MSMEs အမျိုးအစား", MSME_OPTIONS, index=em_idx, key=f"ea_msme_{eid}")

                ec4, ec5 = st.columns(2)
                c_idx = COLLATERAL_TYPES.index(sel_e_app["req_collateral_type"]) if sel_e_app["req_collateral_type"] in COLLATERAL_TYPES else 0
                with ec4:
                    e_col_type = st.selectbox("Collateral Type", COLLATERAL_TYPES, index=c_idx, key=f"ea_ct_{eid}")
                with ec5:
                    e_col_desc = st.text_input("Collateral Description", value=str(sel_e_app["req_collateral_desc"] or ""), key=f"ea_cd_{eid}")

                e_col_addr = st.text_input("Collateral Address (အာမခံလိပ်စာ)", value=str(sel_e_app.get("req_collateral_addr") or ""), key=f"ea_ca_{eid}")

                if e_col_type != "Unsecured (None)":
                    emv1, emv2 = st.columns(2)
                    with emv1:
                        e_mv = st.number_input("Market Value (MMK)", min_value=0.0, value=float(sel_e_app["req_market_value"] or 0.0), step=100000.0, format="%.2f", key=f"ea_mv_{eid}")
                    with emv2:
                        e_fsv = st.number_input("FSV (MMK)", min_value=0.0, value=float(sel_e_app["req_fsv"] or 0.0), step=100000.0, format="%.2f", key=f"ea_fsv_{eid}")
                else:
                    e_mv, e_fsv = 0.0, 0.0

                eb1, eb2 = st.columns(2)
                with eb1:
                    if st.button("💾 Save Changes (ပြင်ဆင်မှု သိမ်းမည်)", type="primary", use_container_width=True, key=f"ea_save_{eid}"):
                        conn = get_db_conn()
                        conn.execute(
                            """
                            UPDATE loan_applications
                            SET req_loan_product=?, sector_mmcb=?, msme_category=?, req_loan_amount=?, req_loan_term=?,
                                req_collateral_type=?, req_collateral_desc=?, req_collateral_addr=?, req_market_value=?, req_fsv=?
                            WHERE app_id=? AND status='Pending'
                            """,
                            (e_prod, e_sec, e_msme, e_amt, e_term, e_col_type, e_col_desc.strip(), e_col_addr.strip(), e_mv, e_fsv, eid),
                        )
                        conn.commit()
                        conn.close()
                        log_audit(CURRENT_USER, CURRENT_ROLE, "EDIT_PENDING_APP", "LoanApplication", eid, f"{e_prod} | {e_sec} | {e_amt:,.2f} MMK | {e_term}")
                        st.success(f"`{eid}` ကို အောင်မြင်စွာ ပြင်ဆင်ပြီးပါပြီ။")
                        st.rerun()
                with eb2:
                    if st.button("🗑️ Delete This Pending Application", use_container_width=True, key=f"ea_del_{eid}"):
                        conn = get_db_conn()
                        conn.execute("DELETE FROM loan_applications WHERE app_id=? AND status='Pending'", (eid,))
                        conn.commit()
                        conn.close()
                        log_audit(CURRENT_USER, CURRENT_ROLE, "DELETE_PENDING_APP", "LoanApplication", eid, f"Deleted pending app for {sel_e_app['applicant_name']}")
                        st.success(f"`{eid}` ကို ဖျက်ပြီးပါပြီ။")
                        st.rerun()
            render_entity_audit_trail("LoanApplication", eid, f"📜 Audit Trail for {eid}")

    st.divider()
    render_entity_audit_trail("LoanApplication", "", "📜 Loan Application Audit Trail (မကြာသေးမီက လုပ်ဆောင်ချက်များ)")


# ---------------------------------------------------------
# PAGE: Loan Approval & Disbursement
# ---------------------------------------------------------
elif menu == "✅ Loan Approval":
    st.title("Loan Approval & Disbursement")
    df_apps = load_applications_df()
    df_loans = load_loans_df()
    approved_apps = df_apps[df_apps["status"] == "Approved"] if not df_apps.empty else pd.DataFrame()

    if approved_apps.empty:
        st.warning("Approved ဖြစ်ပြီးသား Loan Application မရှိသေးပါ။")
    else:
        app_opts = {
            f"{r['app_id']} | {r['applicant_code']} - {r['applicant_name']} ({r['req_loan_product']})": r
            for _, r in approved_apps.iterrows()
        }
        col_form, col_summary = st.columns([1.3, 1], gap="large")
        with col_form:
            with st.container(border=True):
                sel_app_lbl = st.selectbox("Approved Loan Application *", list(app_opts.keys()))
                app_row = app_opts[sel_app_lbl]
                cust_id = app_row["applicant_code"]
                cust_name = app_row["applicant_name"]
                default_prod = app_row["req_loan_product"]
                prod_list = list(PRODUCT_CONFIG.keys())
                prod_idx = prod_list.index(default_prod) if default_prod in prod_list else 0

                existing_for_app = pd.DataFrame()
                if not df_loans.empty and "app_id" in df_loans.columns:
                    existing_for_app = df_loans[(df_loans["app_id"] == app_row["app_id"]) & (df_loans["status"].isin(["Pending", "Approved"]))]

                if not existing_for_app.empty:
                    ex_row = existing_for_app.iloc[0]
                    st.warning(f"⚠️ ဤ `{app_row['app_id']}` ဖြင့် **{ex_row['loan_id']}** ({ex_row['status']}) တင်ပြီးသား ဖြစ်နေပါသည်။")

                c1, c2 = st.columns(2)
                with c1:
                    sel_product = st.selectbox("Loan Product *", prod_list, index=prod_idx)
                    p_cfg = PRODUCT_CONFIG[sel_product]
                with c2:
                    term_keys = list(p_cfg["terms"].keys())
                    term_idx = term_keys.index(app_row["req_loan_term"]) if app_row["req_loan_term"] in term_keys else 0
                    sel_term = st.selectbox("Tenor / Term *", term_keys, index=term_idx)
                    t_info = p_cfg["terms"][sel_term]

                app_sec = str(app_row.get("sector_mmcb") or get_default_sector_for_product(sel_product))
                sec_idx = SECTOR_LABELS_P1.index(app_sec) if app_sec in SECTOR_LABELS_P1 else len(SECTOR_LABELS_P1) - 1
                sel_sector = st.selectbox("လုပ်ငန်းကဏ္ဍ (ပူးတွဲ - ၁) *", SECTOR_LABELS_P1, index=sec_idx, key=f"lap_sec_{app_row['app_id']}")

                sc1, sc2, sc3 = st.columns(3)
                with sc1:
                    cur_msme = str(app_row.get("msme_category") or "မရှိ")
                    m_idx = MSME_OPTIONS.index(cur_msme) if cur_msme in MSME_OPTIONS else 1
                    sel_msme = st.selectbox("MSMEs အမျိုးအစား", MSME_OPTIONS, index=m_idx)
                with sc2:
                    cur_rel = str(app_row.get("related_party_flag") or "မရှိ")
                    r_idx = RELATED_PARTY_OPTIONS.index(cur_rel) if cur_rel in RELATED_PARTY_OPTIONS else 0
                    sel_rel = st.selectbox("ဆက်နွယ်သူ (ရှိ/မရှိ)", RELATED_PARTY_OPTIONS, index=r_idx)
                with sc3:
                    sel_cap = st.text_input("အဓိကမတည် ၁၀% ကျော်", value=str(app_row.get("capital_excess_flag") or "-"))

                c3, c4 = st.columns(2)
                with c3:
                    approve_date = st.date_input("Approval Date", value=datetime.today())
                with c4:
                    disb_date = st.date_input("Disbursement Date", value=datetime.today())

                loan_amount = st.number_input("Approved Loan Amount (MMK) *", min_value=0.0, value=float(app_row["req_loan_amount"] or 0.0), step=100000.0, format="%.2f")
                c5, c6 = st.columns(2)
                with c5:
                    col_idx = COLLATERAL_TYPES.index(app_row["req_collateral_type"]) if app_row["req_collateral_type"] in COLLATERAL_TYPES else 0
                    collateral_type = st.selectbox("Collateral Type *", COLLATERAL_TYPES, index=col_idx)
                with c6:
                    collateral_desc = st.text_input("Collateral Description", value=str(app_row["req_collateral_desc"] or ""))

                collateral_addr = st.text_input("Collateral Address (အာမခံလိပ်စာ)", value=str(app_row.get("req_collateral_addr") or ""))

                with st.expander("🛡️ Insurance, Grant/License & Partial Repayment Diary (Loan စဖွင့်ချိန် တစ်ပါတည်း ဖြည့်ရန်)", expanded=True):
                    dc1, dc2, dc3 = st.columns(3)
                    with dc1:
                        ins_chk = st.checkbox("Insurance (အာမခံ) ပါရှိသည်", value=True, key="la_ins_chk")
                        if ins_chk:
                            ins_ref = st.text_input("Policy No.", key="la_ins_ref")
                            ins_exp = st.date_input("Insurance Expiry Date *", value=disb_date + relativedelta(years=1), key="la_ins_exp")
                            ins_amt = st.number_input("Sum Insured (MMK)", min_value=0.0, value=0.0, step=100000.0, format="%.2f", key="la_ins_amt")
                        else:
                            ins_ref, ins_exp, ins_amt = "", None, 0.0
                    with dc2:
                        lic_chk = st.checkbox("ဂရန် / လိုင်စင် / ကညန သက်တမ်း မှတ်မည်", value=False, key="la_lic_chk")
                        if lic_chk:
                            lic_ref = st.text_input("Grant / License / Vehicle No.", key="la_lic_ref")
                            lic_exp = st.date_input("Expiry Date *", value=disb_date + relativedelta(years=1), key="la_lic_exp")
                        else:
                            lic_ref, lic_exp = "", None
                    with dc3:
                        part_chk = st.checkbox("အရစ်ကျ / Partial ခွဲဆပ်ရက် မှတ်မည်", value=False, key="la_part_chk")
                        if part_chk:
                            part_title = st.text_input("ခေါင်းစဉ်", value="1st Partial Repayment", key="la_part_title")
                            part_due = st.date_input("ပေးသွင်းရမည့်ရက် *", value=disb_date + relativedelta(months=3), key="la_part_due")
                            part_amt = st.number_input("Partial Amount (MMK)", min_value=0.0, value=0.0, step=100000.0, format="%.2f", key="la_part_amt")
                        else:
                            part_title, part_due, part_amt = "", None, 0.0

                tenor_months = t_info["months"]
                monthly_rate_pct = round(t_info["rate"] / 12.0, 2)
                interest_method = "EMI (Reducing)" if p_cfg["method"] == "EMI" else "Bullet (Monthly Interest)"
                maturity_date = disb_date + relativedelta(months=tenor_months)
                next_loan_id = generate_next_loan_id()
                next_ac_no = generate_next_loan_ac_no(sel_product, tenor_months)
                product_display = f"{sel_product} ({sel_term.split(' (')[0]})"
                save_btn = st.button(
                    "Submit Loan for Approval (Pending အဖြစ် သိမ်းမည်)",
                    type="primary",
                    use_container_width=True,
                    disabled=(not existing_for_app.empty),
                )

        with col_summary:
            st.markdown("#### Approval Summary")
            st.markdown(
                f"""
                <div style="background:#f8fafc; border:1px solid #e2e8f0; border-radius:12px; padding:16px 20px; font-size:14px; line-height:1.85;">
                    <table style="width:100%; border-collapse:collapse;">
                        <tr><td style="color:#64748b;">App ID</td><td style="text-align:right; font-weight:600;">{app_row['app_id']}</td></tr>
                        <tr><td style="color:#64748b;">Loan ID / A/C</td><td style="text-align:right; font-weight:600;">{next_loan_id} / {next_ac_no}</td></tr>
                        <tr><td style="color:#64748b;">Customer</td><td style="text-align:right; font-weight:600;">{cust_name} ({cust_id})</td></tr>
                        <tr><td style="color:#64748b;">Product</td><td style="text-align:right; font-weight:600;">{product_display}</td></tr>
                        <tr><td style="color:#64748b;">Sector (ပူးတွဲ-၁)</td><td style="text-align:right; font-weight:600;">{sel_sector}</td></tr>
                        <tr style="background:#fef2f2;"><td style="color:#991b1b; font-weight:600;">Maturity Date</td><td style="text-align:right; color:#991b1b; font-weight:700;">{maturity_date.strftime('%d-%m-%Y')}</td></tr>
                        <tr><td style="color:#64748b;">Amount</td><td style="text-align:right; font-weight:700;">{loan_amount:,.2f} MMK</td></tr>
                        <tr><td style="color:#64748b;">Monthly Rate</td><td style="text-align:right;">{monthly_rate_pct:.2f}% / month</td></tr>
                        <tr><td style="color:#64748b;">Method</td><td style="text-align:right;">{interest_method}</td></tr>
                    </table>
                </div>
                """,
                unsafe_allow_html=True,
            )

        if save_btn and loan_amount > 0:
            conn = get_db_conn()
            conn.execute(
                """
                INSERT INTO loans (
                    loan_id, app_id, loan_ac_no, approve_date, customer_id, customer_name,
                    loan_product, sector_mmcb, msme_category, related_party_flag, capital_excess_flag,
                    disbursement_date, maturity_date, loan_amount,
                    interest_rate_monthly, tenor_months, interest_method,
                    collateral_type, collateral_desc, collateral_addr, status, created_by
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    next_loan_id, app_row["app_id"], next_ac_no, approve_date.strftime("%d-%b-%y"),
                    cust_id, cust_name, product_display, sel_sector, sel_msme, sel_rel, sel_cap.strip(),
                    disb_date.strftime("%d-%m-%y"), maturity_date.strftime("%d-%m-%y"),
                    loan_amount, monthly_rate_pct, tenor_months, interest_method, collateral_type, collateral_desc, collateral_addr.strip(), "Pending", CURRENT_USER,
                ),
            )
            now_dt_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if ins_chk and ins_exp:
                conn.execute(
                    """
                    INSERT INTO loan_diary (
                        loan_id, loan_ac_no, customer_name, category, item_title,
                        ref_no, amount, due_date, status, remark, created_by, created_at
                    ) VALUES (?, ?, ?, 'Insurance', ?, ?, ?, ?, 'Active', ?, ?, ?)
                    """,
                    (
                        next_loan_id, next_ac_no, cust_name,
                        f"{sel_product} - Insurance Renewal",
                        ins_ref.strip(), ins_amt, ins_exp.strftime("%Y-%m-%d"),
                        "Added at Loan Creation", CURRENT_USER, now_dt_str,
                    ),
                )
            if lic_chk and lic_exp:
                conn.execute(
                    """
                    INSERT INTO loan_diary (
                        loan_id, loan_ac_no, customer_name, category, item_title,
                        ref_no, amount, due_date, status, remark, created_by, created_at
                    ) VALUES (?, ?, ?, 'License / Registration', ?, ?, 0, ?, 'Active', ?, ?, ?)
                    """,
                    (
                        next_loan_id, next_ac_no, cust_name,
                        f"{sel_product} - Grant/License Renewal",
                        lic_ref.strip(), lic_exp.strftime("%Y-%m-%d"),
                        "Added at Loan Creation", CURRENT_USER, now_dt_str,
                    ),
                )
            if part_chk and part_due:
                conn.execute(
                    """
                    INSERT INTO loan_diary (
                        loan_id, loan_ac_no, customer_name, category, item_title,
                        ref_no, amount, due_date, status, remark, created_by, created_at
                    ) VALUES (?, ?, ?, 'Partial Repayment', ?, ?, ?, ?, 'Active', ?, ?, ?)
                    """,
                    (
                        next_loan_id, next_ac_no, cust_name,
                        (part_title.strip() or "Partial Repayment"),
                        next_ac_no, part_amt, part_due.strftime("%Y-%m-%d"),
                        "Added at Loan Creation", CURRENT_USER, now_dt_str,
                    ),
                )
            conn.commit()
            conn.close()
            log_audit(CURRENT_USER, CURRENT_ROLE, "CREATE_LOAN", "Loan", next_loan_id, f"App: {app_row['app_id']} | {next_ac_no} | {sel_sector} | {loan_amount:,.2f} MMK")
            st.success(f"**{next_loan_id} ({next_ac_no})** ကို Pending အဖြစ် တင်သွင်းပြီးပါပြီ။")
            st.rerun()

    st.divider()
    if not df_loans.empty:
        st.markdown("#### လက်ရှိ Loan စာရင်းများ")
        st.dataframe(format_amounts_df(df_loans), use_container_width=True, hide_index=True)

        pending_loans = df_loans[df_loans["status"] == "Pending"]
        if not pending_loans.empty:
            st.markdown("#### ✏️ / 🗑️ Manage Pending Loans")
            pmap = {f"{r['loan_id']} ({r['loan_ac_no']}) - {r['customer_name']} | {float(r['loan_amount']):,.2f} MMK": r for _, r in pending_loans.iterrows()}
            sel_pl = pmap[st.selectbox("ပြင်/ဖျက် လိုသည့် Pending Loan ရွေးပါ", list(pmap.keys()), key="pl_manage_sel")]
            pl_id = sel_pl["loan_id"]

            with st.container(border=True):
                pc1, pc2, pc3 = st.columns(3)
                with pc1:
                    pl_amt = st.number_input("Approved Loan Amount (MMK)", min_value=0.0, value=float(sel_pl["loan_amount"] or 0.0), step=100000.0, format="%.2f", key=f"pla_{pl_id}")
                with pc2:
                    cidx = COLLATERAL_TYPES.index(sel_pl["collateral_type"]) if sel_pl["collateral_type"] in COLLATERAL_TYPES else 0
                    pl_col = st.selectbox("Collateral Type", COLLATERAL_TYPES, index=cidx, key=f"plc_{pl_id}")
                with pc3:
                    pl_desc = st.text_input("Collateral Description", value=str(sel_pl["collateral_desc"] or ""), key=f"pld_{pl_id}")
                pl_addr = st.text_input("Collateral Address (အာမခံလိပ်စာ)", value=str(sel_pl.get("collateral_addr") or ""), key=f"plad_{pl_id}")

                pb1, pb2 = st.columns(2)
                with pb1:
                    if st.button("💾 Save Loan Changes", type="primary", use_container_width=True, key=f"pl_save_{pl_id}"):
                        conn = get_db_conn()
                        conn.execute(
                            "UPDATE loans SET loan_amount=?, collateral_type=?, collateral_desc=?, collateral_addr=? WHERE loan_id=? AND status='Pending'",
                            (pl_amt, pl_col, pl_desc.strip(), pl_addr.strip(), pl_id),
                        )
                        conn.commit()
                        conn.close()
                        log_audit(CURRENT_USER, CURRENT_ROLE, "EDIT_PENDING_LOAN", "Loan", pl_id, f"Amount: {pl_amt:,.2f} MMK | {pl_col}")
                        st.success(f"`{pl_id}` ကို ပြင်ဆင်ပြီးပါပြီ။")
                        st.rerun()
                with pb2:
                    if st.button("🗑️ Delete Pending Loan (အပြီးဖျက်မည်)", use_container_width=True, key=f"pl_del_{pl_id}"):
                        conn = get_db_conn()
                        conn.execute("DELETE FROM loans WHERE loan_id=? AND status='Pending'", (pl_id,))
                        conn.commit()
                        conn.close()
                        log_audit(CURRENT_USER, CURRENT_ROLE, "DELETE_PENDING_LOAN", "Loan", pl_id, f"Deleted pending loan {sel_pl['loan_ac_no']}")
                        st.success(f"`{pl_id}` ကို ဖျက်ပြီးပါပြီ။")
                        st.rerun()
            render_entity_audit_trail("Loan", pl_id, f"📜 Audit Trail for {pl_id}")

    st.divider()
    render_entity_audit_trail("Loan", "", "📜 Loan Approval Audit Trail (မကြာသေးမီက လုပ်ဆောင်ချက်များ)")


# ---------------------------------------------------------
# PAGE: Edit Approved Loan Application / Approved Loan
# ---------------------------------------------------------
elif menu == "✏️ Edit Approved App / Loan":
    st.title("Edit Approved Loan Application / Approved Loan")
    tab_eapp, tab_eloan = st.tabs(["📝 Edit Approved Loan Application", "✅ Edit Approved Loan"])

    with tab_eapp:
        df_apps = load_applications_df()
        app_approved = df_apps[df_apps["status"] == "Approved"] if not df_apps.empty else pd.DataFrame()
        if app_approved.empty:
            st.info("ပြင်ဆင်နိုင်သော Approved Loan Application မရှိသေးပါ။")
        else:
            amap = {f"{r['app_id']} | {r['applicant_code']} - {r['applicant_name']} ({r['req_loan_product']})": r for _, r in app_approved.iterrows()}
            sel_arow = amap[st.selectbox("Approved Loan Application ရွေးပါ *", list(amap.keys()), key="eapp_sel")]
            aid = sel_arow["app_id"]
            editable_app_cols = ["req_loan_product", "sector_mmcb", "msme_category", "related_party_flag", "capital_excess_flag", "req_loan_amount", "req_loan_term", "req_collateral_type", "req_collateral_desc", "req_collateral_addr", "req_market_value", "req_fsv", "ext_bank_name", "ext_loan_type", "ext_loan_amount", "ext_monthly_pay", "ext_balance", "ext_collateral"]

            with st.form(f"req_edit_app_{aid}"):
                st.markdown(f"**Application ID:** `{aid}` | **Customer:** {sel_arow['applicant_name']}")
                edit_reason = st.text_input("ပြင်ဆင်ရသည့် အကြောင်းအရင်း (Edit Reason) *")
                new_vals = {}
                for i in range(0, len(editable_app_cols), 2):
                    cp = st.columns(2)
                    for j, col in enumerate(editable_app_cols[i:i + 2]):
                        with cp[j]:
                            cur_v = "" if pd.isna(sel_arow.get(col)) else str(sel_arow.get(col))
                            if col == "sector_mmcb":
                                sidx = SECTOR_LABELS_P1.index(cur_v) if cur_v in SECTOR_LABELS_P1 else len(SECTOR_LABELS_P1) - 1
                                new_vals[col] = st.selectbox(APP_FIELD_LABELS.get(col, col), SECTOR_LABELS_P1, index=sidx, key=f"ea_req_{aid}_{col}")
                            else:
                                new_vals[col] = st.text_input(APP_FIELD_LABELS.get(col, col), value=cur_v, key=f"ea_req_{aid}_{col}")
                if st.form_submit_button("Submit App Edit for Checker Approval", type="primary"):
                    changes = {}
                    for col in editable_app_cols:
                        old_v = "" if pd.isna(sel_arow.get(col)) else str(sel_arow.get(col)).strip()
                        new_v = str(new_vals[col]).strip()
                        if old_v != new_v:
                            changes[col] = {"old": old_v, "new": new_v}
                    if not edit_reason.strip():
                        st.warning("ပြင်ဆင်ရသည့် အကြောင်းအရင်းကို မဖြစ်မနေ ဖြည့်ပါ။")
                    elif not changes:
                        st.warning("ဘာအချက်အလက်မှ မပြောင်းလဲရသေးပါ။")
                    else:
                        conn = get_db_conn()
                        conn.execute(
                            """
                            INSERT INTO app_loan_edit_requests (
                                entity_type, entity_id, entity_label, changes_json, edit_reason,
                                status, requested_by, requested_at
                            ) VALUES (?, ?, ?, ?, ?, 'Pending', ?, ?)
                            """,
                            ("LoanApplication", aid, str(sel_arow["applicant_name"]), json.dumps(changes, ensure_ascii=False), edit_reason.strip(), CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M")),
                        )
                        conn.commit()
                        conn.close()
                        log_audit(CURRENT_USER, CURRENT_ROLE, "REQUEST_APP_EDIT", "LoanApplication", aid, f"Reason: {edit_reason.strip()} | Changes: {json.dumps(changes, ensure_ascii=False)}")
                        st.success(f"`{aid}` အတွက် ပြင်ဆင်ချက်ကို Checker Queue ထံ တင်ပြပြီးပါပြီ။")
            render_entity_audit_trail("LoanApplication", aid, f"📜 Audit Trail for {aid}")

    with tab_eloan:
        df_loans = load_loans_df()
        loans_approved = df_loans[df_loans["status"] == "Approved"] if not df_loans.empty else pd.DataFrame()
        if loans_approved.empty:
            st.info("ပြင်ဆင်နိုင်သော Approved Loan မရှိသေးပါ။")
        else:
            lmap = {f"{r['loan_id']} ({r['loan_ac_no']}) - {r['customer_name']} | {float(r['loan_amount']):,.2f} MMK": r for _, r in loans_approved.iterrows()}
            sel_lrow = lmap[st.selectbox("Approved Loan ရွေးပါ *", list(lmap.keys()), key="eloan_sel")]
            lid = sel_lrow["loan_id"]
            editable_loan_cols = ["approve_date", "disbursement_date", "maturity_date", "loan_amount", "interest_rate_monthly", "tenor_months", "sector_mmcb", "msme_category", "related_party_flag", "capital_excess_flag", "collateral_type", "collateral_desc", "collateral_addr"]

            with st.form(f"req_edit_loan_{lid}"):
                st.markdown(f"**Loan ID:** `{lid}` (`{sel_lrow['loan_ac_no']}`) | **Customer:** {sel_lrow['customer_name']}")
                edit_reason = st.text_input("ပြင်ဆင်ရသည့် အကြောင်းအရင်း (Edit Reason) *")
                new_vals = {}
                for i in range(0, len(editable_loan_cols), 2):
                    cp = st.columns(2)
                    for j, col in enumerate(editable_loan_cols[i:i + 2]):
                        with cp[j]:
                            cur_v = "" if pd.isna(sel_lrow.get(col)) else str(sel_lrow.get(col))
                            if col == "sector_mmcb":
                                sidx = SECTOR_LABELS_P1.index(cur_v) if cur_v in SECTOR_LABELS_P1 else len(SECTOR_LABELS_P1) - 1
                                new_vals[col] = st.selectbox(LOAN_FIELD_LABELS.get(col, col), SECTOR_LABELS_P1, index=sidx, key=f"el_req_{lid}_{col}")
                            else:
                                new_vals[col] = st.text_input(LOAN_FIELD_LABELS.get(col, col), value=cur_v, key=f"el_req_{lid}_{col}")
                if st.form_submit_button("Submit Loan Edit for Checker Approval", type="primary"):
                    changes = {}
                    for col in editable_loan_cols:
                        old_v = "" if pd.isna(sel_lrow.get(col)) else str(sel_lrow.get(col)).strip()
                        new_v = str(new_vals[col]).strip()
                        if old_v != new_v:
                            changes[col] = {"old": old_v, "new": new_v}
                    if not edit_reason.strip():
                        st.warning("ပြင်ဆင်ရသည့် အကြောင်းအရင်းကို မဖြစ်မနေ ဖြည့်ပါ။")
                    elif not changes:
                        st.warning("ဘာအချက်အလက်မှ မပြောင်းလဲရသေးပါ။")
                    else:
                        conn = get_db_conn()
                        conn.execute(
                            """
                            INSERT INTO app_loan_edit_requests (
                                entity_type, entity_id, entity_label, changes_json, edit_reason,
                                status, requested_by, requested_at
                            ) VALUES (?, ?, ?, ?, ?, 'Pending', ?, ?)
                            """,
                            ("Loan", lid, f"{sel_lrow['loan_ac_no']} - {sel_lrow['customer_name']}", json.dumps(changes, ensure_ascii=False), edit_reason.strip(), CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M")),
                        )
                        conn.commit()
                        conn.close()
                        log_audit(CURRENT_USER, CURRENT_ROLE, "REQUEST_LOAN_EDIT", "Loan", lid, f"Reason: {edit_reason.strip()} | Changes: {json.dumps(changes, ensure_ascii=False)}")
                        st.success(f"`{lid}` အတွက် ပြင်ဆင်ချက်ကို Checker Queue ထံ တင်ပြပြီးပါပြီ။")
            render_entity_audit_trail("Loan", lid, f"📜 Audit Trail for {lid}")


# ---------------------------------------------------------
# PAGE: Collection Entry (Maker) - Due Date + Edit/Delete Pending
# ---------------------------------------------------------
elif menu == "💳 Collection Entry":
    st.title("Collection Entry (Maker)")
    tab_col_new, tab_col_manage, tab_col_eslip = st.tabs([
        "➕ New Collection Entry",
        "✏️ Manage Pending Collection",
        "🧾 E-Slip / Receipt (Approved)",
    ])

    with tab_col_new:
        df_loans = load_loans_df()
        approved_loans = df_loans[df_loans["status"] == "Approved"] if not df_loans.empty else pd.DataFrame()
        if approved_loans.empty:
            st.warning("Collection သွင်းရန် Approved ချေးငွေ မရှိသေးပါ။")
        else:
            loan_map = {
                f"{r['loan_ac_no']} - {r['customer_name']} ({r['loan_id']} | {float(r['loan_amount']):,.2f} MMK)": r
                for _, r in approved_loans.iterrows()
            }
            sel_loan = loan_map[st.selectbox("Loan A/C ရွေးပါ *", list(loan_map.keys()), key="col_loan_sel")]
            lid = str(sel_loan["loan_id"])

            conn = get_db_conn()
            df_sched = pd.read_sql_query(
                "SELECT installment_no, due_date, principal_due, interest_due, total_due, status FROM repayment_schedule WHERE loan_id=? ORDER BY installment_no ASC",
                conn,
                params=(lid,),
            )
            pending_insts = {
                int(r[0])
                for r in conn.execute(
                    "SELECT installment_no FROM collection_entries WHERE loan_id=? AND status='Pending'",
                    (lid,),
                ).fetchall()
                if r[0] is not None and int(r[0]) > 0
            }
            conn.close()

            unpaid_df = (
                df_sched[
                    (df_sched["status"] != "Paid")
                    & (~df_sched["installment_no"].isin(pending_insts))
                ]
                if not df_sched.empty
                else pd.DataFrame()
            )
            if pending_insts:
                st.caption(f"Pending Checker Approval ဖြစ်နေသည့် Installment: {', '.join([f'No. {i}' for i in sorted(pending_insts)])} (Double Entry ကာကွယ်ရန် Dropdown မှ ဖယ်ထုတ်ထားပါသည်)")

            inst_options = {}
            if not unpaid_df.empty:
                for _, sr in unpaid_df.iterrows():
                    due_d = parse_date_safe(sr["due_date"])
                    due_disp = due_d.strftime("%d-%b-%Y") if due_d else str(sr["due_date"] or "").strip()
                    lbl = f"No. {int(sr['installment_no'])} | ဆပ်ရမည့်ရက်: {due_disp}"
                    inst_options[lbl] = sr
            inst_options["Manual / Advance / Adjustment"] = None

            sel_inst_lbl = st.selectbox(
                "ဘယ်လအတွက်လဲ (Installment / Due Date) ရွေးပါ *",
                list(inst_options.keys()),
                key="col_inst_sel",
            )
            sel_sr = inst_options[sel_inst_lbl]

            def_p = float(sel_sr["principal_due"]) if sel_sr is not None else 0.0
            def_i = float(sel_sr["interest_due"]) if sel_sr is not None else 0.0
            def_inst_no = int(sel_sr["installment_no"]) if sel_sr is not None else 0

            if sel_sr is not None:
                sel_due_d = parse_date_safe(sel_sr["due_date"])
                sel_due_str = sel_due_d.strftime("%d-%m-%Y") if sel_due_d else str(sel_sr["due_date"] or "-")
                st.info(
                    f"📅 **ဆပ်ရမည့်ရက် (Due Date):** `{sel_due_str}`  |  "
                    f"အရင်း: **{def_p:,.2f} MMK**  |  အတိုး: **{def_i:,.2f} MMK**  |  "
                    f"စုစုပေါင်း: **{(def_p + def_i):,.2f} MMK**"
                )

            with st.form("collection_entry_form", clear_on_submit=True):
                c1, c2, c3 = st.columns(3)
                with c1:
                    trx_date = st.date_input("Date *", value=datetime.today())
                with c2:
                    trx_id = st.text_input("Trx ID (Ref / Voucher)", value="0")
                with c3:
                    channel = st.selectbox("Channel *", COLLECTION_CHANNELS)

                c5, c6 = st.columns(2)
                with c5:
                    cr_p = st.number_input("Cr Principal (MMK) *", min_value=0.0, value=def_p, step=1000.0, format="%.2f")
                with c6:
                    cr_i = st.number_input("Cr Interest (MMK)", min_value=0.0, value=def_i, step=1000.0, format="%.2f")

                with st.expander("Advanced / Adjustment (Dr) — ပုံမှန် Collection ဆိုလျှင် 0.00 ထားပါ", expanded=False):
                    dr_amt = st.number_input("Dr (Increase Balance / Adjustment MMK)", min_value=0.0, value=0.0, step=10000.0, format="%.2f")

                remark = st.text_input("Remark")
                if st.form_submit_button("Submit Collection for Checker Approval", type="primary"):
                    total_recv = round(cr_p + cr_i, 2)
                    conn = get_db_conn()
                    cur = conn.cursor()
                    cur.execute(
                        """
                        INSERT INTO collection_entries (
                            loan_id, loan_ac_no, customer_id, customer_name,
                            trx_date, trx_id, channel, installment_no,
                            dr_amount, cr_principal, cr_interest, total_received,
                            remark, status, created_by, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Pending', ?, ?)
                        """,
                        (
                            lid, sel_loan["loan_ac_no"], sel_loan["customer_id"], sel_loan["customer_name"],
                            trx_date.strftime("%Y-%m-%d"), trx_id.strip(), channel, def_inst_no,
                            dr_amt, cr_p, cr_i, total_recv, remark.strip(),
                            CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        ),
                    )
                    new_col_id = cur.lastrowid
                    conn.commit()
                    conn.close()
                    log_audit(CURRENT_USER, CURRENT_ROLE, "CREATE_COLLECTION", "Collection", str(new_col_id), f"{sel_loan['loan_ac_no']} Inst#{def_inst_no} CrP={cr_p:,.2f} CrI={cr_i:,.2f}")
                    st.success(f"Collection Entry #**{new_col_id}** ကို Pending အဖြစ် တင်သွင်းပြီးပါပြီ။")
                    st.rerun()

        st.divider()
        df_col = load_collections_df()
        if not df_col.empty:
            st.markdown("#### Recent Collection Entries")
            show_c = df_col[["col_id", "loan_ac_no", "customer_name", "trx_date", "trx_id", "channel", "installment_no", "dr_amount", "cr_principal", "cr_interest", "status", "created_by"]]
            st.dataframe(format_amounts_df(show_c), use_container_width=True, hide_index=True)

    with tab_col_manage:
        df_col = load_collections_df()
        pending_col = df_col[df_col["status"] == "Pending"] if not df_col.empty else pd.DataFrame()
        if pending_col.empty:
            st.info("ပြင်ဆင်/ဖျက်နိုင်သော Pending Collection Entry မရှိပါ။")
        else:
            st.dataframe(
                format_amounts_df(
                    pending_col[["col_id", "loan_ac_no", "customer_name", "trx_date", "trx_id", "channel", "installment_no", "dr_amount", "cr_principal", "cr_interest", "status"]]
                ),
                use_container_width=True,
                hide_index=True,
            )
            col_edit_map = {
                f"COL #{int(r['col_id'])} | {r['loan_ac_no']} - {r['customer_name']} | Date: {r['trx_date']} | CrP: {float(r['cr_principal'] or 0.0):,.2f}": r
                for _, r in pending_col.iterrows()
            }
            sel_ec = col_edit_map[st.selectbox("ပြင်/ဖျက် လိုသည့် Pending Collection ရွေးပါ", list(col_edit_map.keys()), key="ec_sel")]
            ec_id = int(sel_ec["col_id"])

            with st.container(border=True):
                st.markdown(f"#### Edit `COL #{ec_id}` — {sel_ec['loan_ac_no']} ({sel_ec['customer_name']})")
                c1, c2, c3 = st.columns(3)
                with c1:
                    cur_dt = parse_date_safe(sel_ec["trx_date"]) or datetime.today().date()
                    ec_date = st.date_input("Date", value=cur_dt, key=f"ec_dt_{ec_id}")
                with c2:
                    ec_trx = st.text_input("Trx ID (Ref / Voucher)", value=str(sel_ec["trx_id"] or "0"), key=f"ec_trx_{ec_id}")
                with c3:
                    ch_idx = COLLECTION_CHANNELS.index(sel_ec["channel"]) if sel_ec["channel"] in COLLECTION_CHANNELS else 0
                    ec_ch = st.selectbox("Channel", COLLECTION_CHANNELS, index=ch_idx, key=f"ec_ch_{ec_id}")

                c4, c5, c6 = st.columns(3)
                with c4:
                    ec_crp = st.number_input("Cr Principal (MMK)", min_value=0.0, value=float(sel_ec["cr_principal"] or 0.0), step=1000.0, format="%.2f", key=f"ec_crp_{ec_id}")
                with c5:
                    ec_cri = st.number_input("Cr Interest (MMK)", min_value=0.0, value=float(sel_ec["cr_interest"] or 0.0), step=1000.0, format="%.2f", key=f"ec_cri_{ec_id}")
                with c6:
                    ec_dr = st.number_input("Dr Adjustment (MMK)", min_value=0.0, value=float(sel_ec["dr_amount"] or 0.0), step=10000.0, format="%.2f", key=f"ec_dr_{ec_id}")

                ec_rem = st.text_input("Remark", value=str(sel_ec["remark"] or ""), key=f"ec_rem_{ec_id}")

                b1, b2 = st.columns(2)
                with b1:
                    if st.button("💾 Save Changes (ပြင်ဆင်မှု သိမ်းမည်)", type="primary", use_container_width=True, key=f"ec_save_{ec_id}"):
                        ec_total = round(ec_crp + ec_cri, 2)
                        conn = get_db_conn()
                        conn.execute(
                            """
                            UPDATE collection_entries
                            SET trx_date=?, trx_id=?, channel=?, dr_amount=?, cr_principal=?, cr_interest=?, total_received=?, remark=?
                            WHERE col_id=? AND status='Pending'
                            """,
                            (ec_date.strftime("%Y-%m-%d"), ec_trx.strip(), ec_ch, ec_dr, ec_crp, ec_cri, ec_total, ec_rem.strip(), ec_id),
                        )
                        conn.commit()
                        conn.close()
                        log_audit(CURRENT_USER, CURRENT_ROLE, "EDIT_PENDING_COLLECTION", "Collection", str(ec_id), f"{sel_ec['loan_ac_no']} CrP={ec_crp:,.2f} CrI={ec_cri:,.2f} Dr={ec_dr:,.2f}")
                        st.success(f"`COL #{ec_id}` ကို အောင်မြင်စွာ ပြင်ဆင်ပြီးပါပြီ။")
                        st.rerun()
                with b2:
                    if st.button("🗑️ Delete Pending Collection (ဖျက်မည်)", use_container_width=True, key=f"ec_del_{ec_id}"):
                        conn = get_db_conn()
                        conn.execute("DELETE FROM collection_entries WHERE col_id=? AND status='Pending'", (ec_id,))
                        conn.commit()
                        conn.close()
                        log_audit(CURRENT_USER, CURRENT_ROLE, "DELETE_PENDING_COLLECTION", "Collection", str(ec_id), f"Deleted pending collection for {sel_ec['loan_ac_no']}")
                        st.success(f"`COL #{ec_id}` ကို ဖျက်ပြီးပါပြီ။")
                        st.rerun()
            render_entity_audit_trail("Collection", str(ec_id), f"📜 Audit Trail for COL #{ec_id}")

    with tab_col_eslip:
        df_col = load_collections_df()
        app_col = df_col[df_col["status"] == "Approved"].copy() if not df_col.empty else pd.DataFrame()
        if app_col.empty:
            st.info("E-Slip ထုတ်နိုင်သော Approved Collection မရှိသေးပါ။")
        else:
            app_col = app_col.sort_values(by=["col_id"], ascending=[False])
            emap = {
                f"TMF-REC-{int(r['col_id']):06d} | {r['loan_ac_no']} - {r['customer_name']} | {r['trx_date']} | Total: {(float(r['cr_principal'] or 0)+float(r['cr_interest'] or 0)):,.2f} MMK": r
                for _, r in app_col.iterrows()
            }
            sel_e_row = emap[st.selectbox("E-Slip ထုတ်လိုသည့် Approved Collection ရွေးပါ *", list(emap.keys()), key="eslip_sel")]
            render_collection_eslip(sel_e_row)


# ---------------------------------------------------------
# PAGE: Checker Queue (Auto-refresh every 15s)
# ---------------------------------------------------------
elif menu == "🛡️ Checker Queue":
    st.title("Checker Queue (Dual Control)")
    render_checker_queue_realtime()


# ---------------------------------------------------------
# PAGE: User Management (Supports maker / checker / admin)
# ---------------------------------------------------------
elif menu == "👤 User Management":
    st.title("User Management")
    tab_add, tab_list = st.tabs(["➕ Create New User", "👥 Manage Existing Users"])
    with tab_add:
        with st.form("create_user_form", clear_on_submit=True):
            c1, c2 = st.columns(2)
            with c1:
                new_uname = st.text_input("Username *")
                new_fullname = st.text_input("Full Name")
            with c2:
                new_role = st.selectbox("Role *", ["maker", "checker", "admin"])
                new_pass = st.text_input("Initial Password *", type="password")
            if st.form_submit_button("Create User", type="primary"):
                if not new_uname.strip() or not new_pass.strip():
                    st.warning("Username နှင့် Password ကို မဖြစ်မနေ ဖြည့်ပါ။")
                else:
                    try:
                        conn = get_db_conn()
                        conn.execute(
                            "INSERT INTO users (username, password_hash, role, full_name, is_active, created_at) VALUES (?, ?, ?, ?, 1, ?)",
                            (new_uname.strip(), hash_password(new_pass), new_role, new_fullname.strip(), datetime.now().strftime("%Y-%m-%d %H:%M")),
                        )
                        conn.commit()
                        conn.close()
                        log_audit(CURRENT_USER, CURRENT_ROLE, "CREATE_USER", "User", new_uname.strip(), f"Created role={new_role}")
                        st.success(f"User '{new_uname.strip()}' ({new_role}) ကို ဖန်တီးပြီးပါပြီ။")
                    except sqlite3.IntegrityError:
                        st.error("ဒီ Username ရှိပြီးသား ဖြစ်နေပါသည်။")

    with tab_list:
        conn = get_db_conn()
        df_u = pd.read_sql_query("SELECT username, full_name, role, is_active, created_at FROM users ORDER BY username ASC", conn)
        conn.close()
        df_u["Status"] = df_u["is_active"].apply(lambda x: "Active" if x == 1 else "Inactive")
        st.dataframe(df_u[["username", "full_name", "role", "Status", "created_at"]], use_container_width=True, hide_index=True)

        st.divider()
        sel_u = st.selectbox("User ရွေးပါ", df_u["username"].tolist())
        c1, c2, c3 = st.columns(3)
        with c1:
            reset_pw = st.text_input("New Password (Reset ချရန်)", type="password", key="admin_reset_pw")
            if st.button("Reset Password", type="primary", use_container_width=True):
                if reset_pw.strip():
                    conn = get_db_conn()
                    conn.execute("UPDATE users SET password_hash=? WHERE username=?", (hash_password(reset_pw), sel_u))
                    conn.commit()
                    conn.close()
                    log_audit(CURRENT_USER, CURRENT_ROLE, "RESET_PASSWORD", "User", sel_u, "Password reset")
                    st.success(f"'{sel_u}' ၏ Password ပြောင်းလဲပြီးပါပြီ။")
        with c2:
            cur_status = int(df_u.loc[df_u["username"] == sel_u, "is_active"].iloc[0])
            st.write("")
            st.write("")
            if st.button("Deactivate (ပိတ်မည်)" if cur_status == 1 else "Activate (ပြန်ဖွင့်မည်)", use_container_width=True):
                if sel_u == CURRENT_USER and cur_status == 1:
                    st.warning("ကိုယ့် Account ကို ပြန်ပိတ်လို့ မရပါဘူး။")
                else:
                    new_st = 0 if cur_status == 1 else 1
                    conn = get_db_conn()
                    conn.execute("UPDATE users SET is_active=? WHERE username=?", (new_st, sel_u))
                    conn.commit()
                    conn.close()
                    log_audit(CURRENT_USER, CURRENT_ROLE, "TOGGLE_USER_STATUS", "User", sel_u, f"is_active={new_st}")
                    st.rerun()
        with c3:
            st.write("")
            st.write("")
            if st.button("🗑️ Delete Permanently (အပြီးဖျက်မည်)", use_container_width=True):
                if sel_u == CURRENT_USER:
                    st.warning("ကိုယ့် Account ကို အပြီးဖျက်လို့ မရပါဘူး။")
                else:
                    conn = get_db_conn()
                    conn.execute("DELETE FROM users WHERE username=?", (sel_u,))
                    conn.commit()
                    conn.close()
                    log_audit(CURRENT_USER, CURRENT_ROLE, "DELETE_USER", "User", sel_u, "Deleted permanently")
                    st.rerun()
        render_entity_audit_trail("User", sel_u, f"📜 Audit Trail for User: {sel_u}")


# ---------------------------------------------------------
# PAGE: Repayment Schedule
# ---------------------------------------------------------
elif menu == "📅 Repayment Schedule":
    st.title("Repayment Schedule")
    df_loans = load_loans_df()
    approved_loans = df_loans[df_loans["status"] == "Approved"] if not df_loans.empty else pd.DataFrame()

    if approved_loans.empty:
        st.info("Approved ဖြစ်ပြီးသား ချေးငွေ မရှိသေးပါ။")
    else:
        loan_options = {f"{r['loan_id']} ({r['loan_ac_no']}) - {r['customer_name']} | {r['loan_product']}": r for _, r in approved_loans.iterrows()}
        sel_loan = loan_options[st.selectbox("ချေးငွေ ရွေးချယ်ပါ *", list(loan_options.keys()))]
        sel_lid = sel_loan["loan_id"]

        if st.button("♻️ Regenerate Schedule (DB အဟောင်းဖျက်ပြီး ပြန်တွက်မည်)", key=f"regen_{sel_lid}", type="primary"):
            conn = get_db_conn()
            generate_and_save_schedule(conn.cursor(), sel_loan)
            conn.commit()
            conn.close()
            log_audit(CURRENT_USER, CURRENT_ROLE, "REGENERATE_SCHEDULE", "Loan", sel_lid, "Regenerated repayment schedule")
            st.rerun()

        conn = get_db_conn()
        df_sched = pd.read_sql_query(
            "SELECT installment_no, due_date, principal_due, interest_due, total_due, ending_balance, status, paid_date FROM repayment_schedule WHERE loan_id=? ORDER BY installment_no ASC",
            conn,
            params=(sel_lid,),
        )
        conn.close()

        if df_sched.empty:
            st.warning("DB ထဲတွင် Schedule မသိမ်းရသေးပါ — Live Calculation ဖြင့် ပြသနေပါသည်။")
            try:
                start_date = datetime.strptime(str(sel_loan["disbursement_date"]), "%d-%m-%y")
            except Exception:
                start_date = datetime.today()

            loan_amount = float(sel_loan["loan_amount"])
            monthly_rate = float(sel_loan["interest_rate_monthly"]) / 100.0
            months = int(sel_loan["tenor_months"])
            method = str(sel_loan["interest_method"])

            live_rows = []
            if "EMI" in method:
                emi_raw = (
                    loan_amount
                    * (monthly_rate * (1 + monthly_rate) ** months)
                    / ((1 + monthly_rate) ** months - 1)
                )
                balance = round(loan_amount, 2)
                for i in range(1, months + 1):
                    due_date = (start_date + relativedelta(months=i)).strftime("%Y-%m-%d")
                    interest_amt = round(balance * monthly_rate, 2)
                    if i < months:
                        principal_amt = round(emi_raw - interest_amt, 2)
                        total_amt = round(principal_amt + interest_amt, 2)
                        balance = round(balance - principal_amt, 2)
                    else:
                        principal_amt = round(balance, 2)
                        total_amt = round(principal_amt + interest_amt, 2)
                        balance = 0.00
                    live_rows.append({
                        "installment_no": i,
                        "due_date": due_date,
                        "principal_due": principal_amt,
                        "interest_due": interest_amt,
                        "total_due": total_amt,
                        "ending_balance": balance,
                        "status": "Preview",
                        "paid_date": None,
                    })
            else:
                mi = round(loan_amount * monthly_rate, 2)
                for i in range(1, months + 1):
                    due_date = (start_date + relativedelta(months=i)).strftime("%Y-%m-%d")
                    p_amt = 0.00 if i < months else round(loan_amount, 2)
                    bal = round(loan_amount, 2) if i < months else 0.00
                    live_rows.append({
                        "installment_no": i,
                        "due_date": due_date,
                        "principal_due": p_amt,
                        "interest_due": mi,
                        "total_due": round(mi + p_amt, 2),
                        "ending_balance": bal,
                        "status": "Preview",
                        "paid_date": None,
                    })
            df_sched = pd.DataFrame(live_rows)

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Loan Amount (MMK)", f"{float(sel_loan['loan_amount']):,.2f}")
        m2.metric("Tenor", f"{int(sel_loan['tenor_months'])} Months")
        m3.metric("Total Interest (MMK)", f"{float(df_sched['interest_due'].sum()):,.2f}")
        m4.metric("Total Repayment (MMK)", f"{float(df_sched['total_due'].sum()):,.2f}")

        show_sched = df_sched.rename(columns={
            "installment_no": "လ (No.)", "due_date": "ပြန်ဆပ်ရက်စွဲ", "principal_due": "အရင်း",
            "interest_due": "အတိုး", "total_due": "စုစုပေါင်း", "ending_balance": "လက်ကျန်အရင်း",
            "status": "အခြေအနေ", "paid_date": "ပေးသွင်းရက်စွဲ",
        })
        st.dataframe(format_amounts_df(show_sched), use_container_width=True, hide_index=True)

        rows_html = "".join([
            f"<tr><td style='text-align:center;'>{int(sr['installment_no'])}</td><td style='text-align:center;'>{sr['due_date']}</td>"
            f"<td style='text-align:right;'>{float(sr['principal_due']):,.2f}</td><td style='text-align:right;'>{float(sr['interest_due']):,.2f}</td>"
            f"<td style='text-align:right; font-weight:600;'>{float(sr['total_due']):,.2f}</td><td style='text-align:right;'>{float(sr['ending_balance']):,.2f}</td>"
            f"<td style='text-align:center;'>{sr['status']}</td></tr>"
            for _, sr in df_sched.iterrows()
        ])

        print_html = f"""
        <button onclick="printSchedule()" style="background:#6b0f1a; color:#fff; border:none; padding:10px 22px; border-radius:8px; font-size:15px; font-weight:600; cursor:pointer;">
            🖨️ Print Repayment Schedule (A4 / PDF)
        </button>
        <script>
        function printSchedule() {{
            var w = window.open('', '_blank', 'width=900,height=700');
            w.document.write(`<!DOCTYPE html><html><head><title>Repayment Schedule - {sel_lid}</title>
            <style>
                body {{ font-family:'Pyidaungsu','Segoe UI',Arial,sans-serif; padding:24px; font-size:12.5px; color:#1e293b; }}
                .header {{ text-align:center; border-bottom:2px solid #6b0f1a; padding-bottom:10px; margin-bottom:16px; }}
                .header h2 {{ margin:0; color:#6b0f1a; }}
                .info-grid, table.sched {{ width:100%; border-collapse:collapse; margin-bottom:16px; }}
                .info-grid td, table.sched td {{ padding:5px 8px; border:1px solid #cbd5e1; }}
                .info-label {{ background:#f1f5f9; font-weight:600; width:20%; }}
                table.sched th {{ background:#6b0f1a; color:#fff; padding:7px 6px; border:1px solid #6b0f1a; }}
                .totals-row td {{ background:#fef2f2; font-weight:700; border-top:2px solid #6b0f1a; }}
                .signatures {{ width:100%; margin-top:40px; text-align:center; }}
                .signatures td {{ width:33%; padding-top:35px; font-size:12px; }}
                .sig-line {{ border-top:1px solid #334155; width:70%; margin:0 auto 6px auto; }}
            </style></head><body>
            <div class="header"><h2>TREASURE MILLIONS FINANCE CO., LTD.</h2><p>ချေးငွေပြန်ဆပ်မှု အရစ်ကျဇယား (Loan Repayment Schedule)</p></div>
            <table class="info-grid">
                <tr><td class="info-label">Loan ID</td><td>{sel_loan['loan_id']}</td><td class="info-label">Customer ID</td><td>{sel_loan['customer_id']}</td></tr>
                <tr><td class="info-label">Loan A/C No.</td><td>{sel_loan['loan_ac_no']}</td><td class="info-label">Customer Name</td><td><strong>{sel_loan['customer_name']}</strong></td></tr>
                <tr><td class="info-label">Loan Product</td><td>{sel_loan['loan_product']}</td><td class="info-label">Loan Amount</td><td><strong>{float(sel_loan['loan_amount']):,.2f} MMK</strong></td></tr>
                <tr><td class="info-label">Disbursement Date</td><td>{sel_loan['disbursement_date']}</td><td class="info-label">Maturity Date</td><td>{sel_loan['maturity_date']}</td></tr>
            </table>
            <table class="sched"><thead><tr><th>လ</th><th>ပြန်ဆပ်ရက်စွဲ</th><th>အရင်း</th><th>အတိုး</th><th>စုစုပေါင်း</th><th>လက်ကျန်အရင်း</th><th>အခြေအနေ</th></tr></thead>
            <tbody>{rows_html}<tr class="totals-row"><td colspan="2" style="text-align:center;">စုစုပေါင်း</td>
            <td style="text-align:right;">{float(df_sched['principal_due'].sum()):,.2f}</td>
            <td style="text-align:right;">{float(df_sched['interest_due'].sum()):,.2f}</td>
            <td style="text-align:right;">{float(df_sched['total_due'].sum()):,.2f}</td><td colspan="2"></td></tr></tbody></table>
            <table class="signatures"><tr>
                <td><div class="sig-line"></div>ပြင်ဆင်သူ (Prepared By)</td>
                <td><div class="sig-line"></div>စစ်ဆေးအတည်ပြုသူ (Approved By)</td>
                <td><div class="sig-line"></div>ချေးငွေလက်ခံသူ (Customer)<br><small>{sel_loan['customer_name']}</small></td>
            </tr></table></body></html>`);
            w.document.close(); w.focus(); setTimeout(function(){{ w.print(); }}, 400);
        }}
        </script>
        """
        components.html(print_html, height=70)
        render_entity_audit_trail("Loan", sel_lid, f"📜 Audit Trail for {sel_lid}")


# ---------------------------------------------------------
# PAGE: Loan Calculator
# ---------------------------------------------------------
elif menu == "🧮 Loan Calculator":
    st.title("Loan Calculator & Repayment Schedule")
    p1, p2, p3 = st.columns(3)
    with p1:
        product = st.selectbox("Loan Product", list(PRODUCT_CONFIG.keys()), index=0)
        config = PRODUCT_CONFIG[product]
    with p2:
        term_name = st.selectbox("Terms", list(config["terms"].keys()))
        term_info = config["terms"][term_name]
    with p3:
        start_date = st.date_input("Start Date", value=datetime.today())

    a1, a2, a3 = st.columns(3)
    with a1:
        raw_amount = st.number_input("Sale Price (MMK)" if config["has_down_payment"] else "Loan Amount (MMK)", min_value=0.0, value=10000000.0, step=100000.0, format="%.2f")
    with a2:
        if config["has_down_payment"]:
            dp_str = st.selectbox("Down Payment", config["down_payments"])
            dp_amount = raw_amount * (float(dp_str.replace("%", "")) / 100.0)
            loan_limit = raw_amount - dp_amount
            sale_commission = raw_amount * (config["sale_commission_pct"] / 100.0)
            st.info(f"Down Payment ({dp_str}): **{dp_amount:,.2f}** | Loan Limit: **{loan_limit:,.2f}**")
        else:
            dp_amount, loan_limit, sale_commission = 0.0, raw_amount, 0.0
            st.info(f"Method: {'EMI Reducing' if config['method']=='EMI' else 'Bullet'}")
    with a3:
        annual_rate, service_pct = term_info["rate"], term_info["service_pct"]
        st.info(f"Interest: {annual_rate:.2f}% p.a. | Service: {service_pct:.2f}%")

    months = term_info["months"]
    monthly_rate = (annual_rate / 100.0) / 12.0
    service_charge = loan_limit * (service_pct / 100.0)
    stamp_duty = loan_limit * (STAMP_DUTY_PCT / 100.0)

    r1c1, r1c2, r1c3 = st.columns(3)
    if config["has_down_payment"]:
        r1c1.metric("Sale Price (MMK)", f"{raw_amount:,.2f}")
        r1c2.metric(f"Down Payment ({dp_str})", f"{dp_amount:,.2f}")
        r1c3.metric("Loan Limit (MMK)", f"{loan_limit:,.2f}")
    else:
        r1c1.metric("Loan Limit (MMK)", f"{loan_limit:,.2f}")
        r1c2.metric(f"Service Charge ({service_pct:.0f}%)", f"{service_charge:,.2f}")
        r1c3.metric(f"Stamp Duty ({STAMP_DUTY_PCT}%)", f"{stamp_duty:,.2f}")

    r2c1, r2c2, r2c3 = st.columns(3)
    if config["has_down_payment"]:
        r2c1.metric(f"Service Charge ({service_pct:.0f}%)", f"{service_charge:,.2f}")
        r2c2.metric(f"Stamp Duty ({STAMP_DUTY_PCT}%)", f"{stamp_duty:,.2f}")
        r2c3.metric("Doc Fee / Sale Comm.", f"{DOC_FEE:,.2f} / {sale_commission:,.2f}")
    else:
        r2c1.metric("Doc Fee (MMK)", f"{DOC_FEE:,.2f}")
        r2c2.metric("Sale Commission", f"{sale_commission:,.2f}")
        r2c3.metric("Total Upfront Fees", f"{(service_charge + stamp_duty + DOC_FEE):,.2f}")

    rows = []
    if loan_limit > 0:
        if config["method"] == "EMI":
            emi_raw = loan_limit * (monthly_rate * (1 + monthly_rate) ** months) / ((1 + monthly_rate) ** months - 1)
            bal = round(loan_limit, 2)
            for i in range(1, months + 1):
                i_amt = round(bal * monthly_rate, 2)
                if i < months:
                    p_amt = round(emi_raw - i_amt, 2)
                    t_amt = round(p_amt + i_amt, 2)
                    bal = round(bal - p_amt, 2)
                else:
                    p_amt = round(bal, 2)
                    t_amt = round(p_amt + i_amt, 2)
                    bal = 0.00
                rows.append({"လ": i, "Due Date": (start_date + relativedelta(months=i)).strftime("%Y-%m-%d"), "Total": f"{t_amt:,.2f}", "Principal": f"{p_amt:,.2f}", "Interest": f"{i_amt:,.2f}", "Balance": f"{bal:,.2f}"})
        else:
            mi = round(loan_limit * monthly_rate, 2)
            for i in range(1, months + 1):
                p_amt = 0.00 if i < months else round(loan_limit, 2)
                bal = round(loan_limit, 2) if i < months else 0.00
                rows.append({"လ": i, "Due Date": (start_date + relativedelta(months=i)).strftime("%Y-%m-%d"), "Total": f"{(mi + p_amt):,.2f}", "Principal": f"{p_amt:,.2f}", "Interest": f"{mi:,.2f}", "Balance": f"{bal:,.2f}"})
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)


# ---------------------------------------------------------
# PAGE: Customer Ledger (With Date Range + Delinquency Banner)
# ---------------------------------------------------------
elif menu == "🧾 Customer Ledger":
    st.title("Customer / Loan Ledger (360° View)")
    df_loans = load_loans_df()
    approved_loans = df_loans[df_loans["status"] == "Approved"] if not df_loans.empty else pd.DataFrame()
    if approved_loans.empty:
        st.info("Approved ချေးငွေ မရှိသေးပါ။")
    else:
        lmap = {f"{r['loan_ac_no']} - {r['customer_name']} ({r['loan_id']})": r for _, r in approved_loans.iterrows()}
        lr = lmap[st.selectbox("Loan A/C ရွေးပါ *", list(lmap.keys()), key="ldg_loan_sel")]
        lid = str(lr["loan_id"])
        cid = str(lr.get("customer_id") or "")
        aid = str(lr.get("app_id") or "")
        loan_amt = round(float(lr["loan_amount"] or 0.0), 2)

        # ဆက်စပ်နေသော CIF နှင့် Loan Application အချက်အလက်များကို ဆွဲထုတ်မည်
        df_cust = load_customers_df()
        df_apps = load_applications_df()
        app_match = df_apps[df_apps["app_id"] == aid] if (not df_apps.empty and aid) else pd.DataFrame()
        app_row = app_match.iloc[0] if not app_match.empty else None

        tab_ldg, tab_cif, tab_app, tab_sched, tab_diary, tab_acc, tab_iis, tab_pen, tab_audit = st.tabs([
            "🧾 Ledger & Status",
            "👤 CIF Detail",
            "📝 Application & Collateral",
            "📅 Repayment Schedule",
            "🛡️ Diary / Insurance",
            "📈 Accrued Income Ledger",
            "⚠️ IIS Ledger (NPL)",
            "🧮 Penalty Breakdown",
            "📜 Audit Trail",
        ])

        # --- TAB 1: Ledger & Delinquency Status ---
        with tab_ldg:
            df_del_all = build_delinquency_df(datetime.today().date())
            del_row = df_del_all[df_del_all["loan_id"] == lid] if not df_del_all.empty else pd.DataFrame()

            c_hdr, c_del = st.columns([1.2, 1])
            with c_hdr:
                st.markdown(
                    f"""
                    <div class="ledger-card">
                        <table class="ledger-table">
                            <tr><td class="lbl">Loan A/C</td><td class="val hi">{lr['loan_ac_no']}</td></tr>
                            <tr><td class="lbl">Customer Name</td><td class="val">{lr['customer_name']}</td></tr>
                            <tr><td class="lbl">Loan Amount</td><td class="val-amt">{loan_amt:,.2f}</td></tr>
                            <tr><td class="lbl">Loan Type</td><td class="val">{lr['loan_product']}</td></tr>
                            <tr><td class="lbl">Tenor (Month)</td><td class="val">{int(lr['tenor_months'])}</td></tr>
                            <tr><td class="lbl">Disbursement Date</td><td class="val">{lr['disbursement_date']}</td></tr>
                            <tr><td class="lbl">Maturity Date</td><td class="val">{lr['maturity_date']}</td></tr>
                        </table>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )
            with c_del:
                if not del_row.empty:
                    dr = del_row.iloc[0]
                    st.markdown("#### Delinquency / Arrears Status")
                    d1, d2 = st.columns(2)
                    d1.metric("Classification", str(dr["classification"]))
                    d2.metric("DPD (Days Past Due)", f"{int(dr['dpd'])} Days")
                    d3, d4 = st.columns(2)
                    d3.metric("Overdue ရစ် / Progress", f"{int(dr['overdue_cnt'])} ရစ် ({dr['progress']})")
                    d4.metric("Total Overdue (MMK)", f"{float(dr['total_overdue']):,.2f}")
                    st.caption(f"Overdue Principal: **{float(dr['overdue_principal']):,.2f}** | Overdue Interest: **{float(dr['overdue_interest']):,.2f}**")

            # --- Repayment Appropriation Waterfall (ဦးစားပေး အစဉ်လိုက် ပေးချေရန်ရှိ) ---
            st.markdown("#### 💰 ပေးချေရန်ရှိ ဦးစားပေး အစဉ်လိုက် (Repayment Appropriation Waterfall)")
            df_pen_wf = load_penalty_log_df(lid)

            # 1a & 1b) Penalty (3.5% p.a.) from penalty_calculation_log ONLY (Not in any GL/Ledger)
            pen_on_acc = round(float(df_pen_wf[df_pen_wf["base_type"] == "ACCRUED_INT"]["penalty_amount"].sum()), 2) if not df_pen_wf.empty else 0.0
            pen_on_prin = round(float(df_pen_wf[df_pen_wf["base_type"] == "OVERDUE_PRIN"]["penalty_amount"].sum()), 2) if not df_pen_wf.empty else 0.0

            # 2) IIS — Suspended Interest (NPL ဖြစ်ပါက)
            iis_int_only = round(float(lr.get("suspended_interest_bal") or 0.0), 2)

            # 3) Accrued Interest (Due Date ကျော် မဆပ်ရသေးသော အတိုး)
            acc_int_only = round(float(lr.get("accrued_interest_bal") or 0.0), 2)

            # 4, 5, 6) Principal breakdown from delinquency dataframe & schedule
            p_os_wf = round(float(del_row.iloc[0]["principal_os"]), 2) if not del_row.empty else loan_amt
            ov_p_wf = round(float(del_row.iloc[0]["overdue_principal"]), 2) if not del_row.empty else 0.0
            cur_p_wf = round(float(del_row.iloc[0]["due_month_principal"]), 2) if not del_row.empty else 0.0
            fut_p_wf = round(max(0.0, p_os_wf - ov_p_wf - cur_p_wf), 2)

            wf_rows = [
                {"Priority": "1a", "Component": "Penalty on Accrued Income (3.5% p.a.)", "Description": "Due ကျော် မဆပ်ရသေးသော အတိုးပေါ် ဒဏ်ကြေး (Bill သီးသန့်)", "Amount (MMK)": pen_on_acc},
                {"Priority": "1b", "Component": "Penalty on Overdue Principal (3.5% p.a.)", "Description": "ပျက်ကွက်အရင်းပေါ် ဒဏ်ကြေး (Bill သီးသန့်)", "Amount (MMK)": pen_on_prin},
                {"Priority": "2", "Component": "IIS — Suspended Interest (NPL)", "Description": "DPD 90+ ဆိုင်းငံ့အတိုး (Cash Basis ဝင်ငွေပြရန်)", "Amount (MMK)": iis_int_only},
                {"Priority": "3", "Component": "Accrued Interest (ပျက်ကွက်အတိုး)", "Description": "Due Date ကျော် မဆပ်ရသေးသော အတိုး (Accrued Income Dr)", "Amount (MMK)": acc_int_only},
                {"Priority": "4", "Component": "Overdue Principal (ကျော်လွန်အရင်း)", "Description": "သတ်မှတ်ရက် ကျော်လွန်နေသော်လည်း မဆပ်ရသေးသော အရင်း", "Amount (MMK)": ov_p_wf},
                {"Priority": "5", "Component": "Current Due Principal (လက်ရှိလ အရင်း)", "Description": "ဒီလ/ဒီနေ့ ပေးသွင်းရန် ကျသင့်နေသော အရင်း", "Amount (MMK)": cur_p_wf},
                {"Priority": "6", "Component": "Future / Unbilled Principal (နောင်အရင်း)", "Description": "သက်တမ်းမစေ့သေးသော လက်ကျန်အရင်း", "Amount (MMK)": fut_p_wf},
            ]
            df_wf = pd.DataFrame(wf_rows)
            tot_settlement = round(float(df_wf["Amount (MMK)"].sum()), 2)
            df_wf_show = df_wf.copy()
            df_wf_show["Amount (MMK)"] = df_wf_show["Amount (MMK)"].apply(lambda x: f"{x:,.2f}")
            st.dataframe(df_wf_show, use_container_width=True, hide_index=True)
            st.info(f"**Full Settlement / Total Payable (အားလုံးပေါင်း ပေးရန်ရှိ):** **`{tot_settlement:,.2f} MMK`**")

            c_d1, c_d2 = st.columns(2)
            with c_d1:
                ldg_from = st.date_input("From Date (optional)", value=None, key="ldg_from")
            with c_d2:
                ldg_to = st.date_input("To Date (optional)", value=None, key="ldg_to")

            df_col = load_collections_df()
            approved_col = df_col[(df_col["status"] == "Approved") & (df_col["loan_id"] == lid)].copy() if not df_col.empty else pd.DataFrame()
            if not approved_col.empty:
                approved_col = approved_col.sort_values(by=["trx_date", "col_id"], ascending=[True, True])

            bal = loan_amt
            ledger_rows = []
            idx_no = 1
            total_dr = 0.0
            total_cr = 0.0
            has_bf = False
            bf_bal = loan_amt

            for _, cr in approved_col.iterrows():
                trx_d = parse_date_safe(cr["trx_date"])
                dr_v = round(float(cr["dr_amount"] or 0.0), 2)
                cr_v = round(float(cr["cr_principal"] or 0.0), 2)

                if ldg_from and trx_d and trx_d < ldg_from:
                    bal = round(bal + dr_v - cr_v, 2)
                    bf_bal = bal
                    has_bf = True
                    continue

                if ldg_to and trx_d and trx_d > ldg_to:
                    continue

                if not ledger_rows:
                    ledger_rows.append({
                        "NO.": "", "Date": "", "Trx ID": "", "Channel": "Opening / B/F" if has_bf else "",
                        "Dr": "", "Cr": "", "Balance": f"{(bf_bal if has_bf else loan_amt):,.2f}",
                    })

                bal = round(bal + dr_v - cr_v, 2)
                total_dr += dr_v
                total_cr += cr_v
                ledger_rows.append({
                    "NO.": idx_no,
                    "Date": cr["trx_date"],
                    "Trx ID": cr["trx_id"] or "0",
                    "Channel": cr["channel"] or "",
                    "Dr": f"{dr_v:,.2f}" if dr_v > 0 else "",
                    "Cr": f"{cr_v:,.2f}" if cr_v > 0 else "",
                    "Balance": f"{bal:,.2f}",
                })
                idx_no += 1

            if not ledger_rows:
                ledger_rows.append({
                    "NO.": "", "Date": "", "Trx ID": "", "Channel": "Opening / B/F" if has_bf else "",
                    "Dr": "", "Cr": "", "Balance": f"{bal:,.2f}",
                })

            df_ldg = pd.DataFrame(ledger_rows)
            st.dataframe(df_ldg, use_container_width=True, hide_index=True)

            m1, m2, m3 = st.columns(3)
            m1.metric("Total Dr (MMK)", f"{total_dr:,.2f}")
            m2.metric("Total Cr Principal (MMK)", f"{total_cr:,.2f}")
            m3.metric("Closing Balance (MMK)", f"{bal:,.2f}")

            st.download_button(
                f"Download {lr['loan_ac_no']} Ledger CSV",
                df_ldg.to_csv(index=False).encode("utf-8-sig"),
                f"ledger_{lr['loan_ac_no']}.csv",
                "text/csv",
            )

            if not approved_col.empty:
                st.divider()
                st.markdown("#### 🧾 Print E-Slip / Receipt (ဤချေးငွေအတွက်)")
                c_emap = {
                    f"TMF-REC-{int(r['col_id']):06d} | Date: {r['trx_date']} | Total: {(float(r['cr_principal'] or 0)+float(r['cr_interest'] or 0)):,.2f} MMK": r
                    for _, r in approved_col.sort_values(by=["col_id"], ascending=[False]).iterrows()
                }
                sel_ldg_eslip = c_emap[
                    st.selectbox("E-Slip ထုတ်လိုသည့် ငွေလက်ခံစာရင်း ရွေးပါ", list(c_emap.keys()), key=f"ldg_eslip_{lid}")
                ]
                render_collection_eslip(sel_ldg_eslip)

        # --- TAB 2: CIF Detail (Applicant + Co-Applicant + Guarantors) ---
        with tab_cif:
            parties = [("Applicant (လျှောက်ထားသူ)", cid)]
            if app_row is not None:
                if str(app_row.get("co_applicant_code") or "").strip():
                    parties.append(("Co-Applicant (ပူးတွဲလျှောက်ထားသူ)", str(app_row["co_applicant_code"])))
                if str(app_row.get("g1_code") or "").strip():
                    parties.append(("Guarantor 1 (အာမခံသူ ၁)", str(app_row["g1_code"])))
                if str(app_row.get("g2_code") or "").strip():
                    parties.append(("Guarantor 2 (အာမခံသူ ၂)", str(app_row["g2_code"])))

            for role_lbl, p_code in parties:
                p_match = df_cust[df_cust["customer_code"] == p_code] if not df_cust.empty else pd.DataFrame()
                with st.expander(f"{role_lbl} — `{p_code}`", expanded=(role_lbl.startswith("Applicant"))):
                    if p_match.empty:
                        st.warning(f"CIF `{p_code}` အချက်အလက် မတွေ့ပါ။")
                    else:
                        prow = p_match.iloc[0]
                        items = [
                            {
                                "Field": CIF_FIELD_LABELS.get(c, c),
                                "Value": (
                                    "စစ်ဆေးပြီး ✅" if str(prow[c]) == "1" else "မစစ်ဆေးရသေး"
                                ) if c in ["aml_cft_checked", "kyc_checked"] else (
                                    "-" if pd.isna(prow[c]) or str(prow[c]).strip() == "" else str(prow[c])
                                ),
                            }
                            for c in df_cust.columns
                            if c not in ["id", "approved_by", "approved_at", "checker_remark"]
                        ]
                        st.dataframe(pd.DataFrame(items), use_container_width=True, hide_index=True)

        # --- TAB 3: Loan Application, Limit & Collateral ---
        with tab_app:
            if app_row is None:
                st.info(f"ဤ Loan ({lid}) နှင့် ချိတ်ဆက်ထားသော Loan Application (`{aid or '-'}`) မတွေ့ပါ။")
            else:
                st.markdown(f"#### Application `{aid}` — Limit & Collateral Summary")
                a1, a2, a3, a4 = st.columns(4)
                a1.metric("Requested Limit (MMK)", f"{float(app_row.get('req_loan_amount') or 0.0):,.2f}")
                a2.metric("Approved Limit (MMK)", f"{loan_amt:,.2f}")
                a3.metric("Market Value (MMK)", f"{float(app_row.get('req_market_value') or 0.0):,.2f}")
                a4.metric("FSV (MMK)", f"{float(app_row.get('req_fsv') or 0.0):,.2f}")

                app_items = [
                    {
                        "Field": APP_FIELD_LABELS.get(c, c),
                        "Value": f"{float(app_row[c]):,.2f} MMK"
                        if c in ["req_loan_amount", "req_market_value", "req_fsv"] and pd.notna(app_row[c])
                        else ("-" if pd.isna(app_row[c]) or str(app_row[c]).strip() == "" else str(app_row[c])),
                    }
                    for c in df_apps.columns
                    if c not in ["approved_by", "approved_at", "checker_remark"]
                ]
                st.dataframe(pd.DataFrame(app_items), use_container_width=True, hide_index=True)

        # --- TAB 4: Repayment Schedule ---
        with tab_sched:
            conn = get_db_conn()
            df_sched = pd.read_sql_query(
                "SELECT installment_no, due_date, principal_due, interest_due, total_due, ending_balance, status, paid_date FROM repayment_schedule WHERE loan_id=? ORDER BY installment_no ASC",
                conn,
                params=(lid,),
            )
            conn.close()
            if df_sched.empty:
                st.info("ဤချေးငွေအတွက် Repayment Schedule မရှိသေးပါ။")
            else:
                show_s = df_sched.rename(columns={
                    "installment_no": "လ (No.)", "due_date": "ပြန်ဆပ်ရက်စွဲ", "principal_due": "အရင်း",
                    "interest_due": "အတိုး", "total_due": "စုစုပေါင်း", "ending_balance": "လက်ကျန်အရင်း",
                    "status": "အခြေအနေ", "paid_date": "ပေးသွင်းရက်စွဲ",
                })
                st.dataframe(format_amounts_df(show_s), use_container_width=True, hide_index=True)

        # --- TAB 5: Diary / Insurance ---
        with tab_diary:
            df_ld = load_diary_df()
            l_diary = df_ld[df_ld["loan_id"] == lid] if not df_ld.empty else pd.DataFrame()
            if l_diary.empty:
                st.info("ဤချေးငွေအတွက် မှတ်တမ်းတင်ထားသော Insurance / License / Partial Diary မရှိသေးပါ။ (Sidebar မှ **📅 Loan Diary & Alerts** တွင် ထည့်သွင်းနိုင်ပါသည်။)")
            else:
                show_ld = l_diary[["diary_id", "category", "item_title", "ref_no", "due_date", "amount", "status", "remark"]].rename(columns={
                    "diary_id": "ID", "category": "အမျိုးအစား", "item_title": "အကြောင်းအရာ",
                    "ref_no": "Ref / Policy / License No.", "due_date": "ကုန်ဆုံး/ဆပ်ရမည့်ရက်",
                    "amount": "ပမာဏ (MMK)", "status": "Status", "remark": "Remark",
                })
                st.dataframe(
                    show_ld.assign(**{"ပမာဏ (MMK)": show_ld["ပမာဏ (MMK)"].apply(lambda x: f"{float(x or 0):,.2f}")}),
                    use_container_width=True,
                    hide_index=True,
                )

        # --- TAB 6: Accrued Income Ledger ---
        with tab_acc:
            st.markdown(f"#### 📈 Accrued Income Ledger — `{lr['loan_ac_no']}` (Status: **{lr.get('accrual_status') or 'ACCRUAL'}**)")
            df_ac_l = load_accrued_ledger_df(lid)
            if df_ac_l.empty:
                st.info("Accrued Income မှတ်တမ်း မရှိသေးပါ။ (**⚙️ EOD & IIS GL Ledger** တွင် EOD Batch Run ပါ။)")
            else:
                st.dataframe(format_amounts_df(df_ac_l[["trx_date", "entry_type", "dr_amount", "cr_amount", "balance", "remark"]]), use_container_width=True, hide_index=True)

        # --- TAB 7: IIS Ledger (NPL) ---
        with tab_iis:
            st.markdown(f"#### ⚠️ Interest in Suspense (IIS) Ledger — `{lr['loan_ac_no']}`")
            df_ii_l = load_iis_ledger_df(lid)
            if df_ii_l.empty:
                st.info("IIS (NPL Suspense) မှတ်တမ်း မရှိသေးပါ။ (DPD 90+ ဖြစ်မှ အလိုအလျောက် စာရင်းဝင်ပါမည်။)")
            else:
                st.dataframe(format_amounts_df(df_ii_l[["trx_date", "entry_type", "dr_amount", "cr_amount", "balance", "remark"]]), use_container_width=True, hide_index=True)

        # --- TAB 8: Penalty Breakdown (3.5% p.a. Bill Log) ---
        with tab_pen:
            st.markdown(f"#### 🧮 Penalty Calculation Breakdown (3.5% p.a.) — `{lr['loan_ac_no']}`")
            st.caption("ဒဏ်ကြေးများကို `Accrued Income Ledger` / `IIS Ledger` / `GL Journal` ထဲ မထည့်ဘဲ လာဆပ်ချိန် ကောက်ခံရန် **Bill Log သီးသန့်** အနေဖြင့် မှတ်တမ်းတင်ထားပါသည်။")
            df_pen_l = load_penalty_log_df(lid)
            if df_pen_l.empty:
                st.info("ဤချေးငွေအတွက် ဒဏ်ကြေးတွက်ချက်မှု မှတ်တမ်း မရှိသေးပါ။ (DPD > 0 ဖြစ်မှ စတင်တွက်ပါမည်။)")
            else:
                p_acc_tot = float(df_pen_l[df_pen_l["base_type"] == "ACCRUED_INT"]["penalty_amount"].sum())
                p_prin_tot = float(df_pen_l[df_pen_l["base_type"] == "OVERDUE_PRIN"]["penalty_amount"].sum())
                pm1, pm2, pm3 = st.columns(3)
                pm1.metric("Penalty on Accrued Income", f"{p_acc_tot:,.2f} MMK")
                pm2.metric("Penalty on Overdue Principal", f"{p_prin_tot:,.2f} MMK")
                pm3.metric("Total Penalty (Bill Only)", f"{(p_acc_tot + p_prin_tot):,.2f} MMK")

                show_pen = df_pen_l[["calc_date", "base_type", "base_amount", "rate_annual", "days", "penalty_amount", "formula_note"]].rename(columns={
                    "calc_date": "တွက်သည့်ရက်စွဲ",
                    "base_type": "အမျိုးအစား (Base Type)",
                    "base_amount": "အခြေခံငွေ (MMK)",
                    "rate_annual": "နှုန်းထား (% p.a.)",
                    "days": "ရက်",
                    "penalty_amount": "ဒဏ်ကြေး (MMK)",
                    "formula_note": "တွက်ချက်မှုပုံစံ (Formula)",
                })
                st.dataframe(show_pen, use_container_width=True, hide_index=True)
                st.download_button(
                    f"📥 Download Penalty Breakdown CSV ({lr['loan_ac_no']})",
                    show_pen.to_csv(index=False).encode("utf-8-sig"),
                    f"penalty_breakdown_{lr['loan_ac_no']}.csv",
                    "text/csv",
                )

        # --- TAB 9: Audit Trail ---
        with tab_audit:
            render_entity_audit_trail("Loan", lid, f"📜 Audit Trail for Loan {lid}")
            if aid:
                render_entity_audit_trail("LoanApplication", aid, f"📜 Audit Trail for Application {aid}")
            if cid:
                render_entity_audit_trail("CIF", cid, f"📜 Audit Trail for CIF {cid}")



# ---------------------------------------------------------
# PAGE: Ledger Listing (Monthly + Date Range Reconciliation)
# ---------------------------------------------------------
elif menu == "📒 Ledger Listing":
    st.title("Ledger Listing (Reconciliation)")
    mode = st.radio("View Mode", ["Monthly (YYYY-MM)", "Date Range (From - To)"], horizontal=True, key="ll_mode")
    df_rec = pd.DataFrame()
    export_tag = ""

    if mode == "Monthly (YYYY-MM)":
        df_col = load_collections_df()
        months_set = {datetime.today().strftime("%Y-%m")}
        if not df_col.empty:
            for d in df_col[df_col["status"] == "Approved"]["trx_date"].dropna():
                ym = parse_ym_key(d)
                if len(ym) == 7:
                    months_set.add(ym)
        months_sorted = sorted(list(months_set), reverse=True)
        sel_ym = st.selectbox("Reconciliation Month (YYYY-MM) *", months_sorted, key="ll_ym")
        df_rec = build_monthly_reconciliation_df(sel_ym)
        export_tag = sel_ym
    else:
        d1, d2 = st.columns(2)
        with d1:
            ll_from = st.date_input("From Date", value=None, key="ll_from")
        with d2:
            ll_to = st.date_input("To Date", value=None, key="ll_to")
        df_rec = build_range_reconciliation_df(ll_from, ll_to)
        export_tag = f"{ll_from or 'start'}_to_{ll_to or 'end'}"

    if df_rec.empty:
        st.info("Approved ချေးငွေ မရှိသေးပါ။")
    else:
        tot_open = float(df_rec["opening_balance"].sum())
        tot_dr = float(df_rec["dr_amount"].sum())
        tot_cr = float(df_rec["cr_principal"].sum())
        tot_close = float(df_rec["closing_balance"].sum())

        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Opening Balance", f"{tot_open:,.2f}")
        c2.metric("Dr", f"{tot_dr:,.2f}")
        c3.metric("Cr", f"{tot_cr:,.2f}")
        c4.metric("Closing Balance", f"{tot_close:,.2f}")

        show_rec = df_rec.rename(columns={
            "opening_balance": "Opening Balance",
            "dr_amount": "Dr",
            "cr_principal": "Cr",
            "closing_balance": "Closing Balance",
        })
        st.dataframe(
            format_amounts_df(show_rec),
            use_container_width=True,
            hide_index=True,
        )
        st.download_button(
            f"Download Ledger Listing ({export_tag}) CSV",
            df_rec.to_csv(index=False).encode("utf-8-sig"),
            f"ledger_listing_{export_tag}.csv",
            "text/csv",
        )


# ---------------------------------------------------------
# PAGE: Collection Follow-up List (For Collection Team)
# ---------------------------------------------------------
elif menu == "📞 Collection Follow-up List":
    st.title("Collection Follow-up List (Collection Team)")
    f1, f2 = st.columns([1, 2])
    with f1:
        as_of_dt = st.date_input("As of Date", value=datetime.today(), key="cfu_asof")
    with f2:
        scope = st.radio(
            "Filter",
            ["Overdue Only (ပျက်ကွက်နေသူများသာ)", "Due This Month (ဒီလကောက်ရမည့်သူများ)", "All Active Loans"],
            horizontal=True,
            key="cfu_scope",
        )

    df_del = build_delinquency_df(as_of_dt)
    if df_del.empty:
        st.info("Approved ချေးငွေ မရှိသေးပါ။")
    else:
        if scope.startswith("Overdue"):
            view = df_del[df_del["overdue_cnt"] > 0].copy()
            view["col_principal"] = view["overdue_principal"]
            view["col_interest"] = view["overdue_interest"]
            view["col_total"] = view["total_overdue"]
        elif scope.startswith("Due This Month"):
            view = df_del[df_del["due_month_total"] > 0].copy()
            view["col_principal"] = view["due_month_principal"]
            view["col_interest"] = view["due_month_interest"]
            view["col_total"] = view["due_month_total"]
        else:
            view = df_del.copy()
            view["col_principal"] = view["overdue_principal"]
            view["col_interest"] = view["overdue_interest"]
            view["col_total"] = view["total_overdue"]

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Accounts", len(view))
        m2.metric("အရင်း (Principal)", f"{float(view['col_principal'].sum()):,.2f}")
        m3.metric("အတိုး (Interest)", f"{float(view['col_interest'].sum()):,.2f}")
        m4.metric("စုစုပေါင်း (Total)", f"{float(view['col_total'].sum()):,.2f}")

        if view.empty:
            st.success("ရွေးချယ်ထားသော Filter အတွက် ကောက်ခံရန် စာရင်းမရှိပါ။")
        else:
            show_cols = view[[
                "loan_ac_no", "customer_name", "phone", "overdue_cnt", "rem_inst",
                "progress", "pending_cnt", "next_due_date", "oldest_due", "dpd",
                "col_principal", "col_interest", "col_total",
            ]].rename(columns={
                "loan_ac_no": "Loan A/C",
                "customer_name": "Customer",
                "phone": "Phone",
                "overdue_cnt": "Overdue ရစ်",
                "rem_inst": "ကျန်ရှိရစ်",
                "progress": "Progress",
                "pending_cnt": "Pending ရစ်",
                "next_due_date": "ကောက်ခံရမည့်ရက် (Next Due)",
                "oldest_due": "Oldest Overdue",
                "dpd": "DPD",
                "col_principal": "အရင်း (Principal)",
                "col_interest": "အတိုး (Interest)",
                "col_total": "စုစုပေါင်း (Total)",
            })
            st.dataframe(format_amounts_df(show_cols), use_container_width=True, hide_index=True)
            st.download_button(
                "Download Collection Follow-up CSV",
                show_cols.to_csv(index=False).encode("utf-8-sig"),
                f"collection_followup_{as_of_dt.strftime('%Y-%m-%d')}.csv",
                "text/csv",
            )


# ---------------------------------------------------------
# PAGE: Loan Diary & Alerts (Insurance, Maturity, Partial, License)
# ---------------------------------------------------------
elif menu == "📅 Loan Diary & Alerts":
    st.title("📅 Loan Diary & Compliance Alerts")
    tab_alerts, tab_add, tab_manage = st.tabs([
        "🔔 Upcoming Alerts (စောင့်ကြည့်ရန်)",
        "➕ Add New Diary Item",
        "✅ Manage / Mark Done",
    ])

    with tab_alerts:
        c1, c2, c3 = st.columns([1, 1.5, 1.5])
        with c1:
            as_of_dt = st.date_input("As of Date", value=datetime.today(), key="diary_asof")
        with c2:
            cat_filter = st.selectbox(
                "Category Filter",
                ["All", "Insurance", "Loan Maturity", "Partial Repayment", "License / Registration", "Other"],
                key="diary_cat_f",
            )
        with c3:
            days_filter = st.selectbox(
                "Timeframe Filter",
                ["Due ≤ 30 Days (အရေးကြီး)", "Due ≤ 60 Days", "Overdue / Expired Only", "All Active"],
                key="diary_days_f",
            )

        df_all = build_master_diary_alerts(as_of_dt)
        if df_all.empty:
            st.info("စောင့်ကြည့်ရန် Diary / Maturity မှတ်တမ်း မရှိသေးပါ။")
        else:
            view = df_all.copy()
            if cat_filter != "All":
                view = view[view["category"] == cat_filter]
            if days_filter == "Overdue / Expired Only":
                view = view[view["days_left"] < 0]
            elif days_filter.startswith("Due ≤ 30"):
                view = view[view["days_left"] <= 30]
            elif days_filter.startswith("Due ≤ 60"):
                view = view[view["days_left"] <= 60]

            m1, m2, m3, m4 = st.columns(4)
            m1.metric("🔴 Overdue / Expired", int((df_all["days_left"] < 0).sum()))
            m2.metric("🟡 Due ≤ 30 Days", int(((df_all["days_left"] >= 0) & (df_all["days_left"] <= 30)).sum()))
            m3.metric("🔵 Due 31–60 Days", int(((df_all["days_left"] > 30) & (df_all["days_left"] <= 60)).sum()))
            m4.metric("Total Shown", len(view))

            if view.empty:
                st.success("ရွေးချယ်ထားသော Filter အတွက် သတိပေးရန် ကိစ္စရပ် မရှိပါ။")
            else:
                show_d = view[[
                    "alert_level", "category", "loan_ac_no", "customer_name",
                    "item_title", "ref_no", "due_date", "days_left", "amount", "source",
                ]].rename(columns={
                    "alert_level": "Alert",
                    "category": "အမျိုးအစား",
                    "loan_ac_no": "Loan A/C",
                    "customer_name": "Customer",
                    "item_title": "အကြောင်းအရာ",
                    "ref_no": "Ref / Policy / License No.",
                    "due_date": "ကုန်ဆုံး/ဆပ်ရမည့်ရက်",
                    "days_left": "ကျန်ရက်",
                    "amount": "ပမာဏ (MMK)",
                    "source": "Source",
                })
                st.dataframe(
                    show_d.assign(**{"ပမာဏ (MMK)": show_d["ပမာဏ (MMK)"].apply(lambda x: f"{x:,.2f}")}),
                    use_container_width=True,
                    hide_index=True,
                )
                st.download_button(
                    "📥 Download Diary Alerts CSV",
                    show_d.to_csv(index=False).encode("utf-8-sig"),
                    f"tmf_diary_alerts_{as_of_dt.strftime('%Y-%m-%d')}.csv",
                    "text/csv",
                )

    with tab_add:
        df_loans = load_loans_df()
        approved_loans = df_loans[df_loans["status"] == "Approved"] if not df_loans.empty else pd.DataFrame()
        loan_choices = {"-- ချေးငွေနှင့် မသက်ဆိုင် (General / Company License) --": None}
        if not approved_loans.empty:
            for _, lr in approved_loans.iterrows():
                loan_choices[f"{lr['loan_ac_no']} - {lr['customer_name']} ({lr['loan_id']})"] = lr

        with st.form("diary_add_form", clear_on_submit=True):
            c1, c2 = st.columns(2)
            with c1:
                sel_l_lbl = st.selectbox("Loan A/C (ရွေးချယ်ရန်)", list(loan_choices.keys()))
                d_cat = st.selectbox(
                    "အမျိုးအစား (Category) *",
                    ["Insurance", "Partial Repayment", "License / Registration", "Other"],
                )
                d_title = st.text_input("အကြောင်းအရာ *", placeholder="ဥပမာ - Motor Insurance Renewal / ကညန လိုင်စင် / 1st Partial Payment")
            with c2:
                d_due = st.date_input("သက်တမ်းကုန်ရက် / ပေးသွင်းရမည့်ရက် *", value=datetime.today())
                d_ref = st.text_input("Policy No. / License No. / Ref")
                d_amt = st.number_input("ပမာဏ (Sum Insured / Partial Amt MMK)", min_value=0.0, value=0.0, step=100000.0, format="%.2f")
            d_rem = st.text_input("Remark")

            if st.form_submit_button("💾 Save to Diary", type="primary"):
                if not d_title.strip():
                    st.warning("အကြောင်းအရာကို မဖြစ်မနေ ဖြည့်ပေးပါ။")
                else:
                    lrow = loan_choices[sel_l_lbl]
                    lid = str(lrow["loan_id"]) if lrow is not None else ""
                    lac = str(lrow["loan_ac_no"]) if lrow is not None else "-"
                    cname = str(lrow["customer_name"]) if lrow is not None else "General"
                    conn = get_db_conn()
                    cur = conn.cursor()
                    cur.execute(
                        """
                        INSERT INTO loan_diary (
                            loan_id, loan_ac_no, customer_name, category, item_title,
                            ref_no, amount, due_date, status, remark, created_by, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Active', ?, ?, ?)
                        """,
                        (
                            lid, lac, cname, d_cat, d_title.strip(),
                            d_ref.strip(), d_amt, d_due.strftime("%Y-%m-%d"),
                            d_rem.strip(), CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        ),
                    )
                    new_did = cur.lastrowid
                    conn.commit()
                    conn.close()
                    log_audit(CURRENT_USER, CURRENT_ROLE, "CREATE_DIARY", "Diary", str(new_did), f"{d_cat} | {lac} | {d_title.strip()} | Due: {d_due}")
                    st.success(f"Diary မှတ်တမ်း #{new_did} ကို အောင်မြင်စွာ သိမ်းဆည်းပြီးပါပြီ။")
                    st.rerun()

    with tab_manage:
        df_d = load_diary_df()
        if df_d.empty:
            st.info("မှတ်တမ်းတင်ထားသော Diary Item မရှိသေးပါ။")
        else:
            st.dataframe(df_d[["diary_id", "category", "loan_ac_no", "customer_name", "item_title", "ref_no", "due_date", "amount", "status"]], use_container_width=True, hide_index=True)
            active_d = df_d[df_d["status"] == "Active"]
            if not active_d.empty:
                dmap = {f"#{int(r['diary_id'])} | {r['category']} | {r['loan_ac_no']} - {r['item_title']} (Due: {r['due_date']})": r for _, r in active_d.iterrows()}
                sel_dr = dmap[st.selectbox("ပြီးစီး/သက်တမ်းတိုးပြီး မှတ်သားလိုသည့် Item ရွေးပါ", list(dmap.keys()))]
                did = int(sel_dr["diary_id"])
                with st.expander("🔄 Renew (သက်တမ်းကုန်ပြီး အသစ်ပြန်တိုးမည်)", expanded=True):
                    old_due = parse_date_safe(sel_dr["due_date"]) or datetime.today().date()
                    with st.form(f"renew_diary_form_{did}", clear_on_submit=True):
                        rc1, rc2 = st.columns(2)
                        with rc1:
                            r_new_ref = st.text_input("Policy / License / Grant No. (အသစ်)", value=str(sel_dr.get("ref_no") or ""))
                            r_new_amt = st.number_input("ပမာဏ (Sum Insured / Amount MMK)", min_value=0.0, value=float(sel_dr.get("amount") or 0.0), step=100000.0, format="%.2f")
                        with rc2:
                            r_new_due = st.date_input("သက်တမ်းကုန်ရက်အသစ် *", value=old_due + relativedelta(years=1))
                            r_new_rem = st.text_input("Remark", value=f"Renewed from #{did}")

                        if st.form_submit_button("🔄 Confirm Renewal (အဟောင်းပိတ်ပြီး အသစ်သိမ်းမည်)", type="primary"):
                            now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                            conn = get_db_conn()
                            cur = conn.cursor()
                            cur.execute("UPDATE loan_diary SET status='Renewed' WHERE diary_id=?", (did,))
                            cur.execute(
                                """
                                INSERT INTO loan_diary (
                                    loan_id, loan_ac_no, customer_name, category, item_title,
                                    ref_no, amount, due_date, status, remark, created_by, created_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Active', ?, ?, ?)
                                """,
                                (
                                    str(sel_dr.get("loan_id") or ""),
                                    str(sel_dr.get("loan_ac_no") or "-"),
                                    str(sel_dr.get("customer_name") or "-"),
                                    str(sel_dr["category"]),
                                    str(sel_dr.get("item_title") or ""),
                                    r_new_ref.strip(),
                                    r_new_amt,
                                    r_new_due.strftime("%Y-%m-%d"),
                                    r_new_rem.strip(),
                                    CURRENT_USER,
                                    now_s,
                                ),
                            )
                            new_rid = cur.lastrowid
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, "RENEW_DIARY", "Diary", str(new_rid), f"Renewed from #{did} | New Due: {r_new_due} | Ref: {r_new_ref.strip()}")
                            st.success(f"အဟောင်း #{did} ကို Renewed ပြောင်းပြီး၊ အသစ် #{new_rid} ({r_new_due}) ကို သိမ်းဆည်းပြီးပါပြီ။")
                            st.rerun()

                b1, b2 = st.columns(2)
                with b1:
                    if st.button("✅ Mark as Done / Renewed", type="primary", use_container_width=True):
                        conn = get_db_conn()
                        conn.execute("UPDATE loan_diary SET status='Done / Renewed' WHERE diary_id=?", (did,))
                        conn.commit()
                        conn.close()
                        log_audit(CURRENT_USER, CURRENT_ROLE, "COMPLETE_DIARY", "Diary", str(did), f"Marked Done/Renewed: {sel_dr['item_title']}")
                        st.rerun()
                with b2:
                    if st.button("🗑️ Delete Diary Item", use_container_width=True):
                        conn = get_db_conn()
                        conn.execute("DELETE FROM loan_diary WHERE diary_id=?", (did,))
                        conn.commit()
                        conn.close()
                        log_audit(CURRENT_USER, CURRENT_ROLE, "DELETE_DIARY", "Diary", str(did), f"Deleted: {sel_dr['item_title']}")
                        st.rerun()


# ---------------------------------------------------------
# PAGE: Loan Classification / Aging Report (CBM Standard)
# ---------------------------------------------------------
elif menu == "📊 Loan Classification / Aging":
    st.title("Loan Classification / Aging & NPL Report")
    c1, c2, c3 = st.columns(3)
    with c1:
        aging_dt = st.date_input("As of Date (Reporting Date)", value=datetime.today(), key="age_asof")
    with c2:
        cls_filter = st.selectbox(
            "Classification Filter",
            ["All", "NPL Only (Doubtful + Bad Debt)", "Standard", "Standard (Default)", "Watch", "Sub Standard", "Doubtful (NPL)", "Bad Debt (NPL)"],
            key="age_cls",
        )
    df_del = build_delinquency_df(aging_dt)
    with c3:
        prod_opts = ["All"] + (sorted(df_del["loan_product"].dropna().unique().tolist()) if not df_del.empty else [])
        prod_filter = st.selectbox("Product Filter", prod_opts, key="age_prod")

    if df_del.empty:
        st.info("Approved ချေးငွေ မရှိသေးပါ။")
    else:
        base_df = df_del.copy()
        if prod_filter != "All":
            base_df = base_df[base_df["loan_product"] == prod_filter]

        tot_os = float(base_df["principal_os"].sum())
        tot_ov = float(base_df["total_overdue"].sum())
        npl_df = base_df[base_df["dpd"] > 90]
        npl_os = float(npl_df["principal_os"].sum())
        npl_ratio = (npl_os / tot_os * 100.0) if tot_os > 0 else 0.0

        k1, k2, k3, k4 = st.columns(4)
        k1.metric("Total Principal O/S (MMK)", f"{tot_os:,.2f}")
        k2.metric("Total Overdue (MMK)", f"{tot_ov:,.2f}")
        k3.metric("NPL Principal O/S (>90 DPD)", f"{npl_os:,.2f}")
        k4.metric("NPL Ratio (%)", f"{npl_ratio:.2f}%")

        st.markdown("#### ၁။ Portfolio Classification Summary")
        order_cls = [
            "Standard", "Standard (Default)", "Watch",
            "Sub Standard", "Doubtful (NPL)", "Bad Debt (NPL)",
        ]
        sum_rows = []
        for cname in order_cls:
            sub = base_df[base_df["classification"] == cname]
            os_v = float(sub["principal_os"].sum())
            ov_p_v = float(sub["overdue_principal"].sum())
            ov_i_v = float(sub["overdue_interest"].sum())
            pct_v = (os_v / tot_os * 100.0) if tot_os > 0 else 0.0
            sum_rows.append({
                "Classification": cname,
                "Account Count": len(sub),
                "Principal O/S (MMK)": round(os_v, 2),
                "Overdue Principal": round(ov_p_v, 2),
                "Overdue Interest": round(ov_i_v, 2),
                "Total Overdue": round(ov_p_v + ov_i_v, 2),
                "% of Portfolio": f"{pct_v:.2f}%",
            })
        sum_rows.append({
            "Classification": "Total",
            "Account Count": len(base_df),
            "Principal O/S (MMK)": round(tot_os, 2),
            "Overdue Principal": round(float(base_df["overdue_principal"].sum()), 2),
            "Overdue Interest": round(float(base_df["overdue_interest"].sum()), 2),
            "Total Overdue": round(tot_ov, 2),
            "% of Portfolio": "100.00%" if tot_os > 0 else "0.00%",
        })
        df_sum = pd.DataFrame(sum_rows)
        st.dataframe(format_amounts_df(df_sum), use_container_width=True, hide_index=True)

        st.markdown("#### ၂။ Detailed Account-Level Aging List")
        det = base_df.copy()
        if cls_filter == "NPL Only (Doubtful + Bad Debt)":
            det = det[det["dpd"] > 90]
        elif cls_filter != "All":
            det = det[det["classification"] == cls_filter]

        det_show = det[[
            "loan_ac_no", "customer_name", "loan_product", "disbursement_date",
            "principal_os", "oldest_due", "dpd", "classification",
            "overdue_cnt", "overdue_principal", "overdue_interest", "total_overdue",
        ]].rename(columns={
            "loan_ac_no": "Loan A/C No.",
            "customer_name": "Customer Name",
            "loan_product": "Product",
            "disbursement_date": "Disb. Date",
            "principal_os": "Principal O/S (MMK)",
            "oldest_due": "Oldest Unpaid Due",
            "dpd": "DPD",
            "classification": "Classification",
            "overdue_cnt": "Overdue ရစ်",
            "overdue_principal": "Overdue Principal",
            "overdue_interest": "Overdue Interest",
            "total_overdue": "Total Overdue",
        })
        st.dataframe(format_amounts_df(det_show), use_container_width=True, hide_index=True)

        b1, b2 = st.columns(2)
        with b1:
            st.download_button(
                "Download Summary CSV",
                df_sum.to_csv(index=False).encode("utf-8-sig"),
                f"loan_classification_summary_{aging_dt.strftime('%Y-%m-%d')}.csv",
                "text/csv",
            )
        with b2:
            st.download_button(
                "Download Detailed Aging CSV",
                det_show.to_csv(index=False).encode("utf-8-sig"),
                f"loan_aging_detail_{aging_dt.strftime('%Y-%m-%d')}.csv",
                "text/csv",
            )


# ---------------------------------------------------------
# PAGE: CBM Reports (Sector-wise, Collateral-wise, Portfolio Register)
# ---------------------------------------------------------
elif menu == "🏛️ Sector-wise Loan Portfolio":
    st.title("Sector-wise Loan Portfolio (လုပ်ငန်းကဏ္ဍအလိုက် ချေးငွေထုတ်ချေးမှု)")
    c1, c2 = st.columns(2)
    with c1:
        p1_dt = st.date_input("As of Date", value=datetime.today(), key="p1_asof")
    with c2:
        p1_unit = st.radio("Unit", ["ကျပ်သန်း (÷ 1,000,000)", "ကျပ်အပြည့် (MMK)"], horizontal=True, key="p1_unit")
    div_val = 1_000_000.0 if p1_unit.startswith("ကျပ်သန်း") else 1.0
    unit_lbl = "ကျပ်သန်း" if div_val == 1_000_000.0 else "ကျပ် (MMK)"
    df_p1, _, _ = build_annex_reports(p1_dt, div_val)
    if df_p1.empty:
        st.info("Approved ချေးငွေ မရှိသေးပါ။")
    else:
        st.dataframe(df_p1, use_container_width=True, hide_index=True)
        b1, b2 = st.columns([1, 3])
        with b1:
            st.download_button(
                "📥 Download CSV",
                df_p1.to_csv(index=False).encode("utf-8-sig"),
                f"tmf_sector_wise_{p1_dt.strftime('%Y-%m-%d')}.csv",
                "text/csv",
                use_container_width=True,
            )
        with b2:
            render_cbm_print_button(
                df_p1,
                title="Sector-wise Loan Portfolio",
                subtitle=f"{p1_dt.strftime('%d-%m-%Y')} ရက်နေ့ရှိ လုပ်ငန်းကဏ္ဍအလိုက် ချေးငွေထုတ်ချေးမှု",
                annex_label="ပူးတွဲ - ၁",
                unit_label=unit_lbl,
                page_size="A4 portrait",
                btn_label="🖨️ Print (A4 Tall)",
                font_size="11.5px",
            )

elif menu == "🏛️ Collateral-wise Loan Portfolio":
    st.title("Collateral-wise Loan Portfolio (အာမခံအမျိုးအစားအလိုက် ချေးငွေထုတ်ချေးမှု)")
    c1, c2 = st.columns(2)
    with c1:
        p2_dt = st.date_input("As of Date", value=datetime.today(), key="p2_asof")
    with c2:
        p2_unit = st.radio("Unit", ["ကျပ်သန်း (÷ 1,000,000)", "ကျပ်အပြည့် (MMK)"], horizontal=True, key="p2_unit")
    div_val = 1_000_000.0 if p2_unit.startswith("ကျပ်သန်း") else 1.0
    unit_lbl = "ကျပ်သန်း" if div_val == 1_000_000.0 else "ကျပ် (MMK)"
    _, df_p2, _ = build_annex_reports(p2_dt, div_val)
    if df_p2.empty:
        st.info("Approved ချေးငွေ မရှိသေးပါ။")
    else:
        st.dataframe(df_p2, use_container_width=True, hide_index=True)
        b1, b2 = st.columns([1, 3])
        with b1:
            st.download_button(
                "📥 Download CSV",
                df_p2.to_csv(index=False).encode("utf-8-sig"),
                f"tmf_collateral_wise_{p2_dt.strftime('%Y-%m-%d')}.csv",
                "text/csv",
                use_container_width=True,
            )
        with b2:
            render_cbm_print_button(
                df_p2,
                title="Collateral-wise Loan Portfolio",
                subtitle=f"{p2_dt.strftime('%d-%m-%Y')} ရက်နေ့ရှိ အာမခံအမျိုးအစားအလိုက် ချေးငွေထုတ်ချေးမှု",
                annex_label="ပူးတွဲ - ၂",
                unit_label=unit_lbl,
                page_size="A4 portrait",
                btn_label="🖨️ Print (A4 Tall)",
                font_size="11.5px",
            )

elif menu == "🏛️ Loan Portfolio Register":
    st.title("Loan Portfolio Register (ချေးငွေစာရင်း အသေးစိတ်)")
    c1, c2 = st.columns(2)
    with c1:
        p3_dt = st.date_input("As of Date", value=datetime.today(), key="p3_asof")
    with c2:
        p3_unit = st.radio("Unit", ["ကျပ်သန်း (÷ 1,000,000)", "ကျပ်အပြည့် (MMK)"], horizontal=True, key="p3_unit")
    div_val = 1_000_000.0 if p3_unit.startswith("ကျပ်သန်း") else 1.0
    unit_lbl = "ကျပ်သန်း" if div_val == 1_000_000.0 else "ကျပ် (MMK)"
    _, _, df_p3 = build_annex_reports(p3_dt, div_val)
    if df_p3.empty:
        st.info("Approved ချေးငွေ မရှိသေးပါ။")
    else:
        st.dataframe(df_p3, use_container_width=True, hide_index=True)
        b1, b2 = st.columns([1, 3])
        with b1:
            st.download_button(
                "📥 Download CSV",
                df_p3.to_csv(index=False).encode("utf-8-sig"),
                f"tmf_portfolio_register_{p3_dt.strftime('%Y-%m-%d')}.csv",
                "text/csv",
                use_container_width=True,
            )
        with b2:
            render_cbm_print_button(
                df_p3,
                title="Loan Portfolio Register",
                subtitle=f"{p3_dt.strftime('%d-%m-%Y')} ရက်နေ့ရှိ ချေးငွေစာရင်း အသေးစိတ်",
                annex_label="ပူးတွဲ - ၃",
                unit_label=unit_lbl,
                page_size="legal landscape",
                btn_label="🖨️ Print (Legal Wide)",
                font_size="7.5px",
            )


# ---------------------------------------------------------
# REPORTS & LISTS SECTION
# ---------------------------------------------------------
elif menu == "👥 Customer List (CIF)":
    st.title("Customer List (CIF)")
    df_customers = load_customers_df()
    df_approved = df_customers[df_customers["status"] == "Approved"].copy() if not df_customers.empty else pd.DataFrame()
    if df_approved.empty:
        st.info("Approved CIF စာရင်း မရှိသေးပါ။")
    else:
        st.dataframe(df_approved, use_container_width=True, hide_index=True)
        st.download_button("Download CIF CSV", df_approved.to_csv(index=False).encode("utf-8-sig"), "tmf_cif_list.csv", "text/csv")
        st.divider()
        c_list = [f"{r['customer_code']} - {r['full_name']}" for _, r in df_approved.iterrows() if pd.notna(r.get("customer_code"))]
        if c_list:
            sel_c = st.selectbox("Audit Trail ကြည့်လိုသည့် Customer ရွေးပါ", c_list)
            render_entity_audit_trail("CIF", sel_c.split(" - ")[0], f"📜 Audit Trail for {sel_c}")

elif menu == "📋 Loan Application List":
    st.title("Loan Application List")
    df_apps = load_applications_df()
    if df_apps.empty:
        st.info("Loan Application စာရင်း မရှိသေးပါ။")
    else:
        f1, f2 = st.columns([1, 2])
        with f1:
            sel_status = st.selectbox("Status ဖြင့် စစ်ထုတ်ရန်", ["All", "Pending", "Approved", "Rejected"])
        with f2:
            kw = st.text_input("ရှာဖွေရန် (App ID / Customer ID / Name / Product)")

        d1, d2 = st.columns(2)
        with d1:
            app_from = st.date_input("From Date (Application)", value=None, key="app_list_from")
        with d2:
            app_to = st.date_input("To Date (Application)", value=None, key="app_list_to")

        filt = df_apps.copy()
        if sel_status != "All":
            filt = filt[filt["status"] == sel_status]
        if app_from or app_to:
            date_col = "created_at" if "created_at" in filt.columns else "approved_at"
            parsed_d = filt[date_col].apply(parse_date_safe)
            mask = pd.Series(True, index=filt.index)
            if app_from:
                mask &= parsed_d.notna() & (parsed_d >= app_from)
            if app_to:
                mask &= parsed_d.notna() & (parsed_d <= app_to)
            filt = filt[mask]
        if kw.strip():
            k = kw.strip().lower()
            filt = filt[
                filt["app_id"].astype(str).str.lower().str.contains(k, na=False)
                | filt["applicant_code"].astype(str).str.lower().str.contains(k, na=False)
                | filt["applicant_name"].astype(str).str.lower().str.contains(k, na=False)
                | filt["req_loan_product"].astype(str).str.lower().str.contains(k, na=False)
            ]

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Total Applications", len(filt))
        m2.metric("Pending", int((filt["status"] == "Pending").sum()))
        m3.metric("Approved", int((filt["status"] == "Approved").sum()))
        m4.metric("Rejected", int((filt["status"] == "Rejected").sum()))

        st.dataframe(format_amounts_df(filt), use_container_width=True, hide_index=True)
        st.download_button("Download Loan Application List CSV", filt.to_csv(index=False).encode("utf-8-sig"), "tmf_loan_application_list.csv", "text/csv")
        st.divider()
        app_list = [f"{r['app_id']} - {r['applicant_name']} ({r['status']})" for _, r in filt.iterrows()]
        if app_list:
            sel_a = st.selectbox("Audit Trail ကြည့်လိုသည့် Loan Application ရွေးပါ", app_list)
            render_entity_audit_trail("LoanApplication", sel_a.split(" - ")[0], f"📜 Audit Trail for {sel_a}")

elif menu == "📃 Loan Approved List":
    st.title("Loan Approved List")
    df_loans = load_loans_df()
    df_approved_loans = df_loans[df_loans["status"] == "Approved"].copy() if not df_loans.empty else pd.DataFrame()
    if df_approved_loans.empty:
        st.info("Approved ဖြစ်ပြီးသား Loan စာရင်း မရှိသေးပါ။")
    else:
        f1, f2 = st.columns([1, 2])
        with f1:
            prod_opts = ["All"] + sorted(df_approved_loans["loan_product"].dropna().unique().tolist())
            sel_prod = st.selectbox("Loan Product ဖြင့် စစ်ထုတ်ရန်", prod_opts)
        with f2:
            kw = st.text_input("ရှာဖွေရန် (Loan ID / A/C No. / Customer ID / Name)")

        d1, d2 = st.columns(2)
        with d1:
            from_dt = st.date_input("From Date (Disbursement)", value=None, key="lal_from")
        with d2:
            to_dt = st.date_input("To Date (Disbursement)", value=None, key="lal_to")

        filt = df_approved_loans.copy()
        if sel_prod != "All":
            filt = filt[filt["loan_product"] == sel_prod]
        if from_dt or to_dt:
            parsed_dates = filt["disbursement_date"].apply(parse_date_safe)
            mask = pd.Series(True, index=filt.index)
            if from_dt:
                mask &= parsed_dates.notna() & (parsed_dates >= from_dt)
            if to_dt:
                mask &= parsed_dates.notna() & (parsed_dates <= to_dt)
            filt = filt[mask]
        if kw.strip():
            k = kw.strip().lower()
            filt = filt[
                filt["loan_id"].astype(str).str.lower().str.contains(k, na=False)
                | filt["loan_ac_no"].astype(str).str.lower().str.contains(k, na=False)
                | filt["customer_id"].astype(str).str.lower().str.contains(k, na=False)
                | filt["customer_name"].astype(str).str.lower().str.contains(k, na=False)
            ]

        m1, m2 = st.columns(2)
        m1.metric("Approved Loans Count", len(filt))
        m2.metric("Total Disbursed Amount (MMK)", f"{float(filt['loan_amount'].sum()):,.2f}")

        st.dataframe(format_amounts_df(filt), use_container_width=True, hide_index=True)
        st.download_button("Download Loan Approved List CSV", filt.to_csv(index=False).encode("utf-8-sig"), "tmf_loan_approved_list.csv", "text/csv")
        st.divider()
        l_list = [f"{r['loan_id']} ({r['loan_ac_no']}) - {r['customer_name']}" for _, r in filt.iterrows()]
        if l_list:
            sel_l = st.selectbox("Audit Trail ကြည့်လိုသည့် Approved Loan ရွေးပါ", l_list)
            render_entity_audit_trail("Loan", sel_l.split(" (")[0], f"📜 Audit Trail for {sel_l}")

# ---------------------------------------------------------
# PAGE: EOD & IIS GL Ledger (Accrued Income + 3.5% p.a. Penalty + NPL/IIS)
# ---------------------------------------------------------
elif menu == "⚙️ EOD & IIS GL Ledger":
    st.title("⚙️ EOD Batch & IIS GL Ledger")
    tab_eod, tab_gl, tab_ac_all, tab_iis_all = st.tabs([
        "▶️ Run EOD Batch",
        "📒 GL Journal Entries",
        "📈 Accrued Income Ledger (All)",
        "⚠️ IIS Ledger (NPL All)",
    ])

    with tab_eod:
        st.info(
            "**EOD Batch Logic:**\n"
            "* **DPD < 90 (Performing):** Principal O/S ပေါ်တွင် ပုံမှန်အတိုး + ပျက်ကွက်ပါက **3.5% p.a.** ဒဏ်ကြေးကို `Accrued Income Ledger` နှင့် `4-1010 / 4-1020` သို့ တိုက်ရိုက် Post လုပ်မည်။\n"
            "* **DPD 90+ (NPL Trigger):** မရသေးသော Accrued Interest ဟောင်းများကို `4-1010` မှ Reverse လုပ်ပြီး **`IIS Ledger` (`1-1021` / `2-1050`)** သို့ အလိုအလျောက် ပြောင်းရွှေ့မည်။\n"
            "* **Ongoing NPL:** နေ့စဉ် အတိုးနှင့် **3.5% p.a.** ဒဏ်ကြေးကို `Interest Income` သို့ မပို့ဘဲ `IIS Ledger` သို့သာ တိုက်ရိုက် Post လုပ်မည်။"
        )
        c1, c2 = st.columns(2)
        with c1:
            eod_date = st.date_input("EOD Processing Date *", value=datetime.today(), key="eod_run_dt")
        with c2:
            pen_rate = st.number_input("Overdue Penalty Rate (% p.a.)", min_value=0.0, value=3.5, step=0.1, key="eod_pen_rate")

        if st.button("▶️ Run EOD Accrual, Penalty & NPL/IIS Check", type="primary", use_container_width=True):
            cnt_p, cnt_npl, sum_reg, sum_pen = run_eod_accrual_and_iis(eod_date, CURRENT_USER, penalty_rate_annual=pen_rate)
            log_audit(CURRENT_USER, CURRENT_ROLE, "RUN_EOD", "EOD", eod_date.strftime("%Y-%m-%d"), f"Processed={cnt_p}, NPL_Triggered={cnt_npl}, RegInt={sum_reg:,.2f}, Penalty={sum_pen:,.2f}")
            st.success(
                f"EOD ({eod_date.strftime('%Y-%m-%d')}) ပြီးဆုံးပါပြီ — "
                f"Processed: **{cnt_p}** | NPL Triggered: **{cnt_npl}** | "
                f"Regular Int: **{sum_reg:,.2f} MMK** | Penalty (3.5% p.a.): **{sum_pen:,.2f} MMK**"
            )

    with tab_gl:
        df_gl = load_gl_journal_df()
        if df_gl.empty:
            st.info("GL Journal Entry မရှိသေးပါ။")
        else:
            ev_opts = ["All"] + sorted(df_gl["event_type"].dropna().unique().tolist())
            sel_ev = st.selectbox("Event Type Filter", ev_opts, key="gl_ev_f")
            view_gl = df_gl[df_gl["event_type"] == sel_ev] if sel_ev != "All" else df_gl
            st.dataframe(view_gl, use_container_width=True, hide_index=True)
            st.download_button(
                "📥 Download GL Journals CSV",
                view_gl.to_csv(index=False).encode("utf-8-sig"),
                "tmf_gl_journals.csv",
                "text/csv",
            )

    with tab_ac_all:
        df_ac_all = load_accrued_ledger_df()
        if df_ac_all.empty:
            st.info("Accrued Income Ledger မှတ်တမ်း မရှိသေးပါ။")
        else:
            st.dataframe(format_amounts_df(df_ac_all), use_container_width=True, hide_index=True)

    with tab_iis_all:
        df_ii_all = load_iis_ledger_df()
        if df_ii_all.empty:
            st.info("IIS (NPL Suspense) Ledger မှတ်တမ်း မရှိသေးပါ။")
        else:
            st.dataframe(format_amounts_df(df_ii_all), use_container_width=True, hide_index=True)


elif menu == "📜 Audit Trail":
    st.title("Audit Trail (လုပ်ဆောင်မှု မှတ်တမ်းအားလုံး)")
    conn = get_db_conn()
    df_audit = pd.read_sql_query("SELECT audit_id, timestamp, username, role, action, entity_type, entity_id, details FROM audit_trail ORDER BY audit_id DESC", conn)
    conn.close()

    if df_audit.empty:
        st.info("Audit Trail မှတ်တမ်း မရှိသေးပါ။")
    else:
        f1, f2, f3 = st.columns(3)
        with f1:
            users_list = ["All"] + sorted(df_audit["username"].dropna().unique().tolist())
            sel_au = st.selectbox("User ဖြင့် စစ်ထုတ်ရန်", users_list)
        with f2:
            ent_list = ["All"] + sorted(df_audit["entity_type"].dropna().unique().tolist())
            sel_ae = st.selectbox("Entity ဖြင့် စစ်ထုတ်ရန်", ent_list)
        with f3:
            search_txt = st.text_input("Keyword ရှာရန် (ID / Details)")

        filt_df = df_audit.copy()
        if sel_au != "All":
            filt_df = filt_df[filt_df["username"] == sel_au]
        if sel_ae != "All":
            filt_df = filt_df[filt_df["entity_type"] == sel_ae]
        if search_txt.strip():
            kw = search_txt.strip().lower()
            filt_df = filt_df[
                filt_df["entity_id"].astype(str).str.lower().str.contains(kw, na=False)
                | filt_df["details"].astype(str).str.lower().str.contains(kw, na=False)
                | filt_df["action"].astype(str).str.lower().str.contains(kw, na=False)
            ]

        st.dataframe(filt_df, use_container_width=True, hide_index=True)
        st.download_button("Download Audit Trail CSV", filt_df.to_csv(index=False).encode("utf-8-sig"), "tmf_audit_trail.csv", "text/csv")

elif menu == "📑 Reports":
    st.title("Reports Summary")
    st.info("CBM Regulatory Reporting (Sector-wise, Collateral-wise, Portfolio Register)၊ Loan Portfolio Summary နဲ့ Word/PDF ဖောင်ထုတ်ခြင်း (docxtpl) တို့ကို ဤနေရာမှ စီမံနိုင်ပါသည်။")

elif menu == "🔑 Change Password":
    st.title("Change Password")
    st.caption(f"လက်ရှိ Account: **{CURRENT_USER}**")
    with st.form("change_pw_form", clear_on_submit=True):
        old_pw = st.text_input("လက်ရှိ Password *", type="password")
        new_pw1 = st.text_input("Password အသစ် *", type="password")
        new_pw2 = st.text_input("Password အသစ် အတည်ပြုပါ *", type="password")
        if st.form_submit_button("Update Password", type="primary"):
            if not verify_login(CURRENT_USER, old_pw):
                st.error("လက်ရှိ Password မှားယွင်းနေပါသည်။")
            elif len(new_pw1) < 4:
                st.warning("Password အသစ်ကို အနည်းဆုံး ၄ လုံး ထားပေးပါ။")
            elif new_pw1 != new_pw2:
                st.error("Password အသစ် နှစ်ခု မတူညီပါ။")
            else:
                conn = get_db_conn()
                conn.execute("UPDATE users SET password_hash=? WHERE username=?", (hash_password(new_pw1), CURRENT_USER))
                conn.commit()
                conn.close()
                log_audit(CURRENT_USER, CURRENT_ROLE, "CHANGE_PASSWORD", "User", CURRENT_USER, "User changed own password")
                st.success("Password အောင်မြင်စွာ ပြောင်းလဲပြီးပါပြီ။")
