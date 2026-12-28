import codecs
import copy
import fcntl
import gzip
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import os
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from collections import OrderedDict
from concurrent.futures import Future
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
from functools import lru_cache, wraps
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlparse

import pyotp
import requests
from flask import (
    Flask, has_request_context, jsonify, redirect, render_template, request, session, url_for,
)
from webauthn import base64url_to_bytes
from webauthn.helpers import bytes_to_base64url
from webauthn.helpers.cose import COSEAlgorithmIdentifier
from webauthn.helpers.structs import AuthenticatorTransport
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge

import account_api
import pdf_translation
import reader_annotations
import reader_chat_api
import reader_api
import reader_backup
import reader_health
import reader_pdf
import reader_records
import reader_search
import reader_tts_api
from app_files import (
    BASE_DIR, CONFIG_DIR, CONFIG_FILE, LOG_DIR, MIMO_BALANCE_STATE_FILE, READER_BOOK_DIR, READER_DIR,
    READER_INDEX_FILE, SECRET_KEY_FILE, SECURITY_FILE, SERVICE_CONFIG_EXAMPLE_FILE, SERVICE_CONFIG_FILE,
    TRANSLATION_CACHE_DB, TTS_CACHE_DIR, TTS_OFFLINE_DB, VERSION_FILE, ensure_private_directory,
    write_json_atomic, write_private_bytes_atomic, write_private_text_atomic,
)
from reader_epub_parser import (
    epub_document_chapters, extract_html_content_blocks, parse_epub_chapter_content, parse_epub_layout,
    parse_epub_spine,
)
from reader_offline import OfflineAudio, TTS_OFFLINE_JOB_LOCK, active_tts_offline_job_for_book
from reader_store import (
    CHAPTER_CACHE_VERSION, READER_IO_LOCK, book_chapter_cache_dir, book_chapter_cache_path, book_dir,
    book_file_signature, book_record_memory_size, book_record_path, book_summary,
    book_tts_sentence_index_path, chapter_parse_lock, forget_book_record, load_book_index,
    load_book_index_or_rebuild, read_book_record, read_book_summary, save_book_index,
    write_book_progress, write_book_record,
)
from reader_synthesis import SpeechSynthesis
from reader_text import (
    MAX_BOOK_TEXT_CHARS, MAX_BOOK_UPLOAD_BYTES, chapter_title_from_text, clean_display_text,
    decode_text_bytes, fallback_display_paragraphs, is_plain_chapter_title, normalize_book_text,
    parse_txt_book, split_sentences,
)
from reader_tts_cache import AudioCache
from reader_tts_stats import AudioStatistics, book_audio_sentence_counts
from reader_tts_store import (
    TTS_AUDIO_FORMATS, TTS_OFFLINE_LOCK, TTS_SENTENCE_INDEX_LOCKS, TTS_SENTENCE_INDEX_VERSION,
    clean_tts_text, load_tts_sentence_index, open_tts_offline_db, save_tts_offline_ref, tts_cache_key,
    tts_cache_key_lock, tts_cache_path, tts_offline_profile_key, tts_sentence_index_book_key,
    tts_sentence_index_chapter_key, valid_tts_offline_sentence_indexes,
)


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
    BASE_DIR / "account_api.py",
    BASE_DIR / "app_files.py",
    BASE_DIR / "reader_api.py",
    BASE_DIR / "reader_audio.py",
    BASE_DIR / "reader_epub_parser.py",
    BASE_DIR / "reader_offline.py",
    BASE_DIR / "reader_store.py",
    BASE_DIR / "reader_synthesis.py",
    BASE_DIR / "reader_text.py",
    BASE_DIR / "reader_tts_api.py",
    BASE_DIR / "reader_tts_cache.py",
    BASE_DIR / "reader_tts_stats.py",
    BASE_DIR / "reader_tts_store.py",
    BASE_DIR / "reader_search.py",
    BASE_DIR / "reader_pdf.py",
    BASE_DIR / "reader_epub.py",
    BASE_DIR / "reader_backup.py",
    BASE_DIR / "reader_records.py",
    BASE_DIR / "reader_annotations.py",
    BASE_DIR / "reader_chat_api.py",
    BASE_DIR / "reader_chat_store.py",
    BASE_DIR / "reader_chat_context.py",
    BASE_DIR / "reader_chat_provider.py",
    BASE_DIR / "reader_chat_web.py",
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
    BASE_DIR / "templates" / "_reader_styles.html",
    BASE_DIR / "templates" / "_reader_chat.html",
    BASE_DIR / "static" / "reader-panel.js",
    BASE_DIR / "static" / "reader-chat.js",
    BASE_DIR / "static" / "reader-chat.css",
    BASE_DIR / "static" / "reader-content.css",
    BASE_DIR / "static" / "reader-dialogs.css",
    BASE_DIR / "static" / "reader-settings.css",
    BASE_DIR / "static" / "reader-responsive.css",
    BASE_DIR / "static" / "reader-layout.css",
    BASE_DIR / "static" / "reader-local-audio.js",
    BASE_DIR / "static" / "reader-shelf.js",
    BASE_DIR / "static" / "reader-statistics.js",
    BASE_DIR / "static" / "reader-toc.js",
    BASE_DIR / "static" / "reader-chapter.js",
    BASE_DIR / "static" / "reader-playback.js",
    BASE_DIR / "static" / "reader-fonts.js",
    BASE_DIR / "static" / "reader-offline.js",
    BASE_DIR / "static" / "reader-voices.js",
    BASE_DIR / "static" / "reader.css",
    BASE_DIR / "static" / "theme.js",
    BASE_DIR / "templates" / "_theme_toggle.html",
    BASE_DIR / "static" / "reader.js",
    BASE_DIR / "static" / "reader-pages.js",
    BASE_DIR / "static" / "reader-stream.js",
    BASE_DIR / "static" / "reader-audio.js",
    BASE_DIR / "static" / "reader-library.js",
    BASE_DIR / "static" / "reader-selection.js",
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
DEFAULT_CACHE_LIMIT = 5000
MAX_CACHE_LIMIT = 100000
CACHE_MAX_TEXT_CHARS = 12000
MAX_TRANSLATE_CHARS = 20000
DEEPSEEK_TRANSLATION_PROMPT_VERSION = 4
DEEPSEEK_BATCH_MAX_CHARS = 5000
DEEPSEEK_BATCH_MAX_SEGMENTS = 30
DEEPSEEK_BATCH_FALLBACK_LIMIT = 3
# JSON can encode each source byte as a six-byte Unicode escape.
MAX_TXT_EDIT_REQUEST_BYTES = MAX_BOOK_UPLOAD_BYTES * 6 + 64 * 1024
MAX_TXT_DELTA_BYTES = MAX_BOOK_UPLOAD_BYTES * 2 + 1024 * 1024
TXT_DELTA_MIMETYPE = "application/vnd.trans.txt-delta+json"
MAX_PDF_PAGES = 5_000
MAX_JSON_REQUEST_BYTES = 256 * 1024
OFFICIAL_DEEPSEEK_HOSTS = {"api.deepseek.com"}
OFFICIAL_MIMO_TTS_HOSTS = {"api.xiaomimimo.com"}
MIMO_BALANCE_URL = "https://api.xiaomimimo.com/v1/platform/balance"
BALANCE_TTL = 15 * 60
BALANCE_RETRY_INTERVAL = 15
RESTART_COOLDOWN_SECONDS = 30
DEEPSEEK_BALANCE_CACHE = {"key_id": None, "attempt_time": 0.0, "data": None}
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
CONFIG_IO_LOCK = threading.RLock()
DEEPSEEK_BALANCE_LOCK = threading.Lock()
MIMO_BALANCE_LOCK = threading.Lock()
TRANSLATION_CACHE_LOCK = threading.RLock()
TRANSLATION_PENDING_LOCK = threading.Lock()
TRANSLATION_PENDING = {}
MAX_ACTIVE_BOOK_IMPORTS = 2
BOOK_IMPORT_JOB_RETENTION_SECONDS = 3600
BOOK_IMPORT_JOBS = OrderedDict()
BOOK_IMPORT_LOCK = threading.RLock()
LOGIN_FAILURE_WINDOW_SECONDS = 5 * 60
LOGIN_FAILURE_LIMIT = 8
LOGIN_FAILURE_MAX_IPS = 1000
LOGIN_COOLDOWN_SECONDS = (60, 180, 300)
LOGIN_COOLDOWN_RESET_SECONDS = 30 * 60
UNSAFE_APP_PASSWORDS = {"", "changeme", "password", "admin", "123456", "replace-with-a-strong-password"}
UNSAFE_SECRET_KEYS = {"", "replace-with-a-long-random-string", "changeme", "secret"}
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
    # apply_env and the settings forms mutate their result, even on first use.
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(merged.get(key), dict):
            if isinstance(value, dict):
                merged[key] = deep_merge(merged[key], value)
            continue
        merged[key] = value
    return merged


