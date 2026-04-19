#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import sqlite3
import logging
from datetime import date
from dotenv import load_dotenv
import httpx
from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.constants import ChatAction
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, Request, Response
import uvicorn

load_dotenv()

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
SERVICE_API_KEY = os.getenv("SERVICE_API_KEY", "")
SERVICE_ENDPOINT = os.getenv("SERVICE_ENDPOINT", "")
OWNER_USERNAME = os.getenv("OWNER_USERNAME", "@hemoo_hloom55")
DB_PATH = os.getenv("DB_PATH", "bot.db")
BOT_PASSWORD = os.getenv("BOT_PASSWORD", "admin123")

# Render avtomatik ravishda PORT va RENDER_EXTERNAL_URL ni beradi
PORT = int(os.getenv("PORT", 8080))
RENDER_EXTERNAL_URL = os.getenv("RENDER_EXTERNAL_URL", "")

DEVELOPER_NAME = "Ibrohim Al-Qurashiy"
BOT_NAME = "༺ 𒆜Fati Quraysh𒆜 ༻"

if not TELEGRAM_TOKEN:
    raise SystemExit("TELEGRAM_BOT_TOKEN ni .env fayliga yozing!")
if not RENDER_EXTERNAL_URL:
    logger.warning("RENDER_EXTERNAL_URL topilmadi! Webhook o'rnatilmasligi mumkin.")
    WEBHOOK_URL = os.getenv("WEBHOOK_URL", "")
else:
    WEBHOOK_URL = RENDER_EXTERNAL_URL

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
logger = logging.getLogger(__name__)

