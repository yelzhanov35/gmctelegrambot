# --- receipt_processor.py ---
import os
import re
import logging
import tempfile
import shutil
from pathlib import Path
from datetime import datetime, date, timezone
from typing import Optional, Tuple, List, Dict, Any

from dotenv import load_dotenv

import psycopg2
from psycopg2.extensions import connection as PGConnection

from zoneinfo import ZoneInfo

# Timezone we want to use for "business date"
PT = ZoneInfo("America/Los_Angeles")
UTC = timezone.utc

# Optional OCR deps
try:
    from PIL import Image  # type: ignore
except Exception:
    Image = None

try:
    import pytesseract  # type: ignore
except Exception:
    pytesseract = None


# =========================
# ENV + PATHS
# =========================

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(dotenv_path=BASE_DIR / ".env", override=False)

RECEIPTS_BASE_DIR = str(BASE_DIR / "receipts")
MAX_AGE_MONTHS = 24

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("receipt_processor")


def ensure_receipts_dir() -> None:
    os.makedirs(RECEIPTS_BASE_DIR, exist_ok=True)


# =========================
# POSTGRES CONNECTION
# =========================

def _pg_conn() -> PGConnection:
    """
    Supports:
      - DATABASE_URL (recommended)
      - PGHOST/PGPORT/PGDATABASE/PGUSER/PGPASSWORD
    """
    dsn = os.getenv("DATABASE_URL")
    if dsn:
        if "sslmode=" not in dsn:
            if "?" in dsn:
                dsn = dsn + "&sslmode=require"
            else:
                dsn = dsn + "?sslmode=require"
        return psycopg2.connect(dsn)

    host = os.getenv("PGHOST")
    dbname = os.getenv("PGDATABASE")
    user = os.getenv("PGUSER")
    password = os.getenv("PGPASSWORD")
    port = int(os.getenv("PGPORT", "5432"))

    if not all([host, dbname, user, password]):
        raise RuntimeError(
            "Postgres env not set. Provide DATABASE_URL or PGHOST/PGDATABASE/PGUSER/PGPASSWORD."
        )

    return psycopg2.connect(
        host=host,
        port=port,
        dbname=dbname,
        user=user,
        password=password,
        sslmode="require",
    )


# =========================
# DATABASE (PostgreSQL)
# =========================

