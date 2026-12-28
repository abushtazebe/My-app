import asyncio
import io
import json
import os
import threading
import uuid
from flask import Flask
from PIL import Image, ImageDraw
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")
OWNER_ID = int(os.getenv("OWNER_ID", "0"))
WEB_APP_URL = "https://abushtazebe.github.io/My-app/"

TOTAL_CARDS = 1000
STAKE_ETB = 10

taken_cards = set()
card_owners = {}
pending_withdrawals = {}

flask_app = Flask(__name__)


@flask_app.route("/")
def index():
    return "OK", 200


def render_board_image() -> io.BytesIO:
    cols = 40
    rows = 25
    cell = 22
    pad = 2
    img = Image.new("RGB", (cols * (cell + pad) + pad, rows * (cell + pad) + pad), "#1e293b")
    draw = ImageDraw.Draw(img)

    for num in range(1, TOTAL_CARDS + 1):
        idx = num - 1
        r = idx // cols
        c = idx % cols
        x0 = pad + c * (cell + pad)
        y0 = pad + r * (cell + pad)
        x1 = x0 + cell
        y1 = y0 + cell

        is_taken = num in taken_cards
        fill = "#050505" if is_taken else "#f8fafc"
        text_color = "#e2e8f0" if is_taken else "#0f172a"
        draw.rectangle([x0, y0, x1, y1], fill=fill)
        label = str(num) if num <= 999 else "1K"
        draw.text((x0 + 3, y0 + 5), label, fill=text_color)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def board_caption() -> str:
    count = len(taken_cards)
    winner_80 = int(count * STAKE_ETB * 0.8)
    return (
        f"Happy Bingo ቦርድ (1-1000)\n"
        f"የገባ ሰው ብዛት: {count}\n"
        f"የአሸናፊ ሽልማት (80%): {winner_80} ብር\n"
        f"ጥቁር = የተመረጠ | ነጭ = ክፍት"
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("Happy Bingo ቦርድ ክፈት", web_app={"url": WEB_APP_URL})]
    ])
    await update.message.reply_text(
        "እንኳን ወደ Happy Bingo በደህና መጡ። ቦርዱን ለመክፈት ከታች ያለውን ቁልፍ ይጫኑ።",
        reply_markup=keyboard,
    )


async def board_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if OWNER_ID and update.effective_user.id != OWNER_ID:
        await update.message.reply_text("ሙሉ ቦርድ ማየት የሚችለው ባለቤቱ ብቻ ነው።")
        return
    await update.message.reply_photo(photo=render_board_image(), caption=board_caption())


async def reset_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if OWNER_ID and update.effective_user.id != OWNER_ID:
        await update.message.reply_text("ይህ ትዕዛዝ ለባለቤቱ ብቻ ነው።")
        return
    taken_cards.clear()
    card_owners.clear()
    pending_withdrawals.clear()
    await update.message.reply_text("አዲስ ዙር ተጀምሯል — ቦርዱ ተጸድቷል።")


