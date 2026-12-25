import json
import os
import sqlite3
import time
import urllib.request
​import threading
​from http.server import BaseHTTPRequestHandler, HTTPServer  
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ADMIN_CHAT_ID = int(os.environ.get("ADMIN_CHAT_ID", "0"))
WEB_APP_URL = "https://abushtazebe.github.io/My-app/?v=13"
TELEBIRR_PHONE = "0922918476"
TELEBIRR_NAME = "Mahder tazebe"
TICKET_PRICE = 10

API_URL = f"https://api.telegram.org/bot{BOT_TOKEN}"
DB_PATH = "happy_bingo.db"

user_states = {}

class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format, *args):
        return

def start_health_server():
    port = int(os.environ.get("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), _HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

def api_call(method, payload):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{API_URL}/{method}",
        data=data,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        print(f"API error ({method}): {e}")
        return None


def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            balance INTEGER DEFAULT 0
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            tx_type TEXT,
            amount INTEGER,
            details TEXT,
            status TEXT DEFAULT 'pending',
            created_at INTEGER
        )
        """
    )
    conn.commit()
    conn.close()


def ensure_user(user_id, username=""):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "INSERT OR IGNORE INTO users (user_id, username, balance) VALUES (?, ?, 0)",
        (user_id, username or ""),
    )
    if username:
        cur.execute(
            "UPDATE users SET username = ? WHERE user_id = ?",
            (username, user_id),
        )
    conn.commit()
    conn.close()


def get_balance(user_id):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT balance FROM users WHERE user_id = ?", (user_id,))
    row = cur.fetchone()
    conn.close()
    return row[0] if row else 0


def change_balance(user_id, delta):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "UPDATE users SET balance = balance + ? WHERE user_id = ?",
        (delta, user_id),
    )
    conn.commit()
    conn.close()


def create_tx(user_id, tx_type, amount, details="", status="pending"):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO transactions (user_id, tx_type, amount, details, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (user_id, tx_type, amount, details, status, int(time.time())),
    )
    tx_id = cur.lastrowid
    conn.commit()
    conn.close()
    return tx_id


def get_tx(tx_id):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "SELECT id, user_id, tx_type, amount, details, status FROM transactions WHERE id = ?",
        (tx_id,),
    )
    row = cur.fetchone()
    conn.close()
    return row


def set_tx_status(tx_id, status):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "UPDATE transactions SET status = ? WHERE id = ?",
        (status, tx_id),
    )
    conn.commit()
    conn.close()


def send_message(chat_id, text, reply_markup=None):
    payload = {"chat_id": chat_id, "text": text}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return api_call("sendMessage", payload)


def answer_callback(callback_id, text=""):
    api_call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})


def send_welcome(chat_id):
    markup = {
        "inline_keyboard": [
            [
                {
                    "text": "🎮 Play the game (ጨዋታውን ያስጀምሩ)",
                    "web_app": {"url": WEB_APP_URL},
                }
            ]
        ]
    }
    send_message(chat_id, "ለመጀመር ከታች ያለውን ቁልፍ ይንኩ።", reply_markup=markup)


def send_balance(chat_id, user_id):
    bal = get_balance(user_id)
    send_message(chat_id, f"💰 ቀሪ ባላንስዎ: {bal} ETB")


def send_deposit_info(chat_id):
    user_states[chat_id] = "awaiting_deposit_ref"
    send_message(
        chat_id,
        f"➕ ዲፖዚት ለማድረግ:\n"
        f"• ቴሌብር ቁጥር: {TELEBIRR_PHONE}\n"
        f"• ስም: {TELEBIRR_NAME}\n"
        f"• መነሻ ካርቴላ: {TICKET_PRICE} ETB\n\n"
        f"ክፍያውን ከፈጸሙ በኋላ የተላከውን መጠን እና የክፍያ መለያ/ደረሰኝ በአንድ መልዕክት ይላኩ (ለምሳሌ: 50 - TX12345)።",
    )


def send_withdraw_prompt(chat_id):
    user_states[chat_id] = "awaiting_withdraw_amount"
    send_message(
        chat_id,
        "➖ ማውጣት (Withdraw) የሚፈልጉትን የብር መጠን በቁጥር ይጻፉ (ለምሳሌ: 100)።",
    )


def send_history(chat_id, user_id):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """
        SELECT id, tx_type, amount, status FROM transactions
        WHERE user_id = ? ORDER BY id DESC LIMIT 10
        """,
        (user_id,),
    )
    rows = cur.fetchall()
    conn.close()
    if not rows:
        send_message(chat_id, "🧾 እስካሁን ምንም እንቅስቃሴ የለም።")
        return
    lines = ["🧾 የቅርብ ጊዜ እንቅስቃሴዎች:"]
    for tx_id, tx_type, amount, status in rows:
        lines.append(f"#{tx_id} | {tx_type} | {amount} ETB | {status}")
    send_message(chat_id, "\n".join(lines))


def notify_admin_tx(tx_id, user_id, username, tx_type, amount, details):
    if not ADMIN_CHAT_ID:
        return
    label = f"@{username}" if username else str(user_id)
    markup = {
        "inline_keyboard": [
            [
                {"text": "✅ Approve", "callback_data": f"approve:{tx_id}"},
                {"text": "❌ Reject", "callback_data": f"reject:{tx_id}"},
            ]
        ]
    }
    send_message(
        ADMIN_CHAT_ID,
        f"🔔 አዲስ {tx_type.upper()} ጥያቄ #{tx_id}\n"
        f"• ተጠቃሚ: {label} ({user_id})\n"
        f"• መጠን: {amount} ETB\n"
        f"• መረጃ: {details}",
        reply_markup=markup,
    )


def handle_web_app_data(chat_id, user_id, username, raw_data):
    try:
        data = json.loads(raw_data)
    except Exception:
        data = {"raw": raw_data}

    cartela = data.get("cartela") or data.get("number") or raw_data
    bal = get_balance(user_id)
    if bal >= TICKET_PRICE:
        change_balance(user_id, -TICKET_PRICE)
        tx_id = create_tx(
            user_id,
            "ticket",
            TICKET_PRICE,
            f"Cartela {cartela}",
            status="approved",
        )
        send_message(
            chat_id,
            f"✅ ካርቴላ {cartela} ተመዝግቧል! {TICKET_PRICE} ETB ከባላንስዎ ተቀንሷል (Tx #{tx_id})።\n"
            f"💰 ቀሪ ባላንስ: {get_balance(user_id)} ETB",
        )
        if ADMIN_CHAT_ID:
            send_message(
                ADMIN_CHAT_ID,
                f"🎟️ ካርቴላ #{cartela} በ@{username or user_id} ተመረጠ (-{TICKET_PRICE} ETB, Tx #{tx_id})።",
            )
    else:
        tx_id = create_tx(
            user_id,
            "ticket_pending_pay",
            TICKET_PRICE,
            f"Cartela {cartela} (10 min Telebirr)",
            status="pending",
        )
        send_message(
            chat_id,
            f"⏳ ለካርቴላ {cartela} የ10 ደቂቃ የቴሌብር ክፍያ ጊዜ ተሰጥቷል።\n"
            f"• ቴሌብር: {TELEBIRR_PHONE} ({TELEBIRR_NAME})\n"
            f"• መጠን: {TICKET_PRICE} ETB\n"
            f"ከከፈሉ በኋላ /deposit በማለት ደረሰኝ ይላኩ (Tx #{tx_id})።",
        )
        notify_admin_tx(
            tx_id,
            user_id,
            username,
            "ticket_pay",
            TICKET_PRICE,
            f"Cartela {cartela} - 10 min window",
        )


def handle_message(msg):
    chat_id = msg["chat"]["id"]
    user = msg.get("from", {})
    user_id = user.get("id", chat_id)
    username = user.get("username", "")
    ensure_user(user_id, username)

    if "web_app_data" in msg:
        raw_data = msg["web_app_data"].get("data", "")
        handle_web_app_data(chat_id, user_id, username, raw_data)
        return

    text = (msg.get("text") or "").strip()
    if not text:
        return

    state = user_states.get(chat_id)
    if state == "awaiting_deposit_ref" and not text.startswith("/"):
        user_states.pop(chat_id, None)
        parts = text.replace(",", " ").split()
        amount = 0
        for p in parts:
            if p.isdigit():
                amount = int(p)
                break
        tx_id = create_tx(user_id, "deposit", amount, text, status="pending")
        send_message(
            chat_id,
            f"📩 የዲፖዚት ጥያቄ #{tx_id} ተቀብለናል። በአስተዳዳሪ ሲረጋገጥ ባላንስዎ ይጨመራል።",
        )
        notify_admin_tx(tx_id, user_id, username, "deposit", amount, text)
        return

    if state == "awaiting_withdraw_amount" and not text.startswith("/"):
        user_states.pop(chat_id, None)
        if not text.isdigit() or int(text) <= 0:
            send_message(chat_id, "❌ እባክዎ ትክክለኛ የብር መጠን በቁጥር ያስገቡ (ለምሳሌ: 100)።")
            return
        amount = int(text)
        bal = get_balance(user_id)
        if bal < amount:
            send_message(chat_id, f"❌ በቂ ባላንስ የለዎትም። ቀሪ ባላንስ: {bal} ETB")
            return
        tx_id = create_tx(user_id, "withdraw", amount, "Telebirr withdraw", status="pending")
        send_message(
            chat_id,
            f"📤 የማውጣት (Withdraw) ጥያቄ #{tx_id} ለ{amount} ETB ተልኳል። ሲጸድቅ ይነገርዎታል።",
        )
        notify_admin_tx(tx_id, user_id, username, "withdraw", amount, "Telebirr withdraw")
        return

    cmd = text.split()[0].lower().split("@")[0]
    if cmd in ("/start", "/play"):
        send_welcome(chat_id)
    elif cmd == "/balance":
        send_balance(chat_id, user_id)
    elif cmd == "/deposit":
        send_deposit_info(chat_id)
    elif cmd == "/withdraw":
        send_withdraw_prompt(chat_id)
    elif cmd == "/history":
        send_history(chat_id, user_id)
    elif cmd == "/register":
        send_message(
            chat_id,
            f"✅ ተመዝግበዋል። ቀሪ ባላንስ: {get_balance(user_id)} ETB",
        )
    elif cmd == "/rules":
        send_message(
            chat_id,
            "📜 ህግጋት:\n"
            "1. ካርቴላ 10 ETB ነው።\n"
            "2. ዲፖዚት እና ዊዝድሮው በአስተዳዳሪ ይረጋገጣሉ።\n"
            "3. አግድም፣ አቀባዊ ወይም ሰያፍ መስመር ሲሞላ BINGO!",
        )


def handle_callback(cb):
    cb_id = cb["id"]
    from_id = cb["from"]["id"]
    data = cb.get("data", "")

    if ADMIN_CHAT_ID and from_id != ADMIN_CHAT_ID:
        answer_callback(cb_id, "የአስተዳዳሪ መብት የለዎትም።")
        return

    if ":" not in data:
        answer_callback(cb_id)
        return

    action, tx_id_str = data.split(":", 1)
    if not tx_id_str.isdigit():
        answer_callback(cb_id)
        return

    tx = get_tx(int(tx_id_str))
    if not tx:
        answer_callback(cb_id, "መዝገብ አልተገኘም።")
        return

    tx_id, user_id, tx_type, amount, details, status = tx
    if status != "pending":
        answer_callback(cb_id, f"ቀድሞ {status} ሆኗል።")
        return

    if action == "approve":
        set_tx_status(tx_id, "approved")
        if tx_type == "deposit":
            change_balance(user_id, amount)
            send_message(
                user_id,
                f"✅ ዲፖዚት #{tx_id} ({amount} ETB) ጸድቋል።\n💰 ቀሪ ባላንስ: {get_balance(user_id)} ETB",
            )
        elif tx_type == "withdraw":
            if get_balance(user_id) >= amount:
                change_balance(user_id, -amount)
                send_message(
                    user_id,
                    f"✅ የማውጣት ጥያቄ #{tx_id} ({amount} ETB) ጸድቋል።\n💰 ቀሪ ባላንስ: {get_balance(user_id)} ETB",
                )
            else:
                set_tx_status(tx_id, "rejected")
                send_message(user_id, f"❌ ጥያቄ #{tx_id} በቂ ባላንስ ስለሌለ ተቀባይነት አላገኘም።")
        elif tx_type == "ticket_pay":
            send_message(user_id, f"✅ የካርቴላ ክፍያ #{tx_id} ተረጋግጧል። መጫወት ይችላሉ!")
        answer_callback(cb_id, "ጸድቋል ✅")

    elif action == "reject":
        set_tx_status(tx_id, "rejected")
        send_message(user_id, f"❌ ጥያቄ #{tx_id} ({tx_type} - {amount} ETB) ተሰርዟል።")
        answer_callback(cb_id, "ተሰርዟል ❌")
class _HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format, *args):
        return

def start_health_server():
    port = int(os.environ.get("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), _HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

def run_polling():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN environment variable is required")
    start_health_server()
    init_db()
    offset = 0

የ_HealthHandler እና start_health_server()
def run_polling():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN environment variable is missing.")
    init_db()
    offset = 0
    print("Happy Bingo bot is running...")
    while True:
        res = api_call("getUpdates", {"offset": offset, "timeout": 30})
        if not res or not res.get("ok"):
            time.sleep(3)
            continue
        for upd in res.get("result", []):
            offset = upd["update_id"] + 1
            if "message" in upd:
                handle_message(upd["message"])
            elif "callback_query" in upd:
                handle_callback(upd["callback_query"])


if __name__ == "__main__":
    run_polling()
