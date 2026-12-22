"""FreshKeep: ระบบจัดการวันหมดอายุอาหาร (กรอกข้อมูลเอง)"""
from contextlib import closing
from datetime import date, datetime
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo
import sqlite3

import streamlit as st

# ---------- การตั้งค่า ----------
DB_PATH = Path(__file__).resolve().parent / "data" / "freshkeep.db"
CATEGORIES = ["อาหารแห้ง", "อาหารสด", "ผัก/ผลไม้", "นมและผลิตภัณฑ์จากนม",
              "เครื่องดื่ม", "อาหารแช่แข็ง", "อาหารพร้อมรับประทาน", "อื่น ๆ"]
STORAGE = ["ไม่ระบุ", "อุณหภูมิห้อง", "แช่เย็น", "แช่แข็ง", "อื่น ๆ"]
PAGES = ["หน้าหลัก", "เพิ่มอาหาร", "การแจ้งเตือน", "คลังอาหาร"]
WARNING_DAYS = 3
MIN_DATE = date(2000, 1, 1)
MAX_DATE = date(2100, 12, 31)

CSS = """
<style>
    [data-testid="stAppViewContainer"] {background: #f7faf4;}
    [data-testid="stSidebar"] {
        background: #e5efd9;
        border-right: 1px solid #d8e5ce;
    }
    [data-testid="stHeader"] {background: #f7faf4cc;}
    [data-testid="stSidebar"] [data-testid="stRadio"] label {
        padding: 10px 12px; border-radius: 10px; margin: 2px 0;
    }
    [data-testid="stSidebar"] [data-testid="stRadio"] label:has(input:checked) {
        background: #4b7953;
    }
    [data-testid="stSidebar"] [data-testid="stRadio"] label:has(input:checked) p {
        color: #ffffff;
    }
    .block-container {
        max-width: 1180px; padding-top: 2.5rem; padding-bottom: 3rem;
    }
    h1, h2, h3 {color: #294b35;}
    .brand {
        color: #315c3b; font-weight: 800; font-size: 1.75rem;
        letter-spacing: -0.06rem; line-height: 1.2; margin-bottom: .2rem;
    }
    .brand-sub {color: #57745a; font-size: .82rem; margin-bottom: 1.8rem;}
    .page-banner {
        background: #e7f1df; border: 1px solid #d6e5cb;
        border-radius: 18px; padding: 24px 26px; margin-bottom: 18px;
    }
    .page-banner h1 {font-size: 1.85rem; margin: 0 0 6px; padding: 0;}
    .page-banner p {color: #4f6c51; margin: 0; font-size: .98rem;}
    .stat {
        border: 1px solid; border-radius: 15px; padding: 17px 18px;
        min-height: 124px; margin-bottom: 6px;
    }
    .stat-label {font-size: .9rem; font-weight: 650;}
    .stat-value {font-size: 2rem; font-weight: 800; margin-top: 7px;}
    .stat-unit {font-size: .8rem; font-weight: 500;}
    .expired {background: #fbe4e4; color: #8f363e; border-color: #f0cece;}
    .today {background: #fcebd7; color: #8f5020; border-color: #f4d9b9;}
    .soon {background: #fff4d4; color: #76530d; border-color: #ecdfa7;}
    .safe {background: #e5f2dd; color: #34633e; border-color: #d4e5cc;}
    .food-card {
        background: #fff; border: 1px solid #dce5d5; border-radius: 15px;
        padding: 17px 18px; margin: 0 0 10px;
        box-shadow: 0 2px 8px #304d3510; overflow-wrap: anywhere;
    }
    .food-name {color: #294b35; font-size: 1.06rem; font-weight: 750;}
    .food-category {color: #657b64; font-size: .82rem; margin: 3px 0 12px;}
    .food-date {font-size: .88rem; color: #4e6050;}
    .badge {display: inline-block; border: 1px solid; border-radius: 20px;
            padding: 5px 11px; margin-top: 10px; font-size: .83rem; font-weight: 700;}
    .notice {
        background: #fff0df; color: #814c24; border: 1px solid #f1d6b8;
        border-radius: 14px; padding: 15px 18px; margin-bottom: 10px;
    }
    .check-title {color: #315c3b; font-size: 1.15rem; font-weight: 700;}
    .review-name {color: #294b35; font-size: 1.5rem; font-weight: 750;
                  overflow-wrap: anywhere; margin: 5px 0 12px;}
    .meta-grid {display: grid; grid-template-columns: repeat(2, minmax(0, 1fr));
                gap: 12px;}
    .meta {background: #eff5eb; padding: 11px 13px; border-radius: 10px;
           overflow-wrap: anywhere;}
    .meta-label {font-size: .78rem; color: #60745e; margin-bottom: 4px;}
    .meta-value {font-size: .97rem; color: #2e4932; font-weight: 600;}
    @media (max-width: 600px) {
        .block-container {padding-top: 1.4rem;}
        .page-banner {padding: 18px;}
        .page-banner h1 {font-size: 1.5rem;}
        .meta-grid {grid-template-columns: 1fr;}
        
        [theme]
   base = "light"
   primmaryColor = "#4B7953"
   backgroundColor = "#F7FAF4"
   secondaryBac;groundColor = "#E5EFD9"
   textColor = "#263D2C"
   front = "sans serif"
    }
</style>
"""

