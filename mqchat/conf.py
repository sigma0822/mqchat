# -*- coding: utf-8 -*-
"""路径、ini 配置、日志。

配置放程序旁边；运行期数据（日志、设备 ID）放 %LOCALAPPDATA%\\MQChat。
"""

import configparser
import logging
import os
import secrets
import sys
import time
import traceback
from logging.handlers import RotatingFileHandler

APP = "MQChat"
__version__ = "1.0.0"


# ==================== 路径 ====================
def is_frozen():
    """是否是 PyInstaller 打包后的 exe。"""
    return bool(getattr(sys, "frozen", False))


def guard_stdio():
    """--noconsole 打包后 sys.stdout/stderr 是 None，任何 print 都会抛异常。

    入口第一件事调用，否则双击 exe 会闪退且没有任何提示。
    """
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def app_dir():
    """exe 所在目录；源码运行时是项目根目录（包目录的上一级）。"""
    if is_frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def data_dir(*parts):
    base = os.environ.get("MQCHAT_DATA")
    if not base:
        base = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                            APP)
    return os.path.join(base, *parts) if parts else base


def ensure_dir(path):
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        pass
    return path


# ==================== ini ====================
def _coerce(raw, default):
    try:
        if isinstance(default, bool):
            return str(raw).strip().lower() in ("1", "true", "yes", "on")
        if isinstance(default, int):
            return int(str(raw).strip())
        if isinstance(default, float):
            return float(str(raw).strip())
        return str(raw).strip()
    except (TypeError, ValueError):
        return default


def load_ini(path, defaults):
    """按 defaults 的类型逐项读取，缺项用默认值，不会因配置残缺而崩。"""
    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read(path, encoding="utf-8-sig")
    except (configparser.Error, OSError):
        pass
    out = {}
    for sec, kv in defaults.items():
        out[sec] = {}
        for key, dv in kv.items():
            try:
                raw = cp.get(sec, key)
            except (configparser.NoSectionError, configparser.NoOptionError):
                raw = None
            out[sec][key] = dv if raw is None else _coerce(raw, dv)
    return out


def save_ini(path, defaults, values, header=""):
    """把值写回 ini（保留注释头）。"""
    lines = []
    if header:
        for line in header.strip().splitlines():
            lines.append("; " + line)
        lines.append("")
    for sec, kv in defaults.items():
        lines.append("[%s]" % sec)
        for key, dv in kv.items():
            v = values.get(sec, {}).get(key, dv)
            if isinstance(v, bool):
                v = "true" if v else "false"
            lines.append("%s = %s" % (key, v))
        lines.append("")
    ensure_dir(os.path.dirname(os.path.abspath(path)))
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))


def new_psk():
    """32 字节随机数，hex 后 64 字符 —— 命令签名用。"""
    return secrets.token_hex(32)


# ==================== 日志 ====================
_LOGGERS = {}


def setup_logging(name, level="info", path=None, console=False):
    """幂等地初始化一个 logger。path=None 时写 %LOCALAPPDATA%\\MQChat\\logs\\<name>.log。"""
    if name in _LOGGERS:
        return _LOGGERS[name]
    logger = logging.getLogger(name)
    lvl = getattr(logging, str(level).upper(), logging.INFO)
    logger.setLevel(lvl)
    logger.propagate = False
    if logger.handlers:
        _LOGGERS[name] = logger
        return logger

    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(threadName)-12s %(message)s",
                            "%Y-%m-%d %H:%M:%S")

    disabled = path is False or (isinstance(path, str)
                                 and path.strip().lower() in ("none", "-", "off", "no"))
    if not disabled:
        if not path:
            path = os.path.join(ensure_dir(data_dir("logs")), name + ".log")
        try:
            fh = RotatingFileHandler(path, maxBytes=2 * 1024 * 1024, backupCount=3,
                                     encoding="utf-8")
            fh.setFormatter(fmt)
            logger.addHandler(fh)
        except OSError:
            pass

    if console:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        logger.addHandler(sh)

    if not logger.handlers:
        logger.addHandler(logging.NullHandler())
    _LOGGERS[name] = logger
    return logger


def close_logging(name=None):
    """关掉日志文件句柄（删目录前必须做，否则 Windows 删不掉打开的文件）。"""
    names = [name] if name else list(_LOGGERS)
    for n in names:
        logger = _LOGGERS.pop(n, None) or logging.getLogger(n)
        for h in list(logger.handlers):
            try:
                h.flush()
                h.close()
            except Exception:                          # noqa: BLE001
                pass
            try:
                logger.removeHandler(h)
            except Exception:                          # noqa: BLE001
                pass


def install_excepthook(name="app"):
    """无窗口程序崩溃时留证据：完整堆栈落到 logs/<name>_crash.log。"""
    def _hook(exc_type, exc, tb):
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        try:
            path = os.path.join(ensure_dir(data_dir("logs")), name + "_crash.log")
            with open(path, "a", encoding="utf-8") as f:
                f.write("\n===== %s =====\n%s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"),
                                                  text))
        except OSError:
            pass
        try:
            sys.stderr.write(text)
        except Exception:                              # noqa: BLE001
            pass

    sys.excepthook = _hook
