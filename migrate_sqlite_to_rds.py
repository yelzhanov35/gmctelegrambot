import os
import sqlite3
import getpass
import psycopg2
from psycopg2.extras import execute_batch
from dotenv import load_dotenv

load_dotenv()

SQLITE_PATH = "/home/ec2-user/gmctelegrambot/expenses.db"

def get_pg_config():
    host = os.getenv("PGHOST")
    port = int(os.getenv("PGPORT", "5432"))
    dbname = os.getenv("PGDATABASE")
    user = os.getenv("PGUSER")
    password = os.getenv("PGPASSWORD")

    # If password is not provided, prompt securely (like psql)
    if not password:
        password = getpass.getpass(f"Password for user {user}: ")

    return dict(
        host=host,
        port=port,
        dbname=dbname,
        user=user,
        password=password,
        sslmode="require",
    )

def table_exists(cur, name: str) -> bool:
    cur.execute("select to_regclass(%s);", (name,))
    return cur.fetchone()[0] is not None

def sqlite_table_exists(cur, name: str) -> bool:
    cur.execute("select 1 from sqlite_master where type='table' and name=?;", (name,))
    return cur.fetchone() is not None

def sqlite_cols(cur, table: str):
    cur.execute(f"pragma table_info({table});")
    return [r[1] for r in cur.fetchall()]  # column name

def main():
    # SQLite
    sq = sqlite3.connect(SQLITE_PATH)
    sq.row_factory = sqlite3.Row
    s_cur = sq.cursor()

    # Postgres
    PG = get_pg_config()
    pg = psycopg2.connect(**PG)
    pg.autocommit = False
    p_cur = pg.cursor()

    # Create tables (base schema)
    if not table_exists(p_cur, "public.expenses"):
        p_cur.execute("""
        create table expenses (
            id integer primary key,
            chat_id bigint,
            message_id bigint,
            file_id text,
            created_at_utc text,
            year integer,
            month integer,
            day integer,
            amount double precision,
            currency text,
            category text,
            description text,
            image_hash text
        );
        """)

    if not table_exists(p_cur, "public.items"):
        p_cur.execute("""
        create table items (
            id integer primary key,
            expense_id integer,
            category text,
            amount double precision
        );
        """)

    # Expenses
    exp_cols = sqlite_cols(s_cur, "expenses")
    s_cur.execute(f"select {', '.join(exp_cols)} from expenses;")
    exp_rows = s_cur.fetchall()

    exp_placeholders = ", ".join(["%s"] * len(exp_cols))
    exp_cols_sql = ", ".join(exp_cols)
    exp_updates = ", ".join([f"{c}=excluded.{c}" for c in exp_cols if c != "id"]) or "id=excluded.id"
    exp_sql = f"""
        insert into expenses ({exp_cols_sql})
        values ({exp_placeholders})
        on conflict (id) do update set {exp_updates};
    """

    execute_batch(
        p_cur,
        exp_sql,
        [tuple(r[c] for c in exp_cols) for r in exp_rows],
        page_size=500
    )
    print(f"✅ expenses migrated: {len(exp_rows)} rows")

    # Items (optional)
    if sqlite_table_exists(s_cur, "items"):
        item_cols = sqlite_cols(s_cur, "items")
        s_cur.execute(f"select {', '.join(item_cols)} from items;")
        item_rows = s_cur.fetchall()

        item_placeholders = ", ".join(["%s"] * len(item_cols))
        item_cols_sql = ", ".join(item_cols)
        item_updates = ", ".join([f"{c}=excluded.{c}" for c in item_cols if c != "id"]) or "id=excluded.id"
        item_sql = f"""
            insert into items ({item_cols_sql})
            values ({item_placeholders})
            on conflict (id) do update set {item_updates};
        """

        execute_batch(
            p_cur,
            item_sql,
            [tuple(r[c] for c in item_cols) for r in item_rows],
            page_size=500
        )
        print(f"✅ items migrated: {len(item_rows)} rows")
    else:
        print("ℹ️ items table not found in SQLite, skipped.")

    pg.commit()
    p_cur.close()
    pg.close()
    sq.close()
    print("🎉 Done.")

if __name__ == "__main__":
    main()