# ---------- ฐานข้อมูล ----------
def today_th():
    """ใช้วันตามเขตเวลาไทย แม้เซิร์ฟเวอร์อยู่ต่างประเทศ"""
    return datetime.now(ZoneInfo("Asia/Bangkok")).date()


def connect_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    return connection


def init_db():
    with closing(connect_db()) as conn, conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS foods (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                purchase_date TEXT,
                expiry_date TEXT NOT NULL,
                storage TEXT NOT NULL DEFAULT 'ไม่ระบุ',
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)


def list_foods():
    with closing(connect_db()) as conn:
        rows = conn.execute(
            "SELECT * FROM foods ORDER BY expiry_date ASC, id DESC"
        ).fetchall()
    return [dict(row) for row in rows]


def save_food(food, food_id=None):
    values = (
        food["name"].strip(), food["category"],
        food["purchase_date"], food["expiry_date"],
        food["storage"], food["note"].strip()
    )
    with closing(connect_db()) as conn, conn:
        if food_id is None:
            conn.execute("""
                INSERT INTO foods
                    (name, category, purchase_date, expiry_date, storage, note)
                VALUES (?, ?, ?, ?, ?, ?)
            """, values)
        else:
            result = conn.execute("""
                UPDATE foods SET name=?, category=?, purchase_date=?,
                    expiry_date=?, storage=?, note=? WHERE id=?
            """, (*values, food_id))
            if result.rowcount == 0:
                raise ValueError("ไม่พบรายการที่ต้องการแก้ไข")


def delete_food(food_id):
    with closing(connect_db()) as conn, conn:
        conn.execute("DELETE FROM foods WHERE id=?", (food_id,))


# ---------- คำนวณวันหมดอายุ ----------
def expiry_status(expiry_date, reference=None):
    remaining = (date.fromisoformat(expiry_date) - (reference or today_th())).days
    if remaining < 0:
        return remaining, "expired", f"เลยวันหมดอายุ {abs(remaining)} วัน"
    if remaining == 0:
        return remaining, "today", "หมดอายุวันนี้"
    if remaining <= WARNING_DAYS:
        return remaining, "soon", f"อีก {remaining} วัน"
    return remaining, "safe", f"อีก {remaining} วัน"


def display_date(iso_date):
    return date.fromisoformat(iso_date).strftime("%d/%m/%Y") if iso_date else "ไม่ระบุ"


def status_counts(foods):
    counts = {"expired": 0, "today": 0, "soon": 0, "safe": 0}
    reference = today_th()
    for food in foods:
        counts[expiry_status(food["expiry_date"], reference)[1]] += 1
    return counts


# ---------- ส่วนประกอบหน้าตา ----------
def banner(title, subtitle):
    st.markdown(
        f'<div class="page-banner"><h1>{escape(title)}</h1>'
        f'<p>{escape(subtitle)}</p></div>',
        unsafe_allow_html=True,
    )


def statistic(label, number, color):
    st.markdown(
        f'<div class="stat {color}"><div class="stat-label">{escape(label)}</div>'
        f'<div class="stat-value">{number} <span class="stat-unit">รายการ</span></div></div>',
        unsafe_allow_html=True,
    )


