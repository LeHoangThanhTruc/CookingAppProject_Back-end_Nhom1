from fastapi import APIRouter, Depends, UploadFile, File, HTTPException, Query
from database import get_db
from security import get_current_user_id
from pydantic import BaseModel, Field
from typing import Optional, List, Literal
from datetime import datetime, timezone, timedelta
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from PIL import Image, UnidentifiedImageError
import mimetypes
import os
import sqlite3
import shutil
import re
router = APIRouter()

# --- Request Models ---
class ShareToFeedRequest(BaseModel):
    caption: Optional[str] = Field(default="", max_length=2000)
    privacy: Literal["PUBLIC", "FRIENDS", "ONLY_ME"] = "PUBLIC"

class ShareToMessageRequest(BaseModel):
    receiver_ids: List[int] = Field(min_length=1, max_length=20)
    message_text: Optional[str] = Field(default="", max_length=2000)
class CommentCreateRequest(BaseModel):
    content: Optional[str] = Field(default="", max_length=2000)
    parent_id: Optional[int] = None
    media_url: Optional[str] = None
    media_type: Optional[str] = None

class ReactionRequest(BaseModel):
    reaction_type: Literal["LIKE", "DISLIKE", "NONE"]
class CommentEditRequest(BaseModel):
    content: str = Field(min_length=1, max_length=2000)
class RegularMediaRequest(BaseModel):
    media_url: str = Field(min_length=1, max_length=500)
    media_type: Literal["IMAGE", "VIDEO"]


class RegularPostCreateRequest(BaseModel):
    caption: str = Field(default="", max_length=2000)
    privacy: Literal["PUBLIC", "FRIENDS", "ONLY_ME"] = "ONLY_ME"
    media_list: List[RegularMediaRequest] = Field(
        default_factory=list,
        max_length=10
    )

# =========================================================
# TẠO BÀI VIẾT THƯỜNG (REGULAR)
# =========================================================

REGULAR_MAX_IMAGE_SIZE = 8 * 1024 * 1024
REGULAR_MAX_VIDEO_SIZE = 50 * 1024 * 1024

REGULAR_MEDIA_FORMATS = {
    "image/jpeg": ("IMAGE", ".jpg", "JPEG"),
    "image/png": ("IMAGE", ".png", "PNG"),
    "image/webp": ("IMAGE", ".webp", "WEBP"),
    "video/mp4": ("VIDEO", ".mp4", None)
}


def _regular_upload_root():
    return Path(
        os.getenv("UPLOAD_DIR", "uploads")
    ).expanduser().resolve()


def _regular_pending_directory(user_id: int):
    # Lưu file tạm bên ngoài thư mục StaticFiles
    upload_root = _regular_upload_root()

    return (
        upload_root.parent
        / (upload_root.name + "_pending")
        / "regular"
        / str(user_id)
    )


def _validate_regular_file(
    file_path: Path,
    media_type: str,
    expected_format=None
):
    if media_type == "IMAGE":
        try:
            with Image.open(file_path) as image:

                if image.format != expected_format:
                    raise HTTPException(
                        status_code=400,
                        detail="Định dạng ảnh không hợp lệ"
                    )

                image.verify()

        except HTTPException:
            raise

        except Exception:
            raise HTTPException(
                status_code=400,
                detail="File ảnh không hợp lệ"
            )

    elif media_type == "VIDEO":

        with file_path.open("rb") as video:
            header = video.read(12)

        # Kiểm tra chữ ký cơ bản của MP4
        if len(header) < 12 or header[4:8] != b"ftyp":
            raise HTTPException(
                status_code=400,
                detail="File video MP4 không hợp lệ"
            )


# ---------------------------------------------------------
# API 1: Upload ảnh/video tạm
# ---------------------------------------------------------

@router.post("/regular/upload", status_code=201)
def upload_regular_media(
    file: UploadFile = File(...),
    current_user_id: int = Depends(get_current_user_id)
):

    mime_type = (file.content_type or "").lower()

    if mime_type not in REGULAR_MEDIA_FORMATS:
        raise HTTPException(
            status_code=415,
            detail="Định dạng media không được hỗ trợ"
        )

    media_type, extension, expected_format = (
        REGULAR_MEDIA_FORMATS[mime_type]
    )

    max_size = (
        REGULAR_MAX_IMAGE_SIZE
        if media_type == "IMAGE"
        else REGULAR_MAX_VIDEO_SIZE
    )

    pending_dir = _regular_pending_directory(
        current_user_id
    )

    pending_dir.mkdir(
        parents=True,
        exist_ok=True
    )

    filename = f"{uuid4().hex}{extension}"

    file_path = pending_dir / filename

    total_size = 0

    try:

        # Đọc và ghi theo từng khối 1 MiB
        with file_path.open("xb") as output:

            while True:

                chunk = file.file.read(1024 * 1024)

                if not chunk:
                    break

                total_size += len(chunk)

                if total_size > max_size:

                    raise HTTPException(
                        status_code=413,
                        detail="Media vượt quá dung lượng cho phép"
                    )

                output.write(chunk)

        if total_size == 0:

            raise HTTPException(
                status_code=400,
                detail="File media rỗng"
            )

        _validate_regular_file(
            file_path,
            media_type,
            expected_format
        )

        return {
            "status": "success",
            "media_url": (
                f"pending/regular/"
                f"{current_user_id}/{filename}"
            ),
            "media_type": media_type
        }

    except HTTPException:

        file_path.unlink(missing_ok=True)

        raise

    except Exception as exc:

        file_path.unlink(missing_ok=True)

        print("Regular upload error:", exc)

        raise HTTPException(
            status_code=500,
            detail="Không thể upload media"
        )

    finally:

        file.file.close()


# ---------------------------------------------------------
# API 2: Tạo bài viết REGULAR chính thức
# ---------------------------------------------------------

