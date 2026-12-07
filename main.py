import asyncio
import logging
import os
import sys
import time
import html
import hashlib
import re
from datetime import datetime
from collections import defaultdict
from typing import Dict, Any, List, Optional, Callable, Awaitable, Tuple

from aiogram import Bot, Dispatcher, Router, F, BaseMiddleware, types
from aiogram.enums import ParseMode, ChatType
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import CommandStart, Command
from aiogram.types import (
    InlineKeyboardMarkup, InlineKeyboardButton, Message,
    CallbackQuery, ChatMemberUpdated, ChatJoinRequest,
    TelegramObject
)
from aiogram.exceptions import TelegramAPIError

import config
from config import (
    API_ID, API_HASH, BOT_TOKEN, SUPER_ADMIN_ID, SUPER_ADMIN_IDS, WELCOME_IMAGE,
    DEFAULT_SCAMMER_DM, UNAUTHORIZED_DM, PREMIUM_EMOJIS, get_p_emoji,
    get_btn_emoji, get_btn_emoji_id, logger
)
import database as db

try:
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    from telethon.errors import (
        AuthKeyDuplicatedError,
        AuthKeyUnregisteredError,
        SessionRevokedError,
        UserDeactivatedBanError,
        FloodWaitError,
        UserAlreadyParticipantError,
        InviteHashExpiredError,
        InviteHashInvalidError,
        ChatAdminRequiredError,
        HideRequesterMissingError,
        SessionPasswordNeededError,
        PhoneCodeInvalidError,
        PhoneCodeExpiredError,
        PasswordHashInvalidError,
        RPCError,
    )
    from telethon.tl.functions.messages import (
        GetChatInviteImportersRequest,
        HideAllChatJoinRequestsRequest,
        HideChatJoinRequestRequest,
        ImportChatInviteRequest,
        GetFullChatRequest,
    )
    from telethon.tl.functions.channels import GetFullChannelRequest, JoinChannelRequest, EditBannedRequest
    from telethon.tl.functions.phone import GetGroupParticipantsRequest
    from telethon.tl.types import (
        InputUser,
        InputUserEmpty,
        UpdateGroupCallParticipants,
        UpdateGroupCall,
        GroupCallDiscarded,
        ChatBannedRights,
        PeerUser,
        PeerChannel,
        PeerChat,
    )
    from telethon import events
    HAS_TELETHON = True
except ImportError:
    HAS_TELETHON = False

def strip_html_tags(text: str) -> str:
    return re.sub(r'<[^>]*>', '', text)

async def safe_send_message(bot: Bot, chat_id: int, text: str, reply_markup=None, parse_mode="HTML"):
    try:
        return await bot.send_message(chat_id, text, reply_markup=reply_markup, parse_mode=parse_mode)
    except Exception:
        try:
            return await bot.send_message(chat_id, strip_html_tags(text), reply_markup=reply_markup)
        except Exception:
            return None

# Middleware for tracking user activity without blocking routers
class UserActivityMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any]
    ) -> Any:
        if isinstance(event, Message) and event.from_user:
            try:
                await db.register_user(
                    user_id=event.from_user.id,
                    first_name=event.from_user.first_name or "",
                    username=event.from_user.username or ""
                )
            except Exception as e:
                logger.warning(f"Failed to register user: {e}")
        return await handler(event, data)

# Initialize Routers
guard_router = Router(name="access_guard")
start_router = Router(name="start_handler")
admin_router = Router(name="admin_handler")
admin_cmd_router = Router(name="admin_commands")
emoji_router = Router(name="emoji_handler")
protection_router = Router(name="protection_engine")

HELP_GUIDE_TEXT = (
    "★ <b><u>🛡️ Aᴜᴛᴏ Pʀᴏᴛᴇᴄᴛɪᴏɴ Bᴏᴛ Gᴜɪᴅᴇ</u></b> ★\n\n"
    "★ <b>/start</b> ── <i>Start bot & control panel</i>\n"
    "★ <b>/help</b> ── <i>Show usage guide & commands</i>\n"
    "★ <b>/stats</b> ── <i>MongoDB protection & ban statistics</i>\n"
    "★ <b>/allCommand</b> ── <i>Show full command documentation</i>\n"
    "★ <b>/promote @user</b> ── <i>Promote channel admin</i>\n"
    "★ <b>/admin @user</b> ── <i>Grant admin rights</i>\n"
    "★ <b>/demote @user</b> ── <i>Demote admin rights</i>\n"
    "★ <b>/vcscan</b> ── <i>Scan active Voice Chat (VC) & auto-ban Premium scammers</i>\n\n"
    "★ <b><u>Aᴅᴍɪɴ Cᴏɴᴛʀᴏʟ Cᴏᴍᴍᴀɴᴅs:</u></b>\n"
    "★ <b>/grant &lt;id&gt;</b> | <b>/revoke &lt;id&gt;</b> | <b>/users</b> | <b>/scammers</b>\n\n"
    "★ <b>Note:</b> Give bot <i>Add Admins</i> & <i>Post Messages</i> rights."
)

user_msg_tracker = defaultdict(list)

ABUSE_WORDS = {
    "bitch", "bastard", "fuck", "motherfucker", "asshole", "dick", "pussy", "cunt", "whore", "slut",
    "madarchod", "bhenchod", "bhosdike", "gandu", "gand", "harami", "chutiya", "choot", "laund", "lauda",
    "lavde", "chut", "randi", "bhadwa", "bhadwe", "bhosdi", "gaand", "saala", "saale", "kamina", "kamine"
}

async def is_admin_user(user_id: int) -> bool:
    if user_id in SUPER_ADMIN_IDS:
        return True
    return await db.is_user_authorized(user_id)

def can_manage_chat(user_id: int, chat_doc: Optional[Dict[str, Any]]) -> bool:
    """Owner / Super Admins can manage ALL channels; subadmins can ONLY manage channels they added."""
    if user_id in SUPER_ADMIN_IDS:
        return True
    if not chat_doc:
        return False
    return int(chat_doc.get("added_by", 0) or 0) == int(user_id)

# ==================== BUTTON MAKER & SAFE EDIT HELPER ====================
def make_btn(
    text: str,
    callback_data: Optional[str] = None,
    url: Optional[str] = None,
    style: str = "primary",
    emoji_name: Optional[str] = None
) -> InlineKeyboardButton:
    """Create stylish Telegram Inline Button with native button colors (primary, success, danger) & premium emoji icons."""
    kwargs = {
        "text": text,
        "style": style if style in ["primary", "success", "danger"] else "primary"
    }
    if callback_data:
        kwargs["callback_data"] = callback_data
    if url:
        kwargs["url"] = url

    if emoji_name:
        emoji_id = get_btn_emoji_id(emoji_name)
        if emoji_id:
            kwargs["icon_custom_emoji_id"] = str(emoji_id)
        else:
            char = get_btn_emoji(emoji_name)
            if char:
                kwargs["text"] = f"{char} {text}"

    return InlineKeyboardButton(**kwargs)

def clean_markup_for_fallback(reply_markup: Optional[InlineKeyboardMarkup]) -> Optional[InlineKeyboardMarkup]:
    """Clean custom emoji IDs from markup if Telegram client raises BUTTON_DATA_INVALID."""
    if not reply_markup or not hasattr(reply_markup, "inline_keyboard"):
        return reply_markup
    new_rows = []
    for row in reply_markup.inline_keyboard:
        new_row = []
        for btn in row:
            kwargs = {"text": btn.text}
            if hasattr(btn, "style") and btn.style:
                kwargs["style"] = btn.style
            if btn.callback_data:
                kwargs["callback_data"] = btn.callback_data
            if btn.url:
                kwargs["url"] = btn.url
            new_row.append(InlineKeyboardButton(**kwargs))
        new_rows.append(new_row)
    return InlineKeyboardMarkup(inline_keyboard=new_rows)

async def safe_edit_message(callback: CallbackQuery, text: str, reply_markup: InlineKeyboardMarkup = None):
    try:
        if callback.message.photo or callback.message.caption:
            await callback.message.edit_caption(caption=text, reply_markup=reply_markup, parse_mode="HTML")
        else:
            await callback.message.edit_text(text=text, reply_markup=reply_markup, parse_mode="HTML")
    except Exception as e_edit:
        err_str = str(e_edit).lower()
        if "not modified" in err_str:
            return
        plain = strip_html_tags(text)
        cleaned_markup = clean_markup_for_fallback(reply_markup)
        try:
            if callback.message.photo or callback.message.caption:
                await callback.message.edit_caption(caption=plain, reply_markup=cleaned_markup)
            else:
                await callback.message.edit_text(text=plain, reply_markup=cleaned_markup)
        except Exception:
            try:
                await callback.message.answer(text, reply_markup=cleaned_markup, parse_mode="HTML")
            except Exception:
                try:
                    await callback.message.answer(plain, reply_markup=cleaned_markup)
                except Exception:
                    pass

# ==================== ACCESS GUARD ROUTER ====================
@guard_router.my_chat_member()
async def on_bot_chat_member_update(event: ChatMemberUpdated, bot: Bot):
    new_status = event.new_chat_member.status
    old_status = event.old_chat_member.status
    chat_id = event.chat.id
    chat_title = html.escape(event.chat.title or f"Chat {chat_id}")
    added_by_user = event.from_user

    # Bot PROMOTED or ADDED as Administrator / Member
    if new_status in ["administrator", "member"] and old_status != "administrator":
        if added_by_user and not await is_admin_user(added_by_user.id):
            logger.warning(f"⛔ Unauthorized user {added_by_user.id} added bot to {chat_id}. Leaving chat!")
            try:
                msg_text = f"{get_p_emoji('sweat')} <b>RESTRICTION NOTICE</b> {get_p_emoji('sweat')}\n\n{html.escape(UNAUTHORIZED_DM)}"
                await safe_send_message(bot, added_by_user.id, msg_text, parse_mode="HTML")
            except Exception:
                pass
            try:
                await bot.leave_chat(chat_id)
            except Exception:
                pass
            return

        user_id = added_by_user.id if added_by_user else SUPER_ADMIN_ID
        await db.register_chat(chat_id, event.chat.title or f"Chat {chat_id}", event.chat.type, user_id)
        logger.info(f"✅ Bot registered/updated in chat {chat_id} ({chat_title}) in MongoDB")

        # Auto-sync channel administrators to MongoDB
        try:
            admins = await bot.get_chat_administrators(chat_id)
            await db.save_channel_admins_list(chat_id, event.chat.title or f"Chat {chat_id}", admins)
            logger.info(f"👥 Synced {len(admins)} channel admins into MongoDB for {chat_title}")
        except Exception as e:
            logger.warning(f"Could not fetch channel admins for {chat_id}: {e}")

        # Auto-join & auto-promote userbot session in background so Live VC Auto-Detector works 24/7 without manual clicks
        asyncio.create_task(
            scan_chat_vc_and_ban_premium(
                bot=bot,
                chat_id=chat_id,
                chat_title=event.chat.title or f"Chat {chat_id}",
                auto_join_session=True,
            )
        )

        # Instant Admin Alert DM on Promotion
        actor_name = f"@{html.escape(added_by_user.username)}" if (added_by_user and added_by_user.username) else (html.escape(added_by_user.first_name) if added_by_user else "Admin")
        alert_text = (
            f"🟢 <b>BOT PROMOTED AS ADMIN!</b>\n\n"
            f"• <b>Target Chat:</b> <b>{chat_title}</b> (<code>{chat_id}</code>)\n"
            f"• <b>Action By:</b> {actor_name}\n"
            f"• <b>Status:</b> Protection Active & Shield Online! {get_p_emoji('shield')}"
        )
        for super_id in SUPER_ADMIN_IDS:
            await safe_send_message(bot, super_id, alert_text, parse_mode="HTML")

    # Bot DEMOTED or REMOVED
    elif new_status in ["left", "kicked", "restricted"] and old_status in ["administrator", "member"]:
        await db.remove_chat(chat_id)
        actor_name = f"@{html.escape(added_by_user.username)}" if (added_by_user and added_by_user.username) else (html.escape(added_by_user.first_name) if added_by_user else "User")
        alert_text = (
            f"🔴 <b>BOT REMOVED / DEMOTED!</b>\n\n"
            f"• <b>Target Chat:</b> <b>{chat_title}</b> (<code>{chat_id}</code>)\n"
            f"• <b>Action By:</b> {actor_name}\n"
            f"• <b>Status:</b> Chat removed from MongoDB protection list."
        )
        for super_id in SUPER_ADMIN_IDS:
            await safe_send_message(bot, super_id, alert_text, parse_mode="HTML")

