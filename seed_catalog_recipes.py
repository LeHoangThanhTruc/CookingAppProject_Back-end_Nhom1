import json
import math
import os
import shutil

from contextlib import closing
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv
from PIL import Image

from database import get_db, init_db


load_dotenv()


# =====================================================
# 1. CAU HINH
# =====================================================

BASE_DIR = Path(__file__).resolve().parent

DATA_DIR = BASE_DIR / "catalog_data"

JSON_FILE = DATA_DIR / "recipes.json"

UPLOAD_ROOT = Path(
    os.getenv("UPLOAD_DIR", "uploads")
).expanduser().resolve()

CATALOG_ROOT = UPLOAD_ROOT / "catalog_recipes"

CATEGORIES = {
    "VEGETARIAN",
    "APPETIZER",
    "MAIN",
    "SOUP",
    "VEGETABLE",
    "STARCH",
    "DESSERT",
    "BEVERAGE"
}

DIFFICULTIES = {
    "Dễ",
    "Trung bình",
    "Khó"
}

IMAGE_FORMATS = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
    ".webp": "WEBP"
}

MAX_IMAGE_SIZE = 8 * 1024 * 1024

MAX_VIDEO_SIZE = 50 * 1024 * 1024

MAX_RECIPE_SIZE = 200 * 1024 * 1024


# =====================================================
# 2. KIEM TRA DU LIEU
# =====================================================

def positive_integer(value, field):

    if type(value) is not int or value <= 0:

        raise ValueError(
            f"{field} phải là số nguyên dương"
        )

    return value


def required_text(value, field, max_length):

    if not isinstance(value, str):

        raise ValueError(
            f"{field} phải là chuỗi"
        )

    value = value.strip()

    if not value or len(value) > max_length:

        raise ValueError(
            f"{field} không hợp lệ"
        )

    return value


def resolve_source(relative_path):

    if not isinstance(relative_path, str):

        raise ValueError(
            "Đường dẫn media không hợp lệ"
        )

    source = (
        DATA_DIR / relative_path
    ).resolve()

    if not source.is_relative_to(DATA_DIR.resolve()):

        raise ValueError(
            f"Đường dẫn không hợp lệ: {relative_path}"
        )

    if not source.is_file():

        raise FileNotFoundError(
            f"Không tìm thấy file: {source}"
        )

    return source


def validate_media(relative_path, media_type):

    source = resolve_source(relative_path)

    extension = source.suffix.lower()

    size = source.stat().st_size

    if media_type == "IMAGE":

        if extension not in IMAGE_FORMATS:

            raise ValueError(
                f"Định dạng ảnh không hợp lệ: {source}"
            )

        if size > MAX_IMAGE_SIZE:

            raise ValueError(
                f"Ảnh vượt quá 8 MiB: {source}"
            )

        with Image.open(source) as image:

            if image.format != IMAGE_FORMATS[extension]:

                raise ValueError(
                    f"Nội dung ảnh không đúng định dạng: {source}"
                )

            image.verify()

    elif media_type == "VIDEO":

        if extension != ".mp4":

            raise ValueError(
                f"Video phải có định dạng MP4: {source}"
            )

        if size > MAX_VIDEO_SIZE:

            raise ValueError(
                f"Video vượt quá 50 MiB: {source}"
            )

        with source.open("rb") as video:

            header = video.read(12)

        if len(header) < 12 or header[4:8] != b"ftyp":

            raise ValueError(
                f"File MP4 không hợp lệ: {source}"
            )

    else:

        raise ValueError(
            f"Loại media không hợp lệ: {media_type}"
        )

    return source


def validate_media_list(media_list):

    if not isinstance(media_list, list):

        raise ValueError(
            "Danh sách media không hợp lệ"
        )

    if len(media_list) > 10:

        raise ValueError(
            "Mỗi phần chỉ được có tối đa 10 media"
        )

    total_size = 0

    for media in media_list:

        source = validate_media(
            media["file"],
            media["type"]
        )

        total_size += source.stat().st_size

    return total_size