@router.post("/regular", status_code=201)
def create_regular_post(
    request: RegularPostCreateRequest,
    current_user_id: int = Depends(get_current_user_id)
):

    caption = request.caption.strip()

    if not caption and not request.media_list:

        raise HTTPException(
            status_code=400,
            detail="Bài viết không được để trống"
        )

    upload_root = _regular_upload_root()

    pending_dir = _regular_pending_directory(
        current_user_id
    ).resolve()

    expected_prefix = (
        f"pending/regular/{current_user_id}/"
    )

    validated_media = []
    used_filenames = set()

    # Kiểm tra tất cả media trước khi tạo bài
    for media in request.media_list:

        if not media.media_url.startswith(
            expected_prefix
        ):

            raise HTTPException(
                status_code=403,
                detail="Media không thuộc tài khoản hiện tại"
            )

        filename = media.media_url[
            len(expected_prefix):
        ]

        # Chỉ chấp nhận tên file do API upload tạo
        if not re.fullmatch(
            r"[0-9a-f]{32}\.(jpg|png|webp|mp4)",
            filename
        ):

            raise HTTPException(
                status_code=400,
                detail="Đường dẫn media không hợp lệ"
            )

        if filename in used_filenames:

            raise HTTPException(
                status_code=400,
                detail="Media bị trùng lặp"
            )

        used_filenames.add(filename)

        source_path = (
            pending_dir / filename
        ).resolve()

        if source_path.parent != pending_dir:

            raise HTTPException(
                status_code=400,
                detail="Đường dẫn media không hợp lệ"
            )

        extension = source_path.suffix.lower()

        actual_type = (
            "VIDEO"
            if extension == ".mp4"
            else "IMAGE"
        )

        if actual_type != media.media_type:

            raise HTTPException(
                status_code=400,
                detail="Loại media không hợp lệ"
            )

        validated_media.append(
            (source_path, filename, actual_type)
        )

    conn = get_db()

    created_files = []
    destination_dir = None

    try:

        cursor = conn.cursor()

        # Tuần tự hóa các giao dịch ghi SQLite
        cursor.execute("BEGIN IMMEDIATE")

        # Kiểm tra file tạm trong giao dịch
        for source_path, _, _ in validated_media:

            if not source_path.is_file():

                raise HTTPException(
                    status_code=400,
                    detail="Media tạm không còn tồn tại"
                )

        # 1. Tạo bài viết
        cursor.execute("""
            INSERT INTO posts (
                user_id,
                post_type,
                caption,
                privacy,
                created_at
            )
            VALUES (?, 'REGULAR', ?, ?, ?)
        """, (
            current_user_id,
            caption,
            request.privacy,
            get_vietnam_time()
        ))

        post_id = cursor.lastrowid

        # 2. Tạo thư mục lưu media chính thức
        if validated_media:

            destination_dir = (
                upload_root
                / "posts"
                / str(post_id)
                / "media"
            )

            destination_dir.mkdir(
                parents=True,
                exist_ok=True
            )

        # 3. Lưu từng ảnh/video
        for source_path, filename, media_type in validated_media:

            destination = destination_dir / filename

            created_files.append(destination)

            # Copy trước để có thể retry nếu rollback
            shutil.copyfile(
                source_path,
                destination
            )

            final_url = (
                f"/uploads/posts/"
                f"{post_id}/media/{filename}"
            )

            cursor.execute("""
                INSERT INTO post_media (
                    post_id,
                    media_url,
                    media_type
                )
                VALUES (?, ?, ?)
            """, (
                post_id,
                final_url,
                media_type
            ))

        # 4. Xác nhận giao dịch
        conn.commit()

    except Exception as exc:

        conn.rollback()

        # Xóa file đích đã tạo nếu đăng thất bại
        for path in created_files:

            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

        if destination_dir is not None:

            try:
                destination_dir.rmdir()
            except OSError:
                pass

        if isinstance(exc, HTTPException):
            raise

        print("Create regular post error:", exc)

        raise HTTPException(
            status_code=500,
            detail="Không thể tạo bài viết"
        )

    finally:

        conn.close()

    # 5. Xóa media tạm sau khi commit thành công
    for source_path, _, _ in validated_media:

        try:
            source_path.unlink(missing_ok=True)
        except OSError:
            pass

    return {
        "status": "success",
        "message": "Đăng bài viết thành công",
        "post_id": post_id,
        "post_type": "REGULAR",
        "privacy": request.privacy
    }



def get_vietnam_time():
    vn_tz = timezone(timedelta(hours=7))
    return datetime.now(vn_tz).strftime("%Y-%m-%d %H:%M:%S")

