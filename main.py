import sys, os, json, threading, copy, socket, time, subprocess, ipaddress
from pathlib import Path
import windows as win
import router as rt
import software as sw
import connection_info as info
import routes
from history import HistoryStore
from geoip import GeoLocator, GeoEnricher
from egress import EgressService
from backup import (
    BackupError,
    BackupService,
    create_backup,
    load_settings as load_history_settings,
    save_settings as save_history_settings,
    normalize_settings as normalize_history_settings,
    resolve_backup_dir,
    restore_backup,
    verify_backup,
)
from stats_ui import StatsPanel
from analytics import format_bytes
import theme as th
from controls import Choice, TextField, PortField, FIELDS
from PySide6.QtGui import QKeySequence, QShortcut

APP_VERSION = "3.0"

if __name__ == "__main__" and (
    "--guard" in sys.argv or "--guard-winhttp" in sys.argv
):
    win.guard(
        int(sys.argv[-1]), "winhttp" if "--guard-winhttp" in sys.argv else "system"
    )
    sys.exit()

if __name__ == "__main__" and "--recover-proxy" in sys.argv:
    try:
        win.recover_stale_proxy()
    except Exception:
        pass
    sys.exit()

from PySide6.QtCore import Qt, QTimer, Signal, QLockFile, QSize
from PySide6.QtGui import QIcon, QColor, QPixmap, QPainter, QPen, QFont, QLinearGradient
from PySide6.QtWidgets import (
    QApplication,
    QWidget,
    QMainWindow,
    QLabel,
    QVBoxLayout,
    QHBoxLayout,
    QPushButton,
    QComboBox,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
    QFrame,
    QStackedWidget,
    QAbstractItemView,
    QMessageBox,
    QDialog,
    QCheckBox,
    QSystemTrayIcon,
    QMenu,
    QFileDialog,
    QScrollArea,
)

STYLE = th.STYLE_BASE + FIELDS


