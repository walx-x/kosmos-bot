import asyncio
import base64
import io
import json
import os
import re
import secrets
import string
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple, Union
from urllib.parse import quote

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks
from discord.ui import Button, Modal, Select, TextInput, View

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

# --- CONFIGURATION ---
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
GITHUB_REPO = "walx-x/kosmoskeystxt"
GITHUB_BRANCH = "main"
FILE_PATH = "KosmosPaidKeys.json"
CONFIG_FILE_PATH = "KosmoConfig.json"  # stores the keylist channel + message ids

ALLOWED_USERS = ["8y.o", "kosmontop"]
VISITOR_ROLE_NAME = "Visitor"
KOSMO_MEMBER_ROLE_NAME = "Kosmo Member"
MOD_ROLE_NAME = "Mod"

BUYER_ROLE_ID = 1550217120875548722
PRO_ROLE_ID = 1550217371229098054

LOG_CHANNEL_NAME = "⮚︱logs❗"
TICKET_CATEGORY_NAME = "───🎫Tickets ───"

# Channel where "KoSMOS Security" posts the "KoSMOS HUB — Authentication" embeds
AUTH_LOG_CHANNEL_NAME = "🟢kosmoactivation"
AUTH_LOG_SCAN_LIMIT = 1000

EXPIRY_CHECK_MINUTES = 1

GITHUB_ASSETS = "https://raw.githubusercontent.com/walx-x/kosmos-bot/refs/heads/main"
LOGO_IMAGE_URL = f"{GITHUB_ASSETS}/kosmologo.png"
BANNER_IMAGE_URL = f"{GITHUB_ASSETS}/kosmobanner.png"

# Official Roblox Loadstring shown by "Get Loadstring"
ROBLOX_LOADSTRING = (
    'loadstring(game:HttpGet("https://raw.githubusercontent.com/walx-x/Kosmo/refs/heads/main/Loader.lua"))()'
)

# Files available exclusively to Pro users (stored in the kosmos-bot repo)
DOWNLOAD_REPO = "walx-x/kosmos-bot"
DOWNLOAD_BRANCH = "main"
DOWNLOAD_FILES = {
    "launcher": {"label": "launcher.exe", "path": "launcher.exe", "emoji": "🚀"},
    "zip": {"label": "KosmoLauncher.zip", "path": "KosmoLauncher.zip", "emoji": "📦"},
}
MAX_DM_FILE_BYTES = 9 * 1024 * 1024


# --- DURATION PARSER & HELPERS ---
class DurationError(Exception):
    pass


def normalize_rank(rank: Optional[str]) -> str:
    r = (rank or "").strip().lower()
    if r == "pro":
        return "Pro"
    return "Standard"


def parse_duration(text: str):
    """Parse duration strings: m (minutes), h (hours), d (days), w (weeks), mo (months), y (years), lt (lifetime)."""
    text = (text or "").strip().lower()
    if text in ("lt", "lifetime", "inf", "forever"):
        return "Lifetime", None

    match = re.match(r"^(\d+)\s*([a-z]+)$", text)
    if not match:
        raise DurationError(
            "Invalid duration format. Use: 5m (minutes), 1h (hours), 7d (days), 1mo (months), 1y (years), lt (lifetime)."
        )

    val = int(match.group(1))
    unit = match.group(2)
    now = datetime.now(timezone.utc)

    if unit in ("m", "min", "mins", "minute", "minutes"):
        label = f"{val} Minute{'s' if val > 1 else ''}"
        expires_at = now + timedelta(minutes=val)
    elif unit in ("h", "hr", "hrs", "hour", "hours"):
        label = f"{val} Hour{'s' if val > 1 else ''}"
        expires_at = now + timedelta(hours=val)
    elif unit in ("d", "day", "days"):
        label = f"{val} Day{'s' if val > 1 else ''}"
        expires_at = now + timedelta(days=val)
    elif unit in ("w", "wk", "wks", "week", "weeks"):
        label = f"{val} Week{'s' if val > 1 else ''}"
        expires_at = now + timedelta(weeks=val)
    elif unit in ("mo", "mon", "month", "months"):
        label = f"{val} Month{'s' if val > 1 else ''}"
        expires_at = now + timedelta(days=val * 30)
    elif unit in ("y", "yr", "yrs", "year", "years"):
        label = f"{val} Year{'s' if val > 1 else ''}"
        expires_at = now + timedelta(days=val * 365)
    else:
        raise DurationError(
            f"Unknown unit '{unit}'. Available units: m, h, d, w, mo, y, lt."
        )

    return label, expires_at


def describe_duration(label: str) -> str:
    return label if label else "Custom"


def is_expired(entry: dict, now_ts: float) -> bool:
    if not isinstance(entry, dict):
        return False
    ts = entry.get("expires_ts")
    if ts is None:
        return False
    return now_ts >= ts


def is_hwid_bound(entry: dict) -> bool:
    if not isinstance(entry, dict):
        return False
    bound_flag = str(entry.get("hwid_bound", "")).strip().lower()
    hwid_val = str(entry.get("hwid") or "").strip()
    return bound_flag == "yes" or bool(hwid_val)


# --- BOT CLASS & PERSISTENT HOOK ---
class KosmoBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        super().__init__(command_prefix="!", intents=intents)
        self.http_session: Optional[aiohttp.ClientSession] = None

    async def setup_hook(self):
        self.http_session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))

        self.add_view(TicketPanelView())
        self.add_view(SupportPanelView())
        self.add_view(TicketControlView())
        self.add_view(KeyManagementView())
        self.add_view(UserDashboardView())

        try:
            synced = await self.tree.sync()
            print(f"[SLASH] Synced {len(synced)} slash commands")
        except Exception as e:
            print(f"[SLASH ERROR] Could not sync slash commands: {e}")

        expire_keys_loop.change_interval(minutes=EXPIRY_CHECK_MINUTES)
        expire_keys_loop.start()

    async def close(self):
        expire_keys_loop.cancel()
        if self.http_session and not self.http_session.closed:
            await self.http_session.close()
        await super().close()

    async def on_ready(self):
        print(f"[READY] Logged in as {self.user} ({self.user.id})")
        request_keylist_refresh()


bot = KosmoBot()


# --- PERMISSIONS ---
def is_staff_user(user) -> bool:
    return user.name in ALLOWED_USERS


def staff_only():
    async def predicate(ctx: commands.Context) -> bool:
        if not is_staff_user(ctx.author):
            raise commands.CheckFailure("You do not have permission to use this command!")
        return True

    return commands.check(predicate)


@bot.event
async def on_command_error(ctx: commands.Context, error: Exception):
    if isinstance(error, commands.CommandNotFound):
        return
    error = getattr(error, "original", error)

    if isinstance(error, commands.CheckFailure):
        message = f"❌ {error}" if str(error) else "❌ You do not have permission to use this command!"
    elif isinstance(error, commands.MissingRequiredArgument):
        message = f"❌ Missing argument: {error.param.name}. Usage: /{ctx.command.qualified_name}"
    elif isinstance(error, (commands.BadArgument, commands.BadUnionArgument)):
        message = f"❌ Invalid argument. Usage: !{ctx.command.qualified_name} {ctx.command.signature}"
    elif isinstance(error, GitHubError):
        message = f"❌ GitHub error: {error}"
    else:
        print(f"[COMMAND ERROR] {ctx.command}: {error!r}")
        message = "❌ Something went wrong. Please check the logs."

    try:
        await ctx.send(message, ephemeral=True, delete_after=None if ctx.interaction else 8)
    except Exception:
        pass


# --- AUTOMATIC ROLE MANAGEMENT (1 DISCORD PER KEY & AUTO SYNC) ---
async def sync_member_roles(
    member: discord.Member, keys_data: Optional[dict] = None
) -> Tuple[List[str], List[str]]:
    """Sync Buyer (1550217120875548722) & Pro (1550217371229098054) roles strictly from active linked keys."""
    if keys_data is None:
        keys_data = await read_keys()

    user_keys = get_user_keys(keys_data, member.id)
    has_active_key = len(user_keys) > 0
    has_pro_key = any(normalize_rank(v.get("rank")) == "Pro" for v in user_keys.values())

    guild = member.guild
    buyer_role = guild.get_role(BUYER_ROLE_ID)
    pro_role = guild.get_role(PRO_ROLE_ID)
    kosmo_member_role = discord.utils.find(
        lambda r: r.name.lower() == KOSMO_MEMBER_ROLE_NAME.lower(), guild.roles
    )
    visitor_role = discord.utils.find(
        lambda r: r.name.lower() == VISITOR_ROLE_NAME.lower(), guild.roles
    )

    roles_to_add: List[discord.Role] = []
    roles_to_remove: List[discord.Role] = []

    if has_active_key:
        if buyer_role and buyer_role not in member.roles:
            roles_to_add.append(buyer_role)
        if kosmo_member_role and kosmo_member_role not in member.roles:
            roles_to_add.append(kosmo_member_role)

        if has_pro_key:
            if pro_role and pro_role not in member.roles:
                roles_to_add.append(pro_role)
        else:
            if pro_role and pro_role in member.roles:
                roles_to_remove.append(pro_role)

        if visitor_role and visitor_role in member.roles:
            roles_to_remove.append(visitor_role)
    else:
        if not is_staff_user(member):
            if buyer_role and buyer_role in member.roles:
                roles_to_remove.append(buyer_role)
            if pro_role and pro_role in member.roles:
                roles_to_remove.append(pro_role)
            if kosmo_member_role and kosmo_member_role in member.roles:
                roles_to_remove.append(kosmo_member_role)

    added_names = [r.name for r in roles_to_add]
    removed_names = [r.name for r in roles_to_remove]

    if roles_to_add:
        await member.add_roles(*roles_to_add, reason="KoSMO Automatic Key Role Sync")
    if roles_to_remove:
        await member.remove_roles(*roles_to_remove, reason="KoSMO Automatic Key Role Sync")

    return added_names, removed_names


