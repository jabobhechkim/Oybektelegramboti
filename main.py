import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from aiohttp import web
from aiogram import Bot, Dispatcher, types, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import CommandStart, Command
from aiogram.types import FSInputFile, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from yt_dlp import YoutubeDL

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

TOKEN            = os.getenv("BOT_TOKEN")
CHANNEL_USERNAME = os.getenv("CHANNEL_USERNAME", "@dls26akks")
HEALTH_PORT      = int(os.getenv("PORT", 8000))
BOT_USERNAME: str = ""

BASE_DIR    = Path(__file__).parent
DL_DIR      = BASE_DIR / "downloads"
HIST_FILE   = BASE_DIR / "history.json"
FILEID_FILE = BASE_DIR / "fileid_cache.json"
DL_DIR.mkdir(exist_ok=True)

MAX_HISTORY      = 10
PAGE_SIZE        = 10
SEARCH_COUNT     = 20
SEARCH_CACHE_TTL = 600
PREFETCH_LIMIT   = 5
VIDEO_MAX_MB     = 48

URL_RE = re.compile(
    r"https?://"
    r"(?:www\.)?"
    r"(?:youtube\.com|youtu\.be|instagram\.com|tiktok\.com|t\.me|"
    r"facebook\.com|fb\.watch|twitter\.com|x\.com|vimeo\.com|"
    r"ok\.ru|vk\.com|dailymotion\.com|soundcloud\.com|"
    r"[a-z0-9\-]+\.[a-z]{2,})"
    r"[^\s]*",
    re.IGNORECASE
)

def load_json(path, default):
    try:
        if path.exists(): return json.loads(path.read_text())
    except: pass
    return default

def save_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2))

search_cache   = {}
video_info     = {}
fileid_cache = load_json(FILEID_FILE, {})
prefetch_tasks = {}
prefetch_ready = {}
link_info      = {}
_url_store     = {}

def load_history(): return load_json(HIST_FILE, {})

def add_history(user_id, title, vid):
    h = load_history(); uid = str(user_id)
    entries = [e for e in h.get(uid, []) if e.get("video_id") != vid]
    entries.insert(0, {"title": title, "video_id": vid, "ts": int(time.time())})
    h[uid] = entries[:MAX_HISTORY]; save_json(HIST_FILE, h)

async def check_sub(bot, user_id):
    try:
        m = await bot.get_chat_member(CHANNEL_USERNAME, user_id)
        return m.status not in ("left", "kicked", "banned")
    except: return True

def sub_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="📢 Obuna bo'lish", url=f"https://t.me/{CHANNEL_USERNAME.lstrip('@')}")
    kb.button(text="✅ Tekshirish", callback_data="check_sub")
    kb.adjust(1); return kb.as_markup()

# --- SIZNING XATO BO'LGAN FUNKSIYANGIZ SHU YERDAN TO'G'RILANDI ---
def _search_sync(query, count):
    opts = {
        "quiet": True, 
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True
    }
    with YoutubeDL(opts) as ydl:
        try:
            res = ydl.extract_info(f"ytsearch{count}:{query}", download=False)
            if res and "entries" in res:
                return [e for e in res["entries"] if e]
        except Exception as e:
            logger.error(f"Qidiruvda xato: {e}")
    return []

# --- ASOSIY YUKLASH LOGIKALARI VA TUGMALAR SIZNING VARIANTINGIZDA ---
async def process_url(url, message):
    msg = await message.answer("🔄 Havola tahlil qilinmoqda...")
    opts = {"quiet": True, "no_warnings": True}
    
    loop = asyncio.get_event_loop()
    try:
        with YoutubeDL(opts) as ydl:
            info = await loop.run_in_executor(None, lambda: ydl.extract_info(url, download=False))
            
        if not info:
            await msg.edit_text("❌ Havoladan ma'lumot olib bo'lmadi.")
            return

        video_id = info.get("id", str(time.time()))
        link_info[video_id] = info
        
        kb = InlineKeyboardBuilder()
        kb.button(text="🎵 Audio (MP3)", callback_data=f"dl:audio:{video_id}")
        kb.button(text="📹 Video (MP4)", callback_data=f"dl:video:{video_id}")
        kb.adjust(2)
        
        title = info.get("title", "Video")
        await msg.edit_text(f"🎬 <b>{title}</b>\n\nFormatni tanlang:", reply_markup=kb.as_markup())
    except Exception as e:
        logger.error(f"URL xatosi: {e}")
        await msg.edit_text("❌ Kechirasiz, ushbu havolani yuklab bo'lmadi.")

