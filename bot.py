import asyncio
import itertools
import json
import logging
import os
import random
import re
import subprocess
import ast
import operator
import string
import threading
import time
import urllib.error
import zlib
import urllib.request
from urllib.parse import quote
from collections import defaultdict
from html import escape as esc
from typing import Dict, List, Optional

import psutil
from dotenv import load_dotenv
from pyrogram import Client, filters, idle
from pyrogram.enums import ChatMemberStatus, ChatMembersFilter, ChatType, ParseMode
from pyrogram.errors import (
    FloodWait,
    MessageNotModified,
    PasswordHashInvalid,
    PhoneCodeExpired,
    PhoneCodeInvalid,
    PhoneNumberInvalid,
    SessionPasswordNeeded,
    UserAlreadyParticipant,
)
from pyrogram.types import (
    ChatPermissions,
    InlineKeyboardButton as IKB,
    InlineKeyboardMarkup as IKM,
    Message,
)
from pytgcalls import PyTgCalls
from pytgcalls import filters as fl
from pytgcalls.types import AudioQuality, MediaStream, Update, VideoQuality
from yt_dlp import YoutubeDL

load_dotenv()

# ───────────────────────── CONFIG ─────────────────────────
API_ID = int(os.getenv("API_ID", "0"))
API_HASH = os.getenv("API_HASH", "")
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
OWNER_ID = int(os.getenv("OWNER_ID", "0"))
MUSIC_API_BASE = os.getenv(
    "MUSIC_API_BASE", "https://host-repository.vercel.app/api"
).rstrip("/")
MUSIC_API_KEY = os.getenv("MUSIC_API_KEY", "")
COOKIES_FILE = os.getenv("COOKIES_FILE", "")
DATA_DIR = os.getenv("DATA_DIR", ".")
LOG_GROUP_ID = int(os.getenv("LOG_GROUP_ID") or os.getenv("LOGGER_ID") or 0)
ENV_SESSION = os.getenv("SESSION_STRING", "").strip()
os.makedirs(DATA_DIR, exist_ok=True)
SESSION_FILE = os.path.join(DATA_DIR, "assistant_session.json")
LOG_FILE = os.path.join(DATA_DIR, "log.txt")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    handlers=[logging.StreamHandler(), logging.FileHandler(LOG_FILE)],
)
log = logging.getLogger("MusicBot")

MAIN_LOOP = None
_last_err = [0.0]


class TgErrHandler(logging.Handler):
    """ERROR level logs ko log group me bhejta hai (traceback ke saath)."""

    def emit(self, record):
        try:
            if record.levelno < logging.ERROR or MAIN_LOOP is None:
                return
            if record.name.startswith("pyrogram") and record.name != "pyrogram.dispatcher":
                return
            now = time.time()
            if now - _last_err[0] < 3:
                return
            _last_err[0] = now
            asyncio.run_coroutine_threadsafe(_tg_error_log(self.format(record)), MAIN_LOOP)
        except Exception:
            pass


_eh = TgErrHandler()
_eh.setFormatter(logging.Formatter("%(name)s | %(message)s"))
log.addHandler(_eh)
logging.getLogger("pyrogram.dispatcher").addHandler(_eh)



if not (API_ID and API_HASH and BOT_TOKEN and OWNER_ID):
    raise SystemExit("❌ Please set API_ID, API_HASH, BOT_TOKEN and OWNER_ID!")

SUDO = {OWNER_ID} | {
    int(x)
    for x in os.getenv("SUDO_USERS", "").replace(",", " ").split()
    if x.lstrip("-").isdigit()
}

OWNER_URL = "https://t.me/ll_YOUR_NAGUMO_ll"
WEBSITE_URL = "https://ashish-intro-web.netlify.app/"
SUPPORT_URL = "https://t.me/ll_NAGUMO_lll"
NETWORK_URL = "https://t.me/ll_YOUR_ASHISH"
TUNES_URL = "https://ashish-tunes.netlify.app"
HOME_URL = "https://t.me/+gCQ4kgEvubliYzA1"
START_TIME = time.time()
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) MusicBot/1.0"}
YT_ID_RE = re.compile(r"(?:v=|youtu\.be/|/live/|/shorts/|/embed/)([A-Za-z0-9_-]{11})")
BOT_NAME = "Music Bot"
BOT_USER = ""


# ───────────────────────── STORE (JSON) ─────────────────────────
MONGO_URI = os.getenv("MONGO_DB_URI", "").strip()
_mongo_col = None
_mongo_next_try = 0.0
_mongo_lock = threading.Lock()


def _mongo():
    """MongoDB collection (agar MONGO_DB_URI set hai), warna None."""
    global _mongo_col, _mongo_next_try
    if _mongo_col is None and MONGO_URI and time.time() >= _mongo_next_try:
        try:
            from pymongo import MongoClient
            cli = MongoClient(MONGO_URI, serverSelectionTimeoutMS=8000)
            cli.admin.command("ping")
            _mongo_col = cli["musicbot"]["store"]
            logging.getLogger("MusicBot").info("✅ MongoDB connected")
        except Exception as e:
            _mongo_next_try = time.time() + 60
            logging.getLogger("MusicBot").error("MongoDB connect failed: %s", e)
    return _mongo_col


def _push_mongo(d: dict):
    col = _mongo()
    if col is None:
        return
    with _mongo_lock:
        try:
            col.replace_one({"_id": "main"}, {**d, "_id": "main"}, upsert=True)
        except Exception as e:
            logging.getLogger("MusicBot").warning("mongo save fail: %s", e)


class Store:
    SETS = ("bl_chats", "bl_users", "gbanned", "chats", "users", "sudo_users")

    def __init__(self, path: str):
        self.path = path
        d = {}
        from_mongo = False
        col = _mongo()
        if col is not None:
            try:
                d = col.find_one({"_id": "main"}) or {}
                from_mongo = bool(d)
            except Exception as e:
                logging.getLogger("MusicBot").warning("mongo load fail: %s", e)
                d = {}
        if not d:
            try:
                with open(path) as f:
                    d = json.load(f)
            except Exception:
                pass
        for k in self.SETS:
            setattr(self, k, set(d.get(k, [])))
        self.auth = {int(k): set(v) for k, v in d.get("auth", {}).items()}
        self.cplay = {int(k): v for k, v in d.get("cplay", {}).items()}
        self.photo = d.get("photo", "")
        self.maintenance = d.get("maintenance", False)
        self.logger = d.get("logger", False)
        self.session = d.get("session", "")
        self.afk = {int(k): v for k, v in d.get("afk", {}).items()}
        if _mongo() is not None and not from_mongo:  # pehli baar: JSON data Mongo me daalo
            threading.Thread(target=_push_mongo, args=(self._dump(),), daemon=True).start()

    def _dump(self) -> dict:
        d = {k: list(getattr(self, k)) for k in self.SETS}
        d["auth"] = {str(k): list(v) for k, v in self.auth.items()}
        d["cplay"] = {str(k): v for k, v in self.cplay.items()}
        d["photo"] = self.photo
        d["maintenance"] = self.maintenance
        d["logger"] = self.logger
        d["session"] = self.session
        d["afk"] = {str(k): v for k, v in self.afk.items()}
        return d

    def save(self):
        d = self._dump()
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(d, f)
        os.replace(tmp, self.path)
        if MONGO_URI:
            threading.Thread(target=_push_mongo, args=(d,), daemon=True).start()


store = Store(os.path.join(DATA_DIR, "store.json"))
SUDO |= set(store.sudo_users)


async def _is_sudo(_, __, m):
    return bool(m.from_user and m.from_user.id in SUDO)


SUDO_F = filters.create(_is_sudo)  # /addsudo ke baad restart ki zaroorat nahi

# ───────────────────────── CLIENTS / STATE ─────────────────────────
bot = Client(
    "music_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    parse_mode=ParseMode.HTML,
)
assistant: Optional[Client] = None
calls: Optional[PyTgCalls] = None

queues: Dict[int, List[dict]] = {}
notify: Dict[int, int] = {}  # vc chat -> chat jaha message bhejna hai
loops: Dict[int, int] = {}
speeds: Dict[int, float] = {}
login_state: Dict[int, dict] = {}
watchers: Dict[int, asyncio.Task] = {}
last_wd: Dict[int, float] = {}
locks = defaultdict(asyncio.Lock)
TID = itertools.count(1)
seen_users: Dict[int, Dict[int, object]] = defaultdict(dict)  # chat -> recent speakers


# ───────────────────────── SMALL HELPERS ─────────────────────────
MONO = str.maketrans("0123456789", "𝟶𝟷𝟸𝟹𝟺𝟻𝟼𝟽𝟾𝟿")


def mono(x) -> str:
    return str(x).translate(MONO)


def qt(text: str) -> str:
    return f"<blockquote expandable>{text}</blockquote>"


def mention(u) -> str:
    if not u:
        return "ᴜsᴇʀ"
    return f'<a href="tg://user?id={u.id}">{esc(u.first_name or "User")}</a>'


def fmt_duration(sec) -> str:
    if not sec:
        return "0:00"
    sec = int(sec)
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def run(fn, *a):
    return asyncio.get_running_loop().run_in_executor(None, fn, *a)


def _bot_api(method: str, payload: dict) -> dict:
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{BOT_TOKEN}/{method}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read() or b"{}")
        except Exception:
            return {"ok": False}
    except Exception as e:
        return {"ok": False, "description": str(e)}


