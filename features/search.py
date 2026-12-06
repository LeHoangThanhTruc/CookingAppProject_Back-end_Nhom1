import unicodedata

from fastapi import APIRouter, Depends, Query
from database import get_db
from security import get_current_user_id

router = APIRouter()


def normalize_text(value):
    text = str(value or "").strip().casefold()
    text = text.replace("đ", "d")

    return "".join(
        char
        for char in unicodedata.normalize("NFD", text)
        if unicodedata.category(char) != "Mn"
    )


# =====================================================
# TÌM KIẾM NGƯỜI DÙNG
# =====================================================

@router.get("/users")
def search_users(
    q: str = Query(default="", max_length=150),
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user_id: int = Depends(get_current_user_id)
):
    keyword = normalize_text(q)

    if not keyword:
        return {
            "status": "success",
            "total": 0,
            "data": []
        }

    conn = get_db()

    try:
        conn.create_function(
            "normalize_text",
            1,
            normalize_text
        )

        params = (keyword, keyword)

        condition = """
            WHERE (
                INSTR(normalize_text(username), ?) > 0
                OR
                INSTR(normalize_text(full_name), ?) > 0
            )
        """

        total = conn.execute(
            "SELECT COUNT(*) FROM users " + condition,
            params
        ).fetchone()[0]

        rows = conn.execute(
            """
            SELECT
                id AS user_id,
                username,
                full_name,
                avatar_url
            FROM users
            """
            + condition +
            """
            ORDER BY username COLLATE NOCASE, id
            LIMIT ? OFFSET ?
            """,
            (*params, limit, offset)
        ).fetchall()

        return {
            "status": "success",
            "total": total,
            "data": [dict(row) for row in rows]
        }

    finally:
        conn.close()


# =====================================================
# ĐIỀU KIỆN QUYỀN RIÊNG TƯ
# =====================================================

VISIBLE_RECIPE = """
    p.post_type = 'RECIPE'
    AND (
        p.user_id = ?
        OR p.privacy = 'PUBLIC'
        OR (
            p.privacy = 'FRIENDS'
            AND EXISTS (
                SELECT 1
                FROM friendships f
                WHERE f.status = 'ACCEPTED'
                AND (
                    (f.user_id = ? AND f.friend_id = p.user_id)
                    OR
                    (f.friend_id = ? AND f.user_id = p.user_id)
                )
            )
        )
    )
"""


# =====================================================
# TRUY VẤN THÔNG TIN CÔNG THỨC
# =====================================================

RECIPE_SELECT = """
    SELECT
        p.id AS recipe_id,
        p.user_id,
        p.privacy,
        p.created_at,

        r.recipe_title AS title,
        r.cover_image_url,
        r.category,
        r.servings,
        r.cooking_time,
        r.cooking_time_unit,
        r.difficulty,

        (
            SELECT AVG(rr.rating)
            FROM recipe_reviews rr
            WHERE rr.recipe_id = p.id
        ) AS average_rating,

        (
            SELECT COUNT(*)
            FROM recipe_reviews rr
            WHERE rr.recipe_id = p.id
        ) AS review_count,

        (
            SELECT COUNT(*)
            FROM likes l
            WHERE l.post_id = p.id
        ) AS like_count,

        (
            SELECT COUNT(*)
            FROM comments c
            WHERE c.post_id = p.id
            AND (c.media_id IS NULL OR c.media_id = 0)
        ) AS comment_count,

        (
            SELECT COUNT(*)
            FROM favorites f
            WHERE f.recipe_id = p.id
        ) AS favorite_count,

        EXISTS (
            SELECT 1
            FROM favorites f
            WHERE f.recipe_id = p.id
            AND f.user_id = ?
        ) AS is_favorite,

        EXISTS (
            SELECT 1
            FROM saved_recipes s
            WHERE s.recipe_id = p.id
            AND s.user_id = ?
        ) AS is_saved

    FROM recipes r
    JOIN posts p ON p.id = r.post_id
"""


def serialize_recipe(row):
    item = dict(row)

    item["is_favorite"] = bool(item["is_favorite"])
    item["is_saved"] = bool(item["is_saved"])

    if item["average_rating"] is not None:
        item["average_rating"] = round(
            item["average_rating"], 1
        )

    return item


# =====================================================
# DANH MỤC MÓN ĂN
# =====================================================

@router.get("/categories")
def get_categories(
    user_id: int = Depends(get_current_user_id)
):
    conn = get_db()

    try:
        rows = conn.execute(
            """
            SELECT DISTINCT r.category
            FROM recipes r
            JOIN posts p ON p.id = r.post_id
            WHERE
            """ + VISIBLE_RECIPE + """
            AND r.category IS NOT NULL
            AND TRIM(r.category) <> ''
            ORDER BY r.category
            """,
            (user_id, user_id, user_id)
        ).fetchall()

        labels = {
            "MAIN": "Món chính",
            "DESSERT": "Món tráng miệng",
            "OTHER": "Món khác",
            "SAVORY": "Món mặn",
            "VEGETARIAN": "Món chay",
            "BEAN": "Đậu",
            "SOUP": "Món canh",
            "SNACK": "Ăn vặt"
        }

        return {
            "status": "success",
            "data": [
                {
                    "code": row["category"],
                    "name": labels.get(
                        row["category"],
                        row["category"]
                    )
                }
                for row in rows
            ]
        }

    finally:
        conn.close()


