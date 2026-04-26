import os

# ------------------- CONFIG -------------------
API_ID = int(os.environ.get("API_ID", 123456))
API_HASH = os.environ.get("API_HASH", "your_api_hash_here")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "your_bot_token_here")

# Paths
MULTI_DL_PATH = "/app/multi-downloader-nx"  # cloned repo
DOWNLOAD_PATH = "/app/downloads"            # temp downloads folder
