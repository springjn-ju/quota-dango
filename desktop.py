"""Native Windows desktop for viewing quotas and recording task boundaries."""
import logging
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

from monitor import task_fields
from quota import DURATIONS, RESET_COUNT, RESET_EXPIRY, RESET_STATUS, china_time

BG = "#f4f7fc"
INK = "#172641"
MUTED = "#50617d"
ACCENT = "#2856c4"


def run(monitor):
    if os.name == "nt":
        from windows_tray import activate_existing
        if activate_existing(monitor.directory):
            return
    root = tk.Tk()
    Desktop(root, monitor)
    root.mainloop()


class Desktop:
    def __init__(self, root, monitor):
        self.root = root
        self.monitor = monitor
        self.events = queue.Queue()
        self.tray_events = queue.SimpleQueue()
        self.tray = None
        self.buttons = []
        self.task_data = {}
        self.task_signature = None
        self.busy = False
        root.title("额度团子")
        root.geometry("1060x700")
        root.minsize(760, 560)
        root.configure(bg=BG)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(2, weight=1)

        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(".", font=("Microsoft YaHei UI", 10), foreground=INK)
        style.configure("Shell.TFrame", background=BG)
        style.configure("Shell.TLabel", background=BG, foreground=MUTED)
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 23, "bold"),
                        background=BG, foreground=INK)
        style.configure("Overview.TFrame", background="white")
        style.configure("Overview.TLabel", background="white", foreground=MUTED)
        style.configure("OverviewValue.TLabel", background="white", foreground=INK,
                        font=("Microsoft YaHei UI", 12, "bold"))
        style.configure("TButton", padding=(12, 6))
        style.configure("Primary.TButton", background=ACCENT, foreground="white")
        style.map("Primary.TButton", background=[("active", "#234bab"), ("disabled", "#8495bd")],
                  foreground=[("disabled", "#ffffff")])
        style.configure("Treeview", rowheight=32, background="white", fieldbackground="white")
        style.configure("Treeview.Heading", background="#e9effb", padding=(8, 8))
        style.configure("TNotebook.Tab", padding=(16, 8))

        toolbar = ttk.Frame(root, style="Shell.TFrame", padding=(20, 15))
        toolbar.grid(row=0, column=0, sticky="ew")
        toolbar.columnconfigure(0, weight=1)
        ttk.Label(toolbar, text="额度团子", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        self.button(toolbar, "立即采集", lambda: self.work(self.collect), 1, True)
        self.button(toolbar, "同步飞书", lambda: self.work(self.sync), 2)
        self.button(toolbar, "飞书设置", self.feishu_dialog, 3)
        overview = ttk.Frame(root, style="Shell.TFrame", padding=(20, 0, 20, 10))
        overview.grid(row=1, column=0, sticky="ew")
        overview.columnconfigure((0, 1), weight=1, uniform="overview")
        interval_box = ttk.Frame(overview, style="Overview.TFrame", padding=12)
        interval_box.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
        interval_box.columnconfigure(0, weight=1)
        ttk.Label(interval_box, text="自动采集与同步", style="Overview.TLabel").grid(
            row=0, column=0, sticky="w")
        self.interval_value = ttk.Label(interval_box, style="OverviewValue.TLabel")
        self.interval_value.grid(row=1, column=0, sticky="w", pady=(4, 0))
        interval_button = ttk.Button(interval_box, text="修改间隔", command=self.interval_dialog)
        interval_button.grid(row=0, column=1, rowspan=2, padx=(8, 0))
        self.buttons.append(interval_button)

        reset_box = ttk.Frame(overview, style="Overview.TFrame", padding=12)
        reset_box.grid(row=0, column=1, sticky="nsew", padx=(5, 0))
        ttk.Label(reset_box, text="重置卡", style="Overview.TLabel").grid(row=0, column=0, sticky="w")
        self.reset_count = ttk.Label(reset_box, style="OverviewValue.TLabel")
        self.reset_count.grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.reset_detail = ttk.Label(reset_box, style="Overview.TLabel")
        self.reset_detail.grid(row=2, column=0, sticky="w", pady=(3, 0))
        self.health = ttk.Label(overview, style="Shell.TLabel", padding=(0, 8, 0, 0), wraplength=700)
        self.health.grid(row=1, column=0, columnspan=2, sticky="ew")

        tabs = ttk.Notebook(root)
        tabs.grid(row=2, column=0, padx=20, pady=(0, 10), sticky="nsew")
        quotas = ttk.Frame(tabs, padding=10)
        tasks = ttk.Frame(tabs, padding=10)
        tabs.add(quotas, text="当前额度")
        tabs.add(tasks, text="任务记录")
        quotas.columnconfigure(0, weight=1)
        quotas.rowconfigure(0, weight=1)
        self.quota_grid = self.tree(quotas, 0, (
            ("额度池", 120), ("窗口", 100), ("已使用", 88), ("剩余", 88),
            ("恢复时间（北京时间）", 180), ("采集状态", 150),
        ))
        self.quota_detail = ttk.Label(quotas, padding=(3, 10, 3, 3), wraplength=700)
        self.quota_detail.grid(row=1, column=0, sticky="ew")

        tasks.columnconfigure(0, weight=1)
        tasks.rowconfigure(1, weight=1)
        actions = ttk.Frame(tasks)
        actions.grid(row=0, column=0, pady=(0, 8), sticky="w")
        self.button(actions, "开始任务", lambda: self.task_dialog(), 0, True)
        self.button(actions, "结束所选任务", self.end_selected, 1)
        self.task_grid = self.tree(tasks, 1, (
            ("任务名称", 185), ("类型", 86), ("模型", 91), ("档位", 70),
            ("入口", 110), ("开始时间", 167), ("状态", 86),
        ))
        self.task_grid.bind("<<TreeviewSelect>>", self.task_details)
        self.task_detail = tk.Text(tasks, height=7, wrap="word", relief="flat",
                                   padx=8, pady=5, background="#edf2fc", foreground=INK,
                                   font=("Microsoft YaHei UI", 10))
        self.task_detail.grid(row=2, column=0, pady=(8, 0), sticky="ew")
        self.task_detail.configure(state="disabled")

        self.message = ttk.Label(root, style="Shell.TLabel", padding=(22, 3, 20, 12), wraplength=900)
        self.message.grid(row=3, column=0, sticky="ew")
        self.refresh()
        if os.name == "nt":
            from windows_tray import Tray
            self.tray = Tray(monitor.directory, self.tray_events)
        root.protocol("WM_DELETE_WINDOW", self.close_window)
        root.after(150, self.check_work)
        root.after(5000, self.periodic_refresh)

    def button(self, frame, label, action, index, primary=False):
        button = ttk.Button(frame, text=label, command=action,
                            style="Primary.TButton" if primary else "TButton")
        button.grid(row=0, column=index, padx=(0 if index == 0 else 6, 0))
        self.buttons.append(button)

    @staticmethod
    def tree(parent, row, columns):
        keys = [label for label, width in columns]
        tree = ttk.Treeview(parent, columns=keys, show="headings", selectmode="browse")
        for label, width in columns:
            tree.heading(label, text=label, anchor="w")
            tree.column(label, width=width, minwidth=57, anchor="w")
        scroll = ttk.Scrollbar(parent, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.grid(row=row, column=0, sticky="nsew")
        scroll.grid(row=row, column=1, sticky="ns")
        return tree

    def collect(self):
        result = self.monitor.collect()
        return result["error"] or f"已读取 {len(result['pools'])} 个额度池"

    def sync(self):
        msg, count = self.monitor.sync()
        return f"{msg}，写入 {count} 条"

    def work(self, action):
        if self.busy:
            return
        self.busy = True
        for button in self.buttons:
            button.state(["disabled"])
        self.message.configure(text="正在处理…")

        def process():
            try:
                self.events.put(action())
            except Exception as exc:
                if type(exc).__name__ in {"MonitorError", "FeishuError", "QuotaError"}:
                    self.events.put(str(exc))
                else:
                    logging.error("桌面操作失败（%s）", type(exc).__name__)
                    self.events.put(f"操作未完成（{type(exc).__name__}），请查看本机日志")

        threading.Thread(target=process, daemon=True).start()

    def check_work(self):
        while not self.tray_events.empty():
            event = self.tray_events.get()
            if event == "show":
                self.show_window()
            elif event == "exit":
                if self.exit_window():
                    return
                self.show_window()
            elif event == "unavailable" and self.root.state() == "withdrawn":
                self.show_window()
        try:
            text = self.events.get_nowait()
        except queue.Empty:
            pass
        else:
            self.busy = False
            for button in self.buttons:
                button.state(["!disabled"])
            self.message.configure(text=text)
            self.refresh()
        self.root.after(150, self.check_work)

    def show_window(self):
        self.root.state("normal")
        self.root.lift()
        self.root.focus_force()

    def close_window(self):
        if self.tray is not None and self.tray.icon_added:
            self.root.withdraw()
        else:
            self.exit_window()

    def exit_window(self):
        if self.busy:
            self.message.configure(text="正在保存或同步，请完成后再退出")
            return False
        if self.tray is not None:
            self.tray.close()
        self.root.destroy()
        return True

    def periodic_refresh(self):
        if not self.busy:
            self.refresh()
        self.root.after(5000, self.periodic_refresh)

    def refresh(self):
        state = self.monitor.status()
        capture = state["capture"]
        sync = state["sync"]
        seconds = self.monitor.settings["interval_seconds"]
        interval = f"每 {seconds} 秒"
        if seconds % 60 == 0:
            interval += f"（{seconds // 60} 分钟）"
        self.interval_value.configure(text=interval)
        label = "数据过期" if state["stale"] else "数据有效"
        self.health.configure(text=f"{label}   最近成功采集 {china_time(capture.get('success'))}"
                              f"   最近成功同步 {china_time(sync.get('success'))}"
                              f"   待同步 {state['pending']} 条")
        cards = capture.get("reset_cards") or {}
        count = cards.get(RESET_COUNT)
        card_count = f"{count} 张" if count is not None else "不可用"
        expiry = cards.get(RESET_EXPIRY)
        card_status = cards.get(RESET_STATUS, "未采集")
        self.reset_count.configure(text=f"可用 {card_count}" if count is not None else card_count)
        self.reset_detail.configure(text=f"明细最近到期 {expiry}" if count and expiry != "不可用"
                                    else card_status if count != 0 else "无可用卡")
        self.quota_grid.delete(*self.quota_grid.get_children())
        for row in state["current"]:
            for name in DURATIONS.values():
                used, left = row[f"{name}已使用（%）"], row[f"{name}剩余（%）"]
                values = (row["额度池标识"], name, percent(used), percent(left),
                          row[f"{name}恢复时间"], row["运行状态"])
                self.quota_grid.insert("", "end", values=values)
        issues = [message for message in (capture.get("error"), sync.get("error")) if message]
        if not state["current"] and not issues:
            issues.append("点击「立即采集」读取当前额度")
        self.quota_detail.configure(text="；".join(issues))
        tasks = state["tasks"]
        if tasks == self.task_signature:
            return
        self.task_signature = tasks
        selected = self.task_grid.selection()
        self.task_data = {task["id"]: task for task in tasks}
        self.task_grid.delete(*self.task_grid.get_children())
        for task in tasks:
            self.task_grid.insert("", "end", iid=task["id"], values=(
                task["name"], task["type"], task["model"], task["effort"], task["entry"],
                china_time(task["started"]), "已结束" if task["ended"] else "进行中",
            ))
        if selected and selected[0] in self.task_data:
            self.task_grid.selection_set(selected[0])

    def selected_task(self):
        selected = self.task_grid.selection()
        return self.task_data.get(selected[0]) if selected else None

    def task_details(self, _event=None):
        task = self.selected_task()
        lines = []
        if task:
            first = task["before"]
            last = task["after"] or {}
            pools = set(first["pools"]) | set(last.get("pools", {}))
            lines.append(f"前读数 {china_time(first['at'])}   后读数 {china_time(last.get('at'))}")
            for pool in sorted(pools) if pools else [""]:
                fields = task_fields(task, pool)
                if pools:
                    lines.append(f"额度池 {pool}")
                for label in DURATIONS.values():
                    before = percent(fields[f"{label}任务前剩余（%）"])
                    after = percent(fields[f"{label}任务后剩余（%）"])
                    delta = fields[f"{label}观察变化（百分点）"]
                    observed = f"｜观察下降 {delta:g} 个百分点" if delta is not None else ""
                    lines.append(f"{label}剩余 {before} → {after}{observed}"
                                 f"｜{fields[f'{label}可信程度']} {fields[f'{label}说明']}")
                    lines.append(f"恢复时间 {fields[f'{label}任务前恢复时间']} → "
                                 f"{fields[f'{label}任务后恢复时间']}")
            for issue in (first["error"], last.get("error")):
                if issue:
                    lines.append(issue)
            if task["notes"]:
                lines.append("备注  " + task["notes"])
        self.task_detail.configure(state="normal")
        self.task_detail.delete("1.0", "end")
        self.task_detail.insert("1.0", "\n".join(lines))
        self.task_detail.configure(state="disabled")

    def end_selected(self):
        task = self.selected_task()
        if not task or task["ended"] is not None:
            messagebox.showinfo("结束任务", "请选择一项进行中的任务", parent=self.root)
            return
        self.task_dialog(task)

    def task_dialog(self, task=None):
        dialog = tk.Toplevel(self.root)
        dialog.title("结束任务" if task else "开始任务")
        dialog.transient(self.root)
        dialog.grab_set()
        form = ttk.Frame(dialog, padding=16)
        form.pack(fill="both", expand=True)
        if task:
            options = {"未确认": "unknown", "没有其他活动": "no", "有其他活动": "yes"}
            specs = [("任务期间其他活动", list(options), "未确认"),
                     ("任务备注", [], task["notes"])]
        else:
            specs = [("任务名称", [], ""), ("任务类型", ["解题", "错题分析", "Word 制作", "PPT 制作", "审核"], ""),
                     ("模型名称", ["Luna", "Terra", "Sol"], ""), ("思考档位", ["中", "高"], ""),
                     ("使用入口", ["ChatGPT 网页", "手机端", "Codex"], "ChatGPT 网页"),
                     ("任务备注", [], "")]
        inputs = []
        for index, (label, values, default) in enumerate(specs):
            self.field(form, index, label, default, values, inputs)

        def submit():
            values = [value.get().strip() for value in inputs]
            if not task and not all(values[:5]):
                messagebox.showinfo("开始任务", "请填写前五项任务信息", parent=dialog)
                return
            if task and values[0] not in options:
                messagebox.showinfo("结束任务", "请从列表选择其他活动状态", parent=dialog)
                return
            requested = time.time()
            dialog.destroy()

            def action():
                if task:
                    saved = self.monitor.finish(task["id"], options[values[0]], values[1], requested)
                    error = saved["after"]["error"]
                    return "任务已结束" + (f"｜后置读数失败：{error}" if error else "｜后置读数已保存")
                saved = self.monitor.start(*values, requested=requested)
                error = saved["before"]["error"]
                return "任务已开始" + (f"｜前置读数失败：{error}" if error else "｜前置读数已保存")

            self.work(action)

        ttk.Button(form, text="保存并采集", style="Primary.TButton", command=submit).grid(
            row=len(specs), column=1, sticky="e", pady=(10, 0))

    @staticmethod
    def field(form, index, label, default, choices, inputs, secret=False):
        ttk.Label(form, text=label).grid(row=index, column=0, sticky="w", padx=(0, 10), pady=3)
        value = tk.StringVar(form, value=default)
        inputs.append(value)
        if choices:
            widget = ttk.Combobox(form, values=choices, textvariable=value, width=36)
        else:
            widget = ttk.Entry(form, textvariable=value, width=38, show="*" if secret else "")
        widget.grid(row=index, column=1, pady=3, sticky="ew")
        if index == 0:
            widget.focus_set()

    def feishu_dialog(self):
        dialog = tk.Toplevel(self.root)
        dialog.title("飞书设置")
        dialog.transient(self.root)
        dialog.grab_set()
        form = ttk.Frame(dialog, padding=16)
        form.pack()
        settings = self.monitor.settings["feishu"]
        inputs = []
        self.field(form, 0, "App ID", settings["app_id"], [], inputs)
        self.field(form, 1, "多维表格链接或 Base token", settings["base"], [], inputs)
        self.field(form, 2, "App Secret", "", [], inputs, True)

        def save():
            values = [value.get().strip() for value in inputs]
            if not all(values):
                messagebox.showinfo("飞书设置", "请填写三个字段", parent=dialog)
                return
            initialize = configure_tables.get()
            dialog.destroy()

            def action():
                self.monitor.configure(*values)
                if initialize:
                    self.monitor.setup_feishu()
                    return "凭据已保存，飞书三张数据表已就绪"
                return "飞书凭据已保存"

            self.work(action)

        configure_tables = tk.BooleanVar(form, value=True)
        ttk.Checkbutton(form, text="保存后初始化三张数据表", variable=configure_tables).grid(
            row=3, column=1, sticky="w", pady=(7, 0))
        ttk.Button(form, text="保存", command=save, style="Primary.TButton").grid(
            row=4, column=1, sticky="e", pady=(10, 0))

    def interval_dialog(self):
        dialog = tk.Toplevel(self.root)
        dialog.title("采集与同步间隔")
        dialog.transient(self.root)
        dialog.grab_set()
        form = ttk.Frame(dialog, padding=16)
        form.pack()
        inputs = []
        seconds = self.monitor.settings["interval_seconds"]
        self.field(form, 0, "采集间隔（秒）", str(seconds), [], inputs)
        ttk.Label(form, text="每轮采集后自动同步飞书，保存后后台采用新间隔。").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(6, 0))

        def save():
            value = inputs[0].get().strip()
            try:
                seconds = int(value)
                if seconds < 1:
                    raise ValueError
            except ValueError:
                messagebox.showinfo("后台采集间隔", "请输入正整数秒", parent=dialog)
                return
            dialog.destroy()

            def action():
                self.monitor.set_interval(seconds)
                return f"已保存后台采集间隔：{seconds} 秒"

            self.work(action)

        ttk.Button(form, text="保存", command=save, style="Primary.TButton").grid(
            row=2, column=1, sticky="e", pady=(8, 0))


def percent(value):
    return "不可用" if value is None else f"{value:g}%"
