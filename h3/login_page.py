import json
import re
import time
from collections.abc import Callable, Iterable
from urllib.parse import urlparse

try:
    from browser_ops import evaluate_with_timeout
except ImportError:
    from h3.browser_ops import evaluate_with_timeout


ACCOUNT_INPUT_SELECTORS = (
    'input[autocomplete="username"]',
    'input[name="username"]',
    'input[name="account"]',
    'input[placeholder*="手机号码"]',
    'input[placeholder*="手机号"]',
    'input[placeholder*="邮箱"]',
    'input[placeholder*="账号"]',
    'input[placeholder*="客编"]',
    'input[placeholder*="用户名"]',
    'input[type="tel"]',
)

PASSWORD_INPUT_SELECTORS = (
    'input[type="password"]',
    'input[autocomplete="current-password"]',
    'input[name="password"]',
    'input[placeholder*="登录密码"]',
    'input[placeholder*="密码"]',
)

AGREEMENT_SELECTORS = (
    '.consent-agreement input[type="checkbox"]',
    'label:has-text("同意") input[type="checkbox"]',
    'input[type="checkbox"]',
    '.consent-agreement img:last-child',
    '#__layout .consent-agreement img:nth-child(2)',
)

PASSWORD_LOGIN_SWITCH_SELECTORS = (
    'text=/账号密码登录|密码登录/',
    '[role="tab"]:has-text("密码")',
    'button:has-text("密码登录")',
)

SUBMIT_BUTTON_SELECTORS = (
    'button[type="submit"]',
    'input[type="submit"]',
    'button:has-text("下一步")',
    'button:has-text("继续")',
    'button:has-text("登录")',
    '[role="button"]:has-text("下一步")',
    '[role="button"]:has-text("登录")',
)


def is_mobile_account(username: str) -> bool:
    return bool(re.fullmatch(r"1\d{10}", str(username or "").strip()))


def _first_visible(page, selectors: Iterable[str]):
    for selector in selectors:
        locator = page.locator(selector)
        try:
            count = locator.count()
        except Exception:
            continue
        for index in range(count):
            candidate = locator.nth(index)
            try:
                if candidate.is_visible(timeout=250):
                    return candidate, selector
            except Exception:
                continue
    return None, ""


def wait_for_visible(page, selectors: Iterable[str], timeout_ms: int):
    deadline = time.monotonic() + max(timeout_ms, 0) / 1000
    while True:
        locator, selector = _first_visible(page, selectors)
        if locator is not None:
            return locator, selector
        if time.monotonic() >= deadline:
            return None, ""
        page.wait_for_timeout(200)


def _form_submit_button(field):
    try:
        form = field.locator("xpath=ancestor::form[1]")
        if form.count() == 0:
            return None, ""
        return _first_visible(form, SUBMIT_BUTTON_SELECTORS)
    except Exception:
        return None, ""


def _click_submit(page, field) -> str:
    button, selector = _form_submit_button(field)
    if button is None:
        button, selector = _first_visible(page, SUBMIT_BUTTON_SELECTORS)
    if button is None:
        try:
            field.press("Enter")
            return "Enter"
        except Exception as exc:
            raise RuntimeError("未找到可用的登录按钮") from exc
    button.click(timeout=5000)
    return selector


def _accept_agreement(page) -> bool:
    agreement, _ = _first_visible(page, AGREEMENT_SELECTORS)
    if agreement is None:
        return False
    try:
        if agreement.get_attribute("type") == "checkbox":
            agreement.set_checked(True, timeout=5000)
        else:
            agreement.click(timeout=5000)
        return True
    except Exception:
        return False


def _switch_to_password_login(page):
    switch, selector = _first_visible(page, PASSWORD_LOGIN_SWITCH_SELECTORS)
    if switch is None:
        return ""
    try:
        switch.click(timeout=5000)
        return selector
    except Exception:
        return ""


def fill_password_login(
    page,
    username: str,
    password: str,
    log: Callable[[str], None],
    account_timeout_ms: int = 30000,
    password_timeout_ms: int = 15000,
) -> None:
    """Fill and submit the mobile password-login form without fixed DOM paths."""

    account, account_selector = wait_for_visible(
        page, ACCOUNT_INPUT_SELECTORS, account_timeout_ms
    )
    password_field, password_selector = _first_visible(page, PASSWORD_INPUT_SELECTORS)

    if account is None and password_field is None:
        if _switch_to_password_login(page):
            account, account_selector = wait_for_visible(
                page, ACCOUNT_INPUT_SELECTORS, 5000
            )
            password_field, password_selector = _first_visible(
                page, PASSWORD_INPUT_SELECTORS
            )

    if account is None:
        diag = page_diagnostics(page)
        suffix = f"（{diag}）" if diag else ""
        raise RuntimeError(f"登录页未找到账号输入框{suffix}")

    log(f"✅ 登录页加载完成（账号框: {account_selector}）")
    account.fill(username)
    log("✅ 已填写账号")

    if password_field is None:
        switch_selector = _switch_to_password_login(page)
        if switch_selector:
            log(f"✅ 已切换密码登录模式（控件: {switch_selector}）")
            password_field, password_selector = wait_for_visible(
                page, PASSWORD_INPUT_SELECTORS, 5000
            )

    if _accept_agreement(page):
        log("✅ 已确认登录协议")
    else:
        log("ℹ️ 登录页未显示可操作的协议控件")

    if password_field is None:
        submit_selector = _click_submit(page, account)
        log(f"✅ 已进入密码步骤（按钮: {submit_selector}）")
        password_field, password_selector = wait_for_visible(
            page, PASSWORD_INPUT_SELECTORS, password_timeout_ms
        )

    if password_field is None:
        if _switch_to_password_login(page):
            password_field, password_selector = wait_for_visible(
                page, PASSWORD_INPUT_SELECTORS, 5000
            )

    if password_field is None:
        raise RuntimeError("登录页未找到密码输入框，页面结构可能已更新")

    log(f"✅ 密码框已出现（定位: {password_selector}）")
    password_field.fill(password)
    log("✅ 已填写密码")

    submit_selector = _click_submit(page, password_field)
    log(f"✅ 已提交登录（按钮: {submit_selector}）")


