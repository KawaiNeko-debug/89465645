# -*- coding: utf-8 -*-
"""Browser-free login protocol using environment-configured endpoints."""
import base64
import http.cookiejar
import io
import json
import os
import time
import urllib.error
import urllib.request
from collections import Counter
from urllib.parse import urlparse

import numpy as np
import requests
from PIL import Image

try:
    from protocol_sm2 import DEFAULT_PUBLIC_KEY, encrypt_field
except ImportError:
    from h3.protocol_sm2 import DEFAULT_PUBLIC_KEY, encrypt_field


def _origin(value: str) -> str:
    parsed = urlparse(str(value or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


PASSPORT_ORIGIN = _origin(os.getenv("PASSPORT_URL", ""))
MOBILE_ORIGIN = _origin(os.getenv("BASE_URL", ""))
MEMBER_ORIGIN = _origin(os.getenv("MEMBER_API_BASE", ""))
PORTAL_APP_ID = os.getenv("PROTOCOL_PORTAL_APP_ID", "").strip()
MOBILE_APP_ID = os.getenv("PROTOCOL_MOBILE_APP_ID", "").strip()
MEMBER_APP_ID = os.getenv("PROTOCOL_MEMBER_APP_ID", "").strip()
ACCESS_TOKEN_HEADER = os.getenv("HEADER_ACCESS_TOKEN", "").strip()
CLIENT_TYPE_HEADER = os.getenv("HEADER_CLIENT_TYPE", "").strip()
SECRET_KEY_HEADER = os.getenv("HEADER_SECRET_KEY", "").strip() or "secretkey"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class PassportSession:
    def __init__(self):
        if not PASSPORT_ORIGIN:
            raise RuntimeError("missing passport origin")
        self.cookies_jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookies_jar)
        )
        self.secretkey = None

    @property
    def api_url(self) -> str:
        return PASSPORT_ORIGIN + "/api/cas"

    def _headers(self) -> dict:
        return {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Origin": PASSPORT_ORIGIN,
            "Referer": PASSPORT_ORIGIN + "/login",
            "User-Agent": UA,
        }

    def refresh_secretkey(self):
        result = self.call("/secret/update", retries=1)
        if isinstance(result, dict):
            key = (result.get("data") or {}).get("keyId")
            if key:
                self.secretkey = key
        return self.secretkey

    def call(self, path: str, body=None, retries: int = 3):
        for attempt in range(retries):
            headers = self._headers()
            if path == "/secret/update":
                data = b""
            else:
                if not self.secretkey:
                    self.refresh_secretkey()
                if self.secretkey:
                    headers[SECRET_KEY_HEADER] = self.secretkey
                data = json.dumps(body).encode() if body is not None else None
            method = "POST" if data is not None else "GET"
            request = urllib.request.Request(
                self.api_url + path, data=data, headers=headers, method=method
            )
            try:
                response = json.loads(
                    self.opener.open(request, timeout=25).read().decode()
                )
            except urllib.error.HTTPError as exc:
                try:
                    response = json.loads(exc.read().decode())
                except Exception:
                    if attempt == retries - 1:
                        return {"status": exc.code}
                    continue
            except Exception:
                if attempt == retries - 1:
                    raise
                continue
            if path == "/secret/update" and isinstance(response, dict):
                key = (response.get("data") or {}).get("keyId")
                if key:
                    self.secretkey = key
            if (
                isinstance(response, dict)
                and response.get("code") in (29001, 29003)
                and path != "/secret/update"
                and attempt < retries - 1
            ):
                self.secretkey = None
                self.refresh_secretkey()
                continue
            return response
        return {}

    def cookies(self) -> dict:
        return {cookie.name: cookie.value for cookie in self.cookies_jar}


