"""Enumerate selectable desktop programs and installed UWP packages."""

import base64, json, os, subprocess, winreg, xml.etree.ElementTree as ET
from pathlib import Path
import psutil
import router as rt

HOME = Path(os.environ["LOCALAPPDATA"]) / "RouteDesk"
APPS = HOME / "software.json"
PKGROOT = (
    r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion"
    r"\AppModel\Repository\Packages"
)


def managed():
    try:
        data = json.loads(APPS.read_text("utf-8-sig"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def save_managed(rows):
    rt.save(APPS, rows)


def running_apps():
    rows = {}
    for p in psutil.process_iter(["name", "exe"]):
        try:
            name = (p.info.get("name") or "").strip()
            exe = p.info.get("exe") or ""
        except (psutil.Error, OSError):
            continue
        if not name.lower().endswith(".exe") or not exe:
            continue
        rows.setdefault(
            name.casefold(),
            {
                "kind": "exe",
                "exe": name,
                "title": Path(name).stem,
                "path": exe,
            },
        )
    return sorted(rows.values(), key=lambda x: x["title"].casefold())


def _start_names():
    script = (
        "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"
        "$ProgressPreference='SilentlyContinue';"
        "@(Get-StartApps) | Select-Object Name,AppID | ConvertTo-Json -Compress"
    )
    enc = base64.b64encode(script.encode("utf-16le")).decode("ascii")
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
        timeout=25,
    )
    if r.returncode:
        return {}
    text = r.stdout.decode("utf-8-sig", "replace").strip()
    if not text:
        return {}
    data = json.loads(text)
    if isinstance(data, dict):
        data = [data]
    names = {}
    for item in data:
        aid = str(item.get("AppID") or "")
        name = str(item.get("Name") or "").strip()
        if "!" in aid and name:
            names.setdefault(aid.split("!", 1)[0].casefold(), name)
    return names


def _manifest_exes(folder):
    try:
        tree = ET.parse(Path(folder) / "AppxManifest.xml")
    except (OSError, ET.ParseError):
        return []
    exes = []
    for node in tree.getroot().findall("./{*}Applications/{*}Application"):
        raw = (node.get("Executable") or "").replace("\\", "/")
        name = Path(raw).name
        if name.lower().endswith(".exe") and name.casefold() not in {
            x.casefold() for x in exes
        }:
            exes.append(name)
    return exes


def uwp_apps():
    """Current user's Start-menu UWP apps, with package family and exe names."""
    try:
        starts = _start_names()
    except Exception:
        starts = {}
    packages = {}
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, PKGROOT)
    except OSError:
        return []
    i = 0
    while True:
        try:
            sub = winreg.EnumKey(key, i)
            i += 1
        except OSError:
            break
        parts = sub.split("_")
        if len(parts) < 2:
            continue
        family = parts[0] + "_" + parts[-1]
        if family.casefold() in packages:
            continue
        try:
            sk = winreg.OpenKey(key, sub)
            folder = winreg.QueryValueEx(sk, "PackageRootFolder")[0]
            display = str(winreg.QueryValueEx(sk, "DisplayName")[0] or "").strip()
        except OSError:
            continue
        exes = _manifest_exes(folder)
        if not exes:
            continue
        title = starts.get(family.casefold(), "")
        if not title:
            # Start-menu names are localized; if they are unavailable, only
            # accept packages that already carry a human-readable display name.
            if starts or not display or display.startswith(("@{", "ms-resource:")):
                continue
            title = display
        packages[family.casefold()] = {
            "kind": "uwp",
            "family": family,
            "title": title,
            "exes": exes,
        }
    return sorted(packages.values(), key=lambda x: x["title"].casefold())
