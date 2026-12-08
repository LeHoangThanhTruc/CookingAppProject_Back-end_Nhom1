from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    UploadFile,
    File
)

from pydantic import BaseModel, Field, ConfigDict
from typing import Literal
from pathlib import Path
from uuid import uuid4
from PIL import Image, UnidentifiedImageError

import os
import re
import shutil
import logging

from database import get_db
from security import get_current_user_id
from .main_screen import get_main_feed, get_vietnam_time


router = APIRouter()

# =====================================================
# CẤU HÌNH TẠO BÀI VIẾT CÔNG THỨC
# =====================================================

RECIPE_MAX_INGREDIENTS = 50
RECIPE_MAX_STEPS = 30

RECIPE_MAX_MEDIA_PER_SECTION = 10

RECIPE_MAX_IMAGE_SIZE = 8 * 1024 * 1024
RECIPE_MAX_VIDEO_SIZE = 50 * 1024 * 1024
RECIPE_MAX_TOTAL_SIZE = 200 * 1024 * 1024

RECIPE_ALLOWED_IMAGES = {
    "image/jpeg": ("jpg", "JPEG"),
    "image/png": ("png", "PNG"),
    "image/webp": ("webp", "WEBP")
}

RECIPE_ALLOWED_VIDEO = "video/mp4"

recipe_logger = logging.getLogger(__name__)


# =====================================================
# REQUEST MODELS
# =====================================================

class RecipeRequestBase(BaseModel):

    model_config = ConfigDict(
        str_strip_whitespace=True,
        extra="forbid",
        allow_inf_nan=False
    )


class RecipeMediaInput(RecipeRequestBase):

    media_url: str = Field(
        min_length=1,
        max_length=500
    )

    media_type: Literal["IMAGE", "VIDEO"]


class RecipeIngredientInput(RecipeRequestBase):

    name: str = Field(
        min_length=1,
        max_length=150
    )

    amount: float = Field(gt=0)

    unit: str = Field(
        min_length=1,
        max_length=30
    )


class RecipeStepInput(RecipeRequestBase):

    step_number: int = Field(
        ge=1,
        le=RECIPE_MAX_STEPS
    )

    instruction: str = Field(
        min_length=1,
        max_length=2000
    )

    media_list: list[RecipeMediaInput] = Field(
        default_factory=list,
        max_length=RECIPE_MAX_MEDIA_PER_SECTION
    )


class CreatePersonalRecipeRequest(RecipeRequestBase):

    title: str = Field(
        min_length=1,
        max_length=150
    )

    description: str = Field(
        min_length=1,
        max_length=2000
    )

    cover_image_url: str = Field(
        min_length=1,
        max_length=500
    )

    servings: int = Field(
        ge=1,
        le=999
    )

    servings_to: int = Field(
        default=0,
        ge=0,
        le=999
    )

    cooking_time: int = Field(
        ge=1,
        le=9999
    )

    cooking_time_unit: Literal["phút", "giờ"] = "phút"

    difficulty: Literal[
        "Dễ",
        "Trung bình",
        "Khó"
    ] = "Dễ"

    privacy: Literal[
        "PUBLIC",
        "FRIENDS",
        "ONLY_ME"
    ] = "ONLY_ME"

    ingredients: list[RecipeIngredientInput] = Field(
        min_length=1,
        max_length=RECIPE_MAX_INGREDIENTS
    )

    ingredient_media: list[RecipeMediaInput] = Field(
        default_factory=list,
        max_length=RECIPE_MAX_MEDIA_PER_SECTION
    )

    steps: list[RecipeStepInput] = Field(
        min_length=1,
        max_length=RECIPE_MAX_STEPS
    )
