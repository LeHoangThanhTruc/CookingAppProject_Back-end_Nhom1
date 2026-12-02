"""Reset toàn bộ DB demo; chuyển media ngoài seed trong posts sang backup.
Dừng backend trước khi chạy. Không dùng trên production.
"""
import argparse
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime
from pathlib import Path
from seed_data import BASE_DIR, SEED_FILES, upload_root, validate_media, seed_database


def main():
    os.chdir(BASE_DIR)
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true')
    mode.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    db = Path(os.getenv('DATABASE_PATH', 'database.db')).expanduser().resolve()
    root = upload_root()
    if db != BASE_DIR / 'database.db' or root != BASE_DIR / 'uploads':
        raise RuntimeError('Chỉ hỗ trợ database.db và uploads cục bộ mặc định.')
    if not db.is_file():
        raise FileNotFoundError(db)
    validate_media()
    posts = root / 'posts'
    keep = {(root / name).resolve() for name in SEED_FILES}
    if posts.is_symlink() or any(p.is_symlink() for p in posts.rglob('*')):
        raise RuntimeError('Phát hiện symlink trong posts; dừng để kiểm tra.')
    files = [p for p in posts.rglob('*') if p.is_file() and p.resolve() not in keep]
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as conn:
        print('Users hiện tại:', conn.execute('SELECT COUNT(*) FROM users').fetchone()[0])
        print('Posts hiện tại:', conn.execute('SELECT COUNT(*) FROM posts').fetchone()[0])
    print('Reset toàn bộ DB về 4 tài khoản, 6 bài mẫu; mất mọi thay đổi ngoài seed.')
    for p in files:
        print('MOVE:', p.relative_to(root))
    print(f'{len(files)} files, {sum(p.stat().st_size for p in files)/1024**2:.2f} MiB')
    print('Không đụng avatars hoặc thư mục ngoài posts.')
    if not args.apply:
        print('DRY RUN: chưa thay đổi dữ liệu.')
        return
    if input('Đã dừng backend? Gõ RESET-DEMO để xác nhận: ') != 'RESET-DEMO':
        return
    backup = BASE_DIR.parent / ('cooking_backup_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
    backup.mkdir()
    # SQLite backup API lưu cả dữ liệu đã commit trong WAL.
    with closing(sqlite3.connect(db)) as src:
        with closing(sqlite3.connect(backup / 'database.db')) as dst:
            src.backup(dst)
            dst.commit()
    shutil.copytree(root, backup / 'uploads')
    # Tạo DB mới bên cạnh DB hiện tại, chỉ thay thế sau khi seed thành công.
    fd, temp = tempfile.mkstemp(prefix='seed_', suffix='.db', dir=BASE_DIR)
    os.close(fd)
    temp = Path(temp)
    old_env = os.environ.get('DATABASE_PATH')
    moved = []
    replaced = False
    try:
        os.environ['DATABASE_PATH'] = str(temp)
        seed_database()
        # Không thay DB nếu còn WAL/SHM/journal (cần đóng mọi kết nối).
        if any(Path(str(db)+suffix).exists() for suffix in ('-wal','-shm','-journal')):
            raise RuntimeError('Còn file SQLite journal/WAL; đóng backend và DB viewer rồi thử lại.')
        for p in files:
            target = backup / 'removed_posts' / p.relative_to(posts)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(target))
            moved.append((p,target))
        os.replace(temp, db)
        replaced = True
    except Exception:
        if not replaced:
            for p,target in reversed(moved):
                shutil.move(str(target), str(p))
        raise
    finally:
        temp.unlink(missing_ok=True)
        if old_env is None:
            os.environ.pop('DATABASE_PATH', None)
        else:
            os.environ['DATABASE_PATH'] = old_env
    print('Hoàn tất. Backup:', backup)


if __name__ == '__main__':
    main()