def food_card(food):
    _, color, status = expiry_status(food["expiry_date"])
    st.markdown(f"""
        <div class="food-card">
            <div class="food-name">{escape(food["name"])}</div>
            <div class="food-category">{escape(food["category"])}</div>
            <div class="food-date">หมดอายุ: {display_date(food["expiry_date"])}</div>
            <span class="badge {color}">{escape(status)}</span>
        </div>
    """, unsafe_allow_html=True)


def review_card(food):
    _, color, status = expiry_status(food["expiry_date"])
    fields = [
        ("หมวดหมู่", food["category"]),
        ("วันหมดอายุ", display_date(food["expiry_date"])),
        ("วันที่ซื้อ", display_date(food["purchase_date"])),
        ("วิธีเก็บรักษา", food["storage"]),
        ("หมายเหตุ", food["note"] or "ไม่มี"),
    ]
    meta = "".join(
        f'<div class="meta"><div class="meta-label">{escape(label)}</div>'
        f'<div class="meta-value">{escape(value)}</div></div>'
        for label, value in fields
    )
    st.markdown(
        f'<div class="food-card"><div class="review-name">{escape(food["name"])}</div>'
        f'<div class="meta-grid">{meta}</div>'
        f'<span class="badge {color}">{escape(status)}</span></div>',
        unsafe_allow_html=True,
    )


def navigate(page):
    # ใช้ callback เพื่อเปลี่ยนหน้าก่อนวาด sidebar ในรอบถัดไป
    st.session_state.navigation = page


def start_form(food=None):
    """เริ่มฟอร์มใหม่ หรือโหลดรายการเดิมเพื่อแก้ไข"""
    st.session_state.edit_id = food["id"] if food else None
    st.session_state.draft = dict(food) if food else None
    st.session_state.form_step = "input"
    st.session_state.form_revision += 1
    navigate("เพิ่มอาหาร")


def back_to_form():
    st.session_state.form_step = "input"
    st.session_state.form_revision += 1


def home_page(foods):
    banner("สวัสดี!", "ดูแลอาหารในครัวของเราให้อยู่ครบ ไม่ลืมวันหมดอายุ")
    counts = status_counts(foods)
    for col, (label, key) in zip(
        st.columns(4),
        [("หมดอายุแล้ว", "expired"), ("หมดอายุวันนี้", "today"),
         ("ใกล้หมดอายุ", "soon"), ("ยังไม่หมดอายุ", "safe")],
    ):
        with col:
            statistic(label, counts[key], key)

    st.button("＋ เพิ่มอาหารใหม่", type="primary", use_container_width=True,
              on_click=start_form, key="home_add")

    left, right = st.columns([3, 1])
    with left:
        st.subheader("อาหารที่ครบกำหนดก่อน")
    with right:
        st.button("ดูทั้งหมด", use_container_width=True, key="all_foods",
                  on_click=navigate, args=("คลังอาหาร",))
    if not foods:
        st.info("ยังไม่มีรายการอาหาร เริ่มเพิ่มอาหารรายการแรกได้เลย")
    else:
        for position in range(0, min(6, len(foods)), 3):
            for col, food in zip(st.columns(3), foods[position:position + 3]):
                with col:
                    food_card(food)
    st.caption(f"ข้อมูล ณ {today_th().strftime('%d/%m/%Y')} • แจ้งเตือนล่วงหน้า {WARNING_DAYS} วัน")


