
import argparse
import os
import shutil
import sqlite3

from contextlib import closing
from datetime import datetime
from pathlib import Path

from seed_data import BASE_DIR, upload_root, validate_media


# ID của 6 bài viết mẫu
SEED_POST_IDS = (1, 2, 3, 4, 5, 6)

# Kiểm tra để tránh giữ nhầm bài viết
SEED_POSTS = {
    1: (4, "REGULAR", "Hôm nay nhóm tụi mình đã làm được rất nhiều bánh luôn"),
    2: (3, "REGULAR", "Bánh cuốn chỗ này ngon ghê, ăn xong giờ còn thèm"),
    3: (1, "REGULAR", "tui cỡ này, bạn cỡ nào"),
    4: (1, "RECIPE", "Nồi thịt kho tiêu ngon nhất mình từng ăn, không cần nước dừa mà vẫn đậm đà tốn cơm."),
    5: (2, "RECIPE", "Thịt Ba Chỉ Chiên Nước Mắm - Cách Làm Thịt Chiên Vàng Mềm Ngon Không Bị Khô Cứng"),
    6: (3, "RECIPE", "Trứng chiên kiểu này siêu ngon!")
}


def main():
    os.chdir(BASE_DIR)

    parser = argparse.ArgumentParser(
        description="Chỉ dọn bài viết mạng xã hội ngoài seed"
    )

    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")

    args = parser.parse_args()

    db = Path(
        os.getenv("DATABASE_PATH", "database.db")
    ).expanduser().resolve()

    root = upload_root()

    if db != BASE_DIR / "database.db":
        raise RuntimeError("Chỉ hỗ trợ database.db cục bộ")

    if root != BASE_DIR / "uploads":
        raise RuntimeError("Chỉ hỗ trợ uploads cục bộ")

    if not db.is_file():
        raise FileNotFoundError(db)

    # Kiểm tra media mẫu còn đầy đủ
    validate_media()

    posts_root = root / "posts"

    if posts_root.is_symlink():
        raise RuntimeError("Phát hiện symlink trong posts")

    with closing(sqlite3.connect(db)) as conn:

        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")

        if conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise RuntimeError("Không bật được foreign_keys")

        # Khóa ghi trong lúc kiểm tra và dọn dữ liệu
        conn.execute("BEGIN IMMEDIATE")

        # Kiểm tra 6 bài seed thực sự tồn tại
        for post_id, expected in SEED_POSTS.items():

            row = conn.execute("""
                SELECT user_id, post_type, caption,
                       original_post_id
                FROM posts
                WHERE id = ?
            """, (post_id,)).fetchone()

            if (
                row is None
                or tuple(row)[:3] != expected
                or row["original_post_id"] is not None
            ):
                raise RuntimeError(
                    f"Bài seed {post_id} không khớp. "
                    "Dừng để tránh xóa nhầm."
                )

        # Tìm bài viết ngoài seed
        rows = conn.execute("""
            SELECT id, user_id, post_type, caption
            FROM posts
            WHERE id NOT IN (1, 2, 3, 4, 5, 6)
            ORDER BY id
        """).fetchall()

        delete_ids = [row["id"] for row in rows]

        directories = []

        print("\n===== BÀI VIẾT SẼ XÓA =====")

        for row in rows:

            print(
                f'ID={row["id"]} | '
                f'{row["post_type"]} | '
                f'{row["caption"]}'
            )

            directory = posts_root / str(row["id"])

            if directory.is_symlink():
                raise RuntimeError(
                    f"Symlink không hợp lệ: {directory}"
                )

            if directory.exists():

                if not directory.is_dir():
                    raise RuntimeError(
                        f"Không phải thư mục: {directory}"
                    )

                if any(
                    p.is_symlink()
                    for p in directory.rglob("*")
                ):
                    raise RuntimeError(
                        f"Phát hiện symlink: {directory}"
                    )

                directories.append(directory)

        print("\n===== THƯ MỤC SẼ CHUYỂN =====")

        for directory in directories:
            print(directory.relative_to(root))

        print(f"\nTổng bài viết sẽ xóa: {len(delete_ids)}")
        print("Giữ nguyên 6 bài seed.")
        print("Không reset database.")
        print("Không xóa tài khoản hoặc catalog.")
        print("Không xóa avatars.")

        if not delete_ids:
            print("Không có bài viết ngoài seed.")
            conn.rollback()
            return

        if not args.apply:
            conn.rollback()
            print("\nDRY RUN: chưa thay đổi dữ liệu.")
            return

        confirm = input(
            "\nĐã dừng backend? "
            "Gõ CLEAN-POSTS để xác nhận: "
        )

        if confirm != "CLEAN-POSTS":
            conn.rollback()
            print("Đã hủy.")
            return

        # Tạo backup ngoài thư mục backend
        backup = BASE_DIR.parent / (
            "social_posts_backup_"
            + datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        )

        backup.mkdir()

        # Backup toàn bộ database trước khi xóa
        with closing(sqlite3.connect(db)) as src:
            with closing(
                sqlite3.connect(backup / "database.db")
            ) as dst:
                src.backup(dst)
                dst.commit()

        moved = []

        try:
            # Xóa thông báo liên quan đến bài bị xóa
            conn.executemany("""
                DELETE FROM notifications
                WHERE reference_id = ?
                  AND type IN (
                      'POST_LIKE',
                      'POST_SHARE',
                      'POST_COMMENT',
                      'COMMENT_REPLY'
                  )
            """, [(post_id,) for post_id in delete_ids])

            # Xóa bài viết ngoài seed
            # Các bảng phụ thuộc được xử lý bằng CASCADE
            conn.execute("""
                DELETE FROM posts
                WHERE id NOT IN (1, 2, 3, 4, 5, 6)
            """)

            # Cập nhật lại số lượt chia sẻ trên bài seed
            # Giữ các lượt chia sẻ qua tin nhắn còn tồn tại
            conn.execute("""
                UPDATE posts
                SET share_count = (
                    SELECT COUNT(*)
                    FROM posts AS shared
                    WHERE shared.original_post_id = posts.id
                ) + (
                    SELECT COUNT(*)
                    FROM messages
                    WHERE shared_post_id = posts.id
                )
                WHERE id IN (1, 2, 3, 4, 5, 6)
            """)

            # Kiểm tra còn đúng 6 bài mẫu
            remaining = {
                row[0]
                for row in conn.execute("SELECT id FROM posts")
            }

            if remaining != set(SEED_POST_IDS):
                raise RuntimeError(
                    "Danh sách bài viết còn lại không hợp lệ"
                )

            # Kiểm tra khóa ngoại
            violations = conn.execute(
                "PRAGMA foreign_key_check"
            ).fetchall()

            if violations:
                raise RuntimeError("Phát hiện lỗi khóa ngoại")

            # Chuyển media bài bị xóa sang backup
            for directory in directories:

                target = backup / "posts" / directory.name
                target.parent.mkdir(
                    parents=True,
                    exist_ok=True
                )

                shutil.move(str(directory), str(target))
                moved.append((directory, target))

            conn.commit()

        except Exception:

            conn.rollback()

            # Khôi phục media nếu thao tác thất bại
            for directory, target in reversed(moved):
                shutil.move(str(target), str(directory))

            raise

        print("\n===== HOÀN TẤT =====")
        print(f"Đã xóa {len(delete_ids)} bài viết.")
        print("Còn lại 6 bài viết seed.")
        print("Backup:", backup)


if __name__ == "__main__":
    main()
