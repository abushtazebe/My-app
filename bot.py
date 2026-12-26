import json
import os
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ADMIN_RAW = os.environ.get("ADMIN_CHAT_ID", "").strip()
ADMIN_CHAT_ID = int(ADMIN_RAW) if ADMIN_RAW.lstrip("-").isdigit() else 0

WEB_APP_URL = os.environ.get(
    "WEB_APP_URL", "https://abushtazebe.github.io/my-apps/"
).strip()
TELEBIRR_PHONE = os.environ.get("TELEBIRR_PHONE", "0922918476").strip()
TELEBIRR_NAME = os.environ.get("TELEBIRR_NAME", "Mahder tazebe").strip()
TICKET_PRICE = int(os.environ.get("TICKET_PRICE", "10"))
MIN_WITHDRAW = int(os.environ.get("MIN_WITHDRAW", "20"))
PORT = int(os.environ.get("PORT", "10000"))

API_URL = f"https://api.telegram.org/bot{BOT_TOKEN}"
DB_PATH = os.environ.get("DB_PATH", "happy_bingo.db")

user_states = {}
db_lock = threading.Lock()


def init_db():
    with db_lock:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                chat_id INTEGER PRIMARY KEY,
                username TEXT DEFAULT '',
                balance INTEGER DEFAULT 0,
                cartela INTEGER,
                created_at INTEGER DEFAULT 0
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS deposits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                amount INTEGER NOT NULL,
                ref_code TEXT NOT NULL,
                status TEXT DEFAULT 'pending',
                created_at INTEGER DEFAULT 0
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS withdrawals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                amount INTEGER NOT NULL,
                phone TEXT NOT NULL,
                status TEXT DEFAULT 'pending',
                created_at INTEGER DEFAULT 0
            )
            """
        )
        conn.commit()
        conn.close()


def ensure_user(chat_id, username=""):
    with db_lock:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute(
            """
            INSERT OR IGNORE INTO users (chat_id, username, balance, created_at)
            VALUES (?, ?, 0, ?)
            """,
            (chat_id, username or "", int(time.time())),
        )
        if username:
            cur.execute(
                "UPDATE users SET username = ? WHERE chat_id = ?",
                (username, chat_id),
            )
        conn.commit()
        conn.close()


def get_balance(chat_id):
    with db_lock:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT balance FROM users WHERE chat_id = ?", (chat_id,))
        row = cur.fetchone()
        conn.close()
        return int(row[0]) if row else 0


def get_cartela(chat_id):
    with db_lock:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT cartela FROM users WHERE chat_id = ?", (chat_id,))
        row = cur.fetchone()
        conn.close()
        return row[0] if row else None


def adjust_balance(chat_id, delta):
    with db_lock:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute(
            "UPDATE users SET balance = balance + ? WHERE chat_id = ?",
            (int(delta), int(chat_id)),
        )
        conn.commit()
        conn.close()


def claim_cartela(chat_id, num):
    with db_lock:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute(
            "SELECT chat_id FROM users WHERE cartela = ? AND chat_id != ?",
            (int(num), int(chat_id)),
        )
        if cur.fetchone():
            conn.close()
            return False, "taken"

        cur.execute("SELECT balance, cartela FROM users WHERE chat_id = ?", (int(chat_id),))
        row = cur.fetchone()
        if not row:
            conn.close()
            return False, "no_user"
        bal, current_cartela = int(row[0]), row[1]

        if current_cartela != int(num):
            if bal < TICKET_PRICE:
                conn.close()
                return False, "no_balance"
            cur.execute(
                "UPDATE users SET balance = balance - ?, cartela = ? WHERE chat_id = ?",
                (TICKET_PRICE, int(num), int(chat_id)),
            )
            conn.commit()
        conn.close()
        return True, "ok"


def create_deposit(chat_id, amount, ref_code):
    with db_lock:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO deposits (chat_id, amount, ref_code, status, created_at)
            VALUES (?, ?, ?, 'pending', ?)
            """,
            (int(chat_id), int(amount), ref_code.strip(), int(time.time())),
        )
        dep_id = cur.lastrowid
        conn.commit()
        conn.close()
        return dep_id


