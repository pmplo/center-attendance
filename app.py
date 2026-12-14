from contextlib import contextmanager
from datetime import date, datetime
from html import escape
from pathlib import Path
import json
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

DB_PATH = Path(__file__).resolve().parent / "회원정보.db"
PAGE_SIZE = 20

st.markdown(
    """
    <style>
    #MainMenu, header, footer,
    [data-testid="stToolbar"],
    [data-testid="stDecoration"],
    [data-testid="stStatusWidget"] {
        display: none !important;
    }

    .block-container {
        max-width: 1200px;
        padding-top: 2rem;
        padding-bottom: 3rem;
    }

    div[data-testid="stButton"] button {
        min-height: 54px;
        border-radius: 12px;
        font-weight: bold;
    }

    div[data-testid="stButton"] button p {
        font-size: 18px;
    }

    .empty-member {
        min-height: 54px;
        border: 1px dashed #cbd5e1;
        border-radius: 12px;
        display: flex;
        align-items: center;
        justify-content: center;
        color: #64748b;
        margin-bottom: 16px;
    }

    .table-wrap {
        overflow-x: auto;
    }

    .record-table {
        width: 100%;
        border-collapse: collapse;
    }

    .record-table th {
        background: #f1f5f9;
        color: #0f172a;
    }

    .record-table th,
    .record-table td {
        text-align: left;
        padding: 12px;
        border-bottom: 1px solid #cbd5e1;
        white-space: nowrap;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


# =========================================================
# 데이터베이스 연결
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
                    CHECK (
                        kind IN ('최초등록', '연장등록', '출석')
                    ),
                amount INTEGER NOT NULL,
                cancelled INTEGER NOT NULL DEFAULT 0
                    CHECK (cancelled IN (0, 1)),
                cancelled_on TEXT,
                FOREIGN KEY (member_id) REFERENCES members(id),
                CHECK (
                    (kind = '출석' AND amount = -1)
                    OR
                    (
                        kind IN ('최초등록', '연장등록')
                        AND amount > 0
                    )
                )
            )
            """
        )

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS change_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                member_id INTEGER NOT NULL,
                changed_at TEXT NOT NULL,
                details TEXT NOT NULL,
                FOREIGN KEY (member_id) REFERENCES members(id)
            )
            """
        )

        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_events_member
            ON events(member_id, id)
            """
        )


def normalize_name(name):
    name = unicodedata.normalize("NFC", name.strip())

    if not name:
        raise ValueError("회원 이름을 입력해 주세요.")

    if len(name) > 30:
        raise ValueError(
            "회원 이름은 서른 글자 이내로 입력해 주세요."
        )

    return name


def get_balance(connection, member_id):
    row = connection.execute(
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
    ).fetchone()

    return int(row[0])


def require_member(connection, member_id):
    member = connection.execute(
        "SELECT * FROM members WHERE id = ?",
        (member_id,),
    ).fetchone()

    if member is None:
        raise ValueError(
            "회원을 찾을 수 없습니다. 화면을 새로고침해 주세요."
        )

    return member


