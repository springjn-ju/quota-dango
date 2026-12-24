"""Local state, collection, sync, and command-line entry points."""
import argparse
from contextlib import contextmanager
from getpass import getpass
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
import uuid

from feishu import (RECORD_NOT_FOUND, Base, FeishuError, base_token, outgoing_fields,
                    retry, store_secret)
from quota import (DURATIONS, QuotaError, capture, china_time, compare, pool_status,
                   remaining, reset_card_fields, window)

ROOT = Path(__file__).resolve().parent


class MonitorError(Exception):
    pass


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def home():
    if os.environ.get("QUOTA_MONITOR_HOME"):
        return Path(os.environ["QUOTA_MONITOR_HOME"]).expanduser().resolve()
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "CodexQuotaMonitor"
    return Path.home() / ".local" / "state" / "codex-quota-monitor"


def key_for(*parts):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, encode(parts)))


def windows_text(windows):
    if not windows:
        return "不可用"
    lines = []
    for item in windows:
        duration = item["duration"]
        label = f"{duration} 分钟" if duration is not None else f"未知长度（{item['slot']}）"
        used = f"{item['used']:g}%" if item["used"] is not None else "不可用"
        lines.append(f"{label}｜已使用 {used}｜恢复 {china_time(item['reset'])}")
    return "\n".join(lines)


def quota_fields(account, pool, windows):
    fields = {"账户名称": account, "额度池标识": pool, "窗口明细": windows_text(windows)}
    for duration, label in DURATIONS.items():
        item = window(windows, duration)
        fields[f"{label}已使用（%）"] = item["used"] if item else None
        fields[f"{label}剩余（%）"] = remaining(item)
        fields[f"{label}恢复时间"] = china_time(item["reset"] if item else None)
    return fields


def task_fields(task, pool):
    first = task["before"]
    last = task["after"] or {"pools": {}, "at": None, "error": ""}
    before = first["pools"].get(pool, [])
    after = last["pools"].get(pool, [])
    fields = {
        "账户名称": task["account"], "额度池标识": pool or "不可用",
        "任务名称": task["name"], "任务类型": task["type"], "模型名称": task["model"],
        "思考档位": task["effort"], "使用入口": task["entry"], "备注": task["notes"],
        "开始时间": china_time(task["started"]), "结束时间": china_time(task["ended"]),
        "任务前读取时间": china_time(first["at"]), "任务后读取时间": china_time(last["at"]),
        "任务前窗口明细": windows_text(before), "任务后窗口明细": windows_text(after),
        "任务前读取错误": first["error"], "任务后读取错误": last["error"],
        "数据来源": "额度快照差值",
    }
    for duration, label in DURATIONS.items():
        pre, post = window(before, duration), window(after, duration)
        delta, confidence, reason = compare(task, pool, duration, task["tolerance"])
        fields.update({
            f"{label}任务前剩余（%）": remaining(pre),
            f"{label}任务后剩余（%）": remaining(post),
            f"{label}任务前恢复时间": china_time(pre["reset"] if pre else None),
            f"{label}任务后恢复时间": china_time(post["reset"] if post else None),
            f"{label}观察变化（百分点）": delta,
            f"{label}可信程度": confidence,
            f"{label}说明": reason,
        })
    return fields