def solve_gap(background, piece) -> int:
    image = np.array(background.convert("RGB")).astype(int)
    piece_array = np.array(piece.convert("RGBA"))
    mask = piece_array[:, :, 3] > 128
    ys, xs = np.nonzero(mask)
    y0, y1 = int(ys.min()), int(ys.max())
    x0, x1 = int(xs.min()), int(xs.max())
    piece_mask = mask[y0:y1 + 1, x0:x1 + 1]
    piece_height, piece_width = piece_mask.shape
    height, width, _ = image.shape
    del height
    flat = image.reshape(-1, 3) // 4 * 4
    keys = (flat[:, 0] * 65536 + flat[:, 1] * 256 + flat[:, 2]).tolist()
    counts = Counter(keys)
    best = (-1, 0)
    for key, _ in counts.most_common(12):
        colour = np.array([(key >> 16) & 255, (key >> 8) & 255, key & 255])
        band = (np.abs(image - colour).sum(axis=2) < 18)[y0:y0 + piece_height]
        for x in range(0, width - piece_width):
            score = int((band[:, x:x + piece_width] & piece_mask).sum())
            if score > best[0]:
                best = (score, x)
    return best[1]


def get_captcha_ticket(session: PassportSession):
    for _ in range(6):
        result = session.call("/captcha/get-captcha-img?sceneType=pass_word_login")
        data = result.get("data") or {}
        if not data:
            continue
        background = Image.open(
            io.BytesIO(base64.b64decode(data["oriCopyImage"].split(",", 1)[1]))
        )
        piece = Image.open(
            io.BytesIO(base64.b64decode(data["newImage"].split(",", 1)[1]))
        )
        gap_x = solve_gap(background, piece)
        offset = max(0, min(gap_x, background.size[0] - piece.size[0]))
        result = session.call(
            "/captcha/check-captcha-img",
            {
                "ticketCode": data["ticketCode"],
                "sceneType": "pass_word_login",
                "offsetPontX": offset,
            },
        )
        captcha = result.get("data") or {}
        if result.get("code") == 200 and captcha.get("checkSuccess"):
            return captcha["captchaTicket"]
    return None


def passport_login(username: str, password: str):
    if not PORTAL_APP_ID:
        raise RuntimeError("missing portal app id")
    session = PassportSession()
    session.call("/captcha/get-captcha-switch-config")
    session.call("/login/get-init-session", {"appId": PORTAL_APP_ID})
    session.call("/config/get-config", {})
    public_key = (session.call("/config/get-public-key") or {}).get("data") or DEFAULT_PUBLIC_KEY
    encrypted_user = encrypt_field(username, public_key)
    encrypted_password = encrypt_field(password, public_key)
    risk = session.call("/secure/check-login-risk", {"username": encrypted_user})
    payload = {
        "username": encrypted_user,
        "password": encrypted_password,
        "isAutoLogin": False,
    }
    if risk.get("code") == 102280:
        ticket = get_captcha_ticket(session)
        if not ticket:
            return {"code": 102280, "message": "captcha failed"}, session
        payload["captchaTicket"] = ticket
    response = session.call("/login/with-password", payload)
    return response, session


def get_auth_code(session: PassportSession, app_id: str) -> str:
    if not app_id:
        raise RuntimeError("missing app id")
    response = session.call("/sso/check-login", {"appId": app_id})
    data = response.get("data") if isinstance(response, dict) else None
    if not isinstance(data, dict) or not data.get("isLogin"):
        raise RuntimeError(
            f"auth code failed: code={response.get('code') if isinstance(response, dict) else ''}"
        )
    code = data.get("code")
    if not code:
        raise RuntimeError("auth code missing")
    return code


def get_mobile_auth_code(session: PassportSession) -> str:
    return get_auth_code(session, MOBILE_APP_ID)


def _post_with_retry(url: str, session=None, **kwargs):
    last_error = None
    client = session or requests
    for attempt in range(3):
        try:
            return client.post(url, **kwargs)
        except requests.RequestException as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
    raise last_error