def validate_recipe(recipe):

    positive_integer(
        recipe["id"],
        "id"
    )

    recipe["title"] = required_text(
        recipe["title"],
        "title",
        200
    )

    recipe["description"] = required_text(
        recipe["description"],
        "description",
        2000
    )

    if recipe["category"] not in CATEGORIES:

        raise ValueError(
            "Loại món ăn không hợp lệ"
        )

    if recipe["difficulty"] not in DIFFICULTIES:

        raise ValueError(
            "Độ khó không hợp lệ"
        )

    positive_integer(
        recipe["cooking_time"],
        "cooking_time"
    )

    positive_integer(
        recipe["servings"],
        "servings"
    )

    servings_to = recipe.get("servings_to", 0)

    if type(servings_to) is not int:

        raise ValueError(
            "servings_to phải là số nguyên"
        )

    if servings_to != 0 and servings_to < recipe["servings"]:

        raise ValueError(
            "Khẩu phần tối đa không hợp lệ"
        )

    ingredients = recipe["ingredients"]

    if not isinstance(ingredients, list) or not 1 <= len(ingredients) <= 50:

        raise ValueError(
            "Công thức phải có từ 1 đến 50 nguyên liệu"
        )

    for ingredient in ingredients:

        ingredient["name"] = required_text(
            ingredient["name"],
            "ingredient name",
            150
        )

        ingredient["unit"] = required_text(
            ingredient["unit"],
            "ingredient unit",
            30
        )

        amount = ingredient["amount"]

        if (
            type(amount) not in (int, float)
            or not math.isfinite(amount)
            or amount <= 0
        ):

            raise ValueError(
                "Số lượng nguyên liệu không hợp lệ"
            )

    steps = recipe["steps"]

    if not isinstance(steps, list) or not 1 <= len(steps) <= 30:

        raise ValueError(
            "Công thức phải có từ 1 đến 30 bước"
        )

    cover = validate_media(
        recipe["cover"],
        "IMAGE"
    )

    total_size = cover.stat().st_size

    total_size += validate_media_list(
        recipe.get("ingredient_media", [])
    )

    for step in steps:

        step["instruction"] = required_text(
            step["instruction"],
            "step instruction",
            2000
        )

        total_size += validate_media_list(
            step.get("media", [])
        )

    if total_size > MAX_RECIPE_SIZE:

        raise ValueError(
            "Tổng media công thức vượt quá 200 MiB"
        )


# =====================================================
# 3. SAO CHEP MEDIA
# =====================================================

def copy_media(
    relative_path,
    media_type,
    destination,
    filename=None
):

    source = validate_media(
        relative_path,
        media_type
    )

    destination.mkdir(
        parents=True,
        exist_ok=True
    )

    if filename is None:

        filename = (
            uuid4().hex
            + source.suffix.lower()
        )

    target = destination / filename

    if target.exists():

        raise FileExistsError(
            f"File đã tồn tại: {target}"
        )

    shutil.copy2(
        source,
        target
    )

    relative_url = target.relative_to(
        UPLOAD_ROOT
    ).as_posix()

    return f"/uploads/{relative_url}"


# =====================================================
# 4. THEM MOT CONG THUC
# =====================================================

