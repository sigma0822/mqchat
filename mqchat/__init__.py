# -*- coding: utf-8 -*-
"""MQChat —— 用 MQTT 管自己的几台设备：看谁在线、发命令、看回显。

    python -m mqchat hub                 图形控制台（默认）
    python -m mqchat hub --newkeys       重新生成频道 + psk（旧设备全部失联）
    python -m mqchat hub --export-agent  导出设备端 ini，拷到设备上
    python -m mqchat agent               设备端，连上 broker 等命令

设计取舍写在 README 里。这里只强调一条：程序自己不做任何持久化 ——
不写注册表、不加开机自启、不复制自己到别处。要常驻用系统自带的任务计划。
"""

from .conf import __version__

__all__ = ["__version__"]
