import os
import sqlite3
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlencode

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:
    psycopg = None

from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
    WebAppInfo,
)
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.environ.get("ADMIN_ID", "0"))
GAME_URL = os.environ.get(
    "GAME_URL", "https://abushtazebe.github.io/My-app/"
).strip()
INSTRUCTION_IMAGE_URL = os.environ.get(
    "INSTRUCTION_IMAGE_URL",
    "https://abushtazebe.github.io/My-app/full_zig_rule.png",
).strip()
TELEBIRR_NAME = os.environ.get("TELEBIRR_NAME", "").strip()
TELEBIRR_PHONE = os.environ.get("TELEBIRR_PHONE", "").strip()
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
DB_PATH = os.environ.get("DB_PATH", "fast_bingo.db")

PRIZE_SHARE = 0.80
OWNER_SHARE = 0.20


class HealthHandler(BaseHTTPRequestHandler):
    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format, *args):
        return


def start_health_server():
    port = int(os.environ.get("PORT", "10000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()


def is_postgres() -> bool:
    return bool(DATABASE_URL and psycopg is not None)


def get_conn():
    if is_postgres():
        return psycopg.connect(DATABASE_URL, row_factory=dict_row)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_conn() as conn:
        if is_postgres():
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id BIGINT PRIMARY KEY,
                    full_name TEXT NOT NULL DEFAULT '',
                    phone TEXT NOT NULL DEFAULT '',
                    play_balance DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    withdrawable_balance DOUBLE PRECISION NOT NULL DEFAULT 0.0
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS transactions (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    tx_type TEXT NOT NULL,
                    method TEXT NOT NULL DEFAULT '',
                    amount DOUBLE PRECISION NOT NULL,
                    status TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS round_winners (
                    round_id TEXT PRIMARY KEY,
                    winner_user_id BIGINT NOT NULL,
                    prize_amount DOUBLE PRECISION NOT NULL,
                    owner_share DOUBLE PRECISION NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
        else:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY,
                    full_name TEXT NOT NULL DEFAULT '',
                    phone TEXT NOT NULL DEFAULT '',
                    play_balance REAL NOT NULL DEFAULT 0.0,
                    withdrawable_balance REAL NOT NULL DEFAULT 0.0
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    tx_type TEXT NOT NULL,
                    method TEXT NOT NULL DEFAULT '',
                    amount REAL NOT NULL,
                    status TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS round_winners (
                    round_id TEXT PRIMARY KEY,
                    winner_user_id INTEGER NOT NULL,
                    prize_amount REAL NOT NULL,
                    owner_share REAL NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
        conn.commit()


def ensure_user(user_id: int):
    sql = (
        "INSERT INTO users (user_id) VALUES (%s) ON CONFLICT (user_id) DO NOTHING"
        if is_postgres()
        else "INSERT OR IGNORE INTO users (user_id) VALUES (?)"
    )
    with get_conn() as conn:
        conn.execute(sql, (user_id,))
        conn.commit()


def get_user(user_id: int):
    ensure_user(user_id)
    sql = (
        "SELECT * FROM users WHERE user_id = %s"
        if is_postgres()
        else "SELECT * FROM users WHERE user_id = ?"
    )
    with get_conn() as conn:
        return conn.execute(sql, (user_id,)).fetchone()


def get_balance(user_id: int) -> dict:
    user = get_user(user_id)
    play_bal = float(user["play_balance"])
    win_bal = float(user["withdrawable_balance"])
    return {
        "play_balance": play_bal,
        "withdrawable_balance": win_bal,
        "total_balance": play_bal + win_bal,
    }


def add_tx(
    user_id: int,
    tx_type: str,
    amount: float,
    status: str,
    method: str = "",
    note: str = "",
) -> int:
    now_str = datetime.now().strftime("%d/%m/%Y %H:%M")
    with get_conn() as conn:
        if is_postgres():
            row = conn.execute(
                """
                INSERT INTO transactions (user_id, tx_type, method, amount, status, note, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (user_id, tx_type, method, amount, status, note, now_str),
            ).fetchone()
            tx_id = int(row["id"])
        else:
            cur = conn.execute(
                """
                INSERT INTO transactions (user_id, tx_type, method, amount, status, note, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (user_id, tx_type, method, amount, status, note, now_str),
            )
            tx_id = int(cur.lastrowid)
        conn.commit()
        return tx_id


def deduct_stake(user_id: int, stake: float) -> bool:
    if stake <= 0:
        return False
    with get_conn() as conn:
        user = get_user(user_id)
        play_bal = float(user["play_balance"])
        win_bal = float(user["withdrawable_balance"])
        if play_bal + win_bal < stake:
            return False

        from_play = min(play_bal, stake)
        remaining = stake - from_play
        from_win = min(win_bal, remaining)

        upd = (
            """
            UPDATE users
            SET play_balance = play_balance - %s,
                withdrawable_balance = withdrawable_balance - %s
            WHERE user_id = %s
            """
            if is_postgres()
            else """
            UPDATE users
            SET play_balance = play_balance - ?,
                withdrawable_balance = withdrawable_balance - ?
            WHERE user_id = ?
            """
        )
        conn.execute(upd, (from_play, from_win, user_id))
        conn.commit()
    add_tx(user_id, "stake", stake, "approved", method="GAME", note=f"room_{stake}")
    return True


def record_real_winner(
    round_id: str,
    winner_user_id: int,
    total_pot: float,
    called_numbers: list[int],
    cartela_numbers: list[int],
    winning_pattern: set[int],
) -> dict:
    """
    እውነተኛ አሸናፊ (Real Winner) ማረጋገጫ፦
    1) የውሸት አሸናፊ (false winner) ሙሉ በሙሉ ይከለከላል።
    2) በ round_id መሠረት በአንድ ዙር አንድ ጊዜ ብቻ ይመዘገባል (ድግግሞሽ የለም)።
    3) ሁሉም የአሸናፊ ቁጥሮች በተጠሩ ቁጥሮች ውስጥ መኖራቸውን ያረጋግጣል።
    4) 80% ሽልማት ለአሸናፊው withdrawable_balance፣ 20% ለባለቤት ይመዘገባል።
    """
    called_set = set(called_numbers)
    cartela_set = set(cartela_numbers)
    if not winning_pattern or not winning_pattern.issubset(cartela_set):
        return {"ok": False, "reason": "invalid_pattern"}
    if not winning_pattern.issubset(called_set):
        return {"ok": False, "reason": "uncalled_numbers"}
    if total_pot <= 0:
        return {"ok": False, "reason": "empty_pot"}

    prize = round(total_pot * PRIZE_SHARE, 2)
    owner_cut = round(total_pot * OWNER_SHARE, 2)
    now_str = datetime.now().strftime("%d/%m/%Y %H:%M")

    ensure_user(winner_user_id)
    with get_conn() as conn:
        if is_postgres():
            inserted = conn.execute(
                """
                INSERT INTO round_winners (round_id, winner_user_id, prize_amount, owner_share, created_at)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (round_id) DO NOTHING
                RETURNING round_id
                """,
                (round_id, winner_user_id, prize, owner_cut, now_str),
            ).fetchone()
            if not inserted:
                return {"ok": False, "reason": "duplicate_round_winner"}

            conn.execute(
                """
                UPDATE users
                SET withdrawable_balance = withdrawable_balance + %s
                WHERE user_id = %s
                """,
                (prize, winner_user_id),
            )
        else:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO round_winners (round_id, winner_user_id, prize_amount, owner_share, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (round_id, winner_user_id, prize, owner_cut, now_str),
            )
            if cur.rowcount == 0:
                return {"ok": False, "reason": "duplicate_round_winner"}

            conn.execute(
                """
                UPDATE users
                SET withdrawable_balance = withdrawable_balance + ?
                WHERE user_id = ?
                """,
                (prize, winner_user_id),
            )
        conn.commit()

    add_tx(
        winner_user_id,
        "win",
        prize,
        "approved",
        method="REAL_WINNER",
        note=f"round:{round_id}",
    )
    if ADMIN_ID:
        add_tx(
            ADMIN_ID,
            "owner_share",
            owner_cut,
            "approved",
            method="REAL_WINNER",
            note=f"round:{round_id}",
        )
    return {
        "ok": True,
        "round_id": round_id,
        "winner_user_id": winner_user_id,
        "prize": prize,
        "owner_share": owner_cut,
    }


def decide_transaction(tx_id: int, approved: bool) -> dict:
    select_sql = (
        "SELECT * FROM transactions WHERE id = %s"
        if is_postgres()
        else "SELECT * FROM transactions WHERE id = ?"
    )
    with get_conn() as conn:
        tx = conn.execute(select_sql, (tx_id,)).fetchone()
        if not tx or tx["status"] != "pending":
            return {"ok": False, "reason": "already_processed"}

        user_id = int(tx["user_id"])
        amount = float(tx["amount"])
        tx_type = tx["tx_type"]
        ensure_user(user_id)

        if not approved:
            upd = (
                "UPDATE transactions SET status = 'rejected' WHERE id = %s"
                if is_postgres()
                else "UPDATE transactions SET status = 'rejected' WHERE id = ?"
            )
            conn.execute(upd, (tx_id,))
            conn.commit()
            return {
                "ok": True,
                "status": "rejected",
                "user_id": user_id,
                "amount": amount,
                "tx_type": tx_type,
            }

        if tx_type == "deposit":
            add_sql = (
                "UPDATE users SET play_balance = play_balance + %s WHERE user_id = %s"
                if is_postgres()
                else "UPDATE users SET play_balance = play_balance + ? WHERE user_id = ?"
            )
            conn.execute(add_sql, (amount, user_id))
        elif tx_type == "withdraw":
            bal = get_balance(user_id)
            if bal["withdrawable_balance"] < amount:
                return {"ok": False, "reason": "insufficient_balance"}
            sub_sql = (
                "UPDATE users SET withdrawable_balance = withdrawable_balance - %s WHERE user_id = %s"
                if is_postgres()
                else "UPDATE users SET withdrawable_balance = withdrawable_balance - ? WHERE user_id = ?"
            )
            conn.execute(sub_sql, (amount, user_id))

        done_sql = (
            "UPDATE transactions SET status = 'approved' WHERE id = %s"
            if is_postgres()
            else "UPDATE transactions SET status = 'approved' WHERE id = ?"
        )
        conn.execute(done_sql, (tx_id,))
        conn.commit()
        return {
            "ok": True,
            "status": "approved",
            "user_id": user_id,
            "amount": amount,
            "tx_type": tx_type,
        }


def build_game_url(room: int, balance: float, user_id: int) -> str:
    sep = "&" if "?" in GAME_URL else "?"
    query = urlencode({"room": room, "balance": f"{balance:.2f}", "user_id": user_id})
    return f"{GAME_URL}{sep}{query}"


async def post_init(app: Application):
    await app.bot.set_my_commands([
        BotCommand("play", "Play"),
        BotCommand("balance", "Balance"),
        BotCommand("deposit", "Deposit"),
        BotCommand("withdraw", "Withdraw"),
        BotCommand("history", "History"),
        BotCommand("instructions", "Instruction"),
        BotCommand("register", "Register"),
    ])


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ensure_user(update.effective_user.id)
    await update.message.reply_text(
        "🎉 *እንኳን ወደ Super Fast Bingo በደህና መጡ!*\n\n"
        "ከታች ያለውን *Menu* በመንካት 7ቱን አማራጮች ይጠቀሙ።",
        parse_mode="Markdown",
    )


async def cmd_register(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ensure_user(update.effective_user.id)
    context.user_data["state"] = "awaiting_reg_name"
    await update.message.reply_text(
        "📝 *ምዝገባ (Register)*\n\nእባክዎ ሙሉ ስምዎን ያስገቡ፦",
        parse_mode="Markdown",
    )


async def cmd_play(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    bal = get_balance(user_id)
    total_bal = bal["total_balance"]

    rows = []
    if total_bal >= 10:
        url_10 = build_game_url(10, total_bal, user_id)
        rows.append([InlineKeyboardButton("🎮 PLAY | 10 ብር", web_app=WebAppInfo(url=url_10))])
    if total_bal >= 50:
        url_50 = build_game_url(50, total_bal, user_id)
        rows.append([InlineKeyboardButton("Super Fast Bingo | 50 ብር", web_app=WebAppInfo(url=url_50))])

    if not rows:
        await update.message.reply_text(
            f"❌ ለመጫወት በቂ ሂሳብ የለዎትም (ጠቅላላ ሂሳብ፡ *{total_bal:.2f} ETB*)።\n"
            "እባክዎ መጀመሪያ `/deposit` በመጠቀም ሂሳብ ይሙሉ።",
            parse_mode="Markdown",
        )
        return

    await update.message.reply_text(
        "🕹️ *PLAY IN:*\nChoose a room to join the game:",
        reply_markup=InlineKeyboardMarkup(rows),
        parse_mode="Markdown",
    )


async def cmd_balance(update: Update, context: ContextTypes.DEFAULT_TYPE):
    bal = get_balance(update.effective_user.id)
    await update.message.reply_text(
        f"💰 ጠቅላላ ሂሳብ : {bal['total_balance']:.2f} ETB\n"
        f"────────────────────\n"
        f"🎮 ለጨዋታ ብቻ : {bal['play_balance']:.2f} ETB\n"
        f"+\n"
        f"✅ የሚወጣ : {bal['withdrawable_balance']:.2f} ETB\n\n"
        f"⚠️ ማሳሰቢያ : ማውጣት የሚችሉት በጨዋታ ያሸነፉትን ገንዘብ ብቻ ነው::"
    )


async def cmd_deposit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ensure_user(update.effective_user.id)
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("TELE BIRR", callback_data="dep_method_TELE BIRR"),
    ]])
    info_lines = []
    if TELEBIRR_NAME:
        info_lines.append(f"ስም፦ *{TELEBIRR_NAME}*")
    if TELEBIRR_PHONE:
        info_lines.append(f"ስልክ፦ `{TELEBIRR_PHONE}`")
    info_block = ("\n" + "\n".join(info_lines) + "\n") if info_lines else ""

    await update.message.reply_text(
        f"💳 የማስገቢያ መንገድ ይምረጡ (Select Deposit Method)\n{info_block}\n"
        "እባክዎ ሂሳብ ለመሙላት TELE BIRR ይምረጡ:",
        reply_markup=keyboard,
        parse_mode="Markdown",
    )


async def cmd_withdraw(update: Update, context: ContextTypes.DEFAULT_TYPE):
    bal = get_balance(update.effective_user.id)
    if bal["withdrawable_balance"] <= 0:
        await update.message.reply_text(
            "📥 *ገንዘብ ያውጡ (Withdraw Funds)*\n\n"
            "❌ የሚወጣ ሂሳብ የለዎትም (0.00 ETB)። በጨዋታ ያሸነፉትን ገንዘብ ብቻ ነው ማውጣት የሚችሉት::",
            parse_mode="Markdown",
        )
        return
    context.user_data["state"] = "awaiting_withdraw_amount"
    await update.message.reply_text(
        f"📥 *ገንዘብ ያውጡ (Withdraw Funds)*\n"
        f"የሚወጣ ሂሳብ፡ *{bal['withdrawable_balance']:.2f} ETB*\n\n"
        f"እባክዎ የሚያወጡትን የገንዘብ መጠን ያስገቡ (Enter amount to withdraw):",
        parse_mode="Markdown",
    )


async def cmd_history(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    sql = (
        "SELECT tx_type, amount, status, created_at FROM transactions WHERE user_id = %s ORDER BY id DESC LIMIT 10"
        if is_postgres()
        else "SELECT tx_type, amount, status, created_at FROM transactions WHERE user_id = ? ORDER BY id DESC LIMIT 10"
    )
    with get_conn() as conn:
        rows = conn.execute(sql, (user_id,)).fetchall()

    today = datetime.now().strftime("%d/%m/%Y")
    if not rows:
        await update.message.reply_text(
            f"📜 የክፍያ ታሪክ ({today})\n──────────────────────────\n🏜️ ምንም ታሪክ የለም::"
        )
        return

    lines = [f"📜 የክፍያ ታሪክ ({today})", "──────────────────────────"]
    for r in rows:
        lines.append(
            f"• {r['tx_type'].upper()} | {float(r['amount']):.2f} ETB | {r['status']} ({r['created_at']})"
        )
    await update.message.reply_text("\n".join(lines))


async def cmd_instructions(update: Update, context: ContextTypes.DEFAULT_TYPE):
    caption = (
        "ℹ️ የጨዋታ ህጎች (Game Rules)\n\n"
        "ጨዋታውን ለማሸነፍ ሙሉ ዚግ (Full Zig) ቀድሞ ማግኘት\n"
        "💰 ከአንድ በላይ አሸናፊ ካለ ድርሻ ገንዘቡን ይከፋፈላሉ"
    )
    if INSTRUCTION_IMAGE_URL:
        try:
            await update.message.reply_photo(
                photo=INSTRUCTION_IMAGE_URL,
                caption=caption,
            )
            return
        except Exception:
            pass
    await update.message.reply_text(caption)


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data

    if data.startswith("dep_method_"):
        method = data.replace("dep_method_", "", 1)
        context.user_data["state"] = "awaiting_dep_amount"
        context.user_data["dep_method"] = method
        details = []
        if TELEBIRR_NAME:
            details.append(f"ስም፦ *{TELEBIRR_NAME}*")
        if TELEBIRR_PHONE:
            details.append(f"ስልክ፦ `{TELEBIRR_PHONE}`")
        details_text = ("\n" + "\n".join(details) + "\n") if details else ""

        await query.edit_message_text(
            f"💳 *{method}* ተመርጧል።{details_text}\n"
            "እባክዎ የሚሞሉትን የገንዘብ መጠን (በብር) ያስገቡ (ለምሳሌ፡ 100)፦",
            parse_mode="Markdown",
        )
        return

    if data.startswith(("adm_dep_ok_", "adm_dep_no_", "adm_wd_ok_", "adm_wd_no_")):
        if query.from_user.id != ADMIN_ID:
            await query.answer("ይህ አዝራር ለአድሚን ብቻ ነው።", show_alert=True)
            return

        parts = data.split("_")
        decision = parts[2]
        tx_id = int(parts[3])
        approved = decision == "ok"
        res = decide_transaction(tx_id, approved)

        if not res["ok"]:
            await query.edit_message_text(f"⚠️ ይህ ጥያቄ አልተሳካም ({res['reason']})።")
            return

        status_label = "ጸድቋል ✅" if approved else "ውድቅ ተደርጓል ❌"
        await query.edit_message_text(f"ትዕዛዝ #{tx_id} {status_label}")
        await context.bot.send_message(
            res["user_id"],
            f"የ *{res['amount']:.2f} ETB* ({res['tx_type']}) ጥያቄዎ {status_label}።",
            parse_mode="Markdown",
        )


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    state = context.user_data.get("state")
    text = (update.message.text or "").strip()
    user_id = update.effective_user.id

    if state == "awaiting_reg_name":
        context.user_data["reg_name"] = text
        context.user_data["state"] = "awaiting_reg_phone"
        await update.message.reply_text("📱 እባክዎ የTelebirr ስልክ ቁጥርዎን ያስገቡ፦")
        return

    if state == "awaiting_reg_phone":
        name = context.user_data.get("reg_name", "")
        ensure_user(user_id)
        sql = (
            "UPDATE users SET full_name = %s, phone = %s WHERE user_id = %s"
            if is_postgres()
            else "UPDATE users SET full_name = ?, phone = ? WHERE user_id = ?"
        )
        with get_conn() as conn:
            conn.execute(sql, (name, text, user_id))
            conn.commit()
        context.user_data.clear()
        await update.message.reply_text(f"✅ ምዝገባዎ ተጠናቋል!\nስም፦ {name}\nስልክ፦ {text}")
        return

    if state == "awaiting_dep_amount":
        try:
            amount = float(text)
            if amount <= 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("⚠️ እባክዎ ትክክለኛ ቁጥር ያስገቡ (ለምሳሌ፡ 100)።")
            return

        context.user_data["dep_amount"] = amount
        context.user_data["state"] = "awaiting_dep_receipt"
        await update.message.reply_text(
            f"🧾 የ *{amount:.2f} ETB* Telebirr Transaction ID / Reference ቁጥር ወይም የክፍያ ማስታወሻ ያስገቡ፦",
            parse_mode="Markdown",
        )
        return

    if state == "awaiting_dep_receipt":
        amount = float(context.user_data.get("dep_amount", 0.0))
        method = context.user_data.get("dep_method", "TELE BIRR")
        receipt_note = text[:200]
        tx_id = add_tx(user_id, "deposit", amount, "pending", method=method, note=receipt_note)
        context.user_data.clear()

        await update.message.reply_text(
            f"⏳ የ *{amount:.2f} ETB* ({method}) ጥያቄዎ (#{tx_id}) ከደረሰኝ ጋር ተልኳል። አድሚን ሲያረጋግጠው ሂሳብዎ ይጨምራል።",
            parse_mode="Markdown",
        )
        if ADMIN_ID:
            kb = InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ አጽድቅ", callback_data=f"adm_dep_ok_{tx_id}"),
                InlineKeyboardButton("❌ ውድቅ አድርግ", callback_data=f"adm_dep_no_{tx_id}"),
            ]])
            await context.bot.send_message(
                ADMIN_ID,
                f"💳 *አዲስ የዲፖዚት ጥያቄ #{tx_id}*\n"
                f"ተጠቃሚ ID፦ `{user_id}`\n"
                f"ዘዴ፦ {method}\n"
                f"መጠን፦ *{amount:.2f} ETB*\n"
                f"ደረሰኝ/Ref፦ `{receipt_note}`",
                reply_markup=kb,
                parse_mode="Markdown",
            )
        return

    if state == "awaiting_withdraw_amount":
        try:
            amount = float(text)
            if amount <= 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("⚠️ እባክዎ ትክክለኛ ቁጥር ያስገቡ።")
            return

        bal = get_balance(user_id)
        if amount > bal["withdrawable_balance"]:
            await update.message.reply_text(
                f"❌ ማውጣት የሚችሉት ከፍተኛ መጠን *{bal['withdrawable_balance']:.2f} ETB* ብቻ ነው።",
                parse_mode="Markdown",
            )
            return

        user = get_user(user_id)
        tx_id = add_tx(user_id, "withdraw", amount, "pending", method="PAYOUT")
        context.user_data.clear()

        await update.message.reply_text(
            f"⏳ የ *{amount:.2f} ETB* የማውጣት ጥያቄዎ (#{tx_id}) ለአድሚን ተልኳል።",
            parse_mode="Markdown",
        )
        if ADMIN_ID:
            kb = InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ አጽድቅ", callback_data=f"adm_wd_ok_{tx_id}"),
                InlineKeyboardButton("❌ ውድቅ አድርግ", callback_data=f"adm_wd_no_{tx_id}"),
            ]])
            await context.bot.send_message(
                ADMIN_ID,
                f"📥 *አዲስ የማውጣት ጥያቄ #{tx_id}*\nተጠቃሚ ID፦ `{user_id}`\nስልክ፦ `{user['phone']}`\nመጠን፦ *{amount:.2f} ETB*",
                reply_markup=kb,
                parse_mode="Markdown",
            )


def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN environment variable is missing.")
    start_health_server()
    init_db()
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("register", cmd_register))
    app.add_handler(CommandHandler("play", cmd_play))
    app.add_handler(CommandHandler("balance", cmd_balance))
    app.add_handler(CommandHandler("deposit", cmd_deposit))
    app.add_handler(CommandHandler("withdraw", cmd_withdraw))
    app.add_handler(CommandHandler("history", cmd_history))
    app.add_handler(CommandHandler("instructions", cmd_instructions))

    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
