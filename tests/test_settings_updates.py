import pytest
from database import get_db


@pytest.mark.parametrize("name", ["", "ab", "x" * 31, None])
def test_invalid_display_name_does_not_change_profile(client, authorization, name):
    before = client.get("/api/profile/me", headers=authorization).json()
    result = client.patch("/api/profile/me", headers=authorization, json={"full_name": name})
    assert result.status_code == 422
    assert client.get("/api/profile/me", headers=authorization).json() == before


def test_name_only_patch_preserves_login_and_contact_details(client, authorization):
    before = client.get("/api/profile/me", headers=authorization).json()
    result = client.patch("/api/profile/me", headers=authorization, json={"full_name": "  Bếp Nhà Mới  "})
    assert result.status_code == 200
    after = result.json()
    assert after.pop("full_name") == "Bếp Nhà Mới"
    before.pop("full_name")
    assert after == before


def test_contact_phone_normalizes_and_preserves_other_fields(client, authorization):
    before = client.get("/api/profile/me", headers=authorization).json()
    result = client.patch("/api/profile/me", headers=authorization, json={"phone_number": "+84 (912) 345-678"})
    assert result.status_code == 200
    after = result.json()
    assert after.pop("phone_number") == "+84912345678"
    before.pop("phone_number")
    assert after == before


def test_duplicate_phone_in_another_format_is_rejected_atomically(client, authorization):
    conn = get_db()
    try:
        conn.execute("INSERT INTO users(username,email,phone_number) VALUES(?,?,?)", ("other", "other@example.com", "0912345678"))
        conn.commit()
    finally:
        conn.close()
    before = client.get("/api/profile/me", headers=authorization).json()
    result = client.patch("/api/profile/me", headers=authorization,
                          json={"phone_number": "+84 912 345 678", "full_name": "Should Not Save"})
    assert result.status_code == 409
    assert client.get("/api/profile/me", headers=authorization).json() == before


def test_phone_update_needs_auth_and_cannot_choose_another_user(client, authorization):
    assert client.patch("/api/profile/me", json={"phone_number": "0987654321"}).status_code == 401
    assert client.patch("/api/profile/me", headers=authorization,
                        json={"phone_number": "0987654321", "user_id": 2}).status_code == 422


def test_contact_phone_never_authenticates_or_recovers_account(client):
    body = {"username": "contactuser", "email": "contact@example.com", "full_name": "Contact User",
            "phone_number": "0987654321", "password": "TestContactPassword123"}
    assert client.post("/api/auth/register", json=body).status_code == 201
    for identifier in ("0987654321", "+84987654321", "098 765 4321"):
        assert client.post("/api/auth/login", json={"identifier": identifier, "password": body["password"]}).status_code == 401
        assert client.post("/api/auth/forgot-password", json={"identifier": identifier}).status_code == 400
    for identifier in (body["username"], body["email"]):
        assert client.post("/api/auth/login", json={"identifier": identifier, "password": body["password"]}).status_code == 200



@pytest.mark.parametrize("name", ["", "ab", "co dau cach", "tên_có_dấu", "x" * 51, "0912345678", None])
def test_invalid_username_does_not_change_profile(client, authorization, name):
    before = client.get("/api/profile/me", headers=authorization).json()
    result = client.patch("/api/profile/me", headers=authorization, json={"username": name})
    assert result.status_code == 422
    assert client.get("/api/profile/me", headers=authorization).json() == before


def test_username_patch_changes_only_username(client, authorization):
    before = client.get("/api/profile/me", headers=authorization).json()
    result = client.patch("/api/profile/me", headers=authorization, json={"username": "  panda.moi_01  "})
    assert result.status_code == 200
    after = result.json()
    assert after.pop("username") == "panda.moi_01"
    before.pop("username")
    assert after == before


def test_username_must_be_unique_case_insensitive(client, authorization):
    connection = get_db()
    try:
        connection.execute(
            "INSERT INTO users (id, username, email, password_hash) VALUES (2, 'DauBep', 'chef@example.com', 'x')"
        )
        connection.commit()
    finally:
        connection.close()
    result = client.patch("/api/profile/me", headers=authorization, json={"username": "daubep"})
    assert result.status_code == 409
    assert client.get("/api/profile/me", headers=authorization).json()["username"] == "panda"
