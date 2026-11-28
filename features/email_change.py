"""Email changes require proof of both old and new mailbox ownership."""
import hashlib
import hmac
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from database import get_db
from features import auth
from security import get_current_user_id

router = APIRouter()


class Code(BaseModel):
    otp: str = Field(pattern=r"^[0-9]{6}$")


class NewEmail(BaseModel):
    new_email: str
    newsletter_opt_in: bool = False


def _ensure(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS email_changes (
        id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, old_email TEXT NOT NULL,
        new_email TEXT, stage TEXT NOT NULL, otp_hash TEXT, otp_expires_at TEXT,
        sent_at TEXT NOT NULL, created_at TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
        newsletter_opt_in INTEGER NOT NULL DEFAULT 0,
        FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE)""")


def _hash(flow, stage, email, otp):
    return hmac.new(auth._require_secret().encode(),
                    f"email-change:{flow}:{stage}:{email}:{otp}".encode(), hashlib.sha256).hexdigest()


def _load(conn, flow, user):
    row = conn.execute("SELECT * FROM email_changes WHERE id=? AND user_id=?", (flow, user)).fetchone()
    if row is None:
        raise HTTPException(404, "Không tìm thấy yêu cầu đổi email")
    if row["stage"] == "CANCELLED" or datetime.fromisoformat(row["created_at"]) + timedelta(minutes=30) <= datetime.now(timezone.utc):
        raise HTTPException(400, "Yêu cầu đã hết hạn hoặc bị hủy. Vui lòng bắt đầu lại")
    current = conn.execute("SELECT email FROM users WHERE id=?", (user,)).fetchone()
    expected = row["new_email"] if row["stage"] == "DONE" else row["old_email"]
    if current is None or current["email"].lower() != expected.lower():
        raise HTTPException(409, "Email tài khoản đã thay đổi. Vui lòng bắt đầu lại")
    return row


def _response(row):
    sent = datetime.fromisoformat(row["sent_at"])
    remaining = max(0, int((sent + timedelta(seconds=60) - datetime.now(timezone.utc)).total_seconds()) + 1)
    return {"flow_id": row["id"], "stage": row["stage"],
            "email_target": row["new_email"] if row["stage"] in ("NEW", "DONE") else row["old_email"],
            "retry_after_seconds": remaining}


def _challenge(conn, row, stage, email):
    now = datetime.now(timezone.utc)
    otp = f"{secrets.randbelow(1_000_000):06d}"
    # Mail failure must not create a challenge that the user cannot receive.
    auth._deliver_otp(email, otp, purpose="email_change")
    conn.execute("UPDATE email_changes SET stage=?,otp_hash=?,otp_expires_at=?,sent_at=?,attempts=0 WHERE id=?",
                 (stage, _hash(row["id"], stage, email, otp), (now + timedelta(minutes=10)).isoformat(), now.isoformat(), row["id"]))


@router.post("")
def start_email_change(user: int = Depends(get_current_user_id)):
    conn = get_db()
    try:
        _ensure(conn)
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute("SELECT email FROM users WHERE id=?", (user,)).fetchone()
        if current is None:
            raise HTTPException(404, "Không tìm thấy tài khoản")
        previous = conn.execute("SELECT * FROM email_changes WHERE user_id=? ORDER BY created_at DESC LIMIT 1", (user,)).fetchone()
        if previous and datetime.fromisoformat(previous["sent_at"]) + timedelta(seconds=60) > datetime.now(timezone.utc):
            raise HTTPException(429, "Vui lòng chờ 60 giây trước khi yêu cầu mã mới")
        conn.execute("UPDATE email_changes SET stage='CANCELLED',otp_hash=NULL WHERE user_id=? AND stage<>'DONE'", (user,))
        flow = uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        conn.execute("INSERT INTO email_changes(id,user_id,old_email,stage,sent_at,created_at) VALUES(?,?,?,'CURRENT',?,?)",
                     (flow, user, current["email"], now, now))
        row = conn.execute("SELECT * FROM email_changes WHERE id=?", (flow,)).fetchone()
        _challenge(conn, row, "CURRENT", row["old_email"])
        conn.commit()
        return _response(_load(conn, flow, user))
    finally:
        conn.close()


@router.post("/{flow}/new-email")
def request_new_email(flow: str, data: NewEmail, user: int = Depends(get_current_user_id)):
    email = auth._normalize_email(data.new_email)
    conn = get_db()
    try:
        _ensure(conn)
        conn.execute("BEGIN IMMEDIATE")
        row = _load(conn, flow, user)
        if row["stage"] not in ("VERIFIED", "NEW"):
            raise HTTPException(400, "Cần xác minh email hiện tại trước")
        if email == row["old_email"].lower():
            raise HTTPException(400, "Email mới phải khác email hiện tại")
        if conn.execute("SELECT 1 FROM users WHERE lower(email)=? AND id<>?", (email, user)).fetchone():
            raise HTTPException(409, "Email đã được sử dụng")
        if row["stage"] == "NEW" and datetime.fromisoformat(row["sent_at"]) + timedelta(seconds=60) > datetime.now(timezone.utc):
            raise HTTPException(429, "Vui lòng chờ 60 giây trước khi yêu cầu mã mới")
        conn.execute("UPDATE email_changes SET new_email=?,newsletter_opt_in=? WHERE id=?",
                     (email, int(data.newsletter_opt_in), flow))
        _challenge(conn, row, "NEW", email)
        conn.commit()
        return _response(_load(conn, flow, user))
    finally:
        conn.close()


@router.post("/{flow}/resend")
def resend_email_change(flow: str, user: int = Depends(get_current_user_id)):
    conn = get_db()
    try:
        _ensure(conn)
        conn.execute("BEGIN IMMEDIATE")
        row = _load(conn, flow, user)
        if row["stage"] not in ("CURRENT", "NEW"):
            raise HTTPException(400, "Không có mã cần gửi lại")
        if datetime.fromisoformat(row["sent_at"]) + timedelta(seconds=60) > datetime.now(timezone.utc):
            raise HTTPException(429, "Vui lòng chờ 60 giây trước khi gửi lại mã")
        email = row["old_email"] if row["stage"] == "CURRENT" else row["new_email"]
        _challenge(conn, row, row["stage"], email)
        conn.commit()
        return _response(_load(conn, flow, user))
    finally:
        conn.close()


@router.post("/{flow}/verify")
def verify_email_change(flow: str, data: Code, user: int = Depends(get_current_user_id)):
    conn = get_db()
    try:
        _ensure(conn)
        conn.execute("BEGIN IMMEDIATE")
        row = _load(conn, flow, user)
        if row["stage"] in ("DONE", "VERIFIED"):
            return _response(row)
        if row["stage"] not in ("CURRENT", "NEW"):
            raise HTTPException(400, "Yêu cầu đổi email không hợp lệ")
        if row["attempts"] >= 5 or datetime.fromisoformat(row["otp_expires_at"]) <= datetime.now(timezone.utc):
            raise HTTPException(400, "Mã đã hết hạn hoặc vượt quá 5 lần thử. Vui lòng gửi lại mã")
        target = row["old_email"] if row["stage"] == "CURRENT" else row["new_email"]
        if not hmac.compare_digest(row["otp_hash"], _hash(flow, row["stage"], target, data.otp)):
            conn.execute("UPDATE email_changes SET attempts=attempts+1 WHERE id=?", (flow,))
            conn.commit()
            raise HTTPException(400, "Mã xác minh không đúng")
        if row["stage"] == "CURRENT":
            conn.execute("UPDATE email_changes SET stage='VERIFIED',otp_hash=NULL WHERE id=?", (flow,))
        else:
            if conn.execute("SELECT 1 FROM users WHERE lower(email)=? AND id<>?", (target, user)).fetchone():
                raise HTTPException(409, "Email đã được sử dụng. Vui lòng chọn email khác")
            conn.execute("UPDATE users SET email=?,newsletter_opt_in=? WHERE id=?", (target, row["newsletter_opt_in"], user))
            conn.execute("UPDATE email_changes SET stage='DONE',otp_hash=NULL WHERE id=?", (flow,))
        conn.commit()
        return _response(_load(conn, flow, user))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "Email đã được sử dụng")
    finally:
        conn.close()


@router.delete("/{flow}", status_code=204)
def cancel_email_change(flow: str, user: int = Depends(get_current_user_id)):
    conn = get_db()
    try:
        _ensure(conn)
        conn.execute("UPDATE email_changes SET stage='CANCELLED',otp_hash=NULL WHERE id=? AND user_id=? AND stage<>'DONE'", (flow, user))
        conn.commit()
    finally:
        conn.close()