def dotenv_lines():
    # File iteration splits physical lines only. Pasted text may contain
    # Unicode paragraph separators that belong to the value.
    try:
        with (BASE_DIR / ".env").open(encoding="utf-8") as handle:
            return [line.removesuffix("\n") for line in handle]
    except FileNotFoundError:
        return []


def load_dotenv():
    for raw_line in dotenv_lines():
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
        if any("\0" in value for value in values.values()):
            raise ValueError("配置值包含无效字符")
        seen = set()
        updated_lines = []
        for line in dotenv_lines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in line:
                updated_lines.append(line)
                continue
            key = line.split("=", 1)[0].strip()
            if key in values:
                updated_lines.append(f"{key}={quote_env_value(values[key])}")
                seen.add(key)
            else:
                updated_lines.append(line)
        for key, value in values.items():
            if key not in seen:
                updated_lines.append(f"{key}={quote_env_value(value)}")
        write_private_text_atomic(env_path, "\n".join(updated_lines).rstrip() + "\n")
        os.environ.update(values)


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


def save_tool_config(config, env):
    """Commit one form or restore under the same lock as configuration reads."""
    with CONFIG_IO_LOCK:
        paths = [CONFIG_FILE, BASE_DIR / ".env"]
        before = {p: p.read_bytes() if p.exists() else None for p in paths}
        environment = {key: os.environ.get(key) for key in env}
        try:
            save_config(config)
            if env:
                save_dotenv_values(env)
        except Exception:
            try:
                for path, content in before.items():
                    if content is None:
                        path.unlink(missing_ok=True)
                    elif not path.exists() or path.read_bytes() != content:
                        write_private_bytes_atomic(path, content)
            finally:
                for key, value in environment.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value
            raise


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
    audio_stats.clear_listening_state(book_id)
    schedule_tts_cache_stats_refresh(book_ids={book_id})


