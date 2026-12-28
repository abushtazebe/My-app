import asyncio
import io
import json
import os
import random
import threading
import time
import uuid
from flask import Flask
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
CALL_INTERVAL_SECONDS = 4  # ቁጥር የሚጠራበት ክፍተት (ሰከንድ)

taken_cards: set[int] = set()
card_owners: dict[int, dict] = {}
player_cartelas: dict[int, list[list[int | str]]] = {}
pending_withdrawals: dict[str, dict] = {}
user_balances: dict[int, int] = {}

round_started_at: float | None = None
reset_task: asyncio.Task | None = None
caller_task: asyncio.Task | None = None
game_running: bool = False
called_numbers: list[int] = []
remaining_numbers: list[int] = []
main_app: Application | None = None

# --- ለRender Web Service ፖርት ማስከፈቻ ---
web_app = Flask(__name__)


@web_app.route("/")
@web_app.route("/health")
def health_check():
    return "Happy Bingo Bot is running", 200


def start_web_server() -> None:
    port = int(os.getenv("PORT", "10000"))
    web_app.run(host="0.0.0.0", port=port, use_reloader=False)


def bingo_letter(num: int) -> str:
    if num <= 15:
        return "B"
    if num <= 30:
        return "I"
    if num <= 45:
        return "N"
    if num <= 60:
        return "G"
    return "O"


def generate_5x5_cartela(seed_num: int | None = None) -> list[list[int | str]]:
    """5x5 የቢንጎ ካርቴላ (B:1-15, I:16-30, N:31-45 + FREE, G:46-60, O:61-75)"""
    rng = random.Random(seed_num) if seed_num is not None else random.Random()
    cols_ranges = [
        range(1, 16),
        range(16, 31),
        range(31, 46),
        range(46, 61),
        range(61, 76),
    ]
    columns = [rng.sample(list(r), 5) for r in cols_ranges]
    grid: list[list[int | str]] = []
    for row_idx in range(5):
        row: list[int | str] = []
        for col_idx in range(5):
            if row_idx == 2 and col_idx == 2:
                row.append("FREE")
            else:
                row.append(columns[col_idx][row_idx])
        grid.append(row)
    return grid


def render_cartela_image(card_no: int, grid: list[list[int | str]]) -> io.BytesIO:
    """5x5 ካርቴላ ምስል (የተጠሩ ቁጥሮች በአረንጓዴ ይደምቃሉ)"""
    cell = 92
    pad = 10
    header_h = 110
    w = 5 * (cell + pad) + pad * 2
    h = header_h + 5 * (cell + pad) + pad * 2

    img = Image.new("RGB", (w, h), "#0f172a")
    draw = ImageDraw.Draw(img)

    draw.text((pad * 2, 22), f"Happy Bingo — ካርቴላ #{card_no}", fill="#f8fafc")
    letters = ["B", "I", "N", "G", "O"]
    for c, ch in enumerate(letters):
        x0 = pad * 2 + c * (cell + pad)
        draw.rounded_rectangle([x0, 62, x0 + cell, 102], radius=8, fill="#2563eb")
        draw.text((x0 + 36, 73), ch, fill="#ffffff")

    called_set = set(called_numbers)
    for r in range(5):
        for c in range(5):
            val = grid[r][c]
            x0 = pad * 2 + c * (cell + pad)
            y0 = header_h + pad + r * (cell + pad)
            x1 = x0 + cell
            y1 = y0 + cell

            if val == "FREE":
                fill = "#d97706"
                txt = "FREE"
            elif val in called_set:
                fill = "#16a34a"
                txt = str(val)
            else:
                fill = "#1e293b"
                txt = str(val)

            draw.rounded_rectangle([x0, y0, x1, y1], radius=10, fill=fill, outline="#64748b", width=2)
            draw.text((x0 + 24, y0 + 36), txt, fill="#ffffff")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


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
    owner_cut = int(count * STAKE_ETB * (1 - PRIZE_RATIO))
    last_call = f"{bingo_letter(called_numbers[-1])}-{called_numbers[-1]}" if called_numbers else "ገና አልተጠራም"
    status = "🟢 እየተጠራ ነው" if game_running else "⏸ ተቋርጧል"

    rem_text = ""
    if round_started_at is not None:
        rem = max(0, int(ROUND_SECONDS - (time.time() - round_started_at)))
        rem_text = f"\n⏳ ቀሪ ጊዜ: {rem // 60}:{rem % 60:02d}"

    return (
        f"🎮 Happy Bingo ቦርድ (1–1000)\n"
        f"ሁኔታ: {status}\n"
        f"📢 የመጨረሻ ጥሪ: {last_call} ({len(called_numbers)}/75)\n"
        f"👥 የሰው ብዛት: {count}\n"
        f"🏆 ሽልማቱ (80%): {prize} ብር | 💼 ባለቤት (20%): {owner_cut} ብር"
        f"{rem_text}\n"
        f"🟥 የተያዘ | ⬛ ክፍት"
    )