# ==================== START HANDLER ROUTER ====================
async def get_main_keyboard(bot_username: str, is_admin: bool = False) -> InlineKeyboardMarkup:
    channel_url = f"https://t.me/{bot_username}?startchannel=true&admin=post_messages+edit_messages+delete_messages+restrict_members+invite_users+pin_messages+manage_chat+promote_members"
    group_url = f"https://t.me/{bot_username}?startgroup=true&admin=delete_messages+restrict_members+invite_users+pin_messages+manage_chat+promote_members"

    buttons = [
        [
            make_btn("Add to Channel", url=channel_url, style="primary", emoji_name="fire"),
            make_btn("Add to Group", url=group_url, style="primary", emoji_name="zap")
        ],
        [
            make_btn("Connect Chats / Channels", callback_data="cmd_connect_chats", style="primary", emoji_name="phone"),
            make_btn("Live Shield Stats", callback_data="cmd_live_stats", style="primary", emoji_name="chart_up")
        ]
    ]
    if is_admin:
        buttons.append([
            make_btn("Add Account", callback_data="cmd_userbot_login", style="success", emoji_name="phone"),
            make_btn("Admin Control Panel", callback_data="cmd_admin_panel", style="danger", emoji_name="crown")
        ])

    buttons.append([make_btn("System Status: ACTIVE", callback_data="cmd_system_status", style="success", emoji_name="diamond")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

@start_router.message(CommandStart())
async def command_start_handler(message: Message, bot: Bot):
    user = message.from_user
    if not user:
        return

    if not await is_admin_user(user.id):
        dm_text = f"{get_p_emoji('sweat')} <b>RESTRICTION NOTICE</b> {get_p_emoji('sweat')}\n\n{html.escape(UNAUTHORIZED_DM)}"
        try:
            await message.answer(dm_text, parse_mode="HTML")
        except Exception:
            await message.answer(strip_html_tags(dm_text))
        return

    bot_user = await bot.get_me()
    keyboard = await get_main_keyboard(bot_user.username, is_admin=(user.id in SUPER_ADMIN_IDS))

    user_name = html.escape(user.first_name or "Admin")

    caption_text = (
        f"{get_p_emoji('shield')} <b>AUTO PROTECTION & ANTI-SCAMMER BOT</b> {get_p_emoji('shield')}\n\n"
        f"Welcome Admin, <b>{user_name}</b>!\n\n"
        f"• {get_p_emoji('check_box')} <b>Instant Premium Scam Ban</b>: Auto-detects & bans Premium account scammers.\n"
        f"• {get_p_emoji('studio_mic')} <b>Live VC Detector & Ban</b>: Auto-detects Voice Chat (VC) & instantly bans Premium scammers joining VC.\n"
        f"• {get_p_emoji('speech')} <b>DM Warning System</b>: Dispatches instant warning DMs to caught scammers.\n"
        f"• {get_p_emoji('sparkles')} <b>Normal Accounts Safe</b>: Only Premium accounts are targeted by anti-scam ban rules.\n"
        f"• {get_p_emoji('snowflake')} <b>Channel Report Shield</b>: Protects channels against malicious report flooding.\n"
        f"• {get_p_emoji('ninja')} <b>Unauthorized Access Guard</b>: Rejects non-authorized user access instantly.\n\n"
        f"<i>Select an option below to manage your channels or groups:</i>"
    )
    try:
        await message.answer_photo(photo=WELCOME_IMAGE, caption=caption_text, reply_markup=keyboard, parse_mode="HTML")
    except Exception as e_photo:
        logger.warning(f"Failed to send welcome photo: {e_photo}, trying text fallback...")
        try:
            await message.answer(caption_text, reply_markup=keyboard, parse_mode="HTML")
        except Exception as e_text:
            logger.error(f"Failed HTML caption answer: {e_text}, falling back to plain text")
            await message.answer(strip_html_tags(caption_text), reply_markup=keyboard)

@start_router.message(Command("help"))
async def command_help_handler(message: Message):
    if not await is_admin_user(message.from_user.id):
        await message.answer(f"{get_p_emoji('sweat')} <b>RESTRICTION NOTICE:</b> {UNAUTHORIZED_DM}", parse_mode="HTML")
        return
    await message.answer(HELP_GUIDE_TEXT, parse_mode="HTML")

@start_router.message(Command("allCommand"))
async def command_all_commands_handler(message: Message):
    if not await is_admin_user(message.from_user.id):
        await message.answer(f"{get_p_emoji('sweat')} <b>RESTRICTION NOTICE:</b> {UNAUTHORIZED_DM}", parse_mode="HTML")
        return
    full_details = (
        f"{HELP_GUIDE_TEXT}\n\n"
        f"★ <b><u>Dᴇᴛᴀɪʟᴇᴅ Cᴏᴍᴍᴀɴᴅ Dᴏᴄᴜᴍᴇɴᴛᴀᴛɪᴏɴ:</u></b>\n"
        f"★ <code>/promote @user</code> ── Promotes user with Posting & Invite permissions.\n"
        f"★ <code>/admin @user</code> ── Grants admin rights with Invite Link.\n"
        f"★ <code>/demote @user</code> ── Strips all admin permissions.\n"
        f"★ <code>/grant &lt;id&gt;</code> ── Grant bot access in MongoDB (Super Admin).\n"
        f"★ <code>/revoke &lt;id&gt;</code> ── Revoke bot access in MongoDB (Super Admin).\n"
        f"★ <code>/scammers</code> ── View recent banned scammer logs in MongoDB.\n"
        f"★ <code>/vcscan</code> ── Scan active Voice Chat (VC) & ban non-admin Premium accounts."
    )
    await message.answer(full_details, parse_mode="HTML")

@start_router.message(Command("stats"))
async def command_stats_handler(message: Message):
    if not await is_admin_user(message.from_user.id):
        await message.answer(f"{get_p_emoji('sweat')} <b>RESTRICTION NOTICE:</b> {UNAUTHORIZED_DM}", parse_mode="HTML")
        return
    stats = await db.get_stats()
    text = (
        f"{get_p_emoji('chart_up')} <b>BOT STATISTICS & PROTECTION STATUS</b> {get_p_emoji('chart_up')}\n\n"
        f"• {get_p_emoji('ninja')} <b>Total Premium Scammers Banned:</b> {stats['total_bans']}\n"
        f"• {get_p_emoji('phone')} <b>Protected Channels & Groups:</b> {stats['total_chats']}\n"
        f"• {get_p_emoji('crown')} <b>Authorized Admins:</b> {stats['total_users']}\n"
        f"• {get_p_emoji('zap')} <b>Saved Channel Admins:</b> {stats.get('total_channel_admins', 0)}\n\n"
        f"{get_p_emoji('check_box')} <i>All protection modules active!</i>"
    )
    await message.answer(text, parse_mode="HTML")

@start_router.callback_query(F.data == "cmd_connect_chats")
async def callback_connect_chats(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_admin_user(user_id):
        await callback.answer("⛔ Access Denied!", show_alert=True)
        return

    is_owner = user_id in SUPER_ADMIN_IDS
    chats = await db.get_connected_chats(owner_id=None if is_owner else user_id)
    if not chats:
        text = (
            f"{get_p_emoji('question')} <b>No Channels or Groups Connected Yet!</b>\n\n"
            f"Use <b>Add to Channel</b> or <b>Add to Group</b> buttons to connect your channel first."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[[make_btn("Back", callback_data="cmd_back_main", style="danger", emoji_name="arrow_right")]])
        await safe_edit_message(callback, text, reply_markup=kb)
        await callback.answer()
        return

    header = "ALL CONNECTED CHATS (OWNER VIEW)" if is_owner else "YOUR CONNECTED CHATS"
    text = f"{get_p_emoji('phone')} <b>{header} ({len(chats)})</b>\n<i>Channel open karke settings aur ⚡ Bulk Approve use karein:</i>\n\n"
    buttons = []
    for chat in chats:
        c_title = html.escape(chat.get("chat_title") or f"Chat {chat['chat_id']}")
        auto_acc = f"{get_p_emoji('check_box')} ON" if chat.get("auto_accept") else f"{get_p_emoji('sweat')} OFF"
        scam_ban = f"{get_p_emoji('shield')} ON" if chat.get("anti_scam_premium_ban") else f"{get_p_emoji('sweat')} OFF"
        vc_ban = f"{get_p_emoji('studio_mic')} ON" if chat.get("vc_premium_ban", 1) else f"{get_p_emoji('sweat')} OFF"
        owner_tag = f" | Owner: <code>{chat.get('added_by', 'N/A')}</code>" if is_owner else ""
        text += f"• {get_p_emoji('phone')} <b>{c_title}</b> (ID: <code>{chat['chat_id']}</code>{owner_tag})\n  Auto-Accept: {auto_acc} | Scam Ban: {scam_ban} | VC Detector: {vc_ban}\n\n"
        buttons.append([make_btn(f"Manage: {c_title[:20]}", callback_data=f"chat_settings_{chat['chat_id']}", style="primary", emoji_name="gear")])

    buttons.append([make_btn("Back to Menu", callback_data="cmd_back_main", style="danger", emoji_name="arrow_right")])
    kb = InlineKeyboardMarkup(inline_keyboard=buttons)
    await safe_edit_message(callback, text, reply_markup=kb)
    await callback.answer()

@start_router.callback_query(F.data.startswith("chat_settings_"))
async def callback_chat_settings_detail(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_admin_user(user_id):
        await callback.answer("⛔ Access Denied!", show_alert=True)
        return

    chat_id = int(callback.data.split("_")[2])
    settings = await db.get_chat_settings(chat_id)
    if not settings:
        await callback.answer("Chat not found!", show_alert=True)
        return

    if not can_manage_chat(user_id, settings):
        await callback.answer("⛔ Access Denied! Ye channel aapke account se connected nahi hai.", show_alert=True)
        return

    c_title = html.escape(settings.get("chat_title", f"Chat {chat_id}"))
    aa_status = f"{get_p_emoji('check_box')} ON" if settings.get("auto_accept") else f"{get_p_emoji('sweat')} OFF"
    pb_status = f"{get_p_emoji('shield')} ON" if settings.get("anti_scam_premium_ban") else f"{get_p_emoji('sweat')} OFF"
    vc_status = f"{get_p_emoji('studio_mic')} ON" if settings.get("vc_premium_ban", 1) else f"{get_p_emoji('sweat')} OFF"
    rs_status = f"{get_p_emoji('snowflake')} ON" if settings.get("report_shield") else f"{get_p_emoji('sweat')} OFF"

    btn_aa = "ON" if settings.get("auto_accept") else "OFF"
    btn_pb = "ON" if settings.get("anti_scam_premium_ban") else "OFF"
    btn_vc = "ON" if settings.get("vc_premium_ban", 1) else "OFF"
    btn_rs = "ON" if settings.get("report_shield") else "OFF"

    text = (
        f"{get_p_emoji('gear')} <b>Chat Protection Settings</b>\n"
        f"<b>Target Channel:</b> {get_p_emoji('phone')} <b>{c_title}</b> (<code>{chat_id}</code>)\n\n"
        f"• <b>Auto-Accept Join Requests:</b> {aa_status}\n"
        f"• <b>Premium Scammer Auto-Ban:</b> {pb_status}\n"
        f"• <b>VC Detector & Premium Auto-Ban:</b> {vc_status}\n"
        f"• <b>Channel Mass Report Shield:</b> {rs_status}\n"
    )

    settings_rows = [
        [make_btn(f"Auto-Accept Join Requests ({btn_aa})", callback_data=f"toggle_setting_{chat_id}_auto_accept", style="success" if btn_aa == "ON" else "danger", emoji_name="check_box" if btn_aa == "ON" else "sweat")],
        [make_btn(f"Premium Scammer Auto-Ban ({btn_pb})", callback_data=f"toggle_setting_{chat_id}_anti_scam_premium_ban", style="success" if btn_pb == "ON" else "danger", emoji_name="shield" if btn_pb == "ON" else "sweat")],
        [make_btn(f"Auto VC Detector & Premium Ban ({btn_vc})", callback_data=f"toggle_setting_{chat_id}_vc_premium_ban", style="success" if btn_vc == "ON" else "danger", emoji_name="studio_mic" if btn_vc == "ON" else "sweat")],
        [make_btn(f"Channel Mass Report Shield ({btn_rs})", callback_data=f"toggle_setting_{chat_id}_report_shield", style="success" if btn_rs == "ON" else "danger", emoji_name="snowflake" if btn_rs == "ON" else "sweat")],
        [make_btn("Bulk Approve Join Requests", callback_data=f"bulk_approve_{chat_id}", style="success", emoji_name="zap")],
    ]
    if user_id in SUPER_ADMIN_IDS:
        settings_rows.append([make_btn("Add Account (For Bulk Approve)", callback_data="cmd_userbot_login", style="primary", emoji_name="phone")])
    settings_rows.extend([
        [make_btn("Scan & Ban Old Premium Scammers", callback_data=f"scan_old_scammers_{chat_id}", style="danger", emoji_name="ninja")],
        [make_btn("Back to Connected Chats", callback_data="cmd_connect_chats", style="danger", emoji_name="arrow_right")]
    ])
    kb = InlineKeyboardMarkup(inline_keyboard=settings_rows)
    await safe_edit_message(callback, text, reply_markup=kb)
    await callback.answer()

@start_router.callback_query(F.data.startswith("toggle_setting_"))
async def callback_toggle_setting(callback: CallbackQuery):
    user_id = callback.from_user.id
    if not await is_admin_user(user_id):
        await callback.answer("⛔ Access Denied!", show_alert=True)
        return

    parts = callback.data.split("_")
    chat_id = int(parts[2])
    setting_name = "_".join(parts[3:])

    settings = await db.get_chat_settings(chat_id)
    if not settings or not can_manage_chat(user_id, settings):
        await callback.answer("⛔ Access Denied! Ye channel aapka nahi hai.", show_alert=True)
        return

    current_val = settings.get(setting_name, 1 if setting_name == "vc_premium_ban" else 0)
    new_val = 0 if current_val == 1 else 1
    await db.update_chat_setting(chat_id, setting_name, new_val)
    await callback.answer(f"Setting '{setting_name}' updated!", show_alert=False)
    await callback_chat_settings_detail(callback)

# ==================== HIGH-SPEED BULK JOIN REQUEST APPROVER ENGINE ====================
ACTIVE_BULK_RUNS: Dict[int, bool] = {}
BulkProgressCallback = Callable[[str], Awaitable[None]]


def _build_progress_bar(done: int, total: int, length: int = 12) -> str:
    if total <= 0:
        return "░" * length
    ratio = min(max(done / total, 0.0), 1.0)
    filled = int(round(ratio * length))
    return "█" * filled + "░" * (length - filled)


def _extract_invite_hash(invite_link: str) -> str:
    if not invite_link:
        return ""
    m = re.search(r"(?:t\.me/\+|joinchat/)([A-Za-z0-9_-]+)", invite_link)
    return m.group(1) if m else ""


def _is_fatal_session_error(exc: Exception) -> bool:
    if HAS_TELETHON and isinstance(exc, (AuthKeyDuplicatedError, AuthKeyUnregisteredError, SessionRevokedError, UserDeactivatedBanError)):
        return True
    msg = str(exc).upper()
    return any(k in msg for k in ("AUTH_KEY_DUPLICATED", "AUTH_KEY_UNREGISTERED", "SESSION_REVOKED", "USER_DEACTIVATED"))


SESSION_EXPIRED_HTML = (
    "<b>SESSION EXPIRED — LOGIN AGAIN REQUIRED</b>\n\n"
    "• <b>Reason:</b> Duplicate IP / Session Revoked\n"
    "• <b>Bot Status:</b> Bot is still ONLINE &amp; running\n\n"
    "Please send <code>/login</code> or tap <b>Login Session Again</b> to login a fresh session."
)


class UserbotSessionPool:
    """Manages a persistent, crash-proof Telethon client loaded from auto2_db (with fallback)."""

    def __init__(self):
        self.client: Optional["TelegramClient"] = None
        self.current_session_str: str = ""
        self.dead_session_str: str = ""
        self.notified_dead_session_str: str = ""
        self._lock = asyncio.Lock()

    def reset_dead_state(self):
        self.dead_session_str = ""
        self.notified_dead_session_str = ""

    async def notify_session_expired(self, bot: Optional[Bot], session_str: str, reason: str = "Session expired / Duplicate IP"):
        """Send a single plain-text (no animated emojis) DM alert ONCE ever per dead session (persisted in MongoDB)."""
        if not bot or not session_str:
            return
        if self.notified_dead_session_str == session_str:
            return
        sess_hash = hashlib.sha256(session_str.encode("utf-8")).hexdigest()
        if await db.has_notified_dead_session(sess_hash):
            self.notified_dead_session_str = session_str
            return

        self.notified_dead_session_str = session_str
        await db.mark_dead_session_notified(sess_hash)

        recipients = set(SUPER_ADMIN_IDS)
        try:
            auth_users = await db.get_all_authorized_users()
            for u in auth_users:
                uid = u.get("user_id")
                if uid:
                    recipients.add(int(uid))
        except Exception:
            pass

        alert_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Login Session Again", callback_data="cmd_userbot_login")]
        ])
        alert_text = (
            "<b>SESSION IS EXPIRED — YOU NEED TO LOGIN AGAIN</b>\n\n"
            f"• <b>Reason:</b> <code>{html.escape(reason)}</code>\n"
            "• <b>Bot Status:</b> Bot is still ONLINE &amp; running.\n\n"
            "Please send <code>/login</code> or tap the button below to login a fresh session."
        )
        for uid in recipients:
            try:
                await safe_send_message(bot, uid, alert_text, reply_markup=alert_kb, parse_mode="HTML")
            except Exception:
                pass

    async def mark_session_dead(self, bot: Optional[Bot], exc: Exception):
        """Safely disconnect a dead/duplicated session without crashing the bot and alert admins once."""
        async with self._lock:
            dead_str = self.current_session_str
            if self.client is not None:
                try:
                    await self.client.disconnect()
                except Exception:
                    pass
                self.client = None
            if dead_str:
                self.dead_session_str = dead_str
            self.current_session_str = ""
        await self.notify_session_expired(bot, dead_str or "expired", reason=type(exc).__name__)

    async def get_client(self, bot: Optional[Bot] = None) -> Tuple[Optional["TelegramClient"], Optional[str]]:
        if not HAS_TELETHON:
            return None, (
                "❌ <b>Telethon library installed nahi hai!</b>\n"
                "Please install <code>telethon</code> (<code>pip install telethon</code>)."
            )

        notify_args = None
        async with self._lock:
            session_str = await db.fetch_userbot_session_from_source_db()
            if not session_str:
                return None, (
                    "❌ <b>Active Telegram Session Nahi Mila!</b>\n\n"
                    "Koi logged-in userbot session nahi mila.\n"
                    "👉 Bot me <code>/login</code> bhejein ya <b>Admin Panel → Login Userbot Session</b> se login karein."
                )

            # If a brand-new session was saved in DB, clear the previous dead marker automatically
            if self.dead_session_str and session_str != self.dead_session_str:
                self.dead_session_str = ""
                self.notified_dead_session_str = ""

            # Do NOT keep hitting Telegram with an already-dead/duplicate-IP session
            if self.dead_session_str and session_str == self.dead_session_str:
                return None, SESSION_EXPIRED_HTML

            if self.client is not None and self.current_session_str == session_str:
                try:
                    if not self.client.is_connected():
                        await self.client.connect()
                    if await self.client.is_user_authorized():
                        return self.client, None
                    # Existing session became unauthorized
                    try:
                        await self.client.disconnect()
                    except Exception:
                        pass
                    self.client = None
                    self.current_session_str = ""
                    self.dead_session_str = session_str
                    notify_args = (session_str, "Session unauthorized / logged out")
                except Exception as e:
                    if _is_fatal_session_error(e):
                        logger.error(f"❌ Fatal session error on existing client ({type(e).__name__}) — keeping bot alive & alerting admins.")
                        try:
                            await self.client.disconnect()
                        except Exception:
                            pass
                        self.client = None
                        self.current_session_str = ""
                        self.dead_session_str = session_str
                        notify_args = (session_str, f"{type(e).__name__} (Duplicate IP / Revoked)")
                    else:
                        logger.warning(f"Existing userbot client check failed, reconnecting: {e}")

            if notify_args is None:
                if self.client is not None:
                    try:
                        await self.client.disconnect()
                    except Exception:
                        pass
                    self.client = None
                    self.current_session_str = ""

                temp_client = None
                try:
                    temp_client = TelegramClient(
                        StringSession(session_str),
                        API_ID,
                        API_HASH,
                        request_retries=2,
                        connection_retries=2,
                        retry_delay=1,
                        auto_reconnect=False,
                    )
                    await temp_client.connect()
                    if not await temp_client.is_user_authorized():
                        try:
                            await temp_client.disconnect()
                        except Exception:
                            pass
                        self.dead_session_str = session_str
                        notify_args = (session_str, "Session expired / unauthorized")
                    else:
                        self.client = temp_client
                        self.current_session_str = session_str
                        return self.client, None
                except Exception as e:
                    if temp_client is not None:
                        try:
                            await temp_client.disconnect()
                        except Exception:
                            pass
                    if _is_fatal_session_error(e):
                        logger.error(f"❌ Fatal Telethon session error ({type(e).__name__}): {e} — bot remains ONLINE.")
                        self.dead_session_str = session_str
                        notify_args = (session_str, f"{type(e).__name__} (Duplicate IP / Revoked)")
                    else:
                        logger.error(f"Failed to initialize Telethon userbot client: {e}")
                        return None, f"❌ <b>Session Connect Error:</b> <code>{html.escape(str(e))}</code>"

        if notify_args is not None:
            await self.notify_session_expired(bot, notify_args[0], reason=notify_args[1])
            return None, SESSION_EXPIRED_HTML

        return None, SESSION_EXPIRED_HTML

    async def close(self):
        async with self._lock:
            if self.client is not None:
                try:
                    await self.client.disconnect()
                except Exception:
                    pass
                self.client = None
                self.current_session_str = ""


session_pool = UserbotSessionPool()


async def check_bot_admin_rights(bot: Bot, chat_id: int, chat_title: str) -> Tuple[bool, Optional[str], Dict[str, bool]]:
    safe_title = html.escape(chat_title or f"Chat {chat_id}")
    rights = {
        "is_admin": False,
        "can_promote_members": False,
        "can_invite_users": False,
        "can_manage_chat": False,
        "can_post_messages": False,
        "can_edit_messages": False,
        "can_delete_messages": False,
        "can_restrict_members": False,
        "can_pin_messages": False,
        "can_manage_video_chats": False,
    }

    try:
        bot_me = await bot.get_me()
        member = await bot.get_chat_member(chat_id=chat_id, user_id=bot_me.id)
    except TelegramAPIError as e:
        err = (
            f"🚫 <b>BOT ADMIN ACCESS ERROR!</b>\n\n"
            f"• <b>Channel:</b> <b>{safe_title}</b> (<code>{chat_id}</code>)\n"
            f"• <b>Issue:</b> Bot is channel ko access nahi kar pa raha ya bot ko channel se remove kar diya gaya hai.\n"
            f"• <b>Telegram Error:</b> <code>{html.escape(str(e))}</code>\n\n"
            f"👉 <i>Bot ko channel me Admin banayein aur <b>Add New Admins</b> + <b>Invite Users via Link</b> rights dein.</i>"
        )
        return False, err, rights
    except Exception as e:
        return False, f"❌ <b>Error checking bot rights:</b> <code>{html.escape(str(e))}</code>", rights

    status = getattr(member, "status", "")
    if status == "creator":
        rights = {k: True for k in rights}
        return True, None, rights

    if status != "administrator":
        err = (
            f"🚫 <b>BOT ADMIN NAHI HAI!</b>\n\n"
            f"• <b>Channel:</b> <b>{safe_title}</b> (<code>{chat_id}</code>)\n"
            f"• <b>Current Bot Status:</b> <code>{html.escape(str(status))}</code>\n\n"
            f"Bulk approval ke liye bot ko channel me <b>Admin</b> banana zaroori hai in rights ke saath:\n"
            f"• ❌ <b>Add New Admins</b> (<code>can_promote_members</code>)\n"
            f"• ❌ <b>Invite Users via Link</b> (<code>can_invite_users</code>)\n\n"
            f"👉 <i>Rights dene ke baad dobara <b>Bulk Approve</b> button tap karein.</i>"
        )
        return False, err, rights

    rights["is_admin"] = True
    rights["can_promote_members"] = bool(getattr(member, "can_promote_members", False))
    rights["can_invite_users"] = bool(getattr(member, "can_invite_users", False))
    rights["can_manage_chat"] = bool(getattr(member, "can_manage_chat", False))
    rights["can_post_messages"] = bool(getattr(member, "can_post_messages", False))
    rights["can_edit_messages"] = bool(getattr(member, "can_edit_messages", False))
    rights["can_delete_messages"] = bool(getattr(member, "can_delete_messages", False))
    rights["can_restrict_members"] = bool(getattr(member, "can_restrict_members", False))
    rights["can_pin_messages"] = bool(getattr(member, "can_pin_messages", False))
    rights["can_manage_video_chats"] = bool(getattr(member, "can_manage_video_chats", False))

    if not rights["can_promote_members"] or not rights["can_invite_users"]:
        p_status = "✅ Enabled" if rights["can_promote_members"] else "❌ <b>MISSING</b>"
        i_status = "✅ Enabled" if rights["can_invite_users"] else "❌ <b>MISSING</b>"
        err = (
            f"⚠️ <b>INSUFFICIENT BOT ADMIN RIGHTS!</b>\n\n"
            f"• <b>Channel:</b> <b>{safe_title}</b> (<code>{chat_id}</code>)\n\n"
            f"Session account ko auto-promote aur bulk request approve karne ke liye bot ke paas ye dono rights hone zaroori hain:\n"
            f"• <b>Add New Admins:</b> {p_status}\n"
            f"• <b>Invite Users via Link:</b> {i_status}\n\n"
            f"👉 <i>Channel Admin settings me jakar bot ko missing rights on kar dein, phir dobara tap karein.</i>"
        )
        return False, err, rights

    return True, None, rights


async def _ensure_session_joined_and_promoted(
    bot: Bot,
    client: "TelegramClient",
    chat_id: int,
    chat_title: str,
    bot_rights: Dict[str, bool],
    on_progress: Optional[BulkProgressCallback] = None,
) -> Tuple[bool, Optional[str], Optional[Any], str]:
    safe_title = html.escape(chat_title or f"Chat {chat_id}")
    me = await client.get_me()
    session_uid = me.id
    session_label = f"@{me.username}" if me.username else f"{me.first_name or 'Session'} (<code>{session_uid}</code>)"

    need_join = True
    already_admin_with_invite = False
    is_banned = False
    try:
        sm = await bot.get_chat_member(chat_id=chat_id, user_id=session_uid)
        if sm.status == "creator":
            need_join = False
            already_admin_with_invite = True
        elif sm.status == "administrator":
            need_join = False
            if bool(getattr(sm, "can_invite_users", False)):
                already_admin_with_invite = True
        elif sm.status in ("member", "restricted"):
            need_join = False
        elif sm.status == "kicked":
            is_banned = True
            need_join = True
        else:
            need_join = True
    except TelegramAPIError:
        need_join = True

    if is_banned:
        try:
            await bot.unban_chat_member(chat_id=chat_id, user_id=session_uid, only_if_banned=True)
        except Exception as e:
            logger.warning(f"Could not unban session {session_uid} in {chat_id}: {e}")

    chat_obj = None
    is_channel = True
    try:
        chat_obj = await bot.get_chat(chat_id)
        is_channel = (getattr(chat_obj, "type", "channel") == "channel")
    except Exception:
        pass

    joined_entity = None
    created_invite_link = None
    if need_join:
        if on_progress:
            await on_progress(
                f"⚡ <b>BULK APPROVAL — STEP 2/4</b>\n\n"
                f"• <b>Channel:</b> <b>{safe_title}</b>\n"
                f"• <b>Session:</b> {session_label}\n"
                f"• <b>Status:</b> 🔗 Session account ko channel me auto-join karwaya ja raha hai..."
            )

        # Method A: If public channel/group with username, try direct JoinChannelRequest first
        joined_ok = False
        if chat_obj and getattr(chat_obj, "username", None):
            try:
                updates = await client(JoinChannelRequest(chat_obj.username))
                if getattr(updates, "chats", None):
                    joined_entity = updates.chats[0]
                joined_ok = True
                await asyncio.sleep(1.2)
            except UserAlreadyParticipantError:
                joined_ok = True
            except Exception as e_pub:
                logger.debug(f"Public username join fallback to invite link for {chat_id}: {e_pub}")

        # Method B: Direct 1-use invite link via Bot API (keep link alive until promotion completes!)
        if not joined_ok:
            try:
                invite_obj = await bot.create_chat_invite_link(
                    chat_id=chat_id,
                    creates_join_request=False,
                    member_limit=1,
                )
                created_invite_link = invite_obj.invite_link
            except TelegramAPIError as e:
                err = (
                    f"🚫 <b>INVITE LINK CREATE NAHI HO PAYA!</b>\n\n"
                    f"• <b>Channel:</b> <b>{safe_title}</b> (<code>{chat_id}</code>)\n"
                    f"• <b>Session:</b> {session_label}\n"
                    f"• <b>Error:</b> <code>{html.escape(str(e))}</code>\n\n"
                    f"👉 <i>Check karein ki bot ke paas <b>Invite Users via Link</b> right hai.</i>"
                )
                return False, err, None, session_label

            invite_hash = _extract_invite_hash(created_invite_link)
            if not invite_hash:
                invite_hash = created_invite_link.split("+")[-1].split("/")[-1].strip()

            try:
                updates = await client(ImportChatInviteRequest(invite_hash))
                if getattr(updates, "chats", None):
                    joined_entity = updates.chats[0]
                await asyncio.sleep(1.5)
            except UserAlreadyParticipantError:
                pass
            except FloodWaitError as fw:
                return False, (
                    f"⏳ <b>Telegram FloodWait!</b>\n\n"
                    f"Session account par channel join karne ke liye <b>{fw.seconds}s</b> ka FloodWait laga hai.\n"
                    f"Kripya {fw.seconds} seconds baad dobara try karein."
                ), None, session_label
            except (InviteHashExpiredError, InviteHashInvalidError) as e:
                return False, f"❌ Invite link expire/invalid ho gaya: <code>{html.escape(str(e))}</code>", None, session_label
            except Exception as e:
                # If channel has join requests forced, approve the session's own join request via Bot API!
                if "INVITE_REQUEST_SENT" in str(e).upper() or "REQUEST" in str(e).upper():
                    try:
                        await bot.approve_chat_join_request(chat_id=chat_id, user_id=session_uid)
                        await asyncio.sleep(1.2)
                    except Exception as e_app:
                        return False, f"❌ Session join request approve nahi ho paya: <code>{html.escape(str(e_app))}</code>", None, session_label
                else:
                    return False, f"❌ Session account channel join nahi kar paya: <code>{html.escape(str(e))}</code>", None, session_label

    if not already_admin_with_invite:
        if on_progress:
            await on_progress(
                f"⚡ <b>BULK APPROVAL — STEP 3/4</b>\n\n"
                f"• <b>Channel:</b> <b>{safe_title}</b>\n"
                f"• <b>Session:</b> {session_label}\n"
                f"• <b>Status:</b> 👑 Session account ko channel me Admin promote kiya ja raha hai..."
            )
        promote_ok = False
        last_err = ""

        # Build safe permission sets that ONLY grant rights the bot itself holds
        full_channel_perms = {"can_invite_users": True}
        if bot_rights.get("can_manage_chat"):
            full_channel_perms["can_manage_chat"] = True
        if bot_rights.get("can_manage_video_chats"):
            full_channel_perms["can_manage_video_chats"] = True
        if is_channel:
            if bot_rights.get("can_post_messages"):
                full_channel_perms["can_post_messages"] = True
            if bot_rights.get("can_edit_messages"):
                full_channel_perms["can_edit_messages"] = True
            if bot_rights.get("can_delete_messages"):
                full_channel_perms["can_delete_messages"] = True
            if bot_rights.get("can_restrict_members"):
                full_channel_perms["can_restrict_members"] = True
        else:
            if bot_rights.get("can_delete_messages"):
                full_channel_perms["can_delete_messages"] = True
            if bot_rights.get("can_pin_messages"):
                full_channel_perms["can_pin_messages"] = True
            if bot_rights.get("can_restrict_members"):
                full_channel_perms["can_restrict_members"] = True

        attempts = [
            full_channel_perms,
            {"can_invite_users": True, "can_manage_chat": True} if bot_rights.get("can_manage_chat") else {"can_invite_users": True},
            {"can_invite_users": True, "can_post_messages": True} if (is_channel and bot_rights.get("can_post_messages")) else {"can_invite_users": True},
            {"can_invite_users": True},
        ]

        # Retry up to 3 rounds if Telegram hasn't finished propagating the userbot's join yet
        for retry_round in range(3):
            need_propagation_wait = False
            for perms in attempts:
                try:
                    await bot.promote_chat_member(
                        chat_id=chat_id,
                        user_id=session_uid,
                        **perms
                    )
                    promote_ok = True
                    break
                except TelegramAPIError as e:
                    last_err = str(e)
                    if "USER_NOT_PARTICIPANT" in last_err.upper():
                        need_propagation_wait = True
                        break
                    await asyncio.sleep(0.35)
                except Exception as e:
                    last_err = str(e)
            if promote_ok:
                break
            if need_propagation_wait:
                await asyncio.sleep(1.5)
            else:
                break

        # Clean up temporary invite link after promotion attempt
        if created_invite_link:
            try:
                await bot.revoke_chat_invite_link(chat_id=chat_id, invite_link=created_invite_link)
            except Exception:
                pass

        if not promote_ok:
            extra_hint = (
                "👉 <i>Verify karein ki bot ke paas <b>Add New Admins</b> aur <b>Invite Users via Link</b> dono rights enabled hain.</i>"
            )
            if "CHAT_ADMIN_REQUIRED" in last_err.upper() or "RIGHT_FORBIDDEN" in last_err.upper():
                extra_hint = (
                    "👉 <i>Agar ye session account pehle se channel me kisi aur admin/owner ne promote kiya tha, to bot uske rights edit nahi kar sakta. "
                    "Channel Admins me jakar is session ko <b>Invite Users</b> right manually ON kar dein ya session ko demote karke dobara tap karein.</i>"
                )
            err = (
                f"🚫 <b>SESSION AUTO-PROMOTE FAILED!</b>\n\n"
                f"• <b>Channel:</b> <b>{safe_title}</b> (<code>{chat_id}</code>)\n"
                f"• <b>Session:</b> {session_label}\n"
                f"• <b>Telegram Error:</b> <code>{html.escape(last_err)}</code>\n\n"
                f"{extra_hint}"
            )
            return False, err, None, session_label

        # Save promoted session in channel_admins DB so protection guard never demotes it
        try:
            await db.save_channel_admin(
                chat_id=chat_id,
                user_id=session_uid,
                username=me.username or "",
                first_name=me.first_name or "UserbotSession",
                status="administrator",
                permissions={"can_invite_users": True, "can_manage_chat": True},
                chat_title=chat_title,
            )
        except Exception:
            pass

        await asyncio.sleep(1.0)

    entity = None
    if joined_entity is not None:
        try:
            entity = await client.get_input_entity(joined_entity)
        except Exception:
            entity = None

    if entity is None:
        try:
            entity = await client.get_input_entity(chat_id)
        except Exception:
            try:
                raw_cid = str(chat_id)
                if raw_cid.startswith("-100"):
                    peer_ch = PeerChannel(int(raw_cid[4:]))
                    entity = await client.get_input_entity(peer_ch)
            except Exception:
                pass

    if entity is None:
        try:
            await client.get_dialogs(limit=100)
            entity = await client.get_input_entity(chat_id)
        except Exception as e:
            err = (
                f"❌ <b>Session Channel Entity Resolve Nahi Kar Paya!</b>\n\n"
                f"• <b>Channel:</b> <b>{safe_title}</b> (<code>{chat_id}</code>)\n"
                f"• <b>Error:</b> <code>{html.escape(str(e))}</code>"
            )
            return False, err, None, session_label

    return True, None, entity, session_label


async def _fetch_pending_count(client: "TelegramClient", entity: Any) -> int:
    res = await client(GetChatInviteImportersRequest(
        peer=entity,
        offset_date=None,
        offset_user=InputUserEmpty(),
        limit=1,
        requested=True,
    ))
    return int(getattr(res, "count", 0) or 0)


async def run_bulk_join_approval(
    bot: Bot,
    chat_id: int,
    chat_title: str,
    on_progress: Optional[BulkProgressCallback] = None,
) -> Dict[str, Any]:
    safe_title = html.escape(chat_title or f"Chat {chat_id}")

    if on_progress:
        await on_progress(
            f"⚡ <b>BULK APPROVAL — STEP 1/4</b>\n\n"
            f"• <b>Channel:</b> <b>{safe_title}</b> (<code>{chat_id}</code>)\n"
            f"• <b>Status:</b> 🔍 Bot ke admin rights check kiye ja rahe hain..."
        )

    rights_ok, rights_err, bot_rights = await check_bot_admin_rights(bot, chat_id, chat_title)
    if not rights_ok:
        return {"ok": False, "error": rights_err}

    client, sess_err = await session_pool.get_client(bot=bot)
    if sess_err or client is None:
        return {"ok": False, "error": sess_err}

    ok, promo_err, entity, session_label = await _ensure_session_joined_and_promoted(
        bot=bot,
        client=client,
        chat_id=chat_id,
        chat_title=chat_title,
        bot_rights=bot_rights,
        on_progress=on_progress,
    )
    if not ok or entity is None:
        return {"ok": False, "error": promo_err}

    if on_progress:
        await on_progress(
            f"⚡ <b>BULK APPROVAL — STEP 4/4</b>\n\n"
            f"• <b>Channel:</b> <b>{safe_title}</b>\n"
            f"• <b>Session:</b> {session_label} (✅ Promoted)\n"
            f"• <b>Status:</b> 📊 Pending join requests fetch kiye ja rahe hain..."
        )

    try:
        total_requests = await _fetch_pending_count(client, entity)
    except ChatAdminRequiredError:
        return {
            "ok": False,
            "error": (
                f"🚫 <b>SESSION ADMIN RIGHT ERROR!</b>\n\n"
                f"• <b>Channel:</b> <b>{safe_title}</b> (<code>{chat_id}</code>)\n"
                f"• <b>Session:</b> {session_label}\n"
                f"• <b>Issue:</b> Session account ko join requests read/approve karne ka permission nahi mila.\n\n"
                f"👉 <i>Check karein ki bot ke paas <b>Add New Admins</b> + <b>Invite Users via Link</b> rights hain.</i>"
            )
        }
    except Exception as e:
        return {
            "ok": False,
            "error": f"❌ <b>Pending Requests Fetch Error:</b> <code>{html.escape(str(e))}</code>"
        }

    if total_requests == 0:
        return {
            "ok": True,
            "error": None,
            "session_label": session_label,
            "total_requests": 0,
            "approved": 0,
            "remaining": 0,
            "failed": 0,
            "elapsed": 0.0,
            "speed": 0.0,
            "mode": "instant",
        }

    start_ts = time.perf_counter()
    last_ui_ts = 0.0

    if on_progress:
        await on_progress(
            f"🚀 <b>HIGH-SPEED BULK APPROVAL STARTED!</b>\n\n"
            f"• <b>Channel:</b> <b>{safe_title}</b>\n"
            f"• <b>Session:</b> {session_label} (✅ Admin)\n"
            f"• <b>Total Pending Requests:</b> <code>{total_requests:,}</code>\n"
            f"• <b>Approved:</b> <code>0</code> / <code>{total_requests:,}</code>\n"
            f"• <b>Speed:</b> <i>Starting Turbo Engine...</i>\n"
            f"• <b>Progress:</b> <code>[{_build_progress_bar(0, total_requests)}] 0%</code>"
        )
        last_ui_ts = time.perf_counter()

    remaining = total_requests
    approved = 0
    failed = 0
    mode = "Turbo Bulk (MTProto)"
    fallback_needed = False
    stagnant_rounds = 0

    while remaining > 0:
        try:
            await client(HideAllChatJoinRequestsRequest(
                peer=entity,
                approved=True,
            ))
        except FloodWaitError as fw:
            wait_s = min(int(fw.seconds) + 1, 60)
            if on_progress:
                elapsed = max(time.perf_counter() - start_ts, 0.01)
                spd = approved / elapsed
                await on_progress(
                    f"⏳ <b>BULK APPROVAL (FLOODWAIT {wait_s}s)</b>\n\n"
                    f"• <b>Channel:</b> <b>{safe_title}</b>\n"
                    f"• <b>Total Requests:</b> <code>{total_requests:,}</code>\n"
                    f"• <b>Approved:</b> <code>{approved:,}</code> | <b>Remaining:</b> <code>{remaining:,}</code>\n"
                    f"• <b>Speed:</b> <code>{spd:.1f} req/sec</code>\n"
                    f"• <b>Status:</b> Waiting {wait_s}s for Telegram rate-limit..."
                )
            await asyncio.sleep(wait_s)
            continue
        except ChatAdminRequiredError:
            return {
                "ok": False,
                "error": (
                    f"🚫 <b>APPROVAL PERMISSION DENIED!</b>\n\n"
                    f"• <b>Channel:</b> <b>{safe_title}</b>\n"
                    f"• <b>Session:</b> {session_label}\n"
                    f"Session ke paas <b>Invite Users</b> right nahi hai ya remove ho gaya."
                )
            }
        except RPCError as e:
            logger.warning(f"HideAllChatJoinRequestsRequest RPCError in {chat_id}: {e}; switching to concurrent fallback")
            fallback_needed = True
            break
        except Exception as e:
            logger.warning(f"HideAllChatJoinRequestsRequest error in {chat_id}: {e}; switching to concurrent fallback")
            fallback_needed = True
            break

        try:
            new_remaining = await _fetch_pending_count(client, entity)
        except Exception:
            new_remaining = 0

        delta = remaining - new_remaining
        if delta > 0:
            approved += delta
            remaining = new_remaining
            stagnant_rounds = 0
        else:
            stagnant_rounds += 1
            if stagnant_rounds >= 2:
                fallback_needed = True
                break
            await asyncio.sleep(0.5)

        now = time.perf_counter()
        if on_progress and remaining > 0 and (now - last_ui_ts >= 1.8):
            elapsed = max(now - start_ts, 0.01)
            spd = approved / elapsed
            pct = int(min((approved / max(total_requests, 1)) * 100, 99))
            await on_progress(
                f"🚀 <b>BULK APPROVAL IN PROGRESS...</b>\n\n"
                f"• <b>Channel:</b> <b>{safe_title}</b>\n"
                f"• <b>Total Requests:</b> <code>{total_requests:,}</code>\n"
                f"• <b>Approved:</b> <code>{approved:,}</code> | <b>Remaining:</b> <code>{remaining:,}</code>\n"
                f"• <b>Live Speed:</b> <code>{spd:.1f} req/sec</code>\n"
                f"• <b>Elapsed:</b> <code>{elapsed:.1f}s</code>\n"
                f"• <b>Progress:</b> <code>[{_build_progress_bar(approved, total_requests)}] {pct}%</code>"
            )
            last_ui_ts = now

    if fallback_needed and remaining > 0:
        mode = "High-Speed Concurrent Pool"
        sem = asyncio.Semaphore(12)
        seen_uids = set()

        async def _approve_one(uid: int, access_hash: int) -> bool:
            async with sem:
                for _ in range(2):
                    try:
                        # Primary: MTProto per-user request approval
                        if access_hash:
                            await client(HideChatJoinRequestRequest(
                                peer=entity,
                                user_id=InputUser(user_id=uid, access_hash=access_hash),
                                approved=True,
                            ))
                            return True
                    except HideRequesterMissingError:
                        return True
                    except FloodWaitError as fw:
                        await asyncio.sleep(min(int(fw.seconds) + 1, 30))
                        continue
                    except Exception:
                        pass

                    # Secondary fallback: Bot API approve_chat_join_request (works for any invite link!)
                    try:
                        await bot.approve_chat_join_request(chat_id=chat_id, user_id=uid)
                        return True
                    except TelegramAPIError as te:
                        err_u = str(te).upper()
                        if "USER_ALREADY_PARTICIPANT" in err_u or "HIDE_REQUESTER_MISSING" in err_u:
                            return True
                        if "RETRY_AFTER" in err_u or "FLOOD" in err_u:
                            await asyncio.sleep(2.0)
                            continue
                        return False
                    except Exception:
                        return False
                return False

        while True:
            try:
                batch = await client(GetChatInviteImportersRequest(
                    peer=entity,
                    offset_date=None,
                    offset_user=InputUserEmpty(),
                    limit=100,
                    requested=True,
                ))
            except FloodWaitError as fw:
                await asyncio.sleep(min(int(fw.seconds) + 1, 30))
                continue
            except Exception as e:
                logger.error(f"Batch fetch error in fallback mode for {chat_id}: {e}")
                break

            importers = getattr(batch, "importers", []) or []
            if not importers:
                remaining = 0
                break

            users_map = {u.id: u for u in (getattr(batch, "users", []) or [])}
            tasks = []
            for imp in importers:
                uid = imp.user_id
                if uid in seen_uids:
                    continue
                seen_uids.add(uid)
                u_obj = users_map.get(uid)
                ah = getattr(u_obj, "access_hash", 0) or 0
                tasks.append(_approve_one(uid, ah))

            if not tasks:
                break

            results = await asyncio.gather(*tasks, return_exceptions=True)
            batch_ok = sum(1 for r in results if r is True)
            batch_fail = len(results) - batch_ok
            approved += batch_ok
            failed += batch_fail
            remaining = max(int(getattr(batch, "count", 0)) - len(results), 0)

            now = time.perf_counter()
            if on_progress and (now - last_ui_ts >= 1.8):
                elapsed = max(now - start_ts, 0.01)
                spd = approved / elapsed
                pct = int(min((approved / max(total_requests, 1)) * 100, 99))
                await on_progress(
                    f"🚀 <b>BULK APPROVAL IN PROGRESS...</b>\n\n"
                    f"• <b>Channel:</b> <b>{safe_title}</b>\n"
                    f"• <b>Total Requests:</b> <code>{total_requests:,}</code>\n"
                    f"• <b>Approved:</b> <code>{approved:,}</code> | <b>Remaining:</b> <code>{remaining:,}</code>\n"
                    f"• <b>Live Speed:</b> <code>{spd:.1f} req/sec</code>\n"
                    f"• <b>Elapsed:</b> <code>{elapsed:.1f}s</code>\n"
                    f"• <b>Progress:</b> <code>[{_build_progress_bar(approved, total_requests)}] {pct}%</code>"
                )
                last_ui_ts = now

    elapsed = max(time.perf_counter() - start_ts, 0.01)
    try:
        remaining = await _fetch_pending_count(client, entity)
    except Exception:
        pass

    if remaining == 0 and approved == 0 and total_requests > 0:
        approved = total_requests

    speed = approved / elapsed

    return {
        "ok": True,
        "error": None,
        "session_label": session_label,
        "total_requests": total_requests,
        "approved": approved,
        "remaining": remaining,
        "failed": failed,
        "elapsed": elapsed,
        "speed": speed,
        "mode": mode,
    }


# High-speed Bulk Join Request Approval via Telethon Userbot Session
@start_router.callback_query(F.data.startswith("bulk_approve_"))
async def callback_bulk_approve_requests(callback: CallbackQuery, bot: Bot):
    user_id = callback.from_user.id
    if not await is_admin_user(user_id):
        await callback.answer("⛔ Access Denied!", show_alert=True)
        return

    try:
        chat_id = int(callback.data.split("_")[2])
    except Exception:
        await callback.answer("❌ Invalid channel ID!", show_alert=True)
        return

    if ACTIVE_BULK_RUNS.get(chat_id):
        await callback.answer("⏳ Is channel par Bulk Approval already chal raha hai!", show_alert=True)
        return

    settings = await db.get_chat_settings(chat_id)
    if not settings or not can_manage_chat(user_id, settings):
        await callback.answer("⛔ Access Denied! Ye channel aapke account se connected nahi hai.", show_alert=True)
        return

    c_title = settings.get("chat_title", f"Chat {chat_id}")
    safe_title = html.escape(c_title)

    await callback.answer("⚡ High-Speed Bulk Approval start ho raha hai...", show_alert=False)

    status_msg = await safe_send_message(
        bot,
        user_id,
        f"{get_p_emoji('zap')} <b>BULK JOIN REQUEST APPROVER</b>\n\n"
        f"• <b>Channel:</b> <b>{safe_title}</b> (<code>{chat_id}</code>)\n"
        f"• <b>Status:</b> Initializing...",
        parse_mode="HTML"
    )

    async def _update_status(new_text: str, reply_markup: Optional[InlineKeyboardMarkup] = None):
        if status_msg is None:
            await safe_send_message(bot, user_id, new_text, reply_markup=reply_markup, parse_mode="HTML")
            return
        try:
            await status_msg.edit_text(new_text, reply_markup=reply_markup, parse_mode="HTML")
        except Exception as e_edit:
            if "not modified" not in str(e_edit).lower():
                try:
                    await status_msg.edit_text(strip_html_tags(new_text), reply_markup=clean_markup_for_fallback(reply_markup))
                except Exception:
                    pass

    back_rows = [
        [make_btn("Back to Channel Settings", callback_data=f"chat_settings_{chat_id}", style="primary", emoji_name="gear")],
        [make_btn("Connected Chats", callback_data="cmd_connect_chats", style="danger", emoji_name="arrow_right")]
    ]
    if user_id in SUPER_ADMIN_IDS:
        back_rows.insert(0, [InlineKeyboardButton(text="Add Account", callback_data="cmd_userbot_login")])
    back_kb = InlineKeyboardMarkup(inline_keyboard=back_rows)

    ACTIVE_BULK_RUNS[chat_id] = True
    try:
        result = await run_bulk_join_approval(
            bot=bot,
            chat_id=chat_id,
            chat_title=c_title,
            on_progress=_update_status,
        )

        if not result.get("ok"):
            err_msg = result.get("error") or "❌ Bulk approval failed due to an unknown error."
            await _update_status(err_msg, reply_markup=back_kb)
            return

        total_req = result["total_requests"]
        approved = result["approved"]
        remaining = result["remaining"]
        failed = result["failed"]
        elapsed = result["elapsed"]
        speed = result["speed"]
        session_label = result["session_label"]
        mode = result["mode"]

        if total_req == 0:
            done_text = (
                f"{get_p_emoji('check_box')} <b>BULK APPROVAL COMPLETE</b>\n\n"
                f"• <b>Channel:</b> <b>{safe_title}</b> (<code>{chat_id}</code>)\n"
                f"• <b>Session Account:</b> {session_label} (✅ Promoted)\n"
                f"• <b>Total Pending Requests:</b> <code>0</code>\n\n"
                f"<i>Is channel me abhi koi pending join request nahi hai.</i>"
            )
        else:
            done_text = (
                f"{get_p_emoji('check_box')} <b>BULK APPROVAL COMPLETE!</b> {get_p_emoji('zap')}\n\n"
                f"• <b>Channel:</b> <b>{safe_title}</b> (<code>{chat_id}</code>)\n"
                f"• <b>Session Account:</b> {session_label} (✅ Auto-Promoted)\n"
                f"• <b>Engine Mode:</b> <code>{html.escape(mode)}</code>\n\n"
                f"📊 <b><u>LIVE PERFORMANCE REPORT</u></b>\n"
                f"• <b>Total Requests Found:</b> <code>{total_req:,}</code>\n"
                f"• <b>Total Approved:</b> <code>{approved:,}</code>\n"
                f"• <b>Remaining Pending:</b> <code>{remaining:,}</code>\n"
                f"• <b>Failed / Skipped:</b> <code>{failed:,}</code>\n"
                f"• <b>Approval Speed:</b> <code>{speed:.1f} req/sec</code>\n"
                f"• <b>Total Time Taken:</b> <code>{elapsed:.2f}s</code>\n\n"
                f"<i>High-speed bulk approval successfully completed!</i>"
            )
        await _update_status(done_text, reply_markup=back_kb)

    except Exception as e:
        logger.error(f"Unexpected error in bulk_approve for {chat_id}: {e}", exc_info=True)
        await _update_status(
            f"❌ <b>BULK APPROVAL ERROR!</b>\n\n"
            f"• <b>Channel:</b> <b>{safe_title}</b> (<code>{chat_id}</code>)\n"
            f"• <b>Error:</b> <code>{html.escape(str(e))}</code>",
            reply_markup=back_kb
        )
    finally:
        ACTIVE_BULK_RUNS.pop(chat_id, None)

# ==================== LIVE VC DETECTOR & PREMIUM SCAMMER AUTO-BAN ENGINE ====================
ACTIVE_CALL_TO_CHAT: Dict[int, int] = {}
ACTIVE_LIVE_ALERTS: Dict[int, int] = {}  # chat_id -> last alerted call_id
VC_BANNED_CACHE: Dict[Tuple[int, int], float] = {}
VC_SESSION_SYNCED_CHATS: Dict[int, float] = {}
_vc_handler_registered_client: Optional[Any] = None
_last_vc_session_err_alert: float = 0.0


def _extract_chat_id_from_peer(peer: Any) -> Optional[int]:
    if peer is None:
        return None
    if hasattr(peer, "channel_id") and peer.channel_id:
        return int(f"-100{peer.channel_id}")
    if hasattr(peer, "chat_id") and peer.chat_id:
        cid = int(peer.chat_id)
        return -abs(cid)
    if isinstance(peer, int):
        return int(f"-100{peer}") if peer > 0 else peer
    return None


async def _notify_chat_owners_and_superadmins(bot: Bot, chat_id: int, text: str):
    recipients = set(SUPER_ADMIN_IDS)
    try:
        chat_doc = await db.get_chat_settings(chat_id)
        if chat_doc and chat_doc.get("added_by"):
            recipients.add(int(chat_doc["added_by"]))
    except Exception:
        pass
    for uid in recipients:
        await safe_send_message(bot, uid, text, parse_mode="HTML")


async def _get_protected_admin_ids(bot: Bot, chat_id: int) -> set:
    admin_ids = set(SUPER_ADMIN_IDS)
    try:
        bot_me = await bot.get_me()
        admin_ids.add(bot_me.id)
    except Exception:
        pass
    try:
        admins = await bot.get_chat_administrators(chat_id)
        for m in admins:
            if m.user:
                admin_ids.add(m.user.id)
    except Exception:
        pass
    try:
        saved_admins = await db.get_channel_admins(chat_id=chat_id)
        for sa in saved_admins:
            uid = sa.get("user_id")
            if uid:
                admin_ids.add(int(uid))
    except Exception:
        pass
    try:
        auth_users = await db.get_all_authorized_users()
        for au in auth_users:
            uid = au.get("user_id")
            if uid:
                admin_ids.add(int(uid))
    except Exception:
        pass
    return admin_ids


async def ban_premium_vc_participant(
    bot: Bot,
    chat_id: int,
    user_id: int,
    username: str = "",
    first_name: str = "",
    is_premium_hint: Optional[bool] = None,
    chat_title: str = "",
    admin_ids: Optional[set] = None,
    telethon_client: Optional[Any] = None,
    telethon_entity: Optional[Any] = None,
    telethon_access_hash: int = 0,
) -> bool:
    """Checks if a VC/Live Stream participant is a non-admin Premium account and immediately bans them."""
    now = time.time()
    cache_key = (int(chat_id), int(user_id))
    if now - VC_BANNED_CACHE.get(cache_key, 0.0) < 45.0:
        return False

    if admin_ids is None:
        admin_ids = await _get_protected_admin_ids(bot, chat_id)

    if int(user_id) in admin_ids:
        return False

    is_premium = bool(is_premium_hint) if is_premium_hint is not None else False
    try:
        member = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
        if member.status in ("creator", "administrator"):
            return False
        if member.user:
            if member.user.is_bot:
                return False
            is_premium = is_premium or bool(member.user.is_premium)
            username = username or (member.user.username or "")
            first_name = first_name or (member.user.first_name or "")
    except Exception:
        if not is_premium:
            return False

    if not is_premium:
        return False

    VC_BANNED_CACHE[cache_key] = now
    banned_ok = False
    try:
        await bot.ban_chat_member(chat_id=chat_id, user_id=user_id)
        banned_ok = True
    except Exception as e_bot_ban:
        logger.warning(f"Bot API ban failed for VC user {user_id} in {chat_id}: {e_bot_ban}")
        # Fallback: ban directly via Telethon userbot session if available
        if HAS_TELETHON and telethon_client is not None and telethon_entity is not None:
            try:
                target_peer = InputUser(user_id=int(user_id), access_hash=int(telethon_access_hash or 0))
                await telethon_client(EditBannedRequest(
                    channel=telethon_entity,
                    participant=target_peer,
                    banned_rights=ChatBannedRights(until_date=None, view_messages=True),
                ))
                banned_ok = True
            except Exception as e_tg_ban:
                logger.warning(f"Telethon fallback ban also failed for {user_id} in {chat_id}: {e_tg_ban}")

    if not banned_ok:
        VC_BANNED_CACHE.pop(cache_key, None)
        return False

    try:
        dm_text = (
            f"{get_p_emoji('ninja')} <b>VC SECURITY BAN NOTICE</b> {get_p_emoji('studio_mic')}\n\n"
            f"{DEFAULT_SCAMMER_DM}"
        )
        await bot.send_message(chat_id=user_id, text=dm_text, parse_mode="HTML")
    except Exception:
        pass

    await db.log_scammer_ban(
        user_id=user_id,
        username=username or "",
        first_name=first_name or f"User_{user_id}",
        chat_id=chat_id,
        chat_title=chat_title or f"Chat {chat_id}",
        reason="VC / Live Stream Detector: Premium Account Auto-Banned"
    )
    logger.info(f"🎙️🚫 [VC DETECTOR] Banned Premium User {user_id} (@{username}) from VC in {chat_title} ({chat_id})")

    # Instant DM alert to channel owner & Super Admins
    safe_title = html.escape(chat_title or f"Chat {chat_id}")
    safe_name = html.escape(first_name or f"User_{user_id}")
    uname_str = f"@{html.escape(username)}" if username else f"<code>{user_id}</code>"
    alert_text = (
        f"🎙️🚫 <b>LIVE VC SCAMMER AUTO-BANNED!</b>\n\n"
        f"• <b>Channel/Group:</b> <b>{safe_title}</b> (<code>{chat_id}</code>)\n"
        f"• <b>Banned User:</b> <b>{safe_name}</b> ({uname_str})\n"
        f"• <b>Reason:</b> Non-Admin Premium account detected in Live Stream / VC!"
    )
    asyncio.create_task(_notify_chat_owners_and_superadmins(bot, chat_id, alert_text))
    return True


async def scan_chat_vc_and_ban_premium(
    bot: Bot,
    chat_id: int,
    chat_title: str = "",
    auto_join_session: bool = False,
) -> Dict[str, Any]:
    """Inspect active Voice Chat / Live Stream participants in a channel/group and ban all non-admin Premium accounts."""
    client, sess_err = await session_pool.get_client(bot=bot)
    if sess_err or client is None:
        return {"ok": False, "error": sess_err or "Userbot session unavailable", "vc_active": False, "scanned": 0, "banned": 0}

    now_ts = time.time()
    should_sync_session = auto_join_session or (now_ts - VC_SESSION_SYNCED_CHATS.get(int(chat_id), 0.0) > 300.0)
    entity = None

    if should_sync_session:
        VC_SESSION_SYNCED_CHATS[int(chat_id)] = now_ts
        rights_ok, _, bot_rights = await check_bot_admin_rights(bot, chat_id, chat_title)
        if rights_ok:
            ok_join, _, joined_entity, _ = await _ensure_session_joined_and_promoted(
                bot=bot,
                client=client,
                chat_id=chat_id,
                chat_title=chat_title,
                bot_rights=bot_rights,
                on_progress=None,
            )
            if ok_join and joined_entity is not None:
                entity = joined_entity

    if entity is None:
        try:
            entity = await client.get_input_entity(chat_id)
        except Exception:
            try:
                await client.get_dialogs(limit=60)
                entity = await client.get_input_entity(chat_id)
            except Exception as e:
                return {"ok": False, "error": f"Session entity resolve failed: {e}", "vc_active": False, "scanned": 0, "banned": 0}

    call_obj = None
    try:
        full_res = await client(GetFullChannelRequest(channel=entity))
        full_chat = getattr(full_res, "full_chat", None)
        call_obj = getattr(full_chat, "call", None)
    except Exception:
        try:
            chat_peer_id = abs(int(chat_id))
            full_res = await client(GetFullChatRequest(chat_id=chat_peer_id))
            full_chat = getattr(full_res, "full_chat", None)
            call_obj = getattr(full_chat, "call", None)
        except Exception as e:
            return {"ok": False, "error": f"Could not inspect VC status: {e}", "vc_active": False, "scanned": 0, "banned": 0}

    if not call_obj:
        ACTIVE_LIVE_ALERTS.pop(int(chat_id), None)
        return {"ok": True, "error": None, "vc_active": False, "scanned": 0, "banned": 0}

    call_id = getattr(call_obj, "id", None)
    if call_id:
        ACTIVE_CALL_TO_CHAT[int(call_id)] = int(chat_id)
        ACTIVE_LIVE_ALERTS[int(chat_id)] = int(call_id)

    # Paginate through ALL VC / Live Stream participants
    all_participants = []
    users_map: Dict[int, Any] = {}
    offset = ""
    seen_offsets = set()
    for _ in range(20):  # up to 4000 participants
        try:
            gp_res = await client(GetGroupParticipantsRequest(
                call=call_obj,
                ids=[],
                sources=[],
                offset=offset,
                limit=200,
            ))
        except Exception as e:
            if not all_participants:
                return {"ok": False, "error": f"Failed to fetch VC participants: {e}", "vc_active": True, "scanned": 0, "banned": 0}
            break

        batch_parts = getattr(gp_res, "participants", []) or []
        all_participants.extend(batch_parts)
        for u in (getattr(gp_res, "users", []) or []):
            users_map[u.id] = u

        next_offset = getattr(gp_res, "next_offset", "") or ""
        if not next_offset or not batch_parts or next_offset in seen_offsets:
            break
        seen_offsets.add(next_offset)
        offset = next_offset

    admin_ids = await _get_protected_admin_ids(bot, chat_id)
    try:
        me = await client.get_me()
        if me:
            admin_ids.add(me.id)
    except Exception:
        pass

    scanned_count = 0
    banned_count = 0
    banned_users_list = []

    for part in all_participants:
        peer = getattr(part, "peer", None)
        uid = getattr(peer, "user_id", None)
        if not uid:
            continue
        scanned_count += 1
        u_obj = users_map.get(uid)
        u_prem = bool(getattr(u_obj, "premium", False)) if u_obj is not None else None
        u_name = getattr(u_obj, "username", "") or ""
        f_name = getattr(u_obj, "first_name", "") or ""
        a_hash = getattr(u_obj, "access_hash", 0) or 0

        did_ban = await ban_premium_vc_participant(
            bot=bot,
            chat_id=chat_id,
            user_id=uid,
            username=u_name,
            first_name=f_name,
            is_premium_hint=u_prem,
            chat_title=chat_title,
            admin_ids=admin_ids,
            telethon_client=client,
            telethon_entity=entity,
            telethon_access_hash=a_hash,
        )
        if did_ban:
            banned_count += 1
            banned_users_list.append(f"{f_name or 'User'} (@{u_name or uid})")

    return {
        "ok": True,
        "error": None,
        "vc_active": True,
        "scanned": scanned_count,
        "banned": banned_count,
        "banned_users": banned_users_list,
    }


def _attach_telethon_vc_realtime_listener(client: "TelegramClient", bot: Bot):
    """Attach a real-time MTProto Raw Update listener for UpdateGroupCallParticipants & UpdateGroupCall."""
    global _vc_handler_registered_client
    if not HAS_TELETHON or client is None:
        return
    if _vc_handler_registered_client is client:
        return
    _vc_handler_registered_client = client

    @client.on(events.Raw(types=[UpdateGroupCallParticipants, UpdateGroupCall]))
    async def _on_raw_vc_update(update):
        try:
            if isinstance(update, UpdateGroupCall):
                call = getattr(update, "call", None)
                cid = _extract_chat_id_from_peer(getattr(update, "peer", None))
                if cid is None:
                    cid = _extract_chat_id_from_peer(getattr(update, "chat_id", None))
                if call and getattr(call, "id", None) and cid:
                    if isinstance(call, GroupCallDiscarded):
                        ACTIVE_CALL_TO_CHAT.pop(int(call.id), None)
                        ACTIVE_LIVE_ALERTS.pop(int(cid), None)
                        return
                    ACTIVE_CALL_TO_CHAT[int(call.id)] = int(cid)
                    chat_settings = await db.get_chat_settings(int(cid))
                    if chat_settings and not chat_settings.get("vc_premium_ban", 1):
                        return
                    ctitle = (chat_settings.get("chat_title") if chat_settings else None) or f"Chat {cid}"
                    asyncio.create_task(
                        scan_chat_vc_and_ban_premium(
                            bot=bot,
                            chat_id=int(cid),
                            chat_title=ctitle,
                            auto_join_session=False,
                        )
                    )
                return

            if isinstance(update, UpdateGroupCallParticipants):
                call = getattr(update, "call", None)
                call_id = getattr(call, "id", None)
                if not call_id:
                    return
                chat_id = ACTIVE_CALL_TO_CHAT.get(int(call_id))
                if not chat_id:
                    chats = await db.get_connected_chats()
                    for c_doc in chats:
                        c_id = c_doc.get("chat_id")
                        if c_id and c_doc.get("vc_premium_ban", 1):
                            await scan_chat_vc_and_ban_premium(
                                bot=bot,
                                chat_id=int(c_id),
                                chat_title=c_doc.get("chat_title", f"Chat {c_id}"),
                                auto_join_session=False,
                            )
                    chat_id = ACTIVE_CALL_TO_CHAT.get(int(call_id))
                    if not chat_id:
                        return

                chat_settings = await db.get_chat_settings(chat_id)
                if not chat_settings or not chat_settings.get("vc_premium_ban", 1):
                    return

                chat_title = chat_settings.get("chat_title", f"Chat {chat_id}")
                admin_ids = await _get_protected_admin_ids(bot, chat_id)

                for part in (getattr(update, "participants", []) or []):
                    if getattr(part, "left", False):
                        continue
                    peer = getattr(part, "peer", None)
                    uid = getattr(peer, "user_id", None)
                    if not uid or int(uid) in admin_ids:
                        continue

                    await ban_premium_vc_participant(
                        bot=bot,
                        chat_id=chat_id,
                        user_id=int(uid),
                        chat_title=chat_title,
                        admin_ids=admin_ids,
                    )
                asyncio.create_task(
                    scan_chat_vc_and_ban_premium(
                        bot=bot,
                        chat_id=chat_id,
                        chat_title=chat_title,
                        auto_join_session=False,
                    )
                )
        except Exception as e:
            logger.debug(f"VC raw update handler error: {e}")


async def vc_detector_background_worker(bot: Bot):
    """24/7 Hands-Free Auto Live Stream / VC Detector: never crashes on dead/duplicate-IP sessions; auto-alerts admins once and resumes automatically after /login."""
    logger.info("🎙️ 24/7 Automatic Live Stream / VC Detector & Premium Auto-Ban Engine started!")
    while True:
        try:
            if HAS_TELETHON:
                client, sess_err = await session_pool.get_client(bot=bot)
                if sess_err or client is None:
                    await asyncio.sleep(15.0)
                    continue

                _attach_telethon_vc_realtime_listener(client, bot)
                chats = await db.get_connected_chats()
                for chat in chats:
                    chat_id = chat.get("chat_id")
                    if not chat_id or not chat.get("vc_premium_ban", 1):
                        continue
                    chat_title = chat.get("chat_title", f"Chat {chat_id}")
                    try:
                        await scan_chat_vc_and_ban_premium(
                            bot=bot,
                            chat_id=int(chat_id),
                            chat_title=chat_title,
                            auto_join_session=False,
                        )
                    except Exception as e_scan:
                        if _is_fatal_session_error(e_scan):
                            await session_pool.mark_session_dead(bot, e_scan)
                            break
                        logger.debug(f"VC scan chat {chat_id} error: {e_scan}")
                    await asyncio.sleep(0.3)
        except asyncio.CancelledError:
            break
        except Exception as e:
            if _is_fatal_session_error(e):
                await session_pool.mark_session_dead(bot, e)
            else:
                logger.warning(f"VC background loop error: {e}")
        await asyncio.sleep(4.0)


@start_router.callback_query(F.data.startswith("scan_live_vc_"))
async def callback_scan_live_vc(callback: CallbackQuery, bot: Bot):
    user_id = callback.from_user.id
    if not await is_admin_user(user_id):
        await callback.answer("⛔ Access Denied!", show_alert=True)
        return

    chat_id = int(callback.data.split("_")[3])
    settings = await db.get_chat_settings(chat_id)
    if not settings or not can_manage_chat(user_id, settings):
        await callback.answer("⛔ Access Denied! Ye channel aapka nahi hai.", show_alert=True)
        return

    c_title = settings.get("chat_title", f"Chat {chat_id}")
    safe_title = html.escape(c_title)
    await callback.answer("🎙️ Live VC scan start ho raha hai...", show_alert=False)

    status_msg = await safe_send_message(
        bot,
        user_id,
        f"{get_p_emoji('studio_mic')} <b>LIVE VC DETECTOR & SCANNER</b>\n\n"
        f"• <b>Target Chat:</b> <b>{safe_title}</b> (<code>{chat_id}</code>)\n"
        f"• <b>Status:</b> 🔍 Checking active Voice Chat (VC) & scanning participants for Premium accounts...",
        parse_mode="HTML"
    )

    res = await scan_chat_vc_and_ban_premium(
        bot=bot,
        chat_id=chat_id,
        chat_title=c_title,
        auto_join_session=True,
    )

    back_kb = InlineKeyboardMarkup(inline_keyboard=[
        [make_btn("Back to Channel Settings", callback_data=f"chat_settings_{chat_id}", style="primary", emoji_name="gear")]
    ])

    if not res.get("ok"):
        err_text = (
            f"❌ <b>VC DETECTOR SCAN ERROR</b>\n\n"
            f"• <b>Target Chat:</b> <b>{safe_title}</b> (<code>{chat_id}</code>)\n"
            f"• <b>Reason:</b> <code>{html.escape(str(res.get('error')))}</code>\n\n"
            f"👉 <i>Make sure userbot session is logged in & bot has Admin + Invite rights.</i>"
        )
    elif not res.get("vc_active"):
        err_text = (
            f"{get_p_emoji('studio_mic')} <b>VC DETECTOR REPORT</b>\n\n"
            f"• <b>Target Chat:</b> <b>{safe_title}</b> (<code>{chat_id}</code>)\n"
            f"• <b>VC Status:</b> ⚪ <b>No Active Voice Chat</b>\n\n"
            f"<i>Is channel/group me abhi koi Voice Chat (VC) active nahi hai. Jab bhi VC start hogi aur koi Premium user VC join karega, bot usko automatically detect karke ban kar dega!</i>"
        )
    else:
        banned_list_str = ""
        if res.get("banned_users"):
            banned_list_str = "\n<b>Banned VC Scammers:</b>\n" + "\n".join(f"• {html.escape(u)}" for u in res["banned_users"][:15]) + "\n"
        err_text = (
            f"{get_p_emoji('check_box')} <b>LIVE VC SCAN & AUTO-BAN COMPLETE!</b> {get_p_emoji('studio_mic')}\n\n"
            f"• <b>Target Chat:</b> <b>{safe_title}</b> (<code>{chat_id}</code>)\n"
            f"• <b>VC Status:</b> 🟢 <b>Active Voice Chat Monitored</b>\n"
            f"• <b>VC Participants Scanned:</b> <code>{res.get('scanned', 0)}</code>\n"
            f"• <b>Premium Users Banned from VC:</b> <code>{res.get('banned', 0)}</code>\n"
            f"{banned_list_str}\n"
            f"<i>Live VC Detector 24/7 active hai — VC me aane wale har non-admin Premium user ko turant ban kiya ja raha hai!</i>"
        )

    if status_msg:
        try:
            await status_msg.edit_text(err_text, reply_markup=back_kb, parse_mode="HTML")
        except Exception:
            await safe_send_message(bot, user_id, err_text, reply_markup=back_kb, parse_mode="HTML")
    else:
        await safe_send_message(bot, user_id, err_text, reply_markup=back_kb, parse_mode="HTML")


# Scan and ban old existing non-admin Premium account scammers
@start_router.callback_query(F.data.startswith("scan_old_scammers_"))
async def callback_scan_old_scammers(callback: CallbackQuery, bot: Bot):
    user_id = callback.from_user.id
    if not await is_admin_user(user_id):
        await callback.answer("⛔ Access Denied!", show_alert=True)
        return

    chat_id = int(callback.data.split("_")[3])
    settings = await db.get_chat_settings(chat_id)
    if not settings or not can_manage_chat(user_id, settings):
        await callback.answer("⛔ Access Denied! Ye channel aapka nahi hai.", show_alert=True)
        return
    c_title = settings.get("chat_title", f"Chat {chat_id}")

    await callback.answer("🧹 Scanning for existing non-admin Premium scammers...", show_alert=True)
    
    banned_count = 0
    try:
        # Fetch admins to ensure we NEVER ban any channel admin
        admin_members = await bot.get_chat_administrators(chat_id)
        admin_ids = {m.user.id for m in admin_members}

        # Send status updates to Bot DM
        progress_msg = await bot.send_message(
            user_id,
            f"{get_p_emoji('ninja')} <b>OLD SCAMMER SCANNER ACTIVATED</b>\n\n"
            f"Scanning target chat: <b>{c_title}</b> (<code>{chat_id}</code>)...\n"
            f"Please wait while non-admin Premium accounts are processed.",
            parse_mode="HTML"
        )
        
        # Check saved channel admins from DB as extra safety
        saved_admins = await db.get_channel_admins()
        for sa in saved_admins:
            if sa.get("chat_id") == chat_id:
                admin_ids.add(sa.get("user_id"))

        # Collect candidate user IDs from database
        candidate_users = await db.get_all_users()
        scammer_logs = await db.get_scammer_ban_logs(limit=200)
        
        target_user_ids = set()
        for u in candidate_users:
            uid = u.get("user_id")
            if uid and uid not in admin_ids:
                target_user_ids.add(uid)

        for sl in scammer_logs:
            uid = sl.get("user_id")
            if uid and uid not in admin_ids:
                target_user_ids.add(uid)

        # Scan each candidate user ID for Premium account status
        for target_user_id in target_user_ids:
            try:
                member = await bot.get_chat_member(chat_id=chat_id, user_id=target_user_id)
                if member.status in ["member", "restricted"]:
                    user_obj = member.user
                    if user_obj and bool(user_obj.is_premium):
                        # Ban non-admin Premium account
                        await bot.ban_chat_member(chat_id=chat_id, user_id=target_user_id)
                        try:
                            dm_text = f"{get_p_emoji('ninja')} <b>SECURITY BAN NOTICE</b>\n\n{DEFAULT_SCAMMER_DM}"
                            await bot.send_message(chat_id=target_user_id, text=dm_text, parse_mode="HTML")
                        except Exception:
                            pass
                        await db.log_scammer_ban(
                            user_id=target_user_id,
                            username=user_obj.username or "",
                            first_name=user_obj.first_name or "",
                            chat_id=chat_id,
                            chat_title=c_title,
                            reason="Old Existing Premium Account Scan & Ban"
                        )
                        banned_count += 1
            except Exception:
                pass

        # Complete scan report sent via Bot DM
        report_text = (
            f"{get_p_emoji('check_box')} <b>SCAN & CLEAN COMPLETE</b>\n\n"
            f"• <b>Target Chat:</b> {c_title} (<code>{chat_id}</code>)\n"
            f"• <b>Protected Admins Excluded:</b> {len(admin_ids)}\n"
            f"• <b>Scanned Users Checked:</b> {len(target_user_ids)}\n"
            f"• <b>Non-Admin Premium Accounts Banned:</b> {banned_count}\n\n"
            f"<i>Your channel is now fully protected against existing scammer accounts!</i>"
        )
        await progress_msg.edit_text(report_text, parse_mode="HTML")

    except Exception as e:
        logger.error(f"Error scanning old scammers in chat {chat_id}: {e}")
        await bot.send_message(user_id, f"❌ Error scanning scammers: {e}", parse_mode="HTML")

@start_router.callback_query(F.data == "cmd_live_stats")
async def callback_live_stats(callback: CallbackQuery):
    stats = await db.get_stats()
    text = (
        f"{get_p_emoji('chart_up')} <b>LIVE SHIELD STATISTICS</b> {get_p_emoji('chart_up')}\n\n"
        f"• {get_p_emoji('ninja')} <b>Total Premium Scammers Banned:</b> {stats['total_bans']}\n"
        f"• {get_p_emoji('phone')} <b>Protected Channels & Groups:</b> {stats['total_chats']}\n"
        f"• {get_p_emoji('crown')} <b>Authorized Admins:</b> {stats['total_users']}\n"
        f"• {get_p_emoji('zap')} <b>Saved Channel Admins:</b> {stats.get('total_channel_admins', 0)}\n\n"
        f"{get_p_emoji('check_box')} <i>Shield Status: Active & Monitoring</i>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[make_btn("Back to Menu", callback_data="cmd_back_main", style="danger", emoji_name="arrow_right")]])
    await safe_edit_message(callback, text, reply_markup=kb)
    await callback.answer()

@start_router.callback_query(F.data == "cmd_system_status")
async def callback_system_status(callback: CallbackQuery):
    await callback.answer("⚡ All protection modules active & actively guarding channels/groups!", show_alert=True)

@start_router.callback_query(F.data == "cmd_back_main")
async def callback_back_main(callback: CallbackQuery, bot: Bot):
    user = callback.from_user
    bot_user = await bot.get_me()
    keyboard = await get_main_keyboard(bot_user.username, is_admin=(user.id in SUPER_ADMIN_IDS))

    user_name = html.escape(user.first_name or "Admin")

    caption_text = (
        f"{get_p_emoji('shield')} <b>AUTO PROTECTION & ANTI-SCAMMER BOT</b> {get_p_emoji('shield')}\n\n"
        f"Welcome Admin, <b>{user_name}</b>!\n\n"
        f"• {get_p_emoji('check_box')} <b>Instant Premium Scam Ban</b>: Auto-detects & bans Premium account scammers.\n"
        f"• {get_p_emoji('studio_mic')} <b>Live VC Detector & Ban</b>: Auto-detects Voice Chat (VC) & instantly bans Premium scammers joining VC.\n"
        f"• {get_p_emoji('speech')} <b>DM Warning System</b>: Dispatches instant warning DMs to caught scammers.\n"
        f"• {get_p_emoji('sparkles')} <b>Normal Accounts Safe</b>: Only Premium accounts are targeted by anti-scam ban rules.\n"
        f"• {get_p_emoji('snowflake')} <b>Channel Report Shield</b>: Protects channels against malicious report flooding.\n"
        f"• {get_p_emoji('ninja')} <b>Unauthorized Access Guard</b>: Rejects non-authorized user access instantly.\n\n"
        f"<i>Select an option below to manage your channels or groups:</i>"
    )
    await safe_edit_message(callback, caption_text, reply_markup=keyboard)
    await callback.answer()

# ==================== ADMIN CONTROL PANEL ROUTER ====================
@admin_router.message(Command("admin"))
async def command_admin_handler(message: Message, bot: Bot):
    if not await is_admin_user(message.from_user.id):
        await message.answer(f"{get_p_emoji('sweat')} <b>RESTRICTION:</b> Authorized Admin only!", parse_mode="HTML")
        return

    stats = await db.get_stats()
    text = (
        f"{get_p_emoji('crown')} <b>SUPER ADMIN CONTROL PANEL</b> {get_p_emoji('crown')}\n\n"
        f"• <b>Total Banned Premium Scammers:</b> {stats['total_bans']}\n"
        f"• <b>Connected Protected Chats:</b> {stats['total_chats']}\n"
        f"• <b>Authorized Admins Count:</b> {stats['total_users']}\n"
        f"• <b>Saved Channel Admins:</b> {stats.get('total_channel_admins', 0)}\n\n"
        f"<b>Admin Commands:</b>\n"
        f"• <code>/grant &lt;user_id&gt;</code> ── Grant bot access\n"
        f"• <code>/revoke &lt;user_id&gt;</code> ── Revoke bot access\n"
        f"• <code>/users</code> ── List authorized users\n"
        f"• <code>/scammers</code> ── View banned scammer logs"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [make_btn("Users List", callback_data="admin_view_users", style="primary", emoji_name="crown"), make_btn("Scammer Logs", callback_data="admin_view_logs", style="primary", emoji_name="ninja")],
        [make_btn("Channel Admins", callback_data="admin_view_channel_admins", style="primary", emoji_name="zap"), make_btn("Emojis Manager", callback_data="cmd_emojis_manager", style="primary", emoji_name="sparkles")],
        [make_btn("Add Account", callback_data="cmd_userbot_login", style="primary", emoji_name="phone")],
        [make_btn("Connected Chats / Bulk Approve", callback_data="cmd_connect_chats", style="success", emoji_name="zap")],
        [make_btn("Main Menu", callback_data="cmd_back_main", style="danger", emoji_name="arrow_right")]
    ])
    await message.answer(text, reply_markup=kb, parse_mode="HTML")

@admin_router.message(Command("grant"))
async def command_grant_user(message: Message):
    if message.from_user.id not in SUPER_ADMIN_IDS:
        return
    args = message.text.split()
    if len(args) >= 2 and args[1].isdigit():
        target_id = int(args[1])
        await db.grant_user_access(user_id=target_id, granted_by=message.from_user.id, note="Granted via /grant")
        await message.answer(f"{get_p_emoji('check_box')} <b>ACCESS GRANTED!</b> User ID <code>{target_id}</code> is authorized.", parse_mode="HTML")

@admin_router.message(Command("revoke"))
async def command_revoke_user(message: Message):
    if message.from_user.id not in SUPER_ADMIN_IDS:
        return
    args = message.text.split()
    if len(args) >= 2 and args[1].isdigit():
        target_id = int(args[1])
        if target_id not in SUPER_ADMIN_IDS:
            await db.revoke_user_access(target_id)
            await message.answer(f"{get_p_emoji('check_box')} <b>ACCESS REVOKED!</b> User ID <code>{target_id}</code> removed.", parse_mode="HTML")

@admin_router.message(Command("users"))
async def command_list_users(message: Message):
    if not await is_admin_user(message.from_user.id):
        return
    users = await db.get_all_authorized_users()
    text = f"{get_p_emoji('crown')} <b>AUTHORIZED USERS LIST ({len(users)})</b>\n\n"
    for u in users:
        is_main = " (SUPER ADMIN)" if u["user_id"] in SUPER_ADMIN_IDS else ""
        text += f"• <code>{u['user_id']}</code>{is_main}\n"
    await message.answer(text, parse_mode="HTML")

@admin_router.message(Command("scammers"))
async def command_scammer_logs(message: Message):
    if not await is_admin_user(message.from_user.id):
        return
    logs = await db.get_scammer_ban_logs(limit=25)
    if not logs:
        await message.answer("No scammer ban logs recorded yet.", parse_mode="HTML")
        return
    text = f"{get_p_emoji('ninja')} <b>RECENT BANNED PREMIUM SCAMMERS ({len(logs)})</b>\n\n"
    for log in logs:
        text += f"• <b>{log.get('first_name', 'Scammer')}</b> (@{log.get('username', 'none')}) in {log.get('chat_title', 'Chat')}\n"
    await message.answer(text, parse_mode="HTML")

@admin_router.callback_query(F.data == "cmd_admin_panel")
async def callback_admin_panel(callback: CallbackQuery):
    if not await is_admin_user(callback.from_user.id):
        await callback.answer("⛔ Admin Access Required!", show_alert=True)
        return
    stats = await db.get_stats()
    text = f"{get_p_emoji('crown')} <b>SUPER ADMIN CONTROL PANEL</b>\n\nBanned Scammers: {stats['total_bans']} | Chats: {stats['total_chats']} | Channel Admins: {stats.get('total_channel_admins', 0)}"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [make_btn("Users", callback_data="admin_view_users", style="primary", emoji_name="crown"), make_btn("Scammer Logs", callback_data="admin_view_logs", style="primary", emoji_name="ninja")],
        [make_btn("Channel Admins", callback_data="admin_view_channel_admins", style="primary", emoji_name="zap"), make_btn("Emojis Manager", callback_data="cmd_emojis_manager", style="primary", emoji_name="sparkles")],
        [make_btn("Add Account", callback_data="cmd_userbot_login", style="primary", emoji_name="phone")],
        [make_btn("Connected Chats / Bulk Approve", callback_data="cmd_connect_chats", style="success", emoji_name="zap")],
        [make_btn("Main Menu", callback_data="cmd_back_main", style="danger", emoji_name="arrow_right")]
    ])
    await safe_edit_message(callback, text, reply_markup=kb)
    await callback.answer()

