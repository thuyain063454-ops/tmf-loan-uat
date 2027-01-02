import base64
from datetime import datetime
import hashlib
import hmac
import json
import os
import re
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

    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    cur = conn.cursor()
    ensure_column(cur, "users", "active_session_token", "TEXT")
    cur.execute(
        "SELECT username, role, is_active, active_session_token FROM users WHERE username=?",
        (username.strip(),),
    )
    row = cur.fetchone()
    conn.close()
    if (
        row
        and row[2] == 1
        and row[1] in ["maker", "finance_maker", "checker", "finance_checker", "auditor", "admin"]
        and (not row[3] or hmac.compare_digest(str(row[3]), token.strip()))
    ):
        return {"username": row[0], "role": row[1]}
    return None


def create_sqlite_backup_bytes() -> bytes:
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        tmp_path = tmp.name
    try:
        src = sqlite3.connect(DB_PATH)
        dst = sqlite3.connect(tmp_path)
        src.backup(dst)
        dst.close()
        src.close()
        with open(tmp_path, "rb") as f:
            return f.read()
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def _safe_init_users_table(retries: int = 8, delay: float = 0.35):
    import time
    for attempt in range(retries):
        try:
            init_users_table()
            return
        except sqlite3.OperationalError as e:
            if "locked" in str(e).lower() and attempt < retries - 1:
                time.sleep(delay * (attempt + 1))
                continue
            raise

def ensure_column(cursor, table_name, col_name, col_def):
    cursor.execute(f"PRAGMA table_info({table_name})")
    existing = [row[1] for row in cursor.fetchall()]
    if existing and col_name not in existing:
        cursor.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}")


def init_users_table():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=30000;")
    except Exception:
        pass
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
    ensure_column(cur, "users", "active_session_token", "TEXT")
    cur.execute("SELECT COUNT(*) FROM users")
    if cur.fetchone()[0] == 0:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
        admin_user = os.environ.get("TMF_ADMIN_USER", "admin").strip()
        admin_pw_hash = os.environ.get("TMF_ADMIN_PW_HASH", "").strip().lower()
        admin_pw_plain = os.environ.get("TMF_ADMIN_PW", "").strip()

        if admin_pw_hash:
            pw_to_store = admin_pw_hash
        elif admin_pw_plain:
            pw_to_store = hash_password(admin_pw_plain)
        else:
            pw_to_store = ""

        if admin_user and pw_to_store:
            cur.execute(
                "INSERT INTO users (username, password_hash, role, full_name, is_active, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (admin_user, pw_to_store, "admin", "Administrator", 1, now_str),
            )

    else:
        try:
            cur.execute("UPDATE users SET role='admin' WHERE username='admin'")
        except sqlite3.OperationalError:
            pass

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS coa_master (
            coa_id INTEGER PRIMARY KEY AUTOINCREMENT,
            ac_group TEXT NOT NULL,
            code TEXT NOT NULL UNIQUE,
            ac_type TEXT NOT NULL,
            statement TEXT NOT NULL DEFAULT 'BS',
            normal_side TEXT NOT NULL DEFAULT 'Dr',
            ac_detail TEXT NOT NULL,
            opening_balance REAL DEFAULT 0.0,
            is_active INTEGER DEFAULT 1,
            created_by TEXT,
            created_at TEXT
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS jv_upload_entries (
            jv_id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id TEXT NOT NULL,
            voucher_no TEXT NOT NULL,
            jv_date TEXT NOT NULL,
            account_code TEXT NOT NULL,
            account_name TEXT,
            dr_amount REAL DEFAULT 0,
            cr_amount REAL DEFAULT 0,
            narration TEXT,
            status TEXT DEFAULT 'Pending',
            uploaded_by TEXT,
            uploaded_at TEXT,
            approved_by TEXT,
            approved_at TEXT,
            checker_remark TEXT
        )
        """
    )

    coa_cnt = cur.execute("SELECT COUNT(*) FROM coa_master").fetchone()[0]
    gl_cnt = cur.execute("SELECT COUNT(*) FROM gl_journal_entries").fetchone()[0]
    if coa_cnt == 69 and gl_cnt == 0:
        cur.execute("DELETE FROM coa_master")
        coa_cnt = 0
    if coa_cnt == 0:
        now_coa = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        seed_coa = [
            ('Fixed Assets', '10101001', 'Non-current Assets', 'BS', 'Dr', 'CE - Computer & Office Supplies', 0.0, 1, "SYSTEM", now_coa),
            ('Fixed Assets', '10101002', 'Non-current Assets', 'BS', 'Dr', 'OE - Office Supplies', 0.0, 1, "SYSTEM", now_coa),
            ('Fixed Assets', '10101003', 'Non-current Assets', 'BS', 'Dr', 'FF - Furniture Supplies', 0.0, 1, "SYSTEM", now_coa),
            ('Acc Depreciation', '10111001', 'Non-current Assets', 'BS', 'Cr', 'Acc Dep: CE - Computer & Office Supplies', 0.0, 1, "SYSTEM", now_coa),
            ('Acc Depreciation', '10111002', 'Non-current Assets', 'BS', 'Cr', 'Acc Dep: OE - Office Supplies', 0.0, 1, "SYSTEM", now_coa),
            ('Acc Depreciation', '10111003', 'Non-current Assets', 'BS', 'Cr', 'Acc Dep: FF - Furniture Supplies', 0.0, 1, "SYSTEM", now_coa),
            ('Other Assets', '10201001', 'Non-current Assets', 'BS', 'Dr', 'Deferred Expenses', 0.0, 1, "SYSTEM", now_coa),
            ('Other Assets', '10201002', 'Non-current Assets', 'BS', 'Dr', 'Suspense', 0.0, 1, "SYSTEM", now_coa),
            ('Loan Receivable', '12101001', 'Receivable', 'BS', 'Dr', 'Loan Receivable_Business Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Loan Receivable', '12101002', 'Receivable', 'BS', 'Dr', 'Loan Receivable_SME Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Loan Receivable', '12101003', 'Receivable', 'BS', 'Dr', 'Loan Receivable_Hire Purchase', 0.0, 1, "SYSTEM", now_coa),
            ('Loan Receivable', '12101004', 'Receivable', 'BS', 'Dr', 'Loan Receivable_Staff Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Loan Receivable', '12101005', 'Receivable', 'BS', 'Dr', 'Loan Receivable_Agriculture Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Loan Receivable', '12101006', 'Receivable', 'BS', 'Dr', 'Loan Receivable_Invoice Financing', 0.0, 1, "SYSTEM", now_coa),
            ('Loan Receivable', '12101007', 'Receivable', 'BS', 'Dr', 'Loan Receivable_Project Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Interest Receivable', '12201001', 'Receivable', 'BS', 'Dr', 'Interest Receivable_Business Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Interest Receivable', '12201002', 'Receivable', 'BS', 'Dr', 'Interest Receivable_SME Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Interest Receivable', '12201003', 'Receivable', 'BS', 'Dr', 'Interest Receivable_Hire Purchase', 0.0, 1, "SYSTEM", now_coa),
            ('Interest Receivable', '12201004', 'Receivable', 'BS', 'Dr', 'Interest Receivable_Staff Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Interest Receivable', '12201005', 'Receivable', 'BS', 'Dr', 'Interest Receivable_Agriculture Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Interest Receivable', '12201006', 'Receivable', 'BS', 'Dr', 'Interest Receivable_Invoice Financing', 0.0, 1, "SYSTEM", now_coa),
            ('Interest Receivable', '12201007', 'Receivable', 'BS', 'Dr', 'Interest Receivable_Project Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Prepaid Expenses', '12301001', 'Current Assets', 'BS', 'Dr', 'Prepaid Other', 0.0, 1, "SYSTEM", now_coa),
            ('Advance Tax', '12301002', 'Current Assets', 'BS', 'Dr', 'Advance Income Tax', 0.0, 1, "SYSTEM", now_coa),
            ('Advance for Other', '12301003', 'Current Assets', 'BS', 'Dr', 'Advance - Salary', 0.0, 1, "SYSTEM", now_coa),
            ('Advance for Other', '12301004', 'Current Assets', 'BS', 'Dr', 'Advance - Other', 0.0, 1, "SYSTEM", now_coa),
            ('Cash at Bank', '1440151', 'Current Assets', 'BS', 'Dr', 'AYA YGN TMF (SS) - 40036198038', 0.0, 1, "SYSTEM", now_coa),
            ('Cash at Bank', '1440152', 'Current Assets', 'BS', 'Dr', 'AYA YGN TMF (SC) - 10004723661', 0.0, 1, "SYSTEM", now_coa),
            ('Cash at Bank', '1440153', 'Current Assets', 'BS', 'Dr', 'AYA YGN TMF (NS) - 20030373046', 0.0, 1, "SYSTEM", now_coa),
            ('Cash at Bank', '1440154', 'Current Assets', 'BS', 'Dr', 'AYA YGN TMF (NC) - 10004723650', 0.0, 1, "SYSTEM", now_coa),
            ('Cash at Bank', '1440155', 'Current Assets', 'BS', 'Dr', 'AYA YGN TMF (SS) - 40037292728', 0.0, 1, "SYSTEM", now_coa),
            ('Cash at Bank', '1440156', 'Current Assets', 'BS', 'Dr', 'AYA YGN TMF (SC) - 10004777442', 0.0, 1, "SYSTEM", now_coa),
            ('Cash at Bank', '1440157', 'Current Assets', 'BS', 'Dr', 'A Bank YGN TMF Spe (Saving) - 049053', 0.0, 1, "SYSTEM", now_coa),
            ('Cash at Bank', '1440158', 'Current Assets', 'BS', 'Dr', 'A Bank YGN TMF Spe (Current) - 039383', 0.0, 1, "SYSTEM", now_coa),
            ('Cash at Bank', '1440159', 'Current Assets', 'BS', 'Dr', 'A Bank YGN TMF (Saving) - 015760', 0.0, 1, "SYSTEM", now_coa),
            ('Cash at Bank', '1440160', 'Current Assets', 'BS', 'Dr', 'A Bank YGN TMF (Current) - 030783', 0.0, 1, "SYSTEM", now_coa),
            ('Cash at Bank', '1440161', 'Current Assets', 'BS', 'Dr', 'UAB YGN TMF (SS) - 027070100005134', 0.0, 1, "SYSTEM", now_coa),
            ('Cash at Bank', '1440162', 'Current Assets', 'BS', 'Dr', 'UAB YGN TMF (SC) - 027010100013739', 0.0, 1, "SYSTEM", now_coa),
            ('Cash In Hand', '1750101', 'Current Assets', 'BS', 'Dr', 'CH_Treasury', 0.0, 1, "SYSTEM", now_coa),
            ('Capital', '20101001', 'Equity', 'BS', 'Cr', 'Advance Capital', 0.0, 1, "SYSTEM", now_coa),
            ('Capital', '20101002', 'Equity', 'BS', 'Cr', 'General Reserve', 0.0, 1, "SYSTEM", now_coa),
            ('Capital', '20101003', 'Equity', 'BS', 'Cr', 'Retained Earning', 0.0, 1, "SYSTEM", now_coa),
            ('Capital', '20101004', 'Equity', 'BS', 'Cr', 'Profit & Loss for the Year', 0.0, 1, "SYSTEM", now_coa),
            ('Other Payable', '20102001', 'Non-current Liabilities', 'BS', 'Cr', 'Intercompany Payable', 0.0, 1, "SYSTEM", now_coa),
            ('Provision Expenses', '20201001', 'Current Liabilities', 'BS', 'Cr', 'Prov: for General Loan Loss', 0.0, 1, "SYSTEM", now_coa),
            ('Provision Expenses', '20201002', 'Current Liabilities', 'BS', 'Cr', 'Prov: for Specific Loan Loss', 0.0, 1, "SYSTEM", now_coa),
            ('Provision Tax', '20301001', 'Current Liabilities', 'BS', 'Cr', 'Prov: Income Tax', 0.0, 1, "SYSTEM", now_coa),
            ('Other Payable', '20501001', 'Payable', 'BS', 'Cr', 'Temporary Income', 0.0, 1, "SYSTEM", now_coa),
            ('Loan Interest Income', '40001001', 'Payable', 'PL', 'Cr', 'Income_Loan Interest (Staff Loan)', 0.0, 1, "SYSTEM", now_coa),
            ('Loan Interest Income', '40001002', 'Payable', 'PL', 'Cr', 'Income_Documentation & Other', 0.0, 1, "SYSTEM", now_coa),
            ('Loan Interest Income', '40001003', 'Income', 'PL', 'Cr', 'Income_Business Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Loan Interest Income', '40001004', 'Income', 'PL', 'Cr', 'Income_SME Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Loan Interest Income', '40001005', 'Income', 'PL', 'Cr', 'Income_HP Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Loan Interest Income', '40001006', 'Income', 'PL', 'Cr', 'Income_Staff Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Loan Interest Income', '40001007', 'Income', 'PL', 'Cr', 'Income_Agri Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Loan Interest Income', '40001008', 'Income', 'PL', 'Cr', 'Income_Invoicing Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Loan Interest Income', '40001009', 'Income', 'PL', 'Cr', 'Income_Project Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Penalty Income', '40002001', 'Income', 'PL', 'Cr', 'Penalty Income_Business Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Penalty Income', '40002002', 'Income', 'PL', 'Cr', 'Penalty Income_SME Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Penalty Income', '40002003', 'Income', 'PL', 'Cr', 'Penalty Income_HP Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Penalty Income', '40002004', 'Income', 'PL', 'Cr', 'Penalty Income_Staff Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Penalty Income', '40002005', 'Income', 'PL', 'Cr', 'Penalty Income_Agri Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Penalty Income', '40002006', 'Income', 'PL', 'Cr', 'Penalty Income_Invoice Financing', 0.0, 1, "SYSTEM", now_coa),
            ('Penalty Income', '40002007', 'Income', 'PL', 'Cr', 'Penalty Income_Project Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Service Income', '40003001', 'Income', 'PL', 'Cr', 'Service Income_Business Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Service Income', '40003002', 'Income', 'PL', 'Cr', 'Service Income_SME Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Service Income', '40003003', 'Income', 'PL', 'Cr', 'Service Income_HP Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Service Income', '40003004', 'Income', 'PL', 'Cr', 'Service Income_Staff Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Service Income', '40003005', 'Income', 'PL', 'Cr', 'Service Income_Agriculture Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Service Income', '40003006', 'Income', 'PL', 'Cr', 'Service Income_Invoice Financing', 0.0, 1, "SYSTEM", now_coa),
            ('Service Income', '40003007', 'Income', 'PL', 'Cr', 'Service Income_Project Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Commission Income', '40004001', 'Income', 'PL', 'Cr', 'Commission Income_HP Loan', 0.0, 1, "SYSTEM", now_coa),
            ('Stamp Fee', '40005001', 'Income', 'PL', 'Cr', 'Stamp Fee', 0.0, 1, "SYSTEM", now_coa),
            ('Document Fees', '40006001', 'Income', 'PL', 'Cr', 'Document Fees', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001001', 'Expenses', 'PL', 'Dr', 'GAE_Staff Salary', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001002', 'Expenses', 'PL', 'Dr', 'GAE_SSB', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001003', 'Expenses', 'PL', 'Dr', 'GAE_Staff Welfare', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001004', 'Expenses', 'PL', 'Dr', 'GAE_Uniform Expenses', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001005', 'Expenses', 'PL', 'Dr', 'GAE_Training Fees', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001006', 'Expenses', 'PL', 'Dr', 'GAE_Staff Meal Allowance', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001007', 'Expenses', 'PL', 'Dr', 'GAE_Fuel Expenses (Generator)', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001008', 'Expenses', 'PL', 'Dr', 'GAE_Fuel & Gas Expenses (Motor Vehicle)', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001009', 'Expenses', 'PL', 'Dr', 'GAE_Registration Fees', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001010', 'Expenses', 'PL', 'Dr', 'GAE_Insurance Expense', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001011', 'Expenses', 'PL', 'Dr', 'GAE_Electric Meter Expenses', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001012', 'Expenses', 'PL', 'Dr', 'GAE_Internet Bill Expenses', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001013', 'Expenses', 'PL', 'Dr', 'GAE_Phone Bill Expenses', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001014', 'Expenses', 'PL', 'Dr', 'GAE_Legal & Advisor Fees', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001015', 'Expenses', 'PL', 'Dr', 'GAE_Audit Fees', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001016', 'Expenses', 'PL', 'Dr', 'GAE_Printing & Stationery', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001017', 'Expenses', 'PL', 'Dr', 'GAE_Postage', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001018', 'Expenses', 'PL', 'Dr', 'GAE_YCDC Expenses', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001019', 'Expenses', 'PL', 'Dr', 'GAE_General Expenses', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001020', 'Expenses', 'PL', 'Dr', 'GAE_Entertainment', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001021', 'Expenses', 'PL', 'Dr', 'GAE_Travelling (Local)', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001022', 'Expenses', 'PL', 'Dr', 'GAE_Hostel Expenses', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001023', 'Expenses', 'PL', 'Dr', 'GAE_Bank Charges', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001024', 'Expenses', 'PL', 'Dr', 'GAE_Donation', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001025', 'Expenses', 'PL', 'Dr', 'GAE_Office Utilities/Supplies', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001026', 'Expenses', 'PL', 'Dr', 'GAE_Transportation Expenses', 0.0, 1, "SYSTEM", now_coa),
            ('General Admin Expenses', '60001027', 'Expenses', 'PL', 'Dr', 'GAE_Stamp Duty Fees', 0.0, 1, "SYSTEM", now_coa),
            ('Repair & Maintenance Expenses', '60002001', 'Expenses', 'PL', 'Dr', 'R&M_Office Building', 0.0, 1, "SYSTEM", now_coa),
            ('Repair & Maintenance Expenses', '60002002', 'Expenses', 'PL', 'Dr', 'R&M_Office Equipment', 0.0, 1, "SYSTEM", now_coa),
            ('Repair & Maintenance Expenses', '60002003', 'Expenses', 'PL', 'Dr', 'R&M_Machine_External', 0.0, 1, "SYSTEM", now_coa),
            ('Repair & Maintenance Expenses', '60002004', 'Expenses', 'PL', 'Dr', 'R&M_Car_External', 0.0, 1, "SYSTEM", now_coa),
            ('Repair & Maintenance Expenses', '60002005', 'Expenses', 'PL', 'Dr', 'R&M_Other', 0.0, 1, "SYSTEM", now_coa),
            ('Repair & Maintenance Expenses', '60002006', 'Expenses', 'PL', 'Dr', 'R&M_Electrical Charges', 0.0, 1, "SYSTEM", now_coa),
            ('Rental Expenses', '60003001', 'Expenses', 'PL', 'Dr', 'Rental_Office Building', 0.0, 1, "SYSTEM", now_coa),
            ('Sales & Marketing Expenses', '60004001', 'Expenses', 'PL', 'Dr', 'SME_Advertising', 0.0, 1, "SYSTEM", now_coa),
            ('Sales & Marketing Expenses', '60004002', 'Expenses', 'PL', 'Dr', 'SME_Bad Debts', 0.0, 1, "SYSTEM", now_coa),
            ('Tax Expenses', '60005001', 'Expenses', 'PL', 'Dr', 'Income Tax Expenses', 0.0, 1, "SYSTEM", now_coa),
            ('Tax Expenses', '60005002', 'Expenses', 'PL', 'Dr', 'Other Tax Expenses', 0.0, 1, "SYSTEM", now_coa),
            ('Tax Expenses', '60005003', 'Expenses', 'PL', 'Dr', 'Commercial Tax Expenses', 0.0, 1, "SYSTEM", now_coa),
            ('Other Income & Expenses', '70001001', 'Other Income', 'PL', 'Cr', 'Bank Interest Income', 0.0, 1, "SYSTEM", now_coa),
            ('Other Income & Expenses', '70002001', 'Other Income', 'PL', 'Cr', 'Miscellaneous Income', 0.0, 1, "SYSTEM", now_coa),
            ('Sundry Deposit A/C', '20501001', 'Current Liabilities', 'BS', 'Cr', 'Sundry Deposit A/C - Advance Collection', 0.0, 1, "SYSTEM", now_coa),
            ('Accrued Operating Expenses', '20501002', 'Current Liabilities', 'BS', 'Cr', 'Accrued Operating Expenses', 0.0, 1, "SYSTEM", now_coa),
        ]
        cur.executemany(
            """
            INSERT OR IGNORE INTO coa_master (
                ac_group, code, ac_type, statement, normal_side, ac_detail, opening_balance, is_active, created_by, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            seed_coa,
        )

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
        conn = sqlite3.connect(DB_PATH)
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
        conn = sqlite3.connect(DB_PATH)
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
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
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
                new_tok = make_auth_token(user_info["username"], exp_ts)
                try:
                    conn_tok = sqlite3.connect(DB_PATH, timeout=30.0)
                    ensure_column(conn_tok.cursor(), "users", "active_session_token", "TEXT")
                    conn_tok.execute(
                        "UPDATE users SET active_session_token=? WHERE username=?",
                        (new_tok, user_info["username"]),
                    )
                    conn_tok.commit()
                    conn_tok.close()
                except Exception:
                    pass
                st.session_state["logged_in"] = True
                st.session_state["current_user"] = user_info["username"]
                st.session_state["current_role"] = user_info["role"]
                st.session_state["auth_token"] = new_tok
                st.query_params["u"] = user_info["username"]
                st.query_params["t"] = new_tok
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
VALID_ROLES = ["maker", "finance_maker", "checker", "finance_checker", "auditor", "admin"]
IS_ADMIN = CURRENT_ROLE == "admin"
IS_AUDITOR = CURRENT_ROLE == "auditor"
IS_LOAN_MAKER = CURRENT_ROLE == "maker"
IS_FIN_MAKER = CURRENT_ROLE == "finance_maker"
IS_LOAN_CHECKER = CURRENT_ROLE == "checker"
IS_FIN_CHECKER = CURRENT_ROLE == "finance_checker"

IS_MAKER = CURRENT_ROLE in ["maker", "admin"]
IS_CHECKER = CURRENT_ROLE in ["checker", "admin"]
CAN_LOAN_ENTRY = CURRENT_ROLE in ["maker", "admin"]
CAN_LOAN_APPROVE = CURRENT_ROLE in ["checker", "admin"]
CAN_FIN_ENTRY = CURRENT_ROLE in ["finance_maker", "finance_checker", "admin"]
CAN_FIN_APPROVE = CURRENT_ROLE in ["finance_checker", "admin"]
CAN_VIEW_FINANCE = CURRENT_ROLE in ["finance_maker", "finance_checker", "auditor", "admin"]
CAN_VIEW_LOAN_REPORTS = CURRENT_ROLE in ["maker", "checker", "auditor", "admin"]
CAN_MANAGE_USERS = CURRENT_ROLE == "admin"

MENU_ROLE_MAP = {
    "📊 Overview": set(VALID_ROLES),
    "👤 Customer Registration (CIF)": {"maker", "checker", "auditor", "admin"},
    "✏️ Edit Customer (CIF)": {"maker", "checker", "auditor", "admin"},
    "📝 Loan Application": {"maker", "checker", "auditor", "admin"},
    "✅ Loan Approval": {"maker", "checker", "auditor", "admin"},
    "✏️ Edit Approved App / Loan": {"maker", "checker", "auditor", "admin"},
    "💳 Collection Entry": {"maker", "checker", "auditor", "admin"},
    "🛡️ Checker Queue": {"checker", "finance_checker", "admin"},
    "⚙️ Loan Product Setup": {"checker", "auditor", "admin"},
    "👤 User Management": {"admin"},
    "⚙️ EOD & IIS GL Ledger": {"finance_maker", "finance_checker", "auditor", "admin"},
    "📅 Repayment Schedule": {"maker", "checker", "auditor", "admin"},
    "🧮 Loan Calculator": {"maker", "checker", "auditor", "admin"},
    "👥 Customer List (CIF)": {"maker", "checker", "auditor", "admin"},
    "📋 Loan Application List": {"maker", "checker", "auditor", "admin"},
    "📃 Loan Approved List": {"maker", "checker", "auditor", "admin"},
    "🧾 Customer Ledger": {"maker", "checker", "auditor", "admin"},
    "📒 Ledger Listing": {"maker", "checker", "auditor", "admin"},
    "📞 Collection Follow-up List": {"maker", "checker", "auditor", "admin"},
    "💵 Collection Received List": {"maker", "checker", "auditor", "admin"},
    "📅 Loan Diary & Alerts": {"maker", "checker", "auditor", "admin"},
    "📊 Loan Classification / Aging": {"maker", "checker", "auditor", "admin"},
    "📜 Audit Trail": {"maker", "checker", "finance_checker", "auditor", "admin"},
    "📑 Reports": {"maker", "checker", "finance_checker", "auditor", "admin"},
    "🏛️ Sector-wise Loan Portfolio": {"maker", "checker", "auditor", "admin"},
    "🏛️ Collateral-wise Loan Portfolio": {"maker", "checker", "auditor", "admin"},
    "🏛️ Loan Portfolio Register": {"maker", "checker", "auditor", "admin"},
    "🏦 COA Management": {"finance_maker", "finance_checker", "auditor", "admin"},
    "📤 JV CSV Upload": {"finance_maker", "finance_checker", "auditor", "admin"},
    "📘 Subsidiary Ledger": {"finance_maker", "finance_checker", "auditor", "admin"},
    "📗 General Ledger (Detail)": {"finance_maker", "finance_checker", "auditor", "admin"},
    "⚖️ Trial Balance": {"finance_maker", "finance_checker", "auditor", "admin"},
    "📉 SOPL (P&L)": {"finance_maker", "finance_checker", "auditor", "admin"},
    "🏛️ SOFP (Balance Sheet)": {"finance_maker", "finance_checker", "auditor", "admin"},
    "📊 Balance Sheet (Report)": {"finance_maker", "finance_checker", "auditor", "admin"},
    "🔑 Change Password": set(VALID_ROLES),
}
IDLE_TIMEOUT_SECONDS = 60 * 60

now_ts = int(datetime.now().timestamp())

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


check_and_logout_if_idle()
_sess_tok = st.session_state.get("auth_token") or st.query_params.get("t", "")
if _sess_tok:
    try:
        _conn_s = sqlite3.connect(DB_PATH, timeout=30.0)
        _cur_s = _conn_s.cursor()
        ensure_column(_cur_s, "users", "active_session_token", "TEXT")
        _db_tok_row = _cur_s.execute(
            "SELECT active_session_token FROM users WHERE username=?",
            (CURRENT_USER,),
        ).fetchone()
        _conn_s.close()
        _db_tok = (_db_tok_row[0] or "") if _db_tok_row else ""
        if _db_tok and not hmac.compare_digest(_db_tok, str(_sess_tok).strip()):
            log_audit(
                CURRENT_USER,
                CURRENT_ROLE,
                "SESSION_KICKED",
                "User",
                CURRENT_USER,
                "Logged out because account signed in on another device",
            )
            st.session_state["logged_in"] = False
            st.session_state["current_user"] = ""
            st.session_state["current_role"] = ""
            st.session_state.pop("auth_token", None)
            st.query_params.clear()
            st.warning("⚠️ ဤအကောင့်ကို အခြားစက်တစ်ခုတွင် ထပ်မံဝင်ရောက်လိုက်သဖြင့် ဤစက်မှ အလိုအလျောက် ထွက်လိုက်ပါသည်။")
            st.stop()
    except Exception:
        pass
st.session_state["last_activity_ts"] = now_ts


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
# Default Seed Product, Collateral & CBM Annex Configuration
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
GENDER_OPTIONS = ["ကျား (Male)", "မ (Female)"]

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
    "full_name": "အမည်အပြည့်အစုံ (မြန်မာ)",
    "full_name_en": "အမည်အပြည့်အစုံ (English)",
    "gender": "ကျား / မ (Gender)",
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
    "first_repayment_date": "ပထမဆုံး စဆပ်ရမည့်ရက် (First Repayment Date)",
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
# Database Setup & Auto-Migration
# ---------------------------------------------------------
def ensure_column(cursor, table_name, col_name, col_def):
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
        conn = sqlite3.connect(DB_PATH)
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
    method = str(loan_row["interest_method"] or "EMI")

    cursor.execute("DELETE FROM repayment_schedule WHERE loan_id=?", (loan_id,))

    raw_first = loan_row.get("first_repayment_date") if hasattr(loan_row, "get") else (
        loan_row["first_repayment_date"] if "first_repayment_date" in loan_row.keys() else None
    )
    first_dt = parse_date_safe(raw_first)

    if first_dt:
        def get_due_date_str(i):
            return (first_dt + relativedelta(months=i - 1)).strftime("%Y-%m-%d")
    else:
        try:
            start_date = datetime.strptime(str(loan_row["disbursement_date"]), "%d-%m-%y")
        except Exception:
            start_date = datetime.today()

        def get_due_date_str(i):
            return (start_date + relativedelta(months=i)).strftime("%Y-%m-%d")

    if "EMI" in method.upper():
        emi_raw = (
            loan_amount
            * (monthly_rate * (1 + monthly_rate) ** months)
            / ((1 + monthly_rate) ** months - 1)
        )
        balance = round(loan_amount, 2)

        for i in range(1, months + 1):
            due_date = get_due_date_str(i)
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
        # Dynamic Bullet: Interest Frequency (1/3/6/12) + Principal Frequency (0/1/3/6/12) + Step %
        balance = round(loan_amount, 2)
        accrued_int_bucket = 0.0

        m_int = re.search(r"M(\d+)", method)
        m_prin = re.search(r"P(\d+)", method)
        m_pct = re.search(r"PCT([\d.]+)", method)

        int_freq = int(m_int.group(1)) if m_int else (3 if "Q" in method.upper() else 1)
        prin_freq = int(m_prin.group(1)) if m_prin else 0
        step_pct = float(m_pct.group(1)) if m_pct else 0.0

        if prin_freq > 0 and step_pct > 0:
            fixed_prin_step = round(loan_amount * (step_pct / 100.0), 2)
        elif prin_freq > 0 and months >= prin_freq:
            prin_installments = months // prin_freq
            fixed_prin_step = round(loan_amount / prin_installments, 2)
        else:
            fixed_prin_step = loan_amount

        for i in range(1, months + 1):
            due_date = get_due_date_str(i)
            accrued_int_bucket += round(balance * monthly_rate, 2)

            is_int_due = (i % int_freq == 0) or (i == months)
            is_prin_due = (i == months) if prin_freq == 0 else ((i % prin_freq == 0) or (i == months))

            interest_amt = round(accrued_int_bucket, 2) if is_int_due else 0.00
            if is_int_due:
                accrued_int_bucket = 0.0

            if is_prin_due:
                principal_amt = round(balance, 2) if i == months else min(fixed_prin_step, balance)
                balance = round(balance - principal_amt, 2)
            else:
                principal_amt = 0.00

            if interest_amt > 0 or principal_amt > 0:
                total_amt = round(principal_amt + interest_amt, 2)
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


def init_db():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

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
            full_name_en TEXT,
            gender TEXT,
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
    ensure_column(cursor, "customers", "full_name_en", "TEXT")
    ensure_column(cursor, "customers", "gender", "TEXT")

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
            first_repayment_date TEXT,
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
    ensure_column(cursor, "loans", "first_repayment_date", "TEXT")
    ensure_column(cursor, "loans", "dpd_days", "INTEGER DEFAULT 0")
    ensure_column(cursor, "loans", "accrual_status", "TEXT DEFAULT 'ACCRUAL'")
    ensure_column(cursor, "loans", "accrued_interest_bal", "REAL DEFAULT 0")
    ensure_column(cursor, "loans", "suspended_interest_bal", "REAL DEFAULT 0")
    ensure_column(cursor, "gl_journal_entries", "voucher_no", "TEXT")
    ensure_column(cursor, "gl_journal_entries", "batch_id", "TEXT")
    ensure_column(cursor, "coa_master", "opening_balance", "REAL DEFAULT 0.0")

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

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS loan_products (
            product_id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_name TEXT NOT NULL,
            term_label TEXT NOT NULL,
            prefix TEXT NOT NULL,
            tenor_months INTEGER NOT NULL,
            interest_rate_annual REAL NOT NULL,
            service_pct REAL DEFAULT 1.0,
            stamp_duty_pct REAL DEFAULT 0.5,
            doc_fee REAL DEFAULT 5000.0,
            repayment_method TEXT NOT NULL,
            interest_freq_months INTEGER DEFAULT 1,
            principal_freq_months INTEGER DEFAULT 0,
            has_down_payment INTEGER DEFAULT 0,
            down_payments_json TEXT DEFAULT '[]',
            sale_commission_pct REAL DEFAULT 0.0,
            default_sector TEXT DEFAULT 'အထွေထွေ',
            default_first_due_day INTEGER DEFAULT 0,
            is_active INTEGER DEFAULT 1,
            created_by TEXT,
            created_at TEXT
        )
        """
    )

    ensure_column(cursor, "loan_products", "principal_step_pct", "REAL DEFAULT 0.0")
    ensure_column(cursor, "loan_products", "is_hp", "INTEGER DEFAULT 0")

    cur_cnt = cursor.execute("SELECT COUNT(*) FROM loan_products").fetchone()[0]
    if cur_cnt == 0:
        now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        seed_rows = []
        for pname, pcfg in PRODUCT_CONFIG.items():
            pfx = PRODUCT_PREFIX.get(pname, "LN")
            sec = get_default_sector_for_product(pname)
            has_dp = 1 if pcfg.get("has_down_payment") else 0
            dp_j = json.dumps(pcfg.get("down_payments", []))
            s_comm = float(pcfg.get("sale_commission_pct", 0.0))
            def_day = 5 if pname == "Staff Loan" else 0
            for tlabel, tinfo in pcfg["terms"].items():
                mths = int(tinfo["months"])
                rmeth = "EMI" if pcfg["method"] == "EMI" else "BULLET_M1_P0"
                pfreq = 1 if rmeth == "EMI" else 0
                seed_rows.append((
                    pname, tlabel, pfx, mths, float(tinfo["rate"]),
                    float(tinfo["service_pct"]), STAMP_DUTY_PCT, DOC_FEE,
                    rmeth, 1, pfreq, has_dp, dp_j, s_comm, sec, def_day, 1, "SYSTEM", now_s
                ))
        cursor.executemany(
            """
            INSERT INTO loan_products (
                product_name, term_label, prefix, tenor_months, interest_rate_annual,
                service_pct, stamp_duty_pct, doc_fee, repayment_method,
                interest_freq_months, principal_freq_months, has_down_payment,
                down_payments_json, sale_commission_pct, default_sector,
                default_first_due_day, is_active, created_by, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            seed_rows,
        )

    conn.commit()
    conn.close()


init_db()


def load_loan_products_df(active_only: bool = False):
    try:
        conn = sqlite3.connect(DB_PATH)
        sql = "SELECT * FROM loan_products"
        if active_only:
            sql += " WHERE is_active=1"
        sql += " ORDER BY product_name ASC, tenor_months ASC"
        df = pd.read_sql_query(sql, conn)
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()


def get_dynamic_product_config():
    df_lp = load_loan_products_df(active_only=True)
    if df_lp.empty:
        return PRODUCT_CONFIG, PRODUCT_PREFIX, DEFAULT_PRODUCT_SECTOR

    dyn_cfg = {}
    dyn_pfx = {}
    dyn_sec = {}
    for _, r in df_lp.iterrows():
        pname = str(r["product_name"])
        if pname not in dyn_cfg:
            dyn_cfg[pname] = {
                "method": str(r["repayment_method"]),
                "terms": {},
                "has_down_payment": bool(r["has_down_payment"]),
                "down_payments": json.loads(r["down_payments_json"] or "[]"),
                "sale_commission_pct": float(r["sale_commission_pct"] or 0.0),
                "default_first_due_day": int(r.get("default_first_due_day") or 0),
            }
            dyn_pfx[pname] = str(r["prefix"])
            dyn_sec[pname] = str(r["default_sector"] or "အထွေထွေ")

        dyn_cfg[pname]["terms"][str(r["term_label"])] = {
            "months": int(r["tenor_months"]),
            "rate": float(r["interest_rate_annual"]),
            "service_pct": float(r["service_pct"] or 0.0),
            "stamp_duty_pct": float(r["stamp_duty_pct"] or 0.5),
            "doc_fee": float(r["doc_fee"] or 5000.0),
            "method": str(r["repayment_method"]),
            "interest_freq": int(r["interest_freq_months"] or 1),
            "principal_freq": int(r["principal_freq_months"] or 0),
            "principal_step_pct": float(r["principal_step_pct"] or 0.0) if "principal_step_pct" in r.index else 0.0,
        }
    return dyn_cfg, dyn_pfx, dyn_sec


PRODUCT_CONFIG, PRODUCT_PREFIX, DEFAULT_PRODUCT_SECTOR = get_dynamic_product_config()


def load_customers_df():
    try:
        conn = sqlite3.connect(DB_PATH)
        df = pd.read_sql_query("SELECT * FROM customers ORDER BY COALESCE(customer_code, 'Z') ASC, id ASC", conn)
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()


def load_applications_df():
    try:
        conn = sqlite3.connect(DB_PATH)
        df = pd.read_sql_query("SELECT * FROM loan_applications ORDER BY app_id ASC", conn)
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()


def load_loans_df():
    try:
        conn = sqlite3.connect(DB_PATH)
        df = pd.read_sql_query("SELECT * FROM loans ORDER BY loan_id ASC", conn)
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()


def load_collections_df():
    try:
        conn = sqlite3.connect(DB_PATH)
        df = pd.read_sql_query("SELECT * FROM collection_entries ORDER BY col_id ASC", conn)
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()


def load_diary_df():
    try:
        conn = sqlite3.connect(DB_PATH)
        df = pd.read_sql_query("SELECT * FROM loan_diary ORDER BY due_date ASC, diary_id DESC", conn)
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()


def load_accrued_ledger_df(loan_id: str = ""):
    try:
        conn = sqlite3.connect(DB_PATH)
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
        conn = sqlite3.connect(DB_PATH)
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


def load_coa_df(active_only: bool = False):
    try:
        conn = sqlite3.connect(DB_PATH)
        sql = "SELECT * FROM coa_master"
        if active_only:
            sql += " WHERE is_active=1"
        sql += " ORDER BY code ASC"
        df = pd.read_sql_query(sql, conn)
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()


def generate_next_txn_no(date_str: str, offset: int = 0) -> str:
    """Auto-generate unique Txn No. in format TXN-YYYYMMDD-0001"""
    dt_clean = str(date_str).replace("-", "").strip()[:8]
    if len(dt_clean) != 8 or not dt_clean.isdigit():
        dt_clean = datetime.today().strftime("%Y%m%d")
    prefix = f"TXN-{dt_clean}-"
    max_seq = 0
    try:
        conn = sqlite3.connect(DB_PATH, timeout=30.0)
        rows = conn.execute(
            "SELECT voucher_no FROM jv_upload_entries WHERE voucher_no LIKE ?",
            (prefix + "%",),
        ).fetchall()
        conn.close()
        for (vno,) in rows:
            s = str(vno or "").strip()
            if s.startswith(prefix):
                tail = s[len(prefix):]
                if tail.isdigit():
                    max_seq = max(max_seq, int(tail))
    except Exception:
        pass
    return f"{prefix}{max_seq + 1 + offset:04d}"


def load_jv_uploads_df(status_filter: str = ""):
    try:
        conn = sqlite3.connect(DB_PATH)
        if status_filter:
            df = pd.read_sql_query(
                "SELECT * FROM jv_upload_entries WHERE status=? ORDER BY jv_date DESC, jv_id ASC",
                conn,
                params=(status_filter,),
            )
        else:
            df = pd.read_sql_query("SELECT * FROM jv_upload_entries ORDER BY jv_id DESC", conn)
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()


def build_financial_summary_df(from_dt=None, to_dt=None) -> pd.DataFrame:
    df_coa = load_coa_df(active_only=False)
    df_gl = load_gl_journal_df()
    if df_coa.empty:
        return pd.DataFrame()

    opening_map = {}
    for _, cr in df_coa.iterrows():
        c_code = str(cr["code"]).strip()
        ob_v = float(cr.get("opening_balance") or 0.0)
        ns_v = str(cr.get("normal_side") or "Dr").strip()
        opening_map[c_code] = ob_v if ns_v == "Dr" else -ob_v
    period_dr_map = {}
    period_cr_map = {}

    if not df_gl.empty:
        for _, gr in df_gl.iterrows():
            code = str(gr.get("loan_id") or "").strip()
            # Prefer matching code from dr_account / cr_account prefix if present
            dr_acc = str(gr.get("dr_account") or "")
            cr_acc = str(gr.get("cr_account") or "")
            amt = float(gr.get("amount") or 0.0)
            g_dt = parse_date_safe(gr.get("je_date"))

            dr_code = dr_acc.split(" ")[0].strip() if dr_acc else ""
            cr_code = cr_acc.split(" ")[0].strip() if cr_acc else ""

            is_before = bool(from_dt and g_dt and g_dt < from_dt)
            in_period = (not from_dt or (g_dt and g_dt >= from_dt)) and (not to_dt or (g_dt and g_dt <= to_dt))

            if dr_code:
                if is_before:
                    opening_map[dr_code] = opening_map.get(dr_code, 0.0) + amt
                elif in_period:
                    period_dr_map[dr_code] = period_dr_map.get(dr_code, 0.0) + amt
            if cr_code:
                if is_before:
                    opening_map[cr_code] = opening_map.get(cr_code, 0.0) - amt
                elif in_period:
                    period_cr_map[cr_code] = period_cr_map.get(cr_code, 0.0) + amt

    rows = []
    for _, cr in df_coa.iterrows():
        code = str(cr["code"]).strip()
        ns = str(cr.get("normal_side") or "Dr").strip()
        op_raw = opening_map.get(code, 0.0)
        op_bal = round(op_raw if ns == "Dr" else -op_raw, 2)
        dr_v = round(period_dr_map.get(code, 0.0), 2)
        cr_v = round(period_cr_map.get(code, 0.0), 2)
        if ns == "Dr":
            cl_bal = round(op_bal + dr_v - cr_v, 2)
        else:
            cl_bal = round(op_bal + cr_v - dr_v, 2)

        rows.append({
            "code": code,
            "ac_group": str(cr["ac_group"]),
            "ac_type": str(cr["ac_type"]),
            "statement": str(cr["statement"]),
            "normal_side": ns,
            "ac_detail": str(cr["ac_detail"]),
            "opening_bal": op_bal,
            "period_dr": dr_v,
            "period_cr": cr_v,
            "closing_bal": cl_bal,
        })
    return pd.DataFrame(rows)


def get_dynamic_coa_summary(from_dt=None, to_dt=None, statement=None, include_zero=True) -> pd.DataFrame:
    df_sum = build_financial_summary_df(from_dt=from_dt, to_dt=to_dt)
    if df_sum is None or df_sum.empty:
        return pd.DataFrame()
    df_coa = load_coa_df(active_only=True)
    if not df_coa.empty:
        active_codes = set(df_coa["code"].astype(str).str.strip())
        df_sum = df_sum[df_sum["code"].astype(str).str.strip().isin(active_codes)].copy()
    if statement:
        df_sum = df_sum[df_sum["statement"] == statement].copy()
    if not include_zero:
        mask = (
            df_sum["opening_bal"].abs().gt(0.005)
            | df_sum["period_dr"].abs().gt(0.005)
            | df_sum["period_cr"].abs().gt(0.005)
            | df_sum["closing_bal"].abs().gt(0.005)
        )
        df_sum = df_sum[mask].copy()
    return df_sum.sort_values(by=["statement", "ac_group", "code"], ascending=[True, True, True]).reset_index(drop=True)


def _sort_coa_by_order(df_in: pd.DataFrame, order_list: list) -> pd.DataFrame:
    if df_in is None or df_in.empty:
        return pd.DataFrame()
    rank = {name.strip().lower(): i for i, name in enumerate(order_list)}
    out = df_in.copy()
    out["_grp_rank"] = out["ac_group"].map(lambda g: rank.get(str(g).strip().lower(), 999))
    out = out.sort_values(by=["_grp_rank", "ac_group", "code"], ascending=[True, True, True])
    return out.drop(columns=["_grp_rank"]).reset_index(drop=True)


def suggest_next_coa_code(ac_group: str, statement: str = "BS", normal_side: str = "Dr") -> str:
    """Suggest the next sequential numeric Account Code for a given A/C Group."""
    try:
        df_c = load_coa_df(active_only=False)
        if not df_c.empty and ac_group and ac_group.strip():
            sub = df_c[df_c["ac_group"].astype(str).str.strip().str.lower() == ac_group.strip().lower()]
            nums = []
            for c_val in sub["code"].dropna():
                s = str(c_val).strip()
                if s.isdigit():
                    nums.append((int(s), len(s)))
            if nums:
                max_val, width = max(nums, key=lambda x: x[0])
                return str(max_val + 1).zfill(width)
    except Exception:
        pass
    if statement == "BS" and normal_side == "Dr":
        return "19901001"
    elif statement == "BS" and normal_side == "Cr":
        return "29901001"
    elif statement == "PL" and normal_side == "Cr":
        return "49901001"
    return "69901001"


def load_gl_journal_df():
    try:
        conn = sqlite3.connect(DB_PATH)
        df = pd.read_sql_query("SELECT * FROM gl_journal_entries ORDER BY je_date DESC, je_id DESC", conn)
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()


def load_penalty_log_df(loan_id: str = ""):
    try:
        conn = sqlite3.connect(DB_PATH)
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
    df_del = build_delinquency_df(as_of_date)
    if df_del.empty:
        return 0, 0, 0.0, 0.0

    je_date_str = as_of_date.strftime("%Y-%m-%d")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    processed = 0
    npl_triggered = 0
    tot_accrued_dr = 0.0
    tot_penalty_log = 0.0

    for _, dr in df_del.iterrows():
        lid = str(dr["loan_id"])
        lac = str(dr["loan_ac_no"])
        dpd = int(dr["dpd"])

        row = cur.execute(
            "SELECT accrual_status, accrued_interest_bal, suspended_interest_bal FROM loans WHERE loan_id=?",
            (lid,),
        ).fetchone()
        if not row:
            continue

        cur_status = str(row[0] or "ACCRUAL")
        acc_bal = round(float(row[1] or 0.0), 2)
        susp_bal = round(float(row[2] or 0.0), 2)

        oldest_due_str = str(dr["oldest_due"]) if dr["oldest_due"] else ""
        oldest_dt = parse_date_safe(oldest_due_str)
        npl_trigger_dt = (oldest_dt + relativedelta(days=90)) if oldest_dt else None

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

            acc_bal = round(acc_bal + i_due_amt, 2)
            tot_accrued_dr += i_due_amt
            cur.execute(
                """
                INSERT INTO accrued_income_ledger (loan_id, loan_ac_no, trx_date, entry_type, dr_amount, cr_amount, balance, remark, created_by, created_at)
                VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
                """,
                (lid, lac, je_date_str, marker, i_due_amt, acc_bal, f"Unpaid Interest Inst #{inst_no} (Due: {d_date})", user, now_str),
            )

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

        if dpd >= 90 and cur_status == "ACCRUAL":
            cur_status = "NON_ACCRUAL"
            npl_triggered += 1
        elif dpd < 90 and cur_status == "NON_ACCRUAL":
            cur_status = "ACCRUAL"

        if dpd > 0 and penalty_rate_annual > 0 and oldest_dt:
            cur_pen_d = oldest_dt + relativedelta(days=1)
            while cur_pen_d <= as_of_date:
                pen_d_str = cur_pen_d.strftime("%Y-%m-%d")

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
    today_d = datetime.today().date()
    conn = sqlite3.connect(DB_PATH)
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

    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "INSERT OR REPLACE INTO system_settings (setting_key, setting_value) VALUES ('last_eod_date', ?)",
        (today_d.strftime("%Y-%m-%d"),),
    )
    conn.commit()
    conn.close()
    return ran_days


