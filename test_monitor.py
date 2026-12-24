from io import BytesIO
import json
from pathlib import Path
import tempfile
import time
import unittest
import uuid
from unittest.mock import patch
from urllib.error import HTTPError

from feishu import Base, FeishuError, KEY
from monitor import Monitor, task_fields
from quota import RESET_COUNT, RESET_DETAILS, RESET_EXPIRY, RESET_STATUS, normalize, reset_card_fields


def capture_at(at, used=15, reset=None, error=""):
    pools = {} if error else {"codex": [
        {"duration": 10080, "slot": "primary", "used": 32, "reset": at + 9000 if reset is None else reset},
        {"duration": 300, "slot": "secondary", "used": used, "reset": at + 4000 if reset is None else reset},
    ]}
    return {"at": at, "pools": pools, "error": error}


class MockBase(Base):
    def __init__(self, settings):
        super().__init__(settings)
        self.rows = {}
        self.created = []
        self.tokens = set()
        self.fail_once = False
        self.deleted = []

    def authenticate(self):
        pass

    def tables(self, create=False):
        return {"current": "tblCurrent", "history": "tblHistory", "tasks": "tblTasks"}

    def request(self, method, path, body=None, params=None):
        if path.endswith("/search"):
            table = path.split("/")[-3]
            key = body["filter"]["conditions"][0]["value"][0]
            return {"data": {"items": [
                row for (table_id, _), row in self.rows.items()
                if table_id == table and row["fields"][KEY] == key
            ]}}
        if method == "POST":
            table = path.split("/")[-2]
            if uuid.UUID(params["client_token"]).version != 4:
                raise FeishuError("invalid client token", code=1254037)
            self.tokens.add(params["client_token"])
            identifier = f"rec{len(self.created) + 1}"
            self.created.append((table, identifier))
        else:
            table, _, identifier = path.split("/")[-3:]
        if method == "DELETE":
            self.deleted.append((table, identifier))
            del self.rows[table, identifier]
            return {"data": {"deleted": True}}
        row = {"record_id": identifier, **body}
        self.rows[table, identifier] = row
        if method == "POST" and self.fail_once:
            self.fail_once = False
            raise FeishuError("lost response after successful commit", True)
        return {"data": {"record": row}}


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.monitor = Monitor(Path(self.temp.name))
        self.now = int(time.time())

    def start(self, timestamp):
        return self.monitor.start("物理讲义", "Word 制作", "Terra", "中", "网页", requested=timestamp)

    def test_duration_is_explicit_and_invalid_values_stay_missing(self):
        normalized = normalize({"rateLimits": {"limitId": "codex", "primary": {
            "windowDurationMins": 10080, "usedPercent": 0, "resetsAt": None,
        }, "secondary": {"usedPercent": 101}}})
        self.assertEqual(normalized["codex"][0]["used"], 0)
        self.assertEqual(normalized["codex"][0]["duration"], 10080)
        self.assertIsNone(normalized["codex"][1]["duration"])
        self.assertIsNone(normalized["codex"][1]["used"])

    def test_reset_cards_use_official_count_and_distinguish_missing_details(self):
        self.assertIsNone(reset_card_fields({})[RESET_COUNT])
        empty = reset_card_fields({"rateLimitResetCredits": {"availableCount": 0, "credits": []}})
        self.assertEqual(empty[RESET_COUNT], 0)
        self.assertEqual(empty[RESET_EXPIRY], "无可用卡")
        count_only = reset_card_fields({"rateLimitResetCredits": {"availableCount": 2, "credits": None}})
        self.assertEqual(count_only[RESET_COUNT], 2)
        self.assertEqual(count_only[RESET_STATUS], "仅返回张数")
        details = reset_card_fields({"rateLimitResetCredits": {"availableCount": 2, "credits": [{
            "id": "private-card-id", "status": "available", "resetType": "codexRateLimits",
            "grantedAt": 1795668964, "expiresAt": 1798260964,
        }]}})
        self.assertEqual(details[RESET_COUNT], 2)
        self.assertEqual(details[RESET_STATUS], "明细不完整")
        self.assertEqual(details[RESET_EXPIRY], "2026-12-26 12:56:04")
        self.assertNotIn("private-card-id", details[RESET_DETAILS])

    def test_reset_card_history_and_current_sync_preserve_data_on_failure(self):
        config = {"app_id": "cli_test", "base": "base_test123"}
        self.monitor.config_path.write_text(json.dumps({"feishu": config}), encoding="utf-8")
        fake = MockBase(config)
        first = capture_at(self.now)
        first["reset_cards"] = reset_card_fields({"rateLimitResetCredits": {"availableCount": 1}})
        second = capture_at(self.now + 20)
        second["reset_cards"] = reset_card_fields({"rateLimitResetCredits": {"availableCount": 0}})
        failure = capture_at(self.now + 21, error="网络中断")
        with patch("monitor.capture", side_effect=[first, second, failure]), patch("monitor.Base", return_value=fake):
            self.monitor.collect()
            self.monitor.collect()
            self.monitor.collect()
        history = [row["fields"][RESET_COUNT] for (table, _), row in fake.rows.items() if table == "tblHistory"]
        current = [row["fields"] for (table, _), row in fake.rows.items() if table == "tblCurrent"]
        self.assertEqual(history, [1, 0])
        self.assertEqual(current[0][RESET_COUNT], 0)
        self.assertEqual(current[0]["运行状态"], "采集失败")

    def test_feishu_permission_error_names_operation_and_missing_scopes(self):
        base = Base({"app_id": "cli_test", "base": "base_test123"})
        body = {"code": 99991672, "error": {"permission_violations": [
            {"subject": "bitable:app"}, {"subject": "base:table:read"},
            {"subject": "https://example.com/ignore"}, {"subject": "bitable:app"},
        ]}}
        http_error = HTTPError("https://open.feishu.cn", 403, "forbidden", {},
                               BytesIO(json.dumps(body).encode()))
        with patch.object(base.opener, "open", side_effect=http_error):
            with self.assertRaises(FeishuError) as raised:
                base.tables()
        self.assertEqual(raised.exception.code, 99991672)
        self.assertIn("列出数据表", str(raised.exception))
        self.assertIn("base:table:read、bitable:app", str(raised.exception))
        self.assertNotIn("example.com", str(raised.exception))

    def test_watch_uses_seconds_from_settings_and_rereads_changes(self):
        self.monitor.config_path.write_text(json.dumps({"interval_minutes": 2}), encoding="utf-8")
        self.assertEqual(self.monitor.load_settings()["interval_seconds"], 120)
        self.monitor.set_interval(2)
        tick = 0
        calls = []

        def collect():
            calls.append(tick)
            if len(calls) == 2:
                self.monitor.set_interval(3)
            if len(calls) == 3:
                raise KeyboardInterrupt

        def sleep(seconds):
            nonlocal tick
            tick += seconds

        with patch.object(self.monitor, "collect", side_effect=collect), \
                patch("monitor.time.monotonic", side_effect=lambda: tick), patch("monitor.time.sleep", side_effect=sleep):
            with self.assertRaises(KeyboardInterrupt):
                self.monitor.watch()
        self.assertEqual(calls, [0, 2, 5])

    def test_zero_delta_and_per_window_reset(self):
        first = capture_at(self.now)
        last = capture_at(self.now + 20, reset=self.now + 4000)
        with patch("monitor.capture", side_effect=[first, last]):
            task = self.start(self.now)
            reopened = Monitor(self.temp.name)
            done = reopened.finish(task["id"], "no", "含原生公式", requested=self.now + 20)
        fields = task_fields(done, "codex")
        self.assertEqual(fields["5 小时观察变化（百分点）"], 0)
        self.assertEqual(fields["5 小时可信程度"], "可比较")
        self.assertIn("低于显示精度", fields["5 小时说明"])
        self.assertEqual(fields["每周可信程度"], "无法计算")
        self.assertIsNone(fields["每周观察变化（百分点）"])

    def test_overlap_and_failed_capture_keep_last_good_quota(self):
        reset = self.now + 4000
        snapshots = [capture_at(self.now + i, reset=reset, used=15 + i) for i in range(3)]
        failure = capture_at(self.now + 3, error="网络中断")
        with patch("monitor.capture", side_effect=[*snapshots, failure]):
            first = self.start(self.now)
            self.start(self.now + 1)
            task = self.monitor.finish(first["id"], "no", requested=self.now + 2)
            self.monitor.collect(False)
        fields = task_fields(task, "codex")
        self.assertEqual(fields["5 小时观察变化（百分点）"], 2)
        self.assertEqual(fields["5 小时可信程度"], "可能受干扰")
        status = self.monitor.status()
        self.assertEqual(status["current"][0]["5 小时剩余（%）"], 83)
        self.assertEqual(status["current"][0]["运行状态"], "采集失败")
        self.assertEqual(status["capture"]["success"], self.now + 2)

    def test_missing_pool_and_unknown_activity(self):
        first = capture_at(self.now)
        last = capture_at(self.now + 1, reset=self.now + 4000)
        last["pools"]["other"] = last["pools"]["codex"]
        with patch("monitor.capture", side_effect=[first, last]):
            task = self.start(self.now)
            task = self.monitor.finish(task["id"], "unknown", requested=self.now + 1)
        self.assertEqual(task_fields(task, "other")["5 小时可信程度"], "无法计算")
        fields = task_fields(task, "codex")
        self.assertEqual(fields["5 小时可信程度"], "可能受干扰")
        self.assertIn("其他活动未确认", fields["5 小时说明"])

    def test_sync_retry_is_idempotent_and_history_expires(self):
        config = {"app_id": "cli_test", "base": "base_test123"}
        self.monitor.config_path.write_text(json.dumps({"feishu": config}), encoding="utf-8")
        fake = MockBase(config)
        fake.fail_once = True
        with patch("monitor.capture", side_effect=[
            capture_at(self.now - 31 * 86400), capture_at(self.now),
            capture_at(self.now + 60, used=19),
        ]), patch("monitor.Base", return_value=fake), patch("feishu.time.sleep"):
            self.monitor.collect(False)
            # Have a previously synced record cross the retention boundary.
            with patch("monitor.time.time", return_value=self.now - 30 * 86400):
                self.assertEqual(self.monitor.sync()[1], 2)
            self.monitor.collect()
            self.monitor.collect()
            self.assertEqual(self.monitor.sync()[1], 0)
        self.assertEqual([table for table, _ in fake.created].count("tblCurrent"), 1)
        self.assertEqual([table for table, _ in fake.created].count("tblHistory"), 2)
        self.assertEqual(len(fake.deleted), 1)
        current = next(row for (table, _), row in fake.rows.items() if table == "tblCurrent")
        self.assertEqual(current["fields"]["5 小时剩余（%）"], 81)
        self.assertEqual(self.monitor.status()["pending"], 0)


if __name__ == "__main__":
    unittest.main()