def logo():
    p = QPixmap(128, 128)
    p.fill(Qt.transparent)
    a = QPainter(p)
    a.setRenderHint(QPainter.Antialiasing)
    gradient = QLinearGradient(8, 8, 120, 120)
    gradient.setColorAt(0, QColor("#14A394"))
    gradient.setColorAt(1, QColor("#0B5F5A"))
    a.setBrush(gradient)
    a.setPen(Qt.NoPen)
    a.drawRoundedRect(0, 0, 128, 128, 30, 30)
    a.setPen(QPen(QColor("#F0FDFA"), 9, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    for x, y, u, v in [
        (30, 96, 30, 78),
        (30, 78, 80, 28),
        (80, 28, 98, 28),
        (30, 78, 98, 78),
    ]:
        a.drawLine(x, y, u, v)
    a.setBrush(QColor("#99F6E4"))
    a.setPen(Qt.NoPen)
    for x, y in [(98, 28), (98, 78)]:
        a.drawEllipse(x - 11, y - 11, 22, 22)
    a.end()
    return p


def box(horizontal=False, margin=0, gap=10):
    l = QHBoxLayout() if horizontal else QVBoxLayout()
    l.setContentsMargins(margin, margin, margin, margin)
    l.setSpacing(gap)
    return l


def label(t="", style="", wrap=False):
    w = QLabel(t)
    w.setObjectName(style)
    w.setWordWrap(wrap)
    w.setTextFormat(Qt.PlainText)
    return w


def btn(t, f, style=""):
    w = QPushButton(t)
    w.setAutoDefault(style == "main")
    w.setObjectName(style)
    w.setCursor(Qt.PointingHandCursor)
    w.clicked.connect(lambda checked=False: f())
    return w


def combo(items, current=None):
    w = Choice()
    w.addItems(items)
    if current:
        w.setCurrentText(current)
    return w


def line(hint):
    return TextField(hint, search=hint.startswith("搜索"))


def row(*items):
    l = box(True)
    for w in items:
        if w is None:
            l.addStretch()
        else:
            l.addWidget(w)
    return l


def card(parent, stretch=0):
    frame = QFrame()
    frame.setObjectName("card")
    l = box(margin=18, gap=12)
    frame.setLayout(l)
    parent.addWidget(frame, stretch)
    return l


def table(cols):
    t = QTableWidget(0, len(cols))
    t.setHorizontalHeaderLabels([k for k, v in cols])
    t.verticalHeader().hide()
    t.verticalHeader().setDefaultSectionSize(40)
    t.setShowGrid(False)
    t.setAlternatingRowColors(True)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
    for i, (k, v) in enumerate(cols):
        if not v:
            t.horizontalHeader().setSectionResizeMode(i, QHeaderView.Stretch)
        else:
            t.setColumnWidth(i, v)
    return t


def fill(t, rows):
    t.setUpdatesEnabled(False)
    t.setRowCount(len(rows))
    for i, vals in enumerate(rows):
        for j, v in enumerate(vals):
            it = QTableWidgetItem(str(v))
            it.setToolTip(str(v))
            if v in [
                "上游",
                "直连",
                "拒绝",
                "停用",
                "已建立",
                "直接访问",
                "跟随默认线路",
            ]:
                it.setForeground(
                    QColor(
                        {
                            "跟随默认线路": "#3F6DB8",
                            "直接访问": "#0F766E",
                            "上游": "#3F6DB8",
                            "直连": "#0F766E",
                            "拒绝": "#B78437",
                            "停用": "#8999AA",
                            "已建立": "#0F8F7F",
                        }[v]
                    )
                )
            t.setItem(i, j, it)
    t.setUpdatesEnabled(True)


GLOSSARY = [
    (
        "核心概念",
        [
            (
                "本机入口",
                "本程序监听的 HTTP 代理地址，如 127.0.0.1:17891。软件设置使用此地址后，其 HTTP/HTTPS 请求先到本程序，再按规则决定去向。",
            ),
            ("分流", "对每个请求按规则决定从哪条线路发出。"),
            (
                "线路",
                "一条出站路径，可以是本机代理端口（HTTP / SOCKS5），也可以是某块网卡 / VPN。",
            ),
            (
                "上游",
                "下一跳代理，即 Clash、Hiddify、Aurora 等程序的本机代理端口。作为动作时，「上游」表示走默认线路。",
            ),
            (
                "默认线路",
                "「线路管理」中打 ● 的线路。所有动作为「跟随默认线路」的请求都从它发出；切换它时，这些规则跟随一起切换。",
            ),
            (
                "直连",
                "不经过任何代理，直接连接目标地址。从哪块网卡出去由 Windows 路由表决定，本程序不控制。",
            ),
            ("跟随默认线路", "「上游」动作的界面名称，表示从当前默认线路发出。"),
            ("拒绝", "直接拒绝该请求并返回 403，不建立连接。"),
            (
                "进程",
                "发起连接的软件，由本机 TCP 连接的本端端口反查得到；查不到时显示「未识别」。软件规则按它匹配。",
            ),
        ],
    ),
    (
        "运行模式",
        [
            ("智能分流", "按规则从上到下匹配，首条命中生效；都不命中时按「未匹配规则时」处理。"),
            (
                "科研模式",
                "先匹配规则，再把常用学术站点（Nature、ScienceDirect、Springer、IEEE、Wiley、ACS、Web of Science 等）直接访问，适合有机构授权的网络。",
            ),
            (
                "开发模式",
                "先匹配规则，再把开发资源（GitHub、PyPI、npm、Docker、Hugging Face 等）发到默认线路。",
            ),
            ("全部上游", "忽略全部规则（含拒绝），所有流量都走默认线路；仅保留本机 / 内网保护。"),
            ("全部直连", "忽略全部规则，全部直接访问；仅保留本机 / 内网保护。"),
            (
                "未匹配规则时",
                "所有规则都没命中时采用的动作，仅在前三种模式生效。可选直接访问或跟随默认线路。",
            ),
        ],
    ),
    (
        "分流规则",
        [
            ("规则", "「匹配内容 → 线路」的一条设定。多条规则自上而下评估，首条命中生效；修改只影响后续连接。"),
            ("优先级", "规则在列表中的位置，越靠上越先评估。新增规则置顶，可用上移 / 下移调整。"),
            ("匹配类型", "域名、软件、IP / 网段、端口四种，每条规则只按其中一种匹配。"),
            (
                "域名",
                "匹配请求的域名，含子域名：github.com 同时覆盖 a.github.com；填 *.github.com 则只匹配子域名，不含主域名。",
            ),
            (
                "软件",
                "按进程文件名匹配，如 chrome.exe。该应用必须已在使用本机入口，绕过代理的请求识别不到。",
            ),
            (
                "IP / 网段",
                "只匹配请求里直接写的 IP，如 192.0.2.0/24。域名不会为匹配规则而额外解析。",
            ),
            ("端口", "匹配 TCP 目标端口，单个或连续区间，如 443 或 8000-8080。"),
            ("启用 / 停用", "停用的规则跳过，不参与匹配。"),
            (
                "本机 / 内网保护",
                "最高优先级的内置规则：localhost、*.local、无点主机名和 10 / 172.16 / 192.168 等内网网段永远直连，任何规则不能覆盖。",
            ),
            (
                "上游进程保护",
                "连接来源本身就是线路进程（如 Clash 进程）时永远直连，防止代理链路绕回自身。",
            ),
            (
                "命中规则",
                "连接记录中显示该连接为什么这样处理：命中的规则序号与内容，或内置原因（本机 / 内网保护、期刊 / 机构授权、开发资源、默认线路）。",
            ),
        ],
    ),
    (
        "线路管理",
        [
            (
                "HTTP 接入",
                "对接免认证的 HTTP 代理端口；HTTPS 通过 CONNECT 隧道，目标域名由本机解析。",
            ),
            ("SOCKS5 接入", "对接免认证的 SOCKS5 代理端口；目标域名由该代理解析。"),
            (
                "网卡 / VPN 接入",
                "按网卡名称把出站 TCP 连接绑定到指定网卡。DNS 仍走系统设置；网卡离线时该线路连接会失败，不会自动切换。",
            ),
            ("本机代理端口", "客户端正在监听的代理端口。"),
            (
                "客户端参考",
                "已知客户端列表，用于筛选候选端口并给出接入提示；名称仅供参考，不决定行为。",
            ),
            (
                "候选 / 系统代理",
                "本机当前在监听的本地端口列表；「系统代理」表示该端口正被 Windows 系统代理使用。候选可能是控制端口，请以客户端内的协议与代理端口为准。",
            ),
            ("默认（●）", "当前默认线路的标记。"),
            (
                "状态",
                "端口可达：端口在监听且可连接；端口离线：没有进程在该端口监听；网卡在线：网卡已连接；网卡离线：网卡断开或已改名。",
            ),
            ("设为默认", "把选中线路设为默认线路。"),
            ("诊断此线路", "跳到「线路诊断」，用这条线路做真实连通性测试。"),
            (
                "移除",
                "删除一条线路。有规则固定使用它、或它是默认线路时，需先处理。",
            ),
        ],
    ),
    (
        "系统代理与接入",
        [
            (
                "启用系统代理",
                "把当前 Windows 用户的手动代理改为本机入口，跟随系统代理的程序（如 Edge）即被分流。启用前自动备份原设置；已设置 PAC 脚本时会拒绝，避免冲突。",
            ),
            (
                "恢复系统代理",
                "还原为启用前备份的原设置；若本程序接管过 WinHTTP，也一并还原。",
            ),
            ("已接管", "当前系统代理正是本程序写入的值。"),
            ("未接管", "系统代理未被本程序修改过。"),
            (
                "外部代理已变更",
                "本程序接管过，但系统代理后来被其他程序改动；只提示，不抢回。",
            ),
            (
                "WinHTTP",
                "Windows 系统服务（如账户令牌、Windows 更新）使用的机器级代理，与当前用户的系统代理是两套设置。两者互不替代。",
            ),
            (
                "接管 WinHTTP",
                "把机器级 WinHTTP 代理设为或还原为指定设置，需要管理员确认。接管前备份到 winhttp-backup.json，正常退出、恢复系统代理或点「恢复 WinHTTP」时还原。",
            ),
            (
                "纳管 WinHTTP",
                "WinHTTP 已被手动设置成本机入口时，可交给 RouteDesk 记录并在退出时按直连恢复。纳管不会立即修改 WinHTTP。",
            ),
            (
                "重置为直连",
                "执行 netsh winhttp reset proxy，清除 WinHTTP 代理（需要管理员确认）。仅在 WinHTTP 未被本程序接管时可用。",
            ),
            (
                "崩溃恢复",
                "接管系统代理或 WinHTTP 时启动一个后台守护；程序崩溃或被强杀时，守护自动还原对应代理。WinHTTP 还原可能需要再次确认管理员权限。",
            ),
            ("按应用接入", "在软件自己的代理设置里填入口地址，不改系统代理。"),
            (
                "通过入口启动",
                "选择 EXE 启动它，并向其环境变量注入 HTTP_PROXY / HTTPS_PROXY，该程序的流量走本机入口。",
            ),
            (
                "入口端口",
                "本机监听端口（默认 17891）。更换端口会重启服务并中断现有连接；启用系统代理期间不能更换。",
            ),
            (
                "配置目录",
                "%LOCALAPPDATA%\\RouteDesk：settings.json 是配置，previous.json 是导入 / 恢复预设前的备份，proxy-backup.json 和 winhttp-backup.json 分别是系统代理与 WinHTTP 的接管备份，software.json 记录纳入“软件走代理”的软件。",
            ),
            (
                "导出 / 导入 / 恢复预设",
                "把当前配置存为 JSON 文件 / 用文件整体替换（原设置先备份到 previous.json）/ 恢复内置默认规则（保留已添加的线路）。",
            ),
        ],
    ),
    (
        "连接记录",
        [
            (
                "记录连接",
                "是否保存每次连接的明细（仅内存，不落盘）。关闭后只保留四类计数。",
            ),
            (
                "本次运行累计",
                "本次启动以来的连接总数。清空记录不会重置它，程序重启后归零。",
            ),
            (
                "清空记录",
                "只清空当前显示的列表，不影响累计数；清空后的新连接照常写入。",
            ),
            (
                "500 / 100 上限",
                "列表最多保留最近 500 条连接和最近 100 条失败，更早的自动丢弃。",
            ),
            ("直连成功", "连接未经代理直接建立。"),
            ("代理 / 网卡成功", "连接经线路（上游代理或网卡）建立。"),
            ("规则拒绝", "请求命中「拒绝」规则，返回 403。"),
            ("连接失败", "连接未能建立（超时、拒绝、DNS 失败等），双击可看原始错误。"),
            ("结果", "已建立：隧道已通，流量在转发；已拒绝：被规则拒绝；其余为失败原因。"),
            ("毫秒", "建立该连接所用的时间，不是整个会话的时长。"),
            (
                "常见失败",
                "域名解析失败：DNS 无法解析；连接超时：限定时间内对端无响应；对端拒绝连接：对端主动拒绝；连接被重置：连接中途被切断；网络或主机不可达：没有可达路由；SOCKS5 握手失败：上游不是免认证 SOCKS5；代理隧道建立失败：上游拒绝 CONNECT；网卡连接失败：所选网卡到不了目标；未配置代理：要走上游但没有线路。",
            ),
            ("查看详情", "单条连接的完整信息与原始错误文本；DNS 与超时类会附处理提示。"),
        ],
    ),
    (
        "线路诊断",
        [
            ("规则预览", "只执行规则匹配逻辑，不发送请求；显示将走哪条线路和命中原因。"),
            (
                "HTTPS 连通性",
                "真实访问所填域名的 443 端口，分别比较直接连接、所选线路、本机入口三条路径。",
            ),
            ("本机入口（测试路径）", "请求走本程序完整链路：入口 → 规则匹配 → 线路 → 目标。"),
            (
                "入口测试使用管理器自身的进程名",
                "经入口测试时，参与软件规则匹配的进程名是本程序自己（RouteDesk.exe）。",
            ),
            (
                "401 / 403 / 405 也算有响应",
                "收到认证或方法错误说明对端可达，只表示服务存活，不代表完全可用。",
            ),
        ],
    ),
    (
        "软件走代理",
        [
            (
                "走代理",
                "为该软件的实际进程添加一条置顶的“软件”规则，动作是上游（跟随默认线路）。已有软件规则不会被覆盖；取消时只移除本程序添加的规则。",
            ),
            (
                "UWP 应用",
                "微软商店等应用商店打包应用运行在 AppContainer 中。它们还要通过 Windows 回环豁免才能连接 127.0.0.1 的本机入口。",
            ),
            (
                "允许回环 / 撤销回环",
                "执行 CheckNetIsolation LoopbackExempt -a 或 -d，并按程序包族名记录。修改由本程序添加的豁免会记入软件接管记录；退出程序不会撤销 UWP 回环豁免。",
            ),
            (
                "进程 / 包族",
                "桌面软件显示进程文件名；UWP 应用显示程序包族名，悬停可查看它包含的可执行文件。",
            ),
            (
                "默认线路",
                "软件规则选择“上游”时跟随概览中的默认线路。需要固定到某条线路时，到「分流规则」把该软件规则改成具体线路。",
            ),
            (
                "软件走代理的限制",
                "只有已经到达本机入口的请求才能按软件分流。若软件忽略系统代理、使用 UDP/QUIC 或自带代理，需要在其自身设置中指定入口，或通过「选择 EXE 并通过入口启动」启动。WinHTTP 等系统级设置在「接入与设置」中管理。",
            ),
        ],
    ),
    (
        "系统接入与修复",
        [
            (
                "系统代理与 WinHTTP",
                "系统代理是当前用户的 WinINet 设置；WinHTTP 是机器级设置，Windows 服务使用它。两者可分别接管、恢复，WinHTTP 还可重置为直连。",
            ),
            (
                "联网状态（NLA / NCSI）",
                "Windows 通过网络位置感知和 NCSI 探针判断 Internet 连通性。即使浏览器能打开网页，状态停留在 LocalNetwork 也会让商店、账户登录和更新组件报“无 Internet”。",
            ),
            (
                "刷新联网状态",
                "以管理员身份重启承载默认路由的活动物理网卡（没有物理网卡时退回活动网卡），触发 NCSI 重新探测。网络会短暂断开；不改变路由、代理或应用设置。",
            ),
            (
                "重启登录服务",
                "以管理员身份重启 wlidsvc（Microsoft 账户登录助手）与 TokenBroker（令牌代理），让它们重新读取网络和 WinHTTP 设置。不会关闭其他应用；正在登录或使用微软账户的应用可能短暂中断，必要时退出后重新打开。",
            ),
            (
                "登录恢复（自动清理失效代理）",
                "在 HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run 登记 RouteDeskRecoverProxy，登录 Windows 时用 --recover-proxy 在后台运行，不显示窗口。若接管记录属于已退出的进程，先恢复接管前设置；若接管前或当前的手动系统代理指向没有程序监听的本机回环端口，则关闭手动代理，避免阻止联网认证。接管系统代理或 WinHTTP 时自动启用。",
            ),
            (
                "失效的本机代理",
                "ProxyEnable 为 1，ProxyServer 指向 127.0.0.1、localhost 或 [::1] 的端口，但该端口没有程序监听。常见于异常重启后代理软件尚未启动。登录恢复会自动关闭这种手动代理，不会删除代理软件自身的配置。",
            ),
            (
                "管理员确认（UAC）",
                "修改 WinHTTP、重启网卡或重启服务时，Windows 会显示用户账户控制确认框。取消确认时不会执行操作，也不会删除已有的接管备份。",
            ),
        ],
    ),
    (
        "作用范围与限制",
        [
            (
                "支持的流量",
                "TCP：HTTPS（CONNECT）与普通 HTTP。UDP、QUIC / HTTP3、以及不经过入口的应用都不在管理范围。",
            ),
            (
                "软件规则的前提",
                "应用必须已使用本机入口：系统代理、应用自带代理设置，或通过入口启动。",
            ),
            ("生效时机", "规则和线路修改只影响新连接，已建立的连接保持原路径。"),
            (
                "网卡线路限制",
                "只绑定出站 TCP；DNS 走系统设置；网卡离线时该线路会连接失败，不自动切换。",
            ),
            (
                "不改动的东西",
                "不修改 Windows 路由表和网卡设置。用户系统代理只改当前用户；主动接管 WinHTTP 时会改动机器级代理，两者都带备份与恢复。",
            ),
            (
                "单实例与托盘",
                "同一时间只有一个实例，重复启动会提示。关闭窗口只是缩到托盘，右键托盘图标选「退出并恢复」才完全退出。",
            ),
        ],
    ),
]


class ProfileDialog(QDialog):
    def __init__(self, parent, original=None):
        super().__init__(parent)
        self.setWindowTitle("编辑线路" if original else "添加线路")
        self.setMinimumWidth(545)
        self.setMaximumWidth(650)
        self.original = original
        lay = box(margin=22, gap=12)
        self.setLayout(lay)
        self.brands = combo(["自动识别 / 手动填写"] + [x[0] for x in routes.FAMILIES])
        self.guidance = label("", "note", True)
        self.name = line("例如  工作 VPN、游戏线路、日常代理")
        self.name.setToolTip("请输入 1–32 个字符")
        self.proto = combo(routes.KINDS)
        self.port = PortField()
        self.port.setRange(0, 65535)
        self.port.setValue(0)
        self.port.setSpecialValueText("请填写")
        self.port.setMinimumWidth(125)
        self.port.setAccessibleName("本机代理端口")
        self.bind = Choice()
        self.bind.setEditable(True)
        self.bind.lineEdit().setCursor(Qt.IBeamCursor)
        self.bind.setAccessibleName("网卡名称")
        self.bind.lineEdit().setPlaceholderText("选择网卡或填写完整名称")
        self.detected = Choice()
        self.detected.setMinimumWidth(340)
        self.detected.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon
        )
        self.detected.setMaxVisibleItems(9)
        self.fill_port = btn("填入端口", self.pick)
        self.info = label("", "note", True)
        self.portbox = QWidget()
        pl = box(gap=8)
        self.portbox.setLayout(pl)
        pl.addLayout(
            row(label("本机代理"), label("127.0.0.1", "green"), self.port, None)
        )
        pl.addLayout(row(self.detected, self.fill_port))
        pl.addWidget(
            label(
                "候选只表示本机有进程监听，可能是控制或管理端口。请在客户端核对协议与代理端口。",
                "note",
                True,
            )
        )
        lay.addLayout(
            row(label("客户端参考"), self.brands, None, btn("重新检测", self.scan))
        )
        lay.addWidget(self.guidance)
        lay.addLayout(row(label("线路名称"), self.name))
        lay.addLayout(row(label("接入方式"), self.proto, None))
        lay.addWidget(self.portbox)
        lay.addWidget(self.bind)
        lay.addWidget(self.info)
        lay.addLayout(
            row(
                None,
                btn("取消", self.reject),
                btn("保存线路", self.store_route, "main"),
            )
        )
        self.proto.currentIndexChanged.connect(self.kind_change)
        self.brands.currentIndexChanged.connect(self.choose)
        self.scan()
        self.choose()
        self.name.setFocus()
        if original:
            self.name.setText(original["name"])
            self.proto.setCurrentText(original["kind"])
            if "port" in original:
                self.port.setValue(original["port"])
            else:
                self.bind.setCurrentText(original["adapter"])
        self.kind_change()

    def scan(self):
        try:
            self.ports = routes.candidates(win.read(), self.parent().c["listen"])
            old = self.bind.currentText()
            self.bind.clear()
            for n, up in sorted(routes.interfaces().items(), key=lambda x: not x[1]):
                self.bind.addItem(n)
                self.bind.setItemData(
                    self.bind.count() - 1, "在线" if up else "未连接", Qt.ToolTipRole
                )
            self.bind.setCurrentText(old)
            self.fill_candidates()
        except Exception as e:
            QMessageBox.warning(self, "读取失败", str(e))

    def fill_candidates(self):
        group = self.brands.currentText()
        self.detected.clear()
        for p, exe, system in getattr(self, "ports", []):
            brand, kind = routes.family(exe)
            if self.brands.currentIndex() and brand != group:
                continue
            if kind == "游戏" and not system:
                continue
            flag = "系统代理" if system else "候选"
            self.detected.addItem(f"{flag}   ·   {exe}   ·   {p}", (p, exe, system))
        available = bool(self.detected.count())
        self.fill_port.setEnabled(available)
        self.detected.setEnabled(available)
        if not available:
            self.detected.addItem("未找到候选，可手动填写")

    def pick(self):
        item = self.detected.currentData()
        if not item:
            return
        p, exe, system = item
        self.port.setValue(p)
        if system:
            self.proto.setCurrentText("HTTP")
        if not self.name.text():
            self.name.setText(exe.removesuffix(".exe"))

    def choose(self):
        i = self.brands.currentIndex()
        kind = routes.FAMILIES[i - 1][2] if i else "通用"
        if i:
            self.proto.setCurrentIndex(2 if kind in ["网卡", "游戏"] else 0)
        self.guidance.setText(
            {
                "代理": "请核对客户端的 HTTP、混合或 SOCKS5 端口。混合端口可选 HTTP。使用 TUN 时也可选择网卡。",
                "通用": "有代理端口可选 HTTP 或 SOCKS5。只有虚拟网卡时，连接 VPN 后选择对应网卡。客户端名称仅作提示。",
                "网卡": "先在客户端建立连接，再选对应的 Windows 网卡。若只有系统级路由，可选择“直接访问”跟随 Windows。",
                "游戏": "仅当客户端公开可用的网卡或代理端口时才能接入。专用游戏通道及 UDP 仍在原客户端配置，不要填写控制端口。",
            }[kind]
        )
        self.fill_candidates()

    def kind_change(self):
        i = self.proto.currentIndex()
        self.bind.setVisible(i == 2)
        self.portbox.setVisible(i != 2)
        self.info.setText(
            [
                "适用于免认证 HTTP 代理，HTTPS 通过 CONNECT 隧道。",
                "适用于免认证 SOCKS5，目标域名交由代理解析。",
                "按网卡名称绑定出站 TCP 连接。DNS 使用系统设置，网卡断开时不会切换到其他线路。",
            ][i]
        )

    def store_route(self):
        try:
            k = self.proto.currentText()
            if self.proto.currentIndex() != 2 and self.port.value() == 0:
                raise ValueError("请填写有效的本机代理端口")
            self.entry = routes.profile(
                self.name.text(),
                k,
                self.bind.currentText()
                if self.proto.currentIndex() == 2
                else self.port.value(),
            )
            if (
                "adapter" in self.entry
                and self.entry["adapter"] not in routes.interfaces()
            ):
                raise ValueError("未找到该网卡，请连接后重新检测。")
            if self.entry.get("port") == self.parent().c["listen"]:
                raise ValueError("不能把入口自身设为上游")
        except Exception as e:
            return QMessageBox.warning(self, "请检查线路", str(e))
        self.accept()


class Editor(QDialog):
    def __init__(self, parent, r, preset=None):
        super().__init__(parent)
        self.setWindowTitle("分流规则")
        self.setMinimumWidth(535)
        l = box(margin=22, gap=14)
        self.setLayout(l)
        self.preset = dict(preset or {})
        self.kind = combo(rt.LABELS, r["kind"])
        self.value = line("")
        self.value.setText(r["value"])
        self.names = [x["name"] for x in parent.c["profiles"]]
        self.action = combo(rt.ACTIONS + self.names, r["action"])
        self.action.aliases = {"上游": "跟随默认线路", "直连": "直接访问"}
        self.action.setMinimumWidth(156)
        self.action.setMaximumWidth(260)
        self.action.setToolTip(
            "选择“跟随默认线路”可随首页设置切换，选择具体名称会固定线路。"
        )
        self.on = QCheckBox("启用")
        self.on.setChecked(r["enabled"])
        self.hint = label("", "note", True)
        self.pick = btn("浏览 EXE", self.file)
        self.running = btn("运行中", self.apps)
        l.addLayout(row(label("匹配类型"), self.kind, None, label("线路"), self.action))
        l.addLayout(row(self.value, self.pick, self.running))
        l.addWidget(self.hint)
        l.addLayout(
            row(
                self.on,
                None,
                btn("取消", self.reject),
                btn("保存规则", self.done_rule, "main"),
            )
        )
        self.kind.currentIndexChanged.connect(self.changed)
        self.changed()
        self.value.setFocus()
        self.value.selectAll()

    def changed(self):
        i = self.kind.currentIndex()
        if self.preset:
            self.value.setText(self.preset.get(self.kind.currentText(), ""))
        self.value.setPlaceholderText(
            [
                "例如 github.com",
                "例如 chrome.exe",
                "例如 192.0.2.0/24",
                "例如 443 或 8000-8080",
            ][i]
        )
        self.value.setAccessibleName(self.kind.currentText() + "匹配内容")
        self.pick.setVisible(i == 1)
        self.running.setVisible(i == 1)
        self.hint.setText(
            [
                "域名包含子域名。例如 github.com 匹配根域及子域，*.github.com 只匹配子域。",
                "按进程文件名匹配。应用须已使用本机代理入口，完全绕过代理的请求无法匹配。",
                "仅匹配请求中直接提供的 IP，例如 203.0.113.0/24。不会为匹配规则额外解析域名。",
                "输入一个 TCP 目标端口或连续范围，例如 443 或 8000-8080。",
            ][i]
        )

    def file(self):
        p = QFileDialog.getOpenFileName(self, "选择程序", "", "应用程序 (*.exe)")[0]
        if p:
            self.value.setText(Path(p).name)

    def apps(self):
        names = sorted(
            {
                p.info["name"]
                for p in rt.psutil.process_iter(["name"])
                if (p.info["name"] or "").lower().endswith(".exe")
            },
            key=str.lower,
        )
        picker = QDialog(self)
        picker.setWindowTitle("选择运行中的进程")
        picker.setMinimumWidth(420)
        layout = box(margin=20, gap=12)
        picker.setLayout(layout)
        query = line("搜索进程名称")
        listing = combo(names)
        listing.setPlaceholderText("没有匹配的进程")
        accept = btn("选择", picker.accept, "main")
        accept.setDefault(True)

        def narrow(text):
            listing.clear()
            listing.addItems([v for v in names if text.casefold() in v.casefold()])
            accept.setEnabled(bool(listing.count()))

        query.textChanged.connect(narrow)
        layout.addWidget(query)
        layout.addWidget(listing)
        layout.addLayout(row(None, btn("取消", picker.reject), accept))
        query.setFocus()
        if picker.exec() == QDialog.Accepted and listing.currentText():
            self.value.setText(listing.currentText())

    def done_rule(self):
        try:
            self.result_rule = rt.validate(
                rt.rule(
                    self.kind.currentText(),
                    self.value.text(),
                    self.action.currentText(),
                    self.on.isChecked(),
                ),
                self.names,
            )
        except Exception as e:
            return QMessageBox.warning(self, "请检查规则", str(e))
        self.accept()


class Window(QMainWindow):
    event_in = Signal(object)
    history_changed = Signal()
    tested = Signal(int, str)
    uwp_ready = Signal(object)

    def __init__(self, c, background=True):
        super().__init__()
        self.c = c
        self.background = bool(background)
        self.router = None
        self.records = []
        self.failures = []
        self.filtered = []
        self.stats = [0, 0, 0, 0]
        self.history_dirty = True
        self.clear_notice = False
        self.log_limit = 500
        self.log_filters = self._empty_log_filters()
        self.data_settings_error = ""
        self._shutdown_done = False
        self._manual_backup_thread = None
        self.history_changed.connect(self._on_history_changed)
        try:
            data_settings = load_history_settings(win.HOME / "history.json")
        except Exception as exc:
            data_settings = normalize_history_settings({})
            self.data_settings_error = str(exc)
        self.data_settings = data_settings
        self.data_settings["log"] = bool(c.get("log", True))
        self._start_history_services()
        self.quitting = False
        self.wh = None
        self.wh_error = ""
        self.nextwh = 0.0
        self.sw_running = []
        self.sw_uwp = []
        self.sw_loop = set()
        self.sw_loading = False
        self.sw_loaded = False
        self.sw_error = ""
        self.sw_loop_error = ""
        self.sys_state = {"network": [], "services": []}
        self.sys_state_error = ""
        self.nextsys = 0.0
        self.setWindowTitle("网络分流管理器  ·  RouteDesk")
        self.setMinimumSize(1080, 700)
        area = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1440, area.width() - 24), min(900, area.height() - 56))
        canvas = QWidget()
        canvas.setObjectName("canvas")
        self.setCentralWidget(canvas)
        root = box(True, gap=0)
        canvas.setLayout(root)
        rail = QFrame()
        rail.setObjectName("rail")
        rail.setFixedWidth(216)
        menu = box(margin=16, gap=4)
        rail.setLayout(menu)
        root.addWidget(rail)
        menu.addSpacing(12)
        mark = label()
        mark.setPixmap(
            logo().scaled(42, 42, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        )
        brand_text = QWidget()
        brand_layout = box(gap=0)
        brand_layout.addWidget(label("RouteDesk", "brand"))
        brand_layout.addWidget(label("NETWORK CONTROL", "brandsub"))
        brand_text.setLayout(brand_layout)
        menu.addLayout(row(mark, brand_text, None))
        menu.addSpacing(18)
        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)
        self.nav = []
        self.nav_pages = []
        for text, page_index, glyph in [
            ("网络概览", 0, 0xE80F),
            ("分流规则", 1, 0xE9D9),
            ("连接记录", 2, 0xE81C),
            ("流量统计", 8, 0xE9D2),
            ("线路诊断", 3, 0xE9D2),
            ("线路管理", 4, 0xE968),
            ("接入与设置", 5, 0xE713),
            ("软件走代理", 6, 0xE71D),
            ("术语说明", 7, 0xE897),
        ]:
            b = btn("   " + text, lambda i=page_index: self.page(i), "nav")
            b.setCheckable(True)
            icon = QIcon()
            for icon_state, icon_color in (
                (QIcon.Off, th.NAV_MUTED),
                (QIcon.On, "#7DE8DA"),
            ):
                pix = QPixmap(48, 48)
                pix.fill(Qt.transparent)
                a = QPainter(pix)
                a.setPen(QColor(icon_color))
                a.setFont(QFont("Segoe MDL2 Assets", 20))
                a.drawText(pix.rect(), Qt.AlignCenter, chr(glyph))
                a.end()
                icon.addPixmap(pix, QIcon.Normal, icon_state)
            b.setIcon(icon)
            b.setIconSize(QSize(20, 20))
            self.nav.append(b)
            self.nav_pages.append(page_index)
            menu.addWidget(b)
        menu.addStretch()
        self.railinfo = label("", "railcard", True)
        menu.addWidget(self.railinfo)
        menu.addSpacing(8)
        self.railver = label("v" + APP_VERSION + "   ·   本机控制台", "railver")
        menu.addWidget(self.railver)
        menu.addSpacing(4)
        self.overview()
        self.rules_page()
        self.logs_page()
        self.tests_page()
        self.profiles_page()
        self.settings_page()
        self.software_page()
        self.glossary_page()
        self.stats_panel = StatsPanel(self.history)
        self.stats_panel.recordsRequested.connect(self.open_history_records)
        self.stack.addWidget(self.stats_panel)
        self.find_action = QShortcut(QKeySequence.Find, self)
        self.find_action.activated.connect(self.focus_search)
        self.page(0)
        self.refresh_rules()
        self.tested.connect(self.result)
        self.uwp_ready.connect(self.got_uwp)
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.tray.setToolTip("RouteDesk 网络分流管理器")
        m = QMenu(self)
        m.addAction("显示主窗口", self.show_main)
        sub = m.addMenu("切换模式")
        for mode in rt.MODES:
            sub.addAction(
                mode, lambda checked=False, v=mode: self.mode.setCurrentText(v)
            )
        m.addAction("恢复系统代理", self.release)
        m.addSeparator()
        m.addAction("退出并恢复", self.quit)
        self.tray.setContextMenu(m)
        self.tray.activated.connect(
            lambda r: (
                self.show_main()
                if r in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick)
                else None
            )
        )
        self.tray.show()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1800)
        self.start()
        self._start_history_workers()
        self.tick()
        self.draw_logs()

    def _empty_log_filters(self):
        return {
            "from_ms": None,
            "to_ms": None,
            "category": None,
            "source_process": None,
            "route_name": None,
            "target_region": None,
            "exit_region": None,
        }

    def _start_history_services(self):
        self.history = HistoryStore(
            win.HOME / "history.db", on_change=self.history_changed.emit
        )
        self.geo_locator = GeoLocator()
        self.geo_enricher = GeoEnricher(self.history, self.geo_locator)
        self.egress_service = EgressService(
            self.history,
            locator=self.geo_locator,
            interval_min=self.data_settings.get("egress_interval_min", 30),
            on_change=self.history_changed.emit,
            start=False,
        )
        self.egress_service.set_routes(self.c["profiles"])
        self.egress_service.set_enabled(
            bool(self.data_settings.get("egress_enabled", True))
        )
        self.backup_service = BackupService(
            self.history,
            self.data_settings,
            app_version=APP_VERSION,
            start=False,
            on_change=self.history_changed.emit,
        )

    def _start_history_workers(self):
        if not self.background:
            return
        for attr in ("geo_enricher", "egress_service", "backup_service"):
            obj = getattr(self, attr, None)
            if obj is not None:
                obj.start()

    def _stop_history_workers(self):
        for attr in ("backup_service", "egress_service", "geo_enricher"):
            obj = getattr(self, attr, None)
            if obj is not None:
                try:
                    obj.stop()
                except Exception:
                    pass

    def _on_history_changed(self):
        self.history_dirty = True

    def focus_search(self):
        if self.stack.currentIndex() not in (1, 2):
            self.page(2)
        edit = self.search if self.stack.currentIndex() == 1 else self.logsearch
        edit.setFocus()
        edit.selectAll()

    def page(self, i):
        if i == 2:
            self.draw_logs()
        if i == 3:
            self.sim()
        if i == 4:
            self.update_profiles()
        if i == 5:
            self.open_system()
        if i == 6:
            self.open_software()
        if i == 8 and hasattr(self, "stats_panel"):
            self.stats_panel.on_show()
        for j, b in enumerate(self.nav):
            b.setChecked(self.nav_pages[j] == i)
        self.stack.setCurrentIndex(i)

    def pane(self, title, sub):
        w = QWidget()
        l = box(margin=26, gap=14)
        w.setLayout(l)
        self.stack.addWidget(w)
        l.addWidget(label(title, "h1"))
        l.addWidget(label(sub, "note", True))
        return l

    def overview(self):
        l = self.pane(
            "网络概览",
            "直接访问会沿用 Windows 路由。你可以为不同的网站和应用指定代理或 VPN 网卡。",
        )
        self.overview_layout = l
        g = card(l)
        g.parentWidget().setProperty("variant", "hero")
        self.options_layout = g
        self.engine = label("", "h2")
        self.switch = btn("", self.toggle)
        self.system = btn("", self.toggle_system, "main")
        g.addLayout(row(self.engine, None, self.switch, self.system))
        self.sysinfo = label("", "note", True)
        g.addWidget(self.sysinfo)
        self.whinfo = label("", "note")
        self.whbtn = btn("", self.toggle_winhttp)
        self.whreset = btn("重置为直连", self.reset_winhttp)
        g.addLayout(row(self.whinfo, None, self.whreset, self.whbtn))
        self.mode = combo(rt.MODES, self.c["mode"])
        self.mode.aliases = {"全部上游": "全部使用默认线路", "全部直连": "全部直接访问"}
        self.mode.setMinimumWidth(185)
        self.mode.setAccessibleName("运行模式")
        self.mode.currentTextChanged.connect(self.change_mode)
        self.fallback = combo(rt.ACTIONS[:2], self.c["fallback"])
        self.fallback.aliases = {"直连": "直接访问", "上游": "跟随默认线路"}
        self.fallback.setMinimumWidth(148)
        self.fallback.setAccessibleName("未匹配规则时")
        self.fallback.currentTextChanged.connect(self.change_fallback)
        self.upstatus = label("", "green")
        g.addLayout(
            row(
                label("运行模式"),
                self.mode,
                label("未匹配规则时"),
                self.fallback,
                None,
                self.upstatus,
            )
        )
        self.activebox = combo([])
        self.activebox.setAccessibleName("默认线路")
        self.activebox.setPlaceholderText("请添加线路")
        self.activebox.currentTextChanged.connect(self.activate_route)
        self.activebox.setMinimumWidth(185)
        self.activebox.setMaximumWidth(280)
        g.addLayout(
            row(
                label("默认线路"),
                self.activebox,
                None,
                btn("管理线路  →", lambda: self.page(4)),
            )
        )
        self.explain = label("", "note", True)
        g.addWidget(self.explain)
        self.explanation()
        counts = box(True, gap=12)
        l.addLayout(counts)
        self.nums = []
        for t, tint, accent in zip(
            ["累计直连成功", "累计代理 / 网卡成功", "累计规则拒绝", "累计连接失败"],
            ["#0F8F7F", "#4B79D1", "#B78437", "#C95766"],
            ["direct", "routed", "rejected", "failed"],
        ):
            idx = len(self.nums) + 1
            metric = btn("", lambda idx=idx: self.show_records(idx), "metric")
            metric.setProperty("accent", accent)
            metric.setMinimumWidth(135)
            metric.setAccessibleName(t + "，查看记录")
            metric.setToolTip("查看" + t + "的记录")
            k = box(margin=14, gap=3)
            metric.setLayout(k)
            k.addLayout(row(label(t, "note"), None, label("→", "note")))
            num = label("0", "big")
            num.setStyleSheet("color:" + tint)
            k.addWidget(num)
            for child in metric.findChildren(QLabel):
                child.setAttribute(Qt.WA_TransparentForMouseEvents)
            counts.addWidget(metric, 1)
            self.nums.append(num)
        self.last_fail = btn("", lambda: self.show_records(4), "lastFail")
        self.last_fail.setMinimumWidth(0)
        self.last_fail.setSizePolicy(
            self.last_fail.sizePolicy().Policy.Ignored,
            self.last_fail.sizePolicy().Policy.Fixed,
        )
        self.last_fail.hide()
        l.addWidget(self.last_fail)
        c = card(l, 1)
        c.addLayout(
            row(
                label("最近连接", "h2"),
                None,
                btn("查看全部  →", lambda: self.show_records(0)),
            )
        )
        self.recent_layout = c
        self.recent = table(
            [("时间", 90), ("来源", 165), ("目标", 0), ("线路", 116), ("结果", 145)]
        )
        self.recent.setMinimumHeight(38)
        self.empty = label(
            "暂无请求。可先在「线路诊断」测试本机入口，无需改变系统设置。", "note", True
        )
        c.addWidget(self.empty)
        c.addWidget(self.recent, 1)
        self.recent.cellDoubleClicked.connect(
            lambda i, j: self.show_detail(self.recent, i)
        )

    def rules_page(self):
        l = self.pane(
            "分流规则",
            "自上而下，首条命中生效。内网保护优先。新增规则置顶，修改仅影响后续连接。",
        )
        c = card(l, 1)
        self.search = line("搜索域名、程序名或线路")
        self.search.textChanged.connect(self.refresh_rules)
        self.filter = combo(["全部类型"] + rt.LABELS)
        self.filter.currentTextChanged.connect(self.refresh_rules)
        c.addLayout(
            row(
                self.search,
                self.filter,
                btn("＋  新增规则", lambda: self.edit(True), "main"),
            )
        )
        self.rules = table(
            [
                ("优先级", 80),
                ("状态", 80),
                ("类型", 105),
                ("匹配内容", 0),
                ("线路", 150),
            ]
        )
        self.rules.cellDoubleClicked.connect(lambda *_: self.edit(False))
        c.addWidget(self.rules, 1)
        self.total = label("", "note")
        c.addLayout(
            row(
                self.total,
                None,
                btn("上移", lambda: self.modify(-1)),
                btn("下移", lambda: self.modify(1)),
                btn("启用 / 停用", lambda: self.modify(0)),
                btn("编辑", lambda: self.edit(False)),
                btn("删除", lambda: self.modify(2)),
            )
        )

    def logs_page(self):
        l = self.pane(
            "连接记录",
            "记录持续保存到本机历史数据库。清空只隐藏当前明细，历史仍可在“全部历史”中查看；双击一行查看完整信息和原始错误。",
        )
        c = card(l, 1)
        self.logsearch = line("搜索目标、进程、规则、地区或错误")
        self.logsearch.textChanged.connect(self._log_search_changed)
        self.logging = QCheckBox("记录明细")
        self.logging.setToolTip("关闭后暂停写入新的连接明细和统计，不会清空已有记录。")
        self.logging.setChecked(self.c["log"])
        self.logging.clicked.connect(self.log_change)
        self.result_filter = combo(info.FILTERS)
        self.result_filter.currentIndexChanged.connect(self._result_filter_changed)
        c.addLayout(
            row(
                self.result_filter,
                self.logsearch,
                self.logging,
                btn("清空当前显示", self.clear),
            )
        )
        self.log_scope = combo(["清空显示之后", "全部历史"])
        self.log_scope.setAccessibleName("明细显示范围")
        self.log_scope.setToolTip("清空只推进显示边界；切换到“全部历史”可查看被隐藏的记录。")
        self.log_scope.currentIndexChanged.connect(self._log_scope_changed)
        c.addLayout(
            row(
                self.log_scope,
                None,
                btn("清除筛选", self.clear_log_filters),
            )
        )
        self.log_filter_note = label("", "note", True)
        self.log_filter_note.hide()
        c.addWidget(self.log_filter_note)
        self.log_summary = label("", "note", True)
        self.more_btn = btn("加载更多", self.load_more_logs)
        self.more_btn.hide()
        c.addLayout(
            row(
                self.log_summary,
                None,
                self.more_btn,
                btn("查看详情", self.selected_detail),
                btn("加入规则", self.selected_rule, "main"),
            )
        )
        self.logs = table(
            [
                ("时间", 76),
                ("来源", 132),
                ("目标服务", 134),
                ("目标地区", 164),
                ("线路出口地区", 220),
                ("命中规则", 112),
                ("结果", 96),
                ("流量", 126),
                ("耗时", 56),
            ]
        )
        self.logs.setStyleSheet("QTableWidget{font-size:13px}")
        self.logs.setWordWrap(False)
        c.addWidget(self.logs, 1)
        self.logs.cellDoubleClicked.connect(lambda i, j: self.show_detail(self.logs, i))
        self.logs.setContextMenuPolicy(Qt.CustomContextMenu)
        self.logs.customContextMenuRequested.connect(self.log_menu)

    def tests_page(self):
        l = self.pane(
            "线路诊断",
            "规则预览不会发送请求。连通性测试会分别通过直连、所选线路和本机入口访问所填站点。",
        )
        c = card(l)
        c.addWidget(label("规则预览", "h2"))
        self.host = line("域名或 IP")
        self.host.setText("chatgpt.com")
        self.app = line("进程名（选填）")
        self.dest = PortField()
        self.dest.setRange(1, 65535)
        self.dest.setValue(443)
        self.dest.setAccessibleName("目标端口")
        self.host.returnPressed.connect(self.sim)
        self.app.returnPressed.connect(self.sim)
        self.dest.lineEdit().returnPressed.connect(self.sim)
        c.addLayout(
            row(self.host, self.app, self.dest, btn("匹配规则", self.sim, "main"))
        )
        self.prediction = label("", "green", True)
        c.addWidget(self.prediction)
        self.sim()
        d = card(l)
        self.testbox = combo([])
        self.testbox.setPlaceholderText("请添加线路")
        self.testbox.setAccessibleName("对比线路")
        self.testbox.setMinimumWidth(160)
        self.testbox.setMaximumWidth(265)
        self.testbox.currentTextChanged.connect(self.clear_result)
        d.addLayout(
            row(
                label("HTTPS 连通性", "h2"),
                None,
                label("对比线路"),
                self.testbox,
                btn("管理线路", lambda: self.page(4)),
            )
        )
        self.testhost = line("仅输入域名，不含路径")
        self.testhost.setText("chatgpt.com")
        self.testhost.textChanged.connect(self.clear_result)
        self.testbtn = btn("开始对比", self.test, "main")
        self.testhost.returnPressed.connect(self.testbtn.click)
        d.addLayout(row(self.testhost, self.testbtn))
        self.out = []
        for name in ["直接连接", "所选线路", "本机入口"]:
            v = label("等待测试", "note", True)
            self.out.append(v)
            d.addLayout(row(label(name), None, v))
        d.addWidget(
            label(
                "测试访问 443 端口。收到 401、403 或 405 也代表服务有响应。入口测试使用管理器自身的进程名。",
                "note",
                True,
            )
        )
        l.addStretch()

    def profiles_page(self):
        l = self.pane(
            "线路管理",
            "保存多条本机代理或 VPN 网卡。选择“跟随默认线路”的规则会随默认设置切换，指定名称的规则固定使用该线路。",
        )
        c = card(l, 1)
        self.detected_apps = label("", "note", True)
        c.addLayout(
            row(
                label("已保存的线路", "h2"),
                None,
                btn("刷新状态", self.update_profiles),
                btn("＋  添加线路", lambda: self.profile_edit(True), "main"),
            )
        )
        c.addWidget(self.detected_apps)
        self.ptable = table(
            [
                ("默认", 70),
                ("名称", 0),
                ("接入方式", 110),
                ("地址或网卡", 0),
                ("状态", 106),
            ]
        )
        self.ptable.cellDoubleClicked.connect(lambda *_: self.profile_edit(False))
        c.addWidget(self.ptable, 1)
        c.addLayout(
            row(
                btn("设为默认", self.profile_default),
                btn("诊断此线路", self.profile_test),
                None,
                btn("编辑", lambda: self.profile_edit(False)),
                btn("移除", self.profile_remove),
            )
        )
        d = card(l)
        d.addWidget(label("选择接入方式", "h2"))
        d.addWidget(
            label(
                "本机代理    ·    在客户端确认 HTTP、混合或 SOCKS5 端口，混合端口可按 HTTP 接入。\nVPN 网卡   ·    连接后选择虚拟网卡。直连跟随 Windows 路由，可能仍经过 VPN。\n游戏加速    ·    仅接入公开的代理端口或可用网卡。专用游戏通道与 UDP 由原客户端处理。",
                "note",
                True,
            )
        )
        self.update_profiles()

    def update_profiles(self):
        self.explanation()
        self.nextcheck = 0
        self.activebox.blockSignals(True)
        self.activebox.clear()
        self.activebox.addItems([x["name"] for x in self.c["profiles"]])
        self.activebox.setCurrentText(self.c["active"])
        self.activebox.setEnabled(bool(self.c["profiles"]))
        self.activebox.blockSignals(False)
        previous = self.testbox.currentText() if getattr(self, "pending", 0) else ""
        self.testbox.clear()
        self.testbox.addItems([x["name"] for x in self.c["profiles"]])
        self.testbox.setCurrentText(previous or self.c["active"])
        self.testbtn.setEnabled(
            bool(self.c["profiles"]) and not getattr(self, "pending", 0)
        )
        self.testbox.setEnabled(not getattr(self, "pending", 0))
        i = self.ptable.currentRow()
        rows = []
        for r in self.c["profiles"]:
            rows.append(
                (
                    "●" if r["name"] == self.c["active"] else "",
                    r["name"],
                    r["kind"],
                    routes.display(r),
                    routes.status(r),
                )
            )
        fill(self.ptable, rows)
        if rows:
            self.ptable.selectRow(min(max(0, i), len(rows) - 1))
        try:
            found = routes.running()
            self.detected_apps.setText(
                (
                    "进程线索    "
                    + "   ·   ".join(list(found)[:4])
                    + "   （请核对实际接入方式）"
                )
                if found
                else "未发现已知客户端进程。可手动添加代理或选择网卡。"
            )
        except OSError:
            self.detected_apps.setText("可手动添加线路")

    def profile_index(self):
        i = self.ptable.currentRow()
        if i < 0:
            self.message("请先添加或选择一条线路。")
        return i

    def profile_test(self):
        i = self.profile_index()
        if i < 0:
            return
        if getattr(self, "pending", 0):
            return self.message("请等待当前测试结束")
        self.testbox.setCurrentText(self.c["profiles"][i]["name"])
        self.page(3)

    def activate_route(self, name):
        if not name or name == self.c["active"]:
            return
        self.commit(active=name)
        self.update_profiles()
        self.tick()

    def profile_default(self):
        i = self.profile_index()
        if i >= 0:
            self.activate_route(self.c["profiles"][i]["name"])

    def profile_edit(self, new):
        rows = copy.deepcopy(self.c["profiles"])
        i = len(rows) if new else self.profile_index()
        if i < 0:
            return
        dlg = ProfileDialog(self, None if new else rows[i])
        if dlg.exec() != QDialog.Accepted:
            return
        r = dlg.entry
        rules = copy.deepcopy(self.c["rules"])
        active = self.c["active"]
        if new:
            rows.append(r)
            if not active:
                active = r["name"]
        else:
            old = rows[i]["name"]
            if active == old:
                active = r["name"]
            for rule in rules:
                if rule["action"] == old:
                    rule["action"] = r["name"]
            rows[i] = r
        if self.commit(profiles=rows, active=active, rules=rules):
            self.update_profiles()
            self.ptable.selectRow(i)
            self.refresh_rules()
            self.tick()

    def profile_remove(self):
        i = self.profile_index()
        if i < 0:
            return
        rows = self.c["profiles"].copy()
        old = rows.pop(i)["name"]
        if any(r["action"] == old for r in self.c["rules"]):
            return self.message("有规则固定使用这条线路，请先修改相关规则。")
        if self.c["active"] == old and rows:
            return self.message("请先设定其他默认线路。")
        if not self.ask(
            "移除 "
            + old
            + "？"
            + ("没有可用线路时，发往上游的请求会失败。" if not rows else "")
        ):
            return
        if self.commit(profiles=rows, active=self.c["active"] if rows else ""):
            self.update_profiles()
            self.tick()

    def settings_page(self):
        l = self.pane(
            "接入与设置",
            "管理系统代理、WinHTTP、联网状态与账户登录服务，以及本机入口与配置。系统级操作需要管理员权限时会先请求确认。",
        )
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        bl = box(margin=0, gap=14)
        body.setLayout(bl)
        syscard = card(bl)
        syscard.addWidget(label("系统代理与 WinHTTP", "h2"))
        self.set_sysinfo = label("", "note", True)
        self.set_sysbtn = btn("", self.toggle_system)
        syscard.addLayout(row(self.set_sysinfo, None, self.set_sysbtn))
        self.set_whinfo = label("", "note", True)
        self.set_whreset = btn("重置为直连", self.reset_winhttp)
        self.set_whbtn = btn("", self.toggle_winhttp)
        syscard.addLayout(row(self.set_whinfo, None, self.set_whreset, self.set_whbtn))
        syscard.addWidget(
            label(
                "系统代理是当前用户的 WinINet 设置，浏览器等桌面程序使用它；WinHTTP 是机器级设置，Windows 服务（账户令牌、更新等）使用它。两者可分别接管和恢复。",
                "note",
                True,
            )
        )
        self.startupinfo = label("", "note", True)
        self.startupbtn = btn("", self.toggle_startup)
        syscard.addLayout(row(self.startupinfo, None, self.startupbtn))
        netcard = card(bl)
        netcard.addWidget(label("联网状态（NLA / NCSI）", "h2"))
        self.netinfo = label("", "note", True)
        netcard.addWidget(self.netinfo)
        netcard.addLayout(
            row(
                btn("重新检查", lambda: self.refresh_system_state(True)),
                btn("刷新联网状态（重启活动网卡）", self.repair_network, "main"),
                None,
            )
        )
        netcard.addWidget(
            label(
                "Windows 用 NCSI 探针判断是否有 Internet。若状态停留在 LocalNetwork，即使浏览器能上网，商店、账户登录和更新也可能报“无 Internet”。刷新会短暂断开当前物理网卡并重新探测。",
                "note",
                True,
            )
        )
        authcard = card(bl)
        authcard.addWidget(label("账户登录服务（WAM）", "h2"))
        self.authinfo = label("", "note", True)
        authcard.addWidget(self.authinfo)
        authcard.addLayout(
            row(
                btn("重启登录服务", self.restart_auth),
                None,
                btn("打开「软件走代理」  →", lambda: self.page(6)),
            )
        )
        authcard.addWidget(
            label(
                "登录服务（wlidsvc、TokenBroker）可能缓存启动时的网络设置。更改 WinHTTP 或修复联网状态后，如账户登录仍异常，可重启这两个服务；正在登录或使用微软账户的应用可能短暂中断，必要时退出后重新打开该应用。",
                "note",
                True,
            )
        )
        c = card(bl)
        c.addWidget(label("本机入口与线路", "h2"))
        self.listen = PortField()
        self.listen.setRange(1, 65535)
        self.listen.setValue(self.c["listen"])
        self.listen.setMinimumWidth(112)
        self.listen.setAccessibleName("本机入口端口")
        c.addLayout(
            row(
                label("入口端口"),
                self.listen,
                btn("应用端口", self.ports, "main"),
                None,
                btn("管理代理与 VPN", lambda: self.page(4)),
            )
        )
        self.endpoint = label("", "green")
        c.addLayout(
            row(
                self.endpoint,
                None,
                btn("复制地址", lambda: QApplication.clipboard().setText(self.url())),
            )
        )
        c.addWidget(
            label(
                "支持 HTTP 和 HTTPS CONNECT。修改入口端口会中断现有连接。上游可使用本机代理或指定网卡。",
                "note",
                True,
            )
        )
        d = card(bl)
        d.addWidget(label("按应用接入", "h2"))
        d.addWidget(
            label(
                "可以在软件代理设置中填写上面的地址，或通过下方按钮启动支持 HTTP_PROXY / HTTPS_PROXY 的应用。已运行的单实例程序需先完全退出。",
                "note",
                True,
            )
        )
        d.addLayout(
            row(
                btn("选择 EXE 并通过入口启动", self.launch),
                btn("按软件选择走代理  →", lambda: self.page(6)),
                None,
            )
        )
        d.addWidget(
            label(
                "自带代理、绕过系统设置的程序及 UDP 不受系统接入控制。Codex 已单独指定代理时会沿用原设置。",
                "note",
                True,
            )
        )
        e = card(bl)
        e.addWidget(label("配置与恢复", "h2"))
        e.addLayout(
            row(
                btn("导出配置", self.export),
                btn("导入配置", self.load),
                btn("恢复预设", self.reset),
            )
        )
        e.addWidget(
            label(
                "配置保存在 %LOCALAPPDATA%\\RouteDesk。关闭窗口最小化至托盘，右键托盘图标可彻底退出。",
                "note",
                True,
            )
        )
        self._history_settings_card(bl)
        bl.addStretch()
        sc.setWidget(body)
        l.addWidget(sc, 1)

    def _history_settings_card(self, parent):
        ds = self.data_settings
        h = card(parent)
        h.addWidget(label("历史数据与备份", "h2"))
        self.history_dbinfo = label("", "note", True)
        h.addWidget(self.history_dbinfo)
        self.backup_enabled = QCheckBox("自动备份")
        self.backup_enabled.setChecked(bool(ds["backup_enabled"]))
        self.backup_interval = PortField()
        self.backup_interval.setRange(15, 10080)
        self.backup_interval.setValue(int(ds["backup_interval_min"]))
        self.backup_interval.setFixedWidth(100)
        self.backup_interval.setAccessibleName("备份间隔分钟")
        self.backup_first = line("HH:MM")
        self.backup_first.setText(str(ds["backup_first_time"]))
        self.backup_first.setFixedWidth(98)
        self.backup_first.setAccessibleName("首次备份时刻")
        h.addLayout(
            row(
                self.backup_enabled,
                label("每隔"),
                self.backup_interval,
                label("分钟"),
                None,
                label("首次时刻"),
                self.backup_first,
            )
        )
        self.backup_dir = line("备份目录")
        self.backup_dir.setText(str(resolve_backup_dir(ds, win.HOME)))
        h.addLayout(
            row(
                label("备份目录"),
                self.backup_dir,
                btn("选择目录", self.pick_backup_dir),
                btn("打开目录", self.open_backup_dir),
            )
        )
        self.backup_keep = PortField()
        self.backup_keep.setRange(0, 100000)
        self.backup_keep.setValue(int(ds["backup_keep"]))
        self.backup_keep.setFixedWidth(110)
        self.backup_keep.setAccessibleName("备份保留份数")
        h.addLayout(
            row(
                label("保留份数"),
                self.backup_keep,
                label("0=全部保留"),
                None,
                btn("立即备份", self.backup_now),
                btn("恢复备份", self.restore_from_backup),
            )
        )
        self.egress_enabled = QCheckBox("自动探测线路出口")
        self.egress_enabled.setChecked(bool(ds["egress_enabled"]))
        self.egress_interval = PortField()
        self.egress_interval.setRange(10, 1440)
        self.egress_interval.setValue(int(ds["egress_interval_min"]))
        self.egress_interval.setFixedWidth(100)
        self.egress_interval.setAccessibleName("出口探测间隔分钟")
        h.addLayout(
            row(
                self.egress_enabled,
                label("每"),
                self.egress_interval,
                label("分钟探测"),
                None,
                btn("立即探测", self.probe_egress_now),
            )
        )
        h.addWidget(
            label(
                "出口探测会经直连和每条已保存线路访问公共HTTPS IP回显服务，取得公网出口IP并用离线地区库定位。结果按线路和最近探测时间显示，不代表每条连接的实时出口；可关闭自动探测。",
                "note",
                True,
            )
        )
        h.addWidget(
            label(
                "地区数据：IP Geolocation by DB-IP（https://db-ip.com），DB-IP Lite采用CC BY 4.0许可。",
                "note",
                True,
            )
        )
        h.addLayout(
            row(
                btn("保存历史与备份设置", self.save_history_options, "main"),
                None,
            )
        )
        self.backup_status = label("", "note", True)
        h.addWidget(self.backup_status)
        self.history_settings_msg = label("", "warn", True)
        h.addWidget(self.history_settings_msg)
        h.addWidget(
            label(
                "自动备份在程序运行或驻留托盘时执行，按设定的首次时刻和间隔循环；电脑睡眠跨过计划点后，如果数据有变化只补做一次。备份是完整快照，默认全部保留；设置正数保留份数时只清理本程序生成且校验通过的旧快照。",
                "note",
                True,
            )
        )

    def refresh_backup_status(self):
        if not hasattr(self, "backup_status") or not getattr(self, "history", None):
            return
        try:
            totals = self.history.totals()
            lo, hi = self.history.time_bounds()
            size = 0
            for name in ("history.db", "history.db-wal", "history.db-shm"):
                file = win.HOME / name
                if file.exists():
                    size += file.stat().st_size
            span = ""
            if lo and hi:
                span = " · %s 至 %s" % (
                    time.strftime("%Y-%m-%d %H:%M", time.localtime(lo / 1000.0)),
                    time.strftime("%Y-%m-%d %H:%M", time.localtime(hi / 1000.0)),
                )
            self.history_dbinfo.setText(
                "历史库：%s 条连接 · %.1f MB · %s%s"
                % ("{:,}".format(int(totals.get("total", 0))), size / (1024 * 1024),
                   win.HOME / "history.db", span)
            )
        except Exception as exc:
            self.history_dbinfo.setText("历史库状态读取失败：" + str(exc))
        service = getattr(self, "backup_service", None)
        if service is None:
            self.backup_status.setText("")
            return
        next_text = "未安排"
        if service.next_at:
            next_text = time.strftime(
                "%m-%d %H:%M", time.localtime(service.next_at / 1000.0)
            )
        last_text = "尚未在本进程内完成备份"
        if service.last_result is not None:
            if service.last_ok:
                created = service.last_result.get("created_at")
                stamp = (
                    time.strftime("%H:%M:%S", time.localtime(int(created) / 1000.0))
                    if created
                    else time.strftime("%H:%M:%S")
                )
                last_text = "上次备份：%s 成功" % stamp
            else:
                last_text = "上次备份失败：" + (service.last_error or "未知原因")
        text = "自动备份%s · 下次计划 %s · %s" % (
            "开启" if service.settings.get("backup_enabled") else "关闭",
            next_text,
            last_text,
        )
        self.backup_status.setText(text)
        if self.data_settings_error and not self.history_settings_msg.text():
            self.history_settings_msg.setText(
                "数据设置读取失败，已使用默认值：" + self.data_settings_error
            )

    def save_history_options(self):
        ds = dict(self.data_settings)
        ds.update(
            {
                "backup_enabled": self.backup_enabled.isChecked(),
                "backup_interval_min": self.backup_interval.value(),
                "backup_first_time": self.backup_first.text().strip(),
                "backup_dir": self.backup_dir.text().strip(),
                "backup_keep": self.backup_keep.value(),
                "egress_enabled": self.egress_enabled.isChecked(),
                "egress_interval_min": self.egress_interval.value(),
            }
        )
        try:
            normalized = normalize_history_settings(ds)
            save_history_settings(win.HOME / "history.json", normalized)
        except Exception as exc:
            self.history_settings_msg.setText(str(exc))
            return False
        old = self.data_settings
        self.data_settings = normalized
        self.data_settings_error = ""
        if getattr(self, "backup_service", None) is not None:
            self.backup_service.reschedule(normalized)
        if getattr(self, "egress_service", None) is not None:
            if bool(normalized["egress_enabled"]) != bool(old.get("egress_enabled", True)):
                self.egress_service.set_enabled(bool(normalized["egress_enabled"]))
            if normalized["egress_interval_min"] != old.get("egress_interval_min"):
                self.egress_service.set_interval(normalized["egress_interval_min"])
        self.backup_dir.setText(str(resolve_backup_dir(normalized, win.HOME)))
        self.history_settings_msg.setText("已保存历史与备份设置。")
        if getattr(self, "history", None) is not None:
            self.history.audit(
                "settings_changed",
                backup_enabled=normalized["backup_enabled"],
                backup_interval_min=normalized["backup_interval_min"],
                backup_first_time=normalized["backup_first_time"],
                egress_enabled=normalized["egress_enabled"],
                egress_interval_min=normalized["egress_interval_min"],
            )
        self.refresh_backup_status()
        return True

    def pick_backup_dir(self):
        start = self.backup_dir.text().strip() or str(resolve_backup_dir(self.data_settings, win.HOME))
        folder = QFileDialog.getExistingDirectory(self, "选择备份目录", start)
        if folder:
            self.backup_dir.setText(folder)

    def open_backup_dir(self):
        folder = resolve_backup_dir(
            dict(self.data_settings, backup_dir=self.backup_dir.text().strip()), win.HOME
        )
        try:
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(str(folder))
        except Exception as exc:
            self.message("无法打开备份目录：" + str(exc))

    def backup_now(self):
        if not self.save_history_options():
            return
        self.backup_status.setText("正在生成历史备份…")

        def task():
            try:
                self.backup_service.run_now()
            finally:
                self.history_changed.emit()

        self._manual_backup_thread = threading.Thread(
            target=task, name="RouteDesk-ManualBackup", daemon=True
        )
        self._manual_backup_thread.start()

    def probe_egress_now(self):
        if not self.save_history_options():
            return
        if getattr(self, "egress_service", None) is not None:
            self.egress_service.refresh_now()
            self.history_settings_msg.setText("已安排立即探测线路出口，结果会随线路快照更新。")

    def restore_from_backup(self):
        folder = resolve_backup_dir(self.data_settings, win.HOME)
        file, _ = QFileDialog.getOpenFileName(
            self, "恢复历史备份", str(folder), "RouteDesk历史备份 (*.rdbak)"
        )
        if not file:
            return
        try:
            manifest = verify_backup(file)
        except BackupError as exc:
            return self.message("无法恢复：" + str(exc))
        try:
            when = time.strftime(
                "%Y-%m-%d %H:%M:%S",
                time.localtime(int(manifest.get("created_at", 0)) / 1000.0),
            )
        except (ValueError, OSError, OverflowError):
            when = str(manifest.get("created_at", ""))
        if not self.ask(
            "恢复历史备份？\n\n备份时间：%s\n连接条数：%s\n\n"
            "当前历史会先做一份安全快照；恢复会把连接明细、地区数据和清空显示边界带回到该备份时刻，"
            "备份之后的记录不在恢复结果中。线路规则和系统代理设置不会改变。"
            % (when, manifest.get("event_count", 0))
        ):
            return
        if not self.save_history_options():
            return
        self._restore_history_file(file)

    def _restore_history_file(self, file):
        was_running = bool(self.router)
        error = ""
        message = ""
        try:
            if hasattr(self, "stats_panel"):
                self.stats_panel.prepare_restore()
            self._stop_history_workers()
            if self._manual_backup_thread and self._manual_backup_thread.is_alive():
                self._manual_backup_thread.join(5.0)
            if getattr(self, "router", None):
                try:
                    self.router.stop()
                except Exception:
                    pass
                self.router = None
            if getattr(self, "history", None):
                try:
                    self.history.drain(3.0)
                except Exception:
                    pass
                try:
                    self.history.close()
                except Exception:
                    pass
            if getattr(self, "geo_locator", None) is not None:
                try:
                    self.geo_locator.close()
                except Exception:
                    pass
                self.geo_locator = None
            backup_dir = resolve_backup_dir(self.data_settings, win.HOME)
            result = restore_backup(
                file, win.HOME / "history.db", backup_dir=backup_dir
            )
            message = (
                "历史记录已恢复。\n恢复前的安全快照：%s"
                % (result.get("safety_backup") or "无")
            )
        except Exception as exc:
            error = str(exc)
        finally:
            try:
                self._start_history_services()
            except Exception as exc:
                self.history = None
                error = (error + "；" if error else "") + "重新打开历史数据库失败：" + str(exc)
            if getattr(self, "history", None) is not None:
                self._start_history_workers()
                if hasattr(self, "stats_panel"):
                    self.stats_panel.store = self.history
                self.history_dirty = True
                if was_running:
                    self.start()
                self.log_limit = 500
                self.refresh_overview_history()
                self.draw_logs()
                if hasattr(self, "stats_panel"):
                    self.stats_panel.resume_after_restore()
        if error:
            self.message("恢复失败：" + error)
        elif message:
            self.message(message)

    def software_page(self):
        l = self.pane(
            "软件走代理",
            "选择需要走默认线路的软件。RouteDesk 会为它添加软件规则；UWP 应用同时允许访问本机入口。只对已经到达本机入口的请求生效。",
        )
        st = card(l)
        self.sw_sysinfo = label("", "note", True)
        self.sw_sysbtn = btn("", self.toggle_system)
        st.addLayout(row(self.sw_sysinfo, None, self.sw_sysbtn))
        self.sw_whinfo = label("", "note", True)
        self.sw_whreset = btn("重置为直连", self.reset_winhttp)
        self.sw_whbtn = btn("", self.toggle_winhttp)
        st.addLayout(row(self.sw_whinfo, None, self.sw_whreset, self.sw_whbtn))
        st.addWidget(
            label(
                "「走代理」添加“上游（跟随默认线路）”规则。UWP 应用还会执行 CheckNetIsolation 回环豁免；账户令牌、Windows 更新等服务使用 WinHTTP，不受软件规则控制。",
                "note",
                True,
            )
        )
        st.addLayout(
            row(
                label(
                    "联网状态、登录服务、WinHTTP 等系统级问题，请到「接入与设置 → 系统接入与修复」检查。",
                    "note",
                    True,
                ),
                None,
                btn("系统接入与修复  →", lambda: self.page(5)),
            )
        )
        c = card(l, 1)
        self.sw_search = line("搜索软件、进程或包族名，例如 Store")
        self.sw_search.textChanged.connect(self.refresh_software)
        self.sw_filter = combo(["全部软件", "UWP 应用", "桌面软件", "已走代理"])
        self.sw_filter.currentTextChanged.connect(self.refresh_software)
        c.addLayout(
            row(
                self.sw_search,
                self.sw_filter,
                btn("刷新列表", self.sw_reload),
                btn("手动选择 EXE", self.sw_browse),
            )
        )
        self.sw_status = label("", "note", True)
        c.addWidget(self.sw_status)
        self.sw_table = table(
            [
                ("软件", 180),
                ("类型", 86),
                ("进程 / 包族", 0),
                ("状态", 190),
                ("操作", 285),
            ]
        )
        self.sw_table.verticalHeader().setDefaultSectionSize(52)
        self.sw_table.setSelectionMode(QAbstractItemView.NoSelection)
        c.addWidget(self.sw_table, 1)

    def sw_sync(self):
        try:
            self.sw_running = sw.running_apps()
        except Exception:
            self.sw_running = []
        try:
            self.sw_loop = win.loopback_names()
            self.sw_loop_error = ""
        except Exception as e:
            self.sw_loop = set()
            self.sw_loop_error = str(e)

    def sw_exes(self, app):
        if app.get("kind") == "uwp":
            return list(app.get("exes") or [])
        return [app.get("exe", "")]

    def sw_entry(self, managed, app):
        kind = app.get("kind")
        key = (app.get("exe") or app.get("family") or "").casefold()
        for item in managed:
            if (
                item.get("kind") == kind
                and (item.get("exe") or item.get("family") or "").casefold() == key
            ):
                return item
        return None

    def sw_rule_summary(self, exes):
        names = {x.casefold() for x in exes if x}
        found = {}
        for r in self.c["rules"]:
            if (
                r.get("kind") == "软件"
                and r.get("value", "").casefold() in names
                and r.get("enabled", True)
            ):
                found.setdefault(r["value"].casefold(), r["action"])
        if not found:
            return "未设软件规则"
        if len(found) < len(names):
            return "部分进程有规则（%s/%s）" % (len(found), len(names))
        acts = set(found.values())
        if acts == {"上游"}:
            return "走默认线路"
        if acts == {"直连"}:
            return "规则：直接访问"
        if acts == {"拒绝"}:
            return "规则：拒绝"
        if len(acts) == 1:
            return "走 " + next(iter(acts))
        return "已有软件规则"

    def sw_is_proxy(self, exes):
        state = self.sw_rule_summary(exes)
        return state == "走默认线路" or (
            state.startswith("走 ") and state not in ("走 直连", "走 拒绝")
        )

    def open_software(self):
        self.sw_sync()
        self.refresh_software()
        self.ensure_uwp()

    def sw_reload(self):
        self.sw_loaded = False
        self.sw_uwp = []
        self.sw_error = ""
        self.sw_sync()
        self.refresh_software()
        self.ensure_uwp()

    def ensure_uwp(self):
        if self.sw_loaded or self.sw_loading or "--self-test" in sys.argv:
            return
        self.sw_loading = True
        self.sw_error = ""

        def work():
            try:
                data = sw.uwp_apps()
            except Exception as e:
                data = {"error": str(e)}
            try:
                self.uwp_ready.emit(data)
            except RuntimeError:
                pass

        threading.Thread(target=work, daemon=True).start()

    def got_uwp(self, data):
        self.sw_loading = False
        self.sw_loaded = True
        if isinstance(data, dict):
            self.sw_uwp = []
            self.sw_error = str(data.get("error", "读取 UWP 应用失败"))
        else:
            self.sw_uwp = data
            self.sw_error = ""
        if self.stack.currentIndex() == 6:
            self.refresh_software()

    def refresh_software(self, *args):
        if not hasattr(self, "sw_table"):
            return
        managed = sw.managed()
        apps = []
        seen = set()

        def add(app):
            key = (
                app.get("kind"),
                (app.get("exe") or app.get("family") or "").casefold(),
            )
            if key in seen or not key[1]:
                return
            seen.add(key)
            apps.append(app)

        for app in self.sw_running:
            add(app)
        for app in self.sw_uwp:
            add(app)
        for item in managed:
            add(item)
        for r in self.c["rules"]:
            if r.get("kind") == "软件":
                add(
                    {
                        "kind": "exe",
                        "exe": r["value"],
                        "title": Path(r["value"]).stem,
                        "path": "",
                    }
                )
        order = {"uwp": 0, "exe": 1}
        apps.sort(
            key=lambda a: (
                0 if self.sw_entry(managed, a) else 1,
                order.get(a.get("kind"), 2),
                a.get("title", "").casefold(),
            )
        )
        q = self.sw_search.text().strip().casefold()
        flt = self.sw_filter.currentText()
        rows = []
        for app in apps:
            exes = self.sw_exes(app)
            summary = self.sw_rule_summary(exes)
            entry = self.sw_entry(managed, app)
            uwp = app.get("kind") == "uwp"
            exempt = uwp and app.get("family", "").casefold() in self.sw_loop
            status = summary
            if uwp:
                status += " · " + ("回环已允许" if exempt else "回环未允许")
            haystack = " ".join(
                [
                    app.get("title", ""),
                    app.get("exe", ""),
                    app.get("family", ""),
                    " ".join(app.get("exes") or []),
                    "UWP 应用" if uwp else "桌面软件",
                    status,
                ]
            ).casefold()
            if q and q not in haystack:
                continue
            if flt == "UWP 应用" and not uwp:
                continue
            if flt == "桌面软件" and uwp:
                continue
            if flt == "已走代理" and not self.sw_is_proxy(exes):
                continue
            rows.append((app, entry, exempt, status))
        self.sw_table.setUpdatesEnabled(False)
        fill(
            self.sw_table,
            [
                [
                    app.get("title", ""),
                    "UWP 应用" if app.get("kind") == "uwp" else "桌面软件",
                    app.get("family", "")
                    if app.get("kind") == "uwp"
                    else app.get("exe", ""),
                    status,
                    "",
                ]
                for app, entry, exempt, status in rows
            ],
        )
        for i, (app, entry, exempt, status) in enumerate(rows):
            ident = self.sw_table.item(i, 2)
            if ident is not None:
                if app.get("kind") == "uwp":
                    ident.setToolTip(
                        "包族：" + app.get("family", "") + "\n可执行文件：" + ", ".join(self.sw_exes(app))
                    )
                else:
                    ident.setToolTip(app.get("path") or app.get("exe", ""))
            actions = QWidget()
            lay = QHBoxLayout(actions)
            lay.setContentsMargins(2, 4, 2, 4)
            lay.setSpacing(5)
            if entry:
                b1 = btn("取消走代理", lambda a=app: self.sw_cancel(a))
            else:
                b1 = btn("走代理", lambda a=app: self.sw_enable(a), "main")
            lay.addWidget(b1)
            if app.get("kind") == "uwp":
                if exempt:
                    b2 = btn("撤销回环", lambda a=app: self.sw_loop_toggle(a, True))
                else:
                    b2 = btn("允许回环", lambda a=app: self.sw_loop_toggle(a, False))
                lay.addWidget(b2)
            lay.addStretch()
            self.sw_table.setCellWidget(i, 4, actions)
        self.sw_table.setUpdatesEnabled(True)
        bits = ["显示 %s / %s 个软件" % (len(rows), len(apps))]
        if self.sw_loading:
            bits.insert(0, "正在读取 UWP 应用列表…")
        if self.sw_error:
            bits.append("UWP 列表读取失败：" + self.sw_error)
        if self.sw_loop_error:
            bits.append("回环状态读取失败：" + self.sw_loop_error)
        state = win.read()
        if not win.STATE.exists():
            bits.append("系统代理未接管：走上游的规则尚不会生效")
        elif not state["ProxyEnable"] or state["ProxyServer"] != self.url()[7:]:
            bits.append("系统代理已被外部修改：请核对后再让它走代理")
        self.sw_status.setText("　·　".join(bits))

    def sw_browse(self):
        f = QFileDialog.getOpenFileName(self, "选择要走代理的程序", "", "应用程序 (*.exe)")[0]
        if not f:
            return
        self.sw_enable(
            {
                "kind": "exe",
                "exe": Path(f).name,
                "title": Path(f).stem,
                "path": f,
            }
        )

    def open_system(self):
        self.refresh_system_state(True)
        self.tick()

    def network_internet(self):
        return any(
            p.get("IPv4Connectivity") == "Internet"
            or p.get("IPv6Connectivity") == "Internet"
            for p in self.sys_state.get("network", [])
        )

    def refresh_system_state(self, force=False):
        if not hasattr(self, "netinfo"):
            return
        now = time.monotonic()
        if not force and now < self.nextsys:
            return
        self.nextsys = now + (3 if force else 8)
        try:
            self.sys_state = win.system_state()
            self.sys_state_error = ""
        except Exception as e:
            self.sys_state_error = str(e)
        self.update_system_labels()

    def update_system_labels(self):
        if not hasattr(self, "netinfo"):
            return
        if self.sys_state_error:
            self.netinfo.setText("读取联网状态失败：" + self.sys_state_error)
            self.netinfo.setStyleSheet("color:#B45309")
            self.authinfo.setText("读取登录服务状态失败。")
            return
        nets = self.sys_state.get("network", [])
        if nets:
            details = "；".join(
                "%s（%s）：IPv4 %s / IPv6 %s"
                % (
                    p.get("InterfaceAlias", "?"),
                    p.get("Name", "?"),
                    p.get("IPv4Connectivity", "?"),
                    p.get("IPv6Connectivity", "?"),
                )
                for p in nets
            )
        else:
            details = "没有网络连接配置文件"
        if self.network_internet():
            self.netinfo.setText("● 已联网（Internet）    " + details)
            self.netinfo.setStyleSheet("color:#0F766E;font-weight:600")
        else:
            self.netinfo.setText("● 未检测到 Internet（网络位置可能停留在本地）    " + details)
            self.netinfo.setStyleSheet("color:#B45309;font-weight:600")
        names = {"Running": "运行中", "Stopped": "已停止", "StartPending": "启动中", "StopPending": "停止中"}
        states = self.sys_state.get("services", [])
        if states:
            self.authinfo.setText(
                "登录服务  ·  "
                + "    ".join(
                    "%s：%s" % (s.get("Name", "?"), names.get(s.get("Status", ""), s.get("Status", "?")))
                    for s in states
                )
            )
        else:
            self.authinfo.setText("登录服务  ·  未读取到服务状态")

    def repair_network(self):
        self.refresh_system_state(True)
        if not self.ask(
            "刷新 Windows 联网状态？\n\n将请求管理员权限，重启承载默认路由的活动物理网卡，网络会短暂断开后自动恢复。路由、代理和应用设置不会改变。\n\n当前："
            + ("Internet" if self.network_internet() else "未检测到 Internet")
        ):
            return
        try:
            win.restart_network_adapters()
        except Exception as e:
            return self.message("刷新联网状态失败。\n" + str(e))
        for _ in range(15):
            time.sleep(1)
            try:
                self.sys_state = win.system_state()
                self.sys_state_error = ""
            except Exception:
                pass
            if self.network_internet():
                break
        self.nextsys = 0
        self.update_system_labels()
        if self.network_internet():
            self.message("联网状态已恢复为 Internet。\n\n如果刚才有应用报告无网络，请完全退出后重新打开该应用。")
        else:
            self.message("网卡已重启，但 Windows 仍未检测到 Internet。\n\n请稍后点「重新检查」，或检查网线、Wi-Fi 和网络适配器状态。")
        self.tick()

    def restart_auth(self):
        if not self.ask(
            "重启 Windows 账户登录服务（wlidsvc、TokenBroker）？\n\n需要管理员确认。正在登录或使用微软账户的应用可能短暂中断，必要时退出后重新打开该应用。"
        ):
            return
        try:
            win.restart_auth_services()
        except Exception as e:
            return self.message("重启登录服务失败。\n" + str(e))
        self.nextsys = 0
        self.refresh_system_state(True)
        self.tick()
        self.message("账户登录服务已重启。\n\n如果某个应用仍在报错，请完全退出该应用后重新打开。")

    def toggle_startup(self):
        if win.startup_installed():
            if not self.ask(
                "停用登录时的失效代理清理？\n\n停用后，如果重启前没有正常退出 RouteDesk，失效的系统代理可能再次阻止联网认证。"
            ):
                return
            try:
                win.remove_startup()
            except Exception as e:
                return self.message("停用登录恢复失败。\n" + str(e))
            self.tick()
            return
        try:
            win.install_startup()
        except Exception as e:
            return self.message("启用登录恢复失败。\n" + str(e))
        self.tick()
        self.message(
            "已启用登录时自动清理失效代理。\n\n下次登录 Windows 时，RouteDesk 会在后台检查：如果发现系统代理指向已停止的本机端口，会恢复原设置或关闭代理，不会打开主窗口。"
        )

    def _sw_add_proxy_rules(self, exes):
        rules = copy.deepcopy(self.c["rules"])
        added = []
        for exe in exes:
            if (
                rules
                and rules[0].get("kind") == "软件"
                and rules[0]["value"].casefold() == exe.casefold()
                and rules[0].get("enabled", True)
                and rules[0].get("action") == "上游"
            ):
                continue
            added.append(rt.rule("软件", exe, "上游", True))
        if added:
            if not self.commit(rules=added + rules):
                raise RuntimeError("无法保存软件规则。")
            self.refresh_rules()
        return added

    def sw_enable(self, app):
        title = app.get("title") or app.get("exe") or app.get("family") or "该软件"
        if not self.router:
            return self.message("请先启动本机服务。")
        if not win.STATE.exists():
            if not self.ask(
                "要让「" + title + "」走代理，需要先接管 Windows 系统代理。\n\n现在启用系统代理并继续吗？"
            ):
                return
            try:
                win.enable(self.c["listen"])
            except Exception as e:
                return self.message("启用系统代理失败。\n" + str(e))
            self.tick()
        exes = self.sw_exes(app)
        managed = sw.managed()
        entry = self.sw_entry(managed, app)
        loop_added = False
        added_rules = []
        try:
            if app.get("kind") == "uwp" and app.get("family", "").casefold() not in self.sw_loop:
                win.loopback_add(app["family"])
                loop_added = True
            added_rules = self._sw_add_proxy_rules(exes)
            if entry is None:
                entry = {"kind": app.get("kind"), "title": title, "owned_rules": []}
                if app.get("kind") == "uwp":
                    entry["family"] = app["family"]
                    entry["exes"] = exes
                else:
                    entry["exe"] = app["exe"]
                    entry["path"] = app.get("path", "")
                managed.append(entry)
            entry["title"] = title
            entry["proxy"] = True
            if app.get("kind") == "uwp":
                entry["exes"] = exes
            entry.setdefault("owned_rules", []).extend(added_rules)
            if loop_added:
                entry["added_loopback"] = True
            sw.save_managed(managed)
        except Exception as e:
            if added_rules:
                current = copy.deepcopy(self.c["rules"])
                for rule in added_rules:
                    if rule in current:
                        current.remove(rule)
                if self.commit(rules=current):
                    self.refresh_rules()
            if loop_added:
                try:
                    win.loopback_remove(app["family"])
                except Exception:
                    pass
            return self.message("让它走代理失败。\n" + str(e))
        self.sw_sync()
        self.refresh_software()
        self.tick()

    def sw_cancel(self, app):
        managed = sw.managed()
        entry = self.sw_entry(managed, app)
        if not entry:
            return
        title = app.get("title") or entry.get("title") or "该软件"
        text = "取消「" + title + "」走代理？\n\n会移除本程序为它添加的软件规则"
        if entry.get("added_loopback"):
            text += "，并撤销回环豁免"
        if not self.ask(text + "。"):
            return
        try:
            names = win.loopback_names()
        except Exception as e:
            return self.message("读取回环状态失败，未取消走代理。\n" + str(e))
        try:
            if (
                entry.get("added_loopback")
                and entry.get("kind") == "uwp"
                and entry.get("family", "").casefold() in names
            ):
                win.loopback_remove(entry["family"])
        except Exception as e:
            return self.message("撤销回环豁免失败，未取消走代理。\n" + str(e))
        rules = copy.deepcopy(self.c["rules"])
        changed = False
        for owned in entry.get("owned_rules", []):
            if owned in rules:
                rules.remove(owned)
                changed = True
        if changed:
            if not self.commit(rules=rules):
                return
            self.refresh_rules()
        managed = sw.managed()
        kept = [
            m
            for m in managed
            if not (
                m.get("kind") == entry.get("kind")
                and (m.get("exe") or m.get("family") or "").casefold()
                == (entry.get("exe") or entry.get("family") or "").casefold()
            )
        ]
        sw.save_managed(kept)
        self.sw_sync()
        self.refresh_software()
        self.tick()

    def sw_loop_toggle(self, app, currently_exempt):
        if app.get("kind") != "uwp":
            return
        family = app["family"]
        title = app.get("title") or family
        try:
            names = win.loopback_names()
            managed = sw.managed()
            entry = self.sw_entry(managed, app)
            if currently_exempt and family.casefold() in names:
                if not self.ask(
                    "撤销「"
                    + title
                    + "」的回环豁免？\n\n撤销后该 UWP 应用将无法访问 127.0.0.1 等本机服务。"
                ):
                    return
                win.loopback_remove(family)
                if entry:
                    entry["added_loopback"] = False
                    if not entry.get("proxy"):
                        managed.remove(entry)
                    sw.save_managed(managed)
            elif not currently_exempt and family.casefold() not in names:
                win.loopback_add(family)
                if entry is None:
                    managed.append(
                        {
                            "kind": "uwp",
                            "family": family,
                            "title": title,
                            "exes": app.get("exes") or [],
                            "owned_rules": [],
                            "added_loopback": True,
                        }
                    )
                else:
                    entry["added_loopback"] = True
                sw.save_managed(managed)
        except Exception as e:
            return self.message("修改 UWP 回环豁免失败。\n" + str(e))
        self.sw_sync()
        self.refresh_software()
        self.tick()

    def glossary_page(self):
        l = self.pane(
            "术语说明",
            "各页面词语的含义，按页面分组。均为本程序的实际行为。",
        )
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        bl = box(margin=0, gap=14)
        body.setLayout(bl)
        for title, rows in GLOSSARY:
            c = card(bl)
            c.addWidget(label(title, "h2"))
            for term, text in rows:
                k = box(margin=0, gap=3)
                w = label(term)
                f = w.font()
                f.setWeight(QFont.DemiBold)
                w.setFont(f)
                k.addWidget(w)
                k.addWidget(label(text, "note", True))
                c.addLayout(k)
        sc.setWidget(body)
        l.addWidget(sc, 1)

    def url(self):
        return "http://127.0.0.1:" + str(self.c["listen"])

    def message(self, text):
        QMessageBox.information(self, "RouteDesk", str(text))

    def ask(self, text):
        return (
            QMessageBox.question(
                self, "请确认", text, QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            == QMessageBox.Yes
        )

    def show_main(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def start(self):
        if self.router:
            return
        try:
            self.router = rt.Router(
                self.c, history=self.history, exits=self.history.exit_snapshot
            )
        except Exception as e:
            self.message("启动失败，请检查端口是否占用。\n" + str(e))

    def toggle(self):
        if self.router:
            if not self.release():
                return
            self.router.stop()
            self.router = None
        else:
            self.start()
        self.tick()

    def toggle_system(self):
        if win.STATE.exists():
            return self.release()
        if not self.router:
            return
        if not self.c["profiles"] and self.c["mode"] != "全部直连":
            return self.message("请先在「线路管理」添加线路，或切换到全部直接访问。")
        if self.ask(
            "将当前 Windows 用户的手动代理改为 "
            + self.url()
            + "？\n\n使用系统代理的程序将按当前规则分流。未匹配请求默认走「"
            + self.fallback.caption(self.fallback.currentIndex())
            + "」。若其他客户端改写系统代理，管理器会提示，不会反复抢占。"
        ):
            try:
                win.enable(self.c["listen"])
            except Exception as e:
                self.message(e)
            self.tick()

    def load_winhttp(self, force=True):
        now = time.monotonic()
        if not force and now < self.nextwh:
            return
        self.nextwh = now + 4
        try:
            self.wh = win.winhttp_read()
            self.wh_error = ""
        except Exception as e:
            self.wh = None
            self.wh_error = str(e)

    def winhttp_text(self, state=None):
        state = self.wh if state is None else state
        if not state or state.get("kind") == "direct":
            return "未使用代理（直接访问）"
        return "当前代理 " + state.get("proxy", "")

    def update_winhttp(self):
        owned = win.WHSTATE.exists()
        target = "127.0.0.1:" + str(self.c["listen"])
        if self.wh_error:
            self.whinfo.setText("WinHTTP  ·  " + self.wh_error)
            self.whbtn.setText("WinHTTP 不可用")
            self.whbtn.setEnabled(False)
            self.whreset.hide()
            return
        s = self.wh or {"kind": "direct"}
        proxy = s.get("proxy", "") if s.get("kind") == "proxy" else ""
        if owned:
            try:
                own_after = win.winhttp_saved()["after"]
            except Exception:
                own_after = {"kind": "direct"}
            if proxy == own_after.get("proxy"):
                self.whinfo.setText("WinHTTP  ·  已接管，当前代理 " + proxy)
                self.whbtn.setText("恢复 WinHTTP")
                self.whbtn.setEnabled(True)
                self.whbtn.setToolTip("还原接管前的 WinHTTP 设置")
            else:
                self.whinfo.setText(
                    "WinHTTP  ·  外部已变更，当前 " + self.winhttp_text(s)
                )
                self.whbtn.setText("解除接管记录")
                self.whbtn.setEnabled(True)
                self.whbtn.setToolTip("外部设置已被改动，只清除本程序的接管记录")
            self.whreset.hide()
            return
        if proxy == target:
            self.whinfo.setText("WinHTTP  ·  已指向本机入口（未纳管）")
            self.whbtn.setText("纳管 WinHTTP")
            self.whbtn.setToolTip("把现有设置纳入管理，退出时恢复为直连")
        else:
            self.whinfo.setText("WinHTTP  ·  " + self.winhttp_text(s))
            self.whbtn.setText("接管 WinHTTP")
            self.whbtn.setToolTip("让 Windows 系统服务也使用本机入口，需要管理员确认")
        self.whbtn.setEnabled(bool(self.router))
        self.whreset.setVisible(bool(proxy))
        self.whreset.setEnabled(bool(proxy))
        self.whreset.setToolTip("执行 netsh winhttp reset proxy，恢复为直连")

    def toggle_winhttp(self):
        if win.WHSTATE.exists():
            try:
                win.winhttp_restore()
            except Exception as e:
                self.message("恢复 WinHTTP 失败。\n" + str(e))
            self.nextwh = 0
            self.tick()
            return
        if not self.router:
            return self.message("请先启动本机服务。")
        self.load_winhttp(True)
        s = self.wh
        target = "127.0.0.1:" + str(self.c["listen"])
        if self.wh_error:
            return self.message(self.wh_error)
        if s and s.get("kind") == "proxy" and s.get("proxy") == target:
            if self.ask(
                "WinHTTP 当前已指向本机入口，但不是由本程序设置。\n\n"
                "纳入管理后，退出、恢复系统代理或点击「恢复 WinHTTP」时会执行 netsh winhttp reset proxy，将它恢复为直连。\n\n是否纳管？"
            ):
                try:
                    win.winhttp_adopt(self.c["listen"])
                except Exception as e:
                    self.message("纳管 WinHTTP 失败。\n" + str(e))
        else:
            prefix = ""
            if s and s.get("kind") == "proxy":
                prefix = "当前 WinHTTP 代理是 " + s["proxy"] + "。\n\n"
            if self.ask(
                prefix
                + "让 Windows 系统服务（WinHTTP）也使用本机入口 "
                + self.url()
                + "？\n\n这会改动机器级 WinHTTP 代理，需要管理员确认。接管前的设置会被备份，退出或恢复系统代理时还原。\n\nWinHTTP 请求通常由 svchost.exe 等服务进程发起，软件规则按服务进程名匹配，不代表原应用。"
            ):
                try:
                    win.winhttp_enable(self.c["listen"])
                except Exception as e:
                    self.message("接管 WinHTTP 失败。\n" + str(e))
        self.nextwh = 0
        self.tick()

    def reset_winhttp(self):
        self.load_winhttp(True)
        if self.wh_error:
            return self.message(self.wh_error)
        s = self.wh or {"kind": "direct"}
        if s.get("kind") != "proxy":
            return self.tick()
        if not self.ask(
            "将执行 netsh winhttp reset proxy，把 WinHTTP 恢复为直连（不使用代理）。\n\n当前代理："
            + s["proxy"]
            + "\n\n是否继续？"
        ):
            return
        try:
            win.winhttp_reset()
        except Exception as e:
            self.message("重置 WinHTTP 失败。\n" + str(e))
        self.nextwh = 0
        self.tick()

    def release(self):
        ok = True
        try:
            win.restore()
        except Exception as e:
            self.message("恢复系统代理失败，请检查 Windows 代理设置。\n" + str(e))
            ok = False
        if win.WHSTATE.exists():
            try:
                win.winhttp_restore()
            except Exception as e:
                self.message("恢复 WinHTTP 失败。\n" + str(e))
                ok = False
        self.nextwh = 0
        self.tick()
        return ok

    def tick(self):
        on = bool(self.router)
        state = win.read()
        saved = win.STATE.exists()
        addr = state["ProxyServer"] if state["ProxyEnable"] else "未启用手动代理"
        mine = saved and addr == self.url()[7:]
        self.engine.setText(
            ("●  正在监听    " if on else "○  已停止    ") + self.url()[7:]
        )
        self.switch.setText("停止服务" if on else "启动服务")
        self.system.setText(
            ("恢复系统代理" if mine else "解除接管记录") if saved else "启用系统代理"
        )
        self.system.setEnabled(saved or on)
        status = "已接管" if mine else ("外部代理已变更" if saved else "未接管")
        self.railinfo.setText(
            ("●  本机服务运行中" if on else "○  本机服务停止")
            + "\nWindows  ·  "
            + status
        )
        self.sysinfo.setText(
            "Windows  ·  " + status + "      当前手动代理    " + str(addr)[:82]
        )
        self.endpoint.setText(self.url())
        self.load_winhttp(False)
        self.update_winhttp()
        if hasattr(self, "sw_sysinfo"):
            self.sw_sysinfo.setText(
                "系统代理  ·  "
                + status
                + "      当前手动代理    "
                + str(addr)[:82]
            )
            self.sw_sysbtn.setText(self.system.text())
            self.sw_sysbtn.setEnabled(self.system.isEnabled())
            self.sw_whinfo.setText(self.whinfo.text())
            self.sw_whbtn.setText(self.whbtn.text())
            self.sw_whbtn.setEnabled(self.whbtn.isEnabled())
            self.sw_whreset.setVisible(not self.whreset.isHidden())
            self.sw_whreset.setEnabled(self.whreset.isEnabled())
        if hasattr(self, "set_sysinfo"):
            self.set_sysinfo.setText(
                "系统代理  ·  "
                + status
                + "      当前手动代理    "
                + str(addr)[:82]
            )
            self.set_sysbtn.setText(self.system.text())
            self.set_sysbtn.setEnabled(self.system.isEnabled())
            self.set_whinfo.setText(self.whinfo.text())
            self.set_whbtn.setText(self.whbtn.text())
            self.set_whbtn.setEnabled(self.whbtn.isEnabled())
            self.set_whreset.setVisible(not self.whreset.isHidden())
            self.set_whreset.setEnabled(self.whreset.isEnabled())
            try:
                login_recovery = win.startup_installed()
            except Exception:
                login_recovery = False
            self.startupinfo.setText(
                "登录恢复  ·  "
                + (
                    "已启用：登录 Windows 时后台清理指向已停止本机端口的系统代理"
                    if login_recovery
                    else "未启用：异常重启后失效的本机代理可能阻止联网认证"
                )
            )
            self.startupbtn.setText("停用登录恢复" if login_recovery else "启用登录恢复")
        if (
            hasattr(self, "netinfo")
            and self.stack.currentIndex() == 5
            and time.monotonic() >= self.nextsys
        ):
            self.refresh_system_state(False)
        current = next(
            (x for x in self.c["profiles"] if x["name"] == self.c["active"]), None
        )
        if time.monotonic() > self.nextcheck:
            self.nextcheck = time.monotonic() + 15
            self.health = routes.status(current)
        color = "#0F766E" if self.health in ("端口可达", "网卡在线") else "#B45309"
        txt = "●  " + self.health + ("  ·  " + current["kind"] if current else "")
        self.upstatus.setText(txt)
        self.upstatus.setStyleSheet("color:" + color)
        if self.router and self.router.fileno() < 0:
            self.release_dead()
        if self.history_dirty:
            self.history_dirty = False
            self.refresh_overview_history()
            self.draw_logs()
            if hasattr(self, "stats_panel"):
                self.stats_panel.mark_dirty()
        if self.stack.currentIndex() == 5 and hasattr(self, "refresh_backup_status"):
            self.refresh_backup_status()

    def release_dead(self):
        self.router = None
        self.release()

    def commit(self, **kwargs):
        try:
            new = rt.check({**self.c, **kwargs})
            rt.save(win.CONF, new)
        except Exception as e:
            self.message(e)
            return False
        self.c = new
        if self.router:
            self.router.c = new
        if getattr(self, "egress_service", None) is not None:
            self.egress_service.set_routes(new["profiles"])
        return True

    def explanation(self):
        i = rt.MODES.index(self.c["mode"])
        self.explain.setText(
            [
                "按规则顺序匹配，第一条生效。",
                "先匹配规则，再让常用期刊网站直连。机构授权仍取决于当前网络。",
                "先匹配规则，再将 PyPI、npm、Docker 等开发资源送至默认线路。",
                "除本机和内网保护外，忽略所有规则，包括拒绝规则。",
                "除本机和内网保护外，忽略所有规则，包括拒绝规则。",
            ][i]
        )
        self.fallback.setEnabled(i < 3)
        if i < 3:
            dest = (
                "直接访问"
                if self.c["fallback"] == "直连"
                else "使用 " + (self.c["active"] or "默认线路（未配置）")
            )
            self.explain.setText(self.explain.text() + " 未命中时" + dest + "。")

    def change_fallback(self, v):
        if not self.commit(fallback=v):
            self.fallback.blockSignals(True)
            self.fallback.setCurrentText(self.c["fallback"])
            self.fallback.blockSignals(False)
        self.explanation()

    def change_mode(self, v):
        if not self.commit(mode=v):
            self.mode.blockSignals(True)
            self.mode.setCurrentText(self.c["mode"])
            self.mode.blockSignals(False)
        self.explanation()

    def refresh_rules(self, *args):
        q = self.search.text().strip().lower()
        k = self.filter.currentText()
        self.indices = [
            i
            for i, r in enumerate(self.c["rules"])
            if (k == "全部类型" or r["kind"] == k)
            and q
            in (
                str(r).lower()
                + {"直连": "直接访问", "上游": "跟随默认线路"}.get(r["action"], "")
            )
        ]
        rows = []
        for i in self.indices:
            r = self.c["rules"][i]
            rows.append(
                (
                    i + 1,
                    "启用" if r["enabled"] else "停用",
                    r["kind"],
                    r["value"],
                    {"上游": "跟随默认线路", "直连": "直接访问"}.get(
                        r["action"], r["action"]
                    ),
                )
            )
        fill(self.rules, rows)
        self.total.setText(f"显示 {len(rows)} / {len(self.c['rules'])} 条")

    def selected(self):
        row = self.rules.currentRow()
        if row < 0 or row >= len(self.indices):
            self.message("请先选择一条规则")
            return None
        return self.indices[row]

    def edit(self, new):
        i = 0 if new else self.selected()
        if i is None:
            return
        rules = self.c["rules"].copy()
        dlg = Editor(self, rt.rule("域名", "", "上游") if new else rules[i])
        if dlg.exec() != QDialog.Accepted:
            return
        v = dlg.result_rule
        for j, r in enumerate(rules):
            if (
                (new or i != j)
                and r["kind"] == v["kind"]
                and v["value"].lower() == r["value"].lower()
            ):
                return self.message(f"相同匹配已存在于第 {j + 1} 条，请直接编辑。")
        if new:
            rules.insert(0, v)
            self.search.clear()
            self.filter.setCurrentIndex(0)
        else:
            rules[i] = v
        if self.commit(rules=rules):
            self.refresh_rules()
            self.rules.selectRow(0 if new else max(0, self.rules.currentRow()))

    def modify(self, op):
        i = self.selected()
        if i is None:
            return
        rules = copy.deepcopy(self.c["rules"])
        if op == 2:
            if not self.ask("删除规则 " + rules[i]["value"] + "？"):
                return
            rules.pop(i)
        elif op == 0:
            rules[i]["enabled"] = not rules[i]["enabled"]
        else:
            if len(self.indices) != len(rules):
                return self.message("请先清除筛选，再按完整列表排序。")
            j = i + op
            if not 0 <= j < len(rules):
                return
            rules[i], rules[j] = rules[j], rules[i]
            i = j
        if self.commit(rules=rules):
            self.refresh_rules()
            if i in self.indices:
                self.rules.selectRow(self.indices.index(i))

    def show_records(self, index):
        self.open_history_records(
            {"category": None if index == 0 else index - 1}
        )

    def open_history_records(self, filters):
        wanted = self._empty_log_filters()
        for key in wanted:
            if key in (filters or {}):
                wanted[key] = filters[key]
        self.log_filters = wanted
        self.log_limit = 500
        self.clear_notice = False
        self.logsearch.blockSignals(True)
        self.logsearch.clear()
        self.logsearch.blockSignals(False)
        category = wanted.get("category")
        self.result_filter.blockSignals(True)
        self.result_filter.setCurrentIndex(
            0 if category is None else min(4, max(0, int(category) + 1))
        )
        self.result_filter.blockSignals(False)
        self.log_scope.blockSignals(True)
        self.log_scope.setCurrentIndex(
            1 if bool((filters or {}).get("include_hidden")) else 0
        )
        self.log_scope.blockSignals(False)
        self.history_dirty = True
        self.page(2)
        self.logs.scrollToTop()
        if self.logs.rowCount():
            self.logs.selectRow(0)

    def _result_filter_changed(self, index):
        self.log_filters["category"] = None if index == 0 else index - 1
        self.log_limit = 500
        self.draw_logs()

    def _log_search_changed(self, text):
        self.log_limit = 500
        self.draw_logs()

    def _log_scope_changed(self, index):
        self.clear_notice = False
        self.log_limit = 500
        self.draw_logs()

    def clear_log_filters(self):
        self.log_filters = self._empty_log_filters()
        self.log_limit = 500
        self.logsearch.blockSignals(True)
        self.logsearch.clear()
        self.logsearch.blockSignals(False)
        self.result_filter.blockSignals(True)
        self.result_filter.setCurrentIndex(0)
        self.result_filter.blockSignals(False)
        self.draw_logs()

    def load_more_logs(self):
        self.log_limit += 500
        self.draw_logs()

    def selected_detail(self):
        self.show_detail(self.logs, self.logs.currentRow())

    def selected_rule(self):
        self.rule_from_record(self.logs, self.logs.currentRow())

    def log_menu(self, pos):
        item = self.logs.itemAt(pos)
        if not item:
            return
        row = item.row()
        m = QMenu(self)
        m.addAction("查看详情", lambda: self.show_detail(self.logs, row))
        m.addAction("加入规则", lambda: self.rule_from_record(self.logs, row))
        m.exec(self.logs.viewport().mapToGlobal(pos))

    def seed_rule(self, r):
        app = r.get("source_process") or "未识别"
        host, port = info.target_host_port(r)
        route = r.get("route_name") or ""
        try:
            ipaddress.ip_address(host)
            kind = "IP / 网段"
        except ValueError:
            kind = "域名"
        preset = {
            "域名": "",
            "软件": app if app and app != "未识别" else "",
            "IP / 网段": "",
            "端口": port,
        }
        preset[kind] = host
        names = [x["name"] for x in self.c["profiles"]]
        if route in ("直连", "拒绝"):
            action = route
        elif route in names and route != self.c["active"]:
            action = route
        else:
            action = "上游"
        return kind, preset, action

    def rule_from_record(self, table, row):
        if not 0 <= row < table.rowCount():
            return self.message("请先选择一条记录。")
        self.rule_from_event(table.item(row, 0).data(Qt.UserRole))

    def rule_from_event(self, data):
        kind, preset, action = self.seed_rule(data)
        rules = copy.deepcopy(self.c["rules"])
        names = [x["name"] for x in self.c["profiles"]]
        base = rt.validate(rt.rule(kind, preset[kind], action), names)
        existing = next(
            (
                i
                for i, x in enumerate(rules)
                if x["kind"] == base["kind"]
                and x["value"].lower() == base["value"].lower()
            ),
            None,
        )
        dlg = (
            Editor(self, base, preset)
            if existing is None
            else Editor(self, rules[existing])
        )
        if dlg.exec() != QDialog.Accepted:
            return
        v = dlg.result_rule
        for j, x in enumerate(rules):
            if (
                j != existing
                and x["kind"] == v["kind"]
                and x["value"].lower() == v["value"].lower()
            ):
                return self.message(f"相同匹配已存在于第 {j + 1} 条，请直接编辑。")
        if existing is None:
            rules.insert(0, v)
            self.search.clear()
            self.filter.setCurrentIndex(0)
            target = 0
        else:
            rules[existing] = v
            target = min(existing, len(rules) - 1)
        if self.commit(rules=rules):
            self.refresh_rules()
            self.page(1)
            self.rules.selectRow(target)

    def show_detail(self, table, row_index):
        if not 0 <= row_index < table.rowCount():
            return self.message("请先选择一条记录。")
        data = table.item(row_index, 0).data(Qt.UserRole)
        dlg = QDialog(self)
        dlg.setWindowTitle(info.FILTERS[info.category(data) + 1] + "详情")
        dlg.setMinimumWidth(510)
        dlg.setMaximumWidth(680)
        l = box(margin=22, gap=16)
        dlg.setLayout(l)
        body = label(info.details(data), "", True)
        body.setTextInteractionFlags(
            Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard
        )
        l.addWidget(body)
        l.addLayout(
            row(
                None,
                btn("加入规则", lambda: dlg.done(2)),
                btn("复制详情", lambda: QApplication.clipboard().setText(body.text())),
                btn("关闭", dlg.accept, "main"),
            )
        )
        action = dlg.exec()
        if action == 2:
            self.rule_from_event(data)

    @staticmethod
    def _format_event_time(value):
        try:
            return time.strftime("%H:%M:%S", time.localtime(float(value) / 1000.0))
        except (TypeError, ValueError, OSError):
            return "—"

    def refresh_overview_history(self):
        if not getattr(self, "history", None) or not hasattr(self, "nums"):
            return
        try:
            totals = self.history.totals()
        except Exception:
            return
        for i, label_widget in enumerate(self.nums):
            label_widget.setText(str(totals.get("categories", [0, 0, 0, 0])[i]))

    def update_failure(self):
        if not getattr(self, "history", None) or not hasattr(self, "last_fail"):
            return
        try:
            rows = self.history.query(
                {"include_hidden": False, "category": 3}, limit=1
            )
        except Exception:
            rows = []
        if not rows:
            self.last_fail.hide()
            self.last_fail.setText("")
            self.last_fail.setToolTip("")
            return
        r = rows[0]
        text = self.last_fail.fontMetrics().elidedText(
            info.summary(r), Qt.ElideMiddle, max(self.stack.width() - 290, 350)
        )
        self.last_fail.setText(
            "最近失败    " + text.replace("&", "&&") + "     查看失败  →"
        )
        self.last_fail.setToolTip(info.details(r))
        self.last_fail.show()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "recent_layout"):
            compact = self.height() < 735
            margin = 15 if compact else 26
            self.overview_layout.setContentsMargins(26, margin, 26, margin)
            self.overview_layout.setSpacing(8 if compact else 14)
            for layout in [self.options_layout, self.recent_layout]:
                v = 11 if compact else 18
                layout.setContentsMargins(18, v, 18, v)
                layout.setSpacing(7 if compact else 12)
        if hasattr(self, "last_fail"):
            self.update_failure()

    def render_events(self, table, records, compact=False):
        old = table.currentRow()
        old_data = table.item(old, 0).data(Qt.UserRole) if old >= 0 and table.item(old, 0) else None
        key = old_data.get("id") if isinstance(old_data, dict) else None
        vals = []
        for r in records:
            when = self._format_event_time(r.get("started_at"))
            if compact:
                vals.append(
                    (
                        when,
                        info.source_display(r),
                        info.target_text(r),
                        r.get("route_name") or "未知线路",
                        info.reason(r),
                    )
                )
            else:
                vals.append(
                    (
                        when,
                        info.source_display(r),
                        info.target_text(r),
                        info.target_region_text(r),
                        info.exit_region_text(r),
                        r.get("matched_rule") or "—",
                        info.reason(r),
                        "↑%s  ↓%s"
                        % (
                            format_bytes(r.get("bytes_up", 0)),
                            format_bytes(r.get("bytes_down", 0)),
                        ),
                        r.get("connect_ms") if r.get("connect_ms") is not None else "—",
                    )
                )
        fill(table, vals)
        table.setCurrentCell(-1, -1)
        keep = -1
        result_column = 4 if compact else 6
        colors = {0: "#0F8F7F", 1: "#4B79D1", 2: "#B78437", 3: "#C95766"}
        for i, r in enumerate(records):
            table.item(i, 0).setData(Qt.UserRole, r)
            if key is not None and r.get("id") == key:
                keep = i
            failed = info.category(r) == 3
            for j in range(table.columnCount()):
                item = table.item(i, j)
                if failed:
                    item.setBackground(QColor("#FFF5F4"))
                item.setToolTip(info.details(r))
            table.item(i, result_column).setForeground(
                QColor(colors[info.category(r)])
            )
        if keep >= 0:
            table.selectRow(keep)

    def _filter_description(self, filters):
        parts = []
        if filters.get("source_process"):
            parts.append("来源 " + str(filters["source_process"]))
        if filters.get("route_name"):
            parts.append("线路 " + str(filters["route_name"]))
        if filters.get("target_region"):
            parts.append("目标地区 " + str(filters["target_region"]))
        if filters.get("exit_region"):
            parts.append("线路出口地区 " + str(filters["exit_region"]))
        if filters.get("category") is not None:
            parts.append("结果 " + info.FILTERS[int(filters["category"]) + 1])
        if filters.get("from_ms") is not None and filters.get("to_ms") is not None:
            try:
                a = time.strftime(
                    "%m-%d %H:%M", time.localtime(int(filters["from_ms"]) / 1000.0)
                )
                b = time.strftime(
                    "%m-%d %H:%M", time.localtime(int(filters["to_ms"]) / 1000.0)
                )
                parts.append("时间 " + a + "–" + b)
            except (TypeError, ValueError, OSError):
                pass
        if filters.get("q"):
            parts.append("搜索“" + str(filters["q"]) + "”")
        return ("筛选：" + " · ".join(parts)) if parts else ""

    def draw_logs(self):
        if not getattr(self, "history", None) or not hasattr(self, "log_scope"):
            return
        filters = dict(self.log_filters)
        filters["q"] = self.logsearch.text().strip() or None
        filters["include_hidden"] = self.log_scope.currentIndex() == 1
        try:
            rows = self.history.query(filters, limit=self.log_limit)
            total = self.history.count(filters)
            recent = self.history.query({"include_hidden": False}, limit=6)
            all_total = int(self.history.totals().get("total", 0))
            floor = self.history.get_display_floor()
        except Exception as exc:
            self.log_summary.setText("历史记录读取失败：" + str(exc))
            self.more_btn.hide()
            return
        self.filtered = rows
        self.render_events(self.logs, rows)
        self.render_events(self.recent, recent, True)
        self.update_failure()
        index = self.result_filter.currentIndex()
        title = info.FILTERS[index]
        summary = "%s · 筛选结果 %s 条 · 当前显示 %s 条 · 历史累计 %s 条" % (
            title,
            "{:,}".format(total),
            "{:,}".format(len(rows)),
            "{:,}".format(all_total),
        )
        summary += " · 范围：" + ("全部历史" if filters["include_hidden"] else "清空显示之后")
        if not self.c["log"]:
            summary += " · 已暂停记录明细"
        if self.clear_notice:
            summary += " · 已清空当前显示，历史仍保留，可切换“全部历史”查看"
        self.log_summary.setText(summary)
        self.more_btn.setVisible(total > len(rows))
        desc = self._filter_description(filters)
        self.log_filter_note.setText(desc)
        self.log_filter_note.setVisible(bool(desc))
        self.empty.setVisible(not recent)
        if not recent:
            if not self.c["log"]:
                self.empty.setText("已暂停记录明细。已有历史仍保留，重新勾选后新连接会继续写入。")
            elif floor > 0 and all_total:
                self.empty.setText("当前显示已清空，历史记录仍保留。打开「连接记录」并切换到“全部历史”即可查看。")
            else:
                self.empty.setText("暂无已保存的连接。可先在「线路诊断」测试本机入口，无需改变系统设置。")
        else:
            self.empty.setText("")

    def clear(self):
        try:
            self.history.clear_display()
            self.history.drain(2.0)
        except Exception as exc:
            return self.message("清空当前显示失败：" + str(exc))
        self.clear_notice = True
        self.log_limit = 500
        self.log_scope.blockSignals(True)
        self.log_scope.setCurrentIndex(0)
        self.log_scope.blockSignals(False)
        self.history_dirty = True
        self.draw_logs()

    def log_change(self, v):
        if self.commit(log=bool(v)):
            self.data_settings["log"] = bool(v)
            try:
                save_history_settings(win.HOME / "history.json", self.data_settings)
            except Exception as exc:
                self.message("无法保存数据设置：" + str(exc))
            if getattr(self, "history", None):
                self.history.audit("recording_resumed" if v else "recording_paused")
            self.history_dirty = True
            self.draw_logs()
        else:
            self.logging.blockSignals(True)
            self.logging.setChecked(bool(self.c["log"]))
            self.logging.blockSignals(False)

    def sim(self):
        try:
            a, b = rt.match(
                self.c, self.host.text(), self.dest.value(), self.app.text().strip()
            )
            self.prediction.setText(
                (
                    ("默认线路 → " + (self.c["active"] or "未配置"))
                    if a == "上游"
                    else ("直接访问" if a == "直连" else a)
                )
                + "   ·   "
                + b
            )
        except Exception as e:
            self.prediction.setText(str(e))

    def clear_result(self):
        if not getattr(self, "pending", 0):
            for v in getattr(self, "out", []):
                v.setText("等待测试")

    def test(self):
        try:
            h = rt.hostnorm(self.testhost.text())
        except Exception as e:
            return self.message(e)
        try:
            target = routes.selected(self.c, self.testbox.currentText())
        except OSError as e:
            return self.message(e)
        self.testbox.setEnabled(False)
        self.testbtn.setEnabled(False)
        self.testhost.setEnabled(False)
        self.pending = 3

        def task(i, p):
            try:
                msg = rt.probe(h, p)
            except Exception as e:
                msg = str(e)
            self.tested.emit(i, msg)

        for i, p in enumerate([0, target, self.c["listen"]]):
            self.out[i].setText("测试中…")
            if i == 2 and not self.router:
                self.result(i, "入口已停止")
            else:
                threading.Thread(target=task, args=(i, p), daemon=True).start()

    def result(self, i, msg):
        self.out[i].setText(msg)
        self.pending -= 1
        if self.pending == 0:
            self.testbtn.setEnabled(bool(self.c["profiles"]))
            self.testbox.setEnabled(True)
            self.testhost.setEnabled(True)

    def apply_config(self, data):
        try:
            data = rt.check(data)
            change = data["listen"] != self.c["listen"]
            if change and (win.STATE.exists() or win.WHSTATE.exists()):
                return self.message("请先恢复系统代理和 WinHTTP，再更换本机入口。")
            old = self.router
            tmp = (
                rt.Router(data, history=self.history, exits=self.history.exit_snapshot)
                if change and old
                else None
            )
            if not self.commit(**data):
                if tmp:
                    tmp.stop()
                return
            if tmp:
                self.router = tmp
                old.stop()
            for x, k in [(self.mode, "mode"), (self.fallback, "fallback")]:
                x.blockSignals(True)
                x.setCurrentText(data[k])
                x.blockSignals(False)
            self.explanation()
            self.listen.setValue(data["listen"])
            self.update_profiles()
            old_log = bool(self.data_settings.get("log", True))
            self.logging.blockSignals(True)
            self.logging.setChecked(bool(data["log"]))
            self.logging.blockSignals(False)
            if bool(data["log"]) != old_log:
                self.data_settings["log"] = bool(data["log"])
                try:
                    save_history_settings(win.HOME / "history.json", self.data_settings)
                except Exception:
                    pass
                self.history.audit(
                    "recording_resumed" if data["log"] else "recording_paused"
                )
            self.refresh_rules()
            self.tick()
            self.message("配置已保存，新连接立即使用。")
        except Exception as e:
            self.message(e)

    def ports(self):
        self.apply_config(dict(self.c, listen=self.listen.value()))

    def export(self):
        f = QFileDialog.getSaveFileName(
            self, "导出配置", "RouteDesk.json", "配置文件 (*.json)"
        )[0]
        if f:
            try:
                rt.save(f, self.c)
            except Exception as e:
                self.message(e)

    def load(self):
        f = QFileDialog.getOpenFileName(self, "导入配置", "", "配置文件 (*.json)")[0]
        if not f:
            return
        try:
            data = rt.check(json.loads(Path(f).read_text("utf-8-sig")))
            if self.ask(
                f"替换为 {len(data['rules'])} 条规则？默认线路 {data['active']}。原设置会备份。"
            ):
                rt.save(win.HOME / "previous.json", self.c)
                self.apply_config(data)
        except Exception as e:
            self.message(e)

    def reset(self):
        if self.ask("恢复默认规则和端口？原设置备份到 previous.json。"):
            rt.save(win.HOME / "previous.json", self.c)
            self.apply_config(
                dict(
                    rt.defaults(), profiles=self.c["profiles"], active=self.c["active"]
                )
            )

    def launch(self):
        if not self.router:
            return self.message("请先启动本机服务。")
        f = QFileDialog.getOpenFileName(self, "启动指定程序", "", "应用程序 (*.exe)")[0]
        if not f:
            return
        if routes.family(Path(f).name)[0] != "其他客户端":
            return self.message("上游代理程序应独立启动。")
        env = dict(
            os.environ,
            HTTP_PROXY=self.url(),
            HTTPS_PROXY=self.url(),
            NO_PROXY="localhost,127.0.0.1,::1",
        )
        try:
            subprocess.Popen([f], cwd=str(Path(f).parent), env=env)
        except Exception as e:
            self.message(e)

    def closeEvent(self, event):
        if not self.quitting and self.tray.isSystemTrayAvailable():
            event.ignore()
            self.hide()
            self.tray.showMessage(
                "RouteDesk", "正在托盘运行，右键图标可退出并恢复代理。"
            )
        else:
            if not self.release():
                event.ignore()
                return
            self.shutdown()
            event.accept()
            QApplication.quit()

    def shutdown(self):
        if getattr(self, "_shutdown_done", False):
            return
        self._shutdown_done = True
        try:
            self.timer.stop()
        except Exception:
            pass
        try:
            self.tray.hide()
        except Exception:
            pass
        try:
            if hasattr(self, "stats_panel"):
                self.stats_panel.close_panel()
        except Exception:
            pass
        self._stop_history_workers()
        if getattr(self, "router", None):
            try:
                self.router.stop()
            except Exception:
                pass
            self.router = None
        try:
            win.restore()
        except Exception:
            pass
        try:
            win.winhttp_restore()
        except Exception:
            pass
        if getattr(self, "geo_locator", None) is not None:
            try:
                self.geo_locator.close()
            except Exception:
                pass
            self.geo_locator = None
        if getattr(self, "history", None) is not None:
            try:
                self.history.drain(3.0)
            except Exception:
                pass
            try:
                self.history.close()
            except Exception:
                pass
            self.history = None
        self._manual_backup_thread = None

    def quit(self):
        self.quitting = True
        self.close()


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setWindowIcon(QIcon(logo()))
    if "--self-test" in sys.argv:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            win.HOME = Path(tmp)
            win.CONF = win.HOME / "settings.json"
            win.STATE = win.HOME / "proxy-backup.json"
            win.WHSTATE = win.HOME / "winhttp-backup.json"
            sw.APPS = win.HOME / "software.json"
            assert isinstance(win.loopback_names(), set)
            assert win.local_proxy_endpoints(
                "http=127.0.0.1:17891;https=127.0.0.1:17891"
            ) == [("127.0.0.1", 17891), ("127.0.0.1", 17891)]
            with socket.socket() as closed:
                closed.bind(("127.0.0.1", 0))
                closed_port = closed.getsockname()[1]
            assert win._dead_local_proxy(
                {"ProxyEnable": 1, "ProxyServer": "127.0.0.1:%s" % closed_port}
            )
            assert not win._dead_local_proxy(
                {"ProxyEnable": 0, "ProxyServer": "127.0.0.1:%s" % closed_port}
            )
            assert "--recover-proxy" in win.startup_command()
            assert win.parse_winhttp(
                "Current WinHTTP proxy settings:\n\n    Direct access (no proxy server).\n"
            ) == {"kind": "direct"}
            assert win.parse_winhttp(
                "Current WinHTTP proxy settings:\n\n"
                "    Proxy Server(s) :  127.0.0.1:17891\n"
                "    Bypass List     :  localhost;127.*;[::1];<local>\n"
            ) == {
                "kind": "proxy",
                "proxy": "127.0.0.1:17891",
                "bypass": "localhost;127.*;[::1];<local>",
            }
            assert win.parse_winhttp(
                "当前的 WinHTTP 代理服务器设置:\n\n"
                "    代理服务器:  127.0.0.1:17891\n"
                "    绕过列表     :  localhost;127.*\n"
            ) == {
                "kind": "proxy",
                "proxy": "127.0.0.1:17891",
                "bypass": "localhost;127.*",
            }
            assert win.parse_winhttp(
                "当前的 WinHTTP 代理服务器设置:\r\n\r\n    直接访问(没有代理服务器)。\r\n"
            ) == {"kind": "direct"}
            assert (
                win._winhttp_proxy_args(
                    {"kind": "proxy", "proxy": "127.0.0.1:17891", "bypass": "localhost"}
                )
                == 'winhttp set proxy proxy-server="127.0.0.1:17891" bypass-list="localhost"'
            )
            conf = rt.defaults()
            with socket.socket() as sk:
                sk.bind(("127.0.0.1", 0))
                conf["listen"] = sk.getsockname()[1]
            w = Window(conf, background=False)
            w.setAttribute(Qt.WA_DontShowOnScreen)
            w.show()
            for i in range(w.stack.count()):
                w.page(i)
                app.processEvents()
            assert w.stack.count() == 9
            assert w.logs.columnCount() == 9
            headers = [w.logs.horizontalHeaderItem(i).text() for i in range(9)]
            for expected in ("目标地区", "线路出口地区", "流量"):
                assert expected in headers
            assert hasattr(w, "stats_panel")
            assert w.geo_locator.available
            assert w.geo_locator.lookup("8.8.8.8")["country_code"] == "US"
            assert w.whinfo.text() and w.whbtn.text()
            assert w.sw_table.columnCount() == 5
            assert w.netinfo.text() and w.authinfo.text()
            started = int(time.time() * 1000) - 1000
            w.history.attempt(
                "selftest-1",
                {
                    "started_at": started,
                    "source_process": "chrome.exe",
                    "source_pid": 4321,
                    "source_ip": "127.0.0.1",
                    "source_port": 52000,
                    "target_host": "github.com",
                    "target_port": 443,
                    "matched_rule": "#1 github.com",
                    "route_action": "上游",
                    "route_name": "Aurora",
                    "route_kind": "http",
                    "route_fingerprint": "selftest",
                    "outcome": "established",
                    "bytes_up": 120,
                    "bytes_down": 2048,
                    "connect_ms": 42,
                    "target_ips": ["140.82.112.4"],
                    "geo_status": "ok",
                    "geo_method": "estimated",
                    "geo_region_label": "美国·California",
                    "geo_country_code": "US",
                    "exit_status": "ok",
                    "exit_ip": "8.8.8.8",
                    "exit_region_label": "日本·Tokyo",
                    "exit_country_code": "JP",
                    "exit_probed_at": started - 60000,
                },
            )
            w.history.attempt(
                "selftest-2",
                {
                    "started_at": started + 500,
                    "source_process": "svchost.exe",
                    "source_pid": 7752,
                    "source_services": [
                        {"name": "CryptSvc", "display": "Cryptographic Services"}
                    ],
                    "target_host": "49.122.47.237",
                    "target_port": 80,
                    "matched_rule": "默认线路",
                    "route_action": "直连",
                    "route_name": "直连",
                    "route_kind": "direct",
                    "outcome": "failed",
                    "error_text": "连接超时",
                    "connect_ms": 12020,
                },
            )
            w.history.drain()
            w.history_dirty = True
            w.tick()
            app.processEvents()
            assert w.logs.rowCount() == 2
            assert any("美国" in w.logs.item(row, 3).text() for row in range(w.logs.rowCount()))
            assert any("日本" in w.logs.item(row, 4).text() for row in range(w.logs.rowCount()))
            assert any("svchost·CryptSvc" == w.logs.item(row, 1).text() for row in range(w.logs.rowCount()))
            assert w.history.totals()["total"] == 2
            w.logsearch.setText("CryptSvc")
            app.processEvents()
            assert w.logs.rowCount() == 1
            w.logsearch.clear()
            app.processEvents()
            detail_seen = []

            def close_detail():
                modal = QApplication.activeModalWidget()
                detail_seen.append(modal)
                if modal:
                    modal.accept()

            QTimer.singleShot(30, close_detail)
            w.show_detail(w.logs, 0)
            assert detail_seen and detail_seen[0] is not None
            w.clear()
            app.processEvents()
            assert w.history.count({}) == 0
            assert w.history.count({"include_hidden": True}) == 2
            assert w.history.totals()["total"] == 2
            w.log_scope.setCurrentIndex(1)
            app.processEvents()
            assert w.logs.rowCount() == 2
            for rec, want in [
                (
                    {
                        "source_process": "chrome.exe",
                        "target_host": "github.com",
                        "target_port": 443,
                        "route_name": "直连",
                    },
                    ("域名", "github.com", "直连", "chrome.exe", "443"),
                ),
                (
                    {
                        "source_process": "svchost.exe",
                        "target_host": "49.122.47.237",
                        "target_port": 80,
                        "route_name": "直连",
                    },
                    ("IP / 网段", "49.122.47.237", "直连", "svchost.exe", "80"),
                ),
            ]:
                k, p, a = w.seed_rule(rec)
                assert (k, p[k], a, p["软件"], p["端口"]) == want
            if not w.router:
                sys.exit(2)
            w.shutdown()
        return
    win.HOME.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(win.HOME / "manager.lock"))
    if not lock.tryLock(100):
        QMessageBox.information(
            None, "RouteDesk", "程序正在运行，请双击任务栏托盘图标。"
        )
        return
    try:
        try:
            win.recover_stale_proxy()
        except Exception:
            pass
        win.restore()
        try:
            win.winhttp_restore()
        except Exception:
            pass
        existing = win.CONF.exists()
        raw = json.loads(win.CONF.read_text("utf-8-sig")) if existing else rt.defaults()
        if not existing or "profiles" not in raw:
            if existing and not (win.HOME / "v1-backup.json").exists():
                rt.save(win.HOME / "v1-backup.json", raw)
            rows = routes.initial(win.read(), raw["listen"], raw.get("upstream"))
            raw.update(profiles=rows, active=rows[0]["name"] if rows else "")
            rt.save(win.CONF, rt.check(raw))
        c = rt.check(raw)
        w = Window(c)
        app.aboutToQuit.connect(w.shutdown)
        w.show()
        app.exec()
    except Exception as e:
        QMessageBox.critical(None, "启动失败", str(e) + "\n配置目录  " + str(win.HOME))
    finally:
        lock.unlock()


if __name__ == "__main__":
    main()
