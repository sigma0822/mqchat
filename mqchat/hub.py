# -*- coding: utf-8 -*-
"""控制端：连 broker、维护设备表、下发命令、收结果。

一个刻意的设计：**没有「离线」这个状态**。
只记录最后心跳时间。心跳停了只代表「最近没消息」，不代表机器关了 ——
笔记本合盖、换 WiFi、排查网络都会静默几分钟。误判离线会让人反复去现场看机器。
"""

import json
import queue
import threading
import time
import uuid

from . import msg

try:
    import paho.mqtt.client as mqtt
    from paho.mqtt.enums import CallbackAPIVersion
except ImportError:                                    # pragma: no cover
    mqtt = None

STALE_AFTER = 30          # 只看「多久没心跳」，不据此判死


class Hub(object):
    def __init__(self, cfg, log):
        self.cfg = cfg
        self.log = log
        self.prefix = cfg["broker"]["prefix"].strip("/")
        self.psk = cfg["broker"]["psk"].strip()
        self.devices = {}
        self.jobs = {}
        self.events = queue.Queue()
        self.lock = threading.RLock()
        self.client = None
        self._stop = threading.Event()
        self.connected = False

    # ==================== 生命周期 ====================
    def start(self):
        if mqtt is None:
            raise RuntimeError("缺少 paho-mqtt：pip install paho-mqtt")
        cid = "%s-hub-%04x" % (self.prefix or "mc", int(time.time()) & 0xFFFF)
        c = mqtt.Client(CallbackAPIVersion.VERSION2, client_id=cid,
                        clean_session=True)
        c.on_connect = self._on_connect
        c.on_disconnect = self._on_disconnect
        c.on_message = self._on_message
        c.reconnect_delay_set(1, 30)
        try:
            c.max_queued_messages_set(500)
        except AttributeError:
            pass
        self.client = c
        c.connect_async(self.cfg["broker"]["host"], int(self.cfg["broker"]["port"]),
                        keepalive=30)
        c.loop_start()
        self.log.info("hub 连接 %s:%s prefix=%s", self.cfg["broker"]["host"],
                      self.cfg["broker"]["port"], self.prefix)

    def stop(self):
        self._stop.set()
        try:
            if self.client:
                self.client.disconnect()
                self.client.loop_stop()
        except Exception:                              # noqa: BLE001
            pass

    def _on_connect(self, client, userdata, flags, rc, properties=None):
        self.connected = getattr(rc, "value", rc) == 0
        if not self.connected:
            self.emit(("log", "broker 拒绝连接: %s" % rc))
            return
        client.subscribe(msg.topic(self.prefix, msg.HB), qos=0)
        client.subscribe(msg.topic(self.prefix, msg.RES_PREFIX + "+"), qos=1)
        self.emit(("log", "已连接 broker %s:%s，频道 %s" % (
            self.cfg["broker"]["host"], self.cfg["broker"]["port"], self.prefix)))
        self.log.info("hub connected")

    def _on_disconnect(self, client, userdata, *args):
        self.connected = False
        self.emit(("log", "与 broker 断开，自动重连…"))
        self.log.warning("hub disconnected")

    # ==================== 收消息 ====================
    def _on_message(self, client, userdata, m):
        try:
            obj = json.loads(m.payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return
        if m.topic == msg.topic(self.prefix, msg.HB):
            self._on_hb(obj)
        elif m.topic.startswith(msg.topic(self.prefix, msg.RES_PREFIX)):
            self._on_res(obj)

    def _on_hb(self, obj):
        did = str(obj.get("id") or "")
        if not did:
            return
        now = time.time()
        with self.lock:
            dev = self.devices.get(did)
            if dev is None:
                dev = {"id": did, "info": {}, "first_seen": now}
                self.devices[did] = dev
                self.emit(("new", did))
            dev["info"] = obj
            dev["last_seen"] = now
        self.emit(("hb", did))

    def _on_res(self, obj):
        job = str(obj.get("job") or "")
        with self.lock:
            rec = self.jobs.get(job)
            if rec is None:
                rec = {"job": job, "dev": str(obj.get("dev") or ""),
                       "buf": "", "t0": time.time(), "done": False}
                self.jobs[job] = rec
            rec["buf"] = (rec["buf"] + str(obj.get("data") or ""))[-8000:]
            if obj.get("eof"):
                rec["done"] = True
        self.emit(("res", job, obj))

    def emit(self, ev):
        try:
            self.events.put_nowait(ev)
        except queue.Full:
            pass

    # ==================== 设备 ====================
    def device_list(self):
        now = time.time()
        with self.lock:
            out = []
            for d in self.devices.values():
                info = d.get("info") or {}
                age = now - d.get("last_seen", 0)
                out.append({
                    "id": d["id"],
                    "hostname": info.get("hostname", "?"),
                    "user": info.get("user", ""),
                    "os": ("%s %s" % (info.get("os", ""),
                                      info.get("os_release", ""))).strip(),
                    "ip": (info.get("ips") or [""])[0],
                    "age": age,
                    "stale": age > STALE_AFTER,
                    "admin": info.get("admin", False),
                    "ver": info.get("ver", ""),
                })
        out.sort(key=lambda x: (x["stale"], x["hostname"].lower()))
        return out

    def get(self, did):
        with self.lock:
            return self.devices.get(did)

    # ==================== 下发 ====================
    def send(self, did, cmd, timeout=0):
        if not did or not cmd.strip():
            return None
        job = uuid.uuid4().hex[:10]
        obj = msg.make_cmd(self.psk, job, cmd, timeout)
        return job if self._publish("cmd/%s" % did, obj, 1) else None

    def broadcast(self, cmd, timeout=0):
        """发给所有设备。所有设备收同一个 job id，结果按设备分开回。"""
        job = uuid.uuid4().hex[:10]
        obj = msg.make_cmd(self.psk, job, cmd, timeout)
        return job if self._publish(msg.CMD_ALL, obj, 1) else None

    def _publish(self, name, obj, qos):
        c = self.client
        if not c or not c.is_connected():
            self.emit(("log", "还没连上 broker，命令没发出去"))
            return False
        try:
            info = c.publish(msg.topic(self.prefix, name),
                             json.dumps(obj, ensure_ascii=False), qos=qos)
            return info.rc == 0
        except Exception as e:                         # noqa: BLE001
            self.log.warning("publish 异常: %s", e)
            return False

    def describe(self):
        return {
            "prefix": self.prefix,
            "broker": "%s:%s" % (self.cfg["broker"]["host"],
                                 self.cfg["broker"]["port"]),
            "connected": self.connected,
        }
