# -*- coding: utf-8 -*-
"""命令执行。

三条硬规则，都是踩过坑换来的：

  * 每条命令一个线程，绝不占用 MQTT 回调线程 —— 否则命令还没跑完，
    心跳就发不出去，控制端以为设备掉线了；
  * 输出边跑边回传，不是等命令结束才一次性回；
  * 超时杀整棵进程树，不只是父进程。
"""

import os
import subprocess
import threading
import time

from .sysinfo import CREATE_NO_WINDOW

DEFAULT_MAX_OUTPUT = 2 * 1024 * 1024


def _decode_line(raw):
    """cmd 的输出编码看代码页：优先 utf-8，退回 gbk。"""
    for enc in ("utf-8", "gbk", "mbcs"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


class Shell(object):
    """一次会话一个实例；cwd 跟着 cd 走。"""

    def __init__(self, on_output, cwd=None, timeout=300, max_output_kb=2048,
                 force_utf8=True, log=None):
        """
        on_output(job_id, text, eof, code)
            text: 本次新增的输出
            eof : 是否结束
            code: 退出码（EOF 时有效；超时为 -1）
        """
        self.on_output = on_output
        self.cwd = os.path.abspath(cwd or os.environ.get("USERPROFILE") or os.getcwd())
        self.timeout = int(timeout)
        self.max_output = max(64 * 1024, int(max_output_kb) * 1024)
        self.force_utf8 = bool(force_utf8)
        self.log = log
        self._lock = threading.Lock()
        self._jobs = {}

    # ---------- 对外 ----------
    def run(self, job_id, command, timeout=0):
        command = (command or "").strip()
        if not command:
            return
        if self._handle_special(job_id, command):
            return
        t = threading.Thread(target=self._exec, args=(job_id, command, int(timeout or 0)),
                             name="cmd-%s" % job_id, daemon=True)
        with self._lock:
            self._jobs[job_id] = {"thread": t, "proc": None}
        t.start()

    def get_cwd(self):
        with self._lock:
            return self.cwd

    # ---------- cd / 盘符：cmd 内建，得自己处理 ----------
    def _handle_special(self, job_id, command):
        low = command.lower()
        if low in ("cd", "cd.", "pwd"):
            self.on_output(job_id, self.cwd, True, 0)
            return True
        if (low.startswith("cd ") or low.startswith("cd\\") or low.startswith("cd/")
                or low.startswith("cd/d ")):
            raw = command[2:].strip()
            if raw.lower().startswith("/d "):
                raw = raw[3:].strip()
            raw = raw.strip('"')
            if not raw:
                self.on_output(job_id, self.cwd, True, 0)
                return True
            target = raw if os.path.isabs(raw) else os.path.join(self.cwd, raw)
            target = os.path.normpath(target)
            if os.path.isdir(target):
                with self._lock:
                    self.cwd = target
                self.on_output(job_id, "当前目录已切换到: %s" % target, True, 0)
            else:
                self.on_output(job_id, "切换目录失败: 路径不存在 %s" % target, True, 1)
            return True
        # 只敲一个盘符：D:
        if len(command) == 2 and command[1] == ":" and command[0].isalpha():
            drive = command.upper() + "\\"
            if os.path.isdir(drive):
                with self._lock:
                    self.cwd = drive
                self.on_output(job_id, "当前目录已切换到: %s" % drive, True, 0)
            else:
                self.on_output(job_id, "切换盘符失败: %s 不存在" % drive, True, 1)
            return True
        return False

    # ---------- 真正执行 ----------
    def _exec(self, job_id, command, timeout=0):
        limit = int(timeout) if timeout and timeout > 0 else self.timeout
        with self._lock:
            cwd = self.cwd
        # chcp 65001 让 cmd 按 utf-8 输出，中文不再是乱码
        inner = ("chcp 65001>nul & " + command) if self.force_utf8 else command
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW

        try:
            proc = subprocess.Popen(
                inner,
                shell=True,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                startupinfo=si,
                creationflags=CREATE_NO_WINDOW,
                env=self._env(),
            )
        except Exception as e:                         # noqa: BLE001
            self.on_output(job_id, "启动失败: %s" % e, True, -1)
            with self._lock:
                self._jobs.pop(job_id, None)
            return

        with self._lock:
            self._jobs[job_id] = {"thread": threading.current_thread(), "proc": proc}

        stop_read = threading.Event()
        state = {"sent": 0, "truncated": False}
        reader = threading.Thread(target=self._read_loop,
                                  args=(job_id, proc, stop_read, state),
                                  name="out-%s" % job_id, daemon=True)
        reader.start()

        deadline = time.monotonic() + limit if limit > 0 else None
        killed = False
        code = 0
        while True:
            rc = proc.poll()
            if rc is not None:
                code = rc
                break
            if deadline and time.monotonic() > deadline:
                self._kill_tree(proc.pid)
                killed = True
                code = -1
                break
            time.sleep(0.05)

        # 给读线程一点时间把剩余输出读干净；子进程还占着管道就强行收工
        reader.join(0.6)
        if reader.is_alive():
            stop_read.set()
            try:
                if proc.stdout:
                    os.close(proc.stdout.fileno())
            except OSError:
                pass
            reader.join(0.5)

        try:
            if proc.stdout:
                proc.stdout.close()
        except OSError:
            pass

        tail = ""
        if killed:
            tail = "\n[已中止] 超过 %d 秒，已结束整棵进程树" % limit
        elif state["truncated"]:
            tail = "\n[输出已截断：超过 %d KB]" % (self.max_output // 1024)
        self.on_output(job_id, tail, True, code)

        with self._lock:
            self._jobs.pop(job_id, None)
        if not os.path.isdir(self.cwd):
            self.cwd = os.path.expanduser("~")

    def _read_loop(self, job_id, proc, stop_read, state):
        fd = proc.stdout.fileno() if proc.stdout else None
        if fd is None:
            return
        buf = b""
        while not stop_read.is_set():
            try:
                chunk = os.read(fd, 65536)
            except (OSError, ValueError):
                break
            if not chunk:
                break
            if state["sent"] >= self.max_output:
                state["truncated"] = True
                continue
            room = self.max_output - state["sent"]
            if len(chunk) > room:
                chunk = chunk[:room]
                state["truncated"] = True
            state["sent"] += len(chunk)
            buf += chunk
            *lines, buf = buf.split(b"\n")
            if lines:
                text = "\n".join(_decode_line(x.rstrip(b"\r")) for x in lines) + "\n"
                self.on_output(job_id, text, False, 0)
        if buf and not stop_read.is_set():
            self.on_output(job_id, _decode_line(buf) + "\n", False, 0)

    @staticmethod
    def _env():
        env = dict(os.environ)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env["TERM"] = "dumb"
        return env

    @staticmethod
    def _kill_tree(pid):
        """杀掉整棵进程树。

        优先 psutil：它逐个子进程 TerminateProcess，毫秒级。
        没有 psutil 就退回 Win32 TerminateProcess（只杀父进程）。
        """
        try:
            import psutil
            p = psutil.Process(pid)
            procs = p.children(recursive=True)
            procs.append(p)
            for c in procs:
                try:
                    c.kill()
                except psutil.Error:
                    pass
            psutil.wait_procs(procs, timeout=2)
            return
        except Exception:                              # noqa: BLE001
            pass
        try:
            import ctypes
            PROCESS_TERMINATE = 0x0001
            h = ctypes.windll.kernel32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
            if h:
                ctypes.windll.kernel32.TerminateProcess(h, 1)
                ctypes.windll.kernel32.CloseHandle(h)
        except Exception:                              # noqa: BLE001
            pass