def _post_owner(cursor, post_id: int) -> int:
    row = cursor.execute("SELECT user_id FROM posts WHERE id=?", (post_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Bài viết không tồn tại")
    return row[0]
# --- Helper kiểm tra quyền xem bài viết ---

def _can_view_post(cursor, post_id: int, user_id: int) -> bool:
    row = cursor.execute("""
        SELECT user_id, privacy
        FROM posts
        WHERE id = ?
    """, (post_id,)).fetchone()

    if row is None:
        return False

    owner_id, privacy = row

    # Chủ bài viết luôn có quyền xem
    if owner_id == user_id:
        return True

    # Bài viết công khai
    if privacy == "PUBLIC":
        return True

    # Bài viết chỉ mình tôi
    if privacy == "ONLY_ME":
        return False

    # Bài viết dành cho bạn bè
    if privacy == "FRIENDS":
        friend = cursor.execute("""
            SELECT 1
            FROM friendships
            WHERE status = 'ACCEPTED'
              AND (
                  (user_id = ? AND friend_id = ?)
                  OR
                  (user_id = ? AND friend_id = ?)
              )
        """, (
            user_id, owner_id,
            owner_id, user_id
        )).fetchone()

        return friend is not None

    return False


# --- Helper tìm bài viết gốc khi chia sẻ ---

def _resolve_original_post_id(
    cursor,
    post_id: int,
    user_id: int
) -> int:

    visited = set()
    current_id = post_id

    while True:

        # Ngăn vòng lặp nếu dữ liệu bị lỗi
        if current_id in visited:
            raise HTTPException(
                status_code=400,
                detail="Liên kết bài viết chia sẻ không hợp lệ"
            )

        visited.add(current_id)

        row = cursor.execute("""
            SELECT post_type, original_post_id
            FROM posts
            WHERE id = ?
        """, (current_id,)).fetchone()

        if row is None:
            raise HTTPException(
                status_code=404,
                detail="Bài viết không tồn tại"
            )

        if not _can_view_post(cursor, current_id, user_id):
            raise HTTPException(
                status_code=403,
                detail="Bạn không có quyền xem bài viết này"
            )

        post_type, original_post_id = row

        # Đã tìm được bài viết gốc
        if post_type != "SHARED":
            return current_id

        if original_post_id is None:
            raise HTTPException(
                status_code=404,
                detail="Không tìm thấy bài viết gốc"
            )

        current_id = original_post_id
def _notify_post_owner(cursor, post_id: int, actor_id: int, kind: str, message: str):
    owner_id = _post_owner(cursor, post_id)
    if owner_id != actor_id:
        cursor.execute(
            "INSERT INTO notifications(user_id,actor_id,type,message,reference_id) VALUES(?,?,?,?,?)",
            (owner_id, actor_id, kind, message, post_id),
        )
# --- Helper nhận diện Media ---
def detect_media_type(file_url_or_path: str) -> str:
    _, ext = os.path.splitext(file_url_or_path.lower())
    image_exts = {'.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp', '.svg'}
    video_exts = {'.mp4', '.mkv', '.mov', '.avi', '.webm', '.3gp'}
    excel_exts = {'.xlsx', '.xls', '.csv'}
    doc_exts   = {'.pdf', '.doc', '.docx', '.txt'}

    if ext in image_exts:
        return "IMAGE"
    elif ext in video_exts:
        return "VIDEO"
    elif ext in excel_exts:
        return "EXCEL"
    elif ext in doc_exts:
        return "DOCUMENT"
    else:
        return "FILE"

def detect_media_type_by_mime(file_url: str) -> str:
    mime_type, _ = mimetypes.guess_type(file_url)
    if mime_type:
        if mime_type.startswith("image/"):
            return "IMAGE"
        elif mime_type.startswith("video/"):
            return "VIDEO"
        elif mime_type.startswith("audio/"):
            return "AUDIO"
        elif "spreadsheet" in mime_type or "excel" in mime_type or file_url.endswith(".csv"):
            return "EXCEL"
    return "FILE"


# --- 1. API Upload Media ---
@router.post("/upload")
async def upload_media(
    file: UploadFile = File(...),
    user_id: int = Depends(get_current_user_id)
):
    allowed = {
        "image/jpeg": ("JPEG", ".jpg"),
        "image/png": ("PNG", ".png"),
        "image/webp": ("WEBP", ".webp")
    }

    expected = allowed.get(
        (file.content_type or "").lower()
    )

    if expected is None:
        raise HTTPException(
            status_code=415,
            detail="Media phải là ảnh JPEG, PNG hoặc WebP"
        )

    contents = await file.read(8 * 1024 * 1024 + 1)
    await file.close()

    if len(contents) > 8 * 1024 * 1024:
        raise HTTPException(
            status_code=413,
            detail="Media không được vượt quá 8 MiB"
        )

    try:
        with Image.open(BytesIO(contents)) as image:
            image.verify()

            if (image.format or "").upper() != expected[0]:
                raise HTTPException(
                    status_code=415,
                    detail="Nội dung ảnh không khớp định dạng đã khai báo"
                )

    except HTTPException:
        raise

    except (UnidentifiedImageError, OSError):
        raise HTTPException(
            status_code=415,
            detail="Nội dung tệp không phải ảnh hợp lệ"
        )

    upload_root = Path(
        os.getenv("UPLOAD_DIR", "uploads")
    ).expanduser().resolve()

    # Lưu ảnh tạm theo ID người dùng
    media_directory = (
        upload_root / "posts" / "_pending" / str(user_id)
    ).resolve()

    if not media_directory.is_relative_to(upload_root):
        raise HTTPException(
            status_code=500,
            detail="Cấu hình thư mục upload không hợp lệ"
        )

    media_directory.mkdir(parents=True, exist_ok=True)

    filename = f"{uuid4().hex}{expected[1]}"

    (media_directory / filename).write_bytes(contents)

    return {
        "status": "success",
        "media_url": f"/uploads/posts/_pending/{user_id}/{filename}"
    }

# --- Helper lưu ảnh bình luận vào đúng thư mục ---
def prepare_comment_media(
    media_url: Optional[str],
    user_id: int,
    post_id: int,
    media_id: Optional[int] = None
):
    # Bình luận không đính kèm ảnh
    if not media_url:
        return None, None, None

    upload_root = Path(
        os.getenv("UPLOAD_DIR", "uploads")
    ).expanduser().resolve()

    # Chỉ chấp nhận ảnh tạm của chính người dùng
    prefix = f"/uploads/posts/_pending/{user_id}/"

    if not media_url.startswith(prefix):
        raise HTTPException(
            status_code=400,
            detail="Đường dẫn ảnh bình luận không hợp lệ"
        )

    filename = media_url[len(prefix):]

    # Kiểm tra tên file do API upload tạo ra
    if not re.fullmatch(
        r"[0-9a-f]{32}\.(jpg|png|webp)",
        filename
    ):
        raise HTTPException(
            status_code=400,
            detail="Tên file ảnh không hợp lệ"
        )

    source = (
        upload_root
        / "posts"
        / "_pending"
        / str(user_id)
        / filename
    ).resolve()

    if not source.is_relative_to(upload_root):
        raise HTTPException(
            status_code=400,
            detail="Đường dẫn file không hợp lệ"
        )

    if not source.is_file():
        raise HTTPException(
            status_code=404,
            detail="Không tìm thấy ảnh đã upload"
        )

    # Bình luận chung của bài viết
    if media_id is None or media_id == 0:
        relative_directory = (
            Path("posts")
            / str(post_id)
            / "comments"
        )

    # Bình luận riêng của từng media
    else:
        relative_directory = (
            Path("posts")
            / str(post_id)
            / "media_comments"
            / str(media_id)
        )

    destination_directory = (
        upload_root / relative_directory
    ).resolve()

    if not destination_directory.is_relative_to(upload_root):
        raise HTTPException(
            status_code=400,
            detail="Thư mục đích không hợp lệ"
        )

    destination_directory.mkdir(
        parents=True,
        exist_ok=True
    )

    # Tạo tên file mới để tránh ghi đè
    new_filename = f"{uuid4().hex}{source.suffix}"

    destination = destination_directory / new_filename

    try:
        shutil.copy2(source, destination)

    except OSError:
        destination.unlink(missing_ok=True)
        raise

    new_url = (
        "/uploads/"
        + destination.relative_to(upload_root).as_posix()
    )

    return new_url, source, destination

def _get_post_details(cursor, post_id: int, post_type: str, current_user_id: int = 1):
    details = {}
    
    cursor.execute("""
        SELECT 
            pm.id, 
            pm.media_url, 
            pm.media_type,
            COALESCE(pm.like_count, 0) as like_count,
            COALESCE(pm.comment_count, 0) as comment_count,
            EXISTS(SELECT 1 FROM post_media_likes WHERE media_id = pm.id AND user_id = ?) as is_liked
        FROM post_media pm
        WHERE pm.post_id = ?
        ORDER BY pm.id ASC
    """, (current_user_id, post_id))
    
    media_rows = cursor.fetchall()
    
    media_list = []
    # m_likes đứng trước m_cmts cho đúng với thứ tự SELECT ở trên
    for m_id, m_url, m_type, m_likes, m_cmts, m_is_liked in media_rows:
        final_type = m_type
        if not final_type or final_type.strip() == "":
            final_type = detect_media_type_by_mime(m_url)
            if final_type == "FILE":
                final_type = detect_media_type(m_url)

        media_list.append({
            "media_id": m_id,
            "url": m_url,
            "media_url": m_url,
            "type": final_type,
            "media_type": final_type,
            "like_count": m_likes,
            "comment_count": m_cmts,
            "is_liked": True if m_is_liked else False
        })
    details["media_list"] = media_list

    cursor.execute("""
        SELECT recipe_title, cover_image_url, servings, servings_to, cooking_time, cooking_time_unit, difficulty
        FROM recipes WHERE post_id = ?
    """, (post_id,))
    r_row = cursor.fetchone()
    if r_row:
        r_title, r_cover, r_servings, r_servings_to, r_time, r_unit, r_diff = r_row

        cursor.execute("SELECT ingredient_name, amount, unit FROM recipe_ingredients WHERE post_id = ?", (post_id,))
        ingredients = [{"name": i[0], "amount": i[1], "unit": i[2]} for i in cursor.fetchall()]
                # Lấy danh sách ảnh/video minh họa nguyên liệu
        cursor.execute("""
            SELECT media_url, media_type
            FROM recipe_ingredient_media
            WHERE post_id = ?
            ORDER BY sort_order ASC, id ASC
        """, (post_id,))

        ingredient_media = [
            {
                "url": row[0],
                "media_type": row[1]
            }
            for row in cursor.fetchall()
        ]
                # Lấy danh sách các bước thực hiện
        cursor.execute("""
            SELECT id, step_number, instruction, media_url, media_type
            FROM recipe_steps
            WHERE post_id = ?
            ORDER BY step_number ASC, id ASC
        """, (post_id,))

        step_rows = cursor.fetchall()

        steps = []

        for step_row in step_rows:
            step_id = step_row[0]
            step_number = step_row[1]
            instruction = step_row[2]
            old_media_url = step_row[3]
            old_media_type = step_row[4] or "IMAGE"

            # Lấy danh sách ảnh/video của từng bước
            cursor.execute("""
                SELECT media_url, media_type
                FROM recipe_step_media
                WHERE step_id = ?
                ORDER BY sort_order ASC, id ASC
            """, (step_id,))

            step_media_list = [
                {
                    "url": media_row[0],
                    "media_type": media_row[1]
                }
                for media_row in cursor.fetchall()
            ]

            # Tương thích với dữ liệu Recipe cũ
            if not step_media_list and old_media_url:
                step_media_list.append({
                    "url": old_media_url,
                    "media_type": old_media_type
                })

            # Xây dựng dữ liệu của bước thực hiện
            steps.append({
                "step_number": step_number,
                "instruction": instruction,
                "media_url": old_media_url,
                "media_type": old_media_type,
                "media_list": step_media_list
            })

        recipe_obj = {
            "title": r_title,
            "cover_image_url": r_cover,
            "servings": r_servings,
            "servings_to": r_servings_to if r_servings_to else 0,
            "cooking_time": r_time,
            "cooking_time_unit": r_unit if r_unit else "phút",
            "difficulty": r_diff if r_diff else "Dễ",
            "ingredients": ingredients,
            "ingredient_media": ingredient_media,
            "steps": steps
        }

        details["recipe"] = recipe_obj
        details["recipe_details"] = recipe_obj
            
    return details

# --- Helper lấy đầy đủ dữ liệu một bài viết ---

def _build_post_data(
    cursor,
    post_id: int,
    current_user_id: int
):

    cursor.execute("""
        SELECT
            p.id,
            p.post_type,
            p.caption,
            p.privacy,
            p.created_at,

            (SELECT COUNT(*)
             FROM likes
             WHERE post_id = p.id) AS like_count,

            (SELECT COUNT(*)
             FROM comments
             WHERE post_id = p.id
               AND (media_id IS NULL OR media_id = 0)
            ) AS comment_count,

            COALESCE(p.share_count, 0),

            u.id,
            u.full_name,
            u.username,
            u.avatar_url,

            EXISTS(
                SELECT 1
                FROM likes
                WHERE post_id = p.id
                  AND user_id = ?
            ) AS is_liked,

            EXISTS(
                SELECT 1
                FROM saved_posts
                WHERE post_id = p.id
                  AND user_id = ?
            ) AS is_saved

        FROM posts p

        JOIN users u ON p.user_id = u.id

        WHERE p.id = ?

    """, (current_user_id, current_user_id, post_id))

    row = cursor.fetchone()

    if row is None:
        return None

    (
        p_id,
        p_type,
        caption,
        privacy,
        created_at,
        like_count,
        comment_count,
        share_count,
        u_id,
        u_name,
        u_username,
        u_avatar,
        is_liked,
        is_saved
    ) = row

    post_data = {
        "post_id": p_id,
        "post_type": p_type,
        "caption": caption or "",
        "privacy": privacy or "PUBLIC",
        "created_at": created_at or "",
        "like_count": like_count or 0,
        "comment_count": comment_count or 0,
        "share_count": share_count or 0,
        "is_liked": bool(is_liked),
        "is_saved": bool(is_saved),

        "author": {
            "user_id": u_id,
            "full_name": u_name,
            "username": u_username,
            "avatar_url": u_avatar
        }
    }

    details = _get_post_details(
        cursor,
        p_id,
        p_type,
        current_user_id
    )

    post_data.update(details)

    return post_data
# --- 3. API Newsfeed ---
@router.get("/feed")
def get_main_feed(
    post_type: str = "ALL",
    current_user_id: int = Depends(get_current_user_id)
):
    conn = get_db()
    cursor = conn.cursor()

    try:
        # Đếm trực tiếp COUNT(*) lượt like và comment chung từ DB
        query = """
            SELECT p.id, p.post_type, p.caption,

                   (SELECT COUNT(*)
                    FROM likes
                    WHERE post_id = p.id) as real_like_count,

                   (SELECT COUNT(*)
                    FROM comments
                    WHERE post_id = p.id
                    AND (media_id IS NULL OR media_id = 0)
                   ) as real_comment_count,

                   p.share_count,
                   p.created_at,
                   p.original_post_id,
                   p.privacy,

                   u.id as user_id,
                   u.full_name,
                   u.username,
                   u.avatar_url,

                   (SELECT 1
                    FROM likes
                    WHERE user_id = ?
                    AND post_id = p.id
                   ) as is_liked,

                   EXISTS(
                       SELECT 1
                       FROM saved_posts
                       WHERE user_id = ?
                         AND post_id = p.id
                   ) as is_saved,

                   COALESCE(
                       orig_p.post_type,
                       p.post_type
                   ) as effective_type

            FROM posts p

            JOIN users u
                ON p.user_id = u.id

            LEFT JOIN posts orig_p
                ON p.original_post_id = orig_p.id

            WHERE (
                p.privacy = 'PUBLIC'
                OR p.user_id = ?
                OR (
                    p.privacy = 'FRIENDS'
                    AND EXISTS (
                        SELECT 1
                        FROM friendships f
                        WHERE f.status = 'ACCEPTED'
                        AND (
                            (f.user_id = ?
                             AND f.friend_id = p.user_id)
                            OR
                            (f.friend_id = ?
                             AND f.user_id = p.user_id)
                        )
                    )
                )
            )
        """

        params = [
            current_user_id,
            current_user_id,
            current_user_id,
            current_user_id,
            current_user_id
        ]

        if post_type and post_type.upper() != "ALL":

            if post_type.upper() == "REGULAR":
                query += """
                    AND (
                        p.post_type = 'REGULAR'
                        OR (
                            p.post_type = 'SHARED'
                            AND orig_p.post_type = 'REGULAR'
                        )
                    )
                """

            elif post_type.upper() == "RECIPE":
                query += """
                    AND (
                        p.post_type = 'RECIPE'
                        OR (
                            p.post_type = 'SHARED'
                            AND orig_p.post_type = 'RECIPE'
                        )
                    )
                """

        query += " ORDER BY p.created_at DESC, p.id DESC"

        cursor.execute(query, params)

        posts_raw = cursor.fetchall()

        feed_list = []

        for row in posts_raw:

            (
                post_id,
                p_type,
                caption,
                like_count,
                comment_count,
                share_count,
                created_at,
                original_post_id,
                privacy,
                user_id,
                full_name,
                username,
                avatar_url,
                is_liked,
                is_saved,
                effective_type
            ) = row

            post_data = {
                "post_id": post_id,
                "post_type": p_type,
                "caption": caption if caption else "",
                "privacy": privacy if privacy else "PUBLIC",
                "like_count": like_count if like_count else 0,
                "comment_count": comment_count if comment_count else 0,
                "share_count": share_count if share_count else 0,
                "created_at": created_at if created_at else "",
                "is_liked": bool(is_liked),
                "is_saved": bool(is_saved),

                "author": {
                    "user_id": user_id,
                    "full_name": full_name,
                    "username": username,
                    "avatar_url": avatar_url
                }
            }

            details = _get_post_details(
                cursor,
                post_id,
                p_type,
                current_user_id
            )

            post_data.update(details)

            if p_type == "SHARED":

                try:
                    # Tìm bài viết gốc và kiểm tra quyền xem
                    root_post_id = _resolve_original_post_id(
                        cursor,
                        post_id,
                        current_user_id
                    )

                except HTTPException:
                    # Không hiển thị bài chia sẻ nếu
                    # người dùng không có quyền xem bài gốc
                    continue

                original_post = _build_post_data(
                    cursor,
                    root_post_id,
                    current_user_id
                )

                if original_post is None:
                    continue

                post_data["original_post"] = original_post

            feed_list.append(post_data)

        return {
            "status": "success",
            "data": feed_list
        }

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Lỗi lấy feed: {str(e)}"
        )

    finally:
        conn.close()
# --- 3.1. API Lưu bài viết ---
@router.put("/{post_id}/save")
def save_post(
    post_id: int,
    user_id: int = Depends(get_current_user_id)
):
    conn = get_db()

    try:
        cursor = conn.cursor()

        # Kiểm tra quyền xem bài viết.
        # Nếu là SHARED, kiểm tra cả quyền xem bài viết gốc.
        _resolve_original_post_id(
            cursor,
            post_id,
            user_id
        )

        # Lưu đúng bài viết được người dùng lựa chọn.
        # Không tạo bản ghi trùng nếu đã lưu trước đó.
        cursor.execute("""
            INSERT INTO saved_posts (user_id, post_id)
            VALUES (?, ?)
            ON CONFLICT(user_id, post_id) DO NOTHING
        """, (user_id, post_id))

        conn.commit()

        return {
            "status": "success",
            "message": "Đã lưu bài viết",
            "post_id": post_id,
            "is_saved": True
        }

    except HTTPException:
        conn.rollback()
        raise

    except Exception as e:
        conn.rollback()
        raise HTTPException(
            status_code=500,
            detail="Không thể lưu bài viết"
        ) from e

    finally:
        conn.close()


# --- 3.2. API Bỏ lưu bài viết ---
@router.delete("/{post_id}/save")
def unsave_post(
    post_id: int,
    user_id: int = Depends(get_current_user_id)
):
    conn = get_db()

    try:
        cursor = conn.cursor()

        # Kiểm tra bài viết có tồn tại hay không
        cursor.execute("""
            SELECT id FROM posts
            WHERE id = ?
        """, (post_id,))

        if cursor.fetchone() is None:
            raise HTTPException(
                status_code=404,
                detail="Bài viết không tồn tại"
            )

        # Chỉ xóa bản ghi lưu của người dùng hiện tại
        cursor.execute("""
            DELETE FROM saved_posts
            WHERE user_id = ? AND post_id = ?
        """, (user_id, post_id))

        conn.commit()

        return {
            "status": "success",
            "message": "Đã bỏ lưu bài viết",
            "post_id": post_id,
            "is_saved": False
        }

    except HTTPException:
        conn.rollback()
        raise

    except Exception as e:
        conn.rollback()
        raise HTTPException(
            status_code=500,
            detail="Không thể bỏ lưu bài viết"
        ) from e

    finally:
        conn.close()
# --- 3.3. API Danh sách bài viết đã lưu ---
@router.get("/saved")
def get_saved_posts(
    current_user_id: int = Depends(get_current_user_id)
):
    conn = get_db()

    try:
        cursor = conn.cursor()

        # Lấy danh sách ID bài viết đã lưu
        # của người dùng hiện tại.
        cursor.execute("""
            SELECT post_id
            FROM saved_posts
            WHERE user_id = ?
            ORDER BY created_at DESC, post_id DESC
        """, (current_user_id,))

        saved_rows = cursor.fetchall()

        saved_list = []

        for row in saved_rows:

            post_id = row[0]

            # Kiểm tra quyền xem bài viết.
            # Nếu là SHARED, kiểm tra cả bài viết gốc.
            try:
                root_post_id = _resolve_original_post_id(
                    cursor,
                    post_id,
                    current_user_id
                )

            except HTTPException as e:

                # Bỏ qua bài viết không còn quyền xem,
                # không tồn tại hoặc liên kết chia sẻ bị lỗi.
                if e.status_code in (400, 403, 404):
                    continue

                raise

            # Xây dựng dữ liệu bài viết đã lưu.
            post_data = _build_post_data(
                cursor,
                post_id,
                current_user_id
            )

            if post_data is None:
                continue

           

            # Nếu là bài viết chia sẻ,
            # lấy thêm đầy đủ thông tin bài viết gốc.
            if post_data["post_type"] == "SHARED":

                original_post = _build_post_data(
                    cursor,
                    root_post_id,
                    current_user_id
                )

                if original_post is None:
                    continue

                post_data["original_post"] = original_post

            saved_list.append(post_data)

        return {
            "status": "success",
            "data": saved_list
        }

    except HTTPException:
        raise

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail="Không thể lấy danh sách bài viết đã lưu"
        ) from e

    finally:
        conn.close()
