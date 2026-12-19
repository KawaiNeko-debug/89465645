import glob
import json
import os
from copy import copy

try:
    from goldbean_expiry import normalize_points_expiry, points_expiring_in_2026, nonnegative_number
except ImportError:
    from h3.goldbean_expiry import normalize_points_expiry, points_expiring_in_2026, nonnegative_number

try:
    from report_extensions import extend_workbook, main_order, source, SOURCE_HEADERS, season_message, season_issue
except ImportError:
    from h3.report_extensions import extend_workbook, main_order, source, SOURCE_HEADERS, season_message, season_issue
import re
import smtplib
import ssl
import sys
import time
from datetime import datetime, timedelta, timezone
from email.header import Header
from email.mime.text import MIMEText

try:
    from seventh_reward import (
        applies as reward_strategy_applies, is_target_coupon, SHELL_COUPON,
        safe_reward, monthly_summary, record_reward,
    )
except ImportError:
    from h3.seventh_reward import (
        applies as reward_strategy_applies, is_target_coupon, SHELL_COUPON,
        safe_reward, monthly_summary, record_reward,
    )

import requests
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

try:
    from feature_flags import SECKILL_ENABLED
except ImportError:
    from h3.feature_flags import SECKILL_ENABLED

try:
    from box_lottery import (
        box_lottery_complete as box_lottery_is_complete,
        is_box_lottery_required,
    )
    from account_data import empty_account_data, is_pcb_smt_coupon
    from campaign_vote import is_vote_date
    from listing_gift import should_claim_listing_gift, gift_result_success, gift_stock_exhausted
except ImportError:
    from h3.box_lottery import (
        box_lottery_complete as box_lottery_is_complete,
        is_box_lottery_required,
    )
    from h3.account_data import empty_account_data, is_pcb_smt_coupon
    from h3.campaign_vote import is_vote_date
    from h3.listing_gift import should_claim_listing_gift, gift_result_success, gift_stock_exhausted

try:
    from three_d_coupon import safe_result as safe_three_d_coupon, empty_result as empty_three_d_coupon
except ImportError:
    from h3.three_d_coupon import safe_result as safe_three_d_coupon, empty_result as empty_three_d_coupon

for stream_name in ("stdout", "stderr"):
    stream = getattr(sys, stream_name, None)
    if hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass


os.environ.setdefault("TZ", "Asia/Shanghai")
try:
    time.tzset()
except Exception:
    pass

RISK_CONTROL_MESSAGE = (
    os.getenv("RISK_CONTROL_MESSAGE") or "签到失败，疑似违反签到规则"
).strip()

STATUS_RED_FILL = PatternFill("solid", fgColor="F8696B")
STATUS_YELLOW_FILL = PatternFill("solid", fgColor="FFD966")
STATUS_BLUE_FILL = PatternFill("solid", fgColor="9DC3E6")
STATUS_GREEN_FILL = PatternFill("solid", fgColor="C6E0B4")
PRIZE_ALERT_FILL = PatternFill("solid", fgColor="F8696B")
FONT_GREEN = Font(color="008000")
FONT_RED = Font(color="C00000")
FONT_BLUE = Font(color="1F4E79")
FONT_DARK = Font(color="000000")


def truthy(value) -> bool:
    if value is True:
        return True
    if value is False or value is None:
        return False
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def safe_int(value, default=0) -> int:
    try:
        return int(str(value).strip())
    except Exception:
        return default


def safe_float(value, default=0.0) -> float:
    try:
        return float(str(value).strip())
    except Exception:
        return default


def date_part(value="") -> str:
    match = re.search(r"\d{4}-\d{2}-\d{2}", str(value or ""))
    return match.group(0) if match else ""


def default_group_name(group_number: int) -> str:
    return f"{group_number}组" if group_number > 0 else ""


def default_group_position(group_number: int, account_index: int) -> str:
    if group_number > 0 and account_index > 0:
        return f"{group_number}组账号{account_index}"
    return f"账号{account_index}" if account_index > 0 else "未知账号"


def mask_account(account: object) -> str:
    text = str(account or "").strip()
    if not text:
        return ""
    visible = 5
    return "*" * max(0, len(text) - visible) + text[-visible:]


def load_credential_lookup() -> tuple[dict[tuple[object, int], dict[str, str]], int]:
    lookup = {}
    total = 0
    group_filter_active = truthy(os.getenv("REPORT_GROUP_FILTER_ACTIVE"))
    requested_codes = {
        item.strip().lower()
        for item in str(os.getenv("REPORT_GROUP_CODES") or "").split(",")
        if item.strip()
    }
    try:
        requested_limits = {
            str(key).strip().lower(): max(0, safe_int(value, 0))
            for key, value in json.loads(
                os.getenv("REPORT_GROUP_LIMITS") or "{}"
            ).items()
        }
    except (AttributeError, json.JSONDecodeError):
        requested_limits = {}
    prefixes = ["old", "wudi", "ld", "yyy", "ll", "zh"]
    if group_filter_active and any(code.startswith("new") for code in requested_codes):
        prefixes.append("new")
    for prefix in prefixes:
        for slot in range(1, 21):
            group_code = f"{prefix}{slot}"
            if group_filter_active and group_code not in requested_codes:
                continue
            raw = os.getenv(group_code) or ""
            if not raw and prefix == "wudi":
                raw = os.getenv(f"new{slot}") or ""
            lines = [
                line.strip()
                for line in raw.splitlines()
                if line.strip() and "," in line
            ]
            limit = requested_limits.get(group_code)
            if limit is not None:
                lines = lines[:limit]
            for account_index, line in enumerate(lines, start=1):
                username, password = line.split(",", 1)
                lookup[(group_code, account_index)] = {
                    "username": username.strip(),
                    "password": password.strip(),
                }
                total += 1
            if limit is not None:
                for account_index in range(len(lines) + 1, limit + 1):
                    lookup[(group_code, account_index)] = {
                        "username": "*****",
                        "password": "",
                    }
                    total += 1
    raw_test = os.getenv("test") or os.getenv("TEST") or ""
    test_lines = [
        line.strip() for line in raw_test.splitlines() if line.strip() and "," in line
    ]
    for account_index, line in enumerate(test_lines, start=1):
        username, password = line.split(",", 1)
        lookup[("test", account_index)] = {
            "username": username.strip(),
            "password": password.strip(),
        }
        total += 1
    for group_number in range(1, 9):
        raw = os.getenv(f"ACCOUNTS_BATCH{group_number}", "") or ""
        for account_index, line in enumerate(raw.splitlines(), start=1):
            line = line.strip()
            if not line or "," not in line:
                continue
            username, password = line.split(",", 1)
            lookup[(group_number, account_index)] = {
                "username": username.strip(),
                "password": password.strip(),
            }
            total += 1
    return lookup, total


def load_account_lookup() -> tuple[dict[tuple[object, int], str], int]:
    credentials, total = load_credential_lookup()
    return {
        key: str(value.get("username") or "") for key, value in credentials.items()
    }, total


def confidential_passwords() -> set[str]:
    return {
        line.strip()
        for line in str(os.getenv("CONFIDENTIAL_PASSWORDS") or "").splitlines()
        if line.strip()
    }


def report_password(password: str) -> str:
    value = str(password or "")
    return "保密" if value and value in confidential_passwords() else value


def load_manifest(results_dir: str) -> dict:
    path = os.path.join(results_dir, "manifest.json")
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as file:
            return json.load(file)
    except Exception:
        return {}


def target_date_text(manifest: dict) -> str:
    if isinstance(manifest, dict) and manifest.get("target_date"):
        return str(manifest["target_date"]).strip()
    if isinstance(manifest, dict) and manifest.get("task_start_date"):
        return (
            date_part(manifest["task_start_date"])
            or str(manifest["task_start_date"]).strip()
        )
    return datetime.now().strftime("%Y-%m-%d")


def resolve_output_xlsx_path(results_dir: str, manifest: dict) -> str:
    filename = f"{target_date_text(manifest)}签到汇总.xlsx"
    configured_path = os.getenv("OUTPUT_XLSX_PATH") or ""
    if configured_path:
        return configured_path
    return os.path.join(results_dir, filename)


def find_json_files(results_dir: str) -> list[str]:
    paths = set()
    for path in glob.glob(os.path.join(results_dir, "**", "*.json"), recursive=True):
        if os.path.basename(path).lower() == "manifest.json":
            continue
        if os.path.isfile(path):
            paths.add(path)
    return sorted(paths)


def record_key(record: dict):
    group_code = str(record.get("group_code") or "").strip().lower()
    group_number = safe_int(record.get("group_number"), 0)
    account_index = safe_int(record.get("account_index"), 0)
    if group_code and account_index > 0:
        return group_code, account_index
    if group_number > 0 and account_index > 0:
        return group_number, account_index
    return None


def normalize_activity_records(value) -> dict:
    if not isinstance(value, dict):
        return {"seckill": [], "lottery": [], "exchange": []}

    normalized = {"seckill": [], "lottery": [], "exchange": []}
    activity_types = (
        (("seckill", 2), ("lottery", None)) if SECKILL_ENABLED else (("lottery", None),)
    )
    for key, limit in activity_types:
        rows = value.get(key)
        if not isinstance(rows, list):
            continue
        selected_rows = rows if limit is None else rows[:limit]
        for item in selected_rows:
            if not isinstance(item, dict):
                continue
            normalized[key].append(
                {
                    "title": str(
                        item.get("title")
                        or item.get("skuTitle")
                        or item.get("prizeTitle")
                        or ""
                    ).strip(),
                    "status_text": str(item.get("status_text") or "").strip(),
                    "claimed": truthy(item.get("claimed")),
                    "expiry_date": str(item.get("expiry_date") or "").strip(),
                }
            )
    exchange_rows = value.get("exchange")
    if isinstance(exchange_rows, list):
        for item in exchange_rows:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or item.get("goodsName") or "").strip()
            if not title:
                continue
            normalized["exchange"].append(
                {
                    "title": title,
                    "status": safe_int(item.get("status"), None),
                    "status_text": str(item.get("status_text") or "").strip(),
                    "quantity": max(1, safe_int(item.get("quantity"), 1)),
                    "points": safe_float(item.get("points"), 0.0),
                    "created_at": str(item.get("created_at") or "").strip(),
                }
            )
    return normalized


