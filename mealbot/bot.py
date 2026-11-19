"""Telegram bot: /token posts every member's 360 Welfare meal token."""

from __future__ import annotations

import asyncio
import functools
import logging

from telegram import (
    BotCommand,
    BotCommandScopeAllGroupChats,
    BotCommandScopeAllPrivateChats,
    Message,
    Update,
)
from telegram.constants import ChatType
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    TypeHandler,
    filters,
)

from .config import Config, load_config
from .store import Member, Store
from .welfare import MealToken, WelfareError, get_meal_token, normalize_secret

log = logging.getLogger(__name__)

NAME, CODICE, PASSWORD, SECRET = range(4)

HELP = (
    "🍽 <b>Meal bot</b>\n"
    "Get your group's 360 Welfare meal tokens with one command.\n\n"
    "<b>Getting started</b>\n"
    "1. Send /whoami and give your user ID to the bot's admin so they can add you.\n"
    "2. Once added, send /register here in this private chat. I'll ask for a display name, "
    "your Polimi Codice Persona, password and authenticator secret key. "
    "I delete your password and key messages right away and test the login.\n"
    "3. In the group, send /token to get everyone's meal token.\n\n"
    "<b>Commands</b>\n"
    "/token – everyone's meal token\n"
    "/token <i>name</i> – one person's token\n"
    "/members – who is registered\n"
    "/register – add or update your login (private chat only)\n"
    "/unregister – delete your saved login\n"
    "/whoami – your Telegram user ID and this chat's ID\n"
    "/help – show this message"
)

# Shown on the bot's empty chat screen ("What can this bot do?"), max 512 characters.
DESCRIPTION = (
    "🍽 Get your group's 360 Welfare meal tokens with one command.\n\n"
    "How to start:\n"
    "1. Press Start, then send /whoami and give your ID to the admin.\n"
    "2. Send /register to save your Polimi login (it's stored encrypted).\n"
    "3. Send /token in the group to get everyone's token.\n\n"
    "Send /help for all commands."
)
# Shown on the bot's profile page and when it's shared, max 120 characters.
SHORT_DESCRIPTION = "Get your group's 360 Welfare meal tokens with /token. Send /help to see how it works."

PRIVATE_COMMANDS = [
    BotCommand("token", "Everyone's meal token (add a name for one person)"),
    BotCommand("register", "Save or update your Polimi login"),
    BotCommand("members", "Who is registered"),
    BotCommand("unregister", "Delete your saved login"),
    BotCommand("whoami", "Show your Telegram user ID"),
    BotCommand("help", "How to use this bot"),
    BotCommand("cancel", "Cancel registration"),
]
GROUP_COMMANDS = [
    BotCommand("token", "Everyone's meal token (add a name for one person)"),
    BotCommand("members", "Who is registered"),
    BotCommand("whoami", "Show your Telegram user ID"),
    BotCommand("help", "How to use this bot"),
]


def _cfg(context: ContextTypes.DEFAULT_TYPE) -> Config:
    return context.bot_data["config"]


def _store(context: ContextTypes.DEFAULT_TYPE) -> Store:
    return context.bot_data["store"]


def restricted(handler):
    """Only users listed in ALLOWED_USER_IDS may use the wrapped command."""

    @functools.wraps(handler)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        if user is None or user.id not in _cfg(context).allowed_user_ids:
            if update.effective_message:
                await update.effective_message.reply_text(
                    "You're not on this bot's member list. Send /whoami and ask the admin to add your ID."
                )
            return ConversationHandler.END
        return await handler(update, context)

    return wrapper


async def _delete_quietly(message: Message | None) -> None:
    if message is None:
        return
    try:
        await message.delete()
    except Exception:
        log.debug("could not delete message %s", message.message_id)


def _delete_later(messages: list[Message], seconds: int) -> None:
    async def run():
        await asyncio.sleep(seconds)
        for m in messages:
            await _delete_quietly(m)

    asyncio.get_running_loop().create_task(run())


# ---------------------------------------------------------------------------
# Basic commands
# ---------------------------------------------------------------------------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_html(HELP)


async def whoami(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        f"Your user ID: {update.effective_user.id}\nThis chat's ID: {update.effective_chat.id}"
    )