def init_db() -> None:
    with _pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
            create table if not exists expenses (
                id serial primary key,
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

            cur.execute("create unique index if not exists idx_expenses_chat_msg on expenses(chat_id, message_id);")
            cur.execute("create index if not exists idx_expenses_chat_hash on expenses(chat_id, image_hash);")
            cur.execute("create index if not exists idx_expenses_chat_file on expenses(chat_id, file_id);")

            cur.execute("""
                SELECT column_default
                FROM information_schema.columns
                WHERE table_name='expenses' AND column_name='id';
            """)
            row = cur.fetchone()
            default = row[0] if row else None
            if not default:
                cur.execute("CREATE SEQUENCE IF NOT EXISTS expenses_id_seq;")
                cur.execute("ALTER TABLE expenses ALTER COLUMN id SET DEFAULT nextval('expenses_id_seq');")
                cur.execute("SELECT setval('expenses_id_seq', COALESCE((SELECT MAX(id) FROM expenses), 0) + 1, false);")

        conn.commit()


def insert_expense(
    chat_id: int,
    message_id: int,
    file_id: str,
    created_at_utc: datetime,  # should be UTC-aware
    amount: Optional[float],
    currency: Optional[str],
    category: Optional[str],
    description: Optional[str],
    image_hash: Optional[str],
    # store PT calendar date separately
    year: int,
    month: int,
    day: int,
) -> None:
    with _pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into expenses (
                    chat_id, message_id, file_id,
                    created_at_utc, year, month, day,
                    amount, currency, category, description, image_hash
                )
                values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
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
                """,
                (
                    chat_id,
                    message_id,
                    file_id,
                    created_at_utc.astimezone(UTC).isoformat(),
                    year,
                    month,
                    day,
                    amount,
                    currency,
                    category,
                    description,
                    image_hash,
                ),
            )
        conn.commit()


def delete_expenses_by_message(chat_id: int, message_id: int) -> int:
    with _pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "delete from expenses where chat_id=%s and message_id=%s",
                (chat_id, message_id),
            )
            deleted = cur.rowcount or 0
        conn.commit()
    return int(deleted)


def is_duplicate_file_id(chat_id: int, file_id: str) -> bool:
    with _pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select 1 from expenses where chat_id=%s and file_id=%s limit 1",
                (chat_id, file_id),
            )
            return cur.fetchone() is not None


def is_duplicate_image_hash(chat_id: int, image_hash: str) -> bool:
    if not image_hash:
        return False
    with _pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select 1 from expenses where chat_id=%s and image_hash=%s limit 1",
                (chat_id, image_hash),
            )
            return cur.fetchone() is not None


def get_month_summary(year: int, month: int, chat_id: Optional[int] = None):
    with _pg_conn() as conn:
        with conn.cursor() as cur:
            if chat_id is not None:
                cur.execute(
                    """
                    select category, sum(amount)
                    from expenses
                    where year=%s and month=%s and amount is not null and chat_id=%s
                    group by category
                    order by sum(amount) desc
                    """,
                    (year, month, chat_id),
                )
            else:
                cur.execute(
                    """
                    select category, sum(amount)
                    from expenses
                    where year=%s and month=%s and amount is not null
                    group by category
                    order by sum(amount) desc
                    """,
                    (year, month),
                )
            return cur.fetchall()


def get_year_category_summary(year: int, chat_id: int):
    with _pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select category, sum(amount)
                from expenses
                where chat_id=%s and year=%s and amount is not null
                group by category
                order by sum(amount) desc
                """,
                (chat_id, year),
            )
            return cur.fetchall()


def get_day_summary(year: int, month: int, day: int, chat_id: Optional[int] = None):
    with _pg_conn() as conn:
        with conn.cursor() as cur:
            if chat_id is not None:
                cur.execute(
                    """
                    select category, sum(amount)
                    from expenses
                    where year=%s and month=%s and day=%s and amount is not null and chat_id=%s
                    group by category
                    order by sum(amount) desc
                    """,
                    (year, month, day, chat_id),
                )
            else:
                cur.execute(
                    """
                    select category, sum(amount)
                    from expenses
                    where year=%s and month=%s and day=%s and amount is not null
                    group by category
                    order by sum(amount) desc
                    """,
                    (year, month, day),
                )
            return cur.fetchall()


def get_category_summary(
    chat_id: Optional[int] = None,
    year: Optional[int] = None,
    month: Optional[int] = None,
    day: Optional[int] = None,
):
    conditions = ["amount is not null"]
    params: List[Any] = []

    if chat_id is not None:
        conditions.append("chat_id=%s")
        params.append(chat_id)
    if year is not None:
        conditions.append("year=%s")
        params.append(year)
    if month is not None:
        conditions.append("month=%s")
        params.append(month)
    if day is not None:
        conditions.append("day=%s")
        params.append(day)

    where_clause = " and ".join(conditions)
    query = f"""
        select category, sum(amount)
        from expenses
        where {where_clause}
        group by category
        order by sum(amount) desc
    """

    with _pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(query, params)
            return cur.fetchall()


def get_db_stats(chat_id: int):
    with _pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select count(*), coalesce(sum(amount),0) from expenses where chat_id=%s",
                (chat_id,),
            )
            row = cur.fetchone()
            if not row:
                return 0, 0.0
            return int(row[0] or 0), float(row[1] or 0.0)