LOGIN_READY_SELECTORS = (
    *ACCOUNT_INPUT_SELECTORS,
    *PASSWORD_INPUT_SELECTORS,
    *PASSWORD_LOGIN_SWITCH_SELECTORS,
)

CHALLENGE_TITLE_HINTS = (
    "滑动验证",
    "安全验证",
    "验证页面",
)


def _safe_title(page) -> str:
    try:
        title_fn = getattr(page, "title", None)
        if callable(title_fn):
            return str(title_fn() or "").strip()
    except Exception:
        pass
    return ""


def page_diagnostics(page) -> str:
    """Return non-sensitive page host/path and title for failure logs."""
    parts = []
    try:
        raw_url = getattr(page, "url", "") or ""
        if raw_url:
            parsed = urlparse(raw_url)
            safe_url = f"{parsed.netloc}{parsed.path}" if parsed.netloc else parsed.path
            if safe_url:
                parts.append(f"url={safe_url[:120]}")
    except Exception:
        pass
    try:
        title = _safe_title(page)
        if title:
            parts.append(f"title={title[:60]}")
    except Exception:
        pass
    return ", ".join(parts)


def is_challenge_page(page, challenge_selectors: Iterable[str] = ()) -> bool:
    """Detect a pre-login verification gate without relying on one DOM shape."""
    marker, _ = _first_visible(page, challenge_selectors)
    if marker is not None:
        return True
    title = _safe_title(page)
    return any(hint in title for hint in CHALLENGE_TITLE_HINTS)


def open_login_page(
    page,
    passport_url: str,
    log: Callable[[str], None],
    max_attempts: int = 3,
    goto_timeout_ms: int = 30000,
    ready_timeout_ms: int = 30000,
    retry_delay_s: float = 1.5,
    challenge_selectors: Iterable[str] = (),
    solve_challenge: Callable[[], bool] | None = None,
) -> None:
    """Open the login form, waiting for slow navigations and pre-login gates.

    ``goto(wait_until="commit")`` only waits for the response to become the
    active document.  Waiting for ``domcontentloaded`` used to abort the
    navigation whenever a slow third-party script blocked parsing, throwing
    away an almost-loaded form and often triggering another anti-bot page.
    After commit we poll the actual form/verification DOM and reload only when
    the page stays unusable for the whole readiness window.
    """
    attempts = max(int(max_attempts), 1)
    last_error = None
    diag = ""
    for attempt in range(1, attempts + 1):
        nav_error = None
        try:
            page.goto(passport_url, wait_until="commit", timeout=goto_timeout_ms)
        except Exception as exc:
            nav_error = exc
            last_error = exc
            log(
                f"⚠️ 登录页导航等待超时（第 {attempt}/{attempts} 次: "
                f"{type(exc).__name__}），继续检查已提交的页面..."
            )

        deadline = time.monotonic() + max(ready_timeout_ms, 0) / 1000
        challenge_handled = False
        while True:
            ready, _ = _first_visible(page, LOGIN_READY_SELECTORS)
            if ready is not None:
                if nav_error is not None:
                    log(f"ℹ️ 登录表单已渲染（第 {attempt}/{attempts} 次，导航等待超时后恢复）")
                return

            if (
                not challenge_handled
                and solve_challenge is not None
                and is_challenge_page(page, challenge_selectors)
            ):
                challenge_handled = True
                log("⚠️ 检测到登录前验证页，尝试自动通过...")
                try:
                    solved = bool(solve_challenge())
                except Exception as exc:
                    solved = False
                    log(f"⚠️ 登录前验证处理异常: {type(exc).__name__}")
                if solved:
                    log("✅ 登录前验证已处理，等待登录表单...")
                    deadline = time.monotonic() + max(ready_timeout_ms, 0) / 1000
                    page.wait_for_timeout(500)
                    continue
                log("⚠️ 登录前验证未自动通过，将重新加载登录页")
                break

            if time.monotonic() >= deadline:
                break
            page.wait_for_timeout(200)

        diag = page_diagnostics(page)
        suffix = f"，{diag}" if diag else ""
        log(f"⚠️ 登录页未渲染输入框（第 {attempt}/{attempts} 次{suffix}）")
        if attempt < attempts:
            log("🔄 重新加载登录页...")
            if retry_delay_s > 0:
                time.sleep(retry_delay_s)

    if last_error is not None:
        raise last_error
    raise RuntimeError(f"登录页未渲染输入框{f'（{diag}）' if diag else ''}")