@admin_router.callback_query(F.data == "admin_view_users")
async def callback_view_users(callback: CallbackQuery):
    if not await is_admin_user(callback.from_user.id):
        return
    users = await db.get_all_authorized_users()
    text = f"{get_p_emoji('crown')} <b>AUTHORIZED USERS ({len(users)})</b>\n\n"
    for u in users:
        text += f"• <code>{u['user_id']}</code>\n"
    kb = InlineKeyboardMarkup(inline_keyboard=[[make_btn("Back", callback_data="cmd_admin_panel", style="danger")]])
    await safe_edit_message(callback, text, reply_markup=kb)
    await callback.answer()

@admin_router.callback_query(F.data == "admin_view_logs")
async def callback_view_logs(callback: CallbackQuery):
    if not await is_admin_user(callback.from_user.id):
        return
    logs = await db.get_scammer_ban_logs(limit=15)
    text = f"{get_p_emoji('ninja')} <b>BANNED SCAMMERS ({len(logs)})</b>\n\n"
    for log in logs:
        text += f"• {log.get('first_name', 'User')} (@{log.get('username', 'none')}) in {log.get('chat_title', '')[:15]}\n"
    kb = InlineKeyboardMarkup(inline_keyboard=[[make_btn("Back", callback_data="cmd_admin_panel", style="danger")]])
    await safe_edit_message(callback, text, reply_markup=kb)
    await callback.answer()

