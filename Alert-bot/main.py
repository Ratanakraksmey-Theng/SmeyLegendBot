import asyncio
import datetime
import html
import io
import logging
import os
import re
import secrets
import zipfile
from contextlib import asynccontextmanager
from zoneinfo import ZoneInfo
from config import BOT_NAME, VERSION_TEXT, BOT_CREATOR, AI_PROVIDER

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update, InputFile
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import Schedule_db
from gemini_service import (\n    ask_gemini, generate_web_app, generate_fullstack_project,\n    generate_logo_image, ImageGenerationError,\n)
from usage_stats import (
    get_usage,
    initialize_usage_db,
    reset_usage,
)

# Load local environment variables before reading any configuration.
load_dotenv()

# ==========================================
# CONFIGURATION
# ==========================================

CAMBODIA_TZ = ZoneInfo("Asia/Phnom_Penh")
BOT_TOKEN = os.getenv("STAGING_BOT_TOKEN")
CHAT_ID = os.getenv("STAGING_CHAT_ID")
OWNER_TELEGRAM_ID_RAW = os.getenv("STAGING_OWNER_TELEGRAM_ID", "").strip()
API_TRIGGER_TOKEN = os.getenv("STAGING_API_TRIGGER_TOKEN", "").strip()

if not OWNER_TELEGRAM_ID_RAW.isdigit():
    raise ValueError("STAGING_OWNER_TELEGRAM_ID is missing or invalid!")

OWNER_TELEGRAM_ID = int(OWNER_TELEGRAM_ID_RAW)

ENABLE_SCHEDULE = os.getenv("STAGING_ENABLE_SCHEDULE", "false").lower() == "true"

if not BOT_TOKEN:
    raise ValueError("STAGING_BOT_TOKEN is missing from environment variables!")

if not CHAT_ID:
    raise ValueError("STAGING_CHAT_ID is missing from environment variables!")

scheduler = AsyncIOScheduler(timezone=CAMBODIA_TZ)
telegram_app = Application.builder().token(BOT_TOKEN).build()

# Reuse the initialized Application bot for reminders and feedback.
bot = telegram_app.bot
feedback_bot = bot

skipped_items = set()

# Telegram Bot API getFile download limit is currently 20 MB.
MAX_IMAGE_SIZE = 15 * 1024 * 1024
MAX_MESSAGE_LENGTH = 8000

# Generated app previews are temporary and stored in this process's memory.
PREVIEW_TTL_SECONDS = 2 * 60 * 60
MAX_PREVIEWS = 8
MAX_GENERATED_APP_LENGTH = 3000000
preview_store: dict[str, tuple[float, str, int, int]] = {}


# ==========================================
# ACCESS CONTROL
# ==========================================

logger = logging.getLogger("gemi_ai")


def is_owner(update: Update) -> bool:
    """Check the sender's Telegram user ID, never the destination chat ID."""
    user = update.effective_user
    return user is not None and user.id == OWNER_TELEGRAM_ID


def require_owner(update: Update) -> bool:
    """Reusable owner check for Telegram commands and callback actions."""
    return is_owner(update)


# Daily AI message limit for non-owner users (protects your Gemini quota).
try:
    DAILY_LIMIT = int(os.getenv("STAGING_DAILY_LIMIT", "20"))
except ValueError as exc:
    raise ValueError("DAILY_LIMIT must be a positive integer.") from exc

if DAILY_LIMIT < 1:
    raise ValueError("DAILY_LIMIT must be a positive integer.")

user_daily_counts: dict = {}


def allow_request(update: Update) -> bool:
    """Owner is unlimited. Others get DAILY_LIMIT messages per day."""
    if is_owner(update):
        return True

    user = update.effective_user
    if user is None:
        return False

    today = datetime.datetime.now(CAMBODIA_TZ).date()

    # Drop counters from previous days.
    for key in [k for k in user_daily_counts if k[1] != today]:
        del user_daily_counts[key]

    key = (user.id, today)
    count = user_daily_counts.get(key, 0)

    if count >= DAILY_LIMIT:
        return False

    user_daily_counts[key] = count + 1
    return True


