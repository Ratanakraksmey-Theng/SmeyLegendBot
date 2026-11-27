
import asyncio
import datetime
import os
from contextlib import asynccontextmanager
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv
from fastapi import FastAPI
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import Schedule_db
from gemini_service import ask_gemini
from usage_stats import (
    get_usage,
    initialize_usage_db,
    reset_usage,
)


# ==========================================
# CONFIGURATION
# ==========================================

load_dotenv()

CAMBODIA_TZ = ZoneInfo("Asia/Phnom_Penh")
BOT_TOKEN = os.getenv("BOT_TOKEN")
CHAT_ID = os.getenv("CHAT_ID")

if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN is missing from environment variables!")

if not CHAT_ID:
    raise ValueError("CHAT_ID is missing from environment variables!")

bot = Bot(token=BOT_TOKEN)
scheduler = AsyncIOScheduler(timezone=CAMBODIA_TZ)
telegram_app = Application.builder().token(BOT_TOKEN).build()

skipped_items = set()


# ==========================================
# ACCESS CONTROL
# ==========================================

def is_owner(update: Update) -> bool:
    return (
        update.effective_chat is not None
        and str(update.effective_chat.id) == str(CHAT_ID)
    )


# ==========================================
# TELEGRAM COMMANDS
# ==========================================

async def start_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    await send_morning()


async def usage_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    if not is_owner(update):
        await update.effective_message.reply_text("Access denied.")
        return

    stats = get_usage()

    message = (
        "📊 DISCIPLINED AI USAGE\n\n"
        f"📅 Date: {stats['date']}\n\n"
        f"📨 Total requests: {stats['total']}\n"
        f"✅ Successful: {stats['successful']}\n"
        f"❌ Failed: {stats['failed']}\n"
        f"🔄 Requests that used fallback: {stats['fallbacks']}\n\n"
        "🤖 MODEL USAGE\n"
    )

    if stats["models"]:
        for model in stats["models"]:
            message += (
                f"\n• {model['model']}\n"
                f"  Attempts: {model['attempts']}\n"
                f"  Successful responses: {model['successes']}\n"
            )
    else:
        message += "\nNo AI requests recorded today."

    message += (
        "\n\nℹ️ These are locally tracked bot requests, "
        "not Google's remaining API quota."
    )

    await update.effective_message.reply_text(message)


async def reset_usage_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    if not is_owner(update):
        await update.effective_message.reply_text("Access denied.")
        return

    reset_usage()

    await update.effective_message.reply_text(
        "♻️ Local usage statistics have been reset.\n"
        "This does not reset Google's API quota."
    )


# ==========================================
# GEMINI MESSAGE HANDLER
# ==========================================

