from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from database import get_db
from features import auth

BASE = "/api/auth/email-change"


@pytest.fixture
def mail(monkeypatch):
    mailbox = {}
    def deliver(email, otp, purpose="password_reset"):
        mailbox[email] = otp
    monkeypatch.setattr(auth, "_deliver_otp", deliver)
    return mailbox


def start(client, headers):
    response = client.post(BASE, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["flow_id"]


def verify(client, headers, flow, code):
    return client.post(f"{BASE}/{flow}/verify", headers=headers, json={"otp": code})


def set_time(flow, field):
    assert field in ("otp_expires_at", "sent_at", "created_at")
    conn = get_db()
    try:
        conn.execute(f"UPDATE email_changes SET {field}=? WHERE id=?",
                     ((datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(), flow))
        conn.commit()
    finally:
        conn.close()


def test_both_mailboxes_required_and_success_is_persisted_once(client, authorization, mail):
    flow = start(client, authorization)
    assert client.post(f"{BASE}/{flow}/new-email", headers=authorization, json={"new_email": "new@example.com"}).status_code == 400
    assert verify(client, authorization, flow, mail["panda@example.com"]).json()["stage"] == "VERIFIED"
    sent = client.post(f"{BASE}/{flow}/new-email", headers=authorization,
                       json={"new_email": " NEW@example.com ", "newsletter_opt_in": True})
    assert sent.status_code == 200
    assert sent.json()["email_target"] == "new@example.com"
    assert client.get("/api/profile/me", headers=authorization).json()["email"] == "panda@example.com"
    code = mail["new@example.com"]
    assert verify(client, authorization, flow, code).json()["stage"] == "DONE"
    profile = client.get("/api/profile/me", headers=authorization).json()
    assert profile["email"] == "new@example.com"
    assert profile["newsletter_opt_in"] is True
    assert profile["username"] == "panda"
    # Retrying a lost success response does not update anything twice.
    assert verify(client, authorization, flow, code).json()["stage"] == "DONE"
    assert client.post(f"{BASE}/{flow}/resend", headers=authorization).status_code == 400
    assert client.post("/api/auth/change-email", headers=authorization,
                       json={"current_password": "anything", "new_email": "bypass@example.com"}).status_code == 410


def test_wrong_expired_locked_and_resent_codes(client, authorization, mail):
    flow = start(client, authorization)
    original = mail["panda@example.com"]
    wrong = "000000" if original != "000000" else "111111"
    for _ in range(5):
        assert verify(client, authorization, flow, wrong).status_code == 400
    assert verify(client, authorization, flow, original).status_code == 400
    assert client.post(f"{BASE}/{flow}/resend", headers=authorization).status_code == 429
    assert client.post(BASE, headers=authorization).status_code == 429
    set_time(flow, "sent_at")
    assert client.post(f"{BASE}/{flow}/resend", headers=authorization).status_code == 200
    fresh = mail["panda@example.com"]
    if original != fresh:
        assert verify(client, authorization, flow, original).status_code == 400
    set_time(flow, "otp_expires_at")
    assert verify(client, authorization, flow, fresh).status_code == 400
    assert client.get("/api/profile/me", headers=authorization).json()["email"] == "panda@example.com"


def test_auth_owner_cancellation_and_overall_expiry(client, authorization, mail):
    assert client.post(BASE).status_code == 401
    flow = start(client, authorization)
    assert client.post("/api/auth/register", json={"username": "other", "email": "other@example.com", "password": "FixturePassword123"}).status_code == 201
    token = client.post("/api/auth/login", json={"email": "other@example.com", "password": "FixturePassword123"}).json()["access_token"]
    assert verify(client, {"Authorization": f"Bearer {token}"}, flow, mail["panda@example.com"]).status_code == 404
    assert client.delete(f"{BASE}/{flow}", headers=authorization).status_code == 204
    assert verify(client, authorization, flow, mail["panda@example.com"]).status_code == 400
    set_time(flow, "sent_at")
    new_flow = start(client, authorization)
    set_time(new_flow, "created_at")
    assert verify(client, authorization, new_flow, mail["panda@example.com"]).status_code == 400


def test_duplicate_email_checked_again_at_commit(client, authorization, mail):
    flow = start(client, authorization)
    verify(client, authorization, flow, mail["panda@example.com"])
    assert client.post(f"{BASE}/{flow}/new-email", headers=authorization, json={"new_email": "invalid"}).status_code == 400
    assert client.post(f"{BASE}/{flow}/new-email", headers=authorization, json={"new_email": "panda@example.com"}).status_code == 400
    assert client.post(f"{BASE}/{flow}/new-email", headers=authorization, json={"new_email": "claimed@example.com"}).status_code == 200
    assert client.post("/api/auth/register", json={"username": "claimed", "email": "claimed@example.com", "password": "FixturePassword123"}).status_code == 201
    assert verify(client, authorization, flow, mail["claimed@example.com"]).status_code == 409
    assert client.get("/api/profile/me", headers=authorization).json()["email"] == "panda@example.com"


def test_smtp_failure_cannot_report_sent_or_change_email(client, authorization, monkeypatch):
    def fail(*args, **kwargs):
        raise HTTPException(503, "Không gửi được email")
    monkeypatch.setattr(auth, "_deliver_otp", fail)
    assert client.post(BASE, headers=authorization).status_code == 503
    conn = get_db()
    try:
        assert conn.execute("SELECT COUNT(*) FROM email_changes").fetchone()[0] == 0
    finally:
        conn.close()


def test_google_uses_same_flow_without_changing_provider_link(client, mail, monkeypatch):
    profile = {"provider_id": "google-fixture-sub", "email": "google@example.com", "full_name": "Google User", "avatar_url": None}
    monkeypatch.setattr(auth, "_verify_google_token", lambda token: profile)
    login = client.post("/api/auth/oauth-login", json={"provider": "GOOGLE", "token": "fixture-google-token"}).json()
    headers = {"Authorization": "Bearer " + login["access_token"]}
    flow = start(client, headers)
    verify(client, headers, flow, mail["google@example.com"])
    assert client.post(f"{BASE}/{flow}/new-email", headers=headers, json={"new_email": "google-contact@example.com"}).status_code == 200
    assert verify(client, headers, flow, mail["google-contact@example.com"]).json()["stage"] == "DONE"
    again = client.post("/api/auth/oauth-login", json={"provider": "GOOGLE", "token": "fixture-google-token"}).json()
    assert again["user"]["id"] == login["user"]["id"]
    assert again["user"]["email"] == "google-contact@example.com"
    assert again["user"]["auth_provider"] == "GOOGLE"
