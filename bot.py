# ===================== IMPORTS =====================
import os
import glob
import time
import math
import asyncio
import sqlite3
import subprocess
import random
import string
import shutil
import pexpect
from concurrent.futures import ThreadPoolExecutor
import requests
from pyrogram import Client, filters, utils
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
import ffmpeg, tempfile
from hachoir.parser import createParser
from hachoir.metadata import extractMetadata

# Fix Pyrogram Channel ID handling
utils.MIN_CHANNEL_ID = -1009999999999

executor = ThreadPoolExecutor(max_workers=4)

# ===================== CONFIG =====================
API_ID = 24435985
API_HASH = "0fec896446625478537e43906a4829f8"
BOT_TOKEN = "7662286847:AAEwQ-bks3x5wt6VuAYrc2hqAmuPjfCM6lo"

OWNER_ID = [6299192020,6693549185]
BOT_USERNAME = "jfnfjnwslf_bot"
DUMP_CHANNEL = -1002415811762

LINKSHORTIFY_API_KEY = "d5df2a373f3d68a2d3c86848dd6aab838e5309a0"
LINKSHORTIFY_API_URL = "https://linkshortify.com/api"

MULTI_DL_PATH = "/root/Ac"
VIDEOS_PATH = os.path.join(MULTI_DL_PATH, "videos")
os.makedirs(VIDEOS_PATH, exist_ok=True)

# Token Toggle
TOKEN_CHECK = True

app = Client("crunchy_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)
QUEUE_STARTED = False


# ===================== DATABASE =====================
db = sqlite3.connect("bot.db", check_same_thread=False)
cur = db.cursor()

cur.execute("CREATE TABLE IF NOT EXISTS tokens (user_id INTEGER PRIMARY KEY, count INTEGER DEFAULT 0)")
cur.execute("CREATE TABLE IF NOT EXISTS admins (user_id INTEGER PRIMARY KEY)")
cur.execute("CREATE TABLE IF NOT EXISTS verify (user_id INTEGER, token TEXT)")

# Insert each owner ID individually
for owner in OWNER_ID:
    cur.execute("INSERT OR IGNORE INTO admins VALUES (?)", (owner,))

db.commit()


def get_media_duration(file_path):
    """
    Returns duration in seconds using ffprobe (works for audio & opus)
    """
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                file_path,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True
        )
        return int(float(result.stdout.strip()))
    except:
        return 0


# ===================== HELPER FUNCTIONS =====================
def is_admin(uid):
    cur.execute("SELECT 1 FROM admins WHERE user_id=?", (uid,))
    return bool(cur.fetchone())


def get_tokens(uid):
    cur.execute("SELECT count FROM tokens WHERE user_id=?", (uid,))
    r = cur.fetchone()
    return r[0] if r else 0


def add_token(uid, n=1):
    cur.execute("INSERT OR IGNORE INTO tokens VALUES (?,0)", (uid,))
    cur.execute("UPDATE tokens SET count = count + ? WHERE user_id=?", (n, uid))
    db.commit()


def use_token(uid):
    cur.execute("UPDATE tokens SET count = count - 1 WHERE user_id=? AND count>0", (uid,))
    db.commit()


def refund_token(uid):
    cur.execute("UPDATE tokens SET count = count + 1 WHERE user_id=?", (uid,))
    db.commit()


def get_video_details(file_loc):
    try:
        parser = createParser(file_loc)
        if not parser:
            return {"title": "Untitled", "duration": 0}
        with parser:
            metadata = extractMetadata(parser)
            if not metadata:
                return {"title": "Untitled", "duration": 0}
            return {
                "title": metadata.get("title") if metadata.has("title") else "Untitled",
                "duration": metadata.get("duration").seconds if metadata.has("duration") else 0
            }
    except Exception:
        return {"title": "Untitled", "duration": 0}


def time_fmt(seconds):
    seconds = int(seconds)
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    return f"{h}h {m}m {s}s" if h else f"{m}m {s}s"


def humanbytes(size):
    if not size:
        return "0 B"
    for unit in ["B","KB","MB","GB","TB"]:
        if size < 1024: return f"{size:.2f} {unit}"
        size /= 1024


