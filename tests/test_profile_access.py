from database import get_db


def _owner(client):
    assert client.post("/api/auth/register", json={
        "username": "profile_owner", "email": "owner@example.com",
        "password": "test-password-123", "phone_number": "0912345678",
    }).status_code == 201
    response = client.post("/api/auth/login", json={
        "identifier": "profile_owner", "password": "test-password-123",
    })
    assert response.status_code == 200
    data = response.json()
    return data["user"]["id"], {"Authorization": "Bearer " + data["access_token"]}


def test_shared_profile_does_not_expose_private_fields_or_allow_cross_user_edits(client, authorization):
    owner_id, owner_auth = _owner(client)
    own = client.get("/api/profile/me", headers=owner_auth)
    assert own.status_code == 200
    assert own.json()["id"] == owner_id
    public = client.get(f"/api/profile/{owner_id}", headers=authorization)
    assert public.status_code == 200
    assert not ({"email", "phone_number", "password_hash"} & public.json().keys())
    spoof = client.patch("/api/profile/me", headers=authorization,
                         json={"user_id": owner_id, "full_name": "Spoofed"})
    assert spoof.status_code == 422
    legacy = client.put("/api/profile/update", headers=authorization,
                        json={"user_id": owner_id, "full_name": "Spoofed"})
    assert legacy.status_code == 403
    assert client.get("/api/profile/me", headers=owner_auth).json() == own.json()


def test_shared_profile_posts_are_filtered_by_authenticated_owner(client, authorization):
    owner_id, owner_auth = _owner(client)
    connection = get_db()
    try:
        for privacy in ("PUBLIC", "FRIENDS", "ONLY_ME"):
            connection.execute("INSERT INTO posts (user_id, post_type, caption, privacy) VALUES (?, 'REGULAR', ?, ?)",
                               (owner_id, privacy, privacy))
        connection.commit()
    finally:
        connection.close()
    owner_posts = client.get(f"/api/profile/{owner_id}/posts", headers=owner_auth)
    public_posts = client.get(f"/api/profile/{owner_id}/posts", headers=authorization)
    assert owner_posts.status_code == public_posts.status_code == 200
    assert {post["privacy"] for post in owner_posts.json()} == {"PUBLIC", "FRIENDS", "ONLY_ME"}
    assert [post["privacy"] for post in public_posts.json()] == ["PUBLIC"]
