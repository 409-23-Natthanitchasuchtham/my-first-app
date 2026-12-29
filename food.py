"""FreshKeep — ระบบติดตามวันผลิตและวันหมดอายุ (Streamlit)."""
from __future__ import annotations

import base64
import csv
import html
import io
import os
import re
import hashlib
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import streamlit as st
from PIL import Image, ImageOps, UnidentifiedImageError

# ---------- การตั้งค่า ----------
BASE = Path(__file__).resolve().parent
DB = Path(os.environ.get("FRESHKEEP_DB", str(BASE / "freshkeep.db")))
CATEGORIES = [
    "อาหารแห้ง", "อาหารสด", "ผัก/ผลไม้", "นมและผลิตภัณฑ์จากนม",
    "เครื่องดื่ม", "อาหารแช่แข็ง", "อื่น ๆ",
]
ICONS = dict(zip(CATEGORIES, ["🌾", "🍳", "🥬", "🥛", "🧃", "❄️", "📦"]))
STORAGE = ["ตามฉลาก", "อุณหภูมิห้อง", "แช่เย็น", "แช่แข็ง", "อื่น ๆ"]
STATUS = {
    "expired": ("หมดอายุแล้ว", "#FBE6E3", "#A84239", "⚠️"),
    "today": ("หมดอายุวันนี้", "#FDF0D9", "#9D681E", "●"),
    "soon": ("ใกล้หมดอายุ", "#FFF4D9", "#936717", "◷"),
    "fresh": ("ยังไม่หมดอายุ", "#E3F1DF", "#326B43", "✓"),
}
NAV = {
    "home": "หน้าหลัก", "kitchen": "คลังอาหาร",
    "alerts": "แจ้งเตือน", "settings": "ตั้งค่า",
}
MAX_PHOTO = 5 * 1024 * 1024

st.set_page_config(page_title="FreshKeep | ครัวของฉัน", page_icon="🌿", layout="centered")


# ---------- ฐานข้อมูล ----------
@contextmanager
def db():
    DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id TEXT NOT NULL DEFAULT 'legacy',
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                mfg TEXT NOT NULL,
                exp TEXT NOT NULL,
                quantity INTEGER NOT NULL DEFAULT 1,
                storage TEXT NOT NULL DEFAULT 'ตามฉลาก',
                note TEXT NOT NULL DEFAULT '',
                photo BLOB,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                CHECK (exp >= mfg), CHECK (quantity > 0)
            )
        """)
        # Upgrade an existing FreshKeep database without deleting old records.
        columns = {row[1] for row in conn.execute("PRAGMA table_info(items)").fetchall()}
        if "owner_id" not in columns:
            conn.execute("ALTER TABLE items ADD COLUMN owner_id TEXT NOT NULL DEFAULT 'legacy'")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_owner_exp ON items(owner_id, exp)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                salt TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)


def load_items(owner_id):
    with db() as conn:
        return conn.execute("SELECT * FROM items WHERE owner_id = ? ORDER BY exp ASC, id DESC", (owner_id,)).fetchall()


def get_item(item_id, owner_id):
    with db() as conn:
        return conn.execute("SELECT * FROM items WHERE id = ? AND owner_id = ?", (item_id, owner_id)).fetchone()


def save_item(data, owner_id, item_id=None):
    fields = ("name", "category", "mfg", "exp", "quantity", "storage", "note", "photo")
    values = tuple(data[key] for key in fields)
    with db() as conn:
        if item_id is None:
            conn.execute("""
                INSERT INTO items (owner_id, name, category, mfg, exp, quantity, storage, note, photo)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (owner_id,) + values)
        else:
            conn.execute("""
                UPDATE items SET name=?, category=?, mfg=?, exp=?, quantity=?,
                storage=?, note=?, photo=? WHERE id=? AND owner_id=?
            """, values + (item_id, owner_id))


def delete_item(item_id, owner_id):
    with db() as conn:
        conn.execute("DELETE FROM items WHERE id = ? AND owner_id = ?", (item_id, owner_id))


def today_th():
    return datetime.now(ZoneInfo("Asia/Bangkok")).date()


def status_of(exp, days=3):
    remaining = (date.fromisoformat(exp) - today_th()).days
    if remaining < 0:
        return "expired", f"เลยวันที่ระบุ {abs(remaining)} วัน"
    if remaining == 0:
        return "today", "ครบวันที่ระบุวันนี้"
    if remaining <= days:
        return "soon", f"เหลืออีก {remaining} วัน"
    return "fresh", f"เหลืออีก {remaining} วัน"


def count_status(items, days):
    counts = dict.fromkeys(STATUS, 0)
    for item in items:
        counts[status_of(item["exp"], days)[0]] += 1
    return counts


def fmt_date(value):
    return date.fromisoformat(value).strftime("%d/%m/%Y")


def h(value):
    return html.escape(str(value), quote=True)


def photo_bytes(upload):
    if upload is None:
        return None
    raw = upload.getvalue()
    if len(raw) > MAX_PHOTO:
        raise ValueError("รูปต้องมีขนาดไม่เกิน 5 MB")
    try:
        with Image.open(io.BytesIO(raw)) as img:
            if img.width * img.height > 24_000_000:
                raise ValueError("รูปมีความละเอียดสูงเกินไป กรุณาเลือกรูปขนาดเล็กกว่า")
            img = ImageOps.exif_transpose(img).convert("RGB")
            img.thumbnail((850, 850))
            output = io.BytesIO()
            img.save(output, "JPEG", quality=86)
            return output.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise ValueError("ไม่สามารถอ่านรูปภาพนี้ได้")


def validate_values(name, category, mfg, exp, quantity, storage):
    if not name or not name.strip():
        return "กรุณากรอกชื่ออาหาร"
    if len(name.strip()) > 100:
        return "ชื่ออาหารต้องไม่เกิน 100 ตัวอักษร"
    if category not in CATEGORIES:
        return "กรุณาเลือกหมวดหมู่"
    if not isinstance(mfg, date) or not isinstance(exp, date):
        return "กรุณาระบุทั้งวันผลิตและวันหมดอายุตามฉลาก"
    if not (date(1900, 1, 1) <= mfg <= exp <= date(2100, 12, 31)):
        return "วันหมดอายุต้องไม่อยู่ก่อนวันผลิต และวันที่ต้องอยู่ระหว่าง ค.ศ. 1900–2100"
    if not 1 <= quantity <= 999:
        return "จำนวนต้องอยู่ระหว่าง 1–999"
    if storage not in STORAGE:
        return "กรุณาเลือกวิธีจัดเก็บ"
    return None


# ---------- สีและหน้าตา ----------
def font_css():
    result = ""
    for name, weight in [("NotoSansThai-Regular.ttf", 400), ("NotoSansThai-Bold.ttf", 700)]:
        encoded = EMBEDDED_ASSETS.get(name)
        if encoded:
            result += f"@font-face{{font-family:FreshThai;src:url(data:font/ttf;base64,{encoded}) format('truetype');font-weight:{weight};font-display:swap;}}"
    return result


def style():
    st.markdown("<style>" + font_css() + """
    :root {color-scheme:light}
    .stApp {background:#F3F8F0;color:#263B31;}
    .stApp, .stApp input, .stApp textarea, .stApp button, .stApp label,
    .stApp [data-testid="stMarkdownContainer"], .stApp [data-baseweb] {
        font-family:FreshThai,"Noto Sans Thai",Tahoma,Arial,sans-serif;
    }
    [data-testid="stHeader"] {background:transparent;}
    [data-testid="stToolbar"], [data-testid="stDecoration"], #MainMenu, footer {visibility:hidden;}
    .block-container {max-width:940px;padding:2rem 1.6rem 2rem;}
    h1,h2,h3,h4 {font-family:FreshThai,"Noto Sans Thai",Tahoma,sans-serif !important;
        color:#254D35 !important;letter-spacing:-.025em;}
    h1{font-size:2rem!important;line-height:1.3!important}
    h2{font-size:1.4rem!important;line-height:1.5!important}
    h3{font-size:1.13rem!important;line-height:1.5!important}
    [data-testid="stVerticalBlockBorderWrapper"] {border-radius:22px!important;border-color:#D8E6D5!important;background:#FFFFFF;box-shadow:0 5px 15px #3154350B;}
    [data-testid="stVerticalBlockBorderWrapper"] [data-testid="stVerticalBlock"] {gap:.65rem;}
    div[data-testid="stButton"] button,div[data-testid="stFormSubmitButton"] button,
    div[data-testid="stDownloadButton"] button {border-radius:12px;min-height:46px;font-weight:700;transition:background .15s;white-space:normal;}
    button[kind="primary"] {background:#397747!important;border-color:#397747!important;color:white!important;box-shadow:0 4px 9px #39774723;}
    button[kind="primary"]:hover {background:#2E613A!important;border-color:#2E613A!important;}
    button[kind="secondary"] {background:#F8FBF5!important;border-color:#C9DCCC!important;color:#325A3C!important;}
    button[kind="secondary"]:hover {background:#E7F0E2!important;}
    [data-testid="stSegmentedControl"] button {border-radius:11px!important;min-height:42px;font-weight:700;}
    [data-testid="stSegmentedControl"] button[aria-pressed="true"] {background:#DCECDF!important;color:#2C613A!important;border-color:#98BE9D!important;}
    [data-testid="stTextInput"] input,[data-testid="stDateInput"] input,
    [data-testid="stNumberInput"] input,textarea {color:#263B31;}
    [data-baseweb="input"],[data-baseweb="select"]>div,[data-baseweb="textarea"] {border-radius:12px!important;}
    [data-testid="stImage"] img {border-radius:15px;}
    [data-testid="stExpander"] {background:#FFFFFF;border-radius:14px;}
    [data-testid="stAlert"] {border-radius:12px;}
    .brand {display:flex;align-items:center;justify-content:space-between;gap:10px;margin:0 0 .2rem;}
    .wordmark {display:flex;align-items:center;gap:10px;color:#2B643E;font-size:26px;font-weight:700;letter-spacing:-1px;}
    .brand-icon {width:43px;height:43px;border-radius:13px;background:#D9ECDD;display:flex;align-items:center;justify-content:center;font-size:25px;}
    .date {color:#62796A;font-size:12px;white-space:nowrap;}
    .hero {background:linear-gradient(110deg,#E0EFDB,#F3F7E7);border:1px solid #D9E6D3;border-radius:22px;padding:24px 25px;position:relative;overflow:hidden;}
    .hero:after {content:"";width:145px;height:145px;border-radius:50%;background:#D5E8CC;position:absolute;right:-50px;top:-63px;opacity:.8;pointer-events:none;}
    .hero strong {font-size:26px;color:#285437;display:block;line-height:1.5;position:relative;z-index:1}
    .hero p {font-size:14px;color:#48654E;margin:5px 0 0;position:relative;z-index:1}
    .art {width:100%;height:auto;display:block;border-radius:15px;}
    .feature-title {font-weight:700;font-size:20px;color:#284D35;display:flex;align-items:center;gap:9px;margin-top:2px;}
    .feature-desc {color:#62756A;font-size:14px;line-height:1.65;min-height:43px;}
    .pill {display:inline-flex;align-items:center;border-radius:100px;padding:4px 10px;font-size:12px;font-weight:700;}
    .metrics {display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;}
    .metric {padding:14px 12px;border-radius:15px;min-height:104px;}
    .metric b {font-size:28px;line-height:1.5;display:block;}
    .metric span {font-size:12px;font-weight:700;}
    .item {display:flex;gap:13px;align-items:center;margin:2px 0;}
    .item-thumb {width:74px;height:74px;border-radius:13px;flex:0 0 74px;object-fit:cover;background:#E6F0E2;display:flex;align-items:center;justify-content:center;font-size:32px;}
    .item-info {flex:1;min-width:0;overflow-wrap:anywhere;}
    .item-title {font-weight:700;font-size:16px;color:#234A31;line-height:1.6;}
    .item-meta {font-size:12px;color:#687A70;}
    .item-dates {display:flex;flex-wrap:wrap;gap:4px 14px;font-size:12px;color:#516B5A;margin-top:4px;}
    .notice {border-radius:15px;background:#F8E9E4;padding:15px 17px;color:#8D453C;border:1px solid #F0D7D0;}
    .empty {text-align:center;padding:35px 20px;background:#FFFFFF;border-radius:20px;border:1px dashed #CBDDCA;color:#5B7462;}
    .empty-icon {font-size:41px;display:block;margin-bottom:8px;}
    .welcome-copy {text-align:center;margin:2px auto 9px;max-width:460px;}
    .welcome-copy .wordmark {justify-content:center;font-size:39px;line-height:1.4;}
    .welcome-copy .sub {font-weight:700;font-size:17px;color:#42654C;margin:3px 0 9px;}
    .welcome-copy p {font-size:14px;line-height:1.85;color:#687D6D;}
    .fine {font-size:12px;color:#657B6A;line-height:1.8;text-align:center;margin:14px 0 0;}
    @media (max-width:640px) {
      .block-container {padding:1.2rem .9rem 1.4rem;}
      .metrics {grid-template-columns:repeat(2,minmax(0,1fr));}
      .hero {padding:19px 18px;} .hero strong {font-size:23px;}
      .wordmark {font-size:23px;} .date {font-size:11px;}
      .feature-desc {min-height:0;}
      .item-thumb {width:60px;height:60px;flex-basis:60px;}
      .item-dates {font-size:11px;}
      h1{font-size:1.65rem!important}
    }
    </style>""", unsafe_allow_html=True)


def theme_style():
    """High-contrast theme overrides, independent of the device/browser color scheme."""
    dark = st.session_state.get("dark_mode", False)
    if dark:
        css = r"""
        :root { color-scheme: dark !important; }
        .stApp { background:#151D19 !important; color:#F1F5F0 !important; }
        .stApp, .stApp p, .stApp span, .stApp label, .stApp li,
        [data-testid="stMarkdownContainer"], [data-testid="stCaptionContainer"] {
            color:#E7EEE8 !important;
        }
        h1,h2,h3,h4,[data-testid="stHeader"] h1 { color:#F3F7F2 !important; }
        [data-testid="stVerticalBlockBorderWrapper"], [data-testid="stExpander"],
        [data-testid="stForm"], [data-testid="stFileUploader"] section {
            background:#202B25 !important; border-color:#405447 !important; color:#F1F5F0 !important;
        }
        .hero { background:linear-gradient(115deg,#263D30,#29372E) !important; border-color:#49634F !important; }
        .hero strong,.feature-title,.item-title,.wordmark { color:#F0F7EF !important; }
        .hero p,.feature-desc,.item-meta,.item-dates,.date,.welcome-copy p,
        .welcome-copy .sub,.fine { color:#C2D2C5 !important; }
        .empty { background:#202B25 !important; border-color:#526957 !important; color:#DCE9DE !important; }
        .notice { background:#432C29 !important; border-color:#80534B !important; color:#FFE2DA !important; }
        [data-testid="stTextInput"] input,[data-testid="stDateInput"] input,
        [data-testid="stNumberInput"] input,[data-testid="stTextArea"] textarea,
        .stApp input,.stApp textarea {
            background:#18221C !important; color:#FFFFFF !important;
            -webkit-text-fill-color:#FFFFFF !important; border-color:#607967 !important;
            caret-color:#FFFFFF !important;
        }
        [data-baseweb="select"] > div,[data-baseweb="input"],
        [data-baseweb="textarea"] { background:#18221C !important; border-color:#607967 !important; }
        [data-baseweb="select"] *,[data-baseweb="popover"] *,[role="listbox"] * { color:#FFFFFF !important; }
        [data-testid="stRadio"] label,[data-testid="stCheckbox"] label { color:#F0F5F0 !important; }
        div[data-testid="stButton"] button[kind="secondary"],
        div[data-testid="stFormSubmitButton"] button[kind="secondary"] {
            background:#293B30 !important; color:#F3F7F2 !important; border:1px solid #66836D !important;
        }
        button[kind="primary"] { background:#397747 !important; color:#FFFFFF !important; }
        /* Navigation: force readable contrast on the button AND every nested label node. */
        [data-testid="stSegmentedControl"] button,
        [data-testid="stSegmentedControl"] button *,
        [data-testid="stSegmentedControl"] [role="radiogroup"] button,
        [data-testid="stSegmentedControl"] [role="radiogroup"] button * {
            color:#F5FAF5 !important;
            -webkit-text-fill-color:#F5FAF5 !important;
            opacity:1 !important;
            text-shadow:none !important;
        }
        [data-testid="stSegmentedControl"] button {
            background:#293B30 !important;
            border:1px solid #66836D !important;
        }
        [data-testid="stSegmentedControl"] button[aria-pressed="true"],
        [data-testid="stSegmentedControl"] button[aria-checked="true"] {
            background:#397747 !important;
            border-color:#8DBB91 !important;
        }
        [data-testid="stSegmentedControl"] button:hover,
        [data-testid="stSegmentedControl"] button:focus-visible {
            background:#456B4D !important;
            outline:2px solid #B8D8BC !important;
            outline-offset:2px !important;
        }
        [data-testid="stSegmentedControl"] button:disabled,
        [data-testid="stSegmentedControl"] button[disabled] { opacity:1 !important; }
        [data-testid="stAlert"] { color:#FFFFFF !important; }
        [data-testid="stAlert"] p { color:inherit !important; }
        .item-thumb { background:#304438 !important; }
        .pill { color:#263B2D !important; }
        button[kind="primary"] *, [data-testid="stFormSubmitButton"] button[kind="primary"] * { color:#FFFFFF !important; }
        button[kind="secondary"] * { color:#F3F7F2 !important; }
        """
    else:
        css = r"""
        :root { color-scheme: light !important; }
        .stApp { background:#F3F8F0 !important; color:#20392A !important; }
        .stApp p,.stApp span,.stApp label,.stApp li,
        [data-testid="stMarkdownContainer"], [data-testid="stCaptionContainer"] { color:#294735 !important; }
        h1,h2,h3,h4 { color:#214D32 !important; }
        [data-testid="stVerticalBlockBorderWrapper"], [data-testid="stExpander"] {
            background:#FFFFFF !important; border-color:#C7DCC8 !important; color:#20392A !important;
        }
        .hero { background:linear-gradient(110deg,#E0EFDB,#F3F7E7) !important; }
        .hero strong,.feature-title,.item-title,.wordmark { color:#214D32 !important; }
        .hero p,.feature-desc,.item-meta,.item-dates,.date,.welcome-copy p,
        .welcome-copy .sub,.fine { color:#425F4B !important; }
        .empty { background:#FFFFFF !important; color:#355B40 !important; }
        [data-testid="stTextInput"] input,[data-testid="stDateInput"] input,
        [data-testid="stNumberInput"] input,[data-testid="stTextArea"] textarea,
        .stApp input,.stApp textarea {
            background:#FFFFFF !important; color:#172F20 !important;
            -webkit-text-fill-color:#172F20 !important; border-color:#78977E !important;
            caret-color:#172F20 !important;
        }
        [data-baseweb="select"] > div,[data-baseweb="input"],
        [data-baseweb="textarea"] { background:#FFFFFF !important; border-color:#78977E !important; }
        [data-baseweb="select"] *,[data-baseweb="popover"] *,[role="listbox"] * { color:#172F20 !important; }
        [data-testid="stRadio"] label,[data-testid="stCheckbox"] label { color:#20392A !important; }
        div[data-testid="stButton"] button[kind="secondary"] {
            background:#F3F8F0 !important; color:#214D32 !important; border:1px solid #78977E !important;
        }
        [data-testid="stSegmentedControl"] button,
        [data-testid="stSegmentedControl"] button * {
            color:#183B25 !important;
            -webkit-text-fill-color:#183B25 !important;
            opacity:1 !important;
            text-shadow:none !important;
        }
        [data-testid="stSegmentedControl"] button {
            background:#FFFFFF !important;
            border:1px solid #78977E !important;
        }
        [data-testid="stSegmentedControl"] button[aria-pressed="true"],
        [data-testid="stSegmentedControl"] button[aria-checked="true"] {
            background:#DCECDF !important;
            border-color:#397747 !important;
        }
        [data-testid="stSegmentedControl"] button:hover,
        [data-testid="stSegmentedControl"] button:focus-visible {
            background:#CDE3CE !important;
            outline:2px solid #397747 !important;
            outline-offset:2px !important;
        }
        .pill { color:#263B2D !important; }
        button[kind="primary"] *, [data-testid="stFormSubmitButton"] button[kind="primary"] * { color:#FFFFFF !important; }
        button[kind="secondary"] * { color:#214D32 !important; }
        """
    st.markdown("<style>" + css + "</style>", unsafe_allow_html=True)


