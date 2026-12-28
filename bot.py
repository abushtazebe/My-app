import asyncio
import io
import json
import os
import time
import uuid
from PIL import Image, ImageDraw
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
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
WEB_APP_URL = os.getenv("WEB_APP_URL", "https://abushtazebe.github.io/my-apps/")

TOTAL_CARDS = 1000
STAKE_ETB = 10
PRIZE_RATIO = 0.8
ROUND_SECONDS = 300  # 5 ደቂቃ

taken_cards: set[int] = set()
card_owners: dict[int, dict] = {}
pending_withdrawals: dict[str, dict] = {}
user_balances: dict[int, int] = {}
round_started_at: float | None = None
reset_task: asyncio.Task | None = None
main_app: Application | None = None


def render_board_image() -> io.BytesIO:
    """20x50 ቁመታዊ፣ ለሞባይል ግልጽ የ1-1000 ቦርድ ምስል"""
    cols = 20
    rows = 50
    cell = 28
    pad = 3
    w = cols * (cell + pad) + pad
    h = rows * (cell + pad) + pad

    img = Image.new("RGB", (w, h), "#0b1120")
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
        fill = "#dc2626" if is_taken else "#1e293b"
        outline = "#f87171" if is_taken else "#475569"
        text_color = "#ffffff" if is_taken else "#e2e8f0"

        draw.rounded_rectangle([x0, y0, x1, y1], radius=4, fill=fill, outline=outline, width=1)
        label = str(num) if num <= 999 else "1K"
        draw.text((x0 + 5, y0 + 8), label, fill=text_color)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def board_caption() -> str:
    count = len(taken_cards)
    prize = int(count * STAKE_ETB * PRIZE_RATIO)
    rem_text = ""
    if round_started_at is not None:
        rem = max(0, int(ROUND_SECONDS - (time.time() - round_started_at)))
        rem_text = f"\n⏳ ቀሪ ጊዜ: {rem // 60}:{rem % 60:02d}"
    return (
        f"🎮 Happy Bingo ቦርድ (1–1000)\n"
        f"👥 የሰው ብዛት: {count}\n"
        f"🏆 ሽልማቱ: {prize} ብር"
        f"{rem_text}\n"
        f"🟥 የተያዘ | ⬛ ክፍት"
    )


async def perform_reset(notify_owner: bool = True) -> None:
    global round_started_at
    taken_cards.clear()
    card_owners.clear()
    round_started_at = None

    if notify_owner and OWNER_ID and main_app:
        buf = render_board_image()
        try:
            await main_app.bot.send_photo(
                chat_id=OWNER_ID,
                photo=buf,
                caption="🔄 5 ደቂቃ አልቋል — ቦርዱ በራሱ ታድሶ አዲስ ጀምሯል።\n\n" + board_caption(),
            )
        except Exception:
            pass


async def auto_reset_worker() -> None:
    try:
        await asyncio.sleep(ROUND_SECONDS)
        await perform_reset(notify_owner=True)
    except asyncio.CancelledError:
        return


def ensure_round_timer() -> None:
    global round_started_at, reset_task
    if round_started_at is None:
        round_started_at = time.time()
    if reset_task is None or reset_task.done():
        reset_task = asyncio.create_task(auto_reset_worker())


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    keyboard = InlineKeyboardMarkup(
        [[InlineKeyboardButton("🎮 Happy Bingo ቦርድ ክፈት", web_app={"url": WEB_APP_URL})]]
    )
    await update.message.reply_text(
        "እንኳን ወደ Happy Bingo በደህና መጡ። ቦርዱን ለመክፈት ከታች ያለውን ቁልፍ ይጫኑ።",
        reply_markup=keyboard,
    )


async def play_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await start_cmd(update, context)


async def balance_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    bal = user_balances.get(uid, 0)
    await update.message.reply_text(f"💰 የአሁኑ ቀሪ ሂሳብዎ: {bal} ብር")


async def deposit_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    amount = 10
    if context.args:
        try:
            amount = max(1, int(context.args[0]))
        except ValueError:
            pass
    user_balances[uid] = user_balances.get(uid, 0) + amount
    await update.message.reply_text(f"✅ {amount} ብር ተመዝግቧል። ቀሪ ሂሳብ: {user_balances[uid]} ብር")


async def withdraw_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    req_id = uuid.uuid4().hex[:8]
    amount = int(len(taken_cards) * STAKE_ETB * PRIZE_RATIO)
    pending_withdrawals[req_id] = {
        "user_id": user.id,
        "name": user.first_name or "Player",
        "amount": amount,
    }
    await update.message.reply_text(f"📤 የWithdraw ጥያቄ ተልኳል (መለያ: {req_id}፣ መጠን: {amount} ብር)።")
    if OWNER_ID:
        kb = InlineKeyboardMarkup(
            [[
                InlineKeyboardButton("✅ ፍቃድ ስጥ", callback_data=f"wd_ok:{req_id}"),
                InlineKeyboardButton("❌ ውድቅ አድርግ", callback_data=f"wd_no:{req_id}"),
            ]]
        )
        await context.bot.send_message(
            chat_id=OWNER_ID,
            text=f"💳 Withdraw ጥያቄ\nተጫዋች: {user.first_name} ({user.id})\nመጠን: {amount} ብር",
            reply_markup=kb,
        )


async def history_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    await update.message.reply_text(
        f"📜 ታሪክ\nቀሪ ሂሳብ: {user_balances.get(uid, 0)} ብር\nየተያዙ ካርቴላዎች ብዛት: {len(taken_cards)}"
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "/start, /play - ቦርድ ክፈት\n/balance - ሂሳብ\n/deposit [ብር] - ተቀማጭ\n/withdraw - ማውጣት\n/history - ታሪክ"
    )