def normalize_record(
    record: dict, payload: dict, account_lookup: dict[tuple[object, int], str]
) -> dict:
    group_number = safe_int(record.get("group_number", payload.get("group_number")), 0)
    account_index = safe_int(record.get("account_index"), 0)
    group_code = (
        str(record.get("group_code") or payload.get("group_code") or "").strip().lower()
    )
    raw_username = str(
        account_lookup.get((group_code, account_index))
        or account_lookup.get((group_number, account_index))
        or record.get("username")
        or record.get("masked_username")
        or f"账号{account_index}"
    ).strip()
    username = raw_username
    detail_reason = str(record.get("detail_reason") or "").strip()
    risk_controlled = truthy(record.get("risk_controlled")) or (
        RISK_CONTROL_MESSAGE and RISK_CONTROL_MESSAGE in detail_reason
    )
    banned_account = truthy(record.get("banned_account"))
    legacy_banned_complete = (
        banned_account
        and "BANNED_ACCOUNTS" in detail_reason
        and not any(
            text in detail_reason
            for text in ("获取失败", "未完成", "Token提取失败", "执行异常")
        )
    )
    points_fetch_success = (
        truthy(record.get("points_fetch_success")) or legacy_banned_complete
    )
    activity_fetch_success = (
        truthy(record.get("activity_fetch_success")) or legacy_banned_complete
    )
    account_data_required = truthy(record.get("account_data_required"))
    account_data_fetch_success = truthy(record.get("account_data_fetch_success"))
    data_fetch_completed = (
        truthy(record.get("data_fetch_completed"))
        or (points_fetch_success and activity_fetch_success)
    ) and (not account_data_required or account_data_fetch_success)
    group_name = str(
        record.get("group_name")
        or payload.get("group_name")
        or payload.get("batch_name")
        or default_group_name(group_number)
    ).strip()
    group_position = str(
        record.get("group_position")
        or default_group_position(group_number, account_index)
    ).strip()
    task_start_date = str(
        record.get("task_start_date") or payload.get("task_start_date") or ""
    ).strip()
    sign_time = str(
        record.get("sign_time") or record.get("sign_completed_at") or ""
    ).strip()
    next_day_success = truthy(record.get("next_day_success")) or (
        truthy(record.get("sign_success"))
        and date_part(task_start_date)
        and date_part(sign_time)
        and date_part(sign_time) > date_part(task_start_date)
    )
    account_category = str(
        record.get("account_category") or payload.get("account_category") or ""
    ).strip()
    if group_code.startswith(("wudi", "new")):
        account_category = "无敌全干组"
    elif group_code.startswith("ld"):
        account_category = "立东全干组"
    elif group_code.startswith("yyy"):
        account_category = "YYY全干组"
    execution_mode = str(
        record.get("execution_mode") or payload.get("execution_mode") or ""
    ).strip()
    sign_skipped = truthy(record.get("sign_skipped")) or execution_mode == "skip_sign"
    vote_required = truthy(record.get("vote_required"))
    vote_success = truthy(record.get("vote_success"))
    vote_status = str(
        record.get("vote_status") or ("待执行" if vote_required else "非投票日期")
    ).strip()
    listing_gift_required = should_claim_listing_gift(task_start_date, group_code)
    listing_gift_status = str(record.get("listing_gift_status") or "").strip()
    if listing_gift_required and (not listing_gift_status or (
        truthy(record.get('listing_gift_success')) and not gift_result_success(record, task_start_date)
    )):
        listing_gift_status = "缺少礼包领取结果"
    elif not listing_gift_required:
        listing_gift_status = "非每月礼包领取日期或当前组不适用"
    box_lottery_required = is_box_lottery_required(
        task_start_date, group_code, record.get("assigned_date", "")
    )
    return {
        "account_index": account_index,
        "execution_order": safe_int(record.get("execution_order"), 0),
        "source_group": str(record.get("source_group") or group_code).strip().lower(),
        "batch_id": str(
            record.get("batch_id") or payload.get("batch_id") or ""
        ).strip(),
        "username": username,
        "password": "",
        "group_name": group_name,
        "group_number": group_number,
        "group_position": group_position,
        "group_code": group_code,
        "account_category": account_category,
        "execution_mode": execution_mode,
        "sign_skipped": sign_skipped,
        "sign_success": truthy(record.get("sign_success")),
        "sign_status": str(record.get("sign_status") or "").strip(),
        "initial_points": safe_float(record.get("initial_points"), 0.0),
        "final_points": safe_float(record.get("final_points"), 0.0),
        "points_expiry": normalize_points_expiry(record.get("points_expiry")),
        "points_reward": safe_float(record.get("points_reward"), 0.0),
        "box_lottery_points_reward": safe_float(
            record.get("box_lottery_points_reward"), 0.0
        ),
        "has_reward": truthy(record.get("has_reward")),
        "seventh_reward": record_reward({**record, 'group_code': group_code}),
        "password_error": truthy(record.get("password_error")),
        "account_format_error": truthy(record.get("account_format_error")),
        "account_format_reason": str(record.get("account_format_reason") or "").strip(),
        "risk_controlled": risk_controlled,
        "banned_account": banned_account,
        "points_fetch_success": points_fetch_success,
        "activity_fetch_success": activity_fetch_success,
        "data_fetch_completed": data_fetch_completed,
        "next_day_success": next_day_success,
        "task_start_date": task_start_date,
        "week_id": str(record.get("week_id") or "").strip(),
        "assigned_date": str(record.get("assigned_date") or "").strip(),
        "weekly_box_lottery": truthy(record.get("weekly_box_lottery")),
        "sign_completed_at": str(record.get("sign_completed_at") or "").strip(),
        "retry_count": safe_int(record.get("retry_count"), 0),
        "is_final_retry": truthy(record.get("is_final_retry")),
        "detail_reason": detail_reason,
        "sign_time": sign_time,
        "sign_ip": str(record.get("sign_ip") or "").strip(),
        "activity_records": normalize_activity_records(record.get("activity_records")),
        "account_data_required": account_data_required,
        "account_data_fetch_success": account_data_fetch_success,
        "account_data": record.get("account_data")
        if isinstance(record.get("account_data"), dict)
        else empty_account_data(),
        "listing_gift_required": listing_gift_required,
        "listing_gift_success": gift_result_success(record, task_start_date),
        "listing_gift_id": record.get("listing_gift_id"),
        "listing_gift_month": record.get("listing_gift_month"),
        "listing_gift_attempted": truthy(record.get("listing_gift_attempted")),
        "listing_gift_status": listing_gift_status,
        "listing_gift_time": str(record.get("listing_gift_time") or "").strip(),
        "listing_gift_detail": str(record.get("listing_gift_detail") or "").strip(),
        "vote_required": vote_required,
        "vote_success": vote_success,
        "vote_attempted": truthy(record.get("vote_attempted")),
        "vote_status": vote_status,
        "vote_time": str(record.get("vote_time") or "").strip(),
        "vote_product_sku": str(record.get("vote_product_sku") or "").strip(),
        "vote_product_name": str(record.get("vote_product_name") or "").strip(),
        "vote_detail": str(record.get("vote_detail") or "").strip(),
        "box_lottery_required": box_lottery_required,
        "season_lottery": record.get("season_lottery") if isinstance(record.get("season_lottery"), dict) else {},
        "three_d_coupon": safe_three_d_coupon(
            record.get("three_d_coupon"), task_start_date, group_code
        ),
        "box_lottery": record.get("box_lottery")
        if isinstance(record.get("box_lottery"), list)
        else [],
    }


def load_results(
    results_dir: str, account_lookup: dict[tuple[object, int], str]
) -> list[dict]:
    records_by_key = {}
    extras = []
    for path in find_json_files(results_dir):
        try:
            with open(path, "r", encoding="utf-8") as file:
                payload = json.load(file)
        except Exception:
            continue
        rows = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            continue
        for record in rows:
            if not isinstance(record, dict):
                continue
            normalized = normalize_record(record, payload, account_lookup)
            key = record_key(normalized)
            if key is None:
                extras.append(normalized)
            else:
                records_by_key[key] = normalized
    return list(records_by_key.values()) + extras


def build_missing_record(
    group_identity, account_index: int, username: str, task_date: str = ""
) -> dict:
    group_code = str(group_identity).lower() if isinstance(group_identity, str) else ""
    group_number = safe_int(group_identity, 0) if not group_code else 0
    if group_code.startswith("old"):
        category = "老号全干组"
    elif group_code.startswith(("wudi", "new")):
        category = "无敌全干组"
    elif group_code.startswith("ld"):
        category = "立东全干组"
    elif group_code.startswith("yyy"):
        category = "YYY全干组"
    elif group_code.startswith(("ll", "zh")):
        category = "同行不签到组"
    elif group_code == "test":
        category = "测试组"
    else:
        category = ""
    sign_skipped = group_code.startswith(("ll", "zh"))
    vote_required = is_vote_date(task_date)
    box_required = is_box_lottery_required(task_date, group_code)
    return {
        "account_index": account_index,
        "execution_order": account_index,
        "username": username,
        "password": "",
        "group_name": default_group_name(group_number),
        "group_number": group_number,
        "group_position": f"{group_code}账号{account_index}"
        if group_code
        else default_group_position(group_number, account_index),
        "group_code": group_code,
        "account_category": category,
        "execution_mode": "skip_sign" if sign_skipped else "full",
        "sign_skipped": sign_skipped,
        "sign_success": False,
        "sign_status": "签到异常",
        "initial_points": 0.0,
        "final_points": 0.0,
        "points_reward": 0.0,
        "box_lottery_points_reward": 0.0,
        "has_reward": False,
        "password_error": False,
        "account_format_error": False,
        "account_format_reason": "",
        "risk_controlled": False,
        "banned_account": False,
        "points_fetch_success": False,
        "activity_fetch_success": False,
        "data_fetch_completed": False,
        "next_day_success": False,
        "task_start_date": task_date,
        "sign_completed_at": "",
        "retry_count": 0,
        "is_final_retry": False,
        "detail_reason": "缺少签到结果",
        "sign_time": "",
        "sign_ip": "",
        "activity_records": {"seckill": [], "lottery": [], "exchange": []},
        "box_lottery_required": box_required,
        "box_lottery": [],
        "three_d_coupon": empty_three_d_coupon(task_date, group_code),
        "account_data_required": truthy(os.getenv("ACCOUNT_DATA_ENABLED", "false")),
        "account_data_fetch_success": False,
        "account_data": empty_account_data(),
        "listing_gift_required": should_claim_listing_gift(task_date, group_code),
        "listing_gift_success": False,
        "listing_gift_attempted": False,
        "listing_gift_status": "缺少每月礼包领取结果"
        if should_claim_listing_gift(task_date, group_code)
        else "非每月礼包领取日期或当前组不适用",
        "listing_gift_time": "",
        "listing_gift_detail": "",
        "vote_required": vote_required,
        "vote_success": False,
        "vote_attempted": False,
        "vote_status": "缺少投票结果" if vote_required else "非投票日期",
        "vote_time": "",
        "vote_product_sku": "",
        "vote_product_name": "",
        "vote_detail": "",
    }