@router.get("/{profile_user_id}/posts")
def get_profile_posts(
    profile_user_id: int,
    current_user_id: int = Depends(get_current_user_id)
):
    conn = get_db()

    try:
        cursor = conn.cursor()

        # Kiểm tra chủ trang cá nhân có tồn tại không
        cursor.execute(
            "SELECT id FROM users WHERE id = ?",
            (profile_user_id,)
        )

        if cursor.fetchone() is None:
            raise HTTPException(
                status_code=404,
                detail="Không tìm thấy người dùng"
            )

        # Tái sử dụng dữ liệu và quyền xem của Newsfeed
        feed = get_main_feed(
            post_type="ALL",
            current_user_id=current_user_id
        )

        profile_posts = []

        for post in feed["data"]:

            # Chỉ lấy bài viết của chủ trang cá nhân
            if post["author"]["user_id"] != profile_user_id:
                continue

            # Kiểm tra quyền xem bài viết gốc được chia sẻ
            original = post.get("original_post")

            if original:
                owner_id = original["author"]["user_id"]
                privacy = original.get("privacy")

                allowed = (
                    owner_id == current_user_id
                    or privacy == "PUBLIC"
                )

                if not allowed and privacy == "FRIENDS":
                    cursor.execute("""
                        SELECT 1
                        FROM friendships
                        WHERE status = 'ACCEPTED'
                        AND (
                            (user_id = ? AND friend_id = ?)
                            OR
                            (user_id = ? AND friend_id = ?)
                        )
                    """, (
                        current_user_id, owner_id,
                        owner_id, current_user_id
                    ))

                    allowed = cursor.fetchone() is not None

                if not allowed:
                    continue

            profile_posts.append(post)

        return {
            "status": "success",
            "data": profile_posts
        }

    finally:
        conn.close()
# =====================================================
# API KIỂM TRA TRẠNG THÁI QUAN HỆ BẠN BÈ
# =====================================================

@router.get("/{profile_user_id}/friend-status")
def get_profile_friend_status(
    profile_user_id: int,
    current_user_id: int = Depends(get_current_user_id)
):
    conn = get_db()

    try:
        cursor = conn.cursor()

        # Kiểm tra người dùng được xem có tồn tại không
        cursor.execute(
            "SELECT id FROM users WHERE id = ?",
            (profile_user_id,)
        )

        if cursor.fetchone() is None:
            raise HTTPException(
                status_code=404,
                detail="Không tìm thấy người dùng"
            )

        friend_status = "NONE"
        request_id = None

        # Trường hợp xem trang cá nhân của chính mình
        if profile_user_id == current_user_id:
            friend_status = "SELF"

        else:
            # Tìm quan hệ bạn bè theo cả hai chiều
            cursor.execute("""
                SELECT id, user_id, friend_id, status
                FROM friendships
                WHERE (
                    (user_id = ? AND friend_id = ?)
                    OR
                    (user_id = ? AND friend_id = ?)
                )
                ORDER BY id DESC
                LIMIT 1
            """, (
                current_user_id,
                profile_user_id,
                profile_user_id,
                current_user_id
            ))

            relationship = cursor.fetchone()

            if relationship is not None:

                # Hai người đã là bạn bè
                if relationship["status"] == "ACCEPTED":
                    friend_status = "ACCEPTED"

                # Đang có lời mời kết bạn
                elif relationship["status"] == "PENDING":

                    request_id = relationship["id"]

                    # Người đăng nhập là người gửi
                    if relationship["user_id"] == current_user_id:
                        friend_status = "PENDING_OUTGOING"

                    # Người đăng nhập là người nhận
                    else:
                        friend_status = "PENDING_INCOMING"

        return {
            "status": "success",
            "data": {
                "profile_user_id": profile_user_id,
                "friend_status": friend_status,
                "request_id": request_id
            }
        }

    finally:
        conn.close()
# =====================================================
# API LẤY DANH SÁCH BẠN BÈ CỦA CHỦ TRANG CÁ NHÂN
# =====================================================

