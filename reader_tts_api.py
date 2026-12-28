"""Listening configuration, playback, statistics and offline download endpoints."""

import json
import math
import re
import threading
import time
import uuid

from flask import jsonify, request, send_file, session, url_for

from reader_audio import MimoTTSError
from reader_offline import (
    TTS_OFFLINE_JOBS, TTS_OFFLINE_JOB_LOCK, TTS_OFFLINE_MAX_CHAPTERS, cleanup_tts_offline_jobs_locked,
    public_tts_offline_job,
)
from reader_store import book_record_path, load_book_index, read_book_record, read_book_summary
from reader_text import clean_display_text
from reader_tts_store import (
    load_tts_offline_refs_by_chapter, load_tts_pack_manifest, public_tts_pack_manifest,
    touch_tts_pack_cache, tts_offline_profile_key, tts_pack_audio_path, tts_pack_specs,
    valid_tts_offline_pack,
)


def install(app, b):
    @app.route("/api/reader/tts-config")
    def api_reader_tts_config():
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        return jsonify({"config": b.public_reader_tts_config(b.load_config())})

    @app.route("/api/reader/tts-config", methods=["PUT"])
    def api_reader_tts_config_update():
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            payload = b.request_json_object()
            with b.CONFIG_IO_LOCK:
                config = b.load_config()
                previous_profile = (tts_offline_profile_key(config["reader_tts"]), config["reader_tts"].get("chunk_chars"))
                updated = b.update_reader_tts_config(config, payload)
            if previous_profile != (tts_offline_profile_key(updated["reader_tts"]), updated["reader_tts"].get("chunk_chars")):
                b.schedule_tts_cache_stats_refresh(book_ids={book["id"] for book in load_book_index()})
            app.logger.info("reader tts config updated ip=%s", request.remote_addr)
            return jsonify({"ok": True, "config": b.public_reader_tts_config(updated)})
        except Exception as exc:
            app.logger.warning("reader tts config failed ip=%s error=%s", request.remote_addr, exc)
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/reader/audio-statistics")
    def api_reader_audio_statistics():
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        return jsonify(b.audio_stats.book_audio_snapshot(
            b.load_config()["reader_tts"],
            since=request.args.get("since"),
            profile=request.args.get("profile"),
            chunk=request.args.get("chunk"),
        ))

    @app.route("/api/reader/audio-statistics/refresh", methods=["POST"])
    def api_reader_audio_statistics_refresh():
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        # Explicit recovery bypasses the derived snapshot. Repeated clicks/devices
        # share one worker; ordinary GETs never request a full recalibration.
        b.schedule_tts_cache_stats_refresh(recheck=True)
        return jsonify({"ok": True}), 202

    @app.route("/api/books/<book_id>/audio-statistics", methods=["POST"])
    def api_book_audio_statistics_update(book_id):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            if not book_record_path(book_id).is_file():
                return jsonify({"error": "书籍不存在"}), 404
            payload = b.request_json_object()
            action = payload.get("action")
            if not isinstance(action, str) or action not in {"playing", "stopped", "cache_changed"}:
                return jsonify({"error": "统计更新事件无效"}), 400
            if action == "cache_changed":
                b.schedule_tts_cache_stats_refresh(book_ids={book_id})
            else:
                client, sequence = payload.get("client"), payload.get("sequence")
                if (not isinstance(client, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", client)
                        or type(sequence) is not int or not 0 < sequence < 2**53):
                    return jsonify({"error": "播放事件标识无效"}), 400
                b.audio_stats.record_listening_event(
                    book_id, session.get("client_id", ""), client, sequence, action == "playing",
                )
            return jsonify({"ok": True})
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/reader/mimo-balance")
    def api_reader_mimo_balance():
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        config = b.load_config()
        try:
            force = request.args.get("force", "").lower() in {"1", "true", "yes"}
            balance = b.fetch_mimo_balance(config, force=force)
            remaining = math.ceil(balance["updated_at"] + b.BALANCE_TTL - time.time())
            return jsonify({"ok": True, "balance": balance, "refresh_after": max(1, min(remaining, b.BALANCE_TTL))})
        except b.MimoBalanceError as exc:
            status = {"invalid_key": 400, "unsupported_gateway": 400, "rate_limited": 429, "config_changed": 409}
            balance = b.mimo_balance_snapshot(b.load_config()["reader_tts"]["api_key"])
            return jsonify({"error": str(exc), "code": exc.code, "balance": balance}), status.get(exc.code, 502)
        except Exception:
            app.logger.warning("mimo balance failed ip=%s", request.remote_addr)
            return jsonify({"error": "余额查询失败，请检查服务配置", "code": "request_failed"}), 502

    @app.route("/api/reader/playback-events", methods=["POST"])
    def api_reader_playback_events():
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        allowed = {"start", "playing", "ended", "waiting", "stalled", "pause", "stop",
                   "user_pause", "user_resume", "sleep_due", "sleep_stop", "hidden", "visible",
                   "pagehide", "freeze", "resume", "buffer_wait", "buffer_ready", "buffer_error",
                   "play_error", "media_error", "heartbeat"}
        try:
            payload = b.request_json_object()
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
            browser, platform = b.describe_login_client(request.headers.get("User-Agent", ""))
            app.logger.info("reader playback client=%s platform=%s events=%s", browser, platform,
                            json.dumps(clean, ensure_ascii=False, separators=(",", ":")))
            return jsonify({"ok": True})
        except (ValueError, TypeError):
            return jsonify({"error": "播放诊断参数无效"}), 400

    @app.route("/api/reader/tts-pack", methods=["POST"])
    def api_reader_tts_pack():
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            started = time.perf_counter()
            payload = b.request_json_object()
            book_id = str(payload.get("book_id") or "")
            chapter_index = int(payload.get("chapter_index"))
            sentence_index = int(payload.get("sentence_index"))
            distance = payload.get("prefetch_distance", 0)
            if isinstance(distance, bool) or not isinstance(distance, int) or not 0 <= distance <= 64:
                raise ValueError("预加载距离无效")
            config = b.load_config()
            settings = config["reader_tts"]
            if not settings.get("enabled") or not settings.get("api_key"):
                raise ValueError("请先启用并配置听书服务")
            book = read_book_record(book_id)
            chapter = b.tts_offline_chapter_data(book, chapter_index, settings)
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
            manifest = b.synthesis.build_reader_tts_pack(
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
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        if not re.fullmatch(r"[0-9a-f]{64}", pack_key):
            return jsonify({"error": "播放包缓存键无效"}), 400
        manifest = load_tts_pack_manifest(pack_key)
        if not manifest:
            return jsonify({"error": "播放包不存在，请重新生成"}), 404
        current_profile = tts_offline_profile_key(b.load_config()["reader_tts"])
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
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            book = read_book_record(book_id)
            active_job = b.active_tts_offline_job_for_book(book_id)
            result, timing = b.offline_audio.tts_offline_book_status(
                book,
                b.load_config()["reader_tts"],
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
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        payload = b.request_json_object()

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
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            settings = b.load_config()["reader_tts"]
            if not settings.get("enabled"):
                raise ValueError("请先启用听书服务")
            if not settings.get("api_key"):
                raise ValueError("请先配置 MiMo API Key")
            payload = b.request_json_object()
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
                chapter_status = b.offline_audio.tts_offline_chapter_status(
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
                target=b.offline_audio.process_tts_offline_job,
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
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        with TTS_OFFLINE_JOB_LOCK:
            cleanup_tts_offline_jobs_locked()
            job = TTS_OFFLINE_JOBS.get(job_id)
            if not job:
                return jsonify({"error": "离线缓存任务不存在或已过期"}), 404
            return jsonify({"job": public_tts_offline_job(job)})

    @app.route("/api/reader/tts-offline/jobs/<job_id>/cancel", methods=["POST"])
    def api_reader_tts_offline_job_cancel(job_id):
        if not b.require_auth():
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
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            return jsonify(b.offline_audio.tts_offline_chapter_manifest(read_book_record(book_id), chapter_index, b.load_config()))
        except FileNotFoundError as exc:
            return jsonify({"error": str(exc)}), 404
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/books/<book_id>/tts-offline/chapters/<int:chapter_index>/packs/<pack_key>")
    def api_book_tts_offline_pack(book_id, chapter_index, pack_key):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        if not re.fullmatch(r"[0-9a-f]{64}", pack_key):
            return jsonify({"error": "播放包缓存键无效"}), 400
        try:
            config = b.load_config()
            settings = config["reader_tts"]
            profile_key = tts_offline_profile_key(settings)
            book = read_book_record(book_id)
            chapter = b.tts_offline_chapter_data(book, chapter_index, settings)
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
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            with TTS_OFFLINE_JOB_LOCK:
                active = b.active_tts_offline_job_for_book(book_id)
                if active:
                    return jsonify({
                        "error": "该书正在生成离线缓存，请等待任务完成",
                        "job": active,
                    }), 409
                book = read_book_record(book_id)
                payload = b.request_json_object()
                requested = payload.get("chapters")
                if not isinstance(requested, list) or not requested:
                    raise ValueError("请选择需要取消固定的章节")
                valid_indexes = {int(chapter.get("index", index)) for index, chapter in enumerate(book.get("chapters", []))}
                chapter_indexes = sorted({int(index) for index in requested if int(index) in valid_indexes})
                if not chapter_indexes:
                    raise ValueError("没有有效的章节")
                removed = b.delete_tts_offline_refs(
                    book_id,
                    chapter_indexes,
                    tts_offline_profile_key(b.load_config()["reader_tts"]),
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
