# --- handlers.py ---
import os
import tempfile
import hashlib
from datetime import datetime, timezone
from typing import Optional, Tuple, List, Dict, Any

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes

import receipt_processor as rp


# =========================
# RECEIPTS TOPIC LOCK
# =========================

RECEIPTS_CHAT_ID = -1003458927823
RECEIPTS_TOPIC_ID = 628


def in_receipts_topic(update: Update) -> bool:
    msg = update.effective_message
    return bool(
        msg
        and msg.chat_id == RECEIPTS_CHAT_ID
        and msg.message_thread_id == RECEIPTS_TOPIC_ID
    )


def receipts_chat_id() -> int:
    return RECEIPTS_CHAT_ID


# key: (chat_id, message_id)  value: dict with data for "save anyway"
PENDING_DUPLICATES: Dict[Tuple[int, int], Dict[str, Any]] = {}


# =========================
# GLOBAL ERROR HANDLER
# =========================

async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    rp.logger.exception("Unhandled exception in handler:", exc_info=context.error)
    try:
        if isinstance(update, Update) and update.effective_message:
            await update.effective_message.reply_text(
                "⚠️ Error happened while processing. I logged details in server logs."
            )
    except Exception:
        pass


# =========================
# SUMMARY TEXT BUILDERS
# =========================

def build_summary_day_text(chat_id: int, year: int, month: int, day: int) -> Optional[str]:
    rows = rp.get_day_summary(year, month, day, chat_id=chat_id)
    if not rows:
        return None

    total = 0.0
    lines = [f"Summary for {year}-{month:02d}-{day:02d} (by category):"]
    for category, sum_amount in rows:
        cat_name = category if category else "Uncategorized"
        amt = float(sum_amount or 0.0)
        lines.append(f"- {cat_name}: ${amt:.2f}")
        total += amt
    lines.append(f"Total: ${total:.2f}")
    return "\n".join(lines)


def build_summary_month_text(chat_id: int, year: int, month: int) -> Optional[str]:
    rows = rp.get_month_summary(year, month, chat_id=chat_id)
    if not rows:
        return None

    total = 0.0
    lines = [f"Summary for {year}-{month:02d} (by category):"]
    for category, sum_amount in rows:
        cat_name = category if category else "Uncategorized"
        amt = float(sum_amount or 0.0)
        lines.append(f"- {cat_name}: ${amt:.2f}")
        total += amt
    lines.append(f"Total: ${total:.2f}")
    return "\n".join(lines)


def build_summary_year_text(chat_id: int, year: int) -> Optional[str]:
    rows = rp.get_year_category_summary(year, chat_id)
    if not rows:
        return None

    total = 0.0
    lines = [f"Summary for {year} (by category):"]
    for category, sum_amount in rows:
        cat_name = category if category else "Uncategorized"
        amt = float(sum_amount or 0.0)
        lines.append(f"- {cat_name}: ${amt:.2f}")
        total += amt
    lines.append(f"Total: ${total:.2f}")
    return "\n".join(lines)


def build_category_summary_text(title: str, rows: List[Tuple[Any, Any]]) -> str:
    if not rows:
        return "No expenses found."

    total = 0.0
    lines = [title]
    for category, sum_amount in rows:
        cat_name = category if category else "Uncategorized"
        amt = float(sum_amount or 0.0)
        lines.append(f"- {cat_name}: ${amt:.2f}")
        total += amt
    lines.append(f"Total: ${total:.2f}")
    return "\n".join(lines)


# =========================
# SUMMARY MENU UI
# =========================

def _chunk_buttons(buttons: List[InlineKeyboardButton], per_row: int = 3) -> List[List[InlineKeyboardButton]]:
    rows: List[List[InlineKeyboardButton]] = []
    for i in range(0, len(buttons), per_row):
        rows.append(buttons[i:i + per_row])
    return rows