@router.get("/{profile_user_id}/friends")
def get_profile_friends(
    profile_user_id: int,
    current_user_id: int = Depends(get_current_user_id)
):
    conn = get_db()

    try:
        cursor = conn.cursor()

        # Kiểm tra chủ trang cá nhân có tồn tại không
        cursor.execute(
            "SELECT id FROM users WHERE id = ?",
            (profile_user_id,)
        )

        if cursor.fetchone() is None:
            raise HTTPException(
                status_code=404,
                detail="Không tìm thấy người dùng"
            )

        # Lấy danh sách bạn bè theo cả hai chiều
        cursor.execute("""
            SELECT DISTINCT
                u.id,
                u.username,
                u.full_name,
                u.avatar_url
            FROM friendships AS f
            JOIN users AS u
                ON u.id = CASE
                    WHEN f.user_id = ?
                    THEN f.friend_id
                    ELSE f.user_id
                END
            WHERE f.status = 'ACCEPTED'
            AND (
                f.user_id = ?
                OR f.friend_id = ?
            )
            AND u.id != ?
            ORDER BY u.username COLLATE NOCASE, u.id
        """, (
            profile_user_id,
            profile_user_id,
            profile_user_id,
            profile_user_id
        ))

        return [
            dict(row)
            for row in cursor.fetchall()
        ]

    finally:
        conn.close()
# =====================================================
# CÁC HÀM HỖ TRỢ XỬ LÝ MEDIA CÔNG THỨC
# =====================================================

def _recipe_upload_root():

    return Path(
        os.getenv("UPLOAD_DIR", "uploads")
    ).resolve()


def _recipe_pending_directory(user_id: int):

    return (
        _recipe_upload_root()
        / "posts"
        / "_pending"
        / "recipe"
        / str(user_id)
    )


def _recipe_public_url(file_path: Path):

    relative_path = file_path.resolve().relative_to(
        _recipe_upload_root()
    )

    return "/uploads/" + relative_path.as_posix()


def _recipe_safe_unlink(file_path: Path):

    try:
        file_path.unlink(missing_ok=True)

    except OSError:
        recipe_logger.exception(
            "Không thể xóa file media: %s",
            file_path
        )


def _recipe_verify_image(
    file_path: Path,
    expected_format: str
):

    try:

        with Image.open(file_path) as image:

            if image.format != expected_format:
                raise HTTPException(
                    status_code=400,
                    detail="Định dạng ảnh không hợp lệ"
                )

            image.verify()

    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
        ValueError,
        SyntaxError
    ):

        raise HTTPException(
            status_code=400,
            detail="File ảnh bị lỗi hoặc không hợp lệ"
        )


def _recipe_verify_video(file_path: Path):

    # Kiểm tra sơ bộ chữ ký container MP4
    with file_path.open("rb") as stream:
        header = stream.read(12)

    if len(header) < 12 or header[4:8] != b"ftyp":

        raise HTTPException(
            status_code=400,
            detail="File video MP4 không hợp lệ"
        )


def _recipe_resolve_pending_media(
    media_url: str,
    media_type: str,
    user_id: int
):

    prefix = (
        f"/uploads/posts/_pending/recipe/"
        f"{user_id}/"
    )

    # Không cho phép sử dụng file của tài khoản khác
    if not media_url.startswith(prefix):

        raise HTTPException(
            status_code=403,
            detail="Không có quyền sử dụng media này"
        )

    file_name = media_url[len(prefix):]

    # Chỉ chấp nhận tên file do Backend sinh ra
    if not re.fullmatch(
        r"[0-9a-f]{32}\.(jpg|png|webp|mp4)",
        file_name
    ):

        raise HTTPException(
            status_code=400,
            detail="Đường dẫn media không hợp lệ"
        )

    pending_dir = (
        _recipe_pending_directory(user_id)
        .resolve()
    )

    file_path = (
        pending_dir / file_name
    ).resolve()

    if file_path.parent != pending_dir:

        raise HTTPException(
            status_code=400,
            detail="Đường dẫn media không hợp lệ"
        )

    if not file_path.is_file():

        raise HTTPException(
            status_code=404,
            detail="Không tìm thấy media đã upload"
        )

    extension = file_path.suffix.lower()

    actual_type = (
        "VIDEO"
        if extension == ".mp4"
        else "IMAGE"
    )

    if actual_type != media_type:

        raise HTTPException(
            status_code=400,
            detail="Loại media không chính xác"
        )

    file_size = file_path.stat().st_size

    max_size = (
        RECIPE_MAX_VIDEO_SIZE
        if actual_type == "VIDEO"
        else RECIPE_MAX_IMAGE_SIZE
    )

    if file_size <= 0 or file_size > max_size:

        raise HTTPException(
            status_code=400,
            detail="Dung lượng media không hợp lệ"
        )

    return file_path
