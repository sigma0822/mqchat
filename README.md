# MQChat

用自己的 MQTT broker 管几台设备：**看谁在线、发命令、看回显**。

界面就是一个聊天窗口 —— 左边设备列表，下面一个输入框。敲 `ipconfig` 回车，
那台机器的输出就流式回到窗口里。心跳停了不判离线，只显示「静默 42s」。

适合的场景：家里/小办公室几台自己的机器、实验室的测试机、放在不同网络的
小主机。它不依赖内网广播，不依赖端口映射，只要能出网连上 broker 就行。

> Windows 10 / 11 · Python 3.9+ · 只在自有设备上使用。

---

## 它不做什么

这一条比功能列表重要，因为它决定了这东西能公开放着：

| 不做 | 为什么 |
|---|---|
| 不写注册表 | 程序自己不该决定开机启动 |
| 不复制自己到别处 | 装在哪就在哪跑，不搬家 |
| 不加开机自启 | 要常驻用系统自带的任务计划（见下） |
| 不自建守护/双进程互拉 | 进程死了就是死了，让任务计划负责拉起 |
| 不截屏、不录键盘、不碰输入 | 那是另一类工具，不是「管设备」 |
| 不隐藏窗口 | 跑着就看得见 |

换句话说：**它是一个远程命令行客户端，不是远控木马**。所有持久化动作都
交回给操作系统和用户自己。

---

## 装

```bash
pip install -r requirements.txt
```

依赖只有 `paho-mqtt`（必需）和 `psutil`（可选，用于超时后杀掉整棵进程树）。

---

## 用

### 1. 控制端

```bash
python -m mqchat hub
```

第一次跑会在程序目录生成 `mqchat-hub.ini`，里面随机长出频道名和 psk：

```ini
[broker]
host = broker.emqx.io
port = 1883
prefix = mc-055ae49620
psk = e9bc9550b1efa3daf7f4b50c8abe2569023282cabd8223826fd908f174a316d8
```

### 2. 导出设备端配置

```bash
python -m mqchat hub --export-agent .
```

生成 `mqchat-agent.ini`，把它拷到设备上，和代码放同一目录。

### 3. 设备端

```bash
python -m mqchat agent
```

设备十秒内出现在控制端列表里。双击设备 → 输入框敲命令 → 回车。

### 4. 命令

除了 shell 命令，还有几个内建命令（以 `!` 开头）：

| 命令 | 作用 |
|---|---|
| `!ping` | 回 pong，用来测链路 |
| `!info` | 回本机信息 JSON |
| `!help` | 命令表 |

`cd`、`d:` 这类 cmd 内建也会被正确处理，工作目录跟着走。

### 5. 换频道 / 撤销旧设备

```bash
python -m mqchat hub --newkeys
```

换一套 prefix + psk，旧设备的签名立刻对不上，等于一次性撤销全部访问。
之后重新 `--export-agent` 发给还在用的设备。

---

## 要常驻，用任务计划

程序自己不写开机自启。想要开机就在线，用 Windows 自带的计划任务：

```cmd
schtasks /create /tn "MQChat Agent" /tr "pythonw.exe -m mqchat agent" ^
  /sc onstart /ru "%USERNAME%" /rl highest /f
```

删掉：

```cmd
schtasks /delete /tn "MQChat Agent" /f
```

用 `pythonw.exe` 就没有黑窗口，日志还是在 `%LOCALAPPDATA%\MQChat\logs\`。

> `onstart` 需要管理员权限。普通用户可以用 `/sc onlogon`。

---

## 协议

```
控制端                                           设备端
  |                                                 |
  |<-- {prefix}/hb          心跳，JSON，10s 一次 ---|   在线状态全靠它
  |                                                 |
  |--- {prefix}/cmd/{id}    单播命令 -------------->|
  |--- {prefix}/cmd/all     广播命令 -------------->|
  |                                                 |
  |<-- {prefix}/res/{id}    输出分片，16KB 一片 ----|   边跑边回，不是等结束
```

命令体：

```json
{
  "id":   "0ee8ffd3fd",
  "ts":   1733874000,
  "cmd":  "ipconfig /all",
  "timeout": 0,
  "sig":  "9f2c...c1"
}
```

`sig = HMAC-SHA256(psk, "id|ts|cmd")`，取前 32 个 hex 字符。

设备端校验两件事：

1. **签名** —— 没有 psk 算不出来，伪造不了命令；
2. **时间窗** —— `|now - ts| > 600` 直接丢，旧命令重放无效。

频道名（`prefix`）由随机生成，写在 ini 里，代码里不写死。它只是让公共
broker 上的闲人扫不到你的 topic —— **真正的鉴权是签名，不是隐藏**。

---

## 安全须知

- **psk 就是全部凭据**。拿到 psk + prefix 的人可以往你的设备发任意命令。
  它写在 `mqchat-hub.ini` / `mqchat-agent.ini` 里，这两个文件已经在
  `.gitignore` 里，别提交、别截图、别发群里。
- **公共 broker 是明文 1883，谁都能看流量**。`broker.emqx.io` 只适合跑通
  流程。正式用请自建（EMQX / Mosquitto），用 8883 + TLS，并在 broker 上
  开认证 —— 那才是真正的边界。
- 命令以启动它的用户权限执行。**别用管理员身份跑 agent**，除非确实需要。
- 设备侧确认不了「这条命令是不是控制端发的」，只能确认「知道 psk 的人发的」。
  多一个人知道 psk，就多一个能发命令的人。

---

## 目录

```
mqchat/
  __main__.py   命令行入口（hub / agent 两个子命令）
  conf.py       ini 读写、日志、路径
  msg.py        topic 规则、命令签名、默认配置
  sysinfo.py    设备 ID、主机信息、本机 IP
  shell.py      命令执行（每条一个线程，输出流式回传）
  agent.py      设备端：连 broker、验签、跑命令、回结果
  hub.py        控制端：设备表、下发、收结果
  ui.py         Tk 界面
tests/e2e.py    本地端到端自测（需要先 export-agent 一次）
```

---

## 限制

- 只在 Windows 上测过。`shell.py` / `sysinfo.py` 里有 Windows 专有的部分
  （`CREATE_NO_WINDOW`、`net_if_addrs`、`msvcrt` 编码），换平台要改。
- 命令只能「发出去等着」，不能中途打断 —— 远端进程句柄不跨网。
  到 `timeout`（默认 300 秒）会自己结束并把整棵进程树杀掉。
- 输出上限 4MB，超了截断。
- 心跳断了不做任何推断。机器可能只是断网，所以列表里保留着，只是变灰。

---

## 许可

MIT
