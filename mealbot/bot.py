"""Telegram bot: /token opens a menu to fetch 360 Welfare meal tokens for chosen members."""

from __future__ import annotations

import asyncio
import functools
import logging
import time

from telegram import (
    BotCommand,
    BotCommandScopeAllGroupChats,
    BotCommandScopeAllPrivateChats,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    Update,
)
from telegram.constants import ChatMemberStatus, ChatType
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    TypeHandler,
    filters,
)

from .access import Access, Membership
from .config import Config, load_config
from .store import Member, Store
from .welfare import MealToken, Profile, ProfileChoiceNeeded, WelfareError, get_meal_token, normalize_secret

log = logging.getLogger(__name__)

NAME, CODICE, PASSWORD, SECRET = range(4)

HELP = (
    "🍽 <b>Meal bot</b>\n"
    "Send /token and pick whose 360 Welfare meal tokens you want.\n\n"
    "<b>Getting started</b>\n"
    "1. Join the bot's Telegram group. Everyone in the group can use the bot.\n"
    "2. Send /register here in this private chat. I'll ask for a display name, "
    "your Polimi Codice Persona, password and authenticator secret key. "
    "I delete your password and key messages right away and test the login.\n"
    "3. Send /token: a menu opens with you selected. Tap names to add or remove people, then tap Get.\n\n"
    "If you leave the group, your saved login is deleted automatically.\n\n"
    "<b>Commands</b>\n"
    "/token – choose whose meal tokens to get (you're pre-selected)\n"
    "/token <i>name name…</i> – open the menu with those people pre-selected\n"
    "/members – who is registered\n"
    "/register – add or update your login (private chat only)\n"
    "/unregister – delete your saved login\n"
    "/matricola – choose which matricola to use (if you have several)\n"
    "/whoami – your Telegram user ID and this chat's ID\n"
    "/help – show this message\n\n"
    "<b>Admin</b>\n"
    "/linkgroup – send in a group to make it the bot's group"
)

# Shown on the bot's empty chat screen ("What can this bot do?"), max 512 characters.
DESCRIPTION = (
    "🍽 Send /token and pick whose 360 Welfare meal tokens you want.\n\n"
    "How to start:\n"
    "1. Join the bot's Telegram group: everyone in it can use the bot.\n"
    "2. Press Start and send /register to save your Polimi login (it's stored encrypted).\n"
    "3. Send /token, pick people in the menu and tap Get.\n\n"
    "Send /help for all commands."
)
# Shown on the bot's profile page and when it's shared, max 120 characters.
SHORT_DESCRIPTION = "Send /token and pick whose 360 Welfare meal tokens you want."

PRIVATE_COMMANDS = [
    BotCommand("token", "Choose whose meal tokens to get"),
    BotCommand("register", "Save or update your Polimi login"),
    BotCommand("members", "Who is registered"),
    BotCommand("unregister", "Delete your saved login"),
    BotCommand("matricola", "Choose your matricola (if you have several)"),
    BotCommand("whoami", "Show your Telegram user ID"),
    BotCommand("help", "How to use this bot"),
    BotCommand("cancel", "Cancel registration"),
]
GROUP_COMMANDS = [
    BotCommand("token", "Choose whose meal tokens to get"),
    BotCommand("members", "Who is registered"),
    BotCommand("whoami", "Show your Telegram user ID"),
    BotCommand("help", "How to use this bot"),
]


def _cfg(context: ContextTypes.DEFAULT_TYPE) -> Config:
    return context.bot_data["config"]


def _store(context: ContextTypes.DEFAULT_TYPE) -> Store:
    return context.bot_data["store"]


def _access(context: ContextTypes.DEFAULT_TYPE) -> Access:
    return context.bot_data["access"]


def restricted(handler):
    """Only allowed users (group members, admins, ALLOWED_USER_IDS) may use the command,
    and in group chats only inside the linked group."""

    @functools.wraps(handler)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        user, chat, message = update.effective_user, update.effective_chat, update.effective_message
        access = _access(context)
        refusal = None
        if user is None or chat is None:
            return ConversationHandler.END
        if chat.type != ChatType.PRIVATE and chat.id != access.group_id:
            refusal = "I only work in my own group. The bot's admin can link this group with /linkgroup."
        elif not await access.is_allowed(context.bot, user.id):
            if access.group_id is None:
                refusal = "This bot isn't linked to a group yet. The admin needs to send /linkgroup in the group."
            else:
                refusal = "Only members of this bot's group can use it. Ask to be added to the group."
        if refusal:
            if message:
                await message.reply_text(refusal)
            return ConversationHandler.END
        return await handler(update, context)

    return wrapper


