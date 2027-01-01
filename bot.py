import json
import logging
import os
import re
import sqlite3
import threading
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse, urlunparse

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
    WebAppInfo,
)
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("fast_bingo_bot")

BOT_TOKEN = os.environ.get("BOT_TOKEN", "YOUR_BOT_TOKEN_HERE").strip()
DEFAULT_MINI_APP_URL = "https://abushtazebe.github.io/my-apps/index.html"
RAW_MINI_APP_URL = os.environ.get("MINI_APP_URL", DEFAULT_MINI_APP_URL).strip()
API_PUBLIC_URL = os.environ.get("API_PUBLIC_URL", "").strip().rstrip("/")
TELEGRAM_NAME = os.environ.get("TELEGRAM_NAME", "Fast Bingo Owner").strip()
TELEGRAM_PHONE = os.environ.get("TELEGRAM_PHONE", "").strip()
ONE_LINE_IMAGE_URL = os.environ.get("ONE_LINE_IMAGE_URL", "").strip()
FULL_HOUSE_IMAGE_URL = os.environ.get("FULL_HOUSE_IMAGE_URL", "").strip()
PORT = int(os.environ.get("PORT", "10000"))

CHAPA_SECRET_KEY = os.environ.get("CHAPA_SECRET_KEY", "").strip()
CHAPA_CALLBACK_URL = os.environ.get("CHAPA_CALLBACK_URL", "").strip()


def parse_int_env(name: str, default: int = 0) -> int:
    raw = os.environ.get(name, str(default)).strip()
    try:
        return int(raw)
    except ValueError:
        return default


def parse_admin_ids(owner_id: int) -> set[int]:
    admins: set[int] = set()
    if owner_id:
        admins.add(owner_id)
    raw = os.environ.get("ADMIN_IDS", "")
    for part in raw.split(","):
        cleaned = part.strip()
        if cleaned.isdigit():
            admins.add(int(cleaned))
    return admins


def normalize_mini_app_url(url: str) -> str:
    cleaned = (url or DEFAULT_MINI_APP_URL).strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return DEFAULT_MINI_APP_URL
    path = parsed.path or "/"
    if path == "/":
        path = "/index.html"
    elif not path.endswith("/") and "." not in path.rsplit("/", 1)[-1]:
        path = f"{path}/index.html"
    elif path.endswith("/"):
        path = f"{path}index.html"
    return urlunparse(
        (parsed.scheme, parsed.netloc, path, parsed.params, parsed.query, "")
    )


OWNER_ID = parse_int_env("OWNER_ID", 0)
ADMIN_IDS = parse_admin_ids(OWNER_ID)
MINI_APP_URL = normalize_mini_app_url(RAW_MINI_APP_URL)
CHAPA_RETURN_URL = os.environ.get("CHAPA_RETURN_URL", MINI_APP_URL).strip()

if not ADMIN_IDS:
    logger.warning("OWNER_ID / ADMIN_IDS is empty; admin alerts will not be delivered.")

db_lock = threading.Lock()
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
cur.execute(
    """
    CREATE TABLE IF NOT EXISTS transactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        tx_type TEXT NOT NULL,
        amount INTEGER NOT NULL,
        status TEXT NOT NULL,
        note TEXT DEFAULT ''
    )
    """
)
cur.execute(
    """
    CREATE TABLE IF NOT EXISTS used_refs (
        ref_code TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL,
        payer_id TEXT DEFAULT '',
        amount INTEGER NOT NULL,
        tx_id INTEGER NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """
)
try:
    cur.execute("ALTER TABLE used_refs ADD COLUMN payer_id TEXT DEFAULT ''")
except sqlite3.OperationalError:
    pass

cur.execute(
    """
    CREATE TABLE IF NOT EXISTS locked_cards (
        room INTEGER NOT NULL,
        card INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'locked',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (room, card)
    )
    """
)
cur.execute(
    """
    CREATE TABLE IF NOT EXISTS chapa_payments (
        tx_ref TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL,
        amount INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        checkout_url TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        verified_at TIMESTAMP
    )
    """
)
cur.execute("INSERT OR IGNORE INTO owner_wallet (id, balance) VALUES (1, 0)")
conn.commit()


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


def is_owner(user_id: int) -> bool:
    return bool(OWNER_ID and user_id == OWNER_ID)


def parse_positive_amount(text: str) -> int | None:
    match = re.search(r"\d+", text or "")
    if not match:
        return None
    val = int(match.group(0))
    return val if val > 0 else None


def normalize_phone(text: str) -> str | None:
    digits = re.sub(r"[^\d+]", "", (text or "").strip())
    if digits.startswith("+251"):
        digits = "0" + digits[4:]
    elif digits.startswith("251") and len(digits) == 12:
        digits = "0" + digits[3:]
    if re.fullmatch(r"09\d{8}", digits) or re.fullmatch(r"07\d{8}", digits):
        return digits
    return None


def normalize_ref_code(raw: str) -> str | None:
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "", (raw or "").strip().upper())
    return cleaned if len(cleaned) >= 4 else None


def normalize_payer_id(raw: str) -> str | None:
    phone = normalize_phone(raw)
    if phone:
        return phone
    cleaned = re.sub(r"[^A-Za-z0-9_* -]", "", (raw or "").strip().upper()).strip()
    if len(cleaned) >= 3 and re.search(r"[A-Za-z0-9]", cleaned):
        return cleaned
    return None


def parse_deposit_inputs(raw_text: str) -> tuple[int | None, str | None, str | None]:
    tokens = [t.strip() for t in (raw_text or "").split() if t.strip()]
    if not tokens:
        return None, None, None

    amount = parse_positive_amount(tokens[0])
    if amount is None:
        return None, None, None

    ref_code: str | None = None
    payer_id: str | None = None

    for tok in tokens[1:]:
        phone = normalize_phone(tok)
        if phone and payer_id is None:
            payer_id = phone
            continue
        candidate_ref = normalize_ref_code(tok)
        if candidate_ref and ref_code is None:
            ref_code = candidate_ref
            continue
        candidate_id = normalize_payer_id(tok)
        if candidate_id and payer_id is None:
            payer_id = candidate_id

    return amount, ref_code, payer_id


