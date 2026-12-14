from contextlib import contextmanager
from datetime import date
from html import escape
from pathlib import Path
import sqlite3
import unicodedata

import streamlit as st


# =========================================================
# 기본 설정
# =========================================================

st.set_page_config(
    page_title="운동센터 출결관리",
    page_icon="💪",
    layout="wide",
    initial_sidebar_state="collapsed",
    menu_items={
        "Get Help": None,
        "Report a bug": None,
        "About": None,
    },
)

APP_DIR = Path(__file__).resolve().parent
DB_PATH = APP_DIR / "회원정보.db"
PAGE_SIZE = 20


# =========================================================
# 화면 디자인
# 외부 글꼴이나 이미지 없이 작동합니다.
# =========================================================

st.markdown(
    """
    <style>
    #MainMenu,
    header,
    footer,
    [data-testid="stToolbar"],
    [data-testid="stDecoration"],
    [data-testid="stStatusWidget"] {
        display: none !important;
    }

    html, body, [class*="css"] {
        font-family: "맑은 고딕", "Apple SD Gothic Neo", sans-serif;
    }

    .block-container {
        max-width: 1200px;
        padding-top: 2rem;
        padding-bottom: 3rem;
    }

    div[data-testid="stButton"] button {
        min-height: 56px;
        border-radius: 12px;
        font-weight: 700;
    }

    div[data-testid="stButton"] button p {
        font-size: 18px;
    }

    .empty-member {
        min-height: 56px;
        border: 1px dashed #cbd5e1;
        border-radius: 12px;
        display: flex;
        align-items: center;
        justify-content: center;
        color: #64748b;
        margin-bottom: 16px;
    }

    .history-wrap {
        overflow-x: auto;
    }

    .history-table {
        width: 100%;
        border-collapse: collapse;
        margin-top: 10px;
    }

    .history-table th {
        background: #f1f5f9;
        color: #0f172a;
        text-align: left;
        padding: 12px;
        border-bottom: 1px solid #cbd5e1;
        white-space: nowrap;
    }

    .history-table td {
        padding: 12px;
        border-bottom: 1px solid #e2e8f0;
        white-space: nowrap;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


# =========================================================
# 데이터베이스
# 작업이 끝나면 연결을 닫고, 오류가 나면 저장을 취소합니다.
# =========================================================

@contextmanager
def database(write=False):
    connection = sqlite3.connect(
        str(DB_PATH),
        timeout=15,
    )
    connection.row_factory = sqlite3.Row

    try:
        connection.execute("PRAGMA foreign_keys = ON")

        if write:
            connection.execute("BEGIN IMMEDIATE")

        yield connection

        if write:
            connection.commit()

    except Exception:
        if write:
            connection.rollback()
        raise

    finally:
        connection.close()


def initialize_database():
    with database(write=True) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS members (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                created_on TEXT NOT NULL
            )
            """
        )

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                member_id INTEGER NOT NULL,
                event_date TEXT NOT NULL,
                kind TEXT NOT NULL
                    CHECK (kind IN ('최초등록', '연장등록', '출석')),
                amount INTEGER NOT NULL,
                cancelled INTEGER NOT NULL DEFAULT 0
                    CHECK (cancelled IN (0, 1)),
                cancelled_on TEXT,
                FOREIGN KEY (member_id) REFERENCES members(id),
                CHECK (
                    (kind = '출석' AND amount = -1)
                    OR
                    (kind IN ('최초등록', '연장등록') AND amount > 0)
                )
            )
            """
        )

        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_events_member
            ON events(member_id, id)
            """
        )


