import streamlit as st
import sqlite3
from datetime import date, datetime

# -----------------------------
# ตั้งค่าหน้าเว็บไซต์
# -----------------------------
st.set_page_config(
    page_title="Food Expiration",
    page_icon="🥗",
    layout="centered"
)

st.title("🥗 Food Expiration")
st.subheader("ระบบบันทึกและแจ้งเตือนวันหมดอายุอาหาร")
st.write("จัดการวันหมดอายุอาหารภายในครัวเรือนของคุณ")

# -----------------------------
# เชื่อมต่อฐานข้อมูล SQLite
# -----------------------------
conn = sqlite3.connect("food_database.db")
cursor = conn.cursor()

cursor.execute("""
CREATE TABLE IF NOT EXISTS foods (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    expiry_date TEXT NOT NULL
)
""")
conn.commit()

# -----------------------------
# ฟังก์ชันดึงข้อมูลอาหาร
# -----------------------------
def get_foods():
    cursor.execute("""
        SELECT * FROM foods
        ORDER BY expiry_date ASC
    """)
    return cursor.fetchall()


# -----------------------------
# ส่วนที่ 1 กรอกข้อมูลอาหาร
# -----------------------------
st.divider()
st.header("📝 เพิ่มรายการอาหาร")

categories = [
    "ของสด",
    "อาหารสำเร็จรูป",
    "ผักและผลไม้",
    "เครื่องดื่ม",
    "อื่น ๆ"
]

with st.form("food_form"):
    food_name = st.text_input(
        "ชื่ออาหาร",
        placeholder="เช่น นมสด, ไข่ไก่, ขนมปัง"
    )

    category = st.selectbox(
        "เลือกหมวดหมู่อาหาร",
        categories
    )

    expiry = st.date_input(
        "วันหมดอายุ",
        value=date.today(),
        format="DD/MM/YYYY"
    )

    submit = st.form_submit_button(
        "ตรวจสอบข้อมูล",
        use_container_width=True
    )

    if submit:
        if food_name.strip() == "":
            st.error("กรุณากรอกชื่ออาหาร")
        else:
            st.session_state["pending_food"] = {
                "name": food_name.strip(),
                "category": category,
                "expiry": expiry
            }

# -----------------------------
# ส่วนที่ 2 ตรวจสอบและแก้ไขข้อมูล
# -----------------------------
if "pending_food" in st.session_state:

    st.divider()
    st.header("🔍 ตรวจสอบข้อมูลก่อนบันทึก")

    pending = st.session_state["pending_food"]

    with st.form("confirm_form"):

        edit_name = st.text_input(
            "ชื่ออาหาร",
            value=pending["name"]
        )

        edit_category = st.selectbox(
            "หมวดหมู่",
            categories,
            index=categories.index(pending["category"])
        )

        edit_expiry = st.date_input(
            "วันหมดอายุ",
            value=pending["expiry"],
            format="DD/MM/YYYY",
            key="confirm_expiry"
        )

        confirm = st.form_submit_button(
            "💾 ยืนยันและบันทึกข้อมูล",
            use_container_width=True
        )

        if confirm:
            if not edit_name.strip():
                st.error("กรุณากรอกชื่ออาหาร")
            else:
                cursor.execute("""
                    INSERT INTO foods
                    (name, category, expiry_date)
                    VALUES (?, ?, ?)
                """, (
                    edit_name.strip(),
                    edit_category,
                    edit_expiry.isoformat()
                ))

                conn.commit()
                del st.session_state["pending_food"]

                st.success("บันทึกข้อมูลเรียบร้อยแล้ว!")
                st.rerun()

# -----------------------------
# ส่วนที่ 3 รายการอาหารในครัวเรือน
# -----------------------------
st.divider()
st.header("🏠 รายการอาหารในครัวเรือน")

foods = get_foods()

if foods:

    today = date.today()

    for food in foods:
        food_id, name, category, expiry_text = food

        expiry_date = date.fromisoformat(expiry_text)
        days_left = (expiry_date - today).days

        with st.container(border=True):

            st.subheader(f"🍱 {name}")
            st.write(f"หมวดหมู่: {category}")
            st.write(
                f"วันหมดอายุ: {expiry_date.strftime('%d/%m/%Y')}"
            )

            if days_left < 0:
                st.error(
                    f"หมดอายุแล้ว {abs(days_left)} วัน"
                )

            elif days_left == 0:
                st.error("หมดอายุวันนี้!")

            elif days_left <= 3:
                st.warning(
                    f"⚠️ ใกล้หมดอายุ! เหลือ {days_left} วัน"
                )

            else:
                st.success(
                    f"ยังมีเวลาอีก {days_left} วัน"
                )

            # แก้ไขข้อมูลอาหาร
            with st.expander("✏️ แก้ไขข้อมูล"):

                with st.form(f"edit_{food_id}"):

                    new_name = st.text_input(
                        "ชื่ออาหาร",
                        value=name,
                        key=f"name_{food_id}"
                    )

                    new_category = st.selectbox(
                        "หมวดหมู่",
                        categories,
                        index=categories.index(category),
                        key=f"category_{food_id}"
                    )

                    new_expiry = st.date_input(
                        "วันหมดอายุ",
                        value=expiry_date,
                        format="DD/MM/YYYY",
                        key=f"expiry_{food_id}"
                    )

                    update = st.form_submit_button(
                        "บันทึกการแก้ไข"
                    )

                    if update:
                        if not new_name.strip():
                            st.error("กรุณากรอกชื่ออาหาร")
                        else:
                            cursor.execute("""
                                UPDATE foods
                                SET name = ?,
                                    category = ?,
                                    expiry_date = ?
                                WHERE id = ?
                            """, (
                                new_name.strip(),
                                new_category,
                                new_expiry.isoformat(),
                                food_id
                            ))

                            conn.commit()
                            st.success("แก้ไขข้อมูลสำเร็จ")
                            st.rerun()

                # ลบรายการอาหาร
                if st.button(
                    "🗑️ ลบรายการนี้",
                    key=f"delete_{food_id}"
                ):
                    cursor.execute(
                        "DELETE FROM foods WHERE id = ?",
                        (food_id,)
                    )
                    conn.commit()
                    st.rerun()

else:
    st.info("ยังไม่มีรายการอาหาร กรุณาเพิ่มข้อมูลอาหาร")

# -----------------------------
# ปิดการเชื่อมต่อฐานข้อมูล
# -----------------------------
conn.close()