async def sync_user_roles_across_guilds(
    user_id: int, keys_data: Optional[dict] = None
) -> Tuple[List[str], List[str]]:
    """Find the Discord user across all connected guilds and sync their Buyer/Pro roles."""
    if keys_data is None:
        keys_data = await read_keys()

    all_added: List[str] = []
    all_removed: List[str] = []

    for guild in bot.guilds:
        member = guild.get_member(int(user_id))
        if member is None:
            try:
                member = await guild.fetch_member(int(user_id))
            except (discord.NotFound, discord.HTTPException):
                member = None
        if member is not None:
            try:
                added, removed = await sync_member_roles(member, keys_data)
                all_added.extend(added)
                all_removed.extend(removed)
            except discord.Forbidden:
                print(f"[ROLE ERROR] Missing permissions to edit roles for {member} in {guild.name}")
            except Exception as e:
                print(f"[ROLE SYNC ERROR] {e}")

    return all_added, all_removed


@bot.event
async def on_member_update(before: discord.Member, after: discord.Member):
    if before.roles == after.roles or after.bot:
        return

    before_ids = {r.id for r in before.roles}
    after_ids = {r.id for r in after.roles}
    gained_ids = after_ids - before_ids

    has_visitor = any(role.name.lower() == VISITOR_ROLE_NAME.lower() for role in after.roles)
    has_customer_role = (
        BUYER_ROLE_ID in after_ids
        or PRO_ROLE_ID in after_ids
        or any(role.name.lower() == KOSMO_MEMBER_ROLE_NAME.lower() for role in after.roles)
    )

    if has_visitor and has_customer_role:
        visitor_role = discord.utils.find(
            lambda r: r.name.lower() == VISITOR_ROLE_NAME.lower(), after.guild.roles
        )
        if visitor_role:
            try:
                await after.remove_roles(visitor_role, reason="Customer role assigned")
            except Exception as e:
                print(f"[ROLE ERROR] {e}")

    # Enforce 1 Discord per active key: strip Buyer/Pro if assigned without an active linked key
    if (BUYER_ROLE_ID in gained_ids or PRO_ROLE_ID in gained_ids) and not is_staff_user(after):
        try:
            keys_data = await read_keys(max_age=2)
            user_keys = get_user_keys(keys_data, after.id)
            if not user_keys:
                await sync_member_roles(after, keys_data)
        except Exception as e:
            print(f"[ROLE GUARD ERROR] {e}")


# --- ASYNC GITHUB HELPERS ---
class GitHubError(Exception):
    pass


_keys_lock = asyncio.Lock()
_read_cache = {"data": None, "time": 0.0}


def _github_url(path: str) -> str:
    return f"https://api.github.com/repos/{GITHUB_REPO}/contents/{path}"


def _github_headers():
    if not GITHUB_TOKEN:
        raise GitHubError("GITHUB_TOKEN is not set")
    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
    }


async def _fetch_json(path: str):
    try:
        async with bot.http_session.get(
            _github_url(path), headers=_github_headers(), params={"ref": GITHUB_BRANCH}
        ) as res:
            if res.status == 200:
                data = await res.json()
                raw = base64.b64decode(data["content"]).decode("utf-8")
                try:
                    content = json.loads(raw) if raw.strip() else {}
                except json.JSONDecodeError:
                    raise GitHubError(f"{path} is not valid JSON, refusing to overwrite it")
                if not isinstance(content, dict):
                    raise GitHubError(f"{path} has an unexpected format")
                return content, data["sha"]
            if res.status == 404:
                return {}, None
            raise GitHubError(f"GET returned HTTP {res.status}")
    except aiohttp.ClientError as e:
        raise GitHubError(f"network error ({e})")
    except asyncio.TimeoutError:
        raise GitHubError("GitHub timed out")


async def _put_json(path: str, content, sha):
    payload = {
        "message": "Updated database via Discord Bot",
        "content": base64.b64encode(json.dumps(content, indent=4).encode("utf-8")).decode("utf-8"),
        "branch": GITHUB_BRANCH,
    }
    if sha:
        payload["sha"] = sha

    try:
        async with bot.http_session.put(
            _github_url(path), json=payload, headers=_github_headers()
        ) as res:
            return res.status
    except (aiohttp.ClientError, asyncio.TimeoutError) as e:
        raise GitHubError(f"network error ({e})")


async def _fetch_keys():
    return await _fetch_json(FILE_PATH)


async def read_keys(max_age: float = 0.0):
    now = asyncio.get_running_loop().time()
    if max_age and _read_cache["data"] is not None and now - _read_cache["time"] < max_age:
        return _read_cache["data"]
    keys, _ = await _fetch_keys()
    _read_cache["data"], _read_cache["time"] = keys, now
    return keys


async def modify_json(path: str, mutator):
    async with _keys_lock:
        for _ in range(3):
            content, sha = await _fetch_json(path)
            changed, result = mutator(content)
            if not changed:
                return result
            status = await _put_json(path, content, sha)
            if status in (200, 201):
                if path == FILE_PATH:
                    _read_cache["data"] = None
                return result
            if status not in (409, 422):
                raise GitHubError(f"PUT returned HTTP {status}")
        raise GitHubError("the file kept changing, please try again")


async def modify_keys(mutator):
    return await modify_json(FILE_PATH, mutator)


# --- KEY & HWID HELPERS ---
def generate_key_string(existing) -> str:
    chars = string.ascii_uppercase + string.digits
    while True:
        key = f"KoSMO-{''.join(secrets.choice(chars) for _ in range(4))}-{''.join(secrets.choice(chars) for _ in range(4))}"
        if key not in existing:
            return key


async def create_key(
    duration_text: str,
    rank: str = "Standard",
    owner: Union[discord.abc.User, str, None] = None,
):
    """Create a key with custom duration and plan (Standard or Pro) and auto-assign Discord roles if owner is set."""
    label, expires_at = parse_duration(duration_text)
    clean_rank = normalize_rank(rank)

    owner_id = getattr(owner, "id", None)
    if owner is None:
        owner_name = None
    elif hasattr(owner, "name"):
        owner_name = owner.name
    else:
        owner_name = str(owner)

    def mutator(keys):
        key = generate_key_string(keys)
        keys[key] = {
            "hwid": None,
            "hwid_bound": "no",
            "used": False,
            "rank": clean_rank,
            "duration": label,
            "owner_id": owner_id,
            "owner_name": owner_name,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "expires_at": expires_at.isoformat(timespec="seconds") if expires_at else None,
            "expires_ts": int(expires_at.timestamp()) if expires_at else None,
        }
        return True, key

    key = await modify_keys(mutator)
    request_keylist_refresh()
    if owner_id:
        await sync_user_roles_across_guilds(int(owner_id))
        if clean_rank == "Pro":
            schedule_autofile(int(owner_id), clean_rank)
    return key, label, expires_at


