from datetime import datetime, timedelta, timezone

import pytest
from conftest import future_schedule
from database import get_db, init_db


def make_recipe(client, headers, title="Scheduled Meal"):
    response = client.post("/api/recipes", headers=headers, json={"title": title,
        "cover_image_url": "/uploads/test.png", "ingredients": [{"name": "Rice", "amount": 1, "unit": "cup"}],
        "steps": [{"step_number": 1, "instruction": "Cook"}]})
    assert response.status_code == 201
    return response.json()["id"]


def reader(client):
    assert client.post("/api/auth/register", json={"username": "scheduler", "email": "scheduler@example.com", "password": "FixturePassword123"}).status_code == 201
    token = client.post("/api/auth/login", json={"email": "scheduler@example.com", "password": "FixturePassword123"}).json()["access_token"]
    return {"Authorization": "Bearer " + token}


def test_create_read_update_delete_share_the_same_complete_response(client, authorization):
    rid = make_recipe(client, authorization)
    data = future_schedule(rid)
    data["note"] = "  Dinner preparation  "
    created = client.post("/api/schedules", headers=authorization, json=data)
    assert created.status_code == 201
    item = created.json()
    assert item["title"] == "Scheduled Meal" and item["meal"] == "LUNCH"
    assert item["note"] == "Dinner preparation" and item["ends_at"].endswith("+07:00")
    assert item["needs_time_update"] is False
    sid = item["id"]
    assert client.get(f"/api/schedules/{sid}", headers=authorization).json() == item
    assert client.get("/api/schedules", headers=authorization).json() == [item]
    data["meal"] = "DINNER"
    data["note"] = "Changed"
    changed = client.put(f"/api/schedules/{sid}", headers=authorization, json=data)
    assert changed.status_code == 200
    assert changed.json()["id"] == sid and changed.json()["meal"] == "DINNER"
    assert client.delete(f"/api/schedules/{sid}", headers=authorization).status_code == 204
    assert client.get("/api/schedules", headers=authorization).json() == []


@pytest.mark.parametrize("change", ["missing_end", "missing_meal", "bad_meal", "reverse", "past", "long_note", "forged_user"])
def test_invalid_schedule_does_not_write_rows(client, authorization, change):
    rid = make_recipe(client, authorization)
    data = future_schedule(rid)
    if change == "missing_end": data.pop("ends_at")
    elif change == "missing_meal": data.pop("meal")
    elif change == "bad_meal": data["meal"] = "INVALID"
    elif change == "reverse": data["ends_at"] = data["scheduled_for"]
    elif change == "past":
        data["scheduled_for"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    elif change == "long_note": data["note"] = "x" * 501
    elif change == "forged_user": data["user_id"] = 2
    assert client.post("/api/schedules", headers=authorization, json=data).status_code == 422
    assert client.get("/api/schedules", headers=authorization).json() == []


def test_overlap_requires_confirmation_but_adjacent_slots_are_allowed(client, authorization):
    data = future_schedule(make_recipe(client, authorization))
    first = client.post("/api/schedules", headers=authorization, json=data).json()
    assert client.put(f"/api/schedules/{first['id']}", headers=authorization, json=data).status_code == 200
    overlap = {**data, "scheduled_for": (datetime.fromisoformat(data["scheduled_for"]) + timedelta(minutes=30)).isoformat()}
    rejected = client.post("/api/schedules", headers=authorization, json=overlap)
    assert rejected.status_code == 409
    assert rejected.json()["detail"]["can_confirm"] is True
    assert rejected.json()["detail"]["conflicts"][0]["id"] == first["id"]
    assert len(client.get("/api/schedules", headers=authorization).json()) == 1
    adjacent = {**data, "scheduled_for": data["ends_at"], "ends_at": (datetime.fromisoformat(data["ends_at"]) + timedelta(hours=1)).isoformat()}
    assert client.post("/api/schedules", headers=authorization, json=adjacent).status_code == 201
    overlap["allow_overlap"] = True
    assert client.post("/api/schedules", headers=authorization, json=overlap).status_code == 201


def test_other_account_cannot_view_edit_or_delete_and_has_independent_slots(client, authorization):
    data = future_schedule(make_recipe(client, authorization))
    item = client.post("/api/schedules", headers=authorization, json=data).json()
    other = reader(client)
    assert client.get("/api/schedules", headers=other).json() == []
    assert client.get(f"/api/schedules/{item['id']}", headers=other).status_code == 404
    assert client.put(f"/api/schedules/{item['id']}", headers=other, json=data).status_code == 404
    assert client.delete(f"/api/schedules/{item['id']}", headers=other).status_code == 404
    assert client.post("/api/schedules", headers=other, json=data).status_code == 201
    assert client.post("/api/schedules", json=data).status_code == 401


def test_week_filter_uses_vietnam_date_and_rejects_reverse_range(client, authorization):
    data = future_schedule(make_recipe(client, authorization))
    # 19:00 UTC must be shown on the following day in Vietnam.
    start = (datetime.now(timezone.utc) + timedelta(days=3)).replace(hour=19, minute=0, second=0, microsecond=0)
    data.update(scheduled_for=start.isoformat(), ends_at=(start + timedelta(hours=1)).isoformat())
    created = client.post("/api/schedules", headers=authorization, json=data).json()
    day = (start + timedelta(hours=7)).date()
    assert client.get("/api/schedules", headers=authorization, params={"date_from": day, "date_to": day}).json() == [created]
    assert client.get("/api/schedules", headers=authorization, params={"date_to": day - timedelta(days=1)}).json() == []
    assert client.get("/api/schedules", headers=authorization, params={"date_from": day, "date_to": day - timedelta(days=1)}).status_code == 422


def test_existing_schedule_survives_migration_without_invented_end_or_meal(client, authorization):
    rid = make_recipe(client, authorization)
    conn = get_db()
    try:
        conn.execute("INSERT INTO cooking_schedules(user_id,recipe_id,scheduled_for,note) VALUES(1,?,'2026-01-01T12:00:00','Existing')", (rid,))
        conn.commit()
    finally:
        conn.close()
    init_db()
    init_db()
    item = client.get("/api/schedules", headers=authorization).json()[0]
    assert item["needs_time_update"] is True and item["ends_at"] is None and item["meal"] is None
    assert item["note"] == "Existing"
    changed = client.put(f"/api/schedules/{item['id']}", headers=authorization, json=future_schedule(rid))
    assert changed.status_code == 200 and changed.json()["needs_time_update"] is False
