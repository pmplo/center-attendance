 import base64
import binascii
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from html import escape
from io import BytesIO
import json
from pathlib import Path
import secrets
import sqlite3
import time
import unicodedata

from PIL import Image, ImageOps, UnidentifiedImageError
import streamlit as st


# =========================================================
# 기본 설정
# =========================================================

TITLE = "무브먼트 운동건강 관리센터"
DB_PATH = Path(__file__).resolve().parent / "회원정보.db"
PAGE_SIZE = 30
KST = timezone(timedelta(hours=9))

st.set_page_config(
    page_title=TITLE,
    page_icon="💪",
    layout="wide",
    initial_sidebar_state="collapsed",
    menu_items={
        "Get Help": None,
        "Report a bug": None,
        "About": None,
    },
)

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
        padding-top: 1.5rem;
        padding-bottom: 3rem;
    }

    div[data-testid="stButton"] button {
        min-height: 56px;
        border-radius: 12px;
        font-weight: bold;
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
        padding: 12px;
        border-bottom: 1px solid #cbd5e1;
        text-align: left;
        white-space: nowrap;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


def now_kst():
    return datetime.now(KST)


def today_text():
    return now_kst().date().isoformat()


# =========================================================
# 데이터베이스
# =========================================================

@contextmanager
def database(write=False):
    connection = sqlite3.connect(str(DB_PATH), timeout=15)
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

        existing_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(events)"
            ).fetchall()
        }

        additions = {
            "signature_png": "BLOB",
            "attended_at": "TEXT",
            "request_id": "TEXT",
            "signed_name": "TEXT",
        }

        for column_name, column_type in additions.items():
            if column_name not in existing_columns:
                connection.execute(
                    f"ALTER TABLE events "
                    f"ADD COLUMN {column_name} {column_type}"
                )

        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_events_member
            ON events(member_id, id)
            """
        )

        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_request_unique
            ON events(request_id)
            WHERE request_id IS NOT NULL
            """
        )


def require_member(connection, member_id):
    member = connection.execute(
        "SELECT * FROM members WHERE id = ?",
        (member_id,),
    ).fetchone()

    if member is None:
        raise ValueError("회원을 찾을 수 없습니다.")

    return member


def clean_name(name):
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
                            WHEN e.kind = '출석'
                             AND e.cancelled = 0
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
        key=lambda member: unicodedata.normalize(
            "NFC", member["name"]
        ),
    )


def get_history(member_id):
    with database() as connection:
        rows = connection.execute(
            """
            SELECT
                id, member_id, event_date, kind, amount,
                cancelled, cancelled_on, attended_at,
                signed_name,
                CASE
                    WHEN signature_png IS NOT NULL THEN 1
                    ELSE 0
                END AS has_signature
            FROM events
            WHERE member_id = ?
            ORDER BY id DESC
            """,
            (member_id,),
        ).fetchall()

    return [dict(row) for row in rows]


def get_logs(member_id):
    with database() as connection:
        rows = connection.execute(
            """
            SELECT changed_at, details
            FROM change_logs
            WHERE member_id = ?
            ORDER BY id DESC
            """,
            (member_id,),
        ).fetchall()

    return [dict(row) for row in rows]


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
            now_kst().isoformat(timespec="seconds"),
            details,
        ),
    )


# =========================================================
# 회원 관리
# =========================================================

def add_member(name, count):
    name = clean_name(name)

    if count < 1:
        raise ValueError("등록 회차는 한 회 이상이어야 합니다.")

    with database(write=True) as connection:
        duplicate = connection.execute(
            "SELECT id FROM members WHERE name = ?",
            (name,),
        ).fetchone()

        if duplicate:
            raise ValueError(
                "같은 이름의 회원이 있습니다. "
                "동명이인은 이름 뒤에 구분 글자를 붙여 주세요."
            )

        cursor = connection.execute(
            """
            INSERT INTO members(name, created_on)
            VALUES (?, ?)
            """,
            (name, today_text()),
        )

        member_id = cursor.lastrowid

        connection.execute(
            """
            INSERT INTO events(
                member_id, event_date, kind, amount
            )
            VALUES (?, ?, '최초등록', ?)
            """,
            (member_id, today_text(), count),
        )

    return member_id


def extend_registration(member_id, count):
    if count < 1:
        raise ValueError("연장 회차는 한 회 이상이어야 합니다.")

    with database(write=True) as connection:
        require_member(connection, member_id)

        connection.execute(
            """
            INSERT INTO events(
                member_id, event_date, kind, amount
            )
            VALUES (?, ?, '연장등록', ?)
            """,
            (member_id, today_text(), count),
        )