def merge_records_with_expected(
    records: list[dict],
    account_lookup: dict[tuple[object, int], str],
    target_date: str = "",
) -> list[dict]:
    indexed = {}
    extras = []
    for record in records:
        key = record_key(record)
        if key is None:
            extras.append(record)
        else:
            indexed[key] = record

    if not account_lookup:
        return list(indexed.values()) + extras

    merged = []
    for key in sorted(account_lookup, key=lambda item: (str(item[0]), item[1])):
        record = indexed.pop(key, None)
        if record is None:
            merged.append(
                build_missing_record(key[0], key[1], account_lookup[key], target_date)
            )
            continue
        if not record.get("username"):
            record["username"] = account_lookup[key]
        merged.append(record)

    unexpected = sorted(
        list(indexed.values()) + extras,
        key=lambda item: (
            safe_int(item.get("group_number"), 999999),
            safe_int(item.get("account_index"), 999999),
            str(item.get("username") or ""),
        ),
    )
    merged.extend(unexpected)
    return merged


def status_label(record: dict) -> str:
    if (record.get('execution_mode') == 'gift_recovery'
            and not truthy(record.get('password_error'))
            and not truthy(record.get('account_format_error'))):
        return '仅补领每月礼包'
    raw_status = str(record.get("sign_status") or "")
    if truthy(record.get("account_format_error")):
        return "账号错误"
    if truthy(record.get("banned_account")):
        if not truthy(record.get("data_fetch_completed")):
            return "签到异常"
        return "账号封禁"
    if truthy(record.get("sign_skipped")):
        return (
            "按配置跳过签到"
            if truthy(record.get("data_fetch_completed"))
            else "取数异常"
        )
    if truthy(record.get("next_day_success")):
        return "签到成功但次日"
    if truthy(record.get("risk_controlled")):
        return "签到风控"
    if truthy(record.get("sign_success")):
        return "签到成功"
    if truthy(record.get("password_error")) or any(
        keyword in raw_status for keyword in ("失败", "错误", "Token", "token")
    ):
        return "签到失败"
    return "签到异常"


def detail_reason(record: dict) -> str:
    reason = str(record.get("detail_reason") or "").strip()
    if reason:
        return reason
    if record.get("risk_controlled"):
        return RISK_CONTROL_MESSAGE
    if record.get("sign_status"):
        return str(record["sign_status"]).strip()
    return "签到异常"


def detail_text(record: dict) -> str:
    if truthy(record.get("banned_account")):
        reason = str(record.get("detail_reason") or "").strip()
        if reason:
            return reason
        status = str(record.get("sign_status") or "").strip()
        return f"账号在封禁列表中，已跳过签到；数据获取失败：{status or '未知异常'}"
    if truthy(record.get("sign_skipped")):
        return str(
            record.get("detail_reason")
            or record.get("sign_status")
            or "同行组按配置跳过签到"
        ).strip()
    if truthy(record.get("sign_success")):
        reason = str(record.get("detail_reason") or "").strip()
        activity_failure_markers = (
            "秒杀数据获取失败",
            "抽奖数据获取失败",
            "奖品过期记录获取失败",
            "兑换记录获取失败",
            "活动数据抓取异常",
            "会员资料接口未完整返回",
            "会员中心 SSO 未建立",
        )
        if any(marker in reason for marker in activity_failure_markers):
            status = str(record.get("sign_status") or "签到成功").strip()
            return f"{status}；{reason}" if status not in reason else reason
        return str(record.get("sign_status") or "签到成功").strip()
    return detail_reason(record)


def is_problem_record(record: dict) -> bool:
    three_d = record.get("three_d_coupon") if isinstance(record.get("three_d_coupon"), dict) else {}
    if season_issue(record):
        return True
    return (
        truthy(record.get("account_format_error"))
        or status_sort_bucket(record) == 0
        or not truthy(record.get("data_fetch_completed"))
        or (
            truthy(record.get("listing_gift_required"))
            and not truthy(record.get("listing_gift_success"))
        )
        or (
            truthy(record.get("vote_required"))
            and not truthy(record.get("vote_success"))
        )
        or not box_lottery_complete(record)
        or (record_reward(record)['required']
            and (not record_reward(record)['complete']
                 or record_reward(record)['interface_failed']))
        or (truthy(three_d.get("required")) and truthy(three_d.get("retryable"))
            and not truthy(three_d.get("complete")))
    )


def problem_reason(record: dict) -> str:
    reasons = []
    if season_issue(record):
        reasons.append('有料季：' + str((record.get('season_lottery') or {}).get('status') or '未检测'))
    if truthy(record.get("account_format_error")):
        reasons.append(
            str(
                record.get("account_format_reason")
                or "账号错误：检测到11位手机号，请改用客编"
            ).strip()
        )
    if status_sort_bucket(record) == 0 and not truthy(record.get("risk_controlled")):
        reasons.append(detail_reason(record))
    if truthy(record.get("listing_gift_required")) and not truthy(
        record.get("listing_gift_success")
    ):
        reasons.append(
            str(
                record.get("listing_gift_status")
                or record.get("listing_gift_detail")
                or "礼包领取未完成"
            ).strip()
        )
    if not truthy(record.get("data_fetch_completed")):
        reasons.append("账号数据获取未完成")
    if truthy(record.get("vote_required")) and not truthy(record.get("vote_success")):
        if not is_vote_conflict_record(record):
            reasons.append(
                str(
                    record.get("vote_status")
                    or record.get("vote_detail")
                    or "投票未完成"
                ).strip()
            )
    if not box_lottery_complete(record):
        reasons.append("纸盒抽奖未完成")
    reward = record_reward(record)
    if reward['required'] and (not reward['complete'] or reward['interface_failed']):
        reasons.append('七天奖励：' + reward['status'])
    three_d = record.get("three_d_coupon") if isinstance(record.get("three_d_coupon"), dict) else {}
    if truthy(three_d.get("required")) and truthy(three_d.get("retryable")) and not truthy(three_d.get("complete")):
        reasons.append('3D打印券：' + str(three_d.get('status') or '领取未完成'))
    return "；".join(dict.fromkeys(reason for reason in reasons if reason))


def is_vote_conflict_record(record: dict) -> bool:
    if not truthy(record.get("vote_required")) or truthy(record.get("vote_success")):
        return False
    text = f"{record.get('vote_status') or ''} {record.get('vote_detail') or ''}"
    return "\u672c\u671f\u5df2\u9501\u5b9a\u5176\u4ed6\u5546\u54c1" in text


def vote_conflict_label(record: dict) -> str:
    marker = "\u672c\u671f\u5df2\u9501\u5b9a\u5176\u4ed6\u5546\u54c1"
    for value in (record.get("vote_status"), record.get("vote_detail")):
        text = str(value or "").strip()
        index = text.find(marker)
        if index < 0:
            continue
        suffix = text[index + len(marker) :].strip(" ：:，,；;")
        # status and detail often contain the same sentence.  Only retain the
        # first product code instead of repeating the entire conflict reason.
        suffix = suffix.split(marker, 1)[0].strip(" ：:，,；;")
        return f"{marker}{(' ' + suffix) if suffix else ''}"
    return marker


def append_vote_conflict_summary(lines: list[str], records: list[dict]) -> None:
    grouped = {}
    for record in records:
        if is_vote_conflict_record(record):
            label = vote_conflict_label(record)
            grouped[label] = grouped.get(label, 0) + 1
    for label, count in sorted(grouped.items()):
        lines.append(f"{count}\u4e2a\u8d26\u53f7：投票失败：{label}❌")


def append_compact_problem_summary(lines: list[str], records: list[dict]) -> None:
    grouped = {}
    for record in records:
        reason = problem_reason(record).strip()
        if reason:
            grouped[reason] = grouped.get(reason, 0) + 1
    for reason, count in sorted(grouped.items(), key=lambda item: (-item[1], item[0])):
        lines.append(f"{count}个账号：{reason}❌")


def status_sort_bucket(record: dict) -> int:
    label = status_label(record)
    if label in {"账号错误", "签到失败", "签到异常", "签到风控", "取数异常"}:
        return 0
    if label == "签到成功但次日":
        return 1
    return 2


def sort_records(records: list[dict]) -> list[dict]:
    return sorted(
        records,
        key=lambda item: (
            status_sort_bucket(item),
            -safe_float(item.get("final_points"), 0.0),
            safe_int(item.get("group_number"), 999999),
            safe_int(item.get("account_index"), 999999),
            str(item.get("username") or ""),
        ),
    )


def format_percent(value: float) -> str:
    return f"{value:.1f}".rstrip("0").rstrip(".")


