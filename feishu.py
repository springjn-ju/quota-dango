"""Sync native Base records using an app credential stored for the Windows user."""
import ctypes
import json
import logging
import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from quota import DURATIONS, RESET_COUNT, RESET_DETAILS, RESET_EXPIRY, RESET_STATUS, china_time

KEY = "记录键"
RECORD_NOT_FOUND = 1254043
GENERAL = {"账户名称": 1, "额度池标识": 1}
QUOTAS = {
    field: value_type
    for name in DURATIONS.values()
    for field, value_type in [(f"{name}已使用（%）", 2), (f"{name}剩余（%）", 2),
                              (f"{name}恢复时间", 1)]
}
RESET_FIELDS = {RESET_COUNT: 2, RESET_EXPIRY: 1, RESET_STATUS: 1, RESET_DETAILS: 1}
SCHEMAS = {
    "current": ("当前额度", {
        **GENERAL, **QUOTAS, **RESET_FIELDS, "数据采集时间": 1, "最后采集尝试": 1,
        "最后成功同步时间": 1, "运行状态": 1, "错误说明": 1, "窗口明细": 1,
    }),
    "history": ("额度历史记录", {
        **GENERAL, **QUOTAS, **RESET_FIELDS, "数据采集时间": 1, "运行状态": 1, "窗口明细": 1,
    }),
    "tasks": ("任务消耗记录", {
        **GENERAL, "任务名称": 1, "任务类型": 1, "模型名称": 1, "思考档位": 1,
        "使用入口": 1, "开始时间": 1, "结束时间": 1, "任务前读取时间": 1,
        "任务后读取时间": 1, "任务前窗口明细": 1, "任务后窗口明细": 1,
        "任务前读取错误": 1, "任务后读取错误": 1, "备注": 1, "数据来源": 1,
        **{
            f"{name}{field}": value_type
            for name in DURATIONS.values()
            for field, value_type in (
                ("任务前剩余（%）", 2), ("任务后剩余（%）", 2),
                ("任务前恢复时间", 1), ("任务后恢复时间", 1),
                ("观察变化（百分点）", 2), ("可信程度", 1), ("说明", 1),
            )
        },
    }),
}


class FeishuError(Exception):
    def __init__(self, message, retryable=False, code=None):
        super().__init__(message)
        self.retryable = retryable
        self.code = code


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def missing_scopes(result):
    error = result.get("error")
    entries = error.get("permission_violations") if isinstance(error, dict) else None
    if not isinstance(entries, list):
        return []
    return sorted({entry["subject"] for entry in entries
                   if isinstance(entry, dict) and isinstance(entry.get("subject"), str)
                   and re.fullmatch(r"[a-z][a-z0-9_-]*(?::[a-z0-9_-]+)+", entry["subject"])})


def base_token(value):
    value = value.strip()
    if value.startswith("https://"):
        parts = urlsplit(value)
        host = parts.hostname or ""
        if host != "feishu.cn" and not host.endswith(".feishu.cn"):
            raise FeishuError("请使用飞书多维表格链接")
        match = re.fullmatch(r"/base/([A-Za-z0-9_-]+)/?", parts.path)
        if match is None:
            raise FeishuError("请粘贴以 /base/ 开头的独立表格链接或实际 Base token")
        value = match.group(1)
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", value):
        raise FeishuError("飞书 Base 链接或 token 无效")
    return value


class Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", ctypes.c_uint32), ("Type", ctypes.c_uint32),
        ("TargetName", ctypes.c_wchar_p), ("Comment", ctypes.c_wchar_p),
        ("LastWritten", ctypes.c_uint32 * 2), ("CredentialBlobSize", ctypes.c_uint32),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)), ("Persist", ctypes.c_uint32),
        ("AttributeCount", ctypes.c_uint32), ("Attributes", ctypes.c_void_p),
        ("TargetAlias", ctypes.c_wchar_p), ("UserName", ctypes.c_wchar_p),
    ]


def credential_api():
    if os.name != "nt":
        raise FeishuError("此平台请通过受保护的服务环境变量提供飞书密钥")
    dll = ctypes.WinDLL("Advapi32", use_last_error=True)
    dll.CredReadW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                              ctypes.POINTER(ctypes.POINTER(Credential))]
    dll.CredWriteW.argtypes = [ctypes.POINTER(Credential), ctypes.c_uint32]
    dll.CredFree.argtypes = [ctypes.c_void_p]
    dll.CredFree.restype = None
    return dll


def store_secret(app_id, secret):
    if not app_id or not secret:
        raise FeishuError("需要填写应用 ID 和 App Secret")
    api = credential_api()
    encoded = secret.encode("utf-8")
    payload = (ctypes.c_ubyte * len(encoded)).from_buffer_copy(encoded)
    item = Credential(Type=1, TargetName=f"CodexQuota/{app_id}",
                      CredentialBlobSize=len(encoded), CredentialBlob=payload,
                      Persist=2, UserName=app_id)
    if not api.CredWriteW(ctypes.byref(item), 0):
        raise FeishuError(f"Windows 凭据写入失败（{ctypes.get_last_error()}）")


def read_secret(app_id):
    if os.name != "nt":
        value = os.environ.get("QUOTA_FEISHU_APP_SECRET")
        if value:
            return value
    api = credential_api()
    pointer = ctypes.POINTER(Credential)()
    if not api.CredReadW(f"CodexQuota/{app_id}", 1, 0, ctypes.byref(pointer)):
        raise FeishuError("找不到飞书凭据，请运行 configure-feishu")
    try:
        item = pointer.contents
        return ctypes.string_at(item.CredentialBlob, item.CredentialBlobSize).decode("utf-8")
    finally:
        api.CredFree(pointer)


