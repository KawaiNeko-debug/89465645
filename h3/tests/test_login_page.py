from h3.login_page import (
    extract_token_from_browser,
    extract_token_from_payload,
    fill_password_login,
    is_mobile_account,
    normalize_token_value,
    open_login_page,
    page_diagnostics,
    wait_for_token,
)
from h3.browser_ops import evaluate_with_timeout


def test_mobile_account_detection_only_matches_mainland_mobile_shape():
    assert is_mobile_account("13800138000")
    assert is_mobile_account(" 13800138000 ")
    assert not is_mobile_account("ABC12345")
    assert not is_mobile_account("23800138000")


class FakeLocator:
    def __init__(self, page, selector, index=0):
        self.page = page
        self.selector = selector
        self.index = index

    def count(self):
        return len(self.page.visible.get(self.selector, []))

    def nth(self, index):
        return FakeLocator(self.page, self.selector, index)

    def is_visible(self, timeout=0):
        return self.index < self.count()

    def fill(self, value):
        self.page.filled.append((self.selector, value))

    def get_attribute(self, name):
        if name == "type" and "checkbox" in self.selector:
            return "checkbox"
        return None

    def set_checked(self, checked, timeout=0):
        self.page.checked.append((self.selector, checked))

    def click(self, timeout=0):
        self.page.clicked.append(self.selector)
        if self.selector in self.page.reveal_password_on_click:
            self.page.visible.setdefault('input[type="password"]', [True])

    def press(self, key):
        self.page.pressed.append((self.selector, key))

    def locator(self, selector):
        if selector == "xpath=ancestor::form[1]":
            return FakeForm(self.page, self.selector)
        return FakeLocator(self.page, selector)


class FakeForm(FakeLocator):
    def __init__(self, page, field_selector):
        super().__init__(page, f"form-for:{field_selector}")
        self.field_selector = field_selector

    def count(self):
        return 1

    def locator(self, selector):
        scoped = f"{self.field_selector}::{selector}"
        return FakeLocator(self.page, scoped)


class FakePage:
    def __init__(self, visible):
        self.visible = {key: list(value) for key, value in visible.items()}
        self.reveal_password_on_click = set()
        self.filled = []
        self.checked = []
        self.clicked = []
        self.pressed = []

    def locator(self, selector):
        return FakeLocator(self, selector)

    def wait_for_timeout(self, timeout_ms):
        return None


def test_two_step_login_uses_semantic_password_selector():
    account = 'input[placeholder*="手机号"]'
    submit = f'{account}::button[type="submit"]'
    page = FakePage(
        {
            account: [True],
            submit: [True],
            '.consent-agreement input[type="checkbox"]': [True],
            'input[type="password"]::button[type="submit"]': [True],
        }
    )
    page.reveal_password_on_click.add(submit)

    fill_password_login(page, "account", "secret", lambda _message: None)

    assert (account, "account") in page.filled
    assert ('input[type="password"]', "secret") in page.filled
    assert submit in page.clicked
    assert 'input[type="password"]::button[type="submit"]' in page.clicked


def test_single_page_login_does_not_click_intermediate_submit():
    account = 'input[autocomplete="username"]'
    password = 'input[autocomplete="current-password"]'
    final_submit = f'{password}::button[type="submit"]'
    page = FakePage(
        {
            account: [True],
            password: [True],
            final_submit: [True],
        }
    )

    fill_password_login(page, "account", "secret", lambda _message: None)

    assert page.clicked == [final_submit]
    assert (password, "secret") in page.filled


def test_switches_from_default_login_mode_before_submitting_account():
    account = 'input[placeholder*="手机号"]'
    switch = 'text=/账号密码登录|密码登录/'
    final_submit = 'input[type="password"]::button[type="submit"]'
    page = FakePage(
        {
            account: [True],
            switch: [True],
            final_submit: [True],
        }
    )
    page.reveal_password_on_click.add(switch)

    fill_password_login(page, "account", "secret", lambda _message: None)

    assert switch in page.clicked
    assert final_submit in page.clicked
    assert ('input[type="password"]', "secret") in page.filled


def test_login_fails_with_clear_error_when_password_field_never_appears():
    account = 'input[name="account"]'
    submit = f'{account}::button[type="submit"]'
    page = FakePage({account: [True], submit: [True]})

    try:
        fill_password_login(
            page,
            "account",
            "secret",
            lambda _message: None,
            password_timeout_ms=0,
        )
    except RuntimeError as exc:
        assert "未找到密码输入框" in str(exc)
    else:
        raise AssertionError("expected password selector failure")


class FakeContext:
    def __init__(self, cookies=None):
        self._cookies = list(cookies or [])

    def cookies(self):
        return list(self._cookies)


class FakeBrowserPage(FakePage):
    def __init__(self, visible=None, local_storage=None, session_storage=None, cookies=None):
        super().__init__(visible or {})
        self.local_storage = dict(local_storage or {})
        self.session_storage = dict(session_storage or {})
        self.context = FakeContext(cookies)
        self.url = "https://passport.example.com/login?ticket=SECRET_TICKET"
        self._title = "登录"
        self.goto_calls = []
        self.goto_behavior = []

    def title(self):
        return self._title

    def goto(self, url, wait_until=None, timeout=None):
        self.goto_calls.append((url, wait_until, timeout))
        if self.goto_behavior:
            action = self.goto_behavior.pop(0)
            action(self)

    def evaluate(self, _script, arg=None):
        storage_name, keys = arg
        store = self.local_storage if storage_name == "localStorage" else self.session_storage
        for key in keys:
            if key in store and store[key]:
                return store[key]
        lower_wanted = {k.lower() for k in keys}
        for k, v in store.items():
            if k.lower() in lower_wanted and v:
                return v
        return None


