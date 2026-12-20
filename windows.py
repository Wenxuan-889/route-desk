"""Per-user proxy changes, ownership checks and crash recovery."""

import base64, ctypes as ct, winreg as wr, os, sys, json, subprocess, re, locale, socket
from pathlib import Path
import psutil
import router as rt

HOME = Path(os.environ["LOCALAPPDATA"]) / "RouteDesk"
CONF = HOME / "settings.json"
STATE = HOME / "proxy-backup.json"
WHSTATE = HOME / "winhttp-backup.json"
REG = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
KEYS = ["ProxyServer", "ProxyOverride", "ProxyEnable"]
WH_BYPASS = "localhost;127.*;[::1];<local>"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "RouteDeskRecoverProxy"
PROXY_RE = re.compile(
    r"(?:^|[;\s])(?:https?=)?(?:https?://)?(127\.0\.0\.1|localhost|\[::1\]):(\d+)",
    re.I,
)


def read():
    result = {}
    with wr.OpenKey(wr.HKEY_CURRENT_USER, REG) as key:
        for name in KEYS + ["AutoConfigURL"]:
            try:
                result[name] = wr.QueryValueEx(key, name)[0]
            except FileNotFoundError:
                result[name] = None
    return result


def write(values):
    with wr.OpenKey(wr.HKEY_CURRENT_USER, REG, 0, wr.KEY_SET_VALUE) as key:
        for k in KEYS:
            if k not in values:
                continue
            v = values[k]
            if v is None:
                try:
                    wr.DeleteValue(key, k)
                except FileNotFoundError:
                    pass
            else:
                wr.SetValueEx(
                    key, k, 0, wr.REG_DWORD if k == "ProxyEnable" else wr.REG_SZ, v
                )
    for opt in (39, 37):
        ct.windll.wininet.InternetSetOptionW(None, opt, None, 0)


def saved(path=None):
    path = STATE if path is None else path
    return json.loads(Path(path).read_text("utf8"))


def restore():
    if not STATE.exists():
        return
    b = saved()
    now = read()
    if now["ProxyServer"] == b["after"]["ProxyServer"]:
        write({k: b["before"][k] for k in KEYS if now[k] == b["after"][k]})
    STATE.unlink(missing_ok=True)


def enable(port):
    if STATE.exists():
        raise RuntimeError("请先恢复上次设置")
    now = read()
    if now["AutoConfigURL"]:
        raise RuntimeError("已设置 PAC 脚本，请使用手动接入，避免冲突。")
    after = dict(
        ProxyServer=f"127.0.0.1:{port}",
        ProxyEnable=1,
        ProxyOverride=";".join(
            filter(None, [now["ProxyOverride"], "localhost;127.*;[::1];<local>"])
        ),
    )
    if now["ProxyServer"] == after["ProxyServer"]:
        raise RuntimeError("Windows 已指向此端口，无法确定原始设置")
    pid = os.getpid()
    rt.save(
        STATE,
        dict(
            before=now, after=after, pid=pid, created=psutil.Process(pid).create_time()
        ),
    )
    try:
        _spawn_guard(pid)
        write(after)
        if read()["ProxyServer"] != after["ProxyServer"]:
            raise RuntimeError("Windows 代理设置未生效")
        install_startup()
    except Exception:
        restore()
        raise


def startup_command():
    args = [sys.executable]
    if not getattr(sys, "frozen", False):
        args.append(str(Path(__file__).with_name("main.py")))
    args.append("--recover-proxy")
    return subprocess.list2cmdline(args)


def startup_installed():
    try:
        with wr.OpenKey(wr.HKEY_CURRENT_USER, RUN_KEY) as key:
            value = wr.QueryValueEx(key, RUN_NAME)[0]
        return value == startup_command()
    except (FileNotFoundError, OSError):
        return False


def install_startup():
    with wr.OpenKey(wr.HKEY_CURRENT_USER, RUN_KEY, 0, wr.KEY_SET_VALUE) as key:
        wr.SetValueEx(key, RUN_NAME, 0, wr.REG_SZ, startup_command())


def remove_startup():
    try:
        with wr.OpenKey(wr.HKEY_CURRENT_USER, RUN_KEY, 0, wr.KEY_SET_VALUE) as key:
            wr.DeleteValue(key, RUN_NAME)
    except FileNotFoundError:
        pass