async def _edit_or_send(update: Update, text: str, reply_markup: InlineKeyboardMarkup):
    if update.callback_query and update.callback_query.message:
        await update.callback_query.edit_message_text(text=text, reply_markup=reply_markup)
    else:
        msg = update.effective_message
        if msg:
            await msg.reply_text(text, reply_markup=reply_markup)


def _home_keyboard() -> InlineKeyboardMarkup:
    kb = [
        [InlineKeyboardButton("📅 Day summary", callback_data="sm:day")],
        [InlineKeyboardButton("🗓 Month summary", callback_data="sm:month")],
        [InlineKeyboardButton("📆 Year summary", callback_data="sm:year")],
        [InlineKeyboardButton("🏷 By category", callback_data="sm:cat")],
        [InlineKeyboardButton("📊 DB stats", callback_data="sm:db")],
    ]
    return InlineKeyboardMarkup(kb)


def _back_home_keyboard(back_data: Optional[str]) -> InlineKeyboardMarkup:
    row: List[InlineKeyboardButton] = []
    if back_data:
        row.append(InlineKeyboardButton("⬅ Back", callback_data=back_data))
    row.append(InlineKeyboardButton("🏠 Home", callback_data="sm:home"))
    return InlineKeyboardMarkup([row])


async def summary_menu_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _edit_or_send(update, "Summary Menu — choose what you want:", _home_keyboard())


async def _show_years(update: Update, chat_id: int, mode: str):
    years = rp.get_available_years(chat_id)
    if not years:
        await _edit_or_send(
            update,
            "No receipts saved yet in the receipts topic.",
            InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Home", callback_data="sm:home")]]),
        )
        return

    buttons = [InlineKeyboardButton(str(y), callback_data=f"sm:{mode}:y:{y}") for y in years]
    kb_rows = _chunk_buttons(buttons, per_row=3)
    kb_rows.append([InlineKeyboardButton("⬅ Back", callback_data="sm:home")])
    await _edit_or_send(update, f"{mode.capitalize()} summary — choose a year:", InlineKeyboardMarkup(kb_rows))


async def _show_months(update: Update, chat_id: int, mode: str, year: int):
    months = rp.get_available_months_for_year(year, chat_id)
    if not months:
        await _edit_or_send(update, f"No receipts found for {year}.", _back_home_keyboard(f"sm:{mode}"))
        return

    buttons = [InlineKeyboardButton(f"{m:02d}", callback_data=f"sm:{mode}:m:{year}:{m}") for m in months]
    kb_rows = _chunk_buttons(buttons, per_row=4)

    if mode == "cat":
        kb_rows.append([InlineKeyboardButton("All time", callback_data="sm:cat:all")])
        kb_rows.append([InlineKeyboardButton("⬅ Back", callback_data="sm:cat"), InlineKeyboardButton("🏠 Home", callback_data="sm:home")])
        await _edit_or_send(update, f"By category — choose a month for {year}:", InlineKeyboardMarkup(kb_rows))
        return

    kb_rows.append(
        [
            InlineKeyboardButton("⬅ Back", callback_data=f"sm:{mode}"),
            InlineKeyboardButton("🏠 Home", callback_data="sm:home"),
        ]
    )
    await _edit_or_send(update, f"{mode.capitalize()} summary — choose a month for {year}:", InlineKeyboardMarkup(kb_rows))


async def _show_days(update: Update, chat_id: int, year: int, month: int, mode: str = "day"):
    days = rp.get_available_days_for_month(year, month, chat_id)
    if not days:
        await _edit_or_send(update, f"No receipts found for {year}-{month:02d}.", _back_home_keyboard(f"sm:{mode}:y:{year}"))
        return

    buttons = [InlineKeyboardButton(f"{d:02d}", callback_data=f"sm:{mode}:d:{year}:{month}:{d}") for d in days]
    kb_rows = _chunk_buttons(buttons, per_row=7)

    if mode == "cat":
        kb_rows.append([InlineKeyboardButton("All time", callback_data="sm:cat:all")])
        kb_rows.append([InlineKeyboardButton("⬅ Back", callback_data=f"sm:cat:m:{year}"), InlineKeyboardButton("🏠 Home", callback_data="sm:home")])
        await _edit_or_send(update, f"By category — choose a day for {year}-{month:02d}:", InlineKeyboardMarkup(kb_rows))
        return

    kb_rows.append(
        [
            InlineKeyboardButton("⬅ Back", callback_data=f"sm:day:m:{year}:{month}"),
            InlineKeyboardButton("🏠 Home", callback_data="sm:home"),
        ]
    )
    await _edit_or_send(update, f"Day summary — choose a day for {year}-{month:02d}:", InlineKeyboardMarkup(kb_rows))