def normalize_token_value(raw) -> str | None:
    """Extract a clean token string from raw storage/header/JSON values."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return None
    text = str(raw).strip()
    if not text or text.lower() in {"null", "undefined", "none"}:
        return None
    if text[0] in {'"', '{'}:
        try:
            parsed = json.loads(text)
        except Exception:
            parsed = None
        if isinstance(parsed, str):
            cleaned = parsed.strip()
            return cleaned if cleaned and cleaned.lower() not in {"null", "undefined", "none"} else None
        if isinstance(parsed, dict):
            for key in ("accessToken", "access_token", "token", "value", "data"):
                val = parsed.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
    return text


def extract_token_from_payload(
    payload,
    candidate_keys: Iterable[str],
    include_generic: bool = True,
) -> str | None:
    """Search a JSON response dict (up to 2 levels deep) for a token field."""
    if not isinstance(payload, dict):
        return None
    wanted = {str(k).strip().lower() for k in candidate_keys if str(k).strip()}
    if include_generic:
        wanted.update({"accesstoken", "access_token", "token"})

    def _search(obj, depth: int) -> str | None:
        if not isinstance(obj, dict) or depth > 2:
            return None
        for k, v in obj.items():
            if str(k).strip().lower() in wanted:
                token = normalize_token_value(v)
                if token:
                    return token
        for nested_key in ("data", "result", "user", "auth", "tokenInfo"):
            nested = obj.get(nested_key)
            if isinstance(nested, dict):
                found = _search(nested, depth + 1)
                if found:
                    return found
        return None

    return _search(payload, 0)


def _extract_from_web_storage(page, storage_name: str, candidate_keys: list[str]) -> str | None:
    if not candidate_keys:
        return None
    try:
        raw = evaluate_with_timeout(
            page,
            """([storageName, keys]) => {
                const store = window[storageName];
                if (!store) return null;
                for (const key of keys) {
                    const direct = store.getItem(key);
                    if (direct) return direct;
                }
                const lowerWanted = new Set(keys.map(k => String(k).toLowerCase()));
                for (let i = 0; i < store.length; i += 1) {
                    const k = store.key(i);
                    if (k && lowerWanted.has(String(k).toLowerCase())) {
                        const val = store.getItem(k);
                        if (val) return val;
                    }
                }
                return null;
            }""",
            [storage_name, candidate_keys],
            timeout_ms=5000,
        )
        return normalize_token_value(raw)
    except Exception:
        return None


def _extract_from_cookies(page, candidate_keys: list[str]) -> str | None:
    if not candidate_keys:
        return None
    context = getattr(page, "context", None)
    if context is None or not callable(getattr(context, "cookies", None)):
        return None
    wanted = {k.lower() for k in candidate_keys}
    try:
        cookies = context.cookies() or []
    except Exception:
        return None
    for cookie in cookies:
        if not isinstance(cookie, dict):
            continue
        name = str(cookie.get("name") or "").strip().lower()
        if name in wanted:
            token = normalize_token_value(cookie.get("value"))
            if token:
                return token
    return None


def extract_token_from_browser(
    page,
    candidate_keys: Iterable[str],
    token_holder: dict | None = None,
) -> tuple[str | None, str]:
    """Extract access token from intercepted network traffic, web storage, or cookies."""
    held = None
    held_source = ""
    if isinstance(token_holder, dict):
        held = normalize_token_value(token_holder.get("value"))
        held_source = str(token_holder.get("source") or "network")
        # A header copied from an authenticated app request is the token the
        # site itself is currently using.  Other intercepted responses can be
        # CAS/temporary tokens, so they must not outrank browser storage.
        if held and held_source == "request_header":
            return held, held_source

    keys = [str(k).strip() for k in candidate_keys if str(k).strip()]
    token = _extract_from_web_storage(page, "localStorage", keys)
    if token:
        return token, "localStorage"

    token = _extract_from_web_storage(page, "sessionStorage", keys)
    if token:
        return token, "sessionStorage"

    token = _extract_from_cookies(page, keys)
    if token:
        return token, "cookie"

    if held:
        return held, held_source
    return None, ""


def wait_for_token(
    page,
    candidate_keys: Iterable[str],
    token_holder: dict | None = None,
    timeout_s: float = 8.0,
    poll_interval_s: float = 0.4,
) -> tuple[str | None, str]:
    """Poll browser storage, cookies, and intercepted network traffic for a token."""
    deadline = time.monotonic() + max(timeout_s, 0.0)
    while True:
        token, source = extract_token_from_browser(page, candidate_keys, token_holder=token_holder)
        if token:
            return token, source
        if time.monotonic() >= deadline:
            return None, ""
        time.sleep(max(poll_interval_s, 0.05))
