import asyncio
import itertools
import json
import logging
import os
import random
import re
import subprocess
import sys
import shutil
import traceback
import ast
import operator
import string
import threading
import time
import urllib.error
import zlib
import urllib.request
from urllib.parse import quote, urlparse
from collections import defaultdict
from html import escape as esc, unescape as html_unescape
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


class LoggedError(Exception):
    """Plain log line (exception object nahi tha) ko Alisa-style report me dikhane ke liye."""


class TgErrHandler(logging.Handler):
    """ERROR level logs ko log group me bhejta hai (traceback ke saath)."""

    def emit(self, record):
        try:
            if record.levelno < logging.ERROR or MAIN_LOOP is None:
                return
            if getattr(record, "skip_tg", False):  # report_error() khud bhej chuka hai
                return
            if record.name.startswith("pyrogram") and record.name != "pyrogram.dispatcher":
                return
            now = time.time()
            if now - _last_err[0] < 3:
                return
            _last_err[0] = now
            if record.exc_info and record.exc_info[1]:
                err = record.exc_info[1]
                tb = "".join(traceback.format_exception(*record.exc_info))
            else:
                err = LoggedError(record.getMessage())
                tb = self.format(record)
            asyncio.run_coroutine_threadsafe(
                send_error_log(err, tb, "Internal Error", {"Logger": record.name}), MAIN_LOOP)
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
    SETS = ("bl_chats", "bl_users", "gbanned", "chats", "users", "sudo_users", "autoplay")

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



class UserError(Exception):
    """Message seedha user ko dikhane layak error."""


UA_WEB = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/120.0 Safari/537.36")
PL_RE = re.compile(r"(?:music\.)?youtube\.com/playlist\?(?:[^ ]*&)?list=[A-Za-z0-9_-]+")
TG_MAX_MB = 200


def _page_title(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA_WEB, "Accept-Language": "en-US,en;q=0.9"})
    with urllib.request.urlopen(req, timeout=15) as r:
        body = r.read(400_000).decode("utf-8", "ignore")
    mt = re.search(r"<title[^>]*>(.*?)</title>", body, re.S | re.I)
    if not mt:
        raise RuntimeError("page has no title")
    return re.sub(r"\s+", " ", html_unescape(mt.group(1))).replace("\u200e", "").strip()


def _link_to_query(url: str) -> str:
    """Spotify / Apple Music / Resso / SoundCloud link -> YouTube search query (gaane ka naam + artist)."""
    host = urlparse(url).netloc.lower()
    if "spotify.com" in host:
        if "/track/" not in url:
            raise UserError("❌ ᴏɴʟʏ sᴘᴏᴛɪғʏ <b>ᴛʀᴀᴄᴋ</b> ʟɪɴᴋs ᴀʀᴇ sᴜᴘᴘᴏʀᴛᴇᴅ.")
        t = _page_title(url)
        t = re.sub(r"\s*\|\s*Spotify.*$", "", t, flags=re.I)
    elif "music.apple.com" in host:
        t = _page_title(url)
        t = re.sub(r"\s*(?:-|on)\s*Apple Music.*$", "", t, flags=re.I)
    elif "resso" in host:
        t = _page_title(url)
        t = re.sub(r"\s*\|\s*Resso.*$", "", t, flags=re.I)
    else:  # soundcloud
        with YoutubeDL(_ydl_opts(extract_flat=True)) as ydl:
            info = ydl.extract_info(url, download=False)
        if info and "entries" in info:
            info = (info["entries"] or [None])[0]
        if not info:
            raise UserError("❌ ᴄᴏᴜʟᴅ ɴᴏᴛ ʀᴇᴀᴅ ᴛʜᴀᴛ ʟɪɴᴋ.")
        t = f"{info.get('uploader') or ''} {info.get('title') or ''}".strip()
    t = re.sub(r"\s+-\s+(?:song|single|album|ep)(?:\s+and\s+lyrics)?\s+by\s+", " ", t, flags=re.I)
    t = t.strip(" -|")
    if not t:
        raise UserError("❌ ᴄᴏᴜʟᴅ ɴᴏᴛ ʀᴇᴀᴅ ᴛʜᴀᴛ ʟɪɴᴋ.")
    return t


STREAM_HOSTS = ("spotify.com", "music.apple.com", "resso", "soundcloud.com")


def _meta_any(query: str) -> dict:
    if query.startswith("http") and not YT_ID_RE.search(query):
        host = urlparse(query).netloc.lower()
        if any(h in host for h in STREAM_HOSTS):
            query = _link_to_query(query)
    return _meta(query)