async def ai_message_handler(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    if not update.message or not update.message.text:
        return

    user_message = update.message.text

    await context.bot.send_chat_action(
        chat_id=update.effective_chat.id,
        action="typing",
    )

    try:
        answer = await asyncio.wait_for(
            ask_gemini(user_message),
            timeout=70,
        )

        await update.message.reply_text(answer)

    except asyncio.TimeoutError:
        await update.message.reply_text(
            "AI is taking too long. Please try again."
        )

    except Exception as error:
        print(f"Gemini API Error: {error}")

        await update.message.reply_text(
            "Sorry! My AI service is temporarily unavailable."
        )


# ==========================================
# MORNING SCHEDULE
# ==========================================

async def send_morning():
    global skipped_items
    skipped_items.clear()

    today_index = datetime.datetime.now(CAMBODIA_TZ).weekday()
    today_event = Schedule_db.Work_schedule.get(today_index, [])

    if not today_event:
        return

    message = "☀️ **Good Morning! Here is your schedule for today:**\n\n"
    keyboard = []

    for index, item in enumerate(today_event):
        message += (
            f"• **{item['Time']}**: "
            f"{item['Subject']} ({item['Room']})\n"
        )

        keyboard.append([
            InlineKeyboardButton(
                f"❌ Skip: {item['Subject']}",
                callback_data=f"off_{index}",
            )
        ])

    keyboard.append([
        InlineKeyboardButton(
            "✅ Permission granted",
            callback_data="permission_granted",
        )
    ])

    await bot.send_message(
        chat_id=CHAT_ID,
        text=message,
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )


# ==========================================
# CLASS / EVENT REMINDERS
# ==========================================

async def check_up():
    now = datetime.datetime.now(CAMBODIA_TZ)

    current_time = now.strftime("%H:%M")
    current_time_short = now.strftime("%I:%M").lstrip("0")

    today_index = now.weekday()
    today_event = Schedule_db.Work_schedule.get(today_index, [])

    for index, item in enumerate(today_event):

        if "-" not in item["Time"]:
            continue

        item_key = f"{today_index}_{item['Subject']}"

        time_parts = item["Time"].split("-")
        starttime = time_parts[0].strip()

        event_end_time = (
            time_parts[1].strip()
            if len(time_parts) > 1
            else ""
        )

        if starttime in (current_time, current_time_short):

            if item_key not in skipped_items:

                alert_message = (
                    f"⏰ **REMINDER!**\n\n"
                    f"It's time for **{item['Subject']}**!\n"
                    f"🕒 Time: {item['Time']}\n"
                    f"📍 Location: {item['Room']}"
                )

                await bot.send_message(
                    chat_id=CHAT_ID,
                    text=alert_message,
                    parse_mode="Markdown",
                )

        # 10-minute warning before the event ends.
        if event_end_time:

            time_fmt = (
                "%H:%M"
                if ":" in event_end_time
                and len(event_end_time.split(":")[0]) == 2
                else "%I:%M"
            )

            try:
                end_dt = datetime.datetime.strptime(
                    event_end_time,
                    time_fmt,
                )

                pre_dt = end_dt - datetime.timedelta(minutes=10)

                pre_time = pre_dt.strftime("%H:%M")
                pre_time_short = pre_dt.strftime("%I:%M").lstrip("0")

                if current_time in (pre_time, pre_time_short):

                    if item_key not in skipped_items:

                        if index + 1 < len(today_event):
                            next_item = today_event[index + 1]

                            pre_message = (
                                f"🎒 **PREPARE TO MOVE!**\n\n"
                                f"**{item['Subject']}** ends in 10 minutes "
                                f"({event_end_time}).\n"
                                f"Get ready to head to "
                                f"**{next_item['Subject']}**! 🛵💨"
                            )

                        else:
                            pre_message = (
                                f"🎒 **PREPARE TO MOVE!**\n\n"
                                f"**{item['Subject']}** ends in 10 minutes "
                                f"({event_end_time}).\n"
                                f"Get ready to head home! 🏠"
                            )

                        await bot.send_message(
                            chat_id=CHAT_ID,
                            text=pre_message,
                            parse_mode="Markdown",
                        )

            except ValueError:
                pass

        if event_end_time in (current_time, current_time_short):

            if item_key not in skipped_items:

                end_message = (
                    f"🔔 **CLASS / EVENT ENDED!**\n\n"
                    f"**{item['Subject']}** is officially done "
                    f"({event_end_time})."
                )

                await bot.send_message(
                    chat_id=CHAT_ID,
                    text=end_message,
                    parse_mode="Markdown",
                )


# ==========================================
# INLINE BUTTON HANDLER
# ==========================================

async def handle_button_click(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    await query.answer()

    today_index = datetime.datetime.now(CAMBODIA_TZ).weekday()

    today_event = Schedule_db.Work_schedule.get(
        today_index,
        [],
    )

    if query.data == "permission_granted":

        for item in today_event:
            skipped_items.add(
                f"{today_index}_{item['Subject']}"
            )

        await query.answer(
            text="Have a nice day, restful day! 🌟",
            show_alert=True,
        )

        await query.edit_message_text(
            text=(
                "☀️ **Good Morning! Here is your schedule for today:**\n\n"
                "✅ **Permission registered. Have a nice day!**"
            ),
            parse_mode="Markdown",
        )

        return

    if query.data.startswith("off_"):

        try:
            skipped_index = int(
                query.data.split("_", 1)[1]
            )

        except (ValueError, IndexError):
            await query.answer(
                "Invalid schedule item.",
                show_alert=True,
            )
            return

        if not 0 <= skipped_index < len(today_event):
            await query.answer(
                "Schedule item not found.",
                show_alert=True,
            )
            return

        selected_item = today_event[skipped_index]

        item_key = (
            f"{today_index}_{selected_item['Subject']}"
        )

        skipped_items.add(item_key)

        await query.answer(
            text=f"Registered Day Off for: {selected_item['Subject']}! 🌟",
            show_alert=True,
        )

        update_text = (
            "☀️ **Good Morning! Here is your schedule for today:**\n\n"
        )

        update_keyboard = []

        for index, item in enumerate(today_event):

            item_key = f"{today_index}_{item['Subject']}"

            if item_key in skipped_items:

                update_text += (
                    f"• ~**{item['Time']}**: {item['Subject']} "
                    f"({item['Room']})~ ✅ *(Off)*\n"
                )

            else:

                update_text += (
                    f"• **{item['Time']}**: {item['Subject']} "
                    f"({item['Room']})\n"
                )

                update_keyboard.append([
                    InlineKeyboardButton(
                        f"❌ Skip: {item['Subject']}",
                        callback_data=f"off_{index}",
                    )
                ])

        update_keyboard.append([
            InlineKeyboardButton(
                "✅ Permission granted/day off for all remaining events",
                callback_data="permission_granted",
            )
        ])

        await query.edit_message_text(
            text=update_text,
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(update_keyboard),
        )


# ==========================================
# REGISTER TELEGRAM HANDLERS
# ==========================================

telegram_app.add_handler(
    CommandHandler("start", start_command)
)

telegram_app.add_handler(
    CommandHandler("usage", usage_command)
)

telegram_app.add_handler(
    CommandHandler("resetusage", reset_usage_command)
)

telegram_app.add_handler(
    CallbackQueryHandler(handle_button_click)
)

telegram_app.add_handler(
    MessageHandler(
        filters.TEXT & ~filters.COMMAND,
        ai_message_handler,
    )
)


# ==========================================
# FASTAPI LIFESPAN / SCHEDULER
# ==========================================

@asynccontextmanager
async def lifespan(app: FastAPI):

    initialize_usage_db()

    print("===== Scheduler Starting =====")
    print("PID:", os.getpid())
    print("Replica:", os.getenv("RAILWAY_REPLICA_ID"))

    scheduler.add_job(
        send_morning,
        "cron",
        hour=5,
        minute=30,
        id="morning",
        replace_existing=True,
    )

    scheduler.add_job(
        check_up,
        "cron",
        second=0,
        id="checkup",
        replace_existing=True,
    )

    print("Jobs:", scheduler.get_jobs())

    scheduler.start()

    await telegram_app.initialize()

    await telegram_app.bot.delete_webhook(
        drop_pending_updates=True
    )

    await telegram_app.start()
    await telegram_app.updater.start_polling()

    try:
        yield

    finally:
        await telegram_app.updater.stop()
        await telegram_app.stop()
        await telegram_app.shutdown()
        scheduler.shutdown()


app = FastAPI(
    title="Daily schedule reminder Bot",
    lifespan=lifespan,
)


# ==========================================
# FASTAPI ROUTES
# ==========================================

@app.get("/")
def home():
    return {
        "status": "Reminder Bot is running"
    }


@app.post("/trigger-now")
async def trigger_now():
    await send_morning()

    return {
        "status": "Morning overview sent manually!"
    }


@app.post("/trigger-checkup")
async def trigger_checkup():
    await check_up()

    return {
        "status": "Checkup triggered manually!"
    }