def owner_control_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("▶️ ጨዋታ ጀምር (ጥሪ)", callback_data="owner_start_game"),
            InlineKeyboardButton("⏹ አቁም", callback_data="owner_stop_game"),
        ],
        [
            InlineKeyboardButton("📣 ቀጣይ ቁጥር ጥራ", callback_data="owner_call_one"),
            InlineKeyboardButton("🔄 5 ደቂቃ ቆጣሪ", callback_data="owner_start_timer"),
        ],
        [
            InlineKeyboardButton("🗑 Reset ቦርድ", callback_data="owner_reset_now"),
        ],
    ])


async def notify_players_call(num: int) -> None:
    if not main_app:
        return
    label = f"{bingo_letter(num)}-{num}"
    recent = ", ".join(f"{bingo_letter(n)}-{n}" for n in called_numbers[-6:])
    for uid in list(card_owners.values()):
        chat_id = uid.get("id")
        if not chat_id:
            continue
        try:
            await main_app.bot.send_message(
                chat_id=chat_id,
                text=f"📢 የተጠራ ቁጥር: *{label}*\nየቅርብ ጊዜ ጥሪዎች: {recent}",
                parse_mode="Markdown",
            )
        except Exception:
            pass


async def auto_caller_worker() -> None:
    global game_running, remaining_numbers
    try:
        while game_running:
            if not remaining_numbers:
                game_running = False
                if OWNER_ID and main_app:
                    await main_app.bot.send_message(chat_id=OWNER_ID, text="🏁 75ቱም ቁጥሮች ተጠርተው ዙሩ አልቋል።")
                break
            num = remaining_numbers.pop()
            called_numbers.append(num)
            if OWNER_ID and main_app:
                await main_app.bot.send_message(
                    chat_id=OWNER_ID,
                    text=f"📢 ተጠራ: {bingo_letter(num)}-{num} ({len(called_numbers)}/75)",
                )
            await notify_players_call(num)
            await asyncio.sleep(CALL_INTERVAL_SECONDS)
    except asyncio.CancelledError:
        return


async def start_auto_caller() -> None:
    global game_running, remaining_numbers, called_numbers, caller_task
    if not remaining_numbers and not called_numbers:
        remaining_numbers = list(range(1, 76))
        random.shuffle(remaining_numbers)
    elif not remaining_numbers:
        remaining_numbers = [n for n in range(1, 76) if n not in called_numbers]
        random.shuffle(remaining_numbers)

    game_running = True
    if caller_task and not caller_task.done():
        caller_task.cancel()
    caller_task = asyncio.create_task(auto_caller_worker())


async def stop_auto_caller() -> None:
    global game_running, caller_task
    game_running = False
    if caller_task and not caller_task.done():
        caller_task.cancel()


async def perform_reset(notify_owner: bool = True) -> None:
    global round_started_at, called_numbers, remaining_numbers
    await stop_auto_caller()
    taken_cards.clear()
    card_owners.clear()
    player_cartelas.clear()
    called_numbers.clear()
    remaining_numbers = list(range(1, 76))
    random.shuffle(remaining_numbers)
    round_started_at = None

    if notify_owner and OWNER_ID and main_app:
        buf = render_board_image()
        try:
            await main_app.bot.send_photo(
                chat_id=OWNER_ID,
                photo=buf,
                caption="🔄 5 ደቂቃ አልቋል — ቦርዱ በራሱ ታድሶ አዲስ ጀምሯል።\n\n" + board_caption(),
                reply_markup=owner_control_keyboard(),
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
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🎮 Happy Bingo ቦርድ ክፈት", web_app={"url": WEB_APP_URL})],
        [InlineKeyboardButton("🎟 የኔን 5×5 ካርቴላ ስጠኝ", callback_data="get_cartela")],
    ])
    await update.message.reply_text(
        "እንኳን ወደ Happy Bingo በደህና መጡ። ቦርዱን ይክፈቱ ወይም የ5×5 ካርቴላዎን ይውሰዱ።",
        reply_markup=keyboard,
    )


async def play_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await start_cmd(update, context)


