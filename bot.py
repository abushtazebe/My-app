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
       "WEB_APP_URL", "https://abushtazebe.github.io/My-app/"
 
).strip()
TELEBIRR_PHONE = os.environ.get("TELEBIRR_PHONE", "0922918476").strip()
TELEBIRR_NAME = os.environ.get("TELEBIRR_NAME", "Mahder tazebe").strip()
TICKET_PRICE = int(os.environ.get("TICKET_PRICE", "10"))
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
        print(f"Telegram API error ({method}): {exc}")
        return None


def send_message(chat_id, text, reply_markup=None):
    payload = {"chat_id": chat_id, "text": text}
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    return tg_request("sendMessage", payload)


def answer_callback(callback_id, text=""):
    return tg_request(
        "answerCallbackQuery",
        {"callback_query_id": callback_id, "text": text},
    )


def main_menu_keyboard():
    return {
        "keyboard": [
            [
                {
                    "text": "Play Bingo",
                    "web_app": {"url": WEB_APP_URL},
                }
            ],
            [{"text": "Balance"}, {"text": "Deposit"}],
            [{"text": "Help"}],
        ],
        "resize_keyboard": True,
    }


def handle_message(msg):
    chat = msg.get("chat", {})
    chat_id = chat.get("id")
    if not chat_id:
        return
    username = msg.get("from", {}).get("username", "")
    ensure_user(chat_id, username)

    web_app_data = msg.get("web_app_data")
    if web_app_data:
        raw_data = web_app_data.get("data", "")
        send_message(
            chat_id,
            f"የጨዋታ መረጃ ደርሷል:\n{raw_data}",
            main_menu_keyboard(),
        )
        return

    text = (msg.get("text") or "").strip()
    if not text:
        return

    state = user_states.get(chat_id)
    if state == "awaiting_deposit_ref":
        user_states.pop(chat_id, None)
        dep_id = create_deposit(chat_id, TICKET_PRICE, text)
        send_message(
            chat_id,
            f"ጥያቄ #{dep_id} ተመዝግቧል። የአድሚን ማረጋገጫ በመጠባበቅ ላይ ነው።",
            main_menu_keyboard(),
        )
        if ADMIN_CHAT_ID:
            send_message(
                ADMIN_CHAT_ID,
                (
                    f"አዲስ Deposit #{dep_id}\n"
                    f"User: {chat_id} (@{username})\n"
                    f"Ref: {text}\n"
                    f"Amount: {TICKET_PRICE} ETB"
                ),
                {
                    "inline_keyboard": [
                        [
                            {
                                "text": "Approve",
                                "callback_data": f"dep_ok:{dep_id}",
                            },
                            {
                                "text": "Reject",
                                "callback_data": f"dep_no:{dep_id}",
                            },
                        ]
                    ]
                },
            )
        return

    if text == "/start":
        send_message(
            chat_id,
            (
                "እንኳን ወደ Happy Bingo በደህና መጡ!\n"
                f"የካርቴላ ዋጋ: {TICKET_PRICE} ETB"
            ),
            main_menu_keyboard(),
        )
    elif text == "Balance":
        bal = get_balance(chat_id)
        send_message(chat_id, f"የአሁን ባላንስዎ: {bal} ETB", main_menu_keyboard())
    elif text == "Deposit":
        user_states[chat_id] = "awaiting_deposit_ref"
        send_message(
            chat_id,
            (
                "ገንዘብ ለማስገባት በ Telebirr ይላኩ:\n"
                f"ስልክ: {TELEBIRR_PHONE}\n"
                f"ስም: {TELEBIRR_NAME}\n"
                f"መጠን: {TICKET_PRICE} ETB\n\n"
                "ከላኩ በኋላ የክፍያ መለያ ቁጥር (Transaction ID) ይላኩ።"
            ),
        )
    else:
        send_message(
            chat_id,
            "ከታች ያሉትን ቁልፎች ይጠቀሙ (Play Bingo, Balance, Deposit)።",
            main_menu_keyboard(),
        )


def handle_callback(cb):
    cb_id = cb.get("id")
    from_id = cb.get("from", {}).get("id")
    data = cb.get("data", "")
    msg = cb.get("message", {})
    chat_id = msg.get("chat", {}).get("id")

    if ADMIN_CHAT_ID and from_id != ADMIN_CHAT_ID:
        answer_callback(cb_id, "ለአድሚን ብቻ ነው።")
        return

    if ":" in data:
        action, raw_id = data.split(":", 1)
        if raw_id.isdigit():
            dep_id = int(raw_id)
            dep = get_deposit(dep_id)
            if not dep:
                answer_callback(cb_id, "አልተገኘም")
                return
            _, target_chat_id, amount, _, status = dep
            if status != "pending":
                answer_callback(cb_id, f"ቀድሞ {status} ሆኗል።")
                return
            if action == "dep_ok":
                set_deposit_status(dep_id, "approved")
                adjust_balance(target_chat_id, amount)
                send_message(
                    target_chat_id,
                    f"Deposit #{dep_id} ተረጋግጧል! +{amount} ETB ተጨምሯል።",
                )
                answer_callback(cb_id, "Approved")
                if chat_id:
                    send_message(chat_id, f"#{dep_id} ተፈቅዷል።")
            elif action == "dep_no":
                set_deposit_status(dep_id, "rejected")
                send_message(target_chat_id, f"Deposit #{dep_id} ተቀባይነት አላገኘም።")
                answer_callback(cb_id, "Rejected")
                if chat_id:
                    send_message(chat_id, f"#{dep_id} ተቀባይነት አላገኘም።")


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
    start_health_server()
    poll_loop()


if __name__ == "__main__":
    main()
