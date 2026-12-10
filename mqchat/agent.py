# -*- coding: utf-8 -*-
"""设备端：连 broker、收命令、跑命令、把输出流式回传。

「不卡」的三条规则（和 shell.py 里那三条是一回事）：
  1. on_message 里绝不做耗时的事，只验签 + 派发；
  2. 命令交给 Shell，每条命令自己一个线程；
  3. 心跳是独立线程，发不出去只记日志，绝不因此退出或阻塞。

这里没有任何持久化动作：不写注册表、不加开机自启、不复制自己到别处。
要常驻请用系统自带的任务计划（见 README），让操作系统负责，而不是让程序自己搞。
"""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import msg, sysinfo
from .shell import Shell

try:
    import paho.mqtt.client as mqtt
    from paho.mqtt.enums import CallbackAPIVersion
except ImportError:                                    # pragma: no cover
    mqtt = None

CHUNK = 16 * 1024


class Agent(object):
    def __init__(self, cfg, log):
        self.cfg = cfg
        self.log = log
        self.prefix = cfg["broker"]["prefix"].strip("/")
        self.psk = cfg["broker"]["psk"].strip()
        self.device_id = sysinfo.device_id()
        self.info = sysinfo.machine_info()
        self.info["ver"] = 1
        self.info["role"] = "agent"
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="builtin")
        self.shell = Shell(
            on_output=self._on_shell_out,
            timeout=int(cfg["shell"]["timeout"]),
            max_output_kb=int(cfg["shell"]["max_output_kb"]),
            force_utf8=True, log=log)
        self.client = None
        self._stop = threading.Event()
        self._job_seq = {}
        self._lock = threading.Lock()

    # ==================== 连接 ====================
    def _make_client(self):
        cid = "%s-%s-%04x" % (self.prefix or "mc", self.device_id,
                              int(time.time() * 1000) & 0xFFFF)
        c = mqtt.Client(CallbackAPIVersion.VERSION2, client_id=cid,
                        clean_session=True)
        c.on_connect = self._on_connect
        c.on_disconnect = self._on_disconnect
        c.on_message = self._on_message
        c.reconnect_delay_set(min_delay=int(self.cfg["link"]["reconnect_min"]),
                              max_delay=int(self.cfg["link"]["reconnect_max"]))
        try:
            c.max_queued_messages_set(200)
        except AttributeError:
            pass
        return c

    def run(self):
        if mqtt is None:
            self.log.error("缺少 paho-mqtt：pip install paho-mqtt")
            return 1
        self.client = self._make_client()
        host = self.cfg["broker"]["host"]
        port = int(self.cfg["broker"]["port"])
        self.log.info("agent start id=%s broker=%s:%s prefix=%s",
                      self.device_id, host, port, self.prefix)
        try:
            self.client.connect_async(host, port,
                                      keepalive=int(self.cfg["broker"]["keepalive"]))
        except Exception as e:                         # noqa: BLE001
            self.log.error("connect_async 失败: %s", e)
        self.client.loop_start()
        threading.Thread(target=self._hb_loop, name="hb", daemon=True).start()
        try:
            while not self._stop.is_set():
                self._stop.wait(1.0)
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()
        return 0

    def stop(self):
        self._stop.set()
        try:
            if self.client:
                self.client.disconnect()
                self.client.loop_stop()
        except Exception:                              # noqa: BLE001
            pass

    # ==================== 回调 ====================
    def _on_connect(self, client, userdata, flags, rc, properties=None):
        if getattr(rc, "value", rc) != 0:
            self.log.warning("broker 拒绝连接: %s", rc)
            return
        for t in (msg.topic(self.prefix, "cmd/%s" % self.device_id),
                  msg.topic(self.prefix, msg.CMD_ALL)):
            client.subscribe(t, qos=1)
        self.log.info("已连上 broker，订阅 %s/cmd/%s", self.prefix, self.device_id)
        self._hb()

    def _on_disconnect(self, client, userdata, *args):
        # 只记一笔；paho 自己会重连。绝不在这里停心跳线程。
        self.log.warning("与 broker 断开，等待自动重连")

    def _on_message(self, client, userdata, m):
        try:
            obj = json.loads(m.payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return
        ok, why = msg.verify_cmd(self.psk, obj)
        if not ok:
            # 公共 broker 上会有人乱发东西，这是常态，不用紧张
            self.log.warning("拒绝一条命令: %s", why)
            return
        job = str(obj["id"])
        cmd = str(obj["cmd"])
        timeout = int(obj.get("timeout") or 0)
        self.log.info("命令 %s: %s", job, cmd[:120])
        if cmd.startswith("!"):
            self.pool.submit(self._builtin, job, cmd)
        else:
            self.shell.run(job, cmd, timeout)

    # ==================== 心跳 ====================
    def _hb(self):
        info = dict(self.info)
        info["id"] = self.device_id
        info["ts"] = time.time()
        self._pub(msg.HB, info, qos=0)

    def _hb_loop(self):
        interval = max(3, int(self.cfg["link"]["heartbeat"]))
        while not self._stop.is_set():
            self._hb()
            self._stop.wait(interval)

    # ==================== 发送 ====================
    def _pub(self, name, obj, qos=1):
        c = self.client
        if not c:
            return False
        try:
            if not c.is_connected():
                return False
            info = c.publish(msg.topic(self.prefix, name),
                             json.dumps(obj, ensure_ascii=False), qos=qos)
            if info.rc != 0:
                self.log.warning("publish 失败 rc=%s topic=%s", info.rc, name)
                return False
            return True
        except Exception as e:                         # noqa: BLE001
            self.log.warning("publish 异常: %s", e)
            return False

    def _emit(self, job, text, eof=False, code=0):
        if not text and not eof:
            return
        with self._lock:
            seq = self._job_seq.get(job, 0)
            self._job_seq[job] = seq + 1
        self._pub(msg.RES_PREFIX + self.device_id, {
            "job": job, "dev": self.device_id, "seq": seq,
            "data": text, "eof": bool(eof), "code": int(code),
            "ts": time.time(),
        })
        if eof:
            with self._lock:
                self._job_seq.pop(job, None)

    def _on_shell_out(self, job_id, text, eof, code):
        for i in range(0, len(text), CHUNK):
            self._emit(job_id, text[i:i + CHUNK])
        if eof:
            self._emit(job_id, "", True, code)

    # ==================== 内建命令 ====================
    def _builtin(self, job, raw):
        try:
            head = raw.partition(" ")[0].lower()
            if head == "!ping":
                self._emit(job, "pong %s" % time.strftime("%Y-%m-%d %H:%M:%S"), True, 0)
            elif head == "!info":
                self._emit(job, json.dumps(self.info, ensure_ascii=False, indent=2),
                           True, 0)
            elif head == "!help":
                self._emit(job, "内建命令：\n"
                                "  !ping   回 pong（测链路）\n"
                                "  !info   回本机信息（JSON）\n"
                                "  !help   这张表\n"
                                "其它输入都当 shell 命令执行。", True, 0)
            else:
                self._emit(job, "未知内建命令: %s（试试 !help）" % head, True, 1)
        except Exception as e:                         # noqa: BLE001
            self.log.exception("内建命令失败")
            self._emit(job, "执行失败: %s" % e, True, -1)
