# -*- coding: utf-8 -*-
"""命令行入口。`python -m mqchat {hub,agent}`，打包后是同一个 exe 加子命令。"""

import argparse
import os
import sys
import time

from . import conf, msg


def hub_config_path(explicit=""):
    if explicit:
        return os.path.abspath(explicit)
    return os.path.join(conf.app_dir(), "mqchat-hub.ini")


def agent_config_path(explicit=""):
    if explicit:
        return os.path.abspath(explicit)
    return os.path.join(conf.app_dir(), "mqchat-agent.ini")


def load_hub(path, newkeys=False):
    """读控制端配置；缺 prefix/psk 就生成一份，保证第一次跑就能用。"""
    cfg = msg.load(path, msg.HUB_DEFAULTS)
    changed = False
    if not msg.psk_ok(cfg["broker"]["psk"]):
        cfg["broker"]["psk"] = conf.new_psk()
        changed = True
    if not cfg["broker"]["prefix"].strip("/"):
        cfg["broker"]["prefix"] = "mc-" + os.urandom(5).hex()
        changed = True
    if newkeys:
        cfg["broker"]["prefix"] = "mc-" + os.urandom(5).hex()
        cfg["broker"]["psk"] = conf.new_psk()
        changed = True
    if changed or not os.path.exists(path):
        msg.write_hub_ini(path, cfg)
    return cfg


# ==================== hub ====================
def cmd_hub(args):
    from .hub import Hub

    path = hub_config_path(args.config)
    cfg = load_hub(path, newkeys=args.newkeys)
    log = conf.setup_logging("mqchat_hub", cfg["log"]["level"], cfg["log"]["file"],
                             console=True)

    if args.export_agent:
        out = os.path.abspath(args.export_agent)
        if os.path.isdir(out):
            out = os.path.join(out, "mqchat-agent.ini")
        msg.write_agent_ini(out, cfg["broker"]["host"], int(cfg["broker"]["port"]),
                            cfg["broker"]["prefix"], cfg["broker"]["psk"])
        print("已导出设备端配置: %s" % out)
        print("拷到设备上，和程序放同一目录，跑：python -m mqchat agent")
        return 0

    if args.newkeys:
        print("已重新生成频道与 psk：%s" % cfg["broker"]["prefix"])
        print("旧设备需要重新导出 ini，否则签名对不上。")

    hub = Hub(cfg, log)
    hub.start()
    d = hub.describe()
    print("=" * 70)
    print("MQChat 控制端  v%s" % conf.__version__)
    print("  Broker : %s" % d["broker"])
    print("  频道   : %s" % d["prefix"])
    print("  配置   : %s" % path)
    print("=" * 70)

    if args.headless:
        deadline = time.time() + args.seconds if args.seconds else None
        try:
            while deadline is None or time.time() < deadline:
                while not hub.events.empty():
                    ev = hub.events.get_nowait()
                    if ev[0] == "log":
                        print("[log] %s" % ev[1])
                    elif ev[0] == "new":
                        print("[上线] %s" % ev[1])
                time.sleep(0.2)
        except KeyboardInterrupt:
            pass
        finally:
            hub.stop()
        return 0

    import tkinter as tk

    from .ui import HubUI
    from .sysinfo import set_dpi_aware
    try:
        set_dpi_aware()
        root = tk.Tk()
        try:
            root.tk.call("tk", "scaling", root.winfo_fpixels("1i") / 72.0)
        except Exception:                              # noqa: BLE001
            pass
        HubUI(root, hub)
        root.protocol("WM_DELETE_WINDOW", lambda: (hub.stop(), root.destroy()))
        root.mainloop()
    finally:
        hub.stop()
    return 0


# ==================== agent ====================
def cmd_agent(args):
    from .agent import Agent

    conf.guard_stdio()
    path = agent_config_path(args.config)
    cfg = msg.load(path, msg.AGENT_DEFAULTS)

    if not msg.psk_ok(cfg["broker"]["psk"]) or not cfg["broker"]["prefix"]:
        print("配置文件缺 prefix/psk: %s" % path)
        print("先在控制端跑 `python -m mqchat hub --export-agent .` 生成一份。")
        return 2

    log = conf.setup_logging("mqchat_agent", cfg["log"]["level"], cfg["log"]["file"],
                             console=True)

    if args.check:
        # 纯本地自检，不联网
        import json

        from .sysinfo import device_id, machine_info
        info = machine_info()
        print(json.dumps({
            "config": path,
            "device_id": device_id(),
            "hostname": info["hostname"],
            "user": info["user"],
            "os": "%s %s" % (info["os"], info["os_release"]),
            "ips": info["ips"],
            "admin": info["admin"],
            "broker": "%s:%s" % (cfg["broker"]["host"], cfg["broker"]["port"]),
            "prefix": cfg["broker"]["prefix"],
            "psk": "已配置",
            "heartbeat": cfg["link"]["heartbeat"],
            "paho": _paho_version(),
        }, ensure_ascii=False, indent=2))
        return 0

    agent = Agent(cfg, log)
    return agent.run()


def _paho_version():
    try:
        import paho.mqtt as p
        return getattr(p, "__version__", "?")
    except ImportError:
        return "未安装"


# ==================== main ====================
def main(argv=None):
    conf.guard_stdio()
    conf.install_excepthook("mqchat")

    parser = argparse.ArgumentParser(
        prog="mqchat",
        description="MQChat —— MQTT 设备管理与命令通道")
    parser.add_argument("--version", action="version", version=conf.__version__)
    sub = parser.add_subparsers(dest="role")

    p_hub = sub.add_parser("hub", help="控制端")
    p_hub.add_argument("--config", default="")
    p_hub.add_argument("--newkeys", action="store_true", help="重新生成频道 + psk")
    p_hub.add_argument("--export-agent", default="", metavar="路径",
                       help="导出设备端 ini")
    p_hub.add_argument("--headless", action="store_true", help="不开界面")
    p_hub.add_argument("--seconds", type=float, default=0)

    p_agent = sub.add_parser("agent", help="设备端")
    p_agent.add_argument("--config", default="")
    p_agent.add_argument("--check", action="store_true", help="本地自检后退出")

    args = parser.parse_args(argv)
    if args.role == "hub":
        return cmd_hub(args)
    if args.role == "agent":
        return cmd_agent(args)
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