def local_proxy_endpoints(proxy_server):
    result = []
    for host, port in PROXY_RE.findall(str(proxy_server or "")):
        host = host.strip("[]")
        try:
            result.append((host, int(port)))
        except ValueError:
            pass
    return result


def _proxy_port_open(host, port, timeout=0.25):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _dead_local_proxy(state):
    if not state.get("ProxyEnable"):
        return False
    endpoints = local_proxy_endpoints(state.get("ProxyServer"))
    if not endpoints:
        return False
    return not any(_proxy_port_open(host, port) for host, port in endpoints)


def _backup_owner_alive(backup):
    try:
        proc = psutil.Process(int(backup["pid"]))
        return abs(proc.create_time() - float(backup["created"])) < 0.01
    except (psutil.Error, KeyError, ValueError, TypeError, OSError):
        return False


def recover_stale_proxy():
    """Run at logon (before the UI) to remove a proxy that would block network sign-in.

    A graceful exit already restores the proxy. After a reboot the guard process is
    gone too, so this lightweight entry point restores or disables a dead loopback
    proxy. It never asks for elevation and never starts the main window.
    """
    changed = []
    if STATE.exists():
        try:
            backup = saved()
        except Exception:
            backup = None
        if backup and _backup_owner_alive(backup):
            return changed
        if backup:
            try:
                restore()
            except Exception:
                pass
        if STATE.exists():
            try:
                STATE.unlink(missing_ok=True)
            except OSError:
                pass
    state = read()
    if _dead_local_proxy(state):
        write({"ProxyEnable": 0})
        changed.append("disabled dead loopback system proxy")
    # WinHTTP is machine-wide and needs elevation. Try silently; if access is
    # denied the backup stays and the normal UI can restore it after sign-in.
    if WHSTATE.exists():
        try:
            wh_backup = winhttp_saved()
            if not _backup_owner_alive(wh_backup):
                wh_now = winhttp_read()
                if _winhttp_same(wh_now, wh_backup.get("after", {})):
                    endpoints = local_proxy_endpoints(wh_now.get("proxy"))
                    if endpoints and not any(
                        _proxy_port_open(h, p) for h, p in endpoints
                    ):
                        try:
                            r = subprocess.run(
                                ["netsh", "winhttp", "reset", "proxy"],
                                capture_output=True,
                                creationflags=subprocess.CREATE_NO_WINDOW,
                                timeout=10,
                            )
                            if r.returncode == 0:
                                WHSTATE.unlink(missing_ok=True)
                                changed.append("reset dead loopback WinHTTP proxy")
                        except Exception:
                            pass
        except Exception:
            pass
    return changed


def _spawn_guard(pid, kind="system"):
    args = [sys.executable]
    if not getattr(sys, "frozen", False):
        args.append(str(Path(__file__).with_name("main.py")))
    args += ["--guard-winhttp" if kind == "winhttp" else "--guard", str(pid)]
    subprocess.Popen(args, creationflags=subprocess.CREATE_NO_WINDOW)


def guard(pid, kind="system"):
    path = WHSTATE if kind == "winhttp" else STATE
    restore_one = winhttp_restore if kind == "winhttp" else restore
    try:
        b = saved(path)
        if b["pid"] != pid:
            return
        try:
            proc = psutil.Process(pid)
            if proc.create_time() == b["created"]:
                while path.exists() and saved(path) == b:
                    try:
                        proc.wait(timeout=3)
                        break
                    except psutil.TimeoutExpired:
                        continue
        except psutil.NoSuchProcess:
            pass
        if path.exists() and saved(path) == b:
            try:
                restore_one()
            except Exception:
                pass
    except FileNotFoundError:
        pass


# ---- WinHTTP (machine-wide proxy used by Windows services) -----------------


class _SHELLEXECUTEINFOW(ct.Structure):
    _fields_ = [
        ("cbSize", ct.c_ulong),
        ("fMask", ct.c_ulong),
        ("hwnd", ct.c_void_p),
        ("lpVerb", ct.c_wchar_p),
        ("lpFile", ct.c_wchar_p),
        ("lpParameters", ct.c_wchar_p),
        ("lpDirectory", ct.c_wchar_p),
        ("nShow", ct.c_int),
        ("hInstApp", ct.c_void_p),
        ("lpIDList", ct.c_void_p),
        ("lpClass", ct.c_wchar_p),
        ("hkeyClass", ct.c_void_p),
        ("dwHotKey", ct.c_ulong),
        ("hIcon", ct.c_void_p),
        ("hProcess", ct.c_void_p),
    ]