def get_members():
    with database() as connection:
        rows = connection.execute(
            """
            SELECT
                m.id,
                m.name,
                m.created_on,
                COALESCE(
                    SUM(
                        CASE
                            WHEN e.cancelled = 0 THEN e.amount
                            ELSE 0
                        END
                    ),
                    0
                ) AS remaining,
                COALESCE(
                    SUM(
                        CASE
                            WHEN e.amount > 0 AND e.cancelled = 0
                            THEN e.amount
                            ELSE 0
                        END
                    ),
                    0
                ) AS registered,
                COALESCE(
                    SUM(
                        CASE
                            WHEN e.kind = '출석' AND e.cancelled = 0
                            THEN 1
                            ELSE 0
                        END
                    ),
                    0
                ) AS attended
            FROM members AS m
            LEFT JOIN events AS e ON e.member_id = m.id
            GROUP BY m.id, m.name, m.created_on
            """
        ).fetchall()

    return sorted(
        [dict(row) for row in rows],
        key=lambda item: unicodedata.normalize("NFC", item["name"]),
    )


def get_history(member_id):
    with database() as connection:
        rows = connection.execute(
            """
            SELECT *
            FROM events
            WHERE member_id = ?
            ORDER BY id DESC
            """,
            (member_id,),
        ).fetchall()

    return [dict(row) for row in rows]


def add_member(name, count):
    name = unicodedata.normalize("NFC", name.strip())

    if not name:
        raise ValueError("회원 이름을 입력해 주세요.")

    if len(name) > 30:
        raise ValueError("회원 이름은 서른 글자 이내로 입력해 주세요.")

    if count < 1:
        raise ValueError("등록 회차는 한 회 이상이어야 합니다.")

    today = date.today().isoformat()

    with database(write=True) as connection:
        existing = connection.execute(
            "SELECT id FROM members WHERE name = ?",
            (name,),
        ).fetchone()

        if existing:
            raise ValueError(
                "같은 이름의 회원이 있습니다. "
                "기존 회원은 이름을 눌러 연장등록해 주세요. "
                "동명이인은 이름 뒤에 구분할 글자를 붙여 주세요."
            )

        cursor = connection.execute(
            """
            INSERT INTO members(name, created_on)
            VALUES (?, ?)
            """,
            (name, today),
        )
        member_id = cursor.lastrowid

        connection.execute(
            """
            INSERT INTO events(
                member_id, event_date, kind, amount
            )
            VALUES (?, ?, '최초등록', ?)
            """,
            (member_id, today, count),
        )

    return member_id


def extend_registration(member_id, count):
    if count < 1:
        raise ValueError("연장 회차는 한 회 이상이어야 합니다.")

    with database(write=True) as connection:
        connection.execute(
            """
            INSERT INTO events(
                member_id, event_date, kind, amount
            )
            VALUES (?, ?, '연장등록', ?)
            """,
            (member_id, date.today().isoformat(), count),
        )


def mark_attendance(member_id, allow_same_day):
    today = date.today().isoformat()

    with database(write=True) as connection:
        remaining = connection.execute(
            """
            SELECT COALESCE(
                SUM(
                    CASE
                        WHEN cancelled = 0 THEN amount
                        ELSE 0
                    END
                ),
                0
            )
            FROM events
            WHERE member_id = ?
            """,
            (member_id,),
        ).fetchone()[0]

        if remaining < 1:
            raise ValueError(
                "남은 회차가 없습니다. 먼저 연장등록해 주세요."
            )

        same_day = connection.execute(
            """
            SELECT id
            FROM events
            WHERE member_id = ?
              AND kind = '출석'
              AND event_date = ?
              AND cancelled = 0
            LIMIT 1
            """,
            (member_id, today),
        ).fetchone()

        if same_day and not allow_same_day:
            raise ValueError(
                "오늘 이미 출석한 회원입니다. "
                "한 번 더 차감하려면 확인란을 선택해 주세요."
            )

        connection.execute(
            """
            INSERT INTO events(
                member_id, event_date, kind, amount
            )
            VALUES (?, ?, '출석', -1)
            """,
            (member_id, today),
        )


