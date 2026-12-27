"""MiMo error classification, audio decoding, duration and sentence grouping."""

import base64
import binascii
import re
import struct
import subprocess
import tempfile
import time
from email.utils import parsedate_to_datetime
from pathlib import Path


MAX_TTS_AUDIO_BYTES = 20 * 1024 * 1024
TTS_PACK_MIN_SECONDS = 5.1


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