def build_summary(records: list[dict], expected_total: int) -> dict:
    total = expected_total or len(records)
    success = sum(
        1 for item in records if status_label(item) in {"签到成功", "签到成功但次日"}
    )
    banned = sum(1 for item in records if status_label(item) == "账号封禁")
    next_day = sum(1 for item in records if status_label(item) == "签到成功但次日")
    risk = sum(1 for item in records if status_label(item) == "签到风控")
    failed = sum(1 for item in records if status_label(item) == "签到失败")
    abnormal = sum(1 for item in records if status_label(item) == "签到异常")
    skipped = sum(1 for item in records if status_label(item) == "按配置跳过签到")
    reward = sum(safe_float(item.get("points_reward"), 0.0) for item in records)
    box_lottery_reward = sum(
        max(0.0, safe_float(item.get("box_lottery_points_reward"), 0.0))
        for item in records
    )
    sign_reward = reward - box_lottery_reward
    success_rate = (success / total * 100) if total > 0 else 0.0
    listing_gift_required = sum(
        1 for item in records if truthy(item.get("listing_gift_required"))
    )
    listing_gift_success = sum(
        1
        for item in records
        if truthy(item.get("listing_gift_required"))
        and truthy(item.get("listing_gift_success"))
    )
    box_lottery_required = sum(
        1 for item in records if truthy(item.get("box_lottery_required"))
    )
    box_lottery_success = sum(
        1
        for item in records
        if truthy(item.get("box_lottery_required")) and box_lottery_complete(item)
    )
    box_summary = summarize_box_lottery(records)
    wudi_records = [item for item in records if reward_strategy_applies(item.get('group_code'))]
    rewards = [record_reward(item) for item in wudi_records]
    three_d_rows = [
        item.get("three_d_coupon") or {}
        for item in records
        if truthy((item.get("three_d_coupon") or {}).get("required"))
    ]
    return {
        "total": total,
        "success": success,
        "banned": banned,
        "next_day": next_day,
        "risk": risk,
        "failed": failed,
        "abnormal": abnormal,
        "skipped": skipped,
        "problem_count": sum(1 for item in records if is_problem_record(item)),
        "reward": reward,
        "sign_reward": sign_reward,
        "box_lottery_reward": box_lottery_reward,
        "success_rate": success_rate,
        "listing_gift_required": listing_gift_required,
        "listing_gift_success": listing_gift_success,
        "listing_gift_stock_exhausted": sum(
            1 for item in records
            if truthy(item.get("listing_gift_required")) and gift_stock_exhausted(item)
        ),
        "box_lottery_required": box_lottery_required,
        "box_lottery_success": box_lottery_success,
        **box_summary,
        'seventh_enabled': bool(wudi_records) or os.getenv('SUMMARY_CATEGORY') == '无敌全干组',
        'seventh_coupon_accounts': sum(item['choice'] == 'coupon' for item in rewards),
        'seventh_fallback_accounts': sum(item['fallback'] and item['choice'] == 'beans' for item in rewards),
        'seventh_already_received': sum(item['status'] == '奖励已领取' for item in rewards),
        'seventh_interface_failures': sum(item['interface_failed'] for item in rewards),
        'seventh_period_limits': sum(item['period_limited'] for item in rewards),
        'three_d_required': len(three_d_rows),
        'three_d_high_value': sum(item.get('choice') == 'high_value' and item.get('complete') for item in three_d_rows),
        'three_d_x_resin': sum(item.get('choice') == 'x_resin' and item.get('complete') for item in three_d_rows),
        'three_d_wechat_skipped': sum(bool(item.get('wechat_required')) for item in three_d_rows),
        'three_d_unfinished': sum(bool(item.get('retryable')) and not bool(item.get('complete')) for item in three_d_rows),
    }


def build_stats_lines(summary: dict) -> list[str]:
    lines = [
        "📈 总体统计",
        f"  ├── 总账号数: {summary['total']}",
        f"  ├── 签到成功: {summary['success']}/{summary['total']}",
        f"  ├── 次日成功: {summary['next_day']}",
        f"  ├── 按配置跳过签到: {summary['skipped']}",
        f"  ├── 账号封禁: {summary['banned']}",
        f"  ├── 每月礼包完成: {summary['listing_gift_success']}/{summary['listing_gift_required']}",
        f"  ├── 每月礼包券余量不足（不再重试）: {summary['listing_gift_stock_exhausted']}个账号",
    ]
    if summary["box_lottery_required"]:
        lines.extend(
            [
                f"  ├── 抽奖成功: {summary['box_draw_success']}/{summary['box_lottery_required']}",
                f"  ├── 无抽奖次数账号数: {summary['box_no_chance']}",
                f"  ├── 有中奖记录账号: {summary['box_winning_accounts']}",
                f"  ├── 抽奖结果总数: {summary['box_result_count']}",
                f"  ├── 盲盒优惠券种类: {summary['box_coupon_type_count']}",
                f"  ├── 盲盒优惠券发放: {summary['box_coupon_total']}",
                f"  ├── 未抽完账号: {summary['box_unfinished']}",
                f"  ├── 签到获得 +{summary['sign_reward']:.1f} 🌽",
                f"  ├── 纸盒抽奖获得 +{summary['box_lottery_reward']:.1f} 🌽",
                f"  ├── 抽奖成功率: {format_percent(summary['box_draw_success_rate'])}%",
            ]
        )
    if summary.get('seventh_enabled'):
        monthly = summary.get('seventh_monthly')
        lines.extend([
            f"  ├── 本月加急减免券已领取: {monthly['acquired'] if monthly else '数据不足'}",
            f"  ├── 距离30张还差: {monthly['remaining'] if monthly else '数据不足'}",
            f"  ├── 选择加急减免券账号数: {summary['seventh_coupon_accounts']}",
            f"  ├── 奖励不可选而选择金豆账号数: {summary['seventh_fallback_accounts']}",
            f"  ├── 七天奖励已经领取账号数: {summary['seventh_already_received']}",
            f"  ├── 七天奖励接口失败: {summary['seventh_interface_failures']}",
            f"  ├── 七天奖励周期限制: {summary['seventh_period_limits']}",
        ])
        if monthly and monthly.get('unknown'):
            lines.append(f"  ├── 领取结果待核实（不计入已领取）: {monthly['unknown']}")
    if summary.get('three_d_required'):
        lines.extend([
            f"  ├── 3D高价值券完成: {summary['three_d_high_value']}",
            f"  ├── 3D X树脂券完成: {summary['three_d_x_resin']}",
            f"  ├── 3D需绑定微信跳过: {summary['three_d_wechat_skipped']}",
            f"  ├── 3D打印券未完成: {summary['three_d_unfinished']}",
        ])
    lines.extend(
        [
            f"  ├── 总计获得 +{summary['reward']:.1f} 🌽",
            f"  └── 签到成功率: {format_percent(summary['success_rate'])}%",
        ]
    )
    return lines


def build_box_lottery_lines(summary: dict) -> list[str]:
    if not summary.get("box_lottery_required"):
        return []
    lines = ["", "🎁 奖品分布"]
    prize_counts = summary.get("box_prize_counts") or {}
    if prize_counts:
        items = list(prize_counts.items())
        for index, (name, count) in enumerate(items):
            branch = "└──" if index == len(items) - 1 else "├──"
            lines.append(f"  {branch} {name}: {count}")
    else:
        lines.append("  └── 无中奖奖品")

    lines.extend(["", "🎟️ 盲盒优惠券"])
    coupon_counts = summary.get("box_coupon_counts") or {}
    if coupon_counts:
        items = list(coupon_counts.items())
        for index, (name, count) in enumerate(items):
            branch = "└──" if index == len(items) - 1 else "├──"
            lines.append(f"  {branch} {name}: {count} 个账号")
    else:
        lines.append("  └── 无优惠券奖品")
    return lines


def _build_message(
    records: list[dict], manifest: dict, expected_total: int
) -> tuple[str, dict]:
    sorted_records = sort_records(records)
    summary = build_summary(sorted_records, expected_total)
    if truthy(os.getenv('REPORT_GIFT_ONLY')):
        failures = {}
        for row in sorted_records:
            reason = ''
            if truthy(row.get('password_error')):
                reason = '密码错误'
            elif truthy(row.get('account_format_error')):
                reason = '账号错误：检测到11位手机号，请改用客编'
            elif gift_stock_exhausted(row):
                reason = '每月礼包券余量不足（不再重试）'
            elif not gift_result_success(row):
                reason = '每月礼包领取未完成'
            elif not (row.get('account_data') or {}).get('coupon_fetch_success'):
                reason = '优惠券列表刷新未完成'
            if reason:
                failures[reason] = failures.get(reason, 0) + 1
        lines = ['每月礼包专项补领（未重复执行签到、投票或抽奖）']
        lines.extend(f'{count}个账号：{reason}' for reason, count in failures.items())
        refreshed = sum(bool((row.get('account_data') or {}).get('coupon_fetch_success'))
                        for row in sorted_records)
        lines.extend([f"总账号数: {summary['total']}",
                      f"每月礼包完成: {summary['listing_gift_success']}/{summary['listing_gift_required']}",
                      f"券余量不足（不再重试）: {summary['listing_gift_stock_exhausted']}个账号",
                      f'优惠券列表刷新完成: {refreshed}'])
        return '\n'.join(lines), summary
    summary['seventh_monthly'] = manifest.get('seventh_reward_monthly')
    problem_records = [record for record in sorted_records if is_problem_record(record)]
    conflict_records = [
        record for record in problem_records if is_vote_conflict_record(record)
    ]
    visible_problem_records = [
        record for record in problem_records if problem_reason(record)
    ]
    category_label = str(os.getenv("SUMMARY_CATEGORY_LABEL") or "").strip()
    recovery_excluded = [
        item.strip()
        for item in str(os.getenv("SUMMARY_RECOVERY_EXCLUDED_GROUPS") or "").split(",")
        if item.strip()
    ]
    recovery_notice = ""
    if recovery_excluded:
        recovery_notice = (
            f"{category_label or '本类别'}：本次为中断恢复链，未包含前序组 "
            f"{','.join(recovery_excluded)}，因此无法取得这些组的本次结果"
        )

    if category_label and not sorted_records and expected_total == 0:
        lines = [f"{category_label}：本次未配置账号"]
        lines.extend(build_stats_lines(summary))
        lines.extend(build_box_lottery_lines(summary))
        return "\n".join(lines), summary

    if recovery_notice and not sorted_records:
        lines = [recovery_notice]
        lines.extend(build_stats_lines(summary))
        lines.extend(build_box_lottery_lines(summary))
        return "\n".join(lines), summary

    if problem_records and not visible_problem_records:
        lines = []
        append_vote_conflict_summary(lines, conflict_records)
        if not lines:
            lines = ["NO❗今天出现问题了捏"]
        lines.extend(build_stats_lines(summary))
        lines.extend(build_box_lottery_lines(summary))
        return "\n".join(lines), summary

    if visible_problem_records:
        lines = ["NO❗今天出现问题了捏"]
        if recovery_notice:
            lines.append(recovery_notice)
        append_compact_problem_summary(lines, visible_problem_records)
        append_vote_conflict_summary(lines, conflict_records)
        lines.extend(build_stats_lines(summary))
        lines.extend(build_box_lottery_lines(summary))
        return "\n".join(lines), summary

    if not sorted_records:
        lines = ["NO❗今天出现问题了捏", "未读取到任何签到结果❌"]
        lines.extend(build_stats_lines(summary))
        lines.extend(build_box_lottery_lines(summary))
        return "\n".join(lines), summary

    lines = ["喵喵~今天一切正常捏"]
    if recovery_notice:
        lines.insert(0, recovery_notice)
    lines.extend(build_stats_lines(summary))
    lines.extend(build_box_lottery_lines(summary))
    return "\n".join(lines), summary