def cancel_attendance(member_id, event_id):
    with database(write=True) as connection:
        cursor = connection.execute(
            """
            UPDATE events
            SET cancelled = 1,
                cancelled_on = ?
            WHERE id = ?
              AND member_id = ?
              AND kind = '출석'
              AND cancelled = 0
            """,
            (
                date.today().isoformat(),
                event_id,
                member_id,
            ),
        )

        if cursor.rowcount != 1:
            raise ValueError(
                "이미 취소되었거나 취소할 수 없는 출석입니다."
            )


# =========================================================
# 화면 보조 함수
# =========================================================

def refresh_with_message(message):
    st.session_state["notice"] = message
    st.rerun()


def show_history(history):
    if not history:
        st.info("아직 등록 및 출석 내역이 없습니다.")
        return

    table_rows = []

    for event in history:
        if event["cancelled"]:
            category = "출석 취소"
            change = "차감 없음"
            note = (
                f"{event['cancelled_on']} 취소 · 한 회 복구"
            )
        elif event["kind"] == "출석":
            category = "출석"
            change = "한 회 차감"
            note = "출석 완료"
        else:
            category = event["kind"]
            change = f"{event['amount']}회 추가"
            note = "등록 완료"

        values = [
            event["event_date"],
            category,
            change,
            note,
        ]

        cells = "".join(
            f"<td>{escape(str(value))}</td>"
            for value in values
        )
        table_rows.append(f"<tr>{cells}</tr>")

    st.markdown(
        """
        <div class="history-wrap">
            <table class="history-table">
                <thead>
                    <tr>
                        <th>날짜</th>
                        <th>구분</th>
                        <th>회차 변경</th>
                        <th>처리 내용</th>
                    </tr>
                </thead>
                <tbody>
        """
        + "".join(table_rows)
        + """
                </tbody>
            </table>
        </div>
        """,
        unsafe_allow_html=True,
    )


# =========================================================
# 앱 시작
# =========================================================

try:
    initialize_database()
except sqlite3.Error:
    st.error(
        "저장 파일을 열 수 없습니다. "
        "앱 폴더에 파일을 저장할 수 있는지 확인해 주세요."
    )
    st.stop()

if "selected_member" not in st.session_state:
    st.session_state["selected_member"] = None

if "member_page" not in st.session_state:
    st.session_state["member_page"] = 0

st.title("운동센터 출결관리")
st.caption(
    f"오늘: {date.today().isoformat()} · "
    "회원 이름을 누른 뒤 출석이나 연장등록을 처리하세요."
)

notice = st.session_state.pop("notice", None)
if notice:
    st.success(notice)


# =========================================================
# 신규 회원 등록
# =========================================================

with st.expander("새 회원 등록", expanded=False):
    st.caption(
        "신규 회원만 등록하세요. "
        "기존 회원의 회차 추가는 아래 회원 이름을 누른 뒤 처리합니다."
    )

    with st.form("new_member_form", clear_on_submit=True):
        new_name = st.text_input(
            "회원 이름",
            max_chars=30,
            placeholder="회원 이름을 입력하세요",
        )

        initial_count = st.number_input(
            "최초 등록 회차",
            min_value=1,
            max_value=10000,
            value=8,
            step=1,
        )

        create_submitted = st.form_submit_button(
            "회원 등록",
            width="stretch",
        )

    if create_submitted:
        try:
            member_id = add_member(
                new_name,
                int(initial_count),
            )
        except ValueError as error:
            st.error(str(error))
        except sqlite3.Error:
            st.error(
                "회원 등록을 저장하지 못했습니다. 잠시 후 다시 시도해 주세요."
            )
        else:
            st.session_state["selected_member"] = member_id

            updated_members = get_members()
            member_position = next(
                index
                for index, member in enumerate(updated_members)
                if member["id"] == member_id
            )
            st.session_state["member_page"] = (
                member_position // PAGE_SIZE
            )

            refresh_with_message(
                f"{new_name.strip()} 회원의 "
                f"{int(initial_count)}회 등록이 완료되었습니다."
            )


# =========================================================
# 메인 회원 목록: 다섯 칸씩 네 줄
# =========================================================