@admin_router.callback_query(F.data == "admin_view_channel_admins")
async def callback_view_channel_admins(callback: CallbackQuery):
    if not await is_admin_user(callback.from_user.id):
        await callback.answer("⛔ Access Denied!", show_alert=True)
        return
    admins = await db.get_channel_admins()
    if not admins:
        text = f"{get_p_emoji('check_box')} No channel administrators saved in MongoDB yet."
    else:
        text = f"{get_p_emoji('zap')} <b>SAVED CHANNEL ADMINS ({len(admins)})</b>\n\n"
        for adm in admins[:20]:
            uname = f"@{adm['username']}" if adm.get('username') else f"ID: {adm['user_id']}"
            title = adm.get('chat_title') or f"Chat {adm['chat_id']}"
            text += f"• <b>{adm.get('first_name', 'Admin')}</b> ({uname}) | Role: {adm.get('status', 'admin')}\n  Chat: {title[:20]}\n\n"

    kb = InlineKeyboardMarkup(inline_keyboard=[[make_btn("Back", callback_data="cmd_admin_panel", style="danger")]])
    await safe_edit_message(callback, text, reply_markup=kb)
    await callback.answer()

# ==================== DEDICATED USERBOT SESSION LOGIN SYSTEM ====================
PENDING_USERBOT_LOGINS: Dict[int, Dict[str, Any]] = {}


