import pytest

from h3.account_data import has_pcb_smt_coupon_pair, predict_pcb_smt
from h3 import three_d_coupon
from h3.three_d_coupon import (
    HIGH_VALUE_CODE, X_RESIN_CODE, component_complete, execute, scheduled,
)


@pytest.fixture(autouse=True)
def _coupon_page(monkeypatch):
    monkeypatch.setattr(three_d_coupon, "PAGE_URL", "https://example.test/freePrint")


class FakePage:
    def __init__(self, states, claims=None):
        self.states = states
        self.claims = claims or {}
        self.claimed = []

    def goto(self, *args, **kwargs):
        return None

    def evaluate(self, _script, payload):
        code = payload["form"].get("operationPromotionEnum")
        if payload["path"].endswith("enableReceiveFreeNew"):
            data = self.states.get(code)
        else:
            self.claimed.append(code)
            data = self.claims.get(code)
        return {"ok": data is not None, "status": 200 if data is not None else 503, "data": data}


def state(status, **extra):
    return {"code": 200, "success": True, "data": {"receiveStatus": status, **extra}}


def test_monthly_schedule_covers_daily_groups_only():
    for group in ("old1", "wudi20", "ld1", "yyy2", "ll3", "zh4", "test"):
        assert scheduled("2027-01-01", group)
    assert not scheduled("2027-01-02", "old1")
    assert not scheduled("2027-01-01", "gift_test")


def test_high_value_is_preferred_and_confirmed():
    page = FakePage(
        {HIGH_VALUE_CODE: state(2), X_RESIN_CODE: state(2)},
        {HIGH_VALUE_CODE: {"code": 200, "success": True, "message": "领取成功"}},
    )
    result = execute(page, "2027-01-01", "old1")
    assert result["complete"] and result["choice"] == "high_value"
    assert page.claimed == [HIGH_VALUE_CODE]


def test_unavailable_high_value_falls_back_to_x_resin():
    page = FakePage(
        {HIGH_VALUE_CODE: state(1), X_RESIN_CODE: state(2)},
        {X_RESIN_CODE: {"code": 200, "success": True, "message": "领取成功"}},
    )
    result = execute(page, "2027-02-01", "wudi1")
    assert result["complete"] and result["choice"] == "x_resin"
    assert page.claimed == [X_RESIN_CODE]


def test_wechat_binding_is_terminal_and_not_retried():
    page = FakePage({HIGH_VALUE_CODE: state(2, needWechatBindFlag=True), X_RESIN_CODE: state(2)})
    result = execute(page, "2027-03-01", "ll1")
    assert result["complete"] and result["wechat_required"] and not result["retryable"]
    assert component_complete(result, "2027-03-01", "ll1")
    assert page.claimed == []


def test_unknown_claim_result_is_retryable():
    page = FakePage({HIGH_VALUE_CODE: state(2), X_RESIN_CODE: state(2)})
    result = execute(page, "2027-04-01", "yyy1")
    assert not result["complete"] and result["retryable"]


def test_login_failure_is_not_misclassified_as_no_eligibility():
    failed = {"code": 401, "success": False, "message": "请先登录"}
    page = FakePage({HIGH_VALUE_CODE: failed, X_RESIN_CODE: failed})
    result = execute(page, "2027-05-01", "old1")
    assert result["status"] == "3D登录态未建立"
    assert not result["complete"] and result["retryable"]


def test_separate_pcb_and_smt_rows_are_recognized_as_bundle_history():
    expired = [
        {"name": "PCB高多层150元优惠券", "business_type": "PCB"},
        {"name": "满300减15元", "business_type": "SMT"},
    ]
    assert has_pcb_smt_coupon_pair(expired)
    prediction, reason = predict_pcb_smt({
        "invoice_fetch_success": True,
        "coupon_fetch_success": True,
        "pcb_order_fetch_success": True,
        "invoice_profile_exists": True,
        "pcb_total_amount": 91.79,
        "coupons": {"unused": [], "used": [], "expired": expired},
    })
    assert prediction == "很大可能"
    assert "已过期" in reason