try:
    members = get_members()
except sqlite3.Error:
    st.error("회원 목록을 불러오지 못했습니다.")
    st.stop()

st.subheader("회원 목록")
st.caption(
    f"전체 {len(members)}명 · 가나다순 · "
    "이름을 누르는 것만으로는 회차가 차감되지 않습니다."
)

page_count = max(
    1,
    (len(members) + PAGE_SIZE - 1) // PAGE_SIZE,
)

st.session_state["member_page"] = min(
    max(0, st.session_state["member_page"]),
    page_count - 1,
)

current_page = st.session_state["member_page"]

if page_count > 1:
    previous_column, page_column, next_column = st.columns(
        [1, 2, 1]
    )

    with previous_column:
        if st.button(
            "이전 회원",
            disabled=current_page == 0,
            width="stretch",
        ):
            st.session_state["member_page"] -= 1
            st.rerun()

    with page_column:
        st.write(f"현재 {current_page + 1}쪽 / 전체 {page_count}쪽")

    with next_column:
        if st.button(
            "다음 회원",
            disabled=current_page >= page_count - 1,
            width="stretch",
        ):
            st.session_state["member_page"] += 1
            st.rerun()

start = current_page * PAGE_SIZE
visible_members = members[start:start + PAGE_SIZE]

with st.container(border=True):
    for row_index in range(4):
        columns = st.columns(5)

        for column_index, column in enumerate(columns):
            member_index = row_index * 5 + column_index

            with column:
                if member_index < len(visible_members):
                    member = visible_members[member_index]

                    is_selected = (
                        st.session_state["selected_member"]
                        == member["id"]
                    )

                    if st.button(
                        member["name"],
                        key=f"member_{member['id']}",
                        type="primary" if is_selected else "secondary",
                        width="stretch",
                    ):
                        st.session_state["selected_member"] = (
                            member["id"]
                        )
                        st.rerun()
                else:
                    st.markdown(
                        '<div class="empty-member">빈자리</div>',
                        unsafe_allow_html=True,
                    )

if not members:
    st.info("위의 ‘새 회원 등록’을 눌러 회원을 먼저 등록해 주세요.")


# =========================================================
# 선택한 회원 정보
# =========================================================

selected_id = st.session_state["selected_member"]

selected_member = next(
    (
        member
        for member in members
        if member["id"] == selected_id
    ),
    None,
)

if selected_member is None:
    if members:
        st.info("위에서 회원 이름을 눌러 주세요.")
    st.stop()

st.divider()
st.subheader(f"{selected_member['name']} 회원 등록 정보")

first_column, second_column, third_column = st.columns(3)

with first_column:
    st.metric(
        "남은 회차",
        f"{selected_member['remaining']}회",
    )

with second_column:
    st.metric(
        "누적 등록 회차",
        f"{selected_member['registered']}회",
    )

with third_column:
    st.metric(
        "사용한 회차",
        f"{selected_member['attended']}회",
    )

try:
    history = get_history(selected_id)
except sqlite3.Error:
    st.error("회원 내역을 불러오지 못했습니다.")
    st.stop()

today = date.today().isoformat()

today_attended = any(
    event["kind"] == "출석"
    and event["event_date"] == today
    and not event["cancelled"]
    for event in history
)

attendance_column, extension_column = st.columns(2)


# =========================================================
# 출석 처리
# =========================================================

