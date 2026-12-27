import json
import codecs
import copy
import gzip
import zlib
import fcntl
import logging
import math
import hashlib
from decimal import Decimal
import hmac
import ipaddress
import base64
import binascii
import html
import posixpath
import re
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from functools import lru_cache, wraps
from contextlib import contextmanager
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from io import BytesIO
from html.parser import HTMLParser
from logging.handlers import RotatingFileHandler
import os
import secrets
from datetime import timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import unquote, urlparse
from xml.etree import ElementTree

import reader_search
import reader_pdf
import reader_epub
import reader_records
import reader_annotations
import reader_health
import reader_backup
import pdf_translation
import requests
import pyotp
import segno
from webauthn import (generate_registration_options, verify_registration_response,
                      generate_authentication_options, verify_authentication_response,
                      options_to_json, base64url_to_bytes)
from webauthn.helpers import bytes_to_base64url
from webauthn.helpers.cose import COSEAlgorithmIdentifier
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, AuthenticatorTransport, PublicKeyCredentialDescriptor,
                                     ResidentKeyRequirement, UserVerificationRequirement)
from flask import Flask, has_request_context, jsonify, redirect, render_template, request, send_file, session, url_for
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge
from werkzeug.utils import secure_filename


BASE_DIR = Path(__file__).resolve().parent
VERSION_FILE = BASE_DIR / "VERSION"
CONFIG_DIR = BASE_DIR / "config"
CONFIG_FILE = CONFIG_DIR / "app_config.json"
SECURITY_FILE = CONFIG_DIR / "security.json"
SECURITY_LOCK = threading.RLock()
CLIENT_ACTIVITY_INTERVAL = 60
PASSKEY_LIMIT = 10
PASSKEY_VERIFICATION_SECONDS = 600
# Match SimpleWebAuthn's common algorithm preference; login verification also
# keeps accepting existing credentials made with the library's wider defaults.
PASSKEY_REGISTRATION_ALGORITHMS = [
    COSEAlgorithmIdentifier.EDDSA,
    COSEAlgorithmIdentifier.ECDSA_SHA_256,
    COSEAlgorithmIdentifier.RSASSA_PKCS1_v1_5_SHA_256,
]
CLIENT_LOCATION_CACHE = OrderedDict()
CLIENT_LOCATION_LOCK = threading.Lock()
CLIENT_LOCATION_PENDING = {}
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


def load_app_version():
    try:
        version = VERSION_FILE.read_text(encoding="utf-8").strip()
    except OSError as error:
        raise RuntimeError(f"无法读取版本文件: {VERSION_FILE}") from error
    if not re.fullmatch(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*))?(?:-[0-9A-Za-z.-]+)?", version):
        raise RuntimeError(f"VERSION 中的版本号格式无效: {version!r}")
    return version


def content_fingerprint(paths, length=12, seed=""):
    digest = hashlib.sha256(seed.encode("utf-8"))
    for path in paths:
        try:
            relative_name = path.relative_to(BASE_DIR).as_posix()
        except ValueError:
            relative_name = path.name
        digest.update(relative_name.encode("utf-8"))
        digest.update(b"\0")
        try:
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(128 * 1024), b""):
                    digest.update(chunk)
        except OSError:
            digest.update(b"missing")
        digest.update(b"\0")
    return digest.hexdigest()[:length]


APP_VERSION = load_app_version()
RUNTIME_BACKEND_FINGERPRINT = content_fingerprint((
    BASE_DIR / "app.py",
    BASE_DIR / "reader_search.py",
    BASE_DIR / "reader_pdf.py",
    BASE_DIR / "reader_epub.py",
    BASE_DIR / "reader_backup.py",
    BASE_DIR / "reader_records.py",
    BASE_DIR / "reader_annotations.py",
    BASE_DIR / "reader_health.py",
    BASE_DIR / "backup_crypto.py",
    BASE_DIR / "backup_settings.py",
    BASE_DIR / "pdf_translation.py",
), length=16)
BUILD_VERSION_FILES = (
    BASE_DIR / "templates" / "reader_backup.html",
    BASE_DIR / "static" / "reader-backup.js",
    BASE_DIR / "static" / "reader-backup.css",
    BASE_DIR / "templates" / "pdf_translation.html",
    BASE_DIR / "static" / "pdf-translation.css",
    BASE_DIR / "static" / "pdf-translation.js",
    BASE_DIR / "static" / "pdf-metadata-worker.js",
    BASE_DIR / "templates" / "home.html",
    BASE_DIR / "templates" / "logs.html",
    BASE_DIR / "static" / "logs.css",
    BASE_DIR / "static" / "logs.js",
    BASE_DIR / "templates" / "index.html",
    BASE_DIR / "templates" / "login.html",
    BASE_DIR / "templates" / "reader.html",
    BASE_DIR / "static" / "theme.css",
    BASE_DIR / "static" / "home.css",
    BASE_DIR / "static" / "styles.css",
    BASE_DIR / "static" / "ui.css",
    BASE_DIR / "static" / "translation.css",
    BASE_DIR / "static" / "ui.js",
    BASE_DIR / "static" / "ui-feedback.js",
    BASE_DIR / "static" / "select-menu.css",
    BASE_DIR / "static" / "select-menu.js",
    BASE_DIR / "static" / "app.js",
    BASE_DIR / "static" / "translation-state.js",
    BASE_DIR / "static" / "home.js",
    BASE_DIR / "static" / "passkeys.js",
    BASE_DIR / "static" / "login.js",
    BASE_DIR / "static" / "reader.css",
    BASE_DIR / "static" / "theme.js",
    BASE_DIR / "templates" / "_theme_toggle.html",
    BASE_DIR / "static" / "reader.js",
    BASE_DIR / "static" / "reader-pages.js",
    BASE_DIR / "static" / "reader-stream.js",
    BASE_DIR / "static" / "reader-audio.js",
    BASE_DIR / "static" / "reader-library.js",
    BASE_DIR / "static" / "reader-highlights.js",
    BASE_DIR / "static" / "reader-pictures.js",
    BASE_DIR / "static" / "reader-health.js",
    BASE_DIR / "static" / "reader-extras.css",
    BASE_DIR / "static" / "reader-tools.js",
    BASE_DIR / "static" / "reader-note.js",
    BASE_DIR / "static" / "vendor" / "codemirror" / "editor.min.mjs",
    BASE_DIR / "static" / "reader-tools.css",
    BASE_DIR / "static" / "txt-editor.js",
    BASE_DIR / "static" / "txt-delta-worker.js",
    BASE_DIR / "templates" / "txt_editor.html",
    BASE_DIR / "static" / "site-icon.svg",
    BASE_DIR / "static" / "site.webmanifest",
    BASE_DIR / "static" / "media-artwork.png",
    BASE_DIR / "static" / "github-mark.svg",
)
TRANSLATION_CACHE_DB = CONFIG_DIR / "deepseek_cache.sqlite3"
DEFAULT_CACHE_LIMIT = 5000
MAX_CACHE_LIMIT = 100000
CACHE_MAX_TEXT_CHARS = 12000
MAX_TRANSLATE_CHARS = 20000
DEEPSEEK_TRANSLATION_PROMPT_VERSION = 4
DEEPSEEK_BATCH_MAX_CHARS = 5000
DEEPSEEK_BATCH_MAX_SEGMENTS = 30
DEEPSEEK_BATCH_FALLBACK_LIMIT = 3
MAX_BOOK_UPLOAD_BYTES = 50 * 1024 * 1024
# JSON can encode each source byte as a six-byte Unicode escape.
MAX_TXT_EDIT_REQUEST_BYTES = MAX_BOOK_UPLOAD_BYTES * 6 + 64 * 1024
MAX_TXT_DELTA_BYTES = MAX_BOOK_UPLOAD_BYTES * 2 + 1024 * 1024
TXT_DELTA_MIMETYPE = "application/vnd.trans.txt-delta+json"
MAX_BOOK_TEXT_CHARS = 3_000_000
MAX_EPUB_UNCOMPRESSED_BYTES = 80 * 1024 * 1024
MAX_EPUB_ENTRY_BYTES = 12 * 1024 * 1024
MAX_EPUB_XML_BYTES = 4 * 1024 * 1024
MAX_EPUB_ENTRIES = 10_000
MAX_PDF_PAGES = 5_000
MAX_JSON_REQUEST_BYTES = 256 * 1024
MAX_TTS_AUDIO_BYTES = 20 * 1024 * 1024
MAX_TTS_PACK_BYTES = 32 * 1024 * 1024
TTS_PACK_SCHEMA_VERSION = 2
TTS_PACK_MIN_SECONDS = 5.1
TTS_PACK_PAD_SECONDS = TTS_PACK_MIN_SECONDS + 0.25
TTS_PACK_PRUNE_INTERVAL_SECONDS = 60
TTS_PACK_PREFETCH_HINT_LIMIT = 16
TTS_OFFLINE_STATUS_SNAPSHOT_VERSION = 1
CHAPTER_CACHE_VERSION = 6
TTS_SENTENCE_INDEX_VERSION = 1
OFFICIAL_DEEPSEEK_HOSTS = {"api.deepseek.com"}
OFFICIAL_MIMO_TTS_HOSTS = {"api.xiaomimimo.com"}
MIMO_BALANCE_URL = "https://api.xiaomimimo.com/v1/platform/balance"
BALANCE_TTL = 15 * 60
BALANCE_RETRY_INTERVAL = 15
RESTART_COOLDOWN_SECONDS = 30
DEEPSEEK_BALANCE_CACHE = {"time": 0.0, "attempt_time": 0.0, "data": None}
MIMO_BALANCE_ATTEMPT = {"key_id": None, "time": 0.0}
RESTART_STATE = {"time": 0.0}
PROCESS_START_TIME = time.time()
PROCESS_IMPORT_PID = os.getpid()
CPU_SAMPLE_LOCK = threading.Lock()
CPU_SAMPLE = {"pid": None, "time": None, "process": 0.0, "system": None, "usage": (0.0, 0.0)}
SERVICE_READY_LOCK = threading.Lock()
SERVICE_READY_STATE = {"logged": False}
SUPPORTED_BOOK_EXTENSIONS = {".txt", ".epub", ".pdf"}
BOOK_EXTENSION_ALIASES = {
    ".epub.zip": ".epub",
}
READER_IO_LOCK = threading.RLock()
CONFIG_IO_LOCK = threading.RLock()
MIMO_BALANCE_LOCK = threading.Lock()
TRANSLATION_CACHE_LOCK = threading.RLock()
TRANSLATION_PENDING_LOCK = threading.Lock()
TRANSLATION_PENDING = {}
CHAPTER_PARSE_LOCKS = {}
CHAPTER_PARSE_LOCKS_LOCK = threading.Lock()
MAX_ACTIVE_BOOK_IMPORTS = 2
BOOK_IMPORT_JOB_RETENTION_SECONDS = 3600
BOOK_IMPORT_JOBS = OrderedDict()
BOOK_IMPORT_LOCK = threading.RLock()
LOGIN_FAILURE_WINDOW_SECONDS = 5 * 60
LOGIN_FAILURE_LIMIT = 8
LOGIN_FAILURE_MAX_IPS = 1000
LOGIN_COOLDOWN_SECONDS = (60, 180, 300)
LOGIN_COOLDOWN_RESET_SECONDS = 30 * 60
TTS_CACHE_LOCK = threading.RLock()
TTS_CACHE_KEY_LOCKS = tuple(threading.Lock() for _ in range(64))
TTS_PACK_KEY_LOCKS = tuple(threading.Lock() for _ in range(32))
TTS_SENTENCE_INDEX_LOCKS = tuple(threading.Lock() for _ in range(32))
TTS_PACK_CACHE_LOCK = threading.RLock()
TTS_CACHE_PRUNE_LOCK = threading.Lock()
TTS_PACK_PRUNE_STATE = {"time": 0.0, "running": False}
TTS_CACHE_STATS_LOCK = threading.RLock()
TTS_BOOK_STATS_DEBOUNCE_SECONDS = 5
TTS_CACHE_STATS_STATE = {
    "data": None,
    "revision": 0,
    "data_revision": -1,
    "refreshing": False,
    "full_refresh": False,
    "scanning_full": False,
    "recheck_pending": False,
    "rechecking": False,
    "error": "",
    "pending_books": set(),
    "stop_timers": {},
    "stopped_books": set(),
    "pruned": False,
    "listening_events": OrderedDict(),
    "progress_percent": 0,
    "snapshot_loaded": False,
}
TTS_PACK_BUILD_CONDITION = threading.Condition()
TTS_PACK_BUILD_STATE = {"active": 0, "sequence": 0, "waiting": []}
TTS_PACK_BUILD_LIMIT = 3
TTS_OFFLINE_LOCK = threading.RLock()
TTS_OFFLINE_STATUS_LOCKS = tuple(threading.Lock() for _ in range(32))
TTS_OFFLINE_JOB_LOCK = threading.RLock()
TTS_OFFLINE_JOBS = OrderedDict()
TTS_OFFLINE_JOB_RETENTION_SECONDS = 3600
TTS_OFFLINE_CHAPTER_WORKERS = 2
TTS_OFFLINE_MAX_CHAPTERS = 300
TTS_OFFLINE_PACK_WORKERS = 2
UNSAFE_APP_PASSWORDS = {"", "changeme", "password", "admin", "123456", "replace-with-a-strong-password"}
UNSAFE_SECRET_KEYS = {"", "replace-with-a-long-random-string", "changeme", "secret"}
SECRET_KEY_FILE = CONFIG_DIR / "secret_key"
TTS_AUDIO_FORMATS = {
    "m4a": "audio/mp4",
}
TTS_MODEL_OPTIONS = [
    "mimo-v2.5-tts",
]
TTS_VOICE_OPTIONS = [
    {"id": "冰糖", "name": "冰糖", "language": "中文", "gender": "女声", "models": ["mimo-v2.5-tts"]},
    {"id": "茉莉", "name": "茉莉", "language": "中文", "gender": "女声", "models": ["mimo-v2.5-tts"]},
    {"id": "苏打", "name": "苏打", "language": "中文", "gender": "男声", "models": ["mimo-v2.5-tts"]},
    {"id": "白桦", "name": "白桦", "language": "中文", "gender": "男声", "models": ["mimo-v2.5-tts"]},
    {"id": "Mia", "name": "Mia", "language": "英语", "gender": "女声", "models": ["mimo-v2.5-tts"]},
    {"id": "Chloe", "name": "Chloe", "language": "英语", "gender": "女声", "models": ["mimo-v2.5-tts"]},
    {"id": "Milo", "name": "Milo", "language": "英语", "gender": "男声", "models": ["mimo-v2.5-tts"]},
    {"id": "Dean", "name": "Dean", "language": "英语", "gender": "男声", "models": ["mimo-v2.5-tts"]},
]


def load_service_config():
    source = SERVICE_CONFIG_FILE if SERVICE_CONFIG_FILE.exists() else SERVICE_CONFIG_EXAMPLE_FILE
    try:
        config = json.loads(source.read_text(encoding="utf-8"))
        google = config["google"]
        endpoint = google["endpoint"]
        endpoint_options = google["endpoint_options"]
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as error:
        raise RuntimeError(f"无法读取服务配置: {source}") from error
    if not isinstance(endpoint, str) or not endpoint.strip():
        raise RuntimeError("服务配置中的谷歌翻译接口地址无效")
    if not isinstance(endpoint_options, list) or not all(
        isinstance(item, str) and item.strip() for item in endpoint_options
    ):
        raise RuntimeError("服务配置中的谷歌翻译接口备选列表无效")
    if source == SERVICE_CONFIG_EXAMPLE_FILE:
        CONFIG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            descriptor = os.open(SERVICE_CONFIG_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(config, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
    return config


SERVICE_CONFIG = load_service_config()


DEFAULT_CONFIG = {
    "app_password": "changeme",
    "deepseek": {
        "enabled": True,
        "api_key": "",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-flash",
        "temperature": 0.2,
        "thinking": "disabled",
        "reasoning_effort": "medium",
        "timeout": 45,
        "style": "default",
        "cache_limit": DEFAULT_CACHE_LIMIT,
    },
    "google": {
        "enabled": True,
        "endpoint": SERVICE_CONFIG["google"]["endpoint"],
        "timeout": 25,
    },
    "reader_tts": {
        "enabled": False,
        "provider": "mimo",
        "api_key": "",
        "base_url": "https://api.xiaomimimo.com/v1/chat/completions",
        "model": "mimo-v2.5-tts",
        "voice_id": "冰糖",
        "format": "m4a",
        "style_prompt": "自然清晰地朗读，适合小说听书，语速适中，情绪跟随文本。",
        "timeout": 30,
        "chunk_chars": 260,
        "cache_enabled": True,
    },
}


DEEPSEEK_STYLES = {
    "default": {
        "name": "默认",
        "prompt": "Translate faithfully and naturally. Preserve all meaning, paragraph breaks, labels, numbering, and formatting. Return only the translated text.",
    },
    "academic": {
        "name": "学术翻译",
        "prompt": "Translate in a formal academic style. Preserve terminology, logic, citations, numbers, paragraph breaks, labels, and argument order. Return only the translated text.",
    },
    "literary": {
        "name": "文学创作",
        "prompt": "Translate with literary fluency and expressive rhythm while preserving every sentence, paragraph, meaning, imagery, and tone. Return only the translated text.",
    },
    "business": {
        "name": "商务正式",
        "prompt": "Translate in a polished business style. Keep the wording professional while preserving every sentence, paragraph, number, and label. Return only the translated text.",
    },
    "plain": {
        "name": "通俗易懂",
        "prompt": "Translate into clear, simple, easy-to-understand language while preserving every sentence, paragraph, number, and label. Return only the translated text.",
    },
}


LANGUAGES = [
    {"code": "auto", "name": "自动检测"},
    {"code": "zh", "name": "中文"},
    {"code": "en", "name": "英语"},
    {"code": "ja", "name": "日语"},
    {"code": "ko", "name": "韩语"},
    {"code": "fr", "name": "法语"},
    {"code": "de", "name": "德语"},
    {"code": "es", "name": "西班牙语"},
    {"code": "ru", "name": "俄语"},
    {"code": "it", "name": "意大利语"},
    {"code": "pt", "name": "葡萄牙语"},
    {"code": "ar", "name": "阿拉伯语"},
    {"code": "tr", "name": "土耳其语"},
    {"code": "vi", "name": "越南语"},
    {"code": "th", "name": "泰语"},
]
LANGUAGE_CODES = {language["code"] for language in LANGUAGES}


def deep_merge(base, override):
    merged = dict(base)
    for key, value in override.items():
        if isinstance(merged.get(key), dict):
            if isinstance(value, dict):
                merged[key] = deep_merge(merged[key], value)
            continue
        merged[key] = value
    return merged


def load_dotenv():
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), parse_env_value(value))


def parse_env_value(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        quote = value[0]
        value = value[1:-1]
        if quote == "'":
            return value
        value = value.replace('\\"', '"').replace("\\\\", "\\")
    return value


def quote_env_value(value):
    value = "" if value is None else str(value)
    if not value or any(char.isspace() for char in value) or any(char in value for char in '"\'#\\'):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value


def clean_single_line_value(value):
    return str(value or "").replace("\r", " ").replace("\n", " ").strip()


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


def load_or_create_secret_key():
    configured = clean_single_line_value(os.getenv("SECRET_KEY", ""))
    if configured not in UNSAFE_SECRET_KEYS and len(configured) >= 32:
        return configured
    ensure_private_directory(CONFIG_DIR)
    with CONFIG_IO_LOCK:
        try:
            stored = clean_single_line_value(SECRET_KEY_FILE.read_text(encoding="utf-8"))
        except OSError:
            stored = ""
        if len(stored) >= 32:
            return stored
        generated = secrets.token_urlsafe(48)
        write_private_text_atomic(SECRET_KEY_FILE, f"{generated}\n")
        return generated


def detect_book_suffix(filename):
    normalized = clean_single_line_value(filename).lower()
    for alias, suffix in BOOK_EXTENSION_ALIASES.items():
        if normalized.endswith(alias):
            return suffix
    return Path(normalized).suffix.lower()


def clean_display_text(value, max_length=120):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:max_length]


def normalize_title_text(value, max_length=120):
    text = clean_display_text(value, max_length)
    text = re.sub(r"\s*([·、，,。；;：:])\s*", r"\1", text)
    def fix_cjk_space(match):
        before, after = match.group(1), match.group(2)
        if before in "章节回部篇集卷":
            return f"{before} {after}"
        return before + after
    text = re.sub(r"([\u4e00-\u9fff])\s+([\u4e00-\u9fff])", fix_cjk_space, text)
    return text


def env_flag(name, default=False):
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def is_public_address(hostname):
    try:
        addresses = {
            result[4][0]
            for result in socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
        }
    except socket.gaierror:
        return False
    if not addresses:
        return False
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return False
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            return False
    return True


def validate_server_api_url(value, fallback):
    candidate = clean_single_line_value(value).rstrip("/")
    parsed = urlparse(candidate)
    if parsed.scheme != "https" or not parsed.hostname or parsed.query or parsed.fragment:
        return fallback
    try:
        port = parsed.port
    except ValueError:
        return fallback
    if parsed.username or parsed.password:
        return fallback
    allow_custom = os.getenv("ALLOW_CUSTOM_DEEPSEEK_BASE_URL", "").lower() in {"1", "true", "yes"}
    if not allow_custom:
        if parsed.hostname not in OFFICIAL_DEEPSEEK_HOSTS or port not in {None, 443}:
            return DEFAULT_CONFIG["deepseek"]["base_url"]
        return candidate
    if not is_public_address(parsed.hostname):
        return fallback
    return candidate


def validate_google_translate_url(value, fallback, strict=False):
    candidate = clean_single_line_value(value)[:2048].rstrip("/")
    parsed = urlparse(candidate)
    try:
        port = parsed.port
    except ValueError:
        valid = False
    else:
        valid = bool(
            parsed.scheme == "https"
            and parsed.hostname
            and parsed.path not in {"", "/"}
            and not parsed.query
            and not parsed.fragment
            and not parsed.username
            and not parsed.password
            and (port is None or port > 0)
        )
    if valid:
        return candidate
    if strict:
        raise ValueError("谷歌翻译接口必须是不含查询参数的 HTTPS 地址")
    return fallback


def validate_mimo_tts_url(value, fallback):
    candidate = clean_single_line_value(value).rstrip("/")
    parsed = urlparse(candidate)
    if parsed.scheme != "https" or not parsed.hostname or parsed.query or parsed.fragment:
        return fallback
    try:
        port = parsed.port
    except ValueError:
        return fallback
    if parsed.username or parsed.password:
        return fallback
    allow_custom = env_flag("ALLOW_CUSTOM_MIMO_BASE_URL", False)
    if not allow_custom:
        if parsed.hostname not in OFFICIAL_MIMO_TTS_HOSTS or port not in {None, 443}:
            return DEFAULT_CONFIG["reader_tts"]["base_url"]
        return candidate
    if not is_public_address(parsed.hostname):
        return fallback
    return candidate


def save_dotenv_values(values):
    with CONFIG_IO_LOCK:
        env_path = BASE_DIR / ".env"
        values = {key: clean_single_line_value(value) for key, value in values.items()}
        existing = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
        seen = set()
        updated_lines = []
        for line in existing:
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in line:
                updated_lines.append(line)
                continue
            key = line.split("=", 1)[0].strip()
            if key in values:
                updated_lines.append(f"{key}={quote_env_value(values[key])}")
                os.environ[key] = str(values[key])
                seen.add(key)
            else:
                updated_lines.append(line)
        for key, value in values.items():
            if key not in seen:
                updated_lines.append(f"{key}={quote_env_value(value)}")
                os.environ[key] = str(value)
        write_private_text_atomic(env_path, "\n".join(updated_lines).rstrip() + "\n")


def normalize_deepseek_model(model):
    if model in {"deepseek-v4-flash", "deepseek-v4-flash-vision-exp", "deepseek-chat", "deepseek-reasoner"}:
        return "deepseek-flash"
    return model


def apply_env(config):
    config["app_password"] = os.getenv("APP_PASSWORD", config["app_password"])
    deepseek = config["deepseek"]
    deepseek["api_key"] = os.getenv("DEEPSEEK_API_KEY", deepseek["api_key"])
    deepseek["base_url"] = validate_server_api_url(
        os.getenv("DEEPSEEK_BASE_URL", DEFAULT_CONFIG["deepseek"]["base_url"]),
        DEFAULT_CONFIG["deepseek"]["base_url"],
    )
    deepseek["model"] = normalize_deepseek_model(os.getenv("DEEPSEEK_MODEL", deepseek["model"]))
    reader_tts = config["reader_tts"]
    reader_tts["api_key"] = os.getenv("MIMO_API_KEY", reader_tts["api_key"])
    reader_tts["base_url"] = validate_mimo_tts_url(
        os.getenv("MIMO_TTS_BASE_URL", DEFAULT_CONFIG["reader_tts"]["base_url"]),
        DEFAULT_CONFIG["reader_tts"]["base_url"],
    )
    reader_tts.pop("balance_url", None)
    reader_tts.pop("balance_cookie", None)
    reader_tts["model"] = os.getenv("MIMO_TTS_MODEL", reader_tts["model"])
    if reader_tts["model"] not in TTS_MODEL_OPTIONS:
        reader_tts["model"] = TTS_MODEL_OPTIONS[0]
    reader_tts["voice_id"] = os.getenv("MIMO_TTS_VOICE", reader_tts["voice_id"])
    if not reader_tts["voice_id"] or reader_tts["voice_id"] == "mimo_default":
        reader_tts["voice_id"] = "冰糖"
    reader_tts["style_prompt"] = os.getenv("MIMO_TTS_STYLE_PROMPT", reader_tts.get("style_prompt", ""))
    reader_tts.pop("optimize_text_preview", None)
    config["google"]["endpoint"] = validate_google_translate_url(
        config["google"].get("endpoint", DEFAULT_CONFIG["google"]["endpoint"]),
        DEFAULT_CONFIG["google"]["endpoint"],
    )
    return config


def load_config():
    with CONFIG_IO_LOCK:
        ensure_private_directory(CONFIG_DIR)
        config_missing = not CONFIG_FILE.exists()
        if not config_missing:
            try:
                saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                saved = {}
        else:
            saved = {}
        if not isinstance(saved, dict):
            saved = {}
        config = apply_env(deep_merge(DEFAULT_CONFIG, saved))
        config.pop("libretranslate", None)
        config.pop("microsoft", None)
        config.pop("mymemory", None)
        config.pop("iciba", None)
        if config_missing:
            save_config(config)
        return config


def save_config(config):
    with CONFIG_IO_LOCK:
        ensure_private_directory(CONFIG_DIR)
        safe = json.loads(json.dumps(config))
        safe.pop("app_password", None)
        if "deepseek" in safe:
            safe["deepseek"].pop("api_key", None)
        if "reader_tts" in safe:
            safe["reader_tts"].pop("api_key", None)
            safe["reader_tts"].pop("balance_cookie", None)
        write_json_atomic(CONFIG_FILE, safe, indent=2)


class XHTMLTextExtractor(HTMLParser):
    BLOCK_TAGS = {
        "address",
        "article",
        "aside",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "td",
        "th",
        "tr",
        "ul",
    }

    SKIP_TAGS = {"head", "script", "style", "title", "svg", "math", "noscript"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in self.SKIP_TAGS:
            self.skip_depth += 1
            return
        if not self.skip_depth and tag in self.BLOCK_TAGS:
            self.parts.append("\n\n")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in self.SKIP_TAGS and self.skip_depth:
            self.skip_depth -= 1
            return
        if not self.skip_depth and tag in self.BLOCK_TAGS:
            self.parts.append("\n\n")

    def handle_data(self, data):
        if self.skip_depth:
            return
        text = data.strip()
        if text:
            self.parts.append(text)

    def text(self):
        raw = "".join(self.parts)
        raw = html.unescape(raw)
        raw = re.sub(r"[ \t\f\v]+", " ", raw)
        raw = re.sub(r" *\n+ *", "\n\n", raw)
        raw = re.sub(r"\n{3,}", "\n\n", raw)
        return raw.strip()


class XHTMLContentExtractor(HTMLParser):
    BLOCK_TAGS = XHTMLTextExtractor.BLOCK_TAGS
    SKIP_TAGS = XHTMLTextExtractor.SKIP_TAGS

    def __init__(self, base_href):
        super().__init__(convert_charrefs=True)
        self.base_href = base_href
        self.blocks = []
        self.parts = []
        self.skip_depth = 0
        self.seen_images = set()

    def flush_text(self):
        raw = "".join(self.parts)
        self.parts = []
        text = html.unescape(raw)
        text = re.sub(r"[ \t\f\v]+", " ", text)
        text = re.sub(r" *\n+ *", "\n\n", text)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        if text:
            self.blocks.append({"type": "text", "text": text})

    def remember_anchor(self, attrs):
        attr_map = {key.lower(): value for key, value in attrs if value}
        anchor = attr_map.get("id") or attr_map.get("name")
        if anchor:
            self.flush_text()
            self.blocks.append({"type": "anchor", "id": unquote(anchor)})

    def image_href(self, attrs):
        attr_map = {key.lower(): value for key, value in attrs if value}
        href = attr_map.get("src") or attr_map.get("href") or attr_map.get("xlink:href")
        if not href or href.startswith("data:"):
            return ""
        path = href.split("#", 1)[0].split("?", 1)[0]
        if Path(path).suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
            return ""
        try:
            return zip_path_join(posixpath.dirname(self.base_href), href)
        except ValueError:
            return ""

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in self.SKIP_TAGS:
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        self.remember_anchor(attrs)
        if tag in self.BLOCK_TAGS:
            self.flush_text()
        if tag in {"img", "image"}:
            href = self.image_href(attrs)
            if href and href not in self.seen_images:
                self.flush_text()
                self.seen_images.add(href)
                self.blocks.append({"type": "image", "href": href})

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in self.SKIP_TAGS and self.skip_depth:
            self.skip_depth -= 1
            return
        if not self.skip_depth and tag in self.BLOCK_TAGS:
            self.flush_text()

    def handle_data(self, data):
        if self.skip_depth:
            return
        text = data.strip()
        if text:
            self.parts.append(text)

    def content_blocks(self):
        self.flush_text()
        return self.blocks


def ensure_reader_dirs():
    ensure_private_directory(READER_BOOK_DIR)
    for directory in (READER_DIR, READER_BOOK_DIR):
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass
    if not READER_INDEX_FILE.exists():
        write_private_text_atomic(READER_INDEX_FILE, "[]\n")


def load_book_index():
    ensure_reader_dirs()
    with READER_IO_LOCK:
        try:
            data = json.loads(READER_INDEX_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        return data if isinstance(data, list) else []


def save_book_index(books):
    ensure_reader_dirs()
    with READER_IO_LOCK:
        write_json_atomic(READER_INDEX_FILE, books, indent=2)


def write_json_atomic(path, data, indent=None):
    if indent is None:
        content = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    else:
        content = json.dumps(data, ensure_ascii=False, indent=indent)
    write_private_text_atomic(path, content)


def chapter_parse_lock(book_id, chapter_index):
    key = (str(book_id), int(chapter_index))
    with CHAPTER_PARSE_LOCKS_LOCK:
        lock = CHAPTER_PARSE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            CHAPTER_PARSE_LOCKS[key] = lock
        return lock


def public_import_job(job):
    return {
        "id": job["id"],
        "book_id": job.get("book_id", ""),
        "name": job.get("name", ""),
        "status": job.get("status", ""),
        "message": job.get("message", ""),
        "progress": job.get("progress", 0),
        "error": job.get("error", ""),
        "book": job.get("book"),
        "created_at": job.get("created_at", 0),
        "updated_at": job.get("updated_at", 0),
    }


def cleanup_import_jobs_locked():
    now = time.time()
    for job_id in list(BOOK_IMPORT_JOBS.keys()):
        job = BOOK_IMPORT_JOBS[job_id]
        if job.get("status") in {"done", "error"} and now - float(job.get("updated_at", 0)) > BOOK_IMPORT_JOB_RETENTION_SECONDS:
            BOOK_IMPORT_JOBS.pop(job_id, None)
    while len(BOOK_IMPORT_JOBS) > 50:
        first_id, first_job = next(iter(BOOK_IMPORT_JOBS.items()))
        if first_job.get("status") in {"uploading", "parsing"}:
            break
        BOOK_IMPORT_JOBS.pop(first_id, None)


def active_import_count_locked():
    return sum(1 for job in BOOK_IMPORT_JOBS.values() if job.get("status") in {"uploading", "parsing"})


def update_import_job(job_id, **updates):
    with BOOK_IMPORT_LOCK:
        job = BOOK_IMPORT_JOBS.get(job_id)
        if not job:
            return None
        job.update(updates)
        job["updated_at"] = time.time()
        BOOK_IMPORT_JOBS.move_to_end(job_id)
        cleanup_import_jobs_locked()
        return public_import_job(job)


def book_dir(book_id):
    if not re.fullmatch(r"[0-9a-f]{32}", str(book_id or "")):
        raise ValueError("书籍 ID 无效")
    return READER_BOOK_DIR / book_id


def book_record_path(book_id):
    return book_dir(book_id) / "book.json"


def book_chapter_cache_dir(book_id):
    return book_dir(book_id) / "chapters"


def book_chapter_cache_path(book_id, chapter_index):
    return book_chapter_cache_dir(book_id) / f"{int(chapter_index):06d}.json"


def book_tts_sentence_index_path(book_id):
    return book_dir(book_id) / "tts_sentence_counts.json"


# Per-process, bounded snapshots. Callers always receive independent mutable data.
BOOK_RECORD_CACHE = OrderedDict()
BOOK_SUMMARY_CACHE = OrderedDict()
BOOK_RECORD_CACHE_BYTES = 32 * 1024 * 1024
BOOK_RECORD_CACHE_COUNT = 8
BOOK_SUMMARY_CACHE_COUNT = 256


def book_file_signature(stat):
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def forget_book_record(book_id):
    BOOK_RECORD_CACHE.pop(book_id, None)
    BOOK_SUMMARY_CACHE.pop(book_id, None)


def book_record_memory_size(book):
    # JSON containers and strings only. Stop counting once the cache budget is exceeded.
    pending, seen, size = [book], set(), 0
    while pending:
        value = pending.pop()
        identity = id(value)
        if identity in seen:
            continue
        seen.add(identity)
        size += sys.getsizeof(value)
        if size > BOOK_RECORD_CACHE_BYTES:
            break
        if isinstance(value, dict):
            pending.extend(value.keys())
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    return size


def read_book_base(book_id, summary_only=False):
    # Must be called under READER_IO_LOCK. Atomic file replacement and stat checks
    # also invalidate snapshots written by another server process.
    path = book_record_path(book_id)
    try:
        signature = book_file_signature(path.stat())
    except FileNotFoundError:
        forget_book_record(book_id)
        raise FileNotFoundError("书籍不存在") from None
    cache = BOOK_SUMMARY_CACHE if summary_only else BOOK_RECORD_CACHE
    entry = cache.get(book_id)
    if entry and entry[0] == signature:
        cache.move_to_end(book_id)
        return entry[1]
    with path.open(encoding="utf-8") as handle:
        signature = book_file_signature(os.fstat(handle.fileno()))
        book = json.load(handle)
    summary = book_summary(book)
    BOOK_SUMMARY_CACHE[book_id] = (signature, summary)
    BOOK_SUMMARY_CACHE.move_to_end(book_id)
    while len(BOOK_SUMMARY_CACHE) > BOOK_SUMMARY_CACHE_COUNT:
        BOOK_SUMMARY_CACHE.popitem(last=False)
    BOOK_RECORD_CACHE.pop(book_id, None)
    weight = book_record_memory_size(book)
    if weight <= BOOK_RECORD_CACHE_BYTES:
        BOOK_RECORD_CACHE[book_id] = (signature, book, weight)
        while (len(BOOK_RECORD_CACHE) > BOOK_RECORD_CACHE_COUNT
               or sum(item[2] for item in BOOK_RECORD_CACHE.values()) > BOOK_RECORD_CACHE_BYTES):
            BOOK_RECORD_CACHE.popitem(last=False)
    return summary if summary_only else book


def apply_book_progress(book):
    try:
        saved = json.loads((book_dir(book["id"]) / "progress.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, UnicodeError):
        return book
    if not isinstance(saved, dict) or saved.get("content_revision", "") != book.get("content_revision", ""):
        return book
    progress = saved.get("progress")
    if (not isinstance(progress, dict)
            or any(type(progress.get(key)) is not int or progress[key] < 0 for key in ("chapter", "sentence"))):
        return book
    count = book.get("chapter_count", len(book.get("chapters", [])))
    if progress["chapter"] >= max(1, count):
        return book
    book["progress"] = dict(progress)
    book["progress_version"] = saved.get("progress_version", 0)
    book["progress_writer"] = saved.get("progress_writer", "")
    book["progress_sequence"] = saved.get("progress_sequence", 0)
    for key in ("updated_at", "last_opened_at"):
        value = saved.get(key)
        if type(value) in (int, float) and value >= 0:
            book[key] = max(book.get(key) or 0, value)
    return book


def read_book_record(book_id):
    with READER_IO_LOCK:
        return apply_book_progress(copy.deepcopy(read_book_base(book_id)))


def read_book_summary(book_id):
    with READER_IO_LOCK:
        return apply_book_progress(copy.deepcopy(read_book_base(book_id, summary_only=True)))


def write_book_progress(summary):
    # The caller holds the book's write lock; content changes get a new revision.
    write_json_atomic(book_dir(summary["id"]) / "progress.json", {
        "content_revision": summary.get("content_revision", ""),
        "progress": summary.get("progress") or {"chapter": 0, "sentence": 0},
        "progress_version": summary.get("progress_version", 0),
        "progress_writer": summary.get("progress_writer", ""),
        "progress_sequence": summary.get("progress_sequence", 0),
        "updated_at": summary.get("updated_at", 0),
        "last_opened_at": summary.get("last_opened_at", 0),
    })


def write_book_record(book):
    target_dir = book_dir(book["id"])
    with READER_IO_LOCK:
        target_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(target_dir, 0o700)
        write_json_atomic(book_record_path(book["id"]), book)
        forget_book_record(book["id"])


def book_summary(book):
    chapters = book.get("chapters", [])
    progress = book.get("progress", {})
    return {
        "id": book["id"],
        "title": book.get("title") or "未命名书籍",
        "author": book.get("author") or "",
        "format": book.get("format") or "",
        "content_revision": book.get("content_revision", ""),
        "txt_pending_parse": bool(book.get("txt_pending_parse")),
        "audio_revision": book.get("audio_revision", book.get("content_revision", "")),
        **reader_annotations.summary(book),
        "created_at": book.get("created_at", 0),
        "updated_at": book.get("updated_at", 0),
        "last_opened_at": book.get("last_opened_at") or book.get("updated_at") or book.get("created_at", 0),
        "chapter_count": len(chapters),
        "char_count": sum(int(chapter.get("char_count") or len(chapter.get("text", ""))) for chapter in chapters),
        "progress": progress,
        "progress_version": book.get("progress_version", 0),
    }


def display_chapter_title(chapter, index):
    title = clean_display_text(chapter.get("title") or "", 120)
    if title.lower() == "cover":
        return "封面"
    if title in {"未知", "目录", "Contents"}:
        return f"第 {index + 1} 章"
    return title or f"第 {index + 1} 章"


def book_chapter_summaries(book):
    return [
        {
            "index": chapter.get("index", index),
            "title": display_chapter_title(chapter, index),
            "level": max(1, min(int(chapter.get("level") or 1), 4)),
            "kind": chapter.get("kind", "chapter"),
            "char_count": int(chapter.get("char_count") or len(chapter.get("text", ""))),
            "cached": bool(chapter.get("cached") or chapter.get("text")),
        }
        for index, chapter in enumerate(book.get("chapters", []))
    ]


def rebuild_book_index():
    ensure_reader_dirs()
    with READER_IO_LOCK:
        summaries = []
        for path in READER_BOOK_DIR.glob("*/book.json"):
            try:
                summaries.append(read_book_summary(path.parent.name))
            except (OSError, json.JSONDecodeError, KeyError):
                continue
        summaries.sort(key=lambda item: (item.get("last_opened_at", 0), item.get("created_at", 0)), reverse=True)
        save_book_index(summaries)
        return summaries


def load_book_index_or_rebuild():
    books = load_book_index()
    if not all(isinstance(book, dict) and book.get("id") for book in books):
        return rebuild_book_index()
    record_ids = {path.parent.name for path in READER_BOOK_DIR.glob("*/book.json")}
    index_ids = {str(book["id"]) for book in books}
    if record_ids != index_ids or len(books) != len(index_ids):
        return rebuild_book_index()
    for book in books:
        apply_book_progress(book)
    books.sort(key=lambda item: (item.get("last_opened_at", 0), item.get("created_at", 0)), reverse=True)
    return books


def upsert_book_index(book):
    summary = book_summary(book)
    with READER_IO_LOCK:
        existing = load_book_index()
        previous = next((item for item in existing if isinstance(item, dict) and item.get("id") == summary["id"]), None)
        books = [
            item for item in existing
            if isinstance(item, dict) and item.get("id") != summary["id"]
        ]
        books.append(summary)
        books.sort(key=lambda item: (item.get("last_opened_at", 0), item.get("created_at", 0)), reverse=True)
        save_book_index(books)
    if previous is None or any(previous.get(key) != summary.get(key) for key in ("content_revision", "chapter_count")):
        schedule_tts_cache_stats_refresh(book_ids={book["id"]})
    return summary


def remove_from_book_index(book_id):
    with READER_IO_LOCK:
        books = [
            item for item in load_book_index()
            if isinstance(item, dict) and item.get("id") != book_id
        ]
        save_book_index(books)
    with TTS_CACHE_STATS_LOCK:
        timer = TTS_CACHE_STATS_STATE["stop_timers"].pop(book_id, None)
        if timer:
            timer.cancel()
        TTS_CACHE_STATS_STATE["stopped_books"].discard(book_id)
    schedule_tts_cache_stats_refresh(book_ids={book_id})


def decode_text_bytes(raw):
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "big5"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def infer_txt_author(text, filename_title=""):
    sources = [str(text or "")[:20_000], str(filename_title or "")]
    pattern = re.compile(r"(?:作者|著者|作\s*者)\s*[:：]\s*([^\r\n|｜]{1,80})", re.IGNORECASE)
    for source in sources:
        match = pattern.search(source)
        if not match:
            continue
        author = re.split(r"\s{2,}|[【\[]", match.group(1), maxsplit=1)[0]
        author = re.sub(r"\.(?:txt|text)$", "", author, flags=re.IGNORECASE)
        author = clean_display_text(author.strip(" \t　·•-_—=《》〈〉【】[]（）()"), 120)
        if author:
            return author
    return ""


def normalize_book_text(text, max_chars=MAX_BOOK_TEXT_CHARS):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = re.sub(r"\n{4,}", "\n\n\n", text)
    text = text.strip()
    if max_chars and len(text) > max_chars:
        text = text[:max_chars]
    return text


NOISY_CHAPTER_TITLES = {"", "未知", "cover", "contents", "目录", "table of contents"}
CHAPTER_NUM_CHARS = "一二三四五六七八九十百千万零〇两0123456789０１２３４５６７８９"
CHAPTER_TITLE_PATTERNS = [
    re.compile(r"^(第[一二三四五六七八九十百千万零〇两\d]{1,8}[章节回部篇集卷]\s*[^，。]{0,60})$"),
    re.compile(r"^([上中下前后][卷部篇集]\s*[^，。]{0,60})$"),
    re.compile(r"^((?:序章|楔子|引子|前言|后记|尾声|终章|番外|外传|附录|版权信息)\s*[^，。]{0,60})$"),
    re.compile(r"^([0-9０-９]{1,4}\s*[.．、]\s*[^，。]{1,70})$"),
    re.compile(r"^(Chapter\s+[0-9IVXLCDM]+[\s:：.-]*.{0,70})$", re.IGNORECASE),
]
PLAIN_CHAPTER_TITLE_PATTERNS = [
    re.compile(rf"^第[{CHAPTER_NUM_CHARS}]{{1,18}}[章节回部篇集卷]\s*[^。]{{0,90}}$", re.IGNORECASE),
    re.compile(rf"^第[{CHAPTER_NUM_CHARS}]{{1,18}}卷[^。]{{0,50}}第[{CHAPTER_NUM_CHARS}]{{1,18}}章[^。]{{0,90}}$", re.IGNORECASE),
    re.compile(r"^[上中下前后][卷部篇集]\s*[^。]{0,80}$", re.IGNORECASE),
    re.compile(r"^(?:序章|楔子|引子|前言|后记|尾声|终章|番外|外传|附录|版权信息)\s*[^。]{0,80}$", re.IGNORECASE),
    re.compile(r"^(?:[（(]\s*\d+\s*鲜币\s*[）)]\s*)?[0-9０-９]{1,5}\s*[.．、]\s*[^，。]{1,90}$", re.IGNORECASE),
    re.compile(r"^Chapter\s+[0-9IVXLCDM]+[\s:：.-]*.{0,90}$", re.IGNORECASE),
]


def is_noisy_title(value):
    title = normalize_title_text(value, 120)
    lower = title.strip().lower()
    if lower in NOISY_CHAPTER_TITLES:
        return True
    if re.fullmatch(r"\d{1,5}\.(?:gif|jpe?g|png|webp|bmp|svg)", lower):
        return True
    if re.fullmatch(r"(?:image|img|pic|figure)[-_]?\d{0,5}\.(?:gif|jpe?g|png|webp|bmp|svg)", lower):
        return True
    return False


def is_structural_title(value):
    title = normalize_title_text(value, 100)
    return any(pattern.fullmatch(title) for pattern in CHAPTER_TITLE_PATTERNS)


def normalize_plain_chapter_title(value):
    text = normalize_title_text(value, 120)

    def collapse_number(match):
        number = re.sub(r"\s+", "", match.group(1))
        return f"第{number}{match.group(2)}"

    text = re.sub(
        rf"^第\s*([{CHAPTER_NUM_CHARS}\s]{{1,18}})\s*([章节回部篇集卷])",
        collapse_number,
        text,
    )
    text = re.sub(r"^([上中下前后])\s*([卷部篇集])", r"\1\2", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def could_be_plain_chapter_title(value):
    text = str(value or "").strip()
    if not text or len(text) > 140:
        return False
    lower = text.lower()
    if re.fullmatch(r"\d{1,5}\.(?:gif|jpe?g|png|webp|bmp|svg)", lower):
        return False
    if re.search(r"(?:https?://|www\.|\.com|\.net|\.org|下载|书包网|更多精彩|点击|最新网址)", text, re.IGNORECASE):
        return False
    if re.match(r"^(?:[（(]\s*\d+\s*鲜币\s*[）)]\s*)?[0-9０-９]{1,5}\s*[.．、]\s*\S+", text):
        return True
    if re.match(r"^第\s*[" + CHAPTER_NUM_CHARS + r"\s]{1,22}\s*[章节回部篇集卷]", text):
        return True
    if re.match(r"^[上中下前后]\s*[卷部篇集]", text):
        return True
    if re.match(r"^(?:序章|楔子|引子|前言|后记|尾声|终章|番外|外传|附录|版权信息)", text):
        return True
    if re.match(r"^Chapter\s+[0-9IVXLCDM]+", text, re.IGNORECASE):
        return True
    return False


def is_plain_chapter_title(value):
    if not could_be_plain_chapter_title(value):
        return False
    title = normalize_plain_chapter_title(value)
    if not title or is_noisy_title(title):
        return False
    if len(title) > 120:
        return False
    if re.search(r"(?:https?://|www\.|\.com|\.net|\.org|下载|书包网|更多精彩|点击|最新网址)", title, re.IGNORECASE):
        return False
    # Parenthetical updates such as “（第二更）” are part of a
    # heading, not prose. Keep the display title, relax only enclosed commas.
    matching_title = re.sub(
        r"（[^（）\r\n]*）|\([^()\r\n]*\)",
        lambda match: match.group(0).replace("，", " ").replace(",", " "),
        title,
    )
    if matching_title.count("。") + matching_title.count("，") + matching_title.count(",") >= 2:
        return False
    if re.fullmatch(r"\d{1,5}\.[A-Za-z0-9_ -]{1,12}", title):
        return False
    return any(pattern.fullmatch(matching_title) for pattern in PLAIN_CHAPTER_TITLE_PATTERNS)


def infer_plain_prefix_title(text):
    lines = [normalize_plain_chapter_title(line.strip()) for line in text.splitlines()]
    lines = [line for line in lines if line and not is_noisy_title(line)]
    for line in lines[:24]:
        if re.fullmatch(r"(?:编者前言|前言|序言|序|自序|引言|声明|作者声明|内容简介|作者简介)", line):
            return line
    for line in lines[:4]:
        if re.search(r"(?:https?://|www\.|书包|下载|更多精彩)", line, re.IGNORECASE):
            continue
        if len(line) <= 40 and not re.search(r"[。！？!?]$", line):
            return line
    return "正文前内容"


def compact_epub_heading(title, next_line=""):
    title = normalize_title_text(title, 100)
    next_line = normalize_title_text(next_line, 60)
    if not title:
        return ""
    if re.fullmatch(r"第[一二三四五六七八九十百千万零〇两\d]{1,8}[章节回部篇集卷]", title) and 1 < len(next_line) <= 40:
        return f"{title} {next_line}"
    if re.fullmatch(r"[上中下前后][卷部篇集]", title) and 1 < len(next_line) <= 40:
        return f"{title} {next_line}"
    return title


def detect_chapter_title_from_lines(lines, fallback="", href=""):
    cleaned = [normalize_title_text(line, 100) for line in lines]
    cleaned = [line for line in cleaned if line and not is_noisy_title(line)]
    basename = posixpath.basename(str(href or "")).lower()
    if "cover" in basename and not cleaned:
        return "封面"
    for index, line in enumerate(cleaned[:12]):
        if is_structural_title(line):
            return compact_epub_heading(line, cleaned[index + 1] if index + 1 < len(cleaned) else "")
    if cleaned:
        first = cleaned[0]
        if len(first) <= 45 and not re.search(r"[。！？!?]$", first):
            return compact_epub_heading(first, cleaned[1] if len(cleaned) > 1 else "")
    return normalize_title_text(fallback, 100)


def chapter_title_from_text(text, fallback, href=""):
    title = detect_chapter_title_from_lines(text.splitlines(), fallback, href)
    if is_noisy_title(title):
        return "封面" if "cover" in posixpath.basename(str(href or "")).lower() else normalize_title_text(fallback, 100)
    return title or normalize_title_text(fallback, 100)


def split_plain_chapters(text):
    text = normalize_book_text(text, max_chars=None)
    if not text:
        raise ValueError("没有识别到可阅读文本")
    matches = []
    cursor = 0
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        title = normalize_plain_chapter_title(stripped)
        if stripped and is_plain_chapter_title(title):
            matches.append({"start": cursor, "title": title, "numeric_only": False})
        elif re.fullmatch(r"[0-9０-９]{1,5}[.．][0-9０-９]{1,5}", stripped):
            matches.append({"start": cursor, "title": title, "numeric_only": True})
        cursor += len(line)
    # A number-only dotted line is ambiguous. Its leading number must be
    # bracketed by recognized headings numbered n-1 and n+1; other decimals
    # and unanchored number lists retain their original paragraph placement.
    confirmed = []
    for index, match in enumerate(matches):
        if match["numeric_only"]:
            if index == 0 or index + 1 == len(matches):
                continue
            before, after = matches[index - 1], matches[index + 1]
            if before["numeric_only"] or after["numeric_only"]:
                continue
            previous_number = re.match(r"^([0-9０-９]{1,5})[.．、]", before["title"])
            next_number = re.match(r"^([0-9０-９]{1,5})[.．、]", after["title"])
            number = int(re.split(r"[.．]", match["title"], maxsplit=1)[0])
            if not previous_number or not next_number:
                continue
            if int(previous_number.group(1)) != number - 1 or int(next_number.group(1)) != number + 1:
                continue
        confirmed.append(match)
    matches = confirmed
    chapters = []
    if matches:
        prefix = text[:matches[0]["start"]].strip()
        if len(prefix) > 20:
            chapters.append({"title": infer_plain_prefix_title(prefix), "text": prefix})
        for index, match in enumerate(matches):
            start = match["start"]
            end = matches[index + 1]["start"] if index + 1 < len(matches) else len(text)
            body = text[start:end].strip()
            if body:
                chapters.append({"title": match["title"], "text": body})
    else:
        paragraphs = text.split("\n\n")
        current = []
        current_len = 0
        part = 1
        for paragraph in paragraphs:
            addition = len(paragraph)
            if current and current_len + addition > 12000:
                body = "\n\n".join(current).strip()
                chapters.append({"title": f"第 {part} 部分", "text": body})
                current = []
                current_len = 0
                part += 1
            current.append(paragraph)
            current_len += addition
        if current:
            body = "\n\n".join(current).strip()
            chapters.append({"title": f"第 {part} 部分", "text": body})
    return chapters


def parse_txt_book(path, title):
    text = decode_text_bytes(path.read_bytes())
    chapters = split_plain_chapters(text)
    return {"title": title, "author": infer_txt_author(text, title), "chapters": chapters}


def zip_path_join(base, href):
    target = posixpath.normpath(posixpath.join(base, unquote(href)))
    if target.startswith("../") or target == ".." or target.startswith("/"):
        raise ValueError("EPUB 文件路径不安全")
    return target


def read_zip_text(zf, name, max_bytes=MAX_EPUB_ENTRY_BYTES):
    try:
        info = zf.getinfo(name)
        if info.file_size > max_bytes:
            raise ValueError(f"EPUB 内文件过大：{name}")
        raw = zf.read(name)
    except KeyError as exc:
        raise ValueError(f"EPUB 缺少文件：{name}") from exc
    return decode_text_bytes(raw)


def parse_epub_xml(markup, label="XML"):
    raw = str(markup or "")
    if len(raw.encode("utf-8", errors="ignore")) > MAX_EPUB_XML_BYTES:
        raise ValueError(f"EPUB {label} 过大")
    if re.search(r"<!\s*ENTITY\b", raw, re.IGNORECASE):
        raise ValueError(f"EPUB {label} 包含不安全的实体声明")
    # EPUB 2 NCX commonly contains a harmless external DOCTYPE. ElementTree
    # does not need that DTD, so remove the declaration without resolving it.
    # Internal subsets remain rejected because they can declare entities.
    if re.search(r"<!\s*DOCTYPE\b[^>]*\[", raw, re.IGNORECASE | re.DOTALL):
        raise ValueError(f"EPUB {label} 包含不安全的内部 DTD")
    raw = re.sub(r"<!\s*DOCTYPE\b[^>]*>", "", raw, count=1, flags=re.IGNORECASE | re.DOTALL)
    if re.search(r"<!\s*DOCTYPE\b", raw, re.IGNORECASE):
        raise ValueError(f"EPUB {label} 的 DOCTYPE 格式无效")
    try:
        return ElementTree.fromstring(raw)
    except ElementTree.ParseError as exc:
        raise ValueError(f"EPUB {label} 格式无效") from exc


def locate_epub_container(zf):
    names = zf.namelist()
    if "META-INF/container.xml" in names:
        return "META-INF/container.xml", ""
    candidates = [
        name for name in names
        if name.lower().endswith("/meta-inf/container.xml") and not name.startswith("/")
    ]
    if not candidates:
        raise ValueError("EPUB 缺少文件：META-INF/container.xml")
    candidates.sort(key=lambda item: (item.count("/"), len(item)))
    container_path = candidates[0]
    root_prefix = container_path[: -len("META-INF/container.xml")]
    return container_path, root_prefix


def unwrap_nested_epub_zip(path):
    try:
        with zipfile.ZipFile(path) as outer:
            names = outer.namelist()
            try:
                locate_epub_container(outer)
                return False
            except ValueError:
                pass
            epub_names = [
                name for name in names
                if name.lower().endswith(".epub") and not name.endswith("/")
            ]
            if len(epub_names) != 1:
                return False
            info = outer.getinfo(epub_names[0])
            if info.file_size > MAX_BOOK_UPLOAD_BYTES:
                raise ValueError("书籍文件过大，最大 50MB")
            raw = outer.read(epub_names[0])
    except zipfile.BadZipFile:
        return False

    with zipfile.ZipFile(BytesIO(raw)) as inner:
        try:
            locate_epub_container(inner)
        except ValueError:
            return False
    path.write_bytes(raw)
    return True


def xml_find_text(root, names):
    for name in names:
        node = root.find(f".//{{*}}{name}")
        if node is not None and node.text:
            return clean_display_text(node.text, 160)
    return ""


def extract_html_text(markup):
    parser = XHTMLTextExtractor()
    parser.feed(markup)
    parser.close()
    return normalize_book_text(parser.text())


def extract_image_hrefs(markup, base_href):
    images = []
    for href in re.findall(r"""(?:src|href|xlink:href)\s*=\s*["']([^"']+)["']""", markup, re.IGNORECASE):
        clean_href = href.strip()
        if not clean_href or clean_href.startswith("data:"):
            continue
        path = clean_href.split("#", 1)[0].split("?", 1)[0]
        if Path(path).suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
            continue
        try:
            images.append(zip_path_join(posixpath.dirname(base_href), clean_href))
        except ValueError:
            continue
    seen = set()
    unique = []
    for href in images:
        if href not in seen:
            seen.add(href)
            unique.append(href)
    return unique


def extract_html_content_blocks(markup, base_href, available_names=None):
    parser = XHTMLContentExtractor(base_href)
    parser.feed(markup)
    parser.close()
    blocks = parser.content_blocks()
    if available_names is None:
        return blocks
    filtered = []
    for block in blocks:
        if block.get("type") == "image" and block.get("href") not in available_names:
            continue
        filtered.append(block)
    return filtered


def slice_content_blocks(blocks, start_fragment="", end_fragment=""):
    start_fragment = unquote(str(start_fragment or ""))
    end_fragment = unquote(str(end_fragment or ""))
    if not start_fragment and not end_fragment:
        return [block for block in blocks if block.get("type") != "anchor"]
    active = not start_fragment
    found_start = not start_fragment
    sliced = []
    for block in blocks:
        if block.get("type") == "anchor":
            anchor = block.get("id", "")
            if start_fragment and anchor == start_fragment:
                active = True
                found_start = True
                continue
            if active and end_fragment and anchor == end_fragment:
                break
            continue
        if active:
            sliced.append(block)
    if start_fragment and not found_start:
        return [block for block in blocks if block.get("type") != "anchor"]
    return sliced


def epub_href_key(href):
    base = unquote(str(href or "").split("#", 1)[0])
    return posixpath.normpath(base).lower()


def resolve_epub_href(base, href):
    href = str(href or "").strip()
    path_part, _, fragment = href.partition("#")
    source_href = zip_path_join(base, path_part)
    return source_href, unquote(fragment)


def local_xml_name(tag):
    return str(tag).rsplit("}", 1)[-1]


def flatten_text(node):
    return clean_display_text("".join(node.itertext()), 160)


def nav_entries_from_html(zf, manifest):
    entries = []
    nav_items = [
        item for item in manifest.values()
        if "nav" in str(item.get("properties", "")).split()
    ]
    for item in nav_items:
        try:
            root = parse_epub_xml(read_zip_text(zf, item["href"]), "导航文件")
        except Exception:
            continue
        nav_nodes = [
            node for node in root.iter()
            if local_xml_name(node.tag) == "nav" and "toc" in str(node.attrib.get("{http://www.idpf.org/2007/ops}type", node.attrib.get("epub:type", ""))).lower()
        ]
        if not nav_nodes:
            nav_nodes = [node for node in root.iter() if local_xml_name(node.tag) == "nav"]

        def child_nodes(node, name):
            return [child for child in list(node) if local_xml_name(child.tag) == name]

        def walk_list(list_node, level):
            for li in child_nodes(list_node, "li"):
                anchor = next((child for child in list(li) if local_xml_name(child.tag) in {"a", "span"}), None)
                nested_lists = [child for child in list(li) if local_xml_name(child.tag) in {"ol", "ul"}]
                href = anchor.attrib.get("href") if anchor is not None else ""
                title = flatten_text(anchor) if anchor is not None else ""
                if href and title:
                    try:
                        source_href, fragment = resolve_epub_href(posixpath.dirname(item["href"]), href)
                    except ValueError:
                        source_href, fragment = "", ""
                    if source_href:
                        entries.append({
                            "title": normalize_title_text(title, 120),
                            "href": source_href,
                            "fragment": fragment,
                            "level": level,
                        })
                for nested in nested_lists:
                    walk_list(nested, level + 1)

        for nav_node in nav_nodes:
            for list_node in child_nodes(nav_node, "ol") + child_nodes(nav_node, "ul"):
                walk_list(list_node, 1)
            if entries:
                return entries
    return entries


def ncx_entries(zf, manifest):
    ncx_item = next((item for item in manifest.values() if item.get("media_type") == "application/x-dtbncx+xml"), None)
    if not ncx_item:
        return []
    try:
        root = parse_epub_xml(read_zip_text(zf, ncx_item["href"]), "NCX 文件")
    except Exception:
        return []
    entries = []
    base = posixpath.dirname(ncx_item["href"])

    def walk(parent, level):
        for nav_point in parent.findall("./{*}navPoint"):
            content = nav_point.find("./{*}content")
            src = content.attrib.get("src") if content is not None else ""
            label = nav_point.find("./{*}navLabel")
            title = normalize_title_text(flatten_text(label if label is not None else nav_point), 120)
            if src and title:
                try:
                    source_href, fragment = resolve_epub_href(base, src)
                except ValueError:
                    source_href, fragment = "", ""
                if source_href:
                    entries.append({
                        "title": title,
                        "href": source_href,
                        "fragment": fragment,
                        "level": level,
                    })
            walk(nav_point, level + 1)

    nav_map = root.find(".//{*}navMap")
    walk(nav_map if nav_map is not None else root, 1)
    return entries


def nav_titles_by_href(zf, manifest):
    titles = {}
    nav_items = [
        item for item in manifest.values()
        if "nav" in str(item.get("properties", "")).split()
    ]
    for item in nav_items:
        try:
            root = parse_epub_xml(read_zip_text(zf, item["href"]), "导航文件")
        except Exception:
            continue
        for anchor in root.findall(".//{*}a"):
            href = anchor.attrib.get("href")
            title = flatten_text(anchor)
            if href and title:
                titles[epub_href_key(zip_path_join(posixpath.dirname(item["href"]), href))] = title
    return titles


def ncx_titles_by_href(zf, manifest):
    ncx_item = next((item for item in manifest.values() if item.get("media_type") == "application/x-dtbncx+xml"), None)
    if not ncx_item:
        return {}
    try:
        root = parse_epub_xml(read_zip_text(zf, ncx_item["href"]), "NCX 文件")
    except Exception:
        return {}
    titles = {}
    base = posixpath.dirname(ncx_item["href"])
    for nav_point in root.findall(".//{*}navPoint"):
        content = nav_point.find(".//{*}content")
        src = content.attrib.get("src") if content is not None else ""
        label = nav_point.find(".//{*}navLabel")
        title = flatten_text(label if label is not None else nav_point)
        if src and title:
            titles[epub_href_key(zip_path_join(base, src))] = title
    return titles


def epub_document_kind(href, text, image_count):
    basename = posixpath.basename(str(href or "")).lower()
    compact = normalize_title_text(text[:300], 300).lower()
    if "cover" in basename or ("titlepage" in basename and image_count):
        return "cover"
    if "copyright" in basename or "版权" in compact or "isbn" in compact:
        return "copyright"
    if "toc" in basename or compact in {"目录", "contents", "table of contents"}:
        return "toc"
    if not text.strip() and image_count:
        return "image"
    return "chapter"


def analyze_epub_spine_item(zf, href, nav_title, index):
    markup = read_zip_text(zf, href)
    text = extract_html_text(markup)
    images = [image for image in extract_image_hrefs(markup, href) if image in zf.namelist()]
    kind = epub_document_kind(href, text, len(images))
    lines = text.splitlines()
    detected = detect_chapter_title_from_lines(lines, "", href)
    title = ""
    nav_title = normalize_title_text(nav_title, 100)
    if nav_title and not is_noisy_title(nav_title):
        title = nav_title
    if detected and not is_noisy_title(detected):
        if not title or kind in {"chapter", "image"}:
            title = detected
    if not title:
        if kind == "cover":
            title = "封面"
        elif kind == "copyright":
            title = "版权信息"
        elif kind == "toc":
            title = "目录"
        elif kind == "image":
            title = f"插图页 {index + 1}"
        else:
            title = f"第 {index + 1} 章"
    return {
        "title": normalize_title_text(title, 100),
        "kind": kind,
        "char_count": len(text),
        "image_count": len(images),
    }


def epub_cover_item(opf, manifest):
    for item in manifest.values():
        if "cover-image" in str(item.get("properties", "")).split() and item.get("media_type", "").startswith("image/"):
            return item
    for meta in opf.findall(".//{*}metadata/{*}meta"):
        if meta.attrib.get("name", "").lower() == "cover":
            item = manifest.get(meta.attrib.get("content", ""))
            if item and item.get("media_type", "").startswith("image/"):
                return item
    candidates = [
        item for item in manifest.values()
        if item.get("media_type", "").startswith("image/") and "cover" in posixpath.basename(item.get("href", "")).lower()
    ]
    return candidates[0] if candidates else None


def epub_document_chapters(entries, blocks):
    """Resolve navigation targets to distinct readable positions in spine order."""
    content, anchors = [], {}
    for block in blocks:
        if block["type"] == "anchor":
            anchors.setdefault(block["id"], len(content))
        else:
            content.append(block)
    if not content:
        return []
    starts = {}
    for entry in entries:
        fragment = entry.get("fragment", "")
        offset = anchors.get(fragment) if fragment else 0
        if offset is not None and offset < len(content):
            starts.setdefault(offset, entry)
    # Broken links and a TOC starting after the preamble must not lose text.
    if not starts:
        starts[0] = {**entries[0], "fragment": ""}
    positions = sorted(starts)
    if positions[0] > 0:
        starts[0] = {**starts.pop(positions[0]), "fragment": ""}
        positions[0] = 0
    chapters = []
    for start, end in zip(positions, positions[1:] + [len(content)]):
        section = content[start:end]
        text = "\n\n".join(b["text"] for b in section if b["type"] == "text")
        chapters.append({**starts[start], "end_fragment": starts.get(end, {}).get("fragment", ""),
                         "char_count": len(normalize_book_text(text)),
                         "image_count": sum(b["type"] == "image" for b in section)})
    return chapters


def parse_epub_spine(path, fallback_title):
    with zipfile.ZipFile(path) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_EPUB_ENTRIES:
            raise ValueError("EPUB 内文件数量过多")
        total_size = sum(info.file_size for info in infos)
        if total_size > MAX_EPUB_UNCOMPRESSED_BYTES:
            raise ValueError("EPUB 解压后内容过大")
        container_path, root_prefix = locate_epub_container(zf)
        container = parse_epub_xml(read_zip_text(zf, container_path), "container.xml")
        rootfile = container.find(".//{*}rootfile")
        if rootfile is None or not rootfile.attrib.get("full-path"):
            raise ValueError("EPUB 目录文件无效")
        opf_path = zip_path_join(root_prefix, rootfile.attrib["full-path"])
        opf_base = posixpath.dirname(opf_path)
        opf = parse_epub_xml(read_zip_text(zf, opf_path), "OPF 文件")
        book_title = xml_find_text(opf, ["title"]) or fallback_title
        author = xml_find_text(opf, ["creator"])
        manifest = {}
        for item in opf.findall(".//{*}manifest/{*}item"):
            item_id = item.attrib.get("id")
            href = item.attrib.get("href")
            if item_id and href:
                manifest[item_id] = {
                    "href": zip_path_join(opf_base, href),
                    "media_type": item.attrib.get("media-type", ""),
                    "properties": item.attrib.get("properties", ""),
                }
        cover = epub_cover_item(opf, manifest)
        nav_entries = nav_entries_from_html(zf, manifest)
        if len(nav_entries) < 2:
            nav_entries = ncx_entries(zf, manifest)
        spine_docs = []
        spine_by_key = {}
        for itemref in opf.findall(".//{*}spine/{*}itemref"):
            item = manifest.get(itemref.attrib.get("idref"))
            if not item:
                continue
            media_type = item["media_type"]
            if media_type not in {"application/xhtml+xml", "text/html"}:
                continue
            analysis = analyze_epub_spine_item(
                zf,
                item["href"],
                "",
                len(spine_docs),
            )
            doc = {"item": item, "analysis": analysis}
            spine_docs.append(doc)
            spine_by_key[epub_href_key(item["href"])] = doc

        chapters = []
        used_sources = set()
        legacy_title = book_title
        if nav_entries:
            for entry in nav_entries:
                doc = spine_by_key.get(epub_href_key(entry["href"]))
                if not doc:
                    continue
                analysis = doc["analysis"]
                if analysis["kind"] in {"cover", "image", "toc"}:
                    continue
                title = normalize_title_text(entry.get("title") or analysis["title"], 120)
                legacy_title = title
                chapters.append({
                    "title": title,
                    "kind": analysis["kind"],
                    "level": max(1, min(int(entry.get("level") or 1), 4)),
                    "href": doc["item"]["href"],
                    "fragment": entry.get("fragment", ""),
                    "end_fragment": "",
                    "media_type": doc["item"].get("media_type", ""),
                    "char_count": analysis["char_count"],
                    "image_count": analysis["image_count"],
                    "cached": False,
                })
                used_sources.add(epub_href_key(doc["item"]["href"]))

        for doc in spine_docs:
            item = doc["item"]
            analysis = doc["analysis"]
            key = epub_href_key(item["href"])
            if key in used_sources or analysis["kind"] in {"cover", "image", "toc"}:
                continue
            chapters.append({
                "title": analysis["title"],
                "kind": analysis["kind"],
                "level": 1,
                "href": item["href"],
                "fragment": "",
                "end_fragment": "",
                "media_type": item.get("media_type", ""),
                "char_count": analysis["char_count"],
                "image_count": analysis["image_count"],
                "cached": False,
            })
        if not chapters:
            raise ValueError("EPUB 中没有识别到可阅读章节")
        # The spine defines reading order. Documents omitted from the TOC still
        # belong in their original position, not after the final TOC entry.
        spine_order = {epub_href_key(doc["item"]["href"]): index for index, doc in enumerate(spine_docs)}
        chapters.sort(key=lambda chapter: spine_order[epub_href_key(chapter["href"])])
        by_document = {}
        for chapter in chapters:
            by_document.setdefault(chapter["href"], []).append(chapter)
        chapters = []
        archive_names = set(zf.namelist())
        for href, entries in by_document.items():
            if len(entries) == 1 and not entries[0]["fragment"]:
                chapters.extend(entries)
                continue
            blocks = extract_html_content_blocks(read_zip_text(zf, href), href, archive_names)
            chapters.extend(epub_document_chapters(entries, blocks))
            del blocks
        return {"title": book_title, "legacy_title": legacy_title, "author": author, "chapters": chapters, "lazy": True, "cover": cover}


def parse_epub_chapter_content(path, href, fragment="", end_fragment=""):
    with zipfile.ZipFile(path) as zf:
        info = zf.getinfo(href)
        if info.file_size > MAX_EPUB_ENTRY_BYTES:
            raise ValueError("EPUB 章节内容过大")
        markup = read_zip_text(zf, href)
        all_blocks = extract_html_content_blocks(markup, href, set(zf.namelist()))
        blocks = slice_content_blocks(all_blocks, fragment, end_fragment)
        text_blocks = [block["text"] for block in blocks if block.get("type") == "text" and block.get("text")]
        images = [block["href"] for block in blocks if block.get("type") == "image" and block.get("href")]
        text = normalize_book_text("\n\n".join(text_blocks))
        # Older tables of contents can point at a trailing page break. Keep
        # that index empty so search and narration can continue to the next one.
        if not text and not images and not fragment and not end_fragment:
            raise ValueError("本章没有识别到可阅读内容")
        return {"text": text, "images": images, "blocks": blocks}


class EpubDisplayExtractor(XHTMLContentExtractor):
    """Replay the same block boundaries, retaining only safe presentation hints."""

    def __init__(self, href, archive):
        super().__init__(href)
        self.archive = archive
        self.rules = {}
        self.stack = []
        self.runs = []
        self.group = 0
        self.css_budget = 512 * 1024
        self.loaded_styles = set()
        self.inline_css = None
        self.remaining_runs = 60000
        self.in_svg = False

    def handle_starttag(self, tag, attrs):
        values = {k: v for k, v in attrs if v}
        if tag == "style":
            self.inline_css = []
        if tag == "link" and "stylesheet" in values.get("rel", "").lower() and self.css_budget:
            try:
                path = zip_path_join(posixpath.dirname(self.base_href), values.get("href", ""))
                if path.endswith(".css") and path in self.archive.NameToInfo and path not in self.loaded_styles:
                    self.loaded_styles.add(path)
                    css = read_zip_text(self.archive, path, self.css_budget)
                    self.css_budget -= self.archive.getinfo(path).file_size
                    self.rules.update(reader_epub.stylesheet(css))
            except ValueError:
                pass
        if tag == "svg" and not self.skip_depth:
            self.in_svg = True
        if tag in {"img", "image"} and (not self.skip_depth or (self.in_svg and self.skip_depth == 1)):
            # The text extractor skips SVG wrappers and repeated illustrations.
            # Keep embedded bitmap references only, never the SVG markup itself.
            path = self.image_href(attrs)
            if path in self.archive.NameToInfo and (self.in_svg or path in self.seen_images):
                if self.runs:
                    self.runs.append({"image": path, "text": ""})
                else:
                    self.blocks.append({"type": "extra_image", "href": path})
        super().handle_starttag(tag, attrs)
        if self.skip_depth:
            return
        if tag in self.BLOCK_TAGS or tag in {"img", "image"}:
            self.group += 1
        if tag in {"br", "hr", "img", "image", "meta", "link", "input", "wbr", "source"}:
            return
        if len(self.stack) >= 80:
            raise ValueError("EPUB 排版层级过深")
        path, _, anchor = values.get("href", "").partition("#")
        target = None
        if anchor and ":" not in path:
            try:
                linked = zip_path_join(posixpath.dirname(self.base_href), path) if path else self.base_href
                target = ("" if linked == self.base_href else linked, unquote(anchor))
            except ValueError:
                pass
        styles = reader_epub.element(tag, values, self.rules)
        scope = self.group if "note" in styles and tag in {"aside", "section", "div", "li", "p"} else None
        self.stack.append((tag, styles, target, unquote(values.get("id") or values.get("name", "")), scope))

    def handle_endtag(self, tag):
        if tag == "svg":
            self.in_svg = False
        if tag == "style" and self.inline_css is not None:
            self.rules.update(reader_epub.stylesheet("".join(self.inline_css)))
            self.inline_css = None
        super().handle_endtag(tag)
        if not self.skip_depth:
            if tag in self.BLOCK_TAGS:
                self.group += 1
            for i in range(len(self.stack) - 1, -1, -1):
                if self.stack[i][0] == tag:
                    del self.stack[i:]
                    break

    def handle_data(self, data):
        if self.inline_css is not None and len(data) <= self.css_budget:
            self.inline_css.append(data)
            self.css_budget -= len(data)
        if not self.skip_depth and data.strip():
            self.remaining_runs -= 1
            if self.remaining_runs < 0:
                raise ValueError("EPUB 排版片段过多")
            if not self.runs:
                self.styles = reader_epub.inherited_styles(
                    [frame for frame in self.stack if frame[0] in self.BLOCK_TAGS or frame[0] == "body"])
                self.styles = {style for style in self.styles if not style.startswith("color-")}
                self.anchors = [frame[3] for frame in self.stack if frame[3]]
                self.scope = next((frame[4] for frame in reversed(self.stack) if frame[4] is not None), None)
                self.ordered = any(frame[0] == "ol" for frame in self.stack)
            self.runs.append(reader_epub.text_run(data, self.stack))
        super().handle_data(data)

    def flush_text(self):
        count = len(self.blocks)
        super().flush_text()
        if len(self.blocks) > count:
            self.blocks[-1].update(styles=self.styles, anchors=self.anchors, runs=self.runs, group=self.group,
                                   scope=self.scope, ordered=self.ordered)
            trailing = []
            while self.runs and "image" in self.runs[-1]:
                trailing.append(self.runs.pop()["image"])
            self.blocks.extend({"type": "extra_image", "href": path} for path in reversed(trailing))
        self.runs = []


def epub_image_row(book, path):
    return {"type": "image", "src": url_for("api_book_asset", book_id=book["id"], asset_path=path), "alt": "插图"}


def epub_picture_pages(zf, book, index):
    # Image-only spine entries have no chapter/sentence index. Keep them adjacent
    # to their text without adding chapters or shifting saved reading positions.
    chapters = book["chapters"]
    href = chapters[index]["href"]
    first = not index or chapters[index - 1]["href"] != href
    last = index == len(chapters) - 1
    if not first and not last:
        return [], []
    container, prefix = locate_epub_container(zf)
    root = parse_epub_xml(read_zip_text(zf, container), "container.xml").find(".//{*}rootfile")
    if root is None:
        return [], []
    opf_path = zip_path_join(prefix, root.attrib["full-path"])
    opf = parse_epub_xml(read_zip_text(zf, opf_path), "OPF")
    paths = {item.get("id"): zip_path_join(posixpath.dirname(opf_path), item.get("href", ""))
             for item in opf.findall(".//{*}manifest/{*}item")
             if item.get("media-type") in {"application/xhtml+xml", "text/html"}}
    spine = [paths[item.get("idref")] for item in opf.findall(".//{*}spine/{*}itemref") if item.get("idref") in paths]
    position = spine.index(href)
    known = {chapter["href"] for chapter in chapters}
    start = position
    while start and spine[start - 1] not in known:
        start -= 1

    def pictures(pages):
        result = []
        budget = 1024 * 1024
        for page in pages[:24]:
            if page not in zf.NameToInfo or zf.getinfo(page).file_size > budget:
                continue
            budget -= zf.getinfo(page).file_size
            markup = read_zip_text(zf, page)
            if extract_html_text(markup):
                continue
            for image in extract_image_hrefs(markup, page):
                if image in zf.NameToInfo:
                    result.append({"type": "image", "href": image})
                    if len(result) >= 32:
                        return result
        return result

    return pictures(spine[start:position]) if first else [], pictures(spine[position + 1:]) if last else []


# Layout and note identification are derived from the same source for display
# and narration. Store no URLs, audio, or request-specific objects here.
EPUB_LAYOUT_CACHE = OrderedDict()
EPUB_LAYOUT_LOCK = threading.Lock()
EPUB_LAYOUT_BYTES = 16 * 1024 * 1024


def parse_epub_layout(zf, book, index, paragraphs):
    chapter = book["chapters"][index]
    parser = EpubDisplayExtractor(chapter["href"], zf)
    parser.feed(read_zip_text(zf, chapter["href"]))
    parser.close()
    blocks = parser.content_blocks()
    # Follow one hop to explicitly marked notes inside the same archive.
    # Never load external resources or recursively traverse other chapters.
    linked = {}
    remaining = 2 * 1024 * 1024

    def linked_notes(path):
        nonlocal remaining
        if path in linked:
            return linked[path]
        if (len(linked) >= 4 or path not in zf.NameToInfo
                or Path(path).suffix.lower() not in {".htm", ".html", ".xhtml"}
                or zf.getinfo(path).file_size > remaining):
            return {}
        linked[path] = {}
        remaining -= zf.getinfo(path).file_size
        try:
            other = EpubDisplayExtractor(path, zf)
            other.feed(read_zip_text(zf, path))
            other.close()
            groups, targets = reader_epub.note_groups(other.content_blocks())
            texts = {key: reader_epub.note_text(parts) for key, parts in groups.items()
                     if "note" in parts[0]["styles"]}
            linked[path] = {name: texts[key] for name, key in targets.items() if key in texts}
        except (ValueError, zipfile.BadZipFile):
            pass
        return linked[path]

    reader_epub.pair_notes(blocks, linked_notes)
    sliced = slice_content_blocks(blocks, chapter.get("fragment"), chapter.get("end_fragment"))
    rows = [row for row in paragraphs if row.get("type") != "image"]
    notes = reader_epub.decorate(rows, sliced)
    displayed = []
    position = 0
    for block in sliced:
        if block["type"] == "text":
            if position >= len(rows):
                raise ValueError("EPUB 正文与排版不匹配")
            displayed.append(rows[position])
            position += 1
        elif block.get("href") in zf.NameToInfo:
            displayed.append({"type": "image", "href": block["href"]})
    if position != len(rows):
        raise ValueError("EPUB 正文与排版不匹配")
    try:
        before, after = epub_picture_pages(zf, book, index)
    except (KeyError, ValueError):
        before, after = [], []
    return {"paragraphs": before + displayed + after, "notes": notes}


def epub_layout(book, index, paragraphs):
    chapter = book["chapters"][index]
    if book.get("format") != "epub" or not chapter.get("href"):
        return None
    try:
        source = book_dir(book["id"]) / book["stored_name"]
        with chapter_parse_lock(book["id"], index):
            key = (book["id"], book.get("content_revision"), book_file_signature(source.stat()), index,
                   chapter["href"], chapter.get("fragment"), chapter.get("end_fragment"))
            with EPUB_LAYOUT_LOCK:
                if key in EPUB_LAYOUT_CACHE:
                    EPUB_LAYOUT_CACHE.move_to_end(key)
                    return EPUB_LAYOUT_CACHE[key][0]
            with zipfile.ZipFile(source) as zf:
                layout = parse_epub_layout(zf, book, index, paragraphs)
            size = book_record_memory_size(layout)
            if size <= EPUB_LAYOUT_BYTES:
                with EPUB_LAYOUT_LOCK:
                    EPUB_LAYOUT_CACHE[key] = (layout, size)
                    while len(EPUB_LAYOUT_CACHE) > 64 or sum(v[1] for v in EPUB_LAYOUT_CACHE.values()) > EPUB_LAYOUT_BYTES:
                        EPUB_LAYOUT_CACHE.popitem(last=False)
            return layout
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        app.logger.info("EPUB presentation unavailable for chapter %s", index)
        return None


def apply_epub_display(book, index, payload):
    layout = epub_layout(book, index, payload["paragraphs"])
    if not layout:
        return
    # Resolve private asset URLs only in the current reader request.
    payload.update(copy.deepcopy(layout), epub=True)
    for row in payload["paragraphs"]:
        if row.get("type") == "image":
            row.update(epub_image_row(book, row.pop("href")))
        for sentence in row.get("sentences", []):
            for run in sentence.get("runs", []):
                if "image" in run:
                    run["image"] = url_for("api_book_asset", book_id=book["id"], asset_path=run["image"])


def parse_pdf_book(path, fallback_title):
    return reader_pdf.parse_book(path, fallback_title, MAX_PDF_PAGES, MAX_BOOK_TEXT_CHARS)


def parse_book_file(path, original_name):
    suffix = path.suffix.lower()
    title = Path(original_name).stem or "未命名书籍"
    if suffix == ".txt":
        parsed = parse_txt_book(path, title)
    elif suffix == ".epub":
        parsed = parse_epub_spine(path, title)
    elif suffix == ".pdf":
        parsed = parse_pdf_book(path, title)
    else:
        raise ValueError("仅支持 TXT、EPUB、PDF")
    if parsed.get("lazy"):
        chapters = [
            {
                "index": index,
                "title": chapter["title"],
                "kind": chapter.get("kind", "chapter"),
                "level": max(1, min(int(chapter.get("level") or 1), 4)),
                "href": chapter["href"],
                "fragment": chapter.get("fragment", ""),
                "end_fragment": chapter.get("end_fragment", ""),
                "media_type": chapter.get("media_type", ""),
                "char_count": int(chapter.get("char_count") or 0),
                "image_count": int(chapter.get("image_count") or 0),
                "cached": False,
            }
            for index, chapter in enumerate(parsed["chapters"])
            if chapter.get("href")
        ]
    else:
        chapters = [
            {"index": index, "title": chapter["title"], "text": chapter["text"], "char_count": len(chapter["text"])}
            for index, chapter in enumerate(parsed["chapters"])
            if chapter.get("text")
        ]
    if not chapters:
        raise ValueError("没有识别到可阅读章节")
    return {
        "title": clean_display_text(parsed.get("title") or title, 160),
        "legacy_title": clean_display_text(parsed.get("legacy_title") or "", 160),
        "author": clean_display_text(parsed.get("author") or "", 120),
        "lazy": bool(parsed.get("lazy")),
        "cover": parsed.get("cover"),
        "chapters": chapters,
    }


def save_epub_cover(path, book_id, cover):
    if not cover or not cover.get("href"):
        return ""
    media_type = cover.get("media_type", "")
    extensions = {
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
        "image/gif": ".gif",
    }
    suffix = extensions.get(media_type.lower()) or Path(cover["href"]).suffix.lower()
    if suffix not in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
        return ""
    with zipfile.ZipFile(path) as zf:
        info = zf.getinfo(cover["href"])
        if info.file_size > 5 * 1024 * 1024:
            return ""
        raw = zf.read(cover["href"])
    cover_name = f"cover{'.jpg' if suffix == '.jpeg' else suffix}"
    cover_path = book_dir(book_id) / cover_name
    write_private_bytes_atomic(cover_path, raw)
    return cover_name


TXT_EDIT_LEASE_SECONDS = 300


def read_txt_edit_lease(book_id):
    path = book_dir(book_id) / ".editor-lease.json"
    try:
        lease = json.loads(path.read_text())
        if lease.get("expires", 0) > time.time():
            return lease
    except FileNotFoundError:
        pass
    return None


def owns_txt_edit_lease(book_id):
    lease = read_txt_edit_lease(book_id)
    token = request.headers.get("X-Editor-Token", "")
    return bool(lease and token and secrets.compare_digest(lease["token"], token))


def editor_lock_error():
    return jsonify({"error": "本书正在其他页面编辑，或本页编辑锁已过期。请退出后重新打开", "code": "editor_lock_lost"}), 423


def serialize_book_write(view):
    @wraps(view)
    def wrapped(book_id, *args, **kwargs):
        if request.method == "GET" and view.__name__ != "api_book_detail":
            return view(book_id, *args, **kwargs)
        if not require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            directory = book_dir(book_id)
            if not directory.exists():
                raise FileNotFoundError("书籍不存在")
            with (directory / ".text-edit.lock").open("a+b") as lock:
                os.chmod(lock.name, 0o600)
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return jsonify({"error": "书籍正在更新，请稍后重试"}), 409
                if view.__name__ != "api_txt_edit_lease":
                    lease = read_txt_edit_lease(book_id)
                    if view.__name__ in {"api_book_text", "api_book_text_backup"}:
                        if not owns_txt_edit_lease(book_id):
                            return editor_lock_error()
                    elif view.__name__ not in {"api_book_progress", "api_book_detail"} and lease:
                        return jsonify({"error": "本书正在全文编辑，请退出编辑页面后再操作"}), 423
                    if view.__name__ in {"api_book_clear_toc", "api_txt_chapter_title_update", "api_txt_chapter_title_delete", "api_txt_chapter_split"} and read_book_record(book_id).get("txt_pending_parse"):
                        return jsonify({"error": "原文有尚未解析的修改，请先重新解析书籍"}), 409
                result = view(book_id, *args, **kwargs)
                if view.__name__ in {"api_book_text", "api_book_text_backup"}:
                    try:
                        if owns_txt_edit_lease(book_id):
                            lease = read_txt_edit_lease(book_id)
                            lease["expires"] = time.time() + TXT_EDIT_LEASE_SECONDS
                            write_json_atomic(directory / ".editor-lease.json", lease)
                    except OSError:
                        # A failed renewal must not turn a committed save into an error.
                        app.logger.warning("editor lease renewal failed book=%s", book_id)
                return result
        except FileNotFoundError:
            return jsonify({"error": "书籍不存在"}), 404
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
    return wrapped


def invalidate_book_search(book):
    token = uuid.uuid4().hex
    write_private_text_atomic(book_dir(book["id"]) / "search-revision", token)
    book["content_revision"] = token
    book.pop("audio_revision", None)
    book.get("progress", {}).pop("percent", None)


def search_chapter_paragraphs(book, chapter_index):
    # Do not materialize all EPUB chapters or rewrite book.json while indexing.
    chapter = book["chapters"][chapter_index]
    if book.get("format") == "epub" and chapter.get("href"):
        chapter = parse_epub_chapter_content(
            book_dir(book["id"]) / book["stored_name"], chapter["href"],
            chapter.get("fragment", ""), chapter.get("end_fragment", ""))
    blocks = chapter.get("blocks") or []
    paragraphs = [block.get("text", "").strip() for block in blocks if block.get("type") == "text"]
    if not paragraphs and not blocks:
        paragraphs = fallback_display_paragraphs(book, chapter.get("text", ""))
    for paragraph in paragraphs:
        if paragraph:
            sentences, cursor = [], 0
            for sentence in split_sentences(paragraph):
                offset = paragraph.find(sentence, cursor)
                if offset < 0:
                    sentences.append(sentence)
                else:
                    end = offset + len(sentence)
                    sentences.append(paragraph[cursor:end])
                    cursor = end
            yield sentences


def txt_source_snapshot(book_id):
    book = read_book_record(book_id)
    if book.get("format") != "txt":
        raise ValueError("全文编辑仅支持 TXT 书籍")
    name = book.get("stored_name", "")
    if not name or Path(name).name != name:
        raise ValueError("书籍源文件缺失")
    path = book_dir(book_id) / name
    raw = path.read_bytes()
    token = hashlib.sha256(raw + reader_search.revision(book_dir(book_id)).encode()).hexdigest()
    return book, path, raw, token


def reparse_book_record(book_id):
    book = read_book_record(book_id)
    stored_name = book.get("stored_name")
    if not stored_name:
        raise ValueError("书籍源文件缺失")
    source_path = book_dir(book_id) / stored_name
    if not source_path.exists():
        raise ValueError("书籍源文件不存在")
    parsed = parse_book_file(source_path, book.get("original_name") or stored_name)
    cache_dir = book_chapter_cache_dir(book_id)
    if cache_dir.exists():
        shutil.rmtree(cache_dir)
    cover_name = book.get("cover_name", "")
    if book.get("format") == "epub":
        new_cover = save_epub_cover(source_path, book_id, parsed.get("cover"))
        cover_name = new_cover or cover_name
    progress = remap_book_progress(book, parsed)
    now = int(time.time())
    updated = {
        **book,
        "title": refreshed_book_title(book, parsed),
        "author": book.get("author", "") if book.get("author_manually_set") else parsed.get("author", ""),
        "cover_name": cover_name,
        "lazy": bool(parsed.get("lazy")),
        "metadata_version": CHAPTER_CACHE_VERSION,
        "updated_at": now,
        "progress": progress,
        "chapters": parsed["chapters"],
    }
    updated.pop("txt_pending_parse", None)
    invalidate_book_search(updated)
    write_book_record(updated)
    upsert_book_index(updated)
    return updated


def clear_txt_book_toc(book_id):
    book = read_book_record(book_id)
    if book.get("format") != "txt":
        raise ValueError("清除目录信息仅支持 TXT 文件")
    stored_name = book.get("stored_name")
    if not stored_name:
        raise ValueError("书籍源文件缺失")
    source_path = book_dir(book_id) / stored_name
    if source_path.exists():
        text = normalize_book_text(decode_text_bytes(source_path.read_bytes()), max_chars=None)
    else:
        text = normalize_book_text("\n\n".join(
            chapter.get("text", "") for chapter in book.get("chapters", []) if chapter.get("text")
        ))
    if not text:
        raise ValueError("没有识别到可阅读文本")
    cache_dir = book_chapter_cache_dir(book_id)
    if cache_dir.exists():
        shutil.rmtree(cache_dir)
    now = int(time.time())
    updated = {
        **book,
        "lazy": False,
        "metadata_version": CHAPTER_CACHE_VERSION,
        "updated_at": now,
        "progress": {"chapter": 0, "sentence": 0},
        "chapters": [{
            "index": 0,
            "title": "全文",
            "kind": "chapter",
            "level": 1,
            "text": text,
            "char_count": len(text),
        }],
    }
    invalidate_book_search(updated)
    write_book_record(updated)
    upsert_book_index(updated)
    return updated


def reindex_chapters(chapters):
    normalized = []
    for index, chapter in enumerate(chapters):
        text = chapter.get("text", "")
        normalized.append({
            **chapter,
            "index": index,
            "kind": chapter.get("kind", "chapter"),
            "level": max(1, min(int(chapter.get("level") or 1), 4)),
            "text": text,
            "char_count": len(text),
        })
    return normalized


def update_txt_chapter_title(book_id, chapter_index, title):
    book = read_book_record(book_id)
    if book.get("format") != "txt":
        raise ValueError("目录编辑仅支持 TXT 文件")
    chapters = book.get("chapters", [])
    if chapter_index < 0 or chapter_index >= len(chapters):
        raise ValueError("章节不存在")
    title = clean_display_text(title, 120)
    if not title:
        raise ValueError("标题不能为空")
    chapters[chapter_index]["title"] = title
    chapters[chapter_index]["char_count"] = len(chapters[chapter_index].get("text", ""))
    book["chapters"] = reindex_chapters(chapters)
    book["updated_at"] = int(time.time())
    invalidate_book_search(book)
    write_book_record(book)
    upsert_book_index(book)
    return book


def delete_txt_chapter_title(book_id, chapter_index):
    book = read_book_record(book_id)
    if book.get("format") != "txt":
        raise ValueError("目录编辑仅支持 TXT 文件")
    chapters = book.get("chapters", [])
    if len(chapters) <= 1:
        raise ValueError("至少需要保留一个章节")
    if chapter_index < 0 or chapter_index >= len(chapters):
        raise ValueError("章节不存在")
    removed = chapters.pop(chapter_index)
    if chapter_index == 0:
        chapters[0]["text"] = "\n\n".join(part for part in [removed.get("text", ""), chapters[0].get("text", "")] if part)
    else:
        chapters[chapter_index - 1]["text"] = "\n\n".join(part for part in [chapters[chapter_index - 1].get("text", ""), removed.get("text", "")] if part)
    progress = book.get("progress") or {"chapter": 0, "sentence": 0}
    current = int(progress.get("chapter") or 0)
    if current == chapter_index:
        progress["chapter"] = max(0, chapter_index - 1)
        progress["sentence"] = 0
    elif current > chapter_index:
        progress["chapter"] = current - 1
    book["progress"] = progress
    book["chapters"] = reindex_chapters(chapters)
    book["updated_at"] = int(time.time())
    invalidate_book_search(book)
    write_book_record(book)
    upsert_book_index(book)
    return book


def txt_chapter_lines(book_id, chapter_index):
    book = read_book_record(book_id)
    if book.get("format") != "txt":
        raise ValueError("目录编辑仅支持 TXT 文件")
    chapters = book.get("chapters", [])
    if chapter_index < 0 or chapter_index >= len(chapters):
        raise ValueError("章节不存在")
    text = chapters[chapter_index].get("text", "")
    lines = []
    for index, line in enumerate(text.splitlines()):
        stripped = clean_display_text(line, 160)
        if not stripped:
            continue
        lines.append({
            "index": index,
            "text": stripped,
            "candidate": is_plain_chapter_title(stripped),
        })
    return book, lines


def split_txt_chapter_at_line(book_id, chapter_index, line_index, title=""):
    book = read_book_record(book_id)
    if book.get("format") != "txt":
        raise ValueError("目录编辑仅支持 TXT 文件")
    chapters = book.get("chapters", [])
    if chapter_index < 0 or chapter_index >= len(chapters):
        raise ValueError("章节不存在")
    chapter = chapters[chapter_index]
    lines = chapter.get("text", "").splitlines(keepends=True)
    if line_index < 0 or line_index >= len(lines):
        raise ValueError("行不存在")
    chosen = clean_display_text(title or lines[line_index], 120)
    if not chosen:
        raise ValueError("标题不能为空")
    if line_index == 0:
        chapter["title"] = chosen
    else:
        before = "".join(lines[:line_index]).strip()
        after = "".join(lines[line_index:]).strip()
        if not before or not after:
            raise ValueError("请选择章节中间的非空行作为新标题")
        chapter["text"] = before
        chapters.insert(chapter_index + 1, {
            "title": chosen,
            "kind": "chapter",
            "level": 1,
            "text": after,
            "char_count": len(after),
        })
    book["chapters"] = reindex_chapters(chapters)
    book["updated_at"] = int(time.time())
    invalidate_book_search(book)
    write_book_record(book)
    upsert_book_index(book)
    return book


def refreshed_book_title(book, parsed):
    if (book.get("format") == "epub" and not book.get("title_manually_set")
            and book.get("title") == parsed.get("legacy_title")):
        return parsed["title"]
    return book.get("title") or parsed["title"]


def remap_book_progress(book, parsed):
    progress = dict(book.get("progress") or {"chapter": 0, "sentence": 0})
    old_chapters = book.get("chapters", [])
    old_index = max(0, min(int(progress.get("chapter") or 0), max(len(old_chapters) - 1, 0)))
    if book.get("format") == "epub" and old_chapters:
        old = old_chapters[old_index]
        positions = {chapter.get("fragment", ""): index for index, chapter in enumerate(parsed["chapters"])
                     if chapter.get("href") == old.get("href")}
        fragment = old.get("fragment", "")
        if fragment in positions:
            progress["chapter"] = positions[fragment]
        elif positions:
            # A removed page break belongs to the preceding section in this document.
            progress["chapter"] = next((positions[c.get("fragment", "")] for c in reversed(old_chapters[:old_index])
                                        if c.get("href") == old.get("href") and c.get("fragment", "") in positions),
                                       min(positions.values()))
            progress["sentence"] = 0
    elif book.get("format") == "pdf" and old_chapters and progress.get("sentence", 0) > 0:
        # Reflow changes sentence boundaries. Prefer the same passage over the
        # old sentence number when upgrading an already imported PDF.
        old_sentences = [s for p in fallback_display_paragraphs(book, old_chapters[old_index].get("text", "")) for s in split_sentences(p)]
        new_index = min(old_index, len(parsed["chapters"]) - 1)
        new_sentences = [s for p in fallback_display_paragraphs(book, parsed["chapters"][new_index].get("text", "")) for s in split_sentences(p)]
        normalized = [re.sub(r"\s+", "", s).casefold() for s in new_sentences]
        start = int(progress["sentence"])
        for old_sentence in old_sentences[start:start + 6]:
            anchor = re.sub(r"\s+", "", old_sentence).casefold()[:48]
            match = next((i for i, text in enumerate(normalized) if len(anchor) >= 16 and anchor in text), None)
            if match is not None:
                progress["sentence"] = match
                break
        else:
            progress["sentence"] = min(start, max(0, len(new_sentences) - 1))
    progress["chapter"] = max(0, min(int(progress.get("chapter") or 0), max(len(parsed["chapters"]) - 1, 0)))
    progress["sentence"] = max(0, int(progress.get("sentence") or 0))
    return progress


def refresh_book_chapter_metadata(book):
    if book.get("format") not in {"epub", "pdf"} or book.get("metadata_version") == CHAPTER_CACHE_VERSION:
        return book
    stored_name = book.get("stored_name")
    if not stored_name:
        return book
    source_path = book_dir(book["id"]) / stored_name
    try:
        parsed = parse_book_file(source_path, book.get("original_name") or stored_name)
    except Exception:
        return book
    cache_dir = book_chapter_cache_dir(book["id"])
    if cache_dir.exists():
        shutil.rmtree(cache_dir)
    progress = remap_book_progress(book, parsed)
    book["title"] = refreshed_book_title(book, parsed)
    if not book.get("author_manually_set"):
        book["author"] = parsed.get("author", book.get("author", ""))
    book["lazy"] = bool(parsed.get("lazy"))
    book["chapters"] = parsed["chapters"]
    book["progress"] = progress
    book["metadata_version"] = CHAPTER_CACHE_VERSION
    book["updated_at"] = int(time.time())
    invalidate_book_search(book)
    write_book_record(book)
    upsert_book_index(book)
    delete_tts_offline_refs(book["id"])
    return book


def split_long_sentence(text, max_chars=220):
    text = text.strip()
    if len(text) <= max_chars:
        return [text] if text else []

    def split_by_pattern(value, pattern):
        pieces = []
        current = ""
        for chunk in re.split(pattern, value):
            if not chunk:
                continue
            candidate = f"{current}{chunk}"
            if current and len(candidate) > max_chars:
                pieces.append(current.strip())
                current = chunk
            else:
                current = candidate
        if current.strip():
            pieces.append(current.strip())
        return pieces

    def normalize_oversized(parts, pattern=None):
        normalized = []
        for part in parts:
            if len(part) <= max_chars:
                normalized.append(part)
            elif pattern:
                normalized.extend(normalize_oversized(split_by_pattern(part, pattern)))
            else:
                for start in range(0, len(part), max_chars):
                    piece = part[start:start + max_chars].strip()
                    if piece:
                        normalized.append(piece)
        return normalized

    punctuation_parts = split_by_pattern(text, r"([，,、：:])")
    space_parts = normalize_oversized(punctuation_parts, r"(\s+)")
    return normalize_oversized(space_parts)


def split_sentences(paragraph):
    chunks = re.split(r"(?<=[。！？!?；;])\s*|(?<=[.!?])\s+", paragraph.strip())
    sentences = []
    for chunk in chunks:
        chunk = chunk.strip()
        if not chunk:
            continue
        sentences.extend(split_long_sentence(chunk))
    return sentences


def plain_text_display_paragraphs(text):
    lines = []
    for line in str(text or "").splitlines():
        line = line.strip()
        if line:
            lines.append(line)
    return lines


def fallback_display_paragraphs(book, text):
    if book.get("format") == "txt":
        return plain_text_display_paragraphs(text)
    return [paragraph.strip() for paragraph in re.split(r"\n{2,}", str(text or "")) if paragraph.strip()]


def ensure_chapter_text(book, chapter_index):
    chapters = book.get("chapters", [])
    if chapter_index < 0 or chapter_index >= len(chapters):
        raise IndexError("章节不存在")
    chapter = chapters[chapter_index]
    if chapter.get("text"):
        return chapter
    if book.get("format") != "epub" or not chapter.get("href"):
        return chapter

    lock = chapter_parse_lock(book["id"], chapter_index)
    with lock:
        chapters = book.get("chapters", [])
        chapter = chapters[chapter_index]
        if chapter.get("text"):
            return chapter
        if book.get("format") != "epub" or not chapter.get("href"):
            return chapter

        with READER_IO_LOCK:
            if read_book_summary(book["id"]).get("content_revision", "") != book.get("content_revision", ""):
                raise ValueError("书籍已更新，请重新打开")
            cache_path = book_chapter_cache_path(book["id"], chapter_index)
            if cache_path.exists():
                try:
                    cached = json.loads(cache_path.read_text(encoding="utf-8"))
                except (FileNotFoundError, ValueError):
                    cached = None
                if reader_records.valid_epub_chapter_cache(
                        cached, chapter_index, book.get("content_revision", ""), CHAPTER_CACHE_VERSION):
                    chapter.update({
                        "title": chapter.get("title") or cached.get("title") or f"第 {chapter_index + 1} 章",
                        "text": cached.get("text", ""),
                        "images": cached.get("images", []),
                        "blocks": cached.get("blocks", []),
                        "char_count": int(cached.get("char_count") or len(cached.get("text", ""))),
                        "cached": True,
                    })
                    return chapter
        stored_name = book.get("stored_name")
        if not stored_name:
            raise ValueError("书籍源文件缺失")
        source_path = book_dir(book["id"]) / stored_name
        content = parse_epub_chapter_content(
            source_path,
            chapter["href"],
            chapter.get("fragment", ""),
            chapter.get("end_fragment", ""),
        )
        text = content["text"]
        images = content["images"]
        blocks = content.get("blocks", [])
        # The persisted TOC title belongs to the backup layout, not the lazy text cache.
        chapter_title = chapter.get("title") or chapter_title_from_text(text, f"第 {chapter_index + 1} 章", chapter["href"])
        cached = {
            "parser_version": CHAPTER_CACHE_VERSION,
            "index": chapter_index,
            "title": chapter_title,
            "text": text,
            "images": images,
            "blocks": blocks,
            "char_count": len(text),
        }
        chapter.update({
            "title": chapter_title,
            "text": text,
            "images": images,
            "blocks": blocks,
            "char_count": len(text),
            "cached": True,
        })
        with READER_IO_LOCK:
            latest_book = read_book_record(book["id"])
            if latest_book.get("content_revision", "") != book.get("content_revision", ""):
                raise ValueError("书籍已更新，请重新打开")
            cached["content_revision"] = book.get("content_revision", "")
            write_json_atomic(cache_path, cached)
            latest_chapters = latest_book.get("chapters", [])
            if chapter_index < len(latest_chapters):
                latest_chapters[chapter_index].update({
                    "char_count": len(text),
                    "cached": True,
                })
                latest_chapters[chapter_index].pop("text", None)
                latest_book["chapters"] = latest_chapters
                latest_book["updated_at"] = int(time.time())
                write_book_record(latest_book)
                upsert_book_index(latest_book)
        return chapter


def chapter_payload(book, chapter_index, include_book=True):
    chapters = book.get("chapters", [])
    if chapter_index < 0 or chapter_index >= len(chapters):
        raise IndexError("章节不存在")
    chapter = ensure_chapter_text(book, chapter_index)
    paragraphs = []
    sentence_counter = 0
    blocks = chapter.get("blocks") or []
    if not blocks and chapter.get("images"):
        blocks = [{"type": "image", "href": href} for href in chapter.get("images", [])]
    if blocks:
        paragraph_index = 0
        image_index = 0
        for block in blocks:
            if block.get("type") == "image" and block.get("href"):
                paragraphs.append({
                    "index": f"image-{image_index}",
                    "type": "image",
                    "src": url_for("api_book_asset", book_id=book["id"], asset_path=block["href"]) if has_request_context() else "",
                    "alt": chapter.get("title") or f"插图 {image_index + 1}",
                })
                image_index += 1
                continue
            if block.get("type") != "text":
                continue
            paragraph = block.get("text", "").strip()
            if not paragraph:
                continue
            sentences = []
            for sentence in split_sentences(paragraph):
                sentences.append({
                    "id": f"{chapter_index}-{sentence_counter}",
                    "index": sentence_counter,
                    "text": sentence,
                })
                sentence_counter += 1
            if sentences:
                paragraphs.append({"index": paragraph_index, "sentences": sentences})
                paragraph_index += 1
    for paragraph_index, paragraph in enumerate(fallback_display_paragraphs(book, chapter.get("text", "")) if not paragraphs else []):
        sentences = []
        for sentence in split_sentences(paragraph):
            sentences.append({
                "id": f"{chapter_index}-{sentence_counter}",
                "index": sentence_counter,
                "text": sentence,
            })
            sentence_counter += 1
        if sentences:
            paragraphs.append({"index": paragraph_index, "sentences": sentences})
    result = {
        "chapter": {
            "index": chapter_index,
            "title": chapter.get("title") or f"第 {chapter_index + 1} 章",
            "paragraphs": paragraphs,
            "sentence_count": sentence_counter,
            "char_count": int(chapter.get("char_count") or len(chapter.get("text", ""))),
        },
    }
    if include_book:
        result["book"] = book_summary(book)
    return result


load_dotenv()
app = Flask(__name__)
app.secret_key = load_or_create_secret_key()
app.config.update(
    TEMPLATES_AUTO_RELOAD=True,
    MAX_CONTENT_LENGTH=MAX_BOOK_UPLOAD_BYTES,
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
    SESSION_REFRESH_EACH_REQUEST=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=env_flag("SESSION_COOKIE_SECURE", False),
)


def setup_logging():
    LOG_DIR.mkdir(mode=0o700, exist_ok=True)
    os.chmod(LOG_DIR, 0o700)
    handler = RotatingFileHandler(
        LOG_DIR / "app.log",
        maxBytes=2 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    handler.setLevel(logging.INFO)
    app.logger.setLevel(logging.INFO)
    app.logger.addHandler(handler)
    try:
        os.chmod(LOG_DIR / "app.log", 0o600)
    except OSError:
        pass


setup_logging()


def request_host_matches(url_value):
    parsed = urlparse(url_value or "")
    return bool(parsed.netloc) and parsed.netloc == request.host


@lru_cache(maxsize=1)
def trusted_proxy_networks():
    # In-app restarts inherit the old process environment. This locally managed
    # setting must honor the current .env, including an explicitly empty value.
    # Environment-only deployments remain supported when the key is absent.
    configured = os.getenv("TRUSTED_PROXY_CIDRS", "")
    try:
        lines = (BASE_DIR / ".env").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        lines = []
    except OSError:
        return ()  # An unreadable trust configuration must not broaden trust.
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() == "TRUSTED_PROXY_CIDRS":
            configured = parse_env_value(value)
            break
    return tuple(ipaddress.ip_network(value.strip(), strict=False)
                 for value in configured.split(",") if value.strip())


def client_ip():
    peer = request.remote_addr or "unknown"
    # Only explicitly trusted proxies may supply forwarding headers. Walk from
    # the nearest hop so a client cannot forge its IP by prepending an address.
    try:
        trusted = trusted_proxy_networks()
        address = ipaddress.ip_address(peer)
        if not any(address in network for network in trusted):
            return peer
        forwarded = request.headers.get("X-Forwarded-For", "")
        if not forwarded or len(forwarded) > 1024:
            return peer
        chain = [ipaddress.ip_address(value.strip()) for value in forwarded.split(",")]
        for address in reversed(chain):
            if not any(address in network for network in trusted):
                return str(address)
    except ValueError:
        pass
    return peer


def client_ip_location(value):
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return "未知地区"
    if address.is_loopback:
        return "本机"
    if address in ipaddress.ip_network("100.64.0.0/10"):
        return "专用网络"
    if address.is_private:
        return "内网"
    if not address.is_global or address.is_multicast:
        return "保留地址"
    try:
        if any(address in network for network in trusted_proxy_networks()):
            return "代理服务器"  # Old records are corrected when that client next connects.
    except ValueError:
        pass
    ip = str(address)
    now = time.monotonic()
    with CLIENT_LOCATION_LOCK:
        cached = CLIENT_LOCATION_CACHE.get(ip)
        if cached and cached[1] > now:
            CLIENT_LOCATION_CACHE.move_to_end(ip)
            return cached[0]
        pending = CLIENT_LOCATION_PENDING.get(ip)
        owner = pending is None
        if owner:
            if len(CLIENT_LOCATION_PENDING) >= 2:
                return "未知地区"
            pending = CLIENT_LOCATION_PENDING[ip] = threading.Event()
    if not owner:
        pending.wait(5)
        with CLIENT_LOCATION_LOCK:
            return CLIENT_LOCATION_CACHE.get(ip, ("未知地区", 0))[0]
    location = "未知地区"
    try:
        # Fixed HTTPS destination; only an active session's validated public IP
        # is sent. This lookup never runs inside the authentication lock.
        with requests.get("https://ip9.com.cn/get",
                          params={"ip": ip},
                          timeout=(2, 3), allow_redirects=False) as response:
            if response.status_code == 200:
                payload = response.json()
                data = payload.get("data") if isinstance(payload, dict) and payload.get("ret") == 200 else None
                if isinstance(data, dict):
                    parts = [clean_display_text(data[key], 48) for key in ("country", "prov", "city", "area")
                             if isinstance(data.get(key), str) and data[key].strip()]
                    location = " · ".join(dict.fromkeys(part for part in parts if part)) or location
    except (requests.RequestException, ValueError):
        pass
    finally:
        with CLIENT_LOCATION_LOCK:
            CLIENT_LOCATION_CACHE[ip] = (location, time.monotonic() + (7 * 86400 if location != "未知地区" else 600))
            CLIENT_LOCATION_CACHE.move_to_end(ip)
            while len(CLIENT_LOCATION_CACHE) > 512:
                CLIENT_LOCATION_CACHE.popitem(last=False)
            CLIENT_LOCATION_PENDING.pop(ip, None)
            pending.set()
    return location


# Shared-password authentication and optional TOTP. Secrets stay on the server;
# atomic private storage + flock make one-time codes safe across workers/restarts.
def read_security_state():
    try:
        state = json.loads(SECURITY_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(state, dict) or not isinstance(state.get("revision", ""), str):
        raise RuntimeError("安全配置损坏，请检查服务器上的安全配置备份")
    if state.get("enabled") and not re.fullmatch(r"[A-Z2-7]{32}", str(state.get("secret", ""))):
        raise RuntimeError("双重验证配置损坏，请检查服务器上的安全配置备份")
    if not isinstance(state.get("clients", {}), dict) or not isinstance(state.get("revoked_clients", {}), dict):
        raise RuntimeError("登录设备记录损坏，请检查服务器上的安全配置备份")
    if not isinstance(state.get("passkeys", {}), dict):
        raise RuntimeError("通行密钥记录损坏，请检查服务器上的安全配置备份")
    return state


@contextmanager
def security_transaction():
    with SECURITY_LOCK:
        ensure_private_directory(CONFIG_DIR)
        descriptor = os.open(CONFIG_DIR / "security.lock", os.O_RDWR | os.O_CREAT, 0o600)
        with os.fdopen(descriptor, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = read_security_state()
            before = json.dumps(state, sort_keys=True)
            try:
                yield state
                if json.dumps(state, sort_keys=True) != before:
                    write_private_text_atomic(SECURITY_FILE, json.dumps(state, ensure_ascii=False))
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)


def security_retry_after(state, factor=False):
    now = time.time()
    failures = state.setdefault("failures", {})
    cooldowns = state.setdefault("cooldowns", {})
    for key in list(failures):
        failures[key] = [stamp for stamp in failures[key] if now - stamp < LOGIN_FAILURE_WINDOW_SECONDS]
        if not failures[key]:
            del failures[key]
    for key in list(cooldowns):
        if now - cooldowns[key]["last_failure"] >= LOGIN_COOLDOWN_RESET_SECONDS and cooldowns[key]["until"] <= now:
            del cooldowns[key]
    remaining = 0
    for key, limit in [("ip:" + client_ip(), LOGIN_FAILURE_LIMIT)] + ([("factor", 32)] if factor else []):
        previous = cooldowns.get(key, {})
        if previous.get("until", 0) <= now and len(failures.get(key, [])) >= limit:
            level = min(previous.get("level", -1) + 1, len(LOGIN_COOLDOWN_SECONDS) - 1)
            previous = cooldowns[key] = {"level": level, "until": now + LOGIN_COOLDOWN_SECONDS[level],
                                          "last_failure": now}
            failures.pop(key, None)
        remaining = max(remaining, previous.get("until", 0) - now)
    return max(0, math.ceil(remaining))


def security_limit_response(retry_after):
    response = jsonify({"error": "尝试次数过多，请稍后重试", "retry_after": retry_after})
    response.status_code = 429
    response.headers["Retry-After"] = str(retry_after)
    return response


def security_failure(state, factor=False):
    now = time.time()
    failures = state.setdefault("failures", {})
    cooldowns = state.setdefault("cooldowns", {})
    for key in ["ip:" + client_ip()] + (["factor"] if factor else []):
        failures.setdefault(key, []).append(now)
        if key in cooldowns:
            cooldowns[key]["last_failure"] = now
    retry_after = security_retry_after(state, factor)
    # Both short-lived counters and escalation history have bounded storage.
    for records in (failures, cooldowns):
        while len(records) > LOGIN_FAILURE_MAX_IPS:
            oldest = min((key for key in records if key != "factor"),
                         key=lambda key: records[key][-1] if records is failures else records[key]["last_failure"])
            records.pop(oldest, None)
    return retry_after


def security_success(state):
    key = "ip:" + client_ip()
    state.get("failures", {}).pop(key, None)
    state.get("cooldowns", {}).pop(key, None)


def password_matches(value, expected):
    return (isinstance(value, str) and 0 < len(value) <= 256
            and secrets.compare_digest(value.encode("utf-8"), expected.encode("utf-8")))


def verify_second_factor(state, value, *, recovery=True):
    if not isinstance(value, str) or len(value) > 64:
        return False
    value = value.strip()
    if re.fullmatch(r"[0-9]{6}", value):
        current = int(time.time() // 30)
        totp = pyotp.TOTP(state["secret"])
        for step in (current, current - 1, current + 1):
            if step > state.get("last_step", -1) and secrets.compare_digest(totp.at(step * 30), value):
                state["last_step"] = step
                return "totp"
    if recovery:
        normalized = value.replace("-", "").replace(" ", "").lower()
        if re.fullmatch(r"[0-9a-f]{24}", normalized):
            digest = hashlib.sha256(normalized.encode("ascii")).hexdigest()
            for saved in state.get("recovery_hashes", []):
                if secrets.compare_digest(saved, digest):
                    state["recovery_hashes"].remove(saved)
                    return "recovery"
    return False


def new_recovery_codes(state):
    raw = [secrets.token_hex(12) for _ in range(8)]
    state["recovery_hashes"] = [hashlib.sha256(code.encode("ascii")).hexdigest() for code in raw]
    return ["-".join(code[index:index + 6] for index in range(0, 24, 6)) for code in raw]


def active_login_clients(state, version, now=None):
    now = time.time() if now is None else now
    return {key: value for key, value in state.get("clients", {}).items()
            if isinstance(value, dict) and value.get("version") == version
            and value.get("expires_at", 0) > now}


def legacy_client_identifier(version):
    token = session.get("csrf_token")
    if not isinstance(token, str) or len(token) < 32:
        return None
    return hmac.new(str(app.secret_key).encode("utf-8"),
                    ("client\0" + version + "\0" + token).encode("utf-8"), hashlib.sha256).hexdigest()


def active_client_revocations(state, version):
    now = time.time()
    return {key: value for key, value in state.get("revoked_clients", {}).items()
            if isinstance(value, dict) and value.get("version") == version and value.get("expires_at", 0) > now}


def public_client_id(client_id):
    # A management reference, separate from the signed cookie's identifier.
    return hashlib.sha256(("client-list\0" + client_id).encode("ascii")).hexdigest()[:32]


def revoke_login_client(state, client_id, version):
    state.get("clients", {}).pop(client_id, None)
    revoked = active_client_revocations(state, version)
    # Retain a small tombstone so an older cookie without client_id cannot
    # migrate again and resurrect a session that was explicitly signed out.
    revoked[client_id] = {"version": version,
                          "expires_at": time.time() + app.permanent_session_lifetime.total_seconds() + CLIENT_ACTIVITY_INTERVAL}
    state["revoked_clients"] = revoked


def record_login_client(state, password, *, new_login=False):
    now = time.time()
    version = authentication_version(password, state)
    clients = active_login_clients(state, version, now)
    client_id = session.get("client_id")
    if not isinstance(client_id, str) or not re.fullmatch(r"[0-9a-f]{64}", client_id):
        # A stable, signed-cookie CSRF token also keeps concurrent first visits
        # from older browsers from creating a separate row for every tab.
        csrf_token()
        client_id = legacy_client_identifier(version)
        session["client_id"] = client_id
    previous = clients.get(client_id, {})
    clients[client_id] = {
        "version": version,
        "created_at": previous.get("created_at", now if new_login else None),
        "last_seen": now,
        "expires_at": now + app.permanent_session_lifetime.total_seconds() + CLIENT_ACTIVITY_INTERVAL,
        "ip": client_ip(),
        "user_agent": clean_display_text(request.headers.get("User-Agent", ""), 512),
    }
    state["clients"] = clients
    state["revoked_clients"] = active_client_revocations(state, version)


def describe_login_client(user_agent):
    browser = "未知浏览器"
    for name, pattern in (
        ("Edge", r"(?:Edg|EdgA|EdgiOS)/([\d.]+)"),
        ("Opera", r"(?:OPR|OPiOS)/([\d.]+)"),
        ("Samsung Internet", r"SamsungBrowser/([\d.]+)"),
        ("Firefox", r"(?:Firefox|FxiOS)/([\d.]+)"),
        ("Chrome", r"(?:Chrome|CriOS)/([\d.]+)"),
        ("Safari", r"Version/([\d.]+).*Safari/"),
    ):
        match = re.search(pattern, user_agent)
        if match:
            browser = f"{name} {match.group(1)}"
            break
    platform = "未知系统"
    if "Android" in user_agent:
        match = re.search(r"Android\s+([\d.]+)", user_agent)
        platform = "Android" + (" " + match.group(1) if match else "")
    elif "iPhone" in user_agent or "iPad" in user_agent:
        match = re.search(r"(?:CPU(?: iPhone)? OS|iPhone OS) ([\d_]+)", user_agent)
        platform = ("iPadOS" if "iPad" in user_agent else "iOS") + (" " + match.group(1).replace("_", ".") if match else "")
    elif "Windows" in user_agent:
        platform = "Windows"
    elif "Macintosh" in user_agent:
        platform = "macOS"
    elif "Linux" in user_agent:
        platform = "Linux"
    return browser, platform


def authenticated_session(password, state, *, fresh=False):
    if fresh:
        session.clear()
        app.logger.info("login success ip=%s second_factor=%s", client_ip(), bool(state.get("enabled")))
    session.permanent = True
    session["authenticated"] = True
    session["auth_version"] = authentication_version(password, state)
    session.pop("pending_login", None)
    session.pop("security_setup_id", None)
    session.pop("recovery_verified_until", None)
    session.pop("passkey_verification", None)
    # A revision/password change excludes every previous client record; only
    # the browser that completed reauthentication receives the new version.
    record_login_client(state, password, new_login=True)


def security_session_matches(password, state):
    version = authentication_version(password, state)
    if not session.get("authenticated") or not secrets.compare_digest(
            str(session.get("auth_version", "")).encode("utf-8"), version.encode("ascii")):
        return False
    client_id = session.get("client_id")
    identifier = client_id if client_id is not None else legacy_client_identifier(version)
    if identifier is None:
        return False
    revoked = state.get("revoked_clients", {}).get(identifier, {})
    if revoked.get("version") == version and revoked.get("expires_at", 0) > time.time():
        return False
    if client_id is None:
        return True  # Signed sessions issued before device tracking are migrated on access.
    record = state.get("clients", {}).get(client_id, {})
    return isinstance(record, dict) and record.get("version") == version and record.get("expires_at", 0) > time.time()


def security_reauthenticate(state, password, payload):
    if (retry_after := security_retry_after(state, bool(state.get("enabled")))):
        return security_limit_response(retry_after)
    if not password_matches(payload.get("current_password"), password):
        security_failure(state)
        return jsonify({"error": "当前密码不正确"}), 403
    # A recovery login grants a short, password-protected repair window. This
    # also lets the final recovery code repair 2FA instead of stranding its user.
    recovered = not payload.get("code") and session.get("recovery_verified_until", 0) > time.time()
    if state.get("enabled") and not recovered:
        factor = verify_second_factor(state, payload.get("code"))
        if not factor:
            security_failure(state, True)
            return jsonify({"error": "验证码无效或已使用"}), 403
        if factor == "recovery":
            session["recovery_verified_until"] = time.time() + 300
    return None


def public_security_state(state):
    clients = []
    password = load_config()["app_password"]
    version = authentication_version(password, state)
    for key, value in active_login_clients(state, version).items():
        browser, platform = describe_login_client(value.get("user_agent", ""))
        clients.append({"id": public_client_id(key), "current": key == session.get("client_id"), "browser": browser,
                        "platform": platform, "ip": value.get("ip", "unknown"),
                        "user_agent": value.get("user_agent", ""),
                        "created_at": value["created_at"], "last_seen": value["last_seen"]})
    clients.sort(key=lambda client: (not client["current"], -client["last_seen"]))
    return {"enabled": bool(state.get("enabled")),
            "recovery_remaining": len(state.get("recovery_hashes", [])),
            "recovery_verified_until": session.get("recovery_verified_until", 0), "clients": clients,
            "passkey_limit": PASSKEY_LIMIT,
            "passkey_verified_until": passkey_verification_until(state, password),
            "passkeys": [
                {"id": key, "name": value["name"], "rp_id": value["rp_id"],
                 "created_at": value["created_at"], "last_used_at": value.get("last_used_at")}
                for key, value in state.get("passkeys", {}).items()
            ]}


# Passkeys use the existing shared account. Challenges are server-side, single-use,
# session-bound and invalidated by every password/security revision change.
def passkey_origin():
    origin = request.headers.get("Origin", "")
    parsed = urlparse(origin)
    if (not request_host_matches(origin) or parsed.username or parsed.password
            or parsed.path or parsed.query or parsed.fragment or not parsed.hostname
            or not (parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname == "localhost"))):
        raise ValueError("请通过 HTTPS 域名使用通行密钥")
    hostname = parsed.hostname
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        if hostname.endswith("."):
            raise ValueError("请使用不带末尾点号的域名")
        return origin, hostname
    raise ValueError("通行密钥需要通过域名访问，不能使用 IP 地址")


def passkey_credential(payload):
    credential = payload.get("credential")
    if not isinstance(credential, dict) or not isinstance(credential.get("response"), dict):
        raise ValueError("通行密钥响应无效")
    # The library validates type, challenge, origin, RP hash, UP/UV and signature.
    # Reject cross-origin/embed ceremonies explicitly as well.
    data = json.loads(base64url_to_bytes(credential["response"]["clientDataJSON"]))
    if not isinstance(data, dict) or data.get("crossOrigin", False) is not False or data.get("topOrigin"):
        raise ValueError("不支持跨站点验证")
    return credential


def passkey_transports(value):
    """Optional browser-reported routing hints, never an authentication factor."""
    if not isinstance(value, list):
        return None
    allowed = {item.value for item in AuthenticatorTransport}
    return [AuthenticatorTransport(item) for item in dict.fromkeys(
        item for item in value if isinstance(item, str) and item in allowed
    )] or None


def new_passkey_challenge(state, password, kind, origin, rp_id, **extra):
    now = time.time()
    version = authentication_version(password, state)
    challenges = state.setdefault("passkey_challenges", {})
    for key in list(challenges):
        if challenges[key]["expires"] <= now or challenges[key]["version"] != version:
            del challenges[key]
    challenges.pop(session.pop("passkey_challenge_id", None), None)
    if len(challenges) >= 100 or sum(item["ip"] == client_ip() for item in challenges.values()) >= 10:
        raise ValueError("验证请求过多，请稍后重试")
    key = secrets.token_urlsafe(32)
    item = {"challenge": bytes_to_base64url(secrets.token_bytes(32)), "kind": kind,
            "expires": now + 300, "version": version, "origin": origin, "rp_id": rp_id,
            "ip": client_ip(), **extra}
    challenges[key] = item
    session["passkey_challenge_id"] = key
    return item


def consume_passkey_challenge(state, password, kind, origin, rp_id):
    item = state.get("passkey_challenges", {}).pop(session.pop("passkey_challenge_id", None), None)
    if (not item or item["kind"] != kind or item["expires"] <= time.time()
            or item["version"] != authentication_version(password, state)
            or item["origin"] != origin or item["rp_id"] != rp_id):
        raise ValueError("验证已过期或已使用，请重新开始")
    return item


def passkey_verification_until(state, password):
    # Only authorizes adding passkeys in this browser, never password/2FA changes.
    grant = session.get("passkey_verification", {})
    if (grant.get("version") == authentication_version(password, state)
            and grant.get("client_id") == session.get("client_id")
            and grant.get("host") == request.host
            and grant.get("expires", 0) > time.time()):
        return grant["expires"]
    return 0


def csrf_token():
    token = session.get("csrf_token")
    if not isinstance(token, str) or len(token) < 32:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def authentication_version(password, state=None):
    state = read_security_state() if state is None else state
    key = str(app.secret_key).encode("utf-8")
    value = str(password or "")
    if state.get("revision"):
        value += "\0" + state["revision"]
    return hmac.new(key, value.encode("utf-8"), hashlib.sha256).hexdigest()


def request_json_object():
    if not request.is_json:
        raise BadRequest("请求必须使用 application/json")
    payload = request.get_json(silent=False)
    if not isinstance(payload, dict):
        raise BadRequest("JSON 请求体必须是对象")
    return payload


@app.errorhandler(BadRequest)
def handle_bad_request(error):
    if request.path.startswith("/api/"):
        return jsonify({"error": error.description or "请求格式无效"}), 400
    return error


@app.errorhandler(RequestEntityTooLarge)
def handle_request_too_large(error):
    if request.path.startswith("/api/"):
        return jsonify({"error": "请求内容过大"}), 413
    return error


@app.before_request
def reject_cross_site_writes():
    if (
        hasattr(os, "geteuid")
        and os.geteuid() == 0
        and not env_flag("ALLOW_ROOT_RUN", False)
        and not app.testing
    ):
        return jsonify({"error": "服务拒绝以 root 处理请求，请改用低权限用户"}), 503
    if not app.testing:
        configured_password = clean_single_line_value(load_config().get("app_password", ""))
        if configured_password.lower() in UNSAFE_APP_PASSWORDS or len(configured_password) < 12:
            return jsonify({"error": "服务拒绝使用默认或弱密码，请先配置至少 12 位的 APP_PASSWORD"}), 503
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return None
    if request.path.startswith(("/api/passkeys/", "/api/security/passkeys")):
        request.max_content_length = 64 * 1024
    if request.endpoint == "api_book_note":
        request.max_content_length = 128 * 1024
    if request.endpoint == "api_book_text" and request.method == "PUT":
        request.max_content_length = MAX_TXT_DELTA_BYTES if request.mimetype == TXT_DELTA_MIMETYPE else MAX_TXT_EDIT_REQUEST_BYTES
        if request.content_length is not None and request.content_length > request.max_content_length:
            return jsonify({"error": "全文保存请求过大，正文最多支持 50MB（UTF-8）"}), 413
    elif request.endpoint == "api_reader_backup" and request.method == "PUT":
        request.max_content_length = reader_backup.CHUNK_BYTES
        if request.content_length is not None and request.content_length > request.max_content_length:
            return jsonify({"error": "备份上传分块过大"}), 413
    elif request.path == "/api/pdf/jobs" and request.method == "POST":
        # PDF uploads use their own request policy; other endpoints retain their limits.
        pass
    elif request.path != "/api/books":
        if request.content_length is not None and request.content_length > MAX_JSON_REQUEST_BYTES:
            return jsonify({"error": "请求内容过大"}), 413
    origin = request.headers.get("Origin")
    if origin and not request_host_matches(origin):
        app.logger.warning("blocked cross-site write ip=%s origin=%s path=%s", request.remote_addr, origin, request.path)
        return jsonify({"error": "forbidden"}), 403
    referer = request.headers.get("Referer")
    if referer and not request_host_matches(referer):
        app.logger.warning("blocked cross-site write ip=%s referer=%s path=%s", request.remote_addr, referer, request.path)
        return jsonify({"error": "forbidden"}), 403
    supplied_token = request.headers.get("X-CSRF-Token", "")
    if not supplied_token and request.path not in {"/api/books", "/api/pdf/jobs"}:
        supplied_token = request.form.get("csrf_token", "")
    expected_token = csrf_token()
    if not supplied_token or not secrets.compare_digest(supplied_token.encode("utf-8"), expected_token.encode("utf-8")):
        app.logger.warning("blocked write without valid csrf token ip=%s path=%s", request.remote_addr, request.path)
        if request.path.startswith("/api/") or request.path == "/logout":
            return jsonify({"error": "CSRF token 无效，请刷新页面后重试"}), 403
        return "CSRF token invalid", 403
    return None


@app.after_request
def add_security_headers(response):
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; "
        "object-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "font-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
        "connect-src 'self' https:",
    )
    response.headers.setdefault(
        "Permissions-Policy",
        "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    )
    if request.path.startswith("/static/fonts/") and request.args.get("v"):
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    elif request.path.startswith("/api/") or request.path in {"/", "/login", "/logs", "/translate", "/translate/pdf", "/reader"} or request.path.startswith("/reader/books/"):
        response.headers.setdefault("Cache-Control", "no-store")
    if request.endpoint in {"api_book_text", "api_book_text_backup"} and response.status_code == 200 and not response.direct_passthrough:
        response.vary.add("Accept-Encoding")
        if request.accept_encodings["gzip"] > 0 and "Content-Encoding" not in response.headers:
            raw = response.get_data()
            if len(raw) >= 1024:
                packed = gzip.compress(raw, compresslevel=1, mtime=0)
                if len(packed) < len(raw):
                    response.set_data(packed)
                    response.headers["Content-Encoding"] = "gzip"
    return response


@app.context_processor
def inject_asset_url():
    def asset_url(filename):
        asset_path = BASE_DIR / "static" / filename
        version = content_fingerprint((asset_path,))
        return url_for("static", filename=filename, v=version)

    def app_version():
        build_version = content_fingerprint(
            BUILD_VERSION_FILES,
            length=8,
            seed=RUNTIME_BACKEND_FINGERPRINT,
        )
        return f"{APP_VERSION}+{build_version}"

    return {"asset_url": asset_url, "app_version": app_version, "csrf_token": csrf_token,
            "current_year": time.strftime("%Y")}


def require_auth():
    authenticated = bool(session.get("authenticated"))
    if authenticated:
        try:
            password = load_config().get("app_password", "")
            state = read_security_state()
            authenticated = security_session_matches(password, state)
            record = state.get("clients", {}).get(session.get("client_id"), {})
            if authenticated and (not record or record.get("ip") != client_ip()
                                  or time.time() - record.get("last_seen", 0) >= CLIENT_ACTIVITY_INTERVAL):
                with security_transaction() as latest:
                    # Recheck under the same lock as revocation: an in-flight
                    # old request must never re-register itself after 2FA changes.
                    password = load_config().get("app_password", "")
                    authenticated = security_session_matches(password, latest)
                    record = latest.get("clients", {}).get(session.get("client_id"), {})
                    if authenticated and (not record or record.get("ip") != client_ip()
                                          or time.time() - record.get("last_seen", 0) >= CLIENT_ACTIVITY_INTERVAL):
                        record_login_client(latest, password)
        except Exception:
            return False
    if authenticated:
        session.permanent = True
    else:
        session.pop("authenticated", None)
        session.pop("auth_version", None)
        session.pop("client_id", None)
    return authenticated


def public_config(config):
    safe = json.loads(json.dumps(config))
    safe["deepseek"]["api_key_configured"] = bool(safe["deepseek"].get("api_key"))
    safe["deepseek"]["api_key"] = ""
    # Server-side upstreams may be configured in .env, but a browser session
    # must never be able to redirect requests carrying server credentials.
    safe["deepseek"]["allow_custom_base_url"] = False
    safe["google"]["endpoint_options"] = SERVICE_CONFIG["google"]["endpoint_options"]
    safe.pop("app_password", None)
    safe.pop("reader_tts", None)
    safe["deepseek_styles"] = [
        {"id": key, "name": value["name"]} for key, value in DEEPSEEK_STYLES.items()
    ]
    return safe


def public_reader_tts_config(config):
    settings = json.loads(json.dumps(config.get("reader_tts", DEFAULT_CONFIG["reader_tts"])))
    settings["format"] = "m4a"
    settings["api_key_configured"] = bool(settings.get("api_key"))
    settings["api_key"] = ""
    settings["allow_custom_base_url"] = False
    settings["model_options"] = TTS_MODEL_OPTIONS
    settings["voice_options"] = TTS_VOICE_OPTIONS
    settings["offline_profile_key"] = tts_offline_profile_key(settings)
    settings["cache_stats"] = tts_cache_stats()
    settings["balance_status"] = mimo_balance_snapshot(config["reader_tts"]["api_key"])
    return settings


def parse_number(value, fallback, min_value=None, max_value=None):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    if min_value is not None:
        number = max(min_value, number)
    if max_value is not None:
        number = min(max_value, number)
    return number


def update_reader_tts_config(config, payload, *, persist=True):
    settings = config["reader_tts"]
    env_updates = {}
    settings["enabled"] = bool(payload.get("enabled"))
    settings["provider"] = "mimo"
    if payload.get("api_key"):
        settings["api_key"] = clean_single_line_value(payload["api_key"])[:1000]
        env_updates["MIMO_API_KEY"] = settings["api_key"]
    settings["base_url"] = validate_mimo_tts_url(
        settings["base_url"],
        DEFAULT_CONFIG["reader_tts"]["base_url"],
    )
    model = clean_single_line_value(payload.get("model", settings["model"]))
    settings["model"] = model if model in TTS_MODEL_OPTIONS else TTS_MODEL_OPTIONS[0]
    env_updates["MIMO_TTS_MODEL"] = settings["model"]
    settings["voice_id"] = clean_single_line_value(payload.get("voice_id", settings["voice_id"]))[:200]
    if not settings["voice_id"] or settings["voice_id"] == "mimo_default":
        settings["voice_id"] = "冰糖"
    env_updates["MIMO_TTS_VOICE"] = settings["voice_id"]
    settings["format"] = "m4a"
    settings["style_prompt"] = clean_single_line_value(payload.get("style_prompt", settings.get("style_prompt", "")))[:1000]
    env_updates["MIMO_TTS_STYLE_PROMPT"] = settings["style_prompt"]
    settings["timeout"] = int(parse_number(payload.get("timeout"), settings["timeout"], 5, 90))
    settings["chunk_chars"] = int(parse_number(payload.get("chunk_chars"), settings["chunk_chars"], 80, 800))
    settings["cache_enabled"] = bool(payload.get("cache_enabled", True))
    if persist and env_updates:
        save_dotenv_values(env_updates)
    return config


def update_app_password(config, value):
    new_password = clean_single_line_value(value)
    if len(new_password) < 12 or len(new_password) > 256 or new_password.lower() in UNSAFE_APP_PASSWORDS:
        raise ValueError("访问密码至少需要 12 位，且不能使用示例或常见弱密码")
    config["app_password"] = new_password
    save_dotenv_values({"APP_PASSWORD": new_password})
    return config


def update_nested_config(config, payload, *, persist=True):
    env_updates = {}

    deepseek = payload.get("deepseek", {})
    if deepseek:
        target = config["deepseek"]
        if "cache_limit" in deepseek:
            value = str(deepseek["cache_limit"])
            if not re.fullmatch(r"[0-9]{1,6}", value) or not 1 <= int(value) <= MAX_CACHE_LIMIT:
                raise ValueError(f"缓存上限须为 1～{MAX_CACHE_LIMIT} 的整数")
            target["cache_limit"] = int(value)
        target["enabled"] = bool(deepseek.get("enabled"))
        if deepseek.get("api_key"):
            target["api_key"] = clean_single_line_value(deepseek["api_key"])[:1000]
            env_updates["DEEPSEEK_API_KEY"] = target["api_key"]
        target["base_url"] = validate_server_api_url(
            target["base_url"],
            DEFAULT_CONFIG["deepseek"]["base_url"],
        )
        target["model"] = normalize_deepseek_model(clean_single_line_value(deepseek.get("model", target["model"]))[:200])
        env_updates["DEEPSEEK_MODEL"] = target["model"]
        target["temperature"] = parse_number(deepseek.get("temperature"), target["temperature"], 0, 2)
        thinking = deepseek.get("thinking", target["thinking"])
        target["thinking"] = thinking if thinking in {"enabled", "disabled"} else "disabled"
        effort = deepseek.get("reasoning_effort", target["reasoning_effort"])
        target["reasoning_effort"] = effort if effort in {"low", "medium", "high"} else "medium"
        target["timeout"] = int(parse_number(deepseek.get("timeout"), target["timeout"], 5, 120))
        style = deepseek.get("style", target.get("style", "default"))
        target["style"] = style if style in DEEPSEEK_STYLES else "default"

    google = payload.get("google", {})
    if google:
        target = config["google"]
        target["enabled"] = bool(google.get("enabled"))
        target["endpoint"] = validate_google_translate_url(
            google.get("endpoint", target["endpoint"]),
            target["endpoint"],
            strict=True,
        )
        target["timeout"] = int(parse_number(google.get("timeout"), target["timeout"], 5, 120))

    if persist and env_updates:
        save_dotenv_values(env_updates)
    return config


def cache_key_for_deepseek(text, source, target, settings):
    payload = {
        "engine": "deepseek",
        "scope": "paragraph",
        "prompt_version": DEEPSEEK_TRANSLATION_PROMPT_VERSION,
        "text": text,
        "source": source,
        "target": target,
        "model": settings["model"],
        "temperature": settings["temperature"],
        "thinking": settings.get("thinking"),
        "reasoning_effort": settings.get("reasoning_effort"),
        "style": settings.get("style", "default"),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def split_translation_lines(text):
    normalized = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    return re.split(r"(\n+)", normalized)


def normalize_translation_segment(value):
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n[ \t]+", "\n", text)
    text = re.sub(r"\s*\n+\s*", " ", text)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def normalize_translation_text(value, source_text=""):
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n[ \t]+", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    source_paragraphs = [part for part in re.split(r"\n\s*\n", str(source_text or "").strip()) if part.strip()]
    translated_paragraphs = [part for part in re.split(r"\n\s*\n", text) if part.strip()]
    if source_paragraphs and len(translated_paragraphs) > max(len(source_paragraphs) * 2 + 2, 6):
        text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


def get_cached_translations(cache_keys):
    keys = list(dict.fromkeys(key for key in cache_keys
                             if isinstance(key, str) and re.fullmatch(r"[0-9a-f]{64}", key)))
    if not keys:
        return {}
    with TRANSLATION_CACHE_LOCK:
        connection = None
        try:
            connection = open_translation_cache()
            rows = {}
            # Bound SQL variables for older SQLite builds, even with many short lines.
            for start in range(0, len(keys), 500):
                batch = keys[start:start + 500]
                placeholders = ",".join("?" for _ in batch)
                rows.update(connection.execute(
                    f"SELECT cache_key, value FROM translations WHERE cache_key IN ({placeholders})", batch,
                ))
            cached, updates, invalid = {}, [], []
            touched_at = time.time_ns()
            for index, key in enumerate(keys):
                if key not in rows:
                    continue
                value = rows[key]
                if not isinstance(value, str) or not value.strip() or len(value) > CACHE_MAX_TEXT_CHARS:
                    invalid.append((key,))
                    continue
                cached[key] = normalize_translation_segment(value)
                updates.append((cached[key], touched_at + index, key))
            with connection:
                connection.executemany("DELETE FROM translations WHERE cache_key = ?", invalid)
                connection.executemany(
                    "UPDATE translations SET value = ?, touched_at = ? WHERE cache_key = ?", updates,
                )
            return cached
        except sqlite3.Error as exc:
            app.logger.error("deepseek cache read failed error=%s", exc)
            return {}
        finally:
            if connection is not None:
                connection.close()


def translation_cache_limit(config=None):
    if config is None:
        config = load_config()
    try:
        value = int(config["deepseek"].get("cache_limit", DEFAULT_CACHE_LIMIT))
        return max(1, min(MAX_CACHE_LIMIT, value))
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_CACHE_LIMIT


def trim_translation_cache(connection, limit):
    excess = int(connection.execute("SELECT COUNT(*) FROM translations").fetchone()[0]) - limit
    if excess > 0:
        connection.execute(
            "DELETE FROM translations WHERE cache_key IN "
            "(SELECT cache_key FROM translations ORDER BY touched_at LIMIT ?)",
            (excess,),
        )


def prune_translation_cache():
    with TRANSLATION_CACHE_LOCK:
        connection = None
        try:
            limit = translation_cache_limit()
            connection = open_translation_cache()
            with connection:
                trim_translation_cache(connection, limit)
        except sqlite3.Error as exc:
            app.logger.error("deepseek cache trim failed error=%s", exc)
        finally:
            if connection is not None:
                connection.close()


def set_cached_translations(values):
    touched_at = time.time_ns()
    entries = [(key, value, touched_at + index) for index, (key, value) in enumerate(values.items())
               if isinstance(key, str) and re.fullmatch(r"[0-9a-f]{64}", key)
               and isinstance(value, str) and value.strip() and len(value) <= CACHE_MAX_TEXT_CHARS]
    if not entries:
        return
    with TRANSLATION_CACHE_LOCK:
        connection = None
        try:
            limit = translation_cache_limit()
            connection = open_translation_cache()
            with connection:
                connection.executemany(
                    "INSERT INTO translations(cache_key, value, touched_at) VALUES(?, ?, ?) "
                    "ON CONFLICT(cache_key) DO UPDATE SET value = excluded.value, touched_at = excluded.touched_at",
                    entries,
                )
                trim_translation_cache(connection, limit)
        except sqlite3.Error as exc:
            app.logger.error("deepseek cache write failed error=%s", exc)
        finally:
            if connection is not None:
                connection.close()


def open_translation_cache():
    ensure_private_directory(CONFIG_DIR)
    connection = sqlite3.connect(TRANSLATION_CACHE_DB, timeout=5)
    try:
        connection.execute("PRAGMA busy_timeout=5000")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS translations ("
            "cache_key TEXT PRIMARY KEY, value TEXT NOT NULL, touched_at INTEGER NOT NULL"
            ") WITHOUT ROWID"
        )
        connection.execute("CREATE INDEX IF NOT EXISTS translations_touched_at ON translations(touched_at)")
        connection.commit()
        os.chmod(TRANSLATION_CACHE_DB, 0o600)
        return connection
    except Exception:
        connection.close()
        raise


def translation_cache_entries():
    with TRANSLATION_CACHE_LOCK:
        connection = None
        try:
            connection = open_translation_cache()
            return int(connection.execute("SELECT COUNT(*) FROM translations").fetchone()[0])
        except sqlite3.Error as exc:
            app.logger.error("deepseek cache count failed error=%s", exc)
            return 0
        finally:
            if connection is not None:
                connection.close()


def clear_translation_cache():
    with TRANSLATION_CACHE_LOCK:
        connection = None
        try:
            connection = open_translation_cache()
            with connection:
                count = int(connection.execute("SELECT COUNT(*) FROM translations").fetchone()[0])
                connection.execute("DELETE FROM translations")
            return count
        finally:
            if connection is not None:
                connection.close()


def tts_cache_limit_bytes():
    try:
        limit_mb = int(os.getenv("TTS_CACHE_LIMIT_MB", "80"))
    except ValueError:
        limit_mb = 80
    return max(10, min(limit_mb, 8192)) * 1024 * 1024


def tts_cache_ttl_seconds():
    try:
        ttl_days = int(os.getenv("TTS_CACHE_TTL_DAYS", "7"))
    except ValueError:
        ttl_days = 7
    return max(1, min(ttl_days, 365)) * 24 * 60 * 60


def file_allocated_bytes(stat):
    blocks = getattr(stat, "st_blocks", None)
    if blocks is None or blocks <= 0:
        return max(0, int(stat.st_size))
    return int(blocks) * 512


def book_audio_sentence_counts(summary, settings, previous):
    """Verify existing counts only when their source changes; never parse a book here."""
    book_id = summary["id"]
    path = book_tts_sentence_index_path(book_id)
    try:
        book_stat = book_record_path(book_id).stat()
        stamp = [list(book_file_signature(book_stat)), list(book_file_signature(path.stat())),
                 int(settings.get("chunk_chars", 260))]
    except OSError:
        return None, None
    if (previous.get("source_stamp") == stamp
            and previous.get("content_revision", "") == summary.get("content_revision", "")):
        return previous.get("chapter_sentences"), stamp
    cached = load_tts_sentence_index(book_id)
    if (cached.get("version") != TTS_SENTENCE_INDEX_VERSION
            or cached.get("chunk_chars") != stamp[-1]
            or not isinstance(cached.get("chapters"), dict)):
        return None, stamp
    # Do not evict actively read books or hold the reader lock for a large record.
    book = json.loads(book_record_path(book_id).read_text(encoding="utf-8"))
    if not isinstance(book, dict) or book.get("content_revision", "") != summary.get("content_revision", ""):
        return None, stamp
    book_key = tts_sentence_index_book_key(book)
    if cached.get("book_key") != book_key:
        return None, stamp
    counts = {}
    for fallback, chapter in enumerate(book.get("chapters", [])):
        index = int(chapter.get("index", fallback))
        entry = cached["chapters"].get(str(index), {})
        if not isinstance(entry, dict):
            return None, stamp
        count = entry.get("sentence_count")
        if (type(count) is not int or count < 0
                or entry.get("source_key") != tts_sentence_index_chapter_key(book, chapter, fallback, book_key)):
            return None, stamp
        counts[str(index)] = count
    if len(counts) != int(summary.get("chapter_count", 0)):
        return None, stamp
    # A concurrent edit/deletion must not publish counts for a different source.
    if (list(book_file_signature(book_record_path(book_id).stat())) != stamp[0]
            or list(book_file_signature(path.stat())) != stamp[1]):
        return None, None
    return counts, stamp


def prepare_book_audio_statistics(settings, sentence_files, summaries=None, recheck=False):
    with TTS_CACHE_STATS_LOCK:
        previous = (TTS_CACHE_STATS_STATE["data"] or {}).get("book_audio", {}).get("books", {})
    if recheck:
        previous = {}
    books = {}
    profile_key = tts_offline_profile_key(settings)
    for summary in load_book_index() if summaries is None else summaries:
        if not isinstance(summary, dict):
            continue
        book_id = summary.get("id", "")
        if not re.fullmatch(r"[0-9a-f]{32}", book_id):
            continue
        try:
            counts, stamp = book_audio_sentence_counts(summary, settings, previous.get(book_id, {}))
            modified = book_record_path(book_id).stat().st_mtime
        except FileNotFoundError:
            continue
        except (OSError, ValueError, TypeError, KeyError):
            counts, stamp, modified = None, None, 0
        books[book_id] = {
            "content_revision": summary.get("content_revision", ""),
            "source_modified_at": modified,
            "chapter_count": int(summary.get("chapter_count", 0)),
            "chapter_sentences": counts, "source_stamp": stamp,
            "_files": {"temporary": {}, "fixed": {}},
            "_chapters": {},
            "_coverage_unknown": False,
        }
    if not books:
        return books
    with TTS_OFFLINE_LOCK:
        connection = open_tts_offline_db()
        try:
            rows = connection.execute(
                "SELECT book_id, chapter_index, chapter_hash, profile_key, sentence_index, cache_key "
                "FROM offline_tts_refs WHERE size_bytes > 0 AND audio_format = 'm4a' "
                "AND book_id IN ({})".format(",".join("?" for _ in books)), tuple(books),
            ).fetchall()
        finally:
            connection.close()
    for row in rows:
        book = books.get(row["book_id"])
        size = sentence_files.get(row["cache_key"])
        if book is None or size is None:
            continue
        book["_files"]["fixed"]["s:" + row["cache_key"]] = size
        if row["profile_key"] == profile_key:
            add_book_audio_coverage(book, row["chapter_index"], row["chapter_hash"], "fixed", [row["sentence_index"]])
    return books


def add_book_audio_coverage(book, chapter, chapter_hash, category, indexes):
    chapter = str(int(chapter))
    if int(chapter) < 0 or int(chapter) >= book["chapter_count"]:
        return
    variants = book["_chapters"].setdefault(chapter, {})
    coverage = variants.setdefault(chapter_hash, {"temporary": set(), "fixed": set()})
    coverage[category].update(int(index) for index in indexes if int(index) >= 0)


def add_book_audio_pack(books, manifest, pinned, sentence_files, settings, profile_key, manifest_size):
    book = books.get(manifest.get("book_id"))
    if book is None or manifest.get("kind", "chapter") != "chapter":
        return
    category = "fixed" if pinned else "temporary"
    files = book["_files"][category]
    if manifest.get("audio_source") == "tts_cache":
        key = manifest["audio_cache_key"]
        if key not in sentence_files:
            return
        files["s:" + key] = sentence_files[key]
    else:
        try:
            files["p:" + manifest["pack_key"]] = file_allocated_bytes(tts_pack_audio_path(manifest).stat())
        except OSError:
            return
    files["m:" + manifest["pack_key"]] = manifest_size
    keys = manifest.get("sentence_cache_keys")
    current_profile = manifest.get("profile_key") == profile_key
    if not isinstance(keys, list) and current_profile:
        keys = [tts_cache_key(segment.get("text", ""), settings) for segment in manifest["segments"]]
    for key in keys or []:
        if isinstance(key, str) and key in sentence_files:
            files["s:" + key] = sentence_files[key]
    if current_profile:
        if (("content_revision" in manifest and manifest["content_revision"] != book["content_revision"])
                or ("chunk_chars" in manifest and manifest["chunk_chars"] != int(settings.get("chunk_chars", 260)))):
            book["_coverage_unknown"] = True
            return
        add_book_audio_coverage(book, manifest["chapter_index"], manifest["chapter_hash"], category,
                                [segment["index"] for segment in manifest["segments"]])


def audio_cache_coverage_percent(covered, total):
    if not total or not 0 <= covered <= total:
        return None
    return 100.0 if covered == total else min(99.9, round(100 * covered / total, 1))


def finish_book_audio_statistics(books, profile_key, settings):
    for book_id, book in list(books.items()):
        files = book.pop("_files")
        counts = book["chapter_sentences"]
        # Cache updates run in the statistics worker, never in a snapshot GET.
        # First-time playback also needs the shared denominator, without requiring
        # the user to open cache management or manually recalibrate the library.
        if counts is None and any(files.values()):
            try:
                source = read_book_record(book_id)
                if source.get("content_revision", "") == book["content_revision"]:
                    ensure_tts_sentence_counts(source, settings, notify_statistics=False)
                    counts, stamp = book_audio_sentence_counts(book_summary(source), settings, {})
                    book["chapter_sentences"] = counts
                    book["source_stamp"] = stamp
            except (FileNotFoundError, ValueError):
                # A concurrent delete/reparse queues fresh statistics of its own.
                # Drop only the superseded book; genuine parsing errors still surface.
                try:
                    current = read_book_summary(book_id)
                except FileNotFoundError:
                    current = None
                if current is None or current.get("content_revision", "") != book["content_revision"]:
                    books.pop(book_id, None)
                    continue
                raise
        total = sum(counts.values()) if counts is not None else None
        categories = {
            name: {"size_bytes": sum(size for key, size in values.items()
                                     if name == "fixed" or key not in files["fixed"]),
                   "sentences": 0, "chapters": 0, "complete_chapters": 0}
            for name, values in files.items()
        }
        hashes, ambiguous = {}, book.pop("_coverage_unknown")
        for chapter, variants in book.pop("_chapters").items():
            if len(variants) != 1:
                ambiguous = True
                continue
            chapter_hash, coverage = next(iter(variants.items()))
            hashes[chapter] = chapter_hash
            # A fixed sentence can also occur in a partially fixed playback pack.
            coverage["temporary"].difference_update(coverage["fixed"])
            expected = counts.get(chapter) if counts is not None else None
            for name, indexes in coverage.items():
                group = categories[name]
                group["sentences"] += len(indexes)
                group["chapters"] += bool(indexes)
                group["complete_chapters"] += bool(expected and len(indexes) == expected)
            if expected is not None and len(coverage["temporary"] | coverage["fixed"]) > expected:
                ambiguous = True
        known = counts is not None and not ambiguous
        for group in categories.values():
            empty = not group["size_bytes"] and not group["sentences"]
            group["coverage_percent"] = audio_cache_coverage_percent(group["sentences"], total) if known else None
            if empty:
                group["coverage_percent"] = 0
            if not known:
                group["complete_chapters"] = None
        book.update(categories)
        book["chapter_hashes"] = hashes
        book["total_sentences"] = total
        book["coverage_verified"] = known
        book["coverage_percent"] = audio_cache_coverage_percent(sum(g["sentences"] for g in categories.values()), total) if known else None
        if all(g["coverage_percent"] == 0 for g in categories.values()):
            book["coverage_percent"] = 0
    return {"schema": 1, "updated_at": time.time(), "profile_key": profile_key,
            "chunk_chars": int(settings.get("chunk_chars", 260)), "books": books}


def scan_book_audio_statistics(book_ids, report_progress):
    """Reconcile only affected books, using the existing pack ownership index."""
    settings = load_config()["reader_tts"]
    profile_key = tts_offline_profile_key(settings)
    with TTS_CACHE_STATS_LOCK:
        previous = (TTS_CACHE_STATS_STATE["data"] or {}).get("book_audio", {})
    summaries = {book["id"]: book for book in load_book_index() if isinstance(book, dict) and book.get("id")}
    compatible = (previous.get("schema") == 1 and previous.get("profile_key") == profile_key
                  and previous.get("chunk_chars") == int(settings.get("chunk_chars", 260)))
    merged = dict(previous.get("books", {})) if compatible else {}
    if not compatible:
        book_ids = set(summaries) | set(previous.get("books", {}))
    for position, book_id in enumerate(sorted(book_ids)):
        summary = summaries.get(book_id)
        if summary is None:
            merged.pop(book_id, None)
            continue
        paths = tts_pack_manifests_for_book(book_id)
        manifests, keys = [], set()
        with TTS_OFFLINE_LOCK:
            connection = open_tts_offline_db()
            try:
                keys.update(row[0] for row in connection.execute(
                    "SELECT cache_key FROM offline_tts_refs WHERE book_id=? AND size_bytes>0 AND audio_format='m4a'",
                    (book_id,),
                ))
            finally:
                connection.close()
        for path in paths:
            try:
                manifest = load_tts_pack_manifest(path.stem)
            except (OSError, ValueError, TypeError, KeyError):
                continue
            if not manifest or manifest.get("book_id") != book_id:
                continue
            manifests.append((path, manifest))
            manifest_keys = manifest.get("sentence_cache_keys")
            if not isinstance(manifest_keys, list):
                manifest_keys = ([tts_cache_key(segment.get("text", ""), settings) for segment in manifest["segments"]]
                                 if manifest.get("profile_key") == profile_key else [])
            keys.update(key for key in manifest_keys if isinstance(key, str))
            if manifest.get("audio_source") == "tts_cache":
                keys.add(manifest.get("audio_cache_key", ""))
        sentence_files = {}
        for key in keys:
            if not re.fullmatch(r"[0-9a-f]{64}", key):
                continue
            try:
                path = tts_cache_path(key, "m4a")
                stat = path.stat()
                if not path.is_symlink() and 0 < stat.st_size <= MAX_TTS_AUDIO_BYTES:
                    sentence_files[key] = file_allocated_bytes(stat)
            except OSError:
                continue
        books = prepare_book_audio_statistics(settings, sentence_files, [summary])
        pinned = pinned_tts_pack_keys(book_id, paths)
        for index, (path, manifest) in enumerate(manifests):
            try:
                add_book_audio_pack(books, manifest, path.stem in pinned, sentence_files, settings,
                                    profile_key, file_allocated_bytes(path.stat()))
            except (OSError, KeyError, TypeError, ValueError):
                continue
            if index % 100 == 0:
                report_progress(min(99, int(100 * (position + index / max(1, len(manifests))) / max(1, len(book_ids)))))
        merged.pop(book_id, None)
        merged.update(finish_book_audio_statistics(books, profile_key, settings)["books"])
        report_progress(min(99, int(100 * (position + 1) / max(1, len(book_ids)))))
    result = finish_book_audio_statistics({}, profile_key, settings)
    result["books"] = merged
    return result


def scan_tts_cache_stats(report_progress=None, recheck=False):
    # Enumerate once; progress measures checked files, not estimated elapsed time.
    if recheck:
        tts_pack_manifests_for_book(None, rebuild=True)
    sentence_paths = list(TTS_CACHE_DIR.glob("*.m4a"))
    pack_paths = list(TTS_PACK_CACHE_DIR.glob("*.m4a"))
    manifest_paths = list(TTS_PACK_CACHE_DIR.glob("*.json"))
    total_files = len(sentence_paths) + len(pack_paths) + len(manifest_paths)
    completed, last_percent = 0, -1

    def scan_paths(paths):
        nonlocal completed, last_percent
        for path in paths:
            yield path
            completed += 1
            percent = min(99, completed * 100 // max(1, total_files))
            if report_progress is not None and percent != last_percent:
                report_progress(percent)
                last_percent = percent

    now = time.time()
    ttl = tts_cache_ttl_seconds()
    limit = tts_cache_limit_bytes()
    entries = 0
    total_size = 0
    total_disk_size = 0
    oldest_accessed_at = None
    newest_accessed_at = None
    expired_entries = 0
    pinned_keys = pinned_tts_cache_keys(completed_only=True)
    pinned_entries = 0
    pinned_size = 0
    pinned_disk_size = 0
    sentence_files = {}
    if TTS_CACHE_DIR.exists():
        for path in scan_paths(sentence_paths):
            if not path.is_file() or path.is_symlink():
                continue
            if not re.fullmatch(r"[0-9a-f]{64}", path.stem):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_size <= 0 or stat.st_size > MAX_TTS_AUDIO_BYTES:
                continue
            allocated_size = file_allocated_bytes(stat)
            sentence_files[path.stem] = allocated_size
            if path.stem in pinned_keys:
                pinned_entries += 1
                pinned_size += stat.st_size
                pinned_disk_size += allocated_size
            entries += 1
            total_size += stat.st_size
            total_disk_size += allocated_size
            oldest_accessed_at = stat.st_mtime if oldest_accessed_at is None else min(oldest_accessed_at, stat.st_mtime)
            newest_accessed_at = stat.st_mtime if newest_accessed_at is None else max(newest_accessed_at, stat.st_mtime)
            if now - stat.st_mtime > ttl and path.stem not in pinned_keys:
                expired_entries += 1
    pack_entries = 0
    pack_size = 0
    pack_disk_size = 0
    pinned_pack_entries = 0
    pinned_pack_size = 0
    pinned_pack_disk_size = 0
    pinned_pack_keys = pinned_tts_pack_keys(manifest_paths=manifest_paths)
    if TTS_PACK_CACHE_DIR.exists():
        for path in scan_paths(pack_paths):
            try:
                stat = path.stat()
            except OSError:
                continue
            manifest = load_tts_pack_manifest(path.stem)
            if not manifest:
                continue
            pinned = path.stem in pinned_pack_keys
            allocated_size = file_allocated_bytes(stat)
            pack_entries += 1
            pack_size += stat.st_size
            pack_disk_size += allocated_size
            if pinned:
                pinned_pack_entries += 1
                pinned_pack_size += stat.st_size
                pinned_pack_disk_size += allocated_size
    pack_manifest_disk_size = 0
    pinned_pack_manifest_disk_size = 0
    settings = load_config()["reader_tts"]
    profile_key = tts_offline_profile_key(settings)
    book_audio = prepare_book_audio_statistics(settings, sentence_files, recheck=recheck)
    if TTS_PACK_CACHE_DIR.exists():
        for path in scan_paths(manifest_paths):
            manifest = load_tts_pack_manifest(path.stem)
            if not manifest:
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            allocated_size = file_allocated_bytes(stat)
            pack_manifest_disk_size += allocated_size
            if path.stem in pinned_pack_keys:
                pinned_pack_manifest_disk_size += allocated_size
            try:
                add_book_audio_pack(book_audio, manifest, path.stem in pinned_pack_keys,
                                    sentence_files, settings, profile_key, allocated_size)
            except (KeyError, TypeError, ValueError):
                continue
    cache_entries = max(0, entries - pinned_entries)
    cache_disk_size = (
        max(0, total_disk_size - pinned_disk_size)
        + max(0, pack_disk_size - pinned_pack_disk_size)
        + max(0, pack_manifest_disk_size - pinned_pack_manifest_disk_size)
    )
    fixed_disk_size = pinned_disk_size + pinned_pack_disk_size + pinned_pack_manifest_disk_size
    return {
        "entries": entries,
        "size_bytes": total_size,
        "disk_size_bytes": total_disk_size,
        "cache_entries": cache_entries,
        "cache_disk_size_bytes": cache_disk_size,
        "limit_bytes": limit,
        "ttl_days": max(1, round(ttl / 86400)),
        "oldest_accessed_at": int(oldest_accessed_at or 0),
        "newest_accessed_at": int(newest_accessed_at or 0),
        "expired_entries": expired_entries,
        "pinned_entries": pinned_entries,
        "pinned_size_bytes": pinned_size,
        "pinned_disk_size_bytes": pinned_disk_size,
        "fixed_entries": pinned_entries,
        "fixed_disk_size_bytes": fixed_disk_size,
        "pack_entries": pack_entries,
        "pack_size_bytes": pack_size,
        "pinned_pack_entries": pinned_pack_entries,
        "pinned_pack_size_bytes": pinned_pack_size,
        "book_audio": finish_book_audio_statistics(book_audio, profile_key, settings),
    }


def valid_tts_cache_stats_snapshot(data):
    required = {
        "entries", "size_bytes", "disk_size_bytes", "cache_entries",
        "cache_disk_size_bytes", "limit_bytes", "ttl_days", "oldest_accessed_at",
        "newest_accessed_at", "expired_entries", "pinned_entries",
        "pinned_size_bytes", "pinned_disk_size_bytes", "fixed_entries",
        "fixed_disk_size_bytes", "pack_entries", "pack_size_bytes",
        "pinned_pack_entries", "pinned_pack_size_bytes",
    }
    return isinstance(data, dict) and required.issubset(data) and all(
        isinstance(data.get(key), int)
        and not isinstance(data.get(key), bool)
        and data[key] >= 0
        for key in required
    )


def valid_book_audio_statistics(data):
    """Validate persisted derived data once, before exposing or reusing it."""
    def number(value):
        return type(value) in (int, float) and 0 <= value < float("inf")

    def count(value):
        return type(value) is int and value >= 0

    def percent(value):
        return value is None or (number(value) and value <= 100)

    if (not isinstance(data, dict) or data.get("schema") != 1
            or not number(data.get("updated_at"))
            or not isinstance(data.get("profile_key"), str)
            or not count(data.get("chunk_chars")) or not data["chunk_chars"]
            or not isinstance(data.get("books"), dict)):
        return False
    for book_id, book in data["books"].items():
        if (not isinstance(book_id, str) or not re.fullmatch(r"[0-9a-f]{32}", book_id) or not isinstance(book, dict)
                or not isinstance(book.get("content_revision"), str)
                or not count(book.get("chapter_count"))
                or not number(book.get("source_modified_at"))
                or type(book.get("coverage_verified")) is not bool
                or not percent(book.get("coverage_percent"))
                or not isinstance(book.get("chapter_hashes"), dict)
                or any(not isinstance(value, str) for value in book["chapter_hashes"].values())):
            return False
        counts = book.get("chapter_sentences")
        if counts is not None and (not isinstance(counts, dict) or len(counts) != book["chapter_count"]
                                   or not all(key.isdigit() and int(key) < book["chapter_count"] and count(value)
                                              for key, value in counts.items())):
            return False
        if book.get("total_sentences") != (sum(counts.values()) if counts is not None else None):
            return False
        for category in ("temporary", "fixed"):
            group = book.get(category)
            if (not isinstance(group, dict)
                    or not all(count(group.get(key)) for key in ("size_bytes", "sentences", "chapters"))
                    or not (group.get("complete_chapters") is None or count(group["complete_chapters"]))
                    or not percent(group.get("coverage_percent"))):
                return False
        if book["coverage_verified"] and (
                counts is None or book["temporary"]["sentences"] + book["fixed"]["sentences"] > sum(counts.values())):
            return False
    return True


def load_tts_cache_stats_snapshot():
    with TTS_CACHE_STATS_LOCK:
        if TTS_CACHE_STATS_STATE["snapshot_loaded"]:
            return
        TTS_CACHE_STATS_STATE["snapshot_loaded"] = True
        try:
            payload = json.loads(TTS_CACHE_STATS_SNAPSHOT_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        data = payload.get("data") if isinstance(payload, dict) and payload.get("schema") == 1 else None
        if not valid_tts_cache_stats_snapshot(data):
            return
        if not valid_book_audio_statistics(data.get("book_audio")):
            data.pop("book_audio", None)
        TTS_CACHE_STATS_STATE["data"] = data
        # Reconcile once after a process restart, not on an elapsed-time schedule.
        TTS_CACHE_STATS_STATE["data_revision"] = -1
    app.logger.info(
        "tts cache stats snapshot loaded entries=%s packs=%s",
        data["entries"],
        data["pack_entries"],
    )


def save_tts_cache_stats_snapshot(data):
    try:
        ensure_private_directory(READER_DIR)
        write_json_atomic(TTS_CACHE_STATS_SNAPSHOT_FILE, {
            "schema": 1,
            "saved_at": int(time.time()),
            "data": data,
        })
    except OSError as exc:
        app.logger.warning("tts cache stats snapshot write failed error=%s", exc)


def refresh_tts_cache_stats_snapshot():
    def report_progress(percent):
        with TTS_CACHE_STATS_LOCK:
            TTS_CACHE_STATS_STATE["progress_percent"] = percent

    while True:
        with TTS_CACHE_STATS_LOCK:
            state = TTS_CACHE_STATS_STATE
            full = state["full_refresh"] or state["data"] is None
            recheck = state["recheck_pending"]
            state["recheck_pending"] = False
            state["rechecking"] = recheck
            book_ids = set(state["pending_books"])
            state["full_refresh"] = False
            state["scanning_full"] = full
            state["pending_books"].clear()
            revision = state["revision"]
            state["progress_percent"] = 0
            state["error"] = ""
        started = time.perf_counter()
        try:
            if full:
                data = scan_tts_cache_stats(report_progress, recheck=recheck)
            else:
                audio = scan_book_audio_statistics(book_ids, report_progress)
                with TTS_CACHE_STATS_LOCK:
                    data = {**state["data"], "book_audio": audio}
            with TTS_CACHE_STATS_LOCK:
                state["data"] = data
                if full:
                    state["data_revision"] = revision
                state["progress_percent"] = 100
            save_tts_cache_stats_snapshot(data)
            app.logger.info("tts cache stats refreshed scope=%s elapsed=%.3fs",
                            "all" if full else len(book_ids), time.perf_counter() - started)
        except Exception:
            app.logger.exception("tts cache stats refresh failed")
            # Keep the old snapshot and failed work for the next event/manual retry.
            # Do not loop immediately on an unreadable file or unavailable database.
            with TTS_CACHE_STATS_LOCK:
                state["full_refresh"] |= full
                state["recheck_pending"] |= recheck
                state["pending_books"].update(book_ids)
                state["error"] = "缓存统计更新失败，请点击刷新重试"
                state["refreshing"] = False
                state["scanning_full"] = False
                state["rechecking"] = False
            return
        with TTS_CACHE_STATS_LOCK:
            state["rechecking"] = False
            if not state["full_refresh"] and not state["pending_books"]:
                state["refreshing"] = False
                state["scanning_full"] = False
                return


def schedule_tts_cache_stats_refresh(force=False, book_ids=None, recheck=False):
    load_tts_cache_stats_snapshot()
    with TTS_CACHE_STATS_LOCK:
        state = TTS_CACHE_STATS_STATE
        if recheck:
            if state["refreshing"] and (state["rechecking"] or state["recheck_pending"]):
                return False
            state["recheck_pending"] = True
            state["full_refresh"] = True
        if book_ids is None and not force and not recheck and state["refreshing"] and state["scanning_full"]:
            return False
        if book_ids is not None:
            state["pending_books"].update(book_ids)
        elif recheck or force or state["data"] is None or state["data_revision"] != state["revision"]:
            state["full_refresh"] = True
        else:
            return False
        if state["refreshing"]:
            return False
        state["refreshing"] = True
        state["progress_percent"] = 0
        state["error"] = ""
    try:
        threading.Thread(target=refresh_tts_cache_stats_snapshot, name="tts-cache-stats", daemon=True).start()
    except Exception:
        with TTS_CACHE_STATS_LOCK:
            state["refreshing"] = False
            state["error"] = "缓存统计更新失败，请点击刷新重试"
        app.logger.exception("tts cache stats worker could not start")
        return False
    return True


def update_listening_statistics(book_id, playing):
    # Debounce on the server: navigating away can suspend browser timers.
    with TTS_CACHE_STATS_LOCK:
        state = TTS_CACHE_STATS_STATE
        previous = state["stop_timers"].pop(book_id, None)
        if previous:
            previous.cancel()
        if playing:
            state["stopped_books"].discard(book_id)
            return
        state["stopped_books"].add(book_id)

        def stopped():
            with TTS_CACHE_STATS_LOCK:
                if state["stop_timers"].get(book_id) is not timer:
                    return
                state["stop_timers"].pop(book_id, None)
            schedule_tts_cache_stats_refresh(book_ids={book_id})

        timer = threading.Timer(TTS_BOOK_STATS_DEBOUNCE_SECONDS, stopped)
        timer.daemon = True
        state["stop_timers"][book_id] = timer
        timer.start()


def refresh_finished_book_audio(book_id):
    # An in-flight audio build can finish after the listener has already stopped.
    if active_tts_offline_job_for_book(book_id):
        return
    with TTS_CACHE_STATS_LOCK:
        if book_id in TTS_CACHE_STATS_STATE["stopped_books"]:
            update_listening_statistics(book_id, False)


def invalidate_tts_cache_stats(refresh=False, book_id=None):
    with TTS_CACHE_STATS_LOCK:
        TTS_CACHE_STATS_STATE["revision"] += 1
    if refresh:
        schedule_tts_cache_stats_refresh(force=True, book_ids={book_id} if book_id else None)


def tts_cache_stats():
    load_tts_cache_stats_snapshot()
    schedule_tts_cache_stats_refresh()
    with TTS_CACHE_STATS_LOCK:
        data = TTS_CACHE_STATS_STATE["data"]
        refreshing = TTS_CACHE_STATS_STATE["refreshing"]
    if data is not None:
        result = {key: value for key, value in data.items() if key != "book_audio"}
        result["refreshing"] = refreshing
        return result
    # Initial requests share the background scan, never launch a second full scan.
    return {"ready": False, "refreshing": refreshing, "limit_bytes": tts_cache_limit_bytes(),
            "ttl_days": max(1, round(tts_cache_ttl_seconds() / 86400))}


def clean_tts_text(value, max_chars):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:max_chars]


def tts_cache_payload(text, settings):
    return {
        "schema": 2,
        "provider": "mimo",
        "text": text,
        "model": settings.get("model"),
        "voice_id": settings.get("voice_id"),
        # Keep the legacy cache namespace so converted WAV files retain their keys.
        "format": "wav",
        "style_prompt": settings.get("style_prompt"),
    }

def tts_cache_key(text, settings):
    raw = json.dumps(tts_cache_payload(text, settings), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def tts_cache_path(cache_key, audio_format):
    suffix = audio_format if audio_format in TTS_AUDIO_FORMATS else "m4a"
    return TTS_CACHE_DIR / f"{cache_key}.{suffix}"



def tts_cache_key_lock(cache_key):
    return TTS_CACHE_KEY_LOCKS[int(cache_key[:8], 16) % len(TTS_CACHE_KEY_LOCKS)]

def open_tts_offline_db():
    ensure_private_directory(READER_DIR)
    connection = sqlite3.connect(TTS_OFFLINE_DB, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA busy_timeout=30000")
    connection.execute("PRAGMA synchronous=NORMAL")
    os.chmod(TTS_OFFLINE_DB, 0o600)
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS offline_tts_refs (
            book_id TEXT NOT NULL,
            chapter_index INTEGER NOT NULL,
            chapter_hash TEXT NOT NULL,
            sentence_index INTEGER NOT NULL,
            sentence_text TEXT NOT NULL,
            profile_key TEXT NOT NULL,
            cache_key TEXT NOT NULL,
            audio_format TEXT NOT NULL,
            size_bytes INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            PRIMARY KEY (book_id, chapter_index, sentence_index, profile_key)
        )
        """
    )
    connection.execute("CREATE INDEX IF NOT EXISTS offline_tts_cache_key ON offline_tts_refs(cache_key)")
    connection.execute("CREATE INDEX IF NOT EXISTS offline_tts_book_profile ON offline_tts_refs(book_id, profile_key)")
    connection.commit()
    return connection


def tts_offline_profile_key(settings):
    payload = tts_cache_payload("", settings)
    payload.pop("text", None)
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def tts_offline_chapter_data(book, chapter_index, settings, include_cache_keys=True):
    payload = chapter_payload(book, chapter_index, include_book=False)
    chapter = payload["chapter"]
    layout = epub_layout(book, chapter_index, chapter["paragraphs"])
    max_chars = int(settings.get("chunk_chars", 260))
    sentences = []
    for paragraph in (layout or chapter)["paragraphs"]:
        if paragraph.get("type") == "image":
            continue
        for sentence in paragraph.get("sentences", []):
            text = clean_tts_text(sentence.get("tts_text", sentence["text"]), max_chars)
            if not text or not re.search(r"[A-Za-z0-9\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", text):
                continue
            item = {
                "index": int(sentence.get("index", len(sentences))),
                "text": text,
            }
            if include_cache_keys:
                item["cache_key"] = tts_cache_key(text, settings)
            sentences.append(item)
    chapter_raw = json.dumps(
        [item["text"] for item in sentences],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return {
        "book_id": book["id"],
        "content_revision": book.get("content_revision", ""),
        "chunk_chars": max_chars,
        "index": int(chapter.get("index", chapter_index)),
        "title": chapter.get("title", f"第 {chapter_index + 1} 章"),
        "hash": hashlib.sha256(chapter_raw.encode("utf-8")).hexdigest(),
        "sentences": sentences,
    }



def tts_sentence_index_book_key(book):
    payload = {
        "format": book.get("format", ""),
        "metadata_version": int(book.get("metadata_version") or 0),
    }
    if book.get("format") == "epub":
        stored_name = book.get("stored_name", "")
        source_path = book_dir(book["id"]) / stored_name if stored_name else None
        try:
            stat = source_path.stat() if source_path else None
        except OSError:
            stat = None
        payload.update({
            "stored_name": stored_name,
            "omit_epub_notes": True,
            "source_size": int(stat.st_size) if stat else -1,
            "source_mtime_ns": int(stat.st_mtime_ns) if stat else -1,
            "chapters": [
                [
                    int(chapter.get("index", index)),
                    chapter.get("href", ""),
                    chapter.get("fragment", ""),
                    chapter.get("end_fragment", ""),
                ]
                for index, chapter in enumerate(book.get("chapters", []))
            ],
        })
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def tts_sentence_index_chapter_key(book, chapter_record, fallback_index, book_key):
    if book.get("format") == "epub":
        payload = {
            "book": book_key,
            "index": int(chapter_record.get("index", fallback_index)),
            "href": chapter_record.get("href", ""),
            "fragment": chapter_record.get("fragment", ""),
            "end_fragment": chapter_record.get("end_fragment", ""),
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    else:
        raw = str(chapter_record.get("text", ""))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_tts_sentence_index(book_id):
    path = book_tts_sentence_index_path(book_id)
    with READER_IO_LOCK:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeError):
            return {}
    return data if isinstance(data, dict) else {}


def save_tts_sentence_index(book_id, data, notify_statistics=True):
    with READER_IO_LOCK:
        write_json_atomic(book_tts_sentence_index_path(book_id), data)
    if notify_statistics:
        schedule_tts_cache_stats_refresh(book_ids={book_id})


def ensure_tts_sentence_counts(book, settings, notify_statistics=True):
    book_id = book["id"]
    lock = TTS_SENTENCE_INDEX_LOCKS[int(book_id[:8], 16) % len(TTS_SENTENCE_INDEX_LOCKS)]
    max_chars = int(settings.get("chunk_chars", 260))
    started = time.perf_counter()
    with lock:
        latest = read_book_record(book_id)
        book_key = tts_sentence_index_book_key(latest)
        cached = load_tts_sentence_index(book_id)
        cached_entries = cached.get("chapters", {}) if (
            cached.get("version") == TTS_SENTENCE_INDEX_VERSION
            and cached.get("book_key") == book_key
            and cached.get("chunk_chars") == max_chars
            and isinstance(cached.get("chapters"), dict)
        ) else {}
        entries = {}
        counts = {}
        parsed = 0
        for fallback_index, chapter_record in enumerate(latest.get("chapters", [])):
            chapter_index = int(chapter_record.get("index", fallback_index))
            source_key = tts_sentence_index_chapter_key(latest, chapter_record, fallback_index, book_key)
            cached_entry = cached_entries.get(str(chapter_index), {})
            count = cached_entry.get("sentence_count") if (
                isinstance(cached_entry, dict) and cached_entry.get("source_key") == source_key
            ) else None
            if not isinstance(count, int) or isinstance(count, bool) or count < 0:
                chapter = tts_offline_chapter_data(
                    latest,
                    chapter_index,
                    settings,
                    include_cache_keys=False,
                )
                count = len(chapter["sentences"])
                parsed += 1
            counts[chapter_index] = count
            entries[str(chapter_index)] = {
                "source_key": source_key,
                "sentence_count": count,
            }
        data = {
            "version": TTS_SENTENCE_INDEX_VERSION,
            "book_key": book_key,
            "chunk_chars": max_chars,
            "chapters": entries,
        }
        with READER_IO_LOCK:
            current = read_book_summary(book_id)
            if current.get("content_revision", "") != latest.get("content_revision", ""):
                raise ValueError("书籍已更新，请重新打开")
            if data != cached:
                save_tts_sentence_index(book_id, data, notify_statistics=notify_statistics)
    if parsed:
        app.logger.info(
            "tts sentence index updated book=%s parsed=%s cached=%s elapsed=%.3fs",
            book_id,
            parsed,
            len(counts) - parsed,
            time.perf_counter() - started,
        )
    return latest, counts


def pinned_tts_cache_keys(completed_only=False):
    pending_cutoff = time.time() - TTS_OFFLINE_JOB_RETENTION_SECONDS
    where = "size_bytes > 0 AND audio_format = 'm4a'" if completed_only else "size_bytes > 0 OR created_at >= ?"
    params = () if completed_only else (pending_cutoff,)
    with TTS_OFFLINE_LOCK:
        connection = open_tts_offline_db()
        try:
            return {
                row["cache_key"]
                for row in connection.execute(
                    f"SELECT DISTINCT cache_key FROM offline_tts_refs WHERE {where}",
                    params,
                )
            }
        finally:
            connection.close()


def is_tts_cache_pinned(cache_key):
    pending_cutoff = time.time() - TTS_OFFLINE_JOB_RETENTION_SECONDS
    with TTS_OFFLINE_LOCK:
        connection = open_tts_offline_db()
        try:
            row = connection.execute(
                "SELECT 1 FROM offline_tts_refs WHERE cache_key = ? AND (size_bytes > 0 OR created_at >= ?) LIMIT 1",
                (cache_key, pending_cutoff),
            ).fetchone()
            return row is not None
        finally:
            connection.close()


def save_tts_offline_ref(book_id, chapter, sentence, profile_key, audio_format, size_bytes=0):
    with TTS_OFFLINE_LOCK:
        connection = open_tts_offline_db()
        try:
            with connection:
                connection.execute(
                    """
                    INSERT INTO offline_tts_refs (
                        book_id, chapter_index, chapter_hash, sentence_index, sentence_text,
                        profile_key, cache_key, audio_format, size_bytes, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(book_id, chapter_index, sentence_index, profile_key) DO UPDATE SET
                        chapter_hash = excluded.chapter_hash,
                        sentence_text = excluded.sentence_text,
                        cache_key = excluded.cache_key,
                        audio_format = excluded.audio_format,
                        size_bytes = CASE WHEN offline_tts_refs.cache_key = excluded.cache_key AND excluded.size_bytes = 0 THEN offline_tts_refs.size_bytes ELSE excluded.size_bytes END,
                        created_at = excluded.created_at
                    """,
                    (
                        book_id,
                        chapter["index"],
                        chapter["hash"],
                        sentence["index"],
                        sentence["text"],
                        profile_key,
                        sentence["cache_key"],
                        audio_format,
                        max(0, int(size_bytes)),
                        time.time(),
                    ),
                )
        finally:
            connection.close()


def remove_tts_offline_ref(book_id, chapter_index, sentence_index, profile_key):
    with TTS_OFFLINE_LOCK:
        connection = open_tts_offline_db()
        try:
            with connection:
                connection.execute(
                    "DELETE FROM offline_tts_refs WHERE book_id = ? AND chapter_index = ? AND sentence_index = ? AND profile_key = ?",
                    (book_id, chapter_index, sentence_index, profile_key),
                )
        finally:
            connection.close()


def load_tts_offline_refs_by_chapter(book_id, profile_key):
    with TTS_OFFLINE_LOCK:
        connection = open_tts_offline_db()
        try:
            rows = connection.execute(
                """
                SELECT chapter_index, chapter_hash, sentence_index, sentence_text,
                       cache_key, audio_format
                FROM offline_tts_refs
                WHERE book_id = ? AND profile_key = ? AND size_bytes > 0
                """,
                (book_id, profile_key),
            ).fetchall()
        finally:
            connection.close()
    grouped = {}
    for row in rows:
        grouped.setdefault(int(row["chapter_index"]), []).append(row)
    return grouped


def valid_tts_offline_sentence_indexes_from_rows(chapter, rows):
    expected = {int(item["index"]): item for item in chapter["sentences"]}
    valid = set()
    for row in rows:
        sentence = expected.get(int(row["sentence_index"]))
        if (
            row["audio_format"] != "m4a"
            or row["chapter_hash"] != chapter["hash"]
            or not sentence
            or row["sentence_text"] != sentence["text"]
            or row["cache_key"] != sentence["cache_key"]
        ):
            continue
        path = tts_cache_path(row["cache_key"], "m4a")
        try:
            if path.is_file() and path.stat().st_size > 0:
                valid.add(int(row["sentence_index"]))
        except OSError:
            continue
    return valid


def valid_tts_offline_sentence_indexes(book_id, chapter, profile_key):
    rows = load_tts_offline_refs_by_chapter(book_id, profile_key).get(int(chapter["index"]), [])
    return valid_tts_offline_sentence_indexes_from_rows(chapter, rows)


def valid_tts_offline_pack(book_id, chapter, spec, profile_key, valid_sentences=None):
    required = {int(item["index"]) for item in spec["sentences"]}
    if valid_sentences is None:
        valid_sentences = valid_tts_offline_sentence_indexes(book_id, chapter, profile_key)
    if not required or not required.issubset(valid_sentences):
        return None
    manifest = load_tts_pack_manifest(spec["pack_key"])
    if not tts_pack_manifest_matches(manifest, book_id, chapter, spec, profile_key):
        return None
    segment_indexes = {int(item.get("index", -1)) for item in manifest.get("segments", [])}
    return manifest if segment_indexes == required else None


def tts_offline_chapter_status(
    book,
    chapter_record,
    fallback_index,
    settings,
    profile_key,
    chapter_rows=None,
    inspect=False,
    known_sentence_count=None,
):
    chapter_index = int(chapter_record.get("index", fallback_index))
    rows = list(chapter_rows or [])
    if not rows and not inspect:
        if known_sentence_count is None:
            known_sentence_count = len(tts_offline_chapter_data(
                book, chapter_index, settings, include_cache_keys=False,
            )["sentences"])
        return {
            "index": chapter_index,
            "title": display_chapter_title(chapter_record, fallback_index),
            "chapter_hash": "",
            "server_sentences": 0,
            "total_sentences": int(known_sentence_count),
            "server_packs": 0,
            "total_packs": None,
            "server_size_bytes": 0,
            "server_sentence_size_bytes": 0,
            "server_pack_size_bytes": 0,
        }

    chapter = tts_offline_chapter_data(book, chapter_index, settings)
    valid_sentences = valid_tts_offline_sentence_indexes_from_rows(chapter, rows)
    sentence_size_bytes = 0
    seen_sentence_keys = set()
    for sentence in chapter["sentences"]:
        if sentence["index"] not in valid_sentences or sentence["cache_key"] in seen_sentence_keys:
            continue
        seen_sentence_keys.add(sentence["cache_key"])
        try:
            sentence_size_bytes += tts_cache_path(sentence["cache_key"], "m4a").stat().st_size
        except OSError:
            pass
    pack_size_bytes = 0
    pack_count = 0
    specs = tts_pack_specs(chapter, settings)
    for spec in specs:
        manifest = valid_tts_offline_pack(book["id"], chapter, spec, profile_key, valid_sentences)
        if not manifest:
            continue
        pack_count += 1
        pack_size_bytes += int(manifest.get(
            "cache_size_bytes",
            manifest.get("size_bytes", 0),
        ))
    return {
        "index": chapter_index,
        "title": display_chapter_title(chapter_record, fallback_index),
        "chapter_hash": chapter["hash"],
        "server_sentences": len(valid_sentences),
        "total_sentences": len(chapter["sentences"]),
        "server_packs": pack_count,
        "total_packs": len(specs),
        "server_size_bytes": sentence_size_bytes + pack_size_bytes,
        "server_sentence_size_bytes": sentence_size_bytes,
        "server_pack_size_bytes": pack_size_bytes,
    }


def tts_offline_status_lock(book_id):
    return TTS_OFFLINE_STATUS_LOCKS[
        int(book_id[:8], 16) % len(TTS_OFFLINE_STATUS_LOCKS)
    ]


def tts_offline_status_snapshot_path(book_id, profile_key):
    return book_dir(book_id) / f"tts_offline_status_{profile_key}.json"


def invalidate_tts_offline_status_snapshot(book_id, profile_key):
    with tts_offline_status_lock(book_id):
        try:
            tts_offline_status_snapshot_path(book_id, profile_key).unlink()
        except OSError:
            pass


def tts_offline_ref_fingerprint(book_id, profile_key):
    with TTS_OFFLINE_LOCK:
        connection = open_tts_offline_db()
        try:
            row = connection.execute(
                """
                SELECT COUNT(*) AS entries,
                       COALESCE(SUM(size_bytes), 0) AS size_bytes,
                       COALESCE(MAX(created_at), 0) AS newest_created_at,
                       COALESCE(SUM(chapter_index), 0) AS chapter_sum,
                       COALESCE(SUM(sentence_index), 0) AS sentence_sum
                FROM offline_tts_refs
                WHERE book_id = ? AND profile_key = ?
                """,
                (book_id, profile_key),
            ).fetchone()
        finally:
            connection.close()
    return [
        int(row["entries"]),
        int(row["size_bytes"]),
        float(row["newest_created_at"]),
        int(row["chapter_sum"]),
        int(row["sentence_sum"]),
    ]


def tts_offline_book_signature(book, settings):
    sentence_index = load_tts_sentence_index(book["id"])
    payload = {
        "sentence_index_version": TTS_SENTENCE_INDEX_VERSION,
        "pack_schema_version": TTS_PACK_SCHEMA_VERSION,
        "chunk_chars": int(settings.get("chunk_chars", 260)),
        "sentence_index": sentence_index,
        "chapter_titles": [
            [
                int(chapter.get("index", index)),
                display_chapter_title(chapter, index),
            ]
            for index, chapter in enumerate(book.get("chapters", []))
        ],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_tts_offline_status_snapshot(book_id, profile_key, book_signature, ref_fingerprint):
    path = tts_offline_status_snapshot_path(book_id, profile_key)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if (
        not isinstance(payload, dict)
        or payload.get("version") != TTS_OFFLINE_STATUS_SNAPSHOT_VERSION
        or payload.get("profile_key") != profile_key
        or payload.get("book_signature") != book_signature
        or payload.get("ref_fingerprint") != ref_fingerprint
        or not isinstance(payload.get("status"), dict)
        or not isinstance(payload["status"].get("chapters"), list)
    ):
        return None
    return payload["status"]


def save_tts_offline_status_snapshot(
    book_id,
    profile_key,
    book_signature,
    ref_fingerprint,
    status,
):
    try:
        write_json_atomic(
            tts_offline_status_snapshot_path(book_id, profile_key),
            {
                "version": TTS_OFFLINE_STATUS_SNAPSHOT_VERSION,
                "saved_at": int(time.time()),
                "profile_key": profile_key,
                "book_signature": book_signature,
                "ref_fingerprint": ref_fingerprint,
                "status": status,
            },
        )
    except OSError as exc:
        app.logger.warning("tts offline status snapshot write failed book=%s error=%s", book_id, exc)


def tts_offline_book_status(book, settings, use_snapshot=True):
    started = time.perf_counter()
    book, sentence_counts = ensure_tts_sentence_counts(book, settings)
    sentence_index_seconds = time.perf_counter() - started
    profile_key = tts_offline_profile_key(settings)
    book_signature = tts_offline_book_signature(book, settings)
    lock = tts_offline_status_lock(book["id"])

    with lock:
        refs_started = time.perf_counter()
        ref_fingerprint = tts_offline_ref_fingerprint(book["id"], profile_key)
        refs_seconds = time.perf_counter() - refs_started
        snapshot_started = time.perf_counter()
        if use_snapshot:
            cached = load_tts_offline_status_snapshot(
                book["id"],
                profile_key,
                book_signature,
                ref_fingerprint,
            )
            if cached is not None:
                return cached, {
                    "sentence_index_seconds": sentence_index_seconds,
                    "refs_seconds": refs_seconds,
                    "chapters_seconds": 0.0,
                    "snapshot_seconds": time.perf_counter() - snapshot_started,
                    "snapshot_hit": True,
                    "total_seconds": time.perf_counter() - started,
                }

        snapshot_seconds = time.perf_counter() - snapshot_started
        refs_started = time.perf_counter()
        refs_by_chapter = load_tts_offline_refs_by_chapter(book["id"], profile_key)
        refs_seconds += time.perf_counter() - refs_started
        chapters_started = time.perf_counter()
        chapters = [
            tts_offline_chapter_status(
                book,
                chapter_record,
                index,
                settings,
                profile_key,
                refs_by_chapter.get(int(chapter_record.get("index", index)), []),
                known_sentence_count=sentence_counts[int(chapter_record.get("index", index))],
            )
            for index, chapter_record in enumerate(book.get("chapters", []))
        ]
        chapters_seconds = time.perf_counter() - chapters_started

        voice_id = settings.get("voice_id") or "冰糖"
        voice = next((item for item in TTS_VOICE_OPTIONS if item.get("id") == voice_id), None)
        status = {
            "profile_key": profile_key,
            "profile_label": (voice or {}).get("name") or voice_id,
            "pack_schema_version": TTS_PACK_SCHEMA_VERSION,
            "chapters": chapters,
        }
        if use_snapshot and ref_fingerprint == tts_offline_ref_fingerprint(book["id"], profile_key):
            save_tts_offline_status_snapshot(
                book["id"],
                profile_key,
                book_signature,
                ref_fingerprint,
                status,
            )

    return status, {
        "sentence_index_seconds": sentence_index_seconds,
        "refs_seconds": refs_seconds,
        "chapters_seconds": chapters_seconds,
        "snapshot_seconds": snapshot_seconds,
        "snapshot_hit": False,
        "total_seconds": time.perf_counter() - started,
    }


def tts_offline_chapter_manifest(book, chapter_index, config):
    settings = config["reader_tts"]
    profile_key = tts_offline_profile_key(settings)
    chapter = tts_offline_chapter_data(book, chapter_index, settings)
    valid_sentences = valid_tts_offline_sentence_indexes(book["id"], chapter, profile_key)
    entries = []
    specs = tts_pack_specs(chapter, settings)
    for position, spec in enumerate(specs):
        manifest = valid_tts_offline_pack(book["id"], chapter, spec, profile_key, valid_sentences)
        if not manifest:
            continue
        entries.append(public_tts_pack_manifest(
            manifest,
            f"/api/books/{book['id']}/tts-offline/chapters/{chapter['index']}/packs/{spec['pack_key']}",
            specs[position + 1:],
        ))
    return {
        "book_id": book["id"],
        "chapter_index": chapter["index"],
        "chapter_title": chapter["title"],
        "chapter_hash": chapter["hash"],
        "profile_key": profile_key,
        "sentence_count": len(chapter["sentences"]),
        "pack_count": len(specs),
        "entries": entries,
    }


def cleanup_tts_offline_jobs_locked():
    cutoff = time.time() - TTS_OFFLINE_JOB_RETENTION_SECONDS
    stale = [
        job_id for job_id, job in TTS_OFFLINE_JOBS.items()
        if job.get("status") in {"done", "error", "cancelled"} and job.get("updated_at", 0) < cutoff
    ]
    for job_id in stale:
        TTS_OFFLINE_JOBS.pop(job_id, None)


def active_tts_offline_job_for_book(book_id):
    with TTS_OFFLINE_JOB_LOCK:
        cleanup_tts_offline_jobs_locked()
        job = next((
            item for item in TTS_OFFLINE_JOBS.values()
            if item.get("book_id") == book_id and item.get("status") in {"queued", "running"}
        ), None)
        return public_tts_offline_job(job) if job else None

def public_tts_offline_job(job):
    return {
        key: job.get(key)
        for key in (
            "id", "book_id", "chapter_indexes", "status", "message", "progress", "total_sentences",
            "completed_sentences", "failed_sentences", "cached_sentences", "generated_sentences",
            "total_packs", "completed_packs", "failed_packs", "size_bytes", "error",
            "cancel_requested", "created_at", "updated_at",
        )
    }


def update_tts_offline_job(job_id, **updates):
    with TTS_OFFLINE_JOB_LOCK:
        job = TTS_OFFLINE_JOBS.get(job_id)
        if not job:
            return
        job.update(updates)
        job["updated_at"] = time.time()
        total = max(1, int(job.get("total_sentences") or 0))
        completed = int(job.get("completed_sentences") or 0) + int(job.get("failed_sentences") or 0)
        if job.get("status") == "done":
            job["progress"] = 100
        elif total:
            job["progress"] = min(99, round(completed / total * 100))


def tts_offline_job_cancel_requested(job_id):
    with TTS_OFFLINE_JOB_LOCK:
        job = TTS_OFFLINE_JOBS.get(job_id)
        return bool(job and job.get("cancel_requested"))


def process_tts_offline_job(job_id, book_id, chapter_indexes):
    try:
        config = load_config()
        config = json.loads(json.dumps(config))
        config["reader_tts"]["cache_enabled"] = True
        settings = config["reader_tts"]
        book = read_book_record(book_id)
        chapters = [tts_offline_chapter_data(book, index, settings) for index in chapter_indexes]
        total = sum(len(chapter["sentences"]) for chapter in chapters)
        total_packs = sum(len(tts_pack_specs(chapter, settings)) for chapter in chapters)
        if tts_offline_job_cancel_requested(job_id):
            update_tts_offline_job(job_id, status="cancelled", message="任务已取消", total_sentences=total)
            return
        worker_count = min(TTS_OFFLINE_CHAPTER_WORKERS, len(chapters))
        message = "正在生成并固定服务器缓存"
        if worker_count > 1:
            message += f"（{worker_count} 章并行）"
        update_tts_offline_job(
            job_id,
            status="running",
            message=message,
            total_sentences=total,
            total_packs=total_packs,
        )
        profile_key = tts_offline_profile_key(settings)
        audio_format = "m4a"
        stats = {
            "completed_sentences": 0,
            "failed_sentences": 0,
            "cached_sentences": 0,
            "generated_sentences": 0,
            "completed_packs": 0,
            "failed_packs": 0,
            "size_bytes": 0,
            "error": "",
        }
        stats_lock = threading.Lock()

        def process_chapter(chapter):
            for sentence in chapter["sentences"]:
                if tts_offline_job_cancel_requested(job_id):
                    return
                save_tts_offline_ref(book_id, chapter, sentence, profile_key, audio_format)
                succeeded = False
                cached_result = False
                size = 0
                error = ""
                try:
                    result = synthesize_reader_tts(sentence["text"], config)
                    path = result.get("path") or tts_cache_path(sentence["cache_key"], audio_format)
                    if not path.is_file() and result.get("data"):
                        with TTS_CACHE_LOCK:
                            ensure_private_directory(TTS_CACHE_DIR)
                            write_private_bytes_atomic(path, result["data"])
                    size = path.stat().st_size
                    save_tts_offline_ref(book_id, chapter, sentence, profile_key, audio_format, size)
                    succeeded = True
                    cached_result = bool(result.get("cached"))
                except Exception as exc:
                    error = " ".join(str(exc).split())[:500]
                    try:
                        remove_tts_offline_ref(book_id, chapter["index"], sentence["index"], profile_key)
                    except sqlite3.Error as cleanup_error:
                        app.logger.warning(
                            "tts offline failed ref cleanup error book=%s chapter=%s sentence=%s error=%s",
                            book_id,
                            chapter["index"],
                            sentence["index"],
                            cleanup_error,
                        )
                    app.logger.warning(
                        "tts offline sentence failed book=%s chapter=%s sentence=%s key=%s chars=%s error=%s",
                        book_id,
                        chapter["index"],
                        sentence["index"],
                        sentence["cache_key"][:12],
                        len(sentence["text"]),
                        error,
                    )

                with stats_lock:
                    if succeeded:
                        stats["completed_sentences"] += 1
                        stats["size_bytes"] += size
                        if cached_result:
                            stats["cached_sentences"] += 1
                        else:
                            stats["generated_sentences"] += 1
                    else:
                        stats["failed_sentences"] += 1
                        stats["error"] = error
                    update_tts_offline_job(job_id, **stats)

            if tts_offline_job_cancel_requested(job_id):
                return
            valid_sentences = valid_tts_offline_sentence_indexes(book_id, chapter, profile_key)
            pack_specs = tts_pack_specs(chapter, settings)
            if pack_specs:
                update_tts_offline_job(job_id, message="正在生成固定播放包")

            def process_pack(spec):
                if tts_offline_job_cancel_requested(job_id):
                    return
                required = {int(item["index"]) for item in spec["sentences"]}
                succeeded = False
                error = ""
                try:
                    if not required.issubset(valid_sentences):
                        raise ValueError("播放包包含生成失败的句子")
                    build_reader_tts_pack(book_id, chapter, spec, config, prune_cache=False)
                    succeeded = True
                except Exception as exc:
                    error = " ".join(str(exc).split())[:500]
                    app.logger.warning(
                        "tts offline pack failed book=%s chapter=%s pack=%s sentences=%s-%s error=%s",
                        book_id,
                        chapter["index"],
                        spec["pack_key"][:12],
                        spec["start_sentence_index"],
                        spec["end_sentence_index"],
                        error,
                    )
                with stats_lock:
                    if succeeded:
                        stats["completed_packs"] += 1
                    else:
                        stats["failed_packs"] += 1
                        if not stats["error"]:
                            stats["error"] = error
                    update_tts_offline_job(job_id, **stats)

            pack_worker_count = min(TTS_OFFLINE_PACK_WORKERS, len(pack_specs))
            if pack_worker_count == 1:
                process_pack(pack_specs[0])
            elif pack_worker_count > 1:
                with ThreadPoolExecutor(
                    max_workers=pack_worker_count,
                    thread_name_prefix="tts-offline-pack",
                ) as executor:
                    list(executor.map(process_pack, pack_specs))

        if worker_count == 1:
            process_chapter(chapters[0])
        else:
            with ThreadPoolExecutor(
                max_workers=worker_count,
                thread_name_prefix="tts-offline-chapter",
            ) as executor:
                list(executor.map(process_chapter, chapters))

        maybe_prune_tts_pack_cache(force=True)

        with stats_lock:
            final_stats = dict(stats)
        cached = final_stats["cached_sentences"]
        generated = final_stats["generated_sentences"]
        failed = final_stats["failed_sentences"]
        completed_packs = final_stats["completed_packs"]
        failed_packs = final_stats["failed_packs"]
        total_size = final_stats["size_bytes"]
        if tts_offline_job_cancel_requested(job_id):
            message = f"已取消：复用 {cached} 句，生成 {generated} 句"
            if failed:
                message += f"，失败 {failed} 句"
            update_tts_offline_job(job_id, status="cancelled", message=message)
            app.logger.info(
                "tts offline job cancelled book=%s chapters=%s cached=%s generated=%s failed=%s bytes=%s",
                book_id,
                len(chapter_indexes),
                cached,
                generated,
                failed,
                total_size,
            )
            return
        message = f"完成：复用 {cached} 句，生成 {generated} 句"
        if failed:
            message += f"，失败 {failed} 句"
        message += f"；播放包 {completed_packs}/{total_packs}"
        if failed_packs:
            message += f"，失败 {failed_packs} 包"
        update_tts_offline_job(job_id, status="done", message=message)
        app.logger.info(
            "tts offline job done book=%s chapters=%s cached=%s generated=%s failed=%s bytes=%s",
            book_id,
            len(chapter_indexes),
            cached,
            generated,
            failed,
            total_size,
        )
    except Exception as exc:
        app.logger.warning("tts offline job failed book=%s error=%s", book_id, exc)
        update_tts_offline_job(job_id, status="error", message="服务器固定缓存失败", error=str(exc))
    finally:
        invalidate_tts_cache_stats(refresh=True, book_id=book_id)


def delete_tts_offline_refs(book_id, chapter_indexes=None, profile_key=None, delete_files=False):
    with TTS_OFFLINE_LOCK:
        connection = open_tts_offline_db()
        try:
            params = [book_id]
            where = "book_id = ?"
            if chapter_indexes is not None:
                placeholders = ",".join("?" for _ in chapter_indexes)
                if not placeholders:
                    return {"entries": 0, "size_bytes": 0}
                where += f" AND chapter_index IN ({placeholders})"
                params.extend(chapter_indexes)
            if profile_key:
                where += " AND profile_key = ?"
                params.append(profile_key)
            rows = connection.execute(
                f"SELECT DISTINCT cache_key, audio_format, size_bytes FROM offline_tts_refs WHERE {where}",
                params,
            ).fetchall()
            with connection:
                connection.execute(f"DELETE FROM offline_tts_refs WHERE {where}", params)
            remaining = {
                row["cache_key"]
                for row in connection.execute(
                    "SELECT DISTINCT cache_key FROM offline_tts_refs WHERE cache_key IN ({})".format(
                        ",".join("?" for _ in rows)
                    ),
                    [row["cache_key"] for row in rows],
                )
            } if rows else set()
        finally:
            connection.close()
    affected_size = sum(max(0, int(row["size_bytes"] or 0)) for row in rows)
    # Every reference for this book is gone, so its own manifests cannot still
    # be pinned. Partial removals still protect packs used by other chapters.
    preserve_pinned_packs = chapter_indexes is not None or bool(profile_key)
    with TTS_PACK_CACHE_LOCK:
        removed_packs = delete_unpinned_tts_pack_files(
            book_id, chapter_indexes, profile_key, preserve_pinned_packs,
        )
    removed_size = int(removed_packs["size_bytes"])
    if not delete_files:
        result = {
            "entries": len(rows),
            "pack_entries": removed_packs["entries"],
            "size_bytes": affected_size + removed_size,
            "removed_size_bytes": removed_size,
        }
        invalidate_tts_cache_stats(refresh=True, book_id=book_id)
        return result
    for row in rows:
        if row["cache_key"] in remaining:
            continue
        path = tts_cache_path(row["cache_key"], row["audio_format"])
        try:
            removed_size += path.stat().st_size
            path.unlink()
        except OSError:
            pass
    result = {
        "entries": len(rows),
        "pack_entries": removed_packs["entries"],
        "size_bytes": affected_size + removed_packs["size_bytes"],
        "removed_size_bytes": removed_size,
    }
    # Deleted single audio can also back another book's unpinned alias pack.
    invalidate_tts_cache_stats(refresh=True)
    return result


def tts_pack_manifests_for_book(book_id, rebuild=False):
    # Pack keys include book identity and are immutable. Reconcile filenames
    # so older caches, new packs and external removals need no write-path hooks.
    # Only previously unseen manifests need to be read in full.
    with TTS_PACK_CACHE_LOCK:
        paths = {
            path.stem: path for path in TTS_PACK_CACHE_DIR.glob("*.json")
            if re.fullmatch(r"[0-9a-f]{64}", path.stem)
        }
        connection = None
        try:
            ensure_private_directory(TTS_PACK_INDEX_DB.parent)
            connection = sqlite3.connect(TTS_PACK_INDEX_DB, timeout=5)
            os.chmod(TTS_PACK_INDEX_DB, 0o600)
            connection.execute(
                "CREATE TABLE IF NOT EXISTS pack_owners ("
                "pack_key TEXT PRIMARY KEY, book_id TEXT NOT NULL) WITHOUT ROWID"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS pack_owners_book ON pack_owners(book_id)"
            )
            known = {row[0] for row in connection.execute("SELECT pack_key FROM pack_owners")}
            missing = known - paths.keys()
            additions = []
            for pack_key in paths.keys() if rebuild else paths.keys() - known:
                try:
                    manifest = json.loads(paths[pack_key].read_text(encoding="utf-8"))
                except (OSError, ValueError, TypeError):
                    continue
                if not isinstance(manifest, dict) or manifest.get("pack_key") != pack_key:
                    continue
                owner = manifest.get("book_id")
                if not isinstance(owner, str) or not re.fullmatch(r"[0-9a-f]{32}", owner):
                    continue
                additions.append((pack_key, owner))
            if rebuild or missing or additions:
                with connection:
                    if rebuild:
                        connection.execute("DELETE FROM pack_owners")
                    connection.executemany(
                        "DELETE FROM pack_owners WHERE pack_key = ?",
                        ((key,) for key in missing),
                    )
                    connection.executemany(
                        "INSERT OR REPLACE INTO pack_owners(pack_key, book_id) VALUES (?, ?)",
                        additions,
                    )
            if book_id is None:
                return list(paths.values())
            return [
                paths[row[0]] for row in connection.execute(
                    "SELECT pack_key FROM pack_owners WHERE book_id = ?", (book_id,),
                ) if row[0] in paths
            ]
        except (OSError, sqlite3.Error) as exc:
            app.logger.warning("tts pack ownership index unavailable; scanning manifests error=%s", exc)
            return list(paths.values())
        finally:
            if connection is not None:
                connection.close()


def pinned_tts_pack_keys(book_id=None, manifest_paths=None):
    if not TTS_PACK_CACHE_DIR.is_dir():
        return set()
    with TTS_OFFLINE_LOCK:
        connection = open_tts_offline_db()
        try:
            rows = connection.execute(
                """
                SELECT book_id, chapter_index, chapter_hash, profile_key, sentence_index,
                       cache_key, audio_format
                FROM offline_tts_refs WHERE size_bytes > 0
                """ + (" AND book_id = ?" if book_id is not None else ""),
                (book_id,) if book_id is not None else (),
            ).fetchall()
        finally:
            connection.close()
    references = set()
    for row in rows:
        path = tts_cache_path(row["cache_key"], row["audio_format"])
        try:
            if not path.is_file() or path.stat().st_size <= 0:
                continue
        except OSError:
            continue
        references.add((
            row["book_id"], int(row["chapter_index"]), row["chapter_hash"],
            row["profile_key"], int(row["sentence_index"]),
        ))
    pinned = set()
    if manifest_paths is None:
        manifest_paths = (
            tts_pack_manifests_for_book(book_id) if book_id is not None
            else TTS_PACK_CACHE_DIR.glob("*.json")
        )
    for manifest_path in manifest_paths:
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(manifest, dict) or manifest.get("kind", "chapter") != "chapter":
                continue
            identity = (
                manifest["book_id"], int(manifest["chapter_index"]),
                manifest["chapter_hash"], manifest["profile_key"],
            )
            required = {identity + (int(segment["index"]),) for segment in manifest["segments"]}
            pack_key = manifest["pack_key"]
        except (OSError, KeyError, TypeError, ValueError, OverflowError):
            continue
        if required and required.issubset(references):
            pinned.add(pack_key)
    return pinned


def delete_unpinned_tts_pack_files(
    book_id,
    chapter_indexes=None,
    profile_key=None,
    preserve_pinned=True,
):
    selected = None if chapter_indexes is None else {int(index) for index in chapter_indexes}
    entries = 0
    size_bytes = 0
    if not TTS_PACK_CACHE_DIR.is_dir():
        return {"entries": 0, "size_bytes": 0}
    manifest_paths = tts_pack_manifests_for_book(book_id)
    pinned_keys = pinned_tts_pack_keys(book_id, manifest_paths) if preserve_pinned else set()
    for manifest_path in manifest_paths:
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(manifest, dict):
            continue
        pack_key = manifest_path.stem
        if not re.fullmatch(r"[0-9a-f]{64}", pack_key) or manifest.get("pack_key") != pack_key:
            continue
        if manifest.get("book_id") != book_id:
            continue
        if selected is not None:
            try:
                if int(manifest.get("chapter_index", -1)) not in selected:
                    continue
            except (TypeError, ValueError):
                continue
        if profile_key and manifest.get("profile_key") != profile_key:
            continue
        if pack_key in pinned_keys:
            continue
        audio_path, stored_manifest_path = tts_pack_cache_paths(pack_key)
        try:
            size_bytes += audio_path.stat().st_size
        except OSError:
            pass
        for candidate in (audio_path, stored_manifest_path):
            try:
                candidate.unlink()
            except OSError:
                pass
        entries += 1
    return {"entries": entries, "size_bytes": size_bytes}


def find_cached_tts(cache_path):
    if not cache_path.exists():
        return None
    try:
        stat = cache_path.stat()
        if not cache_path.is_file() or stat.st_size <= 0:
            cache_path.unlink(missing_ok=True)
            invalidate_tts_cache_stats()
            return None
        if time.time() - stat.st_mtime > tts_cache_ttl_seconds() and not is_tts_cache_pinned(cache_path.stem):
            cache_path.unlink()
            invalidate_tts_cache_stats()
            return None
        os.chmod(cache_path, 0o600)
        os.utime(cache_path, None)
        return cache_path
    except OSError:
        return None


def tts_cache_file_stamp(path):
    try:
        stat = path.stat()
        return (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
    except FileNotFoundError:
        return None


def tts_pack_reference_identities():
    # A pending offline download must be protected before its audio is written.
    with TTS_OFFLINE_LOCK:
        connection = open_tts_offline_db()
        try:
            return {
                (row["book_id"], int(row["chapter_index"]), row["chapter_hash"],
                 row["profile_key"], int(row["sentence_index"]))
                for row in connection.execute(
                    "SELECT book_id, chapter_index, chapter_hash, profile_key, sentence_index "
                    "FROM offline_tts_refs WHERE size_bytes > 0 OR created_at >= ?",
                    (time.time() - TTS_OFFLINE_JOB_RETENTION_SECONDS,),
                )
            }
        finally:
            connection.close()


def tts_pack_has_reference(manifest, references):
    try:
        identity = (manifest["book_id"], int(manifest["chapter_index"]),
                    manifest["chapter_hash"], manifest["profile_key"])
        return any(identity + (int(segment["index"]),) in references
                   for segment in manifest["segments"])
    except (KeyError, TypeError, ValueError):
        return False


def remove_tts_cache_candidate(paths, stamps, cache_key, pack=False, manifest=None):
    key_lock = tts_pack_key_lock(cache_key) if pack else tts_cache_key_lock(cache_key)
    # Never wait behind generation or remove a pack currently being built.
    if not key_lock.acquire(blocking=False):
        return False
    try:
        cache_lock = TTS_PACK_CACHE_LOCK if pack else TTS_CACHE_LOCK
        with cache_lock, TTS_OFFLINE_LOCK:
            if any(tts_cache_file_stamp(path) != stamp for path, stamp in zip(paths, stamps)):
                return False
            # Allow time for the manifest -> audio request and the next prefetch.
            if any(stamp and time.time() - stamp[0] / 1e9 < TTS_PACK_PRUNE_INTERVAL_SECONDS
                   for stamp in stamps):
                return False
            if pack:
                if manifest:
                    connection = open_tts_offline_db()
                    try:
                        row = connection.execute(
                            "SELECT 1 FROM offline_tts_refs WHERE book_id = ? AND chapter_index = ? "
                            "AND chapter_hash = ? AND profile_key = ? "
                            "AND (size_bytes > 0 OR created_at >= ?) LIMIT 1",
                            (manifest.get("book_id"), manifest.get("chapter_index"),
                             manifest.get("chapter_hash"), manifest.get("profile_key"),
                             time.time() - TTS_OFFLINE_JOB_RETENTION_SECONDS),
                        ).fetchone()
                        if row is not None:
                            return False
                    finally:
                        connection.close()
            elif is_tts_cache_pinned(cache_key):
                return False
            for path in paths:
                path.unlink(missing_ok=True)
        invalidate_tts_cache_stats()
        with TTS_CACHE_STATS_LOCK:
            TTS_CACHE_STATS_STATE["pruned"] = True
        return True
    except OSError:
        return False
    finally:
        key_lock.release()


def prune_tts_cache():
    ensure_private_directory(TTS_CACHE_DIR)
    files = []
    total = 0
    now = time.time()
    ttl = tts_cache_ttl_seconds()
    pinned_keys = pinned_tts_cache_keys()
    for path in TTS_CACHE_DIR.glob("*.m4a"):
        if not re.fullmatch(r"[0-9a-f]{64}", path.stem) or path.stem in pinned_keys:
            continue
        try:
            stamp = tts_cache_file_stamp(path)
        except OSError:
            continue
        if stamp is None:
            continue
        if now - stamp[0] / 1e9 > ttl:
            if remove_tts_cache_candidate([path], [stamp], path.stem):
                continue
        files.append((stamp[0], stamp[2], path, stamp))
        total += stamp[2]
    limit = max(5 * 1024 * 1024, tts_cache_limit_bytes() // 2)
    if total <= limit:
        return
    for _, size, path, stamp in sorted(files):
        if remove_tts_cache_candidate([path], [stamp], path.stem):
            total -= size
        if total <= limit:
            break


def prune_tts_pack_cache():
    ensure_private_directory(TTS_PACK_CACHE_DIR)
    now = time.time()
    ttl = tts_cache_ttl_seconds()
    references = tts_pack_reference_identities()
    candidates = []
    total = 0
    for manifest_path in TTS_PACK_CACHE_DIR.glob("*.json"):
        pack_key = manifest_path.stem
        if not re.fullmatch(r"[0-9a-f]{64}", pack_key):
            continue
        audio_path, _ = tts_pack_cache_paths(pack_key)
        paths = [audio_path, manifest_path]
        try:
            stamps = [tts_cache_file_stamp(path) for path in paths]
            manifest = load_tts_pack_manifest(pack_key)
        except (OSError, ValueError, TypeError, KeyError):
            continue
        if manifest and tts_pack_has_reference(manifest, references):
            continue
        if not manifest:
            try:
                raw = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw = None
            remove_tts_cache_candidate(
                paths, stamps, pack_key, pack=True,
                manifest=raw if isinstance(raw, dict) else None,
            )
            continue
        indexed = manifest.get("audio_source") == "tts_cache"
        stamp = stamps[1] if indexed else stamps[0]
        if stamp is None:
            continue
        if now - stamp[0] / 1e9 > ttl:
            if remove_tts_cache_candidate(paths, stamps, pack_key, pack=True, manifest=manifest):
                continue
        if not indexed:
            candidates.append((stamp[0], stamp[2], paths, stamps, pack_key, manifest))
            total += stamp[2]
    limit = max(5 * 1024 * 1024, tts_cache_limit_bytes() // 2)
    for _, size, paths, stamps, pack_key, manifest in sorted(candidates):
        if total <= limit:
            break
        if remove_tts_cache_candidate(paths, stamps, pack_key, pack=True, manifest=manifest):
            total -= size
    for audio_path in TTS_PACK_CACHE_DIR.glob("*.m4a"):
        if not re.fullmatch(r"[0-9a-f]{64}", audio_path.stem):
            continue
        _, manifest_path = tts_pack_cache_paths(audio_path.stem)
        try:
            stamps = [tts_cache_file_stamp(audio_path), tts_cache_file_stamp(manifest_path)]
        except OSError:
            continue
        if stamps[1] is None:
            remove_tts_cache_candidate([audio_path, manifest_path], stamps, audio_path.stem, pack=True)


def maybe_prune_tts_pack_cache(force=False):
    # Both caches share one throttled worker. No full-directory scan runs in
    # the playback request, and scanning does not hold either cache lock.
    now = time.monotonic()
    with TTS_CACHE_PRUNE_LOCK:
        if TTS_PACK_PRUNE_STATE["running"]:
            return False
        if not force and now - TTS_PACK_PRUNE_STATE["time"] < TTS_PACK_PRUNE_INTERVAL_SECONDS:
            return False
        TTS_PACK_PRUNE_STATE["running"] = True

    def clean():
        started = time.perf_counter()
        try:
            for prune in (prune_tts_cache, prune_tts_pack_cache):
                try:
                    prune()
                except Exception:
                    app.logger.exception("tts cache background cleanup failed phase=%s", prune.__name__)
        finally:
            with TTS_CACHE_PRUNE_LOCK:
                TTS_PACK_PRUNE_STATE["time"] = time.monotonic()
                TTS_PACK_PRUNE_STATE["running"] = False
            with TTS_CACHE_STATS_LOCK:
                pruned = TTS_CACHE_STATS_STATE["pruned"]
                TTS_CACHE_STATS_STATE["pruned"] = False
            if pruned:
                schedule_tts_cache_stats_refresh(force=True)
            app.logger.info("tts cache background cleanup elapsed=%.3fs", time.perf_counter() - started)

    try:
        threading.Thread(target=clean, name="tts-cache-prune", daemon=True).start()
    except Exception:
        with TTS_CACHE_PRUNE_LOCK:
            TTS_PACK_PRUNE_STATE["running"] = False
        app.logger.exception("tts cache cleanup worker could not start")
        return False
    return True


class MimoTTSError(ValueError):
    def __init__(self, message, code, retryable=False, retry_after=0):
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.retry_after = retry_after


def mimo_tts_error(status, detail="", retry_after=0):
    status = str(status)
    detail = f"{status} {detail}".lower()
    if status not in {"401", "402", "421"} and "high risk" in detail:
        return MimoTTSError("MiMo 暂时拒绝此段音频（高风险请求），请稍后重试", "tts_risk_rejected")
    if status in {"403", "421"} or any(word in detail for word in ("content_filter", "content filter")):
        return MimoTTSError("MiMo 拒绝生成此段音频（风控或内容审核），请检查原文或服务账号", "tts_rejected")
    messages = {
        "400": "MiMo 请求参数无效，请检查听书设置",
        "401": "MiMo API Key 无效，请检查听书设置",
        "402": "MiMo 账户余额不足或服务未开通",
        "404": "MiMo 服务地址或模型不存在，请检查听书设置",
        "405": "MiMo 服务地址不支持此请求，请检查听书设置",
    }
    if status in {"401", "402"}:
        return MimoTTSError(messages[status], "tts_request_failed")
    if status == "429" or any(word in detail for word in (
            "rate limit", "rate_limit", "too many requests", "too_many_requests", "请求过于频繁", "频率过高")):
        return MimoTTSError("MiMo 请求过于频繁或额度受限，请稍后重试", "tts_rate_limited", True, retry_after)
    if status in {"408", "500", "502", "503", "504"}:
        return MimoTTSError("MiMo 服务暂时不可用，请稍后重试", "tts_unavailable", True, retry_after)
    if status in messages:
        return MimoTTSError(messages[status], "tts_request_failed")
    return MimoTTSError("MiMo 暂未成功生成音频，请稍后重试", "tts_generation_failed")


def mimo_diagnostic_token(value):
    value = str(value or "")
    return value if re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", value) else "-"


def mimo_retry_after(value):
    try:
        seconds = float(value)
    except (ValueError, TypeError):
        try:
            seconds = parsedate_to_datetime(value).timestamp() - time.time()
        except (ValueError, TypeError, OverflowError):
            return 0
    return seconds if 0 < seconds < float("inf") else 0


def decode_mimo_audio_payload(payload):
    base_resp = payload.get("base_resp") or {}
    status_code = base_resp.get("status_code")
    if status_code not in (None, 0, "0"):
        raise mimo_tts_error(status_code, base_resp.get("status_msg", ""))
    choices = payload.get("choices") or []
    message = choices[0].get("message", {}) if choices else {}
    audio_payload = message.get("audio") or payload.get("audio") or {}
    audio = audio_payload.get("data") or audio_payload.get("audio") or audio_payload.get("audio_base64")
    if not audio:
        error_payload = payload.get("error") or {}
        detail = next((
            value for value in (
                error_payload.get("message") if isinstance(error_payload, dict) else error_payload,
                base_resp.get("status_msg"),
                message.get("content"),
                "content_filter" if choices and choices[0].get("finish_reason") == "content_filter" else "",
            )
            if value
        ), "")
        detail = " ".join(str(detail).split())[:200]
        status = error_payload.get("code") if isinstance(error_payload, dict) else None
        if detail or status:
            raise mimo_tts_error(status, detail)
        raise MimoTTSError("MiMo TTS 暂未返回音频，请稍后重试", "tts_unavailable", True)
    audio = str(audio).strip()
    if re.fullmatch(r"[0-9a-fA-F]+", audio) and len(audio) % 2 == 0:
        if len(audio) // 2 > MAX_TTS_AUDIO_BYTES:
            raise ValueError("MiMo TTS 返回的音频过大")
        return bytes.fromhex(audio)
    if len(audio) > (MAX_TTS_AUDIO_BYTES * 4 // 3) + 16:
        raise ValueError("MiMo TTS 返回的音频过大")
    try:
        data = base64.b64decode(audio, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("MiMo TTS 音频格式无法识别") from exc
    if len(data) > MAX_TTS_AUDIO_BYTES:
        raise ValueError("MiMo TTS 返回的音频过大")
    return data



def transcode_wav_to_aac(data):
    if not data:
        raise ValueError("MiMo TTS 返回的音频为空")
    try:
        with tempfile.TemporaryDirectory(prefix="trans-tts-") as temporary_dir:
            output_path = Path(temporary_dir) / "audio.m4a"
            result = subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-f",
                    "wav",
                    "-i",
                    "pipe:0",
                    "-vn",
                    "-ac",
                    "1",
                    "-ar",
                    "24000",
                    "-c:a",
                    "aac",
                    "-profile:a",
                    "aac_low",
                    "-b:a",
                    "80k",
                    "-movflags",
                    "+faststart",
                    "-f",
                    "ipod",
                    str(output_path),
                ],
                input=data,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=45,
                check=False,
            )
            if result.returncode != 0 or not output_path.is_file():
                detail = result.stderr.decode("utf-8", "replace").strip()[:300]
                raise ValueError("AAC 音频转码失败" + (f": {detail}" if detail else ""))
            if output_path.stat().st_size > MAX_TTS_AUDIO_BYTES:
                raise ValueError("AAC 音频过大")
            encoded = output_path.read_bytes()
    except FileNotFoundError as exc:
        raise ValueError("服务器未安装 ffmpeg，无法生成 AAC 音频") from exc
    except subprocess.TimeoutExpired as exc:
        raise ValueError("AAC 音频转码超时") from exc
    except OSError as exc:
        raise ValueError("AAC 音频临时文件处理失败") from exc
    if not encoded:
        raise ValueError("AAC 音频转码结果为空")
    return encoded

def iso_bmff_boxes(data, start=0, end=None):
    limit = len(data) if end is None else min(int(end), len(data))
    position = max(0, int(start))
    while position + 8 <= limit:
        size = struct.unpack_from(">I", data, position)[0]
        box_type = data[position + 4:position + 8]
        header_size = 8
        if size == 1:
            if position + 16 > limit:
                raise ValueError("M4A 扩展容器头无效")
            size = struct.unpack_from(">Q", data, position + 8)[0]
            header_size = 16
        elif size == 0:
            size = limit - position
        if size < header_size or position + size > limit:
            raise ValueError("M4A 容器长度无效")
        yield box_type, position + header_size, position + size
        position += size


def iso_bmff_child(data, start, end, expected_type):
    return next(
        ((payload_start, box_end) for box_type, payload_start, box_end in iso_bmff_boxes(data, start, end)
         if box_type == expected_type),
        None,
    )


def m4a_container_duration(path):
    data = path.read_bytes()
    moov = iso_bmff_child(data, 0, len(data), b"moov")
    if not moov:
        raise ValueError("M4A 缺少 moov 容器")
    movie_header = iso_bmff_child(data, *moov, b"mvhd")
    if not movie_header:
        raise ValueError("M4A 缺少 mvhd 时间轴")
    has_audio = False
    for box_type, track_start, track_end in iso_bmff_boxes(data, *moov):
        if box_type != b"trak":
            continue
        media = iso_bmff_child(data, track_start, track_end, b"mdia")
        if not media:
            continue
        handler = iso_bmff_child(data, *media, b"hdlr")
        if handler and handler[0] + 12 <= handler[1] and data[handler[0] + 8:handler[0] + 12] == b"soun":
            has_audio = True
            break
    if not has_audio:
        raise ValueError("M4A 缺少音频轨道")
    payload_start, payload_end = movie_header
    if payload_start >= payload_end:
        raise ValueError("M4A 时间轴为空")
    version = data[payload_start]
    if version == 0 and payload_start + 20 <= payload_end:
        timescale = struct.unpack_from(">I", data, payload_start + 12)[0]
        duration_ticks = struct.unpack_from(">I", data, payload_start + 16)[0]
    elif version == 1 and payload_start + 32 <= payload_end:
        timescale = struct.unpack_from(">I", data, payload_start + 20)[0]
        duration_ticks = struct.unpack_from(">Q", data, payload_start + 24)[0]
    else:
        raise ValueError("M4A 时间轴版本无效")
    if not timescale or not duration_ticks:
        raise ValueError("M4A 时间轴无效")
    duration = duration_ticks / timescale
    if not duration > 0:
        raise ValueError("M4A 音频时长无效")
    return duration


def tts_audio_duration(path):
    try:
        return m4a_container_duration(path)
    except (OSError, ValueError, struct.error):
        pass
    try:
        result = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise ValueError("服务器未安装 ffprobe，无法生成播放包时间轴") from exc
    if result.returncode != 0:
        raise ValueError("无法读取 AAC 音频时长")
    try:
        duration = float(result.stdout.strip())
    except (TypeError, ValueError) as exc:
        raise ValueError("AAC 音频时长无效") from exc
    if not duration > 0:
        raise ValueError("AAC 音频时长无效")
    return duration

def estimate_tts_duration(text):
    compact = re.sub(r"\s+", "", str(text or ""))
    if not compact:
        return 0.0
    latin_tokens = re.findall(r"[A-Za-z0-9]+", compact)
    latin_words = len(latin_tokens)
    cjk_chars = len(re.findall(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", compact))
    punctuation = len(re.findall(r"[，。！？；：,.!?;:]", compact))
    other = max(0, len(compact) - cjk_chars - sum(len(word) for word in latin_tokens))
    return max(0.8, cjk_chars / 4.6 + latin_words / 2.5 + other / 5.0 + punctuation * 0.12)


def tts_pack_sentence_groups(chapter):
    groups = []
    current = []
    estimated = 0.0

    for sentence in chapter["sentences"]:
        current.append(sentence)
        estimated += estimate_tts_duration(sentence["text"])
        if estimated >= TTS_PACK_MIN_SECONDS:
            groups.append(current)
            current = []
            estimated = 0.0

    if current:
        if groups:
            groups[-1].extend(current)
        else:
            groups.append(current)
    return groups


def tts_pack_specs(chapter, settings):
    profile_key = tts_offline_profile_key(settings)
    groups = []
    for current in tts_pack_sentence_groups(chapter):
        estimated = sum(estimate_tts_duration(item["text"]) for item in current)
        payload = {
            "schema": TTS_PACK_SCHEMA_VERSION,
            "kind": "chapter",
            "book_id": chapter["book_id"],
            "chapter_index": int(chapter["index"]),
            "profile_key": profile_key,
            "chapter_hash": chapter["hash"],
            "sentences": [[item["index"], item["cache_key"]] for item in current],
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        groups.append({
            "kind": "chapter",
            "pack_key": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
            "start_sentence_index": current[0]["index"],
            "end_sentence_index": current[-1]["index"],
            "sentence_count": len(current),
            "estimated_duration": round(estimated, 3),
            "sentences": list(current),
        })
    return groups


def tts_pack_cache_paths(pack_key):
    return TTS_PACK_CACHE_DIR / f"{pack_key}.m4a", TTS_PACK_CACHE_DIR / f"{pack_key}.json"


def indexed_tts_pack_key_matches(manifest):
    if manifest.get("audio_source") != "tts_cache":
        return True
    try:
        segment = manifest["segments"][0]
        payload = {
            "schema": TTS_PACK_SCHEMA_VERSION,
            "kind": manifest.get("kind", "chapter"),
            "book_id": manifest["book_id"],
            "chapter_index": int(manifest["chapter_index"]),
            "profile_key": manifest["profile_key"],
            "chapter_hash": manifest["chapter_hash"],
            "sentences": [[
                int(segment["index"]),
                manifest["audio_cache_key"],
            ]],
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest() == manifest["pack_key"]
    except (IndexError, KeyError, TypeError, ValueError, OverflowError):
        return False


def tts_pack_audio_path(manifest):
    if manifest.get("audio_source") == "tts_cache":
        cache_key = str(manifest.get("audio_cache_key") or "")
        if not re.fullmatch(r"[0-9a-f]{64}", cache_key):
            raise ValueError("单句播放包索引无效")
        return tts_cache_path(cache_key, "m4a")
    return tts_pack_cache_paths(manifest["pack_key"])[0]


def touch_tts_pack_cache(pack_key, manifest=None):
    current = manifest or load_tts_pack_manifest(pack_key)
    paths = [tts_pack_cache_paths(pack_key)[1]]
    if current:
        try:
            paths.append(tts_pack_audio_path(current))
        except (KeyError, TypeError, ValueError):
            pass
    else:
        paths.append(tts_pack_cache_paths(pack_key)[0])
    for path in paths:
        try:
            os.utime(path, None)
        except OSError:
            pass


def tts_pack_key_lock(pack_key):
    return TTS_PACK_KEY_LOCKS[int(pack_key[:8], 16) % len(TTS_PACK_KEY_LOCKS)]


def load_tts_pack_manifest(pack_key):
    _, manifest_path = tts_pack_cache_paths(pack_key)
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            return None
        audio_path = tts_pack_audio_path(manifest)
        audio_size = audio_path.stat().st_size
        schema_version = int(manifest.get("schema_version", 0))
        sentence_count = int(manifest.get("sentence_count", 0))
    except (KeyError, OSError, ValueError, TypeError, OverflowError):
        return None
    audio_source = manifest.get("audio_source", "pack_cache")
    size_limit = MAX_TTS_AUDIO_BYTES if audio_source == "tts_cache" else MAX_TTS_PACK_BYTES
    if (
        manifest.get("pack_key") != pack_key
        or schema_version != TTS_PACK_SCHEMA_VERSION
        or not isinstance(manifest.get("segments"), list)
        or not manifest["segments"]
        or audio_source not in {"pack_cache", "tts_cache"}
        or not indexed_tts_pack_key_matches(manifest)
        or audio_size <= 0
        or audio_size > size_limit
        or (
            audio_source == "tts_cache"
            and (
                sentence_count != 1
                or len(manifest["segments"]) != 1
            )
        )
    ):
        return None
    previous_end = 0.0
    first_segment = True
    try:
        for segment in manifest["segments"]:
            start = float(segment["start"])
            end = float(segment["end"])
            int(segment["index"])
            if (not -float("inf") < start < end < float("inf")
                    or (first_segment and abs(start) > 0.05) or start < previous_end - 0.01):
                return None
            first_segment = False
            previous_end = end
        if sentence_count != len(manifest["segments"]):
            return None
        duration = float(manifest.get("duration", 0))
        if not TTS_PACK_MIN_SECONDS - 0.05 <= duration < float("inf") or abs(previous_end - duration) > 0.1:
            return None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return manifest


def tts_pack_manifest_matches(manifest, book_id, chapter, spec, profile_key):
    if not manifest:
        return False
    try:
        if (
            manifest.get("kind", "chapter") != spec.get("kind", "chapter")
            or manifest.get("book_id") != book_id
            or int(manifest.get("chapter_index", -1)) != int(chapter["index"])
            or manifest.get("chapter_hash") != chapter["hash"]
            or manifest.get("profile_key") != profile_key
            or int(manifest.get("start_sentence_index", -1)) != int(spec["start_sentence_index"])
            or int(manifest.get("end_sentence_index", -1)) != int(spec["end_sentence_index"])
            or int(manifest.get("sentence_count", 0)) != int(spec["sentence_count"])
        ):
            return False
        expected = [(int(item["index"]), item["text"]) for item in spec["sentences"]]
        actual = [
            (int(item.get("index", -1)), item.get("text", ""))
            for item in manifest.get("segments", [])
        ]
    except (KeyError, TypeError, ValueError):
        return False
    return actual == expected


def reader_tts_pack_manifest(
    book_id,
    chapter,
    spec,
    profile_key,
    duration,
    size_bytes,
    segments,
    **extra,
):
    return {
        "schema_version": TTS_PACK_SCHEMA_VERSION,
        "kind": "chapter",
        "pack_key": spec["pack_key"],
        "book_id": book_id,
        "chapter_index": int(chapter["index"]),
        "chapter_hash": chapter["hash"],
        "profile_key": profile_key,
        "start_sentence_index": spec["start_sentence_index"],
        "end_sentence_index": spec["end_sentence_index"],
        "sentence_count": spec["sentence_count"],
        "duration": round(duration, 3),
        "size_bytes": int(size_bytes),
        "segments": segments,
        "sentence_cache_keys": [sentence["cache_key"] for sentence in spec["sentences"]],
        "created_at": time.time(),
        **({key: chapter[key] for key in ("content_revision", "chunk_chars") if key in chapter}),
        **extra,
    }


def index_single_sentence_tts_pack(book_id, chapter, spec, profile_key):
    if int(spec.get("sentence_count", 0)) != 1 or len(spec.get("sentences", [])) != 1:
        return None
    sentence = spec["sentences"][0]
    cache_key = str(sentence.get("cache_key") or "")
    if not re.fullmatch(r"[0-9a-f]{64}", cache_key):
        return None
    with TTS_CACHE_LOCK:
        source_path = find_cached_tts(tts_cache_path(cache_key, "m4a"))
    if source_path is None:
        return None
    try:
        source_size = source_path.stat().st_size
        if source_size > MAX_TTS_AUDIO_BYTES:
            return None
        duration = tts_audio_duration(source_path)
    except (OSError, ValueError):
        return None
    if duration < TTS_PACK_MIN_SECONDS:
        return None
    manifest = reader_tts_pack_manifest(
        book_id,
        chapter,
        spec,
        profile_key,
        duration,
        source_size,
        [{
            "index": int(sentence["index"]),
            "start": 0.0,
            "end": round(duration, 3),
            "text": sentence["text"],
        }],
        audio_source="tts_cache",
        audio_cache_key=cache_key,
        cache_size_bytes=0,
    )
    audio_path, manifest_path = tts_pack_cache_paths(spec["pack_key"])
    with TTS_PACK_CACHE_LOCK:
        write_json_atomic(manifest_path, manifest)
        try:
            audio_path.unlink()
        except OSError:
            pass
    invalidate_tts_cache_stats()
    invalidate_tts_offline_status_snapshot(book_id, profile_key)
    refresh_finished_book_audio(book_id)
    return manifest


def public_tts_pack_manifest(manifest, audio_url, next_specs=None):
    following = list(next_specs or [])
    return {
        "schema_version": TTS_PACK_SCHEMA_VERSION,
        "kind": manifest.get("kind", "chapter"),
        "pack_key": manifest["pack_key"],
        "book_id": manifest["book_id"],
        "chapter_index": int(manifest["chapter_index"]),
        "chapter_hash": manifest["chapter_hash"],
        "profile_key": manifest["profile_key"],
        "start_sentence_index": int(manifest["start_sentence_index"]),
        "end_sentence_index": int(manifest["end_sentence_index"]),
        "sentence_count": int(manifest["sentence_count"]),
        "duration": float(manifest["duration"]),
        "size_bytes": int(manifest["size_bytes"]),
        "format": "m4a",
        "segments": manifest["segments"],
        "url": audio_url,
        "next_start_sentence_indexes": [
            int(spec["start_sentence_index"])
            for spec in following[:TTS_PACK_PREFETCH_HINT_LIMIT]
        ],
        "remaining_pack_count": len(following),
    }


@contextmanager
def tts_pack_build_slot(priority=20):
    # Prioritize playback over speculative/offline work; FIFO within a priority.
    # Running model calls are never interrupted or submitted a second time.
    with TTS_PACK_BUILD_CONDITION:
        TTS_PACK_BUILD_STATE["sequence"] += 1
        ticket = (priority, TTS_PACK_BUILD_STATE["sequence"])
        waiting = TTS_PACK_BUILD_STATE["waiting"]
        waiting.append(ticket)
        try:
            while TTS_PACK_BUILD_STATE["active"] >= TTS_PACK_BUILD_LIMIT or ticket != min(waiting):
                TTS_PACK_BUILD_CONDITION.wait()
            waiting.remove(ticket)
            TTS_PACK_BUILD_STATE["active"] += 1
            TTS_PACK_BUILD_CONDITION.notify_all()
        except BaseException:
            waiting.remove(ticket)
            TTS_PACK_BUILD_CONDITION.notify_all()
            raise
    try:
        yield
    finally:
        with TTS_PACK_BUILD_CONDITION:
            TTS_PACK_BUILD_STATE["active"] -= 1
            TTS_PACK_BUILD_CONDITION.notify_all()


def build_reader_tts_pack(book_id, chapter, spec, config, prune_cache=True, timings=None, priority=20):
    timings = timings if timings is not None else {}
    started = time.perf_counter()
    pack_key = spec["pack_key"]
    audio_path, manifest_path = tts_pack_cache_paths(pack_key)
    with tts_pack_key_lock(pack_key):
        timings["key_wait_ms"] = (time.perf_counter() - started) * 1000
        settings = config["reader_tts"]
        profile_key = tts_offline_profile_key(settings)
        cached = load_tts_pack_manifest(pack_key)
        if tts_pack_manifest_matches(cached, book_id, chapter, spec, profile_key):
            timings["source"] = "pack_cache"
            touch_tts_pack_cache(pack_key, cached)
            return cached
        if cached:
            for candidate in (audio_path, manifest_path):
                try:
                    candidate.unlink()
                except OSError:
                    pass
            invalidate_tts_offline_status_snapshot(book_id, profile_key)
        queue_started = time.perf_counter()
        with tts_pack_build_slot(priority):
            timings["queue_ms"] = (time.perf_counter() - queue_started) * 1000
            build_started = time.perf_counter()
            timings["source"] = "built"
            ensure_private_directory(TTS_PACK_CACHE_DIR)
            try:
                if settings.get("cache_enabled", True):
                    indexed = index_single_sentence_tts_pack(
                        book_id, chapter, spec, profile_key,
                    )
                    if indexed:
                        timings["source"] = "sentence_cache"
                        timings["build_ms"] = (time.perf_counter() - build_started) * 1000
                        if prune_cache:
                            maybe_prune_tts_pack_cache()
                        return indexed
                with tempfile.TemporaryDirectory(prefix="trans-tts-pack-") as temporary_dir:
                    temporary_root = Path(temporary_dir)
                    segments = []
                    offset = 0.0
                    list_lines = []
                    for position, sentence in enumerate(spec["sentences"]):
                        input_path = temporary_root / f"sentence-{position}.m4a"
                        result = synthesize_reader_tts(sentence["text"], config)
                        for field in ("cache_ms", "generate_ms", "write_ms"):
                            timings[field] = timings.get(field, 0.0) + result.get(field, 0.0)
                        source_path = result.get("path")
                        if source_path and len(spec["sentences"]) == 1:
                            indexed = index_single_sentence_tts_pack(
                                book_id, chapter, spec, profile_key,
                            )
                            if indexed:
                                timings["build_ms"] = (time.perf_counter() - build_started) * 1000
                                if prune_cache:
                                    maybe_prune_tts_pack_cache()
                                return indexed
                        if source_path:
                            with TTS_CACHE_LOCK:
                                shutil.copyfile(source_path, input_path)
                        else:
                            write_private_bytes_atomic(input_path, result.get("data", b""))
                        duration = tts_audio_duration(input_path)
                        segments.append({
                            "index": int(sentence["index"]),
                            "start": round(offset, 3),
                            "end": round(offset + duration, 3),
                            "text": sentence["text"],
                        })
                        offset += duration
                        list_lines.append(f"file '{input_path.name}'\n")
                    list_path = temporary_root / "concat.txt"
                    list_path.write_text("".join(list_lines), encoding="utf-8")
                    output_path = temporary_root / "pack.m4a"
                    copy_command = [
                        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "concat", "-safe", "1", "-i", list_path.name,
                        "-map", "0:a:0", "-c:a", "copy", "-movflags", "+faststart",
                        "-f", "ipod", output_path.name,
                    ]
                    encode_command = [
                        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "concat", "-safe", "1", "-i", list_path.name,
                        "-af", f"apad=whole_dur={TTS_PACK_PAD_SECONDS}",
                        "-vn", "-ac", "1", "-ar", "24000", "-c:a", "aac",
                        "-profile:a", "aac_low", "-b:a", "80k", "-movflags", "+faststart",
                        "-f", "ipod", output_path.name,
                    ]
                    command = encode_command if offset < TTS_PACK_MIN_SECONDS else copy_command
                    result = subprocess.run(
                        command,
                        cwd=temporary_root,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                        timeout=90,
                        check=False,
                    )
                    if result.returncode != 0 and command is copy_command:
                        result = subprocess.run(
                            encode_command,
                            cwd=temporary_root,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE,
                            timeout=90,
                            check=False,
                        )
                    if result.returncode != 0 or not output_path.is_file() or output_path.stat().st_size <= 0:
                        detail = result.stderr.decode("utf-8", "replace").strip()[:300]
                        raise ValueError("AAC 播放包生成失败" + (f": {detail}" if detail else ""))
                    if output_path.stat().st_size > MAX_TTS_PACK_BYTES:
                        raise ValueError("AAC 播放包过大")
                    output_duration = tts_audio_duration(output_path)
                    if output_duration < TTS_PACK_MIN_SECONDS and command is copy_command:
                        result = subprocess.run(
                            encode_command,
                            cwd=temporary_root,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE,
                            timeout=90,
                            check=False,
                        )
                        if result.returncode != 0 or not output_path.is_file() or output_path.stat().st_size <= 0:
                            detail = result.stderr.decode("utf-8", "replace").strip()[:300]
                            raise ValueError("AAC 播放包补齐失败" + (f": {detail}" if detail else ""))
                        if output_path.stat().st_size > MAX_TTS_PACK_BYTES:
                            raise ValueError("AAC 播放包过大")
                        output_duration = tts_audio_duration(output_path)
                    if output_duration < TTS_PACK_MIN_SECONDS - 0.05:
                        raise ValueError("AAC 播放包实际时长不足")
                    if offset < TTS_PACK_MIN_SECONDS and segments:
                        segments[0]["start"] = 0.0
                        segments[-1]["end"] = round(output_duration, 3)
                    elif offset > 0 and segments:
                        scale = output_duration / offset
                        for segment in segments:
                            segment["start"] = round(segment["start"] * scale, 3)
                            segment["end"] = round(segment["end"] * scale, 3)
                        segments[0]["start"] = 0.0
                        segments[-1]["end"] = round(output_duration, 3)
                    output_size = output_path.stat().st_size
                    manifest = reader_tts_pack_manifest(
                        book_id,
                        chapter,
                        spec,
                        profile_key,
                        output_duration,
                        output_size,
                        segments,
                        audio_source="pack_cache",
                        cache_size_bytes=output_size,
                    )
                    with TTS_PACK_CACHE_LOCK:
                        write_private_bytes_atomic(audio_path, output_path.read_bytes())
                        write_json_atomic(manifest_path, manifest)
                        if prune_cache:
                            maybe_prune_tts_pack_cache()
                    invalidate_tts_cache_stats()
                    invalidate_tts_offline_status_snapshot(book_id, profile_key)
                    refresh_finished_book_audio(book_id)
                    timings["build_ms"] = (time.perf_counter() - build_started) * 1000
                    return manifest
            except FileNotFoundError as exc:
                raise ValueError("服务器未安装 ffmpeg 或 ffprobe，无法生成播放包") from exc
            except subprocess.TimeoutExpired as exc:
                raise ValueError("AAC 播放包生成超时") from exc


def request_mimo_tts(text, settings):
    # Retry unknown generation failures and high-risk rejections within this
    # request only; the player must not start an endless retry loop for them.
    retry_delays = (3, 5, 10)
    for attempt in range(len(retry_delays) + 1):
        try:
            return request_mimo_tts_once(text, settings)
        except (requests.Timeout, requests.ConnectionError) as exc:
            error = MimoTTSError("MiMo 网络连接失败，请稍后重试", "tts_unavailable", True)
            error.__cause__ = exc
        except MimoTTSError as exc:
            error = exc
        bounded_retry = error.code in {"tts_risk_rejected", "tts_generation_failed"}
        if not (error.retryable or bounded_retry) or attempt == len(retry_delays):
            if bounded_retry and attempt == len(retry_delays):
                reason = "MiMo 高风险拒绝" if error.code == "tts_risk_rejected" else "MiMo 音频生成失败"
                raise MimoTTSError(f"{reason}，自动重试后仍未生成音频，请稍后重试或检查原文", error.code) from error
            raise error
        delay = max(retry_delays[attempt], error.retry_after)
        if delay > 60:
            raise error
        app.logger.warning("tts retry code=%s attempt=%s delay=%.1fs", error.code, attempt + 1, delay)
        time.sleep(delay)


def request_mimo_tts_once(text, settings):
    audio_format = "wav"
    model = settings.get("model", "mimo-v2.5-tts")
    style_prompt = clean_single_line_value(settings.get("style_prompt", ""))
    messages = []
    if style_prompt:
        messages.append({"role": "user", "content": style_prompt})
    messages.append({"role": "assistant", "content": text})
    audio = {
        "format": audio_format,
        "voice": settings.get("voice_id") or "冰糖",
    }
    body = {
        "model": model,
        "messages": messages,
        "audio": audio,
    }
    response = requests.post(
        settings["base_url"],
        headers={
            "api-key": settings["api_key"],
            "Authorization": f"Bearer {settings['api_key']}",
            "Content-Type": "application/json",
        },
        json=body,
        timeout=int(settings.get("timeout", 30)),
        allow_redirects=False,
    )
    payload = None
    try:
        if not 200 <= response.status_code < 300:
            detail = ""
            try:
                payload = response.json()
                if isinstance(payload, dict):
                    upstream_error = payload.get("error")
                    detail = (upstream_error.get("message") if isinstance(upstream_error, dict) else upstream_error) or payload.get("message", "")
            except ValueError:
                pass
            raise mimo_tts_error(response.status_code, detail, mimo_retry_after(response.headers.get("Retry-After")))
        content_type = response.headers.get("Content-Type", "")
        if content_type.startswith("audio/"):
            if not response.content:
                raise MimoTTSError("MiMo TTS 暂未返回音频，请稍后重试", "tts_unavailable", True)
            if len(response.content) > MAX_TTS_AUDIO_BYTES:
                raise ValueError("MiMo TTS 返回的音频过大")
            return response.content
        try:
            payload = response.json()
        except ValueError as exc:
            raise MimoTTSError("MiMo 返回了无效响应，请稍后重试", "tts_unavailable", True) from exc
        if not isinstance(payload, dict):
            raise MimoTTSError("MiMo 返回了无效响应，请稍后重试", "tts_unavailable", True)
        return decode_mimo_audio_payload(payload)
    except MimoTTSError as exc:
        # Keep protocol diagnostics, never the book text, raw response or credentials.
        data = payload if isinstance(payload, dict) else {}
        upstream_error = data.get("error")
        base_resp = data.get("base_resp")
        provider_code = upstream_error.get("code") if isinstance(upstream_error, dict) else None
        if provider_code is None and isinstance(base_resp, dict):
            provider_code = base_resp.get("status_code")
        choices = data.get("choices")
        finish = choices[0].get("finish_reason") if isinstance(choices, list) and choices and isinstance(choices[0], dict) else None
        request_id = response.headers.get("x-request-id") or response.headers.get("request-id") or data.get("id")
        app.logger.warning(
            "tts upstream failure http_status=%s code=%s provider_code=%s finish=%s request_id=%s",
            response.status_code, exc.code, mimo_diagnostic_token(provider_code),
            mimo_diagnostic_token(finish), mimo_diagnostic_token(request_id),
        )
        raise
    finally:
        response.close()


def prepare_reader_tts_request(text, config):
    settings = config["reader_tts"]
    if not settings.get("enabled"):
        raise ValueError("听书服务未启用")
    if not settings.get("api_key"):
        raise ValueError("请先配置 MiMo API Key")
    if not settings.get("voice_id"):
        raise ValueError("请先配置音色")
    text = clean_tts_text(text, int(settings.get("chunk_chars", 260)))
    if not text:
        raise ValueError("没有可朗读文本")
    audio_format = settings.get("format", "m4a")
    if audio_format not in TTS_AUDIO_FORMATS:
        audio_format = "m4a"
    cache_key = tts_cache_key(text, settings)
    cache_path = tts_cache_path(cache_key, audio_format)
    return settings, text, audio_format, cache_key, cache_path


def synthesize_reader_tts(text, config):
    total_started = time.perf_counter()
    settings, text, audio_format, cache_key, cache_path = prepare_reader_tts_request(text, config)
    with tts_cache_key_lock(cache_key):
        cache_started = time.perf_counter()
        if settings.get("cache_enabled", True):
            with TTS_CACHE_LOCK:
                cached_path = find_cached_tts(cache_path)
                if cached_path is not None:
                    cache_ms = (time.perf_counter() - cache_started) * 1000
                    return {
                        "path": cached_path,
                        "format": audio_format,
                        "cached": True,
                        "cache_key": cache_key,
                        "cache_ms": round(cache_ms, 2),
                        "generate_ms": 0.0,
                        "write_ms": 0.0,
                        "total_ms": round((time.perf_counter() - total_started) * 1000, 2),
                    }
        cache_ms = (time.perf_counter() - cache_started) * 1000
        generate_started = time.perf_counter()
        raw_audio = request_mimo_tts(text, settings)
        request_ms = (time.perf_counter() - generate_started) * 1000
        transcode_started = time.perf_counter()
        data = transcode_wav_to_aac(raw_audio)
        app.logger.info(
            "tts generated key=%s key_wait_ms=%.1f cache_ms=%.1f request_ms=%.1f transcode_ms=%.1f",
            cache_key[:12], (cache_started - total_started) * 1000, cache_ms,
            request_ms, (time.perf_counter() - transcode_started) * 1000,
        )
        generate_ms = (time.perf_counter() - generate_started) * 1000
        write_ms = 0.0
        if settings.get("cache_enabled", True) and data:
            with TTS_CACHE_LOCK:
                ensure_private_directory(TTS_CACHE_DIR)
                write_started = time.perf_counter()
                try:
                    write_private_bytes_atomic(cache_path, data)
                    os.utime(cache_path, None)
                    maybe_prune_tts_pack_cache()
                    invalidate_tts_cache_stats()
                    write_ms = (time.perf_counter() - write_started) * 1000
                    if cache_path.exists():
                        return {
                            "path": cache_path,
                            "format": audio_format,
                            "cached": False,
                            "cache_key": cache_key,
                            "cache_ms": round(cache_ms, 2),
                            "generate_ms": round(generate_ms, 2),
                            "write_ms": round(write_ms, 2),
                            "total_ms": round((time.perf_counter() - total_started) * 1000, 2),
                        }
                except OSError:
                    write_ms = (time.perf_counter() - write_started) * 1000
        return {
            "data": data,
            "format": audio_format,
            "cached": False,
            "cache_key": cache_key,
            "cache_ms": round(cache_ms, 2),
            "generate_ms": round(generate_ms, 2),
            "write_ms": round(write_ms, 2),
            "total_ms": round((time.perf_counter() - total_started) * 1000, 2),
        }


def read_meminfo():
    info = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            key, value = line.split(":", 1)
            info[key] = int(value.strip().split()[0]) * 1024
    except (OSError, ValueError):
        return {}
    return info


def read_process_stat():
    stat = {}
    try:
        status = Path("/proc/self/status").read_text(encoding="utf-8")
        for line in status.splitlines():
            if line.startswith(("VmRSS:", "VmSize:", "Threads:")):
                key, value = line.split(":", 1)
                stat[key] = value.strip()
    except (OSError, ValueError):
        pass
    return stat


def parse_kb_value(value):
    try:
        return int(value.split()[0]) * 1024
    except (AttributeError, ValueError, IndexError):
        return 0


def cpu_usage_percent():
    # Read counters inside the same lock as their timestamps. Sharing a short
    # sample window avoids races and tiny intervals when several clients poll.
    with CPU_SAMPLE_LOCK:
        now = time.monotonic()
        pid = os.getpid()
        same_process = CPU_SAMPLE["pid"] == pid
        elapsed = now - CPU_SAMPLE["time"] if same_process and CPU_SAMPLE["time"] is not None else 0
        if same_process and 0 <= elapsed < 1:
            return CPU_SAMPLE["usage"]
        process_seconds = time.process_time()
        system = None
        try:
            with Path("/proc/stat").open(encoding="utf-8") as stream:
                values = [int(value) for value in stream.readline().split()[1:]]
            if len(values) >= 4:
                # guest/guest_nice are already included in user/nice.
                system = (sum(values[:8]), values[3] + (values[4] if len(values) > 4 else 0))
        except (OSError, ValueError):
            pass
        process_percent = system_percent = 0.0
        if elapsed > 0:
            process_percent = (process_seconds - CPU_SAMPLE["process"]) / elapsed * 100 / (os.cpu_count() or 1)
            previous = CPU_SAMPLE["system"]
            if system is not None and previous is not None:
                total_delta, idle_delta = system[0] - previous[0], system[1] - previous[1]
                if total_delta > 0 and idle_delta >= 0:
                    system_percent = (1 - idle_delta / total_delta) * 100
        usage = tuple(round(max(0.0, min(100.0, value)), 2) for value in (process_percent, system_percent))
        CPU_SAMPLE.update(pid=pid, time=now, process=process_seconds, system=system, usage=usage)
        return usage


def system_status():
    mem = read_meminfo()
    proc = read_process_stat()
    process_cpu, system_cpu = cpu_usage_percent()
    disk = shutil.disk_usage(BASE_DIR)
    total_mem = mem.get("MemTotal", 0)
    available_mem = mem.get("MemAvailable", 0)
    used_mem = max(total_mem - available_mem, 0) if total_mem else 0
    process_rss = parse_kb_value(proc.get("VmRSS"))
    process_vms = parse_kb_value(proc.get("VmSize"))
    return {
        "pid": os.getpid(),
        "uptime_seconds": int(time.time() - PROCESS_START_TIME),
        "process": {
            "rss_bytes": process_rss,
            "vms_bytes": process_vms,
            "threads": int(proc.get("Threads", "0")),
            "cpu_percent": process_cpu,
        },
        "system": {
            "load_avg": os.getloadavg() if hasattr(os, "getloadavg") else [0, 0, 0],
            "cpu_count": os.cpu_count() or 1,
            "cpu_percent": system_cpu,
            "memory_total_bytes": total_mem,
            "memory_used_bytes": used_mem,
            "memory_available_bytes": available_mem,
            "memory_used_percent": round(used_mem / total_mem * 100, 2) if total_mem else 0,
        },
        "disk": {
            "total_bytes": disk.total,
            "used_bytes": disk.used,
            "free_bytes": disk.free,
            "used_percent": round(disk.used / disk.total * 100, 2) if disk.total else 0,
        },
        "cache": {
            "entries": translation_cache_entries(),
            "limit": translation_cache_limit(),
            "max_text_chars": CACHE_MAX_TEXT_CHARS,
            "persistent": True,
        },
        "tts_cache": tts_cache_stats(),
    }


def validate_runtime_security():
    if hasattr(os, "geteuid") and os.geteuid() == 0 and not env_flag("ALLOW_ROOT_RUN", False):
        raise RuntimeError("拒绝以 root 运行：请改用低权限用户，或显式设置 ALLOW_ROOT_RUN=true 承担风险")
    password = clean_single_line_value(load_config().get("app_password", ""))
    if password.lower() in UNSAFE_APP_PASSWORDS or len(password) < 12:
        raise RuntimeError("拒绝启动：请先把 APP_PASSWORD 设置为至少 12 位的非默认密码")


def running_under_gunicorn():
    executable = Path(sys.argv[0]).name.lower()
    return "gunicorn" in executable or "gunicorn" in sys.modules


def restart_process_later(delay=0.35):
    def restart():
        time.sleep(delay)
        try:
            if running_under_gunicorn():
                # Let the Gunicorn master replace this worker with the same command.
                app.logger.info("restart worker exiting pid=%s", os.getpid())
                os._exit(0)
            # Preserve interpreter flags (e.g. -u), entry point and arguments.
            command = [sys.executable, *getattr(sys, "orig_argv", [sys.executable, *sys.argv])[1:]]
            if os.environ.get("INVOCATION_ID"):
                # Keep systemd's main PID and journal streams. A detached child
                # still belongs to the unit and is killed when its parent exits.
                # Werkzeug makes its listener inheritable for the dev reloader.
                # Close it only on successful exec, so the new server can bind
                # and a failed exec leaves the current server operational.
                listener_fd = os.environ.get("WERKZEUG_SERVER_FD")
                if listener_fd is not None and int(listener_fd) > 2:
                    os.set_inheritable(int(listener_fd), False)
                app.logger.info("restart systemd process in place pid=%s", os.getpid())
                os.execv(sys.executable, command)
                return
            replacement = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    "import os, sys, time; time.sleep(1.0); os.execv(sys.argv[1], sys.argv[1:])",
                    *command,
                ],
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                close_fds=True,
            )
            app.logger.info(
                "restart replacement launched old_pid=%s replacement_pid=%s",
                os.getpid(),
                replacement.pid,
            )
            os._exit(0)
        except Exception as exc:
            app.logger.error("restart failed error=%s", exc)

    threading.Thread(target=restart, daemon=True).start()


def fetch_deepseek_balance(config, force=False):
    settings = config["deepseek"]
    if not settings.get("api_key"):
        raise RuntimeError("DeepSeek API Key 未配置")
    now = time.time()
    cached = DEEPSEEK_BALANCE_CACHE["data"]
    if not force and cached and now - DEEPSEEK_BALANCE_CACHE["time"] < BALANCE_TTL:
        return cached
    if not force and now - DEEPSEEK_BALANCE_CACHE["attempt_time"] < BALANCE_RETRY_INTERVAL:
        if cached:
            return cached
        raise RuntimeError("DeepSeek 余额查询过于频繁，请稍后再试")
    DEEPSEEK_BALANCE_CACHE["attempt_time"] = now
    response = requests.get(
        f"{settings['base_url'].rstrip('/')}/user/balance",
        headers={"Authorization": f"Bearer {settings['api_key']}"},
        timeout=min(int(settings.get("timeout", 45)), 20),
        allow_redirects=False,
    )
    response.raise_for_status()
    data = response.json()
    balances = data.get("balance_infos") or []
    preferred = next((item for item in balances if item.get("currency") == "CNY"), None)
    preferred = preferred or (balances[0] if balances else {})
    result = {
        "available": bool(data.get("is_available")),
        "currency": preferred.get("currency", ""),
        "total_balance": preferred.get("total_balance", ""),
        "updated_at": int(now),
        "ttl": BALANCE_TTL,
    }
    DEEPSEEK_BALANCE_CACHE["time"] = now
    DEEPSEEK_BALANCE_CACHE["data"] = result
    return result


class MimoBalanceError(RuntimeError):
    def __init__(self, message, code="temporary_failure"):
        super().__init__(message)
        self.code = code


def mimo_balance_key_id(api_key):
    return hashlib.sha256(api_key.encode()).hexdigest()


def mimo_balance_snapshot(api_key):
    if not api_key:
        return None
    try:
        state = json.loads(MIMO_BALANCE_STATE_FILE.read_text(encoding="utf-8"))
        # Legacy Cookie snapshots cannot be attributed to the configured API key.
        if state["version"] != 2 or state["key_id"] != mimo_balance_key_id(api_key):
            return None
        balance = state["balance"]
        return {
            "total_balance": str(balance["total_balance"]),
            "currency": str(balance["currency"]),
            "updated_at": float(balance["updated_at"]),
        }
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return None


def query_mimo_balance(api_key, timeout):
    try:
        response = requests.get(
            MIMO_BALANCE_URL,
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            timeout=min(int(timeout), 20),
            allow_redirects=False,
        )
    except requests.Timeout as exc:
        raise MimoBalanceError("查询超时，请检查服务器网络") from exc
    except requests.RequestException as exc:
        raise MimoBalanceError("网络错误，请检查服务器网络") from exc
    if response.status_code in (401, 403):
        raise MimoBalanceError("请检查 MiMo API Key 和查询权限", "invalid_key")
    if response.status_code == 429:
        raise MimoBalanceError("请求过于频繁，请稍后重新查询", "rate_limited")
    if response.status_code != 200:
        code = "temporary_failure" if response.status_code >= 500 else "request_failed"
        raise MimoBalanceError(f"余额查询失败（HTTP {response.status_code}）", code)
    try:
        info = response.json()["balance_infos"][0]
        currency = info["currency"]
        total, frozen = info["total_available"], info["frozen_balance"]
        if not re.fullmatch(r"[A-Z]{3}", currency) or not all(
            re.fullmatch(r"-?[0-9]{1,20}(?:\.[0-9]{1,2})?", str(amount)) for amount in (total, frozen)
        ):
            raise ValueError
        # MiMo includes frozen funds in total_available.
        available = Decimal(str(total)) - Decimal(str(frozen))
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise MimoBalanceError("余额接口返回数据不完整，请稍后重新查询", "invalid_response") from exc
    return {"total_balance": f"{available:.2f}", "currency": currency, "updated_at": time.time()}


def fetch_mimo_balance(config, force=False):
    settings = config["reader_tts"]
    api_key = settings["api_key"]
    if urlparse(settings["base_url"]).hostname not in OFFICIAL_MIMO_TTS_HOSTS:
        raise MimoBalanceError("自定义语音网关不支持官方余额查询", "unsupported_gateway")
    if not api_key.startswith("sk-"):
        raise MimoBalanceError("查询余额需要 sk- 开头的普通 MiMo API Key", "invalid_key")
    key_id = mimo_balance_key_id(api_key)
    if not MIMO_BALANCE_LOCK.acquire(blocking=False):
        raise MimoBalanceError("正在查询余额，请稍后再试")
    try:
        cached = mimo_balance_snapshot(api_key)
        if not force and cached and 0 <= time.time() - cached["updated_at"] < BALANCE_TTL:
            return cached
        now = time.monotonic()
        if (not force and MIMO_BALANCE_ATTEMPT["key_id"] == key_id
                and now - MIMO_BALANCE_ATTEMPT["time"] < BALANCE_RETRY_INTERVAL):
            raise MimoBalanceError("查询过于频繁，请稍后再试")
        MIMO_BALANCE_ATTEMPT.update(key_id=key_id, time=now)
        balance = query_mimo_balance(api_key, settings["timeout"])
        with CONFIG_IO_LOCK:
            current = load_config()["reader_tts"]
            if current["api_key"] != api_key or current["base_url"] != settings["base_url"]:
                raise MimoBalanceError("听书配置已更新，请重新查询", "config_changed")
            write_json_atomic(MIMO_BALANCE_STATE_FILE, {"version": 2, "key_id": key_id, "balance": balance}, indent=2)
        return balance
    finally:
        MIMO_BALANCE_LOCK.release()


def deepseek_system_prompt(style):
    return (
        "You are a precise translation engine. "
        "Translate the complete source text. "
        "Do not omit, summarize, deduplicate, rewrite as an abstract, or add commentary. "
        "Translate every paragraph and sentence in order. "
        "Preserve numbering, labels such as Q/A markers, figure/table references, units, dates, URLs, and technical terms. "
        + style["prompt"]
    )


def deepseek_chat(settings, messages):
    body = {
        "model": settings["model"],
        "messages": messages,
        "temperature": settings["temperature"],
        "stream": False,
    }
    if settings.get("thinking") in {"enabled", "disabled"}:
        body["thinking"] = {"type": settings["thinking"]}
    if settings.get("reasoning_effort"):
        body["reasoning_effort"] = settings["reasoning_effort"]
    response = requests.post(
        f"{settings['base_url'].rstrip('/')}/chat/completions",
        headers={
            "Authorization": f"Bearer {settings['api_key']}",
            "Content-Type": "application/json",
        },
        json=body,
        timeout=settings["timeout"],
        allow_redirects=False,
    )
    response.raise_for_status()
    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError("DeepSeek 返回格式异常，请稍后重试") from exc
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise RuntimeError("DeepSeek 未返回有效翻译")
    choice = choices[0]
    reason = choice.get("finish_reason")
    if reason != "stop":
        if reason == "length":
            raise RuntimeError("DeepSeek 译文被截断，请缩短单段原文后重试")
        if reason == "content_filter":
            raise RuntimeError("DeepSeek 未完成翻译：内容审核拦截")
        raise RuntimeError("DeepSeek 未确认翻译完整结束，请稍后重试")
    message = choice.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("DeepSeek 未返回有效译文")
    return content


def strip_json_fence(value):
    text = str(value or "").strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, flags=re.S | re.I)
    return match.group(1).strip() if match else text


def parse_deepseek_translation_list(value, expected_count):
    text = strip_json_fence(value)
    try:
        payload = json.loads(text)
    except ValueError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            payload = json.loads(text[start:end + 1])
        except ValueError:
            return None
    translations = payload.get("translations") if isinstance(payload, dict) else payload
    if (not isinstance(translations, list) or len(translations) != expected_count
            or not all(isinstance(item, str) for item in translations)):
        return None
    cleaned = [normalize_translation_segment(item) for item in translations]
    return cleaned if all(cleaned) else None


def translate_deepseek_segments_batch(segments, source, target, settings, style):
    source_label = "auto-detected language" if source == "auto" else source
    if len(segments) == 1:
        user_prompt = (
            f"Source language: {source_label}\n"
            f"Target language: {target}\n\n"
            "Translate this single paragraph. Return only the translated paragraph, with no blank lines:\n\n"
            f"{segments[0]}"
        )
        raw = deepseek_chat(settings, [
            {"role": "system", "content": deepseek_system_prompt(style)},
            {"role": "user", "content": user_prompt},
        ])
        translated = normalize_translation_segment(raw)
        if not translated:
            raise RuntimeError("DeepSeek 返回了空翻译")
        return [translated]
    user_prompt = (
        f"Source language: {source_label}\n"
        f"Target language: {target}\n\n"
        "Translate each item in the JSON array independently and completely. "
        "Keep the same item count and order. "
        "Return valid JSON only, exactly in this shape: {\"translations\":[\"...\"]}. "
        "Each translated item must be a single paragraph with no blank lines.\n\n"
        + json.dumps({"segments": segments}, ensure_ascii=False)
    )
    raw = deepseek_chat(settings, [
        {"role": "system", "content": deepseek_system_prompt(style)},
        {"role": "user", "content": user_prompt},
    ])
    translations = parse_deepseek_translation_list(raw, len(segments))
    if translations is None:
        # A malformed large batch must not silently expand into dozens of paid calls.
        if len(segments) > DEEPSEEK_BATCH_FALLBACK_LIMIT:
            raise RuntimeError("DeepSeek 返回的段落格式不完整，请减少原文段落后重试")
        translations = []
        for segment in segments:
            translations.extend(translate_deepseek_segments_batch([segment], source, target, settings, style))
    return translations


def chunk_deepseek_segments(segments):
    batch = []
    batch_chars = 0
    for segment in segments:
        segment_chars = len(segment)
        if batch and (
            len(batch) >= DEEPSEEK_BATCH_MAX_SEGMENTS
            or batch_chars + segment_chars > DEEPSEEK_BATCH_MAX_CHARS
        ):
            yield batch
            batch = []
            batch_chars = 0
        batch.append(segment)
        batch_chars += segment_chars
    if batch:
        yield batch


def translate_deepseek(text, source, target, config):
    settings = config["deepseek"]
    identity = json.dumps([cache_key_for_deepseek(text, source, target, settings),
                           settings.get("base_url"), settings.get("api_key")])
    key = hashlib.sha256(identity.encode()).hexdigest()
    with TRANSLATION_PENDING_LOCK:
        future = TRANSLATION_PENDING.get(key)
        owner = future is None
        if owner:
            if len(TRANSLATION_PENDING) >= 16:
                raise RuntimeError("翻译请求较多，请稍后再试")
            future = TRANSLATION_PENDING[key] = Future()
    if not owner:
        return future.result()
    try:
        result = translate_deepseek_paragraphs(text, source, target, config)
        future.set_result(result)
        return result
    except BaseException as exc:
        future.set_exception(exc)
        raise
    finally:
        with TRANSLATION_PENDING_LOCK:
            TRANSLATION_PENDING.pop(key, None)


def translate_deepseek_paragraphs(text, source, target, config):
    settings = config["deepseek"]
    if not settings.get("api_key"):
        raise RuntimeError("DeepSeek API Key 未配置")
    style = DEEPSEEK_STYLES.get(settings.get("style"), DEEPSEEK_STYLES["default"])
    parts = split_translation_lines(text)
    segment_keys = {}
    for part in parts:
        segment = part.strip()
        if not segment or "\n" in part:
            continue
        if segment in segment_keys:
            continue
        cache_key = cache_key_for_deepseek(segment, source, target, settings)
        segment_keys[segment] = cache_key
    cached = get_cached_translations(segment_keys.values())
    translated_by_segment = {segment: cached[key] for segment, key in segment_keys.items() if key in cached}
    uncached_segments = [segment for segment in segment_keys if segment not in translated_by_segment]
    all_cached = not uncached_segments
    for batch in chunk_deepseek_segments(uncached_segments):
        translations = translate_deepseek_segments_batch(batch, source, target, settings, style)
        for segment, translated in zip(batch, translations):
            translated_by_segment[segment] = translated
        # Persist completed batches so a later failure does not waste earlier results.
        set_cached_translations({segment_keys[segment]: translated_by_segment[segment] for segment in batch})
    output_parts = []
    for part in parts:
        if "\n" in part:
            output_parts.append(part)
            continue
        segment = part.strip()
        if not segment:
            output_parts.append(part)
            continue
        leading = part[:len(part) - len(part.lstrip(" \t"))]
        trailing = part[len(part.rstrip(" \t")):]
        output_parts.append(f"{leading}{translated_by_segment.get(segment, segment)}{trailing}")
    return "".join(output_parts), all_cached


def google_language_code(code):
    return "zh-CN" if code == "zh" else code


def translate_google(text, source, target, config):
    settings = config["google"]
    try:
        response = requests.get(
            settings["endpoint"],
            params={
                "client": "dict-chrome-ex",
                "sl": google_language_code(source),
                "tl": google_language_code(target),
                "q": text,
            },
            headers={
                "Accept": "application/json, text/plain, */*",
                "User-Agent": f"Mozilla/5.0 TransTools/{APP_VERSION}",
            },
            timeout=max(5, min(int(settings.get("timeout", 25)), 120)),
            allow_redirects=False,
        )
    except requests.Timeout as exc:
        raise RuntimeError("服务器请求谷歌翻译超时") from exc
    except requests.RequestException as exc:
        raise RuntimeError("服务器无法连接谷歌翻译") from exc
    if response.status_code == 429:
        raise RuntimeError("服务器访问谷歌翻译受到限流")
    if not response.ok:
        raise RuntimeError(f"谷歌翻译返回状态 {response.status_code}")
    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError("谷歌翻译返回内容不是 JSON") from exc
    translated = ""
    detected_source = ""
    if isinstance(data, list) and data and isinstance(data[0], str):
        # The /t endpoint omits detection metadata when sl is explicit.
        translated = data[0].strip()
        detected_source = source if source != "auto" else ""
    elif isinstance(data, list) and data and isinstance(data[0], list):
        first = data[0]
        if first and isinstance(first[0], str):
            translated = first[0].strip()
            detected_source = first[1] if len(first) > 1 and isinstance(first[1], str) else ""
        else:
            translated = "".join(
                str(part[0]) for part in first
                if isinstance(part, list) and part and part[0] is not None
            ).strip()
            detected_source = data[2] if len(data) > 2 and isinstance(data[2], str) else ""
    if not translated:
        raise RuntimeError("谷歌翻译未返回结果")
    return translated, detected_source


ENGINES = {
    "deepseek": "DeepSeek",
    "google": "谷歌翻译",
}

LOGIN_TARGETS = {
    "home": "index",
    "translate": "translate_page",
    "reader": "reader_page",
}


@app.route("/")
def index():
    if not require_auth():
        return redirect(url_for("login"))
    schedule_tts_cache_stats_refresh()
    return render_template("home.html")


@app.route("/translate")
def translate_page():
    if not require_auth():
        return redirect(url_for("login"))
    return render_template("index.html")


@app.route("/logs")
def logs_page():
    if not require_auth():
        return redirect(url_for("login"))
    # Capture the starting position when opening the page, not on a later poll.
    file_id, offset = "", None
    try:
        stat = (LOG_DIR / "app.log").stat()
        file_id, offset = f"{stat.st_dev:x}:{stat.st_ino:x}", stat.st_size
    except FileNotFoundError:
        offset = 0
    except OSError:
        pass  # Establish a tail position once the log becomes readable.
    return render_template("logs.html", log_file=file_id, log_offset=offset)


@app.route("/reader")
def reader_page():
    if not require_auth():
        return redirect(url_for("login"))
    schedule_tts_cache_stats_refresh()
    return render_template("reader.html", draft_scope=public_client_id(session.get("client_id") or csrf_token()))


@app.route("/login", methods=["GET", "POST"])
def login():
    wants_json = request.accept_mimetypes.best == "application/json"

    def success(target="index", *, password_verified=False):
        return (jsonify({"ok": True, "redirect": url_for(target), "password_verified": password_verified})
                if wants_json else redirect(url_for(target)))

    if require_auth():
        return success()
    error = ""
    status = 200
    if request.method == "GET" and request.args.get("back") == "1":
        session.pop("pending_login", None)
    with security_transaction() as state:
        password = load_config()["app_password"]
        now = time.time()
        logins = state.setdefault("logins", {})
        for key in list(logins):
            if logins[key]["expires"] < now or logins[key]["version"] != authentication_version(password, state):
                del logins[key]
        pending_id = session.get("pending_login")
        pending = logins.get(pending_id)
        if pending_id and not pending:
            session.pop("pending_login", None)
            error = "验证已过期，请重新输入密码"
        otp_step = request.form.get("step") == "otp" if request.method == "POST" else bool(pending)
        retry_after = security_retry_after(state, otp_step)
        if request.method == "POST" and not retry_after:
            if otp_step:
                if not pending or not state.get("enabled"):
                    error = "验证已过期，请重新输入密码"
                elif (factor := verify_second_factor(state, request.form.get("code"))):
                    target = pending["target"]
                    del logins[pending_id]
                    security_success(state)
                    authenticated_session(password, state, fresh=True)
                    if factor == "recovery":
                        session["recovery_verified_until"] = now + 300
                    return success(LOGIN_TARGETS[target])
                else:
                    retry_after = security_failure(state, True)
                    error = "验证码无效或已使用"
            elif password_matches(request.form.get("password"), password):
                target = request.form.get("target")
                target = target if target in LOGIN_TARGETS else "home"
                if state.get("enabled"):
                    if pending_id:
                        logins.pop(pending_id, None)
                    if len(logins) >= 100:
                        del logins[min(logins, key=lambda key: logins[key]["expires"])]
                    pending_id = secrets.token_urlsafe(32)
                    pending = {"expires": now + 300, "version": authentication_version(password, state), "target": target}
                    logins[pending_id] = pending
                    session.clear()
                    session["pending_login"] = pending_id
                    if wants_json:
                        return jsonify({"ok": True, "redirect": url_for("login"), "password_verified": True})
                else:
                    security_success(state)
                    authenticated_session(password, state, fresh=True)
                    return success(LOGIN_TARGETS[target], password_verified=True)
            else:
                retry_after = security_failure(state)
                error = "密码不正确"
        if retry_after:
            error, status = "尝试次数过多，请稍后重试", 429
    if wants_json:
        response = jsonify({"ok": False, "error": error, "retry_after": retry_after,
                            "otp_step": bool(pending), "csrf_token": csrf_token()})
        response.status_code = status if status != 200 else (401 if error else 200)
    else:
        passkeys_available = not pending and any(value.get("rp_id") == urlparse(request.host_url).hostname
                                                for value in state.get("passkeys", {}).values())
        response = app.make_response((render_template("login.html", error=error, otp_step=bool(pending),
                                     retry_after=retry_after, passkeys_available=passkeys_available), status))
    if retry_after:
        response.headers["Retry-After"] = str(retry_after)
    return response


@app.route("/api/passkeys/login/<step>", methods=["POST"])
def api_passkey_login(step):
    if step not in {"options", "verify"}:
        return jsonify({"error": "未知的验证步骤"}), 404
    try:
        origin, rp_id = passkey_origin()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    payload = request_json_object()
    with security_transaction() as state:
        password = load_config()["app_password"]
        if (retry_after := security_retry_after(state, True)):
            return security_limit_response(retry_after)
        if step == "options":
            try:
                pending = new_passkey_challenge(state, password, "login", origin, rp_id)
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 429
            options = generate_authentication_options(
                rp_id=rp_id, challenge=base64url_to_bytes(pending["challenge"]), timeout=60000,
                user_verification=UserVerificationRequirement.REQUIRED,
            )
            # Discoverable credentials avoid publishing registered credential IDs.
            return jsonify(json.loads(options_to_json(options)))
        try:
            pending = consume_passkey_challenge(state, password, "login", origin, rp_id)
            credential = passkey_credential(payload)
            saved = state.get("passkeys", {}).get(credential.get("id"))
            if not saved or saved["rp_id"] != rp_id:
                raise ValueError("通行密钥不存在")
            user_handle = credential["response"].get("userHandle")
            if (not isinstance(user_handle, str)
                    or not secrets.compare_digest(base64url_to_bytes(user_handle),
                                                   base64url_to_bytes(state["passkey_user_id"]))):
                raise ValueError("通行密钥账户不匹配")
            verified = verify_authentication_response(
                credential=credential, expected_challenge=base64url_to_bytes(pending["challenge"]),
                expected_rp_id=rp_id, expected_origin=origin,
                credential_public_key=base64url_to_bytes(saved["public_key"]),
                credential_current_sign_count=saved["sign_count"], require_user_verification=True,
            )
            if verified.credential_device_type.value != saved["device_type"]:
                raise ValueError("通行密钥备份属性不匹配")
        except (WebAuthnException, ValueError, TypeError, KeyError, AttributeError):
            if (retry_after := security_failure(state, True)):
                return security_limit_response(retry_after)
            return jsonify({"error": "通行密钥验证失败，请重试或使用密码登录"}), 403
        saved["sign_count"] = verified.new_sign_count
        saved["last_used_at"] = time.time()
        saved["backed_up"] = verified.credential_backed_up
        # Successful device verification is a complete login, including when TOTP
        # is enabled for password login. No password or biometric leaves the device.
        state.get("logins", {}).pop(session.get("pending_login"), None)
        security_success(state)
        if security_session_matches(password, state):
            revoke_login_client(state, session.get("client_id") or legacy_client_identifier(
                authentication_version(password, state)), authentication_version(password, state))
        authenticated_session(password, state, fresh=True)
        app.logger.info("passkey login success ip=%s", client_ip())
        return jsonify({"ok": True, "redirect": url_for("index")})


@app.route("/logout", methods=["POST"])
def logout():
    with security_transaction() as state:
        password = load_config()["app_password"]
        if security_session_matches(password, state):
            version = authentication_version(password, state)
            revoke_login_client(state, session.get("client_id") or legacy_client_identifier(version), version)
    app.logger.info("logout ip=%s", request.remote_addr)
    session.clear()
    return jsonify({"ok": True})


@app.route("/api/books")
def api_books():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    return jsonify({"books": load_book_index_or_rebuild(), "supported": sorted(SUPPORTED_BOOK_EXTENSIONS)})


@app.route("/api/book-imports")
def api_book_imports():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    with BOOK_IMPORT_LOCK:
        cleanup_import_jobs_locked()
        jobs = [public_import_job(job) for job in BOOK_IMPORT_JOBS.values()]
        return jsonify({"jobs": jobs, "active": active_import_count_locked(), "limit": MAX_ACTIVE_BOOK_IMPORTS})


@app.route("/api/reader/tts-config")
def api_reader_tts_config():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    return jsonify({"config": public_reader_tts_config(load_config())})


@app.route("/api/reader/tts-config", methods=["PUT"])
def api_reader_tts_config_update():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        config = load_config()
        previous_profile = (tts_offline_profile_key(config["reader_tts"]), config["reader_tts"].get("chunk_chars"))
        updated = update_reader_tts_config(config, request_json_object())
        save_config(updated)
        if previous_profile != (tts_offline_profile_key(updated["reader_tts"]), updated["reader_tts"].get("chunk_chars")):
            schedule_tts_cache_stats_refresh(book_ids={book["id"] for book in load_book_index()})
        app.logger.info("reader tts config updated ip=%s", request.remote_addr)
        return jsonify({"ok": True, "config": public_reader_tts_config(updated)})
    except Exception as exc:
        app.logger.warning("reader tts config failed ip=%s error=%s", request.remote_addr, exc)
        return jsonify({"error": str(exc)}), 400


@app.route("/api/reader/audio-statistics")
def api_reader_audio_statistics():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    settings = load_config()["reader_tts"]
    profile_key = tts_offline_profile_key(settings)
    load_tts_cache_stats_snapshot()
    # Read-only: imports, cache changes, settings changes and explicit refresh
    # schedule the work. Opening this dialog must not start a library scan.
    with TTS_CACHE_STATS_LOCK:
        data = (TTS_CACHE_STATS_STATE["data"] or {}).get("book_audio")
        ready = (isinstance(data, dict) and data.get("schema") == 1
                 and data.get("profile_key") == profile_key
                 and data.get("chunk_chars") == int(settings.get("chunk_chars", 260)))
        refreshing = TTS_CACHE_STATS_STATE["refreshing"] or bool(TTS_CACHE_STATS_STATE["stop_timers"])
        progress_percent = TTS_CACHE_STATS_STATE["progress_percent"] if TTS_CACHE_STATS_STATE["refreshing"] else 0
        error = TTS_CACHE_STATS_STATE["error"]
    result = {key: value for key, value in data.items() if key != "books"} if ready else {}
    unchanged = ready and (
        request.args.get("since") == str(data["updated_at"])
        and request.args.get("profile") == profile_key
        and request.args.get("chunk") == str(data["chunk_chars"])
    )
    result.update({
        "ready": ready, "refreshing": refreshing, "progress_percent": progress_percent, "error": error,
        "profile_key": profile_key, "unchanged": unchanged,
        "books": {
            book_id: {key: value for key, value in book.items() if key != "source_stamp"}
            for book_id, book in data["books"].items()
        } if ready and not unchanged else {},
    })
    return jsonify(result)


@app.route("/api/reader/audio-statistics/refresh", methods=["POST"])
def api_reader_audio_statistics_refresh():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    # Explicit recovery bypasses the derived snapshot. Repeated clicks/devices
    # share one worker; ordinary GETs never request a full recalibration.
    schedule_tts_cache_stats_refresh(recheck=True)
    return jsonify({"ok": True}), 202


@app.route("/api/books/<book_id>/audio-statistics", methods=["POST"])
def api_book_audio_statistics_update(book_id):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        if not book_record_path(book_id).is_file():
            return jsonify({"error": "书籍不存在"}), 404
        payload = request_json_object()
        action = payload.get("action")
        if not isinstance(action, str) or action not in {"playing", "stopped", "cache_changed"}:
            return jsonify({"error": "统计更新事件无效"}), 400
        if action == "cache_changed":
            schedule_tts_cache_stats_refresh(book_ids={book_id})
        else:
            client, sequence = payload.get("client"), payload.get("sequence")
            if (not isinstance(client, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", client)
                    or type(sequence) is not int or not 0 < sequence < 2**53):
                return jsonify({"error": "播放事件标识无效"}), 400
            # Rapid pause/resume requests can arrive out of order.
            with TTS_CACHE_STATS_LOCK:
                events = TTS_CACHE_STATS_STATE["listening_events"]
                key = (session.get("client_id", ""), client, book_id)
                if sequence <= events.get(key, 0):
                    return jsonify({"ok": True})
                events[key] = sequence
                events.move_to_end(key)
                while len(events) > 1024:
                    events.popitem(last=False)
                update_listening_statistics(book_id, action == "playing")
        return jsonify({"ok": True})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/reader/mimo-balance")
def api_reader_mimo_balance():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    config = load_config()
    try:
        force = request.args.get("force", "").lower() in {"1", "true", "yes"}
        balance = fetch_mimo_balance(config, force=force)
        remaining = math.ceil(balance["updated_at"] + BALANCE_TTL - time.time())
        return jsonify({"ok": True, "balance": balance, "refresh_after": max(1, min(remaining, BALANCE_TTL))})
    except MimoBalanceError as exc:
        status = {"invalid_key": 400, "unsupported_gateway": 400, "rate_limited": 429, "config_changed": 409}
        balance = mimo_balance_snapshot(load_config()["reader_tts"]["api_key"])
        return jsonify({"error": str(exc), "code": exc.code, "balance": balance}), status.get(exc.code, 502)
    except Exception:
        app.logger.warning("mimo balance failed ip=%s", request.remote_addr)
        return jsonify({"error": "余额查询失败，请检查服务配置", "code": "request_failed"}), 502


@app.route("/api/reader/playback-events", methods=["POST"])
def api_reader_playback_events():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    allowed = {"start", "playing", "ended", "waiting", "stalled", "pause", "stop",
               "user_pause", "user_resume", "sleep_due", "sleep_stop", "hidden", "visible",
               "pagehide", "freeze", "resume", "buffer_wait", "buffer_ready", "buffer_error",
               "play_error", "media_error", "heartbeat"}
    try:
        payload = request_json_object()
        events = payload.get("events")
        if not isinstance(events, list) or not 1 <= len(events) <= 12:
            raise ValueError("播放诊断数量无效")
        clean = []
        for event in events:
            if not isinstance(event, dict) or event.get("event") not in allowed:
                raise ValueError("播放诊断事件无效")
            book = event.get("book", "")
            if not isinstance(book, str) or (book and not re.fullmatch(r"[0-9a-f]{32}", book)):
                raise ValueError("书籍编号无效")
            item = {"event": event["event"], "book": book}
            item["transport"] = event.get("transport") if event.get("transport") == "mse" else ""
            for key in ("at", "chapter", "sentence", "position", "buffer_seconds", "ready_state",
                        "network_state", "rate", "sleep_left", "media_error"):
                value = event.get(key, 0)
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1e14:
                    raise ValueError("播放诊断数值无效")
                item[key] = round(value, 3)
            for key in ("hidden", "paused", "reading", "sleep_pending"):
                item[key] = event.get(key) is True
            error = event.get("error", "")
            item["error"] = error if error in {"", "NotAllowedError", "AbortError", "NotSupportedError",
                                               "NetworkError", "Error", "TypeError"} else "Error"
            clean.append(item)
        browser, platform = describe_login_client(request.headers.get("User-Agent", ""))
        app.logger.info("reader playback client=%s platform=%s events=%s", browser, platform,
                        json.dumps(clean, ensure_ascii=False, separators=(",", ":")))
        return jsonify({"ok": True})
    except (ValueError, TypeError):
        return jsonify({"error": "播放诊断参数无效"}), 400


@app.route("/api/reader/tts-pack", methods=["POST"])
def api_reader_tts_pack():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        started = time.perf_counter()
        payload = request_json_object()
        book_id = str(payload.get("book_id") or "")
        chapter_index = int(payload.get("chapter_index"))
        sentence_index = int(payload.get("sentence_index"))
        distance = payload.get("prefetch_distance", 0)
        if isinstance(distance, bool) or not isinstance(distance, int) or not 0 <= distance <= 64:
            raise ValueError("预加载距离无效")
        config = load_config()
        settings = config["reader_tts"]
        if not settings.get("enabled") or not settings.get("api_key"):
            raise ValueError("请先启用并配置听书服务")
        book = read_book_record(book_id)
        chapter = tts_offline_chapter_data(book, chapter_index, settings)
        specs = tts_pack_specs(chapter, settings)
        spec_position = next((
            position for position, item in enumerate(specs)
            if item["start_sentence_index"] <= sentence_index <= item["end_sentence_index"]
        ), None)
        if spec_position is None:
            raise ValueError("当前句没有可用播放包")
        spec = specs[spec_position]
        prepare_ms = (time.perf_counter() - started) * 1000
        timings = {}
        manifest = build_reader_tts_pack(
            book_id, chapter, spec, config, timings=timings, priority=min(distance, 16),
        )
        app.logger.info(
            "reader tts pack ready ip=%s book=%s chapter=%s sentence=%s kind=%s elapsed=%.3fs "
            "source=%s prepare_ms=%.1f key_wait_ms=%.1f queue_ms=%.1f build_ms=%.1f "
            "cache_ms=%.1f generate_ms=%.1f write_ms=%.1f",
            request.remote_addr,
            book_id,
            chapter_index,
            sentence_index,
            manifest.get("kind", "chapter"),
            time.perf_counter() - started,
            timings.get("source", "unknown"), prepare_ms,
            timings.get("key_wait_ms", 0.0), timings.get("queue_ms", 0.0),
            timings.get("build_ms", 0.0), timings.get("cache_ms", 0.0),
            timings.get("generate_ms", 0.0), timings.get("write_ms", 0.0),
        )
        return jsonify(public_tts_pack_manifest(
            manifest,
            url_for("api_reader_tts_pack_audio", pack_key=manifest["pack_key"]),
            specs[spec_position + 1:],
        ))
    except MimoTTSError as exc:
        app.logger.warning("reader tts pack failed ip=%s code=%s retryable=%s", request.remote_addr, exc.code, exc.retryable)
        status = (429 if exc.code == "tts_rate_limited" else 503) if exc.retryable else 400
        return jsonify({"error": str(exc), "code": exc.code, "retry_after": exc.retry_after}), status
    except FileNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except (TypeError, ValueError, IndexError) as exc:
        app.logger.warning("reader tts pack failed ip=%s error=%s", request.remote_addr, exc)
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        app.logger.exception("reader tts pack failed ip=%s", request.remote_addr)
        return jsonify({"error": str(exc)}), 500


@app.route("/api/reader/tts-packs/<pack_key>")
def api_reader_tts_pack_audio(pack_key):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    if not re.fullmatch(r"[0-9a-f]{64}", pack_key):
        return jsonify({"error": "播放包缓存键无效"}), 400
    manifest = load_tts_pack_manifest(pack_key)
    if not manifest:
        return jsonify({"error": "播放包不存在，请重新生成"}), 404
    current_profile = tts_offline_profile_key(load_config()["reader_tts"])
    if manifest.get("profile_key") != current_profile:
        return jsonify({"error": "听书配置已变化，请重新生成播放包"}), 409
    touch_tts_pack_cache(pack_key, manifest)
    audio_path = tts_pack_audio_path(manifest)
    response = send_file(
        audio_path,
        mimetype="audio/mp4",
        download_name=f"{pack_key}.m4a",
        conditional=True,
        max_age=0,
    )
    response.headers["Cache-Control"] = "private, no-store"
    return response


@app.route("/api/books/<book_id>/tts-offline")
def api_book_tts_offline_status(book_id):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        book = read_book_record(book_id)
        active_job = active_tts_offline_job_for_book(book_id)
        result, timing = tts_offline_book_status(
            book,
            load_config()["reader_tts"],
            use_snapshot=active_job is None,
        )
        result["active_job"] = active_job
        app.logger.info(
            "tts offline status ready ip=%s book=%s chapters=%s snapshot=%s "
            "sentence_index=%.3fs refs=%.3fs validation=%.3fs snapshot_read=%.3fs total=%.3fs",
            request.remote_addr,
            book_id,
            len(result["chapters"]),
            "hit" if timing["snapshot_hit"] else "miss",
            timing["sentence_index_seconds"],
            timing["refs_seconds"],
            timing["chapters_seconds"],
            timing["snapshot_seconds"],
            timing["total_seconds"],
        )
        return jsonify(result)
    except FileNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/books/<book_id>/tts-offline/timing", methods=["POST"])
def api_book_tts_offline_timing(book_id):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    payload = request_json_object()

    def milliseconds(name):
        try:
            return max(0.0, min(float(payload.get(name, 0)), 180_000.0))
        except (TypeError, ValueError):
            return 0.0

    try:
        local_packs = max(0, min(int(payload.get("local_packs", 0) or 0), 1_000_000))
    except (TypeError, ValueError):
        local_packs = 0
    app.logger.info(
        "tts offline client timing ip=%s book=%s server=%.1fms local=%.1fms "
        "db_open=%.1fms index=%.1fms metadata=%.1fms storage=%.1fms total=%.1fms local_packs=%s",
        request.remote_addr,
        clean_display_text(book_id, 64),
        milliseconds("server_ms"),
        milliseconds("local_ms"),
        milliseconds("db_open_ms"),
        milliseconds("index_ms"),
        milliseconds("metadata_ms"),
        milliseconds("storage_ms"),
        milliseconds("total_ms"),
        local_packs,
    )
    return jsonify({"ok": True})


@app.route("/api/books/<book_id>/tts-offline", methods=["POST"])
def api_book_tts_offline_create(book_id):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        settings = load_config()["reader_tts"]
        if not settings.get("enabled"):
            raise ValueError("请先启用听书服务")
        if not settings.get("api_key"):
            raise ValueError("请先配置 MiMo API Key")
        payload = request_json_object()
        requested = payload.get("chapters")
        if not isinstance(requested, list) or not requested:
            raise ValueError("请选择需要缓存的章节")
        book = read_book_record(book_id)
        valid_indexes = {int(chapter.get("index", index)) for index, chapter in enumerate(book.get("chapters", []))}
        requested_indexes = sorted({int(index) for index in requested if int(index) in valid_indexes})
        if not requested_indexes:
            raise ValueError("没有有效的章节")
        if len(requested_indexes) > TTS_OFFLINE_MAX_CHAPTERS:
            raise ValueError(f"单次最多缓存 {TTS_OFFLINE_MAX_CHAPTERS} 章")

        profile_key = tts_offline_profile_key(settings)
        refs_by_chapter = load_tts_offline_refs_by_chapter(book_id, profile_key)
        chapter_records = {
            int(chapter.get("index", index)): (index, chapter)
            for index, chapter in enumerate(book.get("chapters", []))
        }
        chapter_indexes = []
        for chapter_index in requested_indexes:
            fallback_index, chapter_record = chapter_records[chapter_index]
            chapter_status = tts_offline_chapter_status(
                book,
                chapter_record,
                fallback_index,
                settings,
                profile_key,
                refs_by_chapter.get(chapter_index, []),
                inspect=True,
            )
            sentences_incomplete = (
                int(chapter_status["server_sentences"])
                < int(chapter_status["total_sentences"])
            )
            packs_incomplete = (
                int(chapter_status["server_packs"])
                < int(chapter_status["total_packs"])
            )
            if sentences_incomplete or packs_incomplete:
                chapter_indexes.append(chapter_index)
        if not chapter_indexes:
            return jsonify({
                "ok": True,
                "complete": True,
                "chapter_indexes": requested_indexes,
                "message": "所选章节已完整固定",
            })

        with TTS_OFFLINE_JOB_LOCK:
            if read_book_summary(book_id).get("content_revision", "") != book.get("content_revision", ""):
                return jsonify({"error": "书籍已更新，请重新打开听书缓存页面"}), 409
            active = next(
                (job for job in TTS_OFFLINE_JOBS.values() if job.get("status") in {"queued", "running"}),
                None,
            )
            if active:
                return jsonify({"error": "已有离线缓存任务正在运行", "job": public_tts_offline_job(active)}), 429
            job_id = uuid.uuid4().hex
            now = time.time()
            TTS_OFFLINE_JOBS[job_id] = {
                "id": job_id,
                "book_id": book_id,
                "chapter_indexes": chapter_indexes,
                "status": "queued",
                "message": "等待生成并固定服务器缓存",
                "progress": 0,
                "total_sentences": 0,
                "completed_sentences": 0,
                "failed_sentences": 0,
                "cached_sentences": 0,
                "generated_sentences": 0,
                "total_packs": 0,
                "completed_packs": 0,
                "failed_packs": 0,
                "size_bytes": 0,
                "error": "",
                "cancel_requested": False,
                "created_at": now,
                "updated_at": now,
            }
            job = public_tts_offline_job(TTS_OFFLINE_JOBS[job_id])
        worker = threading.Thread(
            target=process_tts_offline_job,
            args=(job_id, book_id, chapter_indexes),
            daemon=True,
        )
        worker.start()
        app.logger.info("tts offline job created ip=%s book=%s chapters=%s", request.remote_addr, book_id, len(chapter_indexes))
        return jsonify({"ok": True, "job": job}), 202
    except FileNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/reader/tts-offline/jobs/<job_id>")
def api_reader_tts_offline_job(job_id):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    with TTS_OFFLINE_JOB_LOCK:
        cleanup_tts_offline_jobs_locked()
        job = TTS_OFFLINE_JOBS.get(job_id)
        if not job:
            return jsonify({"error": "离线缓存任务不存在或已过期"}), 404
        return jsonify({"job": public_tts_offline_job(job)})


@app.route("/api/reader/tts-offline/jobs/<job_id>/cancel", methods=["POST"])
def api_reader_tts_offline_job_cancel(job_id):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    with TTS_OFFLINE_JOB_LOCK:
        cleanup_tts_offline_jobs_locked()
        job = TTS_OFFLINE_JOBS.get(job_id)
        if not job:
            return jsonify({"error": "离线缓存任务不存在或已过期"}), 404
        if job.get("status") in {"queued", "running"}:
            job["cancel_requested"] = True
            job["message"] = "正在取消，当前处理完成后停止"
            job["updated_at"] = time.time()
        return jsonify({"ok": True, "job": public_tts_offline_job(job)})

@app.route("/api/books/<book_id>/tts-offline/chapters/<int:chapter_index>")
def api_book_tts_offline_manifest(book_id, chapter_index):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        return jsonify(tts_offline_chapter_manifest(read_book_record(book_id), chapter_index, load_config()))
    except FileNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/books/<book_id>/tts-offline/chapters/<int:chapter_index>/packs/<pack_key>")
def api_book_tts_offline_pack(book_id, chapter_index, pack_key):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    if not re.fullmatch(r"[0-9a-f]{64}", pack_key):
        return jsonify({"error": "播放包缓存键无效"}), 400
    try:
        config = load_config()
        settings = config["reader_tts"]
        profile_key = tts_offline_profile_key(settings)
        book = read_book_record(book_id)
        chapter = tts_offline_chapter_data(book, chapter_index, settings)
        matched = next((item for item in tts_pack_specs(chapter, settings) if item["pack_key"] == pack_key), None)
        manifest = (
            valid_tts_offline_pack(book_id, chapter, matched, profile_key)
            if matched else None
        )
        if not manifest:
            return jsonify({"error": "离线播放包不存在或未完整固定"}), 404
        touch_tts_pack_cache(pack_key, manifest)
        audio_path = tts_pack_audio_path(manifest)
        response = send_file(
            audio_path,
            mimetype="audio/mp4",
            download_name=f"{pack_key}.m4a",
            conditional=True,
            max_age=0,
        )
        response.headers["Cache-Control"] = "private, no-store"
        return response
    except FileNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/books/<book_id>/tts-offline", methods=["DELETE"])
def api_book_tts_offline_delete(book_id):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        with TTS_OFFLINE_JOB_LOCK:
            active = active_tts_offline_job_for_book(book_id)
            if active:
                return jsonify({
                    "error": "该书正在生成离线缓存，请等待任务完成",
                    "job": active,
                }), 409
            book = read_book_record(book_id)
            payload = request_json_object()
            requested = payload.get("chapters")
            if not isinstance(requested, list) or not requested:
                raise ValueError("请选择需要取消固定的章节")
            valid_indexes = {int(chapter.get("index", index)) for index, chapter in enumerate(book.get("chapters", []))}
            chapter_indexes = sorted({int(index) for index in requested if int(index) in valid_indexes})
            if not chapter_indexes:
                raise ValueError("没有有效的章节")
            removed = delete_tts_offline_refs(
                book_id,
                chapter_indexes,
                tts_offline_profile_key(load_config()["reader_tts"]),
            )
        app.logger.info(
            "tts offline unpinned ip=%s book=%s entries=%s bytes=%s",
            request.remote_addr,
            book_id,
            removed["entries"],
            removed["size_bytes"],
        )
        return jsonify({"ok": True, **removed})
    except FileNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


def process_book_import_job(job_id, book_id, original_path, original_name, safe_name, suffix, remote_addr):
    job_started = time.perf_counter()
    update_import_job(job_id, status="parsing", message="正在解析书本", progress=35)
    target_dir = book_dir(book_id)
    try:
        if suffix == ".epub" and unwrap_nested_epub_zip(original_path):
            app.logger.info("nested epub zip unwrapped ip=%s name=%s", remote_addr, original_name)
        parse_started = time.perf_counter()
        parsed = parse_book_file(original_path, original_name)
        parse_seconds = time.perf_counter() - parse_started
        update_import_job(job_id, status="parsing", message="正在保存书籍", progress=76)
        cover_name = save_epub_cover(original_path, book_id, parsed.get("cover")) if suffix == ".epub" else ""
        now = int(time.time())
        book = {
            "id": book_id,
            "title": parsed["title"],
            "author": parsed["author"],
            "author_manually_set": False,
            "format": suffix.lstrip("."),
            "original_name": original_name,
            "stored_name": safe_name,
            "cover_name": cover_name,
            "lazy": bool(parsed.get("lazy")),
            "metadata_version": CHAPTER_CACHE_VERSION,
            "created_at": now,
            "updated_at": now,
            "last_opened_at": now,
            "progress": {"chapter": 0, "sentence": 0},
            "chapters": parsed["chapters"],
        }
        write_started = time.perf_counter()
        write_book_record(book)
        write_seconds = time.perf_counter() - write_started
        summary = book_summary(book)
        update_import_job(job_id, status="parsing", message="正在更新书架", progress=92)
        index_started = time.perf_counter()
        upsert_book_index(book)
        index_seconds = time.perf_counter() - index_started
        update_import_job(job_id, status="done", message="导入完成", progress=100, book=summary)
        app.logger.info(
            "book uploaded ip=%s id=%s name=%s size=%s parse=%.3fs write=%.3fs index=%.3fs total=%.3fs chapters=%s",
            remote_addr,
            book_id,
            original_name,
            original_path.stat().st_size,
            parse_seconds,
            write_seconds,
            index_seconds,
            time.perf_counter() - job_started,
            len(parsed["chapters"]),
        )
    except Exception as exc:
        shutil.rmtree(target_dir, ignore_errors=True)
        update_import_job(job_id, status="error", message="导入失败", progress=100, error=str(exc))
        app.logger.warning("book upload failed ip=%s name=%s error=%s", remote_addr, original_name, exc)


@app.route("/api/books", methods=["POST"])
def api_books_upload():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    with BOOK_IMPORT_LOCK:
        cleanup_import_jobs_locked()
        if active_import_count_locked() >= MAX_ACTIVE_BOOK_IMPORTS:
            return jsonify({"error": "已有 2 本书正在导入，请等待至少一本完成"}), 429
    upload = request.files.get("book")
    if not upload or not upload.filename:
        return jsonify({"error": "请选择要导入的书籍文件"}), 400
    original_name = clean_single_line_value(upload.filename)
    suffix = detect_book_suffix(original_name)
    if suffix not in SUPPORTED_BOOK_EXTENSIONS:
        app.logger.warning("book upload unsupported ip=%s name=%s suffix=%s", request.remote_addr, original_name, suffix)
        return jsonify({"error": "当前支持 TXT、EPUB、PDF"}), 400
    if request.content_length and request.content_length > MAX_BOOK_UPLOAD_BYTES:
        return jsonify({"error": "书籍文件过大，最大 50MB"}), 413
    book_id = uuid.uuid4().hex
    target_dir = book_dir(book_id)
    target_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(target_dir, 0o700)
    safe_name = secure_filename(original_name)
    if not safe_name or Path(safe_name).suffix.lower() != suffix:
        safe_stem = Path(safe_name).stem or "book"
        if safe_stem.lower().endswith(".epub"):
            safe_stem = safe_stem[:-5] or "book"
        safe_name = f"{safe_stem}{suffix}"
    original_path = target_dir / safe_name
    job_id = uuid.uuid4().hex
    now = time.time()
    with BOOK_IMPORT_LOCK:
        cleanup_import_jobs_locked()
        if active_import_count_locked() >= MAX_ACTIVE_BOOK_IMPORTS:
            shutil.rmtree(target_dir, ignore_errors=True)
            return jsonify({"error": "已有 2 本书正在导入，请等待至少一本完成"}), 429
        BOOK_IMPORT_JOBS[job_id] = {
            "id": job_id,
            "book_id": book_id,
            "name": original_name,
            "status": "uploading",
            "message": "正在上传",
            "progress": 0,
            "error": "",
            "book": None,
            "created_at": now,
            "updated_at": now,
        }
    try:
        save_started = time.perf_counter()
        upload.save(original_path)
        os.chmod(original_path, 0o600)
        save_seconds = time.perf_counter() - save_started
        if original_path.stat().st_size > MAX_BOOK_UPLOAD_BYTES:
            raise ValueError("书籍文件过大，最大 50MB")
        update_import_job(job_id, status="parsing", message="服务器已接收文件", progress=25)
        app.logger.info(
            "book upload received ip=%s id=%s name=%s size=%s save=%.3fs",
            request.remote_addr,
            book_id,
            original_name,
            original_path.stat().st_size,
            save_seconds,
        )
        worker = threading.Thread(
            target=process_book_import_job,
            args=(job_id, book_id, original_path, original_name, safe_name, suffix, request.remote_addr),
            daemon=True,
        )
        worker.start()
        with BOOK_IMPORT_LOCK:
            return jsonify({"ok": True, "job": public_import_job(BOOK_IMPORT_JOBS[job_id])}), 202
    except Exception as exc:
        shutil.rmtree(target_dir, ignore_errors=True)
        update_import_job(job_id, status="error", message="导入失败", progress=100, error=str(exc))
        app.logger.warning("book upload failed before parsing ip=%s name=%s error=%s", request.remote_addr, original_name, exc)
        return jsonify({"error": str(exc)}), 400


@app.route("/api/books/<book_id>/search-index", methods=["POST"])
def api_book_search_index(book_id):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        directory = book_dir(book_id)
        if not book_record_path(book_id).exists():
            raise FileNotFoundError("书籍不存在")
        reader_search.start_index(directory, READER_DIR, lambda: read_book_record(book_id),
                                  search_chapter_paragraphs, app.logger)
        return jsonify({"ok": True}), 202
    except FileNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except (ValueError, OSError) as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/books/<book_id>/search")
def api_book_search(book_id):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        directory = book_dir(book_id)
        if not book_record_path(book_id).exists():
            raise FileNotFoundError("书籍不存在")
        query = request.args.get("q", "").strip()
        if not 2 <= len(query) <= 80 or "\x00" in query:
            raise ValueError("请输入 2–80 个字符")
        cursor = min(2**63 - 1, max(0, int(request.args.get("cursor", "0"))))
        if reader_search.ready(directory):
            result = reader_search.search(directory, query, cursor)
            if result is not None:
                if cursor and request.args.get("revision") != result["revision"]:
                    return jsonify({"error": "书籍内容已更新，请重新搜索"}), 409
                return jsonify(result)
        status_path = directory / "search-status.json"
        try:
            status = json.loads(status_path.read_text())
        except (FileNotFoundError, ValueError):
            status = None
        # A completed index can be stale after editing; request a rebuild.
        if not isinstance(status, dict) or status.get("status") == "ready":
            status = {"status": "waiting"}
        return jsonify(status), 202
    except FileNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except (ValueError, OSError) as exc:
        return jsonify({"error": str(exc)}), 400
    except sqlite3.Error:
        return jsonify({"error": "本次搜索用时过长，请输入更具体的关键词"}), 503


@app.route("/reader/books/<book_id>/edit")
def txt_editor_page(book_id):
    if not require_auth():
        return redirect(url_for("login"))
    try:
        book = read_book_record(book_id)
        if book.get("format") != "txt":
            return "全文编辑仅支持 TXT 书籍", 400
        return render_template("txt_editor.html", book_id=book_id)
    except (FileNotFoundError, ValueError):
        return "书籍不存在", 404


@app.route("/api/books/<book_id>/edit-lease", methods=["POST"])
@serialize_book_write
def api_txt_edit_lease(book_id):
    payload = request_json_object() if request.is_json else request.form
    token = payload.get("token", "")
    action = payload.get("action", "")
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{64}", token):
        return jsonify({"error": "编辑会话无效"}), 400
    if action == "acquire" and read_book_record(book_id).get("format") != "txt":
        return jsonify({"error": "全文编辑仅支持 TXT"}), 400
    lease = read_txt_edit_lease(book_id)
    own = bool(lease and secrets.compare_digest(lease["token"], token))
    path = book_dir(book_id) / ".editor-lease.json"
    if action == "release":
        if own:
            path.unlink(missing_ok=True)
        return jsonify({"ok": True})
    if action not in {"acquire", "renew"}:
        return jsonify({"error": "编辑会话操作无效"}), 400
    if (lease and not own) or (action == "renew" and not own):
        return editor_lock_error()
    write_json_atomic(path, {"token": token, "expires": time.time() + TXT_EDIT_LEASE_SECONDS})
    return jsonify({"ok": True, "expires_in": TXT_EDIT_LEASE_SECONDS})


def txt_editor_chapters(book):
    chapters = []
    for chapter in book.get("chapters", []):
        first_line = re.search(r"\S[^\r\n]*", chapter.get("text", ""))
        chapters.append({"title": chapter["title"], "anchor": first_line.group().strip() if first_line else ""})
    return chapters


def txt_backup_info(book_id):
    try:
        stamp = (book_dir(book_id) / ".source-before-edit").stat().st_mtime
        return {"has_backup": True, "backup_time": stamp}
    except FileNotFoundError:
        return {"has_backup": False, "backup_time": None}


@app.route("/api/books/<book_id>/text-backup", methods=["GET", "DELETE"])
@serialize_book_write
def api_book_text_backup(book_id):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        with READER_IO_LOCK:
            book = read_book_record(book_id)
            if book.get("format") != "txt":
                raise ValueError("全文编辑仅支持 TXT")
            if request.method == "DELETE":
                (book_dir(book_id) / ".source-before-edit").unlink(missing_ok=True)
                return jsonify({"ok": True, **txt_backup_info(book_id)})
            raw = (book_dir(book_id) / ".source-before-edit").read_bytes()
        if request.args.get("download") == "1":
            return send_file(BytesIO(raw), mimetype="text/plain", as_attachment=True,
                             download_name="book-before-edit.txt", max_age=0)
        text = decode_text_bytes(raw)
        return jsonify({"text": text, "chapters": txt_editor_chapters({"chapters": split_plain_chapters(text)}), **txt_backup_info(book_id)})
    except FileNotFoundError:
        return jsonify({"error": "没有可恢复的原文备份"}), 404
    except (ValueError, OSError) as exc:
        return jsonify({"error": str(exc)}), 400


def read_txt_edit_payload():
    if request.mimetype != TXT_DELTA_MIMETYPE:
        if request.headers.get("Content-Encoding", "identity").lower() != "identity":
            raise ValueError("不支持的正文传输编码")
        return request_json_object(), False
    if request.headers.get("Content-Encoding", "").lower() != "gzip":
        raise ValueError("差异上传必须使用 gzip 压缩")
    try:
        with gzip.GzipFile(fileobj=BytesIO(request.get_data()), mode="rb") as stream:
            raw = stream.read(MAX_TXT_DELTA_BYTES + 1)
        if len(raw) > MAX_TXT_DELTA_BYTES:
            raise ValueError("解压后的修改数据过大")
        payload = json.loads(raw)
    except (OSError, EOFError, zlib.error, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("修改数据损坏，请重新保存") from exc
    if not isinstance(payload, dict) or type(payload.get("version")) is not int or payload["version"] != 1:
        raise ValueError("不支持的差异格式")
    return payload, True


def apply_txt_delta(previous, payload):
    # Textareas normalize CRLF/CR to LF before editing. Offsets refer to UTF-8 bytes.
    base = decode_text_bytes(previous).replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
    size, ops = payload.get("size"), payload.get("ops")
    if type(size) is not int or not 0 < size <= MAX_BOOK_UPLOAD_BYTES:
        raise ValueError("正文大小无效或超过 50MB")
    if not isinstance(ops, list) or not 0 < len(ops) <= 500000:
        raise ValueError("修改片段数量无效")
    result = bytearray()
    for operation in ops:
        if not isinstance(operation, dict) or len(operation) != 1:
            raise ValueError("修改片段格式无效")
        if "copy" in operation:
            span = operation["copy"]
            if not isinstance(span, list) or len(span) != 2 or any(type(n) is not int for n in span):
                raise ValueError("原文引用无效")
            start, length = span
            if start < 0 or length <= 0 or start + length > len(base) or len(result) + length > size:
                raise ValueError("原文引用超出范围")
            result.extend(memoryview(base)[start:start + length])
        elif "insert" in operation:
            value = operation["insert"]
            if not isinstance(value, str) or len(value) > ((size - len(result) + 2) // 3) * 4:
                raise ValueError("新增文字超出范围")
            try:
                inserted = base64.b64decode(value, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise ValueError("新增文字编码无效") from exc
            if len(result) + len(inserted) > size:
                raise ValueError("新增文字超出范围")
            result.extend(inserted)
        else:
            raise ValueError("未知的修改片段")
    if len(result) != size:
        raise ValueError("还原后的正文大小不一致")
    try:
        return result.decode("utf-8")
    except UnicodeError as exc:
        raise ValueError("还原后的正文编码无效") from exc


@app.route("/api/books/<book_id>/text", methods=["GET", "PUT"])
@serialize_book_write
def api_book_text(book_id):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        if request.method == "GET":
            if not owns_txt_edit_lease(book_id):
                return editor_lock_error()
            book, path, raw, token = txt_source_snapshot(book_id)
            return jsonify({"title": book["title"], "text": decode_text_bytes(raw), "revision": token,
                            "max_chars": MAX_BOOK_UPLOAD_BYTES, "max_bytes": MAX_BOOK_UPLOAD_BYTES, "chapters": txt_editor_chapters(book),
                            **txt_backup_info(book_id),
                            "pending_parse": bool(book.get("txt_pending_parse"))})
        payload, is_delta = read_txt_edit_payload()
        parse = payload.get("parse", True)
        if type(parse) is not bool:
            raise ValueError("解析选项无效")
        # Serialize editors across workers; no API keys or runtime data enter the editor.
        directory = book_dir(book_id)
        if not directory.exists():
            raise FileNotFoundError("书籍不存在")
        with TTS_OFFLINE_JOB_LOCK, READER_IO_LOCK:
            if active_tts_offline_job_for_book(book_id):
                return jsonify({"error": "该书正在生成离线缓存，请等待任务完成后保存"}), 409
            book, source, previous, token = txt_source_snapshot(book_id)
            if payload.get("revision") != token:
                return jsonify({"error": "书籍已被其他页面修改，请先保留当前文字，再重新加载"}), 409
            text = (decode_text_bytes(previous) if payload.get("reparse_current") is True and not is_delta
                    else apply_txt_delta(previous, payload) if is_delta else payload.get("text"))
            if not isinstance(text, str) or not text.strip() or "\x00" in text:
                raise ValueError("正文不能为空或包含空字符")
            if len(text.encode("utf-8")) > MAX_BOOK_UPLOAD_BYTES:
                raise ValueError("正文超过 50MB，未保存任何修改")
            fd, name = tempfile.mkstemp(suffix=".txt", prefix=".editing-", dir=directory)
            os.close(fd)
            staged = Path(name)
            try:
                staged.write_text(text, encoding="utf-8")
                source_changed = text != decode_text_bytes(previous)
                updated = {**book, "updated_at": int(time.time())}
                if parse:
                    parsed = parse_book_file(staged, book.get("original_name") or source.name)
                    old_chapter = int((book.get("progress") or {}).get("chapter") or 0)
                    old_title = next((c.get("title") for i, c in enumerate(book["chapters"]) if i == old_chapter), "")
                    position = next((i for i, c in enumerate(parsed["chapters"]) if c["title"] == old_title),
                                    min(old_chapter, len(parsed["chapters"]) - 1))
                    updated.update({"chapters": parsed["chapters"], "lazy": False,
                                    "metadata_version": CHAPTER_CACHE_VERSION,
                                    "progress": {"chapter": max(0, position), "sentence": 0}})
                    updated.pop("txt_pending_parse", None)
                    if not book.get("author_manually_set"):
                        updated["author"] = parsed.get("author", "")
                elif source_changed:
                    updated["txt_pending_parse"] = True
                backup = directory / ".source-before-edit"
                old_backup_stat = backup.stat() if source_changed and backup.exists() else None
                old_backup = backup.read_bytes() if old_backup_stat else None
                try:
                    if source_changed:
                        write_private_bytes_atomic(backup, previous)
                    if parse:
                        delete_tts_offline_refs(book_id)
                        invalidate_book_search(updated)
                    os.replace(staged, source)
                    write_book_record(updated)
                    upsert_book_index(updated)
                except Exception:
                    write_private_bytes_atomic(source, previous)
                    write_book_record(book)
                    upsert_book_index(book)
                    write_private_text_atomic(directory / "search-revision", book.get("content_revision") or "original")
                    if source_changed:
                        if old_backup is None:
                            backup.unlink(missing_ok=True)
                        else:
                            write_private_bytes_atomic(backup, old_backup)
                            os.utime(backup, ns=(old_backup_stat.st_atime_ns, old_backup_stat.st_mtime_ns))
                    raise
                if parse:
                    shutil.rmtree(book_chapter_cache_dir(book_id), ignore_errors=True)
                    try:
                        book_tts_sentence_index_path(book_id).unlink(missing_ok=True)
                    except OSError:
                        app.logger.warning("stale sentence index cleanup failed book=%s", book_id)
                new_token = hashlib.sha256(source.read_bytes() + reader_search.revision(directory).encode()).hexdigest()
                app.logger.info("txt full text saved ip=%s book=%s", request.remote_addr, book_id)
                return jsonify({"ok": True, "book": book_summary(updated), "revision": new_token,
                                "chapters": txt_editor_chapters(updated), **txt_backup_info(book_id),
                                "pending_parse": bool(updated.get("txt_pending_parse")), "parsed": parse})
            finally:
                staged.unlink(missing_ok=True)
    except FileNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except (ValueError, OSError) as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/books/<book_id>")
@serialize_book_write
def api_book_detail(book_id):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        book = read_book_record(book_id)
        needs_metadata_refresh = (
            book.get("format") in {"epub", "pdf"}
            and book.get("metadata_version") != CHAPTER_CACHE_VERSION
        )
        if needs_metadata_refresh:
            with TTS_OFFLINE_JOB_LOCK:
                active = active_tts_offline_job_for_book(book_id)
                if active:
                    return jsonify({
                        "error": "该书正在生成离线缓存，请等待任务完成后重新打开",
                        "job": active,
                    }), 409
                book = refresh_book_chapter_metadata(book)
        if request.args.get("inspect") != "1" and not read_txt_edit_lease(book_id) and not book.get("txt_pending_parse"):
            now = int(time.time())
            book["last_opened_at"] = now
            book["updated_at"] = max(int(book.get("updated_at") or 0), now)
            write_book_progress(book_summary(book))
        return jsonify({"book": book_summary(book), "chapters": book_chapter_summaries(book)})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 404


@app.route("/api/books/<book_id>", methods=["PATCH"])
@serialize_book_write
def api_book_update(book_id):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    payload = request_json_object()
    has_title = "title" in payload
    has_author = "author" in payload
    if not has_title and not has_author and "library" not in payload:
        return jsonify({"error": "没有可更新的书籍信息"}), 400
    title = clean_display_text(payload.get("title"), 160) if has_title else ""
    author = clean_display_text(payload.get("author"), 120) if has_author else ""
    if has_title and not title:
        return jsonify({"error": "书名不能为空"}), 400
    try:
        with READER_IO_LOCK:
            book = read_book_record(book_id)
            if "library" in payload and not reader_annotations.update_library(book, payload):
                return jsonify(error="书籍信息已变化，请刷新后重新编辑"), 409
            if has_title:
                book["title"] = title
                book["title_manually_set"] = True
            if has_author:
                book["author"] = author
                book["author_manually_set"] = True
            book["updated_at"] = int(time.time())
            write_book_record(book)
            upsert_book_index(book)
        app.logger.info(
            "book metadata updated ip=%s id=%s fields=%s",
            request.remote_addr,
            book_id,
            ",".join(key for key, present in (("title", has_title), ("author", has_author), ("library", "library" in payload)) if present),
        )
        return jsonify({"ok": True, "book": book_summary(book)})
    except FileNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/books/<book_id>/reparse", methods=["POST"])
@serialize_book_write
def api_book_reparse(book_id):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        with TTS_OFFLINE_JOB_LOCK:
            active = active_tts_offline_job_for_book(book_id)
            if active:
                return jsonify({
                    "error": "该书正在生成离线缓存，请等待任务完成",
                    "job": active,
                }), 409
            book = reparse_book_record(book_id)
            delete_tts_offline_refs(book_id)
        app.logger.info("book reparsed ip=%s id=%s", request.remote_addr, book_id)
        return jsonify({"ok": True, "book": book_summary(book)})
    except FileNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception as exc:
        app.logger.warning("book reparse failed ip=%s id=%s error=%s", request.remote_addr, book_id, exc)
        return jsonify({"error": str(exc)}), 400


@app.route("/api/books/<book_id>/clear-toc", methods=["POST"])
@serialize_book_write
def api_book_clear_toc(book_id):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        with TTS_OFFLINE_JOB_LOCK:
            active = active_tts_offline_job_for_book(book_id)
            if active:
                return jsonify({
                    "error": "该书正在生成离线缓存，请等待任务完成",
                    "job": active,
                }), 409
            book = clear_txt_book_toc(book_id)
            delete_tts_offline_refs(book_id)
        app.logger.info("book toc cleared ip=%s id=%s", request.remote_addr, book_id)
        return jsonify({"ok": True, "book": book_summary(book)})
    except FileNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception as exc:
        app.logger.warning("book clear toc failed ip=%s id=%s error=%s", request.remote_addr, book_id, exc)
        return jsonify({"error": str(exc)}), 400


@app.route("/api/books/<book_id>/cover")
def api_book_cover(book_id):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        # Shelf thumbnails only need immutable fields, not a copy of every chapter.
        with READER_IO_LOCK:
            book = read_book_base(book_id)
            library = book.get("library")
            cover_name = book.get("cover_name", "")
        if isinstance(library, dict) and library.get("cover"):
            try:
                image = reader_records.decode_cover(library["cover"])
            except (ValueError, TypeError):
                pass  # A damaged custom thumbnail must not hide the original cover.
            else:
                return send_file(BytesIO(image), mimetype="image/jpeg")
        if not cover_name or Path(cover_name).name != cover_name:
            return jsonify({"error": "封面不存在"}), 404
        cover_path = book_dir(book_id) / cover_name
        if not cover_path.exists():
            return jsonify({"error": "封面不存在"}), 404
        return send_file(cover_path)
    except Exception as exc:
        return jsonify({"error": str(exc)}), 404


@app.route("/api/books/<book_id>/assets/<path:asset_path>")
def api_book_asset(book_id, asset_path):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        book = read_book_record(book_id)
        if book.get("format") != "epub":
            return jsonify({"error": "资源不存在"}), 404
        asset_path = posixpath.normpath(unquote(asset_path))
        if asset_path.startswith("../") or asset_path.startswith("/") or asset_path == "..":
            return jsonify({"error": "资源路径无效"}), 400
        suffix = Path(asset_path).suffix.lower()
        mime = {
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
            ".gif": "image/gif",
        }.get(suffix)
        if not mime:
            return jsonify({"error": "资源类型不支持"}), 400
        source_path = book_dir(book_id) / book.get("stored_name", "")
        with zipfile.ZipFile(source_path) as zf:
            info = zf.getinfo(asset_path)
            if info.file_size > 8 * 1024 * 1024:
                return jsonify({"error": "图片过大"}), 413
            return send_file(BytesIO(zf.read(asset_path)), mimetype=mime)
    except KeyError:
        return jsonify({"error": "资源不存在"}), 404
    except Exception as exc:
        return jsonify({"error": str(exc)}), 404


@app.route("/api/books/<book_id>/chapters/<int:chapter_index>")
def api_book_chapter(book_id, chapter_index):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        book = read_book_record(book_id)
        result = chapter_payload(book, chapter_index)
        apply_epub_display(book, chapter_index, result["chapter"])
        return jsonify(result)
    except FileNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/books/<book_id>/chapters/<int:chapter_index>/title", methods=["PATCH"])
@serialize_book_write
def api_txt_chapter_title_update(book_id, chapter_index):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    payload = request_json_object()
    try:
        book = update_txt_chapter_title(book_id, chapter_index, payload.get("title", ""))
        return jsonify({"ok": True, "book": book_summary(book)})
    except FileNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/books/<book_id>/chapters/<int:chapter_index>/title", methods=["DELETE"])
@serialize_book_write
def api_txt_chapter_title_delete(book_id, chapter_index):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    started = time.perf_counter()
    try:
        with TTS_OFFLINE_JOB_LOCK:
            active = active_tts_offline_job_for_book(book_id)
            if active:
                return jsonify({
                    "error": "该书正在生成离线缓存，请等待任务完成",
                    "job": active,
                }), 409
            book = delete_txt_chapter_title(book_id, chapter_index)
            cleanup_started = time.perf_counter()
            delete_tts_offline_refs(book_id)
            cleanup_seconds = time.perf_counter() - cleanup_started
        app.logger.info(
            "txt chapter title deleted ip=%s book=%s chapter=%s cleanup=%.3fs total=%.3fs",
            request.remote_addr,
            book_id,
            chapter_index,
            cleanup_seconds,
            time.perf_counter() - started,
        )
        return jsonify({
            "ok": True,
            "book": book_summary(book),
            "chapters": book_chapter_summaries(book),
        })
    except FileNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/books/<book_id>/chapters/<int:chapter_index>/lines")
def api_txt_chapter_lines(book_id, chapter_index):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        book, lines = txt_chapter_lines(book_id, chapter_index)
        return jsonify({"book": book_summary(book), "lines": lines})
    except FileNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/books/<book_id>/chapters/<int:chapter_index>/split", methods=["POST"])
@serialize_book_write
def api_txt_chapter_split(book_id, chapter_index):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    payload = request_json_object()
    started = time.perf_counter()
    try:
        line_index = int(payload.get("line_index", -1))
        with TTS_OFFLINE_JOB_LOCK:
            active = active_tts_offline_job_for_book(book_id)
            if active:
                return jsonify({
                    "error": "该书正在生成离线缓存，请等待任务完成",
                    "job": active,
                }), 409
            book = split_txt_chapter_at_line(book_id, chapter_index, line_index, payload.get("title", ""))
            cleanup_started = time.perf_counter()
            delete_tts_offline_refs(book_id)
            cleanup_seconds = time.perf_counter() - cleanup_started
        app.logger.info(
            "txt chapter title added ip=%s book=%s chapter=%s line=%s cleanup=%.3fs total=%.3fs",
            request.remote_addr,
            book_id,
            chapter_index,
            line_index,
            cleanup_seconds,
            time.perf_counter() - started,
        )
        return jsonify({
            "ok": True,
            "book": book_summary(book),
            "chapters": book_chapter_summaries(book),
        })
    except FileNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/books/<book_id>/note", methods=["GET", "PUT"])
@serialize_book_write
def api_book_note(book_id):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        # Restore swaps the book directory under this lock. A GET must not
        # mistake the interval between renames for a book without a note.
        with READER_IO_LOCK:
            read_book_summary(book_id)
            path = book_dir(book_id) / "note.json"
            try:
                note = json.loads(path.read_text(encoding="utf-8"))
                reader_records.validate_book_note(note)
            except FileNotFoundError:
                note = {"text": "", "revision": ""}
        if request.method == "PUT":
            data = request_json_object()
            if data.get("revision") != note["revision"]:
                return jsonify({"error": "其他设备已修改随手记", "note": note}), 409
            updated = {"text": data.get("text"), "revision": uuid.uuid4().hex}
            reader_records.validate_book_note(updated)
            if note["text"] != updated["text"]:
                write_json_atomic(path, updated)
                note = updated
        return jsonify(note)
    except FileNotFoundError:
        return jsonify({"error": "书籍不存在"}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except OSError:
        return jsonify({"error": "随手记读写失败，请稍后重试"}), 500


@app.route("/api/books/<book_id>/bookmarks", methods=["GET", "POST", "DELETE"])
@serialize_book_write
def api_book_bookmarks(book_id):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        book = read_book_summary(book_id)
        path = book_dir(book_id) / "bookmarks.json"
        try:
            bookmarks = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            bookmarks = []
        if not isinstance(bookmarks, list) or not all(isinstance(item, dict) for item in bookmarks):
            raise ValueError("书签文件无效，请从备份恢复")
        duplicate = False
        if request.method == "DELETE":
            bookmark_id = request_json_object().get("id")
            bookmarks = [item for item in bookmarks if item.get("id") != bookmark_id]
            write_json_atomic(path, bookmarks)
        elif request.method == "POST":
            payload = request_json_object()
            if payload.get("content_revision") != book.get("content_revision", ""):
                return jsonify({"error": "正文已更新，请重新打开本书后添加书签"}), 409
            chapter, sentence = payload.get("chapter"), payload.get("sentence")
            if type(chapter) is not int or type(sentence) is not int or chapter < 0 or sentence < 0:
                raise ValueError("书签位置无效")
            duplicate = any(item.get("content_revision") == book.get("content_revision", "")
                            and item.get("chapter") == chapter and item.get("sentence") == sentence for item in bookmarks)
            if not duplicate:
                if len(bookmarks) >= 200:
                    raise ValueError("每本书最多保存 200 个书签，请先删除不需要的书签")
                detail = chapter_payload(read_book_record(book_id), chapter, include_book=False)["chapter"]
                sentences = [entry for paragraph in detail["paragraphs"] for entry in paragraph.get("sentences", [])]
                if sentence >= len(sentences):
                    raise ValueError("书签位置无效")
                bookmarks.insert(0, {"id": uuid.uuid4().hex, "chapter": chapter, "sentence": sentence,
                                     "title": detail["title"], "quote": sentences[sentence]["text"][:240],
                                     "content_revision": book.get("content_revision", ""), "created_at": int(time.time())})
                write_json_atomic(path, bookmarks)
        return jsonify({"duplicate": duplicate, "bookmarks": [{**item, "stale": item.get("content_revision") != book.get("content_revision", "")}
                                      for item in bookmarks]})
    except FileNotFoundError:
        return jsonify({"error": "书籍不存在"}), 404
    except (ValueError, IndexError) as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/books/<book_id>/progress", methods=["PUT"])
@serialize_book_write
def api_book_progress(book_id):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    payload = request_json_object()
    try:
        with READER_IO_LOCK:
            book = read_book_summary(book_id)
            if "content_revision" in payload and payload["content_revision"] != book.get("content_revision", ""):
                return jsonify({"error": "书籍正文或目录已更新，请重新打开本书", "code": "content_changed"}), 409
            version = payload.get("progress_version")
            writer = payload.get("progress_writer")
            sequence = payload.get("progress_sequence")
            if (type(version) is not int or version < 0 or type(sequence) is not int or sequence < 1
                    or not isinstance(writer, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", writer)):
                return jsonify({"error": "请刷新页面后继续同步阅读进度", "code": "progress_conflict"}), 409
            current_version = book.get("progress_version", 0)
            same_writer = writer == book.get("progress_writer")
            if same_writer and sequence <= book.get("progress_sequence", 0):
                return jsonify({"ok": True, "stale": True, "book": book})
            if not same_writer and version != current_version:
                return jsonify({"error": "其他页面已更新进度，请重新打开本书后继续同步",
                                "code": "progress_conflict", "book": book}), 409
            chapter = int(payload.get("chapter", 0))
            sentence = int(payload.get("sentence", 0))
            chapter = max(0, min(chapter, max(book["chapter_count"] - 1, 0)))
            sentence = max(0, sentence)
            now = int(time.time())
            book["progress"] = {"chapter": chapter, "sentence": sentence}
            if "percent" in payload:
                percent = payload["percent"]
                if type(percent) not in (int, float) or not 0 <= percent <= 100:
                    raise ValueError("阅读进度无效")
                book["progress"]["percent"] = round(percent, 1)
            book["updated_at"] = now
            book["last_opened_at"] = now
            book["progress_version"] = current_version + 1
            book["progress_writer"] = writer
            book["progress_sequence"] = sequence
            write_book_progress(book)
        return jsonify({"ok": True, "book": book})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/books/<book_id>", methods=["DELETE"])
@serialize_book_write
def api_book_delete(book_id):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        target_dir = book_dir(book_id)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    started = time.perf_counter()
    with TTS_OFFLINE_JOB_LOCK:
        active = active_tts_offline_job_for_book(book_id)
        if active:
            return jsonify({
                "error": "该书正在生成离线缓存，请等待任务完成",
                "job": active,
            }), 409
        with READER_IO_LOCK:
            if not target_dir.exists():
                return jsonify({"error": "书籍不存在"}), 404
            cleanup_started = time.perf_counter()
            removed = delete_tts_offline_refs(book_id, delete_files=True)
            cleanup_seconds = time.perf_counter() - cleanup_started
            shutil.rmtree(target_dir)
            forget_book_record(book_id)
            remove_from_book_index(book_id)
    app.logger.info(
        "book deleted ip=%s id=%s refs=%s packs=%s cleanup=%.3fs total=%.3fs",
        request.remote_addr,
        book_id,
        removed["entries"],
        removed["pack_entries"],
        cleanup_seconds,
        time.perf_counter() - started,
    )
    return jsonify({"ok": True})


@app.route("/api/bootstrap")
def bootstrap():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    config = load_config()
    engines = [
        {"id": key, "name": label, "enabled": config.get(key, {}).get("enabled", False)}
        for key, label in ENGINES.items()
    ]
    return jsonify({"languages": LANGUAGES, "engines": engines, "config": public_config(config)})


@app.route("/api/config", methods=["PUT"])
def api_config():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        config = load_config()
        payload = request_json_object()
        if "app_password" in payload:
            raise ValueError("访问密码只能通过设置页的专用接口修改")
        updated = update_nested_config(config, payload)
        with TRANSLATION_CACHE_LOCK:
            save_config(updated)
            prune_translation_cache()
        app.logger.info("config updated ip=%s", request.remote_addr)
        return jsonify({"ok": True, "config": public_config(updated)})
    except Exception as exc:
        app.logger.warning("config update failed ip=%s error=%s", request.remote_addr, exc)
        return jsonify({"error": str(exc)}), 400


@app.route("/api/security/clients/<client_ref>", methods=["DELETE"])
def api_logout_client(client_ref):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    if not re.fullmatch(r"[0-9a-f]{32}", client_ref):
        return jsonify({"error": "客户端标识无效"}), 400
    with security_transaction() as state:
        password = load_config()["app_password"]
        if not security_session_matches(password, state):
            return jsonify({"error": "登录状态已更新，请重新登录"}), 401
        version = authentication_version(password, state)
        selected = next((key for key in active_login_clients(state, version)
                         if secrets.compare_digest(public_client_id(key), client_ref)), None)
        current = selected is not None and selected == session.get("client_id")
        if selected is not None:
            revoke_login_client(state, selected, version)
            app.logger.info("client signed out ip=%s current=%s", client_ip(), current)
        if current:
            session.clear()
            return jsonify({"ok": True, "signed_out_current": True})
        return jsonify({"ok": True, "signed_out_current": False, **public_security_state(state)})


@app.route("/api/security/client-location")
def api_client_location():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    state = read_security_state()
    version = authentication_version(load_config()["app_password"], state)
    ip = request.args.get("ip", "")
    if ip not in {value.get("ip") for value in active_login_clients(state, version).values()}:
        return jsonify({"error": "登录设备不存在"}), 404
    return jsonify({"ip": ip, "location": client_ip_location(ip)})


@app.route("/api/security/passkeys/reauthenticate", methods=["POST"])
def api_passkey_reauthenticate():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        passkey_origin()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    payload = request_json_object()
    with security_transaction() as state:
        password = load_config()["app_password"]
        if not security_session_matches(password, state):
            return jsonify({"error": "登录状态已更新，请重新登录"}), 401
        method = payload.get("method")
        if (not isinstance(method, str) or method not in {"password", "code"}
                or (method == "code" and not state.get("enabled"))):
            return jsonify({"error": "请选择有效的验证方式"}), 400
        if (retry_after := security_retry_after(state, method == "code")):
            return security_limit_response(retry_after)
        valid = (password_matches(payload.get("current_password"), password) if method == "password"
                 else verify_second_factor(state, payload.get("code")))
        if not valid:
            security_failure(state, method == "code")
            return jsonify({"error": "当前密码不正确" if method == "password" else "验证码无效或已使用"}), 403
        session["passkey_verification"] = {
            "version": authentication_version(password, state), "client_id": session["client_id"],
            "host": request.host, "expires": time.time() + PASSKEY_VERIFICATION_SECONDS,
        }
        security_success(state)
        return jsonify({"ok": True, **public_security_state(state)})


@app.route("/api/security/passkeys/register/<step>", methods=["POST"])
def api_passkey_register(step):
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    if step not in {"options", "verify", "diagnostic"}:
        return jsonify({"error": "未知的验证步骤"}), 404
    try:
        origin, rp_id = passkey_origin()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    payload = request_json_object()
    with security_transaction() as state:
        password = load_config()["app_password"]
        if not security_session_matches(password, state):
            return jsonify({"error": "登录状态已更新，请重新登录"}), 401
        keys = state.setdefault("passkeys", {})
        if len(keys) >= PASSKEY_LIMIT:
            return jsonify({"error": f"最多保存 {PASSKEY_LIMIT} 个通行密钥，请先删除不再使用的密钥"}), 409
        verified_until = passkey_verification_until(state, password)
        if not verified_until:
            return jsonify({"error": "请重新验证身份", "code": "passkey_reauth_required"}), 403
        if step == "diagnostic":
            # One browser failure per issued challenge; never accept raw messages
            # or credential data into logs, and do not consume a retryable challenge.
            error = payload.get("error")
            if not isinstance(error, str) or error not in {
                "NotAllowedError", "AbortError", "InvalidStateError", "SecurityError",
                "NotSupportedError", "ConstraintError", "UnknownError", "NotReadableError",
                "DataError", "TypeError", "Error",
            }:
                return jsonify({"error": "无效的错误类型"}), 400
            pending = state.get("passkey_challenges", {}).get(session.get("passkey_challenge_id"))
            if (pending and pending["kind"] == "register" and pending["expires"] > time.time()
                    and not pending.get("diagnostic_logged")):
                pending["diagnostic_logged"] = True
                browser, platform = describe_login_client(request.headers.get("User-Agent", "")[:512])
                app.logger.warning("passkey registration failed stage=browser error=%s browser=%s platform=%s ip=%s",
                                   error, browser, platform, client_ip())
            return jsonify({"ok": True})
        if step == "options":
            try:
                pending = new_passkey_challenge(state, password, "register", origin, rp_id,
                                                expires=verified_until)
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 429
            user_id = state.setdefault("passkey_user_id", bytes_to_base64url(secrets.token_bytes(32)))
            options = generate_registration_options(
                rp_id=rp_id, rp_name="Trans", user_id=base64url_to_bytes(user_id),
                user_name="Trans", user_display_name="Trans",
                challenge=base64url_to_bytes(pending["challenge"]), timeout=60000,
                supported_pub_key_algs=PASSKEY_REGISTRATION_ALGORITHMS,
                authenticator_selection=AuthenticatorSelectionCriteria(
                    resident_key=ResidentKeyRequirement.REQUIRED, require_resident_key=True,
                    user_verification=UserVerificationRequirement.REQUIRED,
                ),
                exclude_credentials=[PublicKeyCredentialDescriptor(
                                         id=base64url_to_bytes(key),
                                         transports=passkey_transports(value.get("transports")))
                                     for key, value in keys.items() if value["rp_id"] == rp_id],
            )
            result = json.loads(options_to_json(options))
            # Request credential properties without relaxing resident-key or UV requirements.
            result["extensions"] = {"credProps": True}
            return jsonify(result)
        name = payload.get("name")
        if not isinstance(name, str) or not 1 <= len(clean_display_text(name, 64).strip()) <= 64 or len(name) > 64:
            return jsonify({"error": "请填写 1～64 字的名称"}), 400
        if (retry_after := security_retry_after(state, True)):
            return security_limit_response(retry_after)
        stage = "challenge"
        try:
            pending = consume_passkey_challenge(state, password, "register", origin, rp_id)
            stage = "verification"
            credential = passkey_credential(payload)
            verified = verify_registration_response(
                credential=credential,
                expected_challenge=base64url_to_bytes(pending["challenge"]),
                expected_rp_id=rp_id, expected_origin=origin, require_user_verification=True,
                supported_pub_key_algs=PASSKEY_REGISTRATION_ALGORITHMS,
            )
            if not 1 <= len(verified.credential_id) <= 1023:
                raise ValueError("通行密钥标识长度无效")
        except (WebAuthnException, ValueError, TypeError, KeyError, AttributeError) as exc:
            browser, platform = describe_login_client(request.headers.get("User-Agent", "")[:512])
            app.logger.warning("passkey registration failed stage=%s error=%s browser=%s platform=%s ip=%s",
                               stage, type(exc).__name__, browser, platform, client_ip())
            security_failure(state, True)
            return jsonify({"error": "通行密钥绑定失败，请重新开始"}), 400
        credential_id = bytes_to_base64url(verified.credential_id)
        if credential_id in keys:
            return jsonify({"error": "此通行密钥已绑定"}), 409
        keys[credential_id] = {
            "name": clean_display_text(name, 64).strip(), "rp_id": rp_id, "origin": origin,
            "public_key": bytes_to_base64url(verified.credential_public_key),
            "sign_count": verified.sign_count, "device_type": verified.credential_device_type.value,
            "backed_up": verified.credential_backed_up,
            "created_at": time.time(), "last_used_at": None,
        }
        transports = passkey_transports(credential["response"].get("transports"))
        if transports:
            keys[credential_id]["transports"] = [item.value for item in transports]
        app.logger.info("passkey registered ip=%s", client_ip())
        security_success(state)
        return jsonify({"ok": True, **public_security_state(state)})


@app.route("/api/security/passkeys/delete", methods=["POST"])
def api_passkey_delete():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    payload = request_json_object()
    credential_id = payload.get("id")
    if not isinstance(credential_id, str) or len(credential_id) > 2048:
        return jsonify({"error": "通行密钥标识无效"}), 400
    with security_transaction() as state:
        password = load_config()["app_password"]
        if not security_session_matches(password, state):
            return jsonify({"error": "登录状态已更新，请重新登录"}), 401
        if credential_id not in state.get("passkeys", {}):
            return jsonify({"error": "通行密钥已不存在，请重新打开设置"}), 404
        del state["passkeys"][credential_id]
        app.logger.info("passkey deleted ip=%s", client_ip())
        return jsonify({"ok": True, **public_security_state(state)})


@app.route("/api/security", methods=["GET", "POST"])
def api_security():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    if request.method == "GET":
        state = read_security_state()
        return jsonify(public_security_state(state))
    payload = request_json_object()
    action = payload.get("action")
    if not isinstance(action, str) or action not in {"setup", "enable", "disable", "recovery"}:
        return jsonify({"error": "未知的安全设置操作"}), 400
    with security_transaction() as state:
        password = load_config()["app_password"]
        if not security_session_matches(password, state):
            return jsonify({"error": "登录状态已更新，请重新登录"}), 401
        if action in {"setup", "enable"} and state.get("enabled"):
            return jsonify({"error": "双重验证已启用；更换验证器请先关闭，再重新绑定"}), 409
        if action in {"disable", "recovery"} and not state.get("enabled"):
            return jsonify({"error": "双重验证尚未启用"}), 409
        error = security_reauthenticate(state, password, payload)
        if error:
            return error
        if action == "setup":
            setup_id = secrets.token_urlsafe(32)
            secret = pyotp.random_base32()
            state["setup"] = {"id": setup_id, "secret": secret, "expires": time.time() + 600,
                              "version": authentication_version(password, state)}
            session["security_setup_id"] = setup_id
            uri = pyotp.TOTP(secret).provisioning_uri(name=request.host, issuer_name="Trans")
            qr = BytesIO()
            segno.make_qr(uri).save(qr, kind="png", scale=5, border=4)
            return jsonify({"secret": secret, "qr": "data:image/png;base64," + base64.b64encode(qr.getvalue()).decode("ascii")})
        if action == "enable":
            setup = state.get("setup", {})
            if (not setup or setup.get("id") != session.get("security_setup_id")
                    or setup.get("expires", 0) < time.time()
                    or setup.get("version") != authentication_version(password, state)):
                return jsonify({"error": "绑定已过期，请重新开始绑定"}), 409
            candidate = {"secret": setup["secret"]}
            if (retry_after := security_retry_after(state, True)):
                return security_limit_response(retry_after)
            if not verify_second_factor(candidate, payload.get("code"), recovery=False):
                security_failure(state, True)
                return jsonify({"error": "验证码不正确，请检查验证器及设备时间"}), 403
            state.update(candidate)
            state["enabled"] = True
            codes = new_recovery_codes(state)
        elif action == "recovery":
            codes = new_recovery_codes(state)
        else:
            codes = []
            for key in ("secret", "last_step", "recovery_hashes"):
                state.pop(key, None)
            state["enabled"] = False
        state.pop("setup", None)
        state.pop("logins", None)
        state["revision"] = secrets.token_hex(16)
        security_success(state)
        authenticated_session(password, state)
        app.logger.info("security settings updated action=%s ip=%s", action, client_ip())
        return jsonify({"ok": True, **public_security_state(state), "recovery_codes": codes})


@app.route("/api/password", methods=["PUT"])
def api_password():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    payload = request_json_object()
    new_password = payload.get("new_password")
    if not isinstance(new_password, str):
        return jsonify({"error": "请输入新的访问密码"}), 400
    new_password = clean_single_line_value(new_password)
    if not 12 <= len(new_password) <= 256 or new_password.lower() in UNSAFE_APP_PASSWORDS:
        return jsonify({"error": "访问密码至少需要 12 位，且不能使用示例或常见弱密码"}), 400
    with security_transaction() as state:
        config = load_config()
        password = config["app_password"]
        if not security_session_matches(password, state):
            return jsonify({"error": "登录状态已更新，请重新登录"}), 401
        if password_matches(new_password, password):
            return jsonify({"error": "新密码不能与当前密码相同"}), 400
        error = security_reauthenticate(state, password, payload)
        if error:
            return error
        update_app_password(config, new_password)
        security_success(state)
        state["revision"] = secrets.token_hex(16)
        state.pop("setup", None)
        state.pop("logins", None)
        recovery_until = session.get("recovery_verified_until", 0)
        authenticated_session(new_password, state)
        if recovery_until > time.time():
            session["recovery_verified_until"] = recovery_until
        app.logger.info("access password updated ip=%s", client_ip())
        return jsonify({"ok": True, **public_security_state(state)})


@app.route("/api/ready")
def api_ready():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    # No cache scan or upstream request: only identify the responding process.
    return jsonify({"pid": os.getpid(), "started": PROCESS_START_TIME})


@app.route("/api/status")
def api_status():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    started = time.perf_counter()
    result = system_status()
    with SERVICE_READY_LOCK:
        first_ready = not SERVICE_READY_STATE["logged"]
        if first_ready:
            SERVICE_READY_STATE["logged"] = True
    if first_ready:
        app.logger.info(
            "service ready pid=%s uptime=%.3fs status_elapsed=%.3fs",
            os.getpid(),
            time.time() - PROCESS_START_TIME,
            time.perf_counter() - started,
        )
    return jsonify(result)


@app.route("/api/logs")
def api_logs():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    try:
        offset = int(request.args.get("offset", "0"))
        if not 0 <= offset <= 2**63 - 1:
            raise ValueError
    except (ValueError, TypeError):
        return jsonify({"error": "日志位置无效"}), 400
    try:
        # Only the current application log is exposed; no client-supplied path.
        with (LOG_DIR / "app.log").open("rb") as stream:
            stat = os.fstat(stream.fileno())
            file_id = f"{stat.st_dev:x}:{stat.st_ino:x}"
            reset = request.args.get("file") != file_id or offset > stat.st_size
            if reset:
                offset = 0
            if request.args.get("tail") == "1":
                offset = stat.st_size
            stream.seek(offset)
            data = stream.read(64 * 1024)
            # Leave a split UTF-8 character for the next read, including when
            # the writer has only written part of the final character so far.
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            text = decoder.decode(data, final=False)
            pending, _ = decoder.getstate()
            return jsonify({"file": file_id, "offset": offset + len(data) - len(pending),
                            "text": text, "reset": reset,
                            "more": offset + len(data) < stat.st_size, "missing": False})
    except FileNotFoundError:
        return jsonify({"file": "", "offset": 0, "text": "", "reset": True,
                        "more": False, "missing": True})
    except OSError:
        return jsonify({"error": "暂时无法读取日志"}), 503


@app.route("/api/cache", methods=["GET", "DELETE"])
def api_cache_clear():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    if request.method == "GET":
        return jsonify({"entries": translation_cache_entries(), "limit": translation_cache_limit(), "persistent": True})
    try:
        count = clear_translation_cache()
    except sqlite3.Error as exc:
        app.logger.error("deepseek cache clear failed ip=%s error=%s", request.remote_addr, exc)
        return jsonify({"error": "缓存清空失败"}), 500
    app.logger.info("cache cleared ip=%s entries=%s", request.remote_addr, count)
    return jsonify({"ok": True, "cleared": count, "entries": 0, "limit": translation_cache_limit(), "persistent": True})


@app.route("/api/restart", methods=["POST"])
def api_restart():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    if running_under_gunicorn() and PROCESS_IMPORT_PID != os.getpid():
        return jsonify({"error": "Gunicorn 预加载模式请通过进程管理器重启，或关闭 --preload 后使用此按钮"}), 409
    if os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        return jsonify({"error": "调试自动重载模式请通过启动终端重启服务"}), 409
    now = time.time()
    if now - RESTART_STATE["time"] < RESTART_COOLDOWN_SECONDS:
        return jsonify({"error": "重启操作过于频繁，请稍后再试"}), 429
    RESTART_STATE["time"] = now
    app.logger.warning("restart requested ip=%s", request.remote_addr)
    restart_process_later()
    return jsonify({"ok": True, "message": "服务正在重启", "pid": os.getpid(), "started": PROCESS_START_TIME})


@app.route("/api/deepseek/balance")
def api_deepseek_balance():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    config = load_config()
    try:
        balance = fetch_deepseek_balance(config)
        return jsonify({"ok": True, "balance": balance})
    except Exception as exc:
        app.logger.warning("deepseek balance failed ip=%s error=%s", request.remote_addr, exc)
        return jsonify({"error": str(exc)}), 502


@app.route("/api/translate", methods=["POST"])
def api_translate():
    if not require_auth():
        return jsonify({"error": "unauthorized"}), 401
    payload = request_json_object()
    text = payload.get("text", "")
    if not isinstance(text, str):
        return jsonify({"error": "翻译文本必须是字符串"}), 400
    text = text.strip()
    source = payload.get("source", "auto")
    target = payload.get("target", "en")
    # Keep empty-string defaults, but reject malformed JSON values before
    # they can accidentally trigger a translation with default languages.
    source = "auto" if source == "" or source is None else source
    target = "en" if target == "" or target is None else target
    engine = payload.get("engine")
    if not isinstance(engine, str) or engine not in ENGINES:
        return jsonify({"error": "翻译引擎无效"}), 400
    if not text:
        return jsonify({"error": "请输入要翻译的文本"}), 400
    if len(text) > MAX_TRANSLATE_CHARS:
        return jsonify({"error": f"单次翻译最多 {MAX_TRANSLATE_CHARS} 字符"}), 400
    if (not isinstance(source, str) or not isinstance(target, str)
            or source not in LANGUAGE_CODES or target not in LANGUAGE_CODES or target == "auto"):
        return jsonify({"error": "语言参数无效"}), 400
    config = load_config()
    if not config[engine].get("enabled"):
        return jsonify({"error": f"{ENGINES[engine]} 未启用"}), 400
    try:
        if engine == "google":
            translated, detected_source = translate_google(text, source, target, config)
            app.logger.info(
                "google translate ok ip=%s chars=%s target=%s",
                request.remote_addr,
                len(text),
                target,
            )
            return jsonify({"text": translated, "detectedSource": detected_source})
        translated, cached = translate_deepseek(text, source, target, config)
        app.logger.info(
            "deepseek translate ok ip=%s chars=%s target=%s cached=%s",
            request.remote_addr,
            len(text),
            target,
            cached,
        )
        return jsonify({"text": translated, "cached": cached})
    except Exception as exc:
        app.logger.warning("%s translate failed ip=%s error=%s", engine, request.remote_addr, exc)
        return jsonify({"error": str(exc)}), 502


reader_backup.install(app, sys.modules[__name__])
reader_annotations.install(app, sys.modules[__name__])
reader_health.install(app, sys.modules[__name__])
pdf_translation.install(app, BASE_DIR / "pdf_data", require_auth, load_config, LANGUAGES)


if __name__ == "__main__":
    host = clean_single_line_value(os.getenv("HOST", "127.0.0.1")) or "127.0.0.1"
    port = int(os.getenv("PORT", "31000"))
    if port < 1 or port > 65535:
        raise RuntimeError("PORT 必须在 1 到 65535 之间")
    app.logger.info("service process starting pid=%s host=%s port=%s", os.getpid(), host, port)
    try:
        validate_runtime_security()
        app.run(host=host, port=port)
    except Exception:
        app.logger.exception("service process startup failed pid=%s", os.getpid())
        raise