def epub_image_row(book, path):
    return {"type": "image", "src": url_for("api_book_asset", book_id=book["id"], asset_path=path), "alt": "插图"}


# Layout and note identification are derived from the same source for display
# and narration. Store no URLs, audio, or request-specific objects here.
EPUB_LAYOUT_CACHE = OrderedDict()
EPUB_LAYOUT_LOCK = threading.Lock()
EPUB_LAYOUT_BYTES = 16 * 1024 * 1024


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
        lines = dotenv_lines()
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


def security_session_matches(password, state, *, login=None):
    credentials = session if login is None else login
    version = authentication_version(password, state)
    if not credentials.get("authenticated") or not secrets.compare_digest(
            str(credentials.get("auth_version", "")).encode("utf-8"), version.encode("ascii")):
        return False
    client_id = credentials.get("client_id")
    if login is not None and client_id is None:
        return False  # Background checks run only after require_auth migrates legacy sessions.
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
    settings["cache_stats"] = audio_stats.tts_cache_stats()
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
    if persist:
        save_tool_config(config, env_updates)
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

    if persist:
        save_tool_config(config, env_updates)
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
        "tts_cache": audio_stats.tts_cache_stats(),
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
    key_id = hashlib.sha256((settings["base_url"] + "\0" + settings["api_key"]).encode()).hexdigest()
    cache = DEEPSEEK_BALANCE_CACHE
    with DEEPSEEK_BALANCE_LOCK:
        if cache["key_id"] != key_id:
            cache.update(key_id=key_id, attempt_time=0.0, data=None)
        now = time.time()
        cached = cache["data"]
        if not force and cached and 0 <= now - cached["updated_at"] < BALANCE_TTL:
            return cached
        if not force and 0 <= now - cache["attempt_time"] < BALANCE_RETRY_INTERVAL:
            raise RuntimeError("DeepSeek 余额查询过于频繁，请稍后再试")
        cache["attempt_time"] = now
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
    if not preferred.get("currency") or preferred.get("total_balance") in (None, ""):
        raise RuntimeError("DeepSeek 余额接口返回数据不完整")
    result = {
        "available": bool(data.get("is_available")),
        "currency": preferred.get("currency", ""),
        "total_balance": preferred.get("total_balance", ""),
        "updated_at": int(time.time()),
        "ttl": BALANCE_TTL,
    }
    with DEEPSEEK_BALANCE_LOCK:
        if cache["key_id"] != key_id or cache["attempt_time"] != now:
            raise RuntimeError("DeepSeek 余额查询已更新，请重新查询")
        cache["data"] = result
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
        payload = request_json_object()
        if "app_password" in payload:
            raise ValueError("访问密码只能通过设置页的专用接口修改")
        with TRANSLATION_CACHE_LOCK:
            with CONFIG_IO_LOCK:
                updated = update_nested_config(load_config(), payload)
            prune_translation_cache()
        app.logger.info("config updated ip=%s", request.remote_addr)
        return jsonify({"ok": True, "config": public_config(updated)})
    except Exception as exc:
        app.logger.warning("config update failed ip=%s error=%s", request.remote_addr, exc)
        return jsonify({"error": str(exc)}), 400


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
        if config["deepseek"] != load_config()["deepseek"]:
            return jsonify({"error": "DeepSeek 配置已更新，请重新查询"}), 409
        remaining = math.ceil(balance["updated_at"] + BALANCE_TTL - time.time())
        return jsonify({"ok": True, "balance": balance, "refresh_after": max(1, min(remaining, BALANCE_TTL))})
    except Exception as exc:
        app.logger.warning("deepseek balance failed ip=%s error_type=%s", request.remote_addr, type(exc).__name__)
        if not config["deepseek"]["api_key"] or getattr(getattr(exc, "response", None), "status_code", None) in (401, 403):
            return jsonify({"error": "请检查 DeepSeek API Key 和查询权限"}), 400
        return jsonify({"error": "DeepSeek 余额查询失败，请稍后再试"}), 502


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


# Use the running module even under python app.py. A second import would create
# a second Flask instance, service graph and set of background jobs.
backend = sys.modules[__name__]
audio_stats = AudioStatistics(backend)
audio_cache = AudioCache(backend)
offline_audio = OfflineAudio(backend)
synthesis = SpeechSynthesis(backend)

# Entry points shared with book updates, health checks and backup/restore.
delete_tts_offline_refs = offline_audio.delete_tts_offline_refs
invalidate_tts_cache_stats = audio_stats.invalidate_tts_cache_stats
schedule_tts_cache_stats_refresh = audio_stats.schedule_tts_cache_stats_refresh

account_api.install(app, backend)
reader_api.install(app, backend)
reader_tts_api.install(app, backend)
reader_backup.install(app, backend)
reader_annotations.install(app, backend)
reader_chat_api.install(app, backend)
reader_health.install(app, backend)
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