def insert_recipe(
    conn,
    recipe,
    created_directories
):

    recipe_id = recipe["id"]

    recipe_dir = (
        CATALOG_ROOT / str(recipe_id)
    )

    existing = conn.execute("""
        SELECT id
        FROM catalog_recipes
        WHERE id = ?
    """, (recipe_id,)).fetchone()

    if existing is not None:

        print(
            f"BO QUA: ID {recipe_id} da ton tai"
        )

        return False

    if recipe_dir.exists():

        raise FileExistsError(
            f"Thu muc da ton tai: {recipe_dir}"
        )

    recipe_dir.mkdir(
        parents=True,
        exist_ok=False
    )

    created_directories.append(
        recipe_dir
    )

    for folder in [
        "cover",
        "ingredients",
        "steps",
        "reviews",
        "comments"
    ]:

        (recipe_dir / folder).mkdir()

    cover_source = resolve_source(
        recipe["cover"]
    )

    cover_url = copy_media(
        recipe["cover"],
        "IMAGE",
        recipe_dir / "cover",
        "cover" + cover_source.suffix.lower()
    )

    # Them thong tin mon an

    conn.execute("""
        INSERT INTO catalog_recipes (
            id,
            title,
            description,
            cover_image_url,
            category,
            servings,
            servings_to,
            cooking_time,
            difficulty,
            is_active
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
    """, (
        recipe_id,
        recipe["title"],
        recipe["description"],
        cover_url,
        recipe["category"],
        recipe["servings"],
        recipe.get("servings_to", 0),
        recipe["cooking_time"],
        recipe["difficulty"]
    ))

    # Them nguyen lieu

    for index, ingredient in enumerate(
        recipe["ingredients"],
        start=1
    ):

        conn.execute("""
            INSERT INTO catalog_recipe_ingredients (
                recipe_id,
                ingredient_name,
                amount,
                unit,
                sort_order
            )
            VALUES (?, ?, ?, ?, ?)
        """, (
            recipe_id,
            ingredient["name"],
            ingredient["amount"],
            ingredient["unit"],
            index
        ))

    # Them media nguyen lieu

    for index, media in enumerate(
        recipe.get("ingredient_media", []),
        start=1
    ):

        media_url = copy_media(
            media["file"],
            media["type"],
            recipe_dir / "ingredients"
        )

        conn.execute("""
            INSERT INTO catalog_recipe_ingredient_media (
                recipe_id,
                media_url,
                media_type,
                sort_order
            )
            VALUES (?, ?, ?, ?)
        """, (
            recipe_id,
            media_url,
            media["type"],
            index
        ))

    # Them cac buoc nau an

    for step_number, step in enumerate(
        recipe["steps"],
        start=1
    ):

        cursor = conn.execute("""
            INSERT INTO catalog_recipe_steps (
                recipe_id,
                step_number,
                instruction
            )
            VALUES (?, ?, ?)
        """, (
            recipe_id,
            step_number,
            step["instruction"]
        ))

        step_id = cursor.lastrowid

        step_dir = (
            recipe_dir
            / "steps"
            / f"step_{step_number}"
        )

        step_dir.mkdir(
            parents=True,
            exist_ok=True
        )

        for index, media in enumerate(
            step.get("media", []),
            start=1
        ):

            media_url = copy_media(
                media["file"],
                media["type"],
                step_dir
            )

            conn.execute("""
                INSERT INTO catalog_recipe_step_media (
                    step_id,
                    media_url,
                    media_type,
                    sort_order
                )
                VALUES (?, ?, ?, ?)
            """, (
                step_id,
                media_url,
                media["type"],
                index
            ))

    print(
        f"DA THEM: {recipe_id} - {recipe['title']}"
    )

    return True


# =====================================================
# 5. CHUONG TRINH NHAP DU LIEU
# =====================================================

def seed_catalog():

    if not JSON_FILE.is_file():

        raise FileNotFoundError(
            f"Khong tim thay: {JSON_FILE}"
        )

    with JSON_FILE.open(
        "r",
        encoding="utf-8-sig"
    ) as file:

        recipes = json.load(file)

    if not isinstance(recipes, list) or not recipes:

        raise ValueError(
            "recipes.json phai chua danh sach cong thuc"
        )

    print("Dang kiem tra du lieu...")

    recipe_ids = set()

    for recipe in recipes:

        validate_recipe(recipe)

        if recipe["id"] in recipe_ids:

            raise ValueError(
                f"ID bi trung: {recipe['id']}"
            )

        recipe_ids.add(
            recipe["id"]
        )

    print("Du lieu hop le.")

    init_db()

    CATALOG_ROOT.mkdir(
        parents=True,
        exist_ok=True
    )

    created_directories = []

    inserted = 0

    with closing(get_db()) as conn:

        try:

            conn.execute("BEGIN IMMEDIATE")

            for recipe in recipes:

                if insert_recipe(
                    conn,
                    recipe,
                    created_directories
                ):

                    inserted += 1

            conn.commit()

        except Exception:

            conn.rollback()

            for directory in reversed(
                created_directories
            ):

                shutil.rmtree(
                    directory,
                    ignore_errors=True
                )

            raise

    print(
        f"Hoan thanh: Da them {inserted} cong thuc."
    )


if __name__ == "__main__":

    seed_catalog()