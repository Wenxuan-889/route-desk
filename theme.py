"""RouteDesk visual tokens and desktop stylesheet.

The palette is a restrained operations-console theme: ink navy for navigation,
soft porcelain surfaces, teal as the single action accent, and slate neutrals
for dense data.  Charts, custom-painted controls and the Qt stylesheet all read
from these tokens so the app does not drift back into mixed old/new styling.
"""

INK = "#14263B"
INK_STRONG = "#0D1B2E"
INK_SOFT = "#40556D"
MUTED = "#64748B"
MUTED_LIGHT = "#8B9BAD"

SURFACE = "#FFFFFF"
SURFACE_SOFT = "#F7FAFD"
CANVAS = "#F2F6FA"
LINE = "#E3EAF2"
LINE_STRONG = "#D2DEEA"

NAVY = "#0B1727"
NAVY_2 = "#0F2235"
NAVY_SELECTED = "#123B42"
NAVY_BORDER = "#1E3348"
NAV_MUTED = "#9EB4C7"
NAV_BRIGHT = "#F0FDFA"

ACCENT = "#0F766E"
ACCENT_HOVER = "#0B625C"
ACCENT_PRESSED = "#0A554F"
ACCENT_BRIGHT = "#2DD4BF"
ACCENT_SOFT = "#E6F4F1"
ACCENT_LINE = "#9CCBC5"

FOCUS = "#49B3A8"
BORDER_HOVER = "#A9BDD0"
DISABLED_BG = "#F2F6F9"
DISABLED_TEXT = "#9DACBC"
WARN = "#B45309"

CATEGORY_COLORS = ("#0F8F7F", "#4B79D1", "#C4913F", "#CE5A6B")
BYTE_COLORS = ("#0F9D8B", "#A6DAD4")
SUCCESS_COLOR = "#0F8F7F"
ROUTED_COLOR = "#4B79D1"
REJECT_COLOR = "#B78437"
FAILURE_COLOR = "#C95766"

