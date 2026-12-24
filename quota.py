"""Read Codex App Server snapshots and compare task boundaries."""
import json
import logging
import os
import queue
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

CHINA = timezone(timedelta(hours=8))
DURATIONS = {300: "5 小时", 10080: "每周"}
RESET_COUNT = "重置卡可用张数"
RESET_EXPIRY = "重置卡明细最近到期"
RESET_STATUS = "重置卡数据状态"
RESET_DETAILS = "重置卡明细"


class QuotaError(Exception):
    pass


def china_time(timestamp):
    if timestamp is None:
        return "不可用"
    return datetime.fromtimestamp(timestamp, CHINA).strftime("%Y-%m-%d %H:%M:%S")


def number(value):
    return type(value) in (int, float) and 0 <= value <= 100


def unix_timestamp(value):
    return value if type(value) is int and 0 < value < 253402271999 else None


def reset_card_fields(result):
    summary = result.get("rateLimitResetCredits")
    if not isinstance(summary, dict):
        return {RESET_COUNT: None, RESET_EXPIRY: "不可用", RESET_STATUS: "接口未提供",
                RESET_DETAILS: "不可用"}
    count = summary.get("availableCount")
    if type(count) is not int or count < 0:
        count = None
    credits = summary.get("credits")
    expiry = "无可用卡" if count == 0 else "不可用"
    if not isinstance(credits, list):
        return {RESET_COUNT: count, RESET_EXPIRY: expiry,
                RESET_STATUS: "仅返回张数" if count is not None else "接口未提供",
                RESET_DETAILS: "不可用"}
    expiry_times = []
    lines = []
    available_details = 0
    unknown_expiry = False
    statuses = {"available": "可用", "redeeming": "兑换中", "redeemed": "已兑换"}
    for credit in credits:
        if not isinstance(credit, dict):
            continue
        status = credit.get("status")
        expires = unix_timestamp(credit.get("expiresAt"))
        no_expiry = "expiresAt" in credit and credit["expiresAt"] is None
        if status == "available":
            available_details += 1
            if expires is not None:
                expiry_times.append(expires)
            elif not no_expiry:
                unknown_expiry = True
        label = "Codex 额度重置" if credit.get("resetType") == "codexRateLimits" else "额度重置"
        granted = china_time(unix_timestamp(credit.get("grantedAt")))
        expires_text = "无到期时间" if no_expiry else china_time(expires)
        state = statuses.get(status, "状态未知") if isinstance(status, str) else "状态未知"
        lines.append(f"{label}｜{state}｜发放 {granted}｜到期 {expires_text}")
    if expiry_times:
        expiry = china_time(min(expiry_times))
    elif available_details and not unknown_expiry:
        expiry = "明细中的可用卡无到期时间"
    status = "已返回明细"
    if count is None:
        status = "可用张数不可用"
    elif available_details < count or len(lines) < len(credits):
        status = "明细不完整"
    return {RESET_COUNT: count, RESET_EXPIRY: expiry, RESET_STATUS: status,
            RESET_DETAILS: "\n".join(lines) or ("无可用卡" if count == 0 else "不可用")}


def normalize(result):
    indexed = result.get("rateLimitsByLimitId")
    legacy = result.get("rateLimits")
    if not indexed and isinstance(legacy, dict):
        indexed = {legacy.get("limitId"): legacy}
    pools = {}
    for key, pool in (indexed or {}).items():
        if not isinstance(pool, dict):
            continue
        pool_id = pool.get("limitId") or key
        if not isinstance(pool_id, str) or not pool_id:
            continue
        windows = []
        for slot in ("primary", "secondary"):
            raw = pool.get(slot)
            if not isinstance(raw, dict):
                continue
            used = raw.get("usedPercent")
            minutes = raw.get("windowDurationMins")
            reset = raw.get("resetsAt")
            windows.append({
                "slot": slot,
                "duration": minutes if type(minutes) is int and minutes > 0 else None,
                "used": used if number(used) else None,
                "reset": unix_timestamp(reset),
            })
        pools[pool_id] = windows
    return pools


def window(windows, duration):
    matches = [item for item in windows if item["duration"] == duration]
    return matches[0] if len(matches) == 1 else None


def remaining(item):
    return None if item is None or item["used"] is None else 100 - item["used"]


def pool_status(windows):
    for duration in DURATIONS:
        item = window(windows, duration)
        if remaining(item) is None or item["reset"] is None:
            return "部分数据不可用"
    return "正常"


def locate_codex(setting):
    if setting:
        return os.path.expandvars(os.path.expanduser(setting))
    found = shutil.which("codex.exe" if os.name == "nt" else "codex")
    if found:
        return found
    if os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA", "")) / "OpenAI" / "Codex" / "bin"
        paths = [path for path in root.glob("*/codex.exe") if path.is_file()]
        if paths:
            return str(max(paths, key=lambda path: path.stat().st_mtime))
    raise QuotaError("找不到 Codex CLI，请配置 codex_executable")