# Short chat memory: last 10 messages (5 exchanges) per user AND chat, kept in RAM.
# Tuple keys prevent different users in a group from sharing private conversation context.
MAX_HISTORY = 10
MAX_CHAT_SESSIONS = 200
chat_history: dict = {}


def get_conversation_key(update: Update):
    chat = update.effective_chat
    user = update.effective_user
    if chat is None or user is None:
        return None
    return (chat.id, user.id)


def get_history(conversation_key) -> list:
    if conversation_key is None:
        return []
    return list(chat_history.get(conversation_key, []))


def save_history(conversation_key, user_text: str, bot_text: str) -> None:
    if conversation_key is None:
        return

    history = chat_history.setdefault(conversation_key, [])
    history.append(("user", user_text))
    history.append(("model", bot_text[:2000]))
    del history[:-MAX_HISTORY]

    # Safety cap so memory can't grow forever.
    if len(chat_history) > MAX_CHAT_SESSIONS:
        chat_history.pop(next(iter(chat_history)))


# ==========================================
# TELEGRAM COMMANDS
# ==========================================

WELCOME_MESSAGE = f"""
🤖 Welcome to {BOT_NAME}!

Version: {VERSION_TEXT}
Created by: {BOT_CREATOR}

I'm your AI assistant, ready to help you
with programming, technology, and more.
"""

def get_identity_response(message: str):
    text = message.lower().strip()

    creator_questions = [
        "who created you",
        "who is your creator",
        "who developed you",
        "who is your developer",
        "who owns you",
        "who made you",
    ]

    provider_questions = [
        "who provides your ai",
        "what ai provider do you use",
        "which ai model do you use",
        "are you powered by gemini",
    ]

    if any(q in text for q in creator_questions):
        return (
            f"I'm {BOT_NAME}, created and developed by {BOT_CREATOR}. "
            f"My AI provider is {AI_PROVIDER}."
        )

    if any(q in text for q in provider_questions):
        return f"My AI provider is {AI_PROVIDER}."

    return None

async def start_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    await update.effective_message.reply_text(WELCOME_MESSAGE)


async def app_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    prompt = " ".join(context.args).strip()
    if not prompt:
        await update.effective_message.reply_text(
            "Describe the app you want me to build. Example:\n"
            "/app Create a modern coffee shop website with a menu and contact form."
        )
        return
    if not allow_request(update):
        await update.effective_message.reply_text(
            f"Daily limit reached ({DAILY_LIMIT} messages). Please come back tomorrow! 🙏"
        )
        return
    await generate_and_send_app(update, prompt)


async def logo_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    prompt = " ".join(context.args).strip()
    if not prompt:
        await update.effective_message.reply_text(
            "Describe the logo you want. Example:\n"
            "/logo Create a clean, premium logo for Sweet Scoop, an ice cream shop."
        )
        return
    if not allow_request(update):
        await update.effective_message.reply_text(
            f"Daily limit reached ({DAILY_LIMIT} messages). Please come back tomorrow! 🙏"
        )
        return
    await generate_and_send_logo(update, prompt)


async def fullstack_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    prompt = " ".join(context.args).strip()
    if not prompt:
        await update.effective_message.reply_text(
            "Describe your project. Example:\n/fullstack Build an ice cream shop using Vue 3, Express, and MySQL."
        )
        return
    if not allow_request(update):
        await update.effective_message.reply_text(
            f"Daily limit reached ({DAILY_LIMIT} messages). Please come back tomorrow! 🙏"
        )
        return
    await generate_and_send_fullstack(update, prompt)


async def schedule_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    # Owner only: sends today's schedule.
    if not is_owner(update):
        await update.effective_message.reply_text("Access denied.")
        return

    await send_morning()


async def clear_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    conversation_key = get_conversation_key(update)
    if conversation_key is not None:
        chat_history.pop(conversation_key, None)

    await update.effective_message.reply_text(
        "🧹 Conversation cleared. Let's start a new topic!"
    )