# ===================== INTERACTIVE LOGIN =====================
def run_interactive_login(email, password):
    try:
        child = pexpect.spawn("npx ts-node -T index.ts --service crunchy --auth", cwd=MULTI_DL_PATH, encoding='utf-8', timeout=60)

        child.expect("LOGIN/EMAIL:")
        child.sendline(email)

        child.expect("PASSWORD:")
        child.sendline(password)

        child.expect(["USER:", "Your Country", pexpect.EOF, pexpect.TIMEOUT])
        output = child.before

        child.close()
        return True, output
    except Exception as e:
        return False, str(e)


# ===================== SCREENSHOT =====================
def take_screenshot(path, ts, out):
    try:
        ffmpeg.input(path, ss=ts).output(out, vframes=1).run(overwrite_output=True, quiet=True)
    except: pass
    return out


# ===================== PROGRESS BAR ===================

# ===================== FLOOD-SAFE PROGRESS BAR =====================
LAST_EDIT = {}
LAST_PERCENT = {}

async def progress_for_pyrogram(current, total, ud_type, message, start):
    now = time.time()
    msg_id = message.id

    # Calculate percent
    percent = int((current / total) * 100)

    # --- Flood control ---
    last_time = LAST_EDIT.get(msg_id, 0)
    last_percent = LAST_PERCENT.get(msg_id, -5)

    # 1) Don't edit more than once every 3 seconds
    if now - last_time < 3:
        return

    # 2) Percent must change by at least 2%
    if abs(percent - last_percent) < 2:
        return

    # Update trackers
    LAST_EDIT[msg_id] = now
    LAST_PERCENT[msg_id] = percent

    # --- Build progress text ---
    diff = max(now - start, 1)
    speed = current / diff
    eta = (total - current) / speed if speed > 0 else 0

    bar = "[" + "■" * (percent // 5) + "□" * (20 - (percent // 5)) + "]"

    text = (
        f"{bar} {percent}%\n"
        f"📦 {humanbytes(current)} / {humanbytes(total)}\n"
        f"⚡ {humanbytes(speed)}/s\n"
        f"⏳ ETA: {time_fmt(eta)}"
    )

    # Try edit
    try:
        await message.edit(f"<blockquote>{ud_type}</blockquote>\n\n{text}")
    except:
        pass


# ===================== QUEUE SYSTEM =====================
QUEUE = asyncio.Queue()

async def process_task(m, args):
    status = await m.reply_text("📥 **Initializing Download...**")
    download_success = False

    try:
        cmd = [
            "npx","ts-node","-T","index.ts","--service","crunchy",
            "--srz", args[0], "-e", args[1],
            "--dubLang", args[2], "--dlsubs", args[3],
            "--defaultAudio", args[4], "--defaultSub", args[5],
            "--forceMuxer", "mkvmerge", "-q", args[6]
        ]

        # ===================== SUPPORT all --novids variations =====================
        if len(args) >= 8:
            last = args[7].lower()
            if last in ["audio", "--novids", "--no-vids", "--no_vids"]:
                cmd.append("--novids")

        await status.edit("⏳ **Downloading from Source...**")
        process = await asyncio.create_subprocess_exec(*cmd, cwd=MULTI_DL_PATH)
        await process.wait()

        files = (
            glob.glob(f"{VIDEOS_PATH}/**/*.mkv", recursive=True)
            + glob.glob(f"{VIDEOS_PATH}/**/*.mp4", recursive=True)
            + glob.glob(f"{VIDEOS_PATH}/**/*.m4a", recursive=True)
            + glob.glob(f"{VIDEOS_PATH}/**/*.m4s", recursive=True)
            + glob.glob(f"{VIDEOS_PATH}/**/*.mka", recursive=True)
            + glob.glob(f"{VIDEOS_PATH}/**/*.aac", recursive=True)
            + glob.glob(f"{VIDEOS_PATH}/**/*.mp3", recursive=True)
        )

        if not files:
            raise Exception("No downloaded files found in output directory.")

        latest = max(files, key=os.path.getmtime)
        download_success = True

        # ===================== ALWAYS convert audio to OPUS =====================
        if latest.endswith((".m4a", ".mka", ".aac", ".mp3", ".m4s")):
            opus_file = latest.rsplit(".", 1)[0] + ".opus"
            try:
                ffmpeg.input(latest).output(
                    opus_file,
                    acodec="libopus",
                    audio_bitrate="40k"
                ).run(overwrite_output=True, quiet=True)
                os.remove(latest)
                latest = opus_file
            except Exception as e:
                await m.reply_text(f"⚠ OPUS conversion failed: {e}")

        await status.edit("✅ **Download complete!**\n📤 Uploading to Telegram...")

        await upload_file(m, latest, status)

        if os.path.exists(latest):
            os.remove(latest)

    except Exception as e:
        if TOKEN_CHECK and not is_admin(m.from_user.id):
            refund_token(m.from_user.id)
            await m.reply_text(f"❌ **Error:** {str(e)}\n🎟 **Token refunded.**")
        else:
            await m.reply_text(f"❌ **Error:** {str(e)}")
        await status.delete()


# ===================== UPLOAD HANDLER =====================
async def upload_file(m, path, status_msg):
    start = time.time()
    
    details = get_video_details(path)
    duration = get_media_duration(path)
    base = os.path.basename(path)

    thumb = tempfile.mktemp(suffix=".jpg")
    try:
        await asyncio.get_running_loop().run_in_executor(
            executor, take_screenshot, path, 5, thumb
        )
    except:
        pass

    caption = (
        f"📦 **New Upload**\n\n"
        f"**File:** `{base}`\n"
        f"**Duration:** {time_fmt(details['duration'])}\n"
        f"👤 {m.from_user.mention}\n"
        f"🆔 `{m.from_user.id}`"
    )

    try:
        if path.endswith(".opus"):
            sent = await app.send_audio(
                chat_id=m.from_user.id,
                audio=path,
                caption=caption,
                duration=duration,
                thumb=thumb if os.path.exists(thumb) else None,
                progress=progress_for_pyrogram,
                progress_args=("📤 Uploading Audio...", status_msg, start)
            )
        else:
            sent = await app.send_video(
                chat_id=m.from_user.id,
                video=path,
                caption=caption,
                duration=details["duration"],
                thumb=thumb if os.path.exists(thumb) else None,
                progress=progress_for_pyrogram,
                progress_args=("📤 Uploading Video...", status_msg, start)
            )

        try:
            await sent.copy(DUMP_CHANNEL)
        except:
            pass
            
        await status_msg.edit("🎉 **Process Finished Successfully!**\n File Sent to your Dm")

    except Exception as e:
        await m.reply_text(f"❌ **Upload Error:** {e}")
        if TOKEN_CHECK and not is_admin(m.from_user.id):
            refund_token(m.from_user.id)

    if os.path.exists(thumb):
        os.remove(thumb)


# ===================== USER COMMANDS =====================
@app.on_message(filters.command("start"))
async def start_handler(_,m):
    if len(m.command)>1 and m.command[1].startswith("verify-"):
        try:
            _,uid,token=m.command[1].split("-",2)
            uid=int(uid)
            cur.execute("SELECT 1 FROM verify WHERE user_id=? AND token=?", (uid,token))
            if cur.fetchone():
                cur.execute("DELETE FROM verify WHERE user_id=?", (uid,))
                add_token(uid,1)
                db.commit()
                return await m.reply_text("✅ Token Verified!")
            return await m.reply_text("❌ Invalid Token.")
        except:
            return await m.reply_text("❌ Error")

    await m.reply_text("👋 Welcome! Use /help")


@app.on_message(filters.command("add_token"))
async def add_token_cmd(_,m):
    token="".join(random.choices(string.ascii_letters+string.digits,k=7))
    cur.execute("INSERT INTO verify VALUES (?,?)",(m.from_user.id, token))
    db.commit()

    long_url=f"https://t.me/{BOT_USERNAME}?start=verify-{m.from_user.id}-{token}"
    short=requests.get(LINKSHORTIFY_API_URL,params={
        "api":LINKSHORTIFY_API_KEY,
        "url":long_url,
        "format":"text"
    }).text

    await m.reply_text(
        "🎟 Tap to verify:",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔗 Verify", url=short)]])
    )


@app.on_message(filters.command(["dl","cr_dl"]))
async def dl_handler(_,m):
    args = m.text.split()

    if len(args)<8:
        return await m.reply_text("❌ Usage: /dl <srz> <ep> <dub> <subs> <audio> <defsub> <quality> [audio]")

    if TOKEN_CHECK:
        if not is_admin(m.from_user.id) and get_tokens(m.from_user.id)<=0:
            return await m.reply_text("🎟 No tokens left. Use /add_token.")
        if not is_admin(m.from_user.id):
            use_token(m.from_user.id)

    extra=[]
    if len(args)>=9:
        last=args[8].lower()
        if last in ["audio", "--novids", "--no-vids", "--no_vids"]:
            extra=["--novids"]

    await QUEUE.put((m, args[1:8] + extra))
    await m.reply_text(f"📥 **Added to Queue.**\n🔧 Position: {QUEUE.qsize()}\n📍 Progress will show here.")


@app.on_message(filters.command("mytokens"))
async def mytokens(_,m):
    await m.reply_text(f"🎟 Your Tokens: {get_tokens(m.from_user.id)}")


@app.on_message(filters.command("login"))
async def login_handler(_,m):
    if not is_admin(m.from_user.id):
        return await m.reply_text("❌ Admin only.")
    if len(m.command)!=3:
        return await m.reply_text("Usage: /login <email> <password>")

    email=m.command[1]
    password=m.command[2]

    msg=await m.reply_text("🔄 Logging in...")

    loop=asyncio.get_running_loop()
    success,logs = await loop.run_in_executor(
        executor,
        run_interactive_login,
        email,
        password
    )

    logs=str(logs).replace(password,"******")

    if success:
        await msg.edit(f"✅ Login Successful!\n```\n{logs[-800:]}\n```")
    else:
        await msg.edit(f"❌ Login Failed.\n```\n{logs[-800:]}\n```")


# ===================== ADMIN COMMANDS =====================
@app.on_message(filters.command("token_on") & filters.user(OWNER_ID))
async def tokenon(_,m):
    global TOKEN_CHECK
    TOKEN_CHECK=True
    await m.reply_text("🟢 Token System Enabled")


@app.on_message(filters.command("token_off") & filters.user(OWNER_ID))
async def tokenoff(_,m):
    global TOKEN_CHECK
    TOKEN_CHECK=False
    await m.reply_text("🔵 Token System Disabled")


@app.on_message(filters.command("addadmin") & filters.user(OWNER_ID))
async def addadmin(_,m):
    target=int(m.command[1])
    cur.execute("INSERT OR IGNORE INTO admins VALUES (?)",(target,))
    db.commit()
    await m.reply_text(f"✅ Added Admin: {target}")


@app.on_message(filters.command("removeadmin") & filters.user(OWNER_ID))
async def removeadmin(_,m):
    target=int(m.command[1])
    if target==OWNER_ID:
        return await m.reply_text("❌ Can't remove owner.")
    cur.execute("DELETE FROM admins WHERE user_id=?", (target,))
    db.commit()
    await m.reply_text(f"❌ Removed Admin: {target}")


@app.on_message(filters.command("cleardir") & filters.user(OWNER_ID))
async def cleardir(_,m):
    if os.path.exists(VIDEOS_PATH):
        shutil.rmtree(VIDEOS_PATH)
    os.makedirs(VIDEOS_PATH, exist_ok=True)
    await m.reply_text("🧹 Cleaned Download Directory")


# ===================== QUEUE CONTROL =====================
@app.on_message(filters.command("startqueue") & filters.user(OWNER_ID))
async def startqueue(_,m):
    global QUEUE_STARTED
    if QUEUE_STARTED:
        return await m.reply_text("⚠ Already running.")
    QUEUE_STARTED=True
    asyncio.create_task(queue_worker())
    await m.reply_text("🟢 Queue Started")


@app.on_message(filters.command("stopqueue") & filters.user(OWNER_ID))
async def stopqueue(_,m):
    global QUEUE_STARTED
    if not QUEUE_STARTED:
        return await m.reply_text("⚠ Queue not running.")
    QUEUE_STARTED=False
    await m.reply_text("⛔ Queue Stopped")


async def queue_worker():
    while True:
        if not QUEUE_STARTED:
            await asyncio.sleep(5)
            continue
            
        m, args = await QUEUE.get()
        try:
            await process_task(m, args)
        except Exception as e:
            try:
                await m.reply_text(f"❌ Error: {e}")
            except:
                pass
        QUEUE.task_done()
        await asyncio.sleep(1)


# ===================== RUN BOT =====================
if __name__ == "__main__":
    app.run()