def input_page():
    edit_id = st.session_state.edit_id
    draft = st.session_state.draft
    if st.session_state.form_step == "review" and draft is not None:
        banner("ตรวจสอบและแก้ไขข้อมูล", "ตรวจสอบชื่อ หมวดหมู่ และวันหมดอายุก่อนบันทึก")
        review_card(draft)
        left, right = st.columns(2)
        with left:
            st.button("ย้อนกลับไปแก้ไข", use_container_width=True, on_click=back_to_form)
        with right:
            if st.button("บันทึกข้อมูล", type="primary", use_container_width=True):
                try:
                    save_food(draft, edit_id)
                except (sqlite3.Error, ValueError) as error:
                    st.error(f"บันทึกไม่สำเร็จ: {error}")
                else:
                    st.session_state.flash = "แก้ไขข้อมูลเรียบร้อยแล้ว" if edit_id is not None else "เพิ่มอาหารเรียบร้อยแล้ว"
                    st.session_state.edit_id = None
                    st.session_state.draft = None
                    st.session_state.form_step = "input"
                    st.session_state.form_revision += 1
                    # Sidebar radio ถูกวาดไปแล้ว จึงเปลี่ยนหน้าผ่าน pending_page ในรอบถัดไป
                    st.session_state.pending_page = "คลังอาหาร"
                    st.rerun()
        return

    banner("แก้ไขข้อมูลอาหาร" if edit_id is not None else "เพิ่มข้อมูลอาหาร",
           "กรอกข้อมูลจากฉลากอาหารด้วยตนเอง")
    rev = st.session_state.form_revision
    data = draft or {}
    category = data.get("category", CATEGORIES[0])
    storage = data.get("storage", STORAGE[0])
    expiry = date.fromisoformat(data["expiry_date"]) if data.get("expiry_date") else None
    purchased = date.fromisoformat(data["purchase_date"]) if data.get("purchase_date") else None
    with st.form(f"food_form_{rev}"):
        st.markdown("**ข้อมูลอาหาร**")
        name = st.text_input("ชื่ออาหาร *", value=data.get("name", ""),
                             placeholder="เช่น นมสด", max_chars=100,
                             key=f"name_{rev}")
        category = st.selectbox("หมวดหมู่อาหาร *", CATEGORIES,
                                index=CATEGORIES.index(category) if category in CATEGORIES else 0,
                                key=f"category_{rev}")
        a, b = st.columns(2)
        with a:
            purchased = st.date_input("วันที่ซื้อ (ถ้าทราบ)", purchased,
                                     min_value=MIN_DATE, max_value=MAX_DATE,
                                     format="DD/MM/YYYY", key=f"purchase_{rev}")
        with b:
            expiry = st.date_input("วันหมดอายุ *", expiry,
                                   min_value=MIN_DATE, max_value=MAX_DATE,
                                   format="DD/MM/YYYY", key=f"expiry_{rev}")
        storage = st.selectbox("วิธีเก็บรักษา (ตามฉลาก)", STORAGE,
                               index=STORAGE.index(storage) if storage in STORAGE else 0,
                               key=f"storage_{rev}")
        note = st.text_area("หมายเหตุเพิ่มเติม", value=data.get("note", ""),
                            placeholder="ถ้ามี", max_chars=500, key=f"note_{rev}")
        st.caption("* จำเป็นต้องกรอก")
        submitted = st.form_submit_button("ตรวจสอบข้อมูล", type="primary", use_container_width=True)
    if submitted:
        if not name.strip():
            st.error("กรุณากรอกชื่ออาหาร")
        elif expiry is None:
            st.error("กรุณาระบุวันหมดอายุ")
        elif purchased is not None and purchased > expiry:
            st.error("วันที่ซื้ออยู่หลังวันหมดอายุ กรุณาตรวจสอบวันที่อีกครั้ง")
        else:
            st.session_state.draft = {
                "name": name.strip(), "category": category,
                "purchase_date": purchased.isoformat() if purchased else None,
                "expiry_date": expiry.isoformat(), "storage": storage,
                "note": note.strip(),
            }
            st.session_state.form_step = "review"
            st.rerun()
    if edit_id is not None:
        st.button("ยกเลิกการแก้ไข", on_click=cancel_edit)


def cancel_edit():
    st.session_state.edit_id = None
    st.session_state.draft = None
    st.session_state.form_step = "input"
    st.session_state.form_revision += 1
    navigate("คลังอาหาร")


def notification_page(foods):
    banner("การแจ้งเตือนวันหมดอายุ", f"ตรวจสอบอาหารที่ใกล้หมดอายุภายใน {WARNING_DAYS} วัน")
    reference = today_th()
    counts = status_counts(foods)
    urgent = counts["expired"] + counts["today"] + counts["soon"]
    if urgent:
        st.markdown(f'<div class="notice">มีอาหาร {urgent} รายการที่หมดอายุแล้ว หรือจะครบกำหนดในอีก {WARNING_DAYS} วัน</div>',
                    unsafe_allow_html=True)
    else:
        st.success("ไม่มีรายการที่หมดอายุหรือใกล้หมดอายุ")
    options = {
        f"ทั้งหมด ({len(foods)})": None,
        f"หมดอายุแล้ว ({counts['expired']})": "expired",
        f"หมดอายุวันนี้ ({counts['today']})": "today",
        f"ใกล้หมดอายุ ({counts['soon']})": "soon",
        f"ยังไม่หมดอายุ ({counts['safe']})": "safe",
    }
    selected = st.radio("แสดงสถานะ", list(options), horizontal=True, key="notification_filter")
    filtered = [food for food in foods
                if options[selected] is None or expiry_status(food["expiry_date"], reference)[1] == options[selected]]
    if not filtered:
        st.info("ไม่มีรายการในสถานะนี้")
    for food in filtered:
        food_card(food)
        with st.expander("ดูรายละเอียด"):
            review_card(food)
            st.button("แก้ไขข้อมูล", key=f"notify_edit_{food['id']}",
                      on_click=start_form, args=(food,))
    st.caption("ระบบแสดงการแจ้งเตือนในเว็บไซต์เท่านั้น ยังไม่มีการส่งแจ้งเตือนนอกเว็บ")