def write_log(connection, member_id, details):
    connection.execute(
        """
        INSERT INTO change_logs(
            member_id, changed_at, details
        )
        VALUES (?, ?, ?)
        """,
        (
            member_id,
            datetime.now().isoformat(
                sep=" ",
                timespec="seconds",
            ),
            details,
        ),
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
                            WHEN e.amount > 0
                             AND e.cancelled = 0
                            THEN e.amount
                            ELSE 0
                        END
                    ),
                    0
                ) AS registered,
                COALESCE(
                    SUM(
                        CASE
                            WHEN e.kind = '출석'
                             AND e.cancelled = 0
                            THEN 1
                            ELSE 0
                        END
                    ),
                    0
                ) AS attended
            FROM members AS m
            LEFT JOIN events AS e
                ON e.member_id = m.id
            GROUP BY m.id, m.name, m.created_on
            """
        ).fetchall()

    return sorted(
        [dict(row) for row in rows],
        key=lambda member: unicodedata.normalize(
            "NFC",
            member["name"],
        ),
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


def get_change_logs(member_id):
    with database() as connection:
        rows = connection.execute(
            """
            SELECT *
            FROM change_logs
            WHERE member_id = ?
            ORDER BY id DESC
            """,
            (member_id,),
        ).fetchall()

    return [dict(row) for row in rows]


# =========================================================
# 회원 등록 및 출석
# =========================================================

def add_member(name, count):
    name = normalize_name(name)

    if count < 1:
        raise ValueError(
            "등록 회차는 한 회 이상이어야 합니다."
        )

    today = date.today().isoformat()

    with database(write=True) as connection:
        existing = connection.execute(
            "SELECT id FROM members WHERE name = ?",
            (name,),
        ).fetchone()

        if existing:
            raise ValueError(
                "같은 이름의 회원이 있습니다. "
                "기존 회원이면 연장등록해 주세요. "
                "동명이인은 이름 뒤에 구분 글자를 붙여 주세요."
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
        raise ValueError(
            "연장 회차는 한 회 이상이어야 합니다."
        )

    with database(write=True) as connection:
        require_member(connection, member_id)

        connection.execute(
            """
            INSERT INTO events(
                member_id, event_date, kind, amount
            )
            VALUES (?, ?, '연장등록', ?)
            """,
            (
                member_id,
                date.today().isoformat(),
                count,
            ),
        )


def mark_attendance(member_id, allow_same_day):
    today = date.today().isoformat()

    with database(write=True) as connection:
        require_member(connection, member_id)

        if get_balance(connection, member_id) < 1:
            raise ValueError(
                "남은 회차가 없습니다. 먼저 연장등록해 주세요."
            )

        same_day = connection.execute(
            """
            SELECT id
            FROM events
            WHERE member_id = ?
              AND event_date = ?
              AND kind = '출석'
              AND cancelled = 0
            LIMIT 1
            """,
            (member_id, today),
        ).fetchone()

        if same_day and not allow_same_day:
            raise ValueError(
                "오늘 이미 출석했습니다. "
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
        require_member(connection, member_id)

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
# 새 기능: 이름 변경
# =========================================================

def rename_member(member_id, new_name):
    new_name = normalize_name(new_name)

    with database(write=True) as connection:
        member = require_member(connection, member_id)
        old_name = member["name"]

        if old_name == new_name:
            raise ValueError(
                "기존 이름과 같습니다. 바꿀 이름을 입력해 주세요."
            )

        duplicate = connection.execute(
            """
            SELECT id
            FROM members
            WHERE name = ? AND id != ?
            """,
            (new_name, member_id),
        ).fetchone()

        if duplicate:
            raise ValueError(
                "이미 사용 중인 이름입니다. "
                "동명이인은 구분 글자를 붙여 주세요."
            )

        connection.execute(
            """
            UPDATE members
            SET name = ?
            WHERE id = ?
            """,
            (new_name, member_id),
        )

        write_log(
            connection,
            member_id,
            f"회원 이름 변경: {old_name} → {new_name}",
        )


# =========================================================
# 새 기능: 등록 회차 정정
# 기존 등록 내역의 회차를 수정하고 변경 이력을 남깁니다.
# =========================================================

def correct_registration(member_id, event_id, new_count):
    if new_count < 1:
        raise ValueError(
            "정정할 회차는 한 회 이상이어야 합니다."
        )

    with database(write=True) as connection:
        require_member(connection, member_id)

        event = connection.execute(
            """
            SELECT *
            FROM events
            WHERE id = ?
              AND member_id = ?
              AND kind IN ('최초등록', '연장등록')
              AND cancelled = 0
            """,
            (event_id, member_id),
        ).fetchone()

        if event is None:
            raise ValueError(
                "정정할 등록 내역을 찾을 수 없습니다."
            )

        old_count = event["amount"]

        if new_count == old_count:
            raise ValueError(
                "기존 회차와 같습니다. 변경할 회차를 입력해 주세요."
            )

        difference = new_count - old_count
        new_balance = (
            get_balance(connection, member_id)
            + difference
        )

        if new_balance < 0:
            raise ValueError(
                "정정하면 남은 회차가 음수가 됩니다. "
                "등록 내역과 출석 기록을 먼저 확인해 주세요."
            )

        connection.execute(
            """
            UPDATE events
            SET amount = ?
            WHERE id = ? AND member_id = ?
            """,
            (new_count, event_id, member_id),
        )

        write_log(
            connection,
            member_id,
            (
                f"{event['event_date']} "
                f"{event['kind']} 정정"
                f" · 기록번호 {event_id}"
                f" · {old_count}회 → {new_count}회"
                f" · 남은 회차 {difference:+d}회 변경"
            ),
        )


# =========================================================
# 새 기능: 회원 삭제
# 이름 재입력과 확인을 거쳐 관련 자료를 함께 삭제합니다.
# =========================================================

def delete_member(member_id, typed_name):
    typed_name = unicodedata.normalize(
        "NFC",
        typed_name.strip(),
    )

    with database(write=True) as connection:
        member = require_member(connection, member_id)

        if typed_name != member["name"]:
            raise ValueError(
                "입력한 이름이 회원 이름과 다릅니다."
            )

        connection.execute(
            "DELETE FROM change_logs WHERE member_id = ?",
            (member_id,),
        )

        connection.execute(
            "DELETE FROM events WHERE member_id = ?",
            (member_id,),
        )

        connection.execute(
            "DELETE FROM members WHERE id = ?",
            (member_id,),
        )


# =========================================================
# 전체 자료 백업
# 같은 시점의 자료를 하나의 파일로 내려받습니다.
# =========================================================

def make_backup():
    with database() as connection:
        connection.execute("BEGIN")

        members = [
            dict(row)
            for row in connection.execute(
                "SELECT * FROM members ORDER BY id"
            ).fetchall()
        ]

        events = [
            dict(row)
            for row in connection.execute(
                "SELECT * FROM events ORDER BY id"
            ).fetchall()
        ]

        change_logs = [
            dict(row)
            for row in connection.execute(
                "SELECT * FROM change_logs ORDER BY id"
            ).fetchall()
        ]

        connection.commit()

    backup = {
        "자료종류": "운동센터 출결관리 전체 백업",
        "자료버전": 1,
        "백업시각": datetime.now().isoformat(
            sep=" ",
            timespec="seconds",
        ),
        "회원": members,
        "등록및출석": events,
        "변경기록": change_logs,
    }

    return json.dumps(
        backup,
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")


# =========================================================
# 화면 보조 기능
# =========================================================

def show_table(headers, rows):
    if not rows:
        st.info("표시할 내역이 없습니다.")
        return

    header_html = "".join(
        f"<th>{escape(str(header))}</th>"
        for header in headers
    )

    body_html = ""

    for row in rows:
        cells = "".join(
            f"<td>{escape(str(value))}</td>"
            for value in row
        )
        body_html += f"<tr>{cells}</tr>"

    st.markdown(
        (
            '<div class="table-wrap">'
            '<table class="record-table">'
            f"<thead><tr>{header_html}</tr></thead>"
            f"<tbody>{body_html}</tbody>"
            "</table></div>"
        ),
        unsafe_allow_html=True,
    )


def refresh_with_message(message):
    st.session_state["notice"] = message
    st.rerun()


def perform_action(function, arguments, message):
    try:
        function(*arguments)
    except ValueError as error:
        st.error(str(error))
    except sqlite3.Error:
        st.error(
            "자료를 저장하지 못했습니다. "
            "잠시 후 다시 시도해 주세요."
        )
    else:
        refresh_with_message(message)


# =========================================================
# 앱 시작
# =========================================================

try:
    initialize_database()
    members = get_members()
except sqlite3.Error:
    st.error(
        "회원 자료를 열 수 없습니다. "
        "저장 공간과 파일 권한을 확인해 주세요."
    )
    st.stop()

st.session_state.setdefault("selected_member", None)
st.session_state.setdefault("member_page", 0)

st.title("운동센터 출결관리")
st.caption(
    f"오늘: {date.today().isoformat()} · "
    "회원 이름을 눌러 등록 정보와 출석을 관리하세요."
)

notice = st.session_state.pop("notice", None)
if notice:
    st.success(notice)


# =========================================================
# 신규 회원 등록
# =========================================================

with st.expander("새 회원 등록"):
    st.caption(
        "기존 회원의 회차 추가는 회원 선택 후 "
        "연장등록에서 처리하세요."
    )

    with st.form("new_member", clear_on_submit=True):
        new_name = st.text_input(
            "회원 이름",
            max_chars=30,
        )

        initial_count = st.number_input(
            "최초 등록 회차",
            min_value=1,
            max_value=10000,
            value=8,
            step=1,
        )

        submitted = st.form_submit_button(
            "회원 등록",
            width="stretch",
        )

    if submitted:
        try:
            new_id = add_member(
                new_name,
                int(initial_count),
            )
        except ValueError as error:
            st.error(str(error))
        except sqlite3.Error:
            st.error(
                "회원을 저장하지 못했습니다. "
                "잠시 후 다시 시도해 주세요."
            )
        else:
            st.session_state["selected_member"] = new_id

            updated_members = get_members()
            position = next(
                index
                for index, member in enumerate(updated_members)
                if member["id"] == new_id
            )

            st.session_state["member_page"] = (
                position // PAGE_SIZE
            )

            refresh_with_message(
                f"{new_name.strip()} 회원의 "
                f"{int(initial_count)}회 등록이 완료되었습니다."
            )


# =========================================================
# 회원 목록
# =========================================================

st.subheader("회원 목록")
st.caption(
    f"전체 {len(members)}명 · 가나다순 · "
    "이름을 누르는 것만으로는 차감되지 않습니다."
)

page_count = max(
    1,
    (len(members) + PAGE_SIZE - 1) // PAGE_SIZE,
)

current_page = min(
    max(0, st.session_state["member_page"]),
    page_count - 1,
)

st.session_state["member_page"] = current_page

if page_count > 1:
    left, middle, right = st.columns([1, 2, 1])

    with left:
        if st.button(
            "이전 회원",
            disabled=current_page == 0,
            width="stretch",
        ):
            st.session_state["member_page"] -= 1
            st.rerun()

    with middle:
        st.write(
            f"현재 {current_page + 1}쪽 / "
            f"전체 {page_count}쪽"
        )

    with right:
        if st.button(
            "다음 회원",
            disabled=current_page == page_count - 1,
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
            index = row_index * 5 + column_index

            with column:
                if index < len(visible_members):
                    member = visible_members[index]

                    selected = (
                        st.session_state["selected_member"]
                        == member["id"]
                    )

                    if st.button(
                        member["name"],
                        key=f"member_{member['id']}",
                        type=(
                            "primary"
                            if selected
                            else "secondary"
                        ),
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


# =========================================================
# 전체 자료 백업 버튼
# =========================================================

with st.expander("전체 자료 백업"):
    st.caption(
        "현재 회원, 등록, 출석, 변경 기록을 "
        "하나의 백업 파일로 내려받습니다."
    )
    st.warning(
        "이 파일에는 회원 정보가 들어 있습니다. "
        "깃허브나 단체 대화방에 올리지 마세요. "
        "이 버전에는 백업 파일 복원 화면은 없습니다."
    )

    try:
        backup_data = make_backup()
    except sqlite3.Error:
        st.error("백업 자료를 만들지 못했습니다.")
    else:
        st.download_button(
            "전체 자료 백업 내려받기",
            data=backup_data,
            file_name=(
                "운동센터_전체백업_"
                f"{datetime.now():%Y%m%d_%H%M%S}.json"
            ),
            mime="application/json",
            on_click="ignore",
        )


# =========================================================
# 선택 회원 확인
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
    else:
        st.info("새 회원 등록에서 회원을 추가해 주세요.")
    st.stop()

try:
    history = get_history(selected_id)
    change_logs = get_change_logs(selected_id)
except sqlite3.Error:
    st.error("회원 내역을 불러오지 못했습니다.")
    st.stop()

st.divider()
st.subheader(f"{selected_member['name']} 회원 등록 정보")

left, middle, right = st.columns(3)

with left:
    st.metric(
        "남은 회차",
        f"{selected_member['remaining']}회",
    )

with middle:
    st.metric(
        "누적 등록 회차",
        f"{selected_member['registered']}회",
    )

with right:
    st.metric(
        "사용한 회차",
        f"{selected_member['attended']}회",
    )


# =========================================================
# 출석과 연장등록
# =========================================================

today = date.today().isoformat()

today_attended = any(
    event["kind"] == "출석"
    and event["event_date"] == today
    and not event["cancelled"]
    for event in history
)

attendance_column, extension_column = st.columns(2)

with attendance_column:
    with st.container(border=True):
        st.markdown("### 출석 처리")
        st.write(f"출석일: {today}")

        if today_attended:
            st.warning("오늘 출석 기록이 있습니다.")

        with st.form(f"attendance_{selected_id}"):
            allow_same_day = False

            if today_attended:
                allow_same_day = st.checkbox(
                    "오늘 한 번 더 운동하여 한 회를 추가 차감합니다."
                )

            attendance_submitted = st.form_submit_button(
                "출석 처리 · 한 회 차감",
                type="primary",
                disabled=selected_member["remaining"] < 1,
                width="stretch",
            )

        if selected_member["remaining"] < 1:
            st.warning(
                "남은 회차가 없습니다. 연장등록해 주세요."
            )

        if attendance_submitted:
            perform_action(
                mark_attendance,
                (selected_id, allow_same_day),
                "출석 처리했습니다. 한 회를 차감했습니다.",
            )

with extension_column:
    with st.container(border=True):
        st.markdown("### 연장등록")
        st.caption(
            "남은 회차는 유지하고 입력한 회차만큼 추가합니다."
        )

        with st.form(f"extension_{selected_id}"):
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
            perform_action(
                extend_registration,
                (selected_id, int(extension_count)),
                f"{int(extension_count)}회 연장등록했습니다.",
            )


# =========================================================
# 회원 이름 변경
# =========================================================

st.markdown("### 회원 정보 수정")

with st.expander("회원 이름 변경"):
    st.caption(
        "이름만 변경됩니다. 기존 등록 및 출석 기록은 유지됩니다."
    )

    with st.form(
        f"rename_{selected_id}_{selected_member['name']}"
    ):
        changed_name = st.text_input(
            "변경할 회원 이름",
            value=selected_member["name"],
            max_chars=30,
        )

        rename_submitted = st.form_submit_button(
            "회원 이름 변경",
            width="stretch",
        )

    if rename_submitted:
        perform_action(
            rename_member,
            (selected_id, changed_name),
            "회원 이름을 변경했습니다.",
        )


# =========================================================
# 등록 회차 정정
# =========================================================

registrations = [
    event
    for event in history
    if event["kind"] in ("최초등록", "연장등록")
    and not event["cancelled"]
]

with st.expander("등록 회차 정정"):
    st.caption(
        "잘못 입력한 최초등록 또는 연장등록을 선택하세요. "
        "남은 회차도 차이만큼 자동으로 변경됩니다."
    )

    if not registrations:
        st.info("정정할 등록 내역이 없습니다.")

    else:
        registration_map = {
            event["id"]: event
            for event in registrations
        }

        correction_id = st.selectbox(
            "정정할 등록 내역",
            options=list(registration_map),
            format_func=lambda event_id: (
                f"{registration_map[event_id]['event_date']}"
                f" · {registration_map[event_id]['kind']}"
                f" · {registration_map[event_id]['amount']}회"
                f" · 기록번호 {event_id}"
            ),
            key=f"correction_select_{selected_id}",
        )

        target = registration_map[correction_id]

        with st.form(
            f"correction_{selected_id}_"
            f"{correction_id}_{target['amount']}"
        ):
            corrected_count = st.number_input(
                "올바른 등록 회차",
                min_value=1,
                max_value=10000,
                value=int(target["amount"]),
                step=1,
            )

            st.caption(
                f"현재 선택한 내역은 {target['amount']}회입니다. "
                "추가할 회차가 아니라 올바른 전체 회차를 입력하세요."
            )

            correction_confirmed = st.checkbox(
                "선택한 등록 내역과 회차를 확인했습니다."
            )

            correction_submitted = st.form_submit_button(
                "등록 회차 정정",
                width="stretch",
            )

        if correction_submitted:
            if not correction_confirmed:
                st.warning("확인란을 선택해 주세요.")
            else:
                perform_action(
                    correct_registration,
                    (
                        selected_id,
                        correction_id,
                        int(corrected_count),
                    ),
                    "등록 회차를 정정했습니다.",
                )


# =========================================================
# 출석 취소
# =========================================================

active_attendance = [
    event
    for event in history
    if event["kind"] == "출석"
    and not event["cancelled"]
]

with st.expander("잘못 누른 출석 취소"):
    if not active_attendance:
        st.info("취소할 출석 기록이 없습니다.")

    else:
        attendance_map = {
            event["id"]: event
            for event in active_attendance
        }

        with st.form(f"cancel_attendance_{selected_id}"):
            cancel_id = st.selectbox(
                "취소할 출석",
                options=list(attendance_map),
                format_func=lambda event_id: (
                    f"{attendance_map[event_id]['event_date']}"
                    f" 출석 · 기록번호 {event_id}"
                ),
            )

            cancellation_confirmed = st.checkbox(
                "이 출석을 취소하고 한 회를 복구합니다."
            )

            cancellation_submitted = st.form_submit_button(
                "선택한 출석 취소",
                width="stretch",
            )

        if cancellation_submitted:
            if not cancellation_confirmed:
                st.warning("확인란을 선택해 주세요.")
            else:
                perform_action(
                    cancel_attendance,
                    (selected_id, cancel_id),
                    "출석을 취소하고 한 회를 복구했습니다.",
                )


# =========================================================
# 회원 삭제
# =========================================================

with st.expander("회원 삭제"):
    st.error(
        "회원을 삭제하면 해당 회원의 등록, 출석, 변경 기록이 "
        "모두 삭제됩니다. 앱에서 되돌릴 수 없습니다."
    )

    st.caption(
        "필요한 자료가 있다면 위의 전체 자료 백업에서 "
        "먼저 파일을 내려받으세요."
    )

    with st.form(f"delete_member_{selected_id}"):
        typed_name = st.text_input(
            "삭제할 회원 이름을 똑같이 입력하세요",
            placeholder=selected_member["name"],
        )

        deletion_confirmed = st.checkbox(
            "이 회원의 모든 기록이 삭제되는 것을 확인했습니다."
        )

        deletion_submitted = st.form_submit_button(
            "회원과 모든 기록 삭제",
            width="stretch",
        )

    if deletion_submitted:
        if not deletion_confirmed:
            st.warning("삭제 확인란을 선택해 주세요.")

        else:
            try:
                delete_member(
                    selected_id,
                    typed_name,
                )
            except ValueError as error:
                st.error(str(error))
            except sqlite3.Error:
                st.error(
                    "회원을 삭제하지 못했습니다. "
                    "잠시 후 다시 시도해 주세요."
                )
            else:
                st.session_state["selected_member"] = None

                refresh_with_message(
                    "회원과 관련 기록을 삭제했습니다."
                )


# =========================================================
# 등록 및 출석 내역
# =========================================================

st.subheader("등록 및 출석 내역")
st.caption(
    "최근 내역부터 표시합니다. "
    "정정된 등록은 현재 회차로 표시되며, "
    "원래 회차는 아래 변경 기록에 남습니다."
)

history_rows = []

for event in history:
    if event["cancelled"]:
        category = "출석 취소"
        change = "차감 없음"
        detail = f"{event['cancelled_on']} 취소 · 한 회 복구"

    elif event["kind"] == "출석":
        category = "출석"
        change = "한 회 차감"
        detail = "출석 완료"

    else:
        category = event["kind"]
        change = f"{event['amount']}회 추가"
        detail = "등록 내역"

    history_rows.append(
        [
            event["event_date"],
            category,
            change,
            detail,
        ]
    )

show_table(
    ["날짜", "구분", "회차 변경", "처리 내용"],
    history_rows,
)


# =========================================================
# 이름 및 회차 변경 이력
# =========================================================

with st.expander("이름 및 등록 회차 변경 기록"):
    log_rows = [
        [
            log["changed_at"],
            log["details"],
        ]
        for log in change_logs
    ]

    show_table(
        ["변경 시각", "변경 내용"],
        log_rows,
    )

st.divider()
st.caption(
    "중요한 변경 전후에는 전체 자료 백업을 내려받아 보관하세요. "
    "클라우드의 로컬 저장 자료는 영구 보관이 보장되지 않습니다."
)