async def _cleanup_pending_login(user_id: int):
    state = PENDING_USERBOT_LOGINS.pop(user_id, None)
    if state and state.get("client"):
        try:
            await state["client"].disconnect()
        except Exception:
            pass


@admin_router.callback_query(F.data == "cmd_userbot_login")
async def callback_userbot_login(callback: CallbackQuery):
    user_id = callback.from_user.id
    if user_id not in SUPER_ADMIN_IDS:
        await callback.answer("⛔ Super Admin Only!", show_alert=True)
        return
    if not HAS_TELETHON:
        await callback.answer("❌ Telethon installed nahi hai!", show_alert=True)
        return

    await _cleanup_pending_login(user_id)
    own_info = await db.get_own_userbot_session_info()
    cur_label = (own_info.get("account_label") or "Connected") if own_info else "No Account Added"

    PENDING_USERBOT_LOGINS[user_id] = {"step": "awaiting_phone"}
    text = (
        f"<b>ADD ACCOUNT (FOR BULK APPROVAL)</b>\n\n"
        f"• <b>Current Account:</b> <code>{html.escape(cur_label)}</code>\n\n"
        f"Apna Telegram <b>Phone Number</b> country code ke saath bhejein (e.g. <code>+919876543210</code>).\n"
        f"Uske baad OTP aur 2FA (agar laga ho) bhejna hoga.\n\n"
        f"• Cancel karne ke liye: <code>/cancel</code>\n"
        f"• Direct StringSession ke liye: <code>/setsession &lt;session&gt;</code>"
    )
    kb_rows = []
    if own_info:
        kb_rows.append([InlineKeyboardButton(text="Remove Current Account", callback_data="cmd_userbot_logout")])
    kb_rows.append([InlineKeyboardButton(text="Cancel", callback_data="cmd_cancel_login")])
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
    await safe_edit_message(callback, text, reply_markup=kb)
    await callback.answer()