def _decode_console(data):
    for enc in (locale.getpreferredencoding(False), "mbcs", "utf-8"):
        try:
            return data.decode(enc)
        except (UnicodeError, LookupError):
            continue
    return data.decode("utf-8", "replace")


def parse_winhttp(text):
    """Parse localized `netsh winhttp show proxy` output (zh-CN / en-US)."""
    proxy = bypass = None
    for raw in (text or "").splitlines():
        s = raw.strip()
        m = re.match(
            r"^(?:代理服务器|Proxy Server(?:\(s\))?)\s*[:：]\s*(.+?)\s*$", s, re.I
        )
        if m:
            proxy = m.group(1).strip()
            continue
        m = re.match(r"^(?:绕过列表|Bypass List)\s*[:：]\s*(.*?)\s*$", s, re.I)
        if m:
            bypass = m.group(1).strip()
    if proxy:
        return {"kind": "proxy", "proxy": proxy, "bypass": bypass or ""}
    if re.search(r"Direct access|直接访问|no proxy server", text or "", re.I):
        return {"kind": "direct"}
    raise RuntimeError("无法识别 WinHTTP 代理设置。")


def winhttp_read():
    try:
        r = subprocess.run(
            ["netsh", "winhttp", "show", "proxy"],
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=10,
        )
    except Exception as e:
        raise RuntimeError("读取 WinHTTP 代理设置失败：" + str(e))
    out = _decode_console(r.stdout + b"\n" + r.stderr)
    if r.returncode:
        raise RuntimeError(out.strip() or "读取 WinHTTP 代理设置失败")
    return parse_winhttp(out)


def _runas_parameters(parameters, exe="netsh.exe"):
    """Run a System32 tool elevated through UAC and wait for its exit code."""
    sei = _SHELLEXECUTEINFOW()
    sei.cbSize = ct.sizeof(sei)
    sei.fMask = 0x00000040 | 0x00000100  # NOCLOSEPROCESS | NOASYNC
    sei.lpVerb = "runas"
    sei.lpFile = str(
        Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / exe
    )
    sei.lpParameters = parameters
    sei.nShow = 0  # SW_HIDE
    shell = ct.windll.shell32
    shell.ShellExecuteExW.argtypes = [ct.POINTER(_SHELLEXECUTEINFOW)]
    shell.ShellExecuteExW.restype = ct.c_bool
    if not shell.ShellExecuteExW(ct.byref(sei)):
        err = ct.windll.kernel32.GetLastError()
        if err == 1223:
            raise RuntimeError("已取消管理员确认，设置未更改。")
        raise OSError(err, "无法以管理员身份启动 " + exe)
    k32 = ct.windll.kernel32
    k32.WaitForSingleObject.argtypes = [ct.c_void_p, ct.c_uint]
    k32.WaitForSingleObject.restype = ct.c_uint
    k32.GetExitCodeProcess.argtypes = [ct.c_void_p, ct.POINTER(ct.c_ulong)]
    k32.GetExitCodeProcess.restype = ct.c_bool
    k32.CloseHandle.argtypes = [ct.c_void_p]
    try:
        if k32.WaitForSingleObject(sei.hProcess, 60000) != 0:
            raise RuntimeError("等待管理员命令执行超时。")
        code = ct.c_ulong()
        k32.GetExitCodeProcess(sei.hProcess, ct.byref(code))
        if code.value:
            raise RuntimeError(exe + " 执行失败（退出码 %s）。" % code.value)
    finally:
        if sei.hProcess:
            k32.CloseHandle(sei.hProcess)


def _winhttp_proxy_args(state):
    proxy = str(state.get("proxy", "")).replace('"', "")
    bypass = str(state.get("bypass", "")).replace('"', "")
    text = 'winhttp set proxy proxy-server="%s"' % proxy
    if bypass:
        text += ' bypass-list="%s"' % bypass
    return text


def _apply_winhttp(state):
    if state["kind"] == "direct":
        _runas_parameters("winhttp reset proxy")
    else:
        _runas_parameters(_winhttp_proxy_args(state))


