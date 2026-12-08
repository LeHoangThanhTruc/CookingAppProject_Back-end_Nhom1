from contextlib import closing
from typing import Literal
import unicodedata

from fastapi import APIRouter, Depends, HTTPException, Query

from database import get_db
from security import get_current_user_id


router = APIRouter()


# =====================================================
# 1. DANH MUC MON AN
# =====================================================

CATEGORIES = {
    "VEGETARIAN": "Món chay",
    "APPETIZER": "Món khai vị",
    "MAIN": "Món chính",
    "SOUP": "Món canh",
    "VEGETABLE": "Món rau",
    "STARCH": "Món tinh bột",
    "DESSERT": "Món tráng miệng",
    "BEVERAGE": "Đồ uống"
}

CategoryType = Literal[
    "ALL",
    "VEGETARIAN",
    "APPETIZER",
    "MAIN",
    "SOUP",
    "VEGETABLE",
    "STARCH",
    "DESSERT",
    "BEVERAGE"
]

DifficultyType = Literal[
    "Dễ",
    "Trung bình",
    "Khó"
]

TimeFilterType = Literal[
    "UNDER_30",
    "UNDER_60",
    "OVER_60"
]


# =====================================================
# 2. HAM HO TRO
# =====================================================

def normalize_text(value):

    if value is None:
        return ""

    value = str(value).strip().casefold()
    value = value.replace("đ", "d")

    value = unicodedata.normalize("NFD", value)

    return "".join(
        char for char in value
        if unicodedata.category(char) != "Mn"
    )


def open_catalog_db():

    conn = get_db()

    conn.create_function(
        "normalize_text",
        1,
        normalize_text
    )

    return conn


def require_recipe(conn, recipe_id):

    row = conn.execute("""
        SELECT id
        FROM catalog_recipes
        WHERE id = ?
          AND is_active = 1
    """, (recipe_id,)).fetchone()

    if row is None:
        raise HTTPException(
            status_code=404,
            detail="Không tìm thấy công thức"
        )


def get_rows(conn, sql, params=()):

    return [
        dict(row)
        for row in conn.execute(sql, params).fetchall()
    ]


# =====================================================
# 3. TRUY VAN THONG TIN THE CONG THUC
# =====================================================

RECIPE_SELECT = """
    SELECT
        r.id,
        r.id AS recipe_id,
        r.title,
        r.description,
        r.cover_image_url,
        r.category,
        r.servings,
        r.servings_to,
        r.cooking_time,
        'phút' AS cooking_time_unit,
        r.difficulty,
        r.created_at,

        (
            SELECT AVG(rv.rating)
            FROM catalog_recipe_reviews rv
            WHERE rv.recipe_id = r.id
        ) AS average_rating,

        (
            SELECT COUNT(*)
            FROM catalog_recipe_reviews rv
            WHERE rv.recipe_id = r.id
        ) AS review_count,

        (
            SELECT COUNT(*)
            FROM catalog_recipe_comments cm
            WHERE cm.recipe_id = r.id
        ) AS comment_count,

        (
            SELECT COUNT(*)
            FROM catalog_recipe_favorites f
            WHERE f.recipe_id = r.id
        ) AS favorite_count,

        (
            SELECT COUNT(*)
            FROM catalog_recipe_saved s
            WHERE s.recipe_id = r.id
        ) AS saved_count,

        EXISTS (
            SELECT 1
            FROM catalog_recipe_favorites f
            WHERE f.recipe_id = r.id
              AND f.user_id = ?
        ) AS is_favorite,

        EXISTS (
            SELECT 1
            FROM catalog_recipe_saved s
            WHERE s.recipe_id = r.id
              AND s.user_id = ?
        ) AS is_saved

    FROM catalog_recipes r
"""


def serialize_recipe(row):

    item = dict(row)

    item["source"] = "CATALOG"

    item["category_name"] = CATEGORIES.get(
        item["category"],
        item["category"]
    )

    item["is_favorite"] = bool(item["is_favorite"])
    item["is_saved"] = bool(item["is_saved"])

    item["available"] = True

    item["is_quick"] = (
        item["cooking_time"] <= 30
    )

    if item["average_rating"] is not None:
        item["average_rating"] = round(
            item["average_rating"], 1
        )

    return item


# =====================================================
# 4. API LAY DANH MUC
# =====================================================

@router.get("/categories")
def get_categories(
    user_id: int = Depends(get_current_user_id)
):

    return {
        "status": "success",
        "data": [
            {
                "code": code,
                "name": name
            }
            for code, name in CATEGORIES.items()
        ]
    }


# =====================================================
# 5. API TIM KIEM VA LOC CONG THUC
# =====================================================