async def feedback_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    message = update.effective_message
    feedback_text = " ".join(context.args).strip()

    # "/feedback your text" sends right away.
    if feedback_text:
        await submit_feedback(update, feedback_text)
        return

    # Plain "/feedback": wait for the user's next message.
    context.user_data["awaiting_feedback"] = True
    await message.reply_text(
        "💬 Please type your feedback now and send it.\n"
        "Send /cancel to cancel."
    )


async def submit_feedback(update: Update, feedback_text: str):
    """Send the feedback to the owner through the alert bot."""
    user = update.effective_user
    name = user.full_name if user else "Unknown"

    alert = (
        "🔔 NEW FEEDBACK\n\n"
        f"👤 {name}\n\n"
        f"{feedback_text[:1500]}"
    )

    try:
        await feedback_bot.send_message(chat_id=CHAT_ID, text=alert)
    except Exception as error:
        logger.exception("Feedback alert could not be delivered.")
        await update.effective_message.reply_text(
            "Sorry, your feedback could not be sent. Please try again later."
        )
        return

    await update.effective_message.reply_text(
        "✅ Thank you! Your feedback was sent."
    )


async def cancel_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    context.user_data["awaiting_feedback"] = False
    await update.effective_message.reply_text("Cancelled.")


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
# IMAGE DOWNLOAD HELPER
# ==========================================

async def get_image_from_message(message, context):
    """
    Return (image_bytes, mime_type) for Telegram photo messages
    or image documents. Return (None, None) if there is no image.
    """
    telegram_file = None
    mime_type = None
    file_size = None

    if message.photo:
        # Telegram photo sizes are ordered from smallest to largest.
        photo = message.photo[-1]
        telegram_file = await context.bot.get_file(photo.file_id)
        mime_type = "image/jpeg"
        file_size = photo.file_size

    elif message.document and message.document.mime_type:
        document_mime = message.document.mime_type.lower()

        if document_mime.startswith("image/"):
            telegram_file = await context.bot.get_file(
                message.document.file_id
            )
            mime_type = document_mime
            file_size = message.document.file_size

    if telegram_file is None:
        return None, None

    if file_size and file_size > MAX_IMAGE_SIZE:
        raise ValueError(
            "This image is too large. Please send an image smaller than 15 MB."
        )

    image_data = await telegram_file.download_as_bytearray()
    image_bytes = bytes(image_data)

    if len(image_bytes) > MAX_IMAGE_SIZE:
        raise ValueError(
            "This image is too large. Please send an image smaller than 15 MB."
        )

    return image_bytes, mime_type


# ==========================================
# FORMAT GEMINI MARKDOWN FOR TELEGRAM
# ==========================================

def format_for_telegram(text: str) -> str:
    """
    Convert Gemini's Markdown (**bold**, * bullets, `code`, ``` blocks)
    into Telegram-safe HTML.
    """
    parts = re.split(r"(```.*?```)", text, flags=re.DOTALL)
    output = []

    for part in parts:
        if part.startswith("```") and part.endswith("```") and len(part) >= 6:
            code = re.sub(r"^```\w*\n?", "", part)[:-3]
            output.append(f"<pre>{html.escape(code)}</pre>")
        else:
            part = html.escape(part)
            part = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", part)
            part = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", part)
            part = re.sub(r"(?m)^(\s*)[\*\-]\s+", r"\1• ", part)
            output.append(part)

    return "".join(output)


# ==========================================
# GEMINI MESSAGE HANDLER
# ==========================================