# --- 4. API Thả tim Bài viết Tổng ---
@router.post("/{post_id}/like")
def toggle_like(post_id: int, user_id: int = Depends(get_current_user_id)):
    conn = get_db()
    cursor = conn.cursor()
    try:
        _post_owner(cursor, post_id)
        cursor.execute("SELECT 1 FROM likes WHERE user_id = ? AND post_id = ?", (user_id, post_id))
        liked = cursor.fetchone()

        if liked:
            cursor.execute("DELETE FROM likes WHERE user_id = ? AND post_id = ?", (user_id, post_id))
            cursor.execute("UPDATE posts SET like_count = MAX(0, like_count - 1) WHERE id = ?", (post_id,))
            message = "Đã bỏ tim"
        else:
            cursor.execute("INSERT INTO likes (user_id, post_id) VALUES (?, ?)", (user_id, post_id))
            cursor.execute("UPDATE posts SET like_count = like_count + 1 WHERE id = ?", (post_id,))
            message = "Đã thả tim"
            _notify_post_owner(cursor, post_id, user_id, "POST_LIKE", "Có người thích bài viết của bạn")

        conn.commit()
        return {"status": "success", "message": message}
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=500, detail=f"Lỗi xử lý like: {str(e)}")
    finally:
        conn.close()