def _meta_many(query: str) -> list:
    """YouTube playlist link ho to pehle 10 tracks, warna single track."""
    if PL_RE.search(query):
        with YoutubeDL(_ydl_opts(extract_flat=True, noplaylist=False, playlistend=10)) as ydl:
            info = ydl.extract_info(query, download=False)
        out = []
        for e in (info or {}).get("entries") or []:
            vid = (e or {}).get("id")
            if not vid or len(vid) != 11:
                continue
            out.append({"vid": vid, "title": e.get("title") or vid, "duration": e.get("duration"),
                        "link": f"https://youtu.be/{vid}",
                        "thumb": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"})
        if not out:
            raise UserError("❌ ᴘʟᴀʏʟɪsᴛ ɪs ᴇᴍᴘᴛʏ ᴏʀ ᴘʀɪᴠᴀᴛᴇ.")
        return out
    return [_meta_any(query)]


def _tg_media(r):
    """Reply kiye gaye message me audio/video file ho to wo media object."""
    if not r:
        return None
    for att in ("audio", "voice", "video", "video_note"):
        if getattr(r, att, None):
            return getattr(r, att)
    d = getattr(r, "document", None)
    if d and (d.mime_type or "").startswith(("audio/", "video/")):
        return d
    return None


async def _tg_meta(r, media) -> dict:
    size = getattr(media, "file_size", 0) or 0
    if size > TG_MAX_MB * 1024 * 1024:
        raise UserError(f"❌ ғɪʟᴇ ɪs ᴛᴏᴏ ʟᴀʀɢᴇ (ᴍᴀx {TG_MAX_MB} ᴍʙ).")
    folder = os.path.join(DATA_DIR, "dl", f"tg{next(TID)}")
    os.makedirs(folder, exist_ok=True)
    path = await r.download(file_name=folder + os.sep)
    if not path or not os.path.exists(path):
        raise UserError("❌ ғɪʟᴇ ᴅᴏᴡɴʟᴏᴀᴅ ғᴀɪʟᴇᴅ.")
    title = getattr(media, "title", None) or getattr(media, "file_name", None) or "Telegram File"
    if getattr(media, "performer", None) and getattr(media, "title", None):
        title = f"{media.performer} - {media.title}"
    mime = getattr(media, "mime_type", "") or ""
    is_video = bool(getattr(r, "video", None) or getattr(r, "video_note", None) or mime.startswith("video/"))
    try:
        link = r.link
    except Exception:
        link = None
    return {"vid": None, "title": title, "duration": getattr(media, "duration", None) or None,
            "link": link or f"https://t.me/{BOT_USER}", "thumb": None,
            "stream": path, "file": path, "_is_video": is_video}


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
    if LOG_GROUP_ID:
        try:
            await assistant.send_message(LOG_GROUP_ID, "Assistant Started")
        except Exception as e:
            log.warning("assistant log fail (assistant ko log group me add karo): %s", e)


async def assistant_in_chat(target: int) -> bool:
    try:
        await assistant.get_chat_member(target, "me")
        return True
    except Exception:
        return False


async def join_assistant(target: int) -> bool:
    try:
        link = (await bot.create_chat_invite_link(target, name="Assistant")).invite_link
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

/maintenance [ᴇɴᴀʙʟᴇ/ᴅɪsᴀʙʟᴇ] : ᴇɴᴀʙʟᴇ ᴏʀ ᴅɪsᴀʙʟᴇ ᴛʜᴇ ᴍᴀɪɴᴛᴇɴᴀɴᴄᴇ ᴍᴏᴅᴇ ᴏғ ʏᴏᴜʀ ʙᴏᴛ.\n\n/restart : ʀᴇsᴛᴀʀᴛ ᴛʜᴇ ʙᴏᴛ.\n/update : ɢɪᴛ ᴘᴜʟʟ ʟᴀᴛᴇsᴛ ᴄʜᴀɴɢᴇs.""",
"ping": """<b>ᴘɪɴɢ &amp; sᴛᴀᴛs :</b>

/start : sᴛᴀʀᴛs ᴛʜᴇ ᴍᴜsɪᴄ ʙᴏᴛ.
/help : ɢᴇᴛ ʜᴇʟᴩ ᴍᴇɴᴜ ᴡɪᴛʜ ᴇxᴩʟᴀɴᴀᴛɪᴏɴ ᴏғ ᴄᴏᴍᴍᴀɴᴅs.

/ping : sʜᴏᴡs ᴛʜᴇ ᴩɪɴɢ ᴀɴᴅ sʏsᴛᴇᴍ sᴛᴀᴛs ᴏғ ᴛʜᴇ ʙᴏᴛ.

/stats : sʜᴏᴡs ᴛʜᴇ ᴏᴠᴇʀᴀʟʟ sᴛᴀᴛs ᴏғ ᴛʜᴇ ʙᴏᴛ.""",
"play": """<b>ᴩʟᴀʏ ᴄᴏᴍᴍᴀɴᴅs :</b>

v : sᴛᴀɴᴅs ғᴏʀ ᴠɪᴅᴇᴏ ᴩʟᴀʏ.
force : sᴛᴀɴᴅs ғᴏʀ ғᴏʀᴄᴇ ᴩʟᴀʏ.

/play ᴏʀ /vplay : sᴛᴀʀᴛs sᴛʀᴇᴀᴍɪɴɢ ᴛʜᴇ ʀᴇǫᴜᴇsᴛᴇᴅ ᴛʀᴀᴄᴋ ᴏɴ ᴠɪᴅᴇᴏᴄʜᴀᴛ.

/playforce ᴏʀ /vplayforce : sᴛᴏᴩs ᴛʜᴇ ᴏɴɢᴏɪɴɢ sᴛʀᴇᴀᴍ ᴀɴᴅ sᴛᴀʀᴛs sᴛʀᴇᴀᴍɪɴɢ ᴛʜᴇ ʀᴇǫᴜᴇsᴛᴇᴅ ᴛʀᴀᴄᴋ.

/autoplay [enable/disable] : ǫᴜᴇᴜᴇ ᴇɴᴅ ʜᴏɴᴇ ᴘᴀʀ ʀᴇʟᴀᴛᴇᴅ sᴏɴɢs ᴀᴜᴛᴏ ᴘʟᴀʏ.

ʀᴇᴘʟʏ ᴛᴏ ᴀ ᴛᴇʟᴇɢʀᴀᴍ ᴀᴜᴅɪᴏ/ᴠɪᴅᴇᴏ ғɪʟᴇ ᴡɪᴛʜ /play ᴛᴏ ᴘʟᴀʏ ɪᴛ. sᴘᴏᴛɪғʏ / ᴀᴘᴘʟᴇ ᴍᴜsɪᴄ / ʀᴇssᴏ / sᴏᴜɴᴅᴄʟᴏᴜᴅ ᴛʀᴀᴄᴋ ʟɪɴᴋs ᴀɴᴅ ʏᴏᴜᴛᴜʙᴇ ᴘʟᴀʏʟɪsᴛ ʟɪɴᴋs ᴀʟsᴏ ᴡᴏʀᴋ.""",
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

๏ /admintag ᴏʀ /atag ➛ ᴛᴀɢ ᴀʟʟ ᴀᴅᴍɪɴs""",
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
/broadcast : ʙʀᴏᴀᴅᴄᴀsᴛ ᴍᴇssᴀɢᴇ.\n/delallsudo : ʀᴇᴍᴏᴠᴇ ᴀʟʟ sᴜᴅᴏ ᴜsᴇʀs [ᴏᴡɴᴇʀ ᴏɴʟʏ].\n/restart : ʀᴇsᴛᴀʀᴛ ʙᴏᴛ.""",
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


# ── Alisa ke extra help pages ──
HELP['games'] = '<b><u>ᴄʜᴀᴛғɪɢʜᴛ ɢᴀᴍᴇs :</u></b>\n\nFun word / emoji / flag guessing mini-games with a global leaderboard.\n\n• /wordgame or /cfword : sᴛᴀʀᴛs ᴀ ᴡᴏʀᴅ ɢᴜᴇssɪɴɢ ɢᴀᴍᴇ.\n• /emojigame or /cfemoji : sᴛᴀʀᴛs ᴀɴ ᴇᴍᴏᴊɪ ɢᴜᴇssɪɴɢ ɢᴀᴍᴇ.\n• /flaggame or /cfflag : sᴛᴀʀᴛs ᴀ ғʟᴀɢ ɢᴜᴇssɪɴɢ ɢᴀᴍᴇ.\n• /wordleaderboard or /gametop or /cflb : sʜᴏᴡs ᴛʜᴇ ɢʟᴏʙᴀʟ ʟᴇᴀᴅᴇʀʙᴏᴀʀᴅ.\n\nGames also start automatically after 5 minutes of chat inactivity to keep the group active.'
HELP['github'] = '<b><u>ɢɪᴛʜᴜʙ ᴍᴀɴᴀɢᴇᴍᴇɴᴛ :</u></b>\n\nConvert repos to ZIP, push ZIPs to your repo, and manage your GitHub account — all from Telegram.\n\n• /setghtoken [token] : sᴀᴠᴇs ʏᴏᴜʀ ɢɪᴛʜᴜʙ ᴛᴏᴋᴇɴ (ᴅᴍ ᴏɴʟʏ).\n• /mytoken : ᴄʜᴇᴄᴋs ɪғ ᴀ ᴛᴏᴋᴇɴ ɪs sᴀᴠᴇᴅ.\n• /removetoken : ʀᴇᴍᴏᴠᴇs ʏᴏᴜʀ sᴀᴠᴇᴅ ᴛᴏᴋᴇɴ.\n• /repo2zip [owner/repo] [branch] : ᴅᴏᴡɴʟᴏᴀᴅs ᴀɴʏ ᴘᴜʙʟɪᴄ ʀᴇᴘᴏ ᴀs ᴀ ᴢɪᴘ.\n• /pushzip [owner/repo] [branch] : (ʀᴇᴘʟʏ ᴛᴏ ᴀ ᴢɪᴘ) ᴘᴜsʜᴇs ɪᴛs ᴄᴏɴᴛᴇɴᴛs ᴛᴏ ʏᴏᴜʀ ʀᴇᴘᴏ.\n• /myrepos : ʟɪsᴛs ʏᴏᴜʀ ʀᴇᴘᴏsɪᴛᴏʀɪᴇs.\n• /creategh [name] : ᴄʀᴇᴀᴛᴇs ᴀ ɴᴇᴡ ʀᴇᴘᴏsɪᴛᴏʀʏ.\n• /ghinfo [owner/repo] : sʜᴏᴡs ʀᴇᴘᴏ ɪɴғᴏ.\n• /ghfiles [owner/repo] [path] : ʟɪsᴛs ғɪʟᴇs ɪɴ ᴀ ʀᴇᴘᴏ ᴘᴀᴛʜ.\n• /delghfile [owner/repo] [path] : ᴅᴇʟᴇᴛᴇs ᴀ ғɪʟᴇ ғʀᴏᴍ ᴀ ʀᴇᴘᴏ.\n• /delgh [owner/repo] : ᴅᴇʟᴇᴛᴇs ᴀ ʀᴇᴘᴏsɪᴛᴏʀʏ.'
HELP['chatbot'] = '<b><u>ᴄʜᴀᴛʙᴏᴛ :</u></b>\n\nA MongoDB-powered auto-reply chatbot — no external AI API used.\n\n• /chatbot on/off : ᴇɴᴀʙʟᴇs ᴏʀ ᴅɪsᴀʙʟᴇs ᴀᴜᴛᴏ-ʀᴇᴘʟʏ ɪɴ ᴛʜᴇ ᴄʜᴀᴛ (ᴀᴅᴍɪɴ ᴏɴʟʏ).\n• /teach [keyword] | [reply] : ᴛᴇᴀᴄʜᴇs ᴛʜᴇ ʙᴏᴛ ᴀ ɴᴇᴡ ʀᴇᴘʟʏ (ᴀᴅᴍɪɴ ᴏɴʟʏ).\n• /unlearn [keyword] : ʀᴇᴍᴏᴠᴇs ᴀ ᴛᴀᴜɢʜᴛ ʀᴇᴘʟʏ (ᴀᴅᴍɪɴ ᴏɴʟʏ).\n• /learned : ʟɪsᴛs ᴇᴠᴇʀʏᴛʜɪɴɢ ʟᴇᴀʀɴᴇᴅ ɪɴ ᴛʜᴇ ᴄʜᴀᴛ.'
HELP['ggames'] = "🎮 <b><u>ɢʀᴏᴜᴘ ɢᴀᴍᴇs :</u></b>\n\nᴜsᴇ ᴛʜᴇsᴇ ᴄᴏᴍᴍᴀɴᴅs ᴛᴏ ᴘʟᴀʏ ɪɴᴛᴇʀᴀᴄᴛɪᴠᴇ ɢᴀᴍᴇs ɪɴ ʏᴏᴜʀ ɢʀᴏᴜᴘ!\n\n🎲 <b>ᴅɪᴄᴇ ʙᴀᴛᴛʟᴇ</b>\n• /dicebattle — sᴛᴀʀᴛ ᴀ ɢʀᴏᴜᴘ ᴅɪᴄᴇ ʀᴏʟʟɪɴɢ ʙᴀᴛᴛʟᴇ. ᴇᴠᴇʀʏᴏɴᴇ ᴊᴏɪɴs, ʜɪɢʜᴇsᴛ ʀᴏʟʟ ᴡɪɴs!\n\n💣 <b>ɴᴜᴍʙᴇʀ ʙᴏᴍʙ</b>\n• /numberbomb — ᴘɪᴄᴋ ᴀ ɴᴜᴍʙᴇʀ 1–20. ᴏɴᴇ ɪs ᴛʜᴇ ʙᴏᴍʙ. ᴅᴏɴ'ᴛ ᴇxᴘʟᴏᴅᴇ!\n\n🎡 <b>ʀᴜssɪᴀɴ ʀᴏᴜʟᴇᴛᴛᴇ</b>\n• /roulette — sᴛᴀʀᴛ ᴀ ɢʀᴏᴜᴘ ʀᴏᴜʟᴇᴛᴛᴇ. ᴇᴀᴄʜ ᴘʟᴀʏᴇʀ ᴘᴜʟʟs ᴛʜᴇ ᴛʀɪɢɢᴇʀ ɪɴ ᴛᴜʀɴ.\n\n🏆 <b>ᴛʀɪᴠɪᴀ ʙᴀᴛᴛʟᴇ ʀᴏʏᴀʟᴇ</b>\n• /triviabattle ᴏʀ /battle — sᴛᴀʀᴛ ᴀ 5-ʀᴏᴜɴᴅ ᴍᴜʟᴛɪᴘʟᴀʏᴇʀ ǫᴜɪᴢ. ᴇᴠᴇʀʏᴏɴᴇ ᴊᴏɪɴs, ᴀɴsᴡᴇʀ ғᴀsᴛ!\n• /triviatop — ᴠɪᴇᴡ ᴛʜᴇ ɢʟᴏʙᴀʟ ᴛʀɪᴠɪᴀ ʟᴇᴀᴅᴇʀʙᴏᴀʀᴅ.\n\n🃏 <b>ᴄʜᴀᴛ ᴍɪɴɪ-ɢᴀᴍᴇs</b>\n• /wordgame — ɢᴜᴇss ᴛʜᴇ ᴡᴏʀᴅ (ᴡɪᴛʜ ɪᴍᴀɢᴇ ʜɪɴᴛ).\n• /emojigame — ɢᴜᴇss ᴛʜᴇ ᴇᴍᴏᴊɪ.\n• /flaggame — ɢᴜᴇss ᴛʜᴇ ᴄᴏᴜɴᴛʀʏ ғʀᴏᴍ ɪᴛs ғʟᴀɢ.\n• /gametop — ᴠɪᴇᴡ ᴛʜᴇ ᴡᴏʀᴅɢᴀᴍᴇ ʟᴇᴀᴅᴇʀʙᴏᴀʀᴅ.\n\n<i>ᴀʟʟ ɢᴀᴍᴇs ᴀʀᴇ ɢʀᴏᴜᴘ-ᴏɴʟʏ ᴀɴᴅ ᴡᴏʀᴋ ᴡɪᴛʜ ɪɴʟɪɴᴇ ʙᴜᴛᴛᴏɴs.</i>"
HELP['qgames'] = '⚡ <b><u>ǫᴜɪᴄᴋ ɢʀᴏᴜᴘ ɢᴀᴍᴇs :</u></b>\n\nᴇᴀsʏ ᴏɴᴇ-ᴄʟɪᴄᴋ ɢᴀᴍᴇs ꜰᴏʀ ɢʀᴏᴜᴘ ᴍᴇᴍʙᴇʀs!\n\n⚡ /taprace  — ᴛᴀᴘ ᴛʜᴇ ʙᴜᴛᴛᴏɴ ꜰɪʀꜱᴛ ᴛᴏ ᴡɪɴ ᴄᴏɪɴꜱ\n🎰 /slots    — ꜱᴘɪɴ ᴛʜᴇ ꜱʟᴏᴛ ᴍᴀᴄʜɪɴᴇ ꜰᴏʀ ᴊᴀᴄᴋᴩᴏᴛ\n🔥 /hotvote  — ɢʀᴏᴜᴩ ᴠᴏᴛᴇꜱ ʜᴏᴛ 🔥 ᴏʀ ɴᴏᴛ ❄️ ᴏɴ ᴀ ᴛᴏᴩɪᴄ\n\n💰 <b>ᴄᴏɪɴ ʀᴇᴡᴀʀᴅꜱ :</b>\n  ⚡ Tap Race  — ꜰɪʀꜱᴛ ᴛᴀᴩ ᴡɪɴꜱ <b>20 ᴄᴏɪɴꜱ</b>\n  🎰 Jackpot   — 3 ᴍᴀᴛᴄʜ = <b>50 ᴄᴏɪɴꜱ</b>  |  2 ᴍᴀᴛᴄʜ = <b>15 ᴄᴏɪɴꜱ</b>\n  🔥 Hot Vote  — ᴍᴀᴊᴏʀɪᴛʏ ꜱɪᴅᴇ ᴇᴀʀɴꜱ <b>10 ᴄᴏɪɴꜱ</b>\n\n<i>ᴀʟʟ ɢᴀᴍᴇꜱ ᴀʀᴇ ɢʀᴏᴜᴩ-ᴏɴʟʏ. ᴏɴᴇ ɢᴀᴍᴇ ᴩᴇʀ ᴄʜᴀᴛ ᴀᴛ ᴀ ᴛɪᴍᴇ.</i>'

HELP_BTNS.append(("ɢʀᴏᴜᴘ ɢᴀᴍᴇs", "ggames"))
if MONGO_URI:  # ye features Mongo database maangte hain
    HELP_BTNS += [("ɢᴀᴍᴇs", "games"), ("ǫᴜɪᴄᴋ ɢᴀᴍᴇs", "qgames"),
                  ("ɢɪᴛʜᴜʙ", "github"), ("ᴄʜᴀᴛʙᴏᴛ", "chatbot")]



# ───────────────────────── LOGGER / ERROR REPORTING ─────────────────────────
ERR_TXT = "» sᴏᴍᴇᴛʜɪɴɢ ᴡᴇɴᴛ ᴡʀᴏɴɢ ᴡʜɪʟᴇ ᴘʀᴏᴄᴇssɪɴɢ ʏᴏᴜʀ ǫᴜᴇʀʏ.\n\nᴇxᴄᴇᴘᴛɪᴏɴ : <code>{}</code>"


def log_target() -> int:
    return LOG_GROUP_ID or (OWNER_ID if store.logger else 0)


IGNORED_ERRORS = ("no active", "nᴏ ᴀᴄᴛɪᴠᴇ ᴠɪᴅᴇᴏᴄʜᴀᴛ", "please start videochat", "groupcall")


def is_ignored_error(err: BaseException) -> bool:
    s = f"{type(err).__name__} {err}".lower()
    return any(k in s for k in IGNORED_ERRORS)


async def send_error_log(err: BaseException, tb: str, label: str = "Error", extras: dict = None):
    """Alisa jaisa: 🚨 Error Captured / 📍 Error Type / 📌 extras / Traceback (bada ho to file)."""
    target = log_target()
    if not target or is_ignored_error(err):
        return
    head = [f"🚨 <b>{label} Captured</b>",
            f"📍 <b>Error Type:</b> <code>{esc(type(err).__name__)}</code>"]
    for k, v in (extras or {}).items():
        head.append(f"📌 <b>{esc(str(k))}:</b> <code>{esc(str(v))}</code>")
    head = "\n".join(head)
    text = f"{head}\n\n<b>Traceback:</b>\n<pre>{esc(tb)}</pre>"
    try:
        if len(text) <= 4000:
            await bapi("sendMessage", chat_id=target, text=text, parse_mode="HTML")
        else:
            path = os.path.join(DATA_DIR, f"error_{int(time.time())}.txt")
            with open(path, "w", encoding="utf-8") as f:
                f.write(tb)
            try:
                await bot.send_document(target, path, caption=head[:1000])
            finally:
                os.remove(path)
    except Exception:
        pass


async def report_error(chat_id: int, e: Exception, where: str = "", m: Message = None):
    """User ko exception ka naam, log group ko poora traceback (Alisa format)."""
    log.error("%s error: %s: %s", where, type(e).__name__, e, exc_info=e, extra={"skip_tg": True})
    extras = {"Where": where, "Chat ID": chat_id}
    if m is not None:
        if m.from_user:
            extras["User"] = f"{m.from_user.first_name} ({m.from_user.id})"
        extras["Command"] = (m.text or m.caption or "")[:200]
    tb = "".join(traceback.format_exception(type(e), e, e.__traceback__))
    asyncio.create_task(send_error_log(e, tb, "Error", extras))
    try:
        await bot.send_message(chat_id, ERR_TXT.format(esc(type(e).__name__)))
    except Exception:
        pass


_chat_links: Dict[int, str] = {}


async def get_chat_link(chat) -> Optional[str]:
    """Public group = t.me link. Private = ek baar extra invite link (purana link revoke nahi hota)."""
    if chat.username:
        return f"https://t.me/{chat.username}"
    if chat.id in _chat_links:
        return _chat_links[chat.id]
    try:
        lk = (await bot.create_chat_invite_link(chat.id, name="Music Bot Log")).invite_link
        _chat_links[chat.id] = lk
        return lk
    except Exception:
        return None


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
    link = await get_chat_link(m.chat)
    markup = IKM([[IKB("🔗 ɢʀᴏᴜᴘ ʟɪɴᴋ", url=link)]]) if link else None
    try:
        await bot.send_message(target, text, disable_web_page_preview=True, reply_markup=markup)
    except Exception:
        pass


async def startup_log():
    if not LOG_GROUP_ID:
        return
    try:
        me = await bot.get_me()
        name = f"{me.first_name} {me.last_name or ''}".strip()
        await bot.send_message(
            LOG_GROUP_ID,
            f"<u><b>» {mention(me)} ʙᴏᴛ sᴛᴀʀᴛᴇᴅ :</b></u>\n\n"
            f"ɪᴅ : <code>{me.id}</code>\n"
            f"ɴᴀᴍᴇ : {esc(name)}\n"
            f"ᴜsᴇʀɴᴀᴍᴇ : @{me.username}\n\n"
            f"ᴍᴏɴɢᴏᴅʙ : {'ᴄᴏɴɴᴇᴄᴛᴇᴅ' if _mongo() is not None else 'ɴᴏᴛ sᴇᴛ (ᴜsɪɴɢ ᴊsᴏɴ ғɪʟᴇ)'}",
        )
    except Exception as e:
        log.warning("startup log fail (bot ko LOG_GROUP_ID me admin banao): %s", e)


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
    if m.chat.type == ChatType.PRIVATE and m.from_user and store.logger:
        tgt = log_target()
        if tgt and m.chat.id != tgt:
            u = m.from_user
            try:
                await bot.send_message(
                    tgt,
                    f"❖ {mention(u)} ᴊᴜsᴛ sᴛᴀʀᴛᴇᴅ ᴛʜᴇ ʙᴏᴛ.\n\n"
                    f"<b>๏ ᴜsᴇʀ ɪᴅ :</b> <code>{u.id}</code>\n"
                    f"<b>๏ ᴜsᴇʀɴᴀᴍᴇ :</b> {('@' + u.username) if u.username else 'No Username'}",
                )
            except Exception:
                pass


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
def _cleanup(t: dict):
    p = t.get("file") if t else None
    if p and os.path.exists(p):
        try:
            os.remove(p)
        except Exception:
            pass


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
        qt(
            f'▣ <b><u>ᴛɪᴛʟє</u>:</b> <a href="{t["link"]}">{esc(t["title"])}</a>\n'
            f"▣ <b><u>ᴅᴜʀᴧᴛɪσɳ</u>:</b> {dur}\n"
            f"▣ <b><u>ʀєǫᴜєsᴛєᴅ</u>:</b> {t['by']}"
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
        if not t.get("thumb"):  # Telegram file: thumbnail nahi hota
            raise RuntimeError("no thumb")
        await bapi("sendPhoto", photo=t["thumb"], caption=card_text(t), **base)
    except Exception as e:
        if t.get("thumb"):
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
    for old in queues.pop(target, None) or []:
        _cleanup(old)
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
        track["failed"] = True  # autoplay isi track pe loop na kare
        return await advance(target)
    remember_played(target, track.get("vid"))
    await send_card(target, track)
    await log_event(f"Playing '{track['title']}' in {target}")


async def advance(target: int, from_end: bool = False):
    qu = queues.get(target)
    if not qu:
        return await stop_call(target)
    if from_end and loops.get(target, 0) > 0:
        loops[target] -= 1
        return await begin(target, qu[0])
    done = qu.pop(0)
    _cleanup(done)
    if not qu:
        nxt = None
        if autoplay_on(target) and not done.get("failed"):
            nxt = await autoplay_pick(target, done)
            if queues.get(target) is not qu or qu:  # beech me stop/naya /play aa gaya
                return
        if not nxt:
            return await stop_call(target)
        qu.append(nxt)
        asyncio.create_task(autoplay_log(target, nxt))
        return await begin(target, nxt)
    await begin(target, qu[0])


# ───────────────────────── AUTOPLAY ─────────────────────────
AP_HIST = 50
played_vids: Dict[int, List[str]] = {}


def remember_played(target: int, vid: Optional[str]):
    if not vid:
        return
    h = played_vids.setdefault(target, [])
    if vid in h:
        h.remove(vid)
    h.append(vid)
    del h[:-AP_HIST]


def autoplay_on(target: int) -> bool:
    return target in store.autoplay or notify.get(target, target) in store.autoplay


def _mix_entries(vid: str) -> list:
    """YouTube ka apna 'Mix' (RD + videoID) = related songs."""
    url = f"https://www.youtube.com/watch?v={vid}&list=RD{vid}"
    with YoutubeDL(_ydl_opts(extract_flat=True, noplaylist=False, playlistend=20)) as ydl:
        info = ydl.extract_info(url, download=False)
    return (info or {}).get("entries") or []


def _title_entries(title: str) -> list:
    with YoutubeDL(_ydl_opts(extract_flat=True)) as ydl:
        return (ydl.extract_info(f"ytsearch15:{title}", download=False) or {}).get("entries") or []


async def autoplay_pick(target: int, seed: dict) -> Optional[dict]:
    if seed.get("file") or seed.get("live"):
        return None
    hist = played_vids.setdefault(target, [])

    def usable(entries) -> list:
        out = []
        for e in entries or []:
            vid = (e or {}).get("id")
            if not vid or len(vid) != 11 or vid in hist or vid == seed.get("vid") or not e.get("title"):
                continue
            if e.get("live_status") in ("is_live", "is_upcoming"):
                continue
            d = e.get("duration")
            if d and (d > 900 or d < 45):
                continue
            out.append(e)
        return out

    entries = []
    if seed.get("vid"):
        try:
            entries = await run(_mix_entries, seed["vid"])
        except Exception as e:
            log.warning("autoplay mix fail: %s", e)
    pool = usable(entries)
    if not pool and entries:  # mix ka sab kuch play ho chuka -> history reset
        hist.clear()
        pool = usable(entries)
    if not pool:
        try:
            pool = usable(await run(_title_entries, seed.get("title") or ""))
        except Exception as e:
            log.warning("autoplay search fail: %s", e)
    if not pool:
        return None
    e = random.choice(pool)
    vid = e["id"]
    return {"vid": vid, "title": e["title"], "duration": e.get("duration"),
            "link": f"https://youtu.be/{vid}", "thumb": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
            "video": bool(seed.get("video")), "live": False, "tid": next(TID),
            "by": "ᴀᴜᴛᴏᴘʟᴀʏ", "by_id": 0, "auto": True}


async def autoplay_log(target: int, track: dict):
    if not store.logger:
        return
    dest = LOG_GROUP_ID or OWNER_ID
    chat_id = notify.get(target, target)
    try:
        chat = await bot.get_chat(chat_id)
    except Exception:
        chat = None
    owner_id, owner_name, owner_un = "Unknown", "Unknown / Hidden", "No Username"
    try:
        async for mem in bot.get_chat_members(chat_id, filter=ChatMembersFilter.ADMINISTRATORS):
            if mem.status == ChatMemberStatus.OWNER and mem.user:
                owner_id = mem.user.id
                owner_name = mention(mem.user)
                owner_un = f"@{mem.user.username}" if mem.user.username else "No Username"
                break
    except Exception:
        pass
    text = (
        f"<blockquote><b>❖ {esc(BOT_NAME)} ᴀᴜᴛᴏᴘʟᴀʏ ʟᴏɢ</b>\n\n"
        f"<b>● ᴄʜᴀᴛ ɪᴅ ➠</b> <code>{chat_id}</code>\n"
        f"<b>● ᴄʜᴀᴛ ɴᴀᴍᴇ ➠</b> {esc((chat.title if chat else None) or 'Unknown Chat')}\n"
        f"<b>● ᴄʜᴀᴛ ᴜsᴇʀɴᴀᴍᴇ ➠</b> {('@' + chat.username) if chat and chat.username else 'ᴘʀɪᴠᴀᴛᴇ ɢʀᴏᴜᴘ 🔒'}\n\n"
        f"<b>● ᴏᴡɴᴇʀ ɪᴅ ➠</b> <code>{owner_id}</code>\n"
        f"<b>● ᴏᴡɴᴇʀ ɴᴀᴍᴇ ➠</b> {owner_name}\n"
        f"<b>● ᴏᴡɴᴇʀ ᴜsᴇʀɴᴀᴍᴇ ➠</b> {esc(owner_un)}\n\n"
        f"<b>● ǫᴜᴇʀʏ ➠</b> {esc(track['title'][:200])}\n"
        f"<b>● sᴛʀᴇᴀᴍᴛʏᴘᴇ ➠</b> ᴀᴜᴛᴏᴘʟᴀʏ</blockquote>"
    )
    link = await get_chat_link(chat) if chat else None
    markup = IKM([[IKB("🔗 ɢʀᴏᴜᴘ ʟɪɴᴋ", url=link)]]) if link else None
    try:
        await bot.send_message(dest, text, disable_web_page_preview=True, reply_markup=markup)
    except Exception:
        pass


def ap_panel(chat_id: int):
    on = chat_id in store.autoplay
    status = "🟢 ᴇɴᴀʙʟᴇᴅ" if on else "🔴 ᴅɪsᴀʙʟᴇᴅ"
    text = (
        qt("<b>🎵 ᴀᴜᴛᴏ ᴘʟᴀʏ sᴇᴛᴛɪɴɢs</b>\n\n➻ ᴡʜᴇɴ ᴛʜᴇ ǫᴜᴇᴜᴇ ᴇɴᴅs, ʙᴏᴛ ᴡɪʟʟ ᴀᴜᴛᴏᴍᴀᴛɪᴄᴀʟʟʏ ᴘʟᴀʏ ʀᴇʟᴀᴛᴇᴅ sᴏɴɢs.")
        + "\n" + qt(f"<b>✦ ᴄᴜʀʀᴇɴᴛ sᴛᴀᴛᴜs</b>\n{status}")
    )
    kb = IKM([[IKB("ᴇɴᴀʙʟᴇ", callback_data=f"ap:on:{chat_id}"),
               IKB("ᴅɪsᴀʙʟᴇ", callback_data=f"ap:off:{chat_id}")],
              [IKB("◉ ᴄʟᴏsᴇ ◉", callback_data="cls:x")]])
    return text, kb


@bot.on_message(filters.command("autoplay") & filters.group)
async def autoplay_cmd(_, m: Message):
    if not await check_m(m):
        return await rsay(m, "» ʏᴏᴜ ᴅᴏɴ'ᴛ ʜᴀᴠᴇ ᴘᴇʀᴍɪssɪᴏɴs ᴛᴏ ᴍᴀɴᴀɢᴇ ᴠɪᴅᴇᴏ ᴄʜᴀᴛs.")
    arg = m.command[1].lower() if len(m.command) > 1 else ""
    if arg in ("enable", "on"):
        store.autoplay.add(m.chat.id)
        store.save()
    elif arg in ("disable", "off"):
        store.autoplay.discard(m.chat.id)
        store.save()
    text, kb = ap_panel(m.chat.id)
    await m.reply_text(text, reply_markup=kb)


@bot.on_callback_query(filters.regex(r"^ap:"))
async def autoplay_cb(_, cq):
    _, act, cid = cq.data.split(":")
    cid = int(cid)
    if cid != cq.message.chat.id:
        return await cq.answer()
    if not await is_auth(cid, cq.from_user.id):
        return await cq.answer("❌ ꜱɪʀғ ᴀᴅᴍɪɴs / ᴀᴜᴛʜ ᴜsᴇʀs.", show_alert=True)
    if act == "on":
        store.autoplay.add(cid)
    else:
        store.autoplay.discard(cid)
    store.save()
    text, kb = ap_panel(cid)
    try:
        await cq.message.edit_text(text, reply_markup=kb)
    except MessageNotModified:
        pass
    await cq.answer("Auto Play Enabled ✅" if act == "on" else "Auto Play Disabled ❌")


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
    rep_msg = m.reply_to_message
    media = _tg_media(rep_msg) if rep_msg else None
    if not query and not media and rep_msg:
        query = rep_msg.text or rep_msg.caption or ""
    if not query and not media:
        return await m.reply_text("<b>ᴜsᴀɢᴇ :</b> /play [sᴏɴɢ ɴᴀᴍᴇ/ʏᴏᴜᴛᴜʙᴇ ᴜʀʟ/sᴘᴏᴛɪғʏ-ᴀᴘᴘʟᴇ-sᴏᴜɴᴅᴄʟᴏᴜᴅ ʟɪɴᴋ/ʀᴇᴘʟʏ ᴛᴏ ᴀ ᴀᴜᴅɪᴏ/ᴠɪᴅᴇᴏ ғɪʟᴇ]")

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
    more_meta = []
    try:
        if media:
            await st.edit_text("📥 ᴅᴏᴡɴʟᴏᴀᴅɪɴɢ ғɪʟᴇ...")
            meta = await _tg_meta(rep_msg, media)
            is_v = meta.pop("_is_video")
            video = video and is_v  # audio file pe video stream nahi
        else:
            metas = await run(_meta_many, query)
            meta, more_meta = metas[0], metas[1:]
    except UserError as e:
        return await st.edit_text(str(e))
    except Exception as e:
        log.error("meta error: %s", e, exc_info=e)
        return await st.edit_text("⚠️ ғᴀɪʟᴇᴅ ᴛᴏ ᴘʀᴏᴄᴇss ǫᴜᴇʀʏ.")

    by = mention(m.from_user) if m.from_user else "ᴀᴅᴍɪɴ"
    by_id = m.from_user.id if m.from_user else 0
    track = {**meta, "video": video, "live": live, "tid": next(TID), "by": by, "by_id": by_id}
    more = [{**x, "video": video, "live": False, "tid": next(TID), "by": by, "by_id": by_id}
            for x in more_meta]
    notify[target] = m.chat.id
    asyncio.create_task(play_log(m, query or "Telegram File",
                                 "Video" if video else ("Live" if live else "Audio")))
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
            for old in qu:
                _cleanup(old)
            queues[target] = [track] + more
            await safe_delete(st)
            await begin(target, track)
            return await _pl_note(m.chat.id, len(more))
        qu.append(track)
        pos = len(qu) - 1
        qu.extend(more)
        if pos == 0:
            await safe_delete(st)
            await begin(target, track)
            return await _pl_note(m.chat.id, len(more))
    await safe_delete(st)
    await _pl_note(m.chat.id, len(more))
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


async def _pl_note(chat_id: int, n: int):
    if n:
        try:
            await bot.send_message(chat_id, f"🎶 <b>{mono(n)}</b> ᴍᴏʀᴇ ᴛʀᴀᴄᴋs ᴀᴅᴅᴇᴅ ᴛᴏ ǫᴜᴇᴜᴇ ғʀᴏᴍ ᴘʟᴀʏʟɪsᴛ.")
        except Exception:
            pass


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
        _cleanup(qu[0])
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
        await report_error(m.chat.id, e, "ctrl", m)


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
        return await rsay(m, "» ʙᴏᴛ ɪsɴ'ᴛ sᴛʀᴇᴀᴍɪɴɢ ᴏɴ ᴠɪᴅᴇᴏᴄʜᴀᴛ.")
    t = qu[0]
    spd = speeds.get(target, 1.0)
    who = mention(m.from_user) if m.from_user else "ᴀᴅᴍɪɴ"

    if cmd == "queue":
        text = f"🎶 <b>ɴᴏᴡ:</b> {esc(t['title'])}\n"
        if len(qu) > 1:
            text += "\n📜 <b>ᴜᴘ ɴᴇxᴛ:</b>\n"
            for i, x in enumerate(qu[1:16], 1):
                dur = "ʟɪᴠᴇ" if x.get("live") else fmt_duration(x.get("duration"))
                text += f"{mono(i)}. {esc(x['title'])} ({dur})\n"
            if len(qu) > 16:
                text += f"\n… +{mono(len(qu) - 16)} ᴍᴏʀᴇ"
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
        return await cq.answer("» ʙᴏᴛ ɪsɴ'ᴛ sᴛʀᴇᴀᴍɪɴɢ ᴏɴ ᴠɪᴅᴇᴏᴄʜᴀᴛ.", show_alert=True)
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
        return await cq.answer("» ʙᴏᴛ ɪsɴ'ᴛ sᴛʀᴇᴀᴍɪɴɢ ᴏɴ ᴠɪᴅᴇᴏᴄʜᴀᴛ.", show_alert=True)
    t = qu[0]
    try:
        if act == "pause":
            await calls.pause(target)
            t.update(pos=played(t, speeds.get(target, 1.0)), t0=None, paused=True)
        elif act == "resume":
            await calls.resume(target)
            t.update(t0=time.time(), paused=False)
        elif act == "replay":
            if not t.get("file"):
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


@bot.on_message(filters.command(["blacklistchat", "blchat", "whitelistchat", "unblacklistchat", "unblchat"]) & SUDO_F)
async def blchat_cmd(_, m: Message):
    if len(m.command) < 2 or not m.command[1].lstrip("-").isdigit():
        return await m.reply_text("❌ Usage: <code>/blacklistchat [chat id]</code>")
    cid = int(m.command[1])
    if m.command[0].lower() in ("blacklistchat", "blchat"):
        store.bl_chats.add(cid)
        txt = f"🚫 <code>{cid}</code> ʙʟᴀᴄᴋʟɪsᴛᴇᴅ."
    else:
        store.bl_chats.discard(cid)
        txt = f"✅ <code>{cid}</code> ᴡʜɪᴛᴇʟɪsᴛᴇᴅ."
    store.save()
    await m.reply_text(txt)


@bot.on_message(filters.command(["blacklistedchat", "blacklistedchats", "blchats"]) & SUDO_F)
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


@bot.on_message(filters.command(["blockedusers", "blocked", "blusers"]) & SUDO_F)
async def blocked_cmd(_, m: Message):
    if not store.bl_users:
        return await m.reply_text("📭 ᴛʜᴇʀᴇ ᴀʀᴇ ɴᴏ ʙʟᴏᴄᴋᴇᴅ ᴜsᴇʀs.")
    await m.reply_text(qt("\n".join(
        f'• <a href="tg://user?id={u}">{u}</a>' for u in store.bl_users)))


@bot.on_message(filters.command(["gban", "globalban", "ungban"]) & SUDO_F)
async def gban_cmd(_, m: Message):
    user = await get_target_user(m)
    if not user:
        return await m.reply_text("❌ Usage: <code>/gban [username/id]</code> ᴏʀ ʀᴇᴘʟʏ ᴛᴏ ᴀ ᴜsᴇʀ.")
    ban = m.command[0].lower() in ("gban", "globalban")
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


@bot.on_message(filters.command(["gbannedusers", "gbanlist"]) & SUDO_F)
async def gbanned_cmd(_, m: Message):
    if not store.gbanned:
        return await m.reply_text("📭 ᴛʜᴇʀᴇ ᴀʀᴇ ɴᴏ ɢʙᴀɴɴᴇᴅ ᴜsᴇʀs.")
    await m.reply_text(qt("\n".join(
        f'• <a href="tg://user?id={u}">{u}</a>' for u in store.gbanned)))


# ───────────────────────── SUDO: LOGS / LOGGER / MAINTENANCE ─────────────────────────
@bot.on_message(filters.command(["logs", "getlog", "getlogs"]) & SUDO_F)
async def logs_cmd(_, m: Message):
    if os.path.exists(LOG_FILE):
        await m.reply_document(LOG_FILE, caption="📄 ʙᴏᴛ ʟᴏɢs")
    else:
        await m.reply_text("❌ ʟᴏɢ ғɪʟᴇ ɴᴏᴛ ғᴏᴜɴᴅ.")


@bot.on_message(filters.command(["logger", "maintenance"]) & SUDO_F)
async def toggle_cmd(_, m: Message):
    name = m.command[0].lower()
    arg = m.command[1].lower() if len(m.command) == 2 else ""
    if arg not in ("enable", "disable"):
        return await m.reply_text(f"<b>ᴇxᴀᴍᴘʟᴇ :</b>\n/{name} [ᴇɴᴀʙʟᴇ | ᴅɪsᴀʙʟᴇ]")
    on = arg == "enable"
    if name == "logger":
        store.logger = on
        store.save()
        return await m.reply_text("ᴇɴᴀʙʟᴇᴅ ʟᴏɢɢɪɴɢ." if on else "ᴅɪsᴀʙʟᴇᴅ ʟᴏɢɢɪɴɢ.")
    if store.maintenance == on:
        return await m.reply_text("» ᴍᴀɪɴᴛᴇɴᴀɴᴄᴇ ᴍᴏᴅᴇ ɪs ᴀʟʀᴇᴀᴅʏ ᴇɴᴀʙʟᴇᴅ." if on
                                  else "» ᴍᴀɪɴᴛᴇɴᴀɴᴄᴇ ᴍᴏᴅᴇ ɪs ᴀʟʀᴇᴀᴅʏ ᴅɪsᴀʙʟᴇᴅ.")
    store.maintenance = on
    store.save()
    await m.reply_text(f"» {esc(BOT_NAME)} ᴍᴀɪɴᴛᴇɴᴀɴᴄᴇ ᴍᴏᴅᴇ " + ("ᴇɴᴀʙʟᴇᴅ." if on else "ᴅɪsᴀʙʟᴇᴅ."))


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

# ── message pools: Alisa ke gmtag / hitag / shayari / tagall modules se ──
TAG_GN = [  # /gntag  (good night)
    "➠ ɢᴏᴏᴅ ɴɪɢʜᴛ 🌚",
    "➠ ᴄʜᴜᴘ ᴄʜᴀᴘ sᴏ ᴊᴀ 🙊",
    "➠ ᴘʜᴏɴᴇ ʀᴀᴋʜ ᴋᴀʀ sᴏ ᴊᴀ, ɴᴀʜɪ ᴛᴏ ʙʜᴏᴏᴛ ᴀᴀ ᴊᴀʏᴇɢᴀ..👻",
    "➠ ᴀᴡᴇᴇ ʙᴀʙᴜ sᴏɴᴀ ᴅɪɴ ᴍᴇɪɴ ᴋᴀʀ ʟᴇɴᴀ ᴀʙʜɪ sᴏ ᴊᴀᴏ..?? 🥲",
    "➠ ᴍᴜᴍᴍʏ ᴅᴇᴋʜᴏ ʏᴇ ᴀᴘɴᴇ ɢғ sᴇ ʙᴀᴀᴛ ᴋʀ ʀʜᴀ ʜ ʀᴀᴊᴀɪ ᴍᴇ ɢʜᴜs ᴋᴀʀ, sᴏ ɴᴀʜɪ ʀᴀʜᴀ 😜",
    "➠ ᴘᴀᴘᴀ ʏᴇ ᴅᴇᴋʜᴏ ᴀᴘɴᴇ ʙᴇᴛᴇ ᴋᴏ ʀᴀᴀᴛ ʙʜᴀʀ ᴘʜᴏɴᴇ ᴄʜᴀʟᴀ ʀʜᴀ ʜᴀɪ 🤭",
    "➠ ᴊᴀɴᴜ ᴀᴀᴊ ʀᴀᴀᴛ ᴋᴀ sᴄᴇɴᴇ ʙɴᴀ ʟᴇ..?? 🌠",
    "➠ ɢɴ sᴅ ᴛᴄ.. 🙂",
    "➠ ɢᴏᴏᴅ ɴɪɢʜᴛ sᴡᴇᴇᴛ ᴅʀᴇᴀᴍ ᴛᴀᴋᴇ ᴄᴀʀᴇ..?? ✨",
    "➠ ʀᴀᴀᴛ ʙʜᴜᴛ ʜᴏ ɢʏɪ ʜᴀɪ sᴏ ᴊᴀᴏ, ɢɴ..?? 🌌",
    "➠ ᴍᴜᴍᴍʏ ᴅᴇᴋʜᴏ 11 ʙᴀᴊɴᴇ ᴡᴀʟᴇ ʜᴀɪ ʏᴇ ᴀʙʜɪ ᴛᴀᴋ ᴘʜᴏɴᴇ ᴄʜᴀʟᴀ ʀʜᴀ ɴᴀʜɪ sᴏ ɴᴀʜɪ ʀʜᴀ 🕦",
    "➠ ᴋᴀʟ sᴜʙʜᴀ sᴄʜᴏᴏʟ ɴᴀʜɪ ᴊᴀɴᴀ ᴋʏᴀ, ᴊᴏ ᴀʙʜɪ ᴛᴀᴋ ᴊᴀɢ ʀʜᴇ ʜᴏ 🏫",
    "➠ ʙᴀʙᴜ, ɢᴏᴏᴅ ɴɪɢʜᴛ sᴅ ᴛᴄ..?? 😊",
    "➠ ᴀᴀᴊ ʙʜᴜᴛ ᴛʜᴀɴᴅ ʜᴀɪ, ᴀᴀʀᴀᴍ sᴇ ᴊᴀʟᴅɪ sᴏ ᴊᴀᴛɪ ʜᴏᴏɴ 🌼",
    "➠ ᴊᴀɴᴇᴍᴀɴ, ɢᴏᴏᴅ ɴɪɢʜᴛ 🌷",
    "➠ ᴍᴇ ᴊᴀ ʀᴀʜɪ sᴏɴᴇ, ɢɴ sᴅ ᴛᴄ 🏵️",
    "➠ ʜᴇʟʟᴏ ᴊɪ ɴᴀᴍᴀsᴛᴇ, ɢᴏᴏᴅ ɴɪɢʜᴛ 🍃",
    "➠ ʜᴇʏ, ʙᴀʙʏ ᴋᴋʀʜ..? sᴏɴᴀ ɴᴀʜɪ ʜᴀɪ ᴋʏᴀ ☃️",
    "➠ ɢᴏᴏᴅ ɴɪɢʜᴛ ᴊɪ, ʙʜᴜᴛ ʀᴀᴀᴛ ʜᴏ ɢʏɪ..? ⛄",
    "➠ ᴍᴇ ᴊᴀ ʀᴀʜɪ ʀᴏɴᴇ, ɪ ᴍᴇᴀɴ sᴏɴᴇ ɢᴏᴏᴅ ɴɪɢʜᴛ ᴊɪ 😁",
    "➠ ᴍᴀᴄʜʜᴀʟɪ ᴋᴏ ᴋᴇʜᴛᴇ ʜᴀɪ ғɪsʜ, ɢᴏᴏᴅ ɴɪɢʜᴛ ᴅᴇᴀʀ ᴍᴀᴛ ᴋʀɴᴀ ᴍɪss, ᴊᴀ ʀʜɪ sᴏɴᴇ 🌄",
    "➠ ɢᴏᴏᴅ ɴɪɢʜᴛ ʙʀɪɢʜᴛғᴜʟʟ ɴɪɢʜᴛ 🤭",
    "➠ ᴛʜᴇ ɴɪɢʜᴛ ʜᴀs ғᴀʟʟᴇɴ, ᴛʜᴇ ᴅᴀʏ ɪs ᴅᴏɴᴇ,, ᴛʜᴇ ᴍᴏᴏɴ ʜᴀs ᴛᴀᴋᴇɴ ᴛʜᴇ ᴘʟᴀᴄᴇ ᴏғ ᴛʜᴇ sᴜɴ... 😊",
    "➠ ᴍᴀʏ ᴀʟʟ ʏᴏᴜʀ ᴅʀᴇᴀᴍs ᴄᴏᴍᴇ ᴛʀᴜᴇ ❤️",
    "➠ ɢᴏᴏᴅ ɴɪɢʜᴛ sᴘʀɪɴᴋʟᴇs sᴡᴇᴇᴛ ᴅʀᴇᴀᴍ 💚",
    "➠ ɢᴏᴏᴅ ɴɪɢʜᴛ, ɴɪɴᴅ ᴀᴀ ʀʜɪ ʜᴀɪ 🥱",
    "➠ ᴅᴇᴀʀ ғʀɪᴇɴᴅ ɢᴏᴏᴅ ɴɪɢʜᴛ 💤",
    "➠ ʙᴀʙʏ ᴀᴀᴊ ʀᴀᴀᴛ ᴋᴀ sᴄᴇɴᴇ ʙɴᴀ ʟᴇ 🥰",
    "➠ ɪᴛɴɪ ʀᴀᴀᴛ ᴍᴇ ᴊᴀɢ ᴋᴀʀ ᴋʏᴀ ᴋᴀʀ ʀʜᴇ ʜᴏ sᴏɴᴀ ɴᴀʜɪ ʜᴀɪ ᴋʏᴀ 😜",
    "➠ ᴄʟᴏsᴇ ʏᴏᴜʀ ᴇʏᴇs sɴᴜɢɢʟᴇ ᴜᴘ ᴛɪɢʜᴛ,, ᴀɴᴅ ʀᴇᴍᴇᴍʙᴇʀ ᴛʜᴀᴛ ᴀɴɢᴇʟs, ᴡɪʟʟ ᴡᴀᴛᴄʜ ᴏᴠᴇʀ ʏᴏᴜ ᴛᴏɴɪɢʜᴛ... 💫",
]

TAG_GM = [  # /gmtag  (good morning)
    "➠ ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ, ᴋᴇsᴇ ʜᴏ 🐱",
    "➠ ɢᴍ, sᴜʙʜᴀ ʜᴏ ɢʏɪ ᴜᴛʜɴᴀ ɴᴀʜɪ ʜᴀɪ ᴋʏᴀ 🌤️",
    "➠ ɢᴍ ʙᴀʙʏ, ᴄʜᴀɪ ᴘɪ ʟᴏ ☕",
    "➠ ᴊᴀʟᴅɪ ᴜᴛʜᴏ, sᴄʜᴏᴏʟ ɴᴀʜɪ ᴊᴀɴᴀ ᴋʏᴀ 🏫",
    "➠ ɢᴍ, ᴄʜᴜᴘ ᴄʜᴀᴘ ʙɪsᴛᴇʀ sᴇ ᴜᴛʜᴏ ᴠʀɴᴀ ᴘᴀɴɪ ᴅᴀʟ ᴅᴜɴɢɪ 🧊",
    "➠ ʙᴀʙʏ ᴜᴛʜᴏ ᴀᴜʀ ᴊᴀʟᴅɪ ғʀᴇsʜ ʜᴏ ᴊᴀᴏ, ɴᴀsᴛᴀ ʀᴇᴀᴅʏ ʜᴀɪ 🫕",
    "➠ ᴏғғɪᴄᴇ ɴᴀʜɪ ᴊᴀɴᴀ ᴋʏᴀ ᴊɪ ᴀᴀᴊ, ᴀʙʜɪ ᴛᴀᴋ ᴜᴛʜᴇ ɴᴀʜɪ 🏣",
    "➠ ɢᴍ ᴅᴏsᴛ, ᴄᴏғғᴇᴇ/ᴛᴇᴀ ᴋʏᴀ ʟᴏɢᴇ ☕🍵",
    "➠ ʙᴀʙʏ 8 ʙᴀᴊɴᴇ ᴡᴀʟᴇ ʜᴀɪ, ᴀᴜʀ ᴛᴜᴍ ᴀʙʜɪ ᴛᴋ ᴜᴛʜᴇ ɴᴀʜɪ 🕖",
    "➠ ᴋʜᴜᴍʙʜᴋᴀʀᴀɴ ᴋɪ ᴀᴜʟᴀᴅ ᴜᴛʜ ᴊᴀᴀ... ☃️",
    "➠ ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ ʜᴀᴠᴇ ᴀ ɴɪᴄᴇ ᴅᴀʏ... 🌄",
    "➠ ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ, ʜᴀᴠᴇ ᴀ ɢᴏᴏᴅ ᴅᴀʏ... 🪴",
    "➠ ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ, ʜᴏᴡ ᴀʀᴇ ʏᴏᴜ ʙᴀʙʏ 😇",
    "➠ ᴍᴜᴍᴍʏ ᴅᴇᴋʜᴏ ʏᴇ ɴᴀʟᴀʏᴋ ᴀʙʜɪ ᴛᴀᴋ sᴏ ʀʜᴀ ʜᴀɪ... 😵‍💫",
    "➠ ʀᴀᴀᴛ ʙʜᴀʀ ʙᴀʙᴜ sᴏɴᴀ ᴋʀ ʀʜᴇ ᴛʜᴇ ᴋʏᴀ, ᴊᴏ ᴀʙʜɪ ᴛᴋ sᴏ ʀʜᴇ ʜᴏ ᴜᴛʜɴᴀ ɴᴀʜɪ ʜᴀɪ ᴋʏᴀ... 😏",
    "➠ ʙᴀʙᴜ ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ ᴜᴛʜ ᴊᴀᴏ ᴀᴜʀ ɢʀᴏᴜᴘ ᴍᴇ sᴀʙ ғʀɪᴇɴᴅs ᴋᴏ ɢᴍ ᴡɪsʜ ᴋʀᴏ... 🌟",
    "➠ ᴘᴀᴘᴀ ʏᴇ ᴀʙʜɪ ᴛᴀᴋ ᴜᴛʜ ɴᴀʜɪ, sᴄʜᴏᴏʟ ᴋᴀ ᴛɪᴍᴇ ɴɪᴋᴀʟᴛᴀ ᴊᴀ ʀʜᴀ ʜᴀɪ... 🥲",
    "➠ ᴊᴀɴᴇᴍᴀɴ ɢᴏᴏᴅ ᴍᴏʀɴɪɴɢ, ᴋʏᴀ ᴋʀ ʀʜᴇ ʜᴏ ... 😅",
    "➠ ɢᴍ ʙᴇᴀsᴛɪᴇ, ʙʀᴇᴀᴋғᴀsᴛ ʜᴜᴀ ᴋʏᴀ... 🍳",
]

TAG_HI = [  # /hitag
    "❅ बेबी कहा हो। 🤗",
    "❅ ओए सो गए क्या, ऑनलाइन आओ ।😊",
    "❅ ओए वीसी आओ बात करते हैं । 😃",
    "❅ खाना खाया कि नही। 🥲",
    "❅ घर में सब कैसे हैं। 🥺",
    "❅ पता है बहुत याद आ रही आपकी। 🤭",
    "❅ और बताओ कैसे हो।..?? 🤨",
    "❅ मेरी भी सैटिंग करवा दो प्लीज..?? 🙂",
    "❅ आपका नाम क्या है।..?? 🥲",
    "❅ नाश्ता हो गया..?? 😋",
    "❅ मुझे अपने ग्रूप में ऐड कर लो। 😍",
    "❅ आपका दोस्त आपको बुला रहा है। 😅",
    "❅ मुझसे शादी करोगे ..?? 🤔",
    "❅ सोने चले गए क्या 🙄",
    "❅ अरे यार कोई AC चला दो 😕",
    "❅ आप कहा से हो..?? 🙃",
    "❅ हेलो जी नमस्ते 😛",
    "❅ BABY क्या कर रही हो..? 🤔",
    "❅ क्या आप मुझे जानते हो .? ☺️",
    "❅ आओ baby Ludo खेलते है .🤗",
    "❅ चलती है क्या 9 से 12... 😇",
    "❅ आपके पापा क्या करते है 🤭",
    "❅ आओ baby बाजार चलते है गोलगप्पे खाने। 🥺",
    "❅ अकेली ना बाजार जाया करो, नज़र लग जायेगी। 😶",
    "❅ और बताओ BF कैसा है ..?? 🤔",
    "❅ गुड मॉर्निंग 😜",
    "❅ मेरा एक काम करोगे। 🙂",
    "❅ DJ वाले बाबू मेरा गाना चला दो। 😪",
    "❅ आप से मिलकर अच्छा लगा।☺",
    "❅ मेरे बाबू ने थाना थाया।..? 🙊",
    "❅ पढ़ाई कैसी चल रही हैं ? 😺",
    "❅ हम को प्यार हुआ। 🥲",
    "❅ Nykaa कौन है...? 😅",
    "❅ तू खींच मेरी फ़ोटो ..? 😅",
    "❅ Phone काट मम्मी आ गई क्या। 😆",
    "❅ और भाबी से कब मिल वा रहे हो । 😉",
    "❅ क्या आप मुझसे प्यार करते हो 💚",
    "❅ मैं तुम से बहुत प्यार करती हूं..? 👀",
    "❅ बेबी एक kiss दो ना..?? 🙉",
    "❅ एक जॉक सुनाऊं..? 😹",
    "❅ vc पर आओ कुछ दिखाती हूं  😻",
    "❅ क्या तुम instagram चलते हो..?? 🙃",
    "❅ whatsapp नंबर दो ना अपना..? 😕",
    "❅ आप की दोस्त से मेरी सेटिंग करा दो ..? 🙃",
    "❅ सारा काम हो गया हो तो ऑनलाइन आ जाओ।..? 🙃",
    "❅ कहा से हो आप 😊",
    "❅ जा तुझे आज़ाद कर दिया मैंने मेरे दिल से। 🥺",
    "❅ मेरा एक काम करोगे, ग्रूप मे कुछ मेंबर ऐड कर दो ..? ♥️",
    "❅ मैं तुमसे नाराज़ हूं 😠",
    "❅ आपकी फैमिली कैसी है..? ❤",
    "❅ क्या हुआ..? 🤔",
    "❅ बहुत याद आ रही है आपकी 😒",
    "❅ भूल गए मुझे 😏",
    "❅ झूठ क्यों बोला आपने मुझसे 🤐",
    "❅ इतना भाव मत खाया करो, रोटी खाया करो कम से कम मोटी तो हो जाओगी 😒",
    "❅ ये attitude किसे दिखा रहे हो 😮",
    "❅ हेमलो कहा busy ho 👀",
    "❅ आपके जैसा दोस्त पाकर मे बहुत खुश हूं। 🙈",
    "❅ आज मन बहुत उदास है ☹️",
    "❅ मुझसे भी बात कर लो ना 🥺",
    "❅ आज खाने में क्या बनाया है 👀",
    "❅ क्या चल रहा है 🙂",
    "❅ message क्यों नहीं करती हो..🥺",
    "❅ मैं मासूम हूं ना 🥺",
    "❅ कल मज़ा आया था ना 😅",
    "❅ कल कहा busy थे 😕",
    "❅ आप relationship में हो क्या..? 👀",
    "❅ कितने शांत रहते हो यार आप 😼",
    "❅ आपको गाना, गाना आता है..? 😸",
    "❅ घूमने चलोगे मेरे साथ..?? 🙈",
    "❅ हमेशा हैप्पी रहा करो यार 🤞",
    "❅ क्या हम दोस्त बन सकते है...? 🥰",
    "❅ आप का विवाह हो गया क्या.. 🥺",
    "❅ कहा busy the इतने दिनों से 🥲",
    "❅ single हो या mingle 😉",
    "❅ आओ पार्टी करते है 🥳",
    "❅ Bio में link हैं join कर लो 🧐",
    "❅ मैं तुमसे प्यार नहीं करती, 🥺",
    "❅ यहां आ जाओ ना ( @MASTIWITHFRIENDSXD ) मस्ती करेंगे 🤭",
    "❅ भूल जाओ मुझे,..? 😊",
    "❅ अपना बना ले पिया, अपना बना ले 🥺",
    "❅ मेरा ग्रुप भी join कर लो ना 🤗",
    "❅ मैने तेरा नाम Dil rakh diya 😗",
    "❅ तुमारे सारे दोस्त कहा गए 🥺",
    "❅ my cute owner @ITSZSHUKLA 🥰",
    "❅ किसकी याद मे खोए हो जान 😜",
    "❅ गुड नाईट जी बहुत रात हो गई 🥰",
]

TAG_LIFE = [  # /lifetag /vctag
    "❅ ɪғ ʏᴏᴜ ᴅᴏ ɴᴏᴛ sᴛᴇᴘ ғᴏʀᴡᴀʀᴅ ʏᴏᴜ ᴡɪʟʟ ʀᴇᴍᴀɪɴ ɪɴ ᴛʜᴇ sᴀᴍᴇ ᴘʟᴀᴄᴇ.",
    "❅ ʟɪғᴇ ɪs ʜᴀʀᴅ ʙᴜᴛ ɴᴏᴛ ɪᴍᴘᴏssɪʙʟᴇ.",
    "❅ ʟɪғᴇ’s ᴛᴏᴏ sʜᴏʀᴛ ᴛᴏ ᴀʀɢᴜᴇ ᴀɴᴅ ғɪɢʜᴛ.",
    "❅ ᴅᴏɴ’ᴛ ᴡᴀɪᴛ ғᴏʀ ᴛʜᴇ ᴘᴇʀғᴇᴄᴛ ᴍᴏᴍᴇɴᴛ ᴛᴀᴋᴇ ᴍᴏᴍᴇɴᴛ ᴀɴᴅ ᴍᴀᴋᴇ ɪᴛ ᴘᴇʀғᴇᴄᴛ.",
    "❅ sɪʟᴇɴᴄᴇ ɪs ᴛʜᴇ ʙᴇsᴛ ᴀɴsᴡᴇʀ ᴛᴏ sᴏᴍᴇᴏɴᴇ ᴡʜᴏ ᴅᴏᴇsɴ’ᴛ ᴠᴀʟᴜᴇ ʏᴏᴜʀ ᴡᴏʀᴅs.",
    "❅ ᴇᴠᴇʀʏ ɴᴇᴡ ᴅᴀʏ ɪs ᴀ ᴄʜᴀɴᴄᴇ ᴛᴏ ᴄʜᴀɴɢᴇ ʏᴏᴜʀ ʟɪғᴇ.",
    "❅ ᴛᴏ ᴄʜᴀɴɢᴇ ʏᴏᴜʀ ʟɪғᴇ, ʏᴏᴜ ɴᴇᴇᴅ ᴛᴏ ᴄʜᴀɴɢᴇ ʏᴏᴜʀ ᴘʀɪᴏʀɪᴛɪᴇs.",
    "❅ ʟɪғᴇ ɪs ᴀ ᴊᴏᴜʀɴᴇʏ, ɴᴏᴛ ᴀ ʀᴀᴄᴇ..",
    "❅ sᴍɪʟᴇ ᴀɴᴅ ᴅᴏɴ’ᴛ ᴡᴏʀʀʏ, ʟɪғᴇ ɪs ᴀᴡᴇsᴏᴍᴇ.",
    "❅ ᴅᴏ ɴᴏᴛ ᴄᴏᴍᴘᴀʀᴇ ʏᴏᴜʀsᴇʟғ ᴛᴏ ᴏᴛʜᴇʀs ɪғ ʏᴏᴜ ᴅᴏ sᴏ ʏᴏᴜ ᴀʀᴇ ɪɴsᴜʟᴛɪɴɢ ʏᴏᴜʀsᴇʟғ.",
    "❅ ɪ ᴀᴍ ɪɴ ᴛʜᴇ ᴘʀᴏᴄᴇss ᴏғ ʙᴇᴄᴏᴍɪɴɢ ᴛʜᴇ ʙᴇsᴛ ᴠᴇʀsɪᴏɴ ᴏғ ᴍʏsᴇʟғ.",
    "❅ ʟɪғᴇ ɪs ʟɪᴋᴇ ɪᴄᴇ ᴇɴᴊᴏʏ ɪᴛ ʙᴇғᴏʀᴇ ɪᴛ ᴍᴇʟᴛs.",
    "❅ ʙᴇ ғʀᴇᴇ ʟɪᴋᴇ ᴀ ʙɪʀᴅ.",
    "❅ ɴᴏ ᴏɴᴇ ɪs ᴄᴏᴍɪɴɢ ᴛᴏ sᴀᴠᴇ ʏᴏᴜ. ᴛʜɪs ʟɪғᴇ ᴏғ ʏᴏᴜʀ ɪs 100% ʏᴏᴜʀ ʀᴇsᴘᴏɴsɪʙɪʟɪᴛʏ..",
    "❅ ʟɪғᴇ ᴀʟᴡᴀʏs ᴏғғᴇʀs ʏᴏᴜ ᴀ sᴇᴄᴏɴᴅ ᴄʜᴀɴᴄᴇ. ɪᴛ’s ᴄᴀʟʟᴇᴅ ᴛᴏᴍᴏʀʀᴏᴡ.",
    "❅ ʟɪғᴇ ʙᴇɢɪɴs ᴀᴛ ᴛʜᴇ ᴇɴᴅ ᴏғ ʏᴏᴜʀ ᴄᴏᴍғᴏʀᴛ ᴢᴏɴᴇ.",
    "❅ ᴀʟʟ ᴛʜᴇ ᴛʜɪɴɢs ᴛʜᴀᴛ ʜᴜʀᴛ ʏᴏᴜ, ᴀᴄᴛᴜᴀʟʟʏ ᴛᴇᴀᴄʜ ʏᴏᴜ.",
    "❅ ʟɪғᴇ ɪs ʟɪᴋᴇ ᴀ ᴄᴀᴍᴇʀᴀ. sᴏ ғᴀᴄᴇ ɪᴛ ᴡɪᴛʜ ᴀ sᴍɪʟᴇ.",
    "❅ ʟɪғᴇ ɪs 10% ᴏғ ᴡʜᴀᴛ ʜᴀᴘᴘᴇɴs ᴛᴏ ʏᴏᴜ ᴀɴᴅ 90% ᴏғ ʜᴏᴡ ʏᴏᴜ ʀᴇsᴘᴏɴᴅ ᴛᴏ ɪᴛ.",
    "❅ ʟɪғᴇ ᴀʟᴡᴀʏs ᴏғғᴇʀs ʏᴏᴜ ᴀ sᴇᴄᴏɴᴅ ᴄʜᴀɴᴄᴇ. ɪᴛ’s ᴄᴀʟʟᴇᴅ ᴛᴏᴍᴏʀʀᴏᴡ.",
    "❅ ɴᴏ ᴏɴᴇ ɪs ᴄᴏᴍɪɴɢ ᴛᴏ sᴀᴠᴇ ʏᴏᴜ. ᴛʜɪs ʟɪғᴇ ᴏғ ʏᴏᴜʀ ɪs 100% ʏᴏᴜʀ ʀᴇsᴘᴏɴsɪʙɪʟɪᴛʏ..",
    "❅ ʟɪғᴇ ɪs ɴᴏᴛ ᴀɴ ᴇᴀsʏ ᴛᴀsᴋ.",
    "❅ ʟɪғᴇ ɪs ᴀ ᴡᴏɴᴅᴇʀғᴜʟ ᴀᴅᴠᴇɴᴛᴜʀᴇ.",
    "❅ ʟɪғᴇ ʙᴇɢɪɴs ᴏɴ ᴛʜᴇ ᴏᴛʜᴇʀ sɪᴅᴇ ᴏғ ᴅᴇsᴘᴀɪʀ.",
    "❅ ʟɪғᴇ ɪs ɴᴏᴛ ᴀ ᴘʀᴏʙʟᴇᴍ ᴛᴏ ʙᴇ sᴏʟᴠᴇᴅ ʙᴜᴛ ᴀ ʀᴇᴀʟɪᴛʏ ᴛᴏ ʙᴇ ᴇxᴘᴇʀɪᴇɴᴄᴇᴅ.",
    "❅ ʟɪғᴇ ᴅᴏᴇs ɴᴏᴛ ʜᴀᴠᴇ ᴀ ʀᴇᴍᴏᴛᴇ; ɢᴇᴛ ᴜᴘ ᴀɴᴅ ᴄʜᴀɴɢᴇ ɪᴛ ʏᴏᴜʀsᴇʟғ.",
    "❅ sᴛᴀʀᴛ ᴛʀᴜsᴛɪɴɢ ʏᴏᴜʀsᴇʟғ, ᴀɴᴅ ʏᴏᴜ’ʟʟ ᴋɴᴏᴡ ʜᴏᴡ ᴛᴏ ʟɪᴠᴇ.",
    "❅ ʜᴇᴀʟᴛʜ ɪs ᴛʜᴇ ᴍᴏsᴛ ɪᴍᴘᴏʀᴛᴀɴᴛ ɢᴏᴏᴅ ᴏғ ʟɪғᴇ.",
    "❅ ᴛɪᴍᴇ ᴄʜᴀɴɢᴇ ᴘʀɪᴏʀɪᴛʏ ᴄʜᴀɴɢᴇs.",
    "❅ ᴛᴏ sᴇᴇ ᴀɴᴅ ᴛᴏ ғᴇᴇʟ ᴍᴇᴀɴs ᴛᴏ ʙᴇ, ᴛʜɪɴᴋ ᴀɴᴅ ʟɪᴠᴇ.",
    "❅ ʙᴇ ᴡɪᴛʜ sᴏᴍᴇᴏɴᴇ ᴡʜᴏ ʙʀɪɴɢs ᴏᴜᴛ ᴛʜᴇ ʙᴇsᴛ ᴏғ ʏᴏᴜ.",
    "❅ ʏᴏᴜʀ ᴛʜᴏᴜɢʜᴛs ᴀʀᴇ ʏᴏᴜʀ ʟɪғᴇ.",
    "❅ ᴘᴇᴏᴘʟᴇ ᴄʜᴀɴɢᴇ, ᴍᴇᴍᴏʀɪᴇs ᴅᴏɴ’ᴛ.",
    "❅ ᴏᴜʀ ʟɪғᴇ ɪs ᴡʜᴀᴛ ᴡᴇ ᴛʜɪɴᴋ ɪᴛ ɪs.",
    "❅ ʟɪɢʜᴛ ʜᴇᴀʀᴛ ʟɪᴠᴇs ʟᴏɴɢᴇʀ.",
    "❅ ᴅᴇᴘʀᴇssɪᴏɴ ᴇᴠᴇɴᴛᴜᴀʟʟʏ ʙᴇᴄᴏᴍᴇs ᴀ ʜᴀʙɪᴛ.",
    "❅ ʟɪғᴇ ɪs ᴀ ɢɪғᴛ. ᴛʀᴇᴀᴛ ɪᴛ ᴡᴇʟʟ.",
    "❅ ʟɪғᴇ ɪs ᴡʜᴀᴛ ᴏᴜʀ ғᴇᴇʟɪɴɢs ᴅᴏ ᴡɪᴛʜ ᴜs.",
    "❅ ᴡʀɪɴᴋʟᴇs ᴀʀᴇ ᴛʜᴇ ʟɪɴᴇs ᴏғ ʟɪғᴇ ᴏɴ ᴛʜᴇ ғᴀᴄᴇ.",
    "❅ ʟɪғᴇ ɪs ᴍᴀᴅᴇ ᴜᴘ ᴏғ sᴏʙs, sɴɪғғʟᴇs, ᴀɴᴅ sᴍɪʟᴇs.",
    "❅ ɴᴏᴛ ʟɪғᴇ, ʙᴜᴛ ɢᴏᴏᴅ ʟɪғᴇ, ɪs ᴛᴏ ʙᴇ ᴄʜɪᴇғʟʏ ᴠᴀʟᴜᴇᴅ.",
    "❅ ʏᴏᴜ ᴄʜᴀɴɢᴇ ʏᴏᴜʀ ʟɪғᴇ ʙʏ ᴄʜᴀɴɢɪɴɢ ʏᴏᴜʀ ʜᴇᴀʀᴛ.",
    "❅ ʟɪғᴇ ɪs ɴᴏᴛʜɪɴɢ ᴡɪᴛʜᴏᴜᴛ ᴛʀᴜᴇ ғʀɪᴇɴᴅsʜɪᴘ.",
    "❅ ɪғ ʏᴏᴜ ᴀʀᴇ ʙʀᴀᴠᴇ ᴛᴏ sᴀʏ ɢᴏᴏᴅ ʙʏᴇ, ʟɪғᴇ ᴡɪʟʟ ʀᴇᴡᴀʀᴅ ʏᴏᴜ ᴡɪᴛʜ ᴀ ɴᴇᴡ ʜᴇʟʟᴏ.",
    "❅ ᴛʜᴇʀᴇ ɪs ɴᴏᴛʜɪɴɢ ᴍᴏʀᴇ ᴇxᴄɪᴛɪɴɢ ɪɴ ᴛʜᴇ ᴡᴏʀʟᴅ, ʙᴜᴛ ᴘᴇᴏᴘʟᴇ.",
    "❅ ʏᴏᴜ ᴄᴀɴ ᴅᴏ ᴀɴʏᴛʜɪɴɢ, ʙᴜᴛ ɴᴏᴛ ᴇᴠᴇʀʏᴛʜɪɴɢ.",
    "❅ ʟɪғᴇ ʙᴇᴄᴏᴍᴇ ᴇᴀsʏ ᴡʜᴇɴ ʏᴏᴜ ʙᴇᴄᴏᴍᴇ sᴛʀᴏɴɢ.",
    "❅ ᴍʏ ʟɪғᴇ ɪsɴ’ᴛ ᴘᴇʀғᴇᴄᴛ ʙᴜᴛ ɪᴛ ᴅᴏᴇs ʜᴀᴠᴇ ᴘᴇʀғᴇᴄᴛ ᴍᴏᴍᴇɴᴛs.",
    "❅ ʟɪғᴇ ɪs ɢᴏᴅ’s ɴᴏᴠᴇʟ. ʟᴇᴛ ʜɪᴍ ᴡʀɪᴛᴇ ɪᴛ.",
    "❅ ᴏᴜʀ ʟɪғᴇ ɪs ᴀ ʀᴇsᴜʟᴛ ᴏғ ᴏᴜʀ ᴅᴏᴍɪɴᴀɴᴛ ᴛʜᴏᴜɢʜᴛs.",
    "❅ ʟɪғᴇ ɪs ᴀ ᴍᴏᴛɪᴏɴ ғʀᴏᴍ ᴀ ᴅᴇsɪʀᴇ ᴛᴏ ᴀɴᴏᴛʜᴇʀ ᴅᴇsɪʀᴇ.",
    "❅ ᴛᴏ ʟɪᴠᴇ ᴍᴇᴀɴs ᴛᴏ ғɪɢʜᴛ.",
    "❅ ʟɪғᴇ ɪs ʟɪᴋᴇ ᴀ ᴍᴏᴜɴᴛᴀɪɴ, ɴᴏᴛ ᴀ ʙᴇᴀᴄʜ.",
    "❅ ᴛʜᴇ ᴡᴏʀsᴛ ᴛʜɪɴɢ ɪɴ ʟɪғᴇ ɪs ᴛʜᴀᴛ ɪᴛ ᴘᴀssᴇs.",
    "❅ ʟɪғᴇ ɪs sɪᴍᴘʟᴇ ɪғ ᴡᴇ ᴀʀᴇ sɪᴍᴘʟᴇ.",
    "❅ ᴀʟᴡᴀʏs ᴛʜɪɴᴋ ᴛᴡɪᴄᴇ, sᴘᴇᴀᴋ ᴏɴᴄᴇ.",
    "❅ ʟɪғᴇ ɪs sɪᴍᴘʟᴇ, ᴡᴇ ᴍᴀᴋᴇ ɪᴛ ᴄᴏᴍᴘʟɪᴄᴀᴛᴇᴅ.",
    "❅ ʟɪғᴇ ɪs ɴᴏᴛ ᴍᴜᴄʜ ᴏʟᴅᴇʀ ᴛʜᴀɴ ᴛʜᴇ ᴅᴇᴀᴛʜ.",
    "❅ ᴛʜᴇ sᴇᴄʀᴇᴛ ᴏғ ʟɪғᴇ ɪs ʟᴏᴡ ᴇxᴘᴇᴄᴛᴀᴛɪᴏɴs!",
    "❅ ʟɪғᴇ ɪs ᴀ ᴛᴇᴀᴄʜᴇʀ..,ᴛʜᴇ ᴍᴏʀᴇ ᴡᴇ ʟɪᴠᴇ, ᴛʜᴇ ᴍᴏʀᴇ ᴡᴇ ʟᴇᴀʀɴ.",
    "❅ ʜᴜᴍᴀɴ ʟɪғᴇ ɪs ɴᴏᴛʜɪɴɢ ʙᴜᴛ ᴀɴ ᴇᴛᴇʀɴᴀʟ ɪʟʟᴜsɪᴏɴ.",
    "❅ ᴛʜᴇ ʜᴀᴘᴘɪᴇʀ ᴛʜᴇ ᴛɪᴍᴇ, ᴛʜᴇ sʜᴏʀᴛᴇʀ ɪᴛ ɪs.",
    "❅ ʟɪғᴇ ɪs ʙᴇᴀᴜᴛɪғᴜʟ ɪғ ʏᴏᴜ  ᴋɴᴏᴡ ᴡʜᴇʀᴇ ᴛᴏ ʟᴏᴏᴋ.",
    "❅ ʟɪғᴇ ɪs ᴀᴡᴇsᴏᴍᴇ ᴡɪᴛʜ ʏᴏᴜ ʙʏ ᴍʏ sɪᴅᴇ.",
    "❅ ʟɪғᴇ – ʟᴏᴠᴇ = ᴢᴇʀᴏ",
    "❅ ʟɪғᴇ ɪs ғᴜʟʟ ᴏғ sᴛʀᴜɢɢʟᴇs.",
    "❅ ɪ ɢᴏᴛ ʟᴇss ʙᴜᴛ ɪ ɢᴏᴛ ʙᴇsᴛ",
    "❅ ʟɪғᴇ ɪs 10% ᴡʜᴀᴛ ʏᴏᴜ ᴍᴀᴋᴇ ɪᴛ, ᴀɴᴅ 90% ʜᴏᴡ ʏᴏᴜ ᴛᴀᴋᴇ ɪᴛ.",
    "❅ ᴛʜᴇʀᴇ ɪs sᴛɪʟʟ sᴏ ᴍᴜᴄʜ ᴛᴏ sᴇᴇ",
    "❅ ʟɪғᴇ ᴅᴏᴇsɴ’ᴛ ɢᴇᴛ ᴇᴀsɪᴇʀ ʏᴏᴜ ɢᴇᴛ sᴛʀᴏɴɢᴇʀ.",
    "❅ ʟɪғᴇ ɪs ᴀʙᴏᴜᴛ ʟᴀᴜɢʜɪɴɢ &amp; ʟɪᴠɪɴɢ.",
    "❅ ᴇᴀᴄʜ ᴘᴇʀsᴏɴ ᴅɪᴇs ᴡʜᴇɴ ʜɪs ᴛɪᴍᴇ ᴄᴏᴍᴇs.",
]

TAG_SHAYARI = [  # /shayari
    "🌺<b>बहुत अच्छा लगता है तुझे सताना और फिर प्यार से तुझे मनाना।</b>🌺 \n\n<b>🥀Bahut aacha lagta hai tujhe satana Aur fir pyar se tujhe manana.🥀</b>",
    "🌺<b>मेरी जिंदगी मेरी जान हो तुम मेरे सुकून का दुसरा नाम हो तुम।</b>🌺 \n\n<b>🥀Meri zindagi Meri jaan ho tum Mere sukoon ka Dusra naam ho tum.🥀</b>",
    "🌺<b>तुम मेरी वो खुशी हो जिसके बिना, मेरी सारी खुशी अधूरी लगती है।</b>🌺 \n\n<b>🥀</b>Tum Meri Wo Khushi Ho Jiske Bina, Meri Saari Khushi Adhuri Lagti Ha.🥀**",
    "🌺<b>काश वो दिन जल्दी आए,जब तू मेरे साथ सात फेरो में बन्ध जाए।</b>🌺 \n\n<b>🥀Kash woh din jldi aaye Jb tu mere sath 7 feron me bndh jaye.🥀</b>",
    "🌺<b>अपना हाथ मेरे दिल पर रख दो और अपना दिल मेरे नाम कर दो।</b>🌺 \n\n<b>🥀apna hath mere dil pr rakh do aur apna dil mere naam kar do.🥀</b>",
    "🌺<b>महादेव ना कोई गाड़ी ना कोई बंगला चाहिए सलामत रहे मेरा प्यार बस यही दुआ चाहिए।</b>🌺 \n\n<b>🥀Mahadev na koi gadi na koi bangla chahiye salamat rhe mera pyar bas yahi dua chahiye.🥀</b>",
    "🌺<b>फिक्र तो होगी ना तुम्हारी इकलौती मोहब्बत हो तुम मेरी।</b>🌺 \n\n<b>🥀Fikr to hogi na tumhari ikloti mohabbat ho tum meri.🥀</b>",
    "🌺<b>सुनो जानू आप सिर्फ किचन संभाल लेना आप को संभालने के लिए मैं हूं ना।</b>🌺 \n\n<b>🥀suno jaanu aap sirf kitchen sambhal lena ap ko sambhlne ke liye me hun naa.🥀</b>",
    "🌺<b>सौ बात की एक बात मुझे चाहिए बस तेरा साथ।</b>🌺 \n\n<b>🥀So bat ki ek bat mujhe chahiye bas tera sath.🥀</b>",
    "🌺<b>बहुत मुश्किलों से पाया हैं तुम्हें, अब खोना नहीं चाहते,कि तुम्हारे थे तुम्हारे हैं अब किसी और के होना नहीं चाहते।</b>🌺 \n\n<b>🥀Bahut muskilon se paya hai tumhe Ab khona ni chahte ki tumhare they tumhare hai ab kisi or k hona nhi chahte.🥀</b>",
    "🌺<b>बेबी बातें तो रोज करते है चलो आज रोमांस करते है।</b>🌺 \n\n<b>🥀Baby baten to roj karte haichalo aaj romance karte hai..🥀</b>",
    "🌺<b>सुबह शाम तुझे याद करते है हम और क्या बताएं की तुमसे कितना प्यार करते है हम।</b>🌺 \n\n<b>🥀subha sham tujhe yad karte hai hum aur kya batayen ki tumse kitna pyar karte hai hum.🥀</b>",
    "🌺<b>किसी से दिल लग जाने को मोहब्बत नहीं कहते जिसके बिना दिल न लगे उसे मोहब्बत कहते हैं।</b>🌺 \n\n<b>🥀Kisi se dil lag jane ko mohabbat nahi kehte jiske nina dil na lage use mohabbat kehte hai.🥀</b>",
    "🌺<b>मेरे दिल के लॉक की चाबी हो तुम क्या बताएं जान मेरे जीने की एकलौती वजह हो तुम।</b>🌺 \n\n<b>🥀mere dil ke lock ki chabi ho tum kya batayen jaan mere jeene ki eklauti wajah ho tum..🥀</b>",
    "🌺<b>हम आपकी हर चीज़ से प्यार कर लेंगे, आपकी हर बात पर ऐतबार कर लेंगे, बस एक बार कह दो कि तुम सिर्फ मेरे हो, हम ज़िन्दगी भर आपका इंतज़ार कर लेंगे।</b>🌺 \n\n<b>🥀Hum apki har cheez se pyar kar lenge apki har baat par etvar kar lenge bas ek bar keh do ki tum sirf mere ho hum zindagi bhar apka intzaar kar lenge..🥀</b>",
    "🌺<b>मोहब्बत कभी स्पेशल लोगो से नहीं होती जिससे होती है वही स्पेशल बन जाता है।</b>🌺 \n\n<b>🥀Mohabbat kabhi special logo se nahi hoti jisse bhi hoti hai wahi special ban jate hai,.🥀</b>",
    "🌺<b>तू मेरी जान है इसमें कोई शक नहीं तेरे अलावा मुझ पर किसी और का हक़ नहीं।</b>🌺 \n\n<b>🥀Tu meri jaan hai isme koi shak nahi tere alawa mujhe par kisi aur ka hak nhi..🥀</b>",
    "🌺<b>पहली मोहब्बत मेरी हम जान न सके, प्यार क्या होता है हम पहचान न सके, हमने उन्हें दिल में बसा लिया इस कदर कि, जब चाहा उन्हें दिल से निकाल न सके।</b>🌺 \n\n<b>🥀Pehli mohabbat meri hum jaan na sake pyar kya hota hai hum pehchan na sake humne unhe dil me basa liya is kadar ki jab chaha unhe dil se nikal na sake.🥀</b>",
    "🌺<b>खुद नहीं जानती वो कितनी प्यारी हैं , जान है हमारी पर जान से प्यारी हैं, दूरियों के होने से कोई फर्क नहीं पड़ता वो कल भी हमारी थी और आज भी हमारी है.</b>🌺 \n\n<b>🥀khud nahi janti vo kitni pyari hai jan hai hamari par jan se jyda payari hai duriya ke hone se frak nahi pdta vo kal bhe hamari the or aaj bhe hamari hai.🥀</b>",
    "🌺<b>चुपके से आकर इस दिल में उतर जाते हो, सांसों में मेरी खुशबु बनके बिखर जाते हो, कुछ यूँ चला है तेरे इश्क का जादू, सोते-जागते तुम ही तुम नज़र आते हो।</b>🌺 \n\n<b>🥀Chupke Se Aakar Iss Dil Mein Utar Jate Ho, Saanso Mein Meri Khushbu BanKe Bikhar Jate Ho,Kuchh Yun Chala Hai Tere Ishq Ka Jadoo, Sote-Jagte Tum Hi Tum Najar Aate Ho..🥀</b>",
    "🌺<b>प्यार करना सिखा है नफरतो का कोई ठौर नही, बस तु ही तु है इस दिल मे दूसरा कोई और नही.</b>🌺 \n\n<b>🥀Pyar karna sikha hai naftaro ka koi thor nahi bas tu hi tu hai is dil me dusra koi aur nahi hai.🥀</b>",
    "🌺<b>रब से आपकी खुशीयां मांगते है, दुआओं में आपकी हंसी मांगते है, सोचते है आपसे क्या मांगे,चलो आपसे उम्र भर की मोहब्बत मांगते है।</b>🌺\n\n<b>🥀Rab se apki khushiyan mangte hai duao me apki hansi mangte hai sochte hai apse kya mange chalo apse umar bhar ki mohabbat mangte hai..🥀</b>",
    "🌺<b>काश मेरे होंठ तेरे होंठों को छू जाए देखूं जहा बस तेरा ही चेहरा नज़र आए हो जाए हमारा रिश्ता कुछ ऐसा होंठों के साथ हमारे दिल भी जुड़ जाए.</b>🌺\n\n<b>🥀kash mere hoth tere hontho ko chu jayen dekhun jaha bas teri hi chehra nazar aaye ho jayen humara rishta kuch easa hothon ke sath humare dil bhi jud jaye.🥀</b>",
    "🌺<b>आज मुझे ये बताने की इजाज़त दे दो, आज मुझे ये शाम सजाने की इजाज़त दे दो, अपने इश्क़ मे मुझे क़ैद कर लो,आज जान तुम पर लूटाने की इजाज़त दे दो.</b>🌺\n\n<b>🥀Aaj mujhe ye batane ki izazat de do, aaj mujhe ye sham sajane ki izazat de do, apne ishq me mujhe ked kr lo aaj jaan tum par lutane ki izazat de do..🥀</b>",
    "🌺<b>जाने लोग मोहब्बत को क्या क्या नाम देते है, हम तो तेरे नाम को ही मोहब्बत कहते है.</b>🌺\n\n<b>🥀Jane log mohabbat ko kya kya naam dete hai hum to tere naam ko hi mohabbat kehte hai..🥀</b>",
    "🌺<b>देख के हमें वो सिर झुकाते हैं। बुला के महफिल में नजर चुराते हैं। नफरत हैं हमसे तो भी कोई बात नहीं। पर गैरो से मिल के दिल क्यों जलाते हो।</b>🌺\n\n<b>🥀Dekh Ke Hame Wo Sir Jhukate Hai Bula Ke Mahfhil Me Najar Churate Hai Nafrat Hai Hamse To Bhi Koei Bat Nhi Par Gairo Se Mil Ke Dil Kyo Jalate Ho.🥀</b>",
    "🌺<b>तेरे बिना टूट कर बिखर जायेंगे,तुम मिल गए तो गुलशन की तरह खिल जायेंगे, तुम ना मिले तो जीते जी ही मर जायेंगे, तुम्हें जो पा लिया तो मर कर भी जी जायेंगे।</b>🌺\n\n<b>🥀Tere bina tut kar bikhar jeynge tum mil gaye to gulshan ki tarha khil jayenge tum na mile to jite ji hi mar jayenge tumhe jo pa liya to mar kar bhi ji jayenge..🥀</b>",
    "🌺<b>सनम तेरी कसम जेसे मै जरूरी हूँ तेरी ख़ुशी के लिये, तू जरूरी है मेरी जिंदगी के लिये.</b>🌺\n\n<b>🥀Sanam teri kasam jese me zaruri hun teri khushi ke liye tu zaruri hai meri zindagi ke liye.🥀</b>",
    "🌺<b>तुम्हारे गुस्से पर मुझे बड़ा प्यार आया हैं इस बेदर्द दुनिया में कोई तो हैं जिसने मुझे पुरे हक्क से धमकाया हैं.</b>🌺\n\n<b>🥀Tumharfe gusse par mujhe pyar aaya hai is bedard duniya me koi to hai jisne mujhe pure hakk se dhamkaya hai.🥀</b>",
    "🌺<b>पलको से आँखो की हिफाजत होती है धडकन दिल की अमानत होती है ये रिश्ता भी बडा प्यारा होता है कभी चाहत तो कभी शिकायत होती है.</b>🌺\n\n<b>🥀Palkon se Aankho ki hifajat hoti hai dhakad dil ki Aamanat hoti hai, ye rishta bhi bada pyara hota hai, kabhi chahat to kabhi shikayat hoti hai.🥀</b>",
    "🌺<b>मुहब्बत को जब लोग खुदा मानते हैं प्यार करने वाले को क्यों बुरा मानते हैं। जब जमाना ही पत्थर दिल हैं। फिर पत्थर से लोग क्यों दुआ मांगते है।</b>🌺\n\n<b>🥀Muhabbt Ko Hab Log Khuda Mante Hai, Payar Karne Walo Ko Kyu Bura Mante Hai,Jab Jamana Hi Patthr Dil Hai,Fhir Patthr Se Log Kyu Duaa Magte Hai.🥀</b>",
    "🌺<b>हुआ जब इश्क़ का एहसास उन्हें आकर वो पास हमारे सारा दिन रोते रहे हम भी निकले खुदगर्ज़ इतने यारो कि ओढ़ कर कफ़न, आँखें बंद करके सोते रहे।</b>🌺\n\n<b>🥀Hua jab ishq ka ehsaas unhe akar wo pass humare sara din rate rahe, hum bhi nikale khudgarj itne yaro ki ood kar kafan ankhe band krke sote rhe.🥀</b>",
    "🌺<b>दिल के कोने से एक आवाज़ आती हैं। हमें हर पल उनकी याद आती हैं। दिल पुछता हैं बार -बार हमसे के जितना हम याद करते हैं उन्हें क्या उन्हें भी हमारी याद आती हैं।</b>🌺\n\n<b>🥀Dil Ke Kone Se Ek Aawaj Aati Hai, Hame Har Pal Uaski Yad Aati Hai, Dil Puchhta Hai Bar Bar Hamse Ke, Jitna Ham Yad Karte Hai Uanhe, Kya Uanhe Bhi Hamari Yad Aati Hai,🥀</b>",
    "🌺<b>कभी लफ्ज़ भूल जाऊं कभी बात भूल जाऊं, तूझे इस कदर चाहूँ कि अपनी जात भूल जाऊं, कभी उठ के तेरे पास से जो मैं चल दूँ, जाते हुए खुद को तेरे पास भूल जाऊं।</b>🌺\n\n<b>🥀Kabhi Lafz Bhool Jaaun Kabhi Baat Bhool Jaaun, Tujhe Iss Kadar Chahun Ki Apni Jaat Bhool Jaaun, Kabhi Uthh Ke Tere Paas Se Jo Main Chal Dun, Jaate Huye Khud Ko Tere Paas Bhool Jaaun..🥀</b>",
    "🌺<b>आईना देखोगे तो मेरी याद आएगी साथ गुज़री वो मुलाकात याद आएगी पल भर क लिए वक़्त ठहर जाएगा, जब आपको मेरी कोई बात याद आएगी.</b>🌺\n\n<b>🥀Aaina dekhoge to meri yad ayegi sath guzari wo mulakat yad ayegi pal bhar ke waqt thahar jayega jab apko meri koi bat yad ayegi.🥀</b>",
    "🌺<b>प्यार किया तो उनकी मोहब्बत नज़र आई दर्द हुआ तो पलके उनकी भर आई दो दिलों की धड़कन में एक बात नज़र आई दिल तो उनका धड़का पर आवाज़ इस दिल की आई.</b>🌺\n\n<b>🥀Pyar kiya to unki mohabbat nazar aai dard hua to palke unki bhar aai do dilon ki dhadkan me ek baat nazar aai dil to unka dhadka par awaz dil ki aai.🥀</b>",
    "🌺<b>कई चेहरे लेकर लोग यहाँ जिया करते हैं हम तो बस एक ही चेहरे से प्यार करते हैं ना छुपाया करो तुम इस चेहरे को,क्योंकि हम इसे देख के ही जिया करते हैं.</b>🌺\n\n<b>🥀Kai chehre lekar log yahn jiya karte hai hum to bas ek hi chehre se pyar karte hai na chupaya karo tum is chehre ko kyuki hum ise dekh ke hi jiya karte hai.🥀</b>",
    "🌺<b>सबके bf को अपनी gf से बात करके नींद आजाती है और मेरे वाले को मुझसे लड़े बिना नींद नहीं आती।</b>🌺\n\n<b>🥀Sabke bf ko apni gf se baat karke nind aajati hai aur mere wale ko mujhse lade bina nind nhi aati.🥀</b>",
    "🌺<b>सच्चा प्यार कहा किसी के नसीब में होता है. एसा प्यार कहा इस दुनिया में किसी को नसीब होता है.</b>🌺\n\n<b>🥀Sacha pyar kaha kisi ke nasib me hota hai esa pyar kahan is duniya me kisi ko nasib hota hai.🥀</b>",
]

TAG_EMOJI = [  # tagall / reply-tag emoji sequences
    "🦋🦋🦋🦋🦋",
    "🧚🌸🧋🍬🫖",
    "🥀🌷🌹🌺💐",
    "🌸🌿💮🌱🌵",
    "❤️💚💙💜🖤",
    "💓💕💞💗💖",
    "🌸💐🌺🌹🦋",
    "🍔🦪🍛🍲🥗",
    "🍎🍓🍒🍑🌶️",
    "🧋🥤🧋🥛🍷",
    "🍬🍭🧁🎂🍡",
    "🍨🧉🍺☕🍻",
    "🥪🥧🍦🍥🍚",
    "🫖☕🍹🍷🥛",
    "☕🧃🍩🍦🍙",
    "🍁🌾💮🍂🌿",
    "🌨️🌥️⛈️🌩️🌧️",
    "🌷🏵️🌸🌺💐",
    "💮🌼🌻🍀🍁",
    "🧟🦸🦹🧙👸",
    "🧅🍠🥕🌽🥦",
    "🐷🐹🐭🐨🐻‍❄️",
    "🦋🐇🐀🐈🐈‍⬛",
    "🌼🌳🌲🌴🌵",
    "🥩🍋🍐🍈🍇",
    "🍴🍽️🔪🍶🥃",
    "🕌🏰🏩⛩️🏩",
    "🎉🎊🎈🎂🎀",
    "🪴🌵🌴🌳🌲",
    "🎄🎋🎍🎑🎎",
    "🦅🦜🕊️🦤🦢",
    "🦤🦩🦚🦃🦆",
    "🐬🦭🦈🐋🐳",
    "🐔🐟🐠🐡🦐",
    "🦩🦀🦑🐙🦪",
    "🐦🦂🕷️🕸️🐚",
    "🥪🍰🥧🍨🍨",
    "🥬🍉🧁🧇",
]

TAG_ONE = {
    "gntag": TAG_GN, "tagmember": TAG_GN, "gmtag": TAG_GM, "hitag": TAG_HI,
    "lifetag": TAG_LIFE, "vctag": TAG_LIFE, "shayari": TAG_SHAYARI,
}
TAG_ALL = ["tagall", "all", "allmention", "mentionall"]
TAG_ADMIN = ["admintag", "adminmention", "admins", "report", "atag"]
TAG_PFX = ["/", "@", "#"]
TAG_STOPS = ["gmstop", "gnstop", "cancle", "cancel", "histop", "lifestop", "shstop", "shayarioff",
             "stopmention", "cancelmention", "offmention", "mentionoff", "cancelall",
             "tagstop", "tagoff", "vcstop", "alloff"]


def _emoji_split(s: str) -> list:
    """'🐻‍❄️🌶️' jaise multi-codepoint emojis ko toote bina alag-alag karta hai."""
    out = []
    for ch in s:
        if ch.isspace():
            continue
        if out and (ch in ("\ufe0f", "\u200d") or out[-1].endswith("\u200d") or 0x1F3FB <= ord(ch) <= 0x1F3FF):
            out[-1] += ch
        else:
            out.append(ch)
    return out


def _emoji_ments(g) -> str:
    seq = _emoji_split(random.choice(TAG_EMOJI)) or ["•"]
    return " ".join(_ment(u, seq[i % len(seq)]) for i, u in enumerate(g))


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
        build = lambda g: _ment(g[0], random.choice(TAG_EMOJI))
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
    if not text and not rep:
        return await m.reply_text("👑 <b>ɢɪᴠᴇ sᴏᴍᴇ ᴛᴇxᴛ ᴛᴏ ᴛᴀɢ ᴀʟʟ, ʟɪᴋᴇ:</b> <code>@all Hi Friends</code>")
    if rep:
        return await _tag_start(m, 5, 2, _emoji_ments, reply_to=rep.id)
    msg = esc(text)
    await _tag_start(m, 5, 2, lambda g: f"{msg}\n{_emoji_ments(g)}")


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
        return await m.reply_text("⚠️ <b>ᴄᴜʀʀᴇɴᴛʟʏ ɪ'ᴍ ɴᴏᴛ ᴛᴀɢɢɪɴɢ ʙᴀʙʏ</b>")
    if not await check_m(m):
        return await m.reply_text("🚫 <b>ʏᴏᴜ ᴀʀᴇ ɴᴏᴛ ᴀᴅᴍɪɴ ʙᴀʙʏ, ᴏɴʟʏ ᴀᴅᴍɪɴs ᴄᴀɴ ᴛᴀɢ ᴍᴇᴍʙᴇʀs</b>")
    t.cancel()
    tag_tasks.pop(m.chat.id, None)
    await m.reply_text("✅ <b>ᴍᴇɴᴛɪᴏɴ ᴘʀᴏᴄᴇss sᴛᴏᴘᴘᴇᴅ</b>")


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
@bot.on_message(filters.command(["addsudo", "delsudo", "rmsudo"]) & filters.user(OWNER_ID))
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


@bot.on_message(filters.command(["sudolist", "listsudo", "sudoers"]) & SUDO_F)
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


@bot.on_message(filters.command("delallsudo") & filters.user(OWNER_ID))
async def delallsudo_cmd(_, m: Message):
    if not store.sudo_users:
        return await m.reply_text("» ɴᴏ sᴜᴅᴏ ᴜsᴇʀs ғᴏᴜɴᴅ.")
    n = len(store.sudo_users)
    for u in list(store.sudo_users):
        if u != OWNER_ID:
            SUDO.discard(u)
    store.sudo_users.clear()
    store.save()
    await m.reply_text(f"✖️ ʀᴇᴍᴏᴠᴇᴅ {mono(n)} ᴜsᴇʀs ғʀᴏᴍ sᴜᴅᴏ ᴜsᴇʀs ʟɪsᴛ.")


@bot.on_message(filters.command("restart") & SUDO_F)
async def restart_cmd(_, m: Message):
    r = await rsay(m, "ʀᴇsᴛᴀʀᴛɪɴɢ...")
    for cid in list(queues):
        try:
            await bot.send_message(
                notify.get(cid, cid),
                f"{esc(BOT_NAME)} ɪs ʀᴇsᴛᴀʀᴛɪɴɢ...\n\nʏᴏᴜ ᴄᴀɴ sᴛᴀʀᴛ ᴘʟᴀʏɪɴɢ ᴀɢᴀɪɴ ᴀғᴛᴇʀ 15-20 sᴇᴄᴏɴᴅs.",
            )
        except Exception:
            pass
    shutil.rmtree(os.path.join(DATA_DIR, "dl"), ignore_errors=True)
    try:
        await r.edit_text("» ʀᴇsᴛᴀʀᴛ ᴘʀᴏᴄᴇss sᴛᴀʀᴛᴇᴅ, ᴘʟᴇᴀsᴇ ᴡᴀɪᴛ ғᴏʀ ғᴇᴡ sᴇᴄᴏɴᴅs ᴜɴᴛɪʟ ᴛʜᴇ ʙᴏᴛ sᴛᴀʀᴛs...")
    except Exception:
        pass
    await asyncio.sleep(1)
    logging.shutdown()
    os.execv(sys.executable, [sys.executable] + sys.argv)


@bot.on_message(filters.command(["update", "gitpull"]) & SUDO_F)
async def update_cmd(_, m: Message):
    if not os.path.isdir(".git"):
        return await rsay(m, "❌ ɢɪᴛ ʀᴇᴘᴏ ɴᴏᴛ ғᴏᴜɴᴅ ʜᴇʀᴇ. ʀᴇᴘᴏ ᴅᴇᴘʟᴏʏ ᴘᴇ ᴀᴜᴛᴏ-ᴅᴇᴘʟᴏʏ ᴜsᴇ ᴋᴀʀᴏ.")
    r = await rsay(m, "» ᴘᴜʟʟɪɴɢ ʟᴀᴛᴇsᴛ ᴜᴘᴅᴀᴛᴇs...")
    try:
        res = await run(lambda: subprocess.run(["git", "pull"], capture_output=True, text=True, timeout=120))
    except Exception as e:
        return await r.edit_text(ERR_TXT.format(esc(type(e).__name__)))
    out = (res.stdout or res.stderr or "").strip()
    if "Already up to date" in out:
        return await r.edit_text("» ʙᴏᴛ ɪs ᴀʟʀᴇᴀᴅʏ ᴜᴘ-ᴛᴏ-ᴅᴀᴛᴇ.")
    await r.edit_text(f"<pre>{esc(out[-3000:])}</pre>\n\n» ᴜsᴇ /restart ᴛᴏ ᴀᴘᴘʟʏ ᴛʜᴇ ᴄʜᴀɴɢᴇs.")



# ───────────────────────── ALISA FEATURES (ek hi file me) ─────────────────────────
# games / quick games / chatfight / chatbot / github manager.
# Mongo wale features tabhi chalte hain jab MONGO_DB_URI set ho.
_ASSETS_B64 = {
"template.jpg": """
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
ktE5RpDU5/wSd536N8F6eTM=
""",
"font.ttf": """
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
LD5I+njJ+yeOqSq0Ze9R9X7bzqs6vnXV139fFrxl+z5Br/NYenLZy2/dp+1342ffb0383oMWPyjCUzzszcNPPV1JjU2alH0x5Pe3NW8qxXZn12
3YTrHk2PSa+4Pur6u69vu6HghvdmZ83efeN1N+64sW1OwZyKOYG5c+YemNd73kM3jbxpwU0P3LRj/sz5LTe/sCBmwZ8zLssovOW2W/58y9u3Xn
1rw8LLFl6/8IGFL2Q+c9srt++/4+OffH1n6Z0VdwbufO3Ow3eeWTRt0a8WHc6KzZqYtTjrmaw3Xb1ck1zPLx64+LrFP198YHFb9h3ZFdnHc4bl
LMm5K2ePe5D7SfepJRcumbzkkVyTe2HuE7kNS3svvXvpx3kL8j5bdsuyPfmD8n9e0LsgsLzX8sXLWwqvLnzW08dzZkXWit0rk1cWrnzEu8D7SF
FiUWlRXfH44kMlC0peueuRuz5b9XjpHaVflBWWvVh2+O5ed2+/+9XVz68+fI/znh33xty79N6P7+tx3+z7Su+ru+/AGsea2WuWrXl+bb+1993f
6/4nHoj46cCfblgXsS5n3b4H1z74/IMHHjzx0JMPvfjQxz+75WfP/vzCn5f+fIfP72tf32d9RXlU+dryYxtmbpy48ZmKeRWlFa/+4sJfZG0auW
n9pu0POx9uemTqIy2/nPzLF3418VcL+e/uzc88+tljjzz+yL8t/Lc2/zx/26+X/vqeX2+ojKh8Zsv8LaVbntvy2hMDn1j6RNNvYn5z9W8qfrP1
yV5P3vXk4acmPvX402OfXvz0008frrqs6u6qF57p8cxPQn8Rxe4xq00XE/qLasPNGDOV1Jou6eExO8TeffZvj20P/0UzYRc+WdPxN4Lrw+lIM9
38KZyOYn9jw+lok2x7htMx5E8Jp7uYUXZWON2V1dmKcLob6apwOtYOtG+G093NsIhj4XQP0y+ydzjd02yKTAyne5mBkc+H071Nj8jX5E+2R3VD
6KWR+8Npa3pFp4XTEaZr9IJwOtKsi74jnI4y/aMPhNPR5o7otnA6xvSP6SjfxcyPKQinu5olMU3hdDezpMvwcDo2YkKX9eF0dzOzW0eZHsYZGx
FO97SO2ORwupeZ0H3ODM+KMm9e7tJiR2L2KMf4sePGOpLkNN7puNFVXOy4MTu90O0tdJc5EpfzedqKvFJ3QdEKr9uVk5ztWT7K6ZjnWlzgcaQv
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
""",
}


def ensure_assets():
    import base64 as _b64, zlib as _z
    os.makedirs("assets", exist_ok=True)
    for name, data in _ASSETS_B64.items():
        p = os.path.join("assets", name)
        if not os.path.exists(p):
            with open(p, "wb") as f:
                f.write(_z.decompress(_b64.b64decode("".join(data.split()))))


ensure_assets()

try:  # kurigram: coloured buttons, normal pyrogram: style ignore
    from pyrogram.enums import ButtonStyle as _AliStyle
    _AliIKB = IKB
except ImportError:
    class _AliStyle:
        PRIMARY = SUCCESS = DANGER = None

    class _AliIKB(IKB):
        def __init__(self, *a, style=None, **k):
            super().__init__(*a, **k)

mongodb = None
if MONGO_URI:
    try:
        from motor.motor_asyncio import AsyncIOMotorClient
        mongodb = AsyncIOMotorClient(MONGO_URI)["musicbot"]
    except Exception as _e:
        log.error("motor install nahi hai (pip install motor) - Mongo features band: %s", _e)
HAS_DB = mongodb is not None


class _NoDB:
    def __getattr__(self, k):
        return self

    def __getitem__(self, k):
        return self


if mongodb is None:
    mongodb = _NoDB()

SUDOERS = SUDO_F


async def _ali_banned(_, __, u):
    usr = getattr(u, "from_user", None)
    uid = usr.id if usr else 0
    return uid in store.bl_users or uid in store.gbanned


BANNED_USERS = filters.create(_ali_banned)


class _AppGate:
    """DB na ho to us plugin ke handlers register hi nahi hote."""

    def __init__(self, client, on=True):
        self._c, self._on = client, on

    def __getattr__(self, k):
        v = getattr(self._c, k)
        if not self._on and k.startswith("on_"):
            return lambda *a, **kw: (lambda f: f)
        return v


# ═════════════ games.py (Alisa) ═════════════
app = _AppGate(bot, True)
# -----------------------------------------------
# 🔸 StrangerMusic Project — Group Games Plugin
# 🔹 Number Bomb, Dice Battle, Russian Roulette
# -----------------------------------------------
import asyncio
import random
import time

from pyrogram import filters
from pyrogram.enums import ButtonStyle
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

InlineKeyboardButton, ButtonStyle = _AliIKB, _AliStyle

# ── emoji IDs ──
_E_DICE  = 6073371665381724173
_E_BOMB  = 5978715546865112655
_E_GUN   = 6073117703965511893
_E_JOIN  = 6269140848873574815
_E_ROLL  = 5978869985299142389
_E_STAR  = 6271653280187684816

# ── in-memory game state ──
_dice_games   = {}
_bomb_games   = {}
_roulette_games = {}


def _sc(text: str) -> str:
    table = str.maketrans(
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
        "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀsᴛᴜᴠᴡxʏᴢᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀsᴛᴜᴠᴡxʏᴢ0123456789"
    )
    return text.translate(table)


# ═══════════════════════════════════════════════
#   🎲  DICE BATTLE
# ═══════════════════════════════════════════════

@app.on_message(filters.command(["dicebattle", "diceroll"]) & filters.group & ~BANNED_USERS)
async def start_dice_battle(client, message: Message):
    chat_id = message.chat.id
    if chat_id in _dice_games:
        return await message.reply_text(f"🎲 {_sc('A Dice Battle is already running!')}")

    _dice_games[chat_id] = {"players": {}, "phase": "joining", "start_time": time.time()}

    join_btn = InlineKeyboardMarkup([[
        InlineKeyboardButton(
            text=f"🎲 {_sc('Roll to Join')}",
            callback_data=f"dice_join_{chat_id}",
            style=ButtonStyle.SUCCESS,
            icon_custom_emoji_id=_E_DICE,
        )
    ]])
    msg = await message.reply_text(
        f"🎲 <b>{_sc('Dice Battle Royale!')}</b>\n\n"
        f"{_sc('Tap below to join and roll your dice!')}\n"
        f"⏳ {_sc('Closes in 20 seconds...')}",
        reply_markup=join_btn,
    )
    _dice_games[chat_id]["msg"] = msg
    await asyncio.sleep(20)

    game = _dice_games.pop(chat_id, None)
    if not game:
        return
    players = game["players"]
    if not players:
        return await msg.edit_text(f"😔 {_sc('Nobody joined the Dice Battle!')}")

    ranked = sorted(players.items(), key=lambda x: x[1][1], reverse=True)
    lines = ""
    medals = ["🥇", "🥈", "🥉"]
    for i, (uid, (name, roll)) in enumerate(ranked[:10]):
        medal = medals[i] if i < 3 else f"{i + 1}."
        lines += f"{medal} <b>{name}</b> — rolled <b>{roll}</b>\n"

    winner_name = ranked[0][1][0]
    winner_roll = ranked[0][1][1]
    await msg.edit_text(
        f"🎲 <b>{_sc('Dice Battle Results!')}</b>\n\n{lines}\n"
        f"🏆 {_sc('Winner')}: <b>{winner_name}</b> {_sc('with a roll of')} <b>{winner_roll}</b>! 🎉"
    )


@app.on_callback_query(filters.regex(r"^dice_join_") & ~BANNED_USERS)
async def dice_join_callback(client, callback_query):
    chat_id = int(callback_query.data.split("_")[2])
    game = _dice_games.get(chat_id)
    if not game or game["phase"] != "joining":
        return await callback_query.answer(_sc("The battle is closed!"), show_alert=True)

    user = callback_query.from_user
    if user.id in game["players"]:
        _, roll = game["players"][user.id]
        return await callback_query.answer(f"🎲 {_sc('You already rolled:')} {roll}!", show_alert=True)

    roll = random.randint(1, 6)
    game["players"][user.id] = (user.first_name, roll)
    await callback_query.answer(f"🎲 {_sc('You rolled:')} {roll}!", show_alert=True)


# ═══════════════════════════════════════════════
#   💣  NUMBER BOMB
# ═══════════════════════════════════════════════

@app.on_message(filters.command(["numberbomb", "bomb"]) & filters.group & ~BANNED_USERS)
async def start_number_bomb(client, message: Message):
    chat_id = message.chat.id
    if chat_id in _bomb_games:
        return await message.reply_text(f"💣 {_sc('A Number Bomb game is already active!')}")

    bomb_number = random.randint(1, 20)
    _bomb_games[chat_id] = {
        "bomb": bomb_number,
        "picked": {},
        "order": [],
        "phase": "active",
        "start_time": time.time(),
    }

    rows = []
    for row_start in range(1, 21, 5):
        row = []
        for n in range(row_start, min(row_start + 5, 21)):
            row.append(InlineKeyboardButton(
                text=str(n),
                callback_data=f"bomb_pick_{chat_id}_{n}",
                style=ButtonStyle.PRIMARY,
            ))
        rows.append(row)

    msg = await message.reply_text(
        f"💣 <b>{_sc('Number Bomb!')}</b>\n\n"
        f"{_sc('Pick a number from 1 to 20.')}\n"
        f"⚠️ {_sc('One number is the BOMB. Pick it and you LOSE!')}\n\n"
        f"{_sc('Game ends when someone hits the bomb or all safe numbers are picked.')}",
        reply_markup=InlineKeyboardMarkup(rows),
    )
    _bomb_games[chat_id]["msg"] = msg
    await asyncio.sleep(120)
    game = _bomb_games.pop(chat_id, None)
    if game and game["phase"] == "active":
        try:
            await game["msg"].edit_text(
                f"⏰ {_sc('Number Bomb timed out!')}\n💣 {_sc('The bomb was number')} <b>{game['bomb']}</b>!"
            )
        except Exception:
            pass


@app.on_callback_query(filters.regex(r"^bomb_pick_") & ~BANNED_USERS)
async def bomb_pick_callback(client, callback_query):
    parts = callback_query.data.split("_")
    chat_id, number = int(parts[2]), int(parts[3])
    game = _bomb_games.get(chat_id)
    if not game or game["phase"] != "active":
        return await callback_query.answer(_sc("No active bomb game!"), show_alert=True)

    user = callback_query.from_user
    if user.id in game["picked"].values():
        return await callback_query.answer(_sc("You already picked a number!"), show_alert=True)

    if number in game["picked"]:
        return await callback_query.answer(_sc("That number is already taken! Pick another."), show_alert=True)

    game["picked"][number] = user.id
    game["order"].append((user.first_name, number))

    if number == game["bomb"]:
        game["phase"] = "ended"
        _bomb_games.pop(chat_id, None)
        picks_txt = "\n".join(f"• {name}: {n}" for name, n in game["order"][:-1]) or _sc("Nobody else picked.")
        await callback_query.answer(f"💥 BOOM! You hit the bomb!", show_alert=True)
        try:
            await game["msg"].edit_text(
                f"💥 <b>{_sc('BOOM!')}</b> <b>{user.first_name}</b> {_sc('hit the bomb and LOST!')}\n\n"
                f"💣 {_sc('Bomb was number')} <b>{game['bomb']}</b>\n\n"
                f"{_sc('Safe picks before explosion:')}\n{picks_txt}"
            )
        except Exception:
            pass
    else:
        remaining = 20 - len(game["picked"])
        await callback_query.answer(f"✅ Safe! {remaining} numbers left.", show_alert=True)
        if remaining == 0:
            game["phase"] = "ended"
            _bomb_games.pop(chat_id, None)
            try:
                await game["msg"].edit_text(
                    f"🎉 {_sc('All numbers picked safely!')} 💣 {_sc('Bomb was')} <b>{game['bomb']}</b> — "
                    f"{_sc('but it was never touched! Everyone survives!')}"
                )
            except Exception:
                pass


# ═══════════════════════════════════════════════
#   🎡  RUSSIAN ROULETTE
# ═══════════════════════════════════════════════

@app.on_message(filters.command(["roulette", "russianroulette"]) & filters.group & ~BANNED_USERS)
async def start_roulette(client, message: Message):
    chat_id = message.chat.id
    if chat_id in _roulette_games:
        return await message.reply_text(f"🎡 {_sc('A Roulette game is already running!')}")

    bullet_pos = random.randint(1, 6)
    _roulette_games[chat_id] = {
        "bullet": bullet_pos,
        "chamber": 0,
        "players": [],
        "phase": "joining",
        "start_time": time.time(),
    }

    join_btn = InlineKeyboardMarkup([[
        InlineKeyboardButton(
            text=f"🎡 {_sc('Join Roulette')}",
            callback_data=f"roulette_join_{chat_id}",
            style=ButtonStyle.DANGER,
            icon_custom_emoji_id=_E_GUN,
        )
    ]])
    msg = await message.reply_text(
        f"🎡 <b>{_sc('Russian Roulette!')}</b>\n\n"
        f"🔫 {_sc('6 chambers, 1 bullet. Players take turns pulling the trigger.')}\n"
        f"💀 {_sc('The player who gets the bullet is eliminated!')}\n\n"
        f"⏳ {_sc('Join now — starting in 20 seconds...')}",
        reply_markup=join_btn,
    )
    _roulette_games[chat_id]["msg"] = msg
    await asyncio.sleep(20)

    game = _roulette_games.get(chat_id)
    if not game:
        return
    if len(game["players"]) < 2:
        _roulette_games.pop(chat_id, None)
        return await msg.edit_text(f"😔 {_sc('Need at least 2 players for Roulette!')}")

    game["phase"] = "playing"
    names = ", ".join(p[1] for p in game["players"])
    pull_btn = InlineKeyboardMarkup([[
        InlineKeyboardButton(
            text=f"🔫 {_sc('Pull the Trigger')}",
            callback_data=f"roulette_pull_{chat_id}",
            style=ButtonStyle.DANGER,
            icon_custom_emoji_id=_E_GUN,
        )
    ]])
    turn_user = game["players"][0]
    await msg.edit_text(
        f"🎡 <b>{_sc('Roulette Started!')}</b>\n\n"
        f"{_sc('Players')}: {names}\n\n"
        f"🔫 {_sc('First up')}: <b>{turn_user[1]}</b> — {_sc('pull the trigger!')}",
        reply_markup=pull_btn,
    )


@app.on_callback_query(filters.regex(r"^roulette_join_") & ~BANNED_USERS)
async def roulette_join_callback(client, callback_query):
    chat_id = int(callback_query.data.split("_")[2])
    game = _roulette_games.get(chat_id)
    if not game or game["phase"] != "joining":
        return await callback_query.answer(_sc("Joining is closed!"), show_alert=True)

    user = callback_query.from_user
    if any(p[0] == user.id for p in game["players"]):
        return await callback_query.answer(_sc("You already joined!"), show_alert=True)

    game["players"].append((user.id, user.first_name))
    await callback_query.answer(f"🎡 {_sc('You joined the roulette!')}", show_alert=True)


@app.on_callback_query(filters.regex(r"^roulette_pull_") & ~BANNED_USERS)
async def roulette_pull_callback(client, callback_query):
    chat_id = int(callback_query.data.split("_")[2])
    game = _roulette_games.get(chat_id)
    if not game or game["phase"] != "playing":
        return await callback_query.answer(_sc("No active roulette!"), show_alert=True)

    user = callback_query.from_user
    current_player = game["players"][0]
    if user.id != current_player[0]:
        return await callback_query.answer(
            f"⏳ {_sc('Wait for')} {current_player[1]} {_sc('to pull first!')}",
            show_alert=True,
        )

    game["chamber"] += 1
    if game["chamber"] == game["bullet"]:
        game["phase"] = "ended"
        _roulette_games.pop(chat_id, None)
        survivors = [p[1] for p in game["players"][1:]]
        survivors_txt = ", ".join(survivors) if survivors else _sc("Nobody survived")
        await callback_query.answer("💀 BANG! You're eliminated!", show_alert=True)
        try:
            await callback_query.message.edit_text(
                f"💀 <b>BANG!</b> <b>{user.first_name}</b> {_sc('pulled the trigger and got ELIMINATED!')}\n\n"
                f"🏆 {_sc('Survivors')}: {survivors_txt}"
            )
        except Exception:
            pass
    else:
        game["players"].pop(0)
        game["players"].append(current_player)
        if len(game["players"]) == 1:
            game["phase"] = "ended"
            winner = game["players"][0]
            _roulette_games.pop(chat_id, None)
            await callback_query.answer("✅ Click!", show_alert=True)
            try:
                await callback_query.message.edit_text(
                    f"🏆 <b>{_sc('Roulette Over!')}</b>\n\n"
                    f"🎉 <b>{winner[1]}</b> {_sc('is the last survivor!')}"
                )
            except Exception:
                pass
            return

        remaining = 6 - game["chamber"]
        next_player = game["players"][0]
        pull_btn = InlineKeyboardMarkup([[
            InlineKeyboardButton(
                text=f"🔫 {_sc('Pull the Trigger')}",
                callback_data=f"roulette_pull_{chat_id}",
                style=ButtonStyle.DANGER,
                icon_custom_emoji_id=_E_GUN,
            )
        ]])
        await callback_query.answer(f"✅ Click! Safe... {remaining} chambers left.", show_alert=True)
        try:
            await callback_query.message.edit_text(
                f"🎡 <b>{_sc('Chamber')} {game['chamber']}/6 — Click!</b>\n\n"
                f"😅 <b>{user.first_name}</b> {_sc('survived!')}\n\n"
                f"🔫 {_sc('Next')}: <b>{next_player[1]}</b> — {_sc('your turn!')}",
                reply_markup=pull_btn,
            )
        except Exception:
            pass


# ═════════════ quickgames.py (Alisa) ═════════════
app = _AppGate(bot, HAS_DB)
# ──────────────────────────────────────────────────────────────
# 🎮 SHUKLAMUSIC — Quick Group Games
#    • ⚡ Tap Race   — first tap wins coins
#    • 🎰 Slot Machine — spin for matching emojis
#    • 🔥 Hot or Not — group votes on a topic
# ──────────────────────────────────────────────────────────────
import asyncio
import random
import time

from pyrogram import filters
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

InlineKeyboardButton, ButtonStyle = _AliIKB, _AliStyle

# Reuse the existing wordgame_leaderboard collection (avoid creating new
# collections — MongoDB Atlas free tier has a 500-collection hard limit).
# Quick-game coin records are tagged with game_type="quickgame" so they
# don't clash with word-game records which have no game_type field.
_coins_db = mongodb["wordgame_leaderboard"]

_GTYPE = "quickgame"


async def _add_coins(user_id: int, name: str, amount: int):
    existing = await _coins_db.find_one({"user_id": user_id, "game_type": _GTYPE})
    if existing:
        await _coins_db.update_one(
            {"user_id": user_id, "game_type": _GTYPE},
            {"$inc": {"points": amount}, "$set": {"name": name}},
        )
    else:
        await _coins_db.insert_one(
            {"user_id": user_id, "name": name, "points": amount, "game_type": _GTYPE}
        )


async def _get_coins(user_id: int) -> int:
    doc = await _coins_db.find_one({"user_id": user_id, "game_type": _GTYPE})
    return doc["points"] if doc else 0

# ── in-memory state ─────────────────────────────────────────
_tap_games   = {}   # chat_id → {phase, winner, start_time, msg}
_slot_games  = {}   # chat_id → {players: {uid: spins}, msg, start_time}
_hot_games   = {}   # chat_id → {topic, votes: {uid: choice}, msg, start_time}

# ── coin rewards ─────────────────────────────────────────────
TAP_WIN_COINS   = 20
SLOT_JACKPOT    = 50
SLOT_TWO_MATCH  = 15
SLOT_NO_MATCH   = 0
HOT_WIN_COINS   = 10   # majority side earns coins

# ── slot emoji pools ─────────────────────────────────────────
SLOT_REELS = ["🍋", "🍊", "🍇", "🍓", "💎", "⭐", "🎰", "7️⃣"]

# ── hot-or-not topic pool ────────────────────────────────────
HOT_TOPICS = [
    "Pineapple on pizza 🍕",
    "Waking up at 5 AM ⏰",
    "Rainy days 🌧️",
    "Skipping breakfast 🍳",
    "Cold showers 🚿",
    "Horror movies 🎬",
    "Working on weekends 💼",
    "Cats > Dogs 🐱",
    "Dark mode always 🌙",
    "Spicy food 🌶️",
    "Gym at midnight 🏋️",
    "Talking on phone vs texting 📱",
    "Peanut butter with everything 🥜",
    "Silence over music 🤫",
    "Online friends > real friends 💻",
    "Sleeping with AC on max ❄️",
    "Skipping ads 📺",
    "Late night snacks 🌙🍟",
    "Singing alone in the car 🎤",
    "Living in a small town 🏘️",
]


def e(eid: int, fb: str) -> str:
    return f"<emoji id={eid}>{fb}</emoji>"


# ════════════════════════════════════════════════════════════
#  ⚡  TAP RACE
# ════════════════════════════════════════════════════════════

@app.on_message(filters.command(["taprace", "tapnow", "tapgame"]) & filters.group & ~BANNED_USERS)
async def cmd_tap_race(client, message: Message):
    chat_id = message.chat.id
    if chat_id in _tap_games:
        return await message.reply_text("⚡ A Tap Race is already running!")

    _tap_games[chat_id] = {"phase": "countdown", "winner": None, "start_time": None}

    msg = await message.reply_text(
        "⚡ <b>TAP RACE — GET READY!</b>\n\n"
        "🟡 Starting in <b>3 seconds...</b>\n\n"
        "<i>First one to tap the button wins coins!</i>"
    )
    _tap_games[chat_id]["msg"] = msg

    await asyncio.sleep(3)

    if chat_id not in _tap_games:
        return  # cancelled

    _tap_games[chat_id]["phase"] = "active"
    _tap_games[chat_id]["start_time"] = time.time()

    try:
        await msg.edit_text(
            "⚡ <b>TAP NOW! TAP NOW! TAP NOW!</b> 🎯\n\n"
            "👇 <b>FIRST TO TAP WINS!</b> 👇",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("⚡  T A P  N O W !  ⚡", callback_data=f"taprace_tap_{chat_id}")
            ]])
        )
    except Exception:
        _tap_games.pop(chat_id, None)
        return

    # Auto-expire after 30 seconds
    async def expire():
        await asyncio.sleep(30)
        game = _tap_games.pop(chat_id, None)
        if game and game["winner"] is None:
            try:
                await msg.edit_text("⚡ <b>Tap Race expired!</b> Nobody was fast enough 😴")
            except Exception:
                pass
    asyncio.get_event_loop().create_task(expire())


@app.on_callback_query(filters.regex(r"^taprace_tap_") & ~BANNED_USERS)
async def tap_race_cb(client, cb: CallbackQuery):
    chat_id = int(cb.data.split("_")[2])
    game = _tap_games.get(chat_id)

    if not game or game["phase"] != "active":
        return await cb.answer("⚡ Too slow! The race is over.", show_alert=True)

    if game.get("winner"):
        return await cb.answer("😅 Someone already won!", show_alert=True)

    # First tap wins — atomic claim
    game["winner"] = cb.from_user.id
    game["phase"] = "done"
    _tap_games.pop(chat_id, None)

    elapsed = round(time.time() - game["start_time"], 2)
    winner_name = cb.from_user.first_name

    await _add_coins(cb.from_user.id, cb.from_user.first_name, TAP_WIN_COINS)
    coins_now = await _get_coins(cb.from_user.id)

    await cb.answer(f"⚡ YOU WON! +{TAP_WIN_COINS} coins!", show_alert=True)
    try:
        await cb.message.edit_text(
            f"⚡ <b>TAP RACE RESULT!</b>\n\n"
            f"🏆 Winner: <b>{winner_name}</b>\n"
            f"⏱ Speed: <b>{elapsed}s</b>\n"
            f"💰 Reward: <b>+{TAP_WIN_COINS} coins</b>\n"
            f"💳 Balance: <b>{coins_now} coins</b>\n\n"
            f"<i>Play again with /taprace</i>"
        )
    except Exception:
        pass


# ════════════════════════════════════════════════════════════
#  🎰  SLOT MACHINE
# ════════════════════════════════════════════════════════════

def _spin_reels():
    return [random.choice(SLOT_REELS) for _ in range(3)]


def _slot_result(reels):
    if reels[0] == reels[1] == reels[2]:
        return SLOT_JACKPOT, "🎰 JACKPOT!! All 3 match!"
    if reels[0] == reels[1] or reels[1] == reels[2] or reels[0] == reels[2]:
        return SLOT_TWO_MATCH, "✨ Two match! Nice!"
    return SLOT_NO_MATCH, "😔 No match this time."


def _slot_markup(chat_id):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🎰  S P I N !  🎰", callback_data=f"slot_spin_{chat_id}")
    ]])


@app.on_message(filters.command(["slots", "slotmachine", "spin"]) & filters.group & ~BANNED_USERS)
async def cmd_slots(client, message: Message):
    chat_id = message.chat.id
    if chat_id in _slot_games:
        return await message.reply_text("🎰 A Slot game is already running! Click SPIN to join.")

    _slot_games[chat_id] = {
        "players": {},
        "start_time": time.time(),
        "results": [],
    }

    msg = await message.reply_text(
        "🎰 <b>SLOT MACHINE!</b>\n\n"
        f"💎 Jackpot (3 match): <b>+{SLOT_JACKPOT} coins</b>\n"
        f"✨ Two match: <b>+{SLOT_TWO_MATCH} coins</b>\n"
        f"😔 No match: <b>+0 coins</b>\n\n"
        "👇 Tap SPIN to play! Everyone gets one spin.",
        reply_markup=_slot_markup(chat_id),
    )
    _slot_games[chat_id]["msg"] = msg

    # Auto-close after 60s
    async def close_slots():
        await asyncio.sleep(60)
        game = _slot_games.pop(chat_id, None)
        if not game:
            return
        results = game.get("results", [])
        if not results:
            try:
                await msg.edit_text("🎰 Slot Machine closed — nobody played!", reply_markup=None)
            except Exception:
                pass
            return
        summary = "\n".join(results[-8:])  # last 8 results
        try:
            await msg.edit_text(
                f"🎰 <b>SLOT MACHINE CLOSED!</b>\n\n{summary}\n\n<i>Play again with /slots</i>",
                reply_markup=None,
            )
        except Exception:
            pass

    asyncio.get_event_loop().create_task(close_slots())


@app.on_callback_query(filters.regex(r"^slot_spin_") & ~BANNED_USERS)
async def slot_spin_cb(client, cb: CallbackQuery):
    chat_id = int(cb.data.split("_")[2])
    game = _slot_games.get(chat_id)

    if not game:
        return await cb.answer("🎰 This slot game is over.", show_alert=True)

    user_id = cb.from_user.id
    if user_id in game["players"]:
        return await cb.answer("😅 You already spun! Wait for the next game.", show_alert=True)

    game["players"][user_id] = True

    reels = _spin_reels()
    coins, verdict = _slot_result(reels)

    if coins > 0:
        await _add_coins(user_id, cb.from_user.first_name, coins)

    display = " ".join(reels)
    name = cb.from_user.first_name
    result_line = f"• <b>{name}</b>: {display} — {verdict} (+{coins}c)"
    game["results"].append(result_line)

    await cb.answer(f"{display}  {verdict}  +{coins} coins!", show_alert=True)

    # Update message to show latest result
    recent = "\n".join(game["results"][-5:])
    try:
        await cb.message.edit_text(
            f"🎰 <b>SLOT MACHINE</b> — tap to play!\n\n"
            f"{recent}\n\n"
            f"💎 3-match = +{SLOT_JACKPOT}c  ✨ 2-match = +{SLOT_TWO_MATCH}c",
            reply_markup=_slot_markup(chat_id),
        )
    except Exception:
        pass


# ════════════════════════════════════════════════════════════
#  🔥  HOT OR NOT
# ════════════════════════════════════════════════════════════

def _hot_markup(chat_id):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🔥  HOT", callback_data=f"hot_vote_{chat_id}_hot"),
        InlineKeyboardButton("❄️  NOT", callback_data=f"hot_vote_{chat_id}_not"),
    ]])


def _hot_bar(hot: int, not_: int) -> str:
    total = hot + not_
    if total == 0:
        return "🔥 0%  |  ❄️ 0%"
    hp = round(hot / total * 100)
    np = 100 - hp
    hb = "█" * (hp // 10)
    nb = "█" * (np // 10)
    return f"🔥 {hp}% {hb}  |  {nb} {np}% ❄️"


@app.on_message(filters.command(["hotvote", "hotnot", "hotornot"]) & filters.group & ~BANNED_USERS)
async def cmd_hot_vote(client, message: Message):
    chat_id = message.chat.id
    if chat_id in _hot_games:
        return await message.reply_text("🔥 A Hot or Not vote is already running!")

    topic = random.choice(HOT_TOPICS)
    _hot_games[chat_id] = {
        "topic": topic,
        "votes": {},
        "start_time": time.time(),
    }

    msg = await message.reply_text(
        f"🔥 <b>HOT OR NOT?</b>\n\n"
        f"📢 Topic: <b>{topic}</b>\n\n"
        f"{_hot_bar(0, 0)}\n"
        f"<i>Vote closes in 30 seconds!</i>",
        reply_markup=_hot_markup(chat_id),
    )
    _hot_games[chat_id]["msg"] = msg

    # Close after 30s and reward majority
    async def close_vote():
        await asyncio.sleep(30)
        game = _hot_games.pop(chat_id, None)
        if not game:
            return

        votes = game["votes"]
        hot_voters = [uid for uid, v in votes.items() if v == "hot"]
        not_voters = [uid for uid, v in votes.items() if v == "not"]
        hot_count = len(hot_voters)
        not_count = len(not_voters)

        if hot_count == not_count:
            result_text = "🤝 <b>It's a TIE!</b> No coins awarded."
        else:
            if hot_count > not_count:
                winners = hot_voters
                side_emoji, side_label = "🔥", "HOT"
            else:
                winners = not_voters
                side_emoji, side_label = "❄️", "NOT"

            for uid in winners:
                await _add_coins(uid, str(uid), HOT_WIN_COINS)

            result_text = (
                f"{side_emoji} <b>{side_label} wins!</b>\n"
                f"🏆 {len(winners)} voter(s) each won <b>+{HOT_WIN_COINS} coins</b>!"
            )

        bar = _hot_bar(hot_count, not_count)
        try:
            await msg.edit_text(
                f"🔥 <b>HOT OR NOT — RESULTS!</b>\n\n"
                f"📢 Topic: <b>{game['topic']}</b>\n\n"
                f"{bar}\n"
                f"🔥 Hot: <b>{hot_count}</b>  |  ❄️ Not: <b>{not_count}</b>\n\n"
                f"{result_text}\n\n"
                f"<i>Play again with /hotvote</i>",
                reply_markup=None,
            )
        except Exception:
            pass

    asyncio.get_event_loop().create_task(close_vote())


@app.on_callback_query(filters.regex(r"^hot_vote_") & ~BANNED_USERS)
async def hot_vote_cb(client, cb: CallbackQuery):
    parts = cb.data.split("_")
    chat_id = int(parts[2])
    choice = parts[3]  # "hot" or "not"

    game = _hot_games.get(chat_id)
    if not game:
        return await cb.answer("🔥 This vote is already closed.", show_alert=True)

    user_id = cb.from_user.id
    prev = game["votes"].get(user_id)

    if prev == choice:
        return await cb.answer(
            f"{'🔥 HOT' if choice == 'hot' else '❄️ NOT'} already recorded!", show_alert=False
        )

    game["votes"][user_id] = choice

    hot_count = sum(1 for v in game["votes"].values() if v == "hot")
    not_count = sum(1 for v in game["votes"].values() if v == "not")

    label = "🔥 HOT" if choice == "hot" else "❄️ NOT"
    await cb.answer(f"{label} vote recorded!", show_alert=False)

    try:
        await cb.message.edit_text(
            f"🔥 <b>HOT OR NOT?</b>\n\n"
            f"📢 Topic: <b>{game['topic']}</b>\n\n"
            f"{_hot_bar(hot_count, not_count)}\n"
            f"🔥 {hot_count}  |  ❄️ {not_count}\n\n"
            f"<i>Vote closes in 30 seconds!</i>",
            reply_markup=_hot_markup(chat_id),
        )
    except Exception:
        pass


# ═════════════ chatbot.py (Alisa) ═════════════
app = _AppGate(bot, HAS_DB)
# -----------------------------------------------
# 🔸 StrangerMusic Project — MongoDB ChatBot (No External API)
# 🔹 Keyword-trained auto-reply system, fully stored & matched in MongoDB
# -----------------------------------------------
import re
from pyrogram import filters
from pyrogram.types import Message
InlineKeyboardButton, ButtonStyle = _AliIKB, _AliStyle

chatbot_settings = mongodb.chatbot_settings
chatbot_replies = mongodb.chatbot_replies

_E_ON = 6073371665381724173     # 🥰 emoji_2e47b
_E_OFF = 6073598306510967017    # 🐈 emoji_2e47b
_E_LEARN = 6073117703965511893  # 💐 emoji_2e47b
_E_ERR = 5978715546865112655    # 🚩


def e(eid, fb):
    return f"<emoji id={eid}>{fb}</emoji>"


CB_HELP = f"""
{e(_E_LEARN,'💐')} <b>ChatBot — Command List</b>

A simple auto-reply chatbot that learns from your group, powered entirely by MongoDB. No external AI API is used.

• <code>/chatbot on</code> — enable auto-replies in this chat
• <code>/chatbot off</code> — disable auto-replies in this chat
• <code>/teach &lt;keyword&gt; | &lt;reply&gt;</code> — teach the bot a new reply (admin only)
• <code>/unlearn &lt;keyword&gt;</code> — remove a taught reply (admin only)
• <code>/learned</code> — list everything the bot has learned in this chat
"""


async def is_chatbot_enabled(chat_id: int) -> bool:
    doc = await chatbot_settings.find_one({"chat_id": chat_id})
    return bool(doc and doc.get("enabled"))


async def set_chatbot_enabled(chat_id: int, enabled: bool):
    await chatbot_settings.update_one({"chat_id": chat_id}, {"$set": {"enabled": enabled}}, upsert=True)


async def is_admin(client, message: Message) -> bool:
    if message.sender_chat and message.sender_chat.id == message.chat.id:
        return True
    if not message.from_user:
        return False
    user_id = message.from_user.id
    try:
        if user_id in SUDO or str(user_id) == str(OWNER_ID):
            return True
    except Exception:
        pass
    try:
        member = await client.get_chat_member(message.chat.id, user_id)
        return getattr(member.status, "name", str(member.status)).lower() in ("administrator", "owner", "creator")
    except Exception:
        return False


@app.on_message(filters.command("chatbothelp") & ~BANNED_USERS)
async def chatbot_help_cmd(client, message: Message):
    await message.reply_text(CB_HELP)


@app.on_message(filters.command("chatbot") & filters.group & ~BANNED_USERS)
async def chatbot_toggle_cmd(client, message: Message):
    if len(message.command) != 2 or message.command[1].lower() not in ("on", "off"):
        state = await is_chatbot_enabled(message.chat.id)
        status = f"{e(_E_ON,'🥰')} <b>ON</b>" if state else f"{e(_E_OFF,'🐈')} <b>OFF</b>"
        return await message.reply_text(
            f"{e(_E_LEARN,'💐')} <b>ChatBot status:</b> {status}\n\nUsage: <code>/chatbot on</code> or <code>/chatbot off</code>"
        )
    if not await is_admin(client, message):
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Only group admins can toggle the chatbot.")
    state = message.command[1].lower() == "on"
    await set_chatbot_enabled(message.chat.id, state)
    if state:
        await message.reply_text(f"{e(_E_ON,'🥰')} <b>ChatBot enabled</b> — I will now auto-reply to learned keywords in this chat.")
    else:
        await message.reply_text(f"{e(_E_OFF,'🐈')} <b>ChatBot disabled</b> for this chat.")


@app.on_message(filters.command("teach") & filters.group & ~BANNED_USERS)
async def teach_cmd(client, message: Message):
    if not await is_admin(client, message):
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Only group admins can teach the chatbot.")
    if len(message.command) < 2 or "|" not in message.text:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Usage: <code>/teach keyword | reply text</code>")
    raw = message.text.split(None, 1)[1]
    if "|" not in raw:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Usage: <code>/teach keyword | reply text</code>")
    keyword, reply = raw.split("|", 1)
    keyword = keyword.strip().lower()
    reply = reply.strip()
    if not keyword or not reply:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Both keyword and reply are required.")
    await chatbot_replies.update_one(
        {"chat_id": message.chat.id, "keyword": keyword},
        {"$set": {"reply": reply}},
        upsert=True,
    )
    await message.reply_text(f"{e(_E_LEARN,'💐')} Learned! When someone says <b>{keyword}</b>, I'll reply with that text.")


@app.on_message(filters.command("unlearn") & filters.group & ~BANNED_USERS)
async def unlearn_cmd(client, message: Message):
    if not await is_admin(client, message):
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Only group admins can do this.")
    if len(message.command) < 2:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Usage: <code>/unlearn keyword</code>")
    keyword = message.text.split(None, 1)[1].strip().lower()
    result = await chatbot_replies.delete_one({"chat_id": message.chat.id, "keyword": keyword})
    if result.deleted_count:
        await message.reply_text(f"{e(_E_ON,'🥰')} Forgot the reply for <b>{keyword}</b>.")
    else:
        await message.reply_text(f"{e(_E_ERR,'🚩')} No learned reply found for that keyword.")


@app.on_message(filters.command("learned") & filters.group & ~BANNED_USERS)
async def learned_cmd(client, message: Message):
    cursor = chatbot_replies.find({"chat_id": message.chat.id}).limit(50)
    keywords = [doc["keyword"] async for doc in cursor]
    if not keywords:
        return await message.reply_text("I haven't learned anything in this chat yet. Teach me with /teach.")
    text = f"{e(_E_LEARN,'💐')} <b>Learned keywords in this chat:</b>\n\n" + ", ".join(f"<code>{k}</code>" for k in keywords)
    await message.reply_text(text)


@app.on_message(filters.group & filters.text & ~filters.bot & ~filters.command(["teach", "unlearn", "learned", "chatbot"]) & ~BANNED_USERS, group=20)
async def chatbot_auto_reply(client, message: Message):
    if not message.text or message.text.startswith("/"):
        return
    if not await is_chatbot_enabled(message.chat.id):
        return
    text = message.text.strip().lower()
    text_clean = re.sub(r"[^\w\s]", "", text)

    doc = await chatbot_replies.find_one({"chat_id": message.chat.id, "keyword": text})
    if not doc:
        doc = await chatbot_replies.find_one({"chat_id": message.chat.id, "keyword": text_clean})
    if not doc:
        cursor = chatbot_replies.find({"chat_id": message.chat.id})
        async for candidate in cursor:
            if candidate["keyword"] in text_clean.split() or candidate["keyword"] in text_clean:
                doc = candidate
                break
    if doc:
        try:
            await message.reply_text(doc["reply"])
        except Exception:
            pass


# ═════════════ github_manager.py (Alisa) ═════════════
app = _AppGate(bot, HAS_DB)
# -----------------------------------------------
# 🔸 StrangerMusic Project — GitHub Management
# 🔹 Convert public repos to ZIP, push ZIPs to a repo, and manage repos
# 🔹 Uses the GitHub REST API only (no third-party GitHub library)
# -----------------------------------------------
import os
import io
import base64
import shutil
import zipfile
try:
    import aiohttp
except ImportError:
    aiohttp = None
from pyrogram import filters
from pyrogram.types import Message
InlineKeyboardButton, ButtonStyle = _AliIKB, _AliStyle

gh_tokens_db = mongodb.github_tokens

GITHUB_API = "https://api.github.com"

_E_OK = 5208748315805499400     # ✅ AttractivePack
_E_CAL = 5188168541920065191    # 🗓 Monochrome_Black_Style
_E_ERR = 5978715546865112655    # 🚩 ll_MR_DEVIL_KING
_E_GIFT = 5190811712038661224   # 🎁 Monochrome_Black_Style


def e(eid, fb):
    return f"<emoji id={eid}>{fb}</emoji>"


async def get_token(user_id: int):
    doc = await gh_tokens_db.find_one({"user_id": user_id})
    return doc["token"] if doc else None


async def save_token(user_id: int, token: str):
    await gh_tokens_db.update_one({"user_id": user_id}, {"$set": {"token": token}}, upsert=True)


async def remove_token(user_id: int):
    await gh_tokens_db.delete_one({"user_id": user_id})


def parse_repo(text: str):
    text = text.strip()
    if text.startswith("http"):
        text = text.rstrip("/")
        text = text.split("github.com/")[-1]
    parts = [p for p in text.split("/") if p]
    if len(parts) >= 2:
        return parts[0], parts[1]
    return None, None


GH_HELP = f"""
{e(_E_CAL,'🗓')} <b>GitHub Management — Command List</b>

<b>Setup (do this in DM, keep your token private)</b>
• <code>/setghtoken &lt;token&gt;</code> — save your GitHub personal access token
• <code>/mytoken</code> — check if a token is saved
• <code>/removetoken</code> — remove your saved token

<b>Repo → ZIP</b>
• <code>/repo2zip &lt;owner/repo or url&gt; [branch]</code> — download any public repo as a ZIP file

<b>Push ZIP → Repo</b>
• Reply to a .zip file with <code>/pushzip &lt;owner/repo&gt; [branch]</code> — extracts the zip and pushes every file to your repo (needs a saved token with repo scope)

<b>Manage Repos</b>
• <code>/myrepos</code> — list your repositories
• <code>/creategh &lt;name&gt; [private|public]</code> — create a new repository
• <code>/ghinfo &lt;owner/repo&gt;</code> — get repo info
• <code>/ghfiles &lt;owner/repo&gt; [path]</code> — list files/folders in a repo path
• <code>/ghfilecontent &lt;owner/repo&gt; &lt;path&gt;</code> — preview a file's content directly from a repo
• <code>/delghfile &lt;owner/repo&gt; &lt;path&gt;</code> — delete a single file from a repo
• <code>/delgh &lt;owner/repo&gt;</code> — permanently delete a repository (irreversible)
"""


def _auth_headers(token: str = None):
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


@app.on_message(filters.command("ghhelp") & ~BANNED_USERS)
async def gh_help_cmd(client, message: Message):
    await message.reply_text(GH_HELP, disable_web_page_preview=True)


@app.on_message(filters.command("setghtoken") & ~BANNED_USERS)
async def set_gh_token(client, message: Message):
    # Hard-reject in group chats — token must never be exposed in group history
    if message.chat.id != message.from_user.id:
        return await message.reply_text(
            f"{e(_E_ERR,'🚩')} <b>ᴅᴍ ᴏɴʟʏ ᴄᴏᴍᴍᴀɴᴅ!</b>\n\n"
            f"ᴜsɪɴɢ /setghtoken ɪɴ ᴀ ɢʀᴏᴜᴘ ᴄᴏᴜʟᴅ ᴇxᴩᴏsᴇ ʏᴏᴜʀ ɢɪᴛʜᴜʙ ᴛᴏᴋᴇɴ.\n\n"
            f"👉 <a href='https://t.me/{app.username}?start=setghtoken'>ᴄʟɪᴄᴋ ʜᴇʀᴇ ᴛᴏ ᴏᴘᴇɴ ᴅᴍ →</a>",
            disable_web_page_preview=True,
        )
    if len(message.command) != 2:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Usage: <code>/setghtoken &lt;your_github_token&gt;</code>")
    token = message.command[1].strip()
    try:
        await message.delete()
    except Exception:
        pass
    mystic = await message.reply_text(f"{e(_E_CAL,'🗓')} Verifying your token with GitHub...")
    async with aiohttp.ClientSession() as session:
        async with session.get(f"{GITHUB_API}/user", headers=_auth_headers(token)) as resp:
            if resp.status != 200:
                return await mystic.edit_text(f"{e(_E_ERR,'🚩')} Invalid token — GitHub rejected it. Make sure you copied the full token correctly.")
            data = await resp.json()
    await save_token(message.from_user.id, token)
    await mystic.edit_text(f"{e(_E_OK,'✅')} Token saved for GitHub account <b>{data.get('login')}</b>.\n<i>Your message with the token has been deleted for safety.</i>")


@app.on_message(filters.command("mytoken") & ~BANNED_USERS)
async def my_token_cmd(client, message: Message):
    token = await get_token(message.from_user.id)
    if token:
        await message.reply_text(f"{e(_E_OK,'✅')} You have a GitHub token saved.")
    else:
        await message.reply_text(f"{e(_E_ERR,'🚩')} No token saved. Use <code>/setghtoken</code> in DM.")


@app.on_message(filters.command("removetoken") & ~BANNED_USERS)
async def remove_token_cmd(client, message: Message):
    await remove_token(message.from_user.id)
    await message.reply_text(f"{e(_E_OK,'✅')} Token removed.")


@app.on_message(filters.command("repo2zip") & ~BANNED_USERS)
async def repo2zip_cmd(client, message: Message):
    if len(message.command) < 2:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Usage: <code>/repo2zip owner/repo [branch]</code>")
    owner, repo = parse_repo(message.command[1])
    if not owner or not repo:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Could not parse the repo. Use <code>owner/repo</code> or a GitHub URL.")
    branch = message.command[2] if len(message.command) > 2 else None
    mystic = await message.reply_text(f"{e(_E_CAL,'🗓')} Fetching repo info...")

    token = await get_token(message.from_user.id)
    async with aiohttp.ClientSession() as session:
        if not branch:
            async with session.get(f"{GITHUB_API}/repos/{owner}/{repo}", headers=_auth_headers(token)) as resp:
                if resp.status != 200:
                    return await mystic.edit_text(f"{e(_E_ERR,'🚩')} Repo not found or private (need a token for private repos).")
                info = await resp.json()
                branch = info.get("default_branch", "main")

        await mystic.edit_text(f"{e(_E_CAL,'🗓')} Downloading <b>{owner}/{repo}</b> ({branch}) as ZIP...")
        zip_url = f"https://codeload.github.com/{owner}/{repo}/zip/refs/heads/{branch}"
        async with session.get(zip_url, headers=_auth_headers(token)) as resp:
            if resp.status != 200:
                return await mystic.edit_text(f"{e(_E_ERR,'🚩')} Failed to download ZIP (branch may not exist).")
            content = await resp.read()

    zip_path = f"downloads/{owner}_{repo}_{branch}.zip"
    os.makedirs("downloads", exist_ok=True)
    with open(zip_path, "wb") as f:
        f.write(content)

    await mystic.delete()
    await message.reply_document(
        zip_path,
        caption=f"{e(_E_OK,'✅')} <b>{owner}/{repo}</b> ({branch}) converted to ZIP.",
    )
    try:
        os.remove(zip_path)
    except Exception:
        pass


@app.on_message(filters.command("pushzip") & filters.reply & ~BANNED_USERS)
async def pushzip_cmd(client, message: Message):
    replied = message.reply_to_message
    if not replied or not replied.document or not replied.document.file_name.lower().endswith(".zip"):
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Reply to a .zip file with this command.")
    if len(message.command) < 2:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Usage: reply to a zip with <code>/pushzip owner/repo [branch]</code>")

    owner, repo = parse_repo(message.command[1])
    if not owner or not repo:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Could not parse the repo.")
    branch = message.command[2] if len(message.command) > 2 else "main"

    token = await get_token(message.from_user.id)
    if not token:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Save a GitHub token first with <code>/setghtoken</code> in DM.")

    mystic = await message.reply_text(f"{e(_E_CAL,'🗓')} Downloading your ZIP...")
    zip_path = f"downloads/push_{message.id}.zip"
    os.makedirs("downloads", exist_ok=True)
    extract_dir = f"downloads/push_{message.id}_extracted"
    try:
        await replied.download(zip_path)
        os.makedirs(extract_dir, exist_ok=True)
        with zipfile.ZipFile(zip_path, "r") as z:
            z.extractall(extract_dir)

        files_to_push = []
        for root, _, files in os.walk(extract_dir):
            for fn in files:
                full_path = os.path.join(root, fn)
                rel_path = os.path.relpath(full_path, extract_dir)
                files_to_push.append((full_path, rel_path))

        if not files_to_push:
            return await mystic.edit_text(f"{e(_E_ERR,'🚩')} The ZIP file is empty.")

        await mystic.edit_text(f"{e(_E_CAL,'🗓')} Pushing {len(files_to_push)} files to <b>{owner}/{repo}</b> ({branch})...")

        pushed, failed = 0, 0
        async with aiohttp.ClientSession() as session:
            for full_path, rel_path in files_to_push:
                rel_path_url = rel_path.replace(os.sep, "/")
                try:
                    with open(full_path, "rb") as f:
                        content_b64 = base64.b64encode(f.read()).decode()

                    sha = None
                    async with session.get(
                        f"{GITHUB_API}/repos/{owner}/{repo}/contents/{rel_path_url}",
                        headers=_auth_headers(token),
                        params={"ref": branch},
                    ) as resp:
                        if resp.status == 200:
                            existing = await resp.json()
                            sha = existing.get("sha")

                    payload = {
                        "message": f"Push {rel_path_url} via Music Bot GitHub Management",
                        "content": content_b64,
                        "branch": branch,
                    }
                    if sha:
                        payload["sha"] = sha

                    async with session.put(
                        f"{GITHUB_API}/repos/{owner}/{repo}/contents/{rel_path_url}",
                        headers=_auth_headers(token),
                        json=payload,
                    ) as resp:
                        if resp.status in (200, 201):
                            pushed += 1
                        else:
                            failed += 1
                except Exception:
                    failed += 1

        await mystic.edit_text(
            f"{e(_E_OK,'✅')} Push complete for <b>{owner}/{repo}</b> ({branch})\n"
            f"• Pushed: <b>{pushed}</b>\n• Failed: <b>{failed}</b>"
        )
    finally:
        for p in (zip_path,):
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
        if os.path.exists(extract_dir):
            shutil.rmtree(extract_dir, ignore_errors=True)


@app.on_message(filters.command("myrepos") & ~BANNED_USERS)
async def my_repos_cmd(client, message: Message):
    token = await get_token(message.from_user.id)
    if not token:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Save a GitHub token first with <code>/setghtoken</code> in DM.")
    async with aiohttp.ClientSession() as session:
        async with session.get(f"{GITHUB_API}/user/repos", headers=_auth_headers(token), params={"per_page": 20, "sort": "updated"}) as resp:
            if resp.status != 200:
                return await message.reply_text(f"{e(_E_ERR,'🚩')} Failed to fetch repos.")
            repos = await resp.json()
    if not repos:
        return await message.reply_text("You have no repositories yet.")
    text = f"{e(_E_CAL,'🗓')} <b>Your Repositories:</b>\n\n"
    for r in repos:
        vis = "🔒 Private" if r.get("private") else "🌐 Public"
        text += f"• <a href='{r['html_url']}'>{r['full_name']}</a> ({vis})\n"
    await message.reply_text(text, disable_web_page_preview=True)


@app.on_message(filters.command("creategh") & ~BANNED_USERS)
async def create_gh_cmd(client, message: Message):
    if len(message.command) < 2:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Usage: <code>/creategh name [private|public]</code>")
    token = await get_token(message.from_user.id)
    if not token:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Save a GitHub token first with <code>/setghtoken</code> in DM.")
    name = message.command[1]
    private = len(message.command) > 2 and message.command[2].lower() == "private"
    async with aiohttp.ClientSession() as session:
        async with session.post(
            f"{GITHUB_API}/user/repos",
            headers=_auth_headers(token),
            json={"name": name, "private": private},
        ) as resp:
            data = await resp.json()
            if resp.status not in (200, 201):
                return await message.reply_text(f"{e(_E_ERR,'🚩')} Failed: {data.get('message', 'unknown error')}")
    await message.reply_text(f"{e(_E_GIFT,'🎁')} Repository created: <a href='{data['html_url']}'>{data['full_name']}</a>", disable_web_page_preview=True)


@app.on_message(filters.command("ghinfo") & ~BANNED_USERS)
async def gh_info_cmd(client, message: Message):
    if len(message.command) < 2:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Usage: <code>/ghinfo owner/repo</code>")
    owner, repo = parse_repo(message.command[1])
    if not owner or not repo:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Could not parse the repo.")
    token = await get_token(message.from_user.id)
    async with aiohttp.ClientSession() as session:
        async with session.get(f"{GITHUB_API}/repos/{owner}/{repo}", headers=_auth_headers(token)) as resp:
            if resp.status != 200:
                return await message.reply_text(f"{e(_E_ERR,'🚩')} Repo not found.")
            r = await resp.json()
    text = (
        f"{e(_E_CAL,'🗓')} <b>{r['full_name']}</b>\n\n"
        f"⭐ Stars: {r.get('stargazers_count', 0)}\n"
        f"🍴 Forks: {r.get('forks_count', 0)}\n"
        f"📝 Language: {r.get('language') or 'N/A'}\n"
        f"🌿 Default branch: {r.get('default_branch')}\n"
        f"🔗 <a href='{r['html_url']}'>Open on GitHub</a>"
    )
    await message.reply_text(text, disable_web_page_preview=True)


@app.on_message(filters.command("ghfiles") & ~BANNED_USERS)
async def gh_files_cmd(client, message: Message):
    if len(message.command) < 2:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Usage: <code>/ghfiles owner/repo [path]</code>")
    owner, repo = parse_repo(message.command[1])
    if not owner or not repo:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Could not parse the repo.")
    path = message.command[2] if len(message.command) > 2 else ""
    token = await get_token(message.from_user.id)
    async with aiohttp.ClientSession() as session:
        async with session.get(f"{GITHUB_API}/repos/{owner}/{repo}/contents/{path}", headers=_auth_headers(token)) as resp:
            if resp.status != 200:
                return await message.reply_text(f"{e(_E_ERR,'🚩')} Path not found.")
            items = await resp.json()
    if isinstance(items, dict):
        return await message.reply_text(f"{e(_E_OK,'✅')} That path is a file, not a folder.")
    text = f"{e(_E_CAL,'🗓')} <b>{owner}/{repo}/{path}</b>\n\n"
    for item in items:
        icon = "📁" if item["type"] == "dir" else "📄"
        text += f"{icon} {item['name']}\n"
    await message.reply_text(text or "Empty folder.")


@app.on_message(filters.command("ghfilecontent") & ~BANNED_USERS)
async def gh_file_content_cmd(client, message: Message):
    if len(message.command) < 3:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Usage: <code>/ghfilecontent owner/repo path/to/file</code>")
    owner, repo = parse_repo(message.command[1])
    if not owner or not repo:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Could not parse the repo.")
    path = message.command[2]
    token = await get_token(message.from_user.id)
    async with aiohttp.ClientSession() as session:
        async with session.get(
            f"{GITHUB_API}/repos/{owner}/{repo}/contents/{path}",
            headers=_auth_headers(token),
        ) as resp:
            if resp.status != 200:
                return await message.reply_text(f"{e(_E_ERR,'🚩')} File not found.")
            data = await resp.json()

    if isinstance(data, list):
        return await message.reply_text(f"{e(_E_ERR,'🚩')} That path is a folder, not a file. Use <code>/ghfiles</code> instead.")
    if data.get("encoding") != "base64":
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Cannot preview this file's content.")

    try:
        raw = base64.b64decode(data["content"]).decode("utf-8", errors="replace")
    except Exception:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} File appears to be binary and can't be previewed as text.")

    size = data.get("size", 0)
    if size > 3500 or len(raw) > 3500:
        preview = raw[:3500]
        text = (
            f"{e(_E_CAL,'🗓')} <b>{owner}/{repo}/{path}</b> ({size} bytes, truncated)\n\n"
            f"<pre>{preview}</pre>"
        )
    else:
        text = f"{e(_E_CAL,'🗓')} <b>{owner}/{repo}/{path}</b> ({size} bytes)\n\n<pre>{raw}</pre>"

    try:
        await message.reply_text(text)
    except Exception:
        file_path = f"downloads/preview_{message.id}.txt"
        os.makedirs("downloads", exist_ok=True)
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(raw)
        await message.reply_document(file_path, caption=f"{e(_E_OK,'✅')} <b>{owner}/{repo}/{path}</b>")
        os.remove(file_path)


@app.on_message(filters.command("delghfile") & ~BANNED_USERS)
async def del_gh_file_cmd(client, message: Message):
    if len(message.command) < 3:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Usage: <code>/delghfile owner/repo path/to/file</code>")
    owner, repo = parse_repo(message.command[1])
    path = message.command[2]
    token = await get_token(message.from_user.id)
    if not token:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Save a GitHub token first with <code>/setghtoken</code> in DM.")
    async with aiohttp.ClientSession() as session:
        async with session.get(f"{GITHUB_API}/repos/{owner}/{repo}/contents/{path}", headers=_auth_headers(token)) as resp:
            if resp.status != 200:
                return await message.reply_text(f"{e(_E_ERR,'🚩')} File not found.")
            data = await resp.json()
        async with session.delete(
            f"{GITHUB_API}/repos/{owner}/{repo}/contents/{path}",
            headers=_auth_headers(token),
            json={"message": f"Delete {path} via Music Bot", "sha": data["sha"]},
        ) as resp:
            if resp.status not in (200, 201):
                return await message.reply_text(f"{e(_E_ERR,'🚩')} Failed to delete file.")
    await message.reply_text(f"{e(_E_OK,'✅')} Deleted <code>{path}</code> from <b>{owner}/{repo}</b>.")


@app.on_message(filters.command("delgh") & ~BANNED_USERS)
async def delete_repo_cmd(client, message: Message):
    if len(message.command) < 2:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Usage: <code>/delgh owner/repo</code>")
    owner, repo = parse_repo(message.command[1])
    token = await get_token(message.from_user.id)
    if not token:
        return await message.reply_text(f"{e(_E_ERR,'🚩')} Save a GitHub token first with <code>/setghtoken</code> in DM.")
    async with aiohttp.ClientSession() as session:
        async with session.delete(f"{GITHUB_API}/repos/{owner}/{repo}", headers=_auth_headers(token)) as resp:
            if resp.status != 204:
                return await message.reply_text(f"{e(_E_ERR,'🚩')} Failed to delete (check token has 'delete_repo' scope).")
    await message.reply_text(f"{e(_E_OK,'✅')} Repository <b>{owner}/{repo}</b> deleted.")


# ═════════════ chatfight.py (Alisa) ═════════════
app = _AppGate(bot, HAS_DB)
# -----------------------------------------------
# 🔸 StrangerMusic Project — ChatFight Mini-Games
# 🔹 Word / Emoji / Flag guessing games with MongoDB leaderboard
# 🔹 Adapted from SUDEEPBOTS chatfight.py for SHUKLAMUSIC
# -----------------------------------------------
import time
import asyncio
import os
import random
try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    Image = ImageDraw = ImageFont = None
from pyrogram import filters
from pyrogram.enums import ButtonStyle
from pyrogram.types import Message, InlineKeyboardButton, InlineKeyboardMarkup

InlineKeyboardButton, ButtonStyle = _AliIKB, _AliStyle

game_db = mongodb["wordgame_leaderboard"]

last_message_time = {}
active_games = {}
user_cooldowns = {}
INACTIVITY_LIMIT = 300
PENALTY_TIME = 60
_INACTIVITY_STARTED = False

TEMPLATE_PATH = "assets/template.jpg"
FONT_PATH = "assets/font.ttf"

# ── Premium emoji IDs used for ChatFight (ll_MR_DEVIL_KING_ll_by_fStikBot / PRISHU_BABU / emoji_2e47b packs) ──
_E_GIVEUP = 5978715546865112655   # 🚩
_E_WIN = 5978869985299142389      # 🦚
_E_CLAIM = 6269140848873574815    # ❤️
_E_TROPHY = 6271653280187684816   # 🌟
_E_TIMER = 6073598306510967017    # ⏱ (🐈 slot repurposed as timer accent)
_E_FUN = 6073371665381724173      # 🥰


def smallcaps(text):
    chars = {
        'a': 'ᴀ', 'b': 'ʙ', 'c': 'ᴄ', 'd': 'ᴅ', 'e': 'ᴇ', 'f': 'ғ', 'g': 'ɢ',
        'h': 'ʜ', 'i': 'ɪ', 'j': 'ᴊ', 'k': 'ᴋ', 'l': 'ʟ', 'm': 'ᴍ', 'n': 'ɴ',
        'o': 'ᴏ', 'p': 'ᴘ', 'q': 'ǫ', 'r': 'ʀ', 's': 's', 't': 'ᴛ', 'u': 'ᴜ',
        'v': 'ᴠ', 'w': 'ᴡ', 'x': 'x', 'y': 'ʏ', 'z': 'ᴢ',
    }
    return ''.join(chars.get(c.lower(), c) for c in str(text))


WARNING_MESSAGES = [
    f"⏱ {smallcaps('Time passes. Tick tock, tick tock...')}",
    f"⚠️ {smallcaps('Alarm: time is running out!!')}",
    f"🥱 {smallcaps('It is too quiet here... let us play a game!')}",
    f"👀 {smallcaps('Anyone there? Get ready to type...')}",
]

EMOJIS = ["🍏", "🍎", "🍐", "🍊", "🍋", "🍌", "🍉", "🍇", "🍓", "🫐", "🍈", "🍒", "🍑", "🥭", "🍍",
          "🥥", "🥝", "🍅", "🍆", "🥑", "🥦", "🥬", "🥒", "🌶", "🌽", "🥕", "🥔", "🍠", "🥐", "🥯",
          "🍞", "🥖", "🥨", "🧀", "🥚", "🍳", "🧈", "🥞", "🧇", "🥓", "🥩", "🍗", "🍖", "🌭", "🍔",
          "🍟", "🍕", "🥪", "🥙", "🌮", "🌯", "🥗", "🥘", "🥫", "🍝", "🍜", "🍲", "🍛", "🍣", "🍱",
          "🥟", "🍤", "🍙", "🍚", "🍘", "🍥", "🥮", "🍢"]

COUNTRIES = [
    {"name": "India", "code": "in"}, {"name": "USA", "code": "us"}, {"name": "Japan", "code": "jp"},
    {"name": "Brazil", "code": "br"}, {"name": "Canada", "code": "ca"}, {"name": "UK", "code": "gb"},
    {"name": "France", "code": "fr"}, {"name": "Germany", "code": "de"}, {"name": "Italy", "code": "it"},
    {"name": "Russia", "code": "ru"}, {"name": "China", "code": "cn"}, {"name": "Australia", "code": "au"},
    {"name": "Spain", "code": "es"}, {"name": "Mexico", "code": "mx"}, {"name": "South Korea", "code": "kr"},
]

WORD_BANK = [
    "BACTERIAL", "GAMUT", "PANDEMIC", "AESTHETIC", "RESONATE", "ILLUSION",
    "HORIZON", "DEVELOPER", "SYMPHONY", "GALAXY", "MYSTERY", "VOLCANO",
    "PARADOX", "FESTIVAL", "JOURNEY", "CRYSTAL", "PHOENIX", "WHISPER",
]


PURPLE_TOP = (88, 24, 138)
PURPLE_BOTTOM = (35, 8, 66)
BRAND_TEXT = "RADHA MUSIC"


def _purple_canvas(size=(800, 400)):
    img = Image.new("RGB", size, color=PURPLE_TOP)
    top = PURPLE_TOP
    bottom = PURPLE_BOTTOM
    for y in range(size[1]):
        ratio = y / size[1]
        r = int(top[0] + (bottom[0] - top[0]) * ratio)
        g = int(top[1] + (bottom[1] - top[1]) * ratio)
        b = int(top[2] + (bottom[2] - top[2]) * ratio)
        ImageDraw.Draw(img).line([(0, y), (size[0], y)], fill=(r, g, b))
    return img


def _ensure_template():
    if not os.path.exists(TEMPLATE_PATH):
        os.makedirs(os.path.dirname(TEMPLATE_PATH), exist_ok=True)
        _purple_canvas().save(TEMPLATE_PATH)


def _draw_branding(bg):
    draw = ImageDraw.Draw(bg)
    try:
        brand_font = ImageFont.truetype(FONT_PATH, 34)
    except Exception:
        brand_font = ImageFont.load_default()
    bbox = draw.textbbox((0, 0), BRAND_TEXT, font=brand_font)
    text_w = bbox[2] - bbox[0]
    draw.text(
        ((bg.size[0] - text_w) / 2, bg.size[1] - 55),
        BRAND_TEXT,
        fill=(255, 215, 0),
        font=brand_font,
    )
    draw.rectangle([(0, 0), (bg.size[0] - 1, bg.size[1] - 1)], outline=(255, 215, 0), width=4)
    return bg


def create_game_image(text):
    output_path = f"downloads/game_{random.randint(1000, 9999)}.jpg"
    os.makedirs("downloads", exist_ok=True)
    bg = _purple_canvas().convert("RGBA")
    draw = ImageDraw.Draw(bg)
    try:
        font = ImageFont.truetype(FONT_PATH, 65)
    except Exception:
        font = ImageFont.load_default()
    bbox = draw.textbbox((0, 0), text, font=font)
    text_w, text_h = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x, y = (bg.size[0] - text_w) / 2, ((bg.size[1] - text_h) / 2) - 30
    draw.text((x, y), text, fill="white", font=font)
    bg = _draw_branding(bg)
    bg = bg.convert("RGB")
    bg.save(output_path)
    return output_path


async def create_emoji_or_flag_image(identifier, is_flag=False):
    import aiohttp
    _ensure_template()
    output_path = f"downloads/game_{random.randint(1000, 9999)}.jpg"
    os.makedirs("downloads", exist_ok=True)
    if is_flag:
        url = f"https://flagcdn.com/256x192/{identifier}.png"
    else:
        hex_code = "-".join(f"{ord(c):x}" for c in identifier).replace("-fe0f", "")
        url = f"https://cdn.jsdelivr.net/gh/jdecked/twemoji@15.0.3/assets/72x72/{hex_code}.png"

    bg = _purple_canvas().convert("RGBA")
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status == 200:
                    img_bytes = await resp.read()
                    temp_name = f"downloads/temp_{random.randint(100, 999)}.png"
                    with open(temp_name, "wb") as f:
                        f.write(img_bytes)
                    img_layer = Image.open(temp_name).convert("RGBA")
                    if not is_flag:
                        img_layer = img_layer.resize((160, 160), Image.Resampling.LANCZOS)
                    bg.paste(
                        img_layer,
                        ((bg.size[0] - img_layer.size[0]) // 2, ((bg.size[1] - img_layer.size[1]) // 2) - 20),
                        img_layer,
                    )
                    os.remove(temp_name)
    except Exception:
        pass
    bg = _draw_branding(bg)
    bg = bg.convert("RGB")
    bg.save(output_path)
    return output_path


def _start_inactivity_loop():
    global _INACTIVITY_STARTED
    if not _INACTIVITY_STARTED:
        _INACTIVITY_STARTED = True
        asyncio.create_task(inactivity_checker_loop())


async def start_word_game(chat_id):
    try:
        original_word = random.choice(WORD_BANK)
        is_missing = random.choice([True, False])
        display_word = hide_letters(original_word) if is_missing else original_word

        img_path = create_game_image(display_word)
        caption = (
            f"⚡ **{smallcaps('Be the first to write the word shown in the photo!')}**\n\n"
            f"⏱ **{smallcaps('Time remaining: 10 minutes')}**"
        )

        markup = None
        if is_missing:
            markup = InlineKeyboardMarkup(
                [[InlineKeyboardButton(
                    text=f"🏳️ {smallcaps('Give Up')}",
                    callback_data=f"giveup_{chat_id}",
                    style=ButtonStyle.DANGER,
                    icon_custom_emoji_id=_E_GIVEUP,
                )]]
            )

        sent_msg = await app.send_photo(chat_id, photo=img_path, caption=caption, has_spoiler=True, reply_markup=markup)
        if os.path.exists(img_path):
            os.remove(img_path)
        active_games[chat_id] = {"type": "word", "answer": original_word, "start_time": time.time(), "message_id": sent_msg.id}
    except Exception:
        pass


def hide_letters(word):
    num_to_hide = max(1, len(word) // 2)
    indices_to_hide = random.sample(range(len(word)), num_to_hide)
    hidden_word = list(word)
    for i in indices_to_hide:
        hidden_word[i] = "_"
    return "".join(hidden_word)


async def start_emoji_game(chat_id):
    try:
        correct_emoji = random.choice(EMOJIS)
        options = random.sample([e for e in EMOJIS if e != correct_emoji], 11) + [correct_emoji]
        random.shuffle(options)

        img_path = await create_emoji_or_flag_image(correct_emoji, is_flag=False)
        caption = (
            f"👇 **{smallcaps('Identify the emoji in the photo and select it below!')}**\n\n"
            f"⏱ **{smallcaps('Time remaining: 10 minutes')}**"
        )

        rows, row = [], []
        for em in options:
            row.append(InlineKeyboardButton(text=em, callback_data=f"emg_{chat_id}_{em}", style=ButtonStyle.PRIMARY))
            if len(row) == 3:
                rows.append(row)
                row = []
        if row:
            rows.append(row)

        sent_msg = await app.send_photo(chat_id, photo=img_path, caption=caption, has_spoiler=True, reply_markup=InlineKeyboardMarkup(rows))
        if os.path.exists(img_path):
            os.remove(img_path)
        active_games[chat_id] = {"type": "emoji", "answer": correct_emoji, "start_time": time.time(), "message_id": sent_msg.id}
    except Exception:
        pass


async def start_flag_game(chat_id):
    try:
        correct_country = random.choice(COUNTRIES)
        options_pool = [c for c in COUNTRIES if c["code"] != correct_country["code"]]
        options = random.sample(options_pool, min(11, len(options_pool))) + [correct_country]
        random.shuffle(options)

        img_path = await create_emoji_or_flag_image(correct_country["code"], is_flag=True)
        caption = (
            f"🌍 **{smallcaps('Guess the country from its flag and select the correct option!')}**\n\n"
            f"⏱ **{smallcaps('Time remaining: 10 minutes')}**"
        )

        rows, row = [], []
        for c in options:
            row.append(InlineKeyboardButton(
                text=smallcaps(c["name"]),
                callback_data=f"flg_{chat_id}_{c['code']}",
                style=ButtonStyle.PRIMARY,
                icon_custom_emoji_id=_E_WIN,
            ))
            if len(row) == 2:
                rows.append(row)
                row = []
        if row:
            rows.append(row)

        sent_msg = await app.send_photo(chat_id, photo=img_path, caption=caption, has_spoiler=True, reply_markup=InlineKeyboardMarkup(rows))
        if os.path.exists(img_path):
            os.remove(img_path)
        active_games[chat_id] = {
            "type": "flag", "answer": correct_country["code"], "name": correct_country["name"],
            "start_time": time.time(), "message_id": sent_msg.id,
        }
    except Exception:
        pass


async def check_cooldown(user_id, callback_query):
    if user_id in user_cooldowns:
        time_passed = time.time() - user_cooldowns[user_id]
        if time_passed < PENALTY_TIME:
            wait_time = int(PENALTY_TIME - time_passed)
            await callback_query.answer(f"⏳ {smallcaps('Penalty active!')} {wait_time} {smallcaps('seconds remaining.')}", show_alert=True)
            return True
    return False


async def send_claim(client, chat_id, success_text):
    markup = InlineKeyboardMarkup(
        [[InlineKeyboardButton(
            text=f"💓 {smallcaps('Play More in DM')}",
            url=f"https://t.me/{app.username}?start=chatfight",
            style=ButtonStyle.SUCCESS,
            icon_custom_emoji_id=_E_CLAIM,
        )]]
    )
    await client.send_message(chat_id, success_text, reply_markup=markup)


@app.on_callback_query(filters.regex(r"^(emg|flg)_") & ~BANNED_USERS)
async def guess_game_callback(client, callback_query):
    user = callback_query.from_user
    if await check_cooldown(user.id, callback_query):
        return

    data = callback_query.data.split("_")
    game_type, chat_id, selected_option = data[0], int(data[1]), data[2]

    if chat_id not in active_games:
        return await callback_query.answer(smallcaps("Game ended or expired!"), show_alert=True)
    game_data = active_games[chat_id]

    if (game_type == "emg" and game_data.get("type") != "emoji") or (game_type == "flg" and game_data.get("type") != "flag"):
        return await callback_query.answer(smallcaps("Invalid game interaction!"), show_alert=True)

    if selected_option == game_data["answer"]:
        # Atomically remove the game so only the first correct clicker wins
        won_game = active_games.pop(chat_id, None)
        if won_game is None:
            # Game was claimed by someone else between the check and now
            return await callback_query.answer(
                f"😔 {smallcaps('Someone else claimed it first! Next game coming up...')}",
                show_alert=True
            )

        time_taken = round(time.time() - won_game["start_time"], 1)
        points_won = 3 if game_type == "emg" else 5
        game_name_str = "emoji" if game_type == "emg" else won_game.get("name", "flag")

        success_text = (
            f"🎉 **{smallcaps(f'The {game_name_str} was guessed correctly by')} {user.mention} "
            f"{smallcaps(f'in {time_taken} seconds!')}**\n*+{points_won} {smallcaps('coins')}*"
        )

        try:
            await callback_query.message.delete()
        except Exception:
            pass

        try:
            user_data = await game_db.find_one({"user_id": user.id})
            if user_data:
                await game_db.update_one(
                    {"user_id": user.id},
                    {"$set": {"points": user_data["points"] + points_won, "name": user.first_name}}
                )
            else:
                await game_db.insert_one({"user_id": user.id, "name": user.first_name, "points": points_won})
        except Exception:
            pass

        await callback_query.answer(f"✅ {smallcaps(f'Correct! +{points_won} coins!')}", show_alert=True)
        await send_claim(client, chat_id, success_text)
    else:
        user_cooldowns[user.id] = time.time()
        await callback_query.answer(f"❌ {smallcaps('Wrong answer! You have a 1-minute penalty.')}", show_alert=True)


@app.on_callback_query(filters.regex(r"^giveup_") & ~BANNED_USERS)
async def giveup_callback(client, callback_query):
    data = callback_query.data.split("_")
    chat_id = int(data[1])

    if chat_id not in active_games or active_games[chat_id].get("type") != "word":
        return await callback_query.answer(smallcaps("Game already ended!"), show_alert=True)

    correct_word = active_games[chat_id]["answer"]
    del active_games[chat_id]
    try:
        await callback_query.message.delete()
    except Exception:
        pass
    await client.send_message(
        chat_id,
        f"🏳️ **{smallcaps('Game Over!')}** {callback_query.from_user.mention} {smallcaps('gave up.')}\n\n"
        f"{smallcaps('The correct word was:')} **{correct_word}**",
    )


@app.on_message(filters.command(["wordgame", "cfword"]) & filters.group & ~BANNED_USERS)
async def cmd_word_game(client, message: Message):
    _start_inactivity_loop()
    if message.chat.id in active_games:
        return await message.reply_text(smallcaps("A game is already running in this chat!"))
    await start_word_game(message.chat.id)


@app.on_message(filters.command(["emojigame", "cfemoji"]) & filters.group & ~BANNED_USERS)
async def cmd_emoji_game(client, message: Message):
    _start_inactivity_loop()
    if message.chat.id in active_games:
        return await message.reply_text(smallcaps("A game is already running in this chat!"))
    await start_emoji_game(message.chat.id)


@app.on_message(filters.command(["flaggame", "cfflag"]) & filters.group & ~BANNED_USERS)
async def cmd_flag_game(client, message: Message):
    _start_inactivity_loop()
    if message.chat.id in active_games:
        return await message.reply_text(smallcaps("A game is already running in this chat!"))
    await start_flag_game(message.chat.id)


@app.on_message(filters.group & filters.text & ~filters.bot & ~BANNED_USERS, group=10)
async def chat_activity_tracker(client, message: Message):
    chat_id = message.chat.id
    if not message.from_user:
        return
    user_id = message.from_user.id
    last_message_time[chat_id] = time.time()

    if chat_id in active_games and active_games[chat_id].get("type") == "word" and message.text:
        correct_word = active_games[chat_id]["answer"]
        if message.text.strip().upper() == correct_word:
            time_taken = round(time.time() - active_games[chat_id]["start_time"], 1)
            del active_games[chat_id]
            try:
                await client.send_reaction(chat_id=chat_id, message_id=message.id, emoji="❤️")
            except Exception:
                pass

            user_data = await game_db.find_one({"user_id": user_id})
            if user_data:
                await game_db.update_one({"user_id": user_id}, {"$set": {"points": user_data["points"] + 15, "name": message.from_user.first_name}})
            else:
                await game_db.insert_one({"user_id": user_id, "name": message.from_user.first_name, "points": 15})

            msg = (
                f"⚡ **{smallcaps('How fast!')}** ({time_taken} {smallcaps('seconds')})\n"
                f"🎉 {message.from_user.mention} {smallcaps('guessed the word in record time!')}\n"
                f"{smallcaps('Correct Word:')} **{correct_word}**\n*+15 {smallcaps('in the global game ranking')}*"
            )
            await send_claim(client, chat_id, msg)


@app.on_message(filters.command(["wordleaderboard", "gametop", "cflb"]) & ~BANNED_USERS)
async def word_leaderboard(client, message: Message):
    top_users = game_db.find().sort("points", -1).limit(10)
    text = f"🏆 **{smallcaps('ChatFight Global Leaderboard')}** 🏆\n\n"
    count, has_users = 1, False
    async for user in top_users:
        has_users = True
        text += f"**{count}.** {smallcaps(user.get('name', 'Unknown User'))} - `{user['points']}` {smallcaps('points')}\n"
        count += 1
    if not has_users:
        text += smallcaps("No one has scored points yet! Start a game with /wordgame, /emojigame or /flaggame.")
    await message.reply_text(text)


async def inactivity_checker_loop():
    while True:
        await asyncio.sleep(60)
        current_time = time.time()
        for chat_id, game_data in list(active_games.items()):
            if (current_time - game_data["start_time"]) > 600:
                try:
                    await app.delete_messages(chat_id, game_data["message_id"])
                except Exception:
                    pass
                del active_games[chat_id]
                if chat_id in last_message_time:
                    del last_message_time[chat_id]

        for chat_id, last_time in list(last_message_time.items()):
            if (current_time - last_time) > INACTIVITY_LIMIT and chat_id not in active_games:
                try:
                    warning = await app.send_message(chat_id, random.choice(WARNING_MESSAGES))
                    await asyncio.sleep(3)
                    await warning.delete()
                    game_choice = random.choice(["word", "emoji", "flag"])
                    if game_choice == "word":
                        await start_word_game(chat_id)
                    elif game_choice == "emoji":
                        await start_emoji_game(chat_id)
                    else:
                        await start_flag_game(chat_id)
                except Exception:
                    pass


# =====================================================================
# 🏆 LEGENDARY GAME — Trivia Battle Royale (full-group multiplayer quiz)
# =====================================================================
trivia_db = mongodb["trivia_leaderboard"]
active_battles = {}

_E_JOIN = 6269140848873574815     # ❤️
_E_START = 5978869985299142389    # 🦚
_E_A = 6073371665381724173        # 🥰
_E_B = 6073598306510967017        # 🐈
_E_C = 6073117703965511893        # 💐
_E_D = 5978715546865112655        # 🚩
_E_CROWN = 6271653280187684816    # 🌟

TRIVIA_QUESTIONS = [
    ("Which planet is known as the Red Planet?", ["Venus", "Mars", "Jupiter", "Saturn"], 1),
    ("What is the capital of Japan?", ["Seoul", "Beijing", "Tokyo", "Bangkok"], 2),
    ("Who painted the Mona Lisa?", ["Van Gogh", "Picasso", "Da Vinci", "Monet"], 2),
    ("How many continents are there on Earth?", ["5", "6", "7", "8"], 2),
    ("What is the largest ocean on Earth?", ["Atlantic", "Indian", "Arctic", "Pacific"], 3),
    ("Which gas do plants absorb from the atmosphere?", ["Oxygen", "Carbon Dioxide", "Nitrogen", "Hydrogen"], 1),
    ("What is the fastest land animal?", ["Lion", "Cheetah", "Horse", "Leopard"], 1),
    ("Which country invented pizza?", ["France", "Spain", "Italy", "Greece"], 2),
    ("How many strings does a standard guitar have?", ["4", "5", "6", "7"], 2),
    ("What is the smallest prime number?", ["0", "1", "2", "3"], 2),
    ("Which language has the most native speakers worldwide?", ["English", "Spanish", "Mandarin", "Hindi"], 2),
    ("What is the currency of Japan?", ["Won", "Yuan", "Yen", "Ringgit"], 2),
    ("Which planet has the most moons?", ["Earth", "Mars", "Saturn", "Mercury"], 2),
    ("Who wrote Romeo and Juliet?", ["Dickens", "Shakespeare", "Tolstoy", "Homer"], 1),
    ("What is H2O commonly known as?", ["Salt", "Water", "Oxygen", "Hydrogen"], 1),
    ("Which animal is known as the King of the Jungle?", ["Tiger", "Elephant", "Lion", "Bear"], 2),
    ("What is the tallest mountain in the world?", ["K2", "Everest", "Kilimanjaro", "Denali"], 1),
    ("How many colors are there in a rainbow?", ["5", "6", "7", "8"], 2),
    ("Which sport uses a shuttlecock?", ["Tennis", "Badminton", "Squash", "Volleyball"], 1),
    ("What is the largest mammal on Earth?", ["Elephant", "Blue Whale", "Giraffe", "Rhino"], 1),
    ("Which country is home to the kangaroo?", ["South Africa", "India", "Australia", "Brazil"], 2),
    ("What is the chemical symbol for Gold?", ["Ag", "Au", "Gd", "Go"], 1),
    ("Which is the longest river in the world?", ["Amazon", "Nile", "Yangtze", "Mississippi"], 1),
    ("How many players are on a football (soccer) team on the field?", ["9", "10", "11", "12"], 2),
    ("What is the freezing point of water in Celsius?", ["-1", "0", "1", "32"], 1),
]


def battle_smallcaps(text):
    return smallcaps(text)


@app.on_message(filters.command(["triviabattle", "battle", "legendarygame"]) & filters.group & ~BANNED_USERS)
async def start_trivia_battle(client, message: Message):
    chat_id = message.chat.id
    if chat_id in active_battles:
        return await message.reply_text(f"⚔️ {battle_smallcaps('A Trivia Battle is already running in this chat!')}")

    active_battles[chat_id] = {"phase": "joining", "players": {}, "scores": {}, "round": 0}

    join_markup = InlineKeyboardMarkup(
        [[InlineKeyboardButton(
            text=f"⚔️ {battle_smallcaps('Join Battle')}",
            callback_data=f"battlejoin_{chat_id}",
            style=ButtonStyle.SUCCESS,
            icon_custom_emoji_id=_E_JOIN,
        )]]
    )
    intro = await message.reply_text(
        f"🏆 <b>{battle_smallcaps('Trivia Battle Royale')}</b> 🏆\n\n"
        f"{battle_smallcaps('Tap below to join the battle! 5 rounds of trivia, fastest correct answers win the most points.')}\n\n"
        f"⏳ {battle_smallcaps('Starting in 20 seconds...')}",
        reply_markup=join_markup,
    )
    active_battles[chat_id]["intro_msg"] = intro
    await asyncio.sleep(20)

    battle = active_battles.get(chat_id)
    if not battle:
        return
    if not battle["players"]:
        del active_battles[chat_id]
        return await intro.edit_text(f"😔 {battle_smallcaps('No one joined the battle. Try again with')} /triviabattle")

    battle["phase"] = "question"
    names = ", ".join(battle["players"].values())
    await intro.edit_text(
        f"⚔️ <b>{battle_smallcaps('Battle starting!')}</b>\n\n{battle_smallcaps('Fighters')}: {names}\n\n"
        f"{battle_smallcaps('Get ready for round 1!')}"
    )
    await asyncio.sleep(2)
    await run_trivia_round(client, chat_id)


@app.on_callback_query(filters.regex(r"^battlejoin_") & ~BANNED_USERS)
async def battle_join_callback(client, callback_query):
    chat_id = int(callback_query.data.split("_")[1])
    battle = active_battles.get(chat_id)
    if not battle or battle["phase"] != "joining":
        return await callback_query.answer(smallcaps("Joining window is closed!"), show_alert=True)
    user = callback_query.from_user
    if user.id in battle["players"]:
        return await callback_query.answer(smallcaps("You already joined!"), show_alert=True)
    battle["players"][user.id] = user.first_name
    battle["scores"][user.id] = 0
    await callback_query.answer(f"⚔️ {smallcaps('You joined the battle!')}", show_alert=True)


async def run_trivia_round(client, chat_id):
    battle = active_battles.get(chat_id)
    if not battle:
        return
    if battle["round"] >= 5:
        return await finish_trivia_battle(client, chat_id)

    battle["round"] += 1
    question, options, correct_idx = random.choice(TRIVIA_QUESTIONS)
    battle["current_answer"] = correct_idx
    battle["answered"] = {}
    battle["question_time"] = time.time()

    emoji_map = [_E_A, _E_B, _E_C, _E_D]
    letters = ["A", "B", "C", "D"]
    rows = []
    for idx, opt in enumerate(options):
        rows.append([InlineKeyboardButton(
            text=f"{letters[idx]}. {opt}",
            callback_data=f"battleans_{chat_id}_{idx}",
            style=[ButtonStyle.PRIMARY, ButtonStyle.SUCCESS, ButtonStyle.DANGER, ButtonStyle.PRIMARY][idx],
            icon_custom_emoji_id=emoji_map[idx],
        )])

    round_label = battle_smallcaps(f"Round {battle['round']}/5")
    msg = await app.send_message(
        chat_id,
        f"🏆 <b>{round_label}</b>\n\n❓ <b>{question}</b>\n\n"
        f"⏱ {battle_smallcaps('You have 15 seconds!')}",
        reply_markup=InlineKeyboardMarkup(rows),
    )
    battle["question_msg"] = msg
    await asyncio.sleep(15)

    battle = active_battles.get(chat_id)
    if not battle:
        return
    correct_option = options[correct_idx]
    winners = [uid for uid, ans in battle["answered"].items() if ans == correct_idx]
    for uid in winners:
        elapsed = battle["answered_time"].get(uid, 15)
        points = max(5, 15 - int(elapsed))
        battle["scores"][uid] = battle["scores"].get(uid, 0) + points

    if winners:
        winner_text = "\n".join(
            f"• {battle['players'].get(uid, 'Unknown')} (+{max(5, 15 - int(battle['answered_time'].get(uid, 15)))})"
            for uid in winners
        )
    else:
        winner_text = battle_smallcaps("No one answered correctly!")

    try:
        await msg.edit_text(
            f"✅ <b>{battle_smallcaps('Correct answer')}:</b> {correct_option}\n\n{winner_text}"
        )
    except Exception:
        pass

    await asyncio.sleep(3)
    await run_trivia_round(client, chat_id)


@app.on_callback_query(filters.regex(r"^battleans_") & ~BANNED_USERS)
async def battle_answer_callback(client, callback_query):
    parts = callback_query.data.split("_")
    chat_id, chosen_idx = int(parts[1]), int(parts[2])
    battle = active_battles.get(chat_id)
    user = callback_query.from_user

    if not battle or battle["phase"] != "question":
        return await callback_query.answer(smallcaps("No active round!"), show_alert=True)
    if user.id not in battle["players"]:
        return await callback_query.answer(smallcaps("You did not join this battle!"), show_alert=True)
    if user.id in battle["answered"]:
        return await callback_query.answer(smallcaps("You already answered!"), show_alert=True)

    battle["answered"][user.id] = chosen_idx
    battle.setdefault("answered_time", {})[user.id] = time.time() - battle["question_time"]
    await callback_query.answer(f"✅ {smallcaps('Answer locked in!')}")


async def finish_trivia_battle(client, chat_id):
    battle = active_battles.pop(chat_id, None)
    if not battle:
        return
    ranking = sorted(battle["scores"].items(), key=lambda x: x[1], reverse=True)
    if not ranking or ranking[0][1] == 0:
        return await app.send_message(chat_id, f"😔 {battle_smallcaps('Battle over — nobody scored any points!')}")

    text = f"🏆 <b>{battle_smallcaps('Trivia Battle Results')}</b> 🏆\n\n"
    medals = ["🥇", "🥈", "🥉"]
    for i, (uid, score) in enumerate(ranking[:5]):
        medal = medals[i] if i < 3 else f"{i + 1}."
        text += f"{medal} {battle['players'].get(uid, 'Unknown')} — <b>{score}</b> pts\n"

    winner_id, winner_score = ranking[0]
    if winner_score > 0:
        existing = await trivia_db.find_one({"user_id": winner_id})
        if existing:
            await trivia_db.update_one({"user_id": winner_id}, {"$set": {"points": existing["points"] + winner_score, "name": battle["players"][winner_id]}})
        else:
            await trivia_db.insert_one({"user_id": winner_id, "name": battle["players"][winner_id], "points": winner_score})

    text += f"\n👑 {battle_smallcaps('Champion')}: <b>{battle['players'].get(winner_id, 'Unknown')}</b>"
    await app.send_message(chat_id, text)


@app.on_message(filters.command(["triviatop", "battletop"]) & ~BANNED_USERS)
async def trivia_leaderboard(client, message: Message):
    top_users = trivia_db.find().sort("points", -1).limit(10)
    text = f"🏆 <b>{battle_smallcaps('Trivia Battle Global Leaderboard')}</b> 🏆\n\n"
    count, has_users = 1, False
    async for user in top_users:
        has_users = True
        text += f"<b>{count}.</b> {battle_smallcaps(user.get('name', 'Unknown'))} - <code>{user['points']}</code> pts\n"
        count += 1
    if not has_users:
        text += battle_smallcaps("No champions yet! Start a battle with /triviabattle")
    await message.reply_text(text)


app = bot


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
    bot.username, bot.id, bot.mention, bot.name = me.username, me.id, me.mention, me.first_name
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