class Monitor:
    def __init__(self, directory=None):
        self.directory = Path(directory) if directory is not None else home()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.config_path = self.directory / "config.json"
        self.settings = self.load_settings()
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS records (
                    kind TEXT NOT NULL, key TEXT NOT NULL, at REAL NOT NULL,
                    payload TEXT NOT NULL, destination TEXT, remote_id TEXT,
                    pending INTEGER NOT NULL DEFAULT 1, PRIMARY KEY (kind, key)
                );
            """)

    def load_settings(self):
        defaults = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
        if not self.config_path.exists():
            return defaults
        try:
            custom = json.loads(self.config_path.read_text(encoding="utf-8-sig"))
            settings = {**defaults, **custom, "feishu": {**defaults["feishu"], **custom.get("feishu", {})}}
            if "interval_seconds" not in custom and "interval_minutes" in custom:
                legacy = custom["interval_minutes"]
                if type(legacy) is not int or legacy < 1:
                    raise ValueError
                settings["interval_seconds"] = legacy * 60
            for label in ("interval_seconds", "history_interval_minutes", "history_retention_days",
                          "stale_after_minutes", "task_read_tolerance_seconds"):
                if type(settings[label]) is not int or settings[label] < 1:
                    raise ValueError
            for label in ("account_name", "codex_executable", "codex_home"):
                if not isinstance(settings[label], str):
                    raise ValueError
            if not settings["account_name"].strip():
                raise ValueError
            for label in ("app_id", "base"):
                if not isinstance(settings["feishu"][label], str):
                    raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise MonitorError("config.json 格式无效，请对照配置模板") from None
        return settings

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.directory / "monitor.sqlite", timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @contextmanager
    def lease(self, filename, busy_message):
        # SQLite releases the process-level lease on exit or crash, including on Windows.
        lock = sqlite3.connect(self.directory / filename, timeout=0.1)
        try:
            try:
                lock.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if "locked" in str(exc):
                    raise MonitorError(busy_message) from None
                raise
            yield
        finally:
            lock.close()

    @contextmanager
    def exclusive(self):
        with self.lease("run.sqlite", "另一个采集或同步操作正在运行，请稍后重试"):
            self.settings = self.load_settings()
            yield

    def write_settings(self):
        temp = self.config_path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.settings, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(self.config_path)

    @contextmanager
    def edit_settings(self):
        with self.lease("config.sqlite", "另一个窗口正在保存设置，请稍后重试"):
            self.settings = self.load_settings()
            yield
            self.write_settings()

    def set_interval(self, seconds):
        if type(seconds) is not int or seconds < 1:
            raise MonitorError("采集间隔须为正整数秒")
        with self.edit_settings():
            self.settings["interval_seconds"] = seconds
            self.settings.pop("interval_minutes", None)

    @staticmethod
    def state(db, key, default=None):
        row = db.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    @staticmethod
    def set_state(db, key, value):
        db.execute("INSERT OR REPLACE INTO state VALUES (?, ?)", (key, encode(value)))

    @staticmethod
    def record(db, kind, key, at, payload):
        db.execute("""
            INSERT INTO records (kind, key, at, payload) VALUES (?, ?, ?, ?)
            ON CONFLICT(kind, key) DO UPDATE
            SET at = excluded.at, payload = excluded.payload, pending = 1
        """, (kind, key, at, encode(payload)))

    def retain(self, db, now):
        cutoff = now - self.settings["history_retention_days"] * 86400
        db.execute("DELETE FROM records WHERE kind = 'history' AND at < ? AND remote_id IS NULL",
                   (cutoff,))
        return cutoff

    def save_capture(self, db, snapshot):
        account = self.settings["account_name"]
        at, pools, error = snapshot["at"], snapshot["pools"], snapshot["error"]
        previous = self.state(db, f"capture:{account}", {})
        unavailable_cards = reset_card_fields({})
        cards = snapshot.get("reset_cards") or unavailable_cards
        last_cards = previous.get("reset_cards")
        cards_changed = cards != (last_cards or unavailable_cards)
        self.set_state(db, f"capture:{account}", {
            "attempt": at, "success": at if pools else previous.get("success"), "error": error,
            "reset_cards": cards if pools else last_cards,
        })
        last_history = self.state(db, f"history:{account}", {})
        known = db.execute("SELECT key, payload FROM records WHERE kind = 'current'").fetchall()
        for row in known:
            fields = json.loads(row["payload"])
            pool = fields["额度池标识"]
            if fields["账户名称"] != account or pool in pools:
                continue
            if error:
                fields.update({"最后采集尝试": china_time(at), "运行状态": "采集失败",
                               "错误说明": error})
            else:
                fields.update(quota_fields(account, pool, []))
                fields.update(cards)
                fields.update({"数据采集时间": "不可用", "最后采集尝试": china_time(at),
                               "运行状态": "额度池暂未返回", "错误说明": "本次响应缺少该额度池"})
            self.record(db, "current", row["key"], at, fields)
        for pool, windows in pools.items():
            fields = quota_fields(account, pool, windows)
            fields.update(cards)
            fields.update({"数据采集时间": china_time(at), "运行状态": pool_status(windows)})
            if cards_changed or at - last_history.get(pool, 0) >= self.settings["history_interval_minutes"] * 60:
                self.record(db, "history", str(uuid.uuid4()), at, fields)
                last_history[pool] = at
            self.record(db, "current", key_for(account, pool), at,
                        {**fields, "最后采集尝试": china_time(at), "错误说明": ""})
        self.set_state(db, f"history:{account}", last_history)
        self.retain(db, at)

    def collect(self, sync=True):
        with self.exclusive():
            snapshot = capture(self.settings)
            with self.db() as db:
                self.save_capture(db, snapshot)
            if sync:
                self.try_sync()
            return snapshot

    def watch(self):
        with self.lease("watch.sqlite", "本机后台采集已经运行"):
            logging.info("后台采集已启动")
            while True:
                started = time.monotonic()
                try:
                    self.collect()
                except MonitorError as exc:
                    logging.warning("后台采集跳过本轮 %s", exc)
                # Reload edits while waiting and never overlap collection cycles.
                while True:
                    try:
                        interval = self.load_settings()["interval_seconds"]
                    except MonitorError:
                        interval = self.settings["interval_seconds"]
                    elapsed = time.monotonic() - started
                    if elapsed >= interval:
                        break
                    time.sleep(min(1.0, interval - elapsed))

    def start(self, name, category, model, effort, entry, notes="", requested=None):
        if not all(value.strip() for value in (name, category, model, effort, entry)):
            raise MonitorError("请填写任务名称、类型、模型、思考档位和入口")
        with self.exclusive():
            now = requested or time.time()
            snapshot = capture(self.settings)
            task_id = uuid.uuid4().hex
            with self.db() as db:
                self.save_capture(db, snapshot)
                tasks = self.tasks(db)
                account = self.settings["account_name"]
                overlapping = [
                    task for task in tasks if task["account"] == account
                    and (task["ended"] is None or task["ended"] >= now)
                ]
                for other in overlapping:
                    if not other["overlap"]:
                        other["overlap"] = True
                        self.save_task(db, other)
                task = {
                    "id": task_id, "account": account, "name": name.strip(), "type": category.strip(),
                    "model": model.strip(), "effort": effort.strip(), "entry": entry.strip(),
                    "started": now, "ended": None, "before": snapshot, "after": None,
                    "notes": notes.strip(), "activity": "unknown", "overlap": bool(overlapping),
                    "tolerance": self.settings["task_read_tolerance_seconds"],
                }
                self.save_task(db, task)
            logging.info("任务开始记录已保存")
            return task

    def finish(self, identifier, activity, notes=None, requested=None):
        if activity not in {"yes", "no", "unknown"}:
            raise MonitorError("请指定是否有其他活动")
        with self.exclusive():
            with self.db() as db:
                matches = [task for task in self.tasks(db) if task["id"].startswith(identifier)]
            if not identifier or len(matches) != 1 or matches[0]["ended"] is not None:
                raise MonitorError("请指定唯一且仍在进行的任务 ID")
            task = matches[0]
            if task["account"] != self.settings["account_name"]:
                raise MonitorError("请把配置中的账户名称改回任务开始时的名称")
            end = requested or time.time()
            snapshot = capture(self.settings)
            task.update({"ended": end, "after": snapshot, "activity": activity})
            if notes is not None:
                task["notes"] = notes.strip()
            with self.db() as db:
                self.save_capture(db, snapshot)
                self.save_task(db, task)
            logging.info("任务结束记录已保存")
            return task

    @staticmethod
    def tasks(db, limit=None):
        sql = "SELECT payload FROM tasks ORDER BY rowid DESC"
        rows = db.execute(sql if limit is None else sql + " LIMIT ?", () if limit is None else (limit,))
        return [json.loads(row["payload"]) for row in rows]

    def save_task(self, db, task):
        db.execute("""
            INSERT INTO tasks VALUES (?, ?)
            ON CONFLICT(id) DO UPDATE SET payload = excluded.payload
        """, (task["id"], encode(task)))
        if task["after"] is None:
            return
        pools = set(task["before"]["pools"]) | set(task["after"]["pools"])
        for pool in sorted(pools) if pools else [""]:
            self.record(db, "tasks", key_for(task["id"], pool), task["ended"], task_fields(task, pool))

    def status(self):
        self.settings = self.load_settings()
        account = self.settings["account_name"]
        with self.db() as db:
            state = self.state(db, f"capture:{account}", {})
            sync = self.state(db, "sync", {})
            current = [json.loads(row["payload"]) for row in
                       db.execute("SELECT payload FROM records WHERE kind = 'current' ORDER BY key")]
            pending = db.execute("SELECT COUNT(*) FROM records WHERE pending = 1").fetchone()[0]
            tasks = self.tasks(db, 250)
        return {"capture": state, "current": [row for row in current if row["账户名称"] == account],
                "sync": sync, "tasks": tasks, "pending": pending,
                "stale": not state.get("success") or time.time() - state["success"] >
                self.settings["stale_after_minutes"] * 60}

    def configure(self, app_id, base, secret):
        if not re.fullmatch(r"cli_[A-Za-z0-9]+", app_id):
            raise MonitorError("请输入飞书自建应用的 App ID")
        token = base_token(base)
        with self.edit_settings():
            store_secret(app_id, secret)
            self.settings["feishu"] = {"app_id": app_id, "base": token}

    def setup_feishu(self):
        with self.exclusive():
            base = Base(self.settings["feishu"])
            retry(base.authenticate)
            return base.tables(create=True)

    def check_feishu(self):
        with self.exclusive():
            base = Base(self.settings["feishu"])
            retry(base.authenticate)
            return retry(base.tables)

    def sync(self):
        with self.exclusive():
            return self.try_sync()

    def try_sync(self):
        config = self.settings["feishu"]
        if not config["app_id"] or not config["base"]:
            return "未配置飞书", 0
        try:
            return self.send_records(config)
        except FeishuError as exc:
            logging.warning("同步失败 %s", exc)
            with self.db() as db:
                state = self.state(db, "sync", {})
                self.set_state(db, "sync", {**state, "error": str(exc)})
            return str(exc), 0

    def creation_token(self, state_key):
        with self.db() as db:
            token = self.state(db, state_key)
            if not token:
                token = str(uuid.uuid4())
                self.set_state(db, state_key, token)
            return token

    def send_records(self, config):
        base = Base(config)
        with self.db() as db:
            cutoff = self.retain(db, time.time())
            work = db.execute("""
                SELECT 1 FROM records WHERE pending = 1
                    OR substr(destination, 1, length(?)) != ?
                    OR (kind = 'history' AND at < ? AND remote_id IS NOT NULL)
                LIMIT 1
            """, (base.base + "/", base.base + "/", cutoff)).fetchone()
        if not work:
            return "已同步，无待发送记录", 0
        logging.info("开始飞书同步")
        retry(base.authenticate)
        tables = retry(base.tables)
        destinations = {kind: f"{base.base}/{table}" for kind, table in tables.items()}
        with self.db() as db:
            expired = db.execute("SELECT * FROM records WHERE kind = 'history' AND at < ? "
                                 "AND destination = ? AND remote_id IS NOT NULL ORDER BY at LIMIT 50",
                                 (cutoff, destinations["history"])).fetchall()
            db.execute("DELETE FROM records WHERE kind = 'history' AND at < ? AND destination != ?",
                       (cutoff, destinations["history"]))
            records = db.execute("""
                SELECT * FROM records WHERE (pending = 1 OR destination != CASE kind
                    WHEN 'current' THEN ? WHEN 'tasks' THEN ? ELSE ? END)
                     AND (kind != 'history' OR at >= ?)
                ORDER BY CASE kind WHEN 'current' THEN 0 WHEN 'tasks' THEN 1 ELSE 2 END, at
                LIMIT 70
            """, (destinations["current"], destinations["tasks"], destinations["history"],
                  cutoff)).fetchall()
        sent = 0
        error = ""
        deadline = time.monotonic() + 75
        for row in records:
            kind, key = row["kind"], row["key"]
            if time.monotonic() > deadline:
                break
            table = tables[kind]
            destination = destinations[kind]
            record_id = row["remote_id"] if row["destination"] == destination else None
            token_key = f"create:{destination}:{key}"
            fields = outgoing_fields(kind, json.loads(row["payload"]), time.time())
            try:
                try:
                    token = self.creation_token(token_key) if not record_id else None
                    remote_id = retry(lambda: base.upsert(table, key, fields, record_id, token))
                except FeishuError as exc:
                    if exc.code != RECORD_NOT_FOUND or not record_id:
                        raise
                    token = self.creation_token(token_key)
                    remote_id = retry(lambda: base.upsert(table, key, fields, create_token=token))
            except FeishuError as exc:
                error = str(exc)
                logging.warning("同步失败 %s", exc)
                if exc.retryable:
                    break
                continue
            with self.db() as db:
                db.execute("UPDATE records SET destination = ?, remote_id = ?, pending = 0 "
                           "WHERE kind = ? AND key = ?", (destination, remote_id, kind, key))
                db.execute("DELETE FROM state WHERE key = ?", (token_key,))
                self.set_state(db, "sync", {"success": time.time(), "error": ""})
            sent += 1
        for row in expired:
            if time.monotonic() > deadline or error:
                break
            try:
                retry(lambda: base.delete(tables["history"], row["remote_id"]))
            except FeishuError as exc:
                error = str(exc)
                break
            with self.db() as db:
                db.execute("DELETE FROM records WHERE kind = 'history' AND key = ?", (row["key"],))
        with self.db() as db:
            self.set_state(db, "sync", {**self.state(db, "sync", {}), "error": error})
        logging.info("同步结束，写入 %d 条", sent)
        return error or "已完成本轮同步", sent


def setup_logging(directory):
    directory.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(directory / "monitor.log", maxBytes=800_000, backupCount=3,
                                  encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler],
                        format="%(asctime)s %(levelname)s %(message)s")
    logging.info("监测程序启动")


def main():
    parser = argparse.ArgumentParser(description="额度团子：ChatGPT 与 Codex 额度监测")
    commands = parser.add_subparsers(dest="command")
    collect = commands.add_parser("collect", help="手动采集并同步")
    collect.add_argument("--local", action="store_true", help="仅采集与保存到本机")
    commands.add_parser("watch", help="在后台按配置持续采集并同步")
    interval = commands.add_parser("interval", help="修改后台采集间隔")
    interval.add_argument("seconds", type=int, nargs="?")
    for command in ("gui", "status", "sync", "configure-feishu", "setup-feishu", "check-feishu"):
        commands.add_parser(command)
    start = commands.add_parser("start")
    for field in ("name", "type", "model", "effort", "entry"):
        start.add_argument(f"--{field}", required=True)
    start.add_argument("--notes", default="")
    end = commands.add_parser("end")
    end.add_argument("task_id")
    end.add_argument("--activity", choices=("yes", "no", "unknown"), default="unknown")
    end.add_argument("--notes")
    args = parser.parse_args()
    setup_logging(home())
    try:
        monitor = Monitor()
        match args.command:
            case None | "gui":
                from desktop import run
                run(monitor)
            case "collect":
                result = monitor.collect(not args.local)
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return int(bool(result["error"]))
            case "watch":
                monitor.watch()
            case "interval":
                if args.seconds is not None:
                    monitor.set_interval(args.seconds)
                print(monitor.settings["interval_seconds"])
            case "status":
                state = monitor.status()
                del state["tasks"]
                print(json.dumps(state, ensure_ascii=False, indent=2))
            case "configure-feishu":
                app_id = input("飞书 App ID: ").strip()
                base = input("独立多维表格链接或 Base token: ").strip()
                if not sys.stdin.isatty():
                    raise MonitorError("请在交互式 PowerShell 终端中本地录入密钥")
                monitor.configure(app_id, base, getpass("App Secret（不回显）: ").strip())
                print("飞书配置已保存")
            case "setup-feishu":
                monitor.setup_feishu()
                print("三张飞书数据表已就绪")
            case "check-feishu":
                monitor.check_feishu()
                print("应用凭据和目标表读取权限可用，三张数据表已存在")
            case "sync":
                message, count = monitor.sync()
                print(f"{message}（写入 {count} 条）")
                return int(bool(monitor.status()["sync"].get("error")))
            case "start":
                task = monitor.start(args.name, args.type, args.model, args.effort, args.entry, args.notes)
                print(f"已开始 {task['id']}，前置读数：{task['before']['error'] or '已保存'}")
            case "end":
                task = monitor.finish(args.task_id, args.activity, args.notes)
                print(f"已结束 {task['id']}，后置读数：{task['after']['error'] or '已保存'}")
    except KeyboardInterrupt:
        logging.info("后台采集已停止")
        return 0
    except (FeishuError, MonitorError, QuotaError) as exc:
        logging.error("%s", exc)
        if sys.stderr is None and args.command in {None, "gui"}:
            from tkinter import messagebox
            messagebox.showerror("额度团子", str(exc))
        elif sys.stderr is not None:
            print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