@admin_router.callback_query(F.data == "cmd_userbot_logout")
async def callback_userbot_logout(callback: CallbackQuery):
    user_id = callback.from_user.id
    if user_id not in SUPER_ADMIN_IDS:
        await callback.answer("⛔ Super Admin Only!", show_alert=True)
        return
    await _cleanup_pending_login(user_id)
    await db.clear_own_userbot_session()
    await db.clear_dead_session_notified()
    session_pool.reset_dead_state()
    await session_pool.close()
    await callback.answer("Account removed successfully!", show_alert=True)
    await callback_admin_panel(callback)


@admin_router.callback_query(F.data == "cmd_cancel_login")
async def callback_cancel_login(callback: CallbackQuery):
    await _cleanup_pending_login(callback.from_user.id)
    await callback.answer("❌ Login cancelled.", show_alert=False)
    await callback_admin_panel(callback)


@admin_router.message(Command("login"))
@admin_router.message(Command("addaccount"))
async def command_userbot_login(message: Message):
    user_id = message.from_user.id
    if user_id not in SUPER_ADMIN_IDS:
        return
    if not HAS_TELETHON:
        await message.answer("❌ Telethon installed nahi hai!")
        return
    await _cleanup_pending_login(user_id)
    own_info = await db.get_own_userbot_session_info()
    cur_label = (own_info.get("account_label") or "Connected") if own_info else "No Account Added"
    PENDING_USERBOT_LOGINS[user_id] = {"step": "awaiting_phone"}
    await message.answer(
        f"<b>ADD ACCOUNT (FOR BULK APPROVAL)</b>\n\n"
        f"• <b>Current Account:</b> <code>{html.escape(cur_label)}</code>\n\n"
        "Apna Telegram <b>Phone Number</b> country code ke saath bhejein (e.g. <code>+919876543210</code>).\n"
        "Cancel karne ke liye <code>/cancel</code> bhejein.",
        parse_mode="HTML"
    )