def build_master_diary_alerts(as_of_date) -> pd.DataFrame:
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
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        c_p = int(cur.execute("SELECT COUNT(*) FROM customers WHERE status='Pending'").fetchone()[0])
        a_p = int(cur.execute("SELECT COUNT(*) FROM loan_applications WHERE status='Pending'").fetchone()[0])
        l_p = int(cur.execute("SELECT COUNT(*) FROM loans WHERE status='Pending'").fetchone()[0])
        ce_p = int(cur.execute("SELECT COUNT(*) FROM customer_edit_requests WHERE status='Pending'").fetchone()[0])
        ale_p = int(cur.execute("SELECT COUNT(*) FROM app_loan_edit_requests WHERE status='Pending'").fetchone()[0])
        col_p = int(cur.execute("SELECT COUNT(*) FROM collection_entries WHERE status='Pending'").fetchone()[0])
        jv_p = int(cur.execute("SELECT COUNT(*) FROM jv_upload_entries WHERE status='Pending'").fetchone()[0])
        conn.close()
        return c_p, ce_p, a_p, l_p, ale_p, col_p, jv_p
    except Exception:
        return 0, 0, 0, 0, 0, 0, 0


def generate_next_loan_id():
    try:
        conn = sqlite3.connect(DB_PATH)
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

    conn = sqlite3.connect(DB_PATH)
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


def _fmt_dash(val: float) -> str:
    v = float(val or 0.0)
    return "-" if abs(v) < 0.005 else f"{v:,.2f}"


def _build_excel_download_bytes(sheets: dict) -> tuple:
    """Build an .xlsx workbook bytes from {sheet_name: DataFrame}; fallback to CSV if openpyxl is unavailable."""
    try:
        import io
        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

        wb = openpyxl.Workbook()
        first = True
        thin = Side(style="thin", color="94A3B8")
        border = Border(left=thin, right=thin, top=thin, bottom=thin)
        hdr_fill = PatternFill("solid", fgColor="9BBB59")
        tot_fill = PatternFill("solid", fgColor="C4D79B")
        grp_fill = PatternFill("solid", fgColor="F1F5F9")

        for sname, df_s in sheets.items():
            if df_s is None or df_s.empty:
                continue
            ws = wb.active if first else wb.create_sheet(title=str(sname)[:31])
            if first:
                ws.title = str(sname)[:31]
                first = False

            headers = list(df_s.columns)
            ws.append(headers)
            for col_idx in range(1, len(headers) + 1):
                cell = ws.cell(row=1, column=col_idx)
                cell.font = Font(bold=True, color="0F172A")
                cell.fill = hdr_fill
                cell.alignment = Alignment(horizontal="center", vertical="center")
                cell.border = border

            for _, r in df_s.iterrows():
                row_vals = [("" if pd.isna(v) else v) for v in r]
                ws.append(row_vals)
                r_idx = ws.max_row
                first_txt = str(row_vals[0] or "").strip().lower()
                is_tot = first_txt.startswith("total") or "စုစုပေါင်း" in first_txt
                is_grp = (not is_tot) and (len(row_vals) >= 2) and (str(row_vals[1] or "") == "") and (str(row_vals[2] or "") == "")
                for c_idx in range(1, len(headers) + 1):
                    cell = ws.cell(row=r_idx, column=c_idx)
                    cell.border = border
                    if isinstance(cell.value, (int, float)):
                        cell.number_format = "#,##0.00"
                        cell.alignment = Alignment(horizontal="right", vertical="center")
                    else:
                        cell.alignment = Alignment(horizontal="left", vertical="center")
                    if is_tot:
                        cell.fill = tot_fill
                        cell.font = Font(bold=True, color="991B1B")
                    elif is_grp:
                        cell.fill = grp_fill
                        cell.font = Font(bold=True, color="0F172A")

            for col in ws.columns:
                max_len = max((len(str(c.value or "")) for c in col), default=10)
                ws.column_dimensions[col[0].column_letter].width = min(max(max_len + 4, 14), 52)

        if first:
            ws = wb.active
            ws.title = "Empty"
            ws.append(["No data"])

        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"
    except Exception:
        parts = []
        for sname, df_s in sheets.items():
            if df_s is not None and not df_s.empty:
                parts.append(f"### {sname}\n" + df_s.to_csv(index=False))
        csv_txt = "\n".join(parts) if parts else "No data"
        return csv_txt.encode("utf-8-sig"), "text/csv", ".csv"


def _render_fs_print_button(title: str, subtitle: str, body_html: str, btn_label: str = "🖨️ Print Format (A4)", page_size: str = "A4 portrait", extra_css: str = ""):
    safe_key = hashlib.md5(f"{title}_{subtitle}_{len(body_html)}".encode("utf-8")).hexdigest()[:10]
    default_css = """
        body { font-family:'Pyidaungsu','Segoe UI',Calibri,Arial,sans-serif; color:#0f172a; font-size:10.5px; margin:0; padding:6px; }
        .hdr, .title-box { text-align:center; margin-bottom:6px; }
        .hdr h2, .hdr h3, .title-box h3 { margin:0; font-size:14.5px; font-weight:800; letter-spacing:0.3px; }
        .hdr p, .title-box p { margin:2px 0; font-size:11.5px; font-weight:700; }
        .period-lbl { text-align:right; font-weight:700; font-size:10.5px; margin-bottom:3px; }
        .sub { font-size:10.5px; color:#334155; }
        table { width:100%; border-collapse:collapse; margin-bottom:10px; }
        thead { display: table-header-group; }
        tr { break-inside: avoid; page-break-inside: avoid; }
        th, td { border:1px solid #94a3b8; padding:3px 6px; vertical-align:middle; }
        th { background:#b4c6e7; font-weight:700; text-align:center; }
        table.date-box { width:230px; margin:0 0 8px auto; }
        table.date-box td.dlbl { background:#b4c6e7; font-weight:700; }
        table.date-box td.dval { text-align:center; }
        tr.sec-hdr td { background:#e2e8f0; font-weight:800; }
        tr.sec-hdr td.unit { text-align:right; font-size:10px; }
        tr.grp-row td, td.grp { font-weight:700; background:#f8fafc; }
        tr.tot-row td, .tot td { font-weight:800; background:#b4c6e7; border-top:2px solid #0f172a; }
        table.check-box { width:340px; margin:10px auto 0 auto; }
        table.check-box td { font-weight:700; }
        table.check-box td.clbl { background:#f1f5f9; }
        table.check-box td.cval { text-align:right; background:#dbeafe; }
        table.summary { width:320px; margin:12px auto 0 auto; }
        table.summary td.lbl { background:#f1f5f9; font-weight:700; }
        table.summary td.val { text-align:right; background:#b4c6e7; font-weight:700; }
        table.pnl th { background:#9bbb59; color:#0f172a; }
        tr.grp-red td.txt, td.red { color:#b91c1c; font-weight:700; }
        tr.tot-grn td { background:#c4d79b; font-weight:800; }
        td.indent { padding-left:18px; }
        td.ctr, .ctr { text-align:center; }
        td.num, .num { text-align:right; white-space:nowrap; font-variant-numeric:tabular-nums; }
        .sig { width:100%; margin-top:24px; border:none; }
        .sig td { border:none; text-align:center; width:50%; font-weight:700; }
    """
    html = f"""
    <button onclick="printFs_{safe_key}()" style="background:#6b0f1a; color:#fff; border:none; padding:9px 20px; border-radius:8px; font-size:14px; font-weight:600; cursor:pointer; margin-top:6px;">
        {btn_label}
    </button>
    <script>
    function printFs_{safe_key}() {{
        var w = window.open('', '_blank', 'width=1140,height=780');
        w.document.write(`<!DOCTYPE html><html><head><title>{title}</title>
        <style>
            @page {{ size: {page_size}; margin: 9mm; }}
            {default_css}
            {extra_css}
            @media print {{
                * {{ -webkit-print-color-adjust:exact !important; print-color-adjust:exact !important; }}
                body {{ padding:0; }}
            }}
        </style></head><body>
        {body_html}
        <table class="sig"><tr><td>Prepared By</td><td>Approved By</td></tr></table>
        </body></html>`);
        w.document.close();
        w.focus();
        setTimeout(function() {{ w.print(); }}, 400);
    }}
    </script>
    """
    components.html(html, height=58)


def build_subsidiary_ledger_df(
    account_detail: str,
    from_dt=None,
    to_dt=None,
    opening_bal: float = 0.0,
    account_code: str = "",
    normal_side: str = "Dr",
) -> pd.DataFrame:
    df_gl = load_gl_journal_df()
    bal = round(float(opening_bal or 0.0), 2)
    ns = str(normal_side or "Dr").strip()
    target_detail = str(account_detail or "").strip().lower()
    target_code = str(account_code or "").strip()

    sub_rows = []
    if not df_gl.empty:
        for _, gr in df_gl.iterrows():
            dr_acc = str(gr.get("dr_account") or "")
            cr_acc = str(gr.get("cr_account") or "")
            loan_id_code = str(gr.get("loan_id") or "").strip()
            amt = round(float(gr.get("amount") or 0.0), 2)
            g_dt = parse_date_safe(gr.get("je_date"))

            dr_code = dr_acc.split(" ")[0].strip() if dr_acc else ""
            cr_code = cr_acc.split(" ")[0].strip() if cr_acc else ""

            hit_dr = False
            hit_cr = False
            if target_code:
                if dr_code == target_code:
                    hit_dr = True
                if cr_code == target_code:
                    hit_cr = True
            if not hit_dr and not hit_cr and target_detail:
                if target_detail in dr_acc.lower():
                    hit_dr = True
                if target_detail in cr_acc.lower():
                    hit_cr = True

            if not hit_dr and not hit_cr:
                continue

            dr_v = amt if hit_dr else 0.0
            cr_v = amt if hit_cr else 0.0
            delta = (dr_v - cr_v) if ns == "Dr" else (cr_v - dr_v)

            if from_dt and g_dt and g_dt < from_dt:
                bal = round(bal + delta, 2)
                continue
            if to_dt and g_dt and g_dt > to_dt:
                continue

            sub_rows.append((g_dt or datetime.min.date(), int(gr.get("je_id") or 0), dr_v, cr_v, delta, {
                "Date": g_dt.strftime("%d-%m-%Y") if g_dt else str(gr.get("je_date") or ""),
                "Particular": str(gr.get("narration") or gr.get("event_type") or ""),
                "Dr": f"{dr_v:,.2f}" if dr_v > 0 else "",
                "Cr": f"{cr_v:,.2f}" if cr_v > 0 else "",
            }))

    rows = [{
        "Date": "",
        "Particular": "Opening Balance",
        "Dr": "",
        "Cr": "",
        "Balance": f"{bal:,.2f}",
    }]

    sub_rows.sort(key=lambda x: (x[0], x[1]))
    for _, _, dr_v, cr_v, delta, r_dict in sub_rows:
        bal = round(bal + delta, 2)
        r_dict["Balance"] = f"{bal:,.2f}"
        rows.append(r_dict)

    return pd.DataFrame(rows)

