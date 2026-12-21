"""
Imported first by every test module. Sets a safe fake environment and, only if a real
dependency is missing, puts the stub packages on sys.path.
"""
import importlib
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STUBS = os.path.join(ROOT, "tests", "stubs")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

for key, value in {
    "API_ID": "12345", "API_HASH": "x" * 32, "BOT_TOKEN": "123456:" + "A" * 35, "OWNER_ID": "111",
    "MONGO_URI": "mongodb://u:p@localhost/x", "DB_NAME": "test", "DOWNLOAD_DIR": "/tmp/tgmusicbot_test_dl",
    "MAX_QUEUE_SIZE": "5", "STREAM_LIMIT_PER_ASSISTANT": "2", "PLAY_TIMEOUT": "5",
    "SESSION_ENCRYPTION_KEY": "",
}.items():
    os.environ.setdefault(key, value)

for module in ("pyrogram", "pytgcalls", "motor"):
    try:
        importlib.import_module(module)
    except ImportError:
        if STUBS not in sys.path:
            sys.path.insert(0, STUBS)
        break

os.makedirs(os.environ["DOWNLOAD_DIR"], exist_ok=True)