async def _show_day_result(update: Update, chat_id: int, year: int, month: int, day: int):
    text = build_summary_day_text(chat_id, year, month, day) or f"No receipts found for {year}-{month:02d}-{day:02d}."
    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("⬅ Back", callback_data=f"sm:day:m:{year}:{month}"),
          InlineKeyboardButton("🏠 Home", callback_data="sm:home")]]
    )
    await _edit_or_send(update, text, kb)


async def _show_month_result(update: Update, chat_id: int, year: int, month: int):
    text = build_summary_month_text(chat_id, year, month) or f"No receipts found for {year}-{month:02d}."
    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("⬅ Back", callback_data=f"sm:month:y:{year}"),
          InlineKeyboardButton("🏠 Home", callback_data="sm:home")]]
    )
    await _edit_or_send(update, text, kb)


async def _show_year_result(update: Update, chat_id: int, year: int):
    text = build_summary_year_text(chat_id, year) or f"No receipts found for {year}."
    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("⬅ Back", callback_data="sm:year"),
          InlineKeyboardButton("🏠 Home", callback_data="sm:home")]]
    )
    await _edit_or_send(update, text, kb)


async def _show_categories_all_time(update: Update, chat_id: int):
    rows = rp.get_category_summary(chat_id=chat_id)
    text = build_category_summary_text("Summary by category (all time):", rows)
    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("⬅ Back", callback_data="sm:home"),
          InlineKeyboardButton("🏠 Home", callback_data="sm:home")]]
    )
    await _edit_or_send(update, text, kb)


async def _show_categories_years(update: Update, chat_id: int):
    years = rp.get_available_years(chat_id)
    if not years:
        await _edit_or_send(
            update,
            "No receipts saved yet in the receipts topic.",
            InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Home", callback_data="sm:home")]]),
        )
        return

    buttons = [InlineKeyboardButton(str(y), callback_data=f"sm:cat:y:{y}") for y in years]
    kb_rows = _chunk_buttons(buttons, per_row=3)
    kb_rows.append([InlineKeyboardButton("All time", callback_data="sm:cat:all")])
    kb_rows.append([InlineKeyboardButton("⬅ Back", callback_data="sm:home"), InlineKeyboardButton("🏠 Home", callback_data="sm:home")])
    await _edit_or_send(update, "By category — choose a year (or All time):", InlineKeyboardMarkup(kb_rows))


async def _show_categories_year_result(update: Update, chat_id: int, year: int):
    rows = rp.get_category_summary(chat_id=chat_id, year=year)
    text = build_category_summary_text(f"Summary by category for {year}:", rows)

    months = rp.get_available_months_for_year(year, chat_id)
    buttons = [InlineKeyboardButton(f"{m:02d}", callback_data=f"sm:cat:ym:{year}:{m}") for m in months]
    kb_rows: List[List[InlineKeyboardButton]] = []
    if buttons:
        kb_rows.extend(_chunk_buttons(buttons, per_row=4))
    kb_rows.append([InlineKeyboardButton("All time", callback_data="sm:cat:all")])
    kb_rows.append([InlineKeyboardButton("⬅ Back", callback_data="sm:cat"), InlineKeyboardButton("🏠 Home", callback_data="sm:home")])

    await _edit_or_send(update, text, InlineKeyboardMarkup(kb_rows))


