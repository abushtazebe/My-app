import json
import os
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from telegram import (
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
    WebAppInfo,
)
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "YOUR_BOT_TOKEN_HERE").strip()
RAW_MINI_APP_URL = os.environ.get(
    "MINI_APP_URL", "https://abushtazebe.github.io/my-apps/"
).strip()
TELEGRAM_NAME = os.environ.get("TELEGRAM_NAME", "Fast Bingo Owner").strip()
TELEGRAM_PHONE = os.environ.get("TELEGRAM_PHONE", "").strip()
ONE_LINE_IMAGE_URL = os.environ.get("ONE_LINE_IMAGE_URL", "").strip()
FULL_HOUSE_IMAGE_URL = os.environ.get("FULL_HOUSE_IMAGE_URL", "").strip()


def parse_owner_id() -> int:
    raw = os.environ.get("OWNER_ID", "0").strip()
    try:
        return int(raw)
    except ValueError:
        return 0


def normalize_mini_app_url(url: str) -> str:
    cleaned = (url or "https://abushtazebe.github.io/my-apps/").strip()
    if "?" in cleaned:
        base, query = cleaned.split("?", 1)
        if not base.endswith("/") and not base.endswith(".html"):
            base = f"{base}/"
        return f"{base}?{query}"
    if not cleaned.endswith("/") and not cleaned.endswith(".html"):
        cleaned = f"{cleaned}/"
    return cleaned


MINI_APP_URL = normalize_mini_app_url(RAW_MINI_APP_URL)
OWNER_ID = parse_owner_id()

conn = sqlite3.connect("fast_bingo.db", check_same_thread=False)
cur = conn.cursor()
cur.execute(
    """
    CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        balance INTEGER DEFAULT 0,
        total_deposited INTEGER DEFAULT 0
    )
    """
)
cur.execute(
    """
    CREATE TABLE IF NOT EXISTS owner_wallet (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        balance INTEGER DEFAULT 0
    )
    """
)
cur.execute("INSERT OR IGNORE INTO owner_wallet (id, balance) VALUES (1, 0)")
conn.commit()


def ensure_user(user_id: int) -> None:
    cur.execute(
        "INSERT OR IGNORE INTO users (user_id, balance, total_deposited) VALUES (?, 0, 0)",
        (user_id,),
    )
    conn.commit()


def get_balance(user_id: int) -> int:
    ensure_user(user_id)
    cur.execute("SELECT balance FROM users WHERE user_id = ?", (user_id,))
    row = cur.fetchone()
    return int(row[0]) if row else 0


def set_balance(user_id: int, new_bal: int) -> int:
    ensure_user(user_id)
    new_bal = max(0, int(new_bal))
    cur.execute(
        "UPDATE users SET balance = ? WHERE user_id = ?",
        (new_bal, user_id),
    )
    conn.commit()
    return new_bal


def add_deposit_balance(user_id: int, amount: int) -> int:
    ensure_user(user_id)
    amt = int(amount)
    cur.execute(
        "UPDATE users SET balance = MAX(0, balance + ?), total_deposited = MAX(0, total_deposited + ?) WHERE user_id = ?",
        (amt, max(0, amt), user_id),
    )
    conn.commit()
    return get_balance(user_id)


def deduct_balance(user_id: int, amount: int) -> tuple[bool, int]:
    current = get_balance(user_id)
    amt = int(amount)
    if current < amt:
        return False, current
    new_bal = set_balance(user_id, current - amt)
    return True, new_bal


def get_owner_balance() -> int:
    cur.execute("SELECT balance FROM owner_wallet WHERE id = 1")
    row = cur.fetchone()
    return int(row[0]) if row else 0


def add_owner_balance(amount: int) -> int:
    new_bal = max(0, get_owner_balance() + int(amount))
    cur.execute("UPDATE owner_wallet SET balance = ? WHERE id = 1", (new_bal,))
    conn.commit()
    return new_bal


def build_mini_app_url(user_id: int, bal: int, room: int, rule: str) -> str:
    sep = "&" if "?" in MINI_APP_URL else "?"
    base = f"{MINI_APP_URL}{sep}room={room}&rule={rule}&uid={user_id}&bal={bal}"
    if OWNER_ID and user_id == OWNER_ID:
        owner_bal = get_owner_balance()
        return f"{base}&role=owner&owner=1&owner_bal={owner_bal}"
    return base


