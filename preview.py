import os

os.environ["QT_QPA_PLATFORM"] = "windows"
from main import *
from tempfile import TemporaryDirectory

app = QApplication([])
app.setStyle("Fusion")
app.setStyleSheet(STYLE)
logo().save("route.ico", "ICO")
with TemporaryDirectory() as tmp:
    win.HOME = Path(tmp)
    win.CONF = win.HOME / "config.json"
    win.STATE = win.HOME / "state.json"
    rows = routes.initial(win.read(), 17891)
    w = Window(
        dict(rt.defaults(), profiles=rows, active=rows[0]["name"] if rows else "")
    )
    w.setAttribute(Qt.WA_DontShowOnScreen)
    w.show()
    for i in range(6):
        w.page(i)
        app.processEvents()
        w.grab().save("view" + str(i) + ".png")
    assert w.router
    w.mode.setCurrentIndex(1)
    assert w.router.c["mode"] == rt.MODES[1]
    w.rules.selectRow(1)
    w.modify(-1)
    assert w.c["rules"][0]["value"] == "chatgpt.com"
    w.modify(0)
    assert not w.c["rules"][0]["enabled"]
    w.toggle()
    assert not w.router
    w.toggle()
    assert w.router
    w.shutdown()
print("GUI OK")