async def send_colored(chat_id: int, text: str, rows: list, reply_to: int = None):
    """Coloured (red/danger) inline buttons Bot API se. Na chale to normal buttons."""
    payload = {
        "chat_id": chat_id, "text": text, "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
        "reply_markup": {"inline_keyboard": rows},
    }
    if reply_to:
        payload["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
    r = await run(_bot_api, "sendMessage", payload)
    if not r.get("ok"):
        log.warning("colored send fail: %s", r)
        for row in rows:
            for b in row:
                b.pop("style", None)
        r = await run(_bot_api, "sendMessage", payload)
    if not r.get("ok"):
        kb = IKM([[IKB(b["text"], callback_data=b["callback_data"]) for b in row] for row in rows])
        return await bot.send_message(chat_id, text, reply_markup=kb,
                                      disable_web_page_preview=True)
    return r


async def safe_delete(msg):
    try:
        await msg.delete()
    except Exception:
        pass


async def rsay(m: Message, text: str, **kw):
    """Reply without quoting (the command message may already be deleted)."""
    return await m.reply_text(text, quote=False, **kw)


P, S, D = "primary", "success", "danger"  # blue, green, red
NOPREVIEW = {"is_disabled": True}


async def bapi(method: str, **payload):
    res = await run(_bot_api, method, payload)
    if not res.get("ok"):
        raise RuntimeError(res.get("description", "Bot API error"))
    return res["result"]


def B(text: str, url: str = None, cb: str = None, style: str = None) -> dict:
    d = {"text": text}
    if url:
        d["url"] = url
    if cb:
        d["callback_data"] = cb
    if style:
        d["style"] = style
    return d


def KB(rows: list) -> dict:
    return {"inline_keyboard": rows}


def sys_stats() -> str:
    up = int(time.time() - START_TIME)
    h, rem = divmod(up, 3600)
    m, s = divmod(rem, 60)
    return (
        f"➥ᴜᴘᴛɪᴍᴇ: {mono(h)}ʜ:{mono(m)}ᴍ:{mono(s)}\n"
        f"➥sᴇʀᴠᴇʀ sᴛᴏʀᴀɢᴇ: {mono(psutil.disk_usage('/').percent)}%\n"
        f"➥ᴄᴘᴜ ʟᴏᴀᴅ: {mono(psutil.cpu_percent())}%\n"
        f"➥ʀᴀᴍ ᴄᴏɴsᴜᴍᴘᴛɪᴏɴ: {mono(psutil.virtual_memory().percent)}%"
    )


def save_session(session: str) -> None:
    store.session = session
    store.save()
    with open(SESSION_FILE, "w") as f:
        json.dump({"session": session}, f)


def load_session() -> Optional[str]:
    if ENV_SESSION:
        return ENV_SESSION
    if store.session:
        return store.session
    if os.path.exists(SESSION_FILE):
        with open(SESSION_FILE) as f:
            return json.load(f).get("session")
    return None


async def log_event(text: str):
    log.info(text)
    if not store.logger:
        return
    try:
        await bot.send_message(LOG_GROUP_ID or OWNER_ID, f"📝 {text}")
    except Exception:
        pass


def assistant_ready() -> bool:
    return assistant is not None and calls is not None


# ───────────────────────── MUSIC API / YT-DLP ─────────────────────────
def _ydl_opts(**extra) -> dict:
    o = {"quiet": True, "no_warnings": True, "noplaylist": True, "skip_download": True}
    if COOKIES_FILE and os.path.exists(COOKIES_FILE):
        o["cookiefile"] = COOKIES_FILE
    o.update(extra)
    return o


def _meta(query: str) -> dict:
    m = YT_ID_RE.search(query)
    target = query if query.startswith("http") else f"ytsearch1:{query}"
    try:
        with YoutubeDL(_ydl_opts(extract_flat=True)) as ydl:
            info = ydl.extract_info(target, download=False)
            if "entries" in info:
                info = info["entries"][0]
        vid = info.get("id") or (m.group(1) if m else None)
        title = info.get("title") or vid
        dur = info.get("duration")
    except Exception:
        if not m:
            raise
        vid, title, dur = m.group(1), m.group(1), None
    return {
        "vid": vid,
        "title": title,
        "duration": dur,
        "link": f"https://youtu.be/{vid}",
        "thumb": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
    }


def _find_url(obj) -> Optional[str]:
    keys = ("url", "stream_url", "streamUrl", "stream", "audio_url", "audioUrl",
            "video_url", "videoUrl", "audio", "video", "link", "download_url",
            "downloadUrl", "src")
    if isinstance(obj, str):
        return obj if obj.startswith("http") else None
    if isinstance(obj, dict):
        for k in keys:
            if k in obj:
                u = _find_url(obj[k])
                if u:
                    return u
        for v in obj.values():
            u = _find_url(v)
            if u:
                return u
    if isinstance(obj, list):
        for v in obj:
            u = _find_url(v)
            if u:
                return u
    return None


def _api_stream(kind: str, vid: str) -> str:
    """kind = audio | video | live"""
    if not MUSIC_API_KEY:
        raise RuntimeError("MUSIC_API_KEY is not set")
    req = urllib.request.Request(
        f"{MUSIC_API_BASE}/{kind}/{vid}?key={MUSIC_API_KEY}", headers=UA
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        ctype = resp.headers.get("Content-Type", "").lower()
        if "json" in ctype or "text" in ctype:
            body = resp.read(1_000_000).decode("utf-8", "ignore")
            try:
                url = _find_url(json.loads(body))
            except ValueError:
                url = body.strip() if body.strip().startswith("http") else None
            if not url:
                raise RuntimeError(f"API response has no URL: {body[:150]}")
            return url
        return resp.geturl()


def _ytdlp_stream(vid: str, video: bool) -> str:
    fmt = "best[height<=720]/best" if video else "bestaudio/best"
    with YoutubeDL(_ydl_opts(format=fmt)) as ydl:
        return ydl.extract_info(f"https://youtu.be/{vid}", download=False)["url"]


def _probe_duration(url: str) -> Optional[int]:
    """Duration pata na ho to ffprobe se stream ki asli duration nikalta hai."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", url],
            capture_output=True, text=True, timeout=25,
        ).stdout.strip()
        return int(float(out))
    except Exception as e:
        log.warning("ffprobe fail: %s", e)
        return None


def _resolve(track: dict) -> str:
    kind = "live" if track["live"] else ("video" if track["video"] else "audio")
    try:
        return _api_stream(kind, track["vid"])
    except Exception as e:
        log.warning("API fail (%s): %s -> yt-dlp fallback", track["vid"], e)
        return _ytdlp_stream(track["vid"], track["video"])


def _download(url: str, kind: str, vid: str) -> str:
    folder = os.path.join(DATA_DIR, "dl")
    os.makedirs(folder, exist_ok=True)
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=60) as r:
        ct = r.headers.get("Content-Type", "").split(";")[0].lower()
        ext = {"audio/mpeg": ".mp3", "audio/mp4": ".m4a", "audio/webm": ".webm",
               "video/webm": ".webm"}.get(ct, ".mp3" if kind == "audio" else ".mp4")
        path = os.path.join(folder, f"{vid}{ext}")
        size = 0
        with open(path, "wb") as f:
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                size += len(chunk)
                if size > 49 * 1024 * 1024:
                    raise RuntimeError("File is larger than 50MB")
                f.write(chunk)
    return path


# ───────────────────────── ASSISTANT / CALLS ─────────────────────────
async def start_assistant(session: str) -> None:
    global assistant, calls
    if assistant:
        try:
            await assistant.stop()
        except Exception:
            pass
    assistant = Client(
        "assistant", api_id=API_ID, api_hash=API_HASH,
        session_string=session, in_memory=True,
    )
    await assistant.start()
    calls = PyTgCalls(assistant)

    flt = fl.stream_end
    if isinstance(flt, type):
        flt = flt()

    @calls.on_update(flt)
    async def _on_end(_, update: Update):
        try:
            t = update.chat_id
            log.info("stream_end event aaya (chat %s)", t)
            if time.time() - last_wd.get(t, 0) < 12:
                return  # watchdog already next track chala chuka
            qu = queues.get(t)
            # seek/speed fail hua (stream turant khatam) -> normal play pe wapas
            if qu and qu[0].get("special") and time.time() - qu[0].get("started", 0) < 4:
                qu[0]["special"] = False
                speeds[t] = 1.0
                await bot.send_message(
                    notify.get(t, t),
                    "⚠️ sᴇᴇᴋ/sᴘᴇᴇᴅ ᴘᴀʀᴀᴍᴇᴛᴇʀ ɪsɴ'ᴛ ᴡᴏʀᴋɪɴɢ, ɢᴏɪɴɢ ʙᴀᴄᴋ ᴛᴏ ɴᴏʀᴍᴀʟ ᴘʟᴀʏ.",
                )
                return await begin(t, qu[0])
            await advance(t, from_end=True)
        except Exception as e:
            log.error("stream_end handler error: %s", e)

    await calls.start()
    me = await assistant.get_me()
    log.info("✅ Assistant: %s (%s)", me.first_name, me.id)


async def assistant_in_chat(target: int) -> bool:
    try:
        await assistant.get_chat_member(target, "me")
        return True
    except Exception:
        return False


async def join_assistant(target: int) -> bool:
    try:
        link = await bot.export_chat_invite_link(target)
        await assistant.join_chat(link)
        return True
    except UserAlreadyParticipant:
        return True
    except Exception as e:
        log.warning("invite link join fail: %s", e)
    try:
        chat = await bot.get_chat(target)
        if chat.username:
            await assistant.join_chat(chat.username)
            return True
    except UserAlreadyParticipant:
        return True
    except Exception as e:
        log.warning("username join fail: %s", e)
    return False


# ───────────────────────── PERMISSIONS ─────────────────────────
async def is_auth(chat_id: int, uid: int) -> bool:
    if uid in SUDO or uid in store.auth.get(chat_id, set()):
        return True
    try:
        mem = await bot.get_chat_member(chat_id, uid)
        return mem.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
    except Exception:
        return False


async def is_chat_admin(chat_id: int, uid: int) -> bool:
    if uid in SUDO:
        return True
    try:
        mem = await bot.get_chat_member(chat_id, uid)
        return mem.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
    except Exception:
        return False


async def check_m(m: Message) -> bool:
    if not m.from_user:  # anonymous admin
        return bool(m.sender_chat and m.sender_chat.id == m.chat.id)
    return await is_auth(m.chat.id, m.from_user.id)


async def get_target_user(m: Message):
    if m.reply_to_message and m.reply_to_message.from_user:
        return m.reply_to_message.from_user
    if len(m.command) > 1:
        arg = m.command[1].lstrip("@")
        try:
            return await bot.get_users(int(arg) if arg.lstrip("-").isdigit() else arg)
        except Exception:
            return None
    return None


# ───────────────────────── UI TEXTS ─────────────────────────
STYLE_NAME = "𓍼 ໋݊♩ 𝛢 𝐒 𝐇 𝐈 𝐒 𝐇‌ ᯤ‌™"
DEV_NAME = "\u3164\u3164" + STYLE_NAME

POWERED = (
    "•──────────────────────•\n"
    f'⌯ ᴩᴏᴡєʀєᴅ ʙʏ »  <a href="{OWNER_URL}">{STYLE_NAME}</a>\n'
    "•──────────────────────•"
)


def start_caption(user) -> str:
    return (
        qt(f"<b>ʜᴇʏ ʙᴀʙʏ ♡ {mention(user)}</b>") + "\n"
        + qt(
            f"<b>⊙ ɪ'ᴍ {esc(BOT_NAME)} ~ ꜰᴀsᴛ &amp; ᴘᴏᴡᴇʀꜰᴜʟ ᴠᴄ ᴍᴜsɪᴄ ʙᴏᴛ ꜰᴏʀ ᴛᴇʟᴇɢʀᴀᴍ.\n"
            "⊙ ᴄʀʏsᴛᴀʟ ᴄʟᴇᴀʀ ǫᴜᴀʟɪᴛʏ • ᴢᴇʀᴏ ʟᴀɢ • ɴᴏɴ-sᴛᴏᴘ ᴍᴜsɪᴄ ꜰʟᴏᴡ.\n"
            "⊙ ᴘᴏᴡᴇʀᴇᴅ ʙʏ ʟɪɢʜᴛɴɪɴɢ-ꜰᴀsᴛ ʏᴏᴜᴛᴜʙᴇ ᴀᴘɪ.\n"
            "•—— ··· ———— ·· ———— ··· ——•</b>"
        ) + "\n"
        + qt(f"<b>{sys_stats()}</b>") + "\n"
        + POWERED + "\n"
        + qt(
            "<b>⊙ ᴛᴀᴘ ᴛʜᴇ ʜᴇʟᴘ ʙᴜᴛᴛᴏɴ ᴛᴏ ᴇxᴘʟᴏʀᴇ ᴀʟʟ ᴍʏ ᴍᴏᴅᴜʟᴇs ᴀɴᴅ ᴄᴏᴍᴍᴀɴᴅs.</b>"
        )
    )


def start_markup() -> dict:
    add = (f"https://t.me/{BOT_USER}?startgroup=true"
           "&admin=invite_users+manage_video_chats+delete_messages+pin_messages")
    return KB([
        [B("˹ ᴛᴧᴘ ᴛσσ sєє ϻᴧɢɪᴄ ˼", url=add, style=P)],
        [B("˹ ηєᴛᴡσʀᴋ ˼", url=WEBSITE_URL, style=P), B("˹ ᴧsʜɪsʜ ᴛυηєs ˼", url=TUNES_URL, style=P)],
        [B("˹ sυᴘᴘσʀᴛ ˼", url=SUPPORT_URL), B("˹ ϻʏ ʜσϻє ˼", url=HOME_URL)],
        [B("˹ ʜєʟᴘ ᴧηᴅ ᴄσϻϻᴧηᴅs ˼", cb="help:main")],
        [B("˹ ϻʏ ϻᴧsᴛєʀ ˼", url=OWNER_URL, style=D)],
    ])


HELP_MAIN = (
    "ᴄʜᴏᴏsᴇ ᴛʜᴇ ᴄᴀᴛᴇɢᴏʀʏ ғᴏʀ ᴡʜɪᴄʜ ʏᴏᴜ ᴡᴀɴɴᴀ ɢᴇᴛ ʜᴇʟᴩ.\n"
    f'ᴀsᴋ ʏᴏᴜʀ ᴅᴏᴜʙᴛs ᴀᴛ <a href="{SUPPORT_URL}">sᴜᴘᴘᴏʀᴛ ᴄʜᴀᴛ</a>\n\n'
    "ᴀʟʟ ᴄᴏᴍᴍᴀɴᴅs ᴄᴀɴ ʙᴇ ᴜsᴇᴅ ᴡɪᴛʜ : /"
)

HELP_BTNS = [
    ("ᴀᴅᴍɪɴ", "admin"), ("ᴀᴜᴛʜ", "auth"), ("ɢ-ᴄᴀsᴛ", "gcast"),
    ("ʙʟ-ᴄʜᴀᴛ", "blchat"), ("ʙʟ-ᴜsᴇʀs", "bluser"), ("ᴄ-ᴘʟᴀʏ", "cplay"),
    ("ɢ-ʙᴀɴ", "gban"), ("ʟᴏᴏᴘ", "loop"), ("ʟᴏɢ", "log"),
    ("ᴘɪɴɢ", "ping"), ("ᴘʟᴀʏ", "play"), ("sʜᴜғғʟᴇ", "shuffle"),
    ("sᴇᴇᴋ", "seek"), ("ᴛᴀɢ", "tag"), ("ꜰᴜɴ", "fun"), ("ᴛᴏᴏʟs", "tools"), ("sᴜᴅᴏ", "sudo"), ("sᴘᴇᴇᴅ", "speed"),
]


def help_markup() -> dict:
    rows = []
    for i in range(0, len(HELP_BTNS), 3):
        rows.append([B(n, cb=f"help:{k}") for n, k in HELP_BTNS[i:i + 3]])
    rows.append([B("ᴍᴀss ᴀᴄᴛɪᴏɴ", cb="help:mass"), B("ᴏᴡɴᴇʀ", url=OWNER_URL)])
    rows.append([B("◉ ʙᴀᴄᴋ ◉", cb="help:back")])
    return KB(rows)


def back_markup() -> dict:
    return KB([[B("◉ ʙᴀᴄᴋ ◉", cb="help:main")]])


HELP = {
"admin": """<b>ᴀᴅᴍɪɴ ᴄᴏᴍᴍᴀɴᴅs :</b>

ᴊᴜsᴛ ᴀᴅᴅ ᴄ ɪɴ ᴛʜᴇ sᴛᴀʀᴛɪɴɢ ᴏғ ᴛʜᴇ ᴄᴏᴍᴍᴀɴᴅs ᴛᴏ ᴜsᴇ ᴛʜᴇᴍ ғᴏʀ ᴄʜᴀɴɴᴇʟ.

/pause : ᴩᴀᴜsᴇ ᴛʜᴇ ᴄᴜʀʀᴇɴᴛ ᴩʟᴀʏɪɴɢ sᴛʀᴇᴀᴍ.

/resume : ʀᴇsᴜᴍᴇ ᴛʜᴇ ᴩᴀᴜsᴇᴅ sᴛʀᴇᴀᴍ.

/skip : sᴋɪᴩ ᴛʜᴇ ᴄᴜʀʀᴇɴᴛ ᴩʟᴀʏɪɴɢ sᴛʀᴇᴀᴍ ᴀɴᴅ sᴛᴀʀᴛ sᴛʀᴇᴀᴍɪɴɢ ᴛʜᴇ ɴᴇxᴛ ᴛʀᴀᴄᴋ ɪɴ ǫᴜᴇᴜᴇ.

/end ᴏʀ /stop : ᴄʟᴇᴀʀs ᴛʜᴇ ǫᴜᴇᴜᴇ ᴀɴᴅ ᴇɴᴅ ᴛʜᴇ ᴄᴜʀʀᴇɴᴛ ᴩʟᴀʏɪɴɢ sᴛʀᴇᴀᴍ.

/player : ɢᴇᴛ ᴀ ɪɴᴛᴇʀᴀᴄᴛɪᴠᴇ ᴩʟᴀʏᴇʀ ᴩᴀɴᴇʟ.

/queue : sʜᴏᴡs ᴛʜᴇ ǫᴜᴇᴜᴇᴅ ᴛʀᴀᴄᴋs ʟɪsᴛ.""",
"auth": """<b>ᴀᴜᴛʜ ᴜsᴇʀs :</b>

ᴀᴜᴛʜ ᴜsᴇʀs ᴄᴀɴ ᴜsᴇ ᴀᴅᴍɪɴ ʀɪɢʜᴛs ɪɴ ᴛʜᴇ ʙᴏᴛ ᴡɪᴛʜᴏᴜᴛ ᴀᴅᴍɪɴ ʀɪɢʜᴛs ɪɴ ᴛʜᴇ ᴄʜᴀᴛ.

/auth [ᴜsᴇʀɴᴀᴍᴇ/ᴜsᴇʀ_ɪᴅ] : ᴀᴅᴅ ᴀ ᴜsᴇʀ ᴛᴏ ᴀᴜᴛʜ ʟɪsᴛ ᴏғ ᴛʜᴇ ʙᴏᴛ.
/unauth [ᴜsᴇʀɴᴀᴍᴇ/ᴜsᴇʀ_ɪᴅ] : ʀᴇᴍᴏᴠᴇ ᴀ ᴀᴜᴛʜ ᴜsᴇʀs ғʀᴏᴍ ᴛʜᴇ ᴀᴜᴛʜ ᴜsᴇʀs ʟɪsᴛ.
/authusers : sʜᴏᴡs ᴛʜᴇ ʟɪsᴛ ᴏғ ᴀᴜᴛʜ ᴜsᴇʀs ᴏғ ᴛʜᴇ ɢʀᴏᴜᴩ.""",
"gcast": """<b>ʙʀᴏᴀᴅᴄᴀsᴛ ғᴇᴀᴛᴜʀᴇ [ᴏɴʟʏ ғᴏʀ sᴜᴅᴏᴇʀs] :</b>

/broadcast [ᴍᴇssᴀɢᴇ ᴏʀ ʀᴇᴩʟʏ ᴛᴏ ᴀ ᴍᴇssᴀɢᴇ] : ʙʀᴏᴀᴅᴄᴀsᴛ ᴀ ᴍᴇssᴀɢᴇ ᴛᴏ sᴇʀᴠᴇᴅ ᴄʜᴀᴛs ᴏғ ᴛʜᴇ ʙᴏᴛ.

<b>ʙʀᴏᴀᴅᴄᴀsᴛɪɴɢ ᴍᴏᴅᴇs :</b>
-pin : ᴩɪɴs ʏᴏᴜʀ ʙʀᴏᴀᴅᴄᴀsᴛᴇᴅ ᴍᴇssᴀɢᴇs ɪɴ sᴇʀᴠᴇᴅ ᴄʜᴀᴛs.
-pinloud : ᴩɪɴs ʏᴏᴜʀ ʙʀᴏᴀᴅᴄᴀsᴛᴇᴅ ᴍᴇssᴀɢᴇ ɪɴ sᴇʀᴠᴇᴅ ᴄʜᴀᴛs ᴀɴᴅ sᴇɴᴅ ɴᴏᴛɪғɪᴄᴀᴛɪᴏɴ ᴛᴏ ᴛʜᴇ ᴍᴇᴍʙᴇʀs.
-user : ʙʀᴏᴀᴅᴄᴀsᴛs ᴛʜᴇ ᴍᴇssᴀɢᴇ ᴛᴏ ᴛʜᴇ ᴜsᴇʀs ᴡʜᴏ ʜᴀᴠᴇ sᴛᴀʀᴛᴇᴅ ʏᴏᴜʀ ʙᴏᴛ.
-assistant : ʙʀᴏᴀᴅᴄᴀsᴛ ʏᴏᴜʀ ᴍᴇssᴀɢᴇ ғʀᴏᴍ ᴛʜᴇ ᴀssɪsᴛᴀɴᴛ ᴀᴄᴄᴏᴜɴᴛ ᴏғ ᴛʜᴇ ʙᴏᴛ.
-nobot : ғᴏʀᴄᴇs ᴛʜᴇ ʙᴏᴛ ᴛᴏ ɴᴏᴛ ʙʀᴏᴀᴅᴄᴀsᴛ ᴛʜᴇ ᴍᴇssᴀɢᴇ..

<b>ᴇxᴀᴍᴩʟᴇ:</b> /broadcast -user -assistant -pin ᴛᴇsᴛɪɴɢ ʙʀᴏᴀᴅᴄᴀsᴛ""",
"blchat": """<b>ᴄʜᴀᴛ ʙʟᴀᴄᴋʟɪsᴛ ғᴇᴀᴛᴜʀᴇ : [ᴏɴʟʏ ғᴏʀ sᴜᴅᴏᴇʀs]</b>

ʀᴇsᴛʀɪᴄᴛ sʜɪᴛ ᴄʜᴀᴛs ᴛᴏ ᴜsᴇ ᴏᴜʀ ᴘʀᴇᴄɪᴏᴜs ʙᴏᴛ.

/blacklistchat [ᴄʜᴀᴛ ɪᴅ] : ʙʟᴀᴄᴋʟɪsᴛ ᴀ ᴄʜᴀᴛ ғʀᴏᴍ ᴜsɪɴɢ ᴛʜᴇ ʙᴏᴛ.
/whitelistchat [ᴄʜᴀᴛ ɪᴅ] : ᴡʜɪᴛᴇʟɪsᴛ ᴛʜᴇ ʙʟᴀᴄᴋʟɪsᴛᴇᴅ ᴄʜᴀᴛ.
/blacklistedchat : sʜᴏᴡs ᴛʜᴇ ʟɪsᴛ ᴏғ ʙʟᴀᴄᴋʟɪsᴛᴇᴅ ᴄʜᴀᴛs.""",
"bluser": """<b>ʙʟᴏᴄᴋ ᴜsᴇʀs: [ᴏɴʟʏ ғᴏʀ sᴜᴅᴏᴇʀs]</b>

sᴛᴀʀᴛs ɪɢɴᴏʀɪɴɢ ᴛʜᴇ ʙʟᴀᴄᴋʟɪsᴛᴇᴅ ᴜsᴇʀ, sᴏ ᴛʜᴀᴛ ʜᴇ ᴄᴀɴ'ᴛ ᴜsᴇ ʙᴏᴛ ᴄᴏᴍᴍᴀɴᴅs.

/block [ᴜsᴇʀɴᴀᴍᴇ ᴏʀ ʀᴇᴩʟʏ ᴛᴏ ᴀ ᴜsᴇʀ] : ʙʟᴏᴄᴋ ᴛʜᴇ ᴜsᴇʀ ғʀᴏᴍ ᴏᴜʀ ʙᴏᴛ.
/unblock [ᴜsᴇʀɴᴀᴍᴇ ᴏʀ ʀᴇᴩʟʏ ᴛᴏ ᴀ ᴜsᴇʀ] : ᴜɴʙʟᴏᴄᴋs ᴛʜᴇ ʙʟᴏᴄᴋᴇᴅ ᴜsᴇʀ.
/blockedusers : sʜᴏᴡs ᴛʜᴇ ʟɪsᴛ ᴏғ ʙʟᴏᴄᴋᴇᴅ ᴜsᴇʀs.""",
"cplay": """<b>ᴄʜᴀɴɴᴇʟ ᴩʟᴀʏ ᴄᴏᴍᴍᴀɴᴅs:</b>

ʏᴏᴜ ᴄᴀɴ sᴛʀᴇᴀᴍ ᴀᴜᴅɪᴏ/ᴠɪᴅᴇᴏ ɪɴ ᴄʜᴀɴɴᴇʟ.

/cplay : sᴛᴀʀᴛs sᴛʀᴇᴀᴍɪɴɢ ᴛʜᴇ ʀᴇǫᴜᴇsᴛᴇᴅ ᴀᴜᴅɪᴏ ᴛʀᴀᴄᴋ ᴏɴ ᴄʜᴀɴɴᴇʟ's ᴠɪᴅᴇᴏᴄʜᴀᴛ.
/cvplay : sᴛᴀʀᴛs sᴛʀᴇᴀᴍɪɴɢ ᴛʜᴇ ʀᴇǫᴜᴇsᴛᴇᴅ ᴠɪᴅᴇᴏ ᴛʀᴀᴄᴋ ᴏɴ ᴄʜᴀɴɴᴇʟ's ᴠɪᴅᴇᴏᴄʜᴀᴛ.
/cplayforce or /cvplayforce : sᴛᴏᴩs ᴛʜᴇ ᴏɴɢᴏɪɴɢ sᴛʀᴇᴀᴍ ᴀɴᴅ sᴛᴀʀᴛs sᴛʀᴇᴀᴍɪɴɢ ᴛʜᴇ ʀᴇǫᴜᴇsᴛᴇᴅ ᴛʀᴀᴄᴋ.

/channelplay [ᴄʜᴀᴛ ᴜsᴇʀɴᴀᴍᴇ ᴏʀ ɪᴅ] ᴏʀ [ᴅɪsᴀʙʟᴇ] : ᴄᴏɴɴᴇᴄᴛ ᴄʜᴀɴɴᴇʟ ᴛᴏ ᴀ ɢʀᴏᴜᴩ ᴀɴᴅ sᴛᴀʀᴛs sᴛʀᴇᴀᴍɪɴɢ ᴛʀᴀᴄᴋs ʙʏ ᴛʜᴇ ʜᴇʟᴩ ᴏғ ᴄᴏᴍᴍᴀɴᴅs sᴇɴᴛ ɪɴ ɢʀᴏᴜᴩ.""",
"gban": """<b>ɢʟᴏʙᴀʟ ʙᴀɴ ғᴇᴀᴛᴜʀᴇ [ᴏɴʟʏ ғᴏʀ sᴜᴅᴏᴇʀs] :</b>

/gban [ᴜsᴇʀɴᴀᴍᴇ ᴏʀ ʀᴇᴩʟʏ ᴛᴏ ᴀ ᴜsᴇʀ] : ɢʟᴏʙᴀʟʟʏ ʙᴀɴs ᴛʜᴇ ᴜsᴇʀ ғʀᴏᴍ ᴀʟʟ ᴛʜᴇ sᴇʀᴠᴇᴅ ᴄʜᴀᴛs ᴀɴᴅ ʙʟᴀᴄᴋʟɪsᴛ ʜɪᴍ ғʀᴏᴍ ᴜsɪɴɢ ᴛʜᴇ ʙᴏᴛ.
/ungban [ᴜsᴇʀɴᴀᴍᴇ ᴏʀ ʀᴇᴩʟʏ ᴛᴏ ᴀ ᴜsᴇʀ] : ɢʟᴏʙᴀʟʟʏ ᴜɴʙᴀɴs ᴛʜᴇ ɢʟᴏʙᴀʟʟʏ ʙᴀɴɴᴇᴅ ᴜsᴇʀ.
/gbannedusers : sʜᴏᴡs ᴛʜᴇ ʟɪsᴛ ᴏғ ɢʟᴏʙᴀʟʟʏ ʙᴀɴɴᴇᴅ ᴜsᴇʀs.""",
"loop": """<b>ʟᴏᴏᴘ sᴛʀᴇᴀᴍ :</b>

sᴛᴀʀᴛs sᴛʀᴇᴀᴍɪɴɢ ᴛʜᴇ ᴏɴɢᴏɪɴɢ sᴛʀᴇᴀᴍ ɪɴ ʟᴏᴏᴘ

/loop [enable/disable] : ᴇɴᴀʙʟᴇs/ᴅɪsᴀʙʟᴇs ʟᴏᴏᴘ ғᴏʀ ᴛʜᴇ ᴏɴɢᴏɪɴɢ sᴛʀᴇᴀᴍ
/loop [1, 2, 3, ...] : ᴇɴᴀʙʟᴇs ᴛʜᴇ ʟᴏᴏᴘ ғᴏʀ ᴛʜᴇ ɢɪᴠᴇɴ ᴠᴀʟᴜᴇ.""",
"log": """<b>ᴍᴀɪɴᴛᴇɴᴀɴᴄᴇ ᴍᴏᴅᴇ [ᴏɴʟʏ ғᴏʀ sᴜᴅᴏᴇʀs] :</b>

/logs : ɢᴇᴛ ʟᴏɢs ᴏғ ᴛʜᴇ ʙᴏᴛ.

/logger [ᴇɴᴀʙʟᴇ/ᴅɪsᴀʙʟᴇ] : ʙᴏᴛ ᴡɪʟʟ sᴛᴀʀᴛ ʟᴏɢɢɪɴɢ ᴛʜᴇ ᴀᴄᴛɪᴠɪᴛɪᴇs ʜᴀᴩᴩᴇɴ ᴏɴ ʙᴏᴛ.

/maintenance [ᴇɴᴀʙʟᴇ/ᴅɪsᴀʙʟᴇ] : ᴇɴᴀʙʟᴇ ᴏʀ ᴅɪsᴀʙʟᴇ ᴛʜᴇ ᴍᴀɪɴᴛᴇɴᴀɴᴄᴇ ᴍᴏᴅᴇ ᴏғ ʏᴏᴜʀ ʙᴏᴛ.""",
"ping": """<b>ᴘɪɴɢ &amp; sᴛᴀᴛs :</b>

/start : sᴛᴀʀᴛs ᴛʜᴇ ᴍᴜsɪᴄ ʙᴏᴛ.
/help : ɢᴇᴛ ʜᴇʟᴩ ᴍᴇɴᴜ ᴡɪᴛʜ ᴇxᴩʟᴀɴᴀᴛɪᴏɴ ᴏғ ᴄᴏᴍᴍᴀɴᴅs.

/ping : sʜᴏᴡs ᴛʜᴇ ᴩɪɴɢ ᴀɴᴅ sʏsᴛᴇᴍ sᴛᴀᴛs ᴏғ ᴛʜᴇ ʙᴏᴛ.

/stats : sʜᴏᴡs ᴛʜᴇ ᴏᴠᴇʀᴀʟʟ sᴛᴀᴛs ᴏғ ᴛʜᴇ ʙᴏᴛ.""",
"play": """<b>ᴩʟᴀʏ ᴄᴏᴍᴍᴀɴᴅs :</b>

v : sᴛᴀɴᴅs ғᴏʀ ᴠɪᴅᴇᴏ ᴩʟᴀʏ.
force : sᴛᴀɴᴅs ғᴏʀ ғᴏʀᴄᴇ ᴩʟᴀʏ.

/play ᴏʀ /vplay : sᴛᴀʀᴛs sᴛʀᴇᴀᴍɪɴɢ ᴛʜᴇ ʀᴇǫᴜᴇsᴛᴇᴅ ᴛʀᴀᴄᴋ ᴏɴ ᴠɪᴅᴇᴏᴄʜᴀᴛ.

/playforce ᴏʀ /vplayforce : sᴛᴏᴩs ᴛʜᴇ ᴏɴɢᴏɪɴɢ sᴛʀᴇᴀᴍ ᴀɴᴅ sᴛᴀʀᴛs sᴛʀᴇᴀᴍɪɴɢ ᴛʜᴇ ʀᴇǫᴜᴇsᴛᴇᴅ ᴛʀᴀᴄᴋ.""",
"shuffle": """<b>sʜᴜғғʟᴇ ǫᴜᴇᴜᴇ :</b>

/shuffle : sʜᴜғғʟᴇ's ᴛʜᴇ ǫᴜᴇᴜᴇ.
/queue : sʜᴏᴡs ᴛʜᴇ sʜᴜғғʟᴇᴅ ǫᴜᴇᴜᴇ.""",
"seek": """<b>sᴇᴇᴋ sᴛʀᴇᴀᴍ :</b>

/seek [ᴅᴜʀᴀᴛɪᴏɴ ɪɴ sᴇᴄᴏɴᴅs] : sᴇᴇᴋ ᴛʜᴇ sᴛʀᴇᴀᴍ ᴛᴏ ᴛʜᴇ ɢɪᴠᴇɴ ᴅᴜʀᴀᴛɪᴏɴ.
/seekback [ᴅᴜʀᴀᴛɪᴏɴ ɪɴ sᴇᴄᴏɴᴅs] : ʙᴀᴄᴋᴡᴀʀᴅ sᴇᴇᴋ ᴛʜᴇ sᴛʀᴇᴀᴍ ᴛᴏ ᴛʜᴇ ɢɪᴠᴇɴ ᴅᴜʀᴀᴛɪᴏɴ.""",
"tag": """<b>Tᴀɢ ᴄᴏᴍᴍᴀɴᴅs :</b>

✿ ᴄʜᴏᴏsᴇ ᴛᴀɢ ɪɴ ʏᴏᴜʀ ᴄʜᴀᴛ ✿

๏ /gmtag ➛ ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ ᴛᴀɢ (ᴏɴᴇ ʙʏ ᴏɴᴇ)
ᴛᴀɢ sᴛᴏᴘ ⇴ /gmstop

๏ /gntag ➛ ɢᴏᴏᴅ ɴɪɢʜᴛ ᴛᴀɢ (ᴏɴᴇ ʙʏ ᴏɴᴇ)
ᴛᴀɢ sᴛᴏᴘ ⇴ /gnstop

๏ /tagall ᴏʀ /all [ᴛᴇxᴛ] ➛ ᴛᴀɢ ᴀʟʟ ᴍᴇᴍʙᴇʀs
ᴛᴀɢ sᴛᴏᴘ ⇴ /tagoff /tagstop

๏ /hitag ➛ ʀᴀɴᴅᴏᴍ ʜɪɴᴅɪ ᴍᴇssᴀɢᴇ ᴛᴀɢ
ᴛᴀɢ sᴛᴏᴘ ⇴ /histop

๏ /shayari ➛ ʀᴀɴᴅᴏᴍ sʜᴀʏᴀʀɪ ᴛᴀɢ
ᴛᴀɢ sᴛᴏᴘ ⇴ /shstop

๏ /utag [ᴛᴇxᴛ] ➛ ᴀɴʏ ᴡʀɪᴛᴛᴇɴ ᴛᴇxᴛ ᴛᴀɢ
ᴛᴀɢ sᴛᴏᴘ ⇴ /cancel

๏ /vctag ᴏʀ /lifetag ➛ ᴠᴏɪᴄᴇ ᴄʜᴀᴛ ɪɴᴠɪᴛᴇ ᴛᴀɢ
ᴛᴀɢ sᴛᴏᴘ ⇴ /vcstop /lifestop

๏ /admintag ➛ ᴛᴀɢ ᴀʟʟ ᴀᴅᴍɪɴs""",
"fun": """<b>ꜰᴜɴ ᴄᴏᴍᴍᴀɴᴅs :</b>

/love [ɴᴀᴍᴇ1] [ɴᴀᴍᴇ2] : ʟᴏᴠᴇ ᴘᴇʀᴄᴇɴᴛᴀɢᴇ.
/truth : ʀᴀɴᴅᴏᴍ ᴛʀᴜᴛʜ ǫᴜᴇsᴛɪᴏɴ.
/dare : ʀᴀɴᴅᴏᴍ ᴅᴀʀᴇ.
/dice /dart /basket /football /bowling /slot : ʀᴏʟʟ ᴀ ᴅɪᴄᴇ.
/wish [ᴛᴇxᴛ] : ᴄʜᴀɴᴄᴇ ᴏғ ʏᴏᴜʀ ᴡɪsʜ ᴄᴏᴍɪɴɢ ᴛʀᴜᴇ.
/joke : ʀᴀɴᴅᴏᴍ ᴊᴏᴋᴇ.
/afk [ʀᴇᴀsᴏɴ] : sᴇᴛ ʏᴏᴜʀsᴇʟғ ᴀғᴋ.""",
"tools": """<b>ᴛᴏᴏʟs :</b>

/id : ɢᴇᴛ ᴄʜᴀᴛ / ᴜsᴇʀ ɪᴅ.
/info [ʀᴇᴘʟʏ] : ᴜsᴇʀ ɪɴғᴏ.
/weather [ᴄɪᴛʏ] : ᴡᴇᴀᴛʜᴇʀ ɪɴғᴏ.
/tr [ʟᴀɴɢ] [ᴛᴇxᴛ] : ᴛʀᴀɴsʟᴀᴛᴇ ᴛᴇxᴛ.
/tts [ᴛᴇxᴛ] : ᴛᴇxᴛ ᴛᴏ sᴘᴇᴇᴄʜ.
/qr [ᴛᴇxᴛ] : ᴍᴀᴋᴇ ǫʀ ᴄᴏᴅᴇ.
/password [ʟᴇɴɢᴛʜ] : ʀᴀɴᴅᴏᴍ ᴘᴀssᴡᴏʀᴅ.
/calc [ᴇxᴘʀᴇssɪᴏɴ] : ᴄᴀʟᴄᴜʟᴀᴛᴏʀ.
/github [ᴜsᴇʀɴᴀᴍᴇ] : ɢɪᴛʜᴜʙ ᴘʀᴏғɪʟᴇ.
/search [ǫᴜᴇʀʏ] : ʏᴏᴜᴛᴜʙᴇ sᴇᴀʀᴄʜ.
/song [ǫᴜᴇʀʏ] : ᴅᴏᴡɴʟᴏᴀᴅ ᴀ sᴏɴɢ.""",
"sudo": """<b>sᴜᴅᴏ ᴄᴏᴍᴍᴀɴᴅs :</b>

/addsudo /delsudo : ᴀᴅᴅ / ʀᴇᴍᴏᴠᴇ sᴜᴅᴏ ᴜsᴇʀ [ᴏᴡɴᴇʀ ᴏɴʟʏ].
/sudolist : sʜᴏᴡ sᴜᴅᴏ ᴜsᴇʀs.
/activevc : ᴀᴄᴛɪᴠᴇ ᴠᴏɪᴄᴇ ᴄʜᴀᴛs.
/logger [ᴇɴᴀʙʟᴇ/ᴅɪsᴀʙʟᴇ] : ᴘʟᴀʏ ʟᴏɢs.
/maintenance [ᴇɴᴀʙʟᴇ/ᴅɪsᴀʙʟᴇ] : ᴍᴀɪɴᴛᴇɴᴀɴᴄᴇ ᴍᴏᴅᴇ.
/logs : ɢᴇᴛ ʙᴏᴛ ʟᴏɢs.
/broadcast : ʙʀᴏᴀᴅᴄᴀsᴛ ᴍᴇssᴀɢᴇ.""",
"speed": """<b>sᴘᴇᴇᴅ ᴄᴏᴍᴍᴀɴᴅs :</b>

ʏᴏᴜ ᴄᴀɴ ᴄᴏɴᴛʀᴏʟ ᴛʜᴇ ᴘʟᴀʏʙᴀᴄᴋ sᴘᴇᴇᴅ ᴏғ ᴛʜᴇ ᴏɴɢᴏɪɴɢ sᴛʀᴇᴀᴍ. [ᴀᴅᴍɪɴs ᴏɴʟʏ]

/speed or /playback : ғᴏʀ ᴀᴅᴊᴜsᴛɪɴɢ ᴛʜᴇ ᴀᴜᴅɪᴏ ᴘʟᴀʏʙᴀᴄᴋ sᴘᴇᴇᴅ ɪɴ ɢʀᴏᴜᴘ.
/cspeed or /cplayback : ғᴏʀ ᴀᴅᴊᴜsᴛɪɴɢ ᴛʜᴇ ᴀᴜᴅɪᴏ ᴘʟᴀʏʙᴀᴄᴋ sᴘᴇᴇᴅ ɪɴ ᴄʜᴀɴɴᴇʟ.""",
"mass": """<b>ᴍᴀꜱꜱ ᴀᴄᴛɪᴏɴ ᴄᴏᴍᴍᴀɴᴅs :</b>

ɴᴏᴛᴇ : ᴍᴀꜱꜱ ᴀᴄᴛɪᴏɴ ᴏɴʟʏ ᴄᴀɴ ᴜꜱᴇ ɢʀᴏᴜᴘ ᴏᴡɴᴇʀ.

/banall : ʙᴀɴ ᴀʟʟ ɢʀᴏᴜᴘ ᴍᴇᴍʙᴇʀꜱ.
/unbanall : ᴜɴʙᴀɴ ᴀʟʟ ʙᴀɴɴᴇᴅ ɢʀᴏᴜᴘ ᴍᴇᴍʙᴇʀꜱ.
/muteall : ᴍᴜᴛᴇ ᴀʟʟ ɢʀᴏᴜᴘ ᴍᴇᴍʙᴇʀꜱ.
/unmuteall : ᴜɴᴍᴜᴛᴇ ᴀʟʟ ᴍᴜᴛᴇᴅ ɢʀᴏᴜᴘ ᴍᴇᴍʙᴇʀꜱ.
/kickall : ᴋɪᴄᴋ ᴀʟʟ ɢʀᴏᴜᴘ ᴍᴇᴍʙᴇʀꜱ.
/unpinall : ᴜɴᴘɪɴᴅ ᴀʟʟ ᴘɪɴɴᴇᴅ ᴍᴇꜱꜱᴇɢᴇꜱ ɪɴ ɢʀᴏᴜᴘ.""",
}


# ───────────────────────── LOGGER / ERROR REPORTING ─────────────────────────
ERR_TXT = "⚠️ sᴏᴍᴇᴛʜɪɴɢ ᴡᴇɴᴛ ᴡʀᴏɴɢ ᴡʜɪʟᴇ ᴘʀᴏᴄᴇssɪɴɢ ʏᴏᴜʀ ǫᴜᴇʀʏ.\n\n📝 ᴇxᴄᴇᴘᴛɪᴏɴ : <code>{}</code>"


def log_target() -> int:
    return LOG_GROUP_ID or (OWNER_ID if store.logger else 0)


async def _tg_error_log(msg: str):
    target = log_target()
    if not target:
        return
    try:
        await bapi("sendMessage", chat_id=target, parse_mode="HTML",
                   text="<b>❌ ʙᴏᴛ ᴇʀʀᴏʀ ʟᴏɢ</b>\n<blockquote expandable><code>"
                        + esc(msg[-3200:]) + "</code></blockquote>")
    except Exception:
        pass


async def report_error(chat_id: int, e: Exception, where: str = ""):
    """User ko exception ka naam batata hai, poora traceback log group me jata hai."""
    log.error("%s error: %s: %s", where, type(e).__name__, e, exc_info=e)
    try:
        await bot.send_message(chat_id, ERR_TXT.format(esc(type(e).__name__)))
    except Exception:
        pass


async def play_log(m: Message, query: str, kind: str):
    if not store.logger:
        return
    target = LOG_GROUP_ID or OWNER_ID
    if m.chat.id == target:
        return
    u = m.from_user
    chat_user = f"@{m.chat.username}" if m.chat.username else "ᴘʀɪᴠᴀᴛᴇ ɢʀᴏᴜᴘ 🔒"
    user_name = f"@{u.username}" if u and u.username else "No Username"
    text = (
        f"<blockquote><b>❖ {esc(BOT_NAME)} ᴘʟᴀʏ ʟᴏɢ</b>\n\n"
        f"<b>● ᴄʜᴀᴛ ɪᴅ ➠</b> <code>{m.chat.id}</code>\n"
        f"<b>● ᴄʜᴀᴛ ɴᴀᴍᴇ ➠</b> {esc(m.chat.title or '')}\n"
        f"<b>● ᴄʜᴀᴛ ᴜsᴇʀɴᴀᴍᴇ ➠</b> {esc(chat_user)}\n\n"
        f"<b>● ᴜsᴇʀ ɪᴅ ➠</b> <code>{u.id if u else 0}</code>\n"
        f"<b>● ɴᴀᴍᴇ ➠</b> {mention(u)}\n"
        f"<b>● ᴜsᴇʀɴᴀᴍᴇ ➠</b> {esc(user_name)}\n\n"
        f"<b>● ǫᴜᴇʀʏ ➠</b> {esc(query[:200])}\n"
        f"<b>● sᴛʀᴇᴀᴍᴛʏᴘᴇ ➠</b> {kind}</blockquote>"
    )
    try:
        await bot.send_message(target, text, disable_web_page_preview=True)
    except Exception:
        pass


async def startup_log():
    if not LOG_GROUP_ID:
        return
    try:
        await bot.send_message(
            LOG_GROUP_ID,
            f"✅ <b>{esc(BOT_NAME)} sᴛᴀʀᴛᴇᴅ</b>\n\n"
            f"<b>ᴍᴏɴɢᴏᴅʙ :</b> {'ᴄᴏɴɴᴇᴄᴛᴇᴅ' if _mongo() is not None else 'ɴᴏᴛ sᴇᴛ (ᴜsɪɴɢ ᴊsᴏɴ ғɪʟᴇ)'}\n"
            f"<b>ʟᴏɢɢᴇʀ :</b> {'ᴇɴᴀʙʟᴇᴅ' if store.logger else 'ᴅɪsᴀʙʟᴇᴅ'}",
        )
    except Exception as e:
        log.warning("startup log fail: %s", e)


# ───────────────────────── PANEL SENDER ─────────────────────────
def plain_len(text: str) -> int:
    return len(re.sub(r"<[^>]+>", "", text))


async def send_panel(chat_id: int, text: str, markup: dict):
    base = {"chat_id": chat_id, "parse_mode": "HTML", "reply_markup": markup}
    if store.photo and plain_len(text) <= 1024:
        try:
            return await bapi("sendPhoto", photo=store.photo, caption=text, **base)
        except Exception as e:
            log.warning("panel photo fail: %s", e)
    return await bapi("sendMessage", text=text, link_preview_options=NOPREVIEW, **base)


async def show_panel(cq, text: str, markup: dict):
    msg = cq.message
    want_photo = bool(store.photo) and plain_len(text) <= 1024
    base = {"chat_id": msg.chat.id, "message_id": msg.id,
            "parse_mode": "HTML", "reply_markup": markup}
    try:
        if msg.photo and want_photo:
            await bapi("editMessageCaption", caption=text, **base)
        elif (not msg.photo) and not want_photo:
            await bapi("editMessageText", text=text, link_preview_options=NOPREVIEW, **base)
        else:
            await msg.delete()
            await send_panel(msg.chat.id, text, markup)
    except RuntimeError as e:
        if "not modified" not in str(e).lower():
            raise


# ───────────────────────── GUARD (blacklist / maintenance) ─────────────────────────
@bot.on_message(filters.incoming, group=-1)
async def guard(_, m: Message):
    uid = m.from_user.id if m.from_user else 0
    if m.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP) and m.from_user and not m.from_user.is_bot:
        seen_users[m.chat.id][m.from_user.id] = m.from_user
    if m.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        if m.chat.id not in store.chats:
            store.chats.add(m.chat.id)
            store.save()
    elif m.chat.type == ChatType.PRIVATE and uid not in store.users:
        store.users.add(uid)
        store.save()
    if uid in SUDO:
        return
    if m.chat.id in store.bl_chats:
        try:
            await bot.leave_chat(m.chat.id)
        except Exception:
            pass
        m.stop_propagation()
    if uid in store.bl_users or uid in store.gbanned:
        m.stop_propagation()
    if store.maintenance and (m.text or "").startswith("/"):
        await m.reply_text("🛠 ʙᴏᴛ ɪs ᴜɴᴅᴇʀ ᴍᴀɪɴᴛᴇɴᴀɴᴄᴇ, ᴘʟᴇᴀsᴇ ᴛʀʏ ʟᴀᴛᴇʀ.")
        m.stop_propagation()


@bot.on_callback_query(group=-1)
async def cb_guard(_, cq):
    uid = cq.from_user.id
    if uid in SUDO:
        return
    if uid in store.bl_users or uid in store.gbanned:
        await cq.answer("❌ ʏᴏᴜ ᴀʀᴇ ʙʟᴏᴄᴋᴇᴅ.", show_alert=True)
        cq.stop_propagation()


@bot.on_message(filters.new_chat_members)
async def new_members(_, m: Message):
    me = await bot.get_me()
    for u in m.new_chat_members:
        if u.id == me.id:
            await log_event(f"Bot added to {m.chat.title} ({m.chat.id})")
        elif u.id in store.gbanned:
            try:
                await bot.ban_chat_member(m.chat.id, u.id)
            except Exception:
                pass


# ───────────────────────── START / HELP ─────────────────────────
@bot.on_message(filters.command("start"))
async def start_cmd(_, m: Message):
    await send_panel(m.chat.id, start_caption(m.from_user), start_markup())


@bot.on_message(filters.command("help"))
async def help_cmd(_, m: Message):
    await send_panel(m.chat.id, HELP_MAIN, help_markup())


@bot.on_callback_query(filters.regex(r"^help:"))
async def help_cb(_, cq):
    key = cq.data.split(":", 1)[1]
    if key == "main":
        await show_panel(cq, HELP_MAIN, help_markup())
    elif key == "back":
        await show_panel(cq, start_caption(cq.from_user), start_markup())
    elif key in HELP:
        await show_panel(cq, HELP[key], back_markup())
    await cq.answer()


@bot.on_message(filters.command("add_photo") & SUDO_F)
async def add_photo(_, m: Message):
    src = m if m.photo else m.reply_to_message
    if not src or not src.photo:
        return await m.reply_text("❌ ʀᴇᴘʟʏ ᴛᴏ ᴀ ᴘʜᴏᴛᴏ ᴡɪᴛʜ <code>/add_photo</code> ᴏʀ sᴇɴᴅ ᴀ ᴘʜᴏᴛᴏ ᴡɪᴛʜ ɪᴛ ɪɴ ᴛʜᴇ ᴄᴀᴘᴛɪᴏɴ.")
    store.photo = src.photo.file_id
    store.save()
    await m.reply_text("✅ sᴛᴀʀᴛ ᴘʜᴏᴛᴏ ʜᴀs ʙᴇᴇɴ sᴇᴛ.")


@bot.on_message(filters.command("ping"))
async def ping_cmd(_, m: Message):
    t0 = time.time()
    r = await m.reply_text("🏓 ...")
    ms = round((time.time() - t0) * 1000)
    await r.edit_text(qt(f"🏓 <b>ᴘɪɴɢ:</b> {mono(ms)} ᴍs") + "\n" + qt(sys_stats()))


@bot.on_message(filters.command("stats"))
async def stats_cmd(_, m: Message):
    await m.reply_text(
        qt(
            f"<b>ᴄʜᴀᴛs:</b> {mono(len(store.chats))}\n"
            f"<b>ᴜsᴇʀs:</b> {mono(len(store.users))}\n"
            f"<b>ᴀᴄᴛɪᴠᴇ sᴛʀᴇᴀᴍs:</b> {mono(len(queues))}\n"
            f"<b>ʙʟᴀᴄᴋʟɪsᴛᴇᴅ ᴄʜᴀᴛs:</b> {mono(len(store.bl_chats))}\n"
            f"<b>ʙʟᴏᴄᴋᴇᴅ ᴜsᴇʀs:</b> {mono(len(store.bl_users))}\n"
            f"<b>ɢʙᴀɴɴᴇᴅ ᴜsᴇʀs:</b> {mono(len(store.gbanned))}"
        ) + "\n" + qt(sys_stats())
    )


# ───────────────────────── PLAYER CORE ─────────────────────────
def played(t: dict, spd: float = 1.0) -> float:
    if t.get("paused") or not t.get("t0"):
        return t.get("pos", 0)
    return t.get("pos", 0) + (time.time() - t["t0"]) * spd


def track_ended(t: dict, spd: float = 1.0) -> bool:
    if t.get("live") or not t.get("duration") or t.get("paused"):
        return False
    return played(t, spd) >= t["duration"] + 5


async def real_time(target: int):
    """py-tgcalls se asli played-time (seconds). Na mile to None."""
    for name in ("time", "played_time"):
        fn = getattr(calls, name, None)
        if fn is None:
            continue
        try:
            return int(await fn(target))
        except Exception:
            return None
    return None


async def stream_stalled(target: int, track: dict) -> bool:
    """Gaana pehle chal raha tha (time badh raha tha) par ab ruk gaya = stream khatam."""
    if track.get("paused") or not track.get("rt_moved"):
        return False
    a = await real_time(target)
    await asyncio.sleep(1.5)
    b = await real_time(target)
    return a is not None and a == b


async def _watch(target: int, track: dict):
    """stream_end event miss ho jaye to bhi gaana khatam hote hi queue aage badhe."""
    last_pt, still = None, 0
    try:
        while True:
            await asyncio.sleep(3)
            qu = queues.get(target)
            if not qu or qu[0] is not track:
                return
            if track.get("paused"):
                last_pt, still = None, 0
                continue
            if track_ended(track, speeds.get(target, 1.0)):
                break
            pt = await real_time(target)
            if pt is not None:
                if last_pt is not None and pt != last_pt:
                    track["rt_moved"] = True
                    still = 0
                elif last_pt is not None and track.get("rt_moved"):
                    still += 1
                last_pt = pt
                if track.get("rt_moved") and still >= 3 and time.time() - track.get("started", 0) > 12:
                    log.info("stream ruk gayi (time=%s) chat %s", pt, target)
                    break
        last_wd[target] = time.time()
        log.info("watchdog: track khatam, next chala raha hu (chat %s)", target)
        await advance(target, from_end=True)
    except asyncio.CancelledError:
        pass
    except Exception as e:
        log.error("watchdog error: %s", e)


def cancel_watch(target: int):
    w = watchers.pop(target, None)
    if w and w is not asyncio.current_task():
        w.cancel()


def schedule_watch(target: int, track: dict):
    cancel_watch(target)
    watchers[target] = asyncio.create_task(_watch(target, track))


def card_text(t: dict) -> str:
    dur = "ʟɪᴠᴇ" if t.get("live") else f"{fmt_duration(t['duration'])} ᴍɪɴᴜᴛᴇs"
    return (
        qt("▣ <b>sᴛᴀʀᴛᴇᴅ sᴛʀᴇᴀᴍɪɴɢ♪</b>") + "\n"
        + qt(
            f'⊙ <b>ᴛɪᴛʟᴇ:</b> <a href="{t["link"]}">{esc(t["title"])}</a>\n'
            f"⊙ <b>ᴅᴜʀᴀᴛɪᴏɴ:</b> {dur}\n"
            f"⊙ <b>ʀᴇǫᴜᴇsᴛᴇᴅ ʙʏ:</b> {t['by']}"
        ) + "\n"
        + qt(f'❖ <b>ᴅᴇᴠᴇʟᴏᴘᴇʀ »</b> <a href="{OWNER_URL}">{DEV_NAME}</a>')
    )


def player_markup(target: int) -> dict:
    return KB([
        [
            B("▷", cb=f"ply:resume:{target}"),
            B("II", cb=f"ply:pause:{target}"),
            B("↻", cb=f"ply:replay:{target}"),
            B("▷I", cb=f"ply:skip:{target}"),
            B("▢", cb=f"ply:stop:{target}"),
        ],
        # My Home + My Master dono blue (primary)
        [B("「 ᴍʏ ʜᴏᴍᴇ 」", url=HOME_URL, style=P), B("「 ᴍʏ ᴍᴀsᴛᴇʀ 」", url=OWNER_URL, style=P)],
        # Close red (danger)
        [B("◉ ᴄʟᴏsᴇ ◉", cb=f"ply:close:{target}", style=D)],
    ])


async def send_card(target: int, t: dict):
    base = {"chat_id": notify.get(target, target), "parse_mode": "HTML",
            "reply_markup": player_markup(target)}
    try:
        await bapi("sendPhoto", photo=t["thumb"], caption=card_text(t), **base)
    except Exception as e:
        log.warning("card photo fail: %s", e)
        await bapi("sendMessage", text=card_text(t), link_preview_options=NOPREVIEW, **base)


async def start_track(target: int, track: dict, seek: int = 0):
    if not track.get("stream"):
        track["stream"] = await run(_resolve, track)
    if not track.get("duration") and not track.get("live"):
        track["duration"] = await run(_probe_duration, track["stream"])
    spd = speeds.get(target, 1.0)
    params = []
    if seek:
        params.append(f"-ss {int(seek)}")
    if spd != 1.0:
        params.append(f"-filter:a atempo={spd}")
        if track["video"]:
            params.append(f"-filter:v setpts={round(1 / spd, 3)}*PTS")
    fp = " ".join(params) or None
    if track["video"]:
        ms = MediaStream(track["stream"], audio_parameters=AudioQuality.HIGH,
                         video_parameters=VideoQuality.HD_720p, ffmpeg_parameters=fp)
    else:
        ms = MediaStream(track["stream"], audio_parameters=AudioQuality.HIGH,
                         video_flags=MediaStream.Flags.IGNORE, ffmpeg_parameters=fp)
    await calls.play(target, ms)
    now = time.time()
    track.update(pos=seek, t0=now, paused=False, special=bool(fp), started=now)
    schedule_watch(target, track)


async def stop_call(target: int):
    cancel_watch(target)
    queues.pop(target, None)
    loops.pop(target, None)
    speeds.pop(target, None)
    try:
        await calls.leave_call(target)
    except Exception:
        pass


async def begin(target: int, track: dict):
    try:
        await start_track(target, track)
    except Exception as e:
        chat = notify.get(target, target)
        name = type(e).__name__
        log.error("play error: %s: %s", name, e, exc_info=e)
        if "GroupCall" in name:
            await bot.send_message(
                chat, "<b>Nᴏ ᴀᴄᴛɪᴠᴇ ᴠɪᴅᴇᴏᴄʜᴀᴛ ғᴏᴜɴᴅ.</b>\n\nPʟᴇᴀsᴇ sᴛᴀʀᴛ ᴠɪᴅᴇᴏᴄʜᴀᴛ ɪɴ ʏᴏᴜʀ ɢʀᴏᴜᴘ/ᴄʜᴀɴɴᴇʟ ᴀɴᴅ ᴛʀʏ ᴀɢᴀɪɴ."
            )
            return await stop_call(target)
        await bot.send_message(chat, ERR_TXT.format(esc(name)))
        return await advance(target)
    await send_card(target, track)
    await log_event(f"Playing '{track['title']}' in {target}")


async def advance(target: int, from_end: bool = False):
    qu = queues.get(target)
    if not qu:
        return await stop_call(target)
    if from_end and loops.get(target, 0) > 0:
        loops[target] -= 1
        return await begin(target, qu[0])
    qu.pop(0)
    if not qu:
        return await stop_call(target)
    await begin(target, qu[0])


# ───────────────────────── PLAY COMMANDS ─────────────────────────
PLAY_CMDS = ["play", "vplay", "playforce", "vplayforce",
             "cplay", "cvplay", "cplayforce", "cvplayforce", "live"]


@bot.on_message(filters.command(PLAY_CMDS) & filters.group)
async def play_cmd(_, m: Message):
    if not assistant_ready():
        return await m.reply_text("⚠️ ᴀssɪsᴛᴀɴᴛ ɪsɴ'ᴛ ᴀᴅᴅᴇᴅ. ᴏᴡɴᴇʀ sʜᴏᴜʟᴅ ᴜsᴇ <code>/add_assistant</code>.")
    cmd = m.command[0].lower()
    live = cmd == "live"
    channel = cmd.startswith("c") and not live
    base = cmd[1:] if channel else cmd
    video = base.startswith("v")
    force = base.endswith("force")

    target = m.chat.id
    if channel:
        target = store.cplay.get(m.chat.id)
        if not target:
            return await m.reply_text("❌ ᴄʜᴀɴɴᴇʟ ɪsɴ'ᴛ ʟɪɴᴋᴇᴅ. ғɪʀsᴛ ᴜsᴇ <code>/channelplay [channel id/username]</code>.")
    if force and not await check_m(m):
        return await m.reply_text("❌ ғᴏʀᴄᴇ ᴘʟᴀʏ ɪs ᴏɴʟʏ ғᴏʀ ᴀᴅᴍɪɴs ᴀɴᴅ ᴀᴜᴛʜ ᴜsᴇʀs.")

    query = " ".join(m.command[1:])
    if not query and m.reply_to_message:
        query = m.reply_to_message.text or m.reply_to_message.caption or ""
    if not query:
        return await m.reply_text("<b>ᴜsᴀɢᴇ :</b> /play [sᴏɴɢ ɴᴀᴍᴇ/ʏᴏᴜᴛᴜʙᴇ ᴜʀʟ/ʀᴇᴘʟʏ ᴛᴏ ᴀ ᴀᴜᴅɪᴏ/ᴠɪᴅᴇᴏ ғɪʟᴇ]")

    if not await assistant_in_chat(target):
        st = await m.reply_text(
            f"🕐 ᴘʟᴇᴀsᴇ ᴡᴀɪᴛ...\n\n👤 ɪɴᴠɪᴛɪɴɢ {esc(BOT_NAME)} ᴀssɪsᴛᴀɴᴛ ᴛᴏ ʏᴏᴜʀ ᴄʜᴀᴛ..."
        )
        if not await join_assistant(target):
            return await st.edit_text(
                "» ʙᴏᴛ ʀᴇǫᴜɪʀᴇs <b>ɪɴᴠɪᴛᴇ ᴜsᴇʀs ᴠɪᴀ ʟɪɴᴋ</b> ᴘᴇʀᴍɪssɪᴏɴ ᴛᴏ ɪɴᴠɪᴛᴇ ᴀssɪsᴛᴀɴᴛ ᴛᴏ ʏᴏᴜʀ ᴄʜᴀᴛ."
            )
        await st.edit_text("🎵 ᴘʀᴇᴘᴀʀɪɴɢ ʏᴏᴜʀ ᴛʀᴀᴄᴋ...")
    else:
        st = await m.reply_text("🎵 ᴘʀᴇᴘᴀʀɪɴɢ ʏᴏᴜʀ ᴛʀᴀᴄᴋ...")

    await safe_delete(m)  # user ka /play message delete
    try:
        meta = await run(_meta, query)
    except Exception as e:
        log.error("meta error: %s", e, exc_info=e)
        return await st.edit_text("⚠️ ғᴀɪʟᴇᴅ ᴛᴏ ᴘʀᴏᴄᴇss ǫᴜᴇʀʏ.")

    track = {**meta, "video": video, "live": live, "tid": next(TID),
             "by": mention(m.from_user) if m.from_user else "ᴀᴅᴍɪɴ",
             "by_id": m.from_user.id if m.from_user else 0}
    notify[target] = m.chat.id
    asyncio.create_task(play_log(m, query, "Video" if video else ("Live" if live else "Audio")))
    async with locks[target]:
        cur = queues.get(target)
        if cur and (track_ended(cur[0], speeds.get(target, 1.0))
                    or await stream_stalled(target, cur[0])):
            log.info("purana khatam gaana hataya (chat %s)", target)
            await advance(target)  # khatam ho chuka purana gaana hatao
        elif cur:
            w = watchers.get(target)
            if w is None or w.done():
                schedule_watch(target, cur[0])  # watcher mar gaya ho to dobara
        qu = queues.setdefault(target, [])
        if force:
            queues[target] = [track]
            await safe_delete(st)
            return await begin(target, track)
        qu.append(track)
        pos = len(qu) - 1
        if pos == 0:
            await safe_delete(st)
            return await begin(target, track)
    await safe_delete(st)
    text = (
        qt(f"🎵 <b>ᴀᴅᴅᴇᴅ ᴛᴏ ǫᴜᴇᴜᴇ ᴀᴛ #{mono(pos)}</b>") + "\n"
        + qt(
            f'📝 <b>ᴛɪᴛʟᴇ :</b> <a href="{track["link"]}">{esc(track["title"])}</a>\n'
            f"🕐 <b>ᴅᴜʀᴀᴛɪᴏɴ :</b> {fmt_duration(track['duration'])} ᴍɪɴᴜᴛᴇs\n"
            f"👤 <b>ʀᴇǫᴜᴇsᴛᴇᴅ :</b> {track['by']}"
        )
    )
    rows = [[
        {"text": "▷ ᴘʟᴀʏ ɴᴏᴡ", "callback_data": f"qnow:{target}:{track['tid']}", "style": "danger"},
        {"text": "◉ ᴄʟᴏsᴇ ◉", "callback_data": "cls:x", "style": "danger"},
    ]]
    await send_colored(m.chat.id, text, rows)


@bot.on_callback_query(filters.regex(r"^qnow:"))
async def qnow_cb(_, cq):
    _, tgt, tid = cq.data.split(":")
    target, tid = int(tgt), int(tid)
    if not await is_auth(cq.message.chat.id, cq.from_user.id):
        return await cq.answer("❌ ꜱɪʀғ ᴀᴅᴍɪɴs / ᴀᴜᴛʜ ᴜsᴇʀs.", show_alert=True)
    async with locks[target]:
        qu = queues.get(target) or []
        track = next((x for x in qu if x.get("tid") == tid), None)
        if not track:
            return await cq.answer("❌ ᴛʜɪs sᴏɴɢ ɪs ɴᴏ ʟᴏɴɢᴇʀ ɪɴ ᴛʜᴇ ǫᴜᴇᴜᴇ.", show_alert=True)
        if qu[0] is track:
            return await cq.answer("▶️ ᴀʟʀᴇᴀᴅʏ ᴘʟᴀʏɪɴɢ.", show_alert=True)
        qu.remove(track)
        qu[0] = track  # abhi wala gaana replace, baaki queue same
        await cq.answer("▶️ ᴘʟᴀʏɪɴɢ ɴᴏᴡ")
        try:
            await cq.message.edit_text(
                f"▷ <b>ᴘʟᴀʏɪɴɢ ɴᴏᴡ:</b> {esc(track['title'])}", disable_web_page_preview=True
            )
        except Exception:
            pass
        await begin(target, track)


@bot.on_callback_query(filters.regex(r"^cls:"))
async def close_cb(_, cq):
    await safe_delete(cq.message)
    await cq.answer()


# ───────────────────────── CONTROL COMMANDS ─────────────────────────
CTRL = {"pause", "resume", "skip", "end", "stop", "queue", "player",
        "shuffle", "loop", "seek", "seekback", "speed", "playback"}
CTRL_CMDS = list(CTRL) + ["c" + c for c in CTRL]
SPEEDS = [0.5, 0.75, 1.0, 1.5, 2.0]


ADMIN_DEL = set(CTRL)


@bot.on_message(filters.command(CTRL_CMDS) & filters.group)
async def ctrl_cmd(_, m: Message):
    base = m.command[0].lower()
    if base in ADMIN_DEL or (base[:1] == "c" and base[1:] in ADMIN_DEL):
        await safe_delete(m)  # admin command message delete
    try:
        await _ctrl_impl(m)
    except Exception as e:
        await report_error(m.chat.id, e, "ctrl")


async def _ctrl_impl(m: Message):
    if not assistant_ready():
        return await rsay(m, "⚠️ ᴀssɪsᴛᴀɴᴛ ɪsɴ'ᴛ ᴀᴅᴅᴇᴅ.")
    cmd = m.command[0].lower()
    target = m.chat.id
    if cmd not in CTRL and cmd[1:] in CTRL:
        cmd = cmd[1:]
        target = store.cplay.get(m.chat.id)
        if not target:
            return await rsay(m, "❌ ᴄʜᴀɴɴᴇʟ ɪsɴ'ᴛ ʟɪɴᴋᴇᴅ. ᴜsᴇ <code>/channelplay</code>.")
    qu = queues.get(target)

    if cmd not in ("queue", "player") and not await check_m(m):
        return await rsay(m, "» ʏᴏᴜ ᴅᴏɴ'ᴛ ʜᴀᴠᴇ ᴘᴇʀᴍɪssɪᴏɴs ᴛᴏ ᴍᴀɴᴀɢᴇ ᴠɪᴅᴇᴏ ᴄʜᴀᴛs.")
    if not qu:
        return await rsay(m, "⚠️ ʙᴏᴛ ɪsɴ'ᴛ sᴛʀᴇᴀᴍɪɴɢ ᴏɴ ᴠɪᴅᴇᴏᴄʜᴀᴛ.")
    t = qu[0]
    spd = speeds.get(target, 1.0)
    who = mention(m.from_user) if m.from_user else "ᴀᴅᴍɪɴ"

    if cmd == "queue":
        text = f"🎶 <b>ɴᴏᴡ:</b> {esc(t['title'])}\n"
        if len(qu) > 1:
            text += "\n📜 <b>ᴜᴘ ɴᴇxᴛ:</b>\n"
            for i, x in enumerate(qu[1:16], 1):
                text += f"{mono(i)}. {esc(x['title'])} ({fmt_duration(x['duration'])})\n"
        return await rsay(m, qt(text))
    if cmd == "player":
        return await send_card(target, t)
    if cmd == "pause":
        await calls.pause(target)
        t.update(pos=played(t, spd), t0=None, paused=True)
        return await rsay(m, f"🎵 sᴛʀᴇᴀᴍ ᴘᴀᴜsᴇᴅ\n│\n└👤 ʙʏ : {who}")
    if cmd == "resume":
        await calls.resume(target)
        t.update(t0=time.time(), paused=False)
        return await rsay(m, f"▶️ sᴛʀᴇᴀᴍ ʀᴇsᴜᴍᴇᴅ\n│\n└👤 ʙʏ : {who}")
    if cmd == "skip":
        await rsay(m, f"➡️ sᴛʀᴇᴀᴍ sᴋɪᴘᴘᴇᴅ\n│\n└👤 ʙʏ : {who}")
        return await advance(target)
    if cmd in ("end", "stop"):
        await stop_call(target)
        return await rsay(m, f"🗑 sᴛʀᴇᴀᴍ ᴇɴᴅᴇᴅ/sᴛᴏᴩᴩᴇᴅ\n│\n└👤 ʙʏ : {who}")
    if cmd == "shuffle":
        if len(qu) < 3:
            return await rsay(m, "❌ ᴛʜᴇ ǫᴜᴇᴜᴇ ɴᴇᴇᴅs ᴀᴛ ʟᴇᴀsᴛ 2 ᴜᴘᴄᴏᴍɪɴɢ sᴏɴɢs ᴛᴏ sʜᴜғғʟᴇ.")
        rest = qu[1:]
        random.shuffle(rest)
        queues[target] = [qu[0]] + rest
        return await rsay(m, f"🔄 ǫᴜᴇᴜᴇ sʜᴜғғʟᴇᴅ ʙʏ {who}.\n\n📝 ᴄʜᴇᴄᴋ sʜᴜғғʟᴇᴅ ǫᴜᴇᴜᴇ ʙʏ : /queue")
    if cmd == "loop":
        arg = m.command[1].lower() if len(m.command) > 1 else ""
        if arg == "enable":
            n = 10
        elif arg == "disable":
            n = 0
        elif arg.isdigit() and 0 <= int(arg) <= 10:
            n = int(arg)
        else:
            return await rsay(m, "<b>ᴇxᴀᴍᴘʟᴇ :</b>\n\n/loop <code>enable</code>/<code>disable</code>\n/loop <code>10</code>/<code>9</code>/<code>8</code>/<code>7</code>")
        loops[target] = n
        return await rsay(m, f"🔄 ʟᴏᴏᴘ ᴇɴᴀʙʟᴇᴅ ғᴏʀ <code>{n}</code> ᴛɪᴍᴇs ʙʏ : {who}." if n else f"✖️ ʟᴏᴏᴘ ᴘʟᴀʏ ʜᴀs ʙᴇᴇɴ ᴅɪsᴀʙʟᴇᴅ ʙʏ : {who}.")
    if cmd in ("seek", "seekback"):
        if t["live"] or not t["duration"]:
            return await rsay(m, "❌ ᴄᴀɴ'ᴛ sᴇᴇᴋ ɪɴ ᴀ ʟɪᴠᴇ sᴛʀᴇᴀᴍ.")
        if len(m.command) < 2 or not m.command[1].isdigit():
            return await rsay(m, "<b>ᴇxᴀᴍᴘʟᴇ :</b>\n\n/seek ᴏʀ /seekback [ᴅᴜʀᴀᴛɪᴏɴ ɪɴ sᴇᴄᴏɴᴅs]")
        n = int(m.command[1])
        cur = played(t, spd)
        new = cur + n if cmd == "seek" else max(0, cur - n)
        if new > t["duration"] - 10:
            return await rsay(m, "❌ ᴄᴀɴ'ᴛ sᴇᴇᴋ ʙᴇʏᴏɴᴅ ᴛʜᴇ sᴏɴɢ ᴅᴜʀᴀᴛɪᴏɴ.")
        try:
            await start_track(target, t, seek=int(new))
        except Exception as e:
            return await rsay(m, ERR_TXT.format(esc(type(e).__name__)))
        return await rsay(m, f"✅ sᴛʀᴇᴀᴍ sᴜᴄᴄᴇssғᴜʟʟʏ sᴇᴇᴋᴇᴅ.\n\n🕐 <b>ᴅᴜʀᴀᴛɪᴏɴ :</b> {fmt_duration(new)} ᴍɪɴᴜᴛᴇs\n👤 <b>ʙʏ :</b> {who}")
    if cmd in ("speed", "playback"):
        if t["live"]:
            return await rsay(m, "❌ ᴄᴀɴ'ᴛ ᴄʜᴀɴɢᴇ ᴛʜᴇ sᴘᴇᴇᴅ ᴏғ ᴀ ʟɪᴠᴇ sᴛʀᴇᴀᴍ.")
        row = [IKB(("✅ " if v == spd else "") + f"{v}x", callback_data=f"spd:{target}:{v}")
               for v in SPEEDS]
        return await rsay(m, 
            f"<b><u>{esc(BOT_NAME)} sᴘᴇᴇᴅ ᴄᴏɴᴛʀᴏʟ ᴘᴀɴᴇʟ</u></b>\n\nᴄʟɪᴄᴋ ᴏɴ ᴛʜᴇ ʙᴜᴛᴛᴏɴs ʙᴇʟᴏᴡ ᴛᴏ ᴄʜᴀɴɢᴇ ᴛʜᴇ sᴘᴇᴇᴅ ᴏғ ᴄᴜʀʀᴇɴᴛʟʏ ᴘʟᴀʏɪɴɢ sᴛʀᴇᴀᴍ ᴏɴ ᴠɪᴅᴇᴏᴄʜᴀᴛ.\n\n<b>ᴄᴜʀʀᴇɴᴛ :</b> {spd}x", reply_markup=IKM([row])
        )


@bot.on_message(filters.command("dbg") & filters.group)
async def dbg_cmd(_, m: Message):
    if not await check_m(m):
        return
    qu = queues.get(m.chat.id)
    if not qu:
        return await m.reply_text("queue: empty")
    t, spd = qu[0], speeds.get(m.chat.id, 1.0)
    w = watchers.get(m.chat.id)
    await m.reply_text(
        "<code>"
        f"queue   : {len(qu)}\n"
        f"current : {esc(t['title'][:40])}\n"
        f"duration: {t.get('duration')}\n"
        f"played  : {int(played(t, spd))}\n"
        f"ended   : {track_ended(t, spd)}\n"
        f"paused  : {t.get('paused')}\n"
        f"watcher : {'alive' if w and not w.done() else 'NONE'}\n"
        f"realtime: {await real_time(m.chat.id)}\n"
        f"loop    : {loops.get(m.chat.id, 0)}"
        "</code>"
    )


@bot.on_callback_query(filters.regex(r"^spd:"))
async def speed_cb(_, cq):
    _, tgt, val = cq.data.split(":")
    target, val = int(tgt), float(val)
    if not await is_auth(cq.message.chat.id, cq.from_user.id):
        return await cq.answer("❌ ᴀᴅᴍɪɴs ᴏɴʟʏ.", show_alert=True)
    qu = queues.get(target)
    if not qu:
        return await cq.answer("⚠️ ʙᴏᴛ ɪsɴ'ᴛ sᴛʀᴇᴀᴍɪɴɢ ᴏɴ ᴠɪᴅᴇᴏᴄʜᴀᴛ.", show_alert=True)
    t = qu[0]
    cur = played(t, speeds.get(target, 1.0))
    speeds[target] = val
    try:
        await start_track(target, t, seek=int(cur))
    except Exception as e:
        speeds[target] = 1.0
        return await cq.answer(f"Error: {str(e)[:150]}", show_alert=True)
    await cq.answer(f"✅ Speed {val}x")
    await cq.message.edit_text(f"» ᴄʜᴀɴɢᴇᴅ ᴛʜᴇ sᴘᴇᴇᴅ ᴏғ ᴛʜᴇ ᴏɴɢᴏɪɴɢ sᴛʀᴇᴀᴍ ᴛᴏ {val}x\n\n<b>ʀᴇǫᴜᴇsᴛᴇᴅ ʙʏ :</b> {mention(cq.from_user)}")


@bot.on_callback_query(filters.regex(r"^ply:"))
async def player_cb(_, cq):
    _, act, tgt = cq.data.split(":")
    target = int(tgt)
    if not await is_auth(cq.message.chat.id, cq.from_user.id):
        return await cq.answer("❌ ꜱɪʀғ ᴀᴅᴍɪɴs / ᴀᴜᴛʜ ᴜsᴇʀs.", show_alert=True)
    if act == "close":
        await cq.message.delete()
        return
    qu = queues.get(target)
    if not qu:
        return await cq.answer("⚠️ ʙᴏᴛ ɪsɴ'ᴛ sᴛʀᴇᴀᴍɪɴɢ ᴏɴ ᴠɪᴅᴇᴏᴄʜᴀᴛ.", show_alert=True)
    t = qu[0]
    try:
        if act == "pause":
            await calls.pause(target)
            t.update(pos=played(t, speeds.get(target, 1.0)), t0=None, paused=True)
        elif act == "resume":
            await calls.resume(target)
            t.update(t0=time.time(), paused=False)
        elif act == "replay":
            t.pop("stream", None)
            await start_track(target, t)
        elif act == "skip":
            await advance(target)
        elif act == "stop":
            await stop_call(target)
            await bot.send_message(cq.message.chat.id, f"🗑 sᴛʀᴇᴀᴍ ᴇɴᴅᴇᴅ/sᴛᴏᴩᴩᴇᴅ\n│\n└👤 ʙʏ : {mention(cq.from_user)}")
    except Exception as e:
        return await cq.answer(f"Error: {str(e)[:150]}", show_alert=True)
    await cq.answer("✅")


# ───────────────────────── CHANNEL PLAY ─────────────────────────
@bot.on_message(filters.command("channelplay") & filters.group)
async def channelplay_cmd(_, m: Message):
    if not await is_chat_admin(m.chat.id, m.from_user.id if m.from_user else 0):
        return await m.reply_text("❌ ꜱɪʀғ ᴀᴅᴍɪɴs.")
    if len(m.command) < 2:
        return await m.reply_text("❌ Usage: <code>/channelplay [channel id/username]</code> ᴏʀ <code>disable</code>")
    arg = m.command[1].lstrip("@")
    if arg.lower() == "disable":
        store.cplay.pop(m.chat.id, None)
        store.save()
        return await m.reply_text("✅ ᴄʜᴀɴɴᴇʟ ᴘʟᴀʏ ᴅɪsᴀʙʟᴇᴅ.")
    try:
        ch = await bot.get_chat(int(arg) if arg.lstrip("-").isdigit() else arg)
    except Exception:
        return await m.reply_text("❌ ᴄʜᴀɴɴᴇʟ ɴᴏᴛ ғᴏᴜɴᴅ. ᴍᴀᴋᴇ ᴛʜᴇ ʙᴏᴛ ᴀɴ ᴀᴅᴍɪɴ ɪɴ ᴛʜᴇ ᴄʜᴀɴɴᴇʟ.")
    if ch.type != ChatType.CHANNEL:
        return await m.reply_text("❌ ᴛʜɪs ɪsɴ'ᴛ ᴀ ᴄʜᴀɴɴᴇʟ.")
    store.cplay[m.chat.id] = ch.id
    store.save()
    await m.reply_text(f"✅ ᴄʜᴀɴɴᴇʟ ᴘʟᴀʏ ᴄᴏɴɴᴇᴄᴛᴇᴅ: <b>{esc(ch.title)}</b>")


# ───────────────────────── AUTH USERS ─────────────────────────
@bot.on_message(filters.command(["auth", "unauth", "authusers"]) & filters.group)
async def auth_cmd(_, m: Message):
    cmd = m.command[0].lower()
    uid = m.from_user.id if m.from_user else 0
    if cmd == "authusers":
        ids = store.auth.get(m.chat.id, set())
        if not ids:
            return await m.reply_text("📭 ᴛʜᴇʀᴇ ᴀʀᴇ ɴᴏ ᴀᴜᴛʜ ᴜsᴇʀs.")
        return await m.reply_text(qt("<b>ᴀᴜᴛʜ ᴜsᴇʀs:</b>\n" + "\n".join(
            f'• <a href="tg://user?id={i}">{i}</a>' for i in ids)))
    if not await is_chat_admin(m.chat.id, uid):
        return await m.reply_text("❌ ꜱɪʀғ ᴀᴅᴍɪɴs.")
    user = await get_target_user(m)
    if not user:
        return await m.reply_text(f"❌ Usage: <code>/{cmd} [username/user_id]</code> ᴏʀ ʀᴇᴘʟʏ ᴛᴏ ᴀ ᴜsᴇʀ.")
    s = store.auth.setdefault(m.chat.id, set())
    if cmd == "auth":
        s.add(user.id)
        txt = f"✅ {mention(user)} ᴡᴀs ᴀᴅᴅᴇᴅ ᴛᴏ ᴛʜᴇ ᴀᴜᴛʜ ʟɪsᴛ."
    else:
        s.discard(user.id)
        txt = f"✅ {mention(user)} ᴡᴀs ʀᴇᴍᴏᴠᴇᴅ ғʀᴏᴍ ᴛʜᴇ ᴀᴜᴛʜ ʟɪsᴛ."
    store.save()
    await m.reply_text(txt)


# ───────────────────────── SUDO: BLACKLIST / BLOCK / GBAN ─────────────────────────
# SUDO_F upar define hai (dynamic sudo list)


@bot.on_message(filters.command(["blacklistchat", "whitelistchat"]) & SUDO_F)
async def blchat_cmd(_, m: Message):
    if len(m.command) < 2 or not m.command[1].lstrip("-").isdigit():
        return await m.reply_text("❌ Usage: <code>/blacklistchat [chat id]</code>")
    cid = int(m.command[1])
    if m.command[0].lower() == "blacklistchat":
        store.bl_chats.add(cid)
        txt = f"🚫 <code>{cid}</code> ʙʟᴀᴄᴋʟɪsᴛᴇᴅ."
    else:
        store.bl_chats.discard(cid)
        txt = f"✅ <code>{cid}</code> ᴡʜɪᴛᴇʟɪsᴛᴇᴅ."
    store.save()
    await m.reply_text(txt)


@bot.on_message(filters.command("blacklistedchat") & SUDO_F)
async def blchats_cmd(_, m: Message):
    if not store.bl_chats:
        return await m.reply_text("📭 ᴛʜᴇʀᴇ ᴀʀᴇ ɴᴏ ʙʟᴀᴄᴋʟɪsᴛᴇᴅ ᴄʜᴀᴛs.")
    await m.reply_text(qt("\n".join(f"• <code>{c}</code>" for c in store.bl_chats)))


@bot.on_message(filters.command(["block", "unblock"]) & SUDO_F)
async def block_cmd(_, m: Message):
    user = await get_target_user(m)
    if not user:
        return await m.reply_text("❌ Usage: <code>/block [username/id]</code> ᴏʀ ʀᴇᴘʟʏ ᴛᴏ ᴀ ᴜsᴇʀ.")
    if m.command[0].lower() == "block":
        if user.id in SUDO:
            return await m.reply_text("❌ ᴄᴀɴ'ᴛ ʙʟᴏᴄᴋ ᴀ sᴜᴅᴏ ᴜsᴇʀ.")
        store.bl_users.add(user.id)
        txt = f"🚫 {mention(user)} ʙʟᴏᴄᴋᴇᴅ."
    else:
        store.bl_users.discard(user.id)
        txt = f"✅ {mention(user)} ᴜɴʙʟᴏᴄᴋᴇᴅ."
    store.save()
    await m.reply_text(txt)


@bot.on_message(filters.command("blockedusers") & SUDO_F)
async def blocked_cmd(_, m: Message):
    if not store.bl_users:
        return await m.reply_text("📭 ᴛʜᴇʀᴇ ᴀʀᴇ ɴᴏ ʙʟᴏᴄᴋᴇᴅ ᴜsᴇʀs.")
    await m.reply_text(qt("\n".join(
        f'• <a href="tg://user?id={u}">{u}</a>' for u in store.bl_users)))


@bot.on_message(filters.command(["gban", "ungban"]) & SUDO_F)
async def gban_cmd(_, m: Message):
    user = await get_target_user(m)
    if not user:
        return await m.reply_text("❌ Usage: <code>/gban [username/id]</code> ᴏʀ ʀᴇᴘʟʏ ᴛᴏ ᴀ ᴜsᴇʀ.")
    ban = m.command[0].lower() == "gban"
    if ban and user.id in SUDO:
        return await m.reply_text("❌ ᴄᴀɴ'ᴛ ɢʙᴀɴ ᴀ sᴜᴅᴏ ᴜsᴇʀ.")
    st = await m.reply_text("⏳ ᴘʀᴏᴄᴇssɪɴɢ...")
    (store.gbanned.add if ban else store.gbanned.discard)(user.id)
    store.save()
    done = 0
    for cid in list(store.chats):
        try:
            if ban:
                await bot.ban_chat_member(cid, user.id)
            else:
                await bot.unban_chat_member(cid, user.id)
            done += 1
        except FloodWait as e:
            await asyncio.sleep(e.value)
        except Exception:
            pass
        await asyncio.sleep(0.2)
    word = "ɢʙᴀɴɴᴇᴅ" if ban else "ᴜɴɢʙᴀɴɴᴇᴅ"
    await st.edit_text(f"✅ {mention(user)} {word} ɪɴ {mono(done)} ᴄʜᴀᴛs.")


@bot.on_message(filters.command("gbannedusers") & SUDO_F)
async def gbanned_cmd(_, m: Message):
    if not store.gbanned:
        return await m.reply_text("📭 ᴛʜᴇʀᴇ ᴀʀᴇ ɴᴏ ɢʙᴀɴɴᴇᴅ ᴜsᴇʀs.")
    await m.reply_text(qt("\n".join(
        f'• <a href="tg://user?id={u}">{u}</a>' for u in store.gbanned)))


# ───────────────────────── SUDO: LOGS / LOGGER / MAINTENANCE ─────────────────────────
@bot.on_message(filters.command("logs") & SUDO_F)
async def logs_cmd(_, m: Message):
    if os.path.exists(LOG_FILE):
        await m.reply_document(LOG_FILE, caption="📄 ʙᴏᴛ ʟᴏɢs")
    else:
        await m.reply_text("❌ ʟᴏɢ ғɪʟᴇ ɴᴏᴛ ғᴏᴜɴᴅ.")


@bot.on_message(filters.command(["logger", "maintenance"]) & SUDO_F)
async def toggle_cmd(_, m: Message):
    name = m.command[0].lower()
    arg = m.command[1].lower() if len(m.command) > 1 else ""
    if arg not in ("enable", "disable"):
        return await m.reply_text(f"❌ Usage: <code>/{name} enable|disable</code>")
    setattr(store, "logger" if name == "logger" else "maintenance", arg == "enable")
    store.save()
    await m.reply_text(f"✅ {name} {arg}d.")


# ───────────────────────── SUDO: BROADCAST ─────────────────────────
FLAG_RE = re.compile(r"(?<!\S)-(pinloud|pin|user|assistant|nobot)\b")
IS_BROADCASTING = False


async def _bc_send(cl, chat_id: int, rep, text: str):
    if rep:
        if cl is assistant:  # assistant bot ke private chat ka message forward nahi kar sakta
            return await cl.send_message(chat_id, rep.text or rep.caption or text or ".")
        return await cl.forward_messages(chat_id, rep.chat.id, rep.id)
    return await cl.send_message(chat_id, text)


@bot.on_message(filters.command("broadcast") & SUDO_F)
async def broadcast_cmd(_, m: Message):
    global IS_BROADCASTING
    rep = m.reply_to_message
    raw = " ".join(m.command[1:])
    flags = set(FLAG_RE.findall(raw))
    text = FLAG_RE.sub("", raw).strip()
    if not rep and len(m.command) < 2:
        return await rsay(m, "<b>ᴇxᴀᴍᴘʟᴇ :</b>\n\n/broadcast [-pin -pinloud -user -assistant -nobot] [message] ᴏʀ ʀᴇᴘʟʏ ᴛᴏ ᴀ ᴍᴇssᴀɢᴇ")
    if not rep and not text:
        return await rsay(m, "» ᴘʟᴇᴀsᴇ ᴘʀᴏᴠɪᴅᴇ sᴏᴍᴇ ᴛᴇxᴛ ᴛᴏ ʙʀᴏᴀᴅᴄᴀsᴛ.")
    if IS_BROADCASTING:
        return await rsay(m, "⚠️ ᴀ ʙʀᴏᴀᴅᴄᴀsᴛ ɪs ᴀʟʀᴇᴀᴅʏ ʀᴜɴɴɪɴɢ.")
    IS_BROADCASTING = True
    await rsay(m, "🔔 sᴛᴀʀᴛᴇᴅ ʙʀᴏᴀᴅᴄᴀsᴛɪɴɢ...")
    try:
        if "nobot" not in flags:
            sent = pin = 0
            for cid in list(store.chats):
                try:
                    msg = await _bc_send(bot, cid, rep, text)
                    sent += 1
                    if flags & {"pin", "pinloud"}:
                        try:
                            await msg.pin(disable_notification="pinloud" not in flags)
                            pin += 1
                        except Exception:
                            pass
                    await asyncio.sleep(0.2)
                except FloodWait as fw:
                    if fw.value > 200:
                        continue
                    await asyncio.sleep(fw.value)
                except Exception:
                    continue
            await rsay(m, f"✅ ʙʀᴏᴀᴅᴄᴀsᴛᴇᴅ ᴍᴇssᴀɢᴇ ɪɴ {mono(sent)} ᴄʜᴀᴛs ᴡɪᴛʜ {mono(pin)} ᴘɪɴs ғʀᴏᴍ ʙᴏᴛ.")
        if "user" in flags:
            n = 0
            for uid in list(store.users):
                try:
                    await _bc_send(bot, uid, rep, text)
                    n += 1
                    await asyncio.sleep(0.2)
                except FloodWait as fw:
                    if fw.value > 200:
                        continue
                    await asyncio.sleep(fw.value)
                except Exception:
                    pass
            await rsay(m, f"✅ ʙʀᴏᴀᴅᴄᴀsᴛᴇᴅ ᴍᴇssᴀɢᴇ ᴛᴏ {mono(n)} ᴜsᴇʀs.")
        if "assistant" in flags and assistant_ready():
            aw = await rsay(m, "🔔 ᴀssɪsᴛᴀɴᴛ ʙʀᴏᴀᴅᴄᴀsᴛ sᴛᴀʀᴛᴇᴅ...")
            n = 0
            async for d in assistant.get_dialogs():
                if d.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP, ChatType.CHANNEL):
                    continue
                try:
                    await _bc_send(assistant, d.chat.id, rep, text)
                    n += 1
                    await asyncio.sleep(3)
                except FloodWait as fw:
                    if fw.value > 200:
                        continue
                    await asyncio.sleep(fw.value)
                except Exception:
                    continue
            try:
                await aw.edit_text(f"<b>ᴀssɪsᴛᴀɴᴛ ʙʀᴏᴀᴅᴄᴀsᴛ :</b>\n\n↬ ʙʀᴏᴀᴅᴄᴀsᴛᴇᴅ ɪɴ {mono(n)} ᴄʜᴀᴛs.")
            except Exception:
                pass
    except Exception as e:
        await report_error(m.chat.id, e, "broadcast")
    finally:
        IS_BROADCASTING = False


# ───────────────────────── MASS ACTION (GROUP OWNER) ─────────────────────────
MASS = ["banall", "unbanall", "muteall", "unmuteall", "kickall", "unpinall"]


@bot.on_message(filters.command(MASS) & filters.group)
async def mass_cmd(_, m: Message):
    if not m.from_user:
        return
    try:
        mem = await bot.get_chat_member(m.chat.id, m.from_user.id)
    except Exception:
        return
    if mem.status != ChatMemberStatus.OWNER:
        return await m.reply_text("❌ ᴏɴʟʏ ᴛʜᴇ ɢʀᴏᴜᴘ ᴏᴡɴᴇʀ ᴄᴀɴ ᴜsᴇ ᴛʜɪs.")
    cmd = m.command[0].lower()
    await m.reply_text(
        f"⚠️ <b>/{cmd}</b> — ᴀʀᴇ ʏᴏᴜ sᴜʀᴇ?",
        reply_markup=IKM([[
            IKB("✅ ʏᴇs", callback_data=f"mass:{cmd}:{m.from_user.id}"),
            IKB("❌ ɴᴏ", callback_data=f"mass:no:{m.from_user.id}"),
        ]]),
    )


@bot.on_callback_query(filters.regex(r"^mass:"))
async def mass_cb(_, cq):
    _, act, uid = cq.data.split(":")
    if cq.from_user.id != int(uid):
        return await cq.answer("❌ ᴛʜɪs ɪsɴ'ᴛ ғᴏʀ ʏᴏᴜ.", show_alert=True)
    if act == "no":
        return await cq.message.edit_text("❎ ᴄᴀɴᴄᴇʟʟᴇᴅ.")
    chat_id = cq.message.chat.id
    await cq.message.edit_text("⏳ ᴘʀᴏᴄᴇssɪɴɢ, ᴘʟᴇᴀsᴇ ᴡᴀɪᴛ...")
    me = (await bot.get_me()).id
    count = 0
    try:
        if act == "unpinall":
            await bot.unpin_all_chat_messages(chat_id)
            return await cq.message.edit_text("✅ ᴀʟʟ ᴍᴇssᴀɢᴇs ᴜɴᴘɪɴɴᴇᴅ.")
        flt = {"unbanall": ChatMembersFilter.BANNED,
               "unmuteall": ChatMembersFilter.RESTRICTED}.get(act, ChatMembersFilter.SEARCH)
        perms = (await bot.get_chat(chat_id)).permissions
        async for mem in bot.get_chat_members(chat_id, filter=flt):
            u = mem.user
            if not u or u.id == me or u.id == int(uid):
                continue
            if act in ("banall", "kickall", "muteall") and mem.status in (
                ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER
            ):
                continue
            for attempt in range(2):
                try:
                    if act == "banall":
                        await bot.ban_chat_member(chat_id, u.id)
                    elif act == "kickall":
                        await bot.ban_chat_member(chat_id, u.id)
                        await bot.unban_chat_member(chat_id, u.id)
                    elif act == "unbanall":
                        await bot.unban_chat_member(chat_id, u.id)
                    elif act == "muteall":
                        await bot.restrict_chat_member(chat_id, u.id, ChatPermissions())
                    elif act == "unmuteall":
                        await bot.restrict_chat_member(chat_id, u.id, perms)
                    count += 1
                    break
                except FloodWait as e:
                    await asyncio.sleep(e.value)
                except Exception:
                    break
            await asyncio.sleep(0.1)
    except Exception as e:
        return await cq.message.edit_text(f"❌ ᴇʀʀᴏʀ: <code>{esc(str(e)[:200])}</code>\nᴘʟᴇᴀsᴇ ᴄʜᴇᴄᴋ ᴛʜᴇ ʙᴏᴛ's ᴀᴅᴍɪɴ ʀɪɢʜᴛs.")
    await cq.message.edit_text(f"✅ <b>{act}</b> ᴅᴏɴᴇ ғᴏʀ {mono(count)} ᴍᴇᴍʙᴇʀs.")


# ───────────────────────── SONG DOWNLOAD ─────────────────────────
@bot.on_message(filters.command("song"))
async def song_cmd(_, m: Message):
    query = " ".join(m.command[1:]) or (m.reply_to_message.text if m.reply_to_message else "")
    if not query:
        return await m.reply_text("❌ Usage: <code>/song song name or YouTube link</code>")
    st = await m.reply_text("🎵 ᴘʀᴇᴘᴀʀɪɴɢ ʏᴏᴜʀ ᴛʀᴀᴄᴋ...")
    try:
        meta = await run(_meta, query)
    except Exception:
        return await st.edit_text("❌ sᴏɴɢ ɴᴏᴛ ғᴏᴜɴᴅ.")
    await st.delete()
    await safe_delete(m)  # /song message delete
    caption = f"{meta['title']}\n⏱ {fmt_duration(meta['duration'])}"
    kb = IKM([[IKB("🎧 ᴍᴘ3", callback_data=f"sng:mp3:{meta['vid']}"),
               IKB("🎬 ᴍᴘ4", callback_data=f"sng:mp4:{meta['vid']}")],
              [IKB("◉ ᴄʟᴏsᴇ ◉", callback_data="cls:x")]])
    try:
        await bot.send_photo(m.chat.id, meta["thumb"], caption=esc(caption), reply_markup=kb)
    except Exception:
        await bot.send_message(m.chat.id, esc(caption), reply_markup=kb)


@bot.on_callback_query(filters.regex(r"^sng:"))
async def song_cb(_, cq):
    _, kind, vid = cq.data.split(":")
    await cq.answer("⬇️ Downloading...")
    title = ((cq.message.caption or cq.message.text or vid).splitlines() or [vid])[0]
    st = await cq.message.reply_text("⬇️ ᴅᴏᴡɴʟᴏᴀᴅɪɴɢ, ᴘʟᴇᴀsᴇ ᴡᴀɪᴛ...")
    path = None
    try:
        video = kind == "mp4"
        url = await run(_api_stream, "video" if video else "audio", vid)
        path = await run(_download, url, "video" if video else "audio", vid)
        cap = f"🎶 {esc(title)}\n\n❖ ᴅᴇᴠᴇʟᴏᴘᴇʀ » {STYLE_NAME}"
        if video:
            await cq.message.reply_video(path, caption=cap)
        else:
            await cq.message.reply_audio(path, caption=cap, title=title)
        await st.delete()
    except Exception as e:
        log.error("song dl error: %s", e, exc_info=e)
        await st.edit_text(ERR_TXT.format(esc(type(e).__name__)))
    finally:
        if path and os.path.exists(path):
            os.remove(path)


# ───────────────────────── ASSISTANT LOGIN (OWNER) ─────────────────────────
@bot.on_message(filters.command("add_assistant") & filters.private & filters.user(OWNER_ID))
async def add_assistant_cmd(_, m: Message):
    login_state[m.from_user.id] = {"step": "phone"}
    await m.reply_text(
        "📱 <b>Assistant Login</b>\n\nSend the assistant account's phone number "
        "with country code.\nExample: <code>+919876543210</code>\n\n"
        "Cancel: /cancel"
    )


@bot.on_message(filters.command("remove_assistant") & filters.private & filters.user(OWNER_ID))
async def remove_assistant_cmd(_, m: Message):
    global assistant, calls
    if assistant:
        try:
            await assistant.stop()
        except Exception:
            pass
    assistant, calls = None, None
    queues.clear()
    store.session = ""
    store.save()
    if os.path.exists(SESSION_FILE):
        os.remove(SESSION_FILE)
    await m.reply_text("🗑 Assistant removed.")


@bot.on_message(filters.command("cancel") & filters.private & filters.user(OWNER_ID))
async def cancel_cmd(_, m: Message):
    st = login_state.pop(m.from_user.id, None)
    if st and st.get("client"):
        try:
            await st["client"].disconnect()
        except Exception:
            pass
    await m.reply_text("❎ Cancelled.")


@bot.on_message(
    filters.private & filters.user(OWNER_ID) & filters.text & ~filters.regex(r"^/")
)
async def login_flow(_, m: Message):
    uid = m.from_user.id
    st = login_state.get(uid)
    if not st:
        return
    text = m.text.strip()

    if st["step"] == "phone":
        client = Client(f"login_{uid}", api_id=API_ID, api_hash=API_HASH, in_memory=True)
        try:
            await client.connect()
            sent = await client.send_code(text)
        except PhoneNumberInvalid:
            return await m.reply_text("❌ Wrong number. Please send it again.")
        except Exception as e:
            return await m.reply_text(f"❌ Error: <code>{esc(str(e))}</code>")
        st.update(step="code", client=client, phone=text, hash=sent.phone_code_hash)
        return await m.reply_text(
            "📩 Telegram sent you an OTP.\n\n⚠️ Send the OTP <b>with spaces</b>, "
            "like <code>1 2 3 4 5</code>."
        )

    if st["step"] == "code":
        client: Client = st["client"]
        try:
            await client.sign_in(st["phone"], st["hash"], text.replace(" ", ""))
        except SessionPasswordNeeded:
            st["step"] = "password"
            return await m.reply_text("🔐 Send your 2-Step Verification password.")
        except PhoneCodeInvalid:
            return await m.reply_text("❌ Wrong OTP. Please send it again.")
        except PhoneCodeExpired:
            login_state.pop(uid, None)
            await client.disconnect()
            return await m.reply_text("⌛ OTP expired. Run /add_assistant again.")
        except Exception as e:
            return await m.reply_text(f"❌ Error: <code>{esc(str(e))}</code>")
        return await finish_login(m, uid, client)

    if st["step"] == "password":
        client = st["client"]
        try:
            await client.check_password(text)
        except PasswordHashInvalid:
            return await m.reply_text("❌ Wrong password. Please send it again.")
        except Exception as e:
            return await m.reply_text(f"❌ Error: <code>{esc(str(e))}</code>")
        return await finish_login(m, uid, client)


async def finish_login(m: Message, uid: int, client: Client) -> None:
    session = await client.export_session_string()
    await client.disconnect()
    login_state.pop(uid, None)
    save_session(session)
    try:
        await start_assistant(session)
        me = await assistant.get_me()
        await m.reply_text(
            f"✅ <b>Assistant logged in!</b>\n👤 {esc(me.first_name)} (<code>{me.id}</code>)"
        )
        await m.reply_text(
            "🔑 <b>SESSION_STRING</b> (save it in Render Environment Variables, then delete this message):\n\n"
            f"<code>{session}</code>\n\n⚠️ Treat this like a password, don't show it to anyone."
        )
    except Exception as e:
        await m.reply_text(f"❌ Assistant failed to start: <code>{esc(str(e))}</code>")


# ───────────────────────── TAG MODULE ─────────────────────────
tag_tasks: Dict[int, asyncio.Task] = {}

GM_MSGS = [
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ ☀️ Subah ki pehli chai se pehle tumhari yaad aa gayi 😘",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ 🌸 Uth jao, tumhari smile ke bina din shuru hi nahi hota 😍",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ 🌞 Aaj ka din bhi tumse hi sundar lagega, bas ek smile de do 😉",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ ❤️ Suraj nikal gaya hai par meri nazar abhi bhi tumpe ruki hai 🙈",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ 😘 Neend khul gayi ho to ek msg kar do, mera din ban jayega",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ ☕ Chai thandi ho rahi hai, tum bhi uth jao warna main yahin se awaaz lagata rahunga 😜",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ 💕 Subah subah tum yaad aate ho, phir poora din dil ko chain nahi aata",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ 🌼 Phool bhi tumhe dekh ke khil jaate hain, uth jao aur bagiya mehka do 😍",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ 🌅 Aankhein kholo, nayi subah tumhara intezaar kar rahi hai, aur main bhi 😉",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ 😍 Kaash har subah tumhara chehra dekh ke hi shuru ho 💖",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ 🤗 Aaj bhi tum hi meri pehli dua ho, uth jao jaan 😘",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ 🌻 Tumhari ek muskurahat se meri poori subah ban jaati hai",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ 🙈 Raat bhar sapno me aaye the tum, ab subah ko bhi sataoge kya? 😜",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ 💌 Aaj ka pehla msg tumhare naam, baaki din ki baaten baad me 😘",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ ☀️ Dhoop bhi tumse jalti hai, kyunki tum usse zyada chamakte ho ✨",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ 🌹 Ek gulab tumhare liye, ek smile mere liye, deal? 😉",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ 🥰 Tum uthoge tabhi to meri subah hogi, jaldi aao na",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ 😇 Bhagwan se kuch nahi maanga aaj, bas tumhari khushi maangi hai 💕",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ 🐦 Chidiya bhi tumhare liye gaana gaa rahi hai, sun lo zara 🎶",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ 💫 Aaj ka din tumhare naam, jo chaho maango, bas ek smile pehle 😘",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ 😏 Itni der tak soye ho, kahin sapno me kisi aur ke saath to nahi the? 🙄",
    "ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ 🌄 Subah ki hawa me bhi tumhari khushboo hai, jaan 💖",
]

GN_MSGS = [
    "ɢᴏᴏᴅ ɴɪɢʜᴛ 🌙 Aankhein band karo aur sapno me mujhse milne aa jana 😘",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ 💤 Chand ko bol diya hai tumhe thandi roshni dena, main to sapno me milunga 😉",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ ✨ Tumhare bina raat adhoori lagti hai, par sapne me to aaoge na? 🙈",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ ❤️ Aaj raat ek hi dua hai, sapne me bhi tum hi aao 💕",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ 😴 Itni der tak jaag ke kya karogi/karoge, aao dil me so jao 😘",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ 🌌 Taare gin rahi thi? Mere paas aao, tumhari aankhon me hi saare taare hain ✨",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ 🥰 Meri aakhri soch bhi tum, meri pehli soch bhi tum 💖",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ 🌜 Chaand se kaha hai tumhari raat meethi bana de, ab so jao jaan",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ 😍 Raat bahut lambi hai, par tumhari yaad usse bhi lambi hai 🙈",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ 💋 Ek virtual kiss maathe pe, ab chup chap so jao 😘",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ 🌠 Tootte taare se tumhe hi maang liya aaj raat 😉",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ 🛏️ Blanket odh lo, aur sapne me mera haath thaam lena 🤗",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ 😘 Subah uthte hi pehla msg mujhe karna, warna main roothunga 🙄",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ 💫 Tum so jaoge to chaand bhi tumhe dekhte dekhte so jayega",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ 🌹 Meethe sapne, pyaari neend, aur sapno me sirf main 😜",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ 😇 Din bhar ki thakaan bhool jao, bas meri yaad le ke so jao 💕",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ 🌙 Tumhari neend me bhi main hi hoon, aur sapno me bhi 😏",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ 💞 Aaj raat ka chand bhi tumse jalta hai, so jao ab 😘",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ 🥱 Aankhein bhaari ho gayi hain? Meri baahon me aake so jao 🤗",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ ⭐ Duniya ke saare taare tumhare liye, aur tum mere liye 💖",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ 😴 Sapne me milte hain, wahan koi rok-tok nahi hogi 😉",
    "ɢᴏᴏᴅ ɴɪɢʜᴛ 🌃 Raat ki khamoshi me bhi tumhari hansi goonjti hai, sweet dreams jaan",
]

TAG_MSGS = [
    "❤️ Kahan ho tum, kab se tumhari raah dekh raha hoon 🙈",
    "😘 Aaj bahut yaad aayi tumhari, kuch bolo na",
    "✨ Group me tumhare bina ronak hi nahi aati, active ho jao 😍",
    "🙄 Itni der se chup ho, naraz ho kya mujhse?",
    "💕 Aaj tumhari smile dekhne ka mann hai, ek msg kar do",
    "😜 Chalo ek game khelte hain, pehle jo msg karega wo jeetega",
    "🌸 Kuch to bolo, warna main tumhe baar baar tag karta rahunga 😏",
    "😍 Tum online aate ho to group ki raunak badh jaati hai",
    "🤗 Aao baatein karte hain, aaj ka din kaisa tha?",
    "💫 Bata do aaj kis ke baare me soch rahe ho? Kahin mere baare me to nahi? 😉",
    "🥰 Tum sabse special ho is group me, ye bata raha hoon taaki ghamand na ho 😜",
    "😎 Kaun kaun active hai? Haath khade karo 🙋",
    "💌 Ek msg de do, dil ko sukoon mil jayega",
    "🍫 Chocolate loge ya meri baatein? Dono milegi, aao to sahi 😘",
    "🎶 Koi gaana suna do, mood ban jayega",
    "🙈 Chhup chhup ke dekhte ho par bolte nahi, aaj to bolna padega",
    "🔥 Group ko garam karo, aaj tumhari baari hai",
    "😏 Tumhe tag kiya hai, ab bachke nahi nikal sakte",
    "🌹 Tumhare bina ye group adhoora hai, aa jao na jaan",
    "😇 Jo online hai wo reply kare, jo offline hai wo sapne me milega",
]

HI_MSGS = [
    "Aree suno to sahi, ek baat bolni thi tumse 😘",
    "Dil ki baat dil me mat rakho, bol do na 💕",
    "Kya haal hai janab, bahut din ho gaye baat kiye 🙈",
    "Aaj mausam bhi pyaara hai aur tum bhi, bas thodi si baat kar lo 😍",
    "Khaana khaya ya nahi? Warna main bhookha rahunga 😜",
    "Itna kyun sharmaate ho, hum bhi to tumhare apne hain 🤗",
    "Kabhi hamare liye bhi time nikal liya karo, hum bhi insaan hain 😏",
    "Tumhari yaad aati hai to chai me bhi cheeni kam lagti hai ☕",
    "Aao na, thodi der baith ke baatein karte hain 💫",
    "Bina bataye gayab ho jaate ho, ye kaunsi baat hui? 🙄",
    "Tumhare liye kuch special socha hai, pehle msg to karo 😉",
    "Dil to bahut kuch kehta hai, par tum sunte hi nahi ❤️",
    "Aaj ka din to tumhare naam kar diya, ab tum jaano 😘",
    "Online aao ya na aao, yaad to tumhari aani hi hai 🥰",
    "Itna bhaav mat khao, thoda hamare liye bhi bachao 😜",
    "Chalo ek sach batao, kitni baar socha hamare baare me? 🙈",
    "Tum jaisa koi nahi, ye line sabko nahi bolta, sirf tumhe 💖",
    "Raat ho ya din, tumhara naam hi zubaan pe rehta hai 😍",
    "Apna khayal rakhna, warna main fikar me dubla ho jaunga 🤗",
    "Hamari dosti pe poora bharosa hai, par pyaar pe bhi thoda mauka do 😏",
]

SHAYARI = [
    "Tere bina ye zindagi adhoori si lagti hai,\nteri ek jhalak se meri duniya poori si lagti hai 💕",
    "Teri aankhon me kho jaane ko dil karta hai,\nbas tujhe hi dekhte rehne ko dil karta hai 😍",
    "Mohabbat me kuch bhi mushkil nahi hota,\nbas tera saath ho to har raasta aasan hota 🌹",
    "Dil ne tujhe chaha hai bahut shiddat se,\nab tu bhi bol de, hum tere hain isi chaahat se ❤️",
    "Chaand bhi sharma jaata hai tujhe dekh ke,\nkahin tu uss se bhi zyada roshan to nahi 🌙",
    "Tere naam se din shuru hota hai mera,\nteri yaad pe hi raat ka sawera 😘",
    "Tum mile to jaise saari kaayanaat mil gayi,\nteri ek muskaan se meri duniya khil gayi 💫",
    "Pyaar ka matlab sirf tera saath hai,\nbaaki duniya to bas ek ehsaas hai ✨",
    "Kuch to baat hai tujhme jo sabse alag hai,\nteri har ada me ek naya rang hai 🥰",
    "Ishq ki raah me tera haath thaama hai,\nab to zindagi ka har safar tere naam hai 💞",
    "Teri yaadon ka mausam ab bhi mehkta hai,\nharr gali harr mod pe tera naam dikhta hai 🌸",
    "Aankhon ne aankhon se jaane kya kaha,\ndil ne dil se bas tujhe hi chaha 🙈",
    "Tujhe paane ki chaahat me sab kuch haar gaye,\nphir bhi dil ne kaha, tujhpe sab kuch vaar gaye 💔",
    "Raat ke andhere me bhi tera chehra dikhta hai,\nmera dil bas tujhi pe marta hai 😏",
    "Dosti me pyaar ho ya pyaar me dosti,\ntere saath ho to har baat lagti hai masti 😜",
    "Teri muskurahat meri sabse badi daulat hai,\nbaaki duniya ki har cheez sab faltu hai 💖",
]

VC_MSGS = [
    "🎙 VC me aao na, tumhare bina maza nahi aa raha 😘",
    "🎧 Voice chat shuru ho gayi hai, jaldi join karo ❤️",
    "🔥 VC me gaane chal rahe hain, tum bhi aa jao 💃",
    "😍 Tumhari awaaz sunne ka mann hai, VC join karo na",
    "🥰 Sab VC me hain, bas tumhari kami hai, aa jao jaan",
    "🎶 Mic on karo aur VC me ronak laga do ✨",
    "🙈 Sharmao mat, VC me aake baat karo, hum kuch nahi kahenge 😜",
    "💫 VC ka mood hai, tumhare bina adhoora hai, jaldi aao",
    "🤗 Aaj ki raat VC me jamegi mehfil, tum bhi aana 🌙",
    "😎 Jo VC me nahi aayega usse hum naraz ho jayenge 🙄",
]

TAG_ONE = {
    "gmtag": GM_MSGS, "gntag": GN_MSGS, "hitag": HI_MSGS,
    "shayari": SHAYARI, "vctag": VC_MSGS, "lifetag": VC_MSGS,
}
TAG_ALL = ["tagall", "all", "allmention", "mentionall"]
TAG_ADMIN = ["admintag", "adminmention", "atag"]
TAG_PFX = ["/", "@", "#"]
TAG_STOPS = ["gmstop", "gnstop", "cancle", "cancel", "histop", "lifestop", "shstop",
             "shayarioff", "tagstop", "tagoff", "vcstop", "alloff"]
TAG_EMOJI = ["🦋🦋🦋🦋🦋", "🧚🌸🧋🍬🫖", "🥀🌷🌹🌺💐", "🌸🌿💮🌱🌵", "💘💝💖💗💓",
             "🍎🍊🍋🍉🍇", "⭐🌟✨💫🌙", "🐼🐨🐯🐰🦊"]
TAG_ONE_EMOJI = ["🦋", "🌸", "💖", "✨", "🌹", "💫", "🍬", "🌷", "🧚", "💘"]


async def get_tag_users(chat_id: int) -> list:
    clients = []
    if assistant_ready():
        if not await assistant_in_chat(chat_id):
            await join_assistant(chat_id)
        clients.append(assistant)
    clients.append(bot)
    found: Dict[int, object] = {}
    for c in clients:
        try:
            async for mem in c.get_chat_members(chat_id):
                u = mem.user
                if not u or u.is_bot or getattr(u, "is_deleted", False):
                    continue
                found.setdefault(u.id, u)
        except Exception as e:
            log.warning("members fetch fail: %s", e)
        if found:
            break
    for uid, u in seen_users.get(chat_id, {}).items():  # recent speakers as backup
        found.setdefault(uid, u)
    return list(found.values())


async def _tag_send(chat_id: int, text: str, reply_to: int = None) -> bool:
    """Bot API se bhejta hai, taaki group ke kisi bhi member ka mention chale."""
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
               "link_preview_options": NOPREVIEW}
    if reply_to:
        payload["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
    for _ in range(3):
        try:
            await bapi("sendMessage", **payload)
            return True
        except RuntimeError as e:
            mt = re.search(r"retry after (\d+)", str(e))
            if mt:
                await asyncio.sleep(int(mt.group(1)) + 2)
                continue
            log.warning("tag send fail: %s", e)
            return False
    return False


def _ment(u, label: str = None) -> str:
    name = esc(label or (u.first_name or "User")[:25])
    return f'<a href="tg://user?id={u.id}">{name}</a>'


async def _tag_job(chat_id: int, users: list, per: int, delay: float, build, reply_to: int = None):
    sent = 0
    try:
        for i in range(0, len(users), per):
            grp = users[i:i + per]
            if await _tag_send(chat_id, build(grp), reply_to):
                sent += len(grp)
            await asyncio.sleep(delay)
        await bot.send_message(
            chat_id,
            "✅ <b>ᴛᴀɢɢɪɴɢ ᴄᴏᴍᴘʟᴇᴛᴇᴅ!</b>\n\n"
            f"👑 <b>ᴛᴏᴛᴀʟ ᴍᴇᴍʙᴇʀs :</b> <code>{len(users)}</code>\n"
            f"🔥 <b>ᴛᴀɢɢᴇᴅ ᴍᴇᴍʙᴇʀs :</b> <code>{sent}</code>",
        )
    except asyncio.CancelledError:
        pass
    except Exception as e:
        await report_error(chat_id, e, "tag")
    finally:
        if tag_tasks.get(chat_id) is asyncio.current_task():
            tag_tasks.pop(chat_id, None)


async def _tag_guard(m: Message) -> bool:
    if not await check_m(m):
        await m.reply_text("🚫 <b>ʏᴏᴜ ᴀʀᴇ ɴᴏᴛ ᴀᴅᴍɪɴ ʙᴀʙʏ, ᴏɴʟʏ ᴀᴅᴍɪɴs ᴄᴀɴ ᴛᴀɢ ᴍᴇᴍʙᴇʀs.</b>")
        return False
    cur = tag_tasks.get(m.chat.id)
    if cur and not cur.done():
        await m.reply_text("⚠️ <b>ᴘʟᴇᴀsᴇ sᴛᴏᴘ ᴄᴜʀʀᴇɴᴛ ᴘʀᴏᴄᴇss ғɪʀsᴛ...</b>")
        return False
    return True


async def _tag_start(m: Message, per: int, delay: float, build, reply_to: int = None):
    st = await m.reply_text("⏳ ғᴇᴛᴄʜɪɴɢ ᴍᴇᴍʙᴇʀs...")
    users = await get_tag_users(m.chat.id)
    if not users:
        return await st.edit_text("⚠️ ɴᴏ ᴍᴇᴍʙᴇʀs ғᴏᴜɴᴅ. ᴍᴀᴋᴇ sᴜʀᴇ ᴛʜᴇ ᴀssɪsᴛᴀɴᴛ ɪs ᴀᴅᴅᴇᴅ ᴛᴏ ᴛʜᴇ ɢʀᴏᴜᴘ.")
    await safe_delete(st)
    tag_tasks[m.chat.id] = asyncio.create_task(
        _tag_job(m.chat.id, users, per, delay, build, reply_to)
    )


# gmtag / gntag / hitag / shayari / vctag : ek message me ek member, 4 sec gap
@bot.on_message(filters.command(list(TAG_ONE), prefixes=TAG_PFX) & filters.group)
async def tag_one_cmd(_, m: Message):
    if not await _tag_guard(m):
        return
    pool = TAG_ONE[m.command[0].lower()]
    rep = m.reply_to_message
    if rep:  # reply mode: replied message pe emoji mention
        build = lambda g: _ment(g[0], random.choice(TAG_ONE_EMOJI))
        return await _tag_start(m, 1, 4, build, reply_to=rep.id)
    build = lambda g: f"{_ment(g[0])} {random.choice(pool)}"
    await _tag_start(m, 1, 4, build)


# tagall : 5 members per message with emojis
@bot.on_message(filters.command(TAG_ALL, prefixes=TAG_PFX) & filters.group)
async def tag_all_cmd(_, m: Message):
    if not await _tag_guard(m):
        return
    rep = m.reply_to_message
    text = " ".join(m.command[1:])
    if rep:
        def build(g):
            em = random.choice(TAG_EMOJI)
            return " ".join(_ment(u, em[i % len(em)] if len(em) == 5 else "•") for i, u in enumerate(g))
        return await _tag_start(m, 5, 2, build, reply_to=rep.id)
    msg = esc(text) if text else None

    def build(g):
        em = random.choice(TAG_EMOJI)
        ments = " ".join(_ment(u, em[i]) if len(em) >= 5 else _ment(u) for i, u in enumerate(g))
        return f"{msg or random.choice(TAG_MSGS)}\n{ments}"
    await _tag_start(m, 5, 2, build)


# utag : custom text, 5 members per message
@bot.on_message(filters.command("utag", prefixes=TAG_PFX) & filters.group)
async def utag_cmd(_, m: Message):
    if not await _tag_guard(m):
        return
    rep = m.reply_to_message
    text = " ".join(m.command[1:])
    if text and rep:
        return await m.reply_text("⚠️ <b>ɢɪᴠᴇ ᴍᴇ ᴏɴᴇ ᴀʀɢᴜᴍᴇɴᴛ ᴏɴʟʏ!</b>")
    if rep:
        build = lambda g: " ".join(_ment(u) for u in g)
        return await _tag_start(m, 5, 2, build, reply_to=rep.id)
    if not text:
        return await m.reply_text("👑 <b>ᴜsᴀɢᴇ:</b> /utag ʜᴇʟʟᴏ ғʀɪᴇɴᴅs — ᴏʀ ʀᴇᴘʟʏ ᴛᴏ ᴀ ᴍᴇssᴀɢᴇ")
    safe = esc(text)
    build = lambda g: " ".join(_ment(u) for u in g) + f"\n\n{safe}"
    await _tag_start(m, 5, 2, build)


# admintag : sab admins ko ek message me (koi bhi use kar sakta hai)
@bot.on_message(filters.command(TAG_ADMIN, prefixes=TAG_PFX) & filters.group)
async def admintag_cmd(_, m: Message):
    admins = []
    try:
        async for mem in bot.get_chat_members(m.chat.id, filter=ChatMembersFilter.ADMINISTRATORS):
            if mem.user and not mem.user.is_bot:
                admins.append(mem.user)
    except Exception as e:
        return await report_error(m.chat.id, e, "admintag")
    if not admins:
        return await m.reply_text("⚠️ ɴᴏ ᴀᴅᴍɪɴs ғᴏᴜɴᴅ.")
    text = esc(" ".join(m.command[1:])) or "📢 ᴀᴅᴍɪɴs ᴀᴛᴛᴇɴᴛɪᴏɴ!"
    rep = m.reply_to_message
    await _tag_send(m.chat.id, f"{text}\n" + " ".join(_ment(u, "👮") for u in admins),
                    reply_to=(rep.id if rep else m.id))


@bot.on_message(filters.command(TAG_STOPS, prefixes=TAG_PFX) & filters.group)
async def tag_stop_cmd(_, m: Message):
    t = tag_tasks.get(m.chat.id)
    if not t or t.done():
        return await m.reply_text("⚠️ <b>ᴄᴜʀʀᴇɴᴛʟʏ ɪ'ᴍ ɴᴏᴛ ᴛᴀɢɢɪɴɢ ʙᴀʙʏ.</b>")
    if not await check_m(m):
        return await m.reply_text("🚫 <b>ᴏɴʟʏ ᴀᴅᴍɪɴs ᴄᴀɴ sᴛᴏᴘ ᴛᴀɢɢɪɴɢ.</b>")
    t.cancel()
    tag_tasks.pop(m.chat.id, None)
    await m.reply_text("🛑 <b>ᴛᴀɢɢɪɴɢ sᴛᴏᴘᴘᴇᴅ.</b>")


# ───────────────────────── EXTRA TOOLS / FUN ─────────────────────────
def _http(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


TRUTHS = [
    "What's the most embarrassing thing you've ever done?",
    "Who was your first crush?",
    "What's a secret you've never told anyone?",
    "What's the biggest lie you've ever told?",
    "Which person in this group do you like the most?",
    "What's your most childish habit?",
    "Have you ever cheated in an exam?",
    "What's the weirdest dream you've ever had?",
    "What's your biggest fear?",
    "What's the last thing you searched on your phone?",
    "Who do you text the most?",
    "What's one thing you'd change about yourself?",
]
DARES = [
    "Send your most recent selfie in this chat.",
    "Change your name to 'Potato' for 10 minutes.",
    "Send a voice message singing your favourite song.",
    "Say 'I love you' to the 5th person in your chat list.",
    "Write a funny poem about the person above you.",
    "Send a screenshot of your home screen.",
    "Talk in emojis only for the next 5 minutes.",
    "Compliment every person who talks in this group.",
    "Send your funniest sticker.",
    "Tell everyone your most unusual talent.",
    "Set your status to 'I am a banana' for 1 hour.",
    "Describe your crush without saying their name.",
]
DICE = {"dice": "🎲", "dart": "🎯", "basket": "🏀", "football": "⚽", "bowling": "🎳", "slot": "🎰"}


@bot.on_message(filters.command("id"))
async def id_cmd(_, m: Message):
    lines = []
    if m.from_user:
        lines.append(f"<b>ʏᴏᴜʀ ɪᴅ :</b> <code>{m.from_user.id}</code>")
    lines += [f"<b>ᴄʜᴀᴛ ɪᴅ :</b> <code>{m.chat.id}</code>",
              f"<b>ᴍᴇssᴀɢᴇ ɪᴅ :</b> <code>{m.id}</code>"]
    r = m.reply_to_message
    if r and r.from_user:
        lines.append(f"<b>ʀᴇᴘʟɪᴇᴅ ᴜsᴇʀ ɪᴅ :</b> <code>{r.from_user.id}</code>")
    await m.reply_text(qt("\n".join(lines)))


@bot.on_message(filters.command("info"))
async def info_cmd(_, m: Message):
    try:
        u = await get_target_user(m) or m.from_user
        if not u:
            return
        uname = f"@{u.username}" if u.username else "ɴᴏɴᴇ"
        await m.reply_text(qt(
            "<b>👤 ᴜsᴇʀ ɪɴғᴏ</b>\n\n"
            f"<b>ɪᴅ :</b> <code>{u.id}</code>\n"
            f"<b>ɴᴀᴍᴇ :</b> {mention(u)}\n"
            f"<b>ᴜsᴇʀɴᴀᴍᴇ :</b> {esc(uname)}\n"
            f"<b>ʙᴏᴛ :</b> {'ʏᴇs' if u.is_bot else 'ɴᴏ'}"
        ))
    except Exception as e:
        await report_error(m.chat.id, e, "info")


@bot.on_message(filters.command("love"))
async def love_cmd(_, m: Message):
    args = m.command[1:]
    if m.reply_to_message and m.reply_to_message.from_user and m.from_user and not args:
        a, b = m.from_user.first_name or "You", m.reply_to_message.from_user.first_name or "Them"
    elif len(args) >= 2:
        a, b = args[0], args[1]
    elif len(args) == 1 and m.from_user:
        a, b = m.from_user.first_name or "You", args[0]
    else:
        return await m.reply_text("<b>ᴜsᴀɢᴇ :</b> /love name1 name2 — ᴏʀ ʀᴇᴘʟʏ ᴛᴏ ᴀ ᴜsᴇʀ")
    pct = zlib.crc32("".join(sorted([a.lower(), b.lower()])).encode()) % 101
    bar = "❤️" * (pct // 10) + "🤍" * (10 - pct // 10)
    await m.reply_text(qt(
        f"💘 <b>ʟᴏᴠᴇ ᴄᴀʟᴄᴜʟᴀᴛᴏʀ</b>\n\n<b>{esc(a)}</b> ❤️ <b>{esc(b)}</b>\n\n"
        f"{bar}\n<b>ʟᴏᴠᴇ ᴘᴇʀᴄᴇɴᴛᴀɢᴇ :</b> {mono(pct)}%"
    ))


@bot.on_message(filters.command(["truth", "dare"]))
async def truthdare_cmd(_, m: Message):
    if m.command[0].lower() == "truth":
        await m.reply_text(qt(f"🎭 <b>ᴛʀᴜᴛʜ</b>\n\n{random.choice(TRUTHS)}"))
    else:
        await m.reply_text(qt(f"🔥 <b>ᴅᴀʀᴇ</b>\n\n{random.choice(DARES)}"))


@bot.on_message(filters.command(list(DICE)))
async def dice_cmd(_, m: Message):
    try:
        await bot.send_dice(m.chat.id, DICE[m.command[0].lower()])
    except Exception as e:
        await report_error(m.chat.id, e, "dice")


@bot.on_message(filters.command("wish"))
async def wish_cmd(_, m: Message):
    text = " ".join(m.command[1:])
    if not text:
        return await m.reply_text("<b>ᴜsᴀɢᴇ :</b> /wish your wish")
    await m.reply_text(qt(
        f"✨ <b>ʏᴏᴜʀ ᴡɪsʜ :</b> {esc(text)}\n\n🔮 <b>ᴄʜᴀɴᴄᴇ ᴏғ ᴄᴏᴍɪɴɢ ᴛʀᴜᴇ :</b> {mono(random.randint(1, 100))}%"
    ))


@bot.on_message(filters.command("joke"))
async def joke_cmd(_, m: Message):
    try:
        url = ("https://v2.jokeapi.dev/joke/Any?blacklistFlags=nsfw,religious,political,racist,"
               "sexist,explicit&safe-mode")
        j = json.loads(await run(_http, url))
        txt = j.get("joke") or f"{j.get('setup', '')}\n\n{j.get('delivery', '')}"
        await m.reply_text(qt("😂 " + esc(txt)))
    except Exception as e:
        await report_error(m.chat.id, e, "joke")


@bot.on_message(filters.command("weather"))
async def weather_cmd(_, m: Message):
    city = " ".join(m.command[1:])
    if not city:
        return await m.reply_text("<b>ᴜsᴀɢᴇ :</b> /weather city name")
    try:
        j = json.loads(await run(_http, "https://wttr.in/" + quote(city) + "?format=j1"))
        c = j["current_condition"][0]
        area = j["nearest_area"][0]
        place = f"{area['areaName'][0]['value']}, {area['country'][0]['value']}"
        await m.reply_text(qt(
            f"🌦 <b>ᴡᴇᴀᴛʜᴇʀ ɪɴ {esc(place)}</b>\n\n"
            f"<b>ᴄᴏɴᴅɪᴛɪᴏɴ :</b> {esc(c['weatherDesc'][0]['value'])}\n"
            f"<b>ᴛᴇᴍᴘ :</b> {c['temp_C']}°C (ғᴇᴇʟs {c['FeelsLikeC']}°C)\n"
            f"<b>ʜᴜᴍɪᴅɪᴛʏ :</b> {c['humidity']}%\n"
            f"<b>ᴡɪɴᴅ :</b> {c['windspeedKmph']} km/h"
        ))
    except Exception as e:
        await report_error(m.chat.id, e, "weather")


@bot.on_message(filters.command(["tr", "translate"]))
async def tr_cmd(_, m: Message):
    args = m.command[1:]
    r = m.reply_to_message
    lang, text = "en", ""
    if r and (r.text or r.caption):
        text = r.text or r.caption
        if args:
            lang = args[0]
    elif len(args) >= 2:
        lang, text = args[0], " ".join(args[1:])
    if not text:
        return await m.reply_text("<b>ᴜsᴀɢᴇ :</b> /tr hi hello world — ᴏʀ ʀᴇᴘʟʏ ᴛᴏ ᴀ ᴍᴇssᴀɢᴇ ᴡɪᴛʜ /tr hi")
    try:
        url = ("https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl="
               + quote(lang) + "&dt=t&q=" + quote(text))
        j = json.loads(await run(_http, url))
        out = "".join(part[0] for part in j[0] if part and part[0])
        await m.reply_text(qt(f"🌐 <b>ᴛʀᴀɴsʟᴀᴛᴇᴅ</b> ({esc(str(j[2]))} → {esc(lang)})\n\n{esc(out)}"))
    except Exception as e:
        await report_error(m.chat.id, e, "tr")


@bot.on_message(filters.command("tts"))
async def tts_cmd(_, m: Message):
    args = m.command[1:]
    r = m.reply_to_message
    lang = "en"
    if args and len(args[0]) == 2 and (len(args) > 1 or (r and (r.text or r.caption))):
        lang, args = args[0], args[1:]
    text = " ".join(args) or ((r.text or r.caption) if r else "")
    if not text:
        return await m.reply_text("<b>ᴜsᴀɢᴇ :</b> /tts hello — ᴏʀ /tts hi नमस्ते")
    path = os.path.join(DATA_DIR, f"tts_{m.id}.mp3")
    try:
        def _mk():
            from gtts import gTTS
            gTTS(text=text[:500], lang=lang).save(path)
        await run(_mk)
        await m.reply_voice(path)
    except Exception as e:
        await report_error(m.chat.id, e, "tts")
    finally:
        if os.path.exists(path):
            os.remove(path)


@bot.on_message(filters.command("qr"))
async def qr_cmd(_, m: Message):
    text = " ".join(m.command[1:]) or ((m.reply_to_message.text or "") if m.reply_to_message else "")
    if not text:
        return await m.reply_text("<b>ᴜsᴀɢᴇ :</b> /qr text or link")
    try:
        await m.reply_photo("https://api.qrserver.com/v1/create-qr-code/?size=500x500&data=" + quote(text),
                            caption="✅ ǫʀ ᴄᴏᴅᴇ ʀᴇᴀᴅʏ")
    except Exception as e:
        await report_error(m.chat.id, e, "qr")


@bot.on_message(filters.command(["password", "pass"]))
async def password_cmd(_, m: Message):
    n = 12
    if len(m.command) > 1 and m.command[1].isdigit():
        n = max(6, min(int(m.command[1]), 64))
    chars = string.ascii_letters + string.digits + "!@#$%^&*"
    pw = "".join(random.SystemRandom().choice(chars) for _ in range(n))
    await m.reply_text(f"🔐 <b>ʏᴏᴜʀ ᴘᴀssᴡᴏʀᴅ :</b> <code>{esc(pw)}</code>")


_CALC_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
             ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod,
             ast.FloorDiv: operator.floordiv, ast.USub: operator.neg, ast.UAdd: operator.pos}


def _calc_eval(n):
    if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
        return n.value
    if isinstance(n, ast.BinOp) and type(n.op) in _CALC_OPS:
        a, b = _calc_eval(n.left), _calc_eval(n.right)
        if isinstance(n.op, ast.Pow) and abs(b) > 100:
            raise ValueError("power too large")
        return _CALC_OPS[type(n.op)](a, b)
    if isinstance(n, ast.UnaryOp) and type(n.op) in _CALC_OPS:
        return _CALC_OPS[type(n.op)](_calc_eval(n.operand))
    raise ValueError("unsupported expression")


@bot.on_message(filters.command(["calc", "math"]))
async def calc_cmd(_, m: Message):
    expr = " ".join(m.command[1:])
    if not expr:
        return await m.reply_text("<b>ᴜsᴀɢᴇ :</b> /calc 2+2*5")
    try:
        res = _calc_eval(ast.parse(expr, mode="eval").body)
        await m.reply_text(f"🧮 <code>{esc(expr)}</code> = <b>{res}</b>")
    except ZeroDivisionError:
        await m.reply_text("⚠️ ᴄᴀɴ'ᴛ ᴅɪᴠɪᴅᴇ ʙʏ ᴢᴇʀᴏ.")
    except Exception:
        await m.reply_text("⚠️ ɪɴᴠᴀʟɪᴅ ᴇxᴘʀᴇssɪᴏɴ.")


@bot.on_message(filters.command("github"))
async def github_cmd(_, m: Message):
    if len(m.command) < 2:
        return await m.reply_text("<b>ᴜsᴀɢᴇ :</b> /github username")
    try:
        j = json.loads(await run(_http, "https://api.github.com/users/" + quote(m.command[1])))
        cap = qt(
            f"<b>🐙 {esc(j.get('name') or j['login'])}</b> (@{esc(j['login'])})\n\n"
            f"<b>ʙɪᴏ :</b> {esc(j.get('bio') or '—')}\n"
            f"<b>ʀᴇᴘᴏs :</b> {j['public_repos']}  |  <b>ғᴏʟʟᴏᴡᴇʀs :</b> {j['followers']}  |  "
            f"<b>ғᴏʟʟᴏᴡɪɴɢ :</b> {j['following']}\n"
            f'<a href="{j["html_url"]}">ᴘʀᴏғɪʟᴇ ʟɪɴᴋ</a>'
        )
        try:
            await m.reply_photo(j["avatar_url"], caption=cap)
        except Exception:
            await m.reply_text(cap, disable_web_page_preview=True)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return await m.reply_text("⚠️ ɢɪᴛʜᴜʙ ᴜsᴇʀ ɴᴏᴛ ғᴏᴜɴᴅ.")
        await report_error(m.chat.id, e, "github")
    except Exception as e:
        await report_error(m.chat.id, e, "github")


def _yt_search(q: str) -> list:
    with YoutubeDL(_ydl_opts(extract_flat=True)) as y:
        return (y.extract_info(f"ytsearch5:{q}", download=False) or {}).get("entries") or []


@bot.on_message(filters.command("search"))
async def search_cmd(_, m: Message):
    q = " ".join(m.command[1:])
    if not q:
        return await m.reply_text("<b>ᴜsᴀɢᴇ :</b> /search song name")
    try:
        res = await run(_yt_search, q)
        if not res:
            return await m.reply_text("⚠️ ɴᴏ ʀᴇsᴜʟᴛs ғᴏᴜɴᴅ.")
        lines = []
        for i, r in enumerate(res, 1):
            lines.append(f'{mono(i)}. <a href="https://youtu.be/{r["id"]}">{esc(r.get("title") or r["id"])}</a>'
                         f" ({fmt_duration(r.get('duration'))})")
        await m.reply_text(qt("🔎 <b>sᴇᴀʀᴄʜ ʀᴇsᴜʟᴛs</b>\n\n" + "\n".join(lines)), disable_web_page_preview=True)
    except Exception as e:
        await report_error(m.chat.id, e, "search")


# ---- AFK ----
@bot.on_message(filters.command("afk"))
async def afk_cmd(_, m: Message):
    if not m.from_user:
        return
    reason = " ".join(m.command[1:])[:100]
    store.afk[m.from_user.id] = {"reason": reason, "ts": int(time.time())}
    store.save()
    await m.reply_text(f"💤 {mention(m.from_user)} <b>ɪs ɴᴏᴡ ᴀғᴋ!</b>" + (f"\n<b>ʀᴇᴀsᴏɴ :</b> {esc(reason)}" if reason else ""))


def _ago(ts: int) -> str:
    s = max(0, int(time.time()) - int(ts))
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    mi, s = divmod(s, 60)
    return " ".join(x for x in (f"{d}d" if d else "", f"{h}h" if h else "", f"{mi}m" if mi else "", f"{s}s") if x)


@bot.on_message(filters.group & filters.incoming, group=3)
async def afk_watch(_, m: Message):
    u = m.from_user
    if not u or not store.afk:
        return
    if (m.text or "").lower().startswith("/afk"):
        return
    try:
        if u.id in store.afk:
            d = store.afk.pop(u.id)
            store.save()
            await m.reply_text(f"👋 {mention(u)} <b>ɪs ʙᴀᴄᴋ ᴏɴʟɪɴᴇ!</b>\n<b>ᴡᴀs ᴀғᴋ ғᴏʀ :</b> {_ago(d['ts'])}")
        r = m.reply_to_message
        if r and r.from_user and r.from_user.id in store.afk and r.from_user.id != u.id:
            d = store.afk[r.from_user.id]
            await m.reply_text(
                f"💤 {mention(r.from_user)} <b>ɪs ᴀғᴋ</b> ({_ago(d['ts'])} ᴀɢᴏ)"
                + (f"\n<b>ʀᴇᴀsᴏɴ :</b> {esc(d['reason'])}" if d.get("reason") else "")
            )
    except Exception:
        pass


# ---- SUDO MANAGEMENT ----
@bot.on_message(filters.command(["addsudo", "delsudo"]) & filters.user(OWNER_ID))
async def sudo_cmd(_, m: Message):
    user = await get_target_user(m)
    if not user:
        return await m.reply_text("<b>ᴜsᴀɢᴇ :</b> /addsudo [username/id] ᴏʀ ʀᴇᴘʟʏ ᴛᴏ ᴀ ᴜsᴇʀ")
    add = m.command[0].lower() == "addsudo"
    if add:
        if user.id in SUDO:
            return await m.reply_text(f"» {mention(user)} ɪs ᴀʟʀᴇᴀᴅʏ ɪɴ sᴜᴅᴏ ᴜsᴇʀs ʟɪsᴛ.")
        SUDO.add(user.id)
        store.sudo_users.add(user.id)
        store.save()
        return await m.reply_text(f"✅ ᴀᴅᴅᴇᴅ {mention(user)} ᴛᴏ sᴜᴅᴏ ᴜsᴇʀs ʟɪsᴛ.")
    if user.id not in store.sudo_users:
        return await m.reply_text(f"» {mention(user)} ɪs ɴᴏᴛ ɪɴ sᴜᴅᴏ ᴜsᴇʀs ʟɪsᴛ.")
    SUDO.discard(user.id)
    store.sudo_users.discard(user.id)
    store.save()
    await m.reply_text(f"✖️ ʀᴇᴍᴏᴠᴇᴅ {mention(user)} ғʀᴏᴍ sᴜᴅᴏ ᴜsᴇʀs ʟɪsᴛ.")


@bot.on_message(filters.command("sudolist") & SUDO_F)
async def sudolist_cmd(_, m: Message):
    text = f"<u><b>🥀 ᴏᴡɴᴇʀ :</b></u>\n• <a href=\"tg://user?id={OWNER_ID}\">{OWNER_ID}</a>\n"
    others = [u for u in SUDO if u != OWNER_ID]
    if others:
        text += "\n<u><b>✨ sᴜᴅᴏ ᴜsᴇʀs :</b></u>\n" + "\n".join(
            f'• <a href="tg://user?id={u}">{u}</a>' for u in others)
    else:
        text += "\n» ɴᴏ sᴜᴅᴏ ᴜsᴇʀs ғᴏᴜɴᴅ."
    await m.reply_text(qt(text))


@bot.on_message(filters.command(["activevc", "ac"]) & SUDO_F)
async def activevc_cmd(_, m: Message):
    if not queues:
        return await m.reply_text("⚠️ ɴᴏ ᴀᴄᴛɪᴠᴇ ᴠᴏɪᴄᴇ ᴄʜᴀᴛs.")
    lines = [f"{mono(i)}. <code>{cid}</code> — {esc(q[0]['title'][:40])}" for i, (cid, q) in enumerate(queues.items(), 1) if q]
    await m.reply_text(qt(f"🎧 <b>ᴀᴄᴛɪᴠᴇ ᴠᴏɪᴄᴇ ᴄʜᴀᴛs :</b> {mono(len(lines))}\n\n" + "\n".join(lines)))


# ───────────────────────── RENDER WEB SERVER ─────────────────────────
async def health_server():
    """Render Web Service ko PORT pe HTTP response chahiye, warna deploy fail hota hai."""
    port = int(os.getenv("PORT", "10000"))

    async def handle(reader, writer):
        try:
            await reader.read(1024)
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"
                b"Content-Length: 2\r\nConnection: close\r\n\r\nOK"
            )
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()

    await asyncio.start_server(handle, "0.0.0.0", port)
    log.info("🌐 Health server port %s pe chal raha hai", port)


async def keep_alive():
    """Render free plan 15 min idle pe so jata hai, isliye khud ko ping karta rehta hai."""
    url = os.getenv("RENDER_EXTERNAL_URL", "").strip()
    if not url:
        return
    while True:
        await asyncio.sleep(600)  # har 10 min
        try:
            await run(lambda: urllib.request.urlopen(url, timeout=15).read())
        except Exception as e:
            log.warning("keep-alive fail: %s", e)


# ───────────────────────── MAIN ─────────────────────────
async def main():
    global BOT_NAME, BOT_USER, MAIN_LOOP
    await health_server()                  # Render port bind (bot.start se pehle)
    asyncio.create_task(keep_alive())      # self-ping
    await bot.start()
    MAIN_LOOP = asyncio.get_running_loop()
    me = await bot.get_me()
    BOT_NAME, BOT_USER = me.first_name, me.username
    psutil.cpu_percent()  # prime
    log.info("🤖 Bot started: @%s", BOT_USER)
    asyncio.create_task(startup_log())

    session = load_session()
    if session:
        try:
            await start_assistant(session)
        except Exception as e:
            log.error("Saved session fail: %s", e)
    else:
        log.info("Assistant nahi hai — owner /add_assistant kare.")

    await idle()
    await bot.stop()


if __name__ == "__main__":
    asyncio.get_event_loop().run_until_complete(main())