def render_collection_eslip(col_row):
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

    if CURRENT_ROLE in ["maker", "checker", "auditor", "admin"]:
        with st.expander("👤 CIF Management (Entry / Edit)", expanded=True):
            nav_btn("➕ Customer Registration", "👤 Customer Registration (CIF)")
            nav_btn("✏️ Edit Customer (CIF)", "✏️ Edit Customer (CIF)")

        with st.expander("📝 Loan Management (Entry / Edit)", expanded=True):
            nav_btn("➕ Loan Application", "📝 Loan Application")
            nav_btn("✅ Loan Approval", "✅ Loan Approval")
            nav_btn("✏️ Edit Approved App / Loan", "✏️ Edit Approved App / Loan")

        with st.expander("💳 Collections (Entry)", expanded=True):
            nav_btn("➕ Collection Entry", "💳 Collection Entry")

    if CURRENT_ROLE in ["checker", "finance_checker", "admin"]:
        cnt_c, cnt_e, cnt_a, cnt_l, cnt_ale, cnt_col, cnt_jv = load_pending_counts()
        tot_pending_chk = cnt_c + cnt_e + cnt_a + cnt_l + cnt_ale + cnt_col + cnt_jv
        with st.expander("🛡️ Checker & Admin", expanded=True):
            nav_btn("🛡️ Checker Queue", "🛡️ Checker Queue", badge=tot_pending_chk)
            if CURRENT_ROLE in ["checker", "admin"]:
                nav_btn("⚙️ Loan Product Setup", "⚙️ Loan Product Setup")
            if IS_ADMIN:
                nav_btn("👤 User Management", "👤 User Management")
            if CURRENT_ROLE in ["finance_checker", "admin"]:
                nav_btn("⚙️ EOD & IIS GL Ledger", "⚙️ EOD & IIS GL Ledger")
            if IS_ADMIN:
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

    if CURRENT_ROLE in ["maker", "checker", "auditor", "admin"]:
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
            nav_btn("💵 Collection Received List", "💵 Collection Received List")
            nav_btn("📅 Loan Diary & Alerts", "📅 Loan Diary & Alerts")
            nav_btn("📊 Loan Classification / Aging", "📊 Loan Classification / Aging")
            nav_btn("📜 Audit Trail", "📜 Audit Trail")
            nav_btn("📑 Reports Summary", "📑 Reports")

        with st.expander("🏛️ CBM Reports", expanded=True):
            nav_btn("🏭 Sector-wise Loan Portfolio", "🏛️ Sector-wise Loan Portfolio")
            nav_btn("🏠 Collateral-wise Loan Portfolio", "🏛️ Collateral-wise Loan Portfolio")
            nav_btn("📋 Loan Portfolio Register", "🏛️ Loan Portfolio Register")

    if CAN_VIEW_FINANCE:
        with st.expander("💰 Finance & Accounting (COA / JV / FS)", expanded=True):
            nav_btn("🏦 COA Management", "🏦 COA Management")
            nav_btn("📤 JV Entry", "📤 JV CSV Upload")
            nav_btn("📘 Subsidiary Ledger", "📘 Subsidiary Ledger")
            nav_btn("📗 General Ledger (Detail)", "📗 General Ledger (Detail)")
            nav_btn("⚖️ Trial Balance", "⚖️ Trial Balance")
            nav_btn("📉 SOPL (P&L)", "📉 SOPL (P&L)")
            nav_btn("🏛️ SOFP (Balance Sheet)", "🏛️ SOFP (Balance Sheet)")
            nav_btn("📊 Balance Sheet (Report)", "📊 Balance Sheet (Report)")

    nav_btn("🔑 Change Password", "🔑 Change Password")

    st.divider()
    role_map = {
        "maker": "Loan Maker (Staff)",
        "finance_maker": "Finance Maker (Acct Staff)",
        "checker": "Loan Checker (Manager)",
        "finance_checker": "Finance Checker (Chief Acct)",
        "auditor": "Auditor (Read-Only)",
        "admin": "System Admin",
    }
    st.caption(f"User: **{CURRENT_USER}**  \nRole: **{role_map.get(CURRENT_ROLE, CURRENT_ROLE)}**")
    if st.button("Logout (ထွက်မည်)", key="sidebar_logout_btn", use_container_width=True):
        try:
            _conn_lo = sqlite3.connect(DB_PATH, timeout=30.0)
            _conn_lo.execute(
                "UPDATE users SET active_session_token=NULL WHERE username=? AND active_session_token=?",
                (CURRENT_USER, st.session_state.get("auth_token") or st.query_params.get("t", "")),
            )
            _conn_lo.commit()
            _conn_lo.close()
        except Exception:
            pass
        log_audit(CURRENT_USER, CURRENT_ROLE, "LOGOUT", "User", CURRENT_USER, "User logged out")
        st.session_state["logged_in"] = False
        st.session_state["current_user"] = ""
        st.session_state["current_role"] = ""
        st.session_state.pop("auth_token", None)
        st.query_params.clear()
        st.rerun()

menu = st.session_state["menu"]

if IS_AUDITOR:
    st.info("🔍 Read-Only Audit Mode: `auditor` role ဖြင့် ကြည့်ရှုခြင်းနှင့် Report/Export သာ ရရှိပါသည် (Entry / Edit / Delete / Approve ပိတ်ထားပါသည်)။")

