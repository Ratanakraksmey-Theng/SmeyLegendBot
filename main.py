import datetime
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, ContextTypes, CommandHandler
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv
from _zoneinfo import ZoneInfo

CAMBODIA_TZ = ZoneInfo("Asia/Phnom_Penh")

import Schedule_db

# for configure and global state
load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
CHAT_ID = os.getenv("CHAT_ID")

# Initialize bot and scheduler
bot = Bot(token=BOT_TOKEN)
scheduler = AsyncIOScheduler(timezone=CAMBODIA_TZ)
telegram_app = Application.builder().token(BOT_TOKEN).build()

# Track skipped items for today: format "toadayIndex_Subject" to identify skipped events
skipped_items = set()

async def start_command(update: Update, context: ContextTypes):
    await send_morning()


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
        message += f"• **{item['Time']}**: {item['Subject']} ({item['Room']})\n"

        keyboard.append([
            InlineKeyboardButton(
                f"❌ Skip: {item['Subject']}",
                callback_data=f"off_{index}"
            )
        ])

    keyboard.append([
        InlineKeyboardButton(
            "✅ Permission granted",
            callback_data="permission_granted"
        )
    ])

    reply_markup = InlineKeyboardMarkup(keyboard)

    await bot.send_message(
        chat_id=CHAT_ID, text=message, parse_mode="Markdown", reply_markup=reply_markup
    )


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
        starttime = item["Time"].split("-")[0].strip()
        event_end_time = time_parts[1].strip() if len(time_parts) > 1 else ""

    # time reminder logic
        if starttime in (current_time, current_time_short):
            if item_key not in skipped_items:
                 alert_message = ( 
                f"⏰ **REMINDER!**\n\n"
                f"It's time for **{item['Subject']}**!\n"
                f"🕒 Time: {item['Time']}\n"
                f"📍 Location: {item['Room']}"
            )
            await bot.send_message(chat_id=CHAT_ID, text=alert_message, parse_mode="Markdown")

        # 2. 10-MINUTE WARNING BEFORE END OF EVENT
        if event_end_time:
            time_fmt = "%H:%M" if ":" in event_end_time and len(event_end_time.split(":")[0]) == 2 else "%I:%M"
            try:
                end_dt = datetime.datetime.strptime(event_end_time, time_fmt)
                pre_dt = end_dt - datetime.timedelta(minutes=10)
                pre_time = pre_dt.strftime("%H:%M")
                pre_time_short = pre_dt.strftime("%I:%M").lstrip("0")

                if current_time in (pre_time, pre_time_short):
                    if item_key not in skipped_items:
                        if index + 1 < len(today_event):
                            next_item = today_event[index + 1]
                            pre_message = (
                                f"🎒 **PREPARE TO MOVE!**\n\n"
                                f"**{item['Subject']}** ends in 10 minutes ({event_end_time}).\n"
                                f"Get ready to head to **{next_item['Subject']}**! 🛵💨"
                            )
                        else:
                            pre_message = ( 
                                f"🎒 **PREPARE TO MOVE!**\n\n"
                                f"**{item['Subject']}** ends in 10 minutes ({event_end_time}).\n"
                                f"Get ready to head home! 🏠"
                            )

                        await bot.send_message(chat_id=CHAT_ID, text=pre_message, parse_mode="Markdown")   
            except ValueError:
                pass  # Handle invalid time format gracefully

        if event_end_time in (current_time, current_time_short):
            if item_key not in skipped_items:
                end_message = (
                     f"🔔 **CLASS / EVENT ENDED!**\n\n"
                    f"**{item['Subject']}** is officially done ({event_end_time})."
                )
                await bot.send_message(chat_id=CHAT_ID, text=end_message, parse_mode="Markdown")

async def handle_button_click(update: Update, context: ContextTypes):
    query = update.callback_query
    today_index = datetime.datetime.now(CAMBODIA_TZ).weekday()
    today_event = Schedule_db.Work_schedule.get(today_index, [])

    if query.data == "permission_granted":
        for item in today_event:
            skipped_items.add(f"{today_index}_{item['Subject']}")

        await query.answer(
            text="Have a nice day, rest full! 🌟",
            show_alert=True
        )
        await query.edit_message_text(
            text="☀️ **Good Morning! Here is your schedule for today:**\n\n✅ **Permission registered. Have a nice day, rest full!**", parse_mode="Markdown"
        )
        return

    if query.data.startswith("off_"):
        skipped_index = int(query.data.split("_")[1])

        if skipped_index < len(today_event):
            selected_item = today_event[skipped_index]
            item_key = f"{today_index}_{selected_item['Subject']}"
            skipped_items.add(item_key)
        
        await query.answer(
            text=f"Registered Day Off for: {selected_item['Subject']}! 🌟",
            show_alert=True
        )

        update_text = "☀️ **Good Morning! Here is your schedule for today:**\n\n"
        update_keyboard = []

        for index,item in enumerate(today_event):
            
            item_key = f"{today_index}_{item['Subject']}"
            if item_key in skipped_items:
                update_text += f"• ~**{item['Time']}**: {item['Subject']} ({item['Room']})~ ✅ *(Off)*\n"
            else:
                update_text += f"• **{item['Time']}**: {item['Subject']} ({item['Room']})\n"
                update_keyboard.append([
                    InlineKeyboardButton(
                        f"❌ Skip: {item['Subject']}",
                        callback_data=f"off_{index}"
                    )
                ])
        update_keyboard.append([
            InlineKeyboardButton(
                "✅ Permission granted/day off for all remaining events",
                callback_data="permission_granted"
            )
        ])

        reply_markup = InlineKeyboardMarkup(update_keyboard)

        await query.edit_message_text( 
            text=update_text,
            parse_mode="Markdown",
            reply_markup=reply_markup
        )


telegram_app.add_handler(CommandHandler("start", start_command))
telegram_app.add_handler(CallbackQueryHandler(handle_button_click))

@asynccontextmanager
async def lifespan(app: FastAPI):
    import os
    print("===== Scheduler Starting =====")
    print("PID:", os.getpid())
    print("Replica:", os.getenv("RAILWAY_REPLICA_ID"))

    scheduler.add_job(send_morning,
    "cron",
    hour=5,
    minute=30,
    id="morning",
    replace_existing=True,
    )
    scheduler.add_job(check_up,
    "cron",
    second=0,
    id="checkup",
    replace_existing=True,)
    print("Jobs:", scheduler.get_jobs())
    scheduler.start()

    await telegram_app.initialize()
    await telegram_app.bot.delete_webhook(drop_pending_updates=True)
    await telegram_app.start()
    await telegram_app.updater.start_polling()

    yield

    await telegram_app.updater.stop()
    await telegram_app.stop()
    await telegram_app.shutdown()
    scheduler.shutdown()

app = FastAPI(title="Daily schedule reminder Bot", lifespan=lifespan)


@app.get("/")
def home():
    return {"status": "Reminder Bot is running"}


@app.post("/trigger-now")
async def trigger_now():
    await send_morning()
    return{"status": "Morning overview sent manually!"}

@app.post("/trigger-checkup")
async def trigger_checkup():
    await check_up()
    return {"status": "Checkup triggered manually!"}