async def handle_web_app_data(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    raw = update.effective_message.web_app_data.data
    user = update.effective_user

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        await update.effective_message.reply_text("የተላከው መረጃ ትክክል አይደለም።")
        return

    msg_type = data.get("type") or data.get("event")

    if msg_type == "select_card":
        card = int(data.get("card", 0))
        if 1 <= card <= TOTAL_CARDS:
            taken_cards.add(card)
            card_owners[card] = {"name": user.full_name, "id": user.id}

        await update.effective_message.reply_text(f"ካርቴላ #{card} ተመርጧል።")

        if OWNER_ID:
            count = len(taken_cards)
            winner_80 = int(count * STAKE_ETB * 0.8)
            await context.bot.send_message(
                chat_id=OWNER_ID,
                text=(
                    f"አዲስ ካርቴላ ተመረጠ: #{card}\n"
                    f"ተጫዋች: {user.full_name} (ID: {user.id})\n"
                    f"የገባ ሰው ብዛት: {count}\n"
                    f"የአሸናፊ ሽልማት (80%): {winner_80} ብር\n"
                    f"ሙሉ ቦርድ ለማየት /board ይላኩ።"
                ),
            )
        return

    if msg_type == "user_withdraw_request":
        req_id = uuid.uuid4().hex[:8]
        amount = data.get("amount", 0)
        name = data.get("name", user.full_name)
        player_id = data.get("player_id", str(user.id))
        phone = data.get("phone", "")

        pending_withdrawals[req_id] = {
            "requester_id": user.id,
            "amount": amount,
            "name": name,
            "player_id": player_id,
            "phone": phone,
            "status": "pending",
        }

        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("ፍቃድ ስጥ", callback_data=f"approve:{req_id}"),
                InlineKeyboardButton("ውድቅ አድርግ", callback_data=f"reject:{req_id}"),
            ]
        ])

        if OWNER_ID:
            await context.bot.send_message(
                chat_id=OWNER_ID,
                text=(
                    "አዲስ የተጠቃሚ Withdraw የፍቃድ ጥያቄ\n"
                    f"ስም: {name}\n"
                    f"ID ቁጥር: {player_id}\n"
                    f"Telebirr: {phone}\n"
                    f"መጠን (80%): {amount} ብር"
                ),
                reply_markup=keyboard,
            )

        await update.effective_message.reply_text(
            "የWithdraw ጥያቄዎ ለባለቤቱ ተልኳል። ፍቃድ እስኪሰጥ ይጠብቁ።"
        )
        return

    if msg_type == "owner_withdraw":
        if user.id != OWNER_ID:
            await update.effective_message.reply_text("ይህ አማራጭ ለባለቤቱ ብቻ ነው።")
            return
        amount = data.get("amount", 0)
        phone = data.get("phone", "")
        await update.effective_message.reply_text(
            f"የባለቤት Withdraw ተመዝግቧል።\nTelebirr: {phone}\nመጠን: {amount} ብር"
        )


async def handle_approval_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()

    if query.from_user.id != OWNER_ID:
        await query.edit_message_text("ይህን ውሳኔ መስጠት የሚችለው ባለቤቱ ብቻ ነው።")
        return

    action, req_id = query.data.split(":", 1)
    record = pending_withdrawals.get(req_id)

    if not record or record["status"] != "pending":
        await query.edit_message_text("ይህ ጥያቄ ቀድሞ ተወስኖበታል።")
        return

    if action == "approve":
        record["status"] = "approved"
        await query.edit_message_text(
            f"ፍቃድ ተሰጥቷል\n"
            f"ስም: {record['name']}\n"
            f"ID ቁጥር: {record['player_id']}\n"
            f"Telebirr: {record['phone']}\n"
            f"መጠን: {record['amount']} ብር"
        )
        await context.bot.send_message(
            chat_id=record["requester_id"],
            text=f"የWithdraw ጥያቄዎ ጸድቋል። መጠን: {record['amount']} ብር።",
        )
    else:
        record["status"] = "rejected"
        await query.edit_message_text(
            f"ውድቅ ተደርጓል\n"
            f"ስም: {record['name']}\n"
            f"ID ቁጥር: {record['player_id']}\n"
            f"Telebirr: {record['phone']}\n"
            f"መጠን: {record['amount']} ብር"
        )
        await context.bot.send_message(
            chat_id=record["requester_id"],
            text="የWithdraw ጥያቄዎ ውድቅ ተደርጓል።",
        )


def main() -> None:
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("board", board_cmd))
    app.add_handler(CommandHandler("reset", reset_cmd))
    app.add_handler(MessageHandler(filters.StatusUpdate.WEB_APP_DATA, handle_web_app_data))
    app.add_handler(CallbackQueryHandler(handle_approval_callback, pattern=r"^(approve|reject):"))
    app.run_polling(stop_signals=None)


def _run_bot_in_background() -> None:
    try:
        main()
    except Exception as exc:
        print(f"Bot polling stopped: {exc}")


threading.Thread(target=_run_bot_in_background, daemon=True).start()


if __name__ == "__main__":
    main()