# =====================================================
# TÌM KIẾM VÀ LỌC CÔNG THỨC
# =====================================================

@router.get("/recipes")
def search_recipes(
    q: str = Query(default="", max_length=150),

    category: str | None = Query(
        default=None, max_length=50
    ),

    exclude_ingredient: list[str] = Query(default=[]),

    min_rating: float | None = Query(
        default=None, ge=1, le=5
    ),

    difficulty: str | None = Query(
        default=None, max_length=50
    ),

    max_time: int | None = Query(
        default=None, ge=1, le=100000
    ),

    limit: int = Query(default=30, ge=1, le=100),

    offset: int = Query(default=0, ge=0),

    user_id: int = Depends(get_current_user_id)
):
    conn = get_db()

    try:
        conn.create_function(
            "normalize_text",
            1,
            normalize_text
        )

        conditions = [VISIBLE_RECIPE]

        params = [
            user_id,
            user_id,
            user_id
        ]

        keyword = normalize_text(q)

        if keyword:
            conditions.append("""
                (
                    INSTR(
                        normalize_text(r.recipe_title), ?
                    ) > 0

                    OR INSTR(
                        normalize_text(p.caption), ?
                    ) > 0

                    OR EXISTS (
                        SELECT 1
                        FROM recipe_ingredients ri
                        WHERE ri.post_id = p.id
                        AND INSTR(
                            normalize_text(ri.ingredient_name), ?
                        ) > 0
                    )
                )
            """)

            params.extend([
                keyword,
                keyword,
                keyword
            ])

        if category and category != "ALL":
            conditions.append("r.category = ?")
            params.append(category)

        for ingredient in exclude_ingredient:
            value = normalize_text(ingredient)

            if not value:
                continue

            conditions.append("""
                NOT EXISTS (
                    SELECT 1
                    FROM recipe_ingredients ri
                    WHERE ri.post_id = p.id
                    AND INSTR(
                        normalize_text(ri.ingredient_name), ?
                    ) > 0
                )
            """)

            params.append(value)

        if min_rating is not None:
            conditions.append("""
                (
                    SELECT AVG(rr.rating)
                    FROM recipe_reviews rr
                    WHERE rr.recipe_id = p.id
                ) >= ?
            """)

            params.append(min_rating)

        if difficulty:
            conditions.append("""
                normalize_text(r.difficulty) = ?
            """)

            params.append(normalize_text(difficulty))

        if max_time is not None:
            conditions.append("""
                (
                    CASE
                        WHEN normalize_text(
                            r.cooking_time_unit
                        ) IN ('gio', 'hour', 'hours', 'h')
                        THEN r.cooking_time * 60

                        ELSE r.cooking_time
                    END
                ) <= ?
            """)

            params.append(max_time)

        where_clause = " AND ".join(conditions)

        total = conn.execute(
            """
            SELECT COUNT(*)
            FROM recipes r
            JOIN posts p ON p.id = r.post_id
            WHERE
            """ + where_clause,
            params
        ).fetchone()[0]

        rows = conn.execute(
            RECIPE_SELECT
            + " WHERE "
            + where_clause
            + """
            ORDER BY
                average_rating DESC,
                review_count DESC,
                p.created_at DESC,
                p.id DESC
            LIMIT ? OFFSET ?
            """,
            [
                user_id,
                user_id,
                *params,
                limit,
                offset
            ]
        ).fetchall()

        return {
            "status": "success",
            "total": total,
            "data": [
                serialize_recipe(row)
                for row in rows
            ]
        }

    finally:
        conn.close()


# =====================================================
# CÔNG THỨC PHỔ BIẾN
# =====================================================

@router.get("/popular")
def get_popular_recipes(
    limit: int = Query(default=10, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user_id: int = Depends(get_current_user_id)
):
    conn = get_db()

    try:
        rows = conn.execute(
            RECIPE_SELECT
            + " WHERE "
            + VISIBLE_RECIPE
            + """
            ORDER BY
                review_count DESC,
                average_rating DESC,
                favorite_count DESC,
                like_count DESC,
                comment_count DESC,
                p.id DESC

            LIMIT ? OFFSET ?
            """,
            (
                user_id,
                user_id,
                user_id,
                user_id,
                user_id,
                limit,
                offset
            )
        ).fetchall()

        total = conn.execute(
            """
            SELECT COUNT(*)
            FROM recipes r
            JOIN posts p ON p.id = r.post_id
            WHERE
            """ + VISIBLE_RECIPE,
            (user_id, user_id, user_id)
        ).fetchone()[0]

        return {
            "status": "success",
            "total": total,
            "data": [
                serialize_recipe(row)
                for row in rows
            ]
        }

    finally:
        conn.close()