def build_message(records, manifest, expected_total):
    message, summary = _build_message(records, manifest, expected_total)
    extra = season_message(records)
    return message + ('\n\n' + extra if extra else ''), summary


def redact_accounts_for_log(message: str, records: list[dict]) -> str:
    redacted = str(message or "")
    usernames = sorted(
        {
            str(record.get("username") or "")
            for record in records
            if record.get("username")
        },
        key=len,
        reverse=True,
    )
    for username in usernames:
        redacted = redacted.replace(username, mask_account(username))
    return redacted


def color_for_points(points: float):
    if points > 2000:
        return PatternFill("solid", fgColor="F8696B")
    if points > 1000:
        return PatternFill("solid", fgColor="FFD966")
    if points > 500:
        return PatternFill("solid", fgColor="9DC3E6")
    if points < 200:
        return PatternFill("solid", fgColor="C6E0B4")
    if 200 <= points < 300:
        return PatternFill("solid", fgColor="DAF2D0")
    if 300 <= points <= 500:
        return PatternFill("solid", fgColor="F4CCCC")
    return None


def font_for_status(label: str) -> Font:
    if label in {"账号错误", "签到失败", "签到异常", "签到风控"}:
        return Font(color="FFFFFF", bold=True)
    if label == "签到成功但次日":
        return Font(color="9C6500", bold=True)
    if label == "账号封禁":
        return Font(color="FFFFFF", bold=True)
    if label in {"签到成功", "按配置跳过签到"}:
        return FONT_GREEN
    return FONT_DARK


def fill_for_status(label: str):
    if label in {"账号错误", "签到失败", "签到异常", "签到风控"}:
        return STATUS_RED_FILL
    if label == "签到成功但次日":
        return STATUS_YELLOW_FILL
    if label == "账号封禁":
        return STATUS_BLUE_FILL
    return None


def font_for_vote_status(record: dict) -> Font:
    if truthy(record.get("vote_success")):
        return FONT_GREEN
    if truthy(record.get("vote_required")):
        return FONT_RED
    return FONT_DARK


def font_for_claim_status(value: str) -> Font:
    text = str(value or "")
    if "已经领取" in text or "领取成功" in text or "无奖励" in text:
        return FONT_GREEN
    if (
        "未领取" in text
        or "暂未领取" in text
        or "已过期" in text
        or "失败" in text
        or "结果未知" in text
    ):
        return FONT_RED
    return FONT_DARK


def fill_for_prize(value: str):
    text = re.sub(r"\s+", "", str(value or ""))
    if not text or text == "6金豆":
        return None
    return PRIZE_ALERT_FILL


def activity_status_text(item: dict) -> str:
    status_text = str(item.get("status_text") or "").strip()
    if status_text:
        return status_text
    if truthy(item.get("claimed")):
        return "已经领取"
    expiry_date = str(item.get("expiry_date") or "").strip()
    return f"未领取 {expiry_date}".strip() if expiry_date else "未领取"


def activity_columns(record: dict) -> list[str]:
    activity = normalize_activity_records(record.get("activity_records"))
    values = []
    activity_types = (
        (("seckill", 2), ("lottery", None)) if SECKILL_ENABLED else (("lottery", None),)
    )
    for key, limit in activity_types:
        rows = activity.get(key) or []
        count = limit if limit is not None else len(rows)
        for index in range(count):
            item = rows[index] if index < len(rows) else {}
            if item:
                values.extend(
                    [str(item.get("title") or "").strip(), activity_status_text(item)]
                )
            else:
                values.extend(["", ""])
    return values


def box_lottery_columns(record: dict) -> list[str]:
    rows = (
        record.get("box_lottery") if isinstance(record.get("box_lottery"), list) else []
    )
    values = []
    for index in range(2):
        item = (
            rows[index] if index < len(rows) and isinstance(rows[index], dict) else {}
        )
        prizes = item.get("prizes") if isinstance(item.get("prizes"), list) else []
        prize_text = "\n".join(
            str(prize.get("name") or prize.get("prizeTitle") or "").strip()
            for prize in prizes
            if isinstance(prize, dict)
        )
        status = "；".join(
            value
            for value in (
                str(item.get("draw_status") or "").strip(),
                str(item.get("claim_status") or "").strip(),
                str(item.get("claim_detail") or "").strip(),
            )
            if value
        )
        values.extend([prize_text, status])
    return values


def box_lottery_complete(record: dict) -> bool:
    return box_lottery_is_complete(
        truthy(record.get("box_lottery_required")), record.get("box_lottery")
    )


def box_prize_name(prize: dict) -> str:
    return str(prize.get("name") or prize.get("prizeTitle") or "未命名奖励").strip()


def box_prize_quantity(prize: dict) -> int:
    value = (
        prize.get("quantity")
        or prize.get("prizeNum")
        or prize.get("num")
        or prize.get("count")
        or 1
    )
    return max(1, safe_int(value, 1))


def is_box_coupon_prize(prize: dict) -> bool:
    prize_type = prize.get("prize_type", prize.get("prizeType"))
    if str(prize_type).strip() == "2":
        return True
    type_text = str(prize_type or "").strip().lower()
    if any(marker in type_text for marker in ("coupon", "voucher", "优惠券")):
        return True
    return "券" in box_prize_name(prize)


def summarize_box_lottery(records: list[dict]) -> dict:
    required_records = [
        item for item in records if truthy(item.get("box_lottery_required"))
    ]
    prize_counts = {}
    coupon_counts = {}
    winning_accounts = 0
    draw_success = 0
    for record in required_records:
        rows = (
            record.get("box_lottery")
            if isinstance(record.get("box_lottery"), list)
            else []
        )
        if len(rows) >= 2 and all(
            isinstance(item, dict) and truthy(item.get("draw_success"))
            for item in rows[:2]
        ):
            draw_success += 1
        account_coupon_names = set()
        has_prize = False
        for draw in rows:
            if not isinstance(draw, dict):
                continue
            prizes = draw.get("prizes") if isinstance(draw.get("prizes"), list) else []
            for prize in prizes:
                if not isinstance(prize, dict):
                    continue
                name = box_prize_name(prize)
                quantity = box_prize_quantity(prize)
                has_prize = True
                prize_counts[name] = prize_counts.get(name, 0) + quantity
                if is_box_coupon_prize(prize):
                    account_coupon_names.add(name)
        if has_prize:
            winning_accounts += 1
        for name in account_coupon_names:
            coupon_counts[name] = coupon_counts.get(name, 0) + 1
    prize_counts = dict(
        sorted(prize_counts.items(), key=lambda item: (-item[1], item[0]))
    )
    coupon_counts = dict(
        sorted(coupon_counts.items(), key=lambda item: (-item[1], item[0]))
    )
    coupon_total = sum(
        quantity
        for record in required_records
        for draw in (record.get("box_lottery") or [])
        if isinstance(draw, dict)
        for prize in (draw.get("prizes") or [])
        if isinstance(prize, dict) and is_box_coupon_prize(prize)
        for quantity in (box_prize_quantity(prize),)
    )
    try:
        from h3.weekly_box_schedule import no_chance
    except ImportError:
        from weekly_box_schedule import no_chance
    no_chance_count = sum(no_chance(item.get('box_lottery')) for item in required_records)
    unfinished = sum(not box_lottery_complete(item) or any(
        draw.get('draw_status') == '结果未知' for draw in item.get('box_lottery', [])
        if isinstance(draw, dict)
    ) for item in required_records)
    required = len(required_records)
    return {
        "box_draw_success": draw_success,
        "box_winning_accounts": winning_accounts,
        "box_result_count": sum(prize_counts.values()),
        "box_coupon_type_count": len(coupon_counts),
        "box_coupon_total": coupon_total,
        "box_unfinished": unfinished,
        "box_no_chance": no_chance_count,
        "box_draw_success_rate": (draw_success / required * 100) if required else 0.0,
        "box_prize_counts": prize_counts,
        "box_coupon_counts": coupon_counts,
    }


def max_lottery_count(records: list[dict]) -> int:
    return max(
        (
            len(
                (
                    normalize_activity_records(record.get("activity_records")).get(
                        "lottery"
                    )
                    or []
                )
            )
            for record in records
        ),
        default=0,
    )


def exchange_prize_titles(records: list[dict]) -> list[str]:
    titles = []
    seen = set()
    for record in sort_records(records):
        for item in normalize_activity_records(record.get("activity_records")).get(
            "exchange", []
        ):
            title = str(item.get("title") or "").strip()
            if title and title not in seen:
                seen.add(title)
                titles.append(title)
    return titles


def exchange_detail_text(item: dict) -> str:
    quantity = max(1, safe_int(item.get("quantity"), 1))
    created_at = str(item.get("created_at") or "").strip()
    points = safe_float(item.get("points"), 0.0)
    values = [f"{quantity}件"]
    if created_at:
        values.append(created_at)
    if points:
        values.append(f"{points:g}金豆")
    return "，".join(values)


def exchange_columns(record: dict, prize_titles: list[str]) -> list[str]:
    grouped = {}
    for item in normalize_activity_records(record.get("activity_records")).get(
        "exchange", []
    ):
        grouped.setdefault(str(item.get("title") or "").strip(), []).append(item)
    values = []
    for title in prize_titles:
        rows = grouped.get(title, [])
        values.extend(
            [
                "\n".join(exchange_detail_text(item) for item in rows),
                "\n".join(str(item.get("status_text") or "").strip() for item in rows),
            ]
        )
    return values


