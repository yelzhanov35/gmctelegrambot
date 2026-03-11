import os
import psycopg2
from psycopg2.extras import RealDictCursor
from dotenv import load_dotenv

load_dotenv()

def get_conn():
    return psycopg2.connect(
        host=os.getenv("PGHOST"),
        port=int(os.getenv("PGPORT", "5432")),
        dbname=os.getenv("PGDATABASE"),
        user=os.getenv("PGUSER"),
        password=os.getenv("PGPASSWORD"),
        sslmode="require",
    )

def ensure_schema():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
            create table if not exists expenses (
                id serial primary key,
                chat_id bigint,
                message_id bigint,
                file_id text,
                created_at_utc text,
                year int,
                month int,
                day int,
                amount double precision,
                currency text,
                category text,
                description text,
                image_hash text
            );
            """)
            cur.execute("create unique index if not exists idx_expenses_chat_msg on expenses(chat_id, message_id);")
            cur.execute("create index if not exists idx_expenses_chat_hash on expenses(chat_id, image_hash);")
        conn.commit()

def insert_expense(row: dict):
    """
    row keys expected:
    chat_id, message_id, file_id, created_at_utc, year, month, day,
    amount, currency, category, description, image_hash
    """
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
            insert into expenses (
                chat_id, message_id, file_id, created_at_utc, year, month, day,
                amount, currency, category, description, image_hash
            ) values (
                %(chat_id)s, %(message_id)s, %(file_id)s, %(created_at_utc)s, %(year)s, %(month)s, %(day)s,
                %(amount)s, %(currency)s, %(category)s, %(description)s, %(image_hash)s
            )
            on conflict (chat_id, message_id) do update set
                file_id=excluded.file_id,
                created_at_utc=excluded.created_at_utc,
                year=excluded.year,
                month=excluded.month,
                day=excluded.day,
                amount=excluded.amount,
                currency=excluded.currency,
                category=excluded.category,
                description=excluded.description,
                image_hash=excluded.image_hash
            """, row)
        conn.commit()

def fetch_last(chat_id: int, limit: int = 10):
    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                select * from expenses
                where chat_id=%s
                order by id desc
                limit %s
            """, (chat_id, limit))
            return cur.fetchall()