def registered(handler):
    """The command needs the caller to have a saved login; otherwise ask them to register.
    Put it below @restricted so access is checked first."""

    @functools.wraps(handler)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if _store(context).get_member_name(update.effective_user.id) is None:
            if update.effective_chat.type == ChatType.PRIVATE:
                text = "You aren't registered yet. Send /register to save your Polimi login first."
            else:
                text = (
                    "You aren't registered yet. Open a private chat with me "
                    f"(t.me/{context.bot.username}) and send /register to save your Polimi login first."
                )
            await update.effective_message.reply_text(text)
            return ConversationHandler.END
        return await handler(update, context)

    return wrapper


async def _remove_leaver(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> str | None:
    """Delete the saved login of someone who left the group. Returns their name if one was deleted."""
    access, store = _access(context), _store(context)
    access.forget(user_id)
    if access.is_listed(user_id):
        return None  # allowed independently of the group
    name = store.get_member_name(user_id)
    if not name or not store.delete(user_id):
        return None
    log.info("removed saved login of %s (%s): no longer in the group", name, user_id)
    try:
        await context.bot.send_message(
            user_id, "You're no longer in the meal bot's group, so I deleted your saved login."
        )
    except Exception:
        pass  # they may have blocked the bot
    return name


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
@registered
async def members(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    names = _store(context).names()
    text = "Registered: " + ", ".join(names) if names else "Nobody is registered yet. DM me /register."
    await update.effective_message.reply_text(text)


async def unregister(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Anyone may delete their own login, even if they no longer have access.
    removed = _store(context).delete(update.effective_user.id)
    await update.effective_message.reply_text("Your login was deleted." if removed else "You weren't registered.")


# ---------------------------------------------------------------------------
# Linked group: /linkgroup and keeping logins in sync with membership
# ---------------------------------------------------------------------------

async def linkgroup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    access, chat, message = _access(context), update.effective_chat, update.effective_message
    if not access.is_admin(update.effective_user.id):
        await message.reply_text("Only the bot's admin can link a group.")
        return
    if chat.type == ChatType.PRIVATE:
        await message.reply_text("Send /linkgroup inside the group you want to link.")
        return
    if _cfg(context).group_chat_id is not None:
        await message.reply_text("The group is fixed by GROUP_CHAT_ID in .env. Remove it there to use /linkgroup.")
        return
    access.link_group(chat.id)
    await message.reply_text(
        "✅ Linked. Everyone in this group can now use the bot, and anyone who leaves loses access "
        "and their saved login is deleted.\n\n"
        "Tip: set the group so only admins can add members (Edit → Permissions)."
    )


async def on_left_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Service message: someone left or was removed from a group."""
    message = update.effective_message
    left = message.left_chat_member
    if left is None or message.chat_id != _access(context).group_id:
        return
    if left.id == context.bot.id:
        log.warning("the bot was removed from the linked group")
        return
    name = await _remove_leaver(context, left.id)
    if name:
        await message.chat.send_message(f"🚪 {name} left the group, so their saved login was deleted.")


async def on_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Member status change (only delivered when the bot is a group admin)."""
    change = update.chat_member
    if change is None or change.chat.id != _access(context).group_id:
        return
    new = change.new_chat_member
    gone = new.status in {ChatMemberStatus.LEFT, ChatMemberStatus.BANNED} or (
        new.status == ChatMemberStatus.RESTRICTED and not getattr(new, "is_member", True)
    )
    if not gone:
        _access(context).forget(new.user.id)
        return
    name = await _remove_leaver(context, new.user.id)
    if name:
        await context.bot.send_message(change.chat.id, f"🚪 {name} left the group, so their saved login was deleted.")


async def on_migrate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """A group upgraded to a supergroup gets a new chat ID; follow it."""
    message = update.effective_message
    access = _access(context)
    if message.migrate_to_chat_id and message.chat_id == access.group_id:
        if _cfg(context).group_chat_id is not None:
            log.warning("linked group moved to %s: update GROUP_CHAT_ID in .env", message.migrate_to_chat_id)
        else:
            access.link_group(message.migrate_to_chat_id)
            log.info("linked group migrated to %s", message.migrate_to_chat_id)


# ---------------------------------------------------------------------------
# /token
# ---------------------------------------------------------------------------

async def _fetch(member: Member, cfg: Config, *, profile: str | None = None, ask: bool = False) -> MealToken:
    """Log in as a member. `ask=True` ignores the saved matricola so the choice is offered again."""
    return await get_meal_token(
        member.codice,
        member.password,
        member.secret,
        profile=None if ask else (profile or member.profile),
        label=member.name,
        debug_dir=cfg.debug_dir,
    )


async def _prune_leavers(context: ContextTypes.DEFAULT_TYPE) -> list[str]:
    """Catch leavers the bot missed (e.g. while it was offline) before fetching tokens."""
    access, store = _access(context), _store(context)
    if access.group_id is None:
        return []
    candidates = [m for m in store.all() if not access.is_listed(m.telegram_id)]
    states = await asyncio.gather(*(access.membership(context.bot, m.telegram_id) for m in candidates))
    removed = []
    for member, state in zip(candidates, states):
        if state is Membership.GONE:
            name = await _remove_leaver(context, member.telegram_id)
            if name:
                removed.append(name)
    return removed


MENU_TTL = 300  # seconds a /token menu stays usable
MENU_KEY = "token_menus"


def _menu_markup(menu: dict) -> InlineKeyboardMarkup:
    names = [
        InlineKeyboardButton(f"{'✅' if tid in menu['selected'] else '⬜'} {name}", callback_data=f"tm:t:{tid}")
        for tid, name in menu["members"]
    ]
    rows = [names[i : i + 2] for i in range(0, len(names), 2)]
    rows.append([InlineKeyboardButton("Select all", callback_data="tm:all"), InlineKeyboardButton("Clear", callback_data="tm:none")])
    count = len(menu["selected"])
    rows.append([
        InlineKeyboardButton(f"🍽 Get {count} token{'s' if count != 1 else ''}", callback_data="tm:go"),
        InlineKeyboardButton("✖ Cancel", callback_data="tm:x"),
    ])
    return InlineKeyboardMarkup(rows)


@restricted
@registered
async def token(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/token [names…]: open a menu to pick whose tokens to fetch.

    You are pre-selected; names given after the command (matching the start of a
    member's name) are pre-selected instead. Only the person who opened the menu can use it.
    """
    removed = await _prune_leavers(context)
    if removed:
        await update.effective_message.reply_text("🚪 No longer in the group, saved login deleted: " + ", ".join(removed))
    everyone = _store(context).all()
    me = update.effective_user.id

    queries = [q for q in " ".join(context.args).replace(",", " ").lower().split() if q]
    if queries:
        selected = {m.telegram_id for m in everyone if any(m.name.lower().startswith(q) for q in queries)}
    else:
        selected = {me}

    menu = {
        "owner": me,
        "owner_name": next((m.name for m in everyone if m.telegram_id == me), update.effective_user.first_name),
        "members": [(m.telegram_id, m.name) for m in everyone],
        "selected": selected,
        "created": time.monotonic(),
    }
    message = await update.effective_message.reply_text("Whose meal tokens do you want?", reply_markup=_menu_markup(menu))
    menus = context.chat_data.setdefault(MENU_KEY, {})
    # forget expired menus in this chat
    for mid in [mid for mid, m in menus.items() if time.monotonic() - m["created"] > MENU_TTL]:
        menus.pop(mid, None)
    menus[message.message_id] = menu


async def on_token_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    menus = context.chat_data.get(MENU_KEY, {})
    menu = menus.get(query.message.message_id) if query.message else None

    if menu is None or time.monotonic() - menu["created"] > MENU_TTL:
        if query.message:
            menus.pop(query.message.message_id, None)
        await query.answer("This menu has expired. Send /token again.", show_alert=True)
        try:
            await query.edit_message_text("This menu has expired. Send /token again.")
        except Exception:
            pass
        return
    if query.from_user.id != menu["owner"]:
        await query.answer(f"Only {menu['owner_name']} can use this menu. Send /token to open your own.", show_alert=True)
        return

    action = query.data.removeprefix("tm:")
    if action.startswith("t:"):
        tid = int(action[2:])
        menu["selected"] ^= {tid}
    elif action == "all":
        menu["selected"] = {tid for tid, _ in menu["members"]}
    elif action == "none":
        menu["selected"] = set()
    elif action == "x":
        menus.pop(query.message.message_id, None)
        await query.answer()
        await query.edit_message_text("Cancelled.")
        return
    elif action == "go":
        if not menu["selected"]:
            await query.answer("Select at least one person first.", show_alert=True)
            return
        menus.pop(query.message.message_id, None)  # stops a second tap from running it twice
        await query.answer()
        store = _store(context)
        targets = [m for m in store.all() if m.telegram_id in menu["selected"]]
        if not targets:
            await query.edit_message_text("Nobody you selected is registered anymore.")
            return
        await _send_tokens(context, query.message, targets)
        return

    await query.answer()
    try:
        await query.edit_message_reply_markup(reply_markup=_menu_markup(menu))
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():  # e.g. "Select all" when all are already selected
            raise


async def _send_tokens(context: ContextTypes.DEFAULT_TYPE, status: Message, targets: list[Member]) -> None:
    """Replace the menu message with a progress note, then with the tokens."""
    cfg = _cfg(context)
    await status.edit_text(f"⏳ Logging in for {len(targets)} member{'s' if len(targets) != 1 else ''}…")
    results = await asyncio.gather(*(_fetch(m, cfg) for m in targets), return_exceptions=True)

    lines: list[str] = []
    for member, result in zip(targets, results):
        if isinstance(result, MealToken):
            lines.append(f"🍽 {member.name}: {result.number}")
        else:
            if isinstance(result, WelfareError):
                reason = str(result)
                log.warning("token for %s failed: %s", member.name, reason)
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
        member = _store(context).get(member.telegram_id) or member  # keeps a previously chosen matricola
        result = await _fetch(member, _cfg(context))
        await status.edit_text(f"✅ Login works. Test token: {result.number}\nSend /token to get your meal token.")
    except ProfileChoiceNeeded as exc:
        await _offer_profiles(status, context, exc.profiles)
    except WelfareError as exc:
        log.warning("test login for %s failed: %s", member.name, exc)
        await status.edit_text(f"Saved, but the test login failed: {exc}\nFix it by running /register again.")
    except Exception:
        log.exception("test login failed")
        await status.edit_text("Saved, but the test login hit an unexpected error (see bot logs).")
    return ConversationHandler.END


# ---------------------------------------------------------------------------
# Choosing a matricola (accounts with several)
# ---------------------------------------------------------------------------

async def _offer_profiles(message: Message, context: ContextTypes.DEFAULT_TYPE, profiles: list[Profile]) -> None:
    context.user_data["profile_options"] = [p.matricola for p in profiles]
    buttons = [[InlineKeyboardButton(p.label, callback_data=f"mat:{p.matricola}")] for p in profiles]
    await message.edit_text(
        "Your Polimi account has more than one matricola. "
        "Which one should I use? Pick the one your meal benefit belongs to.",
        reply_markup=InlineKeyboardMarkup(buttons),
    )


@restricted
@registered
async def matricola(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat.type != ChatType.PRIVATE:
        await update.effective_message.reply_text("Send /matricola to me in a private chat.")
        return
    member = _store(context).get(update.effective_user.id)
    status = await update.effective_message.reply_text("Logging in to see your matricole…")
    try:
        await _fetch(member, _cfg(context), ask=True)
        await status.edit_text("Your account has only one matricola, so there's nothing to choose.")
    except ProfileChoiceNeeded as exc:
        await _offer_profiles(status, context, exc.profiles)
    except WelfareError as exc:
        await status.edit_text(f"Login failed: {exc}")


async def on_profile_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    chosen = query.data.removeprefix("mat:")
    store = _store(context)
    member = store.get(query.from_user.id)
    if member is None or chosen not in context.user_data.get("profile_options", []):
        await query.answer("This choice has expired. Send /matricola again.", show_alert=True)
        return
    await query.answer()
    context.user_data.pop("profile_options", None)
    store.set_profile(member.telegram_id, chosen)
    await query.edit_message_text(f"Saved matricola {chosen} 🔒 Testing your login…")
    try:
        result = await _fetch(member, _cfg(context), profile=chosen)
        await query.edit_message_text(
            f"✅ Using matricola {chosen}. Test token: {result.number}\nSend /token to get your meal token. "
            "Send /matricola to change it."
        )
    except WelfareError as exc:
        log.warning("test login for %s with matricola failed: %s", member.name, exc)
        await query.edit_message_text(
            f"Saved matricola {chosen}, but the test login failed: {exc}\n"
            "If the meal benefit is on your other matricola, send /matricola to switch."
        )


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
    store = Store(cfg.db_path, cfg.master_key)
    app.bot_data["config"] = cfg
    app.bot_data["store"] = store
    app.bot_data["access"] = Access(cfg, store)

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
    app.add_handler(CallbackQueryHandler(on_token_menu, pattern=r"^tm:"))
    app.add_handler(CommandHandler("linkgroup", linkgroup))
    app.add_handler(CommandHandler("matricola", matricola))
    app.add_handler(CallbackQueryHandler(on_profile_chosen, pattern=r"^mat:"))
    app.add_handler(MessageHandler(filters.StatusUpdate.LEFT_CHAT_MEMBER, on_left_message))
    app.add_handler(MessageHandler(filters.StatusUpdate.MIGRATE, on_migrate))
    app.add_handler(ChatMemberHandler(on_chat_member, ChatMemberHandler.CHAT_MEMBER))
    return app


def main() -> None:
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    cfg = load_config()
    app = build_app(cfg)
    access: Access = app.bot_data["access"]
    if not cfg.admin_user_ids:
        log.warning("ADMIN_USER_IDS is empty: nobody can run /linkgroup. Add your user ID (from /whoami) to .env")
    if access.group_id is None and not cfg.allowed_user_ids:
        log.warning("No group linked and ALLOWED_USER_IDS is empty: only admins can use the bot until you /linkgroup")
    app.run_polling(allowed_updates=Update.ALL_TYPES)