def read_limits(settings):
    executable = locate_codex(settings["codex_executable"])
    env = os.environ.copy()
    if settings["codex_home"]:
        env["CODEX_HOME"] = os.path.expandvars(os.path.expanduser(settings["codex_home"]))
    elif "CODEX_HOME" not in env and os.name == "nt" and env.get("USERPROFILE"):
        env["CODEX_HOME"] = str(Path(env["USERPROFILE"]) / ".codex")
    messages = queue.Queue()
    try:
        proc = subprocess.Popen(
            [executable, "app-server", "--listen", "stdio://"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", env=env,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except OSError as exc:
        raise QuotaError(f"无法启动 Codex CLI（系统错误 {exc.errno}）") from None

    def receive_lines():
        for line in proc.stdout:
            try:
                messages.put(json.loads(line))
            except ValueError:
                continue
        messages.put(None)

    def send(message):
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()

    def receive(request_id):
        deadline = time.monotonic() + 18
        while True:
            message = messages.get(timeout=max(0, deadline - time.monotonic()))
            if message is None:
                raise QuotaError("App Server 提前退出。请检查当前 Windows 用户能否启动 Codex")
            if not isinstance(message, dict) or message.get("id") != request_id:
                continue
            if isinstance(message.get("result"), dict):
                return message["result"]
            error = message.get("error") or {}
            code = error.get("code")
            detail = str(error.get("message", "")).lower()
            if any(hint in detail for hint in ("unauthorized", "401", "not logged", "authentication")):
                raise QuotaError("Codex 登录不可用，请用当前 Windows 用户重新登录 ChatGPT")
            if code == -32601:
                raise QuotaError("当前 Codex 版本未提供额度读取接口")
            raise QuotaError(f"Codex 额度接口请求失败（RPC {code if type(code) is int else '未知'}）")

    reader = threading.Thread(target=receive_lines, daemon=True)
    reader.start()
    try:
        send({"id": 1, "method": "initialize",
              "params": {"clientInfo": {"name": "quota_monitor", "version": "1.0"}}})
        receive(1)
        send({"method": "initialized"})
        send({"id": 2, "method": "account/rateLimits/read"})
        result = receive(2)
        captured = time.time()
        pools = normalize(result)
        if not pools:
            raise QuotaError("额度接口未返回可识别的额度池")
        return {"at": captured, "pools": pools, "reset_cards": reset_card_fields(result), "error": ""}
    except queue.Empty:
        raise QuotaError("Codex 额度请求超时") from None
    except OSError:
        raise QuotaError("与 Codex App Server 的本地连接中断") from None
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        reader.join(timeout=2)
        if not reader.is_alive():
            proc.stdout.close()


def capture(settings):
    logging.info("开始读取额度")
    try:
        snapshot = read_limits(settings)
    except QuotaError as exc:
        logging.warning("采集失败 %s", exc)
        return {"at": time.time(), "pools": {}, "error": str(exc)}
    logging.info("读取成功，共 %s 个额度池", len(snapshot["pools"]))
    return snapshot


def compare(task, pool_id, duration, tolerance):
    before, after = task["before"], task["after"]
    if after is None:
        return None, "进行中", ""
    if before["error"] or after["error"]:
        return None, "无法计算", "前后采集至少一次失败"
    if pool_id not in before["pools"] or pool_id not in after["pools"]:
        return None, "无法计算", "前后额度池不一致"
    first = window(before["pools"][pool_id], duration)
    last = window(after["pools"][pool_id], duration)
    first_remaining, last_remaining = remaining(first), remaining(last)
    if first_remaining is None or last_remaining is None:
        return None, "无法计算", "缺少同一额度窗口的有效百分比"
    if first["reset"] is None or last["reset"] is None:
        return None, "无法计算", "恢复时间缺失，无法确认窗口连续"
    if (first["reset"] != last["reset"] or after["at"] >= first["reset"]
            or last_remaining > first_remaining):
        return None, "无法计算", "窗口重置、恢复时间变化或额度回升"
    notes = []
    if task["overlap"]:
        notes.append("本地记录中存在重叠任务")
    if task["activity"] == "yes":
        notes.append("用户报告其他活动")
    if task["activity"] == "unknown":
        notes.append("其他活动未确认")
    if (abs(before["at"] - task["started"]) > tolerance
            or abs(after["at"] - task["ended"]) > tolerance):
        notes.append("任务与读数时间相差较大")
    delta = round(first_remaining - last_remaining, 10)
    confidence = "可能受干扰" if notes else "可比较"
    if delta == 0:
        notes.append("读数未变化，变化可能低于显示精度或尚未刷新")
    return delta, confidence, "；".join(notes) or "前后窗口连续，用户确认无其他活动"