def is_ref_used(ref_code: str) -> bool:
    with db_lock:
        cur.execute("SELECT 1 FROM used_refs WHERE ref_code = ?", (ref_code,))
        return cur.fetchone() is not None


def claim_ref_unique(
    ref_code: str, user_id: int, amount: int, tx_id: int, payer_id: str = ""
) -> bool:
    with db_lock:
        try:
            cur.execute(
                """
                INSERT INTO used_refs (ref_code, user_id, payer_id, amount, tx_id)
                VALUES (?, ?, ?, ?, ?)
                """,
                (ref_code, int(user_id), str(payer_id or ""), int(amount), int(tx_id)),
            )
            conn.commit()
            return True
        except sqlite3.IntegrityError:
            conn.rollback()
            return False


def clear_user_flows(context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("awaiting_deposit_amount", None)
    context.user_data.pop("awaiting_withdraw_phone", None)
    context.user_data.pop("awaiting_withdraw_amount", None)
    context.user_data.pop("withdraw_phone", None)


def log_tx(user_id: int, tx_type: str, amount: int, status: str, note: str = "") -> int:
    with db_lock:
        cur.execute(
            "INSERT INTO transactions (user_id, tx_type, amount, status, note) VALUES (?, ?, ?, ?, ?)",
            (user_id, tx_type, int(amount), status, note),
        )
        conn.commit()
        return int(cur.lastrowid)


def get_tx_row(tx_id: int) -> tuple[int, int, str, str] | None:
    with db_lock:
        cur.execute(
            "SELECT user_id, amount, status, note FROM transactions WHERE id = ?",
            (tx_id,),
        )
        row = cur.fetchone()
        if not row:
            return None
        return int(row[0]), int(row[1]), str(row[2]), str(row[3] or "")


def extract_payer_id_from_note(note: str) -> str:
    match = re.search(r"payer=([^|]+)", note or "")
    return match.group(1).strip() if match else "NONE"


def update_tx_status(tx_id: int, status: str, note_append: str = "") -> None:
    with db_lock:
        if note_append:
            cur.execute(
                """
                UPDATE transactions
                SET status = ?,
                    note = CASE WHEN note = '' THEN ? ELSE note || ' | ' || ? END
                WHERE id = ?
                """,
                (status, note_append, note_append, tx_id),
            )
        else:
            cur.execute("UPDATE transactions SET status = ? WHERE id = ?", (status, tx_id))
        conn.commit()


def ensure_user(user_id: int) -> None:
    with db_lock:
        cur.execute(
            "INSERT OR IGNORE INTO users (user_id, balance, total_deposited) VALUES (?, 0, 0)",
            (user_id,),
        )
        conn.commit()


def get_balance(user_id: int) -> int:
    ensure_user(user_id)
    with db_lock:
        cur.execute("SELECT balance FROM users WHERE user_id = ?", (user_id,))
        row = cur.fetchone()
        return int(row[0]) if row else 0


def add_deposit_balance(user_id: int, amount: int) -> int:
    ensure_user(user_id)
    amt = int(amount)
    with db_lock:
        cur.execute(
            """
            UPDATE users
            SET balance = MAX(0, balance + ?),
                total_deposited = MAX(0, total_deposited + ?)
            WHERE user_id = ?
            """,
            (amt, max(0, amt), user_id),
        )
        conn.commit()
    return get_balance(user_id)


def add_win_balance(user_id: int, amount: int) -> int:
    ensure_user(user_id)
    amt = max(0, int(amount))
    with db_lock:
        cur.execute(
            "UPDATE users SET balance = MAX(0, balance + ?) WHERE user_id = ?",
            (amt, user_id),
        )
        conn.commit()
    return get_balance(user_id)


def deduct_balance(user_id: int, amount: int) -> tuple[bool, int]:
    amt = int(amount)
    with db_lock:
        cur.execute(
            "INSERT OR IGNORE INTO users (user_id, balance, total_deposited) VALUES (?, 0, 0)",
            (user_id,),
        )
        cur.execute("SELECT balance FROM users WHERE user_id = ?", (user_id,))
        row = cur.fetchone()
        current = int(row[0]) if row else 0
        if current < amt:
            conn.commit()
            return False, current
        new_bal = max(0, current - amt)
        cur.execute("UPDATE users SET balance = ? WHERE user_id = ?", (new_bal, user_id))
        conn.commit()
        return True, new_bal


def get_owner_balance() -> int:
    with db_lock:
        cur.execute("SELECT balance FROM owner_wallet WHERE id = 1")
        row = cur.fetchone()
        return int(row[0]) if row else 0


def add_owner_balance(amount: int) -> int:
    with db_lock:
        cur.execute("SELECT balance FROM owner_wallet WHERE id = 1")
        row = cur.fetchone()
        current = int(row[0]) if row else 0
        new_bal = max(0, current + int(amount))
        cur.execute("UPDATE owner_wallet SET balance = ? WHERE id = 1", (new_bal,))
        conn.commit()
    return new_bal


def lock_card(room: int, card: int, user_id: int) -> tuple[bool, int | None]:
    with db_lock:
        cur.execute(
            "SELECT user_id FROM locked_cards WHERE room = ? AND card = ?",
            (int(room), int(card)),
        )
        row = cur.fetchone()
        if row:
            existing_user = int(row[0])
            if existing_user != int(user_id):
                return False, existing_user
            return True, existing_user
        cur.execute(
            "INSERT INTO locked_cards (room, card, user_id, status) VALUES (?, ?, ?, 'locked')",
            (int(room), int(card), int(user_id)),
        )
        conn.commit()
        return True, int(user_id)


def release_card_lock(room: int, card: int, user_id: int | None = None) -> None:
    with db_lock:
        if user_id is None:
            cur.execute(
                "DELETE FROM locked_cards WHERE room = ? AND card = ?",
                (int(room), int(card)),
            )
        else:
            cur.execute(
                "DELETE FROM locked_cards WHERE room = ? AND card = ? AND user_id = ?",
                (int(room), int(card), int(user_id)),
            )
        conn.commit()


def list_locked_cards(room: int) -> list[dict]:
    with db_lock:
        cur.execute(
            "SELECT card, user_id, status FROM locked_cards WHERE room = ? ORDER BY card ASC",
            (int(room),),
        )
        rows = cur.fetchall()
        return [{"card": int(r[0]), "user_id": int(r[1]), "status": str(r[2])} for r in rows]


def save_chapa_payment(tx_ref: str, user_id: int, amount: int, checkout_url: str) -> None:
    with db_lock:
        cur.execute(
            """
            INSERT OR REPLACE INTO chapa_payments (tx_ref, user_id, amount, status, checkout_url)
            VALUES (?, ?, ?, 'pending', ?)
            """,
            (tx_ref, int(user_id), int(amount), checkout_url),
        )
        conn.commit()


def get_chapa_payment(tx_ref: str) -> tuple[int, int, str] | None:
    with db_lock:
        cur.execute(
            "SELECT user_id, amount, status FROM chapa_payments WHERE tx_ref = ?",
            (tx_ref,),
        )
        row = cur.fetchone()
        if not row:
            return None
        return int(row[0]), int(row[1]), str(row[2])


def mark_chapa_payment_success(tx_ref: str) -> bool:
    with db_lock:
        cur.execute("SELECT status FROM chapa_payments WHERE tx_ref = ?", (tx_ref,))
        row = cur.fetchone()
        if not row or str(row[0]) == "success":
            return False
        cur.execute(
            """
            UPDATE chapa_payments
            SET status = 'success', verified_at = CURRENT_TIMESTAMP
            WHERE tx_ref = ?
            """,
            (tx_ref,),
        )
        conn.commit()
        return True


def chapa_initialize_payment(
    user_id: int, amount: int, tx_ref: str, phone: str = ""
) -> tuple[bool, str]:
    if not CHAPA_SECRET_KEY:
        return False, "CHAPA_SECRET_KEY በRender Environment Variables ላይ አልተዋቀረም።"

    payload: dict = {
        "amount": str(int(amount)),
        "currency": "ETB",
        "tx_ref": tx_ref,
        "email": f"user{user_id}@fastbingo.local",
        "first_name": "FastBingo",
        "last_name": str(user_id),
        "return_url": CHAPA_RETURN_URL,
        "customization": {
            "title": "Fast Bingo",
            "description": f"Deposit {amount} ETB",
        },
    }
    if phone:
        payload["phone_number"] = phone
    if CHAPA_CALLBACK_URL:
        payload["callback_url"] = CHAPA_CALLBACK_URL

    req = urllib.request.Request(
        "https://api.chapa.co/v1/transaction/initialize",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {CHAPA_SECRET_KEY}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        checkout_url = ((data.get("data") or {}).get("checkout_url") or "").strip()
        if data.get("status") == "success" and checkout_url:
            return True, checkout_url
        return False, str(data.get("message") or "Chapa checkout ሊንክ መፍጠር አልተቻለም።")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore")
        return False, f"Chapa HTTP {exc.code}: {body[:200]}"
    except Exception as exc:
        return False, str(exc)


def chapa_verify_payment(tx_ref: str) -> tuple[bool, dict]:
    if not CHAPA_SECRET_KEY:
        return False, {"error": "missing_key"}
    req = urllib.request.Request(
        f"https://api.chapa.co/v1/transaction/verify/{tx_ref}",
        headers={"Authorization": f"Bearer {CHAPA_SECRET_KEY}"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        tx_data = data.get("data") or {}
        ok = data.get("status") == "success" and tx_data.get("status") == "success"
        return ok, tx_data
    except Exception as exc:
        return False, {"error": str(exc)}


def build_approval_message(amount: int, new_bal: int) -> str:
    if amount == 10:
        room_hint = "ከታች ካለው ሜኑ **Play በ 10 ብር**ን ብቻ መርጠው ይጫወቱ።"
    elif amount == 50:
        room_hint = "ከታች ካለው ሜኑ **Super Fast Bingo በ 50 ብር**ን ብቻ መርጠው ይጫወቱ።"
    elif amount < 50:
        room_hint = "ከታች ካለው ሜኑ **Play በ 10 ብር**ን ይጠቀሙ።"
    else:
        room_hint = "ከታች ካለው ሜኑ **Super Fast Bingo በ 50 ብር** ወይም **Play በ 10 ብር** መምረጥ ይችላሉ።"

    return (
        f"ተረጋግጧል! የ **{amount} ብር** Deposit ተጸድቋል።\n"
        f"አዲስ ባላንስዎ: **{new_bal} ብር**።\n"
        f"{room_hint}"
    )


def build_mini_app_url(user_id: int, bal: int, room: int, rule: str) -> str:
    sep = "&" if "?" in MINI_APP_URL else "?"
    base = f"{MINI_APP_URL}{sep}room={room}&rule={rule}&uid={user_id}&bal={bal}"
    if API_PUBLIC_URL:
        base = f"{base}&api={API_PUBLIC_URL}"
    if is_owner(user_id):
        owner_bal = get_owner_balance()
        return f"{base}&role=owner&owner=1&owner_bal={owner_bal}"
    return base


def build_main_menu(user_id: int) -> ReplyKeyboardMarkup:
    bal = get_balance(user_id)
    rows = [
        [
            KeyboardButton(
                "Play በ 10 ብር",
                web_app=WebAppInfo(url=build_mini_app_url(user_id, bal, 10, "1line")),
            ),
            KeyboardButton(
                "Super Fast Bingo በ 50 ብር",
                web_app=WebAppInfo(url=build_mini_app_url(user_id, bal, 50, "full")),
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
    if is_owner(user_id):
        rows.append([KeyboardButton("Owner Balance")])

    return ReplyKeyboardMarkup(
        rows,
        resize_keyboard=True,
        input_field_placeholder="",
    )


async def notify_admins(context: ContextTypes.DEFAULT_TYPE, text: str, reply_markup=None) -> None:
    for admin_id in ADMIN_IDS:
        try:
            await context.bot.send_message(
                chat_id=admin_id,
                text=text,
                parse_mode="Markdown",
                reply_markup=reply_markup,
            )
        except Exception as exc:
            logger.warning("Failed to notify admin %s: %s", admin_id, exc)


async def start_chapa_checkout(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    amount: int,
    phone: str = "",
) -> None:
    if not update.message or not update.effective_user:
        return
    user_id = update.effective_user.id
    tx_ref = f"FB-{user_id}-{uuid.uuid4().hex[:10].upper()}"
    ok, result = chapa_initialize_payment(user_id, amount, tx_ref, phone=phone)
    if not ok:
        await update.message.reply_text(
            f"Chapa ክፍያ ሊንክ መፍጠር አልተቻለም:\n`{result}`",
            parse_mode="Markdown",
            reply_markup=build_main_menu(user_id),
        )
        return

    save_chapa_payment(tx_ref, user_id, amount, result)
    tx_id = log_tx(user_id, "deposit", amount, "chapa_pending", f"tx_ref={tx_ref}")
    keyboard = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("💳 በChapa ክፈል", url=result)],
            [InlineKeyboardButton("🔄 ክፍያ አረጋግጥ", callback_data=f"chapa_chk:{tx_ref}")],
        ]
    )
    await update.message.reply_text(
        f"የ **{amount} ብር** Chapa ክፍያ ሊንክ ተዘጋጅቷል (#{tx_id})።\n"
        f"• Ref: `{tx_ref}`\n"
        f"ከከፈሉ በኋላ **🔄 ክፍያ አረጋግጥ** ወይም `/verify {tx_ref}` ይጠቀሙ።",
        parse_mode="Markdown",
        reply_markup=keyboard,
    )


async def verify_and_credit_chapa(
    context: ContextTypes.DEFAULT_TYPE,
    tx_ref: str,
    requester_id: int,
) -> tuple[bool, str]:
    record = get_chapa_payment(tx_ref)
    if not record:
        return False, f"Ref `{tx_ref}` በመዝገብ አልተገኘም።"
    user_id, amount, status = record
    if not is_admin(requester_id) and requester_id != user_id:
        return False, "ይህን Ref የማረጋገጥ ፈቃድ የለዎትም።"
    if status == "success":
        bal = get_balance(user_id)
        return True, f"Ref `{tx_ref}` ቀደም ብሎ ተረጋግጧል። ባላንስ: **{bal} ብር**"

    ok, tx_data = chapa_verify_payment(tx_ref)
    if not ok:
        reason = tx_data.get("error") or tx_data.get("status") or "pending"
        return False, f"ክፍያው አልተረጋገጠም (`{reason}`)።"

    paid_amount = parse_positive_amount(str(tx_data.get("amount", amount))) or amount
    tx_id = log_tx(user_id, "deposit", paid_amount, "chapa_verified", f"tx_ref={tx_ref}")
    if not claim_ref_unique(tx_ref, user_id, paid_amount, tx_id, payer_id="CHAPA"):
        return False, f"Ref `{tx_ref}` ቀደም ብሎ ጥቅም ላይ ውሏል።"

    mark_chapa_payment_success(tx_ref)
    new_bal = add_deposit_balance(user_id, paid_amount)
    msg = build_approval_message(paid_amount, new_bal)
    try:
        await context.bot.send_message(
            chat_id=user_id,
            text=msg,
            parse_mode="Markdown",
            reply_markup=build_main_menu(user_id),
        )
    except Exception as exc:
        logger.warning("Failed to notify user %s after chapa verify: %s", user_id, exc)

    await notify_admins(
        context,
        f"Chapa Verified: User `{user_id}` +{paid_amount} ብር (Ref: `{tx_ref}`) -> Bal: **{new_bal} ብር**",
    )
    return True, msg


async def send_deposit_request(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    amount: int,
    ref_code: str | None,
    payer_id: str | None,
    raw_note: str,
) -> None:
    if not update.message or not update.effective_user:
        return
    user = update.effective_user
    full_name = user.full_name or "ተጫዋች"

    if ref_code and is_ref_used(ref_code):
        await update.message.reply_text(
            f"የTelebirr Ref ኮድ `{ref_code}` ቀደም ብሎ ጥቅም ላይ ውሏል። እንደገና ማስገባት አይቻልም።",
            parse_mode="Markdown",
            reply_markup=build_main_menu(user.id),
        )
        return

    payer_tag = payer_id or "NONE"
    note_parts = [raw_note]
    if ref_code:
        note_parts.append(f"ref={ref_code}")
    note_parts.append(f"payer={payer_tag}")
    note = " | ".join(p for p in note_parts if p)
    tx_id = log_tx(user.id, "deposit", amount, "pending", note)

    await update.message.reply_text(
        f"የ **{amount} ብር** Telebirr Deposit ጥያቄዎ (#{tx_id}) ተልኳል።\n"
        f"• Ref: `{ref_code or 'አልተገባም'}`\n"
        f"• Telebirr ID/ስልክ: `{payer_tag}`\n"
        f"ባለቤቱ በቴሌብር ID ፍለጋ አረጋግጦ ሲያጸድቅ ባላንስዎ ይዘምናል።",
        parse_mode="Markdown",
        reply_markup=build_main_menu(user.id),
    )

    ref_tag = ref_code or "NONE"
    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ አጽድቅ", callback_data=f"dep_ok:{tx_id}:{ref_tag}"),
                InlineKeyboardButton("❌ አትቀበል", callback_data=f"dep_no:{tx_id}:{ref_tag}"),
            ]
        ]
    )
    msg = (
        f"አዲስ Telebirr Deposit ጥያቄ (#{tx_id})\n"
        f"• Telebirr Search ID/ስልክ: `{payer_tag}`\n"
        f"• Ref ኮድ: `{ref_tag}`\n"
        f"• መጠን: **{amount} ብር**\n"
        f"• ስም: {full_name}\n"
        f"• Telegram ID: `{user.id}`\n\n"
        f"በቴሌብር Search ውስጥ `{payer_tag}`ን አስገብተው ያረጋግጡ።"
    )
    await notify_admins(context, msg, reply_markup=keyboard)


async def submit_withdraw_request(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    phone: str,
    amount: int,
) -> None:
    if not update.message or not update.effective_user:
        return
    user = update.effective_user
    full_name = user.full_name or "ተጫዋች"

    ok, rem_bal = deduct_balance(user.id, amount)
    if not ok:
        await update.message.reply_text(
            f"ባላንስ በቂ አይደለም (አሁን: **{rem_bal} ብር**፣ የተጠየቀው: **{amount} ብር**)።",
            parse_mode="Markdown",
            reply_markup=build_main_menu(user.id),
        )
        return

    tx_id = log_tx(user.id, "withdraw", amount, "pending", f"phone={phone}")
    await update.message.reply_text(
        f"የ **Withdraw** ጥያቄዎ (#{tx_id}) ተልኳል!\n"
        f"• ስልክ: `{phone}`\n"
        f"• መጠን: **{amount} ብር**\n"
        f"• ቀሪ ባላንስ: **{rem_bal} ብር**",
        parse_mode="Markdown",
        reply_markup=build_main_menu(user.id),
    )

    admin_msg = (
        f"አዲስ Withdraw ጥያቄ (#{tx_id})\n"
        f"• ስም: {full_name}\n"
        f"• ID: `{user.id}`\n"
        f"• ስልክ: `{phone}`\n"
        f"• መጠን: **{amount} ብር**\n"
        f"• ቀሪ ባላንስ: **{rem_bal} ብር**\n\n"
        f"ለማጽደቅ: `/approve_withdraw {user.id} {amount}`\n"
        f"ለመመለስ: `/reject_withdraw {user.id} {amount}`"
    )
    await notify_admins(context, admin_msg)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    user_id = update.effective_user.id
    ensure_user(user_id)
    clear_user_flows(context)
    await update.message.reply_text(
        "እንኳን ወደ **Fast Bingo** በደህና መጡ!",
        parse_mode="Markdown",
        reply_markup=build_main_menu(user_id),
    )


async def chapa_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    clear_user_flows(context)
    if not context.args:
        await update.message.reply_text(
            "አጠቃቀም: `/chapa 50` (ወይም `/chapa 50 0912345678`)",
            parse_mode="Markdown",
        )
        return
    amount = parse_positive_amount(context.args[0])
    if amount is None:
        await update.message.reply_text("ትክክለኛ የብር መጠን ያስገቡ (ለምሳሌ `/chapa 50`)።")
        return
    phone = normalize_phone(context.args[1]) if len(context.args) > 1 else ""
    await start_chapa_checkout(update, context, amount, phone=phone or "")


async def verify_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    if not context.args:
        await update.message.reply_text("አጠቃቀም: `/verify FB-...`", parse_mode="Markdown")
        return
    tx_ref = normalize_ref_code(context.args[0])
    if not tx_ref:
        await update.message.reply_text("ትክክለኛ የChapa Ref ያስገቡ።")
        return
    ok, msg = await verify_and_credit_chapa(context, tx_ref, update.effective_user.id)
    await update.message.reply_text(
        msg,
        parse_mode="Markdown",
        reply_markup=build_main_menu(update.effective_user.id) if ok else None,
    )


async def deposit_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    clear_user_flows(context)
    if not context.args:
        context.user_data["awaiting_deposit_amount"] = True
        await update.message.reply_text(
            "ለራስ-ሰር Chapa ክፍያ መጠን ያስገቡ (ለምሳሌ `50`) ወይም Telebirr Ref (`50 FT123456 0912345678`)።",
            parse_mode="Markdown",
        )
        return
    raw_input = " ".join(context.args)
    amount, ref_code, payer_id = parse_deposit_inputs(raw_input)
    if amount is None:
        await update.message.reply_text(
            "እባክዎ ትክክለኛ መጠን፣ Ref እና Telebirr ID/ስልክ ያስገቡ (ለምሳሌ `50 FT123456 0912345678`)።",
            parse_mode="Markdown",
        )
        return

    if ref_code is None and payer_id is None and CHAPA_SECRET_KEY:
        await start_chapa_checkout(update, context, amount)
        return

    await send_deposit_request(
        update, context, amount, ref_code, payer_id, f"cmd={raw_input}"
    )


async def menu_text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    raw_text = (update.message.text or "").strip()
    norm = raw_text.lower()
    user_id = update.effective_user.id
    bal = get_balance(user_id)

    if norm == "balance":
        clear_user_flows(context)
        await update.message.reply_text(
            f"የእርስዎ **Fast Bingo** ባላንስ: **{bal} ብር**\nID: `{user_id}`",
            parse_mode="Markdown",
            reply_markup=build_main_menu(user_id),
        )
    elif norm == "owner balance":
        clear_user_flows(context)
        if not is_owner(user_id):
            return
        owner_bal = get_owner_balance()
        await update.message.reply_text(
            f"የባለቤት ባላንስ: **{owner_bal} ብር**\nለማውጣት: `/owner_withdraw AMOUNT`",
            parse_mode="Markdown",
            reply_markup=build_main_menu(user_id),
        )
    elif norm == "deposit (telebirr)":
        clear_user_flows(context)
        context.user_data["awaiting_deposit_amount"] = True
        phone_text = f"`{TELEGRAM_PHONE}`" if TELEGRAM_PHONE else "ከባለቤቱ ያረጋግጡ"
        chapa_line = (
            "• **በChapa (ራስ-ሰር):** የብር መጠን ብቻ ይጻፉ (ለምሳሌ `50`)።\n"
            if CHAPA_SECRET_KEY
            else ""
        )
        await update.message.reply_text(
            f"Deposit\n"
            f"{chapa_line}"
            f"• **በTelebirr:** ወደ {phone_text} (**{TELEGRAM_NAME}**) ይላኩና "
            f"**መጠን + Ref + ID/ስልክ** ይጻፉ (ለምሳሌ `50 FT123456 0912345678`)።\n"
            f"• IDዎ: `{user_id}`",
            parse_mode="Markdown",
            reply_markup=build_main_menu(user_id),
        )
    elif norm == "withdraw":
        clear_user_flows(context)
        if bal <= 0:
            await update.message.reply_text(
                f"ለWithdraw የሚበቃ ባላንስ የለዎትም (አሁን: **{bal} ብር**)።",
                parse_mode="Markdown",
                reply_markup=build_main_menu(user_id),
            )
            return
        context.user_data["awaiting_withdraw_phone"] = True
        await update.message.reply_text(
            f"Telebirr Withdraw\n"
            f"የሚቀበሉበትን የTelebirr ስልክ ቁጥር ያስገቡ (ለምሳሌ `0912345678`)።\n"
            f"• ያለዎት ባላንስ: **{bal} ብር**",
            parse_mode="Markdown",
            reply_markup=build_main_menu(user_id),
        )
    elif norm == "instruction":
        clear_user_flows(context)
        rules_text = (
            "Fast Bingo የአጫወት ህጎች\n"
            "• **Play በ 10 ብር:** **1 መስመር ዝግ** (አግድም፣ አቀባዊ ወይም ሰያፍ)\n"
            "• **Super Fast Bingo በ 50 ብር:** **ሙሉ ዝግ** (የካርቴላውን 25 ቁጥሮች በሙሉ መዝጋት)"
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
    elif context.user_data.get("awaiting_withdraw_phone"):
        phone = normalize_phone(raw_text)
        if not phone:
            await update.message.reply_text(
                "ትክክለኛ የTelebirr ስልክ ቁጥር ያስገቡ (ለምሳሌ `0912345678` ወይም `0712345678`)።",
                parse_mode="Markdown",
            )
            return
        context.user_data.pop("awaiting_withdraw_phone", None)
        context.user_data["withdraw_phone"] = phone
        context.user_data["awaiting_withdraw_amount"] = True
        await update.message.reply_text(
            f"ስልክ ተመዝግቧል (`{phone}`)። አሁን የሚወጣውን የብር መጠን ያስገቡ (ባላንስ: **{bal} ብር**)።",
            parse_mode="Markdown",
        )
    elif context.user_data.get("awaiting_withdraw_amount"):
        amount = parse_positive_amount(raw_text)
        if amount is None:
            await update.message.reply_text("ትክክለኛ የብር መጠን ያስገቡ (ለምሳሌ `50` ወይም `100`)።")
            return
        if amount > bal:
            await update.message.reply_text(
                f"የሚወጣው መጠን ከባላንስዎ (**{bal} ብር**) መብለጥ የለበትም። እንደገና ያስገቡ።",
                parse_mode="Markdown",
            )
            return
        phone = str(context.user_data.get("withdraw_phone", ""))
        clear_user_flows(context)
        await submit_withdraw_request(update, context, phone, amount)
    elif context.user_data.get("awaiting_deposit_amount"):
        amount, ref_code, payer_id = parse_deposit_inputs(raw_text)
        if amount is None:
            await update.message.reply_text(
                "እባክዎ መጠን (ለምሳሌ `50`) ወይም Ref እና የቴሌብር ID/ስልክ ያስገቡ።",
                parse_mode="Markdown",
            )
            return
        clear_user_flows(context)
        if ref_code is None and payer_id is None and CHAPA_SECRET_KEY:
            await start_chapa_checkout(update, context, amount)
            return
        await send_deposit_request(
            update, context, amount, ref_code, payer_id, f"raw={raw_text}"
        )


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.from_user or not query.data:
        return

    if query.data.startswith("chapa_chk:"):
        tx_ref = query.data.split(":", 1)[1].strip()
        await query.answer("በChapa በማረጋገጥ ላይ...")
        ok, msg = await verify_and_credit_chapa(context, tx_ref, query.from_user.id)
        if ok:
            await query.edit_message_text(f"✅ ተረጋግጧል! Ref: `{tx_ref}`", parse_mode="Markdown")
        else:
            await query.message.reply_text(msg, parse_mode="Markdown")
        return

    if not is_admin(query.from_user.id):
        await query.answer("የአድሚን ፈቃድ የለዎትም።", show_alert=True)
        return

    await query.answer()
    parts = query.data.split(":")
    if len(parts) != 3:
        return
    action, tx_str, ref_tag = parts
    try:
        tx_id = int(tx_str)
    except ValueError:
        return

    tx_row = get_tx_row(tx_id)
    if not tx_row:
        return
    target_id, amount, current_status, note = tx_row
    payer_tag = extract_payer_id_from_note(note)
    approver_id = query.from_user.id

    if current_status != "pending":
        await query.edit_message_text(
            f"ይህ ጥያቄ (#{tx_id}) ቀደም ብሎ `{current_status}` ሆኗል።",
            parse_mode="Markdown",
        )
        return

    if action == "dep_ok":
        if ref_tag != "NONE":
            claimed = claim_ref_unique(
                ref_tag,
                target_id,
                amount,
                tx_id,
                payer_id="" if payer_tag == "NONE" else payer_tag,
            )
            if not claimed:
                update_tx_status(tx_id, "duplicate_ref", f"admin={approver_id}")
                await query.edit_message_text(
                    f"ተከልክሏል! Ref `{ref_tag}` ቀደም ብሎ ጥቅም ላይ ውሏል (#{tx_id})።",
                    parse_mode="Markdown",
                )
                return

        new_bal = add_deposit_balance(target_id, amount)
        update_tx_status(tx_id, "approved", f"admin={approver_id}")
        await query.edit_message_text(
            f"ጸድቋል (#{tx_id}, ref=`{ref_tag}`, ID=`{payer_tag}`, በ `{approver_id}`)! User `{target_id}` +{amount} ብር → ባላንስ **{new_bal} ብር**",
            parse_mode="Markdown",
        )
        await context.bot.send_message(
            chat_id=target_id,
            text=build_approval_message(amount, new_bal),
            parse_mode="Markdown",
            reply_markup=build_main_menu(target_id),
        )
    elif action == "dep_no":
        update_tx_status(tx_id, "rejected", f"admin={approver_id}")
        await query.edit_message_text(
            f"ተቀባይነት አላገኘም (#{tx_id}, ID=`{payer_tag}`, በ `{approver_id}`) — User `{target_id}`, {amount} ብር",
            parse_mode="Markdown",
        )
        await context.bot.send_message(
            chat_id=target_id,
            text="ክፍያው አልተረጋገጠም። እባክዎ የቴሌብር ID እና መልዕክትዎን ያረጋግጡ።",
            reply_markup=build_main_menu(target_id),
        )


async def approve(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user or not is_admin(update.effective_user.id):
        return
    try:
        target_id = int(context.args[0])
        amount = int(context.args[1])
        if amount <= 0:
            raise ValueError()
        ref_code = normalize_ref_code(context.args[2]) if len(context.args) > 2 else None
        payer_id = normalize_payer_id(context.args[3]) if len(context.args) > 3 else None
        tx_id = log_tx(
            target_id,
            "deposit",
            amount,
            "pending",
            f"cmd_admin={update.effective_user.id} | payer={payer_id or 'NONE'}",
        )
        if ref_code and not claim_ref_unique(
            ref_code, target_id, amount, tx_id, payer_id=payer_id or ""
        ):
            update_tx_status(tx_id, "duplicate_ref", f"cmd_admin={update.effective_user.id}")
            await update.message.reply_text(
                f"Ref `{ref_code}` ቀደም ብሎ ጥቅም ላይ ውሏል።",
                parse_mode="Markdown",
            )
            return
        new_bal = add_deposit_balance(target_id, amount)
        update_tx_status(tx_id, "approved", f"cmd_admin={update.effective_user.id}")
        await update.message.reply_text(
            f"ተጸድቋል (#{tx_id})! User `{target_id}` አዲስ ባላንስ: **{new_bal} ብር**",
            parse_mode="Markdown",
        )
        await context.bot.send_message(
            chat_id=target_id,
            text=build_approval_message(amount, new_bal),
            parse_mode="Markdown",
            reply_markup=build_main_menu(target_id),
        )
    except Exception:
        await update.message.reply_text(
            "አጠቃቀም: `/approve USER_ID AMOUNT [REF] [PAYER_ID]`", parse_mode="Markdown"
        )


async def approve_withdraw(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user or not is_admin(update.effective_user.id):
        return
    try:
        target_id = int(context.args[0])
        amount = int(context.args[1])
        if amount <= 0:
            raise ValueError()
        log_tx(
            target_id, "withdraw", amount, "approved", f"cmd_admin={update.effective_user.id}"
        )
        await update.message.reply_text(
            f"Withdraw ተጸድቋል! User `{target_id}` — **{amount} ብር** ተልኳል።",
            parse_mode="Markdown",
        )
        await context.bot.send_message(
            chat_id=target_id,
            text=f"የ **{amount} ብር** Withdraw ጥያቄዎ ተጸድቆ በቴሌብር ተልኳል።",
            parse_mode="Markdown",
            reply_markup=build_main_menu(target_id),
        )
    except Exception:
        await update.message.reply_text(
            "አጠቃቀም: `/approve_withdraw USER_ID AMOUNT`", parse_mode="Markdown"
        )


async def reject_withdraw(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user or not is_admin(update.effective_user.id):
        return
    try:
        target_id = int(context.args[0])
        amount = int(context.args[1])
        if amount <= 0:
            raise ValueError()
        new_bal = add_deposit_balance(target_id, amount)
        log_tx(
            target_id,
            "withdraw",
            amount,
            "rejected_refunded",
            f"cmd_admin={update.effective_user.id}",
        )
        await update.message.reply_text(
            f"Withdraw ተመልሷል! User `{target_id}` **{amount} ብር** ተመልሶለታል (ባላንስ: **{new_bal} ብር**)",
            parse_mode="Markdown",
        )
        await context.bot.send_message(
            chat_id=target_id,
            text=f"የ **{amount} ብር** Withdraw ጥያቄዎ አልተሳካም፤ ገንዘቡ ወደ ባላንስዎ ተመልሷል (አዲስ ባላንስ: **{new_bal} ብር**).",
            parse_mode="Markdown",
            reply_markup=build_main_menu(target_id),
        )
    except Exception:
        await update.message.reply_text(
            "አጠቃቀም: `/reject_withdraw USER_ID AMOUNT`", parse_mode="Markdown"
        )


async def owner_withdraw(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user or not is_owner(update.effective_user.id):
        return
    try:
        amount = int(context.args[0])
        current = get_owner_balance()
        if amount <= 0 or amount > current:
            await update.message.reply_text(
                f"በቂ የባለቤት ባላንስ የለም። አሁን ያለው: **{current} ብር**",
                parse_mode="Markdown",
            )
            return
        new_bal = add_owner_balance(-amount)
        log_tx(update.effective_user.id, "owner_withdraw", amount, "approved", "cmd")
        await update.message.reply_text(
            f"የባለቤት Withdraw ተመዝግቧል: **-{amount} ብር**\nቀሪ የባለቤት ባላንስ: **{new_bal} ብር**",
            parse_mode="Markdown",
        )
    except Exception:
        await update.message.reply_text(
            "አጠቃቀም: `/owner_withdraw AMOUNT`", parse_mode="Markdown"
        )


async def webapp_data_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.web_app_data or not update.effective_user:
        return
    user_id = update.effective_user.id
    try:
        payload = json.loads(update.message.web_app_data.data)
    except Exception:
        return

    msg_type = payload.get("type")

    if msg_type in ("select_card", "lock_card", "confirm_card"):
        room = int(payload.get("room", 10))
        card = int(payload.get("card", 0))
        ok, current_bal = deduct_balance(user_id, room)
        if not ok:
            await update.message.reply_text(
                f"ባላንስ በቂ አይደለም (አሁን: {current_bal} ብር፣ {room} ብር ያስፈልጋል)።",
                reply_markup=build_main_menu(user_id),
            )
            return

        locked, owner_uid = lock_card(room, card, user_id)
        if not locked:
            add_deposit_balance(user_id, room)
            await update.message.reply_text(
                f"ቦርድ **#{card}** በሌላ ተጫዋች (`{owner_uid}`) ተቆልፏል።",
                parse_mode="Markdown",
                reply_markup=build_main_menu(user_id),
            )
            return

        owner_cut = int(round(room * 0.2))
        owner_total = add_owner_balance(owner_cut)
        log_tx(user_id, "card_buy", room, "locked", f"room={room},card={card}")

        await update.message.reply_text(
            f"ቦርድ **#{card}** ተቆልፎ ተረጋግጧል (Room {room} ብር)።\n"
            f"• የተቀነሰ: **-{room} ብር**\n"
            f"• ቀሪ ባላንስ: **{current_bal} ብር**",
            parse_mode="Markdown",
            reply_markup=build_main_menu(user_id),
        )
        await notify_admins(
            context,
            f"Room {room} — Board #{card} LOCKED | User `{user_id}` | Owner +{owner_cut} ብር (Total: {owner_total} ብር)",
        )

    elif msg_type == "unlock_card":
        room = int(payload.get("room", 10))
        card = int(payload.get("card", 0))
        release_card_lock(room, card, user_id)
        log_tx(user_id, "card_unlock", room, "released", f"room={room},card={card}")

    elif msg_type in ("win_payout", "claim_win"):
        prize = int(payload.get("prize", payload.get("amount", 0)))
        room = int(payload.get("room", 0))
        if prize <= 0:
            return
        new_bal = add_win_balance(user_id, prize)
        log_tx(user_id, "win", prize, "credited", f"room={room}")
        await update.message.reply_text(
            f"እንኳን ደስ አለዎት! የ **{prize} ብር** ሽልማት ወደ ባላንስዎ ገብቷል።\n"
            f"አዲስ ባላንስዎ: **{new_bal} ብር**",
            parse_mode="Markdown",
            reply_markup=build_main_menu(user_id),
        )
        await notify_admins(
            context,
            f"Win: User `{user_id}` +{prize} ብር (Room {room}) -> Bal: {new_bal} ብር",
        )

    elif msg_type == "owner_withdraw_request":
        if not is_owner(user_id):
            return
        amount = int(payload.get("amount", 0))
        phone = str(payload.get("phone", TELEGRAM_PHONE)).strip()
        current_owner_bal = get_owner_balance()
        if amount <= 0 or amount > current_owner_bal:
            await update.message.reply_text(
                f"በቂ የባለቤት ባላንስ የለም። አሁን ያለው: **{current_owner_bal} ብር**",
                parse_mode="Markdown",
            )
            return
        rem_owner_bal = add_owner_balance(-amount)
        log_tx(user_id, "owner_withdraw", amount, "approved", f"phone={phone}")
        await update.message.reply_text(
            f"የባለቤት Withdraw ጥያቄ ተመዝግቧል\n"
            f"• መጠን: **{amount} ብር**\n"
            f"• Telebirr: `{phone}`\n"
            f"• ቀሪ የባለቤት ባላንስ: **{rem_owner_bal} ብር**",
            parse_mode="Markdown",
            reply_markup=build_main_menu(user_id),
        )


class HealthHandler(BaseHTTPRequestHandler):
    def _set_cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send_json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self._set_cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self._set_cors()
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/health":
            self._send_json(200, {"ok": True, "service": "fast_bingo_bot"})
            return
        if parsed.path == "/api/card/status":
            qs = parse_qs(parsed.query or "")
            raw_room = (qs.get("room") or ["10"])[0]
            try:
                room = int(raw_room)
            except ValueError:
                room = 10
            self._send_json(200, {"ok": True, "room": room, "locked_cards": list_locked_cards(room)})
            return

        self.send_response(200)
        self._set_cors()
        self.end_headers()
        self.wfile.write(b"OK")

    def do_POST(self):
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send_json(400, {"ok": False, "error": "invalid_json"})
            return

        if parsed.path == "/api/card/lock":
            try:
                user_id = int(data.get("user_id", 0))
                room = int(data.get("room", 10))
                card = int(data.get("card", 0))
            except ValueError:
                self._send_json(400, {"ok": False, "error": "invalid_params"})
                return
            if user_id <= 0 or card <= 0:
                self._send_json(400, {"ok": False, "error": "missing_user_or_card"})
                return

            ok, current_bal = deduct_balance(user_id, room)
            if not ok:
                self._send_json(
                    409,
                    {
                        "ok": False,
                        "error": "insufficient_balance",
                        "balance": current_bal,
                    },
                )
                return

            locked, owner_uid = lock_card(room, card, user_id)
            if not locked:
                add_deposit_balance(user_id, room)
                self._send_json(
                    409,
                    {"ok": False, "error": "card_locked", "owner_user_id": owner_uid},
                )
                return

            owner_cut = int(round(room * 0.2))
            add_owner_balance(owner_cut)
            log_tx(user_id, "card_buy", room, "locked", f"room={room},card={card},via=api")
            self._send_json(
                200,
                {
                    "ok": True,
                    "room": room,
                    "card": card,
                    "locked_by": user_id,
                    "balance": current_bal,
                },
            )
            return

        self._send_json(404, {"ok": False, "error": "not_found"})

    def log_message(self, format, *args):
        return


def start_health_server() -> None:
    HTTPServer(("0.0.0.0", PORT), HealthHandler).serve_forever()


def main() -> None:
    if not BOT_TOKEN or BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        raise RuntimeError("BOT_TOKEN environment variable is missing.")

    threading.Thread(target=start_health_server, daemon=True).start()

    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("chapa", chapa_cmd))
    app.add_handler(CommandHandler("verify", verify_cmd))
    app.add_handler(CommandHandler("deposit", deposit_cmd))
    app.add_handler(CommandHandler("approve", approve))
    app.add_handler(CommandHandler("approve_withdraw", approve_withdraw))
    app.add_handler(CommandHandler("reject_withdraw", reject_withdraw))
    app.add_handler(CommandHandler("owner_withdraw", owner_withdraw))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(
        MessageHandler(filters.StatusUpdate.WEB_APP_DATA, webapp_data_handler)
    )
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, menu_text_handler))
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
