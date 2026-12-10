# -*- coding: utf-8 -*-
"""Windows 上的一点系统信息：设备 ID、主机/用户、本机 IP。

只保留「告诉控制端我是谁」所需的最小集合：
不写注册表、不加开机自启、不碰屏幕和输入。
"""

import ctypes
import os
import platform
import socket
import uuid

from . import conf

IS_WIN = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0


def set_dpi_aware():
    """让 Tk 界面在高分屏上不糊。"""
    if not IS_WIN:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:                                  # noqa: BLE001
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:                              # noqa: BLE001
            pass


def is_admin():
    if not IS_WIN:
        return os.geteuid() == 0 if hasattr(os, "geteuid") else False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:                                  # noqa: BLE001
        return False


# ==================== 设备 ID ====================
def _physical_mac():
    """取第一块物理网卡的 MAC；psutil 不在就用 uuid.getnode()。

    跳过虚拟/隧道网卡，否则换一次 VPN 设备就换一个 ID。
    """
    try:
        import psutil
        for name, addrs in psutil.net_if_addrs().items():
            low = name.lower()
            if any(k in low for k in ("loopback", "virtual", "vmware", "vmnet",
                                      "vbox", "hyper-v", "tap", "tun", "vpn",
                                      "docker", "bluetooth")):
                continue
            for a in addrs:
                if getattr(a, "family", None) == psutil.AF_LINK:
                    mac = (a.address or "").replace("-", ":").lower()
                    if mac and not mac.startswith("00:00:00"):
                        return mac
    except Exception:                                  # noqa: BLE001
        pass
    try:
        node = uuid.getnode()
        if (node >> 40) & 1:            # 组播位=1 说明是随机生成的，不可靠
            return ""
        return ":".join("%02x" % ((node >> s) & 0xFF) for s in range(40, -1, -8))
    except Exception:                                  # noqa: BLE001
        return ""


def device_id(cfg_id=""):
    """稳定设备 ID：显式配置 → 本机 ID 文件 → 物理网卡 → 随机。

    取到之后落盘，以后就固定了：重装、换 IP、换网段都不变。
    """
    if cfg_id:
        return cfg_id
    path = conf.data_dir("agent_id.txt")
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                saved = f.read().strip()
            if saved:
                return saved
    except OSError:
        pass

    mac = _physical_mac()
    if mac:
        did = "PC-" + mac.replace(":", "")[-8:].upper()
    else:
        did = "PC-" + uuid.uuid4().hex[:8].upper()

    try:
        conf.ensure_dir(os.path.dirname(path))
        with open(path, "w", encoding="utf-8") as f:
            f.write(did)
    except OSError:
        pass
    return did


# ==================== 本机 IP ====================
_VIRTUAL_HINTS = (
    "vethernet", "vmware", "vmnet", "virtualbox", "vbox", "hyper-v", "loopback",
    "bluetooth", "teredo", "isatap", "tap", "tun", "ppp", "virtual",
    "docker", "tailscale", "zerotier", "wintun",
)


def _default_route_ip():
    """走默认路由的那张网卡的 IP —— 这才是别人能连到的地址。

    只让系统选路，不真的发包；没有默认路由时返回空串。
    """
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
        finally:
            s.close()
    except OSError:
        return ""


def local_ips():
    """本机 IPv4 列表：默认路由的网卡排第一，链路本地/虚拟网卡排最后。"""
    ips = []
    link_local = []

    def add(ip):
        if not ip or ip.startswith("127."):
            return
        if ip.startswith("169.254."):          # APIPA，基本没有路由能力
            if ip not in link_local:
                link_local.append(ip)
            return
        if ip not in ips:
            ips.append(ip)

    add(_default_route_ip())

    try:
        import psutil
        for name, addrs in psutil.net_if_addrs().items():
            if any(k in name.lower() for k in _VIRTUAL_HINTS):
                continue
            for a in addrs:
                if getattr(a, "family", None) == socket.AF_INET:
                    add(a.address)
    except Exception:                                  # noqa: BLE001
        pass

    if not ips:
        try:
            add(socket.gethostbyname(socket.gethostname()))
        except OSError:
            pass
    if not ips:
        ips.extend(link_local)
    return ips


def lan_ip():
    """给别的机器看的地址：优先默认路由网卡。"""
    ips = local_ips()
    for ip in ips:
        if not ip.startswith("169.254."):
            return ip
    return ips[0] if ips else "127.0.0.1"


def machine_info():
    """心跳里带的自我介绍。字段名和 hub 侧 device_list() 对齐。"""
    try:
        host = socket.gethostname()
    except OSError:
        host = platform.node() or "unknown"
    return {
        "hostname": host,
        "user": os.environ.get("USERNAME", "") or os.environ.get("USER", ""),
        "os": platform.system(),
        "os_release": platform.release(),
        "arch": platform.machine(),
        "ips": local_ips(),
        "python": platform.python_version(),
        "admin": is_admin(),
    }