async def bind_hwid_to_key(
    license_key: str, hwid: str, roblox_username: Optional[str] = None
) -> str:
    """Bind HWID to key on GitHub when injected. Sets used=True and hwid_bound='yes'."""
    license_key = (license_key or "").strip()
    hwid = (hwid or "").strip()
    if not license_key or not hwid:
        return "invalid"

    def mutator(keys):
        if license_key not in keys or not isinstance(keys[license_key], dict):
            return False, "not_found"

        entry = keys[license_key]
        existing_hwid = str(entry.get("hwid") or "").strip()
        changed = False

        if not existing_hwid:
            entry["hwid"] = hwid
            entry["hwid_bound"] = "yes"
            entry["used"] = True
            entry["bound_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            changed = True
            status = "bound"
        elif existing_hwid == hwid:
            if entry.get("hwid_bound") != "yes" or not entry.get("used"):
                entry["hwid_bound"] = "yes"
                entry["used"] = True
                changed = True
            status = "already_same"
        else:
            status = "mismatch"

        if roblox_username:
            usernames = list(entry.get("roblox_usernames") or [])
            if not any(u.lower() == roblox_username.lower() for u in usernames):
                usernames.append(roblox_username)
                entry["roblox_usernames"] = usernames
                entry["roblox_username"] = roblox_username
                changed = True

        return changed, status

    return await modify_keys(mutator)


async def reset_key_hwid(license_key: str) -> str:
    """Reset HWID for a given key on GitHub."""
    license_key = (license_key or "").strip()

    def mutator(keys):
        if license_key not in keys or not isinstance(keys[license_key], dict):
            return False, "not_found"

        entry = keys[license_key]
        if not is_hwid_bound(entry) and not entry.get("used"):
            return False, "already_reset"

        entry["hwid"] = None
        entry["hwid_bound"] = "no"
        entry["used"] = False
        entry["last_reset_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return True, "reset"

    return await modify_keys(mutator)


def expiry_text(entry: dict, style: str = "R") -> str:
    ts = entry.get("expires_ts") if isinstance(entry, dict) else None
    return "♾️ Lifetime" if ts is None else f"⏳ <t:{int(ts)}:{style}>"


async def purge_expired():
    def mutator(keys):
        now_ts = datetime.now(timezone.utc).timestamp()
        expired_items = []
        for k, v in list(keys.items()):
            if is_expired(v, now_ts):
                owner_id = v.get("owner_id") if isinstance(v, dict) else None
                expired_items.append((k, owner_id))
                del keys[k]
        return bool(expired_items), expired_items

    return await modify_keys(mutator)


async def send_to_log_channels(embed: discord.Embed):
    for guild in bot.guilds:
        channel = discord.utils.get(guild.text_channels, name=LOG_CHANNEL_NAME)
        if channel:
            try:
                await channel.send(embed=embed)
            except Exception as e:
                print(f"[LOG ERROR] {e}")


async def dm_creator(
    creator: discord.abc.User,
    target: Union[discord.abc.User, str, None],
    key: str,
    rank: str,
    label: str,
    expires_at: Optional[datetime],
):
    if isinstance(target, str):
        target_text = target
    elif target is not None:
        target_text = f"{target.mention} (`{target.name}`)"
    else:
        target_text = "— (unlinked)"

    embed = discord.Embed(
        title="🔑 Key Created",
        description="A new key has been added to the database.",
        color=discord.Color.purple(),
    )
    embed.add_field(name="🔑 Key", value=f"`{key}`", inline=False)
    embed.add_field(name="👤 For", value=target_text, inline=False)
    embed.add_field(name="👑 Plan", value=f"**{rank}**", inline=True)
    embed.add_field(
        name="⏳ Duration",
        value="♾️ **Lifetime**"
        if expires_at is None
        else f"**{describe_duration(label)}**\nExpires <t:{int(expires_at.timestamp())}:R>",
        inline=True,
    )
    embed.set_footer(text="KoSMO Hub • Key Database")
    try:
        await creator.send(embed=embed)
    except Exception as e:
        print(f"[DM CREATOR ERROR] {e}")


@tasks.loop(minutes=1)
async def expire_keys_loop():
    try:
        removed_items = await purge_expired()
    except Exception as e:
        print(f"[EXPIRY ERROR] {e!r}")
        return
    if removed_items:
        removed_keys = [k for k, _ in removed_items]
        owner_ids = {int(oid) for _, oid in removed_items if oid}

        keys_data = await read_keys()
        for oid in owner_ids:
            await sync_user_roles_across_guilds(oid, keys_data)

        print(f"[EXPIRY] Removed {len(removed_keys)} expired key(s): {', '.join(removed_keys)}")
        embed = discord.Embed(
            title="⌛ Expired Keys Removed",
            description="\n".join(f"`{k}`" for k in removed_keys[:50])
            + (f"\n…and {len(removed_keys) - 50} more" if len(removed_keys) > 50 else ""),
            color=discord.Color.orange(),
        )
        await send_to_log_channels(embed)
        request_keylist_refresh()


@expire_keys_loop.before_loop
async def _before_expire_loop():
    await bot.wait_until_ready()


# --- LIVE KEY DATABASE & AUTH LOG LISTENER ---
_keylist_lock = asyncio.Lock()
_bg_tasks: set = set()
_known_auth_pairs: set = set()


def _clean_field(value: str) -> str:
    return (value or "").replace("`", "").strip()


def extract_auth_fields(embed: discord.Embed):
    """Return (license_key, roblox_username, hwid) from 'KoSMOS HUB — Authentication' embed."""
    fields = {f.name.strip().lower(): _clean_field(f.value) for f in embed.fields}
    return (
        fields.get("license key"),
        fields.get("roblox username"),
        fields.get("hwid"),
    )


async def get_roblox_usernames(guild: discord.Guild) -> Dict[str, List[str]]:
    result: Dict[str, List[str]] = {}
    channel = discord.utils.get(guild.text_channels, name=AUTH_LOG_CHANNEL_NAME)
    if not channel:
        return result
    try:
        async for message in channel.history(limit=AUTH_LOG_SCAN_LIMIT, oldest_first=False):
            for embed in message.embeds:
                key, username, _ = extract_auth_fields(embed)
                if key and username:
                    result.setdefault(key, []).append(username)
    except Exception as e:
        print(f"[AUTH LOG SCAN ERROR] {e}")
    return result


def unique_usernames(names: List[str]) -> List[str]:
    seen, out = set(), []
    for n in names:
        low = n.lower()
        if low not in seen:
            seen.add(low)
            out.append(n)
    return out


def owner_text(entry: dict) -> str:
    if entry.get("owner_id"):
        return f"<@{entry['owner_id']}>"
    if entry.get("owner_name"):
        return f"`{entry['owner_name']}`"
    return "—"


def build_keylist_embeds(keys: dict, roblox_map: Dict[str, List[str]]) -> List[discord.Embed]:
    title = "🗂️ KoSMO Key Database"
    now = datetime.now(timezone.utc)

    if not keys:
        embed = discord.Embed(
            title=title, description="*No keys currently saved.*", color=discord.Color.purple()
        )
        embed.set_footer(text="Total keys: 0")
        embed.timestamp = now
        return [embed]

    blocks = []
    for k, v in keys.items():
        v = v if isinstance(v, dict) else {}
        hwid_status = "🔒 HWID: Yes" if is_hwid_bound(v) else "🔓 HWID: No"
        status = "🔴 Used" if v.get("used") else "🟢 Available"
        rank = normalize_rank(v.get("rank", "Standard"))

        names = list(roblox_map.get(k, []))
        if v.get("roblox_username"):
            names.append(str(v["roblox_username"]))
        for extra in v.get("roblox_usernames", []) or []:
            names.append(str(extra))
        names = unique_usernames(names)
        roblox = ", ".join(f"`{n}`" for n in names) if names else "—"

        blocks.append(
            f"`{k}` | 👑 **{rank}** | {status} | {hwid_status} | {expiry_text(v)}\n"
            f"↳ 👤 {owner_text(v)} | 🎮 {roblox}"
        )

    chunks, current, size = [], [], 0
    for block in blocks:
        if size + len(block) + 2 > 3800 and current:
            chunks.append(current)
            current, size = [], 0
        current.append(block)
        size += len(block) + 2
    chunks.append(current)

    embeds = []
    for i, chunk in enumerate(chunks):
        embed = discord.Embed(
            title=title if i == 0 else f"{title} (page {i + 1})",
            description="\n\n".join(chunk),
            color=discord.Color.purple(),
        )
        embed.set_footer(text=f"Total keys: {len(keys)} • Updated")
        embed.timestamp = now
        embeds.append(embed)
    return embeds


async def refresh_keylist():
    async with _keylist_lock:
        cfg, _ = await _fetch_json(CONFIG_FILE_PATH)
        channel_id = cfg.get("keylist_channel_id")
        if not channel_id:
            return
        channel = bot.get_channel(int(channel_id))
        if not isinstance(channel, discord.TextChannel):
            print("[KEYLIST] Configured channel not found, run /keylist_channel again")
            return

        keys = await read_keys()
        roblox_map = await get_roblox_usernames(channel.guild)
        embeds = build_keylist_embeds(keys, roblox_map)

        old_ids = list(cfg.get("keylist_message_ids", []))
        new_ids = []
        for i, embed in enumerate(embeds):
            msg = None
            if i < len(old_ids):
                try:
                    msg = await channel.fetch_message(int(old_ids[i]))
                    old_desc = msg.embeds[0].description if msg.embeds else None
                    if old_desc != embed.description or (
                        msg.embeds and msg.embeds[0].footer.text != embed.footer.text
                    ):
                        await msg.edit(embed=embed)
                except discord.NotFound:
                    msg = None
            if msg is None:
                msg = await channel.send(embed=embed)
            new_ids.append(msg.id)

        for extra_id in old_ids[len(embeds):]:
            try:
                extra = await channel.fetch_message(int(extra_id))
                await extra.delete()
            except Exception:
                pass

        if new_ids != old_ids:

            def mutator(c):
                c["keylist_message_ids"] = new_ids
                return True, True

            await modify_json(CONFIG_FILE_PATH, mutator)


async def _safe_refresh():
    try:
        await refresh_keylist()
    except Exception as e:
        print(f"[KEYLIST ERROR] {e!r}")


def request_keylist_refresh():
    try:
        task = asyncio.get_running_loop().create_task(_safe_refresh())
    except RuntimeError:
        return
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)


@bot.listen("on_message")
async def auth_log_listener(message: discord.Message):
    """When a new auth log arrives from Roblox, bind HWID ('yes') on GitHub and update keylist."""
    if not message.guild or not message.embeds:
        return
    if getattr(message.channel, "name", None) != AUTH_LOG_CHANNEL_NAME:
        return

    updated_any = False
    for embed in message.embeds:
        key, username, hwid = extract_auth_fields(embed)
        if not key:
            continue

        if hwid:
            try:
                bind_res = await bind_hwid_to_key(key, hwid, username)
                if bind_res == "bound":
                    updated_any = True
                    log_embed = discord.Embed(
                        title="🔒 HWID Bound to Key",
                        description=(
                            f"**Key:** `{key}`\n"
                            f"**HWID:** `{hwid}`\n"
                            f"**HWID Status:** `yes`\n"
                            f"**Roblox User:** `{username or 'Unknown'}`"
                        ),
                        color=discord.Color.green(),
                    )
                    await send_to_log_channels(log_embed)
            except GitHubError as e:
                print(f"[HWID BIND ERROR] {e}")

        if username:
            pair = (key, username.lower())
            if pair not in _known_auth_pairs:
                _known_auth_pairs.add(pair)
                updated_any = True

    if updated_any:
        request_keylist_refresh()


# --- PRO-ONLY FILE DOWNLOADS (/file, /autofile, & Panel Button) ---
def download_url(path: str) -> str:
    return f"https://raw.githubusercontent.com/{DOWNLOAD_REPO}/refs/heads/{DOWNLOAD_BRANCH}/{quote(path)}"


async def fetch_file_bytes(path: str) -> Optional[bytes]:
    timeout = aiohttp.ClientTimeout(total=60)
    attempts = [(download_url(path), {}, {})]
    if GITHUB_TOKEN:
        attempts.append(
            (
                f"https://api.github.com/repos/{DOWNLOAD_REPO}/contents/{quote(path)}",
                {**_github_headers(), "Accept": "application/vnd.github.raw"},
                {"ref": DOWNLOAD_BRANCH},
            )
        )
    for url, headers, params in attempts:
        try:
            async with bot.http_session.get(
                url, headers=headers, params=params, timeout=timeout
            ) as res:
                if res.status != 200:
                    continue
                if res.content_length and res.content_length > MAX_DM_FILE_BYTES:
                    return None
                data = await res.read()
                return data if len(data) <= MAX_DM_FILE_BYTES else None
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            print(f"[FILE FETCH ERROR] {e!r}")
    return None


async def send_file_dm(user: discord.abc.User, file_key: str, method: str = "link") -> str:
    info = DOWNLOAD_FILES[file_key]
    url = download_url(info["path"])

    embed = discord.Embed(
        title=f"{info['emoji']} Pro Download — {info['label']}",
        description="Your Pro download is ready. Use the button below to get the file.",
        color=discord.Color.purple(),
    )
    embed.set_thumbnail(url=LOGO_IMAGE_URL)
    embed.set_footer(text="KoSMO Hub • Pro Exclusive Download")

    view = View()
    view.add_item(Button(label="Download", style=discord.ButtonStyle.link, url=url, emoji="⬇️"))

    kwargs = {"embed": embed, "view": view}
    sent_as = "link"
    if method == "file":
        data = await fetch_file_bytes(info["path"])
        if data:
            kwargs["file"] = discord.File(io.BytesIO(data), filename=info["path"])
            sent_as = "file"

    await user.send(**kwargs)
    return sent_as


async def get_user_by_id(user_id: int) -> Optional[discord.User]:
    user = bot.get_user(int(user_id))
    if user:
        return user
    try:
        return await bot.fetch_user(int(user_id))
    except discord.HTTPException:
        return None


async def broadcast_pro_file(file_key: str, method: str):
    """Send the file exclusively to every Pro key owner (one DM per person)."""
    keys = await read_keys()
    now_ts = datetime.now(timezone.utc).timestamp()
    owner_ids = {
        int(v["owner_id"])
        for v in keys.values()
        if isinstance(v, dict)
        and v.get("owner_id")
        and not is_expired(v, now_ts)
        and normalize_rank(v.get("rank")) == "Pro"
    }
    sent = failed = 0
    for uid in owner_ids:
        user = await get_user_by_id(uid)
        try:
            if user is None:
                raise ValueError("User not found")
            await send_file_dm(user, file_key, method)
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(1)
    return sent, failed


async def _autofile_task(owner_id: int, rank: str):
    try:
        if normalize_rank(rank) != "Pro":
            return
        cfg, _ = await _fetch_json(CONFIG_FILE_PATH)
        file_key = cfg.get("autofile_file")
        if file_key not in DOWNLOAD_FILES:
            return
        user = await get_user_by_id(owner_id)
        if user:
            await send_file_dm(user, file_key, cfg.get("autofile_method", "link"))
    except Exception as e:
        print(f"[AUTOFILE ERROR] {e!r}")


def schedule_autofile(owner_id: int, rank: str):
    """If /autofile is enabled, automatically DM the file to new Pro key owners."""
    if normalize_rank(rank) != "Pro":
        return
    try:
        task = asyncio.get_running_loop().create_task(_autofile_task(owner_id, rank))
    except RuntimeError:
        return
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)