def password_digest(password: str, salt: str) -> str:
    """Derive a password hash; never store a plaintext password."""
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                               bytes.fromhex(salt), 310_000).hex()


def create_account(username: str, password: str):
    username = username.strip()
    if not re.fullmatch(r"[A-Za-z0-9_ก-๙.-]{3,24}", username):
        return False, "ชื่อผู้ใช้ต้องมี 3–24 ตัวอักษร ใช้ภาษาไทย อังกฤษ ตัวเลข _ . หรือ - ได้"
    if len(password) < 8:
        return False, "รหัสผ่านต้องมีอย่างน้อย 8 ตัวอักษร"
    salt = secrets.token_bytes(16).hex()
    digest = password_digest(password, salt)
    user_id = secrets.token_urlsafe(24)
    try:
        with db() as conn:
            conn.execute("INSERT INTO users (id, username, password_hash, salt) VALUES (?, ?, ?, ?)",
                         (user_id, username, digest, salt))
        return True, user_id
    except sqlite3.IntegrityError:
        return False, "ชื่อผู้ใช้นี้ถูกใช้แล้ว กรุณาเลือกชื่ออื่น"


def authenticate(username: str, password: str):
    with db() as conn:
        user = conn.execute("SELECT * FROM users WHERE username = ? COLLATE NOCASE",
                            (username.strip(),)).fetchone()
    if not user:
        # Perform a dummy derivation to reduce obvious username timing differences.
        password_digest(password, "00112233445566778899aabbccddeeff")
        return None
    candidate = password_digest(password, user["salt"])
    return user if secrets.compare_digest(candidate, user["password_hash"]) else None


def local_login_screen():
    st.markdown("<div style='text-align:center;padding:1.5rem 0 1rem'><div style='font-size:48px'>🌿</div><h1>FreshKeep</h1><p>พื้นที่จัดการอาหารส่วนตัวของคุณ</p></div>", unsafe_allow_html=True)
    login_tab, signup_tab = st.tabs(["เข้าสู่ระบบ", "สมัครสมาชิก"])
    with login_tab:
        with st.container(border=True):
            st.subheader("ยินดีต้อนรับกลับมา")
            with st.form("local_login_form"):
                username = st.text_input("ชื่อผู้ใช้", max_chars=24, placeholder="กรอกชื่อผู้ใช้")
                password = st.text_input("รหัสผ่าน", type="password", placeholder="กรอกรหัสผ่าน")
                submitted = st.form_submit_button("เข้าสู่ระบบ", type="primary", width="stretch")
            if submitted:
                user = authenticate(username, password)
                if user:
                    st.session_state.auth_user_id = user["id"]
                    st.session_state.auth_username = user["username"]
                    st.session_state.owner_id = user["id"]
                    st.session_state.display_name = user["username"]
                    st.rerun()
                else:
                    st.error("ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง")
    with signup_tab:
        with st.container(border=True):
            st.subheader("สร้างบัญชี FreshKeep")
            st.caption("บัญชีใหม่จะมีคลังอาหารส่วนตัวแยกจากผู้ใช้อื่น")
            with st.form("local_signup_form"):
                new_username = st.text_input("ตั้งชื่อผู้ใช้", max_chars=24, placeholder="อย่างน้อย 3 ตัวอักษร")
                new_password = st.text_input("ตั้งรหัสผ่าน", type="password", placeholder="อย่างน้อย 8 ตัวอักษร")
                confirm = st.text_input("ยืนยันรหัสผ่าน", type="password")
                submitted = st.form_submit_button("สมัครสมาชิก", type="primary", width="stretch")
            if submitted:
                if new_password != confirm:
                    st.error("รหัสผ่านและการยืนยันไม่ตรงกัน")
                else:
                    ok, result = create_account(new_username, new_password)
                    if ok:
                        st.session_state.auth_user_id = result
                        st.session_state.auth_username = new_username.strip()
                        st.session_state.owner_id = result
                        st.session_state.display_name = new_username.strip()
                        st.success("สมัครสมาชิกสำเร็จ กำลังเข้าสู่ระบบ")
                        st.rerun()
                    else:
                        st.error(result)
    st.caption("ข้อมูลแต่ละบัญชีจะแยกจากกันโดยอัตโนมัติ · รหัสผ่านถูกแฮชก่อนจัดเก็บ")


def markup(content):
    st.markdown(content, unsafe_allow_html=True)


def artwork(name, fallback):
    img = EMBEDDED_ASSETS.get(name)
    if img:
        # Embedded in HTML so it renders consistently on GitHub/Streamlit Cloud.
        markup(f'<img class="art" alt="{h(fallback)}" src="data:image/png;base64,{img}">')
    else:
        markup(f'<div class="empty"><span class="empty-icon">{h(fallback)}</span></div>')


# ---------- Navigation ----------
def set_initial_state():
    defaults = {
        "page": "welcome", "nav_page": "home", "edit_id": None,
        "form_version": 0, "days": 3, "display_name": "", "flash": "",
        "delete_id": None,
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


def go(page, item_id=None):
    st.session_state.page = page
    st.session_state.nav_page = page if page in NAV else None
    st.session_state.edit_id = item_id
    st.session_state.delete_id = None
    if page in ("add", "edit"):
        st.session_state.form_version += 1


def nav_changed():
    if st.session_state.nav_page:
        go(st.session_state.nav_page)


def render_live_notifications(items):
    """Show persistent in-app expiry alerts and a toast when the alert set changes."""
    days = st.session_state.get("days", 3)
    urgent_items = [
        item for item in items
        if status_of(item["exp"], days)[0] in ("expired", "today", "soon")
    ]
    # Stable signature prevents the toast from repeating on every ordinary rerun.
    signature = tuple(sorted(
        (int(item["id"]), status_of(item["exp"], days)[0]) for item in urgent_items
    ))
    previous = st.session_state.get("_last_alert_signature")
    if signature and signature != previous:
        st.toast(f"มีอาหาร {len(urgent_items)} รายการที่ควรตรวจสอบวันหมดอายุ", icon="🔔")
    st.session_state["_last_alert_signature"] = signature

    if not urgent_items:
        return

    expired = [i for i in urgent_items if status_of(i["exp"], days)[0] == "expired"]
    today = [i for i in urgent_items if status_of(i["exp"], days)[0] == "today"]
    soon = [i for i in urgent_items if status_of(i["exp"], days)[0] == "soon"]
    st.markdown("""<style>
    .fk-live-alert{border:1px solid #B97835;border-left:6px solid #C47A25;border-radius:14px;
      padding:13px 16px;margin:8px 0 14px;background:#FFF4DF;color:#563711;}
    .fk-live-alert strong{color:#563711 !important;font-size:1rem;}
    .fk-live-alert .fk-alert-detail{color:#684B25 !important;font-size:.9rem;line-height:1.7;}
    [data-testid="stAppViewContainer"]:has(.fk-live-alert) .fk-live-alert{display:block;}
    .stApp:has([data-testid="stSegmentedControl"]) .fk-live-alert{max-width:100%;}
    </style>""", unsafe_allow_html=True)
    dark = st.session_state.get("dark_mode", False)
    if dark:
        st.markdown("""<style>
        .fk-live-alert{background:#3B3020 !important;border-color:#D6A45B !important;color:#FFF0D5 !important;}
        .fk-live-alert strong,.fk-live-alert .fk-alert-detail{color:#FFF0D5 !important;}
        </style>""", unsafe_allow_html=True)
    labels = []
    for item in urgent_items[:5]:
        status, detail = status_of(item["exp"], days)
        labels.append(f"• {h(item['name'])} — {STATUS[status][0]} ({h(detail)})")
    if len(urgent_items) > 5:
        labels.append(f"• และอีก {len(urgent_items) - 5} รายการ")
    title_parts = []
    if expired: title_parts.append(f"หมดอายุแล้ว {len(expired)}")
    if today: title_parts.append(f"หมดอายุวันนี้ {len(today)}")
    if soon: title_parts.append(f"ใกล้หมดอายุ {len(soon)}")
    markup('<div class="fk-live-alert"><strong>🔔 แจ้งเตือนวันหมดอายุ · ' + h(" / ".join(title_parts)) + '</strong><div class="fk-alert-detail">' + '<br>'.join(labels) + '</div></div>')
    st.button("ดูรายการแจ้งเตือนทั้งหมด", key="live_alert_open", width="stretch",
              on_click=go, args=("alerts",))


def header():
    left, right = st.columns([4, 1])
    with left:
        markup(f"""<div class="brand"><div class="wordmark"><span class="brand-icon">🌿</span>FreshKeep</div><div class="date">{today_th().strftime("%d/%m/%Y")}</div></div>""")
    with right:
        st.toggle("🌙", key="dark_mode", help="สลับโหมดสว่าง / โหมดมืด")
    st.segmented_control("เมนู", list(NAV), format_func=lambda k: NAV[k],
                         key="nav_page", on_change=nav_changed, label_visibility="collapsed",
                         width="stretch", wrap=True)
    if st.session_state.flash:
        st.success(st.session_state.flash)
        st.session_state.flash = ""


def welcome():
    with st.container(border=True):
        artwork("welcome.png", "🛍️ 🥬 🥛 🍅")
        markup("""
          <div class="welcome-copy">
            <div class="wordmark">FreshKeep 🌿</div>
            <div class="sub">จัดการวันหมดอายุอาหารอย่างชาญฉลาด</div>
            <p>บันทึกวันผลิตและวันหมดอายุจากฉลาก<br>รู้ว่าอะไรใกล้ครบกำหนด เพื่อช่วยลดอาหารที่ถูกทิ้ง</p>
          </div>""")
        st.button("เริ่มต้นใช้งาน  →", type="primary", width="stretch", on_click=go, args=("home",))
    markup('<p class="fine">สำหรับอาหารและผลิตภัณฑ์ที่มีทั้งวันผลิตและวันหมดอายุบนฉลากเท่านั้น</p>')


def status_pill(code, label=None):
    title, bg, fg, icon = STATUS[code]
    return f'<span class="pill" style="background:{bg};color:{fg}">{h(label or title)}</span>'


def metrics(counts):
    cards = []
    for code in ("soon", "today", "fresh", "expired"):
        title, bg, fg, icon = STATUS[code]
        cards.append(f'<div class="metric" style="background:{bg};color:{fg}"><span>{icon} {title}</span><b>{counts[code]}</b><span>รายการ</span></div>')
    markup('<div class="metrics">' + ''.join(cards) + '</div>')


def feature(image, title, desc, pill, page, button_label, primary=False):
    with st.container(border=True):
        artwork(image, title)
        markup(f'<div class="feature-title">{h(title)}</div><div class="feature-desc">{h(desc)}</div>{pill}')
        st.button(button_label, key=f"feature_{page}", width="stretch",
                  type="primary" if primary else "secondary", on_click=go, args=(page,))


def item_card(item, prefix):
    code, remaining = status_of(item["exp"], st.session_state.days)
    if item["photo"]:
        data = base64.b64encode(item["photo"]).decode("ascii")
        thumb = f'<img alt="ภาพอาหาร" class="item-thumb" src="data:image/jpeg;base64,{data}">'
    else:
        thumb = f'<div class="item-thumb">{ICONS.get(item["category"], "📦")}</div>'
    with st.container(border=True):
        markup(f"""
          <div class="item">{thumb}
            <div class="item-info">
              <div class="item-title">{h(item["name"])}</div>
              <div class="item-meta">{h(item["category"])} · {item["quantity"]} ชิ้น · {h(item["storage"])}</div>
              <div class="item-dates"><span>ผลิต {fmt_date(item["mfg"])}</span><span>หมดอายุ {fmt_date(item["exp"])}</span></div>
              <div style="margin-top:7px">{status_pill(code)} <span class="item-meta">{h(remaining)}</span></div>
            </div>
          </div>""")
        if item["note"]:
            st.caption("หมายเหตุ: " + item["note"])
        st.button("ดูและแก้ไขข้อมูล  →", key=f"{prefix}_{item['id']}", width="stretch",
                  on_click=go, args=("edit", item["id"]))


def home(items):
    counts = count_status(items, st.session_state.days)
    name = st.session_state.display_name.strip()
    greet = f"สวัสดี, {name}!" if name else "สวัสดีค่ะ!"
    markup(f'<div class="hero"><strong>{h(greet)} 👋</strong><p>วันนี้อยากจัดการอะไรในครัวของเราดี?</p></div>')
    kitchen, add = st.columns(2, gap="medium")
    with kitchen:
        urgent = sum(counts[k] for k in ("soon", "today", "expired"))
        feature("kitchen.png", "ครัวของฉัน", "ดูและจัดการอาหารที่บันทึกไว้ทั้งหมด",
                status_pill("fresh", f"{len(items)} รายการ") + " " + status_pill("soon", f"{urgent} รายการที่ควรตรวจสอบ"),
                "kitchen", "เปิดคลังอาหาร  →")
    with add:
        feature("add.png", "เพิ่มรายการใหม่", "บันทึกวันผลิตและวันหมดอายุจากฉลากอาหาร",
                status_pill("fresh", "บันทึกด้วยตนเอง · แนบรูปได้"),
                "add", "เพิ่มรายการอาหาร  +", primary=True)
    st.subheader("ภาพรวมอาหาร")
    metrics(counts)
    st.subheader("อาหารที่ควรตรวจสอบ")
    urgent_items = [x for x in items if status_of(x["exp"], st.session_state.days)[0] != "fresh"]
    if not urgent_items:
        empty("ยังไม่มีอาหารที่ต้องแจ้งเตือน", "🌱")
    else:
        for item in urgent_items[:3]:
            item_card(item, "home")
        st.button("ดูการแจ้งเตือนทั้งหมด", width="stretch", on_click=go, args=("alerts",))


def empty(message, icon="🧺"):
    markup(f'<div class="empty"><span class="empty-icon">{icon}</span>{h(message)}</div>')


def kitchen_page(items):
    st.title("ครัวของฉัน")
    st.caption(f"{len(items)} รายการที่บันทึกไว้ · จัดเรียงตามวันหมดอายุ")
    st.button("＋ เพิ่มรายการอาหาร", type="primary", width="stretch", on_click=go, args=("add",))
    query = st.text_input("ค้นหาอาหาร", placeholder="เช่น นม ข้าวสาร น้ำผลไม้", key="search")
    c1, c2 = st.columns(2)
    category = c1.selectbox("หมวดหมู่", ["ทุกหมวดหมู่"] + CATEGORIES, key="category_filter")
    status = c2.selectbox("สถานะ", ["ทุกสถานะ"] + list(STATUS), format_func=lambda x: STATUS[x][0] if x in STATUS else x, key="status_filter")
    filtered = [i for i in items if
                (query.strip().casefold() in i["name"].casefold()) and
                (category == "ทุกหมวดหมู่" or i["category"] == category) and
                (status == "ทุกสถานะ" or status_of(i["exp"], st.session_state.days)[0] == status)]
    st.caption(f"พบ {len(filtered)} รายการ")
    if not filtered:
        empty("ไม่พบรายการอาหาร" if items else "ยังไม่มีรายการอาหาร ลองเพิ่มรายการแรก")
    for i in filtered:
        item_card(i, "kitchen")


def alerts_page(items):
    st.title("การแจ้งเตือน")
    counts = count_status(items, st.session_state.days)
    urgent = counts["expired"] + counts["today"] + counts["soon"]
    if urgent:
        markup(f'<div class="notice"><b>⚠ มีอาหาร {urgent} รายการที่ควรตรวจสอบ</b><br>ตรวจสอบวันหมดอายุที่ระบุบนฉลากของอาหารแต่ละรายการ</div>')
    else:
        st.success("ไม่มีรายการที่ครบกำหนดหรือใกล้ครบกำหนด")
    metrics(counts)
    default = "urgent"
    options = ["urgent", "expired", "today", "soon", "fresh", "all"]
    choice = st.selectbox("แสดงรายการ", options, index=0,
                          format_func=lambda x: {"urgent": "รายการที่ควรตรวจสอบ", "all": "ทั้งหมด"}.get(x, STATUS.get(x, ("",))[0]))
    filtered = [i for i in items if choice == "all" or
                (choice == "urgent" and status_of(i["exp"], st.session_state.days)[0] != "fresh") or
                status_of(i["exp"], st.session_state.days)[0] == choice]
    if not filtered:
        empty("ไม่มีรายการในสถานะนี้", "🔔")
    for i in filtered:
        item_card(i, "alerts")
    st.caption(f"ระบบตรวจสอบวันหมดอายุตามวันที่ประเทศไทย และแสดงแถบแจ้งเตือนบนหน้าเว็บเมื่อมีรายการเข้าเงื่อนไข {st.session_state.days} วัน")


def form_page(edit=False):
    item_id = st.session_state.edit_id if edit else None
    item = get_item(item_id, st.session_state.owner_id) if edit else None
    if edit and item is None:
        st.warning("ไม่พบรายการนี้ อาจมีการลบรายการไปแล้ว")
        st.button("กลับไปคลังอาหาร", on_click=go, args=("kitchen",))
        return
    st.button("← กลับไปคลังอาหาร", type="tertiary", on_click=go, args=("kitchen",))
    st.title("ตรวจสอบและแก้ไขข้อมูล" if edit else "เพิ่มรายการใหม่")
    st.caption("ใช้เฉพาะผลิตภัณฑ์ที่มีวันผลิตและวันหมดอายุระบุบนฉลากจริง ไม่ต้องประมาณวันที่เอง")
    key = f"item_form_{st.session_state.form_version}"
    if item and item["photo"]:
        st.image(item["photo"], width=180, caption="รูปที่บันทึกไว้")
    with st.container(border=True):
        photo_mode = st.radio("ภาพฉลากหรือสินค้า (ไม่บังคับ)", ["ไม่เพิ่มรูป", "อัปโหลดรูป", "ถ่ายรูป"],
                              horizontal=True, key=key+"_photo_mode")
        upload = None
        if photo_mode == "อัปโหลดรูป":
            upload = st.file_uploader("เลือกรูปภาพ JPG, PNG หรือ WEBP", type=["jpg", "jpeg", "png", "webp"], key=key+"_upload", max_upload_size=5)
        elif photo_mode == "ถ่ายรูป":
            upload = st.camera_input("ถ่ายภาพฉลากอาหาร", key=key+"_camera")
        if upload:
            st.caption("กรอกข้อมูลวันที่จากฉลากด้วยตนเอง ระบบยังไม่อ่านข้อความหรือบาร์โค้ดอัตโนมัติ")
        remove_photo = st.checkbox("ลบรูปเดิม", key=key+"_remove") if item and item["photo"] and upload is None else False
        with st.form(key, border=False, clear_on_submit=False):
            name = st.text_input("ชื่ออาหาร *", value=item["name"] if item else "", placeholder="เช่น นมพาสเจอร์ไรส์ 200 มล.", max_chars=100)
            category = st.selectbox("หมวดหมู่ *", CATEGORIES, index=CATEGORIES.index(item["category"]) if item else None, placeholder="เลือกหมวดหมู่")
            d1, d2 = st.columns(2)
            mfg = d1.date_input("วันผลิต (MFG) *", value=date.fromisoformat(item["mfg"]) if item else None, min_value=date(1900, 1, 1), max_value=date(2100, 12, 31), format="DD/MM/YYYY")
            exp = d2.date_input("วันหมดอายุ (EXP) *", value=date.fromisoformat(item["exp"]) if item else None, min_value=date(1900, 1, 1), max_value=date(2100, 12, 31), format="DD/MM/YYYY")
            st.caption("กรอกวันที่เป็นปี ค.ศ. ตามฉลาก หากฉลากเป็น พ.ศ. ให้ลบ 543 ก่อน")
            quantity = st.number_input("จำนวน (ชิ้น/แพ็ก)", min_value=1, max_value=999, value=item["quantity"] if item else 1, step=1)
            storage = st.selectbox("วิธีจัดเก็บตามฉลาก", STORAGE, index=STORAGE.index(item["storage"]) if item else 0)
            note = st.text_area("หมายเหตุเพิ่มเติม", value=item["note"] if item else "", max_chars=400, placeholder="เช่น ขนาดบรรจุ หรือข้อความเพิ่มเติมบนฉลาก")
            submitted = st.form_submit_button("บันทึกข้อมูล  ✓", type="primary", width="stretch")
        if submitted:
            error = validate_values(name, category, mfg, exp, quantity, storage)
            if error:
                st.error(error)
            else:
                try:
                    photo = photo_bytes(upload) if upload is not None else (item["photo"] if item and not remove_photo else None)
                    save_item(dict(name=name.strip(), category=category, mfg=mfg.isoformat(), exp=exp.isoformat(),
                                   quantity=int(quantity), storage=storage, note=note.strip(), photo=photo), st.session_state.owner_id, item_id)
                    st.session_state.flash = "บันทึกข้อมูลเรียบร้อยแล้ว"
                    # The navigation widget has already rendered. Defer its update.
                    st.session_state.pending_page = "kitchen"
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))
    if edit and item:
        st.divider()
        if st.button("ลบรายการนี้", width="stretch", key="request_delete"):
            st.session_state.delete_id = item["id"]
        if st.session_state.delete_id == item["id"]:
            st.warning(f"ยืนยันการลบ “{item['name']}” หรือไม่? การลบนี้ไม่สามารถย้อนกลับได้")
            confirm, cancel = st.columns(2)
            if confirm.button("ยืนยันลบ", type="primary", width="stretch"):
                delete_item(item["id"], st.session_state.owner_id)
                st.session_state.flash = "ลบรายการแล้ว"
                st.session_state.pending_page = "kitchen"
                st.rerun()
            if cancel.button("ยกเลิก", width="stretch"):
                st.session_state.delete_id = None
                st.rerun()


