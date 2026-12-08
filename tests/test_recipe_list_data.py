from conftest import future_schedule
import sqlite3
from database import init_db, get_db


def recipe(title="Món chính", category="MAIN", time=20, privacy="PUBLIC"):
    return {"title": title, "category": category, "cover_image_url": "/uploads/test.png", "cooking_time": time,
            "privacy": privacy, "ingredients": [{"name": "Rice", "amount": 1, "unit": "cup"}],
            "steps": [{"step_number": 1, "instruction": "Cook"}]}


def other(client):
    assert client.post("/api/auth/register", json={"username": "reader", "email": "reader@example.com", "password": "FixturePassword123"}).status_code == 201
    token = client.post("/api/auth/login", json={"email": "reader@example.com", "password": "FixturePassword123"}).json()["access_token"]
    return {"Authorization": "Bearer " + token}


def test_ratings_are_real_and_review_update_is_not_double_counted(client, authorization):
    created = client.post("/api/recipes", headers=authorization, json=recipe()).json()
    rid = created["id"]
    assert created["average_rating"] is None and created["review_count"] == 0
    assert created["category"] == "MAIN" and created["is_quick"] is True
    reader = other(client)
    for headers, score in ((authorization, 5), (reader, 3)):
        assert client.post(f"/api/recipes/{rid}/reviews", headers=headers, json={"rating": score}).status_code == 201
    result = client.get(f"/api/recipes/{rid}", headers=authorization).json()
    assert result["average_rating"] == 4 and result["review_count"] == 2
    client.post(f"/api/recipes/{rid}/reviews", headers=reader, json={"rating": 1})
    result = client.get(f"/api/recipes/{rid}", headers=authorization).json()
    assert result["average_rating"] == 3 and result["review_count"] == 2


def test_saved_and_favorite_filters_use_real_category_time_and_name(client, authorization):
    ids = []
    for body in (recipe("Cơm Nhà", "MAIN", 30), recipe("Chè Nhà", "DESSERT", 45), recipe("Bánh Nhanh", "DESSERT", 15)):
        result = client.post("/api/recipes", headers=authorization, json=body)
        assert result.status_code == 201
        rid = result.json()["id"]
        ids.append(rid)
        for action in ("save", "favorite"):
            client.post(f"/api/recipes/{rid}/{action}", headers=authorization)
    for path in ("saved", "favorites"):
        base = f"/api/recipes/{path}/me"
        assert len(client.get(base, headers=authorization).json()) == 3
        assert [r["id"] for r in client.get(base, headers=authorization, params={"category": "MAIN"}).json()] == ids[:1]
        assert {r["id"] for r in client.get(base, headers=authorization, params={"quick": True}).json()} == {ids[0], ids[2]}
        filtered = client.get(base, headers=authorization, params={"q": "CHÈ", "category": "DESSERT"}).json()
        assert [r["id"] for r in filtered] == ids[1:2]
        assert client.get(base, headers=authorization, params={"category": "unknown"}).status_code == 422


def test_private_recipe_is_hidden_in_personal_list_and_cannot_be_added_or_scheduled(client, authorization):
    body = recipe("Private recipe details")
    rid = client.post("/api/recipes", headers=authorization, json=body).json()["id"]
    reader = other(client)
    for action in ("save", "favorite"):
        assert client.post(f"/api/recipes/{rid}/{action}", headers=reader).status_code == 200
    assert client.post("/api/schedules", headers=reader, json=future_schedule(rid)).status_code == 201
    body["privacy"] = "ONLY_ME"
    assert client.put(f"/api/recipes/{rid}", headers=authorization, json=body).status_code == 200
    for path in ("saved", "favorites"):
        result = client.get(f"/api/recipes/{path}/me", headers=reader).json()
        assert result == [{"id": rid, "available": False, "title": "Công thức không còn khả dụng"}]
    assert client.get(f"/api/recipes/{rid}", headers=reader).status_code == 403
    assert client.get(f"/api/recipes/{rid}/reviews").status_code == 403
    schedule = client.get("/api/schedules", headers=reader).json()[0]
    assert schedule["available"] is False and schedule["title"] == "Công thức không còn khả dụng"
    assert client.post("/api/schedules", headers=reader, json=future_schedule(rid)).status_code == 403
    for action in ("save", "favorite"):
        assert client.post(f"/api/recipes/{rid}/{action}", headers=reader).json()["active"] is False
        assert client.post(f"/api/recipes/{rid}/{action}", headers=reader).status_code == 403
    assert client.get(f"/api/recipes/{rid}", headers=authorization).status_code == 200


def test_category_is_not_guessed_or_overwritten_by_older_clients(client, authorization):
    body = recipe(category="DESSERT")
    rid = client.post("/api/recipes", headers=authorization, json=body).json()["id"]
    del body["category"]
    assert client.put(f"/api/recipes/{rid}", headers=authorization, json=body).json()["category"] == "DESSERT"
    created = client.post("/api/recipes", headers=authorization, json=body).json()
    assert created["category"] == "OTHER"


def test_additive_migration_preserves_old_rows_and_can_run_twice(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript("""CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT, email TEXT);
        INSERT INTO users VALUES(1,'existing','existing@example.com');
        CREATE TABLE recipes(post_id INTEGER PRIMARY KEY, recipe_title TEXT);
        INSERT INTO recipes VALUES(1,'Existing Meal');""")
    conn.commit()
    conn.close()
    monkeypatch.setenv("DATABASE_PATH", str(path))
    init_db()
    init_db()
    conn = get_db()
    try:
        assert conn.execute("SELECT username,newsletter_opt_in FROM users").fetchone()[0] == "existing"
        row = conn.execute("SELECT recipe_title,category FROM recipes").fetchone()
        assert tuple(row) == ("Existing Meal", "OTHER")
    finally:
        conn.close()