def get_deposit(dep_id):
    with db_lock:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute(
            "SELECT id, chat_id, amount, ref_code, status FROM deposits WHERE id = ?",
            (int(dep_id),),
        )
        row = cur.fetchone()
        conn.close()
        return row


def set_deposit_status(dep_id, status):
    with db_lock:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute(
            "UPDATE deposits SET status = ? WHERE id = ?",
            (status, int(dep_id)),
        )
        conn.commit()
        conn.close()


def create_withdrawal(chat_id, amount, phone):
    with db_lock:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute(
            "UPDATE users SET balance = balance - ? WHERE chat_id = ? AND balance >= ?",
            (int(amount), int(chat_id), int(amount)),
        )
        if cur.rowcount == 0:
            conn.rollback()
            conn.close()
            return None
        cur.execute(
            """
            INSERT INTO withdrawals (chat_id, amount, phone, status, created_at)
            VALUES (?, ?, ?, 'pending', ?)
            """,
            (int(chat_id), int(amount), phone.strip(), int(time.time())),
        )
        wd_id = cur.lastrowid
        conn.commit()
        conn.close()
        return wd_id


def get_withdrawal(wd_id):
    with db_lock:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute(
            "SELECT id, chat_id, amount, phone, status FROM withdrawals WHERE id = ?",
            (int(wd_id),),
        )
        row = cur.fetchone()
        conn.close()
        return row


def set_withdrawal_status(wd_id, status):
    with db_lock:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute(
            "UPDATE withdrawals SET status = ? WHERE id = ?",
            (status, int(wd_id)),
        )
        conn.commit()
        conn.close()


def get_history(chat_id):
    with db_lock:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute(
            "SELECT id, amount, status FROM deposits WHERE chat_id = ? ORDER BY id DESC LIMIT 5",
            (int(chat_id),),
        )
        deps = cur.fetchall()
        cur.execute(
            "SELECT id, amount, status FROM withdrawals WHERE chat_id = ? ORDER BY id DESC LIMIT 5",
            (int(chat_id),),
        )
        wds = cur.fetchall()
        conn.close()
        return deps, wds


def tg_request(method, payload):
    if not BOT_TOKEN:
        return None
    data = urllib.parse.urlencode(
        {
            k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
            for k, v in payload.items()
        }
    ).encode("utf-8")
    req = urllib.request.Request(f"{API_URL}/{method}", data=data)
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        print(f"Telegram API error ({method}): {exc}", flush=True)
        return None


def sync_menu_commands():
    commands = [
        {"command": "start", "description": "Start Happy Bingo"},
        {"command": "play", "description": "Play Bingo"},
        {"command": "balance", "description": "Check balance"},
        {"command": "deposit", "description": "Deposit money"},
        {"command": "withdraw", "description": "Withdraw money"},
        {"command": "history", "description": "Deposit & withdraw history"},
        {"command": "help", "description": "Get help"},
    ]
    tg_request("setMyCommands", {"commands": commands})
    tg_request("setChatMenuButton", {"menu_button": {"type": "commands"}})


def send_message(chat_id, text, reply_markup=None):
    payload = {"chat_id": chat_id, "text": text}
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    return tg_request("sendMessage", payload)


def notify_admin(text, reply_markup=None):
    if ADMIN_CHAT_ID:
        send_message(ADMIN_CHAT_ID, f"🛡️ Security/Audit:\n{text}", reply_markup)


def answer_callback(callback_id, text=""):
    return tg_request(
        "answerCallbackQuery",
        {"callback_query_id": callback_id, "text": text},
    )


def remove_keyboard():
    return {"remove_keyboard": True}


def play_webapp_markup():
    return {
        "inline_keyboard": [
            [
                {
                    "text": "Play Happy Bingo",
                    "web_app": {"url": WEB_APP_URL},
                }
            ]
        ]
    }


def approve_deposit_flow(dep_id, admin_chat_id=None):
    dep = get_deposit(dep_id)
    if not dep:
        return "Deposit አልተገኘም።"
    _, target_chat_id, amount, _, status = dep
    if status != "pending":
        return f"Deposit #{dep_id} ቀድሞ {status} ሆኗል።"
    set_deposit_status(dep_id, "approved")
    adjust_balance(target_chat_id, amount)
    send_message(target_chat_id, f"Deposit #{dep_id} ተረጋግጧል! +{amount} ETB ተጨምሯል።")
    if admin_chat_id:
        send_message(admin_chat_id, f"Deposit #{dep_id} ተፈቅዷል።")
    return "Approved"