@admin_router.message(Command("cancel"))
async def command_cancel_login(message: Message):
    user_id = message.from_user.id
    if user_id in PENDING_USERBOT_LOGINS:
        await _cleanup_pending_login(user_id)
        await message.answer("✅ Login process cancelled.", parse_mode="HTML")


@admin_router.message(Command("setsession"))
async def command_set_session(message: Message):
    user_id = message.from_user.id
    if user_id not in SUPER_ADMIN_IDS:
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or len(parts[1].strip()) < 50:
        await message.answer("Usage: <code>/setsession &lt;telethon_string_session&gt;</code>", parse_mode="HTML")
        return
    sess_str = parts[1].strip()
    try:
        test_client = TelegramClient(StringSession(sess_str), API_ID, API_HASH)
        await test_client.connect()
        if not await test_client.is_user_authorized():
            await test_client.disconnect()
            await message.answer("❌ Ye StringSession unauthorized/expired hai!", parse_mode="HTML")
            return
        me = await test_client.get_me()
        label = f"{me.first_name or 'Account'} (@{me.username or me.id})"
        await test_client.disconnect()
    except Exception as e:
        await message.answer(f"❌ Session test failed: <code>{html.escape(str(e))}</code>", parse_mode="HTML")
        return

    await db.save_own_userbot_session(sess_str, account_label=label, saved_by=user_id)
    await db.clear_dead_session_notified()
    session_pool.reset_dead_state()
    await session_pool.close()
    VC_SESSION_SYNCED_CHATS.clear()
    await message.answer(
        f"✅ <b>Dedicated Userbot Session Saved!</b>\n\n"
        f"• <b>Account:</b> {html.escape(label)}\n"
        f"<i>Bulk Approval aur 24/7 Live VC Detector ab is dedicated session se turant kaam karenge!</i>",
        parse_mode="HTML"
    )


@admin_router.message(Command("logoutsession"))
async def command_logout_session(message: Message):
    if message.from_user.id not in SUPER_ADMIN_IDS:
        return
    await db.clear_own_userbot_session()
    await session_pool.close()
    await message.answer("✅ Dedicated userbot session cleared from database.", parse_mode="HTML")


@admin_router.message(lambda m: m.from_user is not None and m.from_user.id in PENDING_USERBOT_LOGINS and m.chat.type == ChatType.PRIVATE)
async def handle_userbot_login_steps(message: Message):
    user_id = message.from_user.id
    state = PENDING_USERBOT_LOGINS.get(user_id)
    if not state:
        return

    raw_text = (message.text or "").strip()
    if raw_text.startswith("/"):
        return

    step = state.get("step")

    if step == "awaiting_phone":
        phone = re.sub(r"[\s\-()]", "", raw_text)
        if not phone.startswith("+") or len(phone) < 8:
            await message.answer("❌ Invalid phone number! Country code ke saath bhejein (e.g. <code>+919876543210</code>).", parse_mode="HTML")
            return
        try:
            client = TelegramClient(StringSession(), API_ID, API_HASH)
            await client.connect()
            sent = await client.send_code_request(phone)
            state["client"] = client
            state["phone"] = phone
            state["phone_code_hash"] = sent.phone_code_hash
            state["step"] = "awaiting_code"
            await message.answer(
                f"📩 <b>OTP Sent to</b> <code>{html.escape(phone)}</code>!\n\n"
                f"Telegram par aaya 5-digit OTP bhejein (space ke saath bhi bhej sakte hain jaise <code>1 2 3 4 5</code> taaki Telegram expire na kare).",
                parse_mode="HTML"
            )
        except Exception as e:
            await _cleanup_pending_login(user_id)
            await message.answer(f"❌ OTP send karne me error aaya: <code>{html.escape(str(e))}</code>", parse_mode="HTML")
        return

    if step == "awaiting_code":
        code = re.sub(r"\D", "", raw_text)
        if len(code) < 4:
            await message.answer("❌ Valid OTP digits bhejein (e.g. <code>1 2 3 4 5</code>).", parse_mode="HTML")
            return
        client: TelegramClient = state["client"]
        try:
            await client.sign_in(
                phone=state["phone"],
                code=code,
                phone_code_hash=state["phone_code_hash"],
            )
        except SessionPasswordNeededError:
            state["step"] = "awaiting_password"
            await message.answer("🔐 <b>2FA Password Required!</b>\n\nApna Telegram Two-Step Verification password bhejein:", parse_mode="HTML")
            return
        except (PhoneCodeInvalidError, PhoneCodeExpiredError) as e:
            await message.answer(f"❌ OTP invalid/expired: <code>{html.escape(str(e))}</code>\nDobara <code>/login</code> try karein.", parse_mode="HTML")
            await _cleanup_pending_login(user_id)
            return
        except Exception as e:
            await message.answer(f"❌ Sign-in error: <code>{html.escape(str(e))}</code>", parse_mode="HTML")
            await _cleanup_pending_login(user_id)
            return

        # Login succeeded without 2FA
        me = await client.get_me()
        sess_str = client.session.save()
        label = f"{me.first_name or 'Account'} (@{me.username or me.id})"
        await _cleanup_pending_login(user_id)
        await db.save_own_userbot_session(sess_str, account_label=label, saved_by=user_id)
        await db.clear_dead_session_notified()
        session_pool.reset_dead_state()
        await session_pool.close()
        VC_SESSION_SYNCED_CHATS.clear()
        await message.answer(
            f"✅ <b>DEDICATED SESSION LOGIN SUCCESSFUL!</b>\n\n"
            f"• <b>Account:</b> {html.escape(label)}\n"
            f"• <b>ID:</b> <code>{me.id}</code>\n\n"
            f"<i>Ab Bulk Approve (auto-promote) aur 24/7 Live Stream / VC Detector bina kisi Duplicate IP error ke chalenge!</i>",
            parse_mode="HTML"
        )
        return

    if step == "awaiting_password":
        client: TelegramClient = state["client"]
        try:
            await client.sign_in(password=raw_text)
        except PasswordHashInvalidError:
            await message.answer("❌ Galat 2FA password! Sahi password dobara bhejein ya <code>/cancel</code> karein.", parse_mode="HTML")
            return
        except Exception as e:
            await message.answer(f"❌ 2FA sign-in failed: <code>{html.escape(str(e))}</code>", parse_mode="HTML")
            await _cleanup_pending_login(user_id)
            return

        me = await client.get_me()
        sess_str = client.session.save()
        label = f"{me.first_name or 'Account'} (@{me.username or me.id})"
        await _cleanup_pending_login(user_id)
        await db.save_own_userbot_session(sess_str, account_label=label, saved_by=user_id)
        await db.clear_dead_session_notified()
        session_pool.reset_dead_state()
        await session_pool.close()
        VC_SESSION_SYNCED_CHATS.clear()
        await message.answer(
            f"✅ <b>DEDICATED SESSION LOGIN SUCCESSFUL!</b>\n\n"
            f"• <b>Account:</b> {html.escape(label)}\n"
            f"• <b>ID:</b> <code>{me.id}</code>\n\n"
            f"<i>Ab Bulk Approve (auto-promote) aur 24/7 Live Stream / VC Detector bina kisi Duplicate IP error ke chalenge!</i>",
            parse_mode="HTML"
        )

# ==================== EMOJI UPLOAD & MANAGEMENT ROUTER ====================
@emoji_router.callback_query(F.data == "cmd_emojis_manager")
async def callback_emojis_manager(callback: CallbackQuery):
    if not await is_admin_user(callback.from_user.id):
        await callback.answer("⛔ Access Denied!", show_alert=True)
        return

    custom_list = await db.get_all_custom_emojis()
    text = (
        f"{get_p_emoji('sparkles')} <b>PREMIUM EMOJIS & ID MANAGER</b> {get_p_emoji('sparkles')}\n\n"
        f"<b>Active Saved Premium Emojis ({len(custom_list)} custom + {len(PREMIUM_EMOJIS)} defaults):</b>\n\n"
    )

    if not custom_list:
        text += "<i>No custom emoji IDs uploaded to MongoDB yet.</i>\n"
    else:
        for item in custom_list[:15]:
            formatted = get_p_emoji(item['name'])
            text += f"• <b>{item['name']}</b>: <code>{item['emoji_id']}</code> ({formatted})\n"

    text += (
        "\n💡 <b>AUTOMATIC EMOJI ID EXTRACTION:</b>\n"
        "Simply send or forward ANY Telegram Premium Custom Emoji in this chat! The bot will automatically detect its 19-digit Emoji ID, extract it, and save it to your MongoDB database."
    )

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            make_btn("View Full List", callback_data="cmd_emojis_list", style="primary", emoji_name="eye"),
            make_btn("How to Add Emoji", callback_data="cmd_emojis_help", style="primary", emoji_name="gear")
        ],
        [
            make_btn("Back to Admin Panel", callback_data="cmd_admin_panel", style="danger", emoji_name="arrow_right")
        ]
    ])
    await safe_edit_message(callback, text, reply_markup=kb)
    await callback.answer()

@emoji_router.callback_query(F.data == "cmd_emojis_list")
async def callback_emojis_list_view(callback: CallbackQuery):
    if not await is_admin_user(callback.from_user.id):
        return
    custom_list = await db.get_all_custom_emojis()
    text = f"{get_p_emoji('sparkles')} <b>ALL SAVED CUSTOM EMOJI IDs ({len(custom_list)})</b>\n\n"
    if not custom_list:
        text += "<i>No custom emoji IDs uploaded yet. Send any custom premium emoji to auto-save!</i>"
    else:
        for item in custom_list:
            formatted = get_p_emoji(item['name'])
            text += f"• <b>{item['name']}</b>: <code>{item['emoji_id']}</code> ({formatted})\n"

    kb = InlineKeyboardMarkup(inline_keyboard=[[make_btn("Back", callback_data="cmd_emojis_manager", style="danger")]])
    await safe_edit_message(callback, text, reply_markup=kb)
    await callback.answer()

@emoji_router.callback_query(F.data == "cmd_emojis_help")
async def callback_emojis_help(callback: CallbackQuery):
    text = (
        f"{get_p_emoji('gear')} <b>EMOJI ID SAVER INSTRUCTIONS</b>\n\n"
        f"<b>Method 1: Automatic Extraction (Easiest)</b>\n"
        f"Just send or forward any Telegram Premium Custom Emoji in chat. The bot automatically fetches the Emoji ID and saves it to MongoDB!\n\n"
        f"<b>Method 2: Command Syntax</b>\n"
        f"Send: <code>/addemoji &lt;name&gt; &lt;emoji_id&gt; [char]</code>\n"
        f"Example: <code>/addemoji fire 6165899765042122114 🔥</code>\n\n"
        f"<b>Method 3: Direct ID Number</b>\n"
        f"Send any 19-digit Emoji ID directly into the chat."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[make_btn("Back", callback_data="cmd_emojis_manager", style="danger")]])
    await safe_edit_message(callback, text, reply_markup=kb)
    await callback.answer()

@emoji_router.message(Command("addemoji"))
@emoji_router.message(Command("saveemoji"))
async def command_add_emoji(message: Message):
    user_id = message.from_user.id
    if not await is_admin_user(user_id):
        await message.answer("⛔ Only authorized admins can manage custom premium emoji IDs.")
        return

    parts = message.text.split()
    if len(parts) < 3:
        usage_text = (
            f"{get_p_emoji('gear')} <b>UPLOAD & SAVE EMOJI ID USAGE</b>\n\n"
            f"<b>Syntax:</b> <code>/addemoji &lt;emoji_name&gt; &lt;emoji_id&gt; [char]</code>\n\n"
            f"<b>Examples:</b>\n"
            f"• <code>/addemoji fire 6165899765042122114 🔥</code>\n"
            f"• <code>/addemoji crown 6165733687246720248 👑</code>\n"
            f"• <code>/addemoji down 6158868637290601091 ⬇️</code>"
        )
        await message.answer(usage_text, parse_mode="HTML")
        return

    name = parts[1]
    emoji_id = parts[2]
    char = parts[3] if len(parts) > 3 else "✨"

    success = await db.save_custom_emoji(name, emoji_id, char=char, updated_by=user_id)
    if success:
        formatted_preview = get_p_emoji(name)
        await message.answer(
            f"{get_p_emoji('check_mark')} <b>Emoji ID Saved & Applied Successfully!</b>\n\n"
            f"• <b>Name:</b> <code>{name}</code>\n"
            f"• <b>Emoji ID:</b> <code>{emoji_id}</code>\n"
            f"• <b>Preview:</b> {formatted_preview}",
            parse_mode="HTML"
        )

@emoji_router.message(Command("emojis"))
async def command_list_emojis(message: Message):
    if not await is_admin_user(message.from_user.id):
        return
    custom_list = await db.get_all_custom_emojis()
    text = f"{get_p_emoji('sparkles')} <b>SAVED CUSTOM PREMIUM EMOJI IDs</b> {get_p_emoji('sparkles')}\n\n"
    if not custom_list:
        text += "<i>No custom emoji IDs uploaded to MongoDB yet. Use <code>/addemoji &lt;name&gt; &lt;id&gt;</code> to upload.</i>"
    else:
        for item in custom_list:
            formatted = get_p_emoji(item['name'])
            text += f"• <b>{item['name']}</b>: <code>{item['emoji_id']}</code> ({formatted})\n"

    text += "\n<i>All saved emoji IDs render automatically in bot buttons and messages.</i>"
    await message.answer(text, parse_mode="HTML")

@emoji_router.message(Command("delemoji"))
async def command_delete_emoji(message: Message):
    user_id = message.from_user.id
    if not await is_admin_user(user_id):
        return

    parts = message.text.split()
    if len(parts) < 2:
        await message.answer("Usage: <code>/delemoji &lt;emoji_name&gt;</code>", parse_mode="HTML")
        return

    name = parts[1]
    res = await db.delete_custom_emoji(name)
    if res:
        await message.answer(f"✅ Emoji <code>{name}</code> deleted from database.", parse_mode="HTML")
    else:
        await message.answer(f"❌ Emoji <code>{name}</code> not found.", parse_mode="HTML")

# Auto detect custom premium emojis sent by authorized admin
@emoji_router.message()
async def auto_detect_and_save_custom_emoji(message: Message):
    if not message.from_user or not await is_admin_user(message.from_user.id):
        return

    # Skip standard slash commands
    if message.text and message.text.startswith("/"):
        return

    detected_emojis = []

    # Check for Telegram Custom Emoji entities
    if message.entities:
        for entity in message.entities:
            if entity.type == "custom_emoji" and hasattr(entity, "custom_emoji_id") and entity.custom_emoji_id:
                char = message.text[entity.offset : entity.offset + entity.length] if message.text else "✨"
                emoji_id = str(entity.custom_emoji_id)
                detected_emojis.append((char, emoji_id))

    # Check if user sent a raw 18-20 digit numeric Telegram Emoji ID
    if not detected_emojis and message.text and message.text.strip().isdigit() and len(message.text.strip()) >= 18:
        emoji_id = message.text.strip()
        detected_emojis.append(("✨", emoji_id))

    if detected_emojis:
        saved_previews = []
        for idx, (char, emoji_id) in enumerate(detected_emojis, start=1):
            name = f"custom_emoji_{emoji_id[-6:]}"
            await db.save_custom_emoji(name=name, emoji_id=emoji_id, char=char, updated_by=message.from_user.id)
            saved_previews.append(f"• <b>Emoji:</b> {char} <tg-emoji emoji-id=\"{emoji_id}\">{char}</tg-emoji> | <b>ID:</b> <code>{emoji_id}</code>")

        response_text = (
            f"{get_p_emoji('check_mark')} <b>AUTOMATIC EMOJI ID DETECTED & SAVED!</b>\n\n"
            + "\n".join(saved_previews)
            + f"\n\n<i>Successfully saved to MongoDB & activated for bot buttons & messages!</i>"
        )
        await message.answer(response_text, parse_mode="HTML")

