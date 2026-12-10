# -*- coding: utf-8 -*-
"""端到端自测：同一个 broker 上起一个 hub + 一个 agent，验证整条链路。

前置：
    python -m mqchat hub --export-agent .
    python tests/e2e.py

它会真的连上 mqchat-hub.ini 里配的 broker（默认公共 broker），
然后依次验证：心跳 → 单播 → 广播 → 伪造命令被拒 → 过期命令被拒。
不参与打包。
"""

import json
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mqchat import conf, msg                      # noqa: E402
from mqchat.agent import Agent                    # noqa: E402
from mqchat.hub import Hub                        # noqa: E402

HUB_INI = os.path.join(ROOT, "mqchat-hub.ini")
AGENT_INI = os.path.join(ROOT, "mqchat-agent.ini")

FAILED = []


def check(name, ok, detail=""):
    print("%s %s%s" % ("OK  " if ok else "FAIL", name, ("  " + detail) if detail else ""))
    if not ok:
        FAILED.append(name)


def wait_res(hub, job, timeout=20):
    """收某个 job 的输出，直到 eof。返回 (文本, 退出码)。"""
    got = []
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            ev = hub.events.get(timeout=0.5)
        except Exception:                          # noqa: BLE001
            continue
        if ev[0] == "res" and ev[1] == job:
            if ev[2].get("data"):
                got.append(ev[2]["data"])
            if ev[2].get("eof"):
                return "".join(got), ev[2].get("code")
    return "".join(got), None


def main():
    if not (os.path.exists(HUB_INI) and os.path.exists(AGENT_INI)):
        print("先跑: python -m mqchat hub --export-agent .")
        return 2

    hub_cfg = msg.load(HUB_INI, msg.HUB_DEFAULTS)
    ag_cfg = msg.load(AGENT_INI, msg.AGENT_DEFAULTS)
    ag_cfg["link"]["heartbeat"] = 2                # 测试不用等 10 秒
    log = conf.setup_logging("e2e", "warning", None, console=False)

    hub = Hub(hub_cfg, log)
    agent = Agent(ag_cfg, log)
    hub.start()
    threading.Thread(target=agent.run, name="agent", daemon=True).start()

    did = agent.device_id
    print("device_id = %s" % did)

    deadline = time.time() + 25
    while time.time() < deadline and not hub.get(did):
        time.sleep(0.2)
    check("心跳到达", bool(hub.get(did)))

    if not hub.get(did):
        hub.stop()
        agent.stop()
        return 1

    # 单播
    job = hub.send(did, "!ping")
    out, code = wait_res(hub, job)
    check("单播 !ping", "pong" in out and code == 0, repr(out.strip()))

    # 广播
    job = hub.broadcast("!ping")
    out, code = wait_res(hub, job)
    check("广播 !ping", "pong" in out and code == 0)

    # shell 执行 + 流式输出
    job = hub.send(did, "echo mqchat-e2e")
    out, code = wait_res(hub, job)
    check("shell echo", "mqchat-e2e" in out and code == 0, repr(out.strip()))

    # 内建命令表
    job = hub.send(did, "!help")
    out, code = wait_res(hub, job)
    check("!help", "!ping" in out and code == 0)

    # 伪造命令：psk 不对，签名应被拒，设备不该回任何东西
    bad = msg.make_cmd("00" * 32, "forged-job", "!ping")
    import paho.mqtt.client as mqtt
    from paho.mqtt.enums import CallbackAPIVersion
    forger = mqtt.Client(CallbackAPIVersion.VERSION2, client_id="forger-%04x"
                         % (int(time.time()) & 0xFFFF))
    forger.connect(hub_cfg["broker"]["host"], int(hub_cfg["broker"]["port"]), 30)
    forger.loop_start()
    time.sleep(0.5)
    forger.publish(msg.topic(hub_cfg["broker"]["prefix"], "cmd/%s" % did),
                   json.dumps(bad), qos=1)
    out, code = wait_res(hub, "forged-job", timeout=5)
    check("伪造命令被拒", not out)
    forger.loop_stop()
    forger.disconnect()

    # 过期命令
    old = msg.make_cmd(hub_cfg["broker"]["psk"], "old-job", "!ping")
    old["ts"] = int(time.time()) - 4000
    ok, why = msg.verify_cmd(hub_cfg["broker"]["psk"], old)
    check("过期命令被拒", not ok, why)

    hub.stop()
    agent.stop()

    print()
    if FAILED:
        print("失败: %s" % ", ".join(FAILED))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