def reject_deposit_flow(dep_id, admin_chat_id=None):
    dep = get_deposit(dep_id)
    if not dep:
        return "Deposit አልተገኘም።"
    _, target_chat_id, _, _, status = dep
    if status != "pending":
        return f"Deposit #{dep_id} ቀድሞ {status} ሆኗል።"
    set_deposit_status(dep_id, "rejected")
    send_message(target_chat_id, f"Deposit #{dep_id} ተቀባይነት አላገኘም።")
    if admin_chat_id:
        send_message(admin_chat_id, f"Deposit #{dep_id} ተቀባይነት አላገኘም።")
    return "Rejected"


def handle_message(msg):
    chat = msg.get("chat", {})
    chat_id = chat.get("id")
    if not chat_id:
        return
    sender = msg.get("from", {})
    username = sender.get("username", "")
    full_name = sender.get("first_name", "")
    ensure_user(chat_id, username)

    web_app_data = msg.get("web_app_data")
    if web_app_data:
        raw_data = web_app_data.get("data", "")
        notify_admin(f"WebApp data from {full_name} (@{username}, id={chat_id}): {raw_data}")
        send_message(chat_id, f"የጨዋታ መረጃ ደርሷል:\n{raw_data}", remove_keyboard())
        return

    text = (msg.get("text") or "").strip()
    if not text:
        return

    parts = text.split()
    command = parts[0].split("@")[0].lower()
    state = user_states.get(chat_id)

    if state == "awaiting_deposit_ref" and not command.startswith("/"):
        user_states.pop(chat_id, None)
        dep_id = create_deposit(chat_id, TICKET_PRICE, text)
        send_message(
            chat_id,
            f"ጥያቄ #{dep_id} ተመዝግቧል። የአድሚን ማረጋገጫ በመጠባበቅ ላይ ነው።",
            remove_keyboard(),
        )
        notify_admin(
            f"አዲስ Deposit #{dep_id}\nUser: {chat_id} (@{username})\nRef: {text}\nAmount: {TICKET_PRICE} ETB",
            {
                "inline_keyboard": [
                    [
                        {"text": "Approve", "callback_data": f"dep_ok:{dep_id}"},
                        {"text": "Reject", "callback_data": f"dep_no:{dep_id}"},
                    ]
                ]
            },
        )
        return

    if state == "awaiting_withdraw_info" and not command.startswith("/"):
        w_parts = text.replace(",", " ").split()
        if len(w_parts) < 2 or not w_parts[0].isdigit():
            send_message(
                chat_id,
                "በትክክል ያስገቡ፦ መጠን እና ስልክ (ለምሳሌ: 50 0911223344)",
                remove_keyboard(),
            )
            return
        amount = int(w_parts[0])
        phone = w_parts[1]
        if amount < MIN_WITHDRAW:
            send_message(
                chat_id,
                f"ዝቅተኛ የማውጣት መጠን {MIN_WITHDRAW} ETB ነው።",
                remove_keyboard(),
            )
            return
        wd_id = create_withdrawal(chat_id, amount, phone)
        if wd_id is None:
            send_message(chat_id, "በቂ ባላንስ የለዎትም።", remove_keyboard())
            return
        user_states.pop(chat_id, None)
        send_message(
            chat_id,
            f"የማውጣት ጥያቄ #{wd_id} ({amount} ETB -> {phone}) ተመዝግቧል።",
            remove_keyboard(),
        )
        notify_admin(
            f"አዲስ Withdraw #{wd_id}\nUser: {chat_id} (@{username})\nPhone: {phone}\nAmount: {amount} ETB",
            {
                "inline_keyboard": [
                    [
                        {"text": "Approve", "callback_data": f"wd_ok:{wd_id}"},
                        {"text": "Reject", "callback_data": f"wd_no:{wd_id}"},
                    ]
                ]
            },
        )
        return

    if command == "/start":
        notify_admin(f"/start by {full_name} (@{username}, id={chat_id})")
        send_message(
            chat_id,
            (
                "እንኳን ወደ Happy Bingo በደህና መጡ!\n"
                f"የካርቴላ ዋጋ: {TICKET_PRICE} ETB\n"
                "ከታች ባለው Menu ይምረጡ።"
            ),
            remove_keyboard(),
        )
    elif command == "/play":
        bal = get_balance(chat_id)
        cartela = get_cartela(chat_id)
        notify_admin(f"/play by id={chat_id}, bal={bal}, cartela={cartela}, args={parts[1:]}")

        if len(parts) > 1 and parts[1].isdigit():
            num = int(parts[1])
            ok, reason = claim_cartela(chat_id, num)
            if not ok and reason == "taken":
                send_message(chat_id, f"⚠️ ካርቴላ #{num} በሌላ ሰው ተይዟል። ሌላ ቁጥር ይምረጡ።")
                return
            if not ok and reason == "no_balance":
                user_states[chat_id] = "awaiting_deposit_ref"
                send_message(
                    chat_id,
                    (
                        f"⛔ በቂ ባላንስ የለዎትም ({bal} ETB)።\n"
                        f"በ Telebirr {TICKET_PRICE} ETB ወደ {TELEBIRR_PHONE} ({TELEBIRR_NAME}) ይላኩና Transaction ID ይላኩ።"
                    ),
                )
                return
            send_message(chat_id, f"🎟️ ካርቴላ #{num} ተይዟል።", play_webapp_markup())
            return

        if bal < TICKET_PRICE and cartela is None:
            user_states[chat_id] = "awaiting_deposit_ref"
            send_message(
                chat_id,
                (
                    f"⛔ በቂ ባላንስ የለዎትም ({bal} ETB)።\n"
                    "መጀመሪያ በ Telebirr ይክፈሉ፦\n"
                    f"ስልክ: {TELEBIRR_PHONE}\n"
                    f"ስም: {TELEBIRR_NAME}\n"
                    f"መጠን: {TICKET_PRICE} ETB\n\n"
                    "ከላኩ በኋላ Transaction ID ይላኩ (ወይም /play <ቁጥር> ይጠቀሙ)።"
                ),
                remove_keyboard(),
            )
            return

        send_message(
            chat_id,
            f"Happy Bingo ለመጀመር ቁልፉን ይጫኑ (ካርቴላ: {cartela or 'አልተመረጠም'})፦",
            play_webapp_markup(),
        )
    elif command == "/balance":
        bal = get_balance(chat_id)
        cartela = get_cartela(chat_id)
        notify_admin(f"/balance by id={chat_id}, bal={bal}")
        send_message(
            chat_id,
            f"የአሁን ባላንስዎ: {bal} ETB\nየተመረጠ ካርቴላ: {cartela or 'የለም'}",
            remove_keyboard(),
        )
    elif command == "/deposit":
        user_states[chat_id] = "awaiting_deposit_ref"
        notify_admin(f"/deposit started by id={chat_id}")
        send_message(
            chat_id,
            (
                "ገንዘብ ለማስገባት በ Telebirr ይላኩ:\n"
                f"ስልክ: {TELEBIRR_PHONE}\n"
                f"ስም: {TELEBIRR_NAME}\n"
                f"መጠን: {TICKET_PRICE} ETB\n\n"
                "ከላኩ በኋላ የክፍያ መለያ ቁጥር (Transaction ID) ይላኩ።"
            ),
            remove_keyboard(),
        )
    elif command == "/withdraw":
        bal = get_balance(chat_id)
        notify_admin(f"/withdraw by id={chat_id}, bal={bal}")
        if bal < MIN_WITHDRAW:
            send_message(
                chat_id,
                f"የአሁን ባላንስዎ: {bal} ETB። ዝቅተኛ ማውጣት {MIN_WITHDRAW} ETB ነው።",
                remove_keyboard(),
            )
            return
        user_states[chat_id] = "awaiting_withdraw_info"
        send_message(
            chat_id,
            (
                f"የአሁን ባላንስዎ: {bal} ETB\n"
                "የሚያወጡትን መጠን እና Telebirr ስልክ ይላኩ\n"
                "(ለምሳሌ: 50 0911223344)"
            ),
            remove_keyboard(),
        )
    elif command == "/approve" and ADMIN_CHAT_ID and chat_id == ADMIN_CHAT_ID:
        if len(parts) > 1 and parts[1].isdigit():
            res = approve_deposit_flow(int(parts[1]), chat_id)
            send_message(chat_id, res)
    elif command == "/reject" and ADMIN_CHAT_ID and chat_id == ADMIN_CHAT_ID:
        if len(parts) > 1 and parts[1].isdigit():
            res = reject_deposit_flow(int(parts[1]), chat_id)
            send_message(chat_id, res)
    elif command == "/history":
        deps, wds = get_history(chat_id)
        dep_lines = "\n".join([f"#{i} - {a} ETB ({s})" for i, a, s in deps]) or "የለም"
        wd_lines = "\n".join([f"#{i} - {a} ETB ({s})" for i, a, s in wds]) or "የለም"
        send_message(
            chat_id,
            f"Deposits:\n{dep_lines}\n\nWithdrawals:\n{wd_lines}",
            remove_keyboard(),
        )
    elif command == "/help":
        send_message(
            chat_id,
            (
                "የMenu ትዕዛዞች:\n"
                "/play - Play Bingo\n"
                "/balance - Check balance\n"
                "/deposit - Deposit money\n"
                "/withdraw - Withdraw money\n"
                "/history - Deposit & withdraw history"
            ),
            remove_keyboard(),
        )
    else:
        send_message(chat_id, "እባክዎ ከታች ያለውን Menu ይጠቀሙ።", remove_keyboard())