# --- USER DASHBOARD PANEL (GET LOADSTRING | GET FILE | RESET HWID | REDEEM ROLES) ---
def get_user_keys(keys_data: dict, user_id: int) -> Dict[str, dict]:
    now_ts = datetime.now(timezone.utc).timestamp()
    found = {}
    for k, v in keys_data.items():
        if not isinstance(v, dict):
            continue
        if is_expired(v, now_ts):
            continue
        if str(v.get("owner_id") or "") == str(user_id):
            found[k] = v
    return found


def user_has_pro(user: discord.abc.User, keys_data: dict) -> bool:
    if is_staff_user(user):
        return True
    user_keys = get_user_keys(keys_data, user.id)
    if any(normalize_rank(v.get("rank")) == "Pro" for v in user_keys.values()):
        return True
    if isinstance(user, discord.Member):
        if any(r.id == PRO_ROLE_ID or r.name.strip().lower() == "pro" for r in user.roles):
            return True
    return False


class ResetHwidSelect(Select):
    def __init__(self, user_keys: Dict[str, dict]):
        options = [
            discord.SelectOption(
                label=k,
                value=k,
                description=f"{normalize_rank(v.get('rank'))} • HWID: {'Yes' if is_hwid_bound(v) else 'No'}",
            )
            for k, v in list(user_keys.items())[:25]
        ]
        super().__init__(placeholder="Select the key to reset HWID...", options=options)

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        selected_key = self.values[0]
        try:
            res = await reset_key_hwid(selected_key)
        except GitHubError as e:
            await interaction.followup.send(f"❌ GitHub error: {e}", ephemeral=True)
            return

        if res == "reset":
            request_keylist_refresh()
            log_embed = discord.Embed(
                title="🔄 User HWID Reset",
                description=f"**User:** {interaction.user.mention} (`{interaction.user.name}`)\n**Key:** `{selected_key}`",
                color=discord.Color.blue(),
            )
            await send_to_log_channels(log_embed)
            await interaction.followup.send(
                f"✅ HWID successfully reset for `{selected_key}`!\nYour next injection will bind to your new device.",
                ephemeral=True,
            )
        elif res == "already_reset":
            await interaction.followup.send(
                f"ℹ️ Key `{selected_key}` does not have an HWID bound yet.", ephemeral=True
            )
        else:
            await interaction.followup.send("❌ Key not found.", ephemeral=True)


class RedeemKeyModal(Modal, title="Redeem Your License Key"):
    key_input = TextInput(
        label="License Key",
        placeholder="KoSMO-XXXX-XXXX",
        min_length=6,
        max_length=40,
    )

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        entered_key = self.key_input.value.strip()

        def mutator(keys):
            if entered_key not in keys or not isinstance(keys[entered_key], dict):
                return False, ("not_found", None)
            entry = keys[entered_key]
            now_ts = datetime.now(timezone.utc).timestamp()
            if is_expired(entry, now_ts):
                return False, ("expired", None)

            existing_owner = entry.get("owner_id")
            if existing_owner and str(existing_owner) != str(interaction.user.id):
                return False, ("taken", None)

            entry["owner_id"] = interaction.user.id
            entry["owner_name"] = interaction.user.name
            return True, ("ok", normalize_rank(entry.get("rank")))

        try:
            status, rank = await modify_keys(mutator)
        except GitHubError as e:
            await interaction.followup.send(f"❌ GitHub error: {e}", ephemeral=True)
            return

        if status == "not_found":
            await interaction.followup.send("❌ Invalid or non-existent key!", ephemeral=True)
            return
        if status == "expired":
            await interaction.followup.send("❌ This key has expired.", ephemeral=True)
            return
        if status == "taken":
            await interaction.followup.send(
                "❌ This key is already linked to another Discord account! Only 1 Discord account at a time can hold the Buyer role for a key.",
                ephemeral=True,
            )
            return

        request_keylist_refresh()
        if rank == "Pro":
            schedule_autofile(interaction.user.id, rank)

        added, _ = await sync_user_roles_across_guilds(interaction.user.id)
        if added:
            roles_msg = f"Assigned roles: {', '.join(f'**{r}**' for r in added)}"
        else:
            roles_msg = "Your **Buyer** role is active!"

        await interaction.followup.send(
            f"✅ Key `{entered_key}` (**{rank}**) linked to your Discord!\n{roles_msg}",
            ephemeral=True,
        )


class UserDashboardView(View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Get Loadstring",
        style=discord.ButtonStyle.blurple,
        custom_id="btn_panel_get_loadstring",
        emoji="📜",
    )
    async def get_loadstring_button(self, interaction: discord.Interaction, button: Button):
        await interaction.response.defer(ephemeral=True)
        try:
            keys_data = await read_keys(max_age=5)
        except GitHubError as e:
            await interaction.followup.send(f"❌ GitHub error: {e}", ephemeral=True)
            return

        user_keys = get_user_keys(keys_data, interaction.user.id)
        has_buyer_role = isinstance(interaction.user, discord.Member) and any(
            r.id in (BUYER_ROLE_ID, PRO_ROLE_ID)
            or r.name.lower() in (KOSMO_MEMBER_ROLE_NAME.lower(), "standard", "pro")
            for r in interaction.user.roles
        )

        if not user_keys and not has_buyer_role and not is_staff_user(interaction.user):
            await interaction.followup.send(
                "❌ You don't have an active license key! Purchase **Standard ($4)** or **Pro ($10)** to get access.",
                ephemeral=True,
            )
            return

        embed = discord.Embed(
            title="📜 Official Loadstring",
            description=(
                "Copy and execute the script below in your Roblox executor:\n"
                f"```lua\n{ROBLOX_LOADSTRING}\n```"
            ),
            color=discord.Color.blurple(),
        )
        if user_keys:
            lines = []
            for k, v in user_keys.items():
                rk = normalize_rank(v.get("rank"))
                hw = "🔒 Bound (`Yes`)" if is_hwid_bound(v) else "🔓 Unbound (`No`)"
                lines.append(f"`{k}` — **{rk}** • {hw}")
            embed.add_field(name="🔑 Your License Key(s)", value="\n".join(lines), inline=False)

        embed.set_footer(text="Auto-login activates automatically once your HWID is bound")
        await interaction.followup.send(embed=embed, ephemeral=True)

    @discord.ui.button(
        label="Get File",
        style=discord.ButtonStyle.primary,
        custom_id="btn_panel_get_file",
        emoji="📦",
    )
    async def get_file_button(self, interaction: discord.Interaction, button: Button):
        await interaction.response.defer(ephemeral=True)
        try:
            keys_data = await read_keys(max_age=5)
        except GitHubError as e:
            await interaction.followup.send(f"❌ GitHub error: {e}", ephemeral=True)
            return

        if not user_has_pro(interaction.user, keys_data):
            await interaction.followup.send(
                "❌ File downloads are exclusive to **Pro ($10 Lifetime)** subscribers!",
                ephemeral=True,
            )
            return

        embed = discord.Embed(
            title="📦 Pro Exclusive Files",
            description="Select a file below to download it directly:",
            color=discord.Color.purple(),
        )
        embed.set_thumbnail(url=LOGO_IMAGE_URL)
        embed.set_footer(text="Pro Subscription • Exclusive Downloads")

        download_view = View()
        for info in DOWNLOAD_FILES.values():
            download_view.add_item(
                Button(
                    label=f"Download {info['label']}",
                    style=discord.ButtonStyle.link,
                    url=download_url(info["path"]),
                    emoji=info["emoji"],
                )
            )

        await interaction.followup.send(embed=embed, view=download_view, ephemeral=True)

    @discord.ui.button(
        label="Reset HWID",
        style=discord.ButtonStyle.secondary,
        custom_id="btn_panel_reset_hwid",
        emoji="🔄",
    )
    async def reset_hwid_button(self, interaction: discord.Interaction, button: Button):
        await interaction.response.defer(ephemeral=True)
        try:
            keys_data = await read_keys()
        except GitHubError as e:
            await interaction.followup.send(f"❌ GitHub error: {e}", ephemeral=True)
            return

        user_keys = get_user_keys(keys_data, interaction.user.id)
        if not user_keys:
            await interaction.followup.send(
                "❌ No active key found linked to your Discord account. Use **Redeem Roles** first or open a support ticket.",
                ephemeral=True,
            )
            return

        if len(user_keys) == 1:
            only_key = next(iter(user_keys.keys()))
            try:
                res = await reset_key_hwid(only_key)
            except GitHubError as e:
                await interaction.followup.send(f"❌ GitHub error: {e}", ephemeral=True)
                return

            if res == "reset":
                request_keylist_refresh()
                log_embed = discord.Embed(
                    title="🔄 User HWID Reset",
                    description=f"**User:** {interaction.user.mention} (`{interaction.user.name}`)\n**Key:** `{only_key}`",
                    color=discord.Color.blue(),
                )
                await send_to_log_channels(log_embed)
                await interaction.followup.send(
                    f"✅ HWID reset for `{only_key}`!\nNext time you inject, your new device HWID will be registered automatically.",
                    ephemeral=True,
                )
            else:
                await interaction.followup.send(
                    f"ℹ️ Your key `{only_key}` does not have an HWID bound yet.",
                    ephemeral=True,
                )
            return

        view = View(timeout=60)
        view.add_item(ResetHwidSelect(user_keys))
        await interaction.followup.send(
            "Select which key you want to reset:", view=view, ephemeral=True
        )

    @discord.ui.button(
        label="Redeem Roles",
        style=discord.ButtonStyle.green,
        custom_id="btn_panel_redeem_roles",
        emoji="🎭",
    )
    async def redeem_roles_button(self, interaction: discord.Interaction, button: Button):
        try:
            keys_data = await read_keys(max_age=5)
        except GitHubError as e:
            await interaction.response.send_message(f"❌ GitHub error: {e}", ephemeral=True)
            return

        user_keys = get_user_keys(keys_data, interaction.user.id)
        if not user_keys:
            await interaction.response.send_modal(RedeemKeyModal())
            return

        await interaction.response.defer(ephemeral=True)
        added, _ = await sync_user_roles_across_guilds(interaction.user.id, keys_data)

        if added:
            await interaction.followup.send(
                f"✅ Roles synced! Added: {', '.join(f'**{r}**' for r in added)}",
                ephemeral=True,
            )
        else:
            await interaction.followup.send(
                "✅ You already have all roles matching your subscription!",
                ephemeral=True,
            )


