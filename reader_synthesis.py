"""MiMo synthesis and prioritized pack production for online playback and offline downloads."""

import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import requests

from app_files import (
    TTS_CACHE_DIR, TTS_PACK_CACHE_DIR, ensure_private_directory, write_json_atomic,
    write_private_bytes_atomic,
)
from reader_audio import (
    MAX_TTS_AUDIO_BYTES, MimoTTSError, TTS_PACK_MIN_SECONDS, decode_mimo_audio_payload,
    mimo_diagnostic_token, mimo_retry_after, mimo_tts_error, transcode_wav_to_aac, tts_audio_duration,
)
from reader_offline import invalidate_tts_offline_status_snapshot
from reader_tts_store import (
    MAX_TTS_PACK_BYTES, TTS_AUDIO_FORMATS, TTS_CACHE_LOCK, TTS_PACK_CACHE_LOCK, clean_tts_text,
    load_tts_pack_manifest, reader_tts_pack_manifest, touch_tts_pack_cache, tts_cache_key,
    tts_cache_key_lock, tts_cache_path, tts_offline_profile_key, tts_pack_cache_paths,
    tts_pack_key_lock, tts_pack_manifest_matches,
)


TTS_PACK_PAD_SECONDS = TTS_PACK_MIN_SECONDS + 0.25
TTS_PACK_BUILD_CONDITION = threading.Condition()
TTS_PACK_BUILD_STATE = {"active": 0, "sequence": 0, "waiting": []}
TTS_PACK_BUILD_LIMIT = 3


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


class SpeechSynthesis:
    def __init__(self, backend):
        self.backend = backend

    def index_single_sentence_tts_pack(self, book_id, chapter, spec, profile_key):
        if int(spec.get("sentence_count", 0)) != 1 or len(spec.get("sentences", [])) != 1:
            return None
        sentence = spec["sentences"][0]
        cache_key = str(sentence.get("cache_key") or "")
        if not re.fullmatch(r"[0-9a-f]{64}", cache_key):
            return None
        with TTS_CACHE_LOCK:
            source_path = self.backend.audio_cache.find_cached_tts(tts_cache_path(cache_key, "m4a"))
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
        self.backend.invalidate_tts_cache_stats()
        invalidate_tts_offline_status_snapshot(book_id, profile_key)
        self.backend.audio_stats.refresh_finished_book_audio(book_id)
        return manifest

    def build_reader_tts_pack(self, book_id, chapter, spec, config, prune_cache=True, timings=None, priority=20):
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
                        indexed = self.index_single_sentence_tts_pack(
                            book_id, chapter, spec, profile_key,
                        )
                        if indexed:
                            timings["source"] = "sentence_cache"
                            timings["build_ms"] = (time.perf_counter() - build_started) * 1000
                            if prune_cache:
                                self.backend.audio_cache.maybe_prune_tts_pack_cache()
                            return indexed
                    with tempfile.TemporaryDirectory(prefix="trans-tts-pack-") as temporary_dir:
                        temporary_root = Path(temporary_dir)
                        segments = []
                        offset = 0.0
                        list_lines = []
                        for position, sentence in enumerate(spec["sentences"]):
                            input_path = temporary_root / f"sentence-{position}.m4a"
                            result = self.synthesize_reader_tts(sentence["text"], config)
                            for field in ("cache_ms", "generate_ms", "write_ms"):
                                timings[field] = timings.get(field, 0.0) + result.get(field, 0.0)
                            source_path = result.get("path")
                            if source_path and len(spec["sentences"]) == 1:
                                indexed = self.index_single_sentence_tts_pack(
                                    book_id, chapter, spec, profile_key,
                                )
                                if indexed:
                                    timings["build_ms"] = (time.perf_counter() - build_started) * 1000
                                    if prune_cache:
                                        self.backend.audio_cache.maybe_prune_tts_pack_cache()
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
                                self.backend.audio_cache.maybe_prune_tts_pack_cache()
                        self.backend.invalidate_tts_cache_stats()
                        invalidate_tts_offline_status_snapshot(book_id, profile_key)
                        self.backend.audio_stats.refresh_finished_book_audio(book_id)
                        timings["build_ms"] = (time.perf_counter() - build_started) * 1000
                        return manifest
                except FileNotFoundError as exc:
                    raise ValueError("服务器未安装 ffmpeg 或 ffprobe，无法生成播放包") from exc
                except subprocess.TimeoutExpired as exc:
                    raise ValueError("AAC 播放包生成超时") from exc

    def request_mimo_tts(self, text, settings):
        # Retry unknown generation failures and high-risk rejections within this
        # request only; the player must not start an endless retry loop for them.
        retry_delays = (3, 5, 10)
        for attempt in range(len(retry_delays) + 1):
            try:
                return self.request_mimo_tts_once(text, settings)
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
            self.backend.app.logger.warning("tts retry code=%s attempt=%s delay=%.1fs", error.code, attempt + 1, delay)
            time.sleep(delay)

    def request_mimo_tts_once(self, text, settings):
        audio_format = "wav"
        model = settings.get("model", "mimo-v2.5-tts")
        style_prompt = self.backend.clean_single_line_value(settings.get("style_prompt", ""))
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
            self.backend.app.logger.warning(
                "tts upstream failure http_status=%s code=%s provider_code=%s finish=%s request_id=%s",
                response.status_code, exc.code, mimo_diagnostic_token(provider_code),
                mimo_diagnostic_token(finish), mimo_diagnostic_token(request_id),
            )
            raise
        finally:
            response.close()

    def synthesize_reader_tts(self, text, config):
        total_started = time.perf_counter()
        settings, text, audio_format, cache_key, cache_path = prepare_reader_tts_request(text, config)
        with tts_cache_key_lock(cache_key):
            cache_started = time.perf_counter()
            if settings.get("cache_enabled", True):
                with TTS_CACHE_LOCK:
                    cached_path = self.backend.audio_cache.find_cached_tts(cache_path)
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
            raw_audio = self.request_mimo_tts(text, settings)
            request_ms = (time.perf_counter() - generate_started) * 1000
            transcode_started = time.perf_counter()
            data = transcode_wav_to_aac(raw_audio)
            self.backend.app.logger.info(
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
                        self.backend.audio_cache.maybe_prune_tts_pack_cache()
                        self.backend.invalidate_tts_cache_stats()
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