def _winhttp_same(a, b):
    if a.get("kind") != b.get("kind"):
        return False
    return a.get("kind") == "direct" or a.get("proxy") == b.get("proxy")


def winhttp_saved():
    return saved(WHSTATE)


def winhttp_enable(port):
    if WHSTATE.exists():
        raise RuntimeError("请先恢复上次 WinHTTP 设置")
    now = winhttp_read()
    after = {
        "kind": "proxy",
        "proxy": "127.0.0.1:%s" % port,
        "bypass": WH_BYPASS,
    }
    if _winhttp_same(now, after):
        raise RuntimeError("WinHTTP 已指向此入口，无法确定原始设置。请先重置为直连，或纳管现有设置。")
    pid = os.getpid()
    use_import = False
    try:
        ie = read()
        use_import = bool(ie.get("ProxyEnable")) and ie.get("ProxyServer") == after["proxy"]
    except Exception:
        pass
    rt.save(
        WHSTATE,
        dict(
            before=now,
            after=after,
            pid=pid,
            created=psutil.Process(pid).create_time(),
        ),
    )
    try:
        if use_import:
            _runas_parameters("winhttp import proxy source=ie")
        else:
            _apply_winhttp(after)
        if not _winhttp_same(winhttp_read(), after):
            raise RuntimeError("WinHTTP 代理设置未生效。")
    except Exception:
        try:
            _apply_winhttp(now)
        except Exception:
            pass
        WHSTATE.unlink(missing_ok=True)
        raise
    try:
        install_startup()
    except OSError:
        pass
    _spawn_guard(pid, "winhttp")


def winhttp_adopt(port):
    """Record an existing WinHTTP setting pointing at our entry as owned."""
    if WHSTATE.exists():
        raise RuntimeError("已有 WinHTTP 接管记录")
    now = winhttp_read()
    target = "127.0.0.1:%s" % port
    if now.get("kind") != "proxy" or now.get("proxy") != target:
        raise RuntimeError("WinHTTP 当前没有指向本机入口")
    pid = os.getpid()
    rt.save(
        WHSTATE,
        dict(
            before={"kind": "direct"},
            after=now,
            pid=pid,
            created=psutil.Process(pid).create_time(),
            adopted=True,
        ),
    )
    try:
        install_startup()
    except OSError:
        pass
    _spawn_guard(pid, "winhttp")


def winhttp_restore():
    if not WHSTATE.exists():
        return
    b = winhttp_saved()
    now = winhttp_read()
    if _winhttp_same(now, b["after"]):
        _apply_winhttp(b["before"])
    WHSTATE.unlink(missing_ok=True)


def winhttp_reset():
    if WHSTATE.exists():
        raise RuntimeError("请先使用「恢复 WinHTTP」还原接管前的设置。")
    _runas_parameters("winhttp reset proxy")
    if winhttp_read().get("kind") != "direct":
        raise RuntimeError("WinHTTP 重置未生效。")


# ---- UWP loopback exemptions (CheckNetIsolation) ---------------------------


def loopback_names():
    """Return the package-family names currently allowed to use loopback."""
    try:
        r = subprocess.run(
            [
                str(
                    Path(os.environ.get("SystemRoot", r"C:\Windows"))
                    / "System32"
                    / "CheckNetIsolation.exe"
                ),
                "LoopbackExempt",
                "-s",
            ],
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=10,
        )
    except Exception as e:
        raise RuntimeError("读取 UWP 回环豁免列表失败：" + str(e))
    text = _decode_console(r.stdout + b"\n" + r.stderr)
    if r.returncode:
        raise RuntimeError(text.strip() or "读取 UWP 回环豁免列表失败")
    names = set()
    for line in text.splitlines():
        m = re.match(r"^(?:(?:名称|Name)\s*)?[:：]\s*(.+?)\s*$", line.strip(), re.I)
        if m:
            name = m.group(1).strip()
            if name.casefold() != "appcontainer not found":
                names.add(name.casefold())
    return names


def _loopback_check(family):
    if not re.fullmatch(r"[A-Za-z0-9.\-]+_[A-Za-z0-9]+", family or ""):
        raise RuntimeError("无效的 UWP 程序包族名称")


def loopback_add(family):
    _loopback_check(family)
    _runas_parameters(
        "LoopbackExempt -a -n=" + family, "CheckNetIsolation.exe"
    )
    if family.casefold() not in loopback_names():
        raise RuntimeError("回环豁免未生效，请检查程序包族名称。")