_allowed_roles = MENU_ROLE_MAP.get(menu, set(VALID_ROLES))
if CURRENT_ROLE not in _allowed_roles:
    st.error(f"⛔ Access Denied: `{CURRENT_ROLE}` role သည် **{menu}** ကို အသုံးပြုခွင့် မရှိပါ။")
    st.stop()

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
    pending_cif, pending_edits_c, pending_apps, pending_loans, pending_edits_al, pending_col, pending_jv = load_pending_counts()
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
            cols = [c for c in ["customer_code", "full_name", "full_name_en", "gender", "nrc_passport", "phone_mobile", "job_type", "created_by", "approved_by"] if c in df_ac.columns]
            st.dataframe(df_ac[cols], use_container_width=True, hide_index=True)

    elif active_tab == "Pending Approvals":
        st.markdown("### Pending Approvals (စစ်ဆေးရန် စောင့်ဆိုင်းဆဲ အားလုံး)")
        p1, p2, p3 = st.columns(3)
        with p1:
            st.markdown(f"##### Pending CIF ({pending_cif})")
            df_pc = df_cust[df_cust["status"] == "Pending"] if not df_cust.empty else pd.DataFrame()
            if not df_pc.empty:
                st.dataframe(df_pc[["full_name", "nrc_passport", "created_by"]], use_container_width=True, hide_index=True)
            else:
                st.info("မရှိပါ")
        with p2:
            st.markdown(f"##### Pending Applications ({pending_apps})")
            df_pa = df_apps[df_apps["status"] == "Pending"] if not df_apps.empty else pd.DataFrame()
            if not df_pa.empty:
                st.dataframe(format_amounts_df(df_pa[["app_id", "applicant_name", "req_loan_product", "req_loan_amount"]]), use_container_width=True, hide_index=True)
            else:
                st.info("မရှိပါ")
        with p3:
            st.markdown(f"##### Pending Loans ({pending_loans})")
            df_pl = df_loans[df_loans["status"] == "Pending"] if not df_loans.empty else pd.DataFrame()
            if not df_pl.empty:
                st.dataframe(format_amounts_df(df_pl[["loan_id", "customer_name", "loan_product", "loan_amount"]]), use_container_width=True, hide_index=True)
            else:
                st.info("မရှိပါ")

        st.write("")
        p4, p5, p6 = st.columns(3)
        with p4:
            st.markdown(f"##### Pending CIF Edits ({pending_edits_c})")
            conn = sqlite3.connect(DB_PATH)
            df_pce = pd.read_sql_query("SELECT request_id, customer_code, customer_name, requested_by FROM customer_edit_requests WHERE status='Pending' ORDER BY request_id DESC", conn)
            conn.close()
            if not df_pce.empty:
                st.dataframe(df_pce, use_container_width=True, hide_index=True)
            else:
                st.info("မရှိပါ")
        with p5:
            st.markdown(f"##### Pending App/Loan Edits ({pending_edits_al})")
            conn = sqlite3.connect(DB_PATH)
            df_pale = pd.read_sql_query("SELECT request_id, entity_type, entity_id, entity_label, requested_by FROM app_loan_edit_requests WHERE status='Pending' ORDER BY request_id DESC", conn)
            conn.close()
            if not df_pale.empty:
                st.dataframe(df_pale, use_container_width=True, hide_index=True)
            else:
                st.info("မရှိပါ")
        with p6:
            st.markdown(f"##### Pending Collections ({pending_col})")
            df_col_all = load_collections_df()
            df_pcol = df_col_all[df_col_all["status"] == "Pending"] if not df_col_all.empty else pd.DataFrame()
            if not df_pcol.empty:
                st.dataframe(format_amounts_df(df_pcol[["col_id", "loan_ac_no", "customer_name", "cr_principal", "cr_interest", "created_by"]]), use_container_width=True, hide_index=True)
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
            cols = [c for c in ["loan_id", "app_id", "loan_ac_no", "customer_id", "customer_name", "loan_product", "disbursement_date", "first_repayment_date", "maturity_date", "loan_amount", "created_by", "approved_by"] if c in approved_loans_df.columns]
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
# Real-Time Auto-Refresh Fragment: Checker Queue
# ---------------------------------------------------------
@st.fragment(run_every=15)
def render_checker_queue_realtime():
    cnt_c, cnt_e, cnt_a, cnt_l, cnt_ale, cnt_col, cnt_jv = load_pending_counts()

    def tab_lbl(name: str, count: int) -> str:
        return f"🔴 {name} ({count})" if count > 0 else f"{name} (0)"

    tab_c, tab_e, tab_a, tab_l, tab_ale, tab_col, tab_jv = st.tabs([
        tab_lbl("CIF", cnt_c),
        tab_lbl("CIF Edits", cnt_e),
        tab_lbl("Loan Applications", cnt_a),
        tab_lbl("Loan Approvals", cnt_l),
        tab_lbl("App/Loan Edits", cnt_ale),
        tab_lbl("Collections", cnt_col),
        tab_lbl("JV Uploads", cnt_jv),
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
                    st.markdown(f"**Pending CIF | {row['full_name']}** ({row.get('full_name_en') or '-'}) — `{row['nrc_passport']}` | Maker: **{row.get('created_by', '-')}**")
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
                            conn = sqlite3.connect(DB_PATH)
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
                            conn = sqlite3.connect(DB_PATH)
                            conn.execute(
                                "UPDATE customers SET status=?, customer_code=NULL, approved_by=?, approved_at=?, checker_remark=? WHERE id=?",
                                ("Rejected", CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M"), remark, cid),
                            )
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, "REJECT_CIF", "CIF", str(cid), f"Rejected {row['full_name']} | Remark: {remark}")
                            st.rerun()

    with tab_e:
        conn = sqlite3.connect(DB_PATH)
        df_edits = pd.read_sql_query("SELECT * FROM customer_edit_requests WHERE status='Pending' ORDER BY request_id DESC", conn)
        conn.close()
        if df_edits.empty:
            st.info("စစ်ဆေးရန် CIF Edit Request မရှိပါ။")
        else:
            for _, erow in df_edits.iterrows():
                req_id = int(erow["request_id"])
                changes = json.loads(erow["changes_json"])
                ccode_sync = str(erow["customer_code"])
                with st.container(border=True):
                    st.markdown(f"**Edit #{req_id} | {ccode_sync} - {erow['customer_name']}**")
                    st.caption(f"Reason: **{erow['edit_reason']}** | Maker: **{erow['requested_by']}**")
                    diff = [{"Field": CIF_FIELD_LABELS.get(k, k), "Old": v["old"] or "-", "New": v["new"] or "-"} for k, v in changes.items()]
                    st.dataframe(pd.DataFrame(diff), use_container_width=True, hide_index=True)
                    render_entity_audit_trail("CIF", ccode_sync, f"📜 {ccode_sync} Audit History")
                    remark = st.text_input("Checker Remark", key=f"erem_{req_id}")
                    b1, b2, _ = st.columns([1, 1, 4])
                    with b1:
                        if st.button("✅ Approve Edit", key=f"eapp_{req_id}", type="primary", use_container_width=True):
                            conn = sqlite3.connect(DB_PATH)
                            cur = conn.cursor()
                            for col_name, vals in changes.items():
                                val_save = int(vals["new"]) if col_name in ["aml_cft_checked", "kyc_checked"] else vals["new"]
                                cur.execute(f"UPDATE customers SET {col_name}=? WHERE id=?", (val_save, int(erow["customer_id"])))

                            # full_name ပြောင်းသွားပါက သက်ဆိုင်ရာ Table အားလုံးသို့ Auto-Sync လုပ်မည် (ဦး/ဒေါ် ပြုတ်/ပြင်ခြင်း ညီစေရန်)
                            if "full_name" in changes:
                                new_name = str(changes["full_name"]["new"]).strip()
                                cur.execute("UPDATE loan_applications SET applicant_name=? WHERE applicant_code=?", (new_name, ccode_sync))
                                cur.execute("UPDATE loan_applications SET co_applicant_name=? WHERE co_applicant_code=?", (new_name, ccode_sync))
                                cur.execute("UPDATE loan_applications SET g1_name=? WHERE g1_code=?", (new_name, ccode_sync))
                                cur.execute("UPDATE loan_applications SET g2_name=? WHERE g2_code=?", (new_name, ccode_sync))
                                cur.execute("UPDATE loans SET customer_name=? WHERE customer_id=?", (new_name, ccode_sync))
                                cur.execute("UPDATE collection_entries SET customer_name=? WHERE customer_id=?", (new_name, ccode_sync))
                                l_ids = [r[0] for r in cur.execute("SELECT loan_id FROM loans WHERE customer_id=?", (ccode_sync,)).fetchall()]
                                for lid_s in l_ids:
                                    cur.execute("UPDATE repayment_schedule SET customer_name=? WHERE loan_id=?", (new_name, lid_s))
                                    cur.execute("UPDATE loan_diary SET customer_name=? WHERE loan_id=?", (new_name, lid_s))

                            cur.execute(
                                "UPDATE customer_edit_requests SET status=?, approved_by=?, approved_at=?, checker_remark=? WHERE request_id=?",
                                ("Approved", CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M"), remark, req_id),
                            )
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, "APPROVE_CIF_EDIT", "CIF", ccode_sync, f"Changes: {erow['changes_json']} | Auto-Synced Name | Remark: {remark}")
                            st.rerun()
                    with b2:
                        if st.button("❌ Reject Edit", key=f"erej_{req_id}", use_container_width=True):
                            conn = sqlite3.connect(DB_PATH)
                            conn.execute(
                                "UPDATE customer_edit_requests SET status=?, approved_by=?, approved_at=?, checker_remark=? WHERE request_id=?",
                                ("Rejected", CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M"), remark, req_id),
                            )
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, "REJECT_CIF_EDIT", "CIF", ccode_sync, f"Remark: {remark}")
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
                            conn = sqlite3.connect(DB_PATH)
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
                            conn = sqlite3.connect(DB_PATH)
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
                            conn = sqlite3.connect(DB_PATH)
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
                            conn = sqlite3.connect(DB_PATH)
                            conn.execute(
                                "UPDATE loans SET status=?, approved_by=?, approved_at=?, checker_remark=? WHERE loan_id=?",
                                ("Rejected", CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M"), remark, lid),
                            )
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, "REJECT_LOAN", "Loan", lid, f"Rejected | Remark: {remark}")
                            st.rerun()

    with tab_ale:
        conn = sqlite3.connect(DB_PATH)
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
                            conn = sqlite3.connect(DB_PATH)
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

                            if etype == "Loan" and any(k in changes for k in ["loan_amount", "interest_rate_monthly", "tenor_months", "disbursement_date", "first_repayment_date"]):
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
                            conn = sqlite3.connect(DB_PATH)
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
                            conn = sqlite3.connect(DB_PATH)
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
                            conn = sqlite3.connect(DB_PATH)
                            now_s = datetime.now().strftime("%Y-%m-%d %H:%M")
                            conn.execute(
                                "UPDATE collection_entries SET status=?, approved_by=?, approved_at=?, checker_remark=? WHERE col_id=?",
                                ("Rejected", CURRENT_USER, now_s, remark, col_id),
                            )
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, "REJECT_COLLECTION", "Collection", str(col_id), f"Remark: {remark}")
                            st.rerun()


    with tab_jv:
        df_jv_p = load_jv_uploads_df("Pending")
        if df_jv_p.empty:
            st.info("စစ်ဆေးရန် JV CSV Upload (Pending) မရှိပါ။")
        else:
            for b_id, grp in df_jv_p.groupby("batch_id", sort=False):
                tot_dr_b = round(float(grp["dr_amount"].sum()), 2)
                tot_cr_b = round(float(grp["cr_amount"].sum()), 2)
                is_bal = abs(tot_dr_b - tot_cr_b) < 0.01
                with st.container(border=True):
                    st.markdown(
                        f"**Batch `{b_id}`** | Rows: **{len(grp)}** | "
                        f"Total Dr: **{tot_dr_b:,.2f}** | Total Cr: **{tot_cr_b:,.2f}** | "
                        f"{'Balanced ✅' if is_bal else 'Unbalanced ⚠️'}"
                    )
                    st.dataframe(
                        grp[["jv_id", "voucher_no", "jv_date", "account_code", "account_name", "dr_amount", "cr_amount", "narration", "uploaded_by"]],
                        use_container_width=True,
                        hide_index=True,
                    )
                    jv_rem = st.text_input("Checker Remark", key=f"jvrem_{b_id}")
                    jb1, jb2, _ = st.columns([1, 1, 4])
                    with jb1:
                        if st.button("✅ Approve & Post JV Batch", key=f"jvapp_{b_id}", type="primary", disabled=(not is_bal), use_container_width=True):
                            conn = sqlite3.connect(DB_PATH)
                            cur = conn.cursor()
                            now_s = datetime.now().strftime("%Y-%m-%d %H:%M")
                            for _, jr in grp.iterrows():
                                acc_code = str(jr["account_code"]).strip()
                                acc_name = str(jr["account_name"] or "").strip()
                                acc_lbl = f"{acc_code} {acc_name}".strip()
                                dr_v = round(float(jr["dr_amount"] or 0.0), 2)
                                cr_v = round(float(jr["cr_amount"] or 0.0), 2)
                                je_dt = str(jr["jv_date"])
                                v_no = str(jr["voucher_no"])
                                narr = f"[{v_no}] {jr['narration'] or ''}".strip()
                                if dr_v > 0:
                                    cur.execute(
                                        """
                                        INSERT INTO gl_journal_entries (
                                            je_date, loan_id, loan_ac_no, event_type, voucher_no, batch_id,
                                            dr_account, cr_account, amount, narration, created_by, created_at
                                        ) VALUES (?, ?, ?, 'JV_UPLOAD', ?, ?, ?, '', ?, ?, ?, ?)
                                        """,
                                        (je_dt, acc_code, v_no, v_no, str(b_id), acc_lbl, dr_v, narr, CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                                    )
                                if cr_v > 0:
                                    cur.execute(
                                        """
                                        INSERT INTO gl_journal_entries (
                                            je_date, loan_id, loan_ac_no, event_type, voucher_no, batch_id,
                                            dr_account, cr_account, amount, narration, created_by, created_at
                                        ) VALUES (?, ?, ?, 'JV_UPLOAD', ?, ?, '', ?, ?, ?, ?, ?)
                                        """,
                                        (je_dt, acc_code, v_no, v_no, str(b_id), acc_lbl, cr_v, narr, CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                                    )
                            cur.execute(
                                "UPDATE jv_upload_entries SET status='Approved', approved_by=?, approved_at=?, checker_remark=? WHERE batch_id=? AND status='Pending'",
                                (CURRENT_USER, now_s, jv_rem, b_id),
                            )
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, "APPROVE_JV_BATCH", "JV", str(b_id), f"Posted {len(grp)} lines | Dr={tot_dr_b:,.2f} Cr={tot_cr_b:,.2f}")
                            st.success(f"JV Batch `{b_id}` ကို GL Journal ထဲ Post ပြီးပါပြီ။")
                            st.rerun()
                    with jb2:
                        if st.button("❌ Reject JV Batch", key=f"jvrej_{b_id}", use_container_width=True):
                            conn = sqlite3.connect(DB_PATH)
                            now_s = datetime.now().strftime("%Y-%m-%d %H:%M")
                            conn.execute(
                                "UPDATE jv_upload_entries SET status='Rejected', approved_by=?, approved_at=?, checker_remark=? WHERE batch_id=? AND status='Pending'",
                                (CURRENT_USER, now_s, jv_rem, b_id),
                            )
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, "REJECT_JV_BATCH", "JV", str(b_id), f"Remark: {jv_rem}")
                            st.rerun()


# ---------------------------------------------------------
# PAGE: Overview Dashboard
# ---------------------------------------------------------
if menu == "📊 Overview":
    st.title("Overview")
    render_overview_realtime()


# ---------------------------------------------------------
# PAGE: Customer Registration (CIF)
# ---------------------------------------------------------
elif menu == "👤 Customer Registration (CIF)":
    if IS_AUDITOR:
        st.warning("⛔ Read-Only Auditor: CIF အသစ် ထည့်သွင်းခွင့် မရှိပါ။")
        st.stop()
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
        conn = sqlite3.connect(DB_PATH)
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
            full_name = st.text_input("အမည်အပြည့်အစုံ (မြန်မာ) — ဦး/ဒေါ် မပါဘဲ ရေးနိုင်သည် *")
            gender = st.radio("ကျား / မ (Gender) *", GENDER_OPTIONS, horizontal=True)
            marital_status = st.selectbox("အိမ်ထောင် ရှိ / မရှိ", ["Single", "Married"])
        with c2:
            full_name_en = st.text_input("အမည်အပြည့်အစုံ (English) *")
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
            disabled=(dup_nrc is not None) or IS_AUDITOR,
        )

        if submit_cif:
            if not full_name.strip() or not nrc_clean:
                st.warning("ကျေးဇူးပြု၍ 'အမည်အပြည့်အစုံ (မြန်မာ)' နှင့် 'NRC/Passport' ကို မဖြစ်မနေ ဖြည့်ပါ။")
            else:
                try:
                    conn = sqlite3.connect(DB_PATH)
                    cur = conn.cursor()
                    cur.execute(
                        """
                        INSERT INTO customers (
                            aml_cft_checked, kyc_checked, full_name, full_name_en, gender, father_name, nrc_passport,
                            dob, marital_status, phone_mobile, phone_viber, email,
                            house_type, current_addr, permanent_addr, job_type,
                            emp_type, emp_name, emp_office_addr, emp_position, emp_dept, emp_service_years, emp_salary,
                            biz_name, biz_type, biz_license, biz_years, biz_staff_count, biz_annual_profit,
                            status, created_by
                        ) VALUES (""" + ", ".join(["?"] * 31) + ")",
                        (
                            int(aml_cft), int(kyc), full_name.strip(), full_name_en.strip(), gender, father_name.strip(), nrc_clean,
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
                    log_audit(CURRENT_USER, CURRENT_ROLE, "CREATE_CIF", "CIF", str(new_id), f"Submitted CIF for {full_name.strip()} / {full_name_en.strip()} ({nrc_clean})")
                    st.success(f"'{full_name.strip()}' ၏ CIF အချက်အလက်ကို **Pending** အဖြစ် သိမ်းဆည်းပြီးပါပြီ။")
                except Exception as e:
                    conn.close()
                    st.error(f"ဒေတာသိမ်းရာတွင် အမှားဖြစ်သွားပါသည်: {e}")

    st.divider()
    render_entity_audit_trail("CIF", "", "📜 CIF Audit Trail (မကြာသေးမီက လုပ်ဆောင်ချက်များ)")


# ---------------------------------------------------------
# PAGE: Edit Approved Customer (CIF) + Admin/Checker Safe Delete
# ---------------------------------------------------------
elif menu == "✏️ Edit Customer (CIF)":
    if IS_AUDITOR:
        st.warning("⛔ Read-Only Auditor: CIF ပြင်ဆင်/ဖျက်သိမ်းခွင့် မရှိပါ။")
        st.stop()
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
                        elif col_name == "gender":
                            g_idx = GENDER_OPTIONS.index(cur_val) if cur_val in GENDER_OPTIONS else 0
                            new_values[col_name] = st.selectbox(label_mm, GENDER_OPTIONS, index=g_idx, key=f"ed_{cid}_{col_name}")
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
                    conn = sqlite3.connect(DB_PATH)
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

        if CAN_LOAN_APPROVE:
            with st.expander("🗑️ Delete This Approved CIF (Loan Checker / Admin Only)", expanded=False):
                st.warning("ဤ Customer ID ဖြင့် Loan Application / Loan ဖွင့်ထားခြင်း မရှိမှသာ ဖျက်လို့ရပါမည်။")
                del_reason_c = st.text_input("ဖျက်ရသည့် အကြောင်းအရင်း (Delete Reason) *", key=f"del_cif_r_{cid}")
                if st.button("🗑️ Confirm Delete CIF", key=f"del_cif_btn_{cid}", type="secondary"):
                    if not del_reason_c.strip():
                        st.warning("ဖျက်ရသည့် အကြောင်းအရင်းကို မဖြစ်မနေ ဖြည့်ပါ။")
                    else:
                        conn = sqlite3.connect(DB_PATH)
                        used_app = conn.execute(
                            "SELECT COUNT(*) FROM loan_applications WHERE applicant_code=? OR co_applicant_code=? OR g1_code=? OR g2_code=?",
                            (ccode, ccode, ccode, ccode),
                        ).fetchone()[0]
                        if used_app > 0:
                            conn.close()
                            st.error(f"ဤ `{ccode}` ကို Loan Application ({used_app} ခု) တွင် သုံးထားလို့ ဖျက်လို့ မရပါ။")
                        else:
                            conn.execute("DELETE FROM customers WHERE id=?", (cid,))
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, "DELETE_APPROVED_CIF", "CIF", ccode, f"Deleted {row['full_name']} | Reason: {del_reason_c.strip()}")
                            st.success(f"`{ccode}` ({row['full_name']}) ကို ဖျက်ပြီးပါပြီ။")
                            st.rerun()

        render_entity_audit_trail("CIF", ccode, f"📜 Audit Trail for {ccode}")


# ---------------------------------------------------------
# PAGE: Loan Application (With Duplicate Loan Alert & Rate/Method Info)
# ---------------------------------------------------------
elif menu == "📝 Loan Application":
    if IS_AUDITOR:
        st.warning("⛔ Read-Only Auditor: Loan Application ထည့်သွင်း/ပြင်ဆင်/ဖျက်သိမ်းခွင့် မရှိပါ။")
        st.stop()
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

                # Loan Product & Term ရွေးတာနဲ့ အတိုးနှုန်းနှင့် တွက်ချက်မှု Method ကို ချက်ချင်းပြပေးမည်
                sel_p_cfg = PRODUCT_CONFIG[req_product]
                sel_t_info = sel_p_cfg["terms"][req_term]
                sel_ann_rate = float(sel_t_info["rate"])
                sel_mon_rate = sel_ann_rate / 12.0
                sel_method = str(sel_t_info.get("method") or sel_p_cfg.get("method") or "EMI")
                st.info(
                    f"📊 **အတိုးနှုန်း (Interest Rate):** `{sel_ann_rate:.2f}% / နှစ်` (`{sel_mon_rate:.2f}% / လ`)  |  "
                    f"**တွက်ချက်မှုပုံစံ (Method):** `{sel_method}`  |  "
                    f"**Service Fee:** `{float(sel_t_info.get('service_pct', 0.0)):.2f}%`"
                )

                # အမျိုးအစားတူ ချေးငွေတစ်ခု အကျေမဆပ်ရသေးဘဲ ထပ်သွင်းမိပါက Alert ပြပေးမည်
                chk_app_code, chk_app_name = cif_map[sel_applicant]
                df_loans_chk = load_loans_df()
                df_apps_chk = load_applications_df()
                dup_msgs = []
                if not df_loans_chk.empty:
                    same_cust_loans = df_loans_chk[
                        (df_loans_chk["customer_id"] == chk_app_code)
                        & (df_loans_chk["status"].isin(["Pending", "Approved"]))
                        & (df_loans_chk["loan_product"].astype(str).str.startswith(req_product))
                    ]
                    if not same_cust_loans.empty:
                        df_del_chk = build_delinquency_df(datetime.today().date())
                        for _, sl in same_cust_loans.iterrows():
                            sl_lid = str(sl["loan_id"])
                            if sl["status"] == "Pending":
                                dup_msgs.append(f"Loan **`{sl_lid}`** (Pending Approval)")
                            else:
                                os_val = float(sl["loan_amount"] or 0.0)
                                if not df_del_chk.empty:
                                    m_del = df_del_chk[df_del_chk["loan_id"] == sl_lid]
                                    if not m_del.empty:
                                        os_val = float(m_del.iloc[0]["principal_os"] or 0.0)
                                if os_val > 0:
                                    dup_msgs.append(f"Loan **`{sl_lid}`** (`{sl['loan_ac_no']}`) — လက်ကျန်အရင်း: **`{os_val:,.2f} MMK`**")
                if not df_apps_chk.empty:
                    same_cust_apps = df_apps_chk[
                        (df_apps_chk["applicant_code"] == chk_app_code)
                        & (df_apps_chk["req_loan_product"] == req_product)
                        & (df_apps_chk["status"] == "Pending")
                    ]
                    for _, sa in same_cust_apps.iterrows():
                        dup_msgs.append(f"Application **`{sa['app_id']}`** (Pending)")

                if dup_msgs:
                    st.warning(
                        f"⚠️ **Duplicate Loan Alert:** **{chk_app_name} (`{chk_app_code}`)** တွင် အမျိုးအစားတူ **{req_product}** "
                        f"အကျေမဆပ်ရသေးသော / Pending ဖြစ်နေသော စာရင်းရှိပါသည် — " + " | ".join(dup_msgs)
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
                        conn = sqlite3.connect(DB_PATH)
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
                        conn = sqlite3.connect(DB_PATH)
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
                        conn = sqlite3.connect(DB_PATH)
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
    if IS_AUDITOR:
        st.warning("⛔ Read-Only Auditor: Loan Approval ထည့်သွင်း/ပြင်ဆင်/ဖျက်သိမ်းခွင့် မရှိပါ။")
        st.stop()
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
                    approve_date = st.date_input("Approval Date", value=datetime.today(), format="DD/MM/YYYY")
                with c4:
                    disb_date = st.date_input("Disbursement Date", value=datetime.today(), format="DD/MM/YYYY")

                def_day = int(p_cfg.get("default_first_due_day") or 0)
                use_custom_first_due = st.checkbox(
                    "ချွင်းချက် - စဆပ်ရမည့်ရက် (First Repayment Date) သီးသန့်သတ်မှတ်မည် (ဥပမာ - လဆန်း ၅ ရက်)",
                    value=(def_day > 0 or sel_product == "Staff Loan"),
                    key="use_custom_first_due",
                )
                if use_custom_first_due:
                    target_day = def_day if def_day > 0 else 5
                    default_first = (disb_date + relativedelta(months=1)).replace(day=min(target_day, 28))
                    first_repay_date = st.date_input(
                        "First Repayment Date (ပထမဆုံး စဆပ်ရမည့်ရက်) *",
                        value=default_first,
                        key="first_repay_date", format="DD/MM/YYYY")
                    first_repay_str = first_repay_date.strftime("%d-%m-%y")
                else:
                    first_repay_date = None
                    first_repay_str = ""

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
                            ins_exp = st.date_input("Insurance Expiry Date *", value=disb_date + relativedelta(years=1), key="la_ins_exp", format="DD/MM/YYYY")
                            ins_amt = st.number_input("Sum Insured (MMK)", min_value=0.0, value=0.0, step=100000.0, format="%.2f", key="la_ins_amt")
                        else:
                            ins_ref, ins_exp, ins_amt = "", None, 0.0
                    with dc2:
                        lic_chk = st.checkbox("ဂရန် / လိုင်စင် / ကညန သက်တမ်း မှတ်မည်", value=False, key="la_lic_chk")
                        if lic_chk:
                            lic_ref = st.text_input("Grant / License / Vehicle No.", key="la_lic_ref")
                            lic_exp = st.date_input("Expiry Date *", value=disb_date + relativedelta(years=1), key="la_lic_exp", format="DD/MM/YYYY")
                        else:
                            lic_ref, lic_exp = "", None
                    with dc3:
                        part_chk = st.checkbox("အရစ်ကျ / Partial ခွဲဆပ်ရက် မှတ်မည်", value=False, key="la_part_chk")
                        if part_chk:
                            part_title = st.text_input("ခေါင်းစဉ်", value="1st Partial Repayment", key="la_part_title")
                            part_due = st.date_input("ပေးသွင်းရမည့်ရက် *", value=disb_date + relativedelta(months=3), key="la_part_due", format="DD/MM/YYYY")
                            part_amt = st.number_input("Partial Amount (MMK)", min_value=0.0, value=0.0, step=100000.0, format="%.2f", key="la_part_amt")
                        else:
                            part_title, part_due, part_amt = "", None, 0.0

                tenor_months = t_info["months"]
                monthly_rate_pct = round(t_info["rate"] / 12.0, 2)
                interest_method = str(t_info.get("method") or p_cfg.get("method") or "EMI")
                if first_repay_date:
                    maturity_date = first_repay_date + relativedelta(months=tenor_months - 1)
                else:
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
            first_due_disp = first_repay_date.strftime("%d-%m-%Y") if first_repay_date else (disb_date + relativedelta(months=1)).strftime("%d-%m-%Y")
            st.markdown(
                f"""
                <div style="background:#f8fafc; border:1px solid #e2e8f0; border-radius:12px; padding:16px 20px; font-size:14px; line-height:1.85;">
                    <table style="width:100%; border-collapse:collapse;">
                        <tr><td style="color:#64748b;">App ID</td><td style="text-align:right; font-weight:600;">{app_row['app_id']}</td></tr>
                        <tr><td style="color:#64748b;">Loan ID / A/C</td><td style="text-align:right; font-weight:600;">{next_loan_id} / {next_ac_no}</td></tr>
                        <tr><td style="color:#64748b;">Customer</td><td style="text-align:right; font-weight:600;">{cust_name} ({cust_id})</td></tr>
                        <tr><td style="color:#64748b;">Product</td><td style="text-align:right; font-weight:600;">{product_display}</td></tr>
                        <tr><td style="color:#64748b;">Sector (ပူးတွဲ-၁)</td><td style="text-align:right; font-weight:600;">{sel_sector}</td></tr>
                        <tr style="background:#fef3c7;"><td style="color:#92400e; font-weight:600;">First Repayment Date</td><td style="text-align:right; color:#92400e; font-weight:700;">{first_due_disp}</td></tr>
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
            conn = sqlite3.connect(DB_PATH)
            conn.execute(
                """
                INSERT INTO loans (
                    loan_id, app_id, loan_ac_no, approve_date, customer_id, customer_name,
                    loan_product, sector_mmcb, msme_category, related_party_flag, capital_excess_flag,
                    disbursement_date, first_repayment_date, maturity_date, loan_amount,
                    interest_rate_monthly, tenor_months, interest_method,
                    collateral_type, collateral_desc, collateral_addr, status, created_by
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    next_loan_id, app_row["app_id"], next_ac_no, approve_date.strftime("%d-%b-%y"),
                    cust_id, cust_name, product_display, sel_sector, sel_msme, sel_rel, sel_cap.strip(),
                    disb_date.strftime("%d-%m-%y"), first_repay_str, maturity_date.strftime("%d-%m-%y"),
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
            log_audit(CURRENT_USER, CURRENT_ROLE, "CREATE_LOAN", "Loan", next_loan_id, f"App: {app_row['app_id']} | {next_ac_no} | {sel_sector} | FirstDue: {first_repay_str or 'Auto'} | {loan_amount:,.2f} MMK")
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
                        conn = sqlite3.connect(DB_PATH)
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
                        conn = sqlite3.connect(DB_PATH)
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
# PAGE: Edit Approved Loan Application / Approved Loan + Admin/Checker Safe Delete
# ---------------------------------------------------------
elif menu == "✏️ Edit Approved App / Loan":
    if IS_AUDITOR:
        st.warning("⛔ Read-Only Auditor: Approved App / Loan ပြင်ဆင်/ဖျက်သိမ်းခွင့် မရှိပါ။")
        st.stop()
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
                        conn = sqlite3.connect(DB_PATH)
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

            if CAN_LOAN_APPROVE:
                with st.expander("🗑️ Delete This Approved Application (Loan Checker / Admin Only)", expanded=False):
                    st.warning("ဤ Application ဖြင့် Loan စာရင်း ဖွင့်ထားခြင်း မရှိမှသာ ဖျက်သင့်ပါသည်။")
                    del_reason_a = st.text_input("ဖျက်ရသည့် အကြောင်းအရင်း (Delete Reason) *", key=f"del_app_r_{aid}")
                    if st.button("🗑️ Confirm Delete Application", key=f"del_app_btn_{aid}", type="secondary"):
                        if not del_reason_a.strip():
                            st.warning("ဖျက်ရသည့် အကြောင်းအရင်းကို မဖြစ်မနေ ဖြည့်ပါ။")
                        else:
                            conn = sqlite3.connect(DB_PATH)
                            linked = conn.execute("SELECT COUNT(*) FROM loans WHERE app_id=?", (aid,)).fetchone()[0]
                            if linked > 0:
                                conn.close()
                                st.error(f"ဤ `{aid}` ဖြင့် Loan ({linked} ခု) ဖွင့်ပြီးသား ဖြစ်နေလို့ ဖျက်လို့ မရပါ။ Loan ကို အရင်ဖျက်ပါ။")
                            else:
                                conn.execute("DELETE FROM loan_applications WHERE app_id=?", (aid,))
                                conn.commit()
                                conn.close()
                                log_audit(CURRENT_USER, CURRENT_ROLE, "DELETE_APPROVED_APP", "LoanApplication", aid, f"Deleted {sel_arow['applicant_name']} | Reason: {del_reason_a.strip()}")
                                st.success(f"`{aid}` ကို အပြီးဖျက်ပြီးပါပြီ။")
                                st.rerun()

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
            editable_loan_cols = ["approve_date", "disbursement_date", "first_repayment_date", "maturity_date", "loan_amount", "interest_rate_monthly", "tenor_months", "sector_mmcb", "msme_category", "related_party_flag", "capital_excess_flag", "collateral_type", "collateral_desc", "collateral_addr"]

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
                        conn = sqlite3.connect(DB_PATH)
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

            if CAN_LOAN_APPROVE:
                with st.expander("🗑️ Delete This Approved Loan (Loan Checker / Admin Only)", expanded=False):
                    st.warning("ဤ Loan အတွက် Collection (ငွေသွင်းမှတ်တမ်း) မရှိမှသာ ဖျက်သင့်ပါသည်။")
                    del_reason_l = st.text_input("ဖျက်ရသည့် အကြောင်းအရင်း (Delete Reason) *", key=f"del_loan_r_{lid}")
                    if st.button("🗑️ Confirm Delete Loan", key=f"del_loan_btn_{lid}", type="secondary"):
                        if not del_reason_l.strip():
                            st.warning("ဖျက်ရသည့် အကြောင်းအရင်းကို မဖြစ်မနေ ဖြည့်ပါ။")
                        else:
                            conn = sqlite3.connect(DB_PATH)
                            col_cnt = conn.execute("SELECT COUNT(*) FROM collection_entries WHERE loan_id=? AND status='Approved'", (lid,)).fetchone()[0]
                            if col_cnt > 0:
                                conn.close()
                                st.error(f"ဤ `{lid}` တွင် Approved Collection ({col_cnt} ခု) ရှိနေလို့ ဖျက်လို့ မရပါ။")
                            else:
                                conn.execute("DELETE FROM repayment_schedule WHERE loan_id=?", (lid,))
                                conn.execute("DELETE FROM loan_diary WHERE loan_id=?", (lid,))
                                conn.execute("DELETE FROM penalty_calculation_log WHERE loan_id=?", (lid,))
                                conn.execute("DELETE FROM loans WHERE loan_id=?", (lid,))
                                conn.commit()
                                conn.close()
                                log_audit(CURRENT_USER, CURRENT_ROLE, "DELETE_APPROVED_LOAN", "Loan", lid, f"Deleted {sel_lrow['loan_ac_no']} | Reason: {del_reason_l.strip()}")
                                st.success(f"`{lid}` ({sel_lrow['loan_ac_no']}) ကို ဖျက်ပြီးပါပြီ။")
                                st.rerun()

            render_entity_audit_trail("Loan", lid, f"📜 Audit Trail for {lid}")


# ---------------------------------------------------------
# PAGE: Collection Entry (Maker)
# ---------------------------------------------------------
elif menu == "💳 Collection Entry":
    if IS_AUDITOR:
        st.warning("⛔ Read-Only Auditor: Collection ထည့်သွင်း/ပြင်ဆင်/ဖျက်သိမ်းခွင့် မရှိပါ။")
        st.stop()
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

            conn = sqlite3.connect(DB_PATH)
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
                    trx_date = st.date_input("Date *", value=datetime.today(), format="DD/MM/YYYY")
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
                    conn = sqlite3.connect(DB_PATH)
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
                    ec_date = st.date_input("Date", value=cur_dt, key=f"ec_dt_{ec_id}", format="DD/MM/YYYY")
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
                        conn = sqlite3.connect(DB_PATH)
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
                        conn = sqlite3.connect(DB_PATH)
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
# PAGE: Checker Queue
# ---------------------------------------------------------
elif menu == "🛡️ Checker Queue":
    st.title("Checker Queue (Dual Control)")
    render_checker_queue_realtime()


# ---------------------------------------------------------
# PAGE: Dynamic Loan Product Setup (Admin / Checker)
# ---------------------------------------------------------
elif menu == "⚙️ Loan Product Setup":
    if IS_AUDITOR:
        st.warning("⛔ Read-Only Auditor: Loan Product Setup ပြင်ဆင်ခွင့် မရှိပါ။")
        st.stop()
    st.title("⚙️ Loan Product Setup (Dynamic Loan Types)")
    st.caption("Loan Type အသစ်များ ဖန်တီးခြင်းနှင့် ရှိပြီးသား Loan Type များ၏ အတိုးနှုန်း၊ သက်တမ်း၊ အရင်း/အတိုး Frequency၊ Step %၊ Fees နှင့် HP Commission များကို ဤနေရာမှ ပြင်ဆင်နိုင်ပါသည်။")

    tab_list, tab_add = st.tabs(["📋 Existing Loan Products (View / Edit)", "➕ Create New Loan Product / Term"])

    FREQ_INT_OPTS = [1, 3, 6, 12]
    FREQ_PRIN_OPTS = [0, 1, 3, 6, 12]
    FREQ_INT_LABELS = {1: "လစဉ် (1 Month)", 3: "၃ လတစ်ကြိမ် (3 Months)", 6: "၆ လတစ်ကြိမ် (6 Months)", 12: "၁ နှစ်တစ်ကြိမ် (12 Months)"}
    FREQ_PRIN_LABELS = {0: "သက်တမ်းကုန်မှ အပြည့်ဆပ် (At Maturity)", 1: "လစဉ် (1 Month)", 3: "၃ လတစ်ကြိမ် (3 Months)", 6: "၆ လတစ်ကြိမ် (6 Months)", 12: "၁ နှစ်တစ်ကြိမ် (12 Months)"}

    with tab_list:
        df_lp = load_loan_products_df(active_only=False)
        if df_lp.empty:
            st.info("Loan Product မရှိသေးပါ။")
        else:
            disp_cols = [c for c in [
                "product_id", "product_name", "term_label", "prefix", "tenor_months",
                "interest_rate_annual", "repayment_method", "interest_freq_months",
                "principal_freq_months", "principal_step_pct", "service_pct",
                "stamp_duty_pct", "doc_fee", "is_hp", "sale_commission_pct",
                "default_first_due_day", "is_active"
            ] if c in df_lp.columns]
            disp_df = df_lp[disp_cols].copy()
            if "is_active" in disp_df.columns:
                disp_df["is_active"] = disp_df["is_active"].apply(lambda x: "Active ✅" if x == 1 else "Inactive ❌")
            st.dataframe(disp_df, use_container_width=True, hide_index=True)

            st.divider()
            lp_map = {
                f"#{r['product_id']} | {r['product_name']} - {r['term_label']} ({r['interest_rate_annual']}% p.a. | {r['repayment_method']})": r
                for _, r in df_lp.iterrows()
            }
            sel_lp = lp_map[st.selectbox("ပြင်ဆင်/ပိတ် လိုသည့် Product ရွေးပါ", list(lp_map.keys()), key="lp_edit_sel")]
            pid = int(sel_lp["product_id"])

            with st.container(border=True):
                st.markdown(f"#### ✏️ Edit Product `#{pid}` — {sel_lp['product_name']} ({sel_lp['term_label']})")
                ec1, ec2, ec3 = st.columns(3)
                with ec1:
                    e_pname = st.text_input("Loan Product Name *", value=str(sel_lp["product_name"]), key=f"lp_en_{pid}")
                    e_pfx = st.text_input("A/C No. Prefix *", value=str(sel_lp["prefix"]), key=f"lp_ep_{pid}")
                with ec2:
                    e_tlabel = st.text_input("Term Label *", value=str(sel_lp["term_label"]), key=f"lp_et_{pid}")
                    e_months = st.number_input("Tenor (Months) *", min_value=1, max_value=120, value=int(sel_lp["tenor_months"] or 12), step=1, key=f"lp_em_{pid}")
                with ec3:
                    e_rate = st.number_input("Annual Interest Rate (%)", min_value=0.0, value=float(sel_lp["interest_rate_annual"] or 0.0), step=0.5, key=f"lp_er_{pid}")
                    cur_sec = str(sel_lp.get("default_sector") or "အထွေထွေ")
                    s_idx = SECTOR_LABELS_P1.index(cur_sec) if cur_sec in SECTOR_LABELS_P1 else len(SECTOR_LABELS_P1) - 1
                    e_sec = st.selectbox("Default CBM Sector", SECTOR_LABELS_P1, index=s_idx, key=f"lp_es_{pid}")

                cur_meth = str(sel_lp.get("repayment_method") or "EMI")
                is_cur_emi = "EMI" in cur_meth.upper()
                e_rm_type = st.radio(
                    "အတိုးတွက်သည့်စနစ် *",
                    ["EMI (အတိုး+အရင်း လစဉ်ပုံမှန်)", "Bullet (စိတ်ကြိုက် Frequency ရွေးမည်)"],
                    index=0 if is_cur_emi else 1,
                    horizontal=True,
                    key=f"lp_erm_{pid}",
                )

                if e_rm_type.startswith("Bullet"):
                    bf1, bf2, bf3 = st.columns(3)
                    cur_if = int(sel_lp.get("interest_freq_months") or 1)
                    if cur_if not in FREQ_INT_OPTS:
                        cur_if = 1
                    with bf1:
                        e_if = st.selectbox(
                            "အတိုးပေးဆပ်မည့်အကြိမ်",
                            FREQ_INT_OPTS,
                            index=FREQ_INT_OPTS.index(cur_if),
                            format_func=lambda x: FREQ_INT_LABELS[x],
                            key=f"lp_eif_{pid}",
                        )
                    cur_pf = int(sel_lp.get("principal_freq_months") or 0)
                    if cur_pf not in FREQ_PRIN_OPTS:
                        cur_pf = 0
                    with bf2:
                        e_pf = st.selectbox(
                            "အရင်းပြန်ဆပ်မည့်အကြိမ်",
                            FREQ_PRIN_OPTS,
                            index=FREQ_PRIN_OPTS.index(cur_pf),
                            format_func=lambda x: FREQ_PRIN_LABELS[x],
                            key=f"lp_epf_{pid}",
                        )
                    with bf3:
                        e_step_pct = st.number_input(
                            "တစ်ကြိမ်လျှင် ဆပ်မည့်အရင်း (%) [0 = အညီအမျှခွဲဆပ်]",
                            min_value=0.0,
                            max_value=100.0,
                            value=float(sel_lp.get("principal_step_pct") or 0.0),
                            step=5.0,
                            key=f"lp_esp_{pid}",
                        )
                    e_rm_code = f"BULLET_M{e_if}_P{e_pf}_PCT{e_step_pct:g}"
                else:
                    e_if, e_pf, e_step_pct = 1, 1, 0.0
                    e_rm_code = "EMI"

                fc1, fc2, fc3 = st.columns(3)
                with fc1:
                    e_svc = st.number_input("Service Charge (% on Loan Amount)", min_value=0.0, value=float(sel_lp.get("service_pct") or 0.0), step=0.1, key=f"lp_esvc_{pid}")
                with fc2:
                    e_stamp = st.number_input("Stamp Duty (% on Loan Amount)", min_value=0.0, value=float(sel_lp.get("stamp_duty_pct") or 0.5), step=0.1, key=f"lp_estamp_{pid}")
                with fc3:
                    e_doc = st.number_input("Doc Fee (MMK)", min_value=0.0, value=float(sel_lp.get("doc_fee") or 5000.0), step=1000.0, key=f"lp_edoc_{pid}")

                hc1, hc2, hc3 = st.columns(3)
                cur_hp = bool(int(sel_lp.get("is_hp") or sel_lp.get("has_down_payment") or 0))
                with hc1:
                    e_hp = st.checkbox("Hire Purchase (HP) ဖြစ်ပါသည်", value=cur_hp, key=f"lp_ehp_{pid}")
                with hc2:
                    e_scomm = st.number_input("Sale Commission (% on Sale Price)", min_value=0.0, value=float(sel_lp.get("sale_commission_pct") or 0.0), step=0.1, disabled=(not e_hp), key=f"lp_esc_{pid}")
                with hc3:
                    e_day = st.number_input("Default First Due Day (0=Auto)", min_value=0, max_value=28, value=int(sel_lp.get("default_first_due_day") or 0), key=f"lp_ed_{pid}")

                b1, b2 = st.columns(2)
                with b1:
                    if st.button("💾 Save All Updates", type="primary", use_container_width=True, key=f"lp_save_{pid}"):
                        conn = sqlite3.connect(DB_PATH)
                        conn.execute(
                            """
                            UPDATE loan_products
                            SET product_name=?, prefix=?, term_label=?, tenor_months=?,
                                interest_rate_annual=?, default_sector=?, repayment_method=?,
                                interest_freq_months=?, principal_freq_months=?, principal_step_pct=?,
                                service_pct=?, stamp_duty_pct=?, doc_fee=?,
                                has_down_payment=?, down_payments_json=?, is_hp=?, sale_commission_pct=?,
                                default_first_due_day=?
                            WHERE product_id=?
                            """,
                            (
                                e_pname.strip(), e_pfx.strip().upper(), e_tlabel.strip(), int(e_months),
                                float(e_rate), e_sec, e_rm_code,
                                int(e_if), int(e_pf), float(e_step_pct),
                                float(e_svc), float(e_stamp), float(e_doc),
                                1 if e_hp else 0, json.dumps(["40%", "50%"] if e_hp else []),
                                1 if e_hp else 0, float(e_scomm if e_hp else 0.0),
                                int(e_day), pid,
                            ),
                        )
                        conn.commit()
                        conn.close()
                        log_audit(CURRENT_USER, CURRENT_ROLE, "UPDATE_LOAN_PRODUCT", "LoanProduct", str(pid), f"{e_pname.strip()} {e_tlabel.strip()} | {e_rm_code} | Rate={e_rate}% | Svc={e_svc}% | Stamp={e_stamp}%")
                        st.success("ပြင်ဆင်ချက်အားလုံးကို သိမ်းဆည်းပြီးပါပြီ။ (နောက်ထပ် ထုတ်ချေးမည့် Loan များအတွက် သက်ရောက်ပါမည်)")
                        st.rerun()
                with b2:
                    cur_act = int(sel_lp["is_active"])
                    if st.button("Deactivate (ပိတ်မည်)" if cur_act == 1 else "Activate (ပြန်ဖွင့်မည်)", use_container_width=True, key=f"lp_tog_{pid}"):
                        conn = sqlite3.connect(DB_PATH)
                        conn.execute("UPDATE loan_products SET is_active=? WHERE product_id=?", (0 if cur_act == 1 else 1, pid))
                        conn.commit()
                        conn.close()
                        log_audit(CURRENT_USER, CURRENT_ROLE, "TOGGLE_LOAN_PRODUCT", "LoanProduct", str(pid), f"is_active={0 if cur_act == 1 else 1}")
                        st.rerun()

    with tab_add:
        if IS_AUDITOR:
            st.warning("⛔ Read-Only Auditor: Diary ထည့်သွင်းခွင့် မရှိပါ။")
            st.stop()
        c1, c2, c3 = st.columns(3)
        with c1:
            p_name = st.text_input("Loan Product Name *", placeholder="ဥပမာ - Gold Loan", key="lp_new_name")
            p_prefix = st.text_input("A/C No. Prefix *", placeholder="ဥပမာ - GL", key="lp_new_pfx")
        with c2:
            t_label = st.text_input("Term Label *", placeholder="ဥပမာ - 1 Yr (12 Months)", key="lp_new_tlbl")
            t_months = st.number_input("Tenor (Months) *", min_value=1, max_value=120, value=12, step=1, key="lp_new_mths")
        with c3:
            p_rate = st.number_input("Annual Interest Rate (%) *", min_value=0.0, value=24.0, step=0.5, key="lp_new_rate")
            p_sector = st.selectbox("Default CBM Sector", SECTOR_LABELS_P1, index=len(SECTOR_LABELS_P1) - 1, key="lp_new_sec")

        st.markdown("##### ၁။ အတိုးတွက်ချက်မှုနှင့် ပေးဆပ်မည့်စနစ် (Interest & Repayment Method)")
        rm_type = st.radio(
            "အတိုးတွက်သည့်စနစ် *",
            ["EMI (အတိုး+အရင်း လစဉ်ပုံမှန်)", "Bullet (စိတ်ကြိုက် Frequency ရွေးမည်)"],
            horizontal=True,
            key="lp_new_rmtype",
        )

        if rm_type.startswith("Bullet"):
            bf1, bf2, bf3 = st.columns(3)
            with bf1:
                i_freq = st.selectbox(
                    "အတိုးပေးဆပ်မည့်အကြိမ်",
                    FREQ_INT_OPTS,
                    format_func=lambda x: FREQ_INT_LABELS[x],
                    key="lp_new_ifreq",
                )
            with bf2:
                p_freq = st.selectbox(
                    "အရင်းပြန်ဆပ်မည့်အကြိမ်",
                    FREQ_PRIN_OPTS,
                    format_func=lambda x: FREQ_PRIN_LABELS[x],
                    key="lp_new_pfreq",
                )
            with bf3:
                p_step_pct = st.number_input(
                    "တစ်ကြိမ်လျှင် ဆပ်မည့်အရင်း (%) [0 = အညီအမျှခွဲဆပ်]",
                    min_value=0.0,
                    max_value=100.0,
                    value=0.0,
                    step=5.0,
                    key="lp_new_spct",
                )
            rm_code = f"BULLET_M{i_freq}_P{p_freq}_PCT{p_step_pct:g}"
        else:
            i_freq, p_freq, p_step_pct = 1, 1, 0.0
            rm_code = "EMI"

        st.markdown("##### ၂။ ဝန်ဆောင်ခနှင့် အခကြေးငွေများ (Fees & Charges)")
        fc1, fc2, fc3 = st.columns(3)
        with fc1:
            p_svc = st.number_input("Service Charge (% on Loan Amount)", min_value=0.0, value=1.0, step=0.1, key="lp_new_svc")
        with fc2:
            p_stamp = st.number_input("Stamp Duty / တံဆိပ်ခေါင်းဖိုး (% on Loan Amount)", min_value=0.0, value=0.5, step=0.1, key="lp_new_stamp")
        with fc3:
            p_doc = st.number_input("Doc Fee (MMK)", min_value=0.0, value=5000.0, step=1000.0, key="lp_new_doc")

        hc1, hc2, hc3 = st.columns(3)
        with hc1:
            is_hp = st.checkbox("Hire Purchase (HP) ဖြစ်ပါသည် (Down Payment & Sale Price ပါရှိ)", value=False, key="lp_new_ishp")
        with hc2:
            p_sale_comm = st.number_input("Sale Commission (% on Sale Price)", min_value=0.0, value=1.0 if is_hp else 0.0, step=0.1, disabled=(not is_hp), key="lp_new_scomm")
        with hc3:
            p_first_day = st.number_input("Default First Due Day (0 = Auto, 5 = လဆန်း ၅ ရက်)", min_value=0, max_value=28, value=0, key="lp_new_fday")

        if st.button("➕ Create Loan Product", type="primary", use_container_width=True, key="lp_new_save"):
            if not p_name.strip() or not p_prefix.strip() or not t_label.strip():
                st.warning("Product Name၊ Prefix နဲ့ Term Label ကို မဖြစ်မနေ ဖြည့်ပေးပါ။")
            else:
                conn = sqlite3.connect(DB_PATH)
                conn.execute(
                    """
                    INSERT INTO loan_products (
                        product_name, term_label, prefix, tenor_months, interest_rate_annual,
                        service_pct, stamp_duty_pct, doc_fee, repayment_method,
                        interest_freq_months, principal_freq_months, principal_step_pct,
                        has_down_payment, down_payments_json, is_hp, sale_commission_pct,
                        default_sector, default_first_due_day, is_active, created_by, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        p_name.strip(), t_label.strip(), p_prefix.strip().upper(), int(t_months),
                        float(p_rate), float(p_svc), float(p_stamp), float(p_doc), rm_code,
                        int(i_freq), int(p_freq), float(p_step_pct),
                        1 if is_hp else 0, json.dumps(["40%", "50%"] if is_hp else []),
                        1 if is_hp else 0, float(p_sale_comm if is_hp else 0.0),
                        p_sector, int(p_first_day), CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    ),
                )
                conn.commit()
                conn.close()
                log_audit(CURRENT_USER, CURRENT_ROLE, "CREATE_LOAN_PRODUCT", "LoanProduct", p_name.strip(), f"{t_label} | {rm_code} | {p_rate}% | Svc={p_svc}% | Stamp={p_stamp}%")
                st.success(f"**{p_name.strip()} ({t_label})** — Method: `{rm_code}` ကို အောင်မြင်စွာ ဖန်တီးပြီးပါပြီ။")
                st.rerun()


# ---------------------------------------------------------
# PAGE: User Management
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
                new_role = st.selectbox("Role *", ["maker", "finance_maker", "checker", "finance_checker", "auditor", "admin"])
                new_pass = st.text_input("Initial Password *", type="password")
            if st.form_submit_button("Create User", type="primary"):
                if not new_uname.strip() or not new_pass.strip():
                    st.warning("Username နှင့် Password ကို မဖြစ်မနေ ဖြည့်ပါ။")
                else:
                    try:
                        conn = sqlite3.connect(DB_PATH)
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
        conn = sqlite3.connect(DB_PATH)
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
                    conn = sqlite3.connect(DB_PATH)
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
                    conn = sqlite3.connect(DB_PATH)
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
                    conn = sqlite3.connect(DB_PATH)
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

        if st.button("♻️ Regenerate Schedule (DB အဟောင်းဖျက်ပြီး ပြန်တွက်မည်)", key=f"regen_{sel_lid}", type="primary", disabled=IS_AUDITOR):
            conn = sqlite3.connect(DB_PATH)
            generate_and_save_schedule(conn.cursor(), sel_loan)
            conn.commit()
            conn.close()
            log_audit(CURRENT_USER, CURRENT_ROLE, "REGENERATE_SCHEDULE", "Loan", sel_lid, "Regenerated repayment schedule")
            st.rerun()

        conn = sqlite3.connect(DB_PATH)
        df_sched = pd.read_sql_query(
            "SELECT installment_no, due_date, principal_due, interest_due, total_due, ending_balance, status, paid_date FROM repayment_schedule WHERE loan_id=? ORDER BY installment_no ASC",
            conn,
            params=(sel_lid,),
        )
        conn.close()

        if df_sched.empty:
            st.warning("DB ထဲတွင် Schedule မသိမ်းရသေးပါ — `♻️ Regenerate Schedule` ခလုတ်ကို နှိပ်ပါ။")
        else:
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
        start_date = st.date_input("Start Date", value=datetime.today(), format="DD/MM/YYYY")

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
            st.info(f"Method: {term_info.get('method', config['method'])}")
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
        rmeth = str(term_info.get("method", config["method"]))
        int_freq = int(term_info.get("interest_freq", 1))
        prin_freq = int(term_info.get("principal_freq", 0))
        if "EMI" in rmeth:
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
            bal = round(loan_limit, 2)
            acc_i = 0.0
            prin_insts = (months // prin_freq) if (prin_freq > 0 and months >= prin_freq) else 1
            fixed_p = round(loan_limit / prin_insts, 2) if prin_insts > 1 else loan_limit
            for i in range(1, months + 1):
                acc_i += round(bal * monthly_rate, 2)
                is_i = (i % int_freq == 0) or (i == months)
                is_p = (i == months) if prin_freq == 0 else ((i % prin_freq == 0) or (i == months))
                i_amt = round(acc_i, 2) if is_i else 0.0
                if is_i:
                    acc_i = 0.0
                if is_p:
                    p_amt = round(bal, 2) if i == months else min(fixed_p, bal)
                    bal = round(bal - p_amt, 2)
                else:
                    p_amt = 0.0
                if i_amt > 0 or p_amt > 0:
                    rows.append({"လ": i, "Due Date": (start_date + relativedelta(months=i)).strftime("%Y-%m-%d"), "Total": f"{(i_amt + p_amt):,.2f}", "Principal": f"{p_amt:,.2f}", "Interest": f"{i_amt:,.2f}", "Balance": f"{bal:,.2f}"})
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)


# ---------------------------------------------------------
# PAGE: Customer Ledger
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
                            <tr><td class="lbl">First Repayment Date</td><td class="val">{lr.get('first_repayment_date') or 'Auto (+1M)'}</td></tr>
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

            st.markdown("#### 💰 ပေးချေရန်ရှိ ဦးစားပေး အစဉ်လိုက် (Repayment Appropriation Waterfall)")
            df_pen_wf = load_penalty_log_df(lid)

            pen_on_acc = round(float(df_pen_wf[df_pen_wf["base_type"] == "ACCRUED_INT"]["penalty_amount"].sum()), 2) if not df_pen_wf.empty else 0.0
            pen_on_prin = round(float(df_pen_wf[df_pen_wf["base_type"] == "OVERDUE_PRIN"]["penalty_amount"].sum()), 2) if not df_pen_wf.empty else 0.0
            iis_int_only = round(float(lr.get("suspended_interest_bal") or 0.0), 2)
            acc_int_only = round(float(lr.get("accrued_interest_bal") or 0.0), 2)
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
                ldg_from = st.date_input("From Date (optional)", value=None, key="ldg_from", format="DD/MM/YYYY")
            with c_d2:
                ldg_to = st.date_input("To Date (optional)", value=None, key="ldg_to", format="DD/MM/YYYY")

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

        with tab_sched:
            conn = sqlite3.connect(DB_PATH)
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

        with tab_acc:
            st.markdown(f"#### 📈 Accrued Income Ledger — `{lr['loan_ac_no']}` (Status: **{lr.get('accrual_status') or 'ACCRUAL'}**)")
            df_ac_l = load_accrued_ledger_df(lid)
            if df_ac_l.empty:
                st.info("Accrued Income မှတ်တမ်း မရှိသေးပါ။ (**⚙️ EOD & IIS GL Ledger** တွင် EOD Batch Run ပါ။)")
            else:
                st.dataframe(format_amounts_df(df_ac_l[["trx_date", "entry_type", "dr_amount", "cr_amount", "balance", "remark"]]), use_container_width=True, hide_index=True)

        with tab_iis:
            st.markdown(f"#### ⚠️ Interest in Suspense (IIS) Ledger — `{lr['loan_ac_no']}`")
            df_ii_l = load_iis_ledger_df(lid)
            if df_ii_l.empty:
                st.info("IIS (NPL Suspense) မှတ်တမ်း မရှိသေးပါ။ (DPD 90+ ဖြစ်မှ အလိုအလျောက် စာရင်းဝင်ပါမည်။)")
            else:
                st.dataframe(format_amounts_df(df_ii_l[["trx_date", "entry_type", "dr_amount", "cr_amount", "balance", "remark"]]), use_container_width=True, hide_index=True)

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

        with tab_audit:
            render_entity_audit_trail("Loan", lid, f"📜 Audit Trail for Loan {lid}")
            if aid:
                render_entity_audit_trail("LoanApplication", aid, f"📜 Audit Trail for Application {aid}")
            if cid:
                render_entity_audit_trail("CIF", cid, f"📜 Audit Trail for CIF {cid}")


# ---------------------------------------------------------
# PAGE: Ledger Listing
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
            ll_from = st.date_input("From Date", value=None, key="ll_from", format="DD/MM/YYYY")
        with d2:
            ll_to = st.date_input("To Date", value=None, key="ll_to", format="DD/MM/YYYY")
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
# PAGE: Collection Follow-up List
# ---------------------------------------------------------
elif menu == "📞 Collection Follow-up List":
    st.title("Collection Follow-up List (Collection Team)")
    f1, f2 = st.columns([1, 2])
    with f1:
        as_of_dt = st.date_input("As of Date", value=datetime.today(), key="cfu_asof", format="DD/MM/YYYY")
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
# PAGE: Collection Received List (Reports & Lists)
# ---------------------------------------------------------
elif menu == "💵 Collection Received List":
    st.title("💵 Collection Received List (ကောက်ခံရရှိမှု စာရင်း)")
    st.caption("ကောက်ခံရရှိပြီးသား/တင်သွင်းထားသား Collection စာရင်းများကို Date Range, Status, Channel, Product အလိုက် စစ်ဆေးပြီး CSV / E-Slip ထုတ်ယူနိုင်ပါသည်။")

    df_col = load_collections_df()
    df_loans = load_loans_df()
    if df_col.empty:
        st.info("Collection မှတ်တမ်း မရှိသေးပါ။")
    else:
        prod_map = {}
        if not df_loans.empty:
            for _, lr in df_loans.iterrows():
                prod_map[str(lr["loan_id"])] = str(lr.get("loan_product") or "-")

        work = df_col.copy()
        work["parsed_dt"] = work["trx_date"].apply(parse_date_safe)
        work["loan_product"] = work["loan_id"].map(lambda x: prod_map.get(str(x), "-"))
        work["total_calc"] = (
            pd.to_numeric(work["cr_principal"], errors="coerce").fillna(0.0)
            + pd.to_numeric(work["cr_interest"], errors="coerce").fillna(0.0)
        ).round(2)

        f1, f2, f3, f4 = st.columns(4)
        with f1:
            st_filter = st.selectbox("Status", ["Approved", "All", "Pending", "Rejected"], index=0, key="crl_status")
        with f2:
            ch_opts = ["All"] + sorted(work["channel"].dropna().astype(str).unique().tolist())
            ch_filter = st.selectbox("Channel / Bank A/C", ch_opts, key="crl_channel")
        with f3:
            pr_opts = ["All"] + sorted(work["loan_product"].dropna().astype(str).unique().tolist())
            pr_filter = st.selectbox("Loan Product", pr_opts, key="crl_prod")
        with f4:
            kw_crl = st.text_input("ရှာဖွေရန် (Loan A/C / Name / Trx ID)", key="crl_kw")

        d1, d2 = st.columns(2)
        with d1:
            from_crl = st.date_input("From Date (optional)", value=None, key="crl_from", format="DD/MM/YYYY")
        with d2:
            to_crl = st.date_input("To Date (optional)", value=None, key="crl_to", format="DD/MM/YYYY")

        view = work.copy()
        if st_filter != "All":
            view = view[view["status"] == st_filter]
        if ch_filter != "All":
            view = view[view["channel"].astype(str) == ch_filter]
        if pr_filter != "All":
            view = view[view["loan_product"].astype(str) == pr_filter]
        if from_crl:
            view = view[view["parsed_dt"].notna() & (view["parsed_dt"] >= from_crl)]
        if to_crl:
            view = view[view["parsed_dt"].notna() & (view["parsed_dt"] <= to_crl)]
        if kw_crl.strip():
            k = kw_crl.strip().lower()
            view = view[
                view["loan_ac_no"].astype(str).str.lower().str.contains(k, na=False)
                | view["customer_name"].astype(str).str.lower().str.contains(k, na=False)
                | view["trx_id"].astype(str).str.lower().str.contains(k, na=False)
            ]

        view = view.sort_values(by=["trx_date", "col_id"], ascending=[False, False])

        tot_p = float(pd.to_numeric(view["cr_principal"], errors="coerce").fillna(0.0).sum()) if not view.empty else 0.0
        tot_i = float(pd.to_numeric(view["cr_interest"], errors="coerce").fillna(0.0).sum()) if not view.empty else 0.0
        tot_r = float(view["total_calc"].sum()) if not view.empty else 0.0

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Receipts Count", len(view))
        m2.metric("Principal Collected (MMK)", f"{tot_p:,.2f}")
        m3.metric("Interest Collected (MMK)", f"{tot_i:,.2f}")
        m4.metric("Total Received (MMK)", f"{tot_r:,.2f}")

        if view.empty:
            st.info("ရွေးချယ်ထားသော Filter အတွက် Collection Received စာရင်း မရှိပါ။")
        else:
            show_crl = view[[
                "col_id", "trx_date", "trx_id", "loan_ac_no", "customer_name",
                "loan_product", "channel", "installment_no",
                "cr_principal", "cr_interest", "total_calc",
                "status", "created_by", "approved_by",
            ]].rename(columns={
                "col_id": "Receipt ID",
                "trx_date": "Date",
                "trx_id": "Trx ID",
                "loan_ac_no": "Loan A/C",
                "customer_name": "Customer",
                "loan_product": "Product",
                "channel": "Channel",
                "installment_no": "Inst. No.",
                "cr_principal": "Principal (MMK)",
                "cr_interest": "Interest (MMK)",
                "total_calc": "Total Received (MMK)",
                "status": "Status",
                "created_by": "Maker",
                "approved_by": "Approved By",
            })
            show_crl_fmt = show_crl.copy()
            for c_amt in ["Principal (MMK)", "Interest (MMK)", "Total Received (MMK)"]:
                show_crl_fmt[c_amt] = show_crl_fmt[c_amt].apply(lambda x: f"{float(x or 0.0):,.2f}")
            st.dataframe(show_crl_fmt, use_container_width=True, hide_index=True)

            st.download_button(
                "📥 Download Collection Received CSV",
                show_crl.to_csv(index=False).encode("utf-8-sig"),
                f"collection_received_{datetime.today().strftime('%Y-%m-%d')}.csv",
                "text/csv",
            )

            with st.expander("📊 Channel-wise Summary (ဘဏ်/ငွေလက်ခံစာရင်းအလိုက် စုစုပေါင်း)", expanded=False):
                ch_sum = (
                    view.groupby("channel", as_index=False)
                    .agg(
                        Count=("col_id", "count"),
                        Principal=("cr_principal", "sum"),
                        Interest=("cr_interest", "sum"),
                        Total=("total_calc", "sum"),
                    )
                    .sort_values(by="Total", ascending=False)
                )
                for col_n in ["Principal", "Interest", "Total"]:
                    ch_sum[col_n] = ch_sum[col_n].apply(lambda x: f"{float(x or 0.0):,.2f}")
                st.dataframe(ch_sum, use_container_width=True, hide_index=True)

            app_view = view[view["status"] == "Approved"]
            if not app_view.empty:
                st.divider()
                st.markdown("#### 🧾 E-Slip Preview / Print")
                emap = {
                    f"TMF-REC-{int(r['col_id']):06d} | {r['trx_date']} | {r['loan_ac_no']} - {r['customer_name']} | {float(r['total_calc']):,.2f} MMK": r
                    for _, r in app_view.iterrows()
                }
                sel_es = emap[st.selectbox("E-Slip ထုတ်လိုသည့် Approved Receipt ရွေးပါ", list(emap.keys()), key="crl_eslip_sel")]
                render_collection_eslip(sel_es)

# ---------------------------------------------------------
# PAGE: Loan Diary & Alerts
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
            as_of_dt = st.date_input("As of Date", value=datetime.today(), key="diary_asof", format="DD/MM/YYYY")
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
                d_due = st.date_input("သက်တမ်းကုန်ရက် / ပေးသွင်းရမည့်ရက် *", value=datetime.today(), format="DD/MM/YYYY")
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
                    conn = sqlite3.connect(DB_PATH)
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
                            r_new_due = st.date_input("သက်တမ်းကုန်ရက်အသစ် *", value=old_due + relativedelta(years=1), format="DD/MM/YYYY")
                            r_new_rem = st.text_input("Remark", value=f"Renewed from #{did}")

                        if st.form_submit_button("🔄 Confirm Renewal (အဟောင်းပိတ်ပြီး အသစ်သိမ်းမည်)", type="primary"):
                            now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                            conn = sqlite3.connect(DB_PATH)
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
                        conn = sqlite3.connect(DB_PATH)
                        conn.execute("UPDATE loan_diary SET status='Done / Renewed' WHERE diary_id=?", (did,))
                        conn.commit()
                        conn.close()
                        log_audit(CURRENT_USER, CURRENT_ROLE, "COMPLETE_DIARY", "Diary", str(did), f"Marked Done/Renewed: {sel_dr['item_title']}")
                        st.rerun()
                with b2:
                    if st.button("🗑️ Delete Diary Item", use_container_width=True):
                        conn = sqlite3.connect(DB_PATH)
                        conn.execute("DELETE FROM loan_diary WHERE diary_id=?", (did,))
                        conn.commit()
                        conn.close()
                        log_audit(CURRENT_USER, CURRENT_ROLE, "DELETE_DIARY", "Diary", str(did), f"Deleted: {sel_dr['item_title']}")
                        st.rerun()


# ---------------------------------------------------------
# PAGE: Loan Classification / Aging Report
# ---------------------------------------------------------
elif menu == "📊 Loan Classification / Aging":
    st.title("Loan Classification / Aging & NPL Report")
    c1, c2, c3 = st.columns(3)
    with c1:
        aging_dt = st.date_input("As of Date (Reporting Date)", value=datetime.today(), key="age_asof", format="DD/MM/YYYY")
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
# PAGE: CBM Reports
# ---------------------------------------------------------
elif menu == "🏛️ Sector-wise Loan Portfolio":
    st.title("Sector-wise Loan Portfolio (လုပ်ငန်းကဏ္ဍအလိုက် ချေးငွေထုတ်ချေးမှု)")
    c1, c2 = st.columns(2)
    with c1:
        p1_dt = st.date_input("As of Date", value=datetime.today(), key="p1_asof", format="DD/MM/YYYY")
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
        p2_dt = st.date_input("As of Date", value=datetime.today(), key="p2_asof", format="DD/MM/YYYY")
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
        p3_dt = st.date_input("As of Date", value=datetime.today(), key="p3_asof", format="DD/MM/YYYY")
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
            app_from = st.date_input("From Date (Application)", value=None, key="app_list_from", format="DD/MM/YYYY")
        with d2:
            app_to = st.date_input("To Date (Application)", value=None, key="app_list_to", format="DD/MM/YYYY")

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
            from_dt = st.date_input("From Date (Disbursement)", value=None, key="lal_from", format="DD/MM/YYYY")
        with d2:
            to_dt = st.date_input("To Date (Disbursement)", value=None, key="lal_to", format="DD/MM/YYYY")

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
# PAGE: EOD & IIS GL Ledger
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
            eod_date = st.date_input("EOD Processing Date *", value=datetime.today(), key="eod_run_dt", format="DD/MM/YYYY")
        with c2:
            pen_rate = st.number_input("Overdue Penalty Rate (% p.a.)", min_value=0.0, value=3.5, step=0.1, key="eod_pen_rate")

        if st.button("▶️ Run EOD Accrual, Penalty & NPL/IIS Check", type="primary", use_container_width=True, disabled=IS_AUDITOR or (not CAN_FIN_APPROVE)):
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
    conn = sqlite3.connect(DB_PATH)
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
                conn = sqlite3.connect(DB_PATH)
                conn.execute("UPDATE users SET password_hash=? WHERE username=?", (hash_password(new_pw1), CURRENT_USER))
                conn.commit()
                conn.close()
                log_audit(CURRENT_USER, CURRENT_ROLE, "CHANGE_PASSWORD", "User", CURRENT_USER, "User changed own password")
                st.success("Password အောင်မြင်စွာ ပြောင်းလဲပြီးပါပြီ။")


# ---------------------------------------------------------
# FINANCE PAGES: COA CRUD + JV (Manual & CSV) + 6 Excel-Style Reports
# ---------------------------------------------------------
elif menu == "🏦 COA Management":
    st.title("🏦 Chart of Accounts (COA) Management")
    st.caption("စာရင်းခေါင်းစဉ်အသစ်များ ထပ်တိုးခြင်း၊ ပြင်ဆင်ခြင်း၊ ပိတ်/ဖွင့်ခြင်းနှင့် CSV Bulk Import ပြုလုပ်နိုင်ပါသည်။")

    tab_coa_list, tab_coa_add, tab_coa_imp = st.tabs([
        "📋 COA Master & Edit",
        "➕ Add New Account",
        "📥 Import COA (CSV / XLSX)",
    ])

    with tab_coa_list:
        df_coa = load_coa_df(active_only=False)
        if df_coa.empty:
            st.info("COA စာရင်း မရှိသေးပါ။")
        else:
            f1, f2 = st.columns([1, 2])
            with f1:
                stmt_f = st.selectbox("Statement Filter", ["All", "BS", "PL"], key="coa_stmt_f")
            with f2:
                kw_coa = st.text_input("ရှာဖွေရန် (Code / Group / Detail)", key="coa_kw")

            view_coa = df_coa.sort_values(by=["coa_id"], ascending=[True]).copy()
            view_coa.insert(0, "NO.", range(1, len(view_coa) + 1))
            if stmt_f != "All":
                view_coa = view_coa[view_coa["statement"] == stmt_f]
            if kw_coa.strip():
                k = kw_coa.strip().lower()
                view_coa = view_coa[
                    view_coa["code"].astype(str).str.lower().str.contains(k, na=False)
                    | view_coa["ac_group"].astype(str).str.lower().str.contains(k, na=False)
                    | view_coa["ac_detail"].astype(str).str.lower().str.contains(k, na=False)
                ]
            view_coa["NO."] = range(1, len(view_coa) + 1)
            coa_cols = [c for c in ["NO.", "ac_group", "code", "ac_detail", "ac_type", "statement", "normal_side", "opening_balance", "is_active"] if c in view_coa.columns]
            st.dataframe(view_coa[coa_cols], use_container_width=True, hide_index=True)
            st.download_button(
                "📥 Download COA CSV",
                view_coa.to_csv(index=False).encode("utf-8-sig"),
                "tmf_coa_master.csv",
                "text/csv",
            )

            st.divider()
            coa_map = {f"{r['code']} - {r['ac_detail']} ({r['statement']}/{r['normal_side']})": r for _, r in df_coa.iterrows()}
            sel_coa = coa_map[st.selectbox("ပြင်ဆင်/ပိတ် လိုသည့် Account ရွေးပါ", list(coa_map.keys()), key="coa_edit_sel")]
            cid_coa = int(sel_coa["coa_id"])

            grp_opts = sorted({str(x).strip() for x in df_coa["ac_group"].dropna() if str(x).strip()})
            type_opts = sorted({str(x).strip() for x in df_coa["ac_type"].dropna() if str(x).strip()})
            cur_grp = str(sel_coa["ac_group"]).strip()
            cur_typ = str(sel_coa["ac_type"]).strip()
            grp_choices = grp_opts + ["➕ Custom Group..."]
            type_choices = type_opts + ["➕ Custom Type..."]

            with st.container(border=True):
                c1, c2, c3 = st.columns(3)
                with c1:
                    g_idx = grp_choices.index(cur_grp) if cur_grp in grp_choices else len(grp_choices) - 1
                    g_sel = st.selectbox("A/C Group *", grp_choices, index=g_idx, key=f"coagsel_{cid_coa}")
                    e_grp = st.text_input("New A/C Group", value=cur_grp, key=f"coag_{cid_coa}") if g_sel == "➕ Custom Group..." else g_sel
                    e_code = st.text_input("Code *", value=str(sel_coa["code"]), key=f"coac_{cid_coa}")
                with c2:
                    t_idx = type_choices.index(cur_typ) if cur_typ in type_choices else len(type_choices) - 1
                    t_sel = st.selectbox("Type *", type_choices, index=t_idx, key=f"coatsel_{cid_coa}")
                    e_type = st.text_input("New Type", value=cur_typ, key=f"coat_{cid_coa}") if t_sel == "➕ Custom Type..." else t_sel
                    e_stmt = st.selectbox("BS / PL *", ["BS", "PL"], index=0 if sel_coa["statement"] == "BS" else 1, key=f"coas_{cid_coa}")
                with c3:
                    e_ns = st.selectbox("Normal Side *", ["Dr", "Cr"], index=0 if sel_coa["normal_side"] == "Dr" else 1, key=f"coan_{cid_coa}")
                    e_det = st.text_input("A/C Detail *", value=str(sel_coa["ac_detail"]), key=f"coad_{cid_coa}")

                e_ob = st.number_input(
                    "Opening Balance (MMK)",
                    value=float(sel_coa.get("opening_balance") or 0.0),
                    step=1000.0,
                    format="%.2f",
                    key=f"coaob_{cid_coa}",
                )

                b1, b2 = st.columns(2)
                with b1:
                    if st.button("💾 Save COA Changes", type="primary", use_container_width=True, key=f"coa_save_{cid_coa}", disabled=IS_AUDITOR or (not CAN_FIN_ENTRY)):
                        conn = sqlite3.connect(DB_PATH, timeout=30.0)
                        conn.execute(
                            """
                            UPDATE coa_master
                            SET ac_group=?, code=?, ac_type=?, statement=?, normal_side=?, ac_detail=?, opening_balance=?
                            WHERE coa_id=?
                            """,
                            (str(e_grp).strip(), e_code.strip(), str(e_type).strip(), e_stmt, e_ns, e_det.strip(), round(float(e_ob), 2), cid_coa),
                        )
                        conn.commit()
                        conn.close()
                        log_audit(CURRENT_USER, CURRENT_ROLE, "UPDATE_COA", "COA", e_code.strip(), f"{e_det.strip()} ({e_stmt}/{e_ns}) | OB={e_ob:,.2f}")
                        st.success(f"COA `{e_code.strip()}` ပြင်ဆင်ပြီးပါပြီ။")
                        st.rerun()
                with b2:
                    cur_act = int(sel_coa["is_active"])
                    if st.button("Deactivate (ပိတ်မည်)" if cur_act == 1 else "Activate (ပြန်ဖွင့်မည်)", use_container_width=True, key=f"coa_tog_{cid_coa}", disabled=IS_AUDITOR or (not CAN_FIN_APPROVE)):
                        conn = sqlite3.connect(DB_PATH, timeout=30.0)
                        conn.execute("UPDATE coa_master SET is_active=? WHERE coa_id=?", (0 if cur_act == 1 else 1, cid_coa))
                        conn.commit()
                        conn.close()
                        log_audit(CURRENT_USER, CURRENT_ROLE, "TOGGLE_COA", "COA", str(sel_coa["code"]), f"is_active={0 if cur_act == 1 else 1}")
                        st.rerun()

                with st.expander("🗑️ Delete Account Code (လုံးဝမှားသွားပြီး အသုံးမပြုရသေးပါက)", expanded=False):
                    del_code_str = str(sel_coa["code"]).strip()
                    del_confirm = st.checkbox(f"`{del_code_str} - {sel_coa['ac_detail']}` ကို အပြီးဖျက်ရန် အတည်ပြုပါ", key=f"coa_del_chk_{cid_coa}")
                    del_reason = st.text_input("ဖျက်ရသည့် အကြောင်းအရင်း (Delete Reason)", key=f"coa_del_rsn_{cid_coa}")
                    if st.button("🗑️ Delete COA Permanently", key=f"coa_del_btn_{cid_coa}", disabled=(not del_confirm) or IS_AUDITOR or (not CAN_FIN_APPROVE)):
                        conn = sqlite3.connect(DB_PATH, timeout=30.0)
                        cur = conn.cursor()
                        used_gl = cur.execute(
                            "SELECT COUNT(*) FROM gl_journal_entries WHERE dr_account LIKE ? OR cr_account LIKE ? OR loan_id=?",
                            (f"{del_code_str} %", f"{del_code_str} %", del_code_str),
                        ).fetchone()[0]
                        used_jv = cur.execute(
                            "SELECT COUNT(*) FROM jv_upload_entries WHERE account_code=?",
                            (del_code_str,),
                        ).fetchone()[0]
                        if used_gl > 0 or used_jv > 0:
                            conn.close()
                            st.error(
                                f"ဖျက်လို့ မရပါ။ `{del_code_str}` ကို GL ({used_gl} ကြောင်း) / JV ({used_jv} ကြောင်း) ထဲမှာ "
                                f"အသုံးပြုပြီးသား ဖြစ်နေပါသည်။ အပေါ်က **Deactivate (ပိတ်မည်)** ကိုသာ သုံးပါ။"
                            )
                        else:
                            cur.execute("DELETE FROM coa_master WHERE coa_id=?", (cid_coa,))
                            conn.commit()
                            conn.close()
                            log_audit(CURRENT_USER, CURRENT_ROLE, "DELETE_COA", "COA", del_code_str, f"Deleted unused COA | Reason: {del_reason.strip()}")
                            st.success(f"`{del_code_str}` ကို အပြီးဖျက်ပြီးပါပြီ။")
                            st.rerun()

    with tab_coa_add:
        df_coa_add = load_coa_df(active_only=False)
        grp_opts_add = sorted({str(x).strip() for x in df_coa_add["ac_group"].dropna() if str(x).strip()}) if not df_coa_add.empty else []
        type_opts_add = sorted({str(x).strip() for x in df_coa_add["ac_type"].dropna() if str(x).strip()}) if not df_coa_add.empty else []

        g_col, t_col = st.columns(2)
        with g_col:
            grp_sel_add = st.selectbox("Existing A/C Group (ရွေးရန်)", ["➕ Custom Group..."] + grp_opts_add, index=1 if grp_opts_add else 0, key="coa_add_grp_sel")
        with t_col:
            type_sel_add = st.selectbox("Existing Type (ရွေးရန်)", ["➕ Custom Type..."] + type_opts_add, index=1 if type_opts_add else 0, key="coa_add_type_sel")

        s_col, ns_col = st.columns(2)
        with s_col:
            n_stmt = st.selectbox("Statement (BS / PL) *", ["BS", "PL"], key="coa_add_stmt")
        with ns_col:
            n_ns = st.selectbox("Normal Side (Dr / Cr) *", ["Dr", "Cr"], key="coa_add_ns")

        suggested_code = suggest_next_coa_code(
            "" if grp_sel_add == "➕ Custom Group..." else grp_sel_add,
            statement=n_stmt,
            normal_side=n_ns,
        )

        with st.form("coa_add_form", clear_on_submit=True):
            c1, c2 = st.columns(2)
            with c1:
                n_grp = st.text_input("A/C Group *", placeholder="ဥပမာ - Cash at Bank") if grp_sel_add == "➕ Custom Group..." else grp_sel_add
                n_code = st.text_input("Account Code (Auto-suggested — ပြင်လို့ရသည်) *", value=suggested_code)
            with c2:
                n_type = st.text_input("Type *", placeholder="ဥပမာ - Current Assets / Income") if type_sel_add == "➕ Custom Type..." else type_sel_add
                n_det = st.text_input("A/C Detail *", placeholder="ဥပမာ - KBZ Bank - 123456")
            n_ob = st.number_input("Opening Balance (MMK)", value=0.0, step=1000.0, format="%.2f")
            if st.form_submit_button("➕ Add Account", type="primary", disabled=IS_AUDITOR or (not CAN_FIN_ENTRY)):
                if not str(n_grp).strip() or not n_code.strip() or not n_det.strip():
                    st.warning("Group, Code နဲ့ Detail ကို မဖြစ်မနေ ဖြည့်ပါ။")
                else:
                    try:
                        conn = sqlite3.connect(DB_PATH, timeout=30.0)
                        conn.execute(
                            """
                            INSERT INTO coa_master (ac_group, code, ac_type, statement, normal_side, ac_detail, opening_balance, is_active, created_by, created_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                            """,
                            (str(n_grp).strip(), n_code.strip(), str(n_type).strip() or n_stmt, n_stmt, n_ns, n_det.strip(), round(float(n_ob), 2), CURRENT_USER, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                        )
                        conn.commit()
                        conn.close()
                        log_audit(CURRENT_USER, CURRENT_ROLE, "CREATE_COA", "COA", n_code.strip(), f"{n_det.strip()} ({n_stmt}/{n_ns}) | OB={n_ob:,.2f}")
                        st.success(f"COA `{n_code.strip()}` - {n_det.strip()} ကို ထည့်ပြီးပါပြီ။")
                        st.rerun()
                    except sqlite3.IntegrityError:
                        st.error("ဤ Account Code ရှိပြီးသား ဖြစ်နေပါသည်။")

    with tab_coa_imp:
        tmpl_coa = pd.DataFrame([
            {"code": "1440151", "opening_balance": 50000000.0, "normal_side": "Dr", "ac_group": "Cash at Bank", "ac_type": "Current Assets", "statement": "BS", "ac_detail": "AYA YGN TMF (SS) - 40036198038"},
            {"code": "20101001", "opening_balance": 50000000.0, "normal_side": "Cr", "ac_group": "Capital", "ac_type": "Equity", "statement": "BS", "ac_detail": "Advance Capital"},
        ])
        st.download_button("📄 Download COA Template CSV", tmpl_coa.to_csv(index=False).encode("utf-8-sig"), "coa_opening_balance_template.csv", "text/csv")
        up_ob_csv = st.file_uploader("Upload CSV (code, opening_balance)", type=["csv"], key="coa_ob_csv_uploader")
        if up_ob_csv is not None:
            df_up = pd.read_csv(up_ob_csv, dtype={"code": str})
            df_up.columns = [c.strip().lower() for c in df_up.columns]
            st.dataframe(df_up.head(30), use_container_width=True, hide_index=True)
            if st.button("✅ Apply CSV Opening Balance", type="primary", key="apply_coa_ob_csv_btn", disabled=IS_AUDITOR or (not CAN_FIN_ENTRY)):
                conn = sqlite3.connect(DB_PATH, timeout=30.0)
                cur = conn.cursor()
                updated_cnt = 0
                for _, r in df_up.iterrows():
                    code = str(r.get("code") or "").strip()
                    if not code:
                        continue
                    ob_val = round(float(pd.to_numeric(r.get("opening_balance"), errors="coerce") or 0.0), 2)
                    if cur.execute("SELECT 1 FROM coa_master WHERE code=?", (code,)).fetchone():
                        cur.execute("UPDATE coa_master SET opening_balance=? WHERE code=?", (ob_val, code))
                        updated_cnt += 1
                conn.commit()
                conn.close()
                st.success(f"Updated {updated_cnt} account(s).")
                st.rerun()


elif menu == "📤 JV CSV Upload":
    if IS_AUDITOR:
        st.info("🔍 Read-Only Auditor: JV ကြည့်ရှုရန်သာ ခွင့်ပြုပါသည် (Entry / Upload / Delete ပိတ်ထားပါသည်)။")
        st.stop()
    st.title("📤 JV Entry & Edit/Delete")
    st.caption("Multi-Line Voucher Entry (1-to-1, 1-to-Many, Many-to-1, Many-to-Many)၊ A/C Code/Name နှစ်မျိုးလုံးဖြင့် CSV/Excel Upload နှင့် Error အသေးစိတ် စစ်ဆေးခြင်း။")

    tab_multi, tab_quick, tab_csv, tab_manage_jv = st.tabs([
        "🧾 Multi-Line Voucher Entry (1-M / M-1 / M-M)",
        "⚡ Quick Single-Line Entry (Dr → Cr)",
        "📥 CSV / Excel Upload (Code or Name)",
        "✏️ Edit / Delete Entries",
    ])

    df_coa_chk = load_coa_df(active_only=True)
    coa_lookup = {str(r["code"]).strip(): str(r["ac_detail"]).strip() for _, r in df_coa_chk.iterrows()}
    coa_choices = [f"{code} - {detail}" for code, detail in coa_lookup.items()]

    name_to_codes = {}
    for _, cr in df_coa_chk.iterrows():
        c_str = str(cr["code"]).strip()
        n_key = str(cr["ac_detail"]).strip().lower()
        name_to_codes.setdefault(n_key, []).append(c_str)

    def _resolve_jv_account(row_obj):
        raw_code = str(row_obj.get("account_code") or "").strip() if "account_code" in row_obj.index and pd.notna(row_obj.get("account_code")) else ""
        if raw_code in coa_lookup:
            return raw_code, coa_lookup[raw_code], ""
        raw_name = ""
        for col_k in ("account_name", "a/c name", "ac_name", "account", "ac_detail"):
            if col_k in row_obj.index and pd.notna(row_obj.get(col_k)) and str(row_obj.get(col_k)).strip():
                raw_name = str(row_obj.get(col_k)).strip()
                break
        if not raw_name and raw_code:
            raw_name = raw_code
        if not raw_name:
            return "", "", "Account Code / A/C Name အလွတ်ဖြစ်နေပါသည်"
        n_key = raw_name.lower()
        if n_key in name_to_codes:
            matches = name_to_codes[n_key]
            if len(matches) == 1:
                return matches[0], coa_lookup[matches[0]], ""
            return "", "", f"A/C Name '{raw_name}' သည် Code ({', '.join(matches)}) များစွာနှင့် တူနေပါသည်"
        # Substring fallback if unique
        sub_matches = [c for c, nm in coa_lookup.items() if n_key in nm.lower()]
        if len(sub_matches) == 1:
            return sub_matches[0], coa_lookup[sub_matches[0]], ""
        return "", "", f"COA ထဲတွင် မရှိသော Account: '{raw_code or raw_name}'"

    dr_cat_opts = [
        "All",
        "Expenses",
        "Asset / Receivable",
        "Fixed Assets",
        "Cash & Bank",
        "Liability / Equity",
        "Income",
    ]
    cr_cat_opts = [
        "Cash & Bank (Default)",
        "All",
        "Liability / Equity",
        "Income",
        "Asset / Receivable",
        "Expenses",
    ]

    def _filter_coa_short(df_c, cat_sel, is_cr=False):
        if df_c.empty:
            return []
        if cat_sel == "All":
            sub = df_c
        elif is_cr and cat_sel == "Cash & Bank (Default)":
            sub = df_c[df_c["ac_group"].isin(["Cash In Hand", "Cash at Bank"])]
        elif cat_sel == "Expenses":
            sub = df_c[(df_c["statement"] == "PL") & (df_c["normal_side"] == "Dr")]
        elif cat_sel == "Income":
            sub = df_c[(df_c["statement"] == "PL") & (df_c["normal_side"] == "Cr")]
        elif cat_sel == "Asset / Receivable":
            sub = df_c[df_c["ac_group"].astype(str).str.contains("Receivable|Asset|Prepaid|Advance", case=False, na=False)]
        elif cat_sel == "Fixed Assets":
            sub = df_c[df_c["ac_group"].astype(str).str.contains("Fixed Assets|Depreciation", case=False, na=False)]
        elif cat_sel == "Cash & Bank":
            sub = df_c[df_c["ac_group"].isin(["Cash In Hand", "Cash at Bank"])]
        elif cat_sel == "Liability / Equity":
            sub = df_c[df_c["ac_type"].astype(str).str.contains("Liabilities|Equity|Payable", case=False, na=False)]
        else:
            sub = df_c
        opts = [f"{str(r['code']).strip()} - {str(r['ac_detail']).strip()}" for _, r in sub.iterrows()]
        return opts if opts else coa_choices

    # ---- TAB 1: Multi-Line Voucher Entry (1-to-1, 1-to-Many, Many-to-1, Many-to-Many) ----
    with tab_multi:
        st.markdown("##### Voucher တစ်ခုတည်းတွင် Debit / Credit အကြောင်းအရေအတွက် စိတ်ကြိုက် ထည့်သွင်းနိုင်ပါသည်")
        mc1, mc2, mc3 = st.columns([1, 1, 2])
        with mc1:
            m_date = st.date_input("Voucher Date *", value=datetime.today(), key="mjv_date", format="DD/MM/YYYY")
        with mc2:
            m_vno = st.text_input("Txn No. (Auto)", value=generate_next_txn_no(m_date.strftime("%Y-%m-%d")), disabled=True, key="mjv_vno")
        with mc3:
            m_narr = st.text_input("Voucher Narration *", placeholder="ဥပမာ - လစာနှင့် ရုံးအသုံးစရိတ်များ ပေးချေခြင်း", key="mjv_narr")

        if "mjv_lines" not in st.session_state:
            st.session_state["mjv_lines"] = [
                {"side": "Dr", "account": coa_choices[0] if coa_choices else "", "amount": 0.0, "line_narr": ""},
                {"side": "Cr", "account": coa_choices[0] if coa_choices else "", "amount": 0.0, "line_narr": ""},
            ]

        ab1, ab2, ab3, _ = st.columns([1, 1, 1, 3])
        with ab1:
            if st.button("➕ Add Dr Line", key="mjv_add_dr", use_container_width=True):
                st.session_state["mjv_lines"].append({"side": "Dr", "account": coa_choices[0] if coa_choices else "", "amount": 0.0, "line_narr": ""})
                st.rerun()
        with ab2:
            if st.button("➕ Add Cr Line", key="mjv_add_cr", use_container_width=True):
                st.session_state["mjv_lines"].append({"side": "Cr", "account": coa_choices[0] if coa_choices else "", "amount": 0.0, "line_narr": ""})
                st.rerun()
        with ab3:
            if st.button("🔄 Reset Lines", key="mjv_reset", use_container_width=True):
                st.session_state["mjv_lines"] = [
                    {"side": "Dr", "account": coa_choices[0] if coa_choices else "", "amount": 0.0, "line_narr": ""},
                    {"side": "Cr", "account": coa_choices[0] if coa_choices else "", "amount": 0.0, "line_narr": ""},
                ]
                st.rerun()

        del_idx = None
        tot_m_dr = 0.0
        tot_m_cr = 0.0
        for idx_l, ln in enumerate(st.session_state["mjv_lines"]):
            lc1, lc2, lc3, lc4, lc5 = st.columns([0.8, 3.0, 1.4, 2.0, 0.5])
            with lc1:
                ln["side"] = st.selectbox(
                    "Side", ["Dr", "Cr"],
                    index=0 if ln.get("side", "Dr") == "Dr" else 1,
                    key=f"mjv_side_{idx_l}",
                    label_visibility="collapsed",
                )
            with lc2:
                cur_acc = ln.get("account", "")
                a_idx = coa_choices.index(cur_acc) if cur_acc in coa_choices else 0
                ln["account"] = st.selectbox(
                    "Account", coa_choices, index=a_idx,
                    key=f"mjv_acc_{idx_l}",
                    label_visibility="collapsed",
                )
            with lc3:
                ln["amount"] = st.number_input(
                    "Amount", min_value=0.0, value=float(ln.get("amount") or 0.0),
                    step=1000.0, format="%.2f",
                    key=f"mjv_amt_{idx_l}",
                    label_visibility="collapsed",
                )
            with lc4:
                ln["line_narr"] = st.text_input(
                    "Line Note", value=str(ln.get("line_narr") or ""),
                    placeholder="Line note (optional)",
                    key=f"mjv_ln_{idx_l}",
                    label_visibility="collapsed",
                )
            with lc5:
                if len(st.session_state["mjv_lines"]) > 2:
                    if st.button("✖", key=f"mjv_del_{idx_l}"):
                        del_idx = idx_l
            if ln["side"] == "Dr":
                tot_m_dr += float(ln["amount"] or 0.0)
            else:
                tot_m_cr += float(ln["amount"] or 0.0)

        if del_idx is not None:
            st.session_state["mjv_lines"].pop(del_idx)
            st.rerun()

        diff_m = round(tot_m_dr - tot_m_cr, 2)
        km1, km2, km3 = st.columns(3)
        km1.metric("Total Dr (MMK)", f"{tot_m_dr:,.2f}")
        km2.metric("Total Cr (MMK)", f"{tot_m_cr:,.2f}")
        km3.metric("Difference (Dr - Cr)", f"{diff_m:,.2f}")

        is_m_ready = (tot_m_dr > 0) and (abs(diff_m) < 0.01) and bool(m_narr.strip())
        if st.button("💾 Submit Multi-Line Voucher (Pending)", type="primary", disabled=not is_m_ready, key="mjv_save_btn"):
            batch_id = f"MJV-{datetime.now().strftime('%Y%m%d%H%M%S')}"
            now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            rows_to_ins = []
            for ln in st.session_state["mjv_lines"]:
                amt_v = round(float(ln["amount"] or 0.0), 2)
                if amt_v <= 0:
                    continue
                acc_code, acc_name = ln["account"].split(" - ", 1)
                dr_v = amt_v if ln["side"] == "Dr" else 0.0
                cr_v = amt_v if ln["side"] == "Cr" else 0.0
                note_v = ln["line_narr"].strip() or m_narr.strip()
                rows_to_ins.append((
                    batch_id, m_vno.strip(), m_date.strftime("%Y-%m-%d"),
                    acc_code.strip(), acc_name.strip(), dr_v, cr_v, note_v,
                    "Pending", CURRENT_USER, now_s,
                ))
            conn = sqlite3.connect(DB_PATH, timeout=30.0)
            cur = conn.cursor()
            cur.executemany(
                """
                INSERT INTO jv_upload_entries (
                    batch_id, voucher_no, jv_date, account_code, account_name,
                    dr_amount, cr_amount, narration, status, uploaded_by, uploaded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows_to_ins,
            )
            conn.commit()
            conn.close()
            log_audit(CURRENT_USER, CURRENT_ROLE, "CREATE_MULTI_JV", "JV", batch_id, f"{m_vno.strip()} Lines={len(rows_to_ins)} Dr={tot_m_dr:,.2f} Cr={tot_m_cr:,.2f}")
            st.success(f"Multi-Line Voucher (`{batch_id}`) — {len(rows_to_ins)} lines ကို Pending အဖြစ် သိမ်းပြီးပါပြီ။")
            st.session_state["mjv_lines"] = [
                {"side": "Dr", "account": coa_choices[0] if coa_choices else "", "amount": 0.0, "line_narr": ""},
                {"side": "Cr", "account": coa_choices[0] if coa_choices else "", "amount": 0.0, "line_narr": ""},
            ]
            st.rerun()

    # ---- TAB 2: Quick Single-Line Entry ----
    with tab_quick:
        st.markdown("##### ဥပမာ — စာအုပ် ၁ အုပ်ဝယ် ၁,၀၀၀ ⇒ Dr: Expense (သက်ဆိုင်ရာခေါင်းစဉ်) / Cr: Cash or Bank")

        q1, q2, q3 = st.columns(3)
        with q1:
            q_date = st.date_input("Date *", value=datetime.today(), key="qjv_date", format="DD/MM/YYYY")
        with q2:
            auto_txn_no = generate_next_txn_no(q_date.strftime("%Y-%m-%d"))
            q_vno = st.text_input("Txn No. (Auto)", value=auto_txn_no, disabled=True, key="qjv_vno")
        with q3:
            q_amt = st.number_input("Amount (MMK) *", min_value=0.0, value=0.0, step=1000.0, format="%.2f", key="qjv_amt")

        fc_dr, fc_cr = st.columns(2)
        with fc_dr:
            q_dr_cat = st.selectbox("Dr Category (Expenses / Asset / Receivable)", dr_cat_opts, index=0, key="qjv_dr_cat")
        with fc_cr:
            q_cr_cat = st.selectbox("Cr Category (Cash & Bank / Liability / Income)", cr_cat_opts, index=0, key="qjv_cr_cat")

        dr_filtered = _filter_coa_short(df_coa_chk, q_dr_cat, is_cr=False)
        cr_filtered = _filter_coa_short(df_coa_chk, q_cr_cat, is_cr=True)

        q4, q5 = st.columns(2)
        with q4:
            q_dr_acc = st.selectbox(f"Dr Account ({len(dr_filtered)} items) *", dr_filtered, key="qjv_dr")
        with q5:
            q_cr_acc = st.selectbox(f"Cr Account ({len(cr_filtered)} items) *", cr_filtered, key="qjv_cr")

        q_narr = st.text_input("Particular / Narration *", placeholder="ဥပမာ - စာအုပ် ၁ အုပ် ဝယ်ယူခြင်း", key="qjv_narr")
        if st.button("💾 Save Single-Line Entry (Pending)", type="primary", key="qjv_save_btn"):
            if q_amt <= 0 or not q_narr.strip():
                st.warning("Amount နဲ့ Narration ကို မဖြစ်မနေ ဖြည့်ပါ။")
            else:
                batch_id = f"QJV-{datetime.now().strftime('%Y%m%d%H%M%S')}"
                dr_code, dr_name = q_dr_acc.split(" - ", 1)
                cr_code, cr_name = q_cr_acc.split(" - ", 1)
                now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                conn = sqlite3.connect(DB_PATH, timeout=30.0)
                cur = conn.cursor()
                cur.executemany(
                    """
                    INSERT INTO jv_upload_entries (
                        batch_id, voucher_no, jv_date, account_code, account_name,
                        dr_amount, cr_amount, narration, status, uploaded_by, uploaded_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Pending', ?, ?)
                    """,
                    [
                        (batch_id, q_vno.strip(), q_date.strftime("%Y-%m-%d"), dr_code.strip(), dr_name.strip(), float(q_amt), 0.0, q_narr.strip(), CURRENT_USER, now_s),
                        (batch_id, q_vno.strip(), q_date.strftime("%Y-%m-%d"), cr_code.strip(), cr_name.strip(), 0.0, float(q_amt), q_narr.strip(), CURRENT_USER, now_s),
                    ],
                )
                conn.commit()
                conn.close()
                log_audit(CURRENT_USER, CURRENT_ROLE, "CREATE_QUICK_JV", "JV", batch_id, f"{q_vno.strip()} Dr {dr_code} / Cr {cr_code} = {q_amt:,.2f}")
                st.success(f"Single-Line Entry (`{batch_id}`) ကို Pending အဖြစ် သိမ်းပြီးပါပြီ။")
                st.rerun()

    # ---- TAB 3: CSV / Excel Upload (Code or Name + Auto Voucher Zero-Balance + Row Error Report) ----
    with tab_csv:
        tmpl_jv = pd.DataFrame([
            {"jv_date": "05-04-26", "account_code": "70001001", "account_name": "Bank Interest Income", "dr_amount": 0.00, "cr_amount": 10762500.00, "narration": "Interest Capitalized"},
            {"jv_date": "05-04-26", "account_code": "1440155", "account_name": "AYA YGN TMF (SS) - 40037292728", "dr_amount": 10762500.00, "cr_amount": 0.00, "narration": "Interest Capitalized"},
        ])
        st.download_button("📄 Download JV Upload Template CSV", tmpl_jv.to_csv(index=False).encode("utf-8-sig"), "jv_upload_template.csv", "text/csv")

        csv_pair_mode = st.radio(
            "ဘောက်ချာခွဲနည်း (Voucher Grouping Mode)",
            [
                "Auto Voucher by Zero-Balance (Vr No မလို — Dr=Cr ညီတိုင်း ဘောက်ချာခွဲမည်)",
                "Date + Narration Grouping (ရက်စွဲနှင့် အကြောင်းအရာတူရာ တွဲမည်)",
                "Auto Pair (2 rows = 1 Txn — 1-to-1 သီးသန့်)",
                "Group by voucher_no / txn_group (CSV ထဲမှာ ပါလျှင်)",
            ],
            horizontal=False,
            key="jv_csv_pair_mode",
        )

        up_jv = st.file_uploader("Upload JV CSV or Excel (.xlsx)", type=["csv", "xlsx"], key="jv_upload_file")
        if up_jv is not None:
            df_jv = pd.read_csv(up_jv) if up_jv.name.lower().endswith(".csv") else pd.read_excel(up_jv)
            df_jv.columns = [str(c).strip().lower() for c in df_jv.columns]
            st.dataframe(df_jv, use_container_width=True, hide_index=True)

            has_acct_col = any(c in df_jv.columns for c in ("account_code", "account_name", "a/c name", "ac_name", "account", "ac_detail"))
            req_base = {"jv_date", "dr_amount", "cr_amount"}
            if not req_base.issubset(set(df_jv.columns)) or not has_acct_col:
                st.error("လိုအပ်သော columns: `jv_date`, `dr_amount`, `cr_amount` နှင့် `account_code` (သို့) `account_name` (`a/c name`) တစ်ခုခု ပါရပါမည်။")
            else:
                error_rows = []
                resolved_codes = []
                resolved_names = []
                parsed_dates = []
                dr_vals = []
                cr_vals = []

                df_jv_clean = df_jv.copy().reset_index(drop=True)
                for i, r in df_jv_clean.iterrows():
                    excel_row = i + 2  # Header = row 1
                    # Date check
                    dt_parsed = parse_date_safe(r.get("jv_date"))
                    if dt_parsed is None:
                        error_rows.append({"Row": excel_row, "Type": "Date Error", "Detail": f"Date ဖတ်မရပါ: '{r.get('jv_date')}'"})
                        parsed_dates.append("")
                    else:
                        parsed_dates.append(dt_parsed.strftime("%Y-%m-%d"))

                    # Account Code / Name resolve
                    code_v, name_v, err_a = _resolve_jv_account(r)
                    if err_a:
                        error_rows.append({"Row": excel_row, "Type": "Account Error", "Detail": err_a})
                    resolved_codes.append(code_v)
                    resolved_names.append(name_v)

                    # Amounts check
                    dv_raw = pd.to_numeric(r.get("dr_amount"), errors="coerce")
                    cv_raw = pd.to_numeric(r.get("cr_amount"), errors="coerce")
                    dv = 0.0 if pd.isna(dv_raw) else float(dv_raw)
                    cv = 0.0 if pd.isna(cv_raw) else float(cv_raw)
                    if dv < 0 or cv < 0:
                        error_rows.append({"Row": excel_row, "Type": "Amount Error", "Detail": f"အနုတ်ဂဏန်း မရပါ (Dr={dv}, Cr={cv})"})
                    if dv == 0 and cv == 0:
                        error_rows.append({"Row": excel_row, "Type": "Amount Error", "Detail": "Dr နှင့် Cr နှစ်ခုလုံး 0 ဖြစ်နေပါသည်"})
                    dr_vals.append(dv)
                    cr_vals.append(cv)

                df_jv_clean["_code"] = resolved_codes
                df_jv_clean["_name"] = resolved_names
                df_jv_clean["_date_iso"] = parsed_dates
                df_jv_clean["_dr"] = dr_vals
                df_jv_clean["_cr"] = cr_vals

                # Grouping logic
                if csv_pair_mode.startswith("Auto Voucher by Zero-Balance"):
                    grp_keys = []
                    grp_no = 1
                    running = 0.0
                    for i in range(len(df_jv_clean)):
                        grp_keys.append(f"AUTO_ZB_{grp_no}")
                        running = round(running + df_jv_clean.loc[i, "_dr"] - df_jv_clean.loc[i, "_cr"], 2)
                        if abs(running) < 0.01:
                            grp_no += 1
                            running = 0.0
                    df_jv_clean["_grp_key"] = grp_keys
                    if abs(running) >= 0.01:
                        error_rows.append({
                            "Row": len(df_jv_clean) + 1,
                            "Type": "Balance Error",
                            "Detail": f"နောက်ဆုံးအုပ်စု `AUTO_ZB_{grp_no}` တွင် Dr - Cr = {running:,.2f} မညီမျှပါ",
                        })
                elif csv_pair_mode.startswith("Date + Narration"):
                    narr_s = df_jv_clean["narration"].fillna("").astype(str).str.strip() if "narration" in df_jv_clean.columns else pd.Series([""] * len(df_jv_clean))
                    df_jv_clean["_grp_key"] = df_jv_clean["_date_iso"] + " | " + narr_s
                elif csv_pair_mode.startswith("Auto Pair"):
                    if len(df_jv_clean) % 2 != 0:
                        error_rows.append({"Row": "-", "Type": "Grouping Error", "Detail": "Auto Pair (2 rows) အတွက် row အရေအတွက် စုံဂဏန်း ဖြစ်ရပါမည်"})
                    df_jv_clean["_grp_key"] = [f"AUTO_PAIR_{(i // 2) + 1}" for i in range(len(df_jv_clean))]
                else:
                    grp_col = "voucher_no" if "voucher_no" in df_jv_clean.columns else ("txn_group" if "txn_group" in df_jv_clean.columns else None)
                    if grp_col:
                        df_jv_clean["_grp_key"] = df_jv_clean[grp_col].fillna("").astype(str).str.strip()
                    else:
                        df_jv_clean["_grp_key"] = "SINGLE_BATCH"

                # Group balance check
                for g_key, v_grp in df_jv_clean.groupby("_grp_key", sort=False):
                    d_sum = round(float(v_grp["_dr"].sum()), 2)
                    c_sum = round(float(v_grp["_cr"].sum()), 2)
                    if abs(d_sum - c_sum) > 0.01:
                        rows_list = ", ".join(str(idx + 2) for idx in v_grp.index.tolist())
                        error_rows.append({
                            "Row": rows_list,
                            "Type": "Balance Error",
                            "Detail": f"Voucher Group `{g_key}` မညီမျှပါ — Dr: {d_sum:,.2f} vs Cr: {c_sum:,.2f} (Diff: {d_sum - c_sum:,.2f})",
                        })

                if error_rows:
                    st.error(f"❌ စုစုပေါင်း Error **{len(error_rows)}** ခု တွေ့ရှိပါသည် — အောက်ပါ Error များကို ပြင်ပြီးမှ ပြန်တင်ပါ:")
                    st.dataframe(pd.DataFrame(error_rows), use_container_width=True, hide_index=True)
                else:
                    st.success(f"✅ Validation အောင်မြင်ပါသည် ({len(df_jv_clean)} rows | {df_jv_clean['_grp_key'].nunique()} voucher(s) | Dr = Cr ညီမျှပါသည်)။")
                    if st.button("📤 Submit JV Batch for Checker Approval", type="primary", key="jv_submit_btn"):
                        batch_id = f"JVB-{datetime.now().strftime('%Y%m%d%H%M%S')}"
                        now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        conn = sqlite3.connect(DB_PATH, timeout=30.0)
                        cur = conn.cursor()
                        txn_group_map = {}
                        seq_offsets = {}
                        for _, r in df_jv_clean.iterrows():
                            dt_str = str(r["_date_iso"])
                            g_key = str(r["_grp_key"]).strip()
                            if g_key not in txn_group_map:
                                dt_key = dt_str.replace("-", "")[:8]
                                cur_off = seq_offsets.get(dt_key, 0)
                                txn_group_map[g_key] = generate_next_txn_no(dt_str, offset=cur_off)
                                seq_offsets[dt_key] = cur_off + 1
                            v_no = txn_group_map[g_key]
                            narr = str(r.get("narration") or "").strip() if "narration" in r.index and pd.notna(r.get("narration")) else ""
                            cur.execute(
                                """
                                INSERT INTO jv_upload_entries (
                                    batch_id, voucher_no, jv_date, account_code, account_name,
                                    dr_amount, cr_amount, narration, status, uploaded_by, uploaded_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Pending', ?, ?)
                                """,
                                (batch_id, v_no, dt_str, r["_code"], r["_name"], float(r["_dr"]), float(r["_cr"]), narr, CURRENT_USER, now_s),
                            )
                        conn.commit()
                        conn.close()
                        log_audit(CURRENT_USER, CURRENT_ROLE, "UPLOAD_JV_BATCH", "JV", batch_id, f"Uploaded {len(df_jv_clean)} lines in {len(txn_group_map)} vouchers")
                        st.success(f"JV Batch `{batch_id}` ကို Checker Queue သို့ တင်ပြီးပါပြီ။")
                        st.rerun()

    # ---- TAB 4: Edit / Delete Existing Entries ----
    with tab_manage_jv:
        df_jv_all = load_jv_uploads_df()
        if df_jv_all.empty:
            st.info("သွင်းပြီးသား JV Entry မရှိသေးပါ။")
        else:
            pending_jvs = df_jv_all[df_jv_all["status"] == "Pending"]
            if not pending_jvs.empty:
                st.markdown("##### 🗑️ Delete Pending Batch (Approve မလုပ်ရသေးသော)")
                b_opts = pending_jvs["batch_id"].unique().tolist()
                sel_b = st.selectbox("ဖျက်လိုသည့် Pending Batch ရွေးပါ", b_opts, key="jv_del_batch_sel")
                if st.button(f"🗑️ Delete Pending Batch `{sel_b}`", key="jv_del_batch_btn"):
                    conn = sqlite3.connect(DB_PATH, timeout=30.0)
                    conn.execute("DELETE FROM jv_upload_entries WHERE batch_id=? AND status='Pending'", (sel_b,))
                    conn.commit()
                    conn.close()
                    log_audit(CURRENT_USER, CURRENT_ROLE, "DELETE_PENDING_JV", "JV", sel_b, "Deleted pending JV batch")
                    st.success(f"Batch `{sel_b}` ကို ဖျက်ပြီးပါပြီ။")
                    st.rerun()
                st.divider()

            approved_jvs = df_jv_all[df_jv_all["status"] == "Approved"]
            if IS_CHECKER and not approved_jvs.empty:
                with st.expander("🗑️ Delete Approved JV Batch (Admin/Checker Only — GL မှပါ တွဲဖျက်မည်)", expanded=False):
                    st.warning("Approved ဖြစ်ပြီးသား JV Batch ကို ဖျက်လျှင် `jv_upload_entries` နှင့် `gl_journal_entries` နှစ်ခုစလုံးမှ တစ်ပြိုင်နက် ဖျက်သွားပါမည်။")
                    app_b_opts = approved_jvs["batch_id"].unique().tolist()
                    sel_app_b = st.selectbox("ဖျက်လိုသည့် Approved Batch ရွေးပါ", app_b_opts, key="jv_del_app_batch_sel")
                    del_app_confirm = st.checkbox(f"`{sel_app_b}` ကို JV နှင့် GL မှ အပြီးဖျက်ရန် အတည်ပြုပါ", key="jv_del_app_chk")
                    del_app_rsn = st.text_input("ဖျက်ရသည့် အကြောင်းအရင်း (Delete Reason)", key="jv_del_app_rsn")
                    if st.button(
                        f"🗑️ Delete Approved Batch `{sel_app_b}`",
                        key="jv_del_app_btn",
                        disabled=not (del_app_confirm and del_app_rsn.strip()),
                    ):
                        conn = sqlite3.connect(DB_PATH, timeout=30.0)
                        cur = conn.cursor()
                        cur.execute("DELETE FROM gl_journal_entries WHERE batch_id=?", (sel_app_b,))
                        gl_deleted = cur.rowcount
                        cur.execute("DELETE FROM jv_upload_entries WHERE batch_id=? AND status='Approved'", (sel_app_b,))
                        jv_deleted = cur.rowcount
                        conn.commit()
                        conn.close()
                        log_audit(
                            CURRENT_USER,
                            CURRENT_ROLE,
                            "DELETE_APPROVED_JV",
                            "JV",
                            sel_app_b,
                            f"Deleted JV={jv_deleted} rows, GL={gl_deleted} rows | Reason: {del_app_rsn.strip()}",
                        )
                        st.success(f"Approved Batch `{sel_app_b}` (JV: {jv_deleted} rows, GL: {gl_deleted} rows) ကို ဖျက်ပြီးပါပြီ။")
                        st.rerun()
                st.divider()

            # Filter by batch / voucher / status for easy individual lookup
            f_c1, f_c2, f_c3 = st.columns([1.2, 1.2, 1.6])
            with f_c1:
                st_opts = ["All", "Pending", "Approved", "Rejected"]
                sel_jv_st = st.selectbox("Status Filter", st_opts, key="jv_mgr_st_f")
            with f_c2:
                b_filter_opts = ["All"] + sorted(df_jv_all["batch_id"].dropna().astype(str).unique().tolist())
                sel_jv_bf = st.selectbox("Batch Filter", b_filter_opts, key="jv_mgr_b_f")
            with f_c3:
                jv_kw = st.text_input("ရှာရန် (Voucher No. / Account / Narration)", key="jv_mgr_kw")

            view_jv = df_jv_all.copy()
            if sel_jv_st != "All":
                view_jv = view_jv[view_jv["status"] == sel_jv_st]
            if sel_jv_bf != "All":
                view_jv = view_jv[view_jv["batch_id"].astype(str) == sel_jv_bf]
            if jv_kw.strip():
                kw_l = jv_kw.strip().lower()
                view_jv = view_jv[
                    view_jv["voucher_no"].astype(str).str.lower().str.contains(kw_l, na=False)
                    | view_jv["account_code"].astype(str).str.lower().str.contains(kw_l, na=False)
                    | view_jv["account_name"].astype(str).str.lower().str.contains(kw_l, na=False)
                    | view_jv["narration"].astype(str).str.lower().str.contains(kw_l, na=False)
                ]

            st.dataframe(
                view_jv[["jv_id", "batch_id", "voucher_no", "jv_date", "account_code", "account_name", "dr_amount", "cr_amount", "narration", "status"]],
                use_container_width=True,
                hide_index=True,
            )

            st.divider()
            st.markdown("#### 🧾 Delete by Voucher No. (တစ်ဘောက်ချာချင်းစီ ဖျက်ရန်)")

            # 1) Pending Voucher No.
            if not pending_jvs.empty:
                pend_v_map = {}
                for _, vr in pending_jvs.sort_values(by=["jv_id"], ascending=[False]).iterrows():
                    v_key = f"{vr['batch_id']} || {vr['voucher_no']}"
                    lbl = f"{vr['voucher_no']} | {vr['jv_date']} | {vr['account_code']} {vr['account_name']} | Dr:{float(vr['dr_amount'] or 0):,.2f} Cr:{float(vr['cr_amount'] or 0):,.2f} ({vr['batch_id']})"
                    pend_v_map.setdefault(vr["voucher_no"], {"batch_id": vr["batch_id"], "voucher_no": vr["voucher_no"], "labels": []})["labels"].append(lbl)
                p_v_choices = [
                    f"{vno} — {info['labels'][0]} [{len(info['labels'])} lines]"
                    for vno, info in pend_v_map.items()
                ]
                sel_pv_lbl = st.selectbox("Pending Voucher ရွေးပါ", p_v_choices, key="jv_del_pv_sel")
                sel_pv_no = sel_pv_lbl.split(" — ", 1)[0].strip()
                sel_pv_batch = pend_v_map[sel_pv_no]["batch_id"]
                if st.button(f"🗑️ Delete Pending Voucher `{sel_pv_no}`", key="jv_del_pv_btn"):
                    conn = sqlite3.connect(DB_PATH, timeout=30.0)
                    cur = conn.cursor()
                    cur.execute(
                        "DELETE FROM jv_upload_entries WHERE batch_id=? AND voucher_no=? AND status='Pending'",
                        (sel_pv_batch, sel_pv_no),
                    )
                    d_cnt = cur.rowcount
                    conn.commit()
                    conn.close()
                    log_audit(CURRENT_USER, CURRENT_ROLE, "DELETE_PENDING_VOUCHER", "JV", sel_pv_no, f"Batch={sel_pv_batch}, rows={d_cnt}")
                    st.success(f"Pending Voucher `{sel_pv_no}` ({d_cnt} lines) ကို ဖျက်ပြီးပါပြီ။")
                    st.rerun()

            # 2) Approved Voucher No. (Admin/Checker Only — GL မှပါ တွဲဖျက်မည်)
            if IS_CHECKER and not approved_jvs.empty:
                with st.expander("🗑️ Delete Approved Voucher No. (Admin/Checker Only — GL မှပါ တွဲဖျက်မည်)", expanded=False):
                    st.warning("ရွေးချယ်ထားသော `voucher_no` နှင့် သက်ဆိုင်သည့် `jv_upload_entries` နှင့် `gl_journal_entries` မှတ်တမ်းများကိုသာ ဖျက်ပါမည် (ကျန်ဘောက်ချာများ မပျက်ပါ)။")
                    app_v_map = {}
                    for _, vr in approved_jvs.sort_values(by=["jv_id"], ascending=[False]).iterrows():
                        vno_s = str(vr["voucher_no"]).strip()
                        lbl = f"{vr['jv_date']} | {vr['account_code']} {vr['account_name']} | Dr:{float(vr['dr_amount'] or 0):,.2f} Cr:{float(vr['cr_amount'] or 0):,.2f} ({vr['batch_id']})"
                        app_v_map.setdefault(vno_s, {"batch_id": vr["batch_id"], "labels": []})["labels"].append(lbl)
                    av_choices = [
                        f"{vno} — {info['labels'][0]} [{len(info['labels'])} lines]"
                        for vno, info in app_v_map.items()
                    ]
                    sel_av_lbl = st.selectbox("Approved Voucher ရွေးပါ", av_choices, key="jv_del_av_sel")
                    sel_av_no = sel_av_lbl.split(" — ", 1)[0].strip()
                    sel_av_batch = app_v_map[sel_av_no]["batch_id"]
                    av_confirm = st.checkbox(f"Voucher `{sel_av_no}` ကို JV နှင့် GL မှ ဖျက်ရန် အတည်ပြုပါ", key="jv_del_av_chk")
                    av_reason = st.text_input("ဖျက်ရသည့် အကြောင်းအရင်း (Delete Reason) *", key="jv_del_av_rsn")
                    if st.button(
                        f"🗑️ Delete Approved Voucher `{sel_av_no}`",
                        key="jv_del_av_btn",
                        disabled=not (av_confirm and av_reason.strip()),
                    ):
                        conn = sqlite3.connect(DB_PATH, timeout=30.0)
                        cur = conn.cursor()
                        cur.execute("DELETE FROM gl_journal_entries WHERE batch_id=? AND voucher_no=?", (sel_av_batch, sel_av_no))
                        gl_v_del = cur.rowcount
                        cur.execute("DELETE FROM jv_upload_entries WHERE batch_id=? AND voucher_no=? AND status='Approved'", (sel_av_batch, sel_av_no))
                        jv_v_del = cur.rowcount
                        conn.commit()
                        conn.close()
                        log_audit(
                            CURRENT_USER,
                            CURRENT_ROLE,
                            "DELETE_APPROVED_VOUCHER",
                            "JV",
                            sel_av_no,
                            f"Batch={sel_av_batch}, JV={jv_v_del}, GL={gl_v_del} | Reason: {av_reason.strip()}",
                        )
                        st.success(f"Approved Voucher `{sel_av_no}` (JV: {jv_v_del}, GL: {gl_v_del}) ကို ဖျက်ပြီးပါပြီ။")
                        st.rerun()

            # 3) Single Line Delete (Pending jv_id only — safe against TB imbalance)
            if not pending_jvs.empty:
                st.divider()
                st.markdown("#### ✂️ Delete Single Line (Pending `jv_id` သီးသန့်)")
                st.caption("Trial Balance မညီမျှမှု မဖြစ်စေရန် `Pending` အဆင့်ရှိ line များကိုသာ `jv_id` အလိုက် တစ်ကြောင်းချင်း ဖျက်ခွင့်ပေးထားပါသည်။")
                line_map = {
                    f"ID #{int(lr['jv_id'])} | {lr['voucher_no']} | {lr['jv_date']} | {lr['account_code']} {lr['account_name']} | Dr:{float(lr['dr_amount'] or 0):,.2f} Cr:{float(lr['cr_amount'] or 0):,.2f}": int(lr["jv_id"])
                    for _, lr in pending_jvs.sort_values(by=["jv_id"], ascending=[False]).iterrows()
                }
                sel_line_lbl = st.selectbox("ဖျက်လိုသည့် Pending Line ရွေးပါ", list(line_map.keys()), key="jv_del_line_sel")
                sel_jv_id = line_map[sel_line_lbl]
                if st.button(f"🗑️ Delete Pending Line `#{sel_jv_id}`", key="jv_del_line_btn"):
                    conn = sqlite3.connect(DB_PATH, timeout=30.0)
                    conn.execute("DELETE FROM jv_upload_entries WHERE jv_id=? AND status='Pending'", (sel_jv_id,))
                    conn.commit()
                    conn.close()
                    log_audit(CURRENT_USER, CURRENT_ROLE, "DELETE_PENDING_JV_LINE", "JV", str(sel_jv_id), "Deleted single pending JV line")
                    st.success(f"Pending Line `#{sel_jv_id}` ကို ဖျက်ပြီးပါပြီ။")
                    st.rerun()


elif menu == "📘 Subsidiary Ledger":
    st.title("📘 Subsidiary Ledger (Sub-Ledger)")
    df_coa = load_coa_df(active_only=True)
    if df_coa.empty:
        st.info("COA စာရင်း မရှိသေးပါ။")
    else:
        acc_opts = {
            f"{r['code']} - {r['ac_detail']} ({r['ac_group']})": r
            for _, r in df_coa.sort_values(by=["code"]).iterrows()
        }
        sel_acc = acc_opts[st.selectbox("Account ရွေးချယ်ပါ *", list(acc_opts.keys()), key="sub_acc_sel")]
        c1, c2 = st.columns(2)
        with c1:
            sub_from = st.date_input("From Date", value=None, key="sub_from", format="DD/MM/YYYY")
        with c2:
            sub_to = st.date_input("To Date", value=None, key="sub_to", format="DD/MM/YYYY")

        df_sub = build_subsidiary_ledger_df(
            account_detail=str(sel_acc["ac_detail"]),
            from_dt=sub_from,
            to_dt=sub_to,
            opening_bal=float(sel_acc.get("opening_balance") or 0.0),
            account_code=str(sel_acc["code"]),
            normal_side=str(sel_acc["normal_side"]),
        )
        st.dataframe(df_sub, use_container_width=True, hide_index=True)
        st.download_button(
            "📥 Download Subsidiary Ledger CSV",
            df_sub.to_csv(index=False).encode("utf-8-sig"),
            f"sub_ledger_{sel_acc['code']}.csv",
            "text/csv",
        )


elif menu == "📗 General Ledger (Detail)":
    st.title("📗 General Ledger (Detail)")
    c1, c2, c3 = st.columns([1, 1, 1])
    with c1:
        gl_from = st.date_input("From Date", value=datetime.today().replace(day=1), key="gld_from", format="DD/MM/YYYY")
    with c2:
        gl_to = st.date_input("To Date", value=datetime.today(), key="gld_to", format="DD/MM/YYYY")
    with c3:
        gl_show_zero = st.checkbox("Balance 0 ဖြစ်သော COA များပါ ပြမည်", value=True, key="gld_zero")

    df_all = get_dynamic_coa_summary(from_dt=gl_from, to_dt=gl_to, statement=None, include_zero=gl_show_zero)
    if df_all.empty:
        st.info("စာရင်း မရှိသေးပါ။")
    else:
        def _fmt_gl(v):
            val = float(v or 0.0)
            return "-" if abs(val) < 0.005 else f"{val:,.2f}"

        assets_order = [
            "Cash In Hand", "Cash at Bank", "Loan Receivable", "Interest Receivable",
            "Other Assets", "Prepaid Expenses", "Advance Tax", "Advance for Other",
            "Fixed Assets", "Acc Depreciation", "Expenses",
        ]
        liab_order = [
            "Capital", "Provision Expenses", "Provision Tax", "Other Payable",
            "Sundry Deposit A/C", "Accrued Operating Expenses", "Income",
        ]

        bs_df = df_all[df_all["statement"] == "BS"].copy()
        pl_df = df_all[df_all["statement"] == "PL"].copy()

        assets_df = bs_df[bs_df["normal_side"] == "Dr"].copy()
        if not pl_df.empty:
            exp_pl = pl_df[pl_df["normal_side"] == "Dr"].copy()
            if not exp_pl.empty:
                assets_df = pd.concat([assets_df, pd.DataFrame([{
                    "code": "EXP_SUM", "ac_group": "Expenses", "ac_detail": "Expenses",
                    "opening_bal": float(exp_pl["opening_bal"].sum()),
                    "period_dr": float(exp_pl["period_dr"].sum()),
                    "period_cr": float(exp_pl["period_cr"].sum()),
                    "closing_bal": float(exp_pl["closing_bal"].sum()),
                }])], ignore_index=True)

        liab_df = bs_df[bs_df["normal_side"] == "Cr"].copy()
        if not pl_df.empty:
            inc_pl = pl_df[pl_df["normal_side"] == "Cr"].copy()
            if not inc_pl.empty:
                liab_df = pd.concat([liab_df, pd.DataFrame([{
                    "code": "INC_SUM", "ac_group": "Income", "ac_detail": "Income",
                    "opening_bal": float(inc_pl["opening_bal"].sum()),
                    "period_dr": float(inc_pl["period_dr"].sum()),
                    "period_cr": float(inc_pl["period_cr"].sum()),
                    "closing_bal": float(inc_pl["closing_bal"].sum()),
                }])], ignore_index=True)

        assets_df = _sort_coa_by_order(assets_df, assets_order)
        liab_df = _sort_coa_by_order(liab_df, liab_order)

        def _sec_rows(sec_df, sec_title, start_no=1):
            out = [
                f"<tr class='sec-hdr'><td colspan='5'>{sec_title}</td><td class='unit'>(Kyats)</td></tr>",
                "<tr><th>No</th><th>A/C Name</th><th>Opening Balance</th><th>Debit</th><th>Credit</th><th>Closing Balance</th></tr>",
            ]
            grp_no = start_no - 1
            t_ob = t_dr = t_cr = t_cl = 0.0
            for grp_name, gdf in sec_df.groupby("ac_group", sort=False):
                grp_no += 1
                g_ob = float(gdf["opening_bal"].sum())
                g_dr = float(gdf["period_dr"].sum())
                g_cr = float(gdf["period_cr"].sum())
                g_cl = float(gdf["closing_bal"].sum())
                t_ob += g_ob; t_dr += g_dr; t_cr += g_cr; t_cl += g_cl
                out.append(f"<tr class='grp-row'><td class='ctr'>{grp_no}</td><td class='txt'>{grp_name}</td><td class='num'>-</td><td class='num'>-</td><td class='num'>-</td><td class='num'>-</td></tr>")
                for _, r in gdf.iterrows():
                    out.append(f"<tr><td></td><td class='txt indent'>{r['ac_detail']}</td><td class='num'>{_fmt_gl(r['opening_bal'])}</td><td class='num'>{_fmt_gl(r['period_dr'])}</td><td class='num'>{_fmt_gl(r['period_cr'])}</td><td class='num'>{_fmt_gl(r['closing_bal'])}</td></tr>")
            out.append(f"<tr class='tot-row'><td colspan='2' class='ctr'>TOTAL</td><td class='num'>{_fmt_gl(t_ob)}</td><td class='num'>{_fmt_gl(t_dr)}</td><td class='num'>{_fmt_gl(t_cr)}</td><td class='num'>{_fmt_gl(t_cl)}</td></tr>")
            return "".join(out), t_ob, t_dr, t_cr, t_cl, grp_no + 1

        h_assets, _, a_dr, a_cr, _, _ = _sec_rows(assets_df, "ASSETS", 1)
        hl, _, l_dr, l_cr, _, _ = _sec_rows(liab_df, "LIABILITIES", 1)

        tot_dr = a_dr + l_dr
        tot_cr = a_cr + l_cr
        from_s = gl_from.strftime("%d-%b-%Y") if gl_from else "-"
        to_s = gl_to.strftime("%d-%b-%Y") if gl_to else "-"

        body_html = f"""
        <div class='title-box'><h3>TREASURE MILLIONS FINANCE COMPANY LIMITED</h3><p>General Ledger (Detail)</p></div>
        <table class='date-box'><tr><td class='dlbl'>From Date:</td><td class='dval'>{from_s}</td></tr><tr><td class='dlbl'>To Date:</td><td class='dval'>{to_s}</td></tr></table>
        <table class='gl'><tbody>{h_assets}</tbody></table>
        <table class='gl'><tbody>{hl}</tbody></table>
        <table class='check-box'>
            <tr><td class='clbl'>Assets (Dr) + Liabilities (Dr)</td><td class='cval'>{_fmt_gl(tot_dr)}</td></tr>
            <tr><td class='clbl'>Assets (Cr) + Liabilities (Cr)</td><td class='cval'>{_fmt_gl(tot_cr)}</td></tr>
            <tr><td class='clbl'>Different</td><td class='cval'>{_fmt_gl(tot_dr - tot_cr)}</td></tr>
        </table>
        """
        full_html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
        body {{ font-family:'Pyidaungsu','Segoe UI',Calibri,Arial,sans-serif; color:#0f172a; font-size:11px; margin:0; padding:8px; }}
        .title-box {{ text-align:center; margin-bottom:4px; }}
        .title-box h3 {{ margin:0; font-size:15px; font-weight:800; }}
        .title-box p {{ margin:2px 0; font-size:12.5px; font-weight:700; }}
        table.date-box {{ width:240px; margin:0 0 8px auto; border-collapse:collapse; }}
        table.date-box td {{ border:1px solid #94a3b8; padding:3px 8px; font-size:11px; }}
        table.date-box td.dlbl {{ background:#b4c6e7; font-weight:700; }}
        table.date-box td.dval {{ text-align:center; }}
        table.gl {{ width:100%; border-collapse:collapse; margin-bottom:12px; }}
        table.gl th, table.gl td {{ border:1px solid #94a3b8; padding:3px 6px; }}
        table.gl th {{ background:#b4c6e7; font-weight:700; text-align:center; }}
        tr.sec-hdr td {{ background:#e2e8f0; font-weight:800; }}
        tr.sec-hdr td.unit {{ text-align:right; font-size:10.5px; }}
        tr.grp-row td {{ font-weight:700; background:#f8fafc; }}
        tr.tot-row td {{ background:#b4c6e7; font-weight:800; border-top:2px solid #0f172a; }}
        td.indent {{ padding-left:18px; }}
        td.ctr {{ text-align:center; }}
        td.num {{ text-align:right; white-space:nowrap; }}
        table.check-box {{ width:360px; margin:10px auto 0 auto; border-collapse:collapse; }}
        table.check-box td {{ border:1px solid #94a3b8; padding:5px 10px; font-weight:700; }}
        table.check-box td.clbl {{ background:#f1f5f9; }}
        table.check-box td.cval {{ text-align:right; background:#dbeafe; }}
        </style></head><body>{body_html}</body></html>"""
        components.html(full_html, height=960, scrolling=True)
        _render_fs_print_button("General Ledger (Detail)", f"General Ledger (Detail) — {from_s} to {to_s}", body_html, btn_label="🖨️ Print General Ledger (A4)")


elif menu == "⚖️ Trial Balance":
    st.title("⚖️ Trial Balance")
    c1, c2, c3 = st.columns([1, 1, 1])
    with c1:
        tb_from = st.date_input("From Date", value=datetime.today().replace(day=1), key="tb_from", format="DD/MM/YYYY")
    with c2:
        tb_to = st.date_input("To Date", value=datetime.today(), key="tb_to", format="DD/MM/YYYY")
    with c3:
        tb_zero = st.checkbox("Balance 0 ဖြစ်သော COA များပါ ပြမည်", value=True, key="tb_zero")

    df_tb = get_dynamic_coa_summary(from_dt=tb_from, to_dt=tb_to, statement=None, include_zero=tb_zero)
    if df_tb.empty:
        st.info("Trial Balance ဒေတာ မရှိသေးပါ။")
    else:
        order_tb = [
            "Cash In Hand", "Cash at Bank", "Loan Receivable", "Interest Receivable",
            "Other Assets", "Prepaid Expenses", "Advance Tax", "Advance for Other",
            "Fixed Assets", "Acc Depreciation", "Expenses",
            "Capital", "Provision Expenses", "Provision Tax", "Other Payable",
            "Sundry Deposit A/C", "Accrued Operating Expenses", "Income",
        ]
        df_tb = _sort_coa_by_order(df_tb, order_tb)
        rows_html = []
        t_dr = t_cr = 0.0
        for _, r in df_tb.iterrows():
            ns = str(r["normal_side"])
            cl = float(r["closing_bal"] or 0.0)
            dr_v = cl if (ns == "Dr" and cl >= 0) or (ns == "Cr" and cl < 0) else 0.0
            cr_v = cl if (ns == "Cr" and cl >= 0) or (ns == "Dr" and cl < 0) else 0.0
            dr_v = abs(dr_v); cr_v = abs(cr_v)
            t_dr += dr_v; t_cr += cr_v
            d_s = "-" if abs(dr_v) < 0.005 else f"{dr_v:,.2f}"
            c_s = "-" if abs(cr_v) < 0.005 else f"{cr_v:,.2f}"
            rows_html.append(f"<tr><td class='num'>{d_s}</td><td class='txt'>{r['ac_detail']}</td><td class='num'>{c_s}</td></tr>")

        from_s = tb_from.strftime("%d-%b-%Y") if tb_from else "-"
        to_s = tb_to.strftime("%d-%b-%Y") if tb_to else "-"
        body_html = f"""
        <div class='title-box'><h3>TREASURE MILLIONS FINANCE COMPANY LIMITED</h3><p>Trial Balance</p><div class='sub'>({from_s} to {to_s})</div></div>
        <table class='tb'><thead><tr><th style='width:22%;'>Assets</th><th style='width:56%;'>A/C Name</th><th style='width:22%;'>Liabilities</th></tr></thead>
        <tbody>{''.join(rows_html)}<tr class='tot-row'><td class='num'>{t_dr:,.2f}</td><td class='ctr'>TOTAL</td><td class='num'>{t_cr:,.2f}</td></tr></tbody></table>
        """
        full_html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
        body {{ font-family:'Pyidaungsu','Segoe UI',Calibri,Arial,sans-serif; color:#0f172a; font-size:11px; margin:0; padding:8px; }}
        .title-box {{ text-align:center; margin-bottom:8px; }}
        .title-box h3 {{ margin:0; font-size:15px; font-weight:800; }}
        .title-box p {{ margin:2px 0; font-size:12.5px; font-weight:700; }}
        .sub {{ font-size:11px; color:#334155; }}
        table.tb {{ width:100%; border-collapse:collapse; }}
        table.tb th, table.tb td {{ border:1px solid #94a3b8; padding:4px 7px; }}
        table.tb th {{ background:#b4c6e7; font-weight:700; text-align:center; }}
        tr.tot-row td {{ background:#b4c6e7; font-weight:800; border-top:2px solid #0f172a; }}
        td.ctr {{ text-align:center; }}
        td.num {{ text-align:right; white-space:nowrap; }}
        </style></head><body>{body_html}</body></html>"""
        components.html(full_html, height=900, scrolling=True)
        _render_fs_print_button("Trial Balance", f"Trial Balance ({from_s} to {to_s})", body_html, btn_label="🖨️ Print Trial Balance (A4)")


elif menu == "📉 SOPL (P&L)":
    st.title("📉 Income & Expenditure (Detail) / SOPL")
    c1, c2, c3 = st.columns([1, 1, 1])
    with c1:
        sopl_from = st.date_input("From Date", value=datetime.today().replace(day=1), key="sopl_from", format="DD/MM/YYYY")
    with c2:
        sopl_to = st.date_input("To Date", value=datetime.today(), key="sopl_to", format="DD/MM/YYYY")
    with c3:
        sopl_zero = st.checkbox("Balance 0 ဖြစ်သော COA များပါ ပြမည်", value=True, key="sopl_zero")

    pl_df = get_dynamic_coa_summary(from_dt=sopl_from, to_dt=sopl_to, statement="PL", include_zero=sopl_zero)
    inc_order = ["Loan Interest Income", "Penalty Income", "Service Income", "Commission Income", "Stamp Fee", "Document Fees", "Other Income & Expenses"]
    exp_order = ["General Admin Expenses", "Repair & Maintenance Expenses", "Rental Expenses", "Sales & Marketing Expenses", "Tax Expenses", "Depreciation"]

    inc_df = _sort_coa_by_order(pl_df[pl_df["normal_side"] == "Cr"].copy() if not pl_df.empty else pd.DataFrame(), inc_order)
    exp_df = _sort_coa_by_order(pl_df[pl_df["normal_side"] == "Dr"].copy() if not pl_df.empty else pd.DataFrame(), exp_order)

    def _fmt_p(v):
        val = float(v or 0.0)
        return "-" if abs(val) < 0.005 else f"{val:,.2f}"

    def _pl_section_html(sec_df, sec_title, period_lbl):
        rows = [
            f"<div class='title-box'><h3>TREASURE MILLIONS FINANCE COMPANY LIMITED</h3><p>Income and Expenditure (Detail)</p></div>",
            f"<div class='period-lbl'>{period_lbl}</div>",
            f"<table class='sopl'><tbody><tr class='sec-hdr'><td colspan='6'>{sec_title}</td></tr>",
            "<tr><th>No</th><th>A/C Name</th><th>Opening Balance</th><th>Debit</th><th>Credit</th><th>Closing Balance</th></tr>",
        ]
        g_no = 0
        t_ob = t_dr = t_cr = t_cl = 0.0
        if sec_df is not None and not sec_df.empty:
            for grp_name, gdf in sec_df.groupby("ac_group", sort=False):
                g_no += 1
                ob = float(gdf["opening_bal"].sum()); dr = float(gdf["period_dr"].sum()); cr = float(gdf["period_cr"].sum()); cl = float(gdf["closing_bal"].sum())
                t_ob += ob; t_dr += dr; t_cr += cr; t_cl += cl
                rows.append(f"<tr class='grp-row'><td class='ctr'>{g_no}</td><td class='txt'>{grp_name}</td><td class='num'>-</td><td class='num'>-</td><td class='num'>-</td><td class='num'>-</td></tr>")
                for _, r in gdf.iterrows():
                    rows.append(f"<tr><td></td><td class='txt indent'>{r['ac_detail']}</td><td class='num'>{_fmt_p(r['opening_bal'])}</td><td class='num'>{_fmt_p(r['period_dr'])}</td><td class='num'>{_fmt_p(r['period_cr'])}</td><td class='num'>{_fmt_p(r['closing_bal'])}</td></tr>")
        rows.append(f"<tr class='tot-row'><td colspan='2' class='ctr'>TOTAL</td><td class='num'>{_fmt_p(t_ob)}</td><td class='num'>{_fmt_p(t_dr)}</td><td class='num'>{_fmt_p(t_cr)}</td><td class='num'>{_fmt_p(t_cl)}</td></tr></tbody></table>")
        return "".join(rows), t_cl

    period_lbl = sopl_to.strftime("%b-%Y") if sopl_to else ""
    inc_html, inc_tot = _pl_section_html(inc_df, "INCOME", period_lbl)
    exp_html, exp_tot = _pl_section_html(exp_df, "EXPENDITURE", period_lbl)
    net_profit = inc_tot - exp_tot

    # Also build Statement of Profit or Loss (MMK) format
    pnl_rows = []
    pnl_inc = 0.0
    if not inc_df.empty:
        for grp_name, gdf in inc_df.groupby("ac_group", sort=False):
            g_sum = float(gdf["closing_bal"].sum())
            pnl_inc += g_sum
            pnl_rows.append(f"<tr class='grp-red'><td class='txt'>{grp_name}</td><td class='num'></td><td class='num red'>{_fmt_p(g_sum)}</td></tr>")
            for _, r in gdf.iterrows():
                pnl_rows.append(f"<tr><td class='txt indent'>{r['ac_detail']}</td><td class='num'>{_fmt_p(r['closing_bal'])}</td><td class='num'></td></tr>")
    pnl_rows.append(f"<tr class='tot-grn'><td class='txt'>Net Income</td><td class='num'></td><td class='num'>{_fmt_p(pnl_inc)}</td></tr>")

    pnl_exp = 0.0
    if not exp_df.empty:
        for grp_name, gdf in exp_df.groupby("ac_group", sort=False):
            g_sum = float(gdf["closing_bal"].sum())
            pnl_exp += g_sum
            pnl_rows.append(f"<tr class='grp-red'><td class='txt'>{grp_name}</td><td class='num'></td><td class='num red'>{_fmt_p(g_sum)}</td></tr>")
            for _, r in gdf.iterrows():
                pnl_rows.append(f"<tr><td class='txt indent'>{r['ac_detail']}</td><td class='num'>{_fmt_p(r['closing_bal'])}</td><td class='num'></td></tr>")
    npbt = pnl_inc - pnl_exp
    pnl_rows.append(f"<tr class='tot-grn'><td class='txt'>Total Expenses</td><td class='num'></td><td class='num'>{_fmt_p(pnl_exp)}</td></tr>")
    pnl_rows.append(f"<tr class='tot-grn'><td class='txt'>Net Profit/(Loss) before tax (NPBT)</td><td class='num'></td><td class='num'>{_fmt_p(npbt)}</td></tr>")
    pnl_rows.append(f"<tr class='tot-grn'><td class='txt'>Net Profit/(Loss) after tax (NPT)</td><td class='num'></td><td class='num'>{_fmt_p(npbt)}</td></tr>")

    body_html = f"""
    {inc_html}
    {exp_html}
    <table class='summary'>
      <tr><td class='lbl'>Income</td><td class='val'>{_fmt_p(inc_tot)}</td></tr>
      <tr><td class='lbl'>Expense</td><td class='val'>{_fmt_p(exp_tot)}</td></tr>
      <tr><td class='lbl'>Net Profit</td><td class='val'>{_fmt_p(net_profit)}</td></tr>
    </table>
    """
    full_html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
    body {{ font-family:'Pyidaungsu','Segoe UI',Calibri,Arial,sans-serif; color:#0f172a; font-size:11px; margin:0; padding:8px; }}
    .title-box {{ text-align:center; margin-bottom:4px; }}
    .title-box h3 {{ margin:0; font-size:15px; font-weight:800; }}
    .title-box p {{ margin:2px 0; font-size:12.5px; font-weight:700; }}
    .period-lbl {{ text-align:right; font-weight:700; font-size:11px; margin-bottom:3px; }}
    table.sopl {{ width:100%; border-collapse:collapse; margin-bottom:14px; }}
    table.sopl th, table.sopl td {{ border:1px solid #94a3b8; padding:3px 6px; }}
    table.sopl th {{ background:#b4c6e7; font-weight:700; text-align:center; }}
    tr.sec-hdr td {{ background:#e2e8f0; font-weight:800; }}
    tr.grp-row td {{ font-weight:700; background:#f8fafc; }}
    tr.tot-row td {{ background:#b4c6e7; font-weight:800; border-top:2px solid #0f172a; }}
    td.indent {{ padding-left:18px; }}
    td.ctr {{ text-align:center; }}
    td.num {{ text-align:right; white-space:nowrap; }}
    table.summary {{ width:320px; margin:12px auto 0 auto; border-collapse:collapse; }}
    table.summary td {{ border:1px solid #94a3b8; padding:5px 10px; font-weight:700; }}
    table.summary td.lbl {{ background:#f1f5f9; }}
    table.summary td.val {{ text-align:right; background:#b4c6e7; }}
    </style></head><body>{body_html}</body></html>"""

    pnl_html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
    body {{ font-family:'Pyidaungsu','Segoe UI',Calibri,Arial,sans-serif; color:#0f172a; font-size:11px; margin:0; padding:8px; }}
    h3 {{ margin:0; font-size:14px; }}
    p {{ margin:2px 0 8px 0; font-weight:700; }}
    table.pnl {{ width:100%; border-collapse:collapse; }}
    table.pnl th, table.pnl td {{ border:1px solid #cbd5e1; padding:3px 7px; }}
    table.pnl th {{ background:#9bbb59; color:#0f172a; font-weight:700; text-align:center; }}
    tr.grp-red td.txt {{ color:#b91c1c; font-weight:700; }}
    td.red {{ color:#b91c1c; font-weight:700; }}
    tr.tot-grn td {{ background:#c4d79b; font-weight:800; }}
    td.indent {{ padding-left:18px; }}
    td.num {{ text-align:right; white-space:nowrap; }}
    </style></head><body>
    <h3>Treasure Millions Finance Co.,Ltd.</h3>
    <p>Statement of Profit or Loss for {period_lbl}</p>
    <table class='pnl'><thead><tr><th>Particular</th><th>MMK</th><th>MMK</th></tr></thead><tbody>{''.join(pnl_rows)}</tbody></table>
    </body></html>"""

    t1, t2 = st.tabs(["📄 Income & Expenditure (Detail)", "📊 Statement of Profit or Loss (MMK)"])
    with t1:
        components.html(full_html, height=940, scrolling=True)
        _render_fs_print_button("Income and Expenditure (Detail)", f"Income and Expenditure (Detail) — {period_lbl}", body_html, btn_label="🖨️ Print SOPL Detail (A4)")
    with t2:
        components.html(pnl_html, height=940, scrolling=True)
        _render_fs_print_button("Statement of Profit or Loss", f"Statement of Profit or Loss for {period_lbl}", pnl_html, btn_label="🖨️ Print P&L (A4)")


elif menu == "🏛️ SOFP (Balance Sheet)":
    st.title("🏛️ Statement of Financial Position (Balance Sheet)")
    c1, c2, c3 = st.columns([1, 1, 1])
    with c1:
        sofp_from = st.date_input("From Date (TB Match)", value=datetime.today().replace(day=1), key="sofp_from", format="DD/MM/YYYY")
    with c2:
        sofp_to = st.date_input("As of Date", value=datetime.today(), key="sofp_to", format="DD/MM/YYYY")
    with c3:
        sofp_zero = st.checkbox("Balance 0 ဖြစ်သော COA များပါ ပြမည်", value=True, key="sofp_zero")

    sofp_mode = st.radio(
        "Balance Scope",
        ["TB-Matched (From Date ~ As of Date + Opening)", "Cumulative (All History ~ As of Date)"],
        horizontal=True,
        key="sofp_mode",
    )
    eff_from = sofp_from if sofp_mode.startswith("TB-Matched") else None

    bs_df = get_dynamic_coa_summary(from_dt=eff_from, to_dt=sofp_to, statement="BS", include_zero=sofp_zero)
    pl_df = get_dynamic_coa_summary(from_dt=eff_from, to_dt=sofp_to, statement="PL", include_zero=True)

    def _fmt_b(v):
        val = float(v or 0.0)
        return "-" if abs(val) < 0.005 else f"{val:,.2f}"

    liab_order = [
        "Capital",
        "Provision Expenses",
        "Provision Tax",
        "Other Payable",
        "Sundry Deposit A/C",
        "Accrued Operating Expenses",
    ]
    asset_order = [
        "Cash In Hand",
        "Cash at Bank",
        "Loan Receivable",
        "Interest Receivable",
        "Other Assets",
        "Prepaid Expenses",
        "Advance Tax",
        "Advance for Other",
        "Fixed Assets",
        "Acc Depreciation",
    ]

    if not bs_df.empty:
        is_acc_dep = (
            bs_df["code"].astype(str).str.strip().str.startswith("1011")
            | (bs_df["ac_group"].astype(str).str.strip().str.lower() == "acc depreciation")
        )
        a_raw = bs_df[(bs_df["normal_side"] == "Dr") | is_acc_dep].copy()
        a_raw["closing_bal"] = a_raw.apply(
            lambda r: -float(r["closing_bal"] or 0.0) if is_acc_dep.loc[r.name] else float(r["closing_bal"] or 0.0),
            axis=1,
        )
        l_raw = bs_df[(bs_df["normal_side"] == "Cr") & (~is_acc_dep)].copy()
    else:
        a_raw = pd.DataFrame()
        l_raw = pd.DataFrame()

    a_df = _sort_coa_by_order(a_raw, asset_order)
    l_df = _sort_coa_by_order(l_raw, liab_order)

    inc_total = float(pl_df[pl_df["normal_side"] == "Cr"]["closing_bal"].sum()) if not pl_df.empty else 0.0
    exp_total = float(pl_df[pl_df["normal_side"] == "Dr"]["closing_bal"].sum()) if not pl_df.empty else 0.0

    # Left: Equity and Liability + INCOME (TB-matched)
    left_rows = []
    tot_eq_liab = 0.0
    g_no = 0
    if not l_df.empty:
        for grp_name, gdf in l_df.groupby("ac_group", sort=False):
            sub_rows = gdf[gdf["code"].astype(str).str.strip() != "20101004"]
            if sub_rows.empty and not sofp_zero:
                continue
            g_no += 1
            g_sum = float(sub_rows["closing_bal"].sum())
            tot_eq_liab += g_sum
            left_rows.append((str(g_no), grp_name, "", _fmt_b(g_sum), True))
            for _, r in sub_rows.iterrows():
                left_rows.append(("", str(r["ac_detail"]), _fmt_b(r["closing_bal"]), "", False))

    if abs(inc_total) >= 0.005 or sofp_zero:
        g_no += 1
        tot_eq_liab += inc_total
        left_rows.append((str(g_no), "INCOME", _fmt_b(inc_total), _fmt_b(inc_total), True))

    # Right: Assets (with Acc Depreciation as contra-asset) + EXPENSES (TB-matched)
    right_rows = []
    tot_assets = 0.0
    r_no = 0
    if not a_df.empty:
        for grp_name, gdf in a_df.groupby("ac_group", sort=False):
            r_no += 1
            g_sum = float(gdf["closing_bal"].sum())
            tot_assets += g_sum
            right_rows.append((str(r_no), grp_name, "", _fmt_b(g_sum), True))
            for _, r in gdf.iterrows():
                right_rows.append(("", str(r["ac_detail"]), _fmt_b(r["closing_bal"]), "", False))

    if abs(exp_total) >= 0.005 or sofp_zero:
        r_no += 1
        tot_assets += exp_total
        right_rows.append((str(r_no), "EXPENSES", _fmt_b(exp_total), _fmt_b(exp_total), True))

    max_r = max(len(left_rows), len(right_rows))
    trs = []
    for i in range(max_r):
        l_no, l_nm, l_amt, l_tot, l_grp = left_rows[i] if i < len(left_rows) else ("", "", "", "", False)
        r_no_s, r_nm, r_amt, r_tot, r_grp = right_rows[i] if i < len(right_rows) else ("", "", "", "", False)
        l_cls = " class='grp'" if l_grp else ""
        r_cls = " class='grp'" if r_grp else ""
        trs.append(
            f"<tr>"
            f"<td class='ctr'{l_cls}>{l_no}</td><td{l_cls}>{l_nm}</td><td class='num'{l_cls}>{l_amt}</td><td class='num'{l_cls}>{l_tot}</td>"
            f"<td class='ctr'{r_cls}>{r_no_s}</td><td{r_cls}>{r_nm}</td><td class='num'{r_cls}>{r_amt}</td><td class='num'{r_cls}>{r_tot}</td>"
            f"</tr>"
        )

    diff_sofp = tot_assets - tot_eq_liab
    trs.append(
        f"<tr class='tot-row'>"
        f"<td colspan='2' class='ctr'>Total Equity and Liability</td><td class='num'></td><td class='num'>{_fmt_b(tot_eq_liab)}</td>"
        f"<td colspan='2' class='ctr'>Total Assets</td><td class='num'></td><td class='num'>{_fmt_b(tot_assets)}</td>"
        f"</tr>"
    )

    as_at_s = sofp_to.strftime("%d-%b-%y") if sofp_to else ""
    body_html = f"""
    <div class='hdr'>
        <h3>Treasure Millions Finance Co.,Ltd</h3>
        <div>Financing Company</div>
        <p>Statement of Financial Position as at : {as_at_s}</p>
        <div class='period-lbl'>Kyats</div>
    </div>
    <table class='sofp'><thead>
        <tr><th>No</th><th>Equity and Liability</th><th>Amount</th><th>Total</th><th>No</th><th>Assets</th><th>Amount</th><th>Total</th></tr>
    </thead><tbody>{''.join(trs)}</tbody></table>
    <table class='check-box'>
        <tr><td class='clbl'>Different (Assets - Eq &amp; Liab)</td><td class='cval'>{_fmt_b(diff_sofp)}</td></tr>
    </table>
    """
    full_html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
    body {{ font-family:'Pyidaungsu','Segoe UI',Calibri,Arial,sans-serif; color:#0f172a; font-size:10.5px; margin:0; padding:8px; }}
    .hdr {{ text-align:center; margin-bottom:8px; }}
    .hdr h3 {{ margin:0; font-size:14px; }}
    .hdr p {{ margin:2px 0; font-weight:700; }}
    .period-lbl {{ text-align:right; font-weight:700; font-size:10.5px; }}
    table.sofp {{ width:100%; border-collapse:collapse; }}
    table.sofp th, table.sofp td {{ border:1px solid #94a3b8; padding:3px 5px; }}
    table.sofp th {{ background:#b4c6e7; font-weight:700; text-align:center; }}
    td.grp {{ font-weight:700; background:#f8fafc; }}
    tr.tot-row td {{ background:#b4c6e7; font-weight:800; border-top:2px solid #0f172a; }}
    td.ctr {{ text-align:center; }}
    td.num {{ text-align:right; white-space:nowrap; }}
    table.check-box {{ width:340px; margin:10px auto 0 auto; border-collapse:collapse; }}
    table.check-box td {{ border:1px solid #94a3b8; padding:5px 10px; font-weight:700; }}
    table.check-box td.clbl {{ background:#f1f5f9; }}
    table.check-box td.cval {{ text-align:right; background:#dbeafe; }}
    </style></head><body>{body_html}</body></html>"""

    components.html(full_html, height=960, scrolling=True)
    _render_fs_print_button(
        "Statement of Financial Position",
        f"Statement of Financial Position as at : {as_at_s}",
        body_html,
        btn_label="🖨️ Print SOFP (A4 Landscape)",
        page_size="A4 landscape",
    )
    sofp_exp_df = pd.concat([
        l_df.assign(Side="Equity & Liability") if not l_df.empty else pd.DataFrame(),
        a_df.assign(Side="Assets") if not a_df.empty else pd.DataFrame(),
    ], ignore_index=True)
    x_bytes, x_mime, x_ext = _build_excel_download_bytes({"SOFP_TB_Matched": sofp_exp_df})
    st.download_button(
        f"📥 Download SOFP ({x_ext})",
        data=x_bytes,
        file_name=f"SOFP_{sofp_to.strftime('%Y%m%d')}{x_ext}",
        mime=x_mime,
        key="sofp_excel_dl",
    )


elif menu == "📊 Balance Sheet (Report)":
    st.title("📊 Balance Sheet (Vertical Report Format)")
    c1, c2, c3 = st.columns([1, 1, 1])
    with c1:
        bs_from = st.date_input("From Date (TB Match)", value=datetime.today().replace(day=1), key="bsr_from", format="DD/MM/YYYY")
    with c2:
        bs_to = st.date_input("As of Date", value=datetime.today(), key="bsr_to", format="DD/MM/YYYY")
    with c3:
        bs_zero = st.checkbox("Balance 0 ဖြစ်သော COA များပါ ပြမည်", value=True, key="bsr_zero")

    bs_mode = st.radio(
        "Balance Scope",
        ["TB-Matched (From Date ~ As of Date + Opening)", "Cumulative (All History ~ As of Date)"],
        horizontal=True,
        key="bsr_mode",
    )
    eff_from = bs_from if bs_mode.startswith("TB-Matched") else None

    bs_df = get_dynamic_coa_summary(from_dt=eff_from, to_dt=bs_to, statement="BS", include_zero=True)
    pl_df = get_dynamic_coa_summary(from_dt=eff_from, to_dt=bs_to, statement="PL", include_zero=True)

    def _fmt_v(v):
        val = float(v or 0.0)
        return "-" if abs(val) < 0.005 else f"{val:,.2f}"

    def _grp_bal(group_names, is_contra=False):
        if bs_df is None or bs_df.empty:
            return [], 0.0
        g_low = {g.strip().lower() for g in group_names}
        sub = bs_df[bs_df["ac_group"].astype(str).str.strip().str.lower().isin(g_low)].copy()
        if sub.empty:
            return [], 0.0
        out_items = []
        tot = 0.0
        for _, r in sub.iterrows():
            code_s = str(r.get("code") or "").strip()
            if code_s == "20101004":
                continue
            val = float(r.get("closing_bal") or 0.0)
            if is_contra:
                val = -abs(val) if abs(val) >= 0.005 else 0.0
            if not bs_zero and abs(val) < 0.005:
                continue
            out_items.append((str(r["ac_detail"]), val))
            tot += val
        return out_items, round(tot, 2)

    report_rows = []  # (row_type, label, amt_col, tot_col, excel_amt, excel_tot)

    def _add_section(title_lbl, groups, total_lbl, is_contra=False, is_current_asset_extra=False):
        report_rows.append(("sec", title_lbl, "", "", None, None))
        sec_tot = 0.0
        for g_name in groups:
            items, g_tot = _grp_bal([g_name], is_contra=is_contra)
            if not bs_zero and abs(g_tot) < 0.005 and not items:
                continue
            report_rows.append(("grp_red", g_name, _fmt_v(g_tot) if abs(g_tot) >= 0.005 else "-", _fmt_v(g_tot) if abs(g_tot) >= 0.005 else "-", round(g_tot, 2), round(g_tot, 2)))
            for det_nm, val in items:
                report_rows.append(("item", det_nm, _fmt_v(val), "", round(val, 2), None))
            sec_tot += g_tot
        if total_lbl:
            report_rows.append(("subtot", total_lbl, "-", _fmt_v(sec_tot), None, round(sec_tot, 2)))
        return round(sec_tot, 2)

    # Non Current Assets
    report_rows.append(("hdr_bold", "Non Current Assets", "", "", None, None))
    t_fa = _add_section("Fixed Assets", ["Fixed Assets"], None, is_contra=False)
    t_ad = _add_section("Accumulated Depreciation", ["Acc Depreciation"], None, is_contra=True)
    t_oa = _add_section("Other Assets", ["Other Assets"], None, is_contra=False)
    tot_nca = round(t_fa + t_ad + t_oa, 2)
    report_rows.append(("tot_grn_red", "Total Non Current Assets", "-", _fmt_v(tot_nca), None, tot_nca))

    # Current Assets
    report_rows.append(("hdr_bold", "Current Assets", "-", "", None, None))
    t_lr = _add_section("Loan Receivable", ["Loan Receivable"], None, is_contra=False)
    t_ir = _add_section("Interest Receivable", ["Interest Receivable"], None, is_contra=False)
    t_pe = _add_section("Prepaid Expenses", ["Prepaid Expenses"], None, is_contra=False)
    t_at = _add_section("Advance Tax", ["Advance Tax"], None, is_contra=False)
    t_ao = _add_section("Advance for Other", ["Advance for Other"], None, is_contra=False)
    t_cb = _add_section("Cash at Bank", ["Cash at Bank"], None, is_contra=False)
    t_ci = _add_section("Cash in Hand", ["Cash in Hand"], None, is_contra=False)
    tot_ca = round(t_lr + t_ir + t_pe + t_at + t_ao + t_cb + t_ci, 2)
    report_rows.append(("tot_grn_red", "Total Current Assets", "-", _fmt_v(tot_ca), None, tot_ca))

    tot_assets = round(tot_nca + tot_ca, 2)
    report_rows.append(("tot_grn_red", "Total Assets", "-", _fmt_v(tot_assets), None, tot_assets))

    # Equity
    report_rows.append(("hdr_bold", "Equity", "", "", None, None))
    eq_items, eq_base = _grp_bal(["Capital"], is_contra=False)
    for det_nm, val in eq_items:
        report_rows.append(("item", det_nm, "", _fmt_v(val), None, round(val, 2)))
    inc_v = float(pl_df[pl_df["normal_side"] == "Cr"]["closing_bal"].sum()) if (pl_df is not None and not pl_df.empty) else 0.0
    exp_v = float(pl_df[pl_df["normal_side"] == "Dr"]["closing_bal"].sum()) if (pl_df is not None and not pl_df.empty) else 0.0
    net_pl = round(inc_v - exp_v, 2)
    report_rows.append(("pl_blue", "Profit or Loss For the Year", "", _fmt_v(net_pl), None, net_pl))
    tot_equity = round(eq_base + net_pl, 2)
    report_rows.append(("tot_grn_red", "Total Equity", "-", _fmt_v(tot_equity), None, tot_equity))

    # Current Liabilities
    report_rows.append(("hdr_bold", "Current Liabilities", "", "-", None, None))
    t_pe_l = _add_section("Provision Expenses", ["Provision Expenses", "Sundry Deposit A/C", "Accrued Operating Expenses"], None, is_contra=False)
    t_pt_l = _add_section("Provision Tax", ["Provision Tax"], None, is_contra=False)
    t_op_l = _add_section("Other Payable", ["Other Payable"], None, is_contra=False)
    tot_cl = round(t_pe_l + t_pt_l + t_op_l, 2)
    report_rows.append(("tot_grn_red", "Total Current Liabilities", "-", _fmt_v(tot_cl), None, tot_cl))
    report_rows.append(("tot_grn_red", "Total Liabilities", "-", _fmt_v(tot_cl), None, tot_cl))

    tot_eq_liab = round(tot_equity + tot_cl, 2)
    report_rows.append(("tot_grn_red", "Total Equity & Liabilities", "-", _fmt_v(tot_eq_liab), None, tot_eq_liab))

    diff_bs = round(tot_assets - tot_eq_liab, 2)
    as_at_lbl = bs_to.strftime("%d-%b-%Y") if bs_to else ""

    trs_html = []
    excel_rows = []
    for rtype, lbl, amt_s, tot_s, ex_a, ex_t in report_rows:
        excel_rows.append({"Particular": lbl, "MMK_Amount": ex_a, "MMK_Total": ex_t})
        if rtype == "hdr_bold":
            trs_html.append(f"<tr><td class='btxt'>{lbl}</td><td class='num btxt'>{amt_s}</td><td class='num btxt'>{tot_s}</td></tr>")
        elif rtype == "sec":
            trs_html.append(f"<tr><td class='rtxt'>{lbl}</td><td class='num'>{amt_s}</td><td class='num'>{tot_s}</td></tr>")
        elif rtype == "grp_red":
            trs_html.append(f"<tr><td class='rtxt'>{lbl}</td><td class='num rtxt'>{amt_s}</td><td class='num rtxt'>{tot_s}</td></tr>")
        elif rtype == "pl_blue":
            trs_html.append(f"<tr><td class='bluetxt'>{lbl}</td><td class='num'>{amt_s}</td><td class='num bluetxt'>{tot_s}</td></tr>")
        elif rtype == "tot_grn_red":
            trs_html.append(f"<tr class='grn-tot'><td class='rtxt'>{lbl}</td><td class='num'>{amt_s}</td><td class='num rtxt'>{tot_s}</td></tr>")
        else:
            trs_html.append(f"<tr><td class='indent'>{lbl}</td><td class='num'>{amt_s}</td><td class='num'>{tot_s}</td></tr>")

    body_html = f"""
    <div class='hdr'>
        <h2>Treasure Million Finance Co.,Ltd.</h2>
        <p>Balance Sheet as at &nbsp;&nbsp;&nbsp;&nbsp; <strong>{as_at_lbl}</strong></p>
    </div>
    <table class='bsv'>
        <thead><tr><th>Particular</th><th>MMK</th><th>MMK</th></tr></thead>
        <tbody>{''.join(trs_html)}</tbody>
    </table>
    <table class='check-box'>
        <tr><td class='clbl'>Different (Assets - Eq &amp; Liab)</td><td class='cval'>{_fmt_v(diff_bs)}</td></tr>
    </table>
    """

    extra_css_bs = """
        table.bsv th { background:#9bbb59; color:#0f172a; font-weight:700; text-align:center; }
        td.indent { padding-left:16px; }
        td.btxt { font-weight:800; color:#0f172a; }
        td.rtxt { font-weight:700; color:#b91c1c; }
        td.bluetxt { font-weight:700; color:#1d4ed8; }
        tr.grn-tot td { background:#c4d79b; font-weight:800; border-top:2px solid #0f172a; }
    """

    full_html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
    body {{ font-family:'Pyidaungsu','Segoe UI',Calibri,Arial,sans-serif; color:#0f172a; font-size:11px; margin:0; padding:8px; }}
    .hdr h2 {{ margin:0 0 6px 0; font-size:15px; font-weight:800; }}
    .hdr p {{ margin:0 0 10px 0; font-size:12px; }}
    table.bsv {{ width:100%; border-collapse:collapse; }}
    table.bsv th, table.bsv td {{ border:1px solid #cbd5e1; padding:4px 8px; }}
    {extra_css_bs}
    td.num {{ text-align:right; white-space:nowrap; font-variant-numeric:tabular-nums; }}
    table.check-box {{ width:340px; margin:12px auto 0 auto; border-collapse:collapse; }}
    table.check-box td {{ border:1px solid #94a3b8; padding:5px 10px; font-weight:700; }}
    table.check-box td.clbl {{ background:#f1f5f9; }}
    table.check-box td.cval {{ text-align:right; background:#dbeafe; }}
    </style></head><body>{body_html}</body></html>"""

    components.html(full_html, height=980, scrolling=True)

    c_p, c_x = st.columns([1, 1])
    with c_p:
        _render_fs_print_button(
            "Balance Sheet",
            f"Balance Sheet as at : {as_at_lbl}",
            body_html,
            btn_label="🖨️ Print Balance Sheet (A4 Portrait)",
            page_size="A4 portrait",
            extra_css=extra_css_bs,
        )
    with c_x:
        df_bs_exp = pd.DataFrame(excel_rows)
        x_bytes, x_mime, x_ext = _build_excel_download_bytes({"Balance_Sheet": df_bs_exp})
        st.download_button(
            f"📥 Download Balance Sheet ({x_ext})",
            data=x_bytes,
            file_name=f"Balance_Sheet_{bs_to.strftime('%Y%m%d')}{x_ext}",
            mime=x_mime,
            key="bsr_excel_dl",
            use_container_width=True,
        )