# --- 5. Thả tim / Bỏ tim RIÊNG cho từng Media ---
@router.post("/media/{media_id}/like")
def toggle_media_like(media_id: int, user_id: int = Depends(get_current_user_id)):
    conn = get_db()
    cursor = conn.cursor()
    try:
        # 1. Kiểm tra xem user này đã tim media này chưa
        cursor.execute("SELECT 1 FROM post_media_likes WHERE user_id = ? AND media_id = ?", (user_id, media_id))
        liked = cursor.fetchone()

        if liked:
            # Trường hợp đã thả tim -> BỎ TIM (Trừ 1)
            cursor.execute("DELETE FROM post_media_likes WHERE user_id = ? AND media_id = ?", (user_id, media_id))
            cursor.execute("UPDATE post_media SET like_count = MAX(0, like_count - 1) WHERE id = ?", (media_id,))
            is_liked_now = False
            message = "Đã bỏ tim media"
        else:
            # Trường hợp chưa thả tim -> THẢ TIM (Cộng 1)
            cursor.execute("INSERT INTO post_media_likes (user_id, media_id) VALUES (?, ?)", (user_id, media_id))
            cursor.execute("UPDATE post_media SET like_count = like_count + 1 WHERE id = ?", (media_id,))
            is_liked_now = True
            message = "Đã thả tim media"

        conn.commit()

        # 2. Lấy lại số like_count chính xác nhất từ cơ sở dữ liệu sau khi vừa update
        cursor.execute("SELECT like_count FROM post_media WHERE id = ?", (media_id,))
        row = cursor.fetchone()
        new_like_count = row[0] if row else 0

        # 3. Trả kết quả về cho Android Studio
        return {
            "status": "success",
            "message": message,
            "media_id": media_id,
            "is_liked": is_liked_now,
            "like_count": new_like_count
        }
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=500, detail=f"Lỗi xử lý like media: {str(e)}")
    finally:
        conn.close()

# --- 6. Share APIs ---
@router.post("/{post_id}/share")
def share_post_legacy(post_id: int, share_type: str = Query("FEED"), caption: str = Query(""), user_id: int = Depends(get_current_user_id)):
    if share_type == "FEED":
        payload = ShareToFeedRequest(caption=caption)
        return share_post_to_feed(post_id, payload, user_id)
    else:
        payload = ShareToMessageRequest(receiver_ids=[2], message_text=caption)
        return share_post_to_message(post_id, payload, user_id)