def test_open_login_page_retries_blank_load_without_discarding_slow_navigation():
    account = 'input[placeholder*="手机号"]'
    page = FakeBrowserPage()

    def first_blank(_p):
        pass

    def second_ready(p):
        p.visible[account] = [True]

    page.goto_behavior = [first_blank, second_ready]
    logs = []
    open_login_page(
        page,
        "https://passport.example.com/login",
        logs.append,
        max_attempts=3,
        ready_timeout_ms=0,
        retry_delay_s=0,
    )

    assert len(page.goto_calls) == 2
    assert all(call[1] == "commit" for call in page.goto_calls)


def test_open_login_page_handles_verification_gate_before_the_form():
    account = 'input[placeholder*="手机号"]'
    page = FakeBrowserPage()
    page._title = "滑动验证页面"
    solved = []

    def solve_gate():
        solved.append(True)
        page._title = "登录"
        page.visible[account] = [True]
        return True

    open_login_page(
        page,
        "https://passport.example.com/login",
        lambda _message: None,
        max_attempts=2,
        ready_timeout_ms=0,
        retry_delay_s=0,
        challenge_selectors=("#fixture-slider",),
        solve_challenge=solve_gate,
    )

    assert solved == [True]
    assert page.goto_calls == [("https://passport.example.com/login", "commit", 30000)]


def test_evaluate_with_timeout_uses_locator_timeout_for_playwright():
    calls = []

    class TimedLocator:
        def evaluate(self, script, arg, timeout):
            calls.append((script, arg, timeout))
            return "ok"

    class PlaywrightLikePage:
        def locator(self, selector):
            assert selector == "html"
            return TimedLocator()

        def evaluate(self, _script, _arg):
            raise AssertionError("fallback should not run for a real Playwright page")

    PlaywrightLikePage.__module__ = "playwright.sync_api._generated"

    assert evaluate_with_timeout(PlaywrightLikePage(), "() => 1", {"x": 1}, 7000) == "ok"
    assert calls == [("() => 1", {"x": 1}, 7000)]


def test_open_login_page_recovers_when_goto_times_out_but_form_is_visible():
    account = 'input[placeholder*="手机号"]'
    page = FakeBrowserPage()

    def timeout_with_form(p):
        p.visible[account] = [True]
        raise TimeoutError("Page.goto timeout")

    page.goto_behavior = [timeout_with_form]
    open_login_page(
        page,
        "https://passport.example.com/login",
        lambda _msg: None,
        max_attempts=2,
        ready_timeout_ms=0,
        retry_delay_s=0,
    )

    assert len(page.goto_calls) == 1


def test_page_diagnostics_omits_query_parameters():
    page = FakeBrowserPage()
    diag = page_diagnostics(page)
    assert "passport.example.com/login" in diag
    assert "SECRET_TICKET" not in diag


def test_token_normalization_and_payload_extraction():
    assert normalize_token_value('"tok_abc"') == "tok_abc"
    assert normalize_token_value('{"accessToken": "tok_json"}') == "tok_json"
    assert normalize_token_value("null") is None
    assert normalize_token_value("undefined") is None
    assert extract_token_from_payload({"data": {"accessToken": "tok_123"}}, ["X-Token"]) == "tok_123"
    assert extract_token_from_payload({"result": {"x-token": "tok_456"}}, ["X-Token"]) == "tok_456"
    assert (
        extract_token_from_payload(
            {"data": {"token": "temporary_cas_token"}},
            ["X-AccessToken"],
            include_generic=False,
        )
        is None
    )


def test_extract_token_from_browser_falls_back_across_sources():
    page_net = FakeBrowserPage()
    tok, src = extract_token_from_browser(
        page_net, ["AccessToken"], token_holder={"value": "net_tok", "source": "login_response"}
    )
    assert (tok, src) == ("net_tok", "login_response")

    page_ss = FakeBrowserPage(session_storage={"accesstoken": "ss_tok"})
    tok, src = extract_token_from_browser(page_ss, ["AccessToken"])
    assert (tok, src) == ("ss_tok", "sessionStorage")

    page_ck = FakeBrowserPage(cookies=[{"name": "AccessToken", "value": "ck_tok"}])
    tok, src = wait_for_token(page_ck, ["AccessToken"], timeout_s=0.1, poll_interval_s=0.05)
    assert (tok, src) == ("ck_tok", "cookie")


def test_browser_storage_outranks_temporary_login_response_token():
    page = FakeBrowserPage(local_storage={"X-AccessToken": "app_token"})
    tok, src = extract_token_from_browser(
        page,
        ["X-AccessToken"],
        token_holder={"value": "temporary_cas_token", "source": "login_response"},
    )
    assert (tok, src) == ("app_token", "localStorage")


def test_request_header_token_stays_authoritative():
    page = FakeBrowserPage(local_storage={"X-AccessToken": "stale_storage_token"})
    tok, src = extract_token_from_browser(
        page,
        ["X-AccessToken"],
        token_holder={"value": "live_header_token", "source": "request_header"},
    )
    assert (tok, src) == ("live_header_token", "request_header")