def get_member_smt_status(session: PassportSession) -> dict:
    result = {
        "smt_status": "未知",
        "business_lines": [],
        "member_login_success": False,
        "member_cookies": {},
        "error": "",
    }
    if not MEMBER_ORIGIN or not MEMBER_APP_ID:
        result["error"] = "missing member origin or app id"
        return result
    try:
        member_session = requests.Session()
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Origin": MEMBER_ORIGIN,
            "Referer": MEMBER_ORIGIN + "/",
            "User-Agent": UA,
        }
        member_response = None
        for attempt in range(2):
            member_auth_code = get_auth_code(session, MEMBER_APP_ID)
            member_response = _post_with_retry(
                MEMBER_ORIGIN + "/api/cgi/login/login-by-code",
                session=member_session,
                data={"code": member_auth_code},
                headers=headers,
                timeout=30,
            )
            try:
                member_body = member_response.json()
            except Exception:
                member_body = {}
            if (
                member_response.status_code == 200
                and isinstance(member_body, dict)
                and member_body.get("success") is True
            ):
                result["member_login_success"] = True
                break
            if attempt == 0:
                time.sleep(1.5)
        result["member_cookies"] = {
            cookie.name: cookie.value for cookie in member_session.cookies
        }
        if not result["member_login_success"]:
            result["error"] = "member login failed"
            return result
        response = _post_with_retry(
            MEMBER_ORIGIN
            + "/api/cgi/integrated/customerCommonTag/queryCustomerCommonTagInfo",
            session=member_session,
            json={},
            headers=headers,
            timeout=30,
        )
        try:
            body = response.json()
        except Exception:
            body = {}
        data = body.get("data") if isinstance(body, dict) else None
        lines = data.get("commonBusinessLineList") if isinstance(data, dict) else None
        if not isinstance(lines, list):
            result["error"] = "common business lines missing"
            return result
        normalized = [str(line).strip().upper() for line in lines if str(line).strip()]
        result["business_lines"] = normalized
        has_pcb = "PCB" in normalized
        has_smt = "SMT" in normalized
        result["smt_status"] = "有" if (has_pcb and has_smt) else "无"
        return result
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}"
        return result


def protocol_login_bundle(username: str, password: str) -> dict:
    result = {
        "ok": False,
        "access_token": "",
        "secretkey": "",
        "cookies": {},
        "smt_status": "未知",
        "business_lines": [],
        "member_login_success": False,
        "mobile_login_code": None,
        "error": "",
    }
    try:
        response, session = passport_login(username, password)
        if not isinstance(response, dict) or response.get("code") != 2017:
            result["error"] = (
                f"passport_code={response.get('code') if isinstance(response, dict) else ''}"
            )
            return result
        mobile_auth = get_mobile_auth_code(session)
        http_status, mobile_response, token = mobile_login_by_code(mobile_auth)
        result["mobile_login_code"] = (
            mobile_response.get("code") if isinstance(mobile_response, dict) else None
        )
        if not token:
            result["error"] = f"mobile_login_code={result['mobile_login_code']}"
            return result
        result["ok"] = True
        result["access_token"] = token
        result["secretkey"] = str(session.secretkey or "")
        cookies = dict(session.cookies())
        member = get_member_smt_status(session)
        result["smt_status"] = member.get("smt_status") or "未知"
        result["business_lines"] = member.get("business_lines") or []
        result["member_login_success"] = bool(member.get("member_login_success"))
        cookies.update(member.get("member_cookies") or {})
        result["cookies"] = cookies
        return result
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
        return result


def mobile_login_by_code(auth_code: str):
    if not MOBILE_ORIGIN or not ACCESS_TOKEN_HEADER:
        raise RuntimeError("missing mobile origin or token header")
    headers = {
        "Accept": "application/json, text/plain, */*",
        "User-Agent": UA,
        "Origin": MOBILE_ORIGIN,
        "Referer": MOBILE_ORIGIN + "/",
        ACCESS_TOKEN_HEADER: "NONE",
    }
    last_error = None
    response = None
    for attempt in range(3):
        try:
            response = requests.post(
                MOBILE_ORIGIN + "/api/login/login-by-code",
                files={"code": (None, auth_code)},
                headers=headers,
                timeout=30,
            )
            break
        except requests.RequestException as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
    if response is None:
        raise last_error
    try:
        data = response.json()
    except Exception:
        data = {}
    token = None
    if isinstance(data, dict) and isinstance(data.get("data"), dict):
        token = data["data"].get("accessToken")
    return response.status_code, data, token