def rename_member(member_id, new_name):
    new_name = clean_name(new_name)

    with database(write=True) as connection:
        member = require_member(connection, member_id)

        if member["name"] == new_name:
            raise ValueError("기존 이름과 같습니다.")

        duplicate = connection.execute(
            """
            SELECT id FROM members
            WHERE name = ? AND id != ?
            """,
            (new_name, member_id),
        ).fetchone()

        if duplicate:
            raise ValueError("이미 사용 중인 이름입니다.")

        connection.execute(
            "UPDATE members SET name = ? WHERE id = ?",
            (new_name, member_id),
        )

        write_log(
            connection,
            member_id,
            f"이름 변경: {member['name']} → {new_name}",
        )


def correct_registration(member_id, event_id, new_count):
    if new_count < 1:
        raise ValueError("등록 회차는 한 회 이상이어야 합니다.")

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
            raise ValueError("등록 내역을 찾을 수 없습니다.")

        difference = new_count - event["amount"]

        if difference == 0:
            raise ValueError("기존 회차와 같습니다.")

        if get_balance(connection, member_id) + difference < 0:
            raise ValueError(
                "정정하면 남은 회차가 음수가 됩니다. "
                "출석 기록을 먼저 확인해 주세요."
            )

        connection.execute(
            "UPDATE events SET amount = ? WHERE id = ?",
            (new_count, event_id),
        )

        write_log(
            connection,
            member_id,
            (
                f"{event['event_date']} {event['kind']} 정정"
                f" · 기록번호 {event_id}"
                f" · {event['amount']}회 → {new_count}회"
            ),
        )


def cancel_attendance(member_id, event_id):
    with database(write=True) as connection:
        cursor = connection.execute(
            """
            UPDATE events
            SET cancelled = 1, cancelled_on = ?
            WHERE id = ?
              AND member_id = ?
              AND kind = '출석'
              AND cancelled = 0
            """,
            (today_text(), event_id, member_id),
        )

        if cursor.rowcount != 1:
            raise ValueError(
                "이미 취소되었거나 취소할 수 없는 출석입니다."
            )


def delete_member(member_id, typed_name):
    with database(write=True) as connection:
        member = require_member(connection, member_id)

        if clean_name(typed_name) != member["name"]:
            raise ValueError("입력한 회원 이름이 일치하지 않습니다.")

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
# 서명 이미지 검사
# =========================================================

def decode_signature(data_url):
    prefix = "data:image/png;base64,"

    if not isinstance(data_url, str):
        raise ValueError("서명 자료가 올바르지 않습니다.")

    if not data_url.startswith(prefix):
        raise ValueError("서명 이미지 형식이 올바르지 않습니다.")

    if len(data_url) > 1_500_000:
        raise ValueError(
            "서명 자료가 너무 큽니다. 다시 작성해 주세요."
        )

    try:
        raw = base64.b64decode(
            data_url[len(prefix):],
            validate=True,
        )

        with Image.open(BytesIO(raw)) as source:
            if (
                source.format != "PNG"
                or source.size != (900, 320)
            ):
                raise ValueError(
                    "서명 이미지 크기가 올바르지 않습니다."
                )

            rgba = source.convert("RGBA")

        background = Image.new("RGBA", rgba.size, "white")
        background.alpha_composite(rgba)
        image = background.convert("RGB")

        histogram = ImageOps.grayscale(image).histogram()

        if sum(histogram[:200]) < 80:
            raise ValueError(
                "서명을 확인할 수 없습니다. 다시 작성해 주세요."
            )

        output = BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()

    except ValueError:
        raise

    except (
        UnidentifiedImageError,
        OSError,
        binascii.Error,
    ):
        raise ValueError(
            "서명 이미지를 읽지 못했습니다. 다시 작성해 주세요."
        )


def save_signed_attendance(signing, payload):
    if not isinstance(payload, dict):
        raise ValueError("서명 자료가 올바르지 않습니다.")

    if payload.get("request_id") != signing["request_id"]:
        raise ValueError("서명 요청이 일치하지 않습니다.")

    if payload.get("consent") is not True:
        raise ValueError("서명 저장 확인란을 선택해 주세요.")

    signature = decode_signature(payload.get("image"))
    member_id = signing["member_id"]

    with database(write=True) as connection:
        existing = connection.execute(
            """
            SELECT id FROM events
            WHERE request_id = ?
            """,
            (signing["request_id"],),
        ).fetchone()

        if existing:
            return

        if time.time() - signing["started_at"] > 900:
            raise ValueError(
                "서명 대기 시간이 지났습니다. "
                "관리자가 다시 회원을 선택해 주세요."
            )

        member = require_member(connection, member_id)

        if member["name"] != signing["member_name"]:
            raise ValueError(
                "회원 정보가 변경되었습니다. "
                "관리자가 다시 회원을 선택해 주세요."
            )

        if get_balance(connection, member_id) < 1:
            raise ValueError(
                "남은 회차가 없습니다. 관리자에게 문의해 주세요."
            )

        same_day = connection.execute(
            """
            SELECT id FROM events
            WHERE member_id = ?
              AND event_date = ?
              AND kind = '출석'
              AND cancelled = 0
            LIMIT 1
            """,
            (member_id, today_text()),
        ).fetchone()

        if same_day and not signing["allow_same_day"]:
            raise ValueError(
                "오늘 이미 출석 처리되었습니다. "
                "관리자에게 확인해 주세요."
            )

        connection.execute(
            """
            INSERT INTO events(
                member_id, event_date, kind, amount,
                signature_png, attended_at,
                request_id, signed_name
            )
            VALUES (?, ?, '출석', -1, ?, ?, ?, ?)
            """,
            (
                member_id,
                today_text(),
                signature,
                now_kst().isoformat(timespec="seconds"),
                signing["request_id"],
                member["name"],
            ),
        )