async def _show_categories_month_result(update: Update, chat_id: int, year: int, month: int):
    rows = rp.get_category_summary(chat_id=chat_id, year=year, month=month)
    text = build_category_summary_text(f"Summary by category for {year}-{month:02d}:", rows)

    days = rp.get_available_days_for_month(year, month, chat_id)
    buttons = [InlineKeyboardButton(f"{d:02d}", callback_data=f"sm:cat:ymd:{year}:{month}:{d}") for d in days]

    kb_rows: List[List[InlineKeyboardButton]] = []
    if buttons:
        kb_rows.extend(_chunk_buttons(buttons, per_row=7))

    kb_rows.append([InlineKeyboardButton("All time", callback_data="sm:cat:all")])
    kb_rows.append([InlineKeyboardButton("⬅ Back", callback_data=f"sm:cat:y:{year}"), InlineKeyboardButton("🏠 Home", callback_data="sm:home")])

    await _edit_or_send(update, text, InlineKeyboardMarkup(kb_rows))


async def _show_categories_day_result(update: Update, chat_id: int, year: int, month: int, day: int):
    rows = rp.get_category_summary(chat_id=chat_id, year=year, month=month, day=day)
    text = build_category_summary_text(f"Summary by category for {year}-{month:02d}-{day:02d}:", rows)

    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("All time", callback_data="sm:cat:all")],
            [InlineKeyboardButton("⬅ Back", callback_data=f"sm:cat:ym:{year}:{month}"), InlineKeyboardButton("🏠 Home", callback_data="sm:home")],
        ]
    )
    await _edit_or_send(update, text, kb)


async def _show_db_stats_menu(update: Update, chat_id: int):
    count, total = rp.get_db_stats(chat_id)
    text = (
        "📊 DB stats (Receipts):\n"
        f"- Rows stored: {count}\n"
        f"- Total amount: ${total:.2f}\n\n"
        "📌 Receipts are saved only in the receipts topic."
    )
    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("⬅ Back", callback_data="sm:home"),
          InlineKeyboardButton("🏠 Home", callback_data="sm:home")]]
    )
    await _edit_or_send(update, text, kb)


from telegram.error import BadRequest

async def summary_menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.message:
        return

    try:
        await query.answer()
    except BadRequest:
        # Happens if the query is too old or already answered
        pass
        
    data = query.data or ""
    chat_id = receipts_chat_id()

    if data in ("sm:home", "sm:menu"):
        await query.edit_message_text("Summary Menu — choose what you want:", reply_markup=_home_keyboard())
        return

    if data == "sm:day":
        await _show_years(update, chat_id, "day")
        return
    if data == "sm:month":
        await _show_years(update, chat_id, "month")
        return
    if data == "sm:year":
        await _show_years(update, chat_id, "year")
        return

    if data == "sm:cat":
        await _show_categories_years(update, chat_id)
        return

    if data == "sm:cat:all":
        await _show_categories_all_time(update, chat_id)
        return

    if data == "sm:db":
        await _show_db_stats_menu(update, chat_id)
        return

    parts = data.split(":")
    if len(parts) < 3 or parts[0] != "sm":
        return

    mode = parts[1]

    if len(parts) == 4 and parts[2] == "y":
        try:
            year = int(parts[3])
        except ValueError:
            await query.edit_message_text("Invalid year.", reply_markup=_home_keyboard())
            return

        if mode == "year":
            await _show_year_result(update, chat_id, year)
            return
        if mode in ("day", "month"):
            await _show_months(update, chat_id, mode, year)
            return
        if mode == "cat":
            await _show_categories_year_result(update, chat_id, year)
            return

    if len(parts) == 5 and parts[2] == "m":
        try:
            year = int(parts[3])
            month = int(parts[4])
        except ValueError:
            await query.edit_message_text("Invalid month.", reply_markup=_home_keyboard())
            return

        if mode == "month":
            await _show_month_result(update, chat_id, year, month)
            return
        if mode == "day":
            await _show_days(update, chat_id, year, month)
            return

    if len(parts) == 6 and mode == "day" and parts[2] == "d":
        try:
            year = int(parts[3])
            month = int(parts[4])
            day = int(parts[5])
        except ValueError:
            await query.edit_message_text("Invalid day.", reply_markup=_home_keyboard())
            return

        await _show_day_result(update, chat_id, year, month, day)
        return

    if mode == "cat" and len(parts) == 4 and parts[2] == "y":
        try:
            year = int(parts[3])
        except ValueError:
            await query.edit_message_text("Invalid year.", reply_markup=_home_keyboard())
            return
        await _show_categories_year_result(update, chat_id, year)
        return

    if mode == "cat" and len(parts) == 5 and parts[2] == "ym":
        try:
            year = int(parts[3])
            month = int(parts[4])
        except ValueError:
            await query.edit_message_text("Invalid month.", reply_markup=_home_keyboard())
            return
        await _show_categories_month_result(update, chat_id, year, month)
        return

    if mode == "cat" and len(parts) == 6 and parts[2] == "ymd":
        try:
            year = int(parts[3])
            month = int(parts[4])
            day = int(parts[5])
        except ValueError:
            await query.edit_message_text("Invalid day.", reply_markup=_home_keyboard())
            return
        await _show_categories_day_result(update, chat_id, year, month, day)
        return

    await query.edit_message_text("Unknown menu action.", reply_markup=_home_keyboard())


