from datetime import date, datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from database import get_db
from features.recipes import _can_view, _require_recipe, _require_visible
from security import get_current_user_id

router = APIRouter()
LOCAL_TIME = timezone(timedelta(hours=7))


def local_time(value):
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    return parsed.replace(tzinfo=LOCAL_TIME) if parsed.tzinfo is None else parsed.astimezone(LOCAL_TIME)


class ScheduleInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recipe_id: int = Field(gt=0)
    scheduled_for: datetime
    ends_at: datetime
    meal: Literal["BREAKFAST", "LUNCH", "DINNER"]
    note: str | None = Field(default=None, max_length=500)
    allow_overlap: bool = False

    @field_validator("scheduled_for", "ends_at", mode="before")
    @classmethod
    def valid_datetime(cls, value):
        if not isinstance(value, (str, datetime)) or isinstance(value, str) and "T" not in value:
            raise ValueError("Thời gian phải gồm ngày và giờ theo ISO 8601")
        return local_time(value)

    @field_validator("note")
    @classmethod
    def clean_note(cls, value):
        return value.strip() or None if value is not None else None

    @model_validator(mode="after")
    def check_interval(self):
        if self.ends_at <= self.scheduled_for:
            raise ValueError("Giờ kết thúc phải sau giờ bắt đầu")
        return self


def _owned(conn, schedule, user):
    row = conn.execute("SELECT * FROM cooking_schedules WHERE id=? AND user_id=?", (schedule, user)).fetchone()
    if row is None:
        raise HTTPException(404, "Không tìm thấy lịch nấu")
    return row


def _response(conn, row, user):
    recipe = _require_recipe(conn, row["recipe_id"])
    available = _can_view(conn, recipe, user)
    return {"id": row["id"], "user_id": user, "recipe_id": row["recipe_id"],
            "scheduled_for": row["scheduled_for"], "ends_at": row["ends_at"], "meal": row["meal"],
            "note": row["note"], "available": available,
            "cover_image_url": recipe["cover_image_url"] if available else None,
            "title": recipe["recipe_title"] if available else "Công thức không còn khả dụng",
            "needs_time_update": row["ends_at"] is None or row["meal"] is None}


def _validate(conn, data, user, excluding=None):
    if data.scheduled_for <= datetime.now(LOCAL_TIME):
        raise HTTPException(422, "Không thể tạo hoặc chuyển lịch đến thời điểm đã qua")
    _require_visible(conn, data.recipe_id, user)
    if data.allow_overlap:
        return
    conflicts = []
    rows = conn.execute("SELECT * FROM cooking_schedules WHERE user_id=? AND ends_at IS NOT NULL", (user,)).fetchall()
    for row in rows:
        if row["id"] == excluding:
            continue
        if data.scheduled_for < local_time(row["ends_at"]) and data.ends_at > local_time(row["scheduled_for"]):
            conflicts.append({"id": row["id"], "scheduled_for": row["scheduled_for"], "ends_at": row["ends_at"]})
    if conflicts:
        raise HTTPException(409, {"message": "Khung giờ trùng với lịch đã có. Xác nhận nếu vẫn muốn lưu.",
                                  "conflicts": conflicts, "can_confirm": True})


@router.post("", status_code=201)
def create_schedule(data: ScheduleInput, user: int = Depends(get_current_user_id)):
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        _validate(conn, data, user)
        inserted = conn.execute("INSERT INTO cooking_schedules(user_id,recipe_id,scheduled_for,ends_at,meal,note) VALUES(?,?,?,?,?,?)",
                                (user, data.recipe_id, data.scheduled_for.isoformat(), data.ends_at.isoformat(), data.meal, data.note))
        conn.commit()
        return _response(conn, _owned(conn, inserted.lastrowid, user), user)
    finally:
        conn.close()


@router.get("")
def list_schedules(date_from: date | None = None, date_to: date | None = None, user: int = Depends(get_current_user_id)):
    if date_from and date_to and date_to < date_from:
        raise HTTPException(422, "Ngày kết thúc phải từ ngày bắt đầu trở đi")
    conn = get_db()
    try:
        rows = conn.execute("SELECT * FROM cooking_schedules WHERE user_id=?", (user,)).fetchall()
        rows = sorted(rows, key=lambda row: local_time(row["scheduled_for"]))
        return [_response(conn, row, user) for row in rows
                if (date_from is None or local_time(row["scheduled_for"]).date() >= date_from)
                and (date_to is None or local_time(row["scheduled_for"]).date() <= date_to)]
    finally:
        conn.close()


@router.get("/{schedule}")
def get_schedule(schedule: int, user: int = Depends(get_current_user_id)):
    conn = get_db()
    try:
        return _response(conn, _owned(conn, schedule, user), user)
    finally:
        conn.close()


@router.put("/{schedule}")
def update_schedule(schedule: int, data: ScheduleInput, user: int = Depends(get_current_user_id)):
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        _owned(conn, schedule, user)
        _validate(conn, data, user, excluding=schedule)
        conn.execute("UPDATE cooking_schedules SET recipe_id=?,scheduled_for=?,ends_at=?,meal=?,note=? WHERE id=? AND user_id=?",
                     (data.recipe_id, data.scheduled_for.isoformat(), data.ends_at.isoformat(), data.meal, data.note, schedule, user))
        conn.commit()
        return _response(conn, _owned(conn, schedule, user), user)
    finally:
        conn.close()


@router.delete("/{schedule}", status_code=204)
def delete_schedule(schedule: int, user: int = Depends(get_current_user_id)):
    conn = get_db()
    try:
        cursor = conn.execute("DELETE FROM cooking_schedules WHERE id=? AND user_id=?", (schedule, user))
        if cursor.rowcount == 0:
            raise HTTPException(404, "Không tìm thấy lịch nấu")
        conn.commit()
    finally:
        conn.close()