# --- TICKET SYSTEM VIEWS & SELECTS ---
def has_mod_permission(interaction: discord.Interaction) -> bool:
    mod_role = discord.utils.get(interaction.guild.roles, name=MOD_ROLE_NAME)
    return (mod_role is not None and mod_role in interaction.user.roles) or is_staff_user(
        interaction.user
    )


async def create_ticket_channel(interaction: discord.Interaction, prefix: str, kind: str):
    guild = interaction.guild
    user = interaction.user
    clean_username = user.name.lower().replace(".", "")
    channel_name = f"{prefix}-{clean_username}"

    existing_channel = discord.utils.get(guild.channels, name=channel_name)
    if existing_channel:
        await interaction.followup.send(
            f"❌ You already have an open {kind} ticket: {existing_channel.mention}", ephemeral=True
        )
        return None

    ticket_category = discord.utils.get(guild.categories, name=TICKET_CATEGORY_NAME)
    if not ticket_category:
        try:
            ticket_category = await guild.create_category(TICKET_CATEGORY_NAME)
        except Exception as e:
            print(f"[CATEGORY ERROR] Could not create category: {e}")

    mod_role = discord.utils.get(guild.roles, name=MOD_ROLE_NAME)
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(read_messages=False),
        user: discord.PermissionOverwrite(
            read_messages=True, send_messages=True, attach_files=True
        ),
        guild.me: discord.PermissionOverwrite(read_messages=True, send_messages=True),
    }
    if mod_role:
        overwrites[mod_role] = discord.PermissionOverwrite(read_messages=True, send_messages=True)

    channel = await guild.create_text_channel(
        name=channel_name,
        category=ticket_category,
        overwrites=overwrites,
        reason=f"{kind.capitalize()} ticket opened by {user.name}",
    )
    return channel, mod_role


class TicketControlView(View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Claim Ticket",
        style=discord.ButtonStyle.green,
        custom_id="btn_claim_ticket",
        emoji="🔒",
    )
    async def claim_button(self, interaction: discord.Interaction, button: Button):
        if not has_mod_permission(interaction):
            await interaction.response.send_message(
                "❌ Only staff members with the **Mod** role can claim tickets!", ephemeral=True
            )
            return
        button.disabled = True
        button.label = f"Claimed by {interaction.user.display_name}"
        button.style = discord.ButtonStyle.secondary
        await interaction.response.edit_message(view=self)
        embed = discord.Embed(
            title="🎫 Ticket Claimed",
            description=f"This ticket is now being handled by {interaction.user.mention}.",
            color=discord.Color.blue(),
        )
        await interaction.channel.send(embed=embed)

    @discord.ui.button(
        label="Close Ticket", style=discord.ButtonStyle.red, custom_id="btn_close_ticket", emoji="⛔"
    )
    async def close_button(self, interaction: discord.Interaction, button: Button):
        if not has_mod_permission(interaction):
            await interaction.response.send_message(
                "❌ You do not have permission to close this ticket!", ephemeral=True
            )
            return
        await interaction.response.send_message(
            "🔒 Generating transcript and closing ticket in 5 seconds..."
        )

        messages = []
        async for message in interaction.channel.history(limit=1000, oldest_first=True):
            timestamp = message.created_at.strftime("%Y-%m-%d %H:%M:%S")
            messages.append(
                f"[{timestamp}] {message.author} ({message.author.id}): {message.clean_content}"
            )

        transcript_text = (
            f"=== TRANSCRIPT FOR {interaction.channel.name.upper()} ===\n\n"
            + "\n".join(messages)
        )
        log_channel = discord.utils.get(
            interaction.guild.text_channels, name=LOG_CHANNEL_NAME
        )
        if log_channel:
            embed_log = discord.Embed(
                title="📝 Ticket Closed & Transcribed",
                description=f"**Ticket:** {interaction.channel.name}\n**Closed by:** {interaction.user.mention}",
                color=discord.Color.red(),
            )
            try:
                transcript_file = discord.File(
                    io.BytesIO(transcript_text.encode("utf-8")),
                    filename=f"{interaction.channel.name}_transcript.txt",
                )
                await log_channel.send(embed=embed_log, file=transcript_file)
            except Exception as e:
                print(f"[LOG ERROR] Failed to send transcript: {e}")

        await asyncio.sleep(5)
        await interaction.channel.delete()


class PlanSelectEphemeral(Select):
    def __init__(self):
        options = [
            discord.SelectOption(
                label="STANDARD — Lifetime ($4)",
                value="STANDARD — Lifetime ($4)",
                description="Lifetime access to Standard features",
                emoji="⚙️",
            ),
            discord.SelectOption(
                label="PRO — Lifetime ($10)",
                value="PRO — Lifetime ($10)",
                description="Lifetime access to all Pro features & exclusive files",
                emoji="🚀",
            ),
        ]
        super().__init__(placeholder="Select your Lifetime subscription...", options=options)

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        result = await create_ticket_channel(interaction, "buy", "purchase")
        if result is None:
            return
        ticket_channel, mod_role = result
        user = interaction.user

        await interaction.followup.send(
            f"✅ Purchase Ticket created! Check out {ticket_channel.mention}", ephemeral=True
        )

        buy_embed = discord.Embed(
            title="🚀 Purchase Hub",
            description=(
                "Thank you for choosing us!\n\n"
                "**Accepted Payment Methods:**\n"
                "- Crypto (LTC / BTC / USDT) <:emoji_3:1550284088269869127>\n"
                "- Revolut <:emoji_2:1550284071618478220>\n"
                "- PayPal (Friends & Family) <:emoji_1:1550284056145559593>\n"
                "- PayPal Giftcards <:emoji_5:1550284178090631310>\n"
                "- Robux / Roblox Giftcards <:emoji_4:1550284144473407508>\n\n"
                "**How to Order:**\n"
                "A staff member will assist you shortly with payment details!"
            ),
            color=discord.Color.purple(),
        )
        buy_embed.set_footer(text="Fast, Automated & Secure Delivery")

        order_details_embed = discord.Embed(
            title="🛒 User Order Details", color=discord.Color.green()
        )
        order_details_embed.add_field(
            name="Selected Plan", value=f"**{self.values[0]}**", inline=False
        )

        await ticket_channel.send(
            content=f"Welcome {user.mention}! {mod_role.mention if mod_role else ''}",
            embeds=[buy_embed, order_details_embed],
            view=TicketControlView(),
        )


class PlanStepView(View):
    def __init__(self):
        super().__init__(timeout=60)
        self.add_item(PlanSelectEphemeral())