def inventory_page(foods):
    banner("คลังอาหาร", "ค้นหา ตรวจสอบ และจัดการรายการอาหารทั้งหมด")
    a, b = st.columns([2, 1])
    with a:
        search = st.text_input("ค้นหาชื่ออาหาร", placeholder="พิมพ์ชื่ออาหาร")
    with b:
        category = st.selectbox("หมวดหมู่", ["ทุกหมวดหมู่"] + CATEGORIES)
    sorted_by = st.radio("เรียงตาม", ["วันหมดอายุใกล้ที่สุด", "เพิ่มล่าสุด"],
                         horizontal=True, key="sort_order")
    filtered = [
        food for food in foods
        if search.strip().casefold() in food["name"].casefold()
        and (category == "ทุกหมวดหมู่" or food["category"] == category)
    ]
    if sorted_by == "เพิ่มล่าสุด":
        filtered.sort(key=lambda f: f["id"], reverse=True)
    st.caption(f"พบ {len(filtered)} จาก {len(foods)} รายการ")
    if not filtered:
        st.info("ไม่พบรายการอาหาร")
        st.button("เพิ่มอาหาร", key="inventory_add", on_click=start_form, type="primary")
        return
    for food in filtered:
        food_card(food)
        with st.expander("จัดการรายการ"):
            review_card(food)
            st.button("แก้ไข", key=f"edit_{food['id']}", on_click=start_form, args=(food,))
            confirm = st.checkbox("ยืนยันว่าต้องการลบรายการนี้",
                                  key=f"confirm_{food['id']}")
            if st.button("ลบรายการ", key=f"delete_{food['id']}", disabled=not confirm):
                try:
                    delete_food(food["id"])
                except sqlite3.Error:
                    st.error("ลบไม่สำเร็จ กรุณาลองใหม่")
                else:
                    st.session_state.flash = "ลบรายการเรียบร้อยแล้ว"
                    st.rerun()


def main():
    st.set_page_config(page_title="FreshKeep | คลังอาหาร", page_icon="🌿", layout="wide")
    st.markdown(CSS, unsafe_allow_html=True)
    init_db()
    defaults = {
        "navigation": "หน้าหลัก", "form_step": "input",
        "draft": None, "edit_id": None, "form_revision": 0,
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value

    if "pending_page" in st.session_state:
        st.session_state.navigation = st.session_state.pop("pending_page")

    with st.sidebar:
        st.markdown('<div class="brand">FreshKeep</div>'
                    '<div class="brand-sub">Keep Fresh, Less Waste</div>',
                    unsafe_allow_html=True)
        st.radio("เมนูหลัก", PAGES, key="navigation", label_visibility="collapsed")
        st.divider()
        st.caption("ระบบบันทึกข้อมูลอาหารด้วยตนเอง")
        st.caption(today_th().strftime("%d/%m/%Y"))
    if "flash" in st.session_state:
        st.success(st.session_state.pop("flash"))
    foods = list_foods()

    pages = {
        "หน้าหลัก": lambda: home_page(foods),
        "เพิ่มอาหาร": input_page,
        "การแจ้งเตือน": lambda: notification_page(foods),
        "คลังอาหาร": lambda: inventory_page(foods),
    }
    pages[st.session_state.navigation]()
    st.divider()
    st.caption("FreshKeep • แสดงสถานะตามวันที่บันทึกไว้ ไม่ใช่การตรวจสอบความปลอดภัยของอาหาร")


if __name__ == "__main__":
    main()