def update_last_expense(
    chat_id: int,
    category: Optional[str] = None,
    amount: Optional[float] = None,
    currency: Optional[str] = None,
    description: Optional[str] = None,
) -> bool:
    with _pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("select id from expenses where chat_id=%s order by id desc limit 1", (chat_id,))
            row = cur.fetchone()
            if not row:
                return False
            expense_id = row[0]

            fields = []
            params: List[Any] = []

            if category is not None:
                fields.append("category=%s"); params.append(category)
            if amount is not None:
                fields.append("amount=%s"); params.append(amount)
            if currency is not None:
                fields.append("currency=%s"); params.append(currency)
            if description is not None:
                fields.append("description=%s"); params.append(description)

            if not fields:
                return False

            params.append(expense_id)
            cur.execute(f"update expenses set {', '.join(fields)} where id=%s", params)
        conn.commit()
    return True


def update_last_expense_for_date(
    chat_id: int,
    year: int,
    month: int,
    day: int,
    category: Optional[str] = None,
    amount: Optional[float] = None,
    currency: Optional[str] = None,
    description: Optional[str] = None,
) -> bool:
    with _pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select id from expenses
                where chat_id=%s and year=%s and month=%s and day=%s
                order by id desc limit 1
                """,
                (chat_id, year, month, day),
            )
            row = cur.fetchone()
            if not row:
                return False
            expense_id = row[0]

            fields = []
            params: List[Any] = []

            if category is not None:
                fields.append("category=%s"); params.append(category)
            if amount is not None:
                fields.append("amount=%s"); params.append(amount)
            if currency is not None:
                fields.append("currency=%s"); params.append(currency)
            if description is not None:
                fields.append("description=%s"); params.append(description)

            if not fields:
                return False

            params.append(expense_id)
            cur.execute(f"update expenses set {', '.join(fields)} where id=%s", params)
        conn.commit()
    return True


def update_expense_by_message(
    chat_id: int,
    message_id: int,
    category: Optional[str] = None,
    amount: Optional[float] = None,
    currency: Optional[str] = None,
    description: Optional[str] = None,
) -> bool:
    with _pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select id from expenses where chat_id=%s and message_id=%s limit 1",
                (chat_id, message_id),
            )
            row = cur.fetchone()
            if not row:
                return False
            expense_id = row[0]

            fields = []
            params: List[Any] = []

            if category is not None:
                fields.append("category=%s"); params.append(category)
            if amount is not None:
                fields.append("amount=%s"); params.append(amount)
            if currency is not None:
                fields.append("currency=%s"); params.append(currency)
            if description is not None:
                fields.append("description=%s"); params.append(description)

            if not fields:
                return False

            params.append(expense_id)
            cur.execute(f"update expenses set {', '.join(fields)} where id=%s", params)
        conn.commit()
    return True


def get_available_days_for_month(year: int, month: int, chat_id: int) -> List[int]:
    with _pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select distinct day
                from expenses
                where chat_id=%s and year=%s and month=%s and amount is not null
                order by day
                """,
                (chat_id, year, month),
            )
            rows = cur.fetchall()
            return [int(r[0]) for r in rows]


def get_available_months_for_year(year: int, chat_id: int) -> List[int]:
    with _pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select distinct month
                from expenses
                where chat_id=%s and year=%s and amount is not null
                order by month
                """,
                (chat_id, year),
            )
            rows = cur.fetchall()
            return [int(r[0]) for r in rows]


def get_available_years(chat_id: int) -> List[int]:
    with _pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                select distinct year
                from expenses
                where chat_id=%s and amount is not null
                order by year
                """,
                (chat_id,),
            )
            rows = cur.fetchall()
            return [int(r[0]) for r in rows]


# =========================
# FILE HELPERS FOR /delate
# =========================

def find_receipt_files_by_message(chat_id: int, message_id: int) -> List[str]:
    hits: List[str] = []
    if not os.path.isdir(RECEIPTS_BASE_DIR):
        return hits

    suffix = f"_{chat_id}_{message_id}.jpg"
    for root, _, files in os.walk(RECEIPTS_BASE_DIR):
        for fn in files:
            if fn.endswith(suffix):
                hits.append(os.path.join(root, fn))
    return hits