class TicketPanelView(View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Buy / Purchase",
        style=discord.ButtonStyle.green,
        custom_id="btn_create_buy_ticket",
        emoji="🛒",
    )
    async def buy_ticket_button(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_message(
            content="🛒 Please select your preferred Lifetime plan below:",
            view=PlanStepView(),
            ephemeral=True,
        )


class SupportPanelView(View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Get Support",
        style=discord.ButtonStyle.blurple,
        custom_id="btn_create_support_ticket",
        emoji="🛠️",
    )
    async def support_ticket_button(self, interaction: discord.Interaction, button: Button):
        await interaction.response.defer(ephemeral=True)
        result = await create_ticket_channel(interaction, "support", "support")
        if result is None:
            return
        ticket_channel, mod_role = result
        user = interaction.user

        await interaction.followup.send(
            f"✅ Support Ticket created! Check out {ticket_channel.mention}", ephemeral=True
        )

        support_embed = discord.Embed(
            title="🛠️ Support Center",
            description=(
                f"Welcome {user.mention}!\n\n"
                "Please describe your issue in detail so our support team can assist you as fast"
                " as possible.\n\n"
                "**Information to include:**\n"
                "- Detailed description of your problem\n"
                "- Screenshots or error logs (if applicable)\n"
                "- Your order ID or key (if related to a purchase)\n\n"
                "A staff member will be with you shortly!"
            ),
            color=discord.Color.blue(),
        )
        support_embed.set_footer(text="Official Technical Support")

        await ticket_channel.send(
            content=f"Welcome {user.mention}! {mod_role.mention if mod_role else ''}",
            embed=support_embed,
            view=TicketControlView(),
        )


# --- KEY MANAGEMENT INTERACTIVE VIEWS ---
class DeleteKeySelect(Select):
    def __init__(self, keys_data):
        options = [
            discord.SelectOption(
                label=k,
                value=k,
                description=(
                    f"{normalize_rank((v or {}).get('rank'))} • HWID: {'Yes' if is_hwid_bound(v or {}) else 'No'}"
                )[:100],
            )
            for k, v in list(keys_data.items())[:25]
        ]
        super().__init__(placeholder="Select a key to delete...", options=options)

    async def callback(self, interaction: discord.Interaction):
        if not is_staff_user(interaction.user):
            await interaction.response.send_message(
                "❌ You do not have permission to perform this action!", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        key_to_delete = self.values[0]

        def mutator(keys):
            if key_to_delete in keys:
                entry = keys[key_to_delete]
                old_owner_id = entry.get("owner_id") if isinstance(entry, dict) else None
                del keys[key_to_delete]
                return True, (True, old_owner_id)
            return False, (False, None)

        try:
            deleted, old_owner_id = await modify_keys(mutator)
        except GitHubError as e:
            await interaction.followup.send(
                f"❌ Error deleting key from GitHub: {e}", ephemeral=True
            )
            return

        if deleted:
            request_keylist_refresh()
            if old_owner_id:
                await sync_user_roles_across_guilds(int(old_owner_id))
            await interaction.followup.send(
                f"🗑️ Key `{key_to_delete}` successfully deleted!", ephemeral=True
            )
        else:
            await interaction.followup.send(
                f"❌ Key `{key_to_delete}` no longer exists.", ephemeral=True
            )


def resolve_owner(guild: Optional[discord.Guild], text: str) -> Union[discord.Member, str, None]:
    text = (text or "").strip().lstrip("@")
    if not text:
        return None
    member = None
    if guild:
        if text.isdigit():
            member = guild.get_member(int(text))
        if member is None:
            member = guild.get_member_named(text)
    return member or text


class CreateKeyModal(Modal, title="Create Key"):
    duration = TextInput(
        label="Duration (lt, 5m, 1h, 7d, 1mo, 1y)",
        placeholder="e.g. lt, 5m, 1h, 7d, 1mo...",
        min_length=1,
        max_length=12,
    )
    rank = TextInput(
        label="Plan (Standard or Pro)",
        placeholder="Standard or Pro",
        default="Standard",
        min_length=3,
        max_length=15,
    )
    owner = TextInput(
        label="For (Discord username or ID)",
        placeholder="Leave empty to keep unlinked until redeemed",
        required=False,
        max_length=60,
    )

    async def on_submit(self, interaction: discord.Interaction):
        if not is_staff_user(interaction.user):
            await interaction.response.send_message(
                "❌ You do not have permission!", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)

        target = resolve_owner(interaction.guild, self.owner.value)
        clean_rank = normalize_rank(self.rank.value)

        try:
            key, label, expires_at = await create_key(
                self.duration.value, clean_rank, owner=target
            )
        except DurationError as e:
            await interaction.followup.send(f"❌ {e}", ephemeral=True)
            return
        except GitHubError as e:
            await interaction.followup.send(
                f"❌ Error saving key to GitHub: {e}", ephemeral=True
            )
            return

        expiry_line = (
            "♾️ Lifetime"
            if expires_at is None
            else f"⏳ {describe_duration(label)} — expires <t:{int(expires_at.timestamp())}:F> (<t:{int(expires_at.timestamp())}:R>)"
        )
        for_line = (
            f"\n👤 **For:** {target.mention}"
            if isinstance(target, discord.abc.User)
            else (f"\n👤 **For:** `{target}`" if target else "\n👤 **For:** Unlinked (redeemable via panel)")
        )
        await interaction.followup.send(
            f"🔑 **New Key Created:** `{key}`\n👑 **Plan:** {clean_rank}\n{expiry_line}{for_line}",
            ephemeral=True,
        )
        await dm_creator(interaction.user, target, key, clean_rank, label, expires_at)


class KeyManagementView(View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Create Key", style=discord.ButtonStyle.green, custom_id="btn_create_key"
    )
    async def create_key_button(self, interaction: discord.Interaction, button: Button):
        if not is_staff_user(interaction.user):
            await interaction.response.send_message(
                "❌ You do not have permission!", ephemeral=True
            )
            return
        await interaction.response.send_modal(CreateKeyModal())

    @discord.ui.button(
        label="Delete Key", style=discord.ButtonStyle.red, custom_id="btn_delete_key"
    )
    async def delete_key_button(self, interaction: discord.Interaction, button: Button):
        if not is_staff_user(interaction.user):
            await interaction.response.send_message(
                "❌ You do not have permission!", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)

        try:
            keys_data = await read_keys()
        except GitHubError as e:
            await interaction.followup.send(f"❌ GitHub error: {e}", ephemeral=True)
            return

        if not keys_data:
            await interaction.followup.send("❌ No keys available to delete.", ephemeral=True)
            return

        view = View()
        view.add_item(DeleteKeySelect(keys_data))
        note = (
            "\n*Only the first 25 keys are shown here — use /deletekey to search for any key.*"
            if len(keys_data) > 25
            else ""
        )
        await interaction.followup.send(
            f"Select the key you want to delete:{note}", view=view, ephemeral=True
        )


# --- COMMANDS ---
async def finish_panel_command(ctx: commands.Context):
    if ctx.interaction:
        await ctx.send("✅ Panel sent!", ephemeral=True)
    else:
        try:
            await ctx.message.delete()
        except Exception:
            pass


@bot.hybrid_command(
    name="panel",
    description="Send the user control panel (Get Loadstring, Get File, Reset HWID, Redeem Roles)",
)
@staff_only()
async def user_panel_command(ctx: commands.Context):
    await ctx.defer(ephemeral=True)
    embed = discord.Embed(
        title="🎛️ User Control Panel",
        description=(
            "Manage your subscription and script access using the buttons below:\n\n"
            "📜 **Get Loadstring** — Copy the official Roblox script loader\n"
            "📦 **Get File** — Download exclusive files *(Pro subscribers only)*\n"
            "🔄 **Reset HWID** — Unlink your current device HWID to switch PC/Mobile\n"
            "🎭 **Redeem Roles** — Link your key and claim your **Buyer** / **Pro** roles"
        ),
        color=discord.Color.blurple(),
    )
    embed.set_thumbnail(url=LOGO_IMAGE_URL)
    embed.set_image(url=BANNER_IMAGE_URL)
    embed.set_footer(text="Automated Customer Dashboard")

    await ctx.channel.send(embed=embed, view=UserDashboardView())
    await finish_panel_command(ctx)


@bot.hybrid_command(
    name="ticketpanel", description="Send the purchase ticket panel in this channel"
)
@staff_only()
async def ticketpanel(ctx: commands.Context):
    await ctx.defer(ephemeral=True)
    embed = discord.Embed(
        title="📩 Purchase Panel",
        description=(
            "Welcome to our purchase portal!\n\n"
            "Choose between **Standard Lifetime ($4)** and **Pro Lifetime ($10)** by clicking the button below.\n\n"
            "⏰ **Support Hours:** 24/7 Support\n"
            "⚠️ Please do not create multiple tickets at once."
        ),
        color=discord.Color.purple(),
    )
    embed.set_thumbnail(url=LOGO_IMAGE_URL)
    embed.set_image(url=BANNER_IMAGE_URL)
    embed.set_footer(text="Official Ticket System")

    await ctx.channel.send(embed=embed, view=TicketPanelView())
    await finish_panel_command(ctx)


@bot.hybrid_command(
    name="supportpanel", description="Send the support ticket panel in this channel"
)
@staff_only()
async def supportpanel(ctx: commands.Context):
    await ctx.defer(ephemeral=True)
    embed = discord.Embed(
        title="🛠️ Support Portal",
        description=(
            "Welcome to the Support Helpdesk!\n\n"
            "Need help or experiencing an issue? Click the button below to open a private support"
            " ticket.\n\n"
            "⏰ **Support Hours:** 24/7 Support\n"
            "⚠️ Please explain your problem clearly inside the ticket."
        ),
        color=discord.Color.blue(),
    )
    embed.set_thumbnail(url=LOGO_IMAGE_URL)
    embed.set_image(url=BANNER_IMAGE_URL)
    embed.set_footer(text="Official Support Panel")

    await ctx.channel.send(embed=embed, view=SupportPanelView())
    await finish_panel_command(ctx)


@bot.hybrid_command(
    name="keylist_channel",
    description="Set the channel where the live key database (keys, owners, Roblox users) is posted",
)
@app_commands.describe(channel="Channel for the key database (default: the current channel)")
@staff_only()
async def keylist_channel(ctx: commands.Context, channel: Optional[discord.TextChannel] = None):
    await ctx.defer(ephemeral=True)
    target = channel or ctx.channel
    if not isinstance(target, discord.TextChannel):
        await ctx.send("❌ Please use a normal text channel.", ephemeral=True)
        return

    cfg, _ = await _fetch_json(CONFIG_FILE_PATH)
    old_channel_id = cfg.get("keylist_channel_id")

    if old_channel_id and int(old_channel_id) != target.id:
        old_channel = bot.get_channel(int(old_channel_id))
        if isinstance(old_channel, discord.TextChannel):
            for mid in cfg.get("keylist_message_ids", []):
                try:
                    old_msg = await old_channel.fetch_message(int(mid))
                    await old_msg.delete()
                except Exception:
                    pass

        def mutator(c):
            c["keylist_channel_id"] = target.id
            c["keylist_message_ids"] = []
            return True, True

        await modify_json(CONFIG_FILE_PATH, mutator)
    elif not old_channel_id:

        def mutator(c):
            c["keylist_channel_id"] = target.id
            c["keylist_message_ids"] = []
            return True, True

        await modify_json(CONFIG_FILE_PATH, mutator)

    try:
        await refresh_keylist()
    except discord.Forbidden:
        await ctx.send(
            f"❌ I can't send messages in {target.mention}. Check my permissions there.",
            ephemeral=True,
        )
        return

    await ctx.send(
        f"✅ Key database is now live in {target.mention} and updates automatically.",
        ephemeral=True,
    )


FILE_CHOICES = [
    app_commands.Choice(name="🚀 launcher.exe", value="launcher"),
    app_commands.Choice(name="📦 KosmoLauncher.zip", value="zip"),
]
METHOD_CHOICES = [
    app_commands.Choice(name="🔗 Download link (button)", value="link"),
    app_commands.Choice(name="📎 Direct file (+ link as backup)", value="file"),
]
RANK_CHOICES = [
    app_commands.Choice(name="Standard", value="Standard"),
    app_commands.Choice(name="Pro", value="Pro"),
]


@bot.hybrid_command(
    name="file", description="Send a Pro-exclusive file (launcher.exe / KosmoLauncher.zip) by DM"
)
@app_commands.describe(
    file="Which file to send",
    method="Send a download link or the file itself",
    member="Send it to a specific Pro user (default: you)",
    broadcast_pro="Send to all active Pro key owners",
)
@app_commands.choices(file=FILE_CHOICES, method=METHOD_CHOICES)
@staff_only()
async def file_command(
    ctx: commands.Context,
    file: str,
    method: str = "link",
    member: Optional[discord.Member] = None,
    broadcast_pro: bool = False,
):
    await ctx.defer(ephemeral=True)
    if file not in DOWNLOAD_FILES:
        await ctx.send("❌ Unknown file. Use: launcher or zip.", ephemeral=True)
        return
    if method not in ("link", "file"):
        method = "link"
    label = DOWNLOAD_FILES[file]["label"]

    if member and broadcast_pro:
        await ctx.send("❌ Choose either a specific member or broadcast_pro, not both.", ephemeral=True)
        return

    if broadcast_pro:
        sent, failed = await broadcast_pro_file(file, method)
        await ctx.send(
            f"✅ **{label}** sent to **{sent}** **Pro** key owner(s)."
            + (f"\n⚠️ {failed} could not be reached (DMs closed or user not found)." if failed else ""),
            ephemeral=True,
        )
        return

    target = member or ctx.author
    if member:
        keys_data = await read_keys(max_age=5)
        if not user_has_pro(member, keys_data):
            await ctx.send(
                f"❌ {member.mention} does not have a **Pro** subscription! File downloads are for **Pro** users only.",
                ephemeral=True,
            )
            return

    try:
        sent_as = await send_file_dm(target, file, method)
    except discord.Forbidden:
        await ctx.send(f"❌ I can't DM {target.mention}, their DMs are closed.", ephemeral=True)
        return

    how = "as a file" if sent_as == "file" else "as a download link"
    note = (
        "\n*(File too big or unavailable, sent as a link instead.)*"
        if method == "file" and sent_as == "link"
        else ""
    )
    await ctx.send(f"✅ **{label}** sent {how} to {target.mention}.{note}", ephemeral=True)


@bot.hybrid_command(
    name="autofile",
    description="Auto-DM a file to new Pro key owners (or turn it off)",
)
@app_commands.describe(
    file="File to send automatically to Pro users, or Off",
    method="Send a download link or the file itself",
)
@app_commands.choices(
    file=FILE_CHOICES + [app_commands.Choice(name="⛔ Off", value="off")],
    method=METHOD_CHOICES,
)
@staff_only()
async def autofile_command(
    ctx: commands.Context, file: str, method: str = "link"
):
    await ctx.defer(ephemeral=True)
    file = file.lower()
    if file != "off" and file not in DOWNLOAD_FILES:
        await ctx.send("❌ Use: launcher, zip or off.", ephemeral=True)
        return
    if method not in ("link", "file"):
        method = "link"

    def mutator(c):
        if file == "off":
            for k in ("autofile_file", "autofile_min_rank", "autofile_method"):
                c.pop(k, None)
        else:
            c["autofile_file"] = file
            c["autofile_min_rank"] = "Pro"
            c["autofile_method"] = method
        return True, True

    await modify_json(CONFIG_FILE_PATH, mutator)
    if file == "off":
        await ctx.send("⛔ Auto-send is now **off**.", ephemeral=True)
    else:
        await ctx.send(
            f"✅ From now on, every new **Pro** key automatically sends"
            f" **{DOWNLOAD_FILES[file]['label']}** by DM to its owner ({method}).",
            ephemeral=True,
        )


@bot.hybrid_command(name="genkey", description="Generate an access key with custom duration and send it by DM")
@app_commands.describe(
    duration="lt = lifetime, or number + m (minutes) / h (hours) / d (days) / mo (months) / y (years). Ex: 5m, 1h, 7d, lt",
    rank="Plan associated with this key (Standard or Pro)",
    member="Discord user to link the key to (leave empty to keep unlinked and receive it in your DM)",
)
@app_commands.choices(rank=RANK_CHOICES)
@staff_only()
async def genkey(
    ctx: commands.Context,
    duration: str,
    rank: str = "Standard",
    member: Optional[discord.Member] = None,
):
    await ctx.defer(ephemeral=True)
    dm_recipient = member if member else ctx.author
    clean_rank = normalize_rank(rank)

    try:
        parse_duration(duration)
    except DurationError as e:
        await ctx.send(f"❌ {e}", ephemeral=True)
        return

    msg = await ctx.send("⏳ *Saving key to GitHub...*", ephemeral=True)

    try:
        new_key, label, expires_at = await create_key(duration, clean_rank, owner=member)
    except GitHubError as e:
        await msg.edit(content=f"❌ Error saving key to GitHub: {e}")
        return

    embed = discord.Embed(
        title="🚀 Access Key Generated",
        description="Your access key has been successfully generated!",
        color=discord.Color.purple(),
    )
    embed.add_field(name="🔑 Your Key", value=f"`{new_key}`", inline=False)
    embed.add_field(name="👑 Plan", value=f"**{clean_rank}**", inline=True)

    if expires_at is None:
        embed.add_field(name="⏳ Duration", value="♾️ **Lifetime**", inline=True)
    else:
        ts = int(expires_at.timestamp())
        embed.add_field(
            name="⏳ Duration",
            value=f"**{describe_duration(label)}**\nExpires <t:{ts}:F> (<t:{ts}:R>)",
            inline=True,
        )

    if member is None:
        embed.add_field(
            name="🔗 Discord Link",
            value="Unlinked — stays unlinked until redeemed via **Redeem Roles** or `/setowner`.",
            inline=False,
        )

    embed.add_field(
        name="⚠️ Single-Device HWID Lock",
        value="Upon first injection, your HWID is registered automatically and you will log in without re-entering the key.",
        inline=False,
    )
    embed.set_thumbnail(url=LOGO_IMAGE_URL)
    embed.set_image(url=BANNER_IMAGE_URL)
    embed.set_footer(text="Single-Device Authentication System")

    duration_line = (
        "Lifetime"
        if expires_at is None
        else f"{describe_duration(label)}, expires <t:{int(expires_at.timestamp())}:R>"
    )

    try:
        await dm_recipient.send(embed=embed)
        if member is not None:
            if member != ctx.author:
                await msg.edit(
                    content=f"✅ Key generated ({clean_rank} | {duration_line}), linked to {member.mention} (roles assigned), and sent via DM!"
                )
            else:
                await msg.edit(
                    content=f"✅ Key generated ({clean_rank} | {duration_line}) and linked to {ctx.author.mention}! Check your DMs."
                )
        else:
            await msg.edit(
                content=f"✅ Unlinked key generated (`{new_key}` | {clean_rank} | {duration_line}) and sent to your DMs! It will stay unlinked until redeemed or assigned via `/setowner`."
            )
    except Exception:
        if member is not None:
            await msg.edit(
                content=f"✅ Key generated: `{new_key}` ({clean_rank} | {duration_line}) and roles assigned to {member.mention}. Failed to send DM, check DM settings."
            )
        else:
            await msg.edit(
                content=f"✅ Unlinked key generated: `{new_key}` ({clean_rank} | {duration_line}). Failed to send DM, check your DM settings."
            )

    if member is not None and member != ctx.author:
        await dm_creator(ctx.author, member, new_key, clean_rank, label, expires_at)


@bot.hybrid_command(
    name="setrank", description="Change the plan of an existing access key (Standard or Pro)"
)
@app_commands.describe(key="The target key", rank="The new plan for the key")
@app_commands.choices(rank=RANK_CHOICES)
@staff_only()
async def setrank(ctx: commands.Context, key: str, rank: str):
    await ctx.defer(ephemeral=True)
    key = key.strip()
    clean_rank = normalize_rank(rank)

    def mutator(keys):
        if key in keys and isinstance(keys[key], dict):
            keys[key]["rank"] = clean_rank
            return True, (True, keys[key].get("owner_id"))
        return False, (False, None)

    try:
        updated, owner_id = await modify_keys(mutator)
    except GitHubError as e:
        await ctx.send(f"❌ GitHub error: {e}", ephemeral=True)
        return

    if updated:
        request_keylist_refresh()
        if owner_id:
            await sync_user_roles_across_guilds(int(owner_id))
        await ctx.send(
            f"👑 Plan for key `{key}` successfully updated to **{clean_rank}**!", ephemeral=True
        )
    else:
        await ctx.send(f"❌ Key `{key}` not found.", ephemeral=True)


@setrank.autocomplete("key")
async def setrank_autocomplete(interaction: discord.Interaction, current: str):
    if not is_staff_user(interaction.user):
        return []
    try:
        keys_data = await read_keys(max_age=10)
    except GitHubError:
        return []

    current = current.lower()
    choices = []
    for k, v in keys_data.items():
        if current in k.lower():
            v = v if isinstance(v, dict) else {}
            r = normalize_rank(v.get("rank", "Standard"))
            choices.append(app_commands.Choice(name=f"{k} [Plan: {r}]"[:100], value=k))
        if len(choices) >= 25:
            break
    return choices


@bot.hybrid_command(
    name="setowner",
    description="Link, transfer, or unlink a key to a single Discord user (auto-syncs Buyer/Pro roles)",
)
@app_commands.describe(
    key="The target key",
    member="New Discord owner (leave empty to unlink and remove Buyer/Pro roles)",
)
@staff_only()
async def setowner(
    ctx: commands.Context, key: str, member: Optional[discord.Member] = None
):
    await ctx.defer(ephemeral=True)
    key = key.strip()

    def mutator(keys):
        if key not in keys or not isinstance(keys[key], dict):
            return False, ("not_found", None)
        entry = keys[key]
        old_owner_id = entry.get("owner_id")
        if member is None:
            entry["owner_id"] = None
            entry["owner_name"] = None
        else:
            entry["owner_id"] = member.id
            entry["owner_name"] = member.name
        return True, ("ok", old_owner_id)

    try:
        status, old_owner_id = await modify_keys(mutator)
    except GitHubError as e:
        await ctx.send(f"❌ GitHub error: {e}", ephemeral=True)
        return

    if status == "not_found":
        await ctx.send(f"❌ Key `{key}` not found.", ephemeral=True)
        return

    request_keylist_refresh()
    keys_data = await read_keys()

    if old_owner_id and (member is None or int(old_owner_id) != member.id):
        await sync_user_roles_across_guilds(int(old_owner_id), keys_data)

    if member is not None:
        await sync_user_roles_across_guilds(member.id, keys_data)
        await ctx.send(
            f"✅ Key `{key}` is now linked exclusively to {member.mention} (roles updated).",
            ephemeral=True,
        )
    else:
        await ctx.send(
            f"✅ Key `{key}` unlinked (Buyer/Pro roles removed from previous owner if they had no other keys).",
            ephemeral=True,
        )


@setowner.autocomplete("key")
async def setowner_autocomplete(interaction: discord.Interaction, current: str):
    if not is_staff_user(interaction.user):
        return []
    try:
        keys_data = await read_keys(max_age=10)
    except GitHubError:
        return []

    current = current.lower()
    choices = []
    for k, v in keys_data.items():
        if current in k.lower():
            v = v if isinstance(v, dict) else {}
            owner = v.get("owner_name") or "Unlinked"
            choices.append(app_commands.Choice(name=f"{k} [Owner: {owner}]"[:100], value=k))
        if len(choices) >= 25:
            break
    return choices


@bot.hybrid_command(
    name="reduceduration", description="Decrease the remaining duration of an active key"
)
@app_commands.describe(
    key="The key to modify", reduce_by="Amount of time to subtract (e.g. 5m, 1h, 1d)"
)
@staff_only()
async def reduceduration(ctx: commands.Context, key: str, reduce_by: str):
    await ctx.defer(ephemeral=True)
    key = key.strip()

    try:
        _, target = parse_duration(reduce_by)
        if target is None:
            await ctx.send("❌ Cannot use 'lifetime' as a reduction amount!", ephemeral=True)
            return
        now_utc = datetime.now(timezone.utc)
        delta = target - now_utc
    except DurationError as e:
        await ctx.send(f"❌ Invalid reduction time: {e}", ephemeral=True)
        return

    def mutator(keys):
        if key not in keys:
            return False, ("not_found", None)

        entry = keys[key]
        if entry.get("expires_ts") is None:
            return False, ("lifetime", None)

        current_ts = entry["expires_ts"]
        new_ts = current_ts - int(delta.total_seconds())

        now_ts = int(datetime.now(timezone.utc).timestamp())
        if new_ts <= now_ts:
            old_owner_id = entry.get("owner_id")
            del keys[key]
            return True, ("expired", old_owner_id)

        new_expires_at = datetime.fromtimestamp(new_ts, tz=timezone.utc)
        entry["expires_ts"] = new_ts
        entry["expires_at"] = new_expires_at.isoformat(timespec="seconds")
        return True, (new_expires_at, None)

    try:
        result, old_owner_id = await modify_keys(mutator)
    except GitHubError as e:
        await ctx.send(f"❌ GitHub error: {e}", ephemeral=True)
        return

    if result == "not_found":
        await ctx.send(f"❌ Key `{key}` not found.", ephemeral=True)
    elif result == "lifetime":
        await ctx.send("❌ Cannot reduce duration on a Lifetime key!", ephemeral=True)
    elif result == "expired":
        request_keylist_refresh()
        if old_owner_id:
            await sync_user_roles_across_guilds(int(old_owner_id))
        await ctx.send(
            f"⚠️ Duration reduced beyond remaining time. Key `{key}` has expired and been removed.",
            ephemeral=True,
        )
    else:
        request_keylist_refresh()
        ts = int(result.timestamp())
        await ctx.send(
            f"📉 Reduced duration for key `{key}`! New expiration: <t:{ts}:F> (<t:{ts}:R>)",
            ephemeral=True,
        )


@reduceduration.autocomplete("key")
async def reduceduration_autocomplete(interaction: discord.Interaction, current: str):
    if not is_staff_user(interaction.user):
        return []
    try:
        keys_data = await read_keys(max_age=10)
    except GitHubError:
        return []

    current = current.lower()
    choices = []
    for k, v in keys_data.items():
        if current in k.lower():
            v = v if isinstance(v, dict) else {}
            tag = (
                "Lifetime"
                if v.get("expires_ts") is None
                else describe_duration(v.get("duration", ""))
            )
            choices.append(app_commands.Choice(name=f"{k} ({tag})"[:100], value=k))
        if len(choices) >= 25:
            break
    return choices


@bot.hybrid_command(
    name="resethwid", description="Staff: manually reset the HWID of a key"
)
@app_commands.describe(key="The key whose HWID should be reset")
@staff_only()
async def staff_resethwid(ctx: commands.Context, key: str):
    await ctx.defer(ephemeral=True)
    key = key.strip()
    try:
        res = await reset_key_hwid(key)
    except GitHubError as e:
        await ctx.send(f"❌ GitHub error: {e}", ephemeral=True)
        return

    if res == "reset":
        request_keylist_refresh()
        await ctx.send(f"🔄 HWID reset for key `{key}`!", ephemeral=True)
    elif res == "already_reset":
        await ctx.send(f"ℹ️ Key `{key}` already has no HWID bound.", ephemeral=True)
    else:
        await ctx.send(f"❌ Key `{key}` not found.", ephemeral=True)


@staff_resethwid.autocomplete("key")
async def resethwid_autocomplete(interaction: discord.Interaction, current: str):
    if not is_staff_user(interaction.user):
        return []
    try:
        keys_data = await read_keys(max_age=10)
    except GitHubError:
        return []

    current = current.lower()
    choices = []
    for k, v in keys_data.items():
        if current in k.lower():
            v = v if isinstance(v, dict) else {}
            hw = "HWID: Yes" if is_hwid_bound(v) else "HWID: No"
            choices.append(app_commands.Choice(name=f"{k} ({hw})"[:100], value=k))
        if len(choices) >= 25:
            break
    return choices


@bot.hybrid_command(
    name="keylist",
    aliases=["kaylist"],
    description="Show all keys with their plan, HWID status, and expiry",
)
@staff_only()
async def keylist(ctx: commands.Context):
    await ctx.defer(ephemeral=True)
    keys_data = await read_keys()
    title = "🔑 Key Management (HWID Bound)"

    if not keys_data:
        embed = discord.Embed(
            title=title, description="*No keys currently saved.*", color=discord.Color.purple()
        )
        await ctx.send(embed=embed, view=KeyManagementView(), ephemeral=True)
        return

    lines = []
    for k, v in keys_data.items():
        v = v if isinstance(v, dict) else {}
        status = "🔴 Used" if v.get("used") else "🟢 Available"
        hw = "🔒 HWID: Yes" if is_hwid_bound(v) else "🔓 HWID: No"
        rank = normalize_rank(v.get("rank", "Standard"))
        lines.append(f"`{k}` | 👑 **{rank}** | {status} | {hw} | {expiry_text(v)}")

    chunks, current, size = [], [], 0
    for line in lines:
        if size + len(line) + 1 > 3800 and current:
            chunks.append(current)
            current, size = [], 0
        current.append(line)
        size += len(line) + 1
    chunks.append(current)

    for i, chunk in enumerate(chunks):
        embed = discord.Embed(
            title=title if i == 0 else f"{title} (page {i + 1})",
            description="\n".join(chunk),
            color=discord.Color.purple(),
        )
        if i == 0:
            embed.set_footer(text=f"Total keys: {len(keys_data)}")
        is_last = i == len(chunks) - 1
        await ctx.send(
            embed=embed,
            view=KeyManagementView() if is_last else discord.utils.MISSING,
            ephemeral=True,
        )


@bot.hybrid_command(name="deletekey", description="Delete a key")
@app_commands.describe(key="The key to delete")
@staff_only()
async def deletekey(ctx: commands.Context, key: str):
    await ctx.defer(ephemeral=True)
    key = key.strip()

    def mutator(keys):
        if key in keys:
            entry = keys[key]
            old_owner_id = entry.get("owner_id") if isinstance(entry, dict) else None
            del keys[key]
            return True, (True, old_owner_id)
        return False, (False, None)

    deleted, old_owner_id = await modify_keys(mutator)
    if deleted:
        request_keylist_refresh()
        if old_owner_id:
            await sync_user_roles_across_guilds(int(old_owner_id))
        await ctx.send(f"🗑️ Key `{key}` successfully deleted!", ephemeral=True)
    else:
        await ctx.send(f"❌ Key `{key}` not found.", ephemeral=True)


@deletekey.autocomplete("key")
async def deletekey_autocomplete(interaction: discord.Interaction, current: str):
    if not is_staff_user(interaction.user):
        return []
    try:
        keys_data = await read_keys(max_age=10)
    except GitHubError:
        return []

    current = current.lower()
    choices = []
    for k, v in keys_data.items():
        if current in k.lower():
            v = v if isinstance(v, dict) else {}
            tag = (
                "Lifetime"
                if v.get("expires_ts") is None
                else describe_duration(v.get("duration", ""))
            )
            choices.append(
                app_commands.Choice(
                    name=f"{k} ({tag}, {'used' if v.get('used') else 'available'})"[:100], value=k
                )
            )
        if len(choices) >= 25:
            break
    return choices


if not DISCORD_TOKEN:
    raise SystemExit(
        "DISCORD_TOKEN is not set. Add it as an environment variable or in a .env file."
    )

if not GITHUB_TOKEN:
    print("[WARNING] GITHUB_TOKEN is not set: key commands will fail until you add it.")

bot.run(DISCORD_TOKEN)
