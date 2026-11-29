"""
Inspect tables, schemas, and row counts in MIE SQLite metadata DB.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from config import get_settings


def main() -> None:
    project_root = Path(__file__).resolve().parent.parent
    settings = get_settings()
    db_path = settings.meta_db if settings.meta_db.exists() else (project_root / "data" / "meta.db")
    if not db_path.exists():
        print(f"Metadata DB does not exist at {db_path}")
        return

    with sqlite3.connect(db_path) as conn:
        c = conn.cursor()
        raw_tables = c.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
        tables = [t[0] for t in raw_tables]
        print("Tables in meta.db:", tables)
        for t in tables:
            if not t.replace("_", "").isalnum():
                continue
            q_table = f'"{t}"'
            cnt = c.execute(f"SELECT COUNT(*) FROM {q_table}").fetchone()[0]
            cols = [col[1] for col in c.execute(f"PRAGMA table_info({q_table})").fetchall()]
            print(f"\nTable: {t} ({cnt} rows)")
            print(f"  Columns: {cols}")
            if cnt > 0:
                sample = c.execute(f"SELECT * FROM {q_table} LIMIT 2").fetchall()
                print(f"  Sample row 0: {sample[0]}")


if __name__ == "__main__":
    main()