# =====================================================
# API UPLOAD MEDIA BÀI VIẾT CÔNG THỨC
# =====================================================

@router.post("/recipe/upload")
def upload_recipe_media(

    file: UploadFile = File(...),

    current_user_id: int = Depends(
        get_current_user_id
    )

):

    destination = None

    try:

        mime_type = (
            file.content_type or ""
        ).lower()

        # 1. Xác định định dạng và giới hạn dung lượng

        if mime_type in RECIPE_ALLOWED_IMAGES:

            extension, expected_format = (
                RECIPE_ALLOWED_IMAGES[mime_type]
            )

            media_type = "IMAGE"
            max_size = RECIPE_MAX_IMAGE_SIZE

        elif mime_type == RECIPE_ALLOWED_VIDEO:

            extension = "mp4"
            expected_format = None

            media_type = "VIDEO"
            max_size = RECIPE_MAX_VIDEO_SIZE

        else:

            raise HTTPException(
                status_code=415,
                detail=(
                    "Chỉ hỗ trợ ảnh JPEG, PNG, "
                    "WebP và video MP4"
                )
            )

        # 2. Tạo thư mục lưu trữ tạm

        pending_dir = _recipe_pending_directory(
            current_user_id
        )

        pending_dir.mkdir(
            parents=True,
            exist_ok=True
        )

        file_name = (
            f"{uuid4().hex}.{extension}"
        )

        destination = pending_dir / file_name

        # 3. Ghi file theo từng khối dữ liệu

        total_size = 0

        with destination.open("xb") as output:

            while True:

                chunk = file.file.read(
                    1024 * 1024
                )

                if not chunk:
                    break

                total_size += len(chunk)

                if total_size > max_size:

                    raise HTTPException(
                        status_code=413,
                        detail=(
                            "Media vượt quá dung lượng "
                            "cho phép"
                        )
                    )

                output.write(chunk)

        if total_size == 0:

            raise HTTPException(
                status_code=400,
                detail="File không có dữ liệu"
            )

        # 4. Kiểm tra nội dung file

        if media_type == "IMAGE":

            _recipe_verify_image(
                destination,
                expected_format
            )

        else:

            _recipe_verify_video(destination)

        # 5. Trả thông tin file cho Frontend

        return {
            "status": "success",
            "media_url": _recipe_public_url(
                destination
            ),
            "media_type": media_type,
            "file_size": total_size
        }

    except HTTPException:

        if destination is not None:
            _recipe_safe_unlink(destination)

        raise

    except Exception:

        if destination is not None:
            _recipe_safe_unlink(destination)

        recipe_logger.exception(
            "Lỗi upload media công thức"
        )

        raise HTTPException(
            status_code=500,
            detail="Không thể upload media công thức"
        )

    finally:

        file.file.close()
# =====================================================
# KIỂM TRA DỮ LIỆU VÀ MEDIA TRƯỚC KHI ĐĂNG
# =====================================================