# ---------- ส่งออก/นำเข้าข้อมูล ----------
CSV_FIELDS = ["name", "category", "mfg", "exp", "quantity", "storage", "note"]


def export_csv(items):
    target = io.StringIO()
    writer = csv.DictWriter(target, fieldnames=CSV_FIELDS)
    writer.writeheader()
    for i in items:
        writer.writerow({k: i[k] for k in CSV_FIELDS})
    return target.getvalue().encode("utf-8-sig")


def import_csv(upload, owner_id):
    raw = upload.getvalue()
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("ไฟล์ CSV ขนาดเกิน 2 MB")
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    if reader.fieldnames is None or not set(CSV_FIELDS).issubset(reader.fieldnames):
        raise ValueError("รูปแบบไฟล์ไม่ถูกต้อง กรุณาใช้ไฟล์ที่ส่งออกจาก FreshKeep")
    rows = []
    for line, r in enumerate(reader, 2):
        if len(rows) >= 2000:
            raise ValueError("นำเข้าได้ครั้งละไม่เกิน 2,000 รายการ")
        try:
            mfg, exp = date.fromisoformat(r["mfg"]), date.fromisoformat(r["exp"])
            quantity = int(r["quantity"])
            error = validate_values(r["name"], r["category"], mfg, exp, quantity, r["storage"])
            if error:
                raise ValueError(error)
            note = r["note"] or ""
            if len(note) > 400:
                raise ValueError("หมายเหตุยาวเกิน 400 ตัวอักษร")
            rows.append((r["name"].strip(), r["category"], mfg.isoformat(), exp.isoformat(), quantity, r["storage"], note))
        except (TypeError, ValueError, KeyError) as exc:
            raise ValueError(f"แถว {line}: ข้อมูลไม่ถูกต้อง ({exc})")
    added = 0
    with db() as conn:
        for row in rows:
            exists = conn.execute("""
                SELECT 1 FROM items WHERE owner_id=? AND name=? AND category=? AND mfg=? AND exp=?
                       AND quantity=? AND storage=? AND note=? LIMIT 1
            """, (owner_id,) + row).fetchone()
            if not exists:
                conn.execute("""
                    INSERT INTO items (owner_id, name, category, mfg, exp, quantity, storage, note)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (owner_id,) + row)
                added += 1
    return added, len(rows) - added


def settings_page(items):
    st.title("ตั้งค่า")
    with st.container(border=True):
        st.subheader("บัญชีผู้ใช้")
        st.write(f"ชื่อผู้ใช้: **{h(st.session_state.get('auth_username', ''))}**")
        st.caption("รายการอาหารในคลังนี้เป็นข้อมูลส่วนตัวของบัญชีที่กำลังใช้งาน")
        if st.button("ออกจากระบบ", width="stretch"):
            for key in ("auth_user_id", "auth_username", "owner_id", "user_email", "display_name"):
                st.session_state.pop(key, None)
            st.session_state.page = "welcome"
            st.rerun()
    with st.container(border=True):
        st.subheader("การแสดงผล")
        st.write("ธีมปัจจุบัน: **" + ("โหมดมืด 🌙" if st.session_state.dark_mode else "โหมดสว่าง ☀️") + "**")
        st.caption("ใช้ปุ่มสลับธีมบริเวณส่วนบนของเว็บไซต์ ธีมนี้ควบคุมจาก FreshKeep โดยตรง ไม่ขึ้นกับโหมดสีของอุปกรณ์")
    with st.container(border=True):
        st.subheader("การใช้งาน")
        if "_display_name" not in st.session_state:
            st.session_state._display_name = st.session_state.display_name
        if "_days" not in st.session_state:
            st.session_state._days = st.session_state.days
        st.text_input("ชื่อสำหรับคำทักทาย (ไม่บังคับ)", key="_display_name", max_chars=40,
                      on_change=lambda: st.session_state.update(display_name=st.session_state._display_name))
        st.slider("แจ้งเตือนก่อนวันหมดอายุ (วัน)", min_value=1, max_value=30, step=1, key="_days",
                  on_change=lambda: st.session_state.update(days=st.session_state._days))
        st.caption("ชื่อและช่วงแจ้งเตือนจำไว้ในเซสชันนี้เท่านั้น")
    with st.container(border=True):
        st.subheader("สำรองข้อมูล")
        st.download_button("ดาวน์โหลดรายการอาหาร (.csv)", data=export_csv(items),
                           file_name="freshkeep_backup.csv", mime="text/csv", width="stretch")
        upload = st.file_uploader("นำเข้าไฟล์สำรอง FreshKeep (.csv)", type=["csv"], max_upload_size=2, key="backup")
        st.caption("นำเข้าจะเพิ่มรายการใหม่โดยข้ามแถวที่ตรงกับรายการเดิม ไม่ลบข้อมูลเดิม และไฟล์ CSV ไม่รวมรูปถ่าย")
        if st.button("นำเข้าข้อมูล", width="stretch", disabled=upload is None):
            try:
                added, skipped = import_csv(upload, st.session_state.owner_id)
                st.success(f"นำเข้า {added} รายการ ข้ามรายการเดิม {skipped} รายการ")
            except (ValueError, UnicodeError, csv.Error) as exc:
                st.error(f"นำเข้าไม่สำเร็จ: {exc}")
    with st.container(border=True):
        st.subheader("เกี่ยวกับ FreshKeep")
        st.markdown("ติดตามวันผลิตและวันหมดอายุที่ระบุบนฉลากเท่านั้น ไม่ใช่เครื่องยืนยันว่าอาหารปลอดภัยหรือยังรับประทานได้")
        st.caption("ข้อมูลถูกแยกตามบัญชีผู้ใช้ในฐานข้อมูล SQLite หากรันบน Streamlit Community Cloud ควรสำรอง CSV ไว้ เพราะไฟล์อาจหายเมื่อมีการสร้างระบบใหม่")



# ---------- รูปประกอบและฟอนต์ฝังในไฟล์ (ไม่ต้องแก้ไขส่วนนี้) ----------
# ภาพประกอบวาดใหม่สำหรับ FreshKeep; ฟอนต์ Noto Sans Thai ใช้ SIL OFL 1.1
# ดูข้อความลิขสิทธิ์และสัญญาอนุญาตด้านล่าง
EMBEDDED_ASSETS = {
    "NotoSansThai-Bold.ttf": (
        "AAEAAAASAQAABAAgRFNJRwAAAAEAAJOUAAAACEdERUYL3wtcAACGBAAAAOpHUE9T5pp2agAAhvAAAAi8R1NVQhLiJ3sAAI+sAAAD6E9TLzKK+A"
        "d0AAABqAAAAGBjbWFwmj4uJwAABDgAAAFKY3Z0IAexB6wAABQ4AAAAOGZwZ21iLvt7AAAFhAAADgxnYXNwAAAAEAAAhfwAAAAIZ2x5Zrph6psA"
        "ABWMAABjMGhlYWQPaaxBAAABLAAAADZoaGVhBNICLgAAAWQAAAAkaG10eNC2vtAAAAIIAAACMGxvY2HLJLH4AAAUcAAAARptYXhwApQPtQAAAY"
        "gAAAAgbmFtZZpYwDMAAHi8AAAGiHBvc3Sys8M9AAB/RAAABrhwcmVwaUjHnAAAE5AAAACnAAEAAAACAAB57JPvXw889QAHA+gAAAAA05bSQQAA"
        "AADcC5bQ/SD+QAOKBA0AAQAGAAIAAAAAAAAAAQAABCX+PgAAA9D9IP+TA4oAAQAAAAAAAAAAAAAAAAAAAIwAAQAAAIwAwAAQAD0AAwACAGAAqA"
        "CNAAABBQ4MAAIAAgAEAlgCvAAFAAACigJYAAAASwKKAlgAAAFeADIBTgAAAgsIAgQFBAICBIEAAGMAACAAAAAAAAAAAABHT09HASAAACXMBCX+"
        "PgAABCUBwgABAAAAAAAAAiwCygAAACAAAgJYAF4BBAAAAAAAAAM7AA0CRQBDAnoARgIvACcCVwAtAm8ASwOfADcCfQAWAn0AFgJ6ADACNwAvAi"
        "oALwKrAEsCzgAfAoQAPAIZAC8CbgBPAlQAMAFCAB4BQgAeAlAALQKSAEYCWQAnAoYARgJ/ACsDigAyAnAANwGzABQCxQAfAsQAHwJXACcCfQAW"
        "An0AFgPQABYAAP5GAAD9IAAA/rsAAP3wAAD+8gAA/yEAAP5gAAD/MAAA/qMAAP3WAAD+fQAA/eQAAP7sAAD+PAAA/Z4AAP60AAD+JAAA/acCfQ"
        "A9AoYATwEEAAACOwAFAAD+zgAA/fwAAP7OAAD+LwAA/s4AAP4uAAD+zgAA/i8AAP6WAAD99gIlAC8DqQA3AoYARgJRADACFQAqAh8ADQAA/xkA"
        "AP8aAtcAHwKqAEsCfQAWAnsARgIGACICcQA3AnEANwPEADcBZgAoAbMAFAKCAFUBWwAAAVIAFwGz/s4BVQBVAAD95wAA/YEAAP3nAAD9gQFdAB"
        "AAAP8AAAD/CgAA/ecAAP2BAAD96AAA/YEAAP5VAAD+XQLuAC8CDgAYAqMARgKTAEYCWwAnAloAJwEEAAAAAP7kAAD9/gAA/wICigAnA64ANAKE"
        "AE0CPAApAjwAKQIvADECcQA3AjYALwAA/ggCfQAWAn0AFgKOADQChAA1ANkADgDaAAwAAAAAAAD/6wAA/5MCUgAwAgIAJAAA/t8CbgA3A6kANw"
        "OQADcCNwAvAAAAAgAAAAMAAAAUAAMAAQAAABQABAE2AAAAHgAQAAMADgAAAA0AIAAtAKACvALXAwMDMQ46DlsgDSAQJcz//wAAAAAADQAgAC0A"
        "oAK8AtcDAwMxDgEOPyALIBAlzP//AAL/9ABP/+j/mf3E/ar9ePz0AAAAAOB34AbauQABAAAAAAAAAAAAAAAAAAAAAAAAAAwAfgAAAAAAAAAAAB"
        "0AFwAZABoAGAAbADoABgAIAAcAbQAJAIkACgB8AHYAcwB0AEYADAB+AHkAdQB4AEcABQBQAE4ADwBNABAATwA4AIgAUQBSACEAIgCGAGwAawBu"
        "ABMAHwBIABQASgBVAC0AVgBaAFwAXgBjAGUAYQBnAEsABABbAFcAYABZAFgAHgA3ADUAKgAvADIAJwBwADsAhwARAIsASQB/AHoAEgAOAGoAaQ"
        "ANAEUAAwAcAACwACwgsABVWEVZICBLuAAOUUuwBlNaWLA0G7AoWWBmIIpVWLACJWG5CAAIAGNjI2IbISGwAFmwAEMjRLIAAQBDYEItsAEssCBg"
        "Zi2wAiwjISMhLbADLCBkswMUFQBCQ7ATQyBgYEKxAhRDQrElA0OwAkNUeCCwDCOwAkNDYWSwBFB4sgICAkNgQrAhZRwhsAJDQ7IOFQFCHCCwAk"
        "MjQrITARNDYEIjsABQWGVZshYBAkNgQi2wBCywAyuwFUNYIyEjIbAWQ0MjsABQWGVZGyBkILDAULAEJlqyKAENQ0VjRbAGRVghsAMlWVJbWCEj"
        "IRuKWCCwUFBYIbBAWRsgsDhQWCGwOFlZILEBDUNFY0VhZLAoUFghsQENQ0VjRSCwMFBYIbAwWRsgsMBQWCBmIIqKYSCwClBYYBsgsCBQWCGwCm"
        "AbILA2UFghsDZgG2BZWVkbsAIlsAxDY7AAUliwAEuwClBYIbAMQxtLsB5QWCGwHkthuBAAY7AMQ2O4BQBiWVlkYVmwAStZWSOwAFBYZVlZIGSw"
        "FkMjQlktsAUsIEUgsAQlYWQgsAdDUFiwByNCsAgjQhshIVmwAWAtsAYsIyEjIbADKyBksQdiQiCwCCNCsAZFWBuxAQ1DRWOxAQ1DsAFgRWOwBS"
        "ohILAIQyCKIIqwASuxMAUlsAQmUVhgUBthUllYI1khWSCwQFNYsAErGyGwQFkjsABQWGVZLbAHLLAJQyuyAAIAQ2BCLbAILLAJI0IjILAAI0Jh"
        "sAJiZrABY7ABYLAHKi2wCSwgIEUgsA5DY7gEAGIgsABQWLBAYFlmsAFjYESwAWAtsAossgkOAENFQiohsgABAENgQi2wCyywAEMjRLIAAQBDYE"
        "ItsAwsICBFILABKyOwAEOwBCVgIEWKI2EgZCCwIFBYIbAAG7AwUFiwIBuwQFlZI7AAUFhlWbADJSNhRESwAWAtsA0sICBFILABKyOwAEOwBCVg"
        "IEWKI2EgZLAkUFiwABuwQFkjsABQWGVZsAMlI2FERLABYC2wDiwgsAAjQrMNDAADRVBYIRsjIVkqIS2wDyyxAgJFsGRhRC2wECywAWAgILAPQ0"
        "qwAFBYILAPI0JZsBBDSrAAUlggsBAjQlktsBEsILAQYmawAWMguAQAY4ojYbARQ2AgimAgsBEjQiMtsBIsS1RYsQRkRFkksA1lI3gtsBMsS1FY"
        "S1NYsQRkRFkbIVkksBNlI3gtsBQssQASQ1VYsRISQ7ABYUKwEStZsABDsAIlQrEPAiVCsRACJUKwARYjILADJVBYsQEAQ2CwBCVCioogiiNhsB"
        "AqISOwAWEgiiNhsBAqIRuxAQBDYLACJUKwAiVhsBAqIVmwD0NHsBBDR2CwAmIgsABQWLBAYFlmsAFjILAOQ2O4BABiILAAUFiwQGBZZrABY2Cx"
        "AAATI0SwAUOwAD6yAQEBQ2BCLbAVLACxAAJFVFiwEiNCIEWwDiNCsA0jsAFgQiBgtxgYAQARABMAQkJCimAgsBQjQrABYbEUCCuwiysbIlktsB"
        "YssQAVKy2wFyyxARUrLbAYLLECFSstsBkssQMVKy2wGiyxBBUrLbAbLLEFFSstsBwssQYVKy2wHSyxBxUrLbAeLLEIFSstsB8ssQkVKy2wKywj"
        "ILAQYmawAWOwBmBLVFgjIC6wAV0bISFZLbAsLCMgsBBiZrABY7AWYEtUWCMgLrABcRshIVktsC0sIyCwEGJmsAFjsCZgS1RYIyAusAFyGyEhWS"
        "2wICwAsA8rsQACRVRYsBIjQiBFsA4jQrANI7ABYEIgYLABYbUYGAEAEQBCQopgsRQIK7CLKxsiWS2wISyxACArLbAiLLEBICstsCMssQIgKy2w"
        "JCyxAyArLbAlLLEEICstsCYssQUgKy2wJyyxBiArLbAoLLEHICstsCkssQggKy2wKiyxCSArLbAuLCA8sAFgLbAvLCBgsBhgIEMjsAFgQ7ACJW"
        "GwAWCwLiohLbAwLLAvK7AvKi2wMSwgIEcgILAOQ2O4BABiILAAUFiwQGBZZrABY2AjYTgjIIpVWCBHICCwDkNjuAQAYiCwAFBYsEBgWWawAWNg"
        "I2E4GyFZLbAyLACxAAJFVFixDgZFQrABFrAxKrEFARVFWDBZGyJZLbAzLACwDyuxAAJFVFixDgZFQrABFrAxKrEFARVFWDBZGyJZLbA0LCA1sA"
        "FgLbA1LACxDgZFQrABRWO4BABiILAAUFiwQGBZZrABY7ABK7AOQ2O4BABiILAAUFiwQGBZZrABY7ABK7AAFrQAAAAAAEQ+IzixNAEVKiEtsDYs"
        "IDwgRyCwDkNjuAQAYiCwAFBYsEBgWWawAWNgsABDYTgtsDcsLhc8LbA4LCA8IEcgsA5DY7gEAGIgsABQWLBAYFlmsAFjYLAAQ2GwAUNjOC2wOS"
        "yxAgAWJSAuIEewACNCsAIlSYqKRyNHI2EgWGIbIVmwASNCsjgBARUUKi2wOiywABawFyNCsAQlsAQlRyNHI2GxDABCsAtDK2WKLiMgIDyKOC2w"
        "OyywABawFyNCsAQlsAQlIC5HI0cjYSCwBiNCsQwAQrALQysgsGBQWCCwQFFYswQgBSAbswQmBRpZQkIjILAKQyCKI0cjRyNhI0ZgsAZDsAJiIL"
        "AAUFiwQGBZZrABY2AgsAErIIqKYSCwBENgZCOwBUNhZFBYsARDYRuwBUNgWbADJbACYiCwAFBYsEBgWWawAWNhIyAgsAQmI0ZhOBsjsApDRrAC"
        "JbAKQ0cjRyNhYCCwBkOwAmIgsABQWLBAYFlmsAFjYCMgsAErI7AGQ2CwASuwBSVhsAUlsAJiILAAUFiwQGBZZrABY7AEJmEgsAQlYGQjsAMlYG"
        "RQWCEbIyFZIyAgsAQmI0ZhOFktsDwssAAWsBcjQiAgILAFJiAuRyNHI2EjPDgtsD0ssAAWsBcjQiCwCiNCICAgRiNHsAErI2E4LbA+LLAAFrAX"
        "I0KwAyWwAiVHI0cjYbAAVFguIDwjIRuwAiWwAiVHI0cjYSCwBSWwBCVHI0cjYbAGJbAFJUmwAiVhuQgACABjYyMgWGIbIVljuAQAYiCwAFBYsE"
        "BgWWawAWNgIy4jICA8ijgjIVktsD8ssAAWsBcjQiCwCkMgLkcjRyNhIGCwIGBmsAJiILAAUFiwQGBZZrABYyMgIDyKOC2wQCwjIC5GsAIlRrAX"
        "Q1hQG1JZWCA8WS6xMAEUKy2wQSwjIC5GsAIlRrAXQ1hSG1BZWCA8WS6xMAEUKy2wQiwjIC5GsAIlRrAXQ1hQG1JZWCA8WSMgLkawAiVGsBdDWF"
        "IbUFlYIDxZLrEwARQrLbBDLLA6KyMgLkawAiVGsBdDWFAbUllYIDxZLrEwARQrLbBELLA7K4ogIDywBiNCijgjIC5GsAIlRrAXQ1hQG1JZWCA8"
        "WS6xMAEUK7AGQy6wMCstsEUssAAWsAQlsAQmICAgRiNHYbAMI0IuRyNHI2GwC0MrIyA8IC4jOLEwARQrLbBGLLEKBCVCsAAWsAQlsAQlIC5HI0"
        "cjYSCwBiNCsQwAQrALQysgsGBQWCCwQFFYswQgBSAbswQmBRpZQkIjIEewBkOwAmIgsABQWLBAYFlmsAFjYCCwASsgiophILAEQ2BkI7AFQ2Fk"
        "UFiwBENhG7AFQ2BZsAMlsAJiILAAUFiwQGBZZrABY2GwAiVGYTgjIDwjOBshICBGI0ewASsjYTghWbEwARQrLbBHLLEAOisusTABFCstsEgssQ"
        "A7KyEjICA8sAYjQiM4sTABFCuwBkMusDArLbBJLLAAFSBHsAAjQrIAAQEVFBMusDYqLbBKLLAAFSBHsAAjQrIAAQEVFBMusDYqLbBLLLEAARQT"
        "sDcqLbBMLLA5Ki2wTSywABZFIyAuIEaKI2E4sTABFCstsE4ssAojQrBNKy2wTyyyAABGKy2wUCyyAAFGKy2wUSyyAQBGKy2wUiyyAQFGKy2wUy"
        "yyAABHKy2wVCyyAAFHKy2wVSyyAQBHKy2wViyyAQFHKy2wVyyzAAAAQystsFgsswABAEMrLbBZLLMBAABDKy2wWiyzAQEAQystsFssswAAAUMr"
        "LbBcLLMAAQFDKy2wXSyzAQABQystsF4sswEBAUMrLbBfLLIAAEUrLbBgLLIAAUUrLbBhLLIBAEUrLbBiLLIBAUUrLbBjLLIAAEgrLbBkLLIAAU"
        "grLbBlLLIBAEgrLbBmLLIBAUgrLbBnLLMAAABEKy2waCyzAAEARCstsGksswEAAEQrLbBqLLMBAQBEKy2wayyzAAABRCstsGwsswABAUQrLbBt"
        "LLMBAAFEKy2wbiyzAQEBRCstsG8ssQA8Ky6xMAEUKy2wcCyxADwrsEArLbBxLLEAPCuwQSstsHIssAAWsQA8K7BCKy2wcyyxATwrsEArLbB0LL"
        "EBPCuwQSstsHUssAAWsQE8K7BCKy2wdiyxAD0rLrEwARQrLbB3LLEAPSuwQCstsHgssQA9K7BBKy2weSyxAD0rsEIrLbB6LLEBPSuwQCstsHss"
        "sQE9K7BBKy2wfCyxAT0rsEIrLbB9LLEAPisusTABFCstsH4ssQA+K7BAKy2wfyyxAD4rsEErLbCALLEAPiuwQistsIEssQE+K7BAKy2wgiyxAT"
        "4rsEErLbCDLLEBPiuwQistsIQssQA/Ky6xMAEUKy2whSyxAD8rsEArLbCGLLEAPyuwQSstsIcssQA/K7BCKy2wiCyxAT8rsEArLbCJLLEBPyuw"
        "QSstsIossQE/K7BCKy2wiyyyCwADRVBYsAYbsgQCA0VYIyEbIVlZQiuwCGWwAyRQeLEFARVFWDBZLQBLuADIUlixAQGOWbABuQgACABjcLEAB0"
        "KyFQEAKrEAB0KzDAkBCiqxAAdCsxUHAQoqsQAIQroDQAABAAsqsQAJQroAQAABAAsquQADAABEsSQBiFFYsECIWLkAAwBkRLEoAYhRWLgIAIhY"
        "uQADAABEWRuxJwGIUVi6CIAAAQRAiGNUWLkAAwAARFlZWVlZsw4HAQ4quAH/hbAEjbECAESzBWQGAEREAAAAAAAAAAAAAAAAAAAAAAAAAAAAAJ"
        "YAlgB3AHcCJP/zAukDP/8s/zT/8wIx//MC6QNN/yz/NP/zAAAAKgAqACoA6gFyAaIB+AKQAxwEBAR6BQwFiAYEBsQHOAeYB+wIeAi4CRYJMglO"
        "CcQKOAqcCvQLmAx8DNYNCA2iDlIO3g88D5oQDhAuEEoQeBC0EN4Q/hEmEUIRchG6EhQSUhKoEy4TxBReFLQVAhVeFcAVwBYwFnIWfBaIFpIWnh"
        "aoFrQWvhbKFtQXkBh2GNgZKBmCGf4aKBo4GpAbIhu6G+wcQByeHPwdch28HfweCB5IHp4eqh7YHv4fLB9oH6of6iAgIDAgkiEWIVohpiH8Igwi"
        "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"
        "4BAC8tKScjIRsaFxUTEhAOCggFBAA1ATULBxYrBSImNREzERQWMzI2NTU0IyIGByMmJiMiFRQWMzI2NxcGBiMiJjU0NjMyFhczNjMyFhUVFAYG"
        "AUiRgo0/SUo2FQ0JAiYBCg0WDBEFDQcWDR4TNkAxNBooCQMTPiw9MnINemoBcf6bOkZGPWskFRMTFTIYGwMESggKSUU9SRQXKzM+hUdoNwAAAA"
        "EADgHVANECygAIACexBmREQBwCAQEAAAFXAgEBAQBfAAABAE8AAAAIAAgUAwYXK7EGAEQTFwYGByM2NjfKBw0tF3IOGQcCygs1fjc7hjQAAQAM"
        "APQAzgEyAAMAILEGZERAFQABAAABVwABAQBfAAABAE8REAIGGCuxBgBENyM1M87CwvQ+AAAB/+v/ewAVAnQAAwAXQBQAAAEAhQIBAQF2AAAAAw"
        "ADEQMGFysHETMRFSqFAvn9BwAB/5P/ewBtArIADgAhQB4NDAsKCQgHBgUEAwIBDQBKAQEAAHYAAAAOAA4CBhYrBxEHJzcnNxc3FwcXBycRFT4a"
        "UlIaU1MaUlIaPoUCnD4bUlEbU1MbUVIbPv1kABAAMAAqAiICHAALABcAIwAvADsARwBTAF8AawB3AIMAjwCbAKcAswC/APRA8QABIAEABwEAaQ"
        "UBAyIEIQMCBgMCaQkBByQIIwMGCwcGaQ0BCyYMJQMKDwsKaREBDygQJwMOEw8OaRUBEyoUKQMSFxMSaRkBFywYKwMWHxcWaQAfGh4fWR0BGy4c"
        "LQMaHhsaaQAfHx5hLwEeHx5RtbSpqJ2ckZCFhHl4bWxhYFVUSUg9PDEwJSQZGA0MAQC7ubS/tb+vraizqbOjoZynnaeXlZCbkZuLiYSPhY9/fX"
        "iDeYNzcWx3bXdnZWBrYWtbWVRfVV9PTUhTSVNDQTxHPUc3NTA7MTsrKSQvJS8fHRgjGSMTEQwXDRcHBQALAQswBhYrASImNTQ2MzIWFRQGByIm"
        "NTQ2MzIWFRQGMyImNTQ2MzIWFRQGFyImNTQ2MzIWFRQGISImNTQ2MzIWFRQGByImNTQ2MzIWFRQGISImNTQ2MzIWFRQGBSImNTQ2MzIWFRQGIS"
        "ImNTQ2MzIWFRQGBSImNTQ2MzIWFRQGISImNTQ2MzIWFRQGBSImNTQ2MzIWFRQGISImNTQ2MzIWFRQGByImNTQ2MzIWFRQGMyImNTQ2MzIWFRQG"
        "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"
        "BSImNTQ2MzIWFRQGJzI1NCYjIgYVFAEbc3l5c3R5eXRcLi4uLg2Cb3R8fHRvgnGARDs7RIAAAAAPALoAAwABBAkAAABeAAAAAwABBAkAAQAcAF"
        "4AAwABBAkAAgAIAHoAAwABBAkAAwA4AIIAAwABBAkABAAmALoAAwABBAkABQCwAOAAAwABBAkABgAiAZAAAwABBAkABwBEAbIAAwABBAkACAAq"
        "AfYAAwABBAkACQAoAiAAAwABBAkACgBCAkgAAwABBAkACwA+AooAAwABBAkADAA8AsgAAwABBAkADQKWAwQAAwABBAkADgA0BZoAQwBvAHAAeQ"
        "ByAGkAZwBoAHQAIAAyADAAMQA2ACAARwBvAG8AZwBsAGUAIABJAG4AYwAuACAAQQBsAGwAIABSAGkAZwBoAHQAcwAgAFIAZQBzAGUAcgB2AGUA"
        "ZAAuAE4AbwB0AG8AIABTAGEAbgBzACAAVABoAGEAaQBCAG8AbABkADIALgAwADAAMAA7AEcATwBPAEcAOwBOAG8AdABvAFMAYQBuAHMAVABoAG"
        "EAaQAtAEIAbwBsAGQATgBvAHQAbwAgAFMAYQBuAHMAIABUAGgAYQBpACAAQgBvAGwAZABWAGUAcgBzAGkAbwBuACAAMgAuADAAMAAwADsAIAB0"
        "AHQAZgBhAHUAdABvAGgAaQBuAHQAIAAoAHYAMQAuADgALgAzACkAIAAtAGwAIAA4ACAALQByACAANQAwACAALQBHACAAMgAwADAAIAAtAHgAIA"
        "AxADQAIAAtAEQAIAB0AGgAYQBpACAALQBmACAAbgBvAG4AZQAgAC0AYQAgAHEAcwBxACAALQBYACAAIgAiAE4AbwB0AG8AUwBhAG4AcwBUAGgA"
        "YQBpAC0AQgBvAGwAZABOAG8AdABvACAAaQBzACAAYQAgAHQAcgBhAGQAZQBtAGEAcgBrACAAbwBmACAARwBvAG8AZwBsAGUAIABJAG4AYwAuAE"
        "0AbwBuAG8AdAB5AHAAZQAgAEkAbQBhAGcAaQBuAGcAIABJAG4AYwAuAE0AbwBuAG8AdAB5AHAAZQAgAEQAZQBzAGkAZwBuACAAVABlAGEAbQBE"
        "AGUAcwBpAGcAbgBlAGQAIABiAHkAIABNAG8AbgBvAHQAeQBwAGUAIABkAGUAcwBpAGcAbgAgAHQAZQBhAG0ALgBoAHQAdABwADoALwAvAHcAdw"
        "B3AC4AZwBvAG8AZwBsAGUALgBjAG8AbQAvAGcAZQB0AC8AbgBvAHQAbwAvAGgAdAB0AHAAOgAvAC8AdwB3AHcALgBtAG8AbgBvAHQAeQBwAGUA"
        "LgBjAG8AbQAvAHMAdAB1AGQAaQBvAFQAaABpAHMAIABGAG8AbgB0ACAAUwBvAGYAdAB3AGEAcgBlACAAaQBzACAAbABpAGMAZQBuAHMAZQBkAC"
        "AAdQBuAGQAZQByACAAdABoAGUAIABTAEkATAAgAE8AcABlAG4AIABGAG8AbgB0ACAATABpAGMAZQBuAHMAZQAsACAAVgBlAHIAcwBpAG8AbgAg"
        "ADEALgAxAC4AIABUAGgAaQBzACAARgBvAG4AdAAgAFMAbwBmAHQAdwBhAHIAZQAgAGkAcwAgAGQAaQBzAHQAcgBpAGIAdQB0AGUAZAAgAG8Abg"
        "AgAGEAbgAgACIAQQBTACAASQBTACIAIABCAEEAUwBJAFMALAAgAFcASQBUAEgATwBVAFQAIABXAEEAUgBSAEEATgBUAEkARQBTACAATwBSACAA"
        "QwBPAE4ARABJAFQASQBPAE4AUwAgAE8ARgAgAEEATgBZACAASwBJAE4ARAAsACAAZQBpAHQAaABlAHIAIABlAHgAcAByAGUAcwBzACAAbwByAC"
        "AAaQBtAHAAbABpAGUAZAAuACAAUwBlAGUAIAB0AGgAZQAgAFMASQBMACAATwBwAGUAbgAgAEYAbwBuAHQAIABMAGkAYwBlAG4AcwBlACAAZgBv"
        "AHIAIAB0AGgAZQAgAHMAcABlAGMAaQBmAGkAYwAgAGwAYQBuAGcAdQBhAGcAZQAsACAAcABlAHIAbQBpAHMAcwBpAG8AbgBzACAAYQBuAGQAIA"
        "BsAGkAbQBpAHQAYQB0AGkAbwBuAHMAIABnAG8AdgBlAHIAbgBpAG4AZwAgAHkAbwB1AHIAIAB1AHMAZQAgAG8AZgAgAHQAaABpAHMAIABGAG8A"
        "bgB0ACAAUwBvAGYAdAB3AGEAcgBlAC4AaAB0AHQAcAA6AC8ALwBzAGMAcgBpAHAAdABzAC4AcwBpAGwALgBvAHIAZwAvAE8ARgBMAAIAAAAAAA"
        "D/nAAyAAAAAAAAAAAAAAAAAAAAAAAAAAAAjAAAAQIBAwEEAQUBBgEHAQgBCQEKAQsBDAENAQ4BDwEQAREBEgETARQBFQAQARYBFwEYARkBGgEb"
        "ARwBHQEeAR8BIAEhASIBIwEkASUBJgEnASgBKQEqASsBLAEtAS4BLwEwATEBMgEzATQBNQE2ATcBOAE5AToBOwE8AT0BPgE/AUABQQFCAUMBRA"
        "FFAUYBRwFIAUkBSgFLAUwBTQFOAU8BUAFRAVIBUwFUAVUBVgFXAVgBWQFaAVsBXAFdAV4BXwFgAWEBYgFjAWQBZQFmAWcBaAFpAWoBawFsAW0B"
        "bgADAW8BcAFxAXIBcwF0AXUBdgF3AXgBeQF6AXsBfAF9AX4BfwGAAYEBggGDAYQBhQGGAYcBiAGJAYoCQ1IETlVMTAd1bmkwRTVBB3VuaTBFM0"
        "YHdW5pMEUxQQd1bmkwRTA4B3VuaTBFMEEHdW5pMEUwOQd1bmkwRTBDB3VuaTBFMEUNdW5pMEUwRS5zaG9ydAd1bmkwRTE0B3VuaTBFNTgHdW5p"
        "MEU1NQd1bmkwRTFEB3VuaTBFMUYHdW5pMEU0Rgd1bmkwRTU0B3VuaTBFMkIHdW5pMEUyRQd1bmkyMDEwB3VuaTBFMDIHdW5pMEUwNQd1bmkwRT"
        "AzB3VuaTBFMDQHdW5pMEUwNgd1bmkwRTVCB3VuaTBFMDEHdW5pMEU0NQd1bmkwRTJDDXVuaTBFMkMuc2hvcnQHdW5pMEUyNQd1bmkwRTI2DXVu"
        "aTBFMjYuc2hvcnQLdW5pMEUyNjBFNDUHdW5pMDMzMQt1bmkwMzMxLmFsdAd1bmkwRTRCDnVuaTBFNEIubmFycm93DXVuaTBFNEIuc21hbGwHdW"
        "5pMEU0OA51bmkwRTQ4Lm5hcnJvdw11bmkwRTQ4LnNtYWxsB3VuaTBFMzEOdW5pMEUzMS5uYXJyb3cHdW5pMEU0OQ51bmkwRTQ5Lm5hcnJvdw11"
        "bmkwRTQ5LnNtYWxsB3VuaTBFNEEOdW5pMEU0QS5uYXJyb3cNdW5pMEU0QS5zbWFsbAd1bmkwRTQ3DnVuaTBFNDcubmFycm93B3VuaTBFNDYHdW"
        "5pMEUyMQd1bmkwMEEwB3VuaTBFMDcHdW5pMEU0RA51bmkwRTRELm5hcnJvdxhuaWtoYWhpdF9tYWlDaGF0dGF3YXRoYWkfbmlraGFoaXRfbWFp"
        "Q2hhdHRhd2F0aGFpLm5hcnJvdxJuaWtoYWhpdF9tYWlFa3RoYWkZbmlraGFoaXRfbWFpRWt0aGFpLm5hcnJvdxNuaWtoYWhpdF9tYWlUaG90aG"
        "FpGm5pa2hhaGl0X21haVRob3RoYWkubmFycm93E25pa2hhaGl0X21haVRyaXRoYWkabmlraGFoaXRfbWFpVHJpdGhhaS5uYXJyb3cHdW5pMEU1"
        "OQd1bmkwRTEzB3VuaTBFMTkHdW5pMEUyRAd1bmkwRTUxB3VuaTBFMkYHdW5pMEUzQQ11bmkwRTNBLnNtYWxsB3VuaTBFMUUHdW5pMEUxQwd1bm"
        "kwRTIwB3VuaTBFMUIHdW5pMEUyMwd1bmkwRTI0DXVuaTBFMjQuc2hvcnQLdW5pMEUyNDBFNDUHdW5pMEUzMAd1bmkwRTMyB3VuaTBFNDEHdW5p"
        "MEU0NAd1bmkwRTQzB3VuaTBFMzMHdW5pMEU0MAd1bmkwRTM0DnVuaTBFMzQubmFycm93B3VuaTBFMzUOdW5pMEUzNS5uYXJyb3cHdW5pMEU0Mg"
        "d1bmkwRTM4DXVuaTBFMzguc21hbGwHdW5pMEUzNg51bmkwRTM2Lm5hcnJvdwd1bmkwRTM3DnVuaTBFMzcubmFycm93B3VuaTBFMzkNdW5pMEUz"
        "OS5zbWFsbAd1bmkwRTU3B3VuaTBFNTYHdW5pMEUyOQd1bmkwRTI4B3VuaTBFMEIHdW5pMEUyQQd1bmkwRTRDDnVuaTBFNEMubmFycm93DXVuaT"
        "BFNEMuc21hbGwHdW5pMEUxMQd1bmkwRTEyB3VuaTBFMTcHdW5pMEUxMAx1bmkwRTEwLmxlc3MHdW5pMEUxOAd1bmkwRTE2B3VuaTBFNTMJdGls"
        "ZGVjb21iB3VuaTBFMEYNdW5pMEUwRi5zaG9ydAd1bmkwRTE1B3VuaTBFNTIHdW5pMDJCQwd1bmkwMkQ3B3VuaTIwMEIHdW5pMjAwQwd1bmkyMD"
        "BEB3VuaTI1Q0MHdW5pMEUyNwd1bmkwRTRFB3VuaTBFMjIHdW5pMEUwRAx1bmkwRTBELmxlc3MHdW5pMEU1MAABAAH//wAPAAEAAgAOAAAAAAAA"
        "AJwAAgAXAAUADAABAA8AEAABABMAFAABABcAGwABAB0AHQABAB8AIwABACUANgADADgAOAABADoAOgABADsARAADAEYASAABAEsATAADAE0AUw"
        "ABAFwAXwADAGEAaAADAGsAbgABAHAAcgADAHMAeQABAHsAewADAHwAfgABAIUAhgABAIcAhwADAIgAigABAAEAAgAAAAwAAAAgAAEACAAlACYA"
        "SwBMAGEAYgBnAGgAAgAHACcANgAAADsAPAAQAFwAXwASAGMAZgAWAHAAcgAaAHsAewAdAIcAhwAeAAAAAQAAAAoAKABQAAJERkxUAA50aGFpAA"
        "4ABAAAAAD//wADAAAAAQACAANrZXJuABRtYXJrABpta21rACAAAAABAAAAAAABAAEAAAACAAIAAwAEAAoBtgXYBooAAgAIAAIACgB8AAEAHgAE"
        "AAAACgA2ADYAPABsAFYAVgBWAFYAVgBsAAEACgAOABIARQBJAFcAWABZAFsAYACLAAEADf/2AAYADf/2AA7/9gAS//YASf/2AGoACgCL//YABQ"
        "A6/+QAUf/8AHj/8gCG//wAiP/uAAEAav/sAAIARAAEAAAAVgBmAAIADQAA//n/4P/5//b/8v/2//kAAP/2//z//P/6AAAAAAAAAAAAAAAAAAAA"
        "AP/2AAAAAAAAAAAAAQAHAA4AEgBXAFgAWQBbAGAAAQAOAAUAAQAAAAAAAAABAAIAIQAFAAUAAwAGAAYABwAHAAcAAgAIAAgAAwAJAAkAAQAMAA"
        "wABgAQABAABQAUABQACgAXABcAAgAYABgABAAZABkAAgAaABoABAAbABsACQAfAB8ABQAhACEACwBGAEYAAQBHAEcADABIAEgACgBJAEkACABN"
        "AE0ABQBQAFAAAwBSAFQAAQBrAGsAAwBsAGwABABtAG0AAgBuAG4ACwBzAHMACQB0AHQABgB2AHcABwB5AHkAAQB+AH4ABgCJAIoAAQCLAIsACA"
        "AEAAAAAQAIAAEADABAAAIAngE8AAIACAAlADYAAAA7ADwAEgBLAEwAFABcAF8AFgBhAGgAGgBwAHIAIgB7AHsAJQCHAIcAJgACAA8ABQAMAAAA"
        "DwAQAAgAEwAUAAoAFwAbAAwAHQAdABEAHwAjABIAOAA4ABcAOgA6ABgARgBIABkATQBTABwAawBuACMAcwB5ACcAfAB+AC4AhQCGADEAiACKAD"
        "MAJwAAA9gAAAPeAAEFMAABBR4AAQXaAAEFMAABBSQAAQXaAAEFMAABBSQAAQUwAAEFJAABBdoAAQUwAAEFHgABBdoAAQUwAAEFHgABBTAAAQUk"
        "AAAD8AAAA+QAAQUwAAEFJAABBRgAAQUeAAAD8AAAA+oAAQUwAAEFHgABBTAAAQUkAAAD8AAAA/YAAQUwAAEFKgABBdoAAQUwAAEFMAA2AdwA2g"
        "JaAOAA5gDsAPIA+AD+AQQCfgKEAooCkAEiAQoBygEQARYBHAEiASgBLgE0AToBQAFGAUwBUgFYAV4BZAJyAWoCcgH6AXAAAAF2AXwCJAGCAn4C"
        "kAKKAYgBjgGUAZoBoAGmAswB1gGsAbIBuAG+AcQBygHQAdYCwAHcAeIB6AHuAfQB+gIAAgYCDAISAkgCwAIYAh4CJAIqAjACNgI8AkICSALAAk"
        "4CVAJaAmACZgJsAnICeAJ+AoQCigKQApYCnAKiAqgCrgK0AroCwALGAswC0gLYAAECNAIYAAEB5gIYAAEB+gAAAAECIAIWAAECKgAAAAECIAIY"
        "AAEDRAAAAAEDWQIYAAECHwIYAAEBoAIYAAECWAAAAAEBzQIYAAECNAAAAAECFwIYAAEB4QAAAAEB+AIYAAEB9gAAAAECCgIYAAECSwABAAECOw"
        "IYAAEB+QAAAAECEwIYAAECQAABAAECMAIYAAECOQIYAAECVgAAAAECVwAAAAECbQIYAAECBwIYAAECHgIaAAECMAAAAAECRQIYAAEBsgAAAAEB"
        "3gIYAAEDWgAAAAECNwIYAAEB0gAAAAEB/wIYAAECWgAAAAECkAIYAAECWwAAAAECWwIYAAECNwAAAAECGgAAAAEBcAIYAAEBrgAAAAEBwgIYAA"
        "ECK/8+AAECGgIYAAECK/9SAAECHgIYAAECKAAAAAECRgIYAAEB/wAAAAECJQIXAAECEQAAAAECEQIYAAECRQAAAAECLwIYAAEDXgAAAAEDcwIY"
        "AAECPgAAAAEB/v8+AAEB9QIYAAEBvgAAAAECBQIYAAEB0AAAAAEB8QIYAAECKwAAAAECGwIYAAECN/8+AAECKQIYAAECN/9SAAECHQIYAAECSQ"
        "AAAAECMQIYAAECIgAAAAECIgIYAAEBjQAAAAEBygIYAAECDQAAAAECJwIYAAEDM/9VAAEDWgIYAAEDPgAAAAEDSgIYAAYAEAABAAoAAAABAAwA"
        "IAABADAAdgABAAgAJQAmAEsATABhAGIAZwBoAAEABgBLAEwAYQBiAGcAaAAIAAAAIgAAACgAAAA6AAAALgAAADoAAAA0AAAAOgAAAEAAAf/gAA"
        "AAAf/LAAAAAf+y/1MAAf+6/1IAAf+xAAAAAf+6/1MABgAOABQAGgAgACYALAAB/7H/KgAB/7L+gQAB/7H+8QAB/7r+OgAB/7H+9wAB/7v+OgAG"
        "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"
        "AAAA"
    ),
    "NotoSansThai-Regular.ttf": (
        "AAEAAAASAQAABAAgRFNJRwAAAAEAAJNoAAAACEdERUYL3wtcAACF5AAAAOpHUE9T/QU8OQAAhtAAAAiwR1NVQhLiJ3sAAI+AAAAD6E9TLzKJzA"
        "R4AAABqAAAAGBjbWFwmj4uJwAABDgAAAFKY3Z0IAdeB1wAABQ4AAAAOGZwZ21iLvt7AAAFhAAADgxnYXNwAAAAEAAAhdwAAAAIZ2x5ZmAXPN8A"
        "ABWMAABi9mhlYWQPaaw/AAABLAAAADZoaGVhBNMCDQAAAWQAAAAkaG10eMcrx8kAAAIIAAACMGxvY2G+PaSOAAAUcAAAARptYXhwApQPtQAAAY"
        "gAAAAgbmFtZZx4xGUAAHiEAAAGoHBvc3Sys8M9AAB/JAAABrhwcmVwaUjHnAAAE5AAAACnAAEAAAACAAAtTGxjXw889QAHA+gAAAAA05bSQQAA"
        "AADcC5bb/U3+TwNeA/EAAAAGAAIAAAAAAAAAAQAABCX+PgAAA6/9Tf+TA14AAQAAAAAAAAAAAAAAAAAAAIwAAQAAAIwAwAAQAD0AAwACAGAAqA"
        "CNAAABBQ4MAAIAAgAEAjwBkAAFAAACigJYAAAASwKKAlgAAAFeADIBTgAAAgsFAgQFBAICBIEAAGMAACAAAAAAAAAAAABHT09HAUAAACXMBCX+"
        "PgAABCUBwgABAAAAAAAAAiwCygAAACAAAgJYAF4BBAAAAAAAAAL/ABICSABPAlwAUQIUACYCJgA2AlwAUQOKAEICWwATAlsAEwJoADwCNQA6Ah"
        "wAOgKMAFYCqgApAlMAPAIbADoCSwBZAjAAPAFCACgBQgAoAiMANgJtAFECJQAsAmYAUQJWACwDaAAxAlgAQgGWAAoCnAApAokAKQI7ADECWwAT"
        "AlsAEwOvABMAAP5uAAD9TQAA/sQAAP41AAD/HgAA/04AAP6oAAD/UwAA/rUAAP4PAAD+kAAA/g0AAP71AAD+WwAA/dMAAP7eAAD+QQAA/dcCUw"
        "BOAmYAWQEEAAACGQAAAAD+9AAA/kMAAP70AAD+VQAA/vQAAP5UAAD+2AAA/jkAAP7BAAD+IQH4ADoDjQBCAmUAUQI+ADwCIQA1AgcAEgAA/zIA"
        "AP89ArcAKQKIAFYCWwATAl0AUQHoACgCWgBCAloAQgOuAEIBUgAnAZYACgI4AGABMP/zASEAEwGW/vQBJwBgAAD9/gAA/cIAAP3+AAD9wgE0AA"
        "kAAP8lAAD/LgAA/f4AAP3CAAD9/gAA/cIAAP58AAD+hALQADoCCAAPAoAAUQJ0AFECLAAsAjwAMQEEAAAAAP7zAAD+LgAA/xECcgAsA4cAPwJh"
        "AFQCIwAiAiMAIgIgAD8CWgBCAi8AOgAA/iwCWwATAlsAEwJ8AD8CZQA7AK8ACwDaAAwAAAAAAAD/6wAA/5MCUgAwAewAJgAA/vICUgBEA40AQg"
        "N7AEICOgA6AAAAAgAAAAMAAAAUAAMAAQAAABQABAE2AAAAHgAQAAMADgAAAA0AIAAtAKACvALXAwMDMQ46DlsgDSAQJcz//wAAAAAADQAgAC0A"
        "oAK8AtcDAwMxDgEOPyALIBAlzP//AAL/9ABP/+j/mf3E/ar9ePz0AAAAAOB34AbauQABAAAAAAAAAAAAAAAAAAAAAAAAAAwAfgAAAAAAAAAAAB"
        "0AFwAZABoAGAAbADoABgAIAAcAbQAJAIkACgB8AHYAcwB0AEYADAB+AHkAdQB4AEcABQBQAE4ADwBNABAATwA4AIgAUQBSACEAIgCGAGwAawBu"
        "ABMAHwBIABQASgBVAC0AVgBaAFwAXgBjAGUAYQBnAEsABABbAFcAYABZAFgAHgA3ADUAKgAvADIAJwBwADsAhwARAIsASQB/AHoAEgAOAGoAaQ"
        "ANAEUAAwAcAACwACwgsABVWEVZICBLuAAOUUuwBlNaWLA0G7AoWWBmIIpVWLACJWG5CAAIAGNjI2IbISGwAFmwAEMjRLIAAQBDYEItsAEssCBg"
        "Zi2wAiwjISMhLbADLCBkswMUFQBCQ7ATQyBgYEKxAhRDQrElA0OwAkNUeCCwDCOwAkNDYWSwBFB4sgICAkNgQrAhZRwhsAJDQ7IOFQFCHCCwAk"
        "MjQrITARNDYEIjsABQWGVZshYBAkNgQi2wBCywAyuwFUNYIyEjIbAWQ0MjsABQWGVZGyBkILDAULAEJlqyKAENQ0VjRbAGRVghsAMlWVJbWCEj"
        "IRuKWCCwUFBYIbBAWRsgsDhQWCGwOFlZILEBDUNFY0VhZLAoUFghsQENQ0VjRSCwMFBYIbAwWRsgsMBQWCBmIIqKYSCwClBYYBsgsCBQWCGwCm"
        "AbILA2UFghsDZgG2BZWVkbsAIlsAxDY7AAUliwAEuwClBYIbAMQxtLsB5QWCGwHkthuBAAY7AMQ2O4BQBiWVlkYVmwAStZWSOwAFBYZVlZIGSw"
        "FkMjQlktsAUsIEUgsAQlYWQgsAdDUFiwByNCsAgjQhshIVmwAWAtsAYsIyEjIbADKyBksQdiQiCwCCNCsAZFWBuxAQ1DRWOxAQ1DsAFgRWOwBS"
        "ohILAIQyCKIIqwASuxMAUlsAQmUVhgUBthUllYI1khWSCwQFNYsAErGyGwQFkjsABQWGVZLbAHLLAJQyuyAAIAQ2BCLbAILLAJI0IjILAAI0Jh"
        "sAJiZrABY7ABYLAHKi2wCSwgIEUgsA5DY7gEAGIgsABQWLBAYFlmsAFjYESwAWAtsAossgkOAENFQiohsgABAENgQi2wCyywAEMjRLIAAQBDYE"
        "ItsAwsICBFILABKyOwAEOwBCVgIEWKI2EgZCCwIFBYIbAAG7AwUFiwIBuwQFlZI7AAUFhlWbADJSNhRESwAWAtsA0sICBFILABKyOwAEOwBCVg"
        "IEWKI2EgZLAkUFiwABuwQFkjsABQWGVZsAMlI2FERLABYC2wDiwgsAAjQrMNDAADRVBYIRsjIVkqIS2wDyyxAgJFsGRhRC2wECywAWAgILAPQ0"
        "qwAFBYILAPI0JZsBBDSrAAUlggsBAjQlktsBEsILAQYmawAWMguAQAY4ojYbARQ2AgimAgsBEjQiMtsBIsS1RYsQRkRFkksA1lI3gtsBMsS1FY"
        "S1NYsQRkRFkbIVkksBNlI3gtsBQssQASQ1VYsRISQ7ABYUKwEStZsABDsAIlQrEPAiVCsRACJUKwARYjILADJVBYsQEAQ2CwBCVCioogiiNhsB"
        "AqISOwAWEgiiNhsBAqIRuxAQBDYLACJUKwAiVhsBAqIVmwD0NHsBBDR2CwAmIgsABQWLBAYFlmsAFjILAOQ2O4BABiILAAUFiwQGBZZrABY2Cx"
        "AAATI0SwAUOwAD6yAQEBQ2BCLbAVLACxAAJFVFiwEiNCIEWwDiNCsA0jsAFgQiBgtxgYAQARABMAQkJCimAgsBQjQrABYbEUCCuwiysbIlktsB"
        "YssQAVKy2wFyyxARUrLbAYLLECFSstsBkssQMVKy2wGiyxBBUrLbAbLLEFFSstsBwssQYVKy2wHSyxBxUrLbAeLLEIFSstsB8ssQkVKy2wKywj"
        "ILAQYmawAWOwBmBLVFgjIC6wAV0bISFZLbAsLCMgsBBiZrABY7AWYEtUWCMgLrABcRshIVktsC0sIyCwEGJmsAFjsCZgS1RYIyAusAFyGyEhWS"
        "2wICwAsA8rsQACRVRYsBIjQiBFsA4jQrANI7ABYEIgYLABYbUYGAEAEQBCQopgsRQIK7CLKxsiWS2wISyxACArLbAiLLEBICstsCMssQIgKy2w"
        "JCyxAyArLbAlLLEEICstsCYssQUgKy2wJyyxBiArLbAoLLEHICstsCkssQggKy2wKiyxCSArLbAuLCA8sAFgLbAvLCBgsBhgIEMjsAFgQ7ACJW"
        "GwAWCwLiohLbAwLLAvK7AvKi2wMSwgIEcgILAOQ2O4BABiILAAUFiwQGBZZrABY2AjYTgjIIpVWCBHICCwDkNjuAQAYiCwAFBYsEBgWWawAWNg"
        "I2E4GyFZLbAyLACxAAJFVFixDgZFQrABFrAxKrEFARVFWDBZGyJZLbAzLACwDyuxAAJFVFixDgZFQrABFrAxKrEFARVFWDBZGyJZLbA0LCA1sA"
        "FgLbA1LACxDgZFQrABRWO4BABiILAAUFiwQGBZZrABY7ABK7AOQ2O4BABiILAAUFiwQGBZZrABY7ABK7AAFrQAAAAAAEQ+IzixNAEVKiEtsDYs"
        "IDwgRyCwDkNjuAQAYiCwAFBYsEBgWWawAWNgsABDYTgtsDcsLhc8LbA4LCA8IEcgsA5DY7gEAGIgsABQWLBAYFlmsAFjYLAAQ2GwAUNjOC2wOS"
        "yxAgAWJSAuIEewACNCsAIlSYqKRyNHI2EgWGIbIVmwASNCsjgBARUUKi2wOiywABawFyNCsAQlsAQlRyNHI2GxDABCsAtDK2WKLiMgIDyKOC2w"
        "OyywABawFyNCsAQlsAQlIC5HI0cjYSCwBiNCsQwAQrALQysgsGBQWCCwQFFYswQgBSAbswQmBRpZQkIjILAKQyCKI0cjRyNhI0ZgsAZDsAJiIL"
        "AAUFiwQGBZZrABY2AgsAErIIqKYSCwBENgZCOwBUNhZFBYsARDYRuwBUNgWbADJbACYiCwAFBYsEBgWWawAWNhIyAgsAQmI0ZhOBsjsApDRrAC"
        "JbAKQ0cjRyNhYCCwBkOwAmIgsABQWLBAYFlmsAFjYCMgsAErI7AGQ2CwASuwBSVhsAUlsAJiILAAUFiwQGBZZrABY7AEJmEgsAQlYGQjsAMlYG"
        "RQWCEbIyFZIyAgsAQmI0ZhOFktsDwssAAWsBcjQiAgILAFJiAuRyNHI2EjPDgtsD0ssAAWsBcjQiCwCiNCICAgRiNHsAErI2E4LbA+LLAAFrAX"
        "I0KwAyWwAiVHI0cjYbAAVFguIDwjIRuwAiWwAiVHI0cjYSCwBSWwBCVHI0cjYbAGJbAFJUmwAiVhuQgACABjYyMgWGIbIVljuAQAYiCwAFBYsE"
        "BgWWawAWNgIy4jICA8ijgjIVktsD8ssAAWsBcjQiCwCkMgLkcjRyNhIGCwIGBmsAJiILAAUFiwQGBZZrABYyMgIDyKOC2wQCwjIC5GsAIlRrAX"
        "Q1hQG1JZWCA8WS6xMAEUKy2wQSwjIC5GsAIlRrAXQ1hSG1BZWCA8WS6xMAEUKy2wQiwjIC5GsAIlRrAXQ1hQG1JZWCA8WSMgLkawAiVGsBdDWF"
        "IbUFlYIDxZLrEwARQrLbBDLLA6KyMgLkawAiVGsBdDWFAbUllYIDxZLrEwARQrLbBELLA7K4ogIDywBiNCijgjIC5GsAIlRrAXQ1hQG1JZWCA8"
        "WS6xMAEUK7AGQy6wMCstsEUssAAWsAQlsAQmICAgRiNHYbAMI0IuRyNHI2GwC0MrIyA8IC4jOLEwARQrLbBGLLEKBCVCsAAWsAQlsAQlIC5HI0"
        "cjYSCwBiNCsQwAQrALQysgsGBQWCCwQFFYswQgBSAbswQmBRpZQkIjIEewBkOwAmIgsABQWLBAYFlmsAFjYCCwASsgiophILAEQ2BkI7AFQ2Fk"
        "UFiwBENhG7AFQ2BZsAMlsAJiILAAUFiwQGBZZrABY2GwAiVGYTgjIDwjOBshICBGI0ewASsjYTghWbEwARQrLbBHLLEAOisusTABFCstsEgssQ"
        "A7KyEjICA8sAYjQiM4sTABFCuwBkMusDArLbBJLLAAFSBHsAAjQrIAAQEVFBMusDYqLbBKLLAAFSBHsAAjQrIAAQEVFBMusDYqLbBLLLEAARQT"
        "sDcqLbBMLLA5Ki2wTSywABZFIyAuIEaKI2E4sTABFCstsE4ssAojQrBNKy2wTyyyAABGKy2wUCyyAAFGKy2wUSyyAQBGKy2wUiyyAQFGKy2wUy"
        "yyAABHKy2wVCyyAAFHKy2wVSyyAQBHKy2wViyyAQFHKy2wVyyzAAAAQystsFgsswABAEMrLbBZLLMBAABDKy2wWiyzAQEAQystsFssswAAAUMr"
        "LbBcLLMAAQFDKy2wXSyzAQABQystsF4sswEBAUMrLbBfLLIAAEUrLbBgLLIAAUUrLbBhLLIBAEUrLbBiLLIBAUUrLbBjLLIAAEgrLbBkLLIAAU"
        "grLbBlLLIBAEgrLbBmLLIBAUgrLbBnLLMAAABEKy2waCyzAAEARCstsGksswEAAEQrLbBqLLMBAQBEKy2wayyzAAABRCstsGwsswABAUQrLbBt"
        "LLMBAAFEKy2wbiyzAQEBRCstsG8ssQA8Ky6xMAEUKy2wcCyxADwrsEArLbBxLLEAPCuwQSstsHIssAAWsQA8K7BCKy2wcyyxATwrsEArLbB0LL"
        "EBPCuwQSstsHUssAAWsQE8K7BCKy2wdiyxAD0rLrEwARQrLbB3LLEAPSuwQCstsHgssQA9K7BBKy2weSyxAD0rsEIrLbB6LLEBPSuwQCstsHss"
        "sQE9K7BBKy2wfCyxAT0rsEIrLbB9LLEAPisusTABFCstsH4ssQA+K7BAKy2wfyyxAD4rsEErLbCALLEAPiuwQistsIEssQE+K7BAKy2wgiyxAT"
        "4rsEErLbCDLLEBPiuwQistsIQssQA/Ky6xMAEUKy2whSyxAD8rsEArLbCGLLEAPyuwQSstsIcssQA/K7BCKy2wiCyxAT8rsEArLbCJLLEBPyuw"
        "QSstsIossQE/K7BCKy2wiyyyCwADRVBYsAYbsgQCA0VYIyEbIVlZQiuwCGWwAyRQeLEFARVFWDBZLQBLuADIUlixAQGOWbABuQgACABjcLEAB0"
        "KyFQEAKrEAB0KzDAkBCiqxAAdCsxUHAQoqsQAIQroDQAABAAsqsQAJQroAQAABAAsquQADAABEsSQBiFFYsECIWLkAAwBkRLEoAYhRWLgIAIhY"
        "uQADAABEWRuxJwGIUVi6CIAAAQRAiGNUWLkAAwAARFlZWVlZsw4HAQ4quAH/hbAEjbECAESzBWQGAEREAAAAAAAAAAAAAAAAAAAAAAAAAAAAAF"
        "kAWQBKAEoCJP/2AukDOv83/0X/9gIu//YC6QNC/zf/Rf/2AAAAKgAqACoA/gGoAdgCMgLKA0wEDASEBRoFlgYUBtYHSgeqB/oIigjUCTYJUglu"
        "CeQKWAq8CxALpAx+DNgNCA2ODhIOrg8QD4oQAhAiED4QbBCoENIQ8hEaETYRZhGUEdoSGBJWEtQTThPWFEIUthUUFW4VbhXcFh4WKBY0Fj4WSh"
        "ZUFmAWahZ2FoAXVBgSGGwYwBkaGZYZvBnMGiYauBtUG4Yb4BxCHLwdMh1+Hb4dyh4QHmoedh6qHtAe8h8wH2gfsB/mH/YgXCDQIRQhViGaIaoi"
        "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"
        "2AR2c2AAAAAAEACwHVAJwCygAJACexBmREQBwCAQEAAAFXAgEBAQBfAAABAE8AAAAJAAkUAwYXK7EGAEQTFwYGByM+AjeVBw0tF0AJEhAEAsoL"
        "NIE1JldVIwAAAAEADAD6AM4BLgADACCxBmREQBUAAQAAAVcAAQEAXwAAAQBPERACBhgrsQYARDcjNTPOwsL6NAAAAf/r/3sAFQJ0AAMAF0AUAA"
        "ABAIUCAQEBdgAAAAMAAxEDBhcrBxEzERUqhQL5/QcAAf+T/3sAbQKyAA4AIUAeDQwLCgkIBwYFBAMCAQ0ASgEBAAB2AAAADgAOAgYWKwcRByc3"
        "JzcXNxcHFwcnERU+GlJSGlNTGlJSGj6FApw+G1JRG1NTG1FSGz79ZAAQADAAKgIiAhwACwAXACMALwA7AEcAUwBfAGsAdwCDAI8AmwCnALMAvw"
        "D0QPEAASABAAcBAGkFAQMiBCEDAgYDAmkJAQckCCMDBgsHBmkNAQsmDCUDCg8LCmkRAQ8oECcDDhMPDmkVARMqFCkDEhcTEmkZARcsGCsDFh8X"
        "FmkAHxoeH1kdARsuHC0DGh4bGmkAHx8eYS8BHh8eUbW0qaidnJGQhYR5eG1sYWBVVElIPTwxMCUkGRgNDAEAu7m0v7W/r62os6mzo6Gcp52nl5"
        "WQm5Gbi4mEj4WPf314g3mDc3Fsd213Z2Vga2FrW1lUX1VfT01IU0lTQ0E8Rz1HNzUwOzE7KykkLyUvHx0YIxkjExEMFw0XBwUACwELMAYWKwEi"
        "JjU0NjMyFhUUBgciJjU0NjMyFhUUBjMiJjU0NjMyFhUUBhciJjU0NjMyFhUUBiEiJjU0NjMyFhUUBgciJjU0NjMyFhUUBiEiJjU0NjMyFhUUBg"
        "UiJjU0NjMyFhUUBiEiJjU0NjMyFhUUBgUiJjU0NjMyFhUUBiEiJjU0NjMyFhUUBgUiJjU0NjMyFhUUBiEiJjU0NjMyFhUUBgciJjU0NjMyFhUU"
        "BjMiJjU0NjMyFhUUBgciJjU0NjMyFhUUBgEpChAQCgsPD18KEBAKCw8PnQoQEAoLDw8/ChAQCgsPD/65ChAQCgsPDzoKEBAKCw8PAY8KEBAKCw"
        "8P/kkKEBAKCw8PAbMKEBAKCw8P/kkKEBAKCw8PAY8KEBAKCw8P/ooKEBAKCw8PATEKEBAKCw8P/QoQEAoLDw+dChAQCgsPD18KEBAKCw8PAegQ"
        "CgsPDwsKEBIQCgsPDwsKEBAKCw8PCwoQLxAKCw8PCwoQEAoLDw8LChBKEAoLDw8LChAQCgsPDwsKEFQQCgsPDwsKEBAKCw8PCwoQVBAKCw8PCw"
        "oQEAoLDw8LChBKEAoLDw8LChAQCgsPDwsKEC8QCgsPDwsKEBAKCw8PCwoQEhAKCw8PCwoQAAABACb/9gGtAi4AGgA3QDQRAQIDEAQCAQIDAQAB"
        "A0wAAgIDYQADAxVNAAEBAGEEAQAADwBOAQAVEw4MCAYAGgEaBQcWKxciJic3FhYzMjY1NCYjIgYHNTY2MzIWFhUUBr8nSSkcFjglSlNVWCBCGR"
        "1FI1pwNHcKEBZEDRNtZ2VrDg5LDwxHflWEmgAAAAH+8gJe/9wDIQAjAD+xBmREQDQQAQIBEQEAAhkIAgMAA0wjIBoDA0kAAQACAAECaQAAAwMA"
        "WQAAAANhAAMAA1EnJSUlBAcaK7EGAEQDJiY1NDYzMhcmNTQ2MzIWFxUmJiMiBhUUFwcmJiMiBhUUFhf/BgksHxAMAjAfCx4NChMGFhcHHAoUBR"
        "MRBQMCXgkeDiIiBQkJHx4FBTQDAhMQDQ4UCAQTDAcNBwAAAAABAET/9wIBAisAMACMS7AhUFhADhMBAgEUAQMCBwEEAwNMG0AOEwECBhQBAwIH"
        "AQQDA0xZS7AhUFhAHwADAAQFAwRpAAICAWEGAQEBFU0ABQUAYQcBAAAPAE4bQCMAAwAEBQMEaQAGBg5NAAICAWEAAQEVTQAFBQBhBwEAAA8ATl"
        "lAFQEALSwpJyIgHx0YFhEPADABMAgHFisFIiY1NDY2NzUuAjU0NjYzMhYXByYmIyIGFRQWFjMzFSMiBhUUFhYzMjY1ETMRFAYBJHlkGykWFCwd"
        "IEg7GDQOEAsjEyooIzceExM8ORc5M0w4WWsJXE4uNxoEBAYcMiYjPigHCEUEBycgIyQNQSsyHTAcPzcBbv6YaVwAAAAAAQBC/1IDNQIuAEkB30"
        "uwE1BYQBo0Mh0cBAQDJgwCBQQnAQIFBAEBAgMBAAEFTBtLsBdQWEAaNDIdHAQEAyYMAgUIJwECBQQBAQIDAQABBUwbQBo0Mh0cBAQDJgwCBQgn"
        "AQIFBAEBBgMBAAEFTFlZS7ATUFhAKwAEAwUDBAWAAAMDB2EJAQcHFU0IAQUFAmEGAQICD00AAQEAYQoBAAATAE4bS7AXUFhANQAEAwgDBAiAAA"
        "MDB2EJAQcHFU0ACAgCYQYBAgIPTQAFBQJhBgECAg9NAAEBAGEKAQAAEwBOG0uwGFBYQDMABAMIAwQIgAADAwdhCQEHBxVNAAgIAmEAAgIPTQAF"
        "BQZhAAYGD00AAQEAYQoBAAATAE4bS7AnUFhANwAEAwgDBAiAAAkJDk0AAwMHYQAHBxVNAAgIAmEAAgIPTQAFBQZhAAYGD00AAQEAYQoBAAATAE"
        "4bS7AsUFhANAAEAwgDBAiAAAEKAQABAGUACQkOTQADAwdhAAcHFU0ACAgCYQACAg9NAAUFBmEABgYPBk4bQDIABAMIAwQIgAAIAAIGCAJpAAEK"
        "AQABAGUACQkOTQADAwdhAAcHFU0ABQUGYQAGBg8GTllZWVlZQBsBAEZFQkA6OCspJSMfHhoYEQ8IBgBJAUkLBxYrBSImJzUWFjMyNjY1NSMGBi"
        "MiJiY1NTQmJiMiBgcXByIGFRUUMzI3FwYGIyImJjU1NDY3Nyc1NDY2MzIWFhUVFBYzMjY1ETMRFAYCVilTJSBXKCg+JAQUTjgvTSwkOyE1RQFy"
        "CCU1KRYQDRMjERwzHzUrAXM1YUE3Yz43LT5JWXOuERFWFRUZPjkaHyokUEGzMDYVLiw2MC41WCoGQAkGEi4pYT44CwMqISxIKyRTRbU7NllJAT"
        "b+DnBwAAABAEL/9gMqAi4AOAB+QBEjIQwLBAIBFQEDAhYBAAMDTEuwGFBYQCEAAgEDAQIDgAABAQVhBwEFBRVNBgEDAwBhBAgCAAAPAE4bQCUA"
        "AgEDAQIDgAAHBw5NAAEBBWEABQUVTQYBAwMAYQQIAgAADwBOWUAXAQA1NDEvKScaGBQSDg0JBwA4ATgJBxYrBSImNTU0JiYjIgYHFwciBhUVFD"
        "MyNxcGBiMiJiY1NTQ2NzcnNTQ2NjMyFhYVFRQWMzI2NREzERQGAl9pYiM6ITVDAXIIJTUqFRANEyMRHDMfNSsBczRgQTdhPTw3NjxZYgpiZqsw"
        "NhUuLDYwLjVYKgZACQYSLilhPjgLAyohLEgrJFJGtUM6OkMBZ/6aZmIAAAIAOv/2AgAB0QALABcAK0AoAAEAAwIBA2kFAQICAGEEAQAADwBODQ"
        "wBABMRDBcNFwcFAAsBCwYHFisFIiY1NDYzMhYVFAYnMjY1NCYjIgYVFBYBHW51dW5udXVuQkdHQkNGRgp/b3R5eXRvf0lVUFZOTlZQVQAAAAAA"
        "DwC6AAMAAQQJAAAAXgAAAAMAAQQJAAEAHABeAAMAAQQJAAIADgB6AAMAAQQJAAMAPgCIAAMAAQQJAAQALADGAAMAAQQJAAUAsADyAAMAAQQJAA"
        "YAKAGiAAMAAQQJAAcARAHKAAMAAQQJAAgAKgIOAAMAAQQJAAkAKAI4AAMAAQQJAAoAQgJgAAMAAQQJAAsAPgKiAAMAAQQJAAwAPALgAAMAAQQJ"
        "AA0ClgMcAAMAAQQJAA4ANAWyAEMAbwBwAHkAcgBpAGcAaAB0ACAAMgAwADEANgAgAEcAbwBvAGcAbABlACAASQBuAGMALgAgAEEAbABsACAAUg"
        "BpAGcAaAB0AHMAIABSAGUAcwBlAHIAdgBlAGQALgBOAG8AdABvACAAUwBhAG4AcwAgAFQAaABhAGkAUgBlAGcAdQBsAGEAcgAyAC4AMAAwADAA"
        "OwBHAE8ATwBHADsATgBvAHQAbwBTAGEAbgBzAFQAaABhAGkALQBSAGUAZwB1AGwAYQByAE4AbwB0AG8AIABTAGEAbgBzACAAVABoAGEAaQAgAF"
        "IAZQBnAHUAbABhAHIAVgBlAHIAcwBpAG8AbgAgADIALgAwADAAMAA7ACAAdAB0AGYAYQB1AHQAbwBoAGkAbgB0ACAAKAB2ADEALgA4AC4AMwAp"
        "ACAALQBsACAAOAAgAC0AcgAgADUAMAAgAC0ARwAgADIAMAAwACAALQB4ACAAMQA0ACAALQBEACAAdABoAGEAaQAgAC0AZgAgAG4AbwBuAGUAIA"
        "AtAGEAIABxAHMAcQAgAC0AWAAgACIAIgBOAG8AdABvAFMAYQBuAHMAVABoAGEAaQAtAFIAZQBnAHUAbABhAHIATgBvAHQAbwAgAGkAcwAgAGEA"
        "IAB0AHIAYQBkAGUAbQBhAHIAawAgAG8AZgAgAEcAbwBvAGcAbABlACAASQBuAGMALgBNAG8AbgBvAHQAeQBwAGUAIABJAG0AYQBnAGkAbgBnAC"
        "AASQBuAGMALgBNAG8AbgBvAHQAeQBwAGUAIABEAGUAcwBpAGcAbgAgAFQAZQBhAG0ARABlAHMAaQBnAG4AZQBkACAAYgB5ACAATQBvAG4AbwB0"
        "AHkAcABlACAAZABlAHMAaQBnAG4AIAB0AGUAYQBtAC4AaAB0AHQAcAA6AC8ALwB3AHcAdwAuAGcAbwBvAGcAbABlAC4AYwBvAG0ALwBnAGUAdA"
        "AvAG4AbwB0AG8ALwBoAHQAdABwADoALwAvAHcAdwB3AC4AbQBvAG4AbwB0AHkAcABlAC4AYwBvAG0ALwBzAHQAdQBkAGkAbwBUAGgAaQBzACAA"
        "RgBvAG4AdAAgAFMAbwBmAHQAdwBhAHIAZQAgAGkAcwAgAGwAaQBjAGUAbgBzAGUAZAAgAHUAbgBkAGUAcgAgAHQAaABlACAAUwBJAEwAIABPAH"
        "AAZQBuACAARgBvAG4AdAAgAEwAaQBjAGUAbgBzAGUALAAgAFYAZQByAHMAaQBvAG4AIAAxAC4AMQAuACAAVABoAGkAcwAgAEYAbwBuAHQAIABT"
        "AG8AZgB0AHcAYQByAGUAIABpAHMAIABkAGkAcwB0AHIAaQBiAHUAdABlAGQAIABvAG4AIABhAG4AIAAiAEEAUwAgAEkAUwAiACAAQgBBAFMASQ"
        "BTACwAIABXAEkAVABIAE8AVQBUACAAVwBBAFIAUgBBAE4AVABJAEUAUwAgAE8AUgAgAEMATwBOAEQASQBUAEkATwBOAFMAIABPAEYAIABBAE4A"
        "WQAgAEsASQBOAEQALAAgAGUAaQB0AGgAZQByACAAZQB4AHAAcgBlAHMAcwAgAG8AcgAgAGkAbQBwAGwAaQBlAGQALgAgAFMAZQBlACAAdABoAG"
        "UAIABTAEkATAAgAE8AcABlAG4AIABGAG8AbgB0ACAATABpAGMAZQBuAHMAZQAgAGYAbwByACAAdABoAGUAIABzAHAAZQBjAGkAZgBpAGMAIABs"
        "AGEAbgBnAHUAYQBnAGUALAAgAHAAZQByAG0AaQBzAHMAaQBvAG4AcwAgAGEAbgBkACAAbABpAG0AaQB0AGEAdABpAG8AbgBzACAAZwBvAHYAZQ"
        "ByAG4AaQBuAGcAIAB5AG8AdQByACAAdQBzAGUAIABvAGYAIAB0AGgAaQBzACAARgBvAG4AdAAgAFMAbwBmAHQAdwBhAHIAZQAuAGgAdAB0AHAA"
        "OgAvAC8AcwBjAHIAaQBwAHQAcwAuAHMAaQBsAC4AbwByAGcALwBPAEYATAACAAAAAAAA/5wAMgAAAAAAAAAAAAAAAAAAAAAAAAAAAIwAAAECAQ"
        "MBBAEFAQYBBwEIAQkBCgELAQwBDQEOAQ8BEAERARIBEwEUARUAEAEWARcBGAEZARoBGwEcAR0BHgEfASABIQEiASMBJAElASYBJwEoASkBKgEr"
        "ASwBLQEuAS8BMAExATIBMwE0ATUBNgE3ATgBOQE6ATsBPAE9AT4BPwFAAUEBQgFDAUQBRQFGAUcBSAFJAUoBSwFMAU0BTgFPAVABUQFSAVMBVA"
        "FVAVYBVwFYAVkBWgFbAVwBXQFeAV8BYAFhAWIBYwFkAWUBZgFnAWgBaQFqAWsBbAFtAW4AAwFvAXABcQFyAXMBdAF1AXYBdwF4AXkBegF7AXwB"
        "fQF+AX8BgAGBAYIBgwGEAYUBhgGHAYgBiQGKAkNSBE5VTEwHdW5pMEU1QQd1bmkwRTNGB3VuaTBFMUEHdW5pMEUwOAd1bmkwRTBBB3VuaTBFMD"
        "kHdW5pMEUwQwd1bmkwRTBFDXVuaTBFMEUuc2hvcnQHdW5pMEUxNAd1bmkwRTU4B3VuaTBFNTUHdW5pMEUxRAd1bmkwRTFGB3VuaTBFNEYHdW5p"
        "MEU1NAd1bmkwRTJCB3VuaTBFMkUHdW5pMjAxMAd1bmkwRTAyB3VuaTBFMDUHdW5pMEUwMwd1bmkwRTA0B3VuaTBFMDYHdW5pMEU1Qgd1bmkwRT"
        "AxB3VuaTBFNDUHdW5pMEUyQw11bmkwRTJDLnNob3J0B3VuaTBFMjUHdW5pMEUyNg11bmkwRTI2LnNob3J0C3VuaTBFMjYwRTQ1B3VuaTAzMzEL"
        "dW5pMDMzMS5hbHQHdW5pMEU0Qg51bmkwRTRCLm5hcnJvdw11bmkwRTRCLnNtYWxsB3VuaTBFNDgOdW5pMEU0OC5uYXJyb3cNdW5pMEU0OC5zbW"
        "FsbAd1bmkwRTMxDnVuaTBFMzEubmFycm93B3VuaTBFNDkOdW5pMEU0OS5uYXJyb3cNdW5pMEU0OS5zbWFsbAd1bmkwRTRBDnVuaTBFNEEubmFy"
        "cm93DXVuaTBFNEEuc21hbGwHdW5pMEU0Nw51bmkwRTQ3Lm5hcnJvdwd1bmkwRTQ2B3VuaTBFMjEHdW5pMDBBMAd1bmkwRTA3B3VuaTBFNEQOdW"
        "5pMEU0RC5uYXJyb3cYbmlraGFoaXRfbWFpQ2hhdHRhd2F0aGFpH25pa2hhaGl0X21haUNoYXR0YXdhdGhhaS5uYXJyb3cSbmlraGFoaXRfbWFp"
        "RWt0aGFpGW5pa2hhaGl0X21haUVrdGhhaS5uYXJyb3cTbmlraGFoaXRfbWFpVGhvdGhhaRpuaWtoYWhpdF9tYWlUaG90aGFpLm5hcnJvdxNuaW"
        "toYWhpdF9tYWlUcml0aGFpGm5pa2hhaGl0X21haVRyaXRoYWkubmFycm93B3VuaTBFNTkHdW5pMEUxMwd1bmkwRTE5B3VuaTBFMkQHdW5pMEU1"
        "MQd1bmkwRTJGB3VuaTBFM0ENdW5pMEUzQS5zbWFsbAd1bmkwRTFFB3VuaTBFMUMHdW5pMEUyMAd1bmkwRTFCB3VuaTBFMjMHdW5pMEUyNA11bm"
        "kwRTI0LnNob3J0C3VuaTBFMjQwRTQ1B3VuaTBFMzAHdW5pMEUzMgd1bmkwRTQxB3VuaTBFNDQHdW5pMEU0Mwd1bmkwRTMzB3VuaTBFNDAHdW5p"
        "MEUzNA51bmkwRTM0Lm5hcnJvdwd1bmkwRTM1DnVuaTBFMzUubmFycm93B3VuaTBFNDIHdW5pMEUzOA11bmkwRTM4LnNtYWxsB3VuaTBFMzYOdW"
        "5pMEUzNi5uYXJyb3cHdW5pMEUzNw51bmkwRTM3Lm5hcnJvdwd1bmkwRTM5DXVuaTBFMzkuc21hbGwHdW5pMEU1Nwd1bmkwRTU2B3VuaTBFMjkH"
        "dW5pMEUyOAd1bmkwRTBCB3VuaTBFMkEHdW5pMEU0Qw51bmkwRTRDLm5hcnJvdw11bmkwRTRDLnNtYWxsB3VuaTBFMTEHdW5pMEUxMgd1bmkwRT"
        "E3B3VuaTBFMTAMdW5pMEUxMC5sZXNzB3VuaTBFMTgHdW5pMEUxNgd1bmkwRTUzCXRpbGRlY29tYgd1bmkwRTBGDXVuaTBFMEYuc2hvcnQHdW5p"
        "MEUxNQd1bmkwRTUyB3VuaTAyQkMHdW5pMDJENwd1bmkyMDBCB3VuaTIwMEMHdW5pMjAwRAd1bmkyNUNDB3VuaTBFMjcHdW5pMEU0RQd1bmkwRT"
        "IyB3VuaTBFMEQMdW5pMEUwRC5sZXNzB3VuaTBFNTAAAQAB//8ADwABAAIADgAAAAAAAACcAAIAFwAFAAwAAQAPABAAAQATABQAAQAXABsAAQAd"
        "AB0AAQAfACMAAQAlADYAAwA4ADgAAQA6ADoAAQA7AEQAAwBGAEgAAQBLAEwAAwBNAFMAAQBcAF8AAwBhAGgAAwBrAG4AAQBwAHIAAwBzAHkAAQ"
        "B7AHsAAwB8AH4AAQCFAIYAAQCHAIcAAwCIAIoAAQABAAIAAAAMAAAAIAABAAgAJQAmAEsATABhAGIAZwBoAAIABwAnADYAAAA7ADwAEABcAF8A"
        "EgBjAGYAFgBwAHIAGgB7AHsAHQCHAIcAHgAAAAEAAAAKACgAUAACREZMVAAOdGhhaQAOAAQAAAAA//8AAwAAAAEAAgADa2VybgAUbWFyawAabW"
        "ttawAgAAAAAQAAAAAAAQABAAAAAgACAAMABAAKAbYFxgZ4AAIACAACAAoAfAABAB4ABAAAAAoANgA2ADwAbABWAFYAVgBWAFYAbAABAAoADgAS"
        "AEUASQBXAFgAWQBbAGAAiwABAA3/9gAGAA3/9gAO//YAEv/2AEn/9gBqAAoAi//2AAUAOv/YAFH/9gB4/+wAhv/2AIj/4gABAGr/7AACAEQABA"
        "AAAFYAZgACAA0AAP/x//T/9f/2/+3/9v/jAAD/9v/2//b/+gAAAAAAAAAAAAAAAAAAAAD/7AAAAAAAAAAAAAEABwAOABIAVwBYAFkAWwBgAAEA"
        "DgAFAAEAAAAAAAAAAQACACEABQAFAAMABgAGAAcABwAHAAIACAAIAAMACQAJAAEADAAMAAYAEAAQAAUAFAAUAAoAFwAXAAIAGAAYAAQAGQAZAA"
        "IAGgAaAAQAGwAbAAkAHwAfAAUAIQAhAAsARgBGAAEARwBHAAwASABIAAoASQBJAAgATQBNAAUAUABQAAMAUgBUAAEAawBrAAMAbABsAAQAbQBt"
        "AAIAbgBuAAsAcwBzAAkAdAB0AAYAdgB3AAcAeQB5AAEAfgB+AAYAiQCKAAEAiwCLAAgABAAAAAEACAABAAwAQAACAJ4BPAACAAgAJQA2AAAAOw"
        "A8ABIASwBMABQAXABfABYAYQBoABoAcAByACIAewB7ACUAhwCHACYAAgAPAAUADAAAAA8AEAAIABMAFAAKABcAGwAMAB0AHQARAB8AIwASADgA"
        "OAAXADoAOgAYAEYASAAZAE0AUwAcAGsAbgAjAHMAeQAnAHwAfgAuAIUAhgAxAIgAigAzACcAAAPGAAADzAABBSoAAQUSAAEFzgABBSoAAQUMAA"
        "EFzgABBSoAAQUYAAEFKgABBQYAAQXOAAEFKgABBQwAAQXOAAEFKgABBRIAAQUqAAEFDAAAA94AAAPSAAEFKgABBRIAAQUqAAEFEgAAA94AAAPY"
        "AAEFKgABBRIAAQUqAAEFGAAAA94AAAPkAAEFKgABBR4AAQXOAAEFJAABBSoANgHEAUYCTgDaASIA4AH6Aq4A5gDsAmwCfgJ4An4A8gD4AbIA/g"
        "EEAQoBEAEWARwBOgEiASgBLgIAATQBOgFAAUYBTAI8AVIBWAFeAAABZAFqAhIBpgJsAn4CeAFwAXYBfAGCAYgBjgK6AZQBmgGgAaYChAGsAbIB"
        "uAG+AnIBxAHKAdAB1gHcAeIB6AKuAe4B9AH6AgACBgIMAhICGAIeAiQCKgIwAjYCPAJCAkgCTgJUAloCYAJmAn4CbAJyAngCfgKEAooCkAKWAp"
        "wCogKoAq4CtAK6AsACxgABAcQCGAABAd0CFgABAyQAAAABAzgCGAABAhcAAAABAg8CGAABAZQCGAABAicAAAABAd0CGAABAgYAAAABAgkCGAAB"
        "AcYAAAABAb0AAAABAdECGAABAhsAAAABAcAAAAABAdQCGAABAhUAAAABAgoCGAABAfIAAAABAggAAAABAf0CGAABAhoAAAABAhEAAAABAigCGA"
        "ABAgECHQABAf8AAAABAhUCGAABAYsAAAABAbcCGAABAzQAAAABAgwAAAABAgwCGAABAbcAAAABAdsCGAABAmQCGAABAjAAAAABAjACGAABAgoA"
        "AAABAfYAAAABAXoCGAABAY8AAAABAcACGAABAgn/QwABAfgCGAABAgn/XgABAfoAAAABAhkCGAABAgsAAAABAhACGAABAcQAAAABAe0CGAABAe"
        "oAAAABAeoCGAABAiMAAAABAhgCGAABAz8AAAABA1ICGAABAhAAAAABAgUCGAABAc3/QwABAdICGAABAasAAAABAd8CGAABAb4AAAABAdgCGAAB"
        "AgkAAAABAgr/QwABAf8CGAABAgr/XgABAf4CGAABAisAAAABAh8CGAABAiIAAAABAiICGAABAWkAAAABAZ0CGAABAesAAAABAgECGAABAwD/Xw"
        "ABAzQCGAABAxgAAAABAyoCGAAGABAAAQAKAAAAAQAMACAAAQAwAHYAAQAIACUAJgBLAEwAYQBiAGcAaAABAAYASwBMAGEAYgBnAGgACAAAACIA"
        "AAAoAAAAOgAAAC4AAAA6AAAANAAAADoAAABAAAH/3QAAAAH/yAAAAAH/r/9eAAH/r/9dAAH/pwAAAAH/sP9dAAYADgAUABoAIAAmACwAAf+n/0"
        "YAAf+w/qkAAf+n/vEAAf+v/lkAAf+n/vcAAf+w/lkABgAQAAEACgABAAEADAA6AAEAYgEKAAIABwAnADYAAAA7ADwAEABcAF8AEgBjAGYAFgBw"
        "AHIAGgB7AHsAHQCHAIcAHgACAAYAJwA2AAAAOwA8ABAAXABfABIAYwBmABYAcAByABoAhwCHAB0AHwAAAKIAAACKAAABRgAAAKIAAACEAAABRg"
        "AAAKIAAACQAAAAogAAAH4AAAFGAAAAogAAAIQAAAFGAAAAogAAAIoAAACiAAAAhAAAAKIAAACKAAAAogAAAIoAAACiAAAAigAAAKIAAACQAAAA"
        "ogAAAJYAAAFGAAAAnAAAAKIAAf8cAhkAAf8cAhgAAf8dAhgAAf8eAhgAAf7jAhgAAf+yAhgAAf+nAhgAHgA+AEQAegBKAFAAegBWAFwAYgBoAH"
        "oAbgB0AHoAgACGAKQAjACSAJgAngCqAKQAqgCwALYAvADCAMgAzgAB/2ADTQAB/tADTAAB/6cDTQAB/wADTAAB/8UCywAB/uwC3AAB/0ADTQAB"
        "/uoDTQAB/zgDTQAB/qwDTQAB/6cD8QAB/zwDTQAB/sMDOAAB/toDBAAB/6cCyQAB/x0CyQAB/6cDBAAB/4oDBAAB/x0DBAAB/2YDBAAB/uEDBA"
        "AB/5QDAwAB/tACzQAB/6cD8gAB/5cC/gABAAAACgA2AGIAAkRGTFQADnRoYWkAHAAEAAAAAP//AAIAAAACAAQAAAAA//8AAwAAAAEAAgADYWFs"
        "dAAUY2NtcAAcbGlnYQAmAAAAAgAAAAEAAAADAAIAAwAEAAAAAQAJAAoAFgBUAIoApgDwAooDBAMuAzwDWAABAAAAAQAIAAEABgABAAEAFgAKAB"
        "8AIgAlAC0ANQA7AD0APwBBAEMASwBSAFwAXgBhAGMAZQBnAHYAfACJAAMAAAABAAgAAQLuAAUAEAAWABwAIgAoAAIAKAApAAIAKwAsAAIAMAAx"
        "AAIAMwA0AAIAcQByAAIAAAABAAgAAQAIAAEADgABAAEAWgACADsAVgAEAAAAAQAIAAEANgAEAA4AGAAiACwAAQAEAD0AAgA7AAEABAA/AAIAOw"
        "ABAAQAQQACADsAAQAEAEMAAgA7AAEABAAnACoALwAyAAYAAAAKABoAPABaAJgAzgDgAP4BHgFGAXgAAwAAAAEAEgABARgAAQAAAAUAAQAGAAoA"
        "IgBSAHYAfACJAAMAAQASAAEA9gAAAAEAAAAFAAEABAALACMAUwB9AAMAAQASAAECAAAAAAEAAAAFAAEAFAAnACoALQAuAC8AMgA1ADYAOwA8AF"
        "wAXQBeAF8AYwBkAGUAZgBwAIcAAwAAAAEAEgABABgAAQAAAAUAAQABAB8AAQANACcAKgAtAC8AMgA1ADsAXABeAGMAZQBwAIcAAwABAG4AAQFU"
        "AAAAAQAAAAYAAwABAFwAAQASAAAAAQAAAAUAAQAEAD0APwBBAEMAAwABABIAAQFcAAAAAQAAAAcAAQAFACgAKwAwADMAcQADAAIAFAAeAAEBPA"
        "AAAAEAAAAIAAEAAwBLAGEAZwABAAMADwAQAFAAAwABABIAAQAiAAAAAQAAAAUAAQAGAC4ANgBdAF8AZABmAAEABgAtADUAXABeAGMAZQADAAEA"
        "EgABABwAAAABAAAABQABAAMACQBGAHQAAQABACUAAQAAAAEACAACADoAGgALACAAIwAmACkALAAuADEANAA2AD4AQABCAEQATABTAF0AXwBiAG"
        "QAZgBoAHIAdwB9AIoAAQAaAAoAHwAiACUAJwAqAC0ALwAyADUAPQA/AEEAQwBLAFIAXABeAGEAYwBlAGcAcAB2AHwAiQABAAAAAQAIAAEABgAB"
        "AAEADAAnACoALQAvADIANQA7AFwAXgBjAGUAcAABAAAAAQAIAAEAFAACAAEAAAABAAgAAQAGAAEAAQAFACcAKgAvADIAcAAEAAAAAQAIAAEAHg"
        "ACAAoAFAABAAQAJAACAB4AAQAEAFQAAgAeAAEAAgAiAFIAAAABAAAAAA=="
    ),
    "add.png": (
        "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"
    ),
    "kitchen.png": (
        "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"
        "AASUVORK5CYII="
    ),
    "welcome.png": (
        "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"
    ),
}

# Font license (bundled Noto fonts):
# Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
# Upstream-Name: Noto
# Upstream-Contact: https://github.com/googlei18n/noto-fonts/issues
#  http://groups.google.com/group/noto-font
# Source: https://github.com/googlei18n/noto-fonts
# 
# Files: *
# Copyright:
#   2010,2012-2020, Google Inc.
#   2015-2020, Google LLC.
# License-Grant:
#  This Font Software is licensed under the SIL Open Font License,
#  Version 1.1.
# License: OFL-1.1
# 
# Files:
#  debian/*
# Copyright:
#   2013-2020, Jonas Smedegaard <dr@jones.dk>
#   2020, Purism, SPC
#   2013, Vasudev Kamath <kamathvasudev@gmail.com>
# License-Grant:
#  This program is free software;
#  you can redistribute it and/or modify it
#  under the terms of the GNU General Public License
#  as published by the Free Software Foundation;
#  either version 3, or (at your option) any later version.
# License: GPL-3+
# 
# Files:
#  debian/NotoMono/NotoMono-Regular.ttf
# Copyright:
#   2007, Google Inc.
# License-Grant:
#  This Font Software is licensed under the SIL Open Font License,
#  Version 1.1.
# License: OFL-1.1
# 
# License: OFL-1.1
#  PREAMBLE
#  .
#  The goals of the Open Font License (OFL) are to stimulate
#  worldwide development of collaborative font projects,
#  to support the font creation efforts
#  of academic and linguistic communities,
#  and to provide a free and open framework
#  in which fonts may be shared and improved
#  in partnership with others.
#  .
#  The OFL allows the licensed fonts to be used, studied,
#  modified and redistributed freely
#  as long as they are not sold by themselves.
#  The fonts, including any derivative works,
#  can be bundled, embedded,
#  redistributed and/or sold with any software
#  provided that any reserved names are not used
#  by derivative works.
#  The fonts and derivatives, however,
#  cannot be released under any other type of license.
#  The requirement for fonts to remain under this license
#  does not apply to any document
#  created using the fonts or their derivatives.
#  .
#  DEFINITIONS
#  .
#  "Font Software" refers to the set of files
#  released by the Copyright Holder(s) under this license
#  and clearly marked as such.
#  This may include source files, build scripts and documentation.
#  .
#  "Reserved Font Name" refers to any names specified as such
#  after the copyright statement(s).
#  .
#  "Original Version" refers to the collection
#  of Font Software components
#  as distributed by the Copyright Holder(s).
#  .
#  "Modified Version" refers to any derivative
#  made by adding to, deleting, or substituting --
#  in part or in whole --
#  any of the components of the Original Version,
#  by changing formats
#  or by porting the Font Software to a new environment.
#  .
#  "Author" refers to any designer, engineer, programmer,
#  technical writer or other person
#  who contributed to the Font Software.
#  .
#  PERMISSION & CONDITIONS
#  .
#  Permission is hereby granted, free of charge,
#  to any person obtaining a copy of the Font Software,
#  to use, study, copy, merge, embed, modify, redistribute,
#  and sell modified and unmodified copies of the Font Software,
#  subject to the following conditions:
#  .
#  1) Neither the Font Software nor any of its individual components,
#  in Original or Modified Versions,
#  may be sold by itself.
#  .
#  2) Original or Modified Versions of the Font Software
#  may be bundled, redistributed and/or sold with any software,
#  provided that each copy contains the above copyright notice
#  and this license.
#  These can be included either as stand-alone text files,
#  human-readable headers or in the appropriate
#  machine-readable metadata fields within text or binary files
#  as long as those fields can be easily viewed by the user.
#  .
#  3) No Modified Version of the Font Software may use
#  the Reserved Font Name(s)
#  unless explicit written permission is granted
#  by the corresponding Copyright Holder.
#  This restriction only applies to the primary font name
#  as presented to the users.
#  .
#  4) The name(s) of the Copyright Holder(s)
#  or the Author(s) of the Font Software
#  shall not be used to promote,
#  endorse or advertise any Modified Version,
#  except to acknowledge the contribution(s)
#  of the Copyright Holder(s) and the Author(s)
#  or with their explicit written permission.
#  .
#  5) The Font Software,
#  modified or unmodified, in part or in whole,
#  must be distributed entirely under this license,
#  and must not be distributed under any other license.
#  The requirement for fonts to remain under this license
#  does not apply to any document
#  created using the Font Software.
#  .
#  TERMINATION
#  .
#  This license becomes null and void
#  if any of the above conditions are not met.
#  .
#  DISCLAIMER
#  .
#  THE FONT SOFTWARE IS PROVIDED "AS IS",
#  WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED,
#  INCLUDING BUT NOT LIMITED TO
#  ANY WARRANTIES OF MERCHANTABILITY,
#  FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT
#  OF COPYRIGHT, PATENT, TRADEMARK, OR OTHER RIGHT.
#  IN NO EVENT SHALL THE COPYRIGHT HOLDER BE LIABLE
#  FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
#  INCLUDING ANY GENERAL, SPECIAL, INDIRECT,
#  INCIDENTAL, OR CONSEQUENTIAL DAMAGES,
#  WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE,
#  ARISING FROM, OUT OF THE USE OR INABILITY TO USE
#  THE FONT SOFTWARE OR FROM OTHER DEALINGS IN THE FONT SOFTWARE.
# 
# License: GPL-3+
# License-Reference: /usr/share/common-licenses/GPL-3

# ---------- เริ่มต้นแอป ----------
init_db()
set_initial_state()
if "dark_mode" not in st.session_state:
    st.session_state.dark_mode = False
style()
theme_style()

# Built-in local account authentication (no OAuth or external credentials required).
if not st.session_state.get("auth_user_id"):
    local_login_screen()
    st.stop()

st.session_state.owner_id = str(st.session_state.auth_user_id)
if "pending_page" in st.session_state:
    go(st.session_state.pop("pending_page"))
page = st.session_state.page
if page == "welcome":
    page = "home"
    st.session_state.page = "home"
header()
items = load_items(st.session_state.owner_id)
render_live_notifications(items)
if page == "home":
    home(items)
elif page == "kitchen":
    kitchen_page(items)
elif page == "alerts":
    alerts_page(items)
elif page == "add":
    form_page()
elif page == "edit":
    form_page(edit=True)
elif page == "settings":
    settings_page(items)