@restricted
async def members(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    names = _store(context).names()
    text = "Registered: " + ", ".join(names) if names else "Nobody is registered yet. DM me /register."
    await update.effective_message.reply_text(text)


@restricted
async def unregister(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    removed = _store(context).delete(update.effective_user.id)
    await update.effective_message.reply_text("Your login was deleted." if removed else "You weren't registered.")


# ---------------------------------------------------------------------------
# /token
# ---------------------------------------------------------------------------

async def _fetch(member: Member, cfg: Config) -> MealToken:
    return await get_meal_token(
        member.codice, member.password, member.secret, label=member.name, debug_dir=cfg.debug_dir
    )


@restricted
async def token(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cfg = _cfg(context)
    everyone = _store(context).all()
    if not everyone:
        await update.effective_message.reply_text("Nobody is registered yet. DM me /register.")
        return

    query = " ".join(context.args).strip().lower()
    targets = [m for m in everyone if m.name.lower().startswith(query)] if query else everyone
    if not targets:
        await update.effective_message.reply_text(
            f"No member matches “{query}”. Registered: {', '.join(m.name for m in everyone)}"
        )
        return

    status = await update.effective_message.reply_text(
        f"⏳ Logging in for {len(targets)} member{'s' if len(targets) != 1 else ''}…"
    )
    results = await asyncio.gather(*(_fetch(m, cfg) for m in targets), return_exceptions=True)

    lines: list[str] = []
    for member, result in zip(targets, results):
        if isinstance(result, MealToken):
            lines.append(f"🍽 {member.name}: {result.number}")
        else:
            if isinstance(result, WelfareError):
                reason = str(result)
            else:
                log.error("token for %s failed", member.name, exc_info=result)
                reason = "unexpected error (see bot logs)"
            lines.append(f"⚠️ {member.name}: {reason}")

    await status.edit_text("\n".join(lines))

    if cfg.token_message_ttl > 0:
        _delete_later([status], cfg.token_message_ttl)


# ---------------------------------------------------------------------------
# /register conversation (private chat only)
# ---------------------------------------------------------------------------

@restricted
async def register_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.effective_chat.type != ChatType.PRIVATE:
        await update.effective_message.reply_text("Send /register to me in a private chat, not in the group.")
        return ConversationHandler.END
    context.user_data.clear()
    await update.effective_message.reply_text(
        "Let's save your Polimi login. Send /cancel at any time.\n\n"
        "1/4 – What name should the group see for you?"
    )
    return NAME


async def register_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    name = update.effective_message.text.strip()[:32]
    if not name:
        await update.effective_message.reply_text("Please send a name.")
        return NAME
    context.user_data["name"] = name
    await update.effective_message.reply_text("2/4 – Your Polimi Codice Persona (the username you log in with):")
    return CODICE


async def register_codice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["codice"] = update.effective_message.text.strip()
    await update.effective_message.reply_text(
        "3/4 – Your Polimi password. I'll delete your message right after reading it."
    )
    return PASSWORD


async def register_password(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["password"] = update.effective_message.text
    await _delete_quietly(update.effective_message)
    await update.effective_message.chat.send_message(
        "4/4 – Your authenticator *secret key* (the base32 text behind the 2FA QR code, "
        "or an otpauth:// link). I'll delete it right after reading it too.",
        parse_mode="Markdown",
    )
    return SECRET


async def register_secret(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    raw = update.effective_message.text
    chat = update.effective_message.chat
    await _delete_quietly(update.effective_message)
    try:
        secret = normalize_secret(raw)
    except ValueError as exc:
        await chat.send_message(f"{exc}\nSend the secret key again, or /cancel.")
        return SECRET

    data = context.user_data
    member = Member(update.effective_user.id, data["name"], data["codice"], data["password"], secret)
    _store(context).save(member)
    context.user_data.clear()

    status = await chat.send_message("Saved 🔒 Testing your login now…")
    try:
        result = await _fetch(member, _cfg(context))
        await status.edit_text(f"✅ Login works. Test token: {result.number}\nYou can use /token in the group now.")
    except WelfareError as exc:
        await status.edit_text(f"Saved, but the test login failed: {exc}\nFix it by running /register again.")
    except Exception:
        log.exception("test login failed")
        await status.edit_text("Saved, but the test login hit an unexpected error (see bot logs).")
    return ConversationHandler.END


async def register_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.clear()
    await update.effective_message.reply_text("Cancelled. Nothing was saved.")
    return ConversationHandler.END


async def register_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Forget a half-finished registration (it may contain a password) after the timeout."""
    context.user_data.clear()
    if update and update.effective_chat:
        await update.effective_chat.send_message("Registration timed out. Nothing was saved; send /register to start again.")
    return ConversationHandler.END


# ---------------------------------------------------------------------------

async def _set_profile(app: Application) -> None:
    """Publish the command menu and descriptions to Telegram on every start."""
    bot = app.bot
    try:
        await bot.set_my_commands(PRIVATE_COMMANDS, scope=BotCommandScopeAllPrivateChats())
        await bot.set_my_commands(GROUP_COMMANDS, scope=BotCommandScopeAllGroupChats())
        await bot.set_my_description(DESCRIPTION)
        await bot.set_my_short_description(SHORT_DESCRIPTION)
    except Exception:
        log.exception("could not update the bot's commands/description")


def build_app(cfg: Config) -> Application:
    app = (
        Application.builder()
        .token(cfg.bot_token)
        .concurrent_updates(True)
        .post_init(_set_profile)
        .build()
    )
    app.bot_data["config"] = cfg
    app.bot_data["store"] = Store(cfg.db_path, cfg.master_key)

    text = filters.TEXT & ~filters.COMMAND
    app.add_handler(
        ConversationHandler(
            entry_points=[CommandHandler("register", register_start)],
            states={
                NAME: [MessageHandler(text, register_name)],
                CODICE: [MessageHandler(text, register_codice)],
                PASSWORD: [MessageHandler(text, register_password)],
                SECRET: [MessageHandler(text, register_secret)],
                ConversationHandler.TIMEOUT: [TypeHandler(Update, register_timeout)],
            },
            fallbacks=[CommandHandler("cancel", register_cancel)],
            conversation_timeout=300,
        )
    )
    app.add_handler(CommandHandler(["start", "help"], start))
    app.add_handler(CommandHandler("whoami", whoami))
    app.add_handler(CommandHandler("members", members))
    app.add_handler(CommandHandler("unregister", unregister))
    app.add_handler(CommandHandler("token", token))
    return app


def main() -> None:
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    cfg = load_config()
    if not cfg.allowed_user_ids:
        log.warning("ALLOWED_USER_IDS is empty: only /whoami and /help will work until you add IDs to .env")
    build_app(cfg).run_polling(allowed_updates=Update.ALL_TYPES)
