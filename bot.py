import json
import os
import sqlite3
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")
OWNER_ID = int(os.environ.get("OWNER_ID", "0"))
MINI_APP_URL = os.environ.get("MINI_APP_URL", "https://abushtazebe.github.io/my-apps/")

conn = sqlite3.connect("fast_bingo.db", check_same_thread=False)
cur = conn.cursor()
cur.execute("""
    CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        balance INTEGER DEFAULT 0
    )
""")
cur.execute("""
    CREATE TABLE IF NOT EXISTS owner_wallet (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        balance INTEGER DEFAULT 0
    )
""")
cur.execute("INSERT OR IGNORE INTO owner_wallet (id, balance) VALUES (1, 0)")
conn.commit()


def get_balance(user_id: int) -> int:
    cur.execute("SELECT balance FROM users WHERE user_id = ?", (user_id,))
    row = cur.fetchone()
    return row[0] if row else 0


def set_balance(user_id: int, new_bal: int) -> int:
    new_bal = max(0, int(new_bal))
    cur.execute(
        "INSERT INTO users (user_id, balance) VALUES (?, ?) "
        "ON CONFLICT(user_id) DO UPDATE SET balance = ?",
        (user_id, new_bal, new_bal),
    )
    conn.commit()
    return new_bal


def add_balance(user_id: int, amount: int) -> int:
    return set_balance(user_id, get_balance(user_id) + int(amount))


def get_owner_balance() -> int:
    cur.execute("SELECT balance FROM owner_wallet WHERE id = 1")
    row = cur.fetchone()
    return row[0] if row else 0


def add_owner_balance(amount: int) -> int:
    new_bal = max(0, get_owner_balance() + int(amount))
    cur.execute("UPDATE owner_wallet SET balance = ? WHERE id = 1", (new_bal,))
    conn.commit()
    return new_bal


def build_mini_app_url(user_id: int, bal: int, room: int) -> str:
    base = f"{MINI_APP_URL}?room={room}&uid={user_id}&bal={bal}"
    if OWNER_ID and user_id == OWNER_ID:
        owner_bal = get_owner_balance()
        return f"{base}&role=owner&owner=1&owner_bal={owner_bal}"
    return base


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    bal = get_balance(user_id)

    # ባላንስ 0 ቢሆንም በቀጥታ እንዲገባ (Gate check የለም)
    rows = [
        [
            InlineKeyboardButton(
                "Play በ 10",
                web_app=WebAppInfo(url=build_mini_app_url(user_id, bal, 10)),
            ),
            InlineKeyboardButton(
                "Super Fast Bingo",
                web_app=WebAppInfo(url=build_mini_app_url(user_id, bal, 50)),
            ),
        ],
        [
            InlineKeyboardButton("Deposit (Telebirr)", callback_data="deposit"),
            InlineKeyboardButton("Balance", callback_data="balance"),
        ],
        [
            InlineKeyboardButton("Withdraw", callback_data="withdraw_info"),
            InlineKeyboardButton("How to Play", callback_data="rules"),
        ],
    ]
    if OWNER_ID and user_id == OWNER_ID:
        rows.append([InlineKeyboardButton("Owner Balance (20%)", callback_data="owner_balance")])

    await update.message.reply_text(
        f"እንኳን ወደ **Fast Bingo** በደህና መጡ!\n"
        f"ያለዎት ባላንስ፡ **{bal} ብር**\n\n"
        f"ከታች **Play በ 10** ወይም **Super Fast Bingo** በመጫን ወደ 30 ሰከንድ ቦርድ ይግቡ።",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(rows),
    )


async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    bal = get_balance(user_id)

    if query.data == "balance":
        await query.message.reply_text(
            f"የእርስዎ **Fast Bingo** ባላንስ፡ **{bal} ብር**",
            parse_mode="Markdown",
        )
    elif query.data == "owner_balance":
        if not OWNER_ID or user_id != OWNER_ID:
            return
        owner_bal = get_owner_balance()
        await query.message.reply_text(
            f"የባለቤት ባላንስ (20% ድርሻ)፡ **{owner_bal} ብር**\n"
            f"ለማውጣት፡ `/owner_withdraw AMOUNT`",
            parse_mode="Markdown",
        )
    elif query.data == "deposit":
        await query.message.reply_text(
            "💳 **Deposit በቴሌብር**\n"
            "1. በቴሌብር ቢያንስ 10 ብር ይላኩ።\n"
            "2. የክፍያ መታወቂያውን/ስክሪንሾቱን ይላኩ።\n"
            f"3. የእርስዎ ID፡ `{user_id}`",
            parse_mode="Markdown",
        )
    elif query.data == "withdraw_info":
        await query.message.reply_text(
            "💸 **Withdraw (80% ሽልማት / ባላንስ)**\n"
            "በሚኒ አፑ ውስጥ ያለውን **Withdraw ጠይቅ** ይጠቀሙ ወይም የቴሌብር ስልክዎን ለባለቤቱ ያስገቡ።",
            parse_mode="Markdown",
        )
    elif query.data == "rules":
        await query.message.reply_text(
            "📋 **Fast Bingo እንዴት ይጫወታሉ?**\n"
            "1. ወደ **Play በ 10** ወይም **Super Fast Bingo** በቀጥታ ይግቡ።\n"
            "2. በ30 ሰከንድ ውስጥ ከመምረጫ ቦርዱ ቁጥር ይምረጡና **ካርቴላ አረጋግጥ** ይበሉ።\n"
            "3. ባላንስ ከሌለዎት ውስጥ ሲነኩ/ሲያረጋግጡ «ባላንስ የለህም ባላንስ ያስገቡ» ይላል።\n"
            "4. 80% ለአሸናፊ (Withdraw)፣ 20% ወደ ባለቤት ባላንስ ይገባል።",
            parse_mode="Markdown",
        )