@router.get("/recipes")
def search_recipes(

    q: str = Query(default="", max_length=150),

    category: CategoryType = "ALL",

    min_rating: float | None = Query(
        default=None,
        ge=1,
        le=5
    ),

    difficulty: DifficultyType | None = None,

    time_filter: TimeFilterType | None = None,

    limit: int = Query(
        default=20,
        ge=1,
        le=100
    ),

    offset: int = Query(
        default=0,
        ge=0
    ),

    user_id: int = Depends(get_current_user_id)
):

    conditions = [
        "r.is_active = 1"
    ]

    params = []

    keyword = normalize_text(q)

    if keyword:

        conditions.append("""
            (
                INSTR(
                    normalize_text(r.title), ?
                ) > 0

                OR INSTR(
                    normalize_text(r.description), ?
                ) > 0

                OR EXISTS (
                    SELECT 1
                    FROM catalog_recipe_ingredients i
                    WHERE i.recipe_id = r.id
                      AND INSTR(
                          normalize_text(i.ingredient_name),
                          ?
                      ) > 0
                )
            )
        """)

        params.extend([
            keyword,
            keyword,
            keyword
        ])

    if category != "ALL":

        conditions.append("r.category = ?")
        params.append(category)

    if difficulty is not None:

        conditions.append("r.difficulty = ?")
        params.append(difficulty)

    if min_rating is not None:

        conditions.append("""
            (
                SELECT AVG(rv.rating)
                FROM catalog_recipe_reviews rv
                WHERE rv.recipe_id = r.id
            ) >= ?
        """)

        params.append(min_rating)

    if time_filter == "UNDER_30":

        conditions.append("r.cooking_time <= 30")

    elif time_filter == "UNDER_60":

        conditions.append("r.cooking_time <= 60")

    elif time_filter == "OVER_60":

        conditions.append("r.cooking_time > 60")

    where_sql = " AND ".join(conditions)

    with closing(open_catalog_db()) as conn:

        total = conn.execute(
            f"""
                SELECT COUNT(*)
                FROM catalog_recipes r
                WHERE {where_sql}
            """,
            params
        ).fetchone()[0]

        rows = conn.execute(
            RECIPE_SELECT + f"""
                WHERE {where_sql}

                ORDER BY
                    average_rating DESC,
                    review_count DESC,
                    r.id DESC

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


# =====================================================
# 6. API CONG THUC PHO BIEN
# =====================================================

@router.get("/recipes/popular")
def get_popular_recipes(

    limit: int = Query(
        default=10,
        ge=1,
        le=100
    ),

    offset: int = Query(
        default=0,
        ge=0
    ),

    user_id: int = Depends(get_current_user_id)
):

    with closing(open_catalog_db()) as conn:

        total = conn.execute("""
            SELECT COUNT(*)
            FROM catalog_recipes
            WHERE is_active = 1
        """).fetchone()[0]

        rows = conn.execute(
            RECIPE_SELECT + """
                WHERE r.is_active = 1

                ORDER BY
                    average_rating DESC,
                    review_count DESC,
                    favorite_count DESC,
                    r.id DESC

                LIMIT ? OFFSET ?
            """,
            (
                user_id,
                user_id,
                limit,
                offset
            )
        ).fetchall()

        return {
            "status": "success",
            "total": total,
            "data": [
                serialize_recipe(row)
                for row in rows
            ]
        }


# =====================================================
# 7. API CHI TIET CONG THUC
# =====================================================

@router.get("/recipes/{recipe_id}")
def get_recipe_detail(

    recipe_id: int,

    user_id: int = Depends(get_current_user_id)
):

    with closing(open_catalog_db()) as conn:

        row = conn.execute(
            RECIPE_SELECT + """
                WHERE r.id = ?
                  AND r.is_active = 1
            """,
            (
                user_id,
                user_id,
                recipe_id
            )
        ).fetchone()

        if row is None:

            raise HTTPException(
                status_code=404,
                detail="Không tìm thấy công thức"
            )

        recipe = serialize_recipe(row)

        # Danh sach nguyen lieu

        recipe["ingredients"] = get_rows(
            conn,
            """
                SELECT
                    id,
                    ingredient_name AS name,
                    amount,
                    unit,
                    sort_order
                FROM catalog_recipe_ingredients
                WHERE recipe_id = ?
                ORDER BY sort_order, id
            """,
            (recipe_id,)
        )

        # Media nguyen lieu

        recipe["ingredient_media"] = get_rows(
            conn,
            """
                SELECT
                    id,
                    media_url,
                    media_type,
                    sort_order
                FROM catalog_recipe_ingredient_media
                WHERE recipe_id = ?
                ORDER BY sort_order, id
            """,
            (recipe_id,)
        )

        # Cac buoc nau an

        steps = get_rows(
            conn,
            """
                SELECT
                    id,
                    step_number,
                    instruction
                FROM catalog_recipe_steps
                WHERE recipe_id = ?
                ORDER BY step_number
            """,
            (recipe_id,)
        )

        for step in steps:

            step["media_list"] = get_rows(
                conn,
                """
                    SELECT
                        id,
                        media_url,
                        media_type,
                        sort_order
                    FROM catalog_recipe_step_media
                    WHERE step_id = ?
                    ORDER BY sort_order, id
                """,
                (step["id"],)
            )

        recipe["steps"] = steps

        # Thong ke so luot danh gia tung muc sao

        rating_rows = conn.execute("""
            SELECT rating, COUNT(*) AS total
            FROM catalog_recipe_reviews
            WHERE recipe_id = ?
            GROUP BY rating
        """, (recipe_id,)).fetchall()

        rating_distribution = {
            "1": 0,
            "2": 0,
            "3": 0,
            "4": 0,
            "5": 0
        }

        for rating_row in rating_rows:

            rating_distribution[
                str(rating_row["rating"])
            ] = rating_row["total"]

        recipe["rating_distribution"] = (
            rating_distribution
        )

        # Danh gia cua tai khoan dang dang nhap

        my_review = conn.execute("""
            SELECT id, rating, content
            FROM catalog_recipe_reviews
            WHERE recipe_id = ?
              AND user_id = ?
        """, (
            recipe_id,
            user_id
        )).fetchone()

        recipe["my_review"] = (
            dict(my_review)
            if my_review is not None
            else None
        )

        return recipe


# =====================================================
# 8. HAM XU LY LUU VA YEU THICH
# =====================================================

def toggle_recipe_relation(
    table,
    recipe_id,
    user_id
):

    allowed_tables = {
        "catalog_recipe_saved",
        "catalog_recipe_favorites"
    }

    if table not in allowed_tables:
        raise ValueError("Invalid table")

    with closing(open_catalog_db()) as conn:

        try:

            conn.execute("BEGIN IMMEDIATE")

            existing = conn.execute(
                f"""
                    SELECT 1
                    FROM {table}
                    WHERE user_id = ?
                      AND recipe_id = ?
                """,
                (user_id, recipe_id)
            ).fetchone()

            if existing is not None:

                conn.execute(
                    f"""
                        DELETE FROM {table}
                        WHERE user_id = ?
                          AND recipe_id = ?
                    """,
                    (user_id, recipe_id)
                )

                active = False

            else:

                require_recipe(conn, recipe_id)

                conn.execute(
                    f"""
                        INSERT INTO {table} (
                            user_id,
                            recipe_id
                        )
                        VALUES (?, ?)
                    """,
                    (user_id, recipe_id)
                )

                active = True

            total = conn.execute(
                f"""
                    SELECT COUNT(*)
                    FROM {table}
                    WHERE recipe_id = ?
                """,
                (recipe_id,)
            ).fetchone()[0]

            conn.commit()

            return {
                "status": "success",
                "recipe_id": recipe_id,
                "active": active,
                "count": total
            }

        except Exception:

            conn.rollback()
            raise


# =====================================================
# 9. API LUU / BO LUU CONG THUC
# =====================================================

@router.post("/recipes/{recipe_id}/save")
def toggle_saved_recipe(

    recipe_id: int,

    user_id: int = Depends(get_current_user_id)
):

    return toggle_recipe_relation(
        "catalog_recipe_saved",
        recipe_id,
        user_id
    )


# =====================================================
# 10. API YEU THICH / BO YEU THICH
# =====================================================

@router.post("/recipes/{recipe_id}/favorite")
def toggle_favorite_recipe(

    recipe_id: int,

    user_id: int = Depends(get_current_user_id)
):

    return toggle_recipe_relation(
        "catalog_recipe_favorites",
        recipe_id,
        user_id
    )


# =====================================================
# 11. HAM LAY CONG THUC CA NHAN
# =====================================================

def get_personal_recipes(
    table,
    user_id
):

    allowed_tables = {
        "catalog_recipe_saved",
        "catalog_recipe_favorites"
    }

    if table not in allowed_tables:
        raise ValueError("Invalid table")

    with closing(open_catalog_db()) as conn:

        rows = conn.execute(
            RECIPE_SELECT + f"""
                INNER JOIN {table} personal
                    ON personal.recipe_id = r.id

                WHERE personal.user_id = ?
                  AND r.is_active = 1

                ORDER BY
                    personal.created_at DESC,
                    r.id DESC
            """,
            (
                user_id,
                user_id,
                user_id
            )
        ).fetchall()

        return [
            serialize_recipe(row)
            for row in rows
        ]


# =====================================================
# 12. API DANH SACH CONG THUC DA LUU
# =====================================================

@router.get("/saved/me")
def get_saved_recipes(

    user_id: int = Depends(get_current_user_id)
):

    return get_personal_recipes(
        "catalog_recipe_saved",
        user_id
    )


# =====================================================
# 13. API DANH SACH CONG THUC YEU THICH
# =====================================================

@router.get("/favorites/me")
def get_favorite_recipes(

    user_id: int = Depends(get_current_user_id)
):

    return get_personal_recipes(
        "catalog_recipe_favorites",
        user_id
    )