def loopback_remove(family):
    _loopback_check(family)
    _runas_parameters(
        "LoopbackExempt -d -n=" + family, "CheckNetIsolation.exe"
    )
    if family.casefold() in loopback_names():
        raise RuntimeError("回环豁免撤销未生效。")


def restart_auth_services():
    """Restart WAM/token hosts so they reload the current WinHTTP proxy."""
    script = (
        "$ErrorActionPreference='Stop';"
        "foreach($n in @('wlidsvc','TokenBroker')){"
        "try{Restart-Service -Name $n -Force -ErrorAction Stop}"
        "catch{Write-Output $_.Exception.Message; exit 1}"
        "}; exit 0"
    )
    enc = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    _runas_parameters(
        "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden "
        "-EncodedCommand " + enc,
        r"WindowsPowerShell\v1.0\powershell.exe",
    )


def _powershell_json(script, timeout=20):
    enc = base64.b64encode(
        (
            "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"
            "$ProgressPreference='SilentlyContinue';" + script
        ).encode("utf-16le")
    ).decode("ascii")
    r = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
            enc,
        ],
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=timeout,
    )
    text = r.stdout.decode("utf-8-sig", "replace").strip()
    if r.returncode:
        raise RuntimeError(text or "读取 Windows 系统状态失败")
    return json.loads(text) if text else {}


def system_state():
    """Read NLA connectivity and the authentication service states."""
    data = _powershell_json(
        "$net=@(Get-NetConnectionProfile -ErrorAction SilentlyContinue | "
        "Select-Object Name,InterfaceAlias,"
        "@{n='IPv4Connectivity';e={$_.IPv4Connectivity.ToString()}},"
        "@{n='IPv6Connectivity';e={$_.IPv6Connectivity.ToString()}});"
        "$svc=@(Get-Service -Name 'TokenBroker','wlidsvc' -ErrorAction SilentlyContinue | "
        "Select-Object Name,@{n='Status';e={$_.Status.ToString()}});"
        "@{network=$net;services=$svc} | ConvertTo-Json -Depth 5 -Compress"
    )
    if not isinstance(data, dict):
        return {"network": [], "services": []}

    def rows(value):
        if value is None:
            return []
        return value if isinstance(value, list) else [value]

    network = []
    for item in rows(data.get("network")):
        if isinstance(item, dict):
            network.append(
                {
                    "Name": item.get("Name", ""),
                    "InterfaceAlias": item.get("InterfaceAlias", ""),
                    "IPv4Connectivity": str(item.get("IPv4Connectivity", "")),
                    "IPv6Connectivity": str(item.get("IPv6Connectivity", "")),
                }
            )
    services = []
    for item in rows(data.get("services")):
        if isinstance(item, dict):
            services.append(
                {"Name": item.get("Name", ""), "Status": str(item.get("Status", ""))}
            )
    return {"network": network, "services": services}


def restart_network_adapters():
    """Restart active default-route physical adapters to trigger a fresh NCSI probe."""
    script = (
        "$ErrorActionPreference='Stop';"
        "try{"
        "$routes=@(Get-NetRoute -DestinationPrefix '0.0.0.0/0','::/0' -ErrorAction SilentlyContinue | "
        "Where-Object{$_.NextHop -and @('0.0.0.0','::') -notcontains $_.NextHop});"
        "$aliases=@($routes | ForEach-Object{$_.InterfaceAlias} | Where-Object{$_} | Select-Object -Unique);"
        "$up=@(Get-NetAdapter -ErrorAction SilentlyContinue | "
        "Where-Object{$_.Status -eq 'Up' -and ($aliases -contains $_.Name)});"
        "$physical=@($up | Where-Object{$_.HardwareInterface});"
        "$targets=if($physical.Count -gt 0){$physical}else{$up};"
        "if($targets.Count -eq 0){exit 2};"
        "foreach($a in $targets){Restart-NetAdapter -Name $a.Name -Confirm:$false -ErrorAction Stop};"
        "exit 0"
        "}catch{exit 1}"
    )
    enc = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    _runas_parameters(
        "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden "
        "-EncodedCommand " + enc,
        r"WindowsPowerShell\v1.0\powershell.exe",
    )
