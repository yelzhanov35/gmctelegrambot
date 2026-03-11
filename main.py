# --- main.py ---
import os
from pathlib import Path
from dotenv import load_dotenv

from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    filters,
)

import receipt_processor as rp
import handlers as h


def main():
    # Load .env from the bot directory (stable for systemd)
    base_dir = Path(__file__).resolve().parent
    load_dotenv(dotenv_path=base_dir / ".env", override=False)

    token = os.getenv("ACCAUNTANT_BOT_TOKEN")
    if not token:
        raise RuntimeError("Please set ACCAUNTANT_BOT_TOKEN in your .env file")

    rp.init_db()
    rp.ensure_receipts_dir()
    rp.cleanup_old_receipts_dirs()

    app = ApplicationBuilder().token(token).build()

    # Global error handler (so exceptions don't kill handlers silently)
    app.add_error_handler(h.on_error)

    # Core commands
    app.add_handler(CommandHandler("start", h.start))
    app.add_handler(CommandHandler("help", h.help_cmd))
    app.add_handler(CommandHandler("commands", h.commands_cmd))
    app.add_handler(CommandHandler("db_stats", h.db_stats))
    app.add_handler(CommandHandler("summary", h.summary_menu_cmd))

    # Edit/Delete (only in receipts topic)
    app.add_handler(CommandHandler("fix_last", h.fix_last))
    app.add_handler(CommandHandler("delate", h.delate))

    # Boxing status
    app.add_handler(CommandHandler("jab", h.jab))

    # Optional debug
    app.add_handler(CommandHandler("debug", h.debug))

    # Summary menu callbacks
    app.add_handler(CallbackQueryHandler(h.summary_menu_callback, pattern=r"^sm:"))

    # Duplicate confirm callbacks
    app.add_handler(CallbackQueryHandler(h.duplicate_callback, pattern=r"^dup_(save|cancel):"))

    # Images (save only in receipts topic)
    image_filter = (filters.PHOTO | filters.Document.IMAGE)
    app.add_handler(MessageHandler(image_filter, h.handle_image_message))

    rp.logger.info("Bot started. Waiting for receipts...")
    app.run_polling()


if __name__ == "__main__":
    main()
# --- end main.py ---