STYLE_BASE = """
QWidget{font:14px 'Microsoft YaHei UI';color:#243448}
QMainWindow{background:#EEF3F8}
QWidget#canvas{background:qlineargradient(x1:0,y1:0,x2:0.85,y2:1,stop:0 #F8FAFD,stop:0.52 #F4F7FB,stop:1 #EEF3F8)}
QWidget#transparent{background:transparent}
QScrollArea{background:transparent;border:none}
QScrollArea>QWidget>QWidget{background:transparent}
QFrame#rail{background:qlineargradient(x1:0,y1:0,x2:0.35,y2:1,stop:0 #091422,stop:0.5 #0C1B2B,stop:1 #0D2033);border:0;border-right:1px solid #1C3145}
QLabel#brand{font-size:20px;font-weight:700;color:#F8FAFC}
QLabel#brandsub{font:600 9px 'Segoe UI';color:#67C9BA}
QLabel#dim{color:#93A9BC;font-size:12px}
QLabel#railcard{background:rgba(255,255,255,0.055);border:1px solid rgba(156,195,220,0.16);border-radius:11px;padding:10px 11px;color:#BBCEDD;font-size:12px}
QLabel#railver{color:#6F879D;font-size:11px}
QLabel#h1{font-size:28px;font-weight:700;color:#0D1B2E}
QLabel#h2{font-size:16px;font-weight:600;color:#14263B}
QLabel#note{font-size:13px;color:#64748B}
QLabel#big{font:700 27px 'Segoe UI';color:#0D1B2E}
QLabel#kpiValue{font:700 25px 'Segoe UI';color:#0D1B2E}
QLabel#green{color:#0F766E;font-weight:600}
QLabel#warn{color:#B45309;font-weight:600}
QFrame#card{background:#FFFFFF;border:1px solid #E3EAF2;border-radius:16px}
QFrame#card[variant="hero"]{background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #FFFFFF,stop:1 #F4FAF9);border:1px solid #D8E8E5}
QFrame#card[variant="table"]{background:#FFFFFF}
QFrame#kpiCard{background:#FFFFFF;border:1px solid #E3EAF2;border-radius:14px}
QFrame#kpiCard[tone="total"]{border-top:3px solid #0F8F7F}
QFrame#kpiCard[tone="success"]{border-top:3px solid #4B79D1}
QFrame#kpiCard[tone="failed"]{border-top:3px solid #C95766}
QFrame#kpiCard[tone="rejected"]{border-top:3px solid #C4913F}
QFrame#kpiCard[tone="up"]{border-top:3px solid #0F9D8B}
QFrame#kpiCard[tone="down"]{border-top:3px solid #7BB9D1}
QPushButton{background:#FFFFFF;border:1px solid #D6E0EA;border-radius:9px;padding:8px 14px;min-height:20px;font-weight:500;color:#2B3B4E}
QPushButton:hover{background:#F7FAFD;border-color:#A9BDD0}
QPushButton:pressed{background:#EAF2F7}
QPushButton:disabled{color:#9DACBC;background:#F2F6F9;border-color:#E2E9F0}
QPushButton:focus{border:2px solid #5DB7AD;padding:7px 13px}
QPushButton#main{background:#0F766E;color:#FFFFFF;border:1px solid #0F766E;font-weight:600}
QPushButton#main:hover{background:#0B625C;border-color:#0B625C}
QPushButton#main:pressed{background:#0A554F}
QPushButton#main:focus{border:2px solid #5EEAD4;padding:7px 13px}
QPushButton#metric{min-height:94px;max-height:94px;background:#FFFFFF;border:1px solid #E3EAF2;border-radius:14px;padding:0}
QPushButton#metric:hover,QPushButton#metric:focus{background:#F8FCFB;border:1px solid #8DC4BC}
QPushButton#metric[accent="direct"]{border-top:3px solid #0F8F7F}
QPushButton#metric[accent="routed"]{border-top:3px solid #4B79D1}
QPushButton#metric[accent="rejected"]{border-top:3px solid #C4913F}
QPushButton#metric[accent="failed"]{border-top:3px solid #C95766}
QPushButton#lastFail{background:#FFF6F5;border:1px solid #F3D8D8;color:#9F2F3D;text-align:left;font-size:13px;padding:8px 13px;border-radius:10px}
QPushButton#lastFail:hover{background:#FFEEEC;border-color:#EBC5C5}
QPushButton#nav{text-align:left;color:#A9BDCF;border:0;border-left:3px solid transparent;border-radius:9px;background:transparent;font-size:14px;font-weight:500;padding:11px 14px 11px 13px}
QPushButton#nav:hover{background:rgba(255,255,255,0.06);color:#F1F5F9}
QPushButton#nav:checked{background:#123B42;color:#F0FDFA;border-left:3px solid #2DD4BF;font-weight:600}
QPushButton#nav:focus{border:1px solid #2A5260;border-left:3px solid #2DD4BF;padding:11px 14px 11px 13px}
QTableWidget{background:#FFFFFF;alternate-background-color:#FAFCFE;border:0;border-radius:11px;outline:none;selection-background-color:#E2F3F0;selection-color:#0A3D38}
QTableWidget::item{border-bottom:1px solid #EDF2F7;padding:3px 7px}
QTableWidget::item:hover{background:#F7FBFC}
QHeaderView::section{background:#F6F9FC;color:#5D7288;border:0;border-bottom:1px solid #E2E9F1;padding:9px 8px;font-size:12px;font-weight:600}
QTableCornerButton::section{background:#F6F9FC;border:0}
QDialog,QMessageBox{background:#F6F9FC}
QMenu{background:#FFFFFF;border:1px solid #DCE4ED;border-radius:8px;padding:6px}
QMenu::item{padding:8px 22px 8px 14px;border-radius:6px;color:#2B3B4E}
QMenu::item:selected{background:#E7F4F2;color:#0F625B}
QMenu::separator{height:1px;background:#E9EEF4;margin:5px 8px}
QToolTip{background:#102234;color:#F8FAFC;border:0;padding:7px 9px;font-size:12px}
QCheckBox{color:#33475B;spacing:8px}
QScrollBar:vertical{background:transparent;width:10px;margin:3px 2px}
QScrollBar::handle:vertical{background:#C5D2DF;min-height:36px;border-radius:4px}
QScrollBar::handle:vertical:hover{background:#9FB4C7}
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0}
QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical{background:transparent}
QScrollBar:horizontal{background:transparent;height:10px;margin:2px 3px}
QScrollBar::handle:horizontal{background:#C5D2DF;min-width:38px;border-radius:4px}
QScrollBar::add-line:horizontal,QScrollBar::sub-line:horizontal{width:0}
QScrollBar::add-page:horizontal,QScrollBar::sub-page:horizontal{background:transparent}
QLabel#emptyTitle{font-size:16px;font-weight:600;color:#31465C}
"""


def qcolor(name):
    """Small helper for QPainter call sites using token names."""
    from PySide6.QtGui import QColor

    return QColor(name)