async def ai_message_handler(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    message = update.effective_message

    if message is None:
        return

    conversation_key = get_conversation_key(update)
    if conversation_key is None:
        await message.reply_text("I couldn't identify this Telegram user or chat.")
        return

    # The user pressed /feedback: this message is their feedback.
    if context.user_data.get("awaiting_feedback"):
        feedback_text = (message.text or message.caption or "").strip()

        if not feedback_text:
            await message.reply_text(
                "Please type your feedback as text, or send /cancel."
            )
            return

        context.user_data["awaiting_feedback"] = False
        await submit_feedback(update, feedback_text)
        return

    


    # Handle verified bot identity questions directly.
    identity_answer = get_identity_response(message.text or "")

    if identity_answer:
        await message.reply_text(identity_answer)
        return

    if not allow_request(update):
        await message.reply_text(
            f"Daily limit reached ({DAILY_LIMIT} messages). "
            "Please come back tomorrow! 🙏"
        )
        return


    image_bytes = None
    image_mime_type = None

    try:
        # Text messages use message.text.
        # Photo/document captions use message.caption.
        user_message = (message.text or message.caption or "").strip()

        if len(user_message) > MAX_MESSAGE_LENGTH:
            await message.reply_text(
                f"Your message is too long. Please keep it under {MAX_MESSAGE_LENGTH} characters."
            )
            return

        # Handle standalone logo requests before website generation.
        if user_message and looks_like_logo_request(user_message):
            await generate_and_send_logo(update, user_message)
            return

        # Route full-stack requests before the standalone HTML preview.
        if user_message and looks_like_fullstack_request(user_message):
            await generate_and_send_fullstack(update, user_message)
            return

        if user_message and looks_like_app_request(user_message):
            await generate_and_send_app(update, user_message)
            return

        # Download a Telegram photo or image document, if present.
        image_bytes, image_mime_type = await get_image_from_message(
            message,
            context,
        )

        if image_bytes and not user_message:
            user_message = (
                "Please describe this image. Identify the important "
                "objects and read any clearly visible text."
            )

        # Do not silently ignore unsupported empty messages.
        if not user_message and not image_bytes:
            await message.reply_text(
                "Please send a text message or an image with a question."
            )
            return

        await context.bot.send_chat_action(
            chat_id=update.effective_chat.id,
            action="typing",
        )

        answer = await asyncio.wait_for(
            ask_gemini(
                user_message,
                image_bytes=image_bytes,
                image_mime_type=image_mime_type,
                history=get_history(conversation_key),
            ),
            timeout=85,
        )

        # Telegram text messages have a 4096-character limit.
        answer = answer or "I couldn't generate a response. Please try again."

        # Remember this exchange (skip error messages).
        if not answer.startswith(("Sorry!", "I couldn't")):
            history_text = (
                f"[Image] {user_message}" if image_bytes else user_message
            )
            save_history(conversation_key, history_text, answer)

        # Chunks are 3500 so HTML escaping can't push past the limit.
        for start in range(0, len(answer), 3500):
            chunk = answer[start:start + 3500]
            try:
                await message.reply_text(
                    format_for_telegram(chunk),
                    parse_mode="HTML",
                )
            except Exception:
                # If Telegram rejects the formatting, send plain text.
                await message.reply_text(chunk)

    except asyncio.TimeoutError:
        await message.reply_text(
            "AI is taking too long to respond. Please try again."
        )

    except ValueError as error:
        await message.reply_text(str(error))

    except Exception as error:
        logger.exception("Telegram/Gemini handler failed.")
        await message.reply_text(
            "Sorry! I couldn't process your message or image. "
            "Please try again later."
        )


# ==========================================
# AI-GENERATED WEB APP PREVIEWS
# ==========================================

def looks_like_logo_request(message: str) -> bool:
    """Detect logo creation requests without stealing website briefs."""
    text = message.lower().strip()
    logo_target = re.search(r"\b(logo|wordmark|lettermark|brand mark|brandmark|emblem)\b", text)
    create_intent = re.search(r"\b(create|make|generate|design|draw|craft)\b", text)
    website_brief = re.search(r"\b(website|web app|full[- ]?stack|landing page|homepage|webpage)\b", text)
    return bool(logo_target and create_intent and not website_brief)


async def generate_and_send_logo(update: Update, prompt: str) -> None:
    """Generate a logo image and deliver it directly in Telegram."""
    message = update.effective_message
    try:
        await contextless_typing(update)
        image_bytes, mime_type = await asyncio.wait_for(generate_logo_image(prompt), timeout=110)
        if not image_bytes:
            raise RuntimeError("The image model returned no logo image.")
        image_file = io.BytesIO(image_bytes)
        image_file.name = "generated-logo.png"
        await message.reply_photo(
            photo=InputFile(image_file, filename="generated-logo.png"),
            caption="🎨 Your logo is ready!",
        )
    except asyncio.TimeoutError:
        await message.reply_text(
            "Logo generation took too long. Please try again with a simpler brief."
        )
    except ImageGenerationError as error:
        logger.warning("Logo generation unavailable: %s", error)
        await message.reply_text(f"⚠️ {error}")
    except Exception:
        logger.exception("Logo generation failed.")
        await message.reply_text(
            "Sorry, logo generation failed unexpectedly. "
            "Please try again later or contact the bot owner."
        )


def looks_like_fullstack_request(message: str) -> bool:
    text = message.lower()
    return bool(re.search(r"\b(full[- ]?stack|frontend.{0,20}backend|backend.{0,20}frontend)\b", text))


def looks_like_app_request(message: str) -> bool:
    """Detect clear requests to generate a website or interactive UI."""
    text = message.lower().strip()
    action = re.search(r"\b(create|build|generate|design|make)\b", text)
    target = re.search(
        r"\b(app|application|website|web app|interface|ui|dashboard|landing page|login page)\b",
        text,
    )
    return bool(action and target)


def store_generated_preview(update: Update, generated_html: str) -> str:
    """Store a temporary standalone HTML preview and return its public URL."""
    base_url = (
        os.getenv("STAGING_PUBLIC_BASE_URL")
        or os.getenv("RENDER_EXTERNAL_URL")
        or ""
    ).strip().rstrip("/")
    if not base_url:
        raise ValueError("The staging public URL is not configured.")

    now = datetime.datetime.now(datetime.timezone.utc).timestamp()
    expired = [
        token for token, (created, *_rest) in preview_store.items()
        if now - created > PREVIEW_TTL_SECONDS
    ]
    for token in expired:
        preview_store.pop(token, None)

    while len(preview_store) >= MAX_PREVIEWS:
        oldest = min(preview_store, key=lambda key: preview_store[key][0])
        preview_store.pop(oldest, None)

    chat = update.effective_chat
    user = update.effective_user
    if chat is None or user is None:
        raise ValueError("I couldn't identify this Telegram chat or user.")

    token = secrets.token_urlsafe(18)
    preview_store[token] = (now, generated_html, chat.id, user.id)
    return f"{base_url}/preview/{token}"


async def generate_and_send_fullstack(update: Update, prompt: str) -> None:
    """Generate a multi-file source project and send it as a ZIP."""
    message = update.effective_message
    try:
        await contextless_typing(update)
        files = await asyncio.wait_for(generate_fullstack_project(prompt), timeout=180)
        if not isinstance(files, list) or not 5 <= len(files) <= 20:
            raise ValueError("The generated project has an invalid file list.")

        archive_buffer = io.BytesIO()
        total_size = 0
        seen_paths = set()
        with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for item in files:
                if not isinstance(item, dict):
                    raise ValueError("A generated file has an invalid format.")
                path, content = item.get("path"), item.get("content")
                if not isinstance(path, str) or not isinstance(content, str):
                    raise ValueError("A generated file is missing its path or content.")
                normalized = path.replace("\\", "/")
                parts = normalized.split("/")
                if (not normalized or normalized.startswith("/")
                    or any(part in ("", ".", "..") for part in parts)
                    or ":" in parts[0] or normalized in seen_paths):
                    raise ValueError("The project contains an unsafe or duplicate file path.")
                if len(content) > 60000:
                    raise ValueError("One generated file is too large.")
                total_size += len(content.encode("utf-8"))
                if total_size > 450000:
                    raise ValueError("The generated project exceeds the size limit.")
                seen_paths.add(normalized)
                archive.writestr("generated-fullstack-project/" + normalized, content)

        # Generate a separate browser-safe HTML preview from the same brief.
        # If preview generation fails, still deliver the source ZIP.
        try:
            preview_html = await asyncio.wait_for(generate_web_app(prompt), timeout=100)
            if not preview_html or len(preview_html) > MAX_GENERATED_APP_LENGTH:
                raise ValueError("The generated interface preview is empty or too large.")
            preview_url = store_generated_preview(update, preview_html)
            await message.reply_text(
                "🎨 Your interface preview is ready!\n\n"
                f"👀 View the website: {preview_url}\n\n"
                "This is a standalone visual preview using sample data. "
                "The full Vue + Express + MySQL source project is attached below as a ZIP. "
                "The backend and database are not running in this preview. "
                "The preview link is temporary (about 2 hours)."
            )
        except Exception:
            logger.exception("Full-stack interface preview generation failed.")
            await message.reply_text(
                "I created your source project, but couldn't prepare the visual preview this time. "
                "You can still download the ZIP below."
            )
        archive_buffer.seek(0)
        await message.reply_document(
            document=InputFile(archive_buffer, filename="fullstack-project.zip"),
            caption=(
                "📦 Complete full-stack source project. Includes Vue frontend, "
                "Express backend, MySQL schema, .env.example, and README setup instructions. "
                "Review it and run it locally; generated code is not executed on this server."
            ),
        )
    except asyncio.TimeoutError:
        await message.reply_text("Full-stack generation took too long. Try a smaller project brief.")
    except Exception:
        logger.exception("Full-stack project generation failed.")
        await message.reply_text("Sorry, I couldn't create the project. Please try a clearer description.")


async def generate_and_send_app(update: Update, prompt: str) -> None:
    message = update.effective_message
    base_url = (
        os.getenv("STAGING_PUBLIC_BASE_URL")
        or os.getenv("RENDER_EXTERNAL_URL")
        or ""
    ).strip().rstrip("/")

    if not base_url:
        await message.reply_text(
            "App preview is not configured yet. Please set PUBLIC_BASE_URL "
            "to this service's public HTTPS URL in Render."
        )
        return

    try:
        await contextless_typing(update)
        generated_html = await asyncio.wait_for(
            generate_web_app(prompt),
            timeout=100,
        )
        if not generated_html or len(generated_html) > MAX_GENERATED_APP_LENGTH:
            raise ValueError("The generated app is empty or too large.")

        now = datetime.datetime.now(datetime.timezone.utc).timestamp()
        expired = [
            token for token, (created, *_rest) in preview_store.items()
            if now - created > PREVIEW_TTL_SECONDS
        ]
        for token in expired:
            preview_store.pop(token, None)

        while len(preview_store) >= MAX_PREVIEWS:
            oldest = min(preview_store, key=lambda key: preview_store[key][0])
            preview_store.pop(oldest, None)

        token = secrets.token_urlsafe(18)
        chat = update.effective_chat
        user = update.effective_user
        if chat is None or user is None:
            raise ValueError("I couldn't identify this Telegram chat or user.")

        # Keep the preview tied to the requesting user and chat so only they
        # can retrieve its source code from the Telegram button.
        preview_store[token] = (now, generated_html, chat.id, user.id)
        preview_url = f"{base_url}/preview/{token}"
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton(
                "📄 Get HTML source code",
                callback_data=f"app_code_{token}",
            )]
        ])

        await message.reply_text(
            "✨ Your website preview is ready!\n\n"
            f"Preview: {preview_url}\n\n"
            "Open the preview and check the design. When you're happy with it, "
            "tap the button below to receive the complete HTML, CSS, and "
            "JavaScript source file.\n\n"
            "This preview is temporary (about 2 hours). Backend, database, "
            "login, and payment features are not connected in this version.",
            reply_markup=keyboard,
        )
    except asyncio.TimeoutError:
        await message.reply_text(
            "App generation took too long. Please try a shorter or simpler prompt."
        )
    except Exception:
        logger.exception("Generated app creation failed.")
        await message.reply_text(
            "Sorry, I couldn't generate that app right now. Please try again "
            "with a more specific description."
        )