def probe_business_apis(token: str) -> dict:
    if not MOBILE_ORIGIN or not ACCESS_TOKEN_HEADER:
        raise RuntimeError("missing mobile origin or token header")
    headers = {
        "Accept": "application/json, text/plain, */*",
        "Origin": MOBILE_ORIGIN,
        "Referer": MOBILE_ORIGIN + "/",
        "User-Agent": UA,
        ACCESS_TOKEN_HEADER: token,
    }
    if CLIENT_TYPE_HEADER:
        headers[CLIENT_TYPE_HEADER] = "WEB"
    checks = (
        ("points", "GET", "/api/activity/front/getCustomerIntegral", None),
        ("sign_config", "GET", "/api/activity/sign/getCurrentUserSignInConfig", None),
        (
            "coupons",
            "POST",
            "/api/integrated/customerOrderCenter/getEffectiveCouponsList",
            {"pageNum": 1, "pageSize": 20, "sortStatus": 2},
        ),
        ("assets", "GET", "/api/appPlatform/center/assets/selectPersonalAssetsInfo", None),
        (
            "invoice",
            "POST",
            "/api/integrated/vatInvoiceInfo/selectInvoiceInfo/plaintext",
            None,
        ),
    )
    result = {}
    for key, method, path, payload in checks:
        try:
            response = None
            last_error = None
            for attempt in range(3):
                try:
                    if method == "GET":
                        response = requests.get(
                            MOBILE_ORIGIN + path, headers=headers, timeout=30
                        )
                    else:
                        response = requests.post(
                            MOBILE_ORIGIN + path,
                            headers=headers,
                            json=payload if payload is not None else None,
                            timeout=30,
                        )
                    break
                except requests.RequestException as exc:
                    last_error = exc
                    if attempt < 2:
                        time.sleep(1.5 * (attempt + 1))
            if response is None:
                raise last_error
            try:
                body = response.json()
            except Exception:
                body = {}
            result[key] = bool(
                response.status_code == 200
                and isinstance(body, dict)
                and body.get("code") == 200
                and body.get("success") is not False
            )
        except Exception:
            result[key] = False
    return result


def probe_account(username: str, password: str) -> dict:
    result = {
        "protocol_login_success": False,
        "passport_code": None,
        "auth_code_present": False,
        "mobile_login_success": False,
        "mobile_login_code": None,
        "token_extracted": False,
        "member_login_success": False,
        "smt_status": "未知",
        "business_lines": [],
        "api": {},
        "all_api_success": False,
        "status": "not_started",
        "error": "",
    }
    try:
        response, session = passport_login(username, password)
        result["passport_code"] = response.get("code") if isinstance(response, dict) else None
        if result["passport_code"] != 2017:
            result["status"] = "passport_login_failed"
            result["error"] = str(response.get("message") or "")[:200] if isinstance(response, dict) else ""
            return result
        result["protocol_login_success"] = True
        auth_code = get_mobile_auth_code(session)
        result["auth_code_present"] = bool(auth_code)
        http_status, mobile_response, token = mobile_login_by_code(auth_code)
        result["mobile_login_code"] = (
            mobile_response.get("code") if isinstance(mobile_response, dict) else None
        )
        result["mobile_login_success"] = (
            http_status == 200
            and isinstance(mobile_response, dict)
            and mobile_response.get("code") == 200
            and bool(token)
        )
        result["token_extracted"] = bool(token)
        if not token:
            result["status"] = "mobile_token_failed"
            return result
        member = get_member_smt_status(session)
        result["member_login_success"] = bool(member.get("member_login_success"))
        result["smt_status"] = member.get("smt_status") or "未知"
        result["business_lines"] = member.get("business_lines") or []
        result["api"] = probe_business_apis(token)
        result["all_api_success"] = all(result["api"].values())
        result["status"] = "ok" if result["all_api_success"] else "api_incomplete"
        return result
    except Exception as exc:
        result["status"] = "exception"
        result["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        return result
