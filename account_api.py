"""Login, client sessions, passkeys, second factors and password updates."""

import base64
import json
import re
import secrets
import time
from io import BytesIO
from urllib.parse import urlparse

import pyotp
import segno
from flask import jsonify, redirect, render_template, request, session, url_for
from webauthn import (
    generate_registration_options, verify_registration_response, generate_authentication_options,
    verify_authentication_response, options_to_json, base64url_to_bytes,
)
from webauthn.helpers import bytes_to_base64url
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor, ResidentKeyRequirement,
    UserVerificationRequirement,
)

from reader_text import clean_display_text


def install(app, b):
    LOGIN_TARGETS = {
        "home": "index",
        "translate": "translate_page",
        "reader": "reader_page",
    }

    @app.route("/login", methods=["GET", "POST"])
    def login():
        wants_json = request.accept_mimetypes.best == "application/json"

        def success(target="index", *, password_verified=False):
            return (jsonify({"ok": True, "redirect": url_for(target), "password_verified": password_verified})
                    if wants_json else redirect(url_for(target)))

        if b.require_auth():
            return success()
        error = ""
        status = 200
        if request.method == "GET" and request.args.get("back") == "1":
            session.pop("pending_login", None)
        with b.security_transaction() as state:
            password = b.load_config()["app_password"]
            now = time.time()
            logins = state.setdefault("logins", {})
            for key in list(logins):
                if logins[key]["expires"] < now or logins[key]["version"] != b.authentication_version(password, state):
                    del logins[key]
            pending_id = session.get("pending_login")
            pending = logins.get(pending_id)
            if pending_id and not pending:
                session.pop("pending_login", None)
                error = "验证已过期，请重新输入密码"
            otp_step = request.form.get("step") == "otp" if request.method == "POST" else bool(pending)
            retry_after = b.security_retry_after(state, otp_step)
            if request.method == "POST" and not retry_after:
                if otp_step:
                    if not pending or not state.get("enabled"):
                        error = "验证已过期，请重新输入密码"
                    elif (factor := b.verify_second_factor(state, request.form.get("code"))):
                        target = pending["target"]
                        del logins[pending_id]
                        b.security_success(state)
                        b.authenticated_session(password, state, fresh=True)
                        if factor == "recovery":
                            session["recovery_verified_until"] = now + 300
                        return success(LOGIN_TARGETS[target])
                    else:
                        retry_after = b.security_failure(state, True)
                        error = "验证码无效或已使用"
                elif b.password_matches(request.form.get("password"), password):
                    target = request.form.get("target")
                    target = target if target in LOGIN_TARGETS else "home"
                    if state.get("enabled"):
                        if pending_id:
                            logins.pop(pending_id, None)
                        if len(logins) >= 100:
                            del logins[min(logins, key=lambda key: logins[key]["expires"])]
                        pending_id = secrets.token_urlsafe(32)
                        pending = {"expires": now + 300, "version": b.authentication_version(password, state), "target": target}
                        logins[pending_id] = pending
                        session.clear()
                        session["pending_login"] = pending_id
                        if wants_json:
                            return jsonify({"ok": True, "redirect": url_for("login"), "password_verified": True})
                    else:
                        b.security_success(state)
                        b.authenticated_session(password, state, fresh=True)
                        return success(LOGIN_TARGETS[target], password_verified=True)
                else:
                    retry_after = b.security_failure(state)
                    error = "密码不正确"
            if retry_after:
                error, status = "尝试次数过多，请稍后重试", 429
        if wants_json:
            response = jsonify({"ok": False, "error": error, "retry_after": retry_after,
                                "otp_step": bool(pending), "csrf_token": b.csrf_token()})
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
            origin, rp_id = b.passkey_origin()
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        payload = b.request_json_object()
        with b.security_transaction() as state:
            password = b.load_config()["app_password"]
            if (retry_after := b.security_retry_after(state, True)):
                return b.security_limit_response(retry_after)
            if step == "options":
                try:
                    pending = b.new_passkey_challenge(state, password, "login", origin, rp_id)
                except ValueError as exc:
                    return jsonify({"error": str(exc)}), 429
                options = generate_authentication_options(
                    rp_id=rp_id, challenge=base64url_to_bytes(pending["challenge"]), timeout=60000,
                    user_verification=UserVerificationRequirement.REQUIRED,
                )
                # Discoverable credentials avoid publishing registered credential IDs.
                return jsonify(json.loads(options_to_json(options)))
            try:
                pending = b.consume_passkey_challenge(state, password, "login", origin, rp_id)
                credential = b.passkey_credential(payload)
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
                if (retry_after := b.security_failure(state, True)):
                    return b.security_limit_response(retry_after)
                return jsonify({"error": "通行密钥验证失败，请重试或使用密码登录"}), 403
            saved["sign_count"] = verified.new_sign_count
            saved["last_used_at"] = time.time()
            saved["backed_up"] = verified.credential_backed_up
            # Successful device verification is a complete login, including when TOTP
            # is enabled for password login. No password or biometric leaves the device.
            state.get("logins", {}).pop(session.get("pending_login"), None)
            b.security_success(state)
            if b.security_session_matches(password, state):
                b.revoke_login_client(state, session.get("client_id") or b.legacy_client_identifier(
                    b.authentication_version(password, state)), b.authentication_version(password, state))
            b.authenticated_session(password, state, fresh=True)
            app.logger.info("passkey login success ip=%s", b.client_ip())
            return jsonify({"ok": True, "redirect": url_for("index")})

    @app.route("/logout", methods=["POST"])
    def logout():
        with b.security_transaction() as state:
            password = b.load_config()["app_password"]
            if b.security_session_matches(password, state):
                version = b.authentication_version(password, state)
                b.revoke_login_client(state, session.get("client_id") or b.legacy_client_identifier(version), version)
        app.logger.info("logout ip=%s", request.remote_addr)
        session.clear()
        return jsonify({"ok": True})

    @app.route("/api/security/clients/<client_ref>", methods=["DELETE"])
    def api_logout_client(client_ref):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        if not re.fullmatch(r"[0-9a-f]{32}", client_ref):
            return jsonify({"error": "客户端标识无效"}), 400
        with b.security_transaction() as state:
            password = b.load_config()["app_password"]
            if not b.security_session_matches(password, state):
                return jsonify({"error": "登录状态已更新，请重新登录"}), 401
            version = b.authentication_version(password, state)
            selected = next((key for key in b.active_login_clients(state, version)
                             if secrets.compare_digest(b.public_client_id(key), client_ref)), None)
            current = selected is not None and selected == session.get("client_id")
            if selected is not None:
                b.revoke_login_client(state, selected, version)
                app.logger.info("client signed out ip=%s current=%s", b.client_ip(), current)
            if current:
                session.clear()
                return jsonify({"ok": True, "signed_out_current": True})
            return jsonify({"ok": True, "signed_out_current": False, **b.public_security_state(state)})

    @app.route("/api/security/client-location")
    def api_client_location():
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        state = b.read_security_state()
        version = b.authentication_version(b.load_config()["app_password"], state)
        ip = request.args.get("ip", "")
        if ip not in {value.get("ip") for value in b.active_login_clients(state, version).values()}:
            return jsonify({"error": "登录设备不存在"}), 404
        return jsonify({"ip": ip, "location": b.client_ip_location(ip)})

    @app.route("/api/security/passkeys/reauthenticate", methods=["POST"])
    def api_passkey_reauthenticate():
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        try:
            b.passkey_origin()
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        payload = b.request_json_object()
        with b.security_transaction() as state:
            password = b.load_config()["app_password"]
            if not b.security_session_matches(password, state):
                return jsonify({"error": "登录状态已更新，请重新登录"}), 401
            method = payload.get("method")
            if (not isinstance(method, str) or method not in {"password", "code"}
                    or (method == "code" and not state.get("enabled"))):
                return jsonify({"error": "请选择有效的验证方式"}), 400
            if (retry_after := b.security_retry_after(state, method == "code")):
                return b.security_limit_response(retry_after)
            valid = (b.password_matches(payload.get("current_password"), password) if method == "password"
                     else b.verify_second_factor(state, payload.get("code")))
            if not valid:
                b.security_failure(state, method == "code")
                return jsonify({"error": "当前密码不正确" if method == "password" else "验证码无效或已使用"}), 403
            session["passkey_verification"] = {
                "version": b.authentication_version(password, state), "client_id": session["client_id"],
                "host": request.host, "expires": time.time() + b.PASSKEY_VERIFICATION_SECONDS,
            }
            b.security_success(state)
            return jsonify({"ok": True, **b.public_security_state(state)})

    @app.route("/api/security/passkeys/register/<step>", methods=["POST"])
    def api_passkey_register(step):
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        if step not in {"options", "verify", "diagnostic"}:
            return jsonify({"error": "未知的验证步骤"}), 404
        try:
            origin, rp_id = b.passkey_origin()
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        payload = b.request_json_object()
        with b.security_transaction() as state:
            password = b.load_config()["app_password"]
            if not b.security_session_matches(password, state):
                return jsonify({"error": "登录状态已更新，请重新登录"}), 401
            keys = state.setdefault("passkeys", {})
            if len(keys) >= b.PASSKEY_LIMIT:
                return jsonify({"error": f"最多保存 {b.PASSKEY_LIMIT} 个通行密钥，请先删除不再使用的密钥"}), 409
            verified_until = b.passkey_verification_until(state, password)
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
                    browser, platform = b.describe_login_client(request.headers.get("User-Agent", "")[:512])
                    app.logger.warning("passkey registration failed stage=browser error=%s browser=%s platform=%s ip=%s",
                                       error, browser, platform, b.client_ip())
                return jsonify({"ok": True})
            if step == "options":
                try:
                    pending = b.new_passkey_challenge(state, password, "register", origin, rp_id,
                                                    expires=verified_until)
                except ValueError as exc:
                    return jsonify({"error": str(exc)}), 429
                user_id = state.setdefault("passkey_user_id", bytes_to_base64url(secrets.token_bytes(32)))
                options = generate_registration_options(
                    rp_id=rp_id, rp_name="Trans", user_id=base64url_to_bytes(user_id),
                    user_name="Trans", user_display_name="Trans",
                    challenge=base64url_to_bytes(pending["challenge"]), timeout=60000,
                    supported_pub_key_algs=b.PASSKEY_REGISTRATION_ALGORITHMS,
                    authenticator_selection=AuthenticatorSelectionCriteria(
                        resident_key=ResidentKeyRequirement.REQUIRED, require_resident_key=True,
                        user_verification=UserVerificationRequirement.REQUIRED,
                    ),
                    exclude_credentials=[PublicKeyCredentialDescriptor(
                                             id=base64url_to_bytes(key),
                                             transports=b.passkey_transports(value.get("transports")))
                                         for key, value in keys.items() if value["rp_id"] == rp_id],
                )
                result = json.loads(options_to_json(options))
                # Request credential properties without relaxing resident-key or UV requirements.
                result["extensions"] = {"credProps": True}
                return jsonify(result)
            name = payload.get("name")
            if not isinstance(name, str) or not 1 <= len(clean_display_text(name, 64).strip()) <= 64 or len(name) > 64:
                return jsonify({"error": "请填写 1～64 字的名称"}), 400
            if (retry_after := b.security_retry_after(state, True)):
                return b.security_limit_response(retry_after)
            stage = "challenge"
            try:
                pending = b.consume_passkey_challenge(state, password, "register", origin, rp_id)
                stage = "verification"
                credential = b.passkey_credential(payload)
                verified = verify_registration_response(
                    credential=credential,
                    expected_challenge=base64url_to_bytes(pending["challenge"]),
                    expected_rp_id=rp_id, expected_origin=origin, require_user_verification=True,
                    supported_pub_key_algs=b.PASSKEY_REGISTRATION_ALGORITHMS,
                )
                if not 1 <= len(verified.credential_id) <= 1023:
                    raise ValueError("通行密钥标识长度无效")
            except (WebAuthnException, ValueError, TypeError, KeyError, AttributeError) as exc:
                browser, platform = b.describe_login_client(request.headers.get("User-Agent", "")[:512])
                app.logger.warning("passkey registration failed stage=%s error=%s browser=%s platform=%s ip=%s",
                                   stage, type(exc).__name__, browser, platform, b.client_ip())
                b.security_failure(state, True)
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
            transports = b.passkey_transports(credential["response"].get("transports"))
            if transports:
                keys[credential_id]["transports"] = [item.value for item in transports]
            app.logger.info("passkey registered ip=%s", b.client_ip())
            b.security_success(state)
            return jsonify({"ok": True, **b.public_security_state(state)})

    @app.route("/api/security/passkeys/delete", methods=["POST"])
    def api_passkey_delete():
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        payload = b.request_json_object()
        credential_id = payload.get("id")
        if not isinstance(credential_id, str) or len(credential_id) > 2048:
            return jsonify({"error": "通行密钥标识无效"}), 400
        with b.security_transaction() as state:
            password = b.load_config()["app_password"]
            if not b.security_session_matches(password, state):
                return jsonify({"error": "登录状态已更新，请重新登录"}), 401
            if credential_id not in state.get("passkeys", {}):
                return jsonify({"error": "通行密钥已不存在，请重新打开设置"}), 404
            del state["passkeys"][credential_id]
            app.logger.info("passkey deleted ip=%s", b.client_ip())
            return jsonify({"ok": True, **b.public_security_state(state)})

    @app.route("/api/security", methods=["GET", "POST"])
    def api_security():
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        if request.method == "GET":
            state = b.read_security_state()
            return jsonify(b.public_security_state(state))
        payload = b.request_json_object()
        action = payload.get("action")
        if not isinstance(action, str) or action not in {"setup", "enable", "disable", "recovery"}:
            return jsonify({"error": "未知的安全设置操作"}), 400
        with b.security_transaction() as state:
            password = b.load_config()["app_password"]
            if not b.security_session_matches(password, state):
                return jsonify({"error": "登录状态已更新，请重新登录"}), 401
            if action in {"setup", "enable"} and state.get("enabled"):
                return jsonify({"error": "双重验证已启用；更换验证器请先关闭，再重新绑定"}), 409
            if action in {"disable", "recovery"} and not state.get("enabled"):
                return jsonify({"error": "双重验证尚未启用"}), 409
            error = b.security_reauthenticate(state, password, payload)
            if error:
                return error
            if action == "setup":
                setup_id = secrets.token_urlsafe(32)
                secret = pyotp.random_base32()
                state["setup"] = {"id": setup_id, "secret": secret, "expires": time.time() + 600,
                                  "version": b.authentication_version(password, state)}
                session["security_setup_id"] = setup_id
                uri = pyotp.TOTP(secret).provisioning_uri(name=request.host, issuer_name="Trans")
                qr = BytesIO()
                segno.make_qr(uri).save(qr, kind="png", scale=5, border=4)
                return jsonify({"secret": secret, "qr": "data:image/png;base64," + base64.b64encode(qr.getvalue()).decode("ascii")})
            if action == "enable":
                setup = state.get("setup", {})
                if (not setup or setup.get("id") != session.get("security_setup_id")
                        or setup.get("expires", 0) < time.time()
                        or setup.get("version") != b.authentication_version(password, state)):
                    return jsonify({"error": "绑定已过期，请重新开始绑定"}), 409
                candidate = {"secret": setup["secret"]}
                if (retry_after := b.security_retry_after(state, True)):
                    return b.security_limit_response(retry_after)
                if not b.verify_second_factor(candidate, payload.get("code"), recovery=False):
                    b.security_failure(state, True)
                    return jsonify({"error": "验证码不正确，请检查验证器及设备时间"}), 403
                state.update(candidate)
                state["enabled"] = True
                codes = b.new_recovery_codes(state)
            elif action == "recovery":
                codes = b.new_recovery_codes(state)
            else:
                codes = []
                for key in ("secret", "last_step", "recovery_hashes"):
                    state.pop(key, None)
                state["enabled"] = False
            state.pop("setup", None)
            state.pop("logins", None)
            state["revision"] = secrets.token_hex(16)
            b.security_success(state)
            b.authenticated_session(password, state)
            app.logger.info("security settings updated action=%s ip=%s", action, b.client_ip())
            return jsonify({"ok": True, **b.public_security_state(state), "recovery_codes": codes})

    @app.route("/api/password", methods=["PUT"])
    def api_password():
        if not b.require_auth():
            return jsonify({"error": "unauthorized"}), 401
        payload = b.request_json_object()
        new_password = payload.get("new_password")
        if not isinstance(new_password, str):
            return jsonify({"error": "请输入新的访问密码"}), 400
        new_password = b.clean_single_line_value(new_password)
        if not 12 <= len(new_password) <= 256 or new_password.lower() in b.UNSAFE_APP_PASSWORDS:
            return jsonify({"error": "访问密码至少需要 12 位，且不能使用示例或常见弱密码"}), 400
        with b.security_transaction() as state:
            config = b.load_config()
            password = config["app_password"]
            if not b.security_session_matches(password, state):
                return jsonify({"error": "登录状态已更新，请重新登录"}), 401
            if b.password_matches(new_password, password):
                return jsonify({"error": "新密码不能与当前密码相同"}), 400
            error = b.security_reauthenticate(state, password, payload)
            if error:
                return error
            b.update_app_password(config, new_password)
            b.security_success(state)
            state["revision"] = secrets.token_hex(16)
            state.pop("setup", None)
            state.pop("logins", None)
            recovery_until = session.get("recovery_verified_until", 0)
            b.authenticated_session(new_password, state)
            if recovery_until > time.time():
                session["recovery_verified_until"] = recovery_until
            app.logger.info("access password updated ip=%s", b.client_ip())
            return jsonify({"ok": True, **b.public_security_state(state)})