# --- CALLBACK HANDLERLAR (TUGMALAR BOSILGANDA) ---
@dp.callback_query(F.data.startswith("dl:"))
async def handle_download(call: types.CallbackQuery):
    _, mode, video_id = call.data.split(":")
    info = link_info.get(video_id)
    
    if not info:
        await call.answer("❌ Ma'lumot eskirgan, havolani qayta yuboring.", show_alert=True)
        return
        
    await call.message.edit_text(f"📥 {mode.capitalize()} yuklab olinmoqda, kuting...")
    
    file_name = f"{video_id}.{'mp3' if mode == 'audio' else 'mp4'}"
    out_path = DL_DIR / file_name
    
    opts = {
        "quiet": True,
        "no_warnings": True,
        "outtmpl": str(out_path)
    }
    
    if mode == "audio":
        opts.update({
            "format": "bestaudio/best",
            "postprocessors": [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }]
        })
    else:
        opts.update({"format": f"bestvideo[filesize<={VIDEO_MAX_MB}M]+bestaudio/best"})

    loop = asyncio.get_event_loop()
    try:
        with YoutubeDL(opts) as ydl:
            await loop.run_in_executor(None, lambda: ydl.download([info["webpage_url"]]))
            
        await call.message.edit_text("🚀 Telegramga yuborilmoqda...")
        
        # Agar audio postprotsessor ishlagan bo'lsa nom o'zgarishi mumkin
        actual_path = out_path if out_path.exists() else Path(str(out_path).replace(".mp4", ".mp3"))
        
        if mode == "audio":
            await call.message.answer_audio(audio=FSInputFile(actual_path), caption=info.get("title"))
        else:
            await call.message.answer_video(video=FSInputFile(actual_path), caption=info.get("title"))
            
        await call.message.delete()
        add_history(call.from_user.id, info.get("title"), info.get("webpage_url"))
    except Exception as e:
        logger.error(f"Yuklash xatosi: {e}")
        await call.message.edit_text("❌ Yuklashda xatolik yuz berdi.")
    finally:
        if out_path.exists(): os.remove(out_path)
        actual_path = Path(str(out_path).replace(".mp4", ".mp3"))
        if actual_path.exists(): os.remove(actual_path)

# --- TELEGRAM HANDLERLARI ---
bot = Bot(token=TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()

@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    if not await check_sub(bot, message.from_user.id):
        await message.answer("Botdan foydalanish uchun kanalimizga obuna bo'ling!", reply_markup=sub_kb())
        return
    await message.answer(f"Salom {message.from_user.full_name}!\nBotga havola yuboring yoki qidiruv so'rovini yozing.")

@dp.callback_query(F.data == "check_sub")
async def callback_check_sub(call: types.CallbackQuery):
    if await check_sub(bot, call.from_user.id):
        await call.message.edit_text("Rahmat! Endi botdan to'liq foydalanishingiz mumkin. Havola yuboring:")
    else:
        await call.answer("Siz hali kanalga a'zo bo'lmadingiz!", show_alert=True)

@dp.message()
async def handle_message(message: types.Message):
    if not await check_sub(bot, message.from_user.id):
        await message.answer("Iltimos, avval kanalga a'zo bo'ling.", reply_markup=sub_kb())
        return

    text = message.text.strip()
    match = URL_RE.match(text)

    if match:
        await process_url(match.group(0), message)
    else:
        msg = await message.answer("🔍 Qidirilmoqda...")
        loop = asyncio.get_event_loop()
        results = await loop.run_in_executor(None, _search_sync, text, 5)
        
        if not results:
            await msg.edit_text("😔 Hech narsa topilmadi.")
            return
            
        kb = InlineKeyboardBuilder()
        for i, res in enumerate(results):
            video_id = res.get("id") or str(time.time())
            # Malumotni saqlaymiz keyinchalik yuklash uchun
            link_info[video_id] = {"webpage_url": res.get("url") or f"https://www.youtube.com/watch?v={video_id}", "title": res.get("title")}
            kb.button(text=f"🎵 {res.get('title')[:25]}...", callback_data=f"dl:audio:{video_id}")
            
        kb.adjust(1)
        await msg.edit_text(f"🔍 <b>'{text}'</b> bo'yicha topilgan qo'shiqlar.\nYuklash uchun ustiga bosing:", reply_markup=kb.as_markup())

# --- HEALTH CHECK SERVER ---
async def handle_health(request):
    return web.Response(text="Bot is running", status=200)

async def start_webserver():
    app = web.Application()
    app.router.add_get('/', handle_health)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '0.0.0.0', HEALTH_PORT)
    await site.start()

async def main():
    asyncio.create_task(start_webserver())
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