# =========================
# OCR & PARSING
# =========================

def ocr_image(image_path: str) -> str:
    if Image is None or pytesseract is None:
        logger.warning("OCR deps missing (PIL/pytesseract). OCR disabled.")
        return ""

    try:
        img = Image.open(image_path)
    except Exception as e:
        logger.exception("Failed to open image for OCR: %s", e)
        return ""

    try:
        return pytesseract.image_to_string(img)
    except Exception as e:
        logger.warning("OCR failed (tesseract not installed or not in PATH): %s", e)
        return ""


def extract_amount(text: str) -> Tuple[Optional[float], Optional[str]]:
    if not text:
        return None, None

    lines = text.splitlines()
    number_pattern = r"\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{2})|\d+[.,]\d{2}|\d+"

    strong_keywords = [
        "total","amount due","amount","auth amt","authorization amount","balance",
        "folio balance","fuel total","fuel sale","credit card","amount:","auth amt:",
    ]
    discount_keywords = ["discount","rewards","redeemed","coupon"]
    weak_keywords = ["tax","fee","surcharge","tip","room tax"]

    candidates: List[Dict[str, Any]] = []

    for line in lines:
        lower_line = line.lower()
        if not re.search(r"\d", line):
            continue

        for m in re.finditer(number_pattern, line):
            raw = m.group(0)
            normalized = raw.replace(" ", "")

            fragment = line[max(0, m.start() - 2): m.end() + 2]
            is_negative = "-" in fragment or ("(" in line and ")" in line)

            if "." in normalized and "," in normalized:
                normalized = normalized.replace(",", "")
            elif "," in normalized and "." not in normalized:
                normalized = normalized.replace(",", ".")

            try:
                value = float(normalized)
            except ValueError:
                continue

            score = abs(value)

            for kw in strong_keywords:
                if kw in lower_line:
                    score += abs(value) * 3
                    break

            for kw in weak_keywords:
                if kw in lower_line:
                    score += abs(value) * 0.5

            for kw in discount_keywords:
                if kw in lower_line:
                    score -= abs(value) * 0.7
                    break

            if is_negative:
                score -= abs(value) * 2

            candidates.append({"value": value, "raw": raw, "line": line, "score": score})

    if not candidates:
        return None, None

    candidates.sort(key=lambda c: c["score"], reverse=True)
    best = candidates[0]
    best_val = abs(best["value"])
    best_raw = best["raw"]

    currency_symbols = {"$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY", "₸": "KZT"}
    currency = None
    currency_pattern = r"([€$£¥₸])\s*" + re.escape(best_raw)
    m_cur = re.search(currency_pattern, text)
    if m_cur:
        currency = currency_symbols.get(m_cur.group(1), m_cur.group(1))

    return best_val, currency


def detect_category_from_text(text: str) -> Optional[str]:
    t = (text or "").lower()
    if any(w in t for w in ["gallon","fuel","diesel","unleaded","pump","gas"]):
        return "fuel"
    if any(w in t for w in ["hotel","inn & suites","guest room","folio","room tax"]):
        return "hotel"
    if any(w in t for w in ["burger","pizza","slice house","restaurant","tip","subtotal"]):
        return "food"
    if any(w in t for w in ["coffee","latte","cappuccino","espresso","wonderbar"]):
        return "coffee"
    return None


def extract_date_from_text(text: str) -> Optional[datetime]:
    if not text:
        return None
    candidates = re.findall(r"\b\d{1,4}[-/]\d{1,2}[-/]\d{2,4}\b", text)
    if not candidates:
        return None

    formats = ["%m-%d-%Y","%m/%d/%Y","%Y-%m-%d","%Y/%m/%d","%d-%m-%Y","%d/%m/%Y"]
    for cand in candidates:
        for fmt in formats:
            try:
                dt = datetime.strptime(cand, fmt)
                if 2000 <= dt.year <= 2100:
                    return dt
            except ValueError:
                continue
    return None