async def send_generated_app_code(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Send the generated single-file website source to its requesting user."""
    query = update.callback_query
    if query is None or query.message is None:
        return

    token = (query.data or "").removeprefix("app_code_")
    entry = preview_store.get(token)
    if entry is None:
        await query.answer(
            "This preview has expired. Please generate the website again.",
            show_alert=True,
        )
        return

    created_at, generated_html, owner_chat_id, owner_user_id = entry
    now = datetime.datetime.now(datetime.timezone.utc).timestamp()
    if now - created_at > PREVIEW_TTL_SECONDS:
        preview_store.pop(token, None)
        await query.answer(
            "This preview has expired. Please generate the website again.",
            show_alert=True,
        )
        return

    if (
        query.message.chat_id != owner_chat_id
        or query.from_user.id != owner_user_id
    ):
        await query.answer(
            "Only the person who requested this website can download its code.",
            show_alert=True,
        )
        return

    await query.answer("Preparing your source code...")
    source_file = InputFile(
        io.BytesIO(generated_html.encode("utf-8")),
        filename="generated-website.html",
    )
    await context.bot.send_document(
        chat_id=owner_chat_id,
        document=source_file,
        caption=(
            "Your website source code is ready. This single HTML file includes "
            "the page structure, CSS styling, and JavaScript interactions."
        ),
    )


async def contextless_typing(update: Update) -> None:
    chat = update.effective_chat
    if chat is not None:
        await bot.send_chat_action(chat_id=chat.id, action="typing")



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

    if query is None:
        return

    # Only the authenticated owner may change schedule state.
    if not is_owner(update):
        await query.answer(
            "⛔ Access denied. Only the bot owner can use these buttons.",
            show_alert=True,
        )
        return

    # Also ensure the callback belongs to the configured notification chat.
    if query.message is None or str(query.message.chat_id) != str(CHAT_ID):
        await query.answer("Invalid schedule message.", show_alert=True)
        return

    await query.answer()

    today_index = datetime.datetime.now(CAMBODIA_TZ).weekday()
    today_event = Schedule_db.Work_schedule.get(today_index, [])

    if query.data == "permission_granted":
        for item in today_event:
            skipped_items.add(
                f"{today_index}_{item['Subject']}"
            )

        await query.edit_message_text(
            text=(
                "☀️ **Good Morning! Here is your schedule for today:**\n\n"
                "✅ **Permission registered. Have a nice day!**"
            ),
            parse_mode="Markdown",
        )
        return

    if query.data and query.data.startswith("off_"):
        try:
            skipped_index = int(query.data.split("_", 1)[1])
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
        item_key = f"{today_index}_{selected_item['Subject']}"
        skipped_items.add(item_key)

        update_text = (
            "☀️ **Good Morning! Here is your schedule for today:**\n\n"
        )
        update_keyboard = []

        for index, item in enumerate(today_event):
            current_item_key = f"{today_index}_{item['Subject']}"

            if current_item_key in skipped_items:
                update_text += (
                    f"• ~~**{item['Time']}**: {item['Subject']} "
                    f"({item['Room']})~~ ✅ *(Off)*\n"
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
    CommandHandler("app", app_command)
)

telegram_app.add_handler(
    CommandHandler("logo", logo_command)
)

telegram_app.add_handler(
    CommandHandler("fullstack", fullstack_command)
)

telegram_app.add_handler(
    CommandHandler("schedule", schedule_command)
)

telegram_app.add_handler(
    CommandHandler("clear", clear_command)
)

telegram_app.add_handler(
    CommandHandler("feedback", feedback_command)
)

telegram_app.add_handler(
    CommandHandler("cancel", cancel_command)
)

telegram_app.add_handler(
    CommandHandler("usage", usage_command)
)

telegram_app.add_handler(
    CommandHandler("resetusage", reset_usage_command)
)

telegram_app.add_handler(
    CallbackQueryHandler(
        send_generated_app_code,
        pattern=r"^app_code_[A-Za-z0-9_-]+$",
    )
)

telegram_app.add_handler(
    CallbackQueryHandler(handle_button_click)
)

# Supports normal text, Telegram photos, and image documents.
IMAGE_DOCUMENT_FILTER = filters.Document.IMAGE

telegram_app.add_handler(
    MessageHandler(
        (filters.TEXT & ~filters.COMMAND)
        | filters.PHOTO
        | IMAGE_DOCUMENT_FILTER,
        ai_message_handler,
    )
)


# ==========================================
# FASTAPI LIFESPAN / SCHEDULER
# ==========================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_usage_db()

    logger.info("===== Scheduler Starting =====")
    logger.info("PID: %s", os.getpid())
    logger.info("Replica: %s", os.getenv("RENDER_INSTANCE_ID", "unknown"))

    # Schedule reminders are OFF by default.
    # Set ENABLE_SCHEDULE=true in Render's Environment tab to turn them on.
    if ENABLE_SCHEDULE:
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

    logger.info("Schedule enabled: %s", ENABLE_SCHEDULE)
    logger.info("Scheduled jobs: %s", scheduler.get_jobs())

    try:
        await telegram_app.initialize()

        # This bot uses polling. Remove any old webhook first.
        # Do not drop queued messages when starting.
        await telegram_app.bot.delete_webhook(
            drop_pending_updates=False
        )

        await telegram_app.start()

        if telegram_app.updater is None:
            raise RuntimeError("Telegram updater is not available.")

        await telegram_app.updater.start_polling(
            drop_pending_updates=False
        )

        logger.info("Telegram bot polling started.")

        # Start reminders only after the Telegram bot is initialized and polling.
        if ENABLE_SCHEDULE:
            scheduler.start()
            logger.info("Staging scheduler started.")

        yield

    finally:
        if telegram_app.updater and telegram_app.updater.running:
            await telegram_app.updater.stop()

        if telegram_app.running:
            await telegram_app.stop()

        await telegram_app.shutdown()

        if scheduler.running:
            scheduler.shutdown(wait=False)

        logger.info("Application shutdown complete.")


app = FastAPI(
    title="Gemi_AI Staging",
    lifespan=lifespan,
)


# ==========================================
# FASTAPI ROUTES
# ==========================================

@app.get("/preview/{preview_id}", response_class=HTMLResponse)
def preview_generated_app(preview_id: str):
    entry = preview_store.get(preview_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Preview not found or expired.")

    created_at, generated_html, _owner_chat_id, _owner_user_id = entry
    now = datetime.datetime.now(datetime.timezone.utc).timestamp()
    if now - created_at > PREVIEW_TTL_SECONDS:
        preview_store.pop(preview_id, None)
        raise HTTPException(status_code=404, detail="Preview expired.")

    response = HTMLResponse(content=generated_html)
    response.headers["Content-Security-Policy"] = (
        "sandbox allow-scripts; default-src 'none'; "
        "script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
        "img-src data: blob:; font-src data:; "
        "connect-src 'none'; form-action 'none'; frame-src 'none'; "
        "object-src 'none'; base-uri 'none'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.api_route("/", methods=["GET", "HEAD"])
def home():
    return {
        "status": "Gemi_AI staging is running",
        "environment": "staging"
    }


def verify_trigger_api_key(api_key: str | None) -> None:
    """Fail closed: manual trigger endpoints require X-API-Key."""
    if not API_TRIGGER_TOKEN:
        raise HTTPException(
            status_code=503,
            detail="Manual trigger endpoints are disabled: API_TRIGGER_TOKEN is not configured.",
        )

    if api_key is None or not secrets.compare_digest(api_key, API_TRIGGER_TOKEN):
        raise HTTPException(status_code=401, detail="Unauthorized.")


@app.post("/trigger-now")
async def trigger_now(api_key: str | None = Header(default=None, alias="X-API-Key")):
    verify_trigger_api_key(api_key)
    await send_morning()

    return {"status": "Morning overview sent manually!"}


@app.post("/trigger-checkup")
async def trigger_checkup(api_key: str | None = Header(default=None, alias="X-API-Key")):
    verify_trigger_api_key(api_key)
    await check_up()

    return {"status": "Checkup triggered manually!"}



@app.get("/health")
def health():
    """Render health check for the isolated staging service."""
    return {"status": "ok", "environment": "staging"}
