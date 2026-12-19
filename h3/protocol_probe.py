# -*- coding: utf-8 -*-
"""Run one browser-free login probe and write a credential-free result."""
import json
import os

try:
    from protocol_auth import probe_account
except ImportError:
    from h3.protocol_auth import probe_account


def _credentials():
    path = os.environ.get("ACCOUNT_CREDENTIAL_FILE") or ".account-credentials"
    with open(path, "r", encoding="utf-8") as handle:
        lines = [line.strip() for line in handle if line.strip()]
    if len(lines) < 2:
        raise RuntimeError("credential file incomplete")
    return lines[0], lines[1]


def main() -> int:
    result = {
        "account_index": int(os.environ.get("ACCOUNT_INDEX") or 0),
        "group_code": os.environ.get("GROUP_CODE") or "",
        "source": "protocol",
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
        username, password = _credentials()
        result.update(probe_account(username, password))
    except Exception as exc:
        result["status"] = "exception"
        result["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    with open("result.json", "w", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
    print(
        f"account\n{result['account_index']}\n"
        f"status={result['status']}\n"
        f"login={result['protocol_login_success']}\n"
        f"token={result['token_extracted']}\n"
        f"all_api={result['all_api_success']}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