def parse_caption_category_amount_and_date(
    caption: Optional[str],
) -> Tuple[Optional[str], Optional[float], Optional[str], Optional[datetime]]:
    if not caption:
        return None, None, None, None

    cat = None
    amount = None
    currency = "USD" if "$" in caption else None
    date_dt: Optional[datetime] = None

    date_candidates = re.findall(r"\b\d{1,4}[-/]\d{1,2}[-/]\d{2,4}\b", caption)
    if date_candidates:
        last = date_candidates[-1]
        formats = ["%m-%d-%Y","%m/%d/%Y","%Y-%m-%d","%Y/%m/%d","%d-%m-%Y","%d/%m/%Y"]
        for fmt in formats:
            try:
                dt = datetime.strptime(last, fmt)
                if 2000 <= dt.year <= 2100:
                    date_dt = dt
                    break
            except ValueError:
                continue

    m = re.search(r"(?P<cat>[A-Za-z_]+)\s*[:\-]?\s*\$?(?P<amount>\d+(?:[.,]\d{1,2})?)", caption)
    if m:
        cat = m.group("cat").strip().lower()
        raw_amount = m.group("amount").replace(",", ".")
        try:
            amount = float(raw_amount)
        except ValueError:
            amount = None

    return cat, amount, currency, date_dt