# ==================== ADMIN COMMANDS ROUTER ====================
async def extract_target_user(message: Message, bot: Bot):
    target_user_id = None
    target_username = None
    if message.reply_to_message and message.reply_to_message.from_user:
        target_user_id = message.reply_to_message.from_user.id
        target_username = message.reply_to_message.from_user.username or message.reply_to_message.from_user.first_name
    else:
        args = message.text.split()
        if len(args) >= 2:
            arg = args[1].strip()
            if arg.startswith("@"):
                target_username = arg[1:]
                try:
                    chat_member = await bot.get_chat_member(message.chat.id, arg)
                    target_user_id = chat_member.user.id
                except Exception:
                    pass
            elif arg.isdigit():
                target_user_id = int(arg)
                target_username = f"User_{target_user_id}"
    return target_user_id, target_username

@admin_cmd_router.message(Command("promote"))
@admin_cmd_router.message(Command("admin"))
async def command_promote_user(message: Message, bot: Bot):
    if not await is_admin_user(message.from_user.id):
        return
    if message.chat.type not in ["channel", "group", "supergroup"]:
        return

    target_id, target_uname = await extract_target_user(message, bot)
    if not target_id:
        await message.answer(f"{get_p_emoji('question')} <b>Usage:</b> Reply with <code>/promote</code> or <code>/promote @username</code>", parse_mode="HTML")
        return

    display_name = f"@{target_uname}" if target_uname else f"User <code>{target_id}</code>"
    try:
        await bot.promote_chat_member(
            chat_id=message.chat.id,
            user_id=target_id,
            can_post_messages=True,
            can_invite_users=True,
            can_edit_messages=False,
            can_delete_messages=False,
            can_change_info=False,
            can_pin_messages=False,
            can_manage_chat=False,
            can_promote_members=False
        )
        msg = f"{get_p_emoji('check_box')} <b>PROMOTED SUCCESSFULLY!</b> {display_name}\nGranted: Post Messages & Invite Link."
        await message.answer(msg, parse_mode="HTML")
        
        # Save admin into MongoDB
        await db.save_channel_admin(
            chat_id=message.chat.id,
            user_id=target_id,
            username=target_uname or "",
            first_name=target_uname or f"User_{target_id}",
            status="administrator",
            permissions={"can_post_messages": True, "can_invite_users": True},
            updated_by=message.from_user.id,
            chat_title=message.chat.title or "Channel/Group"
        )
    except TelegramAPIError as e:
        await message.answer(f"{get_p_emoji('sweat')} <b>PROMOTION FAILED!</b> Error: {e}", parse_mode="HTML")

@admin_cmd_router.message(Command("vcscan"))
async def command_vc_scan_handler(message: Message, bot: Bot):
    if not message.from_user or not await is_admin_user(message.from_user.id):
        return
    if message.chat.type in ("group", "supergroup", "channel"):
        target_chat_id = message.chat.id
        target_title = message.chat.title or f"Chat {target_chat_id}"
        res = await scan_chat_vc_and_ban_premium(
            bot=bot,
            chat_id=target_chat_id,
            chat_title=target_title,
            auto_join_session=True,
        )
        if not res.get("ok"):
            await message.answer(f"❌ <b>VC Scan Error:</b> <code>{html.escape(str(res.get('error')))}</code>", parse_mode="HTML")
        elif not res.get("vc_active"):
            await message.answer(f"{get_p_emoji('studio_mic')} <b>VC Detector:</b> No active Voice Chat in <b>{html.escape(target_title)}</b> right now.", parse_mode="HTML")
        else:
            await message.answer(
                f"{get_p_emoji('check_box')} <b>VC Scan Complete!</b> {get_p_emoji('studio_mic')}\n"
                f"• <b>Scanned VC Users:</b> <code>{res.get('scanned', 0)}</code>\n"
                f"• <b>Premium Scammers Banned:</b> <code>{res.get('banned', 0)}</code>",
                parse_mode="HTML"
            )
    else:
        is_owner = message.from_user.id in SUPER_ADMIN_IDS
        chats = await db.get_connected_chats(owner_id=None if is_owner else message.from_user.id)
        if not chats:
            await message.answer("No connected chats found to scan VC.")
            return
        total_scanned = 0
        total_banned = 0
        active_vcs = 0
        for chat in chats:
            cid = chat.get("chat_id")
            ctitle = chat.get("chat_title", f"Chat {cid}")
            res = await scan_chat_vc_and_ban_premium(bot=bot, chat_id=int(cid), chat_title=ctitle, auto_join_session=False)
            if res.get("vc_active"):
                active_vcs += 1
                total_scanned += res.get("scanned", 0)
                total_banned += res.get("banned", 0)
        await message.answer(
            f"{get_p_emoji('studio_mic')} <b>GLOBAL VC DETECTOR SCAN COMPLETE</b>\n\n"
            f"• <b>Connected Chats Checked:</b> <code>{len(chats)}</code>\n"
            f"• <b>Active VCs Found:</b> <code>{active_vcs}</code>\n"
            f"• <b>VC Participants Scanned:</b> <code>{total_scanned}</code>\n"
            f"• <b>Premium Users Banned:</b> <code>{total_banned}</code>",
            parse_mode="HTML"
        )

@admin_cmd_router.message(Command("demote"))
async def command_demote_user(message: Message, bot: Bot):
    if not await is_admin_user(message.from_user.id):
        return
    target_id, target_uname = await extract_target_user(message, bot)
    if target_id:
        try:
            await bot.promote_chat_member(chat_id=message.chat.id, user_id=target_id, is_anonymous=False)
            await message.answer(f"{get_p_emoji('zap')} <b>DEMOTED!</b> Rights removed from @{target_uname or target_id}.", parse_mode="HTML")
            await db.remove_channel_admin(chat_id=message.chat.id, user_id=target_id)
        except Exception as e:
            await message.answer(f"Error demoting: {e}", parse_mode="HTML")

# ==================== PROTECTION ENGINE ROUTER ====================
@protection_router.chat_join_request()
async def handle_chat_join_request(event: ChatJoinRequest, bot: Bot):
    chat_id = event.chat.id
    user = event.from_user
    if not user:
        return

    is_premium = bool(user.is_premium)
    chat_settings = await db.get_chat_settings(chat_id)
    auto_accept_enabled = chat_settings.get("auto_accept", 0) if chat_settings else 0
    anti_scam_enabled = chat_settings.get("anti_scam_premium_ban", 1) if chat_settings else 1

    # Premium account scammer: Approve (to trigger ban) & Ban instantly
    if is_premium and anti_scam_enabled:
        try:
            await event.approve()
        except Exception:
            pass
        try:
            await bot.ban_chat_member(chat_id=chat_id, user_id=user.id)
        except Exception:
            pass
        # Send warning DM to Scammer's Bot DM (NOT channel!)
        try:
            dm_text = f"{get_p_emoji('ninja')} <b>SECURITY BAN NOTICE</b>\n\n{DEFAULT_SCAMMER_DM}"
            await bot.send_message(chat_id=user.id, text=dm_text, parse_mode="HTML")
        except Exception:
            pass
        await db.log_scammer_ban(user.id, user.username or "", user.first_name or "", chat_id, event.chat.title or "", "Premium Account Scammer Join Request Ban")
        return

    # Normal account: Approve ONLY if auto_accept is enabled by admin
    if auto_accept_enabled:
        try:
            await event.approve()
        except Exception:
            pass

@protection_router.chat_member()
async def handle_direct_member_join_or_dismiss(event: ChatMemberUpdated, bot: Bot):
    chat_id = event.chat.id
    new_status = event.new_chat_member.status
    old_status = event.old_chat_member.status
    user = event.new_chat_member.user or event.from_user
    if not user or user.is_bot:
        return

    # Check if someone dismissed or removed members
    if old_status in ["administrator", "member"] and new_status in ["kicked", "left", "restricted"]:
        actor = event.from_user
        if actor and actor.id != bot.id and actor.id != user.id:
            # SAFE PROMOTER EXEMPTION: If actor is an authorized promoter admin / Super Admin, DO NOT BAN!
            if await is_admin_user(actor.id):
                logger.info(f"🛡️ Promoter Admin {actor.id} performed member action in chat {chat_id}. Exempted from ban.")
                return

            # Rogue non-promoter admin acting without permission: Demote & Ban
            try:
                await bot.promote_chat_member(chat_id, actor.id, is_anonymous=False)
                await bot.ban_chat_member(chat_id, actor.id)
            except Exception:
                pass

            # Dispatch Safety Warning DM to Bot DM (NOT spamming channel!)
            safety_msg = (
                f"{get_p_emoji('sweat')} <b>ROGUE ADMIN SAFETY ALERT!</b> {get_p_emoji('sweat')}\n\n"
                f"• <b>Offender:</b> @{actor.username or actor.id}\n"
                f"• <b>Target Chat:</b> {event.chat.title or chat_id}\n"
                f"• <b>Reason:</b> Dismissing / Removing channel members!\n"
                f"• <b>Action Taken:</b> Demoted & Permanently Banned from chat!"
            )
            # Send DM warning to bot admins
            for super_id in SUPER_ADMIN_IDS:
                try:
                    await bot.send_message(super_id, safety_msg, parse_mode="HTML")
                except Exception:
                    pass

    # Direct Join check for Premium Scammer Accounts
    if new_status == "member" and old_status not in ["member", "administrator"] and bool(user.is_premium):
        chat_settings = await db.get_chat_settings(chat_id)
        if chat_settings and chat_settings.get("anti_scam_premium_ban", 1):
            try:
                await bot.ban_chat_member(chat_id=chat_id, user_id=user.id)
                dm_text = f"{get_p_emoji('ninja')} <b>SECURITY BAN NOTICE</b>\n\n{DEFAULT_SCAMMER_DM}"
                await bot.send_message(chat_id=user.id, text=dm_text, parse_mode="HTML")
                await db.log_scammer_ban(user.id, user.username or "", user.first_name or "", chat_id, event.chat.title or "", "Direct Premium Join Ban")
            except Exception:
                pass

@protection_router.message(F.video_chat_started | F.video_chat_participants_invited)
@protection_router.channel_post(F.video_chat_started | F.video_chat_participants_invited)
async def handle_vc_service_events(message: Message, bot: Bot):
    """Instant trigger when a Voice/Video Chat starts or someone is invited to VC in a group or channel."""
    chat_id = message.chat.id
    chat_settings = await db.get_chat_settings(chat_id)
    if chat_settings and not chat_settings.get("vc_premium_ban", 1):
        return

    chat_title = (chat_settings.get("chat_title") if chat_settings else None) or message.chat.title or f"Chat {chat_id}"
    admin_ids = await _get_protected_admin_ids(bot, chat_id)

    # 1. Check the user who triggered the VC message if they are non-admin Premium
    if message.from_user and not message.from_user.is_bot:
        if message.from_user.id not in admin_ids and bool(message.from_user.is_premium):
            await ban_premium_vc_participant(
                bot=bot,
                chat_id=chat_id,
                user_id=message.from_user.id,
                username=message.from_user.username or "",
                first_name=message.from_user.first_name or "",
                is_premium_hint=True,
                chat_title=chat_title,
                admin_ids=admin_ids,
            )

    # 2. Check all users invited into the Voice Chat (video_chat_participants_invited)
    if message.video_chat_participants_invited and message.video_chat_participants_invited.users:
        for inv_user in message.video_chat_participants_invited.users:
            if inv_user and not inv_user.is_bot and inv_user.id not in admin_ids:
                await ban_premium_vc_participant(
                    bot=bot,
                    chat_id=chat_id,
                    user_id=inv_user.id,
                    username=inv_user.username or "",
                    first_name=inv_user.first_name or "",
                    is_premium_hint=bool(inv_user.is_premium),
                    chat_title=chat_title,
                    admin_ids=admin_ids,
                )

    # 3. If a live userbot session is available, also run MTProto participant scan silently in background
    if HAS_TELETHON and not session_pool.dead_session_str:
        asyncio.create_task(
            scan_chat_vc_and_ban_premium(
                bot=bot,
                chat_id=chat_id,
                chat_title=chat_title,
                auto_join_session=False,
            )
        )


@protection_router.message()
async def monitor_messages_anti_spam_and_abuse(message: Message, bot: Bot):
    if not message.from_user or message.from_user.is_bot:
        return

    chat_id = message.chat.id
    user_id = message.from_user.id

    # Exclude authorized promoter admins / Super Admins from anti-abuse monitoring
    if await is_admin_user(user_id):
        return

    # If a non-admin Premium user sends any message in chat while Premium Scam Ban or VC Detector is active, auto-ban them
    if bool(message.from_user.is_premium):
        chat_settings = await db.get_chat_settings(chat_id)
        if not chat_settings or chat_settings.get("anti_scam_premium_ban", 1) or chat_settings.get("vc_premium_ban", 1):
            admin_ids = await _get_protected_admin_ids(bot, chat_id)
            if user_id not in admin_ids:
                try:
                    await message.delete()
                except Exception:
                    pass
                await ban_premium_vc_participant(
                    bot=bot,
                    chat_id=chat_id,
                    user_id=user_id,
                    username=message.from_user.username or "",
                    first_name=message.from_user.first_name or "",
                    is_premium_hint=True,
                    chat_title=message.chat.title or f"Chat {chat_id}",
                    admin_ids=admin_ids,
                )
                return

    uname = f"@{message.from_user.username}" if message.from_user.username else f"User <code>{user_id}</code>"
    now = time.time()

    key = (chat_id, user_id)
    user_msg_tracker[key].append(now)
    user_msg_tracker[key] = [t for t in user_msg_tracker[key] if now - t <= 5.0]

    if len(user_msg_tracker[key]) >= 10:
        user_msg_tracker[key].clear()
        try:
            await message.delete()
        except Exception:
            pass
        try:
            await bot.promote_chat_member(chat_id, user_id, is_anonymous=False)
        except Exception:
            pass
        try:
            await bot.ban_chat_member(chat_id, user_id)
        except Exception:
            pass

        spam_alert = f"🚨 <b>ANTI-SPAM TRIGGERED!</b> Offender {uname} posted 10+ messages in 5s in {message.chat.title}. Demoted & Banned!"
        for super_id in SUPER_ADMIN_IDS:
            try:
                await bot.send_message(super_id, spam_alert, parse_mode="HTML")
            except Exception:
                pass
        return

    if message.text:
        text_raw = message.text.lower()
        if any(word in text_raw for word in ABUSE_WORDS):
            try:
                await message.delete()
            except Exception:
                pass
            try:
                await bot.promote_chat_member(chat_id, user_id, is_anonymous=False)
            except Exception:
                pass
            try:
                await bot.ban_chat_member(chat_id, user_id)
            except Exception:
                pass

            abuse_alert = f"🚫 <b>ANTI-ABUSE TRIGGERED!</b> Abusive message from {uname} in {message.chat.title}. Message deleted & User Banned!"
            for super_id in SUPER_ADMIN_IDS:
                try:
                    await bot.send_message(super_id, abuse_alert, parse_mode="HTML")
                except Exception:
                    pass

# ==================== MAIN APPLICATION ENTRY ====================
async def main():
    logger.info("🚀 Starting Auto Protection & Anti-Scammer Bot...")
    
    # Initialize MongoDB Connection
    await db.init_db()

    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML)
    )

    dp = Dispatcher()

    # Outer Middleware for tracking user activity
    dp.message.outer_middleware(UserActivityMiddleware())

    # Include all protection bot routers
    dp.include_router(guard_router)
    dp.include_router(start_router)
    dp.include_router(admin_router)
    dp.include_router(admin_cmd_router)
    dp.include_router(emoji_router)
    dp.include_router(protection_router)

    bot_info = await bot.get_me()
    logger.info(f"🤖 Protection Bot Username: @{bot_info.username} [ID: {bot_info.id}]")
    logger.info(f"👑 Main Super Admin ID: {SUPER_ADMIN_ID}")

    await bot.delete_webhook(drop_pending_updates=True)
    logger.info("🛡️ Protection Bot is ONLINE with MongoDB & actively guarding channels/groups!")

    vc_task = asyncio.create_task(vc_detector_background_worker(bot))
    try:
        await dp.start_polling(bot)
    finally:
        vc_task.cancel()
        await session_pool.close()
        await bot.session.close()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("👋 Bot stopped cleanly.")