@router.post("/{post_id}/share-to-feed")
def share_post_to_feed(
    post_id: int,
    payload: ShareToFeedRequest,
    user_id: int = Depends(get_current_user_id)
):
    conn = get_db()
    cursor = conn.cursor()

    try:

        # 1. Kiểm tra quyền xem và xác định bài viết gốc
        original_post_id = _resolve_original_post_id(
            cursor,
            post_id,
            user_id
        )

        # 2. Lấy thời gian hiện tại
        current_time = get_vietnam_time()

        # 3. Tạo bài viết chia sẻ
        cursor.execute("""
            INSERT INTO posts (
                user_id,
                post_type,
                caption,
                privacy,
                original_post_id,
                created_at
            )
            VALUES (?, 'SHARED', ?, ?, ?, ?)
        """, (
            user_id,
            payload.caption,
            payload.privacy,
            original_post_id,
            current_time
        ))

        new_post_id = cursor.lastrowid

        # 4. Tăng lượt chia sẻ của bài viết gốc
        cursor.execute("""
            UPDATE posts
            SET share_count = COALESCE(share_count, 0) + 1
            WHERE id = ?
        """, (original_post_id,))

        # 5. Thông báo cho chủ bài viết gốc
        _notify_post_owner(
            cursor,
            original_post_id,
            user_id,
            "POST_SHARE",
            "Có người chia sẻ bài viết của bạn"
        )

        # 6. Lấy số lượt chia sẻ mới nhất
        cursor.execute("""
            SELECT share_count
            FROM posts
            WHERE id = ?
        """, (original_post_id,))

        new_share_count = cursor.fetchone()[0]

        conn.commit()

        return {
            "status": "success",
            "message": "Đã chia sẻ lên Trang cá nhân!",
            "new_post_id": new_post_id,
            "original_post_id": original_post_id,
            "share_count": new_share_count
        }

    except HTTPException:
        conn.rollback()
        raise

    except Exception as e:
        conn.rollback()

        raise HTTPException(
            status_code=500,
            detail=f"Lỗi chia sẻ: {str(e)}"
        )

    finally:
        conn.close()

@router.post("/{post_id}/share-to-message")
def share_post_to_message(post_id: int, payload: ShareToMessageRequest, user_id: int = Depends(get_current_user_id)):
    conn = get_db()
    cursor = conn.cursor()
    try:
        _post_owner(cursor, post_id)
        for receiver_id in payload.receiver_ids:
            cursor.execute("INSERT INTO messages (sender_id, receiver_id, message_text, shared_post_id) VALUES (?, ?, ?, ?)",
                           (user_id, receiver_id, payload.message_text, post_id))
        cursor.execute("UPDATE posts SET share_count = share_count + ? WHERE id = ?", (len(payload.receiver_ids), post_id))
        _notify_post_owner(cursor, post_id, user_id, "POST_SHARE", "Có người chia sẻ bài viết của bạn")
        conn.commit()
        return {"status": "success", "message": f"Đã gửi bài viết cho {len(payload.receiver_ids)} người bạn!"}
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=500, detail=f"Lỗi gửi tin nhắn chia sẻ: {str(e)}")
    finally:
        conn.close()
# 7. API Lấy danh sách bình luận (Đã cấu trúc đệ quy/phân tầng)
@router.get("/{post_id}/comments")
def get_post_comments(post_id: int, current_user_id: int = Depends(get_current_user_id)):
    conn = get_db()
    cursor = conn.cursor()
    try:
        # Lấy cột like/dislike tính sẵn + Lọc điều kiện (media_id IS NULL OR media_id = 0)
        cursor.execute("""
            SELECT c.id, c.parent_id, c.content, c.media_url, c.media_type, c.created_at, 
                   u.id as user_id, u.full_name, u.username, u.avatar_url,
                   c.like_count_com_post_chung,
                   c.dislike_count_com_post_chung,
                   (SELECT reaction_type FROM comment_reactions WHERE comment_id = c.id AND user_id = ?) as my_reaction
            FROM comments c
            JOIN users u ON c.user_id = u.id
            WHERE c.post_id = ? AND (c.media_id IS NULL OR c.media_id = 0)
            ORDER BY c.created_at ASC
        """, (current_user_id, post_id))
        
        rows = cursor.fetchall()

        all_cmts = {}
        root_cmts = []

        for r in rows:
            c_id, p_id, content, m_url, m_type, created_at, u_id, full_name, username, avatar_url, likes, dislikes, my_react = r
            
            # Tự động nhận diện media_type nếu rỗng
            final_m_type = m_type
            if m_url and not final_m_type:
                final_m_type = detect_media_type_by_mime(m_url)

            cmt_obj = {
                "comment_id": c_id,
                "parent_id": p_id,
                "content": content if content else "",
                "media_url": m_url,
                "media_type": final_m_type,
                "created_at": created_at,
                "author": {"user_id": u_id, "full_name": full_name, "username": username, "avatar_url": avatar_url},
                "like_count": likes if likes else 0,
                "dislike_count": dislikes if dislikes else 0,
                "my_reaction": my_react if my_react else "NONE",
                "replies": []
            }
            all_cmts[c_id] = cmt_obj

        for c_id, cmt in all_cmts.items():
            p_id = cmt["parent_id"]
            if p_id and p_id in all_cmts:
                all_cmts[p_id]["replies"].append(cmt)
            else:
                root_cmts.append(cmt)

        return {"status": "success", "comments": root_cmts}
    finally:
        conn.close()