async def approve(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """ባለቤቱ ብቻ፡ /approve <user_id> <amount>"""
    if not OWNER_ID or update.effective_user.id != OWNER_ID:
        return
    try:
        target_id = int(context.args[0])
        amount = int(context.args[1])
        new_bal = add_balance(target_id, amount)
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
        await update.message.reply_text("አጠቃቀም፡ `/approve USER_ID AMOUNT`", parse_mode="Markdown")


async def owner_withdraw(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """ባለቤቱ ብቻ፡ /owner_withdraw <amount>"""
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
        await update.message.reply_text("አጠቃቀም፡ `/owner_withdraw AMOUNT`", parse_mode="Markdown")


async def webapp_data_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """ከ Fast Bingo index.html የሚመጡ tg.sendData መልዕክቶች"""
    if not update.message or not update.message.web_app_data:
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
        current_bal = get_balance(user_id)
        if current_bal < room:
            await update.message.reply_text(
                f"ባላንስ በቂ አይደለም ({room} ብር ያስፈልጋል)። በቦቱ Deposit ያድርጉ።"
            )
            return

        new_bal = add_balance(user_id, -room)
        owner_cut = int(round(room * 0.2))
        prize_cut = room - owner_cut
        owner_total = add_owner_balance(owner_cut)

        await update.message.reply_text(
            f"ቦርድ **#{card}** ተረጋግጧል (Room {room} ብር)።\n"
            f"• ሽልማት ድርሻ (80%): **{prize_cut} ብር**\n"
            f"• የባለቤት ድርሻ (20%): **+{owner_cut} ብር** (ጠቅላላ ባለቤት፡ {owner_total} ብር)\n"
            f"• ቀሪ ባላንስዎ፡ **{new_bal} ብር**",
            parse_mode="Markdown",
        )

    elif msg_type == "user_withdraw_request":
        amount = int(payload.get("amount", 0))
        phone = str(payload.get("phone", "")).strip()
        name = str(payload.get("name", "ተጫዋች"))
        await update.message.reply_text(
            f"የ **Withdraw** ጥያቄዎ ተልኳል ({amount} ብር — Telebirr: `{phone}`)።",
            parse_mode="Markdown",
        )
        if OWNER_ID:
            await context.bot.send_message(
                chat_id=OWNER_ID,
                text=(
                    f"💸 **አዲስ Withdraw ጥያቄ (Fast Bingo)**\n"
                    f"• ተጫዋች፡ {name} (`{user_id}`)\n"
                    f"• መጠን (80% ድርሻ)፡ **{amount} ብር**\n"
                    f"• Telebirr፡ `{phone}`"
                ),
                parse_mode="Markdown",
            )

    elif msg_type == "owner_withdraw_request":
        if not OWNER_ID or user_id != OWNER_ID:
            return
        amount = int(payload.get("amount", 0))
        phone = str(payload.get("phone", "")).strip()
        current_owner_bal = get_owner_balance()
        deduct = min(amount, current_owner_bal) if amount > 0 else 0
        rem_owner_bal = add_owner_balance(-deduct) if deduct > 0 else current_owner_bal
        await update.message.reply_text(
            f"🏦 **የባለቤት Withdraw ጥያቄ ተመዝግቧል**\n"
            f"• መጠን (20% ድርሻ)፡ **{amount} ብር**\n"
            f"• Telebirr፡ `{phone}`\n"
            f"• ቀሪ የባለቤት ባላንስ፡ **{rem_owner_bal} ብር**",
            parse_mode="Markdown",
        )


def main():
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("approve", approve))
    app.add_handler(CommandHandler("owner_withdraw", owner_withdraw))
    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(MessageHandler(filters.StatusUpdate.WEB_APP_DATA, webapp_data_handler))
    app.run_polling()


if __name__ == "__main__":
    main()