async def cartela_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    card_no = 1
    if context.args:
        try:
            card_no = max(1, min(TOTAL_CARDS, int(context.args[0])))
        except ValueError:
            pass
    grid = player_cartelas.get(uid)
    if not grid:
        grid = generate_5x5_cartela(seed_num=uid + card_no)
        player_cartelas[uid] = grid
    buf = render_cartela_image(card_no, grid)
    await update.message.reply_photo(photo=buf, caption=f"🎟 የእርስዎ 5×5 ካርቴላ #{card_no}")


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
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ ፍቃድ ስጥ", callback_data=f"wd_ok:{req_id}"),
            InlineKeyboardButton("❌ ውድቅ አድርግ", callback_data=f"wd_no:{req_id}"),
        ]])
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
        "/start, /play - ቦርድ ክፈት\n/cartela [ቁጥር] - 5×5 ካርቴላ\n/balance - ሂሳብ\n/deposit [ብር] - ተቀማጭ\n/withdraw - ማውጣት\n/history - ታሪክ"
    )


async def board_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if OWNER_ID and update.effective_user.id != OWNER_ID:
        await update.message.reply_text("ይህ ትዕዛዝ ለባለቤቱ ብቻ ነው።")
        return
    await update.message.reply_photo(
        photo=render_board_image(),
        caption=board_caption(),
        reply_markup=owner_control_keyboard(),
    )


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
    uid = query.from_user.id

    if data == "get_cartela":
        grid = player_cartelas.get(uid)
        if not grid:
            grid = generate_5x5_cartela(seed_num=uid)
            player_cartelas[uid] = grid
        buf = render_cartela_image(uid % 1000 or 1, grid)
        await query.message.reply_photo(photo=buf, caption="🎟 የእርስዎ 5×5 ካርቴላ")
        return

    if OWNER_ID and uid != OWNER_ID:
        return

    if data == "owner_start_game":
        ensure_round_timer()
        await start_auto_caller()
        await query.edit_message_caption(
            caption="▶️ ጨዋታው ተጀምሯል — ቁጥር በራሱ እየተጠራ ነው።\n\n" + board_caption(),
            reply_markup=owner_control_keyboard(),
        )
    elif data == "owner_stop_game":
        await stop_auto_caller()
        await query.edit_message_caption(
            caption="⏹ ቁጥር መጥራት ተቋርጧል።\n\n" + board_caption(),
            reply_markup=owner_control_keyboard(),
        )
    elif data == "owner_call_one":
        global remaining_numbers
        if not remaining_numbers:
            remaining_numbers = [n for n in range(1, 76) if n not in called_numbers]
            random.shuffle(remaining_numbers)
        if remaining_numbers:
            num = remaining_numbers.pop()
            called_numbers.append(num)
            await notify_players_call(num)
        await query.edit_message_caption(
            caption="📣 አንድ ቁጥር ተጠርቷል።\n\n" + board_caption(),
            reply_markup=owner_control_keyboard(),
        )
    elif data == "owner_start_timer":
        ensure_round_timer()
        await query.edit_message_caption(
            caption="⏱ የ5 ደቂቃ ቆጣሪ ተጀምሯል።\n\n" + board_caption(),
            reply_markup=owner_control_keyboard(),
        )
    elif data == "owner_reset_now":
        global reset_task
        if reset_task and not reset_task.done():
            reset_task.cancel()
        await perform_reset(notify_owner=False)
        await query.edit_message_caption(
            caption="🗑 ቦርዱ ተሰርዟል።\n\n" + board_caption(),
            reply_markup=owner_control_keyboard(),
        )
    elif data.startswith("wd_ok:"):
        req_id = data.split(":", 1)[1]
        req = pending_withdrawals.pop(req_id, None)
        if req:
            await context.bot.send_message(chat_id=req["user_id"], text=f"✅ {req['amount']} ብር ተፈቅዷል።")
            await query.edit_message_text(f"✅ ተፈቅዷል ({req_id})")
    elif data.startswith("wd_no:"):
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
        grid = generate_5x5_cartela(seed_num=card)
        player_cartelas[user.id] = grid
        ensure_round_timer()

        buf = render_cartela_image(card, grid)
        await update.effective_message.reply_photo(
            photo=buf,
            caption=f"✅ ካርቴላ #{card} ተመዝግቧል። (የ5 ደቂቃ ዙር ጀምሯል)",
        )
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
            kb = InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ ፍቃድ ስጥ", callback_data=f"wd_ok:{req_id}"),
                InlineKeyboardButton("❌ ውድቅ አድርግ", callback_data=f"wd_no:{req_id}"),
            ]])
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
        ("cartela", "Get 5x5 cartela"),
        ("balance", "Check balance"),
        ("deposit", "Deposit money"),
        ("withdraw", "Withdraw money"),
        ("history", "Deposit & withdraw history"),
        ("help", "Get help"),
    ]
    await application.bot.set_my_commands(user_cmds)

    if OWNER_ID:
        owner_cmds = user_cmds + [
            ("board", "Owner 1-1000 board & controls"),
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
    threading.Thread(target=start_web_server, daemon=True).start()

    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("play", play_cmd))
    app.add_handler(CommandHandler("cartela", cartela_cmd))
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
