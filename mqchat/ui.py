# -*- coding: utf-8 -*-
"""控制台界面：左边设备列表，右边一个能收发命令的窗口。

列表里**没有「离线」**：心跳停了就显示「静默 42s」并变灰，
因为那台机器很可能只是断网、合盖或者被防火墙拦了一阵。
"""

import queue
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk


def _age_text(sec):
    sec = int(max(0, sec))
    if sec < 60:
        return "%ds" % sec
    if sec < 3600:
        return "%dm%02ds" % (sec // 60, sec % 60)
    return "%dh%02dm" % (sec // 3600, (sec % 3600) // 60)


class HubUI(object):
    def __init__(self, root, hub):
        self.root = root
        self.hub = hub
        self.tree = None
        self.target_box = None
        self.target_map = {}
        self.console = None
        self.entry = None
        self.history = []
        self.hist_pos = 0
        self.selected = None
        self._build()
        self.root.after(200, self._tick)
        self.root.after(500, self._refresh)

    # ==================== 界面 ====================
    def _build(self):
        self.root.title("MQChat · 设备控制台")
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        w, h = min(1280, int(sw * 0.72)), min(780, int(sh * 0.72))
        self.root.geometry("%dx%d+%d+%d" % (w, h, (sw - w) // 2, max(0, (sh - h) // 3)))
        self.root.minsize(880, 520)

        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        f = tkfont.nametofont("TkDefaultFont")
        f.configure(family="Microsoft YaHei UI", size=9)
        self.mono = tkfont.Font(family="Consolas", size=10)

        bar = ttk.Frame(self.root, padding=(8, 6))
        bar.pack(side=tk.TOP, fill=tk.X)
        ttk.Label(bar, text="MQChat", font=("Segoe UI", 12, "bold")).pack(side=tk.LEFT)
        ttk.Label(bar, text="  MQTT 设备管理与命令通道",
                  foreground="#666").pack(side=tk.LEFT)

        self.status = ttk.Label(self.root, text="", anchor=tk.W, padding=(8, 3))
        self.status.pack(side=tk.BOTTOM, fill=tk.X)

        main = ttk.Panedwindow(self.root, orient=tk.HORIZONTAL)
        main.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)

        left = ttk.Frame(main)
        main.add(left, weight=2)
        ttk.Label(left, text="设备（心跳停了只显示静默，不判离线）",
                  font=("Microsoft YaHei UI", 9, "bold")).pack(anchor=tk.W, pady=(0, 4))
        cols = ("state", "host", "user", "ip", "os", "last")
        self.tree = ttk.Treeview(left, columns=cols, show="headings")
        for c, t, wd in (("state", "状态", 70), ("host", "主机名", 150),
                         ("user", "用户", 80), ("ip", "IP", 115),
                         ("os", "系统", 90), ("last", "最后心跳", 80)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=wd, anchor=tk.W)
        self.tree.pack(fill=tk.BOTH, expand=True)
        self.tree.tag_configure("live", foreground="#166534")
        self.tree.tag_configure("silent", foreground="#8a8f98")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", lambda e: self.entry and self.entry.focus_set())

        right = ttk.Frame(main)
        main.add(right, weight=5)
        top = ttk.Frame(right)
        top.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(top, text="目标").pack(side=tk.LEFT)
        self.target_box = ttk.Combobox(top, state="readonly", width=34)
        self.target_box.pack(side=tk.LEFT, padx=6)
        ttk.Button(top, text="清屏", command=self._clear).pack(side=tk.RIGHT)
        ttk.Button(top, text="超时说明", command=self._abort).pack(side=tk.RIGHT, padx=4)

        body = ttk.Frame(right)
        body.pack(fill=tk.BOTH, expand=True)
        self.console = tk.Text(body, wrap=tk.NONE, font=self.mono, bg="#111418",
                               fg="#d6d6d6", insertbackground="#d6d6d6",
                               relief=tk.FLAT, padx=8, pady=6, state=tk.DISABLED)
        ys = ttk.Scrollbar(body, orient=tk.VERTICAL, command=self.console.yview)
        xs = ttk.Scrollbar(body, orient=tk.HORIZONTAL, command=self.console.xview)
        self.console.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.console.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)
        self.console.tag_configure("cmd", foreground="#7dd3fc")
        self.console.tag_configure("err", foreground="#f87171")
        self.console.tag_configure("ok", foreground="#86efac")
        self.console.tag_configure("dim", foreground="#a3a3a3")

        bottom = ttk.Frame(right)
        bottom.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(bottom, text=">").pack(side=tk.LEFT)
        self.entry = ttk.Entry(bottom, font=self.mono)
        self.entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4)
        self.entry.bind("<Return>", lambda e: self._send())
        self.entry.bind("<Up>", lambda e: self._hist(-1))
        self.entry.bind("<Down>", lambda e: self._hist(1))
        ttk.Button(bottom, text="发送", command=self._send).pack(side=tk.LEFT)
        self.entry.focus_set()

    # ==================== 设备 ====================
    def _refresh(self):
        seen = set()
        devs = self.hub.device_list()
        for d in devs:
            seen.add(d["id"])
            state = "在线" if not d["stale"] else "静默"
            vals = (state, d["hostname"], d["user"], d["ip"], d["os"],
                    _age_text(d["age"]))
            tags = ("silent",) if d["stale"] else ("live",)
            if self.tree.exists(d["id"]):
                self.tree.item(d["id"], values=vals, tags=tags)
            else:
                self.tree.insert("", tk.END, iid=d["id"], values=vals, tags=tags)
        for iid in self.tree.get_children():
            if iid not in seen:
                self.tree.delete(iid)

        prev = self.target_box.get()
        vals = ["所有设备"]
        self.target_map = {"所有设备": None}
        for d in devs:
            label = "%s (%s)" % (d["hostname"], d["ip"] or d["id"][-6:])
            vals.append(label)
            self.target_map[label] = d["id"]
        self.target_box.configure(values=vals)
        self.target_box.set(prev if prev in vals else vals[0])

        info = self.hub.describe()
        live = sum(1 for d in devs if not d["stale"])
        self.status.configure(
            text="%s  %s   ·   频道 %s   ·   设备 %d（在线 %d，其余静默但可能仍开机）"
                 % (info["broker"], "已连接" if info["connected"] else "重连中…",
                    info["prefix"], len(seen), live))
        self.root.after(2000, self._refresh)

    def _on_select(self, _ev=None):
        sel = self.tree.selection()
        self.selected = sel[0] if sel else None
        if self.selected:
            for label, did in self.target_map.items():
                if did == self.selected:
                    self.target_box.set(label)
                    break

    def _target_id(self):
        label = self.target_box.get()
        if label == "所有设备":
            return None
        return self.target_map.get(label)

    # ==================== 命令 ====================
    def _send(self):
        cmd = self.entry.get().strip()
        if not cmd:
            return
        self.entry.delete(0, tk.END)
        self.history.append(cmd)
        self.hist_pos = len(self.history)
        if cmd.lower() in ("cls", "clear"):
            self._clear()
            return
        did = self._target_id()
        if did is None:
            job = self.hub.broadcast(cmd)
            who = "所有设备"
        else:
            job = self.hub.send(did, cmd)
            dev = self.hub.get(did) or {}
            who = (dev.get("info") or {}).get("hostname", did)
        if not job:
            self._append("[%s] 发送失败（broker 未连接？）\n" % who, "err")
            return
        self._append("[%s] $ %s   (%s)\n" % (who, cmd, job), "cmd")

    def _abort(self):
        self._append("[说明] 远端命令到点会自己结束（默认 300 秒），"
                     "本地无法跨网中断正在跑的进程。\n", "dim")

    def _hist(self, delta):
        if not self.history:
            return
        self.hist_pos = max(0, min(len(self.history), self.hist_pos + delta))
        self.entry.delete(0, tk.END)
        if self.hist_pos < len(self.history):
            self.entry.insert(0, self.history[self.hist_pos])

    def _clear(self):
        self.console.configure(state=tk.NORMAL)
        self.console.delete("1.0", tk.END)
        self.console.configure(state=tk.DISABLED)

    def _append(self, text, tag=None):
        self.console.configure(state=tk.NORMAL)
        try:
            if float(self.console.index("end-1c").split(".")[0]) > 4000:
                self.console.delete("1.0", "1000.0")
        except (ValueError, tk.TclError):
            pass
        self.console.insert(tk.END, text, tag or ())
        self.console.see(tk.END)
        self.console.configure(state=tk.DISABLED)

    # ==================== 事件 ====================
    def _tick(self):
        for _ in range(200):
            try:
                ev = self.hub.events.get_nowait()
            except queue.Empty:
                break
            kind = ev[0]
            if kind == "res":
                self._on_res(ev[1], ev[2])
            elif kind == "log":
                self._append("[%s] %s\n" % (time.strftime("%H:%M:%S"), ev[1]), "dim")
            elif kind == "new":
                dev = self.hub.get(ev[1]) or {}
                info = dev.get("info") or {}
                self._append("[上线] %s  %s\n"
                             % (info.get("hostname", ev[1]),
                                (info.get("ips") or [""])[0]), "ok")
        self.root.after(120, self._tick)

    def _on_res(self, job, obj):
        data = obj.get("data") or ""
        if data:
            self._append(data)
        if obj.get("eof"):
            code = obj.get("code", 0)
            dev = obj.get("dev") or ""
            self._append("[结束 %s%s] 退出码 %s\n"
                         % (job, (" @" + dev) if dev else "", code),
                         "ok" if code in (0, None) else "err")