with attendance_column:
    with st.container(border=True):
        st.markdown("### 출석 처리")
        st.write(f"출석일: {today}")
        st.caption("출석 처리 시 남은 회차에서 한 회가 차감됩니다.")

        if today_attended:
            st.warning("오늘 출석 기록이 있습니다.")

        with st.form(f"attendance_form_{selected_id}"):
            allow_same_day = False

            if today_attended:
                allow_same_day = st.checkbox(
                    "오늘 한 번 더 운동하여 한 회를 추가 차감합니다.",
                    value=False,
                )

            attendance_submitted = st.form_submit_button(
                "출석 처리 · 한 회 차감",
                type="primary",
                disabled=selected_member["remaining"] < 1,
                width="stretch",
            )

        if selected_member["remaining"] < 1:
            st.warning("남은 회차가 없습니다. 연장등록해 주세요.")

        if attendance_submitted:
            try:
                mark_attendance(
                    selected_id,
                    allow_same_day,
                )
            except ValueError as error:
                st.error(str(error))
            except sqlite3.Error:
                st.error(
                    "출석을 저장하지 못했습니다. "
                    "잠시 후 다시 시도해 주세요."
                )
            else:
                refresh_with_message(
                    f"{selected_member['name']} 회원의 "
                    "출석이 처리되었습니다. 한 회 차감했습니다."
                )


# =========================================================
# 연장등록
# =========================================================

with extension_column:
    with st.container(border=True):
        st.markdown("### 연장등록")
        st.caption(
            "현재 남은 회차는 유지하고, 입력한 회차만큼 추가합니다."
        )

        with st.form(f"extension_form_{selected_id}"):
            extension_count = st.number_input(
                "추가할 회차",
                min_value=1,
                max_value=10000,
                value=10,
                step=1,
                key=f"extension_count_{selected_id}",
            )

            extension_submitted = st.form_submit_button(
                "연장등록 · 회차 추가",
                width="stretch",
            )

        if extension_submitted:
            try:
                extend_registration(
                    selected_id,
                    int(extension_count),
                )
            except ValueError as error:
                st.error(str(error))
            except sqlite3.Error:
                st.error(
                    "연장등록을 저장하지 못했습니다. "
                    "잠시 후 다시 시도해 주세요."
                )
            else:
                refresh_with_message(
                    f"{selected_member['name']} 회원의 "
                    f"{int(extension_count)}회 연장등록이 완료되었습니다."
                )


# =========================================================
# 실수로 처리한 출석 취소
# =========================================================

active_attendance = [
    event
    for event in history
    if event["kind"] == "출석"
    and not event["cancelled"]
]

if active_attendance:
    attendance_by_id = {
        event["id"]: event
        for event in active_attendance
    }

    with st.expander("잘못 누른 출석 취소"):
        st.caption(
            "취소할 출석을 선택하면 한 회가 복구됩니다. "
            "취소 기록은 내역에 남습니다."
        )

        with st.form(f"cancel_form_{selected_id}"):
            cancel_id = st.selectbox(
                "취소할 출석",
                options=list(attendance_by_id.keys()),
                format_func=lambda event_id: (
                    f"{attendance_by_id[event_id]['event_date']} 출석"
                    f" · 기록번호 {event_id}"
                ),
            )

            confirm_cancel = st.checkbox(
                "선택한 출석을 취소하고 한 회를 복구합니다."
            )

            cancel_submitted = st.form_submit_button(
                "선택한 출석 취소",
                width="stretch",
            )

        if cancel_submitted:
            if not confirm_cancel:
                st.warning("취소 확인란을 먼저 선택해 주세요.")
            else:
                try:
                    cancel_attendance(
                        selected_id,
                        cancel_id,
                    )
                except ValueError as error:
                    st.error(str(error))
                except sqlite3.Error:
                    st.error(
                        "출석 취소를 저장하지 못했습니다. "
                        "잠시 후 다시 시도해 주세요."
                    )
                else:
                    refresh_with_message(
                        "선택한 출석을 취소했습니다. 한 회가 복구되었습니다."
                    )


# =========================================================
# 등록 및 출석 내역
# =========================================================

st.subheader("등록 및 출석 내역")
st.caption("최근에 처리한 내역부터 표시합니다.")
show_history(history)

st.divider()
st.caption(
    "회원 정보는 이 컴퓨터의 앱 폴더에 자동 저장됩니다. "
    "컴퓨터를 옮길 때는 회원정보 저장 파일도 함께 옮겨 주세요."
)
