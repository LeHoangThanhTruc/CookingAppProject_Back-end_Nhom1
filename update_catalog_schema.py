from contextlib import closing
from datetime import datetime
from pathlib import Path
import sqlite3

from dotenv import load_dotenv
from database import get_db, init_db

load_dotenv()


def update_catalog_schema():

    with closing(get_db()) as conn:

        conn.execute("BEGIN IMMEDIATE")

        tables = conn.execute("""
            SELECT name
            FROM sqlite_master
            WHERE type = 'table'
              AND name LIKE 'catalog_%'
        """).fetchall()

        # Kiem tra tat ca cac bang Catalog deu trong
        for table in tables:
            name = table["name"]
            safe_name = name.replace('"', '""')

            count = conn.execute(
                f'SELECT COUNT(*) FROM "{safe_name}"'
            ).fetchone()[0]

            print(f"{name}: {count} ban ghi")

            if count > 0:
                conn.rollback()
                print("DUNG: Catalog da co du lieu.")
                return

        # Sao luu Database truoc khi cap nhat
        timestamp = datetime.now().strftime(
            "%Y%m%d_%H%M%S_%f"
        )

        db_path = Path(
            conn.execute("PRAGMA database_list").fetchone()[2]
        )

        backup_path = db_path.with_name(
            f"database_backup_catalog_{timestamp}.db"
        )

        with closing(get_db()) as source:
            with closing(sqlite3.connect(backup_path)) as backup:
                source.backup(backup)

        print(f"Da sao luu: {backup_path}")

        # Chi xoa bang catalog_recipes khi Catalog con trong
        conn.execute("DROP TABLE IF EXISTS catalog_recipes")

        conn.commit()

    # Khoi tao lai bang theo database.py da cap nhat
    init_db()

    print("Cap nhat Catalog thanh cong!")


if __name__ == "__main__":
    update_catalog_schema()