# =========================================================
# 전체 자료 백업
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

        events = []

        for row in connection.execute(
            "SELECT * FROM events ORDER BY id"
        ).fetchall():
            event = dict(row)
            signature = event.pop("signature_png", None)

            event["signature_png_base64"] = (
                base64.b64encode(signature).decode("ascii")
                if signature
                else None
            )

            events.append(event)

        logs = [
            dict(row)
            for row in connection.execute(
                "SELECT * FROM change_logs ORDER BY id"
            ).fetchall()
        ]

        connection.commit()

    return json.dumps(
        {
            "자료종류": "무브먼트 출결관리 전체 백업",
            "자료버전": 2,
            "백업시각": now_kst().isoformat(timespec="seconds"),
            "회원": members,
            "등록및출석": events,
            "변경기록": logs,
        },
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")


# =========================================================
# 아이패드 서명판
# =========================================================

SIGN_HTML = """
<div class="signature-box">
    <p class="guide">
        아래 흰색 칸에 손가락이나 애플펜슬로 서명해 주세요.
    </p>

    <canvas
        class="sign-canvas"
        width="900"
        height="320"
        aria-label="회원 서명란">
    </canvas>

    <label class="consent-line">
        <input class="consent" type="checkbox">
        출석 확인을 위해 이 서명을 저장하는 것에 동의합니다.
    </label>

    <p class="message" role="status"></p>

    <div class="actions">
        <button class="clear-button" type="button">
            다시 쓰기
        </button>
        <button class="submit-button" type="button">
            서명하고 출석 완료
        </button>
    </div>
</div>
"""

SIGN_CSS = """
.signature-box {
    width: 100%;
    font-family: "맑은 고딕", "Apple SD Gothic Neo", sans-serif;
}

.guide {
    font-size: 18px;
    line-height: 1.6;
}

.sign-canvas {
    display: block;
    width: 100%;
    height: auto;
    aspect-ratio: 900 / 320;
    box-sizing: border-box;
    background: white;
    border: 2px solid #94a3b8;
    border-radius: 14px;
    touch-action: none;
    user-select: none;
    -webkit-user-select: none;
    -webkit-touch-callout: none;
}

.consent-line {
    display: flex;
    align-items: center;
    gap: 12px;
    margin-top: 20px;
    font-size: 17px;
    line-height: 1.6;
}

.consent {
    width: 24px;
    height: 24px;
    flex-shrink: 0;
}

.message {
    min-height: 28px;
    color: #b91c1c;
    font-size: 17px;
}

.actions {
    display: flex;
    gap: 14px;
    margin-top: 10px;
}

.actions button {
    min-height: 64px;
    padding: 12px 20px;
    border: 1px solid #94a3b8;
    border-radius: 12px;
    font-size: 19px;
    font-weight: bold;
    cursor: pointer;
}

.clear-button {
    flex: 1;
    background: #f1f5f9;
    color: #0f172a;
}

.submit-button {
    flex: 2;
    background: #166534;
    color: white;
}

button:disabled {
    opacity: 0.6;
    cursor: default;
}
"""

SIGN_JS = """
export default function(component) {
    const { parentElement, data, setTriggerValue } = component;

    const canvas = parentElement.querySelector(".sign-canvas");
    const context = canvas.getContext("2d");
    const clearButton = parentElement.querySelector(".clear-button");
    const submitButton = parentElement.querySelector(".submit-button");
    const consent = parentElement.querySelector(".consent");
    const message = parentElement.querySelector(".message");

    let pointerId = null;
    let previous = null;
    let totalLength = 0;
    let submitted = false;

    function initialize() {
        context.fillStyle = "#ffffff";
        context.fillRect(0, 0, canvas.width, canvas.height);
        context.strokeStyle = "#111827";
        context.fillStyle = "#111827";
        context.lineWidth = 4;
        context.lineCap = "round";
        context.lineJoin = "round";
        pointerId = null;
        previous = null;
        totalLength = 0;
    }

    function point(event) {
        const rect = canvas.getBoundingClientRect();

        return {
            x: (event.clientX - rect.left) * canvas.width / rect.width,
            y: (event.clientY - rect.top) * canvas.height / rect.height
        };
    }

    function pointerDown(event) {
        if (submitted || pointerId !== null) return;
        if (event.pointerType === "mouse" && event.button !== 0) return;

        event.preventDefault();
        pointerId = event.pointerId;
        previous = point(event);

        canvas.setPointerCapture(event.pointerId);

        context.beginPath();
        context.arc(previous.x, previous.y, 2, 0, Math.PI * 2);
        context.fill();

        message.textContent = "";
    }

    function pointerMove(event) {
        if (submitted || event.pointerId !== pointerId) return;

        event.preventDefault();
        const current = point(event);

        context.beginPath();
        context.moveTo(previous.x, previous.y);
        context.lineTo(current.x, current.y);
        context.stroke();

        totalLength += Math.hypot(
            current.x - previous.x,
            current.y - previous.y
        );

        previous = current;
    }

    function pointerEnd(event) {
        if (event.pointerId !== pointerId) return;

        event.preventDefault();

        if (canvas.hasPointerCapture(event.pointerId)) {
            canvas.releasePointerCapture(event.pointerId);
        }

        pointerId = null;
        previous = null;
    }

    function clearSignature() {
        if (submitted) return;
        initialize();
        message.textContent = "";
    }

    function submitSignature() {
        if (submitted) return;

        if (pointerId !== null) {
            message.textContent = "서명을 마친 뒤 눌러 주세요.";
            return;
        }

        if (totalLength < 20) {
            message.textContent = "서명란에 서명을 작성해 주세요.";
            return;
        }

        if (!consent.checked) {
            message.textContent = "서명 저장 확인란을 선택해 주세요.";
            return;
        }

        submitted = true;
        clearButton.disabled = true;
        submitButton.disabled = true;
        consent.disabled = true;

        message.style.color = "#166534";
        message.textContent = "출석을 저장하고 있습니다. 잠시 기다려 주세요.";

        setTriggerValue("submitted", {
            request_id: data.request_id,
            consent: true,
            image: canvas.toDataURL("image/png")
        });
    }

    initialize();

    canvas.addEventListener("pointerdown", pointerDown);
    canvas.addEventListener("pointermove", pointerMove);
    canvas.addEventListener("pointerup", pointerEnd);
    canvas.addEventListener("pointercancel", pointerEnd);
    clearButton.addEventListener("click", clearSignature);
    submitButton.addEventListener("click", submitSignature);

    return () => {
        canvas.removeEventListener("pointerdown", pointerDown);
        canvas.removeEventListener("pointermove", pointerMove);
        canvas.removeEventListener("pointerup", pointerEnd);
        canvas.removeEventListener("pointercancel", pointerEnd);
        clearButton.removeEventListener("click", clearSignature);
        submitButton.removeEventListener("click", submitSignature);
    };
}
"""


# =========================================================
# 화면 보조 함수
# =========================================================

def refresh(message=None):
    if message:
        st.session_state["mv_notice"] = message

    st.rerun()


def action(function, arguments, message):
    try:
        function(*arguments)
    except ValueError as error:
        st.error(str(error))
    except sqlite3.Error:
        st.error(
            "저장하지 못했습니다. 잠시 후 다시 시도해 주세요."
        )
    else:
        refresh(message)


def show_table(headers, rows):
    if not rows:
        st.info("표시할 내역이 없습니다.")
        return

    heading = "".join(
        f"<th>{escape(str(value))}</th>"
        for value in headers
    )

    body = "".join(
        "<tr>"
        + "".join(
            f"<td>{escape(str(value))}</td>"
            for value in row
        )
        + "</tr>"
        for row in rows
    )

    st.markdown(
        '<div class="table-wrap">'
        '<table class="record-table">'
        f"<thead><tr>{heading}</tr></thead>"
        f"<tbody>{body}</tbody>"
        "</table></div>",
        unsafe_allow_html=True,
    )


# =========================================================
# 앱 시작
# =========================================================

st.title(TITLE)

if not (
    hasattr(st.components, "v2")
    and hasattr(st.components.v2, "component")
):
    st.error(
        "서명 기능에 필요한 프로그램 업데이트가 필요합니다. "
        "설치 목록 파일을 안내된 내용으로 변경해 주세요."
    )
    st.stop()

signature_component = st.components.v2.component(
    "movement_signature_pad",
    html=SIGN_HTML,
    css=SIGN_CSS,
    js=SIGN_JS,
)

try:
    initialize_database()
except sqlite3.Error:
    st.error("회원 자료를 열 수 없습니다.")
    st.stop()

defaults = {
    "mv_view": "admin",
    "mv_admin_unlocked": False,
    "mv_selected_member": None,
    "mv_member_page": 0,
    "mv_signing": None,
    "mv_sign_attempt": 0,
    "mv_pin_failures": 0,
    "mv_pin_wait_until": 0.0,
    "mv_pin_form_version": 0,
}

for key, value in defaults.items():
    st.session_state.setdefault(key, value)

notice = st.session_state.pop("mv_notice", None)

if notice:
    st.success(notice)


# =========================================================
# 출석 완료 화면
# 관리 화면으로 자동 이동하지 않습니다.
# =========================================================

if st.session_state["mv_view"] == "complete":
    st.success("출석이 완료되었습니다.")
    st.subheader("아이패드를 관리자에게 돌려주세요.")
    st.write("서명이 저장되었으며 한 회가 차감되었습니다.")

    if st.button(
        "관리 화면으로 돌아가기",
        key="return_after_complete",
        width="stretch",
    ):
        st.session_state["mv_view"] = "admin"
        st.session_state["mv_admin_unlocked"] = False
        refresh()

    st.stop()


# =========================================================
# 회원 서명 전용 화면
# 이 화면에서는 관리자 메뉴를 만들지 않습니다.
# =========================================================

if st.session_state["mv_view"] == "sign":
    signing = st.session_state["mv_signing"]

    if signing is None:
        st.session_state["mv_view"] = "admin"
        st.session_state["mv_admin_unlocked"] = False
        refresh()

    st.subheader(f"{signing['member_name']} 회원님")
    st.write(f"출석일: {today_text()}")
    st.write(
        f"서명 요청 시 남은 회차: {signing['remaining']}회"
    )

    st.caption(
        "서명하고 출석을 완료하면 한 회가 차감됩니다. "
        "현재는 가짜 이름과 연습 서명으로 테스트해 주세요."
    )

    result = signature_component(
        data={"request_id": signing["request_id"]},
        key=(
            f"signature_{signing['request_id']}_"
            f"{st.session_state['mv_sign_attempt']}"
        ),
        on_submitted_change=lambda: None,
    )

    if result.submitted:
        try:
            save_signed_attendance(
                signing,
                result.submitted,
            )
        except ValueError as error:
            st.error(str(error))
        except sqlite3.Error:
            st.error(
                "출석 저장을 확인하지 못했습니다. "
                "관리자에게 알려 주세요."
            )
        else:
            st.session_state["mv_signing"] = None
            st.session_state["mv_admin_unlocked"] = False
            st.session_state["mv_view"] = "complete"
            refresh()

    with st.expander("서명이 멈췄거나 다시 작성해야 하나요?"):
        st.caption(
            "다시 작성한 뒤 제출해도 같은 요청으로 이미 저장된 "
            "출석은 중복 차감하지 않습니다."
        )

        if st.button(
            "서명판 다시 열기",
            key="retry_signature",
            width="stretch",
        ):
            st.session_state["mv_sign_attempt"] += 1
            refresh()

    if st.button(
        "관리자에게 돌려주기",
        key="return_during_sign",
        width="stretch",
    ):
        st.session_state["mv_signing"] = None
        st.session_state["mv_admin_unlocked"] = False
        st.session_state["mv_view"] = "admin"
        refresh()

    st.stop()


# =========================================================
# 관리자 비밀번호 설정 확인
# =========================================================

try:
    admin_pin = str(st.secrets.get("ADMIN_PIN", ""))
except FileNotFoundError:
    admin_pin = ""

valid_pin = (
    admin_pin.isascii()
    and admin_pin.isdigit()
    and len(admin_pin) == 6
)

if not valid_pin:
    st.warning("관리자 비밀번호를 먼저 설정해 주세요.")
    st.write(
        "스트림릿의 내 앱에서 앱 옆 점 세 개를 누르고, "
        "설정의 비밀 정보에 관리자 비밀번호를 추가해 주세요."
    )
    st.caption(
        "관리자 비밀번호 항목 이름은 ADMIN_PIN이며, "
        "값은 따옴표로 감싼 숫자 여섯 자리입니다."
    )
    st.stop()


# =========================================================
# 관리자 비밀번호 입력
# 처음 접속하거나 서명 화면에서 돌아오면 필요합니다.
# =========================================================

if not st.session_state["mv_admin_unlocked"]:
    st.subheader("관리자 확인")
    st.caption(
        "관리 화면으로 들어가려면 비밀번호 여섯 자리를 입력하세요."
    )

    remaining_wait = (
        st.session_state["mv_pin_wait_until"] - time.time()
    )

    if remaining_wait > 0:
        st.warning(
            "비밀번호를 여러 번 틀렸습니다. "
            f"약 {int(remaining_wait) + 1}초 후 다시 확인해 주세요."
        )

        if st.button("다시 확인", width="stretch"):
            refresh()

        st.stop()

    with st.form(
        f"pin_form_{st.session_state['mv_pin_form_version']}",
        clear_on_submit=True,
    ):
        typed_pin = st.text_input(
            "관리자 비밀번호",
            type="password",
            max_chars=6,
        )

        submitted = st.form_submit_button(
            "관리 화면 열기",
            width="stretch",
        )

    if submitted:
        correct = secrets.compare_digest(
            typed_pin.encode("utf-8"),
            admin_pin.encode("utf-8"),
        )

        if correct:
            st.session_state["mv_admin_unlocked"] = True
            st.session_state["mv_pin_failures"] = 0
            st.session_state["mv_pin_form_version"] += 1
            refresh()
        else:
            st.session_state["mv_pin_failures"] += 1

            if st.session_state["mv_pin_failures"] >= 5:
                st.session_state["mv_pin_wait_until"] = (
                    time.time() + 300
                )
                st.session_state["mv_pin_failures"] = 0
                refresh()
            else:
                st.error("비밀번호가 일치하지 않습니다.")

    st.stop()


# =========================================================
# 관리자 화면
# =========================================================

st.caption(
    f"오늘: {today_text()} · 관리자 화면 · 서명 출석 테스트 버전"
)

if st.button("관리 화면 잠그기"):
    st.session_state["mv_admin_unlocked"] = False
    refresh()


# =========================================================
# 신규 회원 등록
# =========================================================

with st.expander("새 회원 등록"):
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
            st.error("회원 정보를 저장하지 못했습니다.")
        else:
            st.session_state["mv_selected_member"] = new_id

            updated_members = get_members()
            position = next(
                index
                for index, item in enumerate(updated_members)
                if item["id"] == new_id
            )

            st.session_state["mv_member_page"] = (
                position // PAGE_SIZE
            )

            refresh("회원 등록이 완료되었습니다.")


# =========================================================
# 회원 목록: 가로 다섯 칸, 세로 여섯 줄
# =========================================================

try:
    members = get_members()
except sqlite3.Error:
    st.error("회원 목록을 불러오지 못했습니다.")
    st.stop()

st.subheader("회원 목록")
st.caption(
    f"전체 {len(members)}명 · 가나다순 · 한 쪽에 30명"
)

page_count = max(
    1,
    (len(members) + PAGE_SIZE - 1) // PAGE_SIZE,
)

page = min(
    max(0, st.session_state["mv_member_page"]),
    page_count - 1,
)

st.session_state["mv_member_page"] = page

if page_count > 1:
    left, middle, right = st.columns([1, 2, 1])

    with left:
        if st.button(
            "이전 회원",
            disabled=page == 0,
            width="stretch",
        ):
            st.session_state["mv_member_page"] -= 1
            refresh()

    with middle:
        st.write(
            f"현재 {page + 1}쪽 / 전체 {page_count}쪽"
        )

    with right:
        if st.button(
            "다음 회원",
            disabled=page == page_count - 1,
            width="stretch",
        ):
            st.session_state["mv_member_page"] += 1
            refresh()

start = page * PAGE_SIZE
visible_members = members[start:start + PAGE_SIZE]

with st.container(border=True):
    for row_index in range(6):
        columns = st.columns(5)

        for column_index, column in enumerate(columns):
            member_index = row_index * 5 + column_index

            with column:
                if member_index < len(visible_members):
                    item = visible_members[member_index]

                    selected = (
                        item["id"]
                        == st.session_state["mv_selected_member"]
                    )

                    if st.button(
                        item["name"],
                        key=f"member_{item['id']}",
                        type=(
                            "primary"
                            if selected
                            else "secondary"
                        ),
                        width="stretch",
                    ):
                        st.session_state["mv_selected_member"] = (
                            item["id"]
                        )
                        refresh()
                else:
                    st.markdown(
                        '<div class="empty-member">빈자리</div>',
                        unsafe_allow_html=True,
                    )


# =========================================================
# 전체 자료 백업
# =========================================================

with st.expander("전체 자료 백업"):
    st.warning(
        "회원 정보와 서명이 포함됩니다. "
        "안전하게 보관하고 깃허브에 올리지 마세요."
    )

    st.caption(
        "이 버전에는 백업 파일을 자동 복원하는 화면은 없습니다. "
        "백업 파일은 삭제하지 말고 보관해 주세요."
    )

    try:
        backup = make_backup()
    except sqlite3.Error:
        st.error("백업을 만들지 못했습니다.")
    else:
        st.download_button(
            "전체 자료 백업 내려받기",
            data=backup,
            file_name=(
                f"무브먼트_전체백업_"
                f"{now_kst():%Y%m%d_%H%M%S}.json"
            ),
            mime="application/json",
            on_click="ignore",
        )


# =========================================================
# 선택한 회원 정보
# =========================================================

member_id = st.session_state["mv_selected_member"]

member = next(
    (
        item
        for item in members
        if item["id"] == member_id
    ),
    None,
)

if member is None:
    st.info("관리할 회원 이름을 눌러 주세요.")
    st.stop()

try:
    history = get_history(member_id)
    logs = get_logs(member_id)
except sqlite3.Error:
    st.error("회원 내역을 불러오지 못했습니다.")
    st.stop()

st.divider()
st.subheader(f"{member['name']} 회원 등록 정보")

left, right = st.columns(2)

with left:
    st.metric(
        "남은 회차",
        f"{member['remaining']}회",
    )

with right:
    st.metric(
        "사용한 회차",
        f"{member['attended']}회",
    )


# =========================================================
# 서명 출석 시작
# =========================================================

today_attended = any(
    event["kind"] == "출석"
    and event["event_date"] == today_text()
    and not event["cancelled"]
    for event in history
)

with st.container(border=True):
    st.markdown("### 서명 출석")

    st.caption(
        "관리자가 이 버튼을 누른 뒤 회원에게 아이패드를 건네주세요."
    )

    if today_attended:
        st.warning("오늘 출석 기록이 있습니다.")

    with st.form(f"start_signing_{member_id}"):
        allow_same_day = False

        if today_attended:
            allow_same_day = st.checkbox(
                "오늘 추가로 운동하여 한 회를 더 차감하는 것을 확인했습니다."
            )

        start_signing = st.form_submit_button(
            "회원 서명 받기",
            type="primary",
            disabled=member["remaining"] < 1,
            width="stretch",
        )

    if member["remaining"] < 1:
        st.warning(
            "남은 회차가 없습니다. 먼저 연장등록해 주세요."
        )

    if start_signing:
        if today_attended and not allow_same_day:
            st.warning(
                "오늘 추가 출석 확인란을 선택해 주세요."
            )
        else:
            st.session_state["mv_signing"] = {
                "member_id": member_id,
                "member_name": member["name"],
                "remaining": member["remaining"],
                "request_id": secrets.token_urlsafe(32),
                "started_at": time.time(),
                "allow_same_day": allow_same_day,
            }

            st.session_state["mv_sign_attempt"] = 0
            st.session_state["mv_admin_unlocked"] = False
            st.session_state["mv_view"] = "sign"
            refresh()


# =========================================================
# 연장등록
# =========================================================

with st.expander("연장등록"):
    with st.form(f"extend_{member_id}"):
        extension_count = st.number_input(
            "추가할 회차",
            min_value=1,
            max_value=10000,
            value=10,
            step=1,
        )

        submitted = st.form_submit_button(
            "연장등록 · 회차 추가",
            width="stretch",
        )

    if submitted:
        action(
            extend_registration,
            (member_id, int(extension_count)),
            f"{int(extension_count)}회 연장등록했습니다.",
        )


# =========================================================
# 이름 변경
# =========================================================

with st.expander("회원 이름 변경"):
    st.caption(
        "이름을 바꿔도 기존 출석과 서명 당시 이름은 보존됩니다."
    )

    with st.form(
        f"rename_{member_id}_{member['name']}"
    ):
        changed_name = st.text_input(
            "변경할 이름",
            value=member["name"],
            max_chars=30,
        )

        submitted = st.form_submit_button(
            "회원 이름 변경",
            width="stretch",
        )

    if submitted:
        action(
            rename_member,
            (member_id, changed_name),
            "회원 이름을 변경했습니다.",
        )


# =========================================================
# 등록 회차 정정
# =========================================================

registrations = {
    event["id"]: event
    for event in history
    if event["kind"] in ("최초등록", "연장등록")
    and not event["cancelled"]
}

with st.expander("등록 회차 정정"):
    if not registrations:
        st.info("정정할 등록 내역이 없습니다.")

    else:
        correction_id = st.selectbox(
            "정정할 등록 내역",
            options=list(registrations),
            format_func=lambda event_id: (
                f"{registrations[event_id]['event_date']}"
                f" · {registrations[event_id]['kind']}"
                f" · {registrations[event_id]['amount']}회"
                f" · 기록번호 {event_id}"
            ),
            key=f"correction_target_{member_id}",
        )

        target = registrations[correction_id]

        with st.form(
            f"correct_{member_id}_"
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
                "남은 회차가 아니라 해당 등록의 "
                "올바른 전체 회차를 입력하세요."
            )

            confirmed = st.checkbox(
                "정정할 내용을 확인했습니다."
            )

            submitted = st.form_submit_button(
                "등록 회차 정정",
                width="stretch",
            )

        if submitted:
            if not confirmed:
                st.warning("확인란을 선택해 주세요.")
            else:
                action(
                    correct_registration,
                    (
                        member_id,
                        correction_id,
                        int(corrected_count),
                    ),
                    "등록 회차를 정정했습니다.",
                )


# =========================================================
# 출석 취소
# =========================================================

attendances = {
    event["id"]: event
    for event in history
    if event["kind"] == "출석"
    and not event["cancelled"]
}

with st.expander("잘못 처리한 출석 취소"):
    if not attendances:
        st.info("취소할 출석이 없습니다.")

    else:
        with st.form(f"cancel_{member_id}"):
            cancel_id = st.selectbox(
                "취소할 출석",
                options=list(attendances),
                format_func=lambda event_id: (
                    f"{attendances[event_id]['event_date']} 출석"
                    f" · 기록번호 {event_id}"
                ),
            )

            confirmed = st.checkbox(
                "출석을 취소하고 한 회를 복구합니다."
            )

            submitted = st.form_submit_button(
                "선택한 출석 취소",
                width="stretch",
            )

        if submitted:
            if not confirmed:
                st.warning("확인란을 선택해 주세요.")
            else:
                action(
                    cancel_attendance,
                    (member_id, cancel_id),
                    "출석을 취소하고 한 회를 복구했습니다.",
                )


# =========================================================
# 회원 삭제
# =========================================================

with st.expander("회원 삭제"):
    st.error(
        "이 회원의 등록, 출석, 서명, 변경 기록을 모두 삭제합니다. "
        "앱에서 되돌릴 수 없습니다."
    )

    with st.form(f"delete_{member_id}"):
        typed_name = st.text_input(
            "삭제할 회원 이름을 똑같이 입력하세요",
            placeholder=member["name"],
        )

        confirmed = st.checkbox(
            "모든 기록이 삭제되는 것을 확인했습니다."
        )

        submitted = st.form_submit_button(
            "회원과 모든 기록 삭제",
            width="stretch",
        )

    if submitted:
        if not confirmed:
            st.warning("삭제 확인란을 선택해 주세요.")
        else:
            try:
                delete_member(
                    member_id,
                    typed_name,
                )
            except ValueError as error:
                st.error(str(error))
            except sqlite3.Error:
                st.error("회원을 삭제하지 못했습니다.")
            else:
                st.session_state["mv_selected_member"] = None
                refresh("회원과 관련 기록을 삭제했습니다.")


# =========================================================
# 등록 및 출석 내역
# =========================================================

st.subheader("등록 및 출석 내역")

rows = []

for event in history:
    if event["cancelled"]:
        kind = "출석 취소"
        change = "차감 없음"
        detail = (
            f"{event['cancelled_on']} 취소 · 한 회 복구"
        )

    elif event["kind"] == "출석":
        kind = "출석"
        change = "한 회 차감"
        detail = (
            "서명 출석"
            if event["has_signature"]
            else "기존 출석 기록"
        )

    else:
        kind = event["kind"]
        change = f"{event['amount']}회 추가"
        detail = "등록 내역"

    display_time = (
        event["attended_at"]
        if event["attended_at"]
        else event["event_date"]
    )

    rows.append(
        [display_time, kind, change, detail]
    )

show_table(
    ["날짜 및 시간", "구분", "회차 변경", "처리 내용"],
    rows,
)


# =========================================================
# 저장된 서명 확인
# =========================================================

signed_events = {
    event["id"]: event
    for event in history
    if event["has_signature"]
}

with st.expander("출석 서명 확인"):
    if not signed_events:
        st.info("저장된 서명이 없습니다.")

    else:
        signature_id = st.selectbox(
            "확인할 서명",
            options=list(signed_events),
            format_func=lambda event_id: (
                f"{signed_events[event_id]['event_date']}"
                f" · 기록번호 {event_id}"
                + (
                    " · 취소된 출석"
                    if signed_events[event_id]["cancelled"]
                    else ""
                )
            ),
            key=f"view_signature_{member_id}",
        )

        selected_event = signed_events[signature_id]

        try:
            with database() as connection:
                signature_row = connection.execute(
                    """
                    SELECT signature_png
                    FROM events
                    WHERE id = ? AND member_id = ?
                    """,
                    (signature_id, member_id),
                ).fetchone()
        except sqlite3.Error:
            st.error("서명을 불러오지 못했습니다.")
        else:
            if (
                signature_row
                and signature_row["signature_png"]
            ):
                st.caption(
                    "서명 당시 이름: "
                    f"{selected_event['signed_name'] or member['name']}"
                )

                st.image(
                    bytes(signature_row["signature_png"]),
                    caption="출석 확인 서명",
                )


# =========================================================
# 변경 기록
# =========================================================

with st.expander("이름 및 등록 회차 변경 기록"):
    show_table(
        ["변경 시각", "변경 내용"],
        [
            [log["changed_at"], log["details"]]
            for log in logs
        ],
    )

st.divider()

st.caption(
    "서명 출석 테스트 버전입니다. "
    "실제 회원 자료를 보관하기 전 안전한 외부 저장소를 연결하세요."
)