def fill_for_exchange_status(value: str):
    statuses = {line.strip() for line in str(value or "").splitlines() if line.strip()}
    if "已退回" in statuses:
        return STATUS_RED_FILL
    if statuses.intersection({"已兑换待发货", "已确认收货"}):
        return STATUS_GREEN_FILL
    if "已兑换" in statuses:
        return STATUS_YELLOW_FILL
    return None


def coupon_summary_text(coupons: list[dict]) -> str:
    values = []
    for coupon in coupons or []:
        detail = str(coupon.get("name") or "未命名优惠券").strip()
        business = str(coupon.get("business_type") or "").strip()
        expiry = str(coupon.get("expires_at") or "").strip()
        rule = str(coupon.get("rule_text") or "").strip()
        if business:
            detail += f"（{business}）"
        if expiry:
            detail += f"，过期：{expiry}"
        if rule:
            detail += f"，规则：{rule}"
        values.append(detail)
    return "\n".join(values)


def invoice_amount_text(value) -> str:
    if value in (None, ""):
        return ""
    number = safe_float(value, None)
    return str(value) if number is None else f"{number:g}"


def safe_sheet_title(raw: str, used: set[str]) -> str:
    title = (
        re.sub(r"[\\/*?:\[\]]", "_", str(raw or "未命名优惠券")).strip()
        or "未命名优惠券"
    )
    title = title[:31]
    candidate = title
    serial = 2
    while candidate.lower() in {item.lower() for item in used}:
        suffix = f"_{serial}"
        candidate = f"{title[: 31 - len(suffix)]}{suffix}"
        serial += 1
    used.add(candidate)
    return candidate


def parse_coupon_datetime(value, end_of_day=False):
    text = str(value or "").strip()
    if not text:
        return None
    normalized = text.replace("/", "-").replace("T", " ")
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    if end_of_day and re.fullmatch(r"\d{4}-\d{2}-\d{2}", normalized):
        normalized += " 23:59:59"
    for candidate in (normalized, normalized[:19], normalized[:10]):
        try:
            parsed = datetime.fromisoformat(candidate)
            if parsed.tzinfo is None:
                return parsed.replace(tzinfo=timezone(timedelta(hours=8)))
            return parsed.astimezone(timezone(timedelta(hours=8)))
        except ValueError:
            continue
    return None


def is_current_coupon(coupon: dict, now=None) -> bool:
    if not isinstance(coupon, dict):
        return False
    if str(coupon.get("status_key") or "unused").lower() != "unused":
        return False
    now = now or datetime.now(timezone(timedelta(hours=8)))
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone(timedelta(hours=8)))
    else:
        now = now.astimezone(timezone(timedelta(hours=8)))
    valid_from = parse_coupon_datetime(coupon.get("valid_from"))
    expires_at = parse_coupon_datetime(coupon.get("expires_at"), end_of_day=True)
    return not (valid_from and valid_from > now) and not (
        expires_at and expires_at < now
    )


def is_current_pcb_smt_coupon(coupon: dict, now=None) -> bool:
    return is_pcb_smt_coupon(coupon) and is_current_coupon(coupon, now)


def invoice_profile_status(record: dict) -> str:
    return str(
        (record.get("account_data") or {}).get("invoice_profile_status") or "数据不足"
    )


def style_invoice_profile_cell(cell):
    cell.font = (
        FONT_GREEN
        if cell.value == "有"
        else (FONT_RED if cell.value == "无" else FONT_BLUE)
    )


def coupon_sheet_row_sort_key(row: tuple, points_index: int, risk_index: int = 3) -> tuple:
    account, password, invoice_status, *details = row
    points = nonnegative_number(row[points_index])
    invoice_rank = {"有": 0, "数据不足": 1, "未知": 1, "无": 2}.get(
        str(invoice_status).strip(), 1
    )
    return (
        invoice_rank,
        0 if truthy(row[risk_index]) else 1,
        points is None,
        points if points is not None else 0.0,
        str(account).strip(),
        *(str(value or "") for value in details),
    )


def mark_no_profile_row_red(sheet, row_index: int, invoice_column: int = 4) -> None:
    if str(sheet.cell(row_index, invoice_column).value or "").strip() != "无":
        return
    for cell in sheet[row_index]:
        font = copy(cell.font)
        font.color = "C00000"
        cell.font = font


def coupon_points(record: dict):
    # Preserve a real zero and place failed/missing point fetches last.
    if record.get("points_fetch_success") is False:
        return "数据不足"
    points = nonnegative_number(record.get("final_points"))
    return points if points is not None else "数据不足"


def stable_account_order(records: list[dict]) -> list[dict]:
    prefix_order = {
        "old": 0,
        "wudi": 1,
        "new": 1,
        "ld": 2,
        "yyy": 3,
        "ll": 4,
        "zh": 5,
        "test": 6,
    }

    def group_key(item: dict) -> tuple:
        code = str(item.get("group_code") or item.get("source_group") or "").lower()
        match = re.fullmatch(r"(old|wudi|new|ld|yyy|ll|zh)(\d+)", code)
        if match:
            return prefix_order[match.group(1)], safe_int(match.group(2), 999999)
        return prefix_order.get(code, 999999), 999999

    return sorted(
        records,
        key=lambda item: (
            group_key(item),
            safe_int(item.get("account_index"), 999999),
            str(item.get("username") or ""),
        ),
    )


def signin_sheet_order(records: list[dict]) -> list[dict]:
    """Put risk-controlled accounts first, then normal sign-ins, by points."""

    def status_bucket(item: dict) -> int:
        if truthy(item.get("risk_controlled")):
            return 0
        if truthy(item.get("sign_success")) and not truthy(item.get("sign_skipped")):
            return 1
        return 2

    return sorted(
        records,
        key=lambda item: (
            status_bucket(item),
            -safe_float(item.get("final_points"), 0.0),
            safe_int(item.get("group_number"), 999999),
            safe_int(item.get("account_index"), 999999),
            str(item.get("username") or ""),
        ),
    )


def write_pcb_smt_sheet(workbook, records: list[dict]):
    rows = []
    master = os.getenv('REPORT_MASTER') == 'true'
    for record in sort_records(records):
        for coupon in (record.get("account_data") or {}).get("coupons", {}).get(
            "unused", []
        ) or []:
            if is_current_pcb_smt_coupon(coupon):
                rows.append(
                    (
                        str(record.get("username") or ""),
                        report_password(str(record.get("password") or "")),
                        invoice_profile_status(record),
                        truthy(record.get("risk_controlled")),
                        str(coupon.get("name") or "未命名优惠券"),
                        str(coupon.get("expires_at") or ""),
                        coupon_points(record),
                        *(source(record) if master else []),
                    )
                )
    rows.sort(key=lambda row: coupon_sheet_row_sort_key(row, 6))
    if not rows:
        return
    sheet = workbook.create_sheet("PCB+SMT券", min(4, len(workbook.worksheets)))
    sheet.append(["序号", "客编", "密码", "开票资料", "优惠券名称", "优惠券过期时间", "金豆数量"])
    if master:
        for column, name in enumerate(SOURCE_HEADERS, 8):
            sheet.cell(1, column, name)
    for cell in sheet[1]:
        cell.fill = PatternFill("solid", fgColor="E2F0D9")
        cell.font = Font(bold=True)
    for index, row in enumerate(rows, start=1):
        sheet.append([index, *row[:3], *row[4:]])
        style_invoice_profile_cell(sheet.cell(sheet.max_row, 4))
        sheet.cell(sheet.max_row, 7).number_format = "0.0"
        mark_no_profile_row_red(sheet, sheet.max_row)
    sheet.freeze_panes = "A2"
    for column, width in {"A": 8, "B": 24, "C": 20, "D": 14, "E": 36, "F": 24, "G": 18}.items():
        sheet.column_dimensions[column].width = width


def write_coupon_sheets(workbook, records: list[dict]):
    by_name = {}
    master = os.getenv('REPORT_MASTER') == 'true'
    for record in sort_records(records):
        account = str(record.get("username") or "").strip()
        password = report_password(str(record.get("password") or ""))
        invoice_status = invoice_profile_status(record)
        for coupon in (record.get("account_data") or {}).get("coupons", {}).get(
            "unused", []
        ) or []:
            name = str(coupon.get("name") or "未命名优惠券").strip()
            if is_target_coupon(coupon):
                if not is_current_coupon(coupon):
                    continue
                name = '加急减免券'
            by_name.setdefault(name, []).append(
                (
                    account,
                    password,
                    invoice_status,
                    truthy(record.get("risk_controlled")),
                    str(coupon.get("expires_at") or "").strip(),
                    coupon_points(record),
                    *(source(record) if master else []),
                )
            )
    used = set(workbook.sheetnames)
    used.update(('有料季抽奖', '有料季待抽账号', '有料季历史奖品', '通知完整明细'))
    priority = {'加急减免券': 0, SHELL_COUPON: 1}
    for name, rows in sorted(by_name.items(), key=lambda item: (priority.get(item[0], 2), item[0])):
        rows.sort(key=lambda row: coupon_sheet_row_sort_key(row, 5))
        sheet = workbook.create_sheet(safe_sheet_title(name, used))
        sheet.append(["序号", "客编", "密码", "开票资料", "优惠券过期时间", "金豆数量"])
        if master:
            for column, title in enumerate(SOURCE_HEADERS, 7):
                sheet.cell(1, column, title)
        for cell in sheet[1]:
            cell.fill = PatternFill("solid", fgColor="E2F0D9")
            cell.font = Font(bold=True)
        for index, row in enumerate(
            rows, start=1
        ):
            sheet.append([index, *row[:3], *row[4:]])
            style_invoice_profile_cell(sheet.cell(sheet.max_row, 4))
            sheet.cell(sheet.max_row, 6).number_format = "0.0"
            mark_no_profile_row_red(sheet, sheet.max_row)
        sheet.freeze_panes = "A2"
        sheet.column_dimensions["A"].width = 8
        sheet.column_dimensions["B"].width = 24
        sheet.column_dimensions["C"].width = 20
        sheet.column_dimensions["D"].width = 14
        sheet.column_dimensions["E"].width = 24
        sheet.column_dimensions["F"].width = 18