def extract_category_and_description(
    caption: Optional[str],
    ocr_text: str,
    override_category: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    category = override_category
    description = None

    if caption:
        if category is None:
            hashtag_match = re.search(r"#(\w+)", caption)
            if hashtag_match:
                category = hashtag_match.group(1).lower()
        description = caption.strip()

    if category is None and ocr_text:
        category = detect_category_from_text(ocr_text)

    if description is None:
        for line in (ocr_text or "").splitlines():
            line = line.strip()
            if line:
                description = line[:200]
                break

    return category, description


# =========================
# FILE STORAGE (receipts/)
# =========================

def safe_category_name(category: Optional[str]) -> str:
    if not category:
        return "uncategorized"
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", category.lower())
    return cleaned or "uncategorized"


def _months_between(a: date, b: date) -> int:
    return (a.year - b.year) * 12 + (a.month - b.month)


def cleanup_old_receipts_dirs(max_age_months: int = MAX_AGE_MONTHS) -> None:
    if not os.path.isdir(RECEIPTS_BASE_DIR):
        return
    now = datetime.utcnow().date()
    for name in os.listdir(RECEIPTS_BASE_DIR):
        year_dir = os.path.join(RECEIPTS_BASE_DIR, name)
        if not os.path.isdir(year_dir):
            continue
        if not (name.isdigit() and len(name) == 4):
            continue
        try:
            year = int(name)
        except ValueError:
            continue
        start_of_year = date(year=year, month=1, day=1)
        age_months = _months_between(now, start_of_year)
        if age_months > max_age_months:
            try:
                shutil.rmtree(year_dir, ignore_errors=True)
                logger.info("Deleted old receipts dir: %s (age %s months)", year_dir, age_months)
            except Exception as e:
                logger.exception("Failed to delete old receipts dir %s: %s", year_dir, e)


def save_receipt_file(
    temp_path: str,
    created_at_local_pt: datetime,  # PT-aware
    category: Optional[str],
    chat_id: int,
    message_id: int,
) -> str:
    ensure_receipts_dir()
    cleanup_old_receipts_dirs()

    year_str = str(created_at_local_pt.year)
    cat_dir_name = safe_category_name(category)

    target_dir = os.path.join(RECEIPTS_BASE_DIR, year_str, cat_dir_name)
    os.makedirs(target_dir, exist_ok=True)

    filename = f"{created_at_local_pt.strftime('%Y%m%d_%H%M%S')}_{chat_id}_{message_id}.jpg"
    dst_path = os.path.join(target_dir, filename)

    shutil.copy2(temp_path, dst_path)
    logger.info("Saved receipt file to %s", dst_path)
    return dst_path


# =========================
# MAIN CORE: process + save
# =========================

async def process_and_save_receipt(
    bot,
    chat_id: int,
    message_id: int,
    file_id: str,
    caption: str,
    message_date: datetime,
    image_bytes: bytes,
    image_hash: str,
) -> None:
    fd, temp_path = tempfile.mkstemp(suffix=".jpg")
    os.close(fd)

    try:
        with open(temp_path, "wb") as f:
            f.write(image_bytes)

        ocr_text = ocr_image(temp_path)

        cap_category, cap_amount, cap_currency, cap_date = parse_caption_category_amount_and_date(caption)

        amount = None
        currency = None

        if cap_amount is not None:
            amount = cap_amount
            currency = cap_currency or ("USD" if "$" in (caption or "") else None)
        else:
            ocr_amount, ocr_currency = extract_amount(ocr_text)
            amount = ocr_amount
            currency = ocr_currency

        category, description = extract_category_and_description(
            caption=caption,
            ocr_text=ocr_text,
            override_category=cap_category,
        )

        if cap_date is not None:
            expense_dt = cap_date
        else:
            ocr_date = extract_date_from_text(ocr_text)
            expense_dt = ocr_date if ocr_date is not None else message_date

        # ---- TIMEZONE FIX ----
        # expense_dt could be:
        # - naive (caption/ocr) -> treat as PT
        # - aware (telegram message_date) -> convert to PT
        if expense_dt.tzinfo is None:
            created_at_local_pt = expense_dt.replace(tzinfo=PT)
        else:
            created_at_local_pt = expense_dt.astimezone(PT)

        created_at_utc = created_at_local_pt.astimezone(UTC)

        # Use PT calendar date for grouping
        y, m, d = created_at_local_pt.year, created_at_local_pt.month, created_at_local_pt.day

        insert_expense(
            chat_id=chat_id,
            message_id=message_id,
            file_id=file_id,
            created_at_utc=created_at_utc,
            amount=amount,
            currency=currency,
            category=category,
            description=description,
            image_hash=image_hash,
            year=y,
            month=m,
            day=d,
        )

        local_path = None
        try:
            local_path = save_receipt_file(
                temp_path=temp_path,
                created_at_local_pt=created_at_local_pt,
                category=category,
                chat_id=chat_id,
                message_id=message_id,
            )
        except Exception as e:
            logger.exception("Failed to save receipt file to receipts/: %s", e)

        reply_lines = ["✅ Saved this receipt to DB."]

        if not ocr_text:
            reply_lines.append("🧠 OCR: OFF (tesseract missing) — saved using caption + metadata.")
        else:
            reply_lines.append("🧠 OCR: OK")

        if amount is not None:
            if currency:
                reply_lines.append(f"Amount: {amount:.2f} {currency}")
            else:
                reply_lines.append(f"Amount: {amount:.2f}")
        else:
            reply_lines.append("Amount: not detected (add caption like 'fuel 43.55 2025-12-01').")

        reply_lines.append(f"Category: {category or 'none'}")
        reply_lines.append(f"Date used (PT): {y}-{m:02d}-{d:02d}")

        if local_path:
            reply_lines.append(f"📁 Stored file: {local_path}")

        reply_lines.append("")
        reply_lines.append("To fix later, reply to THIS receipt message with:")
        reply_lines.append("/fix_last <category> <amount>")
        reply_lines.append("Example: /fix_last fuel 43.55")
        reply_lines.append("")
        reply_lines.append("To delete, reply to THIS receipt message with:")
        reply_lines.append("/delate")
        reply_lines.append("")
        reply_lines.append("Use /summary for totals menu.")

        await bot.send_message(
            chat_id=chat_id,
            text="\n".join(reply_lines),
            reply_to_message_id=message_id,
        )

    finally:
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except Exception:
            pass
# --- end receipt_processor.py ---