def handle_callback(cb):
    cb_id = cb.get("id")
    from_id = cb.get("from", {}).get("id")
    data = cb.get("data", "")
    msg = cb.get("message", {})
    chat_id = msg.get("chat", {}).get("id")

    if ADMIN_CHAT_ID and from_id != ADMIN_CHAT_ID:
        answer_callback(cb_id, "ለአድሚን ብቻ ነው።")
        return

    if ":" not in data:
        return
    action, raw_id = data.split(":", 1)
    if not raw_id.isdigit():
        return
    item_id = int(raw_id)

    if action == "dep_ok":
        res = approve_deposit_flow(item_id, chat_id)
        answer_callback(cb_id, res)
    elif action == "dep_no":
        res = reject_deposit_flow(item_id, chat_id)
        answer_callback(cb_id, res)
    elif action in ("wd_ok", "wd_no"):
        wd = get_withdrawal(item_id)
        if not wd:
            answer_callback(cb_id, "አልተገኘም")
            return
        _, target_chat_id, amount, phone, status = wd
        if status != "pending":
            answer_callback(cb_id, f"ቀድሞ {status} ሆኗል።")
            return
        if action == "wd_ok":
            set_withdrawal_status(item_id, "paid")
            send_message(target_chat_id, f"Withdraw #{item_id} ({amount} ETB -> {phone}) ተከፍሏል።")
            answer_callback(cb_id, "Paid")
            if chat_id:
                send_message(chat_id, f"Withdraw #{item_id} ተከፍሏል።")
        else:
            set_withdrawal_status(item_id, "rejected")
            adjust_balance(target_chat_id, amount)
            send_message(target_chat_id, f"Withdraw #{item_id} ተቀባይነት አላገኘም፤ {amount} ETB ተመልሷል።")
            answer_callback(cb_id, "Refunded")
            if chat_id:
                send_message(chat_id, f"Withdraw #{item_id} ተመልሷል።")


class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format, *args):
        return


def start_health_server():
    server = HTTPServer(("0.0.0.0", PORT), _HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()


def poll_loop():
    offset = 0
    while True:
        res = tg_request(
            "getUpdates",
            {"offset": offset, "timeout": 30, "allowed_updates": ["message", "callback_query"]},
        )
        if not res or not res.get("ok"):
            time.sleep(3)
            continue
        for upd in res.get("result", []):
            offset = upd["update_id"] + 1
            if "message" in upd:
                handle_message(upd["message"])
            elif "callback_query" in upd:
                handle_callback(upd["callback_query"])


def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN environment variable is missing.")
    init_db()
    sync_menu_commands()
    start_health_server()
    print("Happy Bingo bot is running...", flush=True)
    poll_loop()


if __name__ == "__main__":
    main()