# 8. API Thêm bình luận mới (Gốc hoặc Trả lời của Header bài viết)
@router.post("/{post_id}/comments")
def add_comment(
    post_id: int,
    req: CommentCreateRequest,
    user_id: int = Depends(get_current_user_id)
):
    conn = get_db()
    cursor = conn.cursor()

    source = None
    destination = None
    committed = False

    try:
        _post_owner(cursor, post_id)

        if not req.content and not req.media_url:
            raise HTTPException(
                status_code=400,
                detail="Bình luận phải có chữ hoặc ảnh đính kèm"
            )

        parent_owner = None

        if req.parent_id is not None:
            parent = cursor.execute(
                """
                SELECT user_id
                FROM comments
                WHERE id = ?
                  AND post_id = ?
                  AND (media_id IS NULL OR media_id = 0)
                """,
                (req.parent_id, post_id)
            ).fetchone()

            if parent is None:
                raise HTTPException(
                    status_code=404,
                    detail="Không tìm thấy bình luận cha trong bài viết"
                )

            parent_owner = parent[0]

        # Chuẩn bị ảnh bình luận
        media_url, source, destination = prepare_comment_media(
            media_url=req.media_url,
            user_id=user_id,
            post_id=post_id
        )

        media_type = "IMAGE" if media_url else None

        cursor.execute("""
            INSERT INTO comments (
                post_id,
                user_id,
                parent_id,
                content,
                media_url,
                media_type,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            post_id,
            user_id,
            req.parent_id,
            req.content,
            media_url,
            media_type,
            get_vietnam_time()
        ))

        # Đếm bình luận chung của bài viết
        cursor.execute("""
            SELECT COUNT(*)
            FROM comments
            WHERE post_id = ?
              AND (media_id IS NULL OR media_id = 0)
        """, (post_id,))

        real_count = cursor.fetchone()[0]

        # Cập nhật số lượng bình luận
        cursor.execute(
            "UPDATE posts SET comment_count = ? WHERE id = ?",
            (real_count, post_id)
        )

        # Gửi thông báo cho chủ bài viết
        _notify_post_owner(
            cursor,
            post_id,
            user_id,
            "POST_COMMENT",
            "Có người bình luận bài viết của bạn"
        )

        # Gửi thông báo khi trả lời bình luận
        if parent_owner is not None and parent_owner != user_id:
            cursor.execute("""
                INSERT INTO notifications (
                    user_id,
                    actor_id,
                    type,
                    message,
                    reference_id
                )
                VALUES (?, ?, ?, ?, ?)
            """, (
                parent_owner,
                user_id,
                "COMMENT_REPLY",
                "Có người trả lời bình luận của bạn",
                post_id
            ))

        conn.commit()
        committed = True

        # Chỉ xóa ảnh tạm sau khi commit thành công
        if source is not None:
            try:
                source.unlink(missing_ok=True)
            except OSError as e:
                print(f"Không thể xóa ảnh tạm: {e}")

        return {
            "status": "success",
            "message": "Đăng bình luận thành công",
            "comment_count": real_count
        }

    except Exception:
        if not committed:
            conn.rollback()

            if destination is not None:
                try:
                    destination.unlink(missing_ok=True)
                except OSError as e:
                    print(f"Không thể xóa ảnh đích: {e}")

        raise

    finally:
        conn.close()


# 9. API Thả Like / Dislike bình luận
@router.post("/comments/{comment_id}/react")
def react_comment(comment_id: int, req: ReactionRequest, user_id: int = Depends(get_current_user_id)):
    conn = get_db()
    cursor = conn.cursor()
    try:
        exists = cursor.execute(
            "SELECT 1 FROM comments WHERE id=? UNION ALL SELECT 1 FROM post_media_comments WHERE id=? LIMIT 1",
            (comment_id, comment_id),
        ).fetchone()
        if not exists:
            raise HTTPException(status_code=404, detail="Không tìm thấy bình luận")
        # 1. Thêm / Cập nhật / Xóa reaction của user trong bảng comment_reactions
        if req.reaction_type == "NONE":
            cursor.execute("DELETE FROM comment_reactions WHERE user_id = ? AND comment_id = ?", 
                           (user_id, comment_id))
        else:
            cursor.execute("""
                INSERT INTO comment_reactions (user_id, comment_id, reaction_type)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id, comment_id) DO UPDATE SET reaction_type = excluded.reaction_type
            """, (user_id, comment_id, req.reaction_type))

        # 2. Đếm số lượng LIKE và DISLIKE mới nhất của comment này
        cursor.execute("SELECT COUNT(*) FROM comment_reactions WHERE comment_id = ? AND reaction_type = 'LIKE'", (comment_id,))
        new_likes = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM comment_reactions WHERE comment_id = ? AND reaction_type = 'DISLIKE'", (comment_id,))
        new_dislikes = cursor.fetchone()[0]

        # 3. Phân biệt xem comment_id thuộc bảng comments hay post_media_comments để UPDATE
        cursor.execute("SELECT id FROM comments WHERE id = ?", (comment_id,))
        if cursor.fetchone():
            # Cập nhật vào bảng comments bài post chung
            cursor.execute("""
                UPDATE comments 
                SET like_count_com_post_chung = ?, dislike_count_com_post_chung = ? 
                WHERE id = ?
            """, (new_likes, new_dislikes, comment_id))
        else:
            # Cập nhật vào bảng post_media_comments của media
            cursor.execute("""
                UPDATE post_media_comments 
                SET like_count_com_media = ?, dislike_count_com_media = ? 
                WHERE id = ?
            """, (new_likes, new_dislikes, comment_id))

        conn.commit()

        return {
            "status": "success",
            "comment_id": comment_id,
            "my_reaction": req.reaction_type,
            "like_count": new_likes,
            "dislike_count": new_dislikes
        }
    finally:
        conn.close()
# --- 10. API Lấy danh sách bình luận RIÊNG cho từng Media ---
@router.get("/media/{media_id}/comments")
def get_media_comments(media_id: int, current_user_id: int = Depends(get_current_user_id)):
    conn = get_db()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT c.id, c.parent_id, c.content, c.media_url, c.media_type, c.created_at, 
                   u.id as user_id, u.full_name, u.username, u.avatar_url
            FROM comments c
            JOIN users u ON c.user_id = u.id
            WHERE c.media_id = ?
            ORDER BY c.created_at ASC
        """, (media_id,))
        rows = cursor.fetchall()

        all_cmts = {}
        root_cmts = []

        for r in rows:
            c_id, p_id, content, m_url, m_type, created_at, u_id, full_name, username, avatar_url = r
            
            # Lấy thống kê Like / Dislike / Reaction của user hiện tại
            cursor.execute("SELECT COUNT(*) FROM comment_reactions WHERE comment_id = ? AND reaction_type = 'LIKE'", (c_id,))
            likes = cursor.fetchone()[0]
            cursor.execute("SELECT COUNT(*) FROM comment_reactions WHERE comment_id = ? AND reaction_type = 'DISLIKE'", (c_id,))
            dislikes = cursor.fetchone()[0]
            cursor.execute("SELECT reaction_type FROM comment_reactions WHERE comment_id = ? AND user_id = ?", (c_id, current_user_id))
            my_react_row = cursor.fetchone()
            my_react = my_react_row[0] if my_react_row else "NONE"

            cmt_obj = {
                "comment_id": c_id,
                "parent_id": p_id,
                "content": content if content else "",
                "media_url": m_url,
                "media_type": m_type,
                "created_at": created_at,
                "author": {"user_id": u_id, "full_name": full_name, "username": username, "avatar_url": avatar_url},
                "like_count": likes,
                "dislike_count": dislikes,
                "my_reaction": my_react,
                "replies": []
            }
            all_cmts[c_id] = cmt_obj

        for c_id, cmt in all_cmts.items():
            p_id = cmt["parent_id"]
            if p_id and p_id in all_cmts:
                all_cmts[p_id]["replies"].append(cmt)
            else:
                root_cmts.append(cmt)

        return {"status": "success", "comments": root_cmts}
    finally:
        conn.close()


