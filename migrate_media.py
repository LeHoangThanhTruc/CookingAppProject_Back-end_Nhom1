
"""Run from backend with server stopped. Default: preview; --apply: copy and update."""
import argparse
import hashlib
import os
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit, unquote
from urllib.request import urlopen, Request
from dotenv import load_dotenv

R2 = 'pub-52fbec2f048b4573862992791c0b7a23.r2.dev'
BASE = Path(__file__).resolve().parent
os.chdir(BASE)
load_dotenv(BASE / '.env')
ROOT = Path(os.getenv('UPLOAD_DIR', 'uploads')).expanduser().resolve()
DB = Path(os.getenv('DATABASE_PATH', 'database.db')).expanduser().resolve()

QUERIES = [
    ('post_media', 'id', 'media_url',
     "SELECT id, post_id, media_url, 'media' FROM post_media"),

    ('recipes', 'post_id', 'cover_image_url',
     "SELECT post_id, post_id, cover_image_url, 'cover' FROM recipes"),

    ('recipe_steps', 'id', 'media_url',
     "SELECT id, post_id, media_url, 'steps' FROM recipe_steps"),

    ('comments', 'id', 'media_url',
     "SELECT id, post_id, media_url, CASE WHEN COALESCE(media_id,0)=0 THEN 'comments' ELSE 'media_comments/' || media_id END FROM comments"),

    ('post_media_comments', 'id', 'media_url',
     "SELECT c.id, p.post_id, c.media_url, 'media_comments/' || c.media_id FROM post_media_comments c JOIN post_media p ON p.id=c.media_id"),
]


def plan(conn):
    for table, key, col, query in QUERIES:
        for rid, pid, old, folder in conn.execute(query):
            if not old:
                continue

            u = urlsplit(old)
            path = unquote(u.path)
            name = Path(path).name

            if not name or name in ('.', '..') or '\\' in name:
                raise ValueError(old)

            if u.hostname == R2 and u.scheme == 'https':
                source = old

            elif path.startswith('/uploads/posts/') or path.startswith('/uploads/recipes/'):
                source = (ROOT / path.removeprefix('/uploads/')).resolve()

                if not source.is_relative_to(ROOT):
                    raise ValueError(old)

            else:
                print('SKIP external:', old)
                continue

            dest = ROOT / 'posts' / str(pid) / folder / name

            if isinstance(source, Path) and source == dest.resolve():
                if not source.is_file():
                    raise FileNotFoundError(source)
                continue

            yield table, key, col, rid, old, source, dest


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--apply', action='store_true')
    args = p.parse_args()

    if not DB.is_file():
        raise FileNotFoundError(DB)

    print('Database:', DB, '\nUploads:', ROOT)

    conn = sqlite3.connect(DB)

    try:
        rows = list(plan(conn))

        for _, _, _, _, old, _, dest in rows:
            print(old, '->', dest)

        print('Rows to update:', len(rows))

        if not args.apply or not rows:
            return

        backup = DB.with_name(
            DB.name + '.backup-' +
            datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        )

        with sqlite3.connect(backup) as out:
            conn.backup(out)

        print('Backup:', backup)

        for table, key, col, rid, old, source, dest in rows:
            dest = dest.resolve()

            if not dest.is_relative_to(ROOT):
                raise ValueError(dest)

            dest.parent.mkdir(parents=True, exist_ok=True)

            temp = dest.with_name(dest.name + '.migration-part')

            print(f"\nProcessing: {source}", flush=True)
            print(f"Destination: {dest}", flush=True)

            try:
                if isinstance(source, Path):
                    input_stream = source.open('rb')
                else:
                    request = Request(
                        source,
                        headers={
                            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                            "Accept": "*/*"
                        }
                    )

                    input_stream = urlopen(request, timeout=120)

                with input_stream as inp, temp.open('wb') as out:
                    shutil.copyfileobj(inp, out)

                if not temp.stat().st_size:
                    raise ValueError('Empty file: ' + str(source))

                if dest.exists():
                    def digest(p):
                        with p.open('rb') as f:
                            return (
                                hashlib.file_digest(f, 'sha256').digest()
                                if hasattr(hashlib, 'file_digest')
                                else hash_stream(f)
                            )

                    if digest(dest) != digest(temp):
                        raise FileExistsError(dest)

                else:
                    temp.replace(dest)

            finally:
                temp.unlink(missing_ok=True)

            new = '/uploads/' + dest.relative_to(ROOT).as_posix()

            cur = conn.execute(
                f'UPDATE {table} SET {col}=? WHERE {key}=? AND {col}=?',
                (new, rid, old)
            )

            if cur.rowcount != 1:
                raise RuntimeError('Row changed: ' + str(rid))

        conn.commit()
        print('Migration complete. Original files retained.')

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


def hash_stream(f):
    h = hashlib.sha256()

    for chunk in iter(lambda: f.read(1024 * 1024), b''):
        h.update(chunk)

    return h.digest()


if __name__ == '__main__':
    main()