# =========================
# BASIC COMMANDS
# =========================

async def debug(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if not msg:
        return
    chat_id = msg.chat_id
    topic_id = msg.message_thread_id
    print(f"[DEBUG] chat_id={chat_id} topic_id={topic_id}")
    await msg.reply_text(f"Chat ID: {chat_id}\nTopic ID: {topic_id}")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    if not message:
        return

    text = (
        "👋 Welcome! Step-by-step guide:\n\n"
        "1️⃣ Take a screenshot/photo of the receipt (or upload the receipt image)\n\n"
        "2️⃣ Send the image to the Receipts topic\n\n"
        "3️⃣ Add a caption in this format:\n"
        "   category amount date\n"
        "   Example: fuel 43.55 2025-12-01\n\n"
        "4️⃣ Send it\n"
        "   ✅ The bot will save it and reply with what it detected\n\n"
        "5️⃣ Check totals anytime:\n"
        "   /summary\n\n"
        "Fix or delete (important):\n"
        "6️⃣ To change a receipt: reply to that receipt message and send:\n"
        "   /fix_last category amount\n"
        "   Example: /fix_last fuel 40.00\n\n"
        "7️⃣ To delete a receipt: reply to that receipt message and send:\n"
        "   /delate\n\n"
        "Need more help?\n"
        "Use /help or /commands"
    )
    await message.reply_text(text)


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if not msg:
        return

    text = (
        "📋 Help\n\n"
        "Receipts are saved ONLY in the Receipts topic.\n\n"
        "How to send a receipt:\n"
        "• Upload a receipt image\n"
        "• Caption format: category amount date\n"
        "  Example: fuel 43.55 2025-12-01\n\n"
        "View totals:\n"
        "• /summary (menu)\n"
        "• /db_stats\n\n"
        "Fix a receipt:\n"
        "• Reply to the receipt message in the Receipts topic and send:\n"
        "  /fix_last <category> <amount>\n\n"
        "Delete a receipt:\n"
        "• Reply to the receipt message in the Receipts topic and send:\n"
        "  /delate\n\n"
        "Quick list:\n"
        "• /commands"
    )
    await msg.reply_text(text)


async def commands_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if not msg:
        return

    text = (
        "🧾 Expense Bot — Commands\n\n"
        "/start – step-by-step guide\n"
        "/help – detailed help\n"
        "/commands – command list\n"
        "/jab – bot status (boxing style)\n\n"
        "/summary – totals menu (day/month/year/category)\n"
        "/db_stats – receipts DB stats\n\n"
        "Fix (Receipts topic only):\n"
        "Reply to a receipt + /fix_last <category> <amount>\n\n"
        "Delete (Receipts topic only):\n"
        "Reply to a receipt + /delate\n"
    )
    await msg.reply_text(text)


async def jab(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if not msg:
        return
    await msg.reply_text("cross 🥊")


async def db_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    if not message:
        return

    count, total = rp.get_db_stats(receipts_chat_id())

    await message.reply_text(
        "📊 DB stats (Receipts):\n"
        f"- Rows stored: {count}\n"
        f"- Total amount: ${total:.2f}\n\n"
        "📌 Receipts are saved only in the receipts topic."
    )


async def fix_last(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    if not message:
        return

    if not in_receipts_topic(update):
        await message.reply_text("🔒 Please use /fix_last inside the Receipts topic (reply to the receipt message there).")
        return

    if len(context.args) < 2:
        await message.reply_text(
            "Usage:\n"
            "  /fix_last <category> <amount>\n"
            "  /fix_last <category> <amount> YYYY-MM-DD\n\n"
            "Tip: reply to a receipt message with /fix_last fuel 43.55"
        )
        return

    category = context.args[0].lower()
    amount_str = context.args[1].replace(",", ".")
    date_str: Optional[str] = context.args[2] if len(context.args) >= 3 else None

    try:
        amount = float(amount_str)
    except ValueError:
        await message.reply_text("Amount must be a number, e.g. 43.55")
        return

    chat_id = receipts_chat_id()
    target_msg = message.reply_to_message

    if target_msg is not None:
        ok = rp.update_expense_by_message(
            chat_id=chat_id,
            message_id=target_msg.message_id,
            category=category,
            amount=amount,
            currency="USD",
        )
        if not ok:
            await message.reply_text("No DB rows found for that replied message.")
            return

        await message.reply_text(
            "Updated receipt in DB:\n"
            f"- category -> {category}\n"
            f"- amount   -> ${amount:.2f} USD"
        )
        return

    if date_str:
        try:
            dt = datetime.strptime(date_str, "%Y-%m-%d")
        except ValueError:
            await message.reply_text("Date format must be YYYY-MM-DD, e.g. 2025-12-01")
            return

        ok = rp.update_last_expense_for_date(
            chat_id=chat_id,
            year=dt.year,
            month=dt.month,
            day=dt.day,
            category=category,
            amount=amount,
            currency="USD",
        )
    else:
        ok = rp.update_last_expense(
            chat_id=chat_id,
            category=category,
            amount=amount,
            currency="USD",
        )

    if not ok:
        await message.reply_text("No expenses found to update.")
    else:
        await message.reply_text(
            "Updated expense:\n"
            f"- category -> {category}\n"
            f"- amount   -> ${amount:.2f} USD"
        )


async def delate(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    if not message:
        return

    if not in_receipts_topic(update):
        await message.reply_text("🔒 Please use /delate inside the Receipts topic (reply to the receipt message there).")
        return

    target = message.reply_to_message
    if target is None:
        await message.reply_text(
            "Usage:\n"
            "Reply to the receipt message you want to delete and send:\n"
            "/delate"
        )
        return

    chat_id = receipts_chat_id()
    target_message_id = target.message_id

    file_paths = rp.find_receipt_files_by_message(chat_id=chat_id, message_id=target_message_id)
    deleted_rows = rp.delete_expenses_by_message(chat_id=chat_id, message_id=target_message_id)

    if deleted_rows <= 0:
        await message.reply_text("Nothing deleted. No DB rows found for that replied message.")
        return

    deleted_files = 0
    for path in file_paths:
        try:
            if os.path.exists(path):
                os.remove(path)
                deleted_files += 1
        except Exception:
            pass

    await message.reply_text(
        "🗑 Receipt deleted:\n"
        f"- DB rows removed: {deleted_rows}\n"
        f"- Files removed: {deleted_files}"
    )


# =========================
# IMAGE HANDLING + DUPLICATES
# =========================

async def handle_image_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    if not message:
        return

    if not in_receipts_topic(update):
        await message.reply_text("📌 Please send receipt screenshots only in the Receipts topic.")
        return

    tg_file = None
    file_id = None

    if message.photo:
        photo = message.photo[-1]
        file_id = photo.file_id
        tg_file = await photo.get_file()
    elif (
        message.document
        and message.document.mime_type
        and message.document.mime_type.startswith("image/")
    ):
        file_id = message.document.file_id
        tg_file = await message.document.get_file()
    else:
        return

    fd, temp_path = tempfile.mkstemp(suffix=".jpg")
    os.close(fd)

    try:
        await tg_file.download_to_drive(custom_path=temp_path)

        with open(temp_path, "rb") as f:
            image_bytes = f.read()

        image_hash = hashlib.sha256(image_bytes).hexdigest()
        caption = message.caption or ""

        duplicate_by_id = rp.is_duplicate_file_id(receipts_chat_id(), file_id)
        duplicate_by_hash = rp.is_duplicate_image_hash(receipts_chat_id(), image_hash)

        if duplicate_by_id or duplicate_by_hash:
            key = (message.chat_id, message.message_id)
            PENDING_DUPLICATES[key] = {
                "chat_id": receipts_chat_id(),
                "message_id": message.message_id,
                "file_id": file_id,
                "caption": caption,
                "message_date_iso": message.date.isoformat(),
                "image_bytes": image_bytes,
                "image_hash": image_hash,
            }

            keyboard = [
                [
                    InlineKeyboardButton("Save anyway", callback_data=f"dup_save:{message.chat_id}:{message.message_id}"),
                    InlineKeyboardButton("Cancel", callback_data=f"dup_cancel:{message.chat_id}:{message.message_id}"),
                ]
            ]
            await message.reply_text(
                "This screenshot looks like a duplicate.\n\nSave anyway or cancel?",
                reply_markup=InlineKeyboardMarkup(keyboard),
            )
            return

        await rp.process_and_save_receipt(
            bot=context.bot,
            chat_id=receipts_chat_id(),
            message_id=message.message_id,
            file_id=file_id,
            caption=caption,
            message_date=message.date,
            image_bytes=image_bytes,
            image_hash=image_hash,
        )

    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)


async def duplicate_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query:
        return
    await query.answer()

    data = query.data or ""
    if not (data.startswith("dup_save:") or data.startswith("dup_cancel:")):
        return

    parts = data.split(":")
    if len(parts) != 3:
        await query.edit_message_text("Invalid duplicate callback data.")
        return

    _, chat_id_str, msg_id_str = parts
    try:
        chat_id = int(chat_id_str)
        orig_msg_id = int(msg_id_str)
    except ValueError:
        await query.edit_message_text("Invalid duplicate callback data.")
        return

    key = (chat_id, orig_msg_id)
    entry = PENDING_DUPLICATES.pop(key, None)

    if data.startswith("dup_cancel:"):
        await query.edit_message_text("Canceled. Duplicate was not saved.")
        return

    if entry is None:
        await query.edit_message_text("No duplicate data anymore. Please resend the screenshot.")
        return

    try:
        message_date = datetime.fromisoformat(entry["message_date_iso"])
    except Exception:
        # ✅ FIX: use timezone-aware UTC fallback
        message_date = datetime.now(timezone.utc)

    await rp.process_and_save_receipt(
        bot=context.bot,
        chat_id=entry["chat_id"],
        message_id=entry["message_id"],
        file_id=entry["file_id"],
        caption=entry["caption"],
        message_date=message_date,
        image_bytes=entry["image_bytes"],
        image_hash=entry["image_hash"],
    )
    await query.edit_message_text("Duplicate screenshot was saved.")
# --- end handlers.py ---