def split_signin_sheets(workbook, sheet) -> None:
    """Keep the main sheet and add invoice-profile-specific views."""
    header_index = {
        str(cell.value or ""): cell.column for cell in sheet[1]
    }
    invoice_column = header_index.get("开票资料")
    if not invoice_column:
        return
    original_position = workbook.worksheets.index(sheet)
    targets = [
        ("有资料", lambda value: value == "有"),
        ("无资料", lambda value: value == "无"),
        ("未知资料", lambda value: value not in {"有", "无"}),
    ]
    created = []
    for title, keep in targets:
        target = workbook.copy_worksheet(sheet)
        target.title = title
        for row_index in range(target.max_row, 1, -1):
            status = str(target.cell(row_index, invoice_column).value or "数据不足").strip()
            if not keep(status):
                target.delete_rows(row_index, 1)
        for row_index in range(2, target.max_row + 1):
            target.cell(row_index, 1).value = row_index - 1
        target.auto_filter.ref = target.dimensions
        created.append(target)
    remaining = [
        item for item in workbook.worksheets
        if item is not sheet and item not in created
    ]
    workbook._sheets = (
        remaining[:original_position]
        + [sheet]
        + created
        + remaining[original_position:]
    )


def write_xlsx(path: str, records: list[dict]):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "签到汇总"
    lottery_count = max_lottery_count(records)
    exchange_titles = exchange_prize_titles(records)
    thresholds = {
        safe_int((record.get("account_data") or {}).get("invoice_month_threshold"), 12)
        or 12
        for record in records
        if (record.get("account_data") or {}).get("invoice_month_threshold")
    }
    threshold_text = str(next(iter(thresholds))) if len(thresholds) == 1 else "接口阈值"
    headers = [
        "序号",
        "金豆数量",
        "2026年底到期金豆",
        "客编",
        "密码",
        "组别",
        "账号类别",
        "执行模式",
        "签到情况",
        "详细原因",
        "签到时间",
        "签到IP",
        "账户余额",
        "开票资料",
        f"不超过{threshold_text}个月可开金额"
        if threshold_text != "接口阈值"
        else "不超过接口月份阈值可开金额",
        f"超过{threshold_text}个月可开金额"
        if threshold_text != "接口阈值"
        else "超过接口月份阈值可开金额",
        "PCB 12个月内消费",
        "PCB 超过12个月消费",
        "PCB累计消费",
        "距离50元还差",
        "未使用优惠券",
        "已使用优惠券",
        "已过期优惠券",
        "PCB+SMT优惠券预测",
        "SMT状态",
        "预测依据",
        "每月礼包领取情况",
        "3D打印券领取情况",
        "3D打印券名称",
        "投票状态",
        "投票时间",
        "投票商品",
        "投票详情",
        "纸盒抽奖1奖励",
        "纸盒抽奖1领取情况",
        "纸盒抽奖2奖励",
        "纸盒抽奖2领取情况",
    ]
    for title in exchange_titles:
        headers.extend([f"兑换物品：{title}", f"兑换状态：{title}"])
    activity_start_column = len(headers) + 1
    if SECKILL_ENABLED:
        headers.extend(
            [
                "秒杀一",
                "领取情况",
                "秒杀二",
                "领取情况",
            ]
        )
    for index in range(1, lottery_count + 1):
        headers.extend([f"抽奖{index}", f"领取情况{index}"])
    sheet.append(headers)
    header_index = {name: index for index, name in enumerate(headers, start=1)}

    header_fill = PatternFill("solid", fgColor="D9E2F3")
    header_font = Font(bold=True)
    thin = Side(style="thin", color="D9D9D9")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    for cell in sheet[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border

    ordered_records = main_order(records, signin_sheet_order)
    for index, record in enumerate(ordered_records, start=1):
        label = status_label(record)
        expiry_points = points_expiring_in_2026(record.get("points_expiry"))
        row = (
            [
                index,
                safe_float(record.get("final_points"), 0.0),
                expiry_points if expiry_points is not None else "数据不足",
                str(record.get("username") or ""),
                str(record.get("password") or ""),
                str(record.get("group_code") or record.get("group_position") or ""),
                str(record.get("account_category") or ""),
                str(record.get("execution_mode") or ""),
                label,
                detail_text(record),
                str(record.get("sign_time") or ""),
                str(record.get("sign_ip") or ""),
                invoice_amount_text(
                    (record.get("account_data") or {}).get("prepayment_balance")
                ),
                str(
                    (record.get("account_data") or {}).get("invoice_profile_status")
                    or "数据不足"
                ),
                invoice_amount_text(
                    (record.get("account_data") or {}).get(
                        "invoice_within_months_amount"
                    )
                ),
                invoice_amount_text(
                    (record.get("account_data") or {}).get("invoice_over_months_amount")
                ),
                invoice_amount_text(
                    (record.get("account_data") or {}).get("pcb_within_months_amount")
                ),
                invoice_amount_text(
                    (record.get("account_data") or {}).get("pcb_over_months_amount")
                ),
                invoice_amount_text(
                    (record.get("account_data") or {}).get("pcb_total_amount")
                ),
                invoice_amount_text(
                    (record.get("account_data") or {}).get("pcb_amount_shortfall")
                ),
                coupon_summary_text(
                    (record.get("account_data") or {}).get("coupons", {}).get("unused")
                ),
                coupon_summary_text(
                    (record.get("account_data") or {}).get("coupons", {}).get("used")
                ),
                coupon_summary_text(
                    (record.get("account_data") or {}).get("coupons", {}).get("expired")
                ),
                str(
                    (record.get("account_data") or {}).get("coupon_prediction")
                    or "数据不足"
                ),
                str((record.get("account_data") or {}).get("smt_status") or "未知"),
                str((record.get("account_data") or {}).get("prediction_reason") or ""),
                "\n".join(
                    value
                    for value in (
                        str(record.get("listing_gift_status") or "").strip(),
                        str(record.get("listing_gift_time") or "").strip(),
                    )
                    if value
                ),
                str((record.get("three_d_coupon") or {}).get("status") or ""),
                str((record.get("three_d_coupon") or {}).get("coupon_name") or ""),
                str(record.get("vote_status") or ""),
                str(record.get("vote_time") or ""),
                str(
                    record.get("vote_product_name")
                    or record.get("vote_product_sku")
                    or ""
                ),
                str(record.get("vote_detail") or ""),
            ]
            + box_lottery_columns(record)
            + exchange_columns(record, exchange_titles)
            + activity_columns(record)
        )
        sheet.append(row)
        row_index = sheet.max_row
        for cell in sheet[row_index]:
            cell.border = border
            cell.alignment = Alignment(vertical="center")
        sheet.cell(row_index, 1).alignment = Alignment(
            horizontal="center", vertical="center"
        )
        sheet.cell(row_index, 2).alignment = Alignment(
            horizontal="center", vertical="center"
        )
        for name in ("组别", "账号类别", "执行模式", "签到情况", "签到时间", "签到IP"):
            sheet.cell(row_index, header_index[name]).alignment = Alignment(
                horizontal="center", vertical="center", wrap_text=True
            )
        sheet.cell(row_index, header_index["详细原因"]).alignment = Alignment(
            vertical="center", wrap_text=True
        )
        for column_index in range(header_index["开票资料"], len(headers) + 1):
            sheet.cell(row_index, column_index).alignment = Alignment(
                horizontal="center", vertical="center", wrap_text=True
            )
        sheet.cell(row_index, 2).number_format = "0.0"
        expiry_cell = sheet.cell(row_index, header_index["2026年底到期金豆"])
        expiry_cell.number_format = "0.0"
        expiry_cell.alignment = Alignment(horizontal="center", vertical="center")
        if isinstance(expiry_cell.value, (int, float)) and expiry_cell.value > 0:
            expiry_cell.fill = STATUS_YELLOW_FILL
            expiry_cell.font = FONT_RED
        elif expiry_cell.value == "数据不足":
            expiry_cell.font = FONT_BLUE
        fill = color_for_points(safe_float(record.get("final_points"), 0.0))
        if fill:
            sheet.cell(row_index, 2).fill = fill
        status_fill = fill_for_status(label)
        if status_fill:
            sheet.cell(row_index, header_index["签到情况"]).fill = status_fill
        sheet.cell(row_index, header_index["签到情况"]).font = font_for_status(label)
        invoice_cell = sheet.cell(row_index, header_index["开票资料"])
        style_invoice_profile_cell(invoice_cell)
        prediction_cell = sheet.cell(row_index, header_index["PCB+SMT优惠券预测"])
        prediction_cell.font = (
            FONT_RED
            if prediction_cell.value in {"不可能", "很小可能"}
            else (
                FONT_GREEN
                if prediction_cell.value in {"很大可能", "100%可能"}
                else FONT_BLUE
            )
        )
        gift_cell = sheet.cell(row_index, header_index["每月礼包领取情况"])
        gift_cell.font = (
            FONT_GREEN
            if truthy(record.get("listing_gift_success"))
            else (
                FONT_RED if truthy(record.get("listing_gift_required")) else FONT_DARK
            )
        )
        three_d_cell = sheet.cell(row_index, header_index["3D打印券领取情况"])
        three_d_value = record.get("three_d_coupon") or {}
        three_d_cell.font = (
            FONT_GREEN
            if truthy(three_d_value.get("complete"))
            else (FONT_RED if truthy(three_d_value.get("required")) else FONT_DARK)
        )
        vote_cell = sheet.cell(row_index, header_index["投票状态"])
        vote_cell.font = font_for_vote_status(record)
        for attempt in (1, 2):
            prize_cell = sheet.cell(row_index, header_index[f"纸盒抽奖{attempt}奖励"])
            prize_fill = fill_for_prize(prize_cell.value)
            if prize_fill:
                prize_cell.fill = prize_fill
            claim_cell = sheet.cell(
                row_index, header_index[f"纸盒抽奖{attempt}领取情况"]
            )
            claim_cell.font = font_for_claim_status(claim_cell.value)
        for title in exchange_titles:
            status_column = header_index[f"兑换状态：{title}"]
            exchange_fill = fill_for_exchange_status(
                sheet.cell(row_index, status_column).value
            )
            if exchange_fill:
                sheet.cell(row_index, status_column).fill = exchange_fill
        for column_index in range(activity_start_column, len(headers) + 1, 2):
            prize_fill = fill_for_prize(sheet.cell(row_index, column_index).value)
            if prize_fill:
                sheet.cell(row_index, column_index).fill = prize_fill
        for column_index in range(activity_start_column + 1, len(headers) + 1, 2):
            sheet.cell(row_index, column_index).font = font_for_claim_status(
                sheet.cell(row_index, column_index).value
            )

    sheet.freeze_panes = "A2"
    widths = {}
    for name, column_index in header_index.items():
        width = 18
        if name == "序号":
            width = 8
        elif name in {"客编", "投票商品"}:
            width = 24
        elif name in {"详细原因", "预测依据", "投票详情"}:
            width = 42
        elif name in {"未使用优惠券", "已使用优惠券", "已过期优惠券"}:
            width = 36
        elif name.startswith("兑换物品："):
            width = 30
        elif name.startswith("兑换状态："):
            width = 20
        elif name.startswith("纸盒抽奖"):
            width = 28 if name.endswith("奖励") else 22
        elif name == "2026年底到期金豆":
            width = 24
        widths[get_column_letter(column_index)] = width
    for column_index in range(activity_start_column, len(headers) + 1):
        widths[get_column_letter(column_index)] = (
            28 if (column_index - activity_start_column) % 2 == 0 else 18
        )
    for column, width in widths.items():
        sheet.column_dimensions[column].width = width

    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    extend_workbook(workbook, ordered_records)
    split_signin_sheets(workbook, sheet)
    write_pcb_smt_sheet(workbook, records)
    write_coupon_sheets(workbook, records)
    for worksheet in workbook:
        for row in worksheet.iter_rows(min_row=2):
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = 's'
    workbook.save(path)


def split_text(text: str, limit: int = 3900) -> list[str]:
    try:
        from report_extensions import text_boundary, telegram_size
    except ImportError:
        from h3.report_extensions import text_boundary, telegram_size
    if limit < 2:
        raise ValueError('message limit must fit a Unicode character')
    parts, offset = [], 0
    while offset < len(text):
        count = text_boundary(text[offset:], limit)
        parts.append(text[offset:offset + count])
        offset += count
    assert all(telegram_size(part) <= limit for part in parts)
    return parts


def send_telegram_message(text: str, *, single_message: bool = False) -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return False
    if single_message:
        if len(text.encode('utf-16-le')) // 2 > 4096:
            return False
        parts = [text]
    else:
        parts = split_text(text)
    ok = True
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for part in parts:
        try:
            response = requests.post(
                url, json={"chat_id": chat_id, "text": part}, timeout=20
            )
            if response.status_code != 200:
                ok = False
        except Exception:
            ok = False
    return ok


def send_telegram_document(path: str) -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id or not os.path.exists(path):
        return False
    try:
        with open(path, "rb") as file:
            response = requests.post(
                f"https://api.telegram.org/bot{token}/sendDocument",
                data={"chat_id": chat_id},
                files={
                    "document": (
                        os.path.basename(path),
                        file,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
                timeout=40,
            )
        return response.status_code == 200
    except Exception:
        return False


def send_telegram_documents(paths: list[str]) -> bool:
    existing = [str(path) for path in paths if path and os.path.exists(path)]
    if not existing:
        return False
    if len(existing) == 1:
        return send_telegram_document(existing[0])
    if len(existing) > 10:
        return False
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return False

    url = f"https://api.telegram.org/bot{token}/sendMediaGroup"
    media = [
        {"type": "document", "media": f"attach://document{index}"}
        for index in range(len(existing))
    ]
    for _attempt in range(2):
        handles = []
        try:
            files = {}
            for index, path in enumerate(existing):
                handle = open(path, "rb")
                handles.append(handle)
                files[f"document{index}"] = (
                    os.path.basename(path),
                    handle,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            response = requests.post(
                url,
                data={
                    "chat_id": chat_id,
                    "media": json.dumps(media, ensure_ascii=False),
                },
                files=files,
                timeout=90,
            )
            if response.status_code == 200:
                return True
        except Exception:
            pass
        finally:
            for handle in handles:
                handle.close()
    return False


def send_email(subject: str, text: str) -> bool:
    host = os.getenv("SMTP_HOST")
    port = safe_int(os.getenv("SMTP_PORT", "465"), 465)
    user = os.getenv("SMTP_USER")
    password = os.getenv("SMTP_PASS")
    to_addr = os.getenv("SMTP_TO")
    from_addr = os.getenv("SMTP_FROM") or user
    if not host or not user or not password or not to_addr or not from_addr:
        return False
    msg = MIMEText(text, "plain", "utf-8")
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = from_addr
    msg["To"] = to_addr
    try:
        if truthy(os.getenv("SMTP_USE_SSL", os.getenv("SMTP_SSL", "true"))):
            server = smtplib.SMTP_SSL(host, port, timeout=20)
        else:
            server = smtplib.SMTP(host, port, timeout=20)
            server.starttls(context=ssl.create_default_context())
        server.login(user, password)
        server.sendmail(from_addr, [to_addr], msg.as_string())
        server.quit()
        return True
    except Exception:
        return False


def parse_channels() -> list[str]:
    raw = (os.getenv("NOTIFY_CHANNELS") or "").strip()
    if raw:
        return [item.strip().lower() for item in raw.split(",") if item.strip()]
    channels = []
    if os.getenv("TELEGRAM_BOT_TOKEN") and os.getenv("TELEGRAM_CHAT_ID"):
        channels.append("telegram")
    if os.getenv("SMTP_HOST") and os.getenv("SMTP_TO"):
        channels.append("email")
    return channels


def is_enabled(env_name: str, default: str = "true") -> bool:
    return truthy(os.getenv(env_name, default))


def main():
    results_dir = sys.argv[1] if len(sys.argv) > 1 else "results"
    credential_lookup, expected_total = load_credential_lookup()
    account_lookup = {
        key: str(value.get("username") or "")
        for key, value in credential_lookup.items()
    }
    manifest = load_manifest(results_dir)
    if os.getenv('SUMMARY_CATEGORY') == '无敌全干组':
        try:
            manifest['seventh_reward_monthly'] = monthly_summary(target_date_text(manifest)[:7])
        except Exception:
            manifest['seventh_reward_monthly'] = None
            print('[summary] monthly reward count unavailable; other reports continue')
    output_xlsx = resolve_output_xlsx_path(results_dir, manifest)
    raw_records = load_results(results_dir, account_lookup)
    summary_category = str(os.getenv("SUMMARY_CATEGORY") or "").strip()
    if summary_category:
        allowed_prefixes = {
            "老号全干组": {"old"},
            "无敌全干组": {"wudi", "new"},
            "立东全干组": {"ld"},
            "YYY全干组": {"yyy"},
            "同行不签到组": {"ll", "zh"},
            "测试组": {"test"},
        }.get(summary_category, set())
        raw_records = [
            record
            for record in raw_records
            if str(record.get("account_category") or "").strip() == summary_category
        ]
        account_lookup = {
            key: username
            for key, username in account_lookup.items()
            if isinstance(key[0], str)
            and any(key[0].startswith(prefix) for prefix in allowed_prefixes)
        }
        credential_lookup = {
            key: value
            for key, value in credential_lookup.items()
            if isinstance(key[0], str)
            and any(key[0].startswith(prefix) for prefix in allowed_prefixes)
        }
    if os.getenv('REPORT_MASTER') == 'true':
        daily_code = re.compile(r'(?:old|wudi|new|ld|yyy|ll|zh)(?:[1-9]|1[0-9]|20)$')
        credential_lookup = {k: v for k, v in credential_lookup.items() if isinstance(k[0], str) and daily_code.fullmatch(k[0])}
        account_lookup = {k: v for k, v in account_lookup.items() if k in credential_lookup}
        raw_records = [r for r in raw_records if daily_code.fullmatch(str(r.get('group_code') or ''))]
    if os.getenv("EXPECTED_TOTAL") not in (None, ""):
        expected_total = max(0, safe_int(os.getenv("EXPECTED_TOTAL"), 0))
    records = merge_records_with_expected(
        raw_records, account_lookup, target_date_text(manifest)
    )
    # Missing batch artifacts must retain today's assigned lottery obligation.
    assignments = manifest.get('weekly_assignments', {})
    for record in records:
        assignment = assignments.get(
            f"{record.get('group_code')}:{record.get('account_index')}"
        )
        if assignment:
            record.update(assignment)
            record['box_lottery_required'] = is_box_lottery_required(
                record['task_start_date'], record['group_code'], assignment['assigned_date']
            )
    for record in records:
        key = record_key(record)
        credential = credential_lookup.get(key, {}) if key is not None else {}
        if credential.get("username"):
            record["username"] = str(credential["username"])
        record["password"] = report_password(str(credential.get("password") or ""))
    message, summary = build_message(records, manifest, expected_total)

    message_path = str(os.getenv("REPORT_MESSAGE_PATH") or "").strip()
    if message_path:
        directory = os.path.dirname(message_path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        with open(message_path, "w", encoding="utf-8") as file:
            file.write(message)

    channels = parse_channels()
    send_tg_text = is_enabled("TELEGRAM_SEND_TEXT", "true")
    send_tg_xlsx = is_enabled("TELEGRAM_SEND_XLSX", "true")
    generate_xlsx = send_tg_xlsx or is_enabled("GENERATE_XLSX", "false")

    if generate_xlsx:
        write_xlsx(output_xlsx, records)

    sent = False
    if "telegram" in channels:
        if send_tg_text:
            sent = send_telegram_message(message) or sent
        if send_tg_xlsx:
            if not os.path.exists(output_xlsx):
                write_xlsx(output_xlsx, records)
            sent = send_telegram_document(output_xlsx) or sent
    if "email" in channels or "smtp" in channels:
        subject = f"{target_date_text(manifest)} 签到汇总"
        sent = send_email(subject, message) or sent

    if is_enabled("REPORT_PRINT_MESSAGE", "true"):
        print(redact_accounts_for_log(message, records))
    print(
        f"[summary] total={summary['total']} success={summary['success']} "
        f"sent={'yes' if sent else 'no'} tg_text={'on' if send_tg_text else 'off'} "
        f"tg_xlsx={'on' if send_tg_xlsx else 'off'} xlsx_generated={'yes' if os.path.exists(output_xlsx) else 'no'}"
    )

    if truthy(os.getenv("FAIL_ON_FAILURE", "false")) and summary["problem_count"] > 0:
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