def build_main_menu(user_id: int) -> ReplyKeyboardMarkup:
    bal = get_balance(user_id)
    rows = [
        [
            KeyboardButton(
                "Play በ 10 ብር",
                web_app=WebAppInfo(
                    url=build_mini_app_url(user_id, bal, 10, "1line")
                ),
            ),
            KeyboardButton(
                "Super Fast Bingo በ 50 ብር",
                web_app=WebAppInfo(
                    url=build_mini_app_url(user_id, bal, 50, "full")
                ),
            ),
        ],
        [
            KeyboardButton("Deposit (Telebirr)"),
            KeyboardButton("Withdraw"),
        ],
        [
            KeyboardButton("Balance"),
            KeyboardButton("Instruction"),
        ],
    ]
    if OWNER_ID and user_id == OWNER_ID:
        rows.append([KeyboardButton("Owner Balance (20%)")])

    return ReplyKeyboardMarkup(
        rows,
        resize_keyboard=True,
        input_field_placeholder="ሜኑ ይምረጡ...",
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.effective_user:
        return
    user_id = update.effective_user.id
    ensure_user(user_id)
    await update.message.reply_text(
        "እንኳን ወደ **Fast Bingo** በደህና መጡ!",
        parse_mode="Markdown",
        reply_markup=build_main_menu(user_id),
    )


async def deposit_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.effective_user:
        return
    user = update.effective_user
    if not context.args or len(context.args) < 1:
        await update.message.reply_text(
            "አጠቃቀም፡ `/deposit 50` (ከፈለግክ የክፍያ ማስታወሻ መጨመር ትችላለህ)።",
            parse_mode="Markdown",
        )
        return
    try:
        amount = int(context.args[0])
        if amount <= 0:
            raise ValueError()
    except ValueError:
        await update.message.reply_text("እባክዎ ትክክለኛ የብር መጠን ያስገቡ (ለምሳሌ `50`)።")
        return

    note = " ".join(context.args[1:]).strip() if len(context.args) > 1 else "ቀጥታ ዲፖዚት"
    full_name = user.full_name or "ተጫዋች"

    await update.message.reply_text(
        f"የ **{amount} ብር** Deposit ጥያቄዎ ለባለቤቱ ተልኳል።\n"
        f"ከተረጋገጠ በኋላ ባላንስዎ ይዘምናል።",
        parse_mode="Markdown",
    )

    if OWNER_ID:
        await context.bot.send_message(
            chat_id=OWNER_ID,
            text=(
                f"💳 **አዲስ Telebirr Deposit ጥያቄ**\n"
                f"• ስም፡ {full_name}\n"
                f"• ID፡ `{user.id}`\n"
                f"• መጠን፡ **{amount} ብር**\n"
                f"• ማስታወሻ፡ `{note}`\n\n"
                f"ለማጽደቅ፡ `/approve {user.id} {amount}`"
            ),
            parse_mode="Markdown",
        )


async def menu_text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.effective_user:
        return
    text = (update.message.text or "").strip()
    user_id = update.effective_user.id
    bal = get_balance(user_id)

    if text == "Balance":
        await update.message.reply_text(
            f"የእርስዎ **Fast Bingo** ባላንስ፡ **{bal} ብር**\nID፡ `{user_id}`",
            parse_mode="Markdown",
            reply_markup=build_main_menu(user_id),
        )
    elif text == "Owner Balance (20%)":
        if not OWNER_ID or user_id != OWNER_ID:
            return
        owner_bal = get_owner_balance()
        await update.message.reply_text(
            f"የባለቤት ባላንስ (20% ድርሻ)፡ **{owner_bal} ብር**\n"
            f"ለማውጣት፡ `/owner_withdraw AMOUNT`",
            parse_mode="Markdown",
            reply_markup=build_main_menu(user_id),
        )
    elif text == "Deposit (Telebirr)":
        phone_text = f"`{TELEGRAM_PHONE}`" if TELEGRAM_PHONE else "ከባለቤቱ ያረጋግጡ"
        await update.message.reply_text(
            f"💳 **Deposit በቴሌብር**\n"
            f"1. በቴሌብር ወደ {phone_text} (**{TELEGRAM_NAME}**) ይላኩ።\n"
            f"2. ከዚያ `/deposit 50` ብለው ይላኩ (የእርስዎ ID፡ `{user_id}`)።",
            parse_mode="Markdown",
            reply_markup=build_main_menu(user_id),
        )
    elif text == "Withdraw":
        await update.message.reply_text(
            f"💸 **Withdraw (80% ሽልማት / ባላንስ)**\n"
            f"በሚኒ አፑ ውስጥ ያለውን **Withdraw ጠይቅ** ይጠቀሙ ወይም የቴሌብር ስልክዎን ለ **{TELEGRAM_NAME}** ያስገቡ።",
            parse_mode="Markdown",
            reply_markup=build_main_menu(user_id),
        )
    elif text == "Instruction":
        rules_text = (
            "📋 **Fast Bingo የአጫወት ህጎች**\n"
            "• **Play በ 10 ብር:** **1 መስመር ዝግ** (አግድም፣ አቀባዊ ወይም ሰያፍ)\n"
            "• **Super Fast Bingo በ 50 ብር:** **ሙሉ ዝግ** (የካርቴላውን 25 ቁጥሮች በሙሉ መዝጋት)\n"
            "• **ክፍፍል:** 80% ለአሸናፊ፣ 20% ወደ ባለቤት ባላንስ።"
        )
        await update.message.reply_text(
            rules_text,
            parse_mode="Markdown",
            reply_markup=build_main_menu(user_id),
        )
        if ONE_LINE_IMAGE_URL:
            await update.message.reply_photo(
                photo=ONE_LINE_IMAGE_URL,
                caption="Play በ 10 ብር — 1 መስመር ዝግ",
            )
        if FULL_HOUSE_IMAGE_URL:
            await update.message.reply_photo(
                photo=FULL_HOUSE_IMAGE_URL,
                caption="Super Fast Bingo በ 50 ብር — ሙሉ ዝግ",
            )


async def approve(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.effective_user:
        return
    if not OWNER_ID or update.effective_user.id != OWNER_ID:
        return
    try:
        target_id = int(context.args[0])
        amount = int(context.args[1])
        if amount <= 0:
            raise ValueError()
        new_bal = add_deposit_balance(target_id, amount)
        await update.message.reply_text(
            f"ተጸድቋል! User `{target_id}` አዲስ ባላንስ፡ **{new_bal} ብር**",
            parse_mode="Markdown",
        )
        await context.bot.send_message(
            chat_id=target_id,
            text=f"የ **{amount} ብር** Deposit ተጸድቋል! አዲስ ባላንስዎ፡ **{new_bal} ብር**።",
            parse_mode="Markdown",
        )
    except Exception:
        await update.message.reply_text(
            "አጠቃቀም፡ `/approve USER_ID AMOUNT`", parse_mode="Markdown"
        )


async def owner_withdraw(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.effective_user:
        return
    if not OWNER_ID or update.effective_user.id != OWNER_ID:
        return
    try:
        amount = int(context.args[0])
        current = get_owner_balance()
        if amount <= 0 or amount > current:
            await update.message.reply_text(
                f"በቂ የባለቤት ባላንስ የለም። አሁን ያለው፡ **{current} ብር**",
                parse_mode="Markdown",
            )
            return
        new_bal = add_owner_balance(-amount)
        await update.message.reply_text(
            f"የባለቤት Withdraw ተመዝግቧል: **-{amount} ብር**\nቀሪ የባለቤት ባላንስ፡ **{new_bal} ብር**",
            parse_mode="Markdown",
        )
    except Exception:
        await update.message.reply_text(
            "አጠቃቀም፡ `/owner_withdraw AMOUNT`", parse_mode="Markdown"
        )


async def webapp_data_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.web_app_data or not update.effective_user:
        return
    user_id = update.effective_user.id
    try:
        payload = json.loads(update.message.web_app_data.data)
    except Exception:
        return

    msg_type = payload.get("type")

    if msg_type == "select_card":
        room = int(payload.get("room", 10))
        card = int(payload.get("card", 0))
        ok, current_bal = deduct_balance(user_id, room)
        if not ok:
            await update.message.reply_text(
                f"ባላንስ የለህም ባላንስ ያስገቡ (አሁን ያለዎት፡ {current_bal} ብር፣ {room} ብር ያስፈልጋል)።"
            )
            return

        owner_cut = int(round(room * 0.2))
        prize_cut = room - owner_cut
        owner_total = add_owner_balance(owner_cut)

        await update.message.reply_text(
            f"ቦርድ **#{card}** ተረጋግጧል (Room {room} ብር)።\n"
            f"• ከባላንስዎ የተቀነሰ፡ **-{room} ብር**\n"
            f"• ሽልማት ድርሻ (80%): **{prize_cut} ብር**\n"
            f"• የባለቤት ድርሻ (20%): **+{owner_cut} ብር** (ጠቅላላ ባለቤት፡ {owner_total} ብር)\n"
            f"• ቀሪ ባላንስዎ፡ **{current_bal} ብር**",
            parse_mode="Markdown",
            reply_markup=build_main_menu(user_id),
        )

    elif msg_type == "user_withdraw_request":
        amount = int(payload.get("amount", 0))
        phone = str(payload.get("phone", "")).strip()
        name = str(payload.get("name", "ተጫዋች"))
        ok, rem_bal = deduct_balance(user_id, amount)
        if amount <= 0 or not ok:
            await update.message.reply_text(
                "ባላንስ በቂ አይደለም። ለWithdraw የሚበቃ ባላንስ የለዎትም።"
            )
            return
        await update.message.reply_text(
            f"የ **Withdraw** ጥያቄዎ ተልኳል ({amount} ብር — Telebirr: `{phone}`)\nቀሪ ባላንስዎ፡ **{rem_bal} ብር**።",
            parse_mode="Markdown",
            reply_markup=build_main_menu(user_id),
        )
        if OWNER_ID:
            await context.bot.send_message(
                chat_id=OWNER_ID,
                text=(
                    f"💸 **አዲስ Withdraw ጥያቄ (Fast Bingo)**\n"
                    f"• ተጫዋች፡ {name} (`{user_id}`)\n"
                    f"• መጠን፡ **{amount} ብር**\n"
                    f"• Telebirr፡ `{phone}`\n"
                    f"• ቀሪ ባላንስ፡ **{rem_bal} ብር**"
                ),
                parse_mode="Markdown",
            )

    elif msg_type == "owner_withdraw_request":
        if not OWNER_ID or user_id != OWNER_ID:
            return
        amount = int(payload.get("amount", 0))
        phone = str(payload.get("phone", TELEGRAM_PHONE)).strip()
        current_owner_bal = get_owner_balance()
        if amount <= 0 or amount > current_owner_bal:
            await update.message.reply_text(
                f"በቂ የባለቤት ባላንስ የለም። አሁን ያለው፡ **{current_owner_bal} ብር**",
                parse_mode="Markdown",
            )
            return
        rem_owner_bal = add_owner_balance(-amount)
        await update.message.reply_text(
            f"🏦 **የባለቤት Withdraw ጥያቄ ተመዝግቧል**\n"
            f"• መጠን (20% ድርሻ)፡ **{amount} ብር**\n"
            f"• Telebirr፡ `{phone}`\n"
            f"• ቀሪ የባለቤት ባላንስ፡ **{rem_owner_bal} ብር**",
            parse_mode="Markdown",
            reply_markup=build_main_menu(user_id),
        )


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format, *args):
        return


def start_health_server():
    port = int(os.environ.get("PORT", "10000"))
    HTTPServer(("0.0.0.0", port), HealthHandler).serve_forever()


def main():
    if not BOT_TOKEN or BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        raise RuntimeError("BOT_TOKEN environment variable is missing.")

    threading.Thread(target=start_health_server, daemon=True).start()

    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("deposit", deposit_cmd))
    app.add_handler(CommandHandler("approve", approve))
    app.add_handler(CommandHandler("owner_withdraw", owner_withdraw))
    app.add_handler(
        MessageHandler(filters.StatusUpdate.WEB_APP_DATA, webapp_data_handler)
    )
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, menu_text_handler))
    app.run_polling()


if __name__ == "__main__":
    main()
