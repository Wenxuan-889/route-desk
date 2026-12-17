"""Per-user proxy changes, ownership checks and crash recovery."""

import ctypes as ct, winreg as wr, os, sys, json, subprocess
from pathlib import Path
import psutil
import router as rt

HOME = Path(os.environ["LOCALAPPDATA"]) / "RouteDesk"
CONF = HOME / "settings.json"
STATE = HOME / "proxy-backup.json"
REG = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
KEYS = ["ProxyServer", "ProxyOverride", "ProxyEnable"]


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


def saved():
    return json.loads(STATE.read_text("utf8"))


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
        args = [sys.executable]
        if not getattr(sys, "frozen", False):
            args.append(str(Path(__file__).with_name("main.py")))
        subprocess.Popen(
            args + ["--guard", str(pid)], creationflags=subprocess.CREATE_NO_WINDOW
        )
        write(after)
        if read()["ProxyServer"] != after["ProxyServer"]:
            raise RuntimeError("Windows 代理设置未生效")
    except Exception:
        restore()
        raise


def guard(pid):
    try:
        b = saved()
        if b["pid"] != pid:
            return
        try:
            proc = psutil.Process(pid)
            if proc.create_time() == b["created"]:
                while STATE.exists() and saved() == b:
                    try:
                        proc.wait(timeout=3)
                        break
                    except psutil.TimeoutExpired:
                        continue
        except psutil.NoSuchProcess:
            pass
        if STATE.exists() and saved() == b:
            restore()
    except FileNotFoundError:
        pass