async def board_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if OWNER_ID and update.effective_user.id != OWNER_ID:
        await update.message.reply_text("ይህ ትዕዛዝ ለባለቤቱ ብቻ ነው።")
        return
    kb = InlineKeyboardMarkup(
        [[
            InlineKeyboardButton("🔄 5 ደቂቃ ቆጣሪ ጀምር", callback_data="owner_start_timer"),
            InlineKeyboardButton("🗑 አሁኑኑ Reset አድርግ", callback_data="owner_reset_now"),
        ]]
    )
    await update.message.reply_photo(photo=render_board_image(), caption=board_caption(), reply_markup=kb)


async def reset_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if OWNER_ID and update.effective_user.id != OWNER_ID:
        await update.message.reply_text("ይህ ትዕዛዝ ለባለቤቱ ብቻ ነው።")
        return
    global reset_task
    if reset_task and not reset_task.done():
        reset_task.cancel()
    await perform_reset(notify_owner=False)
    await update.message.reply_text("✅ ቦርዱ ተሰርዟል። አዲስ ዙር ዝግጁ ነው።")


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    data = query.data or ""

    if data == "owner_start_timer" and query.from_user.id == OWNER_ID:
        ensure_round_timer()
        await query.edit_message_caption(caption="⏱ የ5 ደቂቃ ቆጣሪ ተጀምሯል።\n\n" + board_caption())
    elif data == "owner_reset_now" and query.from_user.id == OWNER_ID:
        global reset_task
        if reset_task and not reset_task.done():
            reset_task.cancel()
        await perform_reset(notify_owner=False)
        await query.edit_message_caption(caption="🗑 ቦርዱ ተሰርዟል።\n\n" + board_caption())
    elif data.startswith("wd_ok:") and query.from_user.id == OWNER_ID:
        req_id = data.split(":", 1)[1]
        req = pending_withdrawals.pop(req_id, None)
        if req:
            await context.bot.send_message(chat_id=req["user_id"], text=f"✅ {req['amount']} ብር ተፈቅዷል።")
            await query.edit_message_text(f"✅ ተፈቅዷል ({req_id})")
    elif data.startswith("wd_no:") and query.from_user.id == OWNER_ID:
        req_id = data.split(":", 1)[1]
        pending_withdrawals.pop(req_id, None)
        await query.edit_message_text(f"❌ ውድቅ ተደርጓል ({req_id})")


async def web_app_data_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    raw = update.effective_message.web_app_data.data
    try:
        payload = json.loads(raw)
    except Exception:
        return

    msg_type = payload.get("type")
    user = update.effective_user

    if msg_type == "select_card":
        card = int(payload.get("card", 0))
        if card < 1 or card > TOTAL_CARDS:
            return
        if card in taken_cards:
            await update.effective_message.reply_text(f"⚠️ ካርቴላ #{card} ቀድሞ ተይዟል።")
            return
        taken_cards.add(card)
        card_owners[card] = {"name": user.first_name, "id": user.id}
        ensure_round_timer()
        await update.effective_message.reply_text(f"✅ ካርቴላ #{card} ተመዝግቧል። (የ5 ደቂቃ ዙር ጀምሯል)")
        if OWNER_ID:
            await context.bot.send_message(
                chat_id=OWNER_ID,
                text=f"🎟 አዲስ ካርቴላ: #{card} በ {user.first_name} ({user.id}) | ጠቅላላ: {len(taken_cards)}",
            )

    elif msg_type == "user_withdraw_request":
        amount = int(payload.get("amount", 0))
        phone = str(payload.get("phone", "")).strip()
        req_id = uuid.uuid4().hex[:8]
        pending_withdrawals[req_id] = {"user_id": user.id, "amount": amount, "phone": phone}
        await update.effective_message.reply_text(f"📤 Withdraw ጥያቄ ለባለቤቱ ተልኳል ({amount} ብር)።")
        if OWNER_ID:
            kb = InlineKeyboardMarkup(
                [[
                    InlineKeyboardButton("✅ ፍቃድ ስጥ", callback_data=f"wd_ok:{req_id}"),
                    InlineKeyboardButton("❌ ውድቅ አድርግ", callback_data=f"wd_no:{req_id}"),
                ]]
            )
            await context.bot.send_message(
                chat_id=OWNER_ID,
                text=f"💳 Withdraw\nስም: {user.first_name} ({user.id})\nስልክ: {phone}\nመጠን: {amount} ብር",
                reply_markup=kb,
            )


async def post_init(application: Application) -> None:
    global main_app
    main_app = application

    user_cmds = [
        ("start", "Start Happy Bingo"),
        ("play", "Play Bingo"),
        ("balance", "Check balance"),
        ("deposit", "Deposit money"),
        ("withdraw", "Withdraw money"),
        ("history", "Deposit & withdraw history"),
        ("help", "Get help"),
    ]
    await application.bot.set_my_commands(user_cmds)

    if OWNER_ID:
        owner_cmds = user_cmds + [
            ("board", "Owner 1-1000 board & timer"),
            ("reset", "Reset board immediately"),
        ]
        try:
            await application.bot.set_my_commands(
                owner_cmds,
                scope={"type": "chat", "chat_id": OWNER_ID},
            )
        except Exception:
            pass


def main() -> None:
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("play", play_cmd))
    app.add_handler(CommandHandler("balance", balance_cmd))
    app.add_handler(CommandHandler("deposit", deposit_cmd))
    app.add_handler(CommandHandler("withdraw", withdraw_cmd))
    app.add_handler(CommandHandler("history", history_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("board", board_cmd))
    app.add_handler(CommandHandler("reset", reset_cmd))

    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.StatusUpdate.WEB_APP_DATA, web_app_data_handler))

    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