def _recipe_validate_creation(
    data: CreatePersonalRecipeRequest,
    user_id: int
):

    # 1. Kiểm tra khoảng khẩu phần

    if (
        data.servings_to != 0
        and data.servings_to < data.servings
    ):

        raise HTTPException(
            status_code=400,
            detail="Khoảng khẩu phần không hợp lệ"
        )

    # 2. Kiểm tra thứ tự các bước

    for index, step in enumerate(
        data.steps,
        start=1
    ):

        if step.step_number != index:

            raise HTTPException(
                status_code=400,
                detail="Thứ tự bước thực hiện không hợp lệ"
            )

    # 3. Tập hợp tất cả media của công thức

    media_entries = [
        (data.cover_image_url, "IMAGE")
    ]

    for media in data.ingredient_media:

        media_entries.append(
            (media.media_url, media.media_type)
        )

    for step in data.steps:

        for media in step.media_list:

            media_entries.append(
                (media.media_url, media.media_type)
            )

    # 4. Kiểm tra quyền sở hữu và dung lượng

    total_size = 0
    resolved_media = {}
    seen_paths = set()

    for media_url, media_type in media_entries:

        source = _recipe_resolve_pending_media(
            media_url,
            media_type,
            user_id
        )

        if source in seen_paths:

            raise HTTPException(
                status_code=400,
                detail="Media bị trùng lặp trong công thức"
            )

        seen_paths.add(source)

        total_size += source.stat().st_size

        if total_size > RECIPE_MAX_TOTAL_SIZE:

            raise HTTPException(
                status_code=413,
                detail=(
                    "Tổng dung lượng media công thức "
                    "không được vượt quá 200 MB"
                )
            )

        resolved_media[media_url] = source

    return resolved_media


def _recipe_copy_media(
    source: Path,
    destination_dir: Path
):

    destination_dir.mkdir(
        parents=True,
        exist_ok=True
    )

    destination = (
        destination_dir / source.name
    )

    shutil.copy2(
        source,
        destination
    )

    return _recipe_public_url(destination)
# =====================================================
# API TẠO BÀI VIẾT RECIPE
# =====================================================