class Base:
    def __init__(self, settings):
        self.app_id = settings["app_id"]
        self.base = base_token(settings["base"])
        self.path = f"/bitable/v1/apps/{self.base}/tables"
        self.token = None
        self.opener = build_opener(NoRedirect())

    def operation(self, method, path):
        if path.startswith("/auth/"):
            return "获取应用令牌"
        if path == self.path:
            return "列出数据表" if method == "GET" else "新建数据表"
        if path.endswith("/fields"):
            return "列出字段" if method == "GET" else "新建字段"
        if path.endswith("/records/search"):
            return "查询记录"
        if path.endswith("/records"):
            return "新增记录"
        return {"PUT": "更新记录", "DELETE": "删除过期历史"}.get(method, "请求飞书 API")

    def request(self, method, path, body=None, params=None):
        url = "https://open.feishu.cn/open-apis" + path
        if params:
            url += "?" + urlencode(params)
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        status = 200
        try:
            with self.opener.open(Request(url, data, headers, method=method), timeout=10) as response:
                result = json.load(response)
        except HTTPError as exc:
            status = exc.code
            try:
                with exc:
                    result = json.load(exc)
            except (ValueError, OSError):
                result = {}
        except (URLError, OSError, TimeoutError, ValueError):
            raise FeishuError("飞书网络或响应暂时不可用", True) from None
        code = result.get("code") if isinstance(result, dict) else None
        if code != 0 or status >= 300:
            if code == RECORD_NOT_FOUND:
                message = "找不到记录"
            elif code == 99991672:
                scopes = missing_scopes(result)
                message = "缺少应用身份 API 权限"
                if scopes:
                    message += "，以下任开其一：" + "、".join(scopes)
            elif code in {91403, 1254302}:
                message = "目标表格未授予应用所需的文档权限，请在飞书的「添加文档应用」中检查"
            elif code in {99991663, 99991679} or status in {401, 403}:
                message = "检查 API 权限、应用发布状态及表格的文档应用权限"
            else:
                message = "飞书请求失败，请核对权限和表格配置"
            safe_code = code if type(code) is int else f"HTTP {status}"
            transient = (status == 429 or status >= 500 or
                         code in {99991400, 1254290, 1254291, 1254607, 1254608, 1255001, 1255040})
            raise FeishuError(f"{self.operation(method, path)}失败：{message}（{safe_code}）",
                              transient, code)
        return result

    def authenticate(self):
        result = self.request("POST", "/auth/v3/tenant_access_token/internal",
                              {"app_id": self.app_id, "app_secret": read_secret(self.app_id)})
        self.token = result.get("tenant_access_token")
        if not self.token:
            raise FeishuError("飞书未返回应用访问令牌")

    def pages(self, method, path, body=None):
        params = {"page_size": 100}
        while True:
            data = self.request(method, path, body, params).get("data") or {}
            yield from data.get("items") or []
            if not data.get("has_more"):
                return
            next_page = data.get("page_token")
            if not next_page or params.get("page_token") == next_page:
                raise FeishuError("飞书分页响应不完整", True)
            params["page_token"] = next_page

    def tables(self, create=False):
        existing = list(self.pages("GET", self.path))
        tables = {}
        for kind, (name, fields) in SCHEMAS.items():
            matches = [item["table_id"] for item in existing if item.get("name") == name]
            if len(matches) > 1:
                raise FeishuError(f"存在多张同名的「{name}」表")
            if not matches:
                if not create:
                    raise FeishuError(f"缺少「{name}」表，请运行 setup-feishu")
                table = {"name": name, "default_view_name": "全部记录", "fields": [
                    {"field_name": label, "type": value_type}
                    for label, value_type in {KEY: 1, **fields}.items()
                ]}
                tables[kind] = self.request("POST", self.path, {"table": table})["data"]["table_id"]
                continue
            table_id = matches[0]
            if create:
                field_path = f"{self.path}/{table_id}/fields"
                existing_fields = {item["field_name"]: item["type"]
                                   for item in self.pages("GET", field_path)}
                for label, value_type in {KEY: 1, **fields}.items():
                    if label not in existing_fields:
                        self.request("POST", field_path, {"field_name": label, "type": value_type})
                    elif existing_fields[label] != value_type:
                        raise FeishuError(f"「{name}」的「{label}」字段类型不符")
            tables[kind] = table_id
        return tables

    def upsert(self, table, key, fields, record_id=None, create_token=None):
        path = f"{self.path}/{table}/records"
        body = {"fields": {KEY: key, **fields}}
        if record_id is None:
            query = {"field_names": [KEY], "filter": {"conjunction": "and", "conditions": [
                {"field_name": KEY, "operator": "is", "value": [key]},
            ]}}
            found = list(self.pages("POST", path + "/search", query))
            if len(found) > 1:
                raise FeishuError("飞书中存在重复记录键，请检查表格")
            if found:
                record_id = found[0]["record_id"]
        if record_id:
            return self.request("PUT", f"{path}/{record_id}", body)["data"]["record"]["record_id"]
        if not create_token:
            raise FeishuError("缺少新增记录的重试标识")
        return self.request("POST", path, body, {"client_token": create_token})["data"]["record"]["record_id"]

    def delete(self, table, record_id):
        try:
            self.request("DELETE", f"{self.path}/{table}/records/{record_id}")
        except FeishuError as exc:
            if exc.code != RECORD_NOT_FOUND:
                raise


def retry(operation):
    for delay in (1, 3, None):
        try:
            return operation()
        except FeishuError as exc:
            if not exc.retryable or delay is None:
                raise
            logging.warning("飞书暂时不可用，%s 秒后重试", delay)
            time.sleep(delay)


def outgoing_fields(kind, fields, now):
    if kind == "current":
        return {**fields, "最后成功同步时间": china_time(now)}
    return fields
