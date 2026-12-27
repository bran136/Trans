"""Application paths and atomic writes for private files."""

import json
import os
import uuid
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
VERSION_FILE = BASE_DIR / "VERSION"
CONFIG_DIR = BASE_DIR / "config"
CONFIG_FILE = CONFIG_DIR / "app_config.json"
SECURITY_FILE = CONFIG_DIR / "security.json"
SERVICE_CONFIG_FILE = CONFIG_DIR / "service_config.json"
SERVICE_CONFIG_EXAMPLE_FILE = CONFIG_DIR / "service_config.example.json"
MIMO_BALANCE_STATE_FILE = CONFIG_DIR / "mimo_balance_state.json"
LOG_DIR = BASE_DIR / "logs"
READER_DIR = BASE_DIR / "reader_data"
READER_BOOK_DIR = READER_DIR / "books"
READER_INDEX_FILE = READER_DIR / "books.json"
TTS_CACHE_DIR = READER_DIR / "tts_cache"
TTS_PACK_CACHE_DIR = READER_DIR / "tts_pack_cache"
TTS_OFFLINE_DB = READER_DIR / "tts_offline.sqlite3"
TTS_PACK_INDEX_DB = READER_DIR / "tts_pack_index.sqlite3"
TTS_CACHE_STATS_SNAPSHOT_FILE = READER_DIR / "tts_cache_stats.json"
TRANSLATION_CACHE_DB = CONFIG_DIR / "deepseek_cache.sqlite3"
SECRET_KEY_FILE = CONFIG_DIR / "secret_key"


def ensure_private_directory(path):
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def write_private_text_atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        descriptor = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        os.chmod(path, 0o600)
    finally:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass


def write_private_bytes_atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        descriptor = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        os.chmod(path, 0o600)
    finally:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass


def write_json_atomic(path, data, indent=None):
    if indent is None:
        content = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    else:
        content = json.dumps(data, ensure_ascii=False, indent=indent)
    write_private_text_atomic(path, content)