@router.post("/recipe", status_code=201)
def create_personal_recipe(

    data: CreatePersonalRecipeRequest,

    current_user_id: int = Depends(
        get_current_user_id
    )

):

    conn = get_db()

    final_directory = None
    owns_final_directory = False

    try:

        cursor = conn.cursor()

        # =============================================
        # 1. BẮT ĐẦU TRANSACTION
        # =============================================

        cursor.execute("BEGIN IMMEDIATE")

        # Kiểm tra người dùng

        cursor.execute(
            "SELECT id FROM users WHERE id = ?",
            (current_user_id,)
        )

        if cursor.fetchone() is None:

            raise HTTPException(
                status_code=404,
                detail="Không tìm thấy người dùng"
            )

        # Kiểm tra toàn bộ dữ liệu và media

        resolved_media = _recipe_validate_creation(
            data,
            current_user_id
        )

        # =============================================
        # 2. TẠO BÀI VIẾT TRONG POSTS
        # =============================================

        cursor.execute("""
            INSERT INTO posts (
                user_id,
                post_type,
                caption,
                privacy,
                created_at
            )
            VALUES (?, 'RECIPE', ?, ?, ?)
        """, (
            current_user_id,
            data.description,
            data.privacy,
            get_vietnam_time()
        ))

        post_id = cursor.lastrowid

        # =============================================
        # 3. TẠO THƯ MỤC MEDIA CHÍNH THỨC
        # =============================================

        final_directory = (
            _recipe_upload_root()
            / "posts"
            / str(post_id)
        )

        final_directory.mkdir(
            parents=True,
            exist_ok=False
        )

        owns_final_directory = True

        # =============================================
        # 4. LƯU ẢNH BÌA
        # =============================================

        cover_url = _recipe_copy_media(

            resolved_media[data.cover_image_url],

            final_directory / "cover"

        )

        # =============================================
        # 5. LƯU THÔNG TIN CÔNG THỨC
        # =============================================

        cursor.execute("""
            INSERT INTO recipes (
                post_id,
                recipe_title,
                cover_image_url,
                servings,
                servings_to,
                cooking_time,
                cooking_time_unit,
                difficulty,
                category
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            post_id,
            data.title,
            cover_url,
            data.servings,
            data.servings_to,
            data.cooking_time,
            data.cooking_time_unit,
            data.difficulty,
            "OTHER"
        ))

        # =============================================
        # 6. LƯU DANH SÁCH NGUYÊN LIỆU
        # =============================================

        for ingredient in data.ingredients:

            cursor.execute("""
                INSERT INTO recipe_ingredients (
                    post_id,
                    ingredient_name,
                    amount,
                    unit
                )
                VALUES (?, ?, ?, ?)
            """, (
                post_id,
                ingredient.name,
                ingredient.amount,
                ingredient.unit
            ))

        # =============================================
        # 7. LƯU MEDIA PHẦN NGUYÊN LIỆU
        # =============================================

        for sort_order, media in enumerate(
            data.ingredient_media,
            start=1
        ):

            media_url = _recipe_copy_media(

                resolved_media[media.media_url],

                final_directory / "ingredients"

            )

            cursor.execute("""
                INSERT INTO recipe_ingredient_media (
                    post_id,
                    media_url,
                    media_type,
                    sort_order
                )
                VALUES (?, ?, ?, ?)
            """, (
                post_id,
                media_url,
                media.media_type,
                sort_order
            ))

        # =============================================
        # 8. LƯU CÁC BƯỚC THỰC HIỆN
        # =============================================

        for step in data.steps:

            step_media_records = []

            step_directory = (
                final_directory
                / "steps"
                / str(step.step_number)
            )

            # Sao chép toàn bộ media của bước

            for media in step.media_list:

                media_url = _recipe_copy_media(

                    resolved_media[media.media_url],

                    step_directory

                )

                step_media_records.append(
                    (
                        media_url,
                        media.media_type
                    )
                )

            # Dữ liệu tương thích với API công thức cũ

            first_media_url = None
            first_media_type = "IMAGE"

            if step_media_records:

                first_media_url = (
                    step_media_records[0][0]
                )

                first_media_type = (
                    step_media_records[0][1]
                )

            # Tạo bước thực hiện

            cursor.execute("""
                INSERT INTO recipe_steps (
                    post_id,
                    step_number,
                    instruction,
                    media_url,
                    media_type
                )
                VALUES (?, ?, ?, ?, ?)
            """, (
                post_id,
                step.step_number,
                step.instruction,
                first_media_url,
                first_media_type
            ))

            step_id = cursor.lastrowid

            # Lưu đầy đủ media của bước

            for sort_order, media_record in enumerate(
                step_media_records,
                start=1
            ):

                media_url, media_type = media_record

                cursor.execute("""
                    INSERT INTO recipe_step_media (
                        step_id,
                        media_url,
                        media_type,
                        sort_order
                    )
                    VALUES (?, ?, ?, ?)
                """, (
                    step_id,
                    media_url,
                    media_type,
                    sort_order
                ))

        # =============================================
        # 9. XÁC NHẬN TRANSACTION
        # =============================================

        conn.commit()

    except HTTPException:

        conn.rollback()

        if (
            owns_final_directory
            and final_directory is not None
        ):

            shutil.rmtree(
                final_directory,
                ignore_errors=True
            )

        raise

    except Exception:

        conn.rollback()

        if (
            owns_final_directory
            and final_directory is not None
        ):

            shutil.rmtree(
                final_directory,
                ignore_errors=True
            )

        recipe_logger.exception(
            "Lỗi tạo bài viết công thức"
        )

        raise HTTPException(
            status_code=500,
            detail="Không thể tạo bài viết công thức"
        )

    finally:

        conn.close()

    # =============================================
    # 10. XÓA MEDIA TẠM SAU KHI COMMIT THÀNH CÔNG
    # =============================================

    for source in resolved_media.values():

        _recipe_safe_unlink(source)

    # =============================================
    # 11. TRẢ KẾT QUẢ CHO FRONTEND
    # =============================================

    return {
        "status": "success",
        "message": "Đăng công thức thành công",
        "post_id": post_id,
        "post_type": "RECIPE",
        "privacy": data.privacy
    }