# ========== MA'LUMOTLAR BAZASI ==========
def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
    CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        username TEXT,
        usage_date TEXT,
        usage_count INTEGER DEFAULT 0,
        subscribed INTEGER DEFAULT 0,
        plan TEXT,
        authenticated INTEGER DEFAULT 0
    );
    """)
    conn.commit()
    conn.close()

def get_user_row(user_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT user_id, username, usage_date, usage_count, subscribed, plan, authenticated FROM users WHERE user_id = ?", (user_id,))
    row = c.fetchone()
    conn.close()
    return row

def upsert_user(user_id, username):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    today = date.today().isoformat()
    c.execute("INSERT OR IGNORE INTO users (user_id, username, usage_date, usage_count, authenticated) VALUES (?, ?, ?, ?, ?)",
              (user_id, username or "", today, 0, 0))
    conn.commit()
    conn.close()

def increment_usage(user_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    today = date.today().isoformat()
    c.execute("SELECT usage_date, usage_count FROM users WHERE user_id = ?", (user_id,))
    row = c.fetchone()
    if not row:
        c.execute("INSERT INTO users (user_id, usage_date, usage_count) VALUES (?, ?, ?)", (user_id, today, 1))
    else:
        usage_date, usage_count = row
        if usage_date != today:
            c.execute("UPDATE users SET usage_date = ?, usage_count = ? WHERE user_id = ?", (today, 1, user_id))
        else:
            c.execute("UPDATE users SET usage_count = usage_count + 1 WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()

def get_usage(user_id):
    row = get_user_row(user_id)
    if not row:
        return 0
    _, _, usage_date, usage_count, subscribed, _, _ = row
    if usage_date != date.today().isoformat():
        return 0
    return usage_count or 0

def set_subscription(user_id, plan_name):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("INSERT OR IGNORE INTO users (user_id, username, usage_date, usage_count) VALUES (?, ?, ?, ?)",
              (user_id, "", date.today().isoformat(), 0))
    c.execute("UPDATE users SET subscribed = 1, plan = ? WHERE user_id = ?", (plan_name, user_id))
    conn.commit()
    conn.close()

def set_authenticated(user_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("UPDATE users SET authenticated = 1 WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()

def is_authenticated(user_id):
    row = get_user_row(user_id)
    if not row:
        return False
    return bool(row[6])

FREE_DAILY_LIMIT = 5

PLANS = [
    {"id": "weekly", "title": "1H Standard - $5", "desc": "Bir hafta - kengaytirilgan ruxsat"},
    {"id": "monthly", "title": "1O Premium+ - $15", "desc": "To'liq oy - kengaytirilgan ruxsat"},
    {"id": "yearly", "title": "1Y Premium+ - $100", "desc": "To'liq yil - to'liq ruxsat"},
]

def make_subscribe_keyboard():
    buttons = []
    for p in PLANS:
        buttons.append([InlineKeyboardButton(f"{p['title']}", callback_data=f"plan:{p['id']}")])
    buttons.append([InlineKeyboardButton("Bekor qilish ❌", callback_data="plan:cancel")])
    return InlineKeyboardMarkup(buttons)

def make_main_keyboard():
    kb = [
        [InlineKeyboardButton("💳 Obuna bo'lish", callback_data="open_subscribe"),
         InlineKeyboardButton("ℹ️ Ma'lumot", callback_data="help_btn")],
    ]
    return InlineKeyboardMarkup(kb)

def make_auth_keyboard():
    kb = [
        [InlineKeyboardButton("🔐 Parolni kiritish", callback_data="enter_password")],
        [InlineKeyboardButton("❌ Bekor qilish", callback_data="cancel_auth")]
    ]
    return InlineKeyboardMarkup(kb)

WELCOME_TEXT = (
    "🔐 Xush kelibsiz!\n\n"
    "Botdan foydalanish uchun avval **parolni kiritishingiz** kerak.\n\n"
    f"Bot yaratuvchisi: {DEVELOPER_NAME}\n"
    f"Bot: {BOT_NAME}"
)

AUTH_SUCCESS_TEXT = (
    "✅ Parol to'g'ri! Endi botdan foydalanishingiz mumkin.\n\n"
    f"Kunlik bepul chegarangiz: {FREE_DAILY_LIMIT} ta xabar.\n"
)

AUTH_FAIL_TEXT = (
    "❌ Parol noto'g'ri!\n\n"
    f"To'g'ri parolni kiriting. Parolingiz bo'lmasa: {OWNER_USERNAME}"
)

HELP_TEXT = (
    "Buyruqlar:\n"
    "/start - Boshlash\n"
    "/help - Yordam\n"
    "/subscribe - Obuna paketlari\n"
    "/password - Parolni qayta kiritish\n\n"
    "⚠️ Bot faqat ta'limiy maqsadlarda."
)

async def call_service(prompt: str) -> str:
    if SERVICE_ENDPOINT and SERVICE_API_KEY:
        headers = {"Authorization": f"Bearer {SERVICE_API_KEY}", "Content-Type": "application/json"}
        payload = {"prompt": prompt}
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(SERVICE_ENDPOINT, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, dict):
                return data.get("text") or data.get("result") or str(data)
            return str(data)
    return f"📝 Sizning so'rovingiz: «{prompt}»\n\n— {DEVELOPER_NAME}"

# ========== TELEGRAM HANDLERLAR ==========
async def start_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    upsert_user(user.id, user.username)
    if is_authenticated(user.id):
        await update.message.reply_text(
            "👋 Xush kelibsiz! Siz allaqachon autentifikatsiyadan o'tgansiz.",
            reply_markup=make_main_keyboard()
        )
    else:
        await update.message.reply_text(WELCOME_TEXT, reply_markup=make_auth_keyboard())

async def password_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("🔐 Iltimos, parolingizni yozib yuboring.")

async def handle_password_input(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    user_input = update.message.text.strip()
    if user_input == BOT_PASSWORD:
        set_authenticated(user.id)
        await update.message.reply_text(AUTH_SUCCESS_TEXT, reply_markup=make_main_keyboard())
    else:
        await update.message.reply_text(AUTH_FAIL_TEXT)

async def help_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(HELP_TEXT)

async def subscribe_command(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_authenticated(user.id):
        await update.message.reply_text("🔐 Avval /password bilan parolni kiriting!")
        return
    await update.message.reply_text("Obuna paketini tanlang:", reply_markup=make_subscribe_keyboard())

async def callback_query_handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    user = query.from_user

    if data == "enter_password":
        await query.edit_message_text("🔐 Parolingizni yozib yuboring.")
        return
    if data == "cancel_auth":
        await query.edit_message_text("❌ Bekor qilindi.")
        return
    if not is_authenticated(user.id):
        await query.edit_message_text("🔐 Avval /password bilan parolni kiriting!")
        return
    if data == "open_subscribe":
        await query.edit_message_text("Paket tanlang:", reply_markup=make_subscribe_keyboard())
        return
    if data == "help_btn":
        await query.edit_message_text(HELP_TEXT)
        return
    if data.startswith("plan:"):
        plan_id = data.split(":", 1)[1]
        if plan_id == "cancel":
            await query.edit_message_text("Bekor qilindi ✅")
            return
        plan = next((p for p in PLANS if p["id"] == plan_id), None)
        plan_title = plan["title"] if plan else plan_id
        owner_msg = (
            f"📩 Yangi obuna so'rovi\n\n"
            f"Foydalanuvchi: {user.full_name} (@{user.username or 'no_username'})\n"
            f"ID: {user.id}\n"
            f"Paket: {plan_title}"
        )
        try:
            await ctx.bot.send_message(chat_id=OWNER_USERNAME, text=owner_msg)
        except Exception as e:
            logger.warning("Xabar yuborilmadi: %s", e)
        await query.edit_message_text(
            f"✅ So'rov yuborildi {OWNER_USERNAME} ga.\nTanlangan paket: {plan_title}"
        )
        return

async def handle_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    upsert_user(user.id, user.username)
    if not is_authenticated(user.id):
        await update.message.reply_text("🔐 Avval /password bilan parolni kiriting!")
        return
    row = get_user_row(user.id)
    subscribed = bool(row[4]) if row else False
    if not subscribed:
        usage = get_usage(user.id)
        if usage >= FREE_DAILY_LIMIT:
            await update.message.reply_text(
                f"Kunlik bepul chegara tugadi ({FREE_DAILY_LIMIT}).\n💳 Obuna bo'ling!"
            )
            return
    increment_usage(user.id)
    await update.message.chat.send_action(action=ChatAction.TYPING)
    text = update.message.text.strip()
    try:
        result = await call_service(text)
    except Exception:
        await update.message.reply_text("Xatolik yuz berdi. Keyinroq urinib ko'ring.")
        return
    footer = f"\n\n— {DEVELOPER_NAME}"
    reply = (result or "Javob yo'q.") + footer
    for i in range(0, len(reply), 4000):
        await update.message.reply_text(reply[i:i+4000])

def reset_daily_usage_job():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    today = date.today().isoformat()
    c.execute("UPDATE users SET usage_count = 0, usage_date = ? WHERE subscribed = 0", (today,))
    conn.commit()
    conn.close()
    logger.info("Kunlik ishlatilish tiklandi.")

# ========== FASTAPI WEBHOOK ==========
fastapi_app = FastAPI()
telegram_app = None

@fastapi_app.on_event("startup")
async def startup():
    global telegram_app
    init_db()
    telegram_app = ApplicationBuilder().token(TELEGRAM_TOKEN).build()
    telegram_app.add_handler(CommandHandler("start", start_cmd))
    telegram_app.add_handler(CommandHandler("help", help_cmd))
    telegram_app.add_handler(CommandHandler("subscribe", subscribe_command))
    telegram_app.add_handler(CommandHandler("password", password_cmd))
    telegram_app.add_handler(CallbackQueryHandler(callback_query_handler))
    telegram_app.add_handler(MessageHandler(filters.TEXT & (~filters.COMMAND) & 
        (lambda update: not is_authenticated(update.effective_user.id)), handle_password_input))
    telegram_app.add_handler(MessageHandler(filters.TEXT & (~filters.COMMAND) & 
        (lambda update: is_authenticated(update.effective_user.id)), handle_message))
    
    scheduler = AsyncIOScheduler()
    scheduler.add_job(reset_daily_usage_job, "cron", hour=0, minute=0)
    scheduler.start()
    
    if WEBHOOK_URL:
        webhook_path = f"{WEBHOOK_URL}/webhook"
        await telegram_app.bot.set_webhook(url=webhook_path)
        logger.info(f"✅ Webhook o'rnatildi: {webhook_path}")
    else:
        logger.warning("⚠️ WEBHOOK_URL topilmadi, polling ishlamaydi!")

@fastapi_app.on_event("shutdown")
async def shutdown():
    if telegram_app:
        await telegram_app.bot.delete_webhook()
        await telegram_app.shutdown()

@fastapi_app.post("/webhook")
async def webhook(request: Request):
    if telegram_app is None:
        return Response(status_code=500, content="Bot not ready")
    data = await request.json()
    update = Update.de_json(data, telegram_app.bot)
    await telegram_app.process_update(update)
    return Response(status_code=200, content="OK")

@fastapi_app.get("/")
async def root():
    return {"status": "alive", "bot": BOT_NAME, "webhook": WEBHOOK_URL}

if __name__ == "__main__":
    uvicorn.run(fastapi_app, host="0.0.0.0", port=PORT)