# --- 11. API Thêm bình luận RIÊNG cho từng Media ---
@router.post("/media/{media_id}/comments")
def add_media_comment(
    media_id: int,
    req: CommentCreateRequest,
    user_id: int = Depends(get_current_user_id)
):
    conn = get_db()
    cursor = conn.cursor()

    source = None
    destination = None
    committed = False

    try:
        # Lấy post_id từ bảng post_media
        cursor.execute(
            "SELECT post_id FROM post_media WHERE id = ?",
            (media_id,)
        )

        row = cursor.fetchone()

        if not row:
            raise HTTPException(
                status_code=404,
                detail="Không tìm thấy Media"
            )

        post_id = row[0]

        if not req.content and not req.media_url:
            raise HTTPException(
                status_code=400,
                detail="Bình luận phải có chữ hoặc ảnh đính kèm"
            )

        # Kiểm tra bình luận cha
        if req.parent_id is not None:
            parent = cursor.execute("""
                SELECT id
                FROM comments
                WHERE id = ?
                  AND post_id = ?
                  AND media_id = ?
            """, (
                req.parent_id,
                post_id,
                media_id
            )).fetchone()

            if parent is None:
                raise HTTPException(
                    status_code=404,
                    detail="Không tìm thấy bình luận cha của media"
                )

        # Chuẩn bị ảnh bình luận riêng
        media_url, source, destination = prepare_comment_media(
            media_url=req.media_url,
            user_id=user_id,
            post_id=post_id,
            media_id=media_id
        )

        media_type = "IMAGE" if media_url else None

        cursor.execute("""
            INSERT INTO comments (
                post_id,
                media_id,
                user_id,
                parent_id,
                content,
                media_url,
                media_type,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            post_id,
            media_id,
            user_id,
            req.parent_id,
            req.content,
            media_url,
            media_type,
            get_vietnam_time()
        ))

        # Đếm bình luận riêng của media
        cursor.execute(
            "SELECT COUNT(*) FROM comments WHERE media_id = ?",
            (media_id,)
        )

        new_media_cmt_count = cursor.fetchone()[0]

        # Cập nhật số lượng bình luận của media
        cursor.execute(
            "UPDATE post_media SET comment_count = ? WHERE id = ?",
            (new_media_cmt_count, media_id)
        )

        conn.commit()
        committed = True

        # Xóa ảnh tạm sau khi commit thành công
        if source is not None:
            try:
                source.unlink(missing_ok=True)
            except OSError as e:
                print(f"Không thể xóa ảnh tạm: {e}")

        return {
            "status": "success",
            "message": "Đăng bình luận media thành công",
            "comment_count": new_media_cmt_count
        }

    except Exception:
        if not committed:
            conn.rollback()

            if destination is not None:
                try:
                    destination.unlink(missing_ok=True)
                except OSError as e:
                    print(f"Không thể xóa ảnh đích: {e}")

        raise

    finally:
        conn.close()

     
# --12. API Xóa bình luận--        
@router.delete("/comments/{comment_id}")
def delete_comment(comment_id: int, user_id: int = Depends(get_current_user_id)):
    conn = get_db()
    cursor = conn.cursor()
    try:
        # 1. Kiểm tra xem comment_id nằm trong bảng `comments` (Bài post Header hoặc Media)
        cursor.execute("SELECT post_id, media_id, user_id FROM comments WHERE id = ?", (comment_id,))
        row_post = cursor.fetchone()

        if row_post:
            post_id, media_id, owner_id = row_post
            if owner_id != user_id:
                raise HTTPException(status_code=403, detail="Bạn không có quyền xóa bình luận này")
            # Xóa comment chính + comment phản hồi (replies)
            cursor.execute("DELETE FROM comments WHERE id = ? OR parent_id = ?", (comment_id, comment_id))
            
            # Nếu là comment media (media_id > 0)
            if media_id and media_id > 0:
                cursor.execute("SELECT COUNT(*) FROM comments WHERE media_id = ?", (media_id,))
                new_count = cursor.fetchone()[0]
                cursor.execute("UPDATE post_media SET comment_count = ? WHERE id = ?", (new_count, media_id))
                
                conn.commit()
                return {
                    "status": "success", 
                    "message": "Đã xóa bình luận media", 
                    "comment_count": new_count,
                    "target": "MEDIA",
                    "media_id": media_id,
                    "post_id": post_id
                }
            else:
                # Nếu là comment Header của bài post chung
                cursor.execute("SELECT COUNT(*) FROM comments WHERE post_id = ? AND (media_id IS NULL OR media_id = 0)", (post_id,))
                new_count = cursor.fetchone()[0]
                cursor.execute("UPDATE posts SET comment_count = ? WHERE id = ?", (new_count, post_id))

                conn.commit()
                return {
                    "status": "success", 
                    "message": "Đã xóa bình luận", 
                    "comment_count": new_count,
                    "target": "HEADER",
                    "post_id": post_id
                }

        # 2. Nếu không có trong `comments`, kiểm tra tiếp trong bảng `post_media_comments`
        cursor.execute("SELECT media_id FROM post_media_comments WHERE id = ?", (comment_id,))
        row_media = cursor.fetchone()

        if row_media:
            media_id = row_media[0]
            cursor.execute("DELETE FROM post_media_comments WHERE id = ? OR parent_id = ?", (comment_id, comment_id))
            
            cursor.execute("SELECT COUNT(*) FROM post_media_comments WHERE media_id = ?", (media_id,))
            new_count = cursor.fetchone()[0]
            cursor.execute("UPDATE post_media SET comment_count = ? WHERE id = ?", (new_count, media_id))
            
            conn.commit()
            return {
                "status": "success", 
                "message": "Đã xóa bình luận media", 
                "comment_count": new_count,
                "target": "MEDIA",
                "media_id": media_id
            }

        raise HTTPException(status_code=404, detail="Không tìm thấy bình luận")
    finally:
        conn.close()
#--13.API Chỉnh sửa nội dung bình luận--
@router.put("/comments/{comment_id}")
def edit_comment(comment_id: int, req: CommentEditRequest, user_id: int = Depends(get_current_user_id)):
    conn = get_db()
    cursor = conn.cursor()
    try:
        owner = cursor.execute("SELECT user_id FROM comments WHERE id=?", (comment_id,)).fetchone()
        if owner is None or owner[0] != user_id:
            raise HTTPException(status_code=403, detail="Bạn không có quyền sửa bình luận này")
        cursor.execute("UPDATE comments SET content = ? WHERE id = ?", (req.content, comment_id))
        
        # Nếu không có dòng nào được update (do id thuộc comment media), update tiếp bảng `post_media_comments`
        if cursor.rowcount == 0:
            cursor.execute("UPDATE post_media_comments SET content = ? WHERE id = ?", (req.content, comment_id))

        conn.commit()
        return {"status": "success", "message": "Đã cập nhật bình luận"}
    finally:
        conn.close()
# --- API Lấy chi tiết bài viết ---

@router.get("/{post_id}")
def get_post_detail_endpoint(
    post_id: int,
    current_user_id: int = Depends(get_current_user_id)
):
    conn = get_db()
    cursor = conn.cursor()

    try:

        # 1. Kiểm tra bài viết có tồn tại không
        _post_owner(cursor, post_id)

        # 2. Kiểm tra quyền xem bài viết
        if not _can_view_post(
            cursor,
            post_id,
            current_user_id
        ):
            raise HTTPException(
                status_code=403,
                detail="Bạn không có quyền xem bài viết này"
            )

        # 3. Lấy đầy đủ dữ liệu bài viết
        post_data = _build_post_data(
            cursor,
            post_id,
            current_user_id
        )

        if post_data is None:
            raise HTTPException(
                status_code=404,
                detail="Bài viết không tồn tại"
            )

        # 4. Nếu là bài chia sẻ
        if post_data["post_type"] == "SHARED":

            # Tìm bài gốc và kiểm tra quyền xem
            original_post_id = _resolve_original_post_id(
                cursor,
                post_id,
                current_user_id
            )

            # Lấy đầy đủ dữ liệu bài gốc
            original_post = _build_post_data(
                cursor,
                original_post_id,
                current_user_id
            )

            if original_post is None:
                raise HTTPException(
                    status_code=404,
                    detail="Không tìm thấy bài viết gốc"
                )

            post_data["original_post"] = original_post

        # 5. Trả dữ liệu về Frontend
        return {
            "status": "success",
            "post": post_data
        }

    except HTTPException:
        raise

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Lỗi lấy chi tiết bài viết: {str(e)}"
        )

    finally:
        conn.close()

# API Lấy danh sách bạn bè đã kết bạn (status = 'ACCEPTED')
@router.get("/users/{user_id}/friends")
def get_user_friends(user_id: int, current_user_id: int = Depends(get_current_user_id)):
    conn = get_db()
    cursor = conn.cursor()
    try:
        cursor.execute("""
            SELECT u.id, u.full_name, u.username, u.avatar_url
            FROM users u
            WHERE u.id IN (
                SELECT friend_id FROM friendships WHERE user_id = ? AND status = 'ACCEPTED'
                UNION
                SELECT user_id FROM friendships WHERE friend_id = ? AND status = 'ACCEPTED'
            )
        """, (user_id, user_id))
        
        rows = cursor.fetchall()
        friends = [{"user_id": r[0], "full_name": r[1], "username": r[2], "avatar_url": r[3]} for r in rows]
        return {"status": "success", "friends": friends}
    finally:
        conn.close()
# Thêm endpoint này vào file router chứa các API /api/posts
@router.get("/users/{user_id}")
def get_user_profile(user_id: int, current_user_id: int = Depends(get_current_user_id)):
    conn = get_db()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT id, full_name, avatar_url, username FROM users WHERE id = ?", (user_id,))
        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="User không tìm thấy")
        return {
            "user_id": row[0],
            "full_name": row[1],
            "username": row[3],
            "avatar_url": row[2]
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Không thể tải hồ sơ người dùng")
    finally:
        conn.close()
#Thuật toán học bài viết theo sơở thích của người dùng (Dựa vào số lượt like, comment, share, thời gian đăng bài) sẽ được triển khai trong các phiên bản sau.
#Sự khác biệt giữa Quyền xem (privacy) và thuật toàn phân phối (Feed Algorithm) sẽ được triển khai trong các phiên bản sau.
# Khi share bài viết cho bạn bè cần kiểm tra người đó có phải bạn bè hay không

