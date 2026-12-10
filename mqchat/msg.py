# -*- coding: utf-8 -*-
"""Topic 规则、命令签名、默认配置。

    {prefix}/hb              所有 agent 的心跳（JSON）
    {prefix}/cmd/{id}        单播命令
    {prefix}/cmd/all         广播命令
    {prefix}/res/{id}        执行结果（分片流式回传）

`prefix` 由控制端随机生成、写进 ini，代码里不写死。公共 broker 上不知道
prefix 就连你的频道都找不到。

但真正拦住别人下发命令的是签名：没有 psk 算不出 sig。
通道隐藏只是少挨扫，别把它当鉴权。
"""

import hashlib
import hmac
import time

from . import conf

HB = "hb"
CMD_ALL = "cmd/all"
RES_PREFIX = "res/"


def topic(prefix, name):
    """拼出带频道的完整 topic。name 传 "res/PC-xxxx" 这种带斜杠的也照拼。"""
    prefix = (prefix or "").strip("/")
    return "%s/%s" % (prefix, name) if prefix else name


def sign(psk, cid, ts, cmd):
    """对 (任务ID, 时间戳, 命令) 做 HMAC-SHA256，取前 32 个 hex 字符。

    把任务 ID 也签进去：同一条命令换个 job 号重发，签名就对不上，
    控制端也就没法把 A 命令的结果错配给 B 命令。
    把时间戳签进去：超过时间窗的旧命令直接丢（见 verify_cmd），防重放。
    """
    key = bytes.fromhex((psk or "").strip())
    msg = ("%s|%d|%s" % (cid, int(ts), cmd)).encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()[:32]


def make_cmd(psk, cid, cmd, timeout=0):
    ts = int(time.time())
    return {
        "id": cid,
        "ts": ts,
        "cmd": cmd,
        "timeout": int(timeout or 0),
        "sig": sign(psk, cid, ts, cmd),
    }


def verify_cmd(psk, obj, window=600):
    """返回 (ok, 原因)。时间窗防重放，签名防伪造。"""
    try:
        cid = str(obj["id"])
        ts = int(obj["ts"])
        cmd = str(obj["cmd"])
        sig = str(obj["sig"])
    except (KeyError, TypeError, ValueError):
        return False, "格式不对"
    if abs(time.time() - ts) > window:
        return False, "时间戳过期（两端时钟对不上？）"
    if not hmac.compare_digest(sign(psk, cid, ts, cmd), sig):
        return False, "签名不匹配"
    return True, ""


def psk_ok(psk):
    """psk 必须是 64 位 hex（32 字节），否则 sign() 会直接抛异常。"""
    psk = (psk or "").strip()
    if len(psk) != 64:
        return False
    try:
        bytes.fromhex(psk)
    except ValueError:
        return False
    return True


# ==================== 默认配置 ====================
AGENT_DEFAULTS = {
    "broker": {
        "host": "broker.emqx.io",
        "port": 1883,
        "prefix": "",
        "psk": "",
        "keepalive": 30,
    },
    "link": {
        "heartbeat": 10,
        "reconnect_min": 1,
        "reconnect_max": 30,
    },
    "shell": {
        "timeout": 300,
        "max_output_kb": 4096,
    },
    "log": {
        "level": "warning",
        "file": "",
    },
}

HUB_DEFAULTS = {
    "broker": {
        "host": "broker.emqx.io",
        "port": 1883,
        "prefix": "",
        "psk": "",
    },
    "log": {
        "level": "info",
        "file": "",
    },
}


def load(path, defaults):
    return conf.load_ini(path, defaults)


def write_agent_ini(path, broker, port, prefix, psk, heartbeat=10):
    """生成 agent 端 ini。控制端 `hub --export-agent` 用的就是它。"""
    values = {
        "broker": {"host": broker, "port": port, "prefix": prefix, "psk": psk},
        "link": {"heartbeat": heartbeat},
    }
    conf.save_ini(path, AGENT_DEFAULTS, values, header=(
        "MQChat 设备端配置。\n"
        "prefix + psk 是配对凭据：泄露等于谁都能往这台机器发命令。\n"
        "host 填 broker 地址；公共 broker 只适合测试，正式用建议自建。"
    ))


def write_hub_ini(path, values):
    """生成控制端 ini。prefix/psk 必须和设备端一致。"""
    conf.save_ini(path, HUB_DEFAULTS, values, header=(
        "MQChat 控制端配置。prefix/psk 必须和设备端一致。"
    ))
