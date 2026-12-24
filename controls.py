"""RouteDesk input controls. Draw icons in device-independent units at the active DPI."""

from PySide6.QtCore import Qt, QSize, QPointF, QRectF, QEvent
from PySide6.QtGui import QColor, QPen, QPainter, QPalette, QCursor
from PySide6.QtWidgets import (
    QComboBox,
    QLineEdit,
    QSpinBox,
    QListView,
    QStyledItemDelegate,
    QStyle,
    QStyleOptionSpinBox,
    QAbstractItemView,
    QToolTip,
)
import theme as th

FIELDS = """
QLineEdit,QSpinBox,QComboBox {
    border:1px solid #c8d7e1; border-radius:8px; background:#ffffff;
    padding:0 11px; min-height:38px; max-height:38px;
    color:#183649;selection-background-color:#087f74;selection-color:white;
}
QLineEdit:hover,QSpinBox:hover,QComboBox:hover {border-color:#77ada9;background:#fcfefe}
QLineEdit:focus,QSpinBox:focus,QComboBox:focus {
    border:2px solid #008578;padding:0 10px;background:#ffffff;
}
QLineEdit:disabled,QComboBox:disabled,QSpinBox:disabled {
    background:#f0f4f7;color:#8499a8;border-color:#dde6ed;
}
QSpinBox,QSpinBox:focus,QComboBox,QComboBox:focus {padding:0 34px 0 10px;}
QSpinBox::up-button,QSpinBox::down-button {
    subcontrol-origin:border;width:32px;height:19px;
    border:0;background:transparent;
}
QSpinBox::up-button{subcontrol-position:top right;}
QSpinBox::down-button{subcontrol-position:bottom right;}
QSpinBox::up-arrow,QSpinBox::down-arrow,QComboBox::down-arrow{image:none;width:0;height:0;border:none;}
QComboBox {combobox-popup: 0;}
QComboBox::drop-down {
    subcontrol-origin:border;subcontrol-position:center right;
    background:transparent;width:34px;border:none;
}
QComboBox QLineEdit,QSpinBox QLineEdit {
    min-height:0;max-height:30px; padding:0; margin:0; border:0;
    border-radius:0;background:transparent;
}
QComboBox QAbstractItemView {
    background:#ffffff; border:none; outline:0; padding:0; color:#193647;
}
QComboBox QAbstractItemView QScrollBar:vertical {background:#ffffff;width:9px;margin:3px 1px;}
QComboBox QAbstractItemView QScrollBar::handle:vertical {background:#bfd1d9;min-height:24px;border-radius:3px;}
QComboBox QAbstractItemView QScrollBar::add-line:vertical,QComboBox QAbstractItemView QScrollBar::sub-line:vertical{height:0;}
QComboBox QAbstractItemView QScrollBar::add-page:vertical,QComboBox QAbstractItemView QScrollBar::sub-page:vertical{background:transparent;}
QTableWidget QScrollBar:vertical {background:#f5f8fa;width:10px;margin:0;}
QTableWidget QScrollBar::handle:vertical{background:#becfd8;min-height:28px;border-radius:4px;}
QTableWidget QScrollBar::handle:vertical:hover{background:#85a9b1;}
QTableWidget QScrollBar::add-line:vertical,QTableWidget QScrollBar::sub-line:vertical{height:0;}
QTableWidget QScrollBar::add-page:vertical,QTableWidget QScrollBar::sub-page:vertical{background:transparent;}
QPushButton:focus{border-color:#008578}
QPushButton:pressed{background:#dceeea}
QPushButton#main:pressed{background:#055e56}
"""

FIELDS += """
QLineEdit,QSpinBox,QComboBox {
    border:1px solid #D6E0EA; border-radius:9px; background:#FFFFFF;
    padding:0 12px; min-height:38px; max-height:38px;
    color:#243448; selection-background-color:#0F766E; selection-color:#FFFFFF;
}
QLineEdit:hover,QSpinBox:hover,QComboBox:hover {border-color:#86B9B2;background:#FCFEFE}
QLineEdit:focus,QSpinBox:focus,QComboBox:focus {
    border:2px solid #0F766E; padding:0 11px; background:#FFFFFF;
}
QLineEdit:disabled,QComboBox:disabled,QSpinBox:disabled {
    background:#F2F6F9; color:#9DACBC; border-color:#E2E9F0;
}
QSpinBox,QSpinBox:focus,QComboBox,QComboBox:focus {padding:0 34px 0 11px;}
QSpinBox::up-button,QSpinBox::down-button {subcontrol-origin:border;width:32px;height:19px;border:0;background:transparent;}
QSpinBox::up-button{subcontrol-position:top right;}
QSpinBox::down-button{subcontrol-position:bottom right;}
QSpinBox::up-arrow,QSpinBox::down-arrow,QComboBox::down-arrow{image:none;width:0;height:0;border:none;}
QComboBox::drop-down {subcontrol-origin:border;subcontrol-position:center right;background:transparent;width:34px;border:none;}
QComboBox QLineEdit,QSpinBox QLineEdit {min-height:0;max-height:30px;padding:0;margin:0;border:0;border-radius:0;background:transparent;}
QComboBox QAbstractItemView {background:#FFFFFF;border:none;outline:0;padding:0;color:#243448;}
QPushButton:focus{border-color:#6BC5BA}
QPushButton:pressed{background:#EAF2F7}
QPushButton#main:pressed{background:#0A554F}
QTableWidget QScrollBar:vertical,QComboBox QAbstractItemView QScrollBar:vertical {background:transparent;width:10px;margin:2px;}
QTableWidget QScrollBar::handle:vertical,QComboBox QAbstractItemView QScrollBar::handle:vertical {background:#C5D2DF;min-height:34px;border-radius:4px;}
QTableWidget QScrollBar::handle:vertical:hover,QComboBox QAbstractItemView QScrollBar::handle:vertical:hover {background:#9FB4C7;}
QTableWidget QScrollBar::add-line:vertical,QTableWidget QScrollBar::sub-line:vertical{height:0;}
QTableWidget QScrollBar::add-page:vertical,QTableWidget QScrollBar::sub-page:vertical{background:transparent;}
"""


def pen(color, width=1.65):
    return QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)


def chevron(p, x, y, up, color, size=4.5):
    p.setPen(pen(color))
    dy = size * 0.52 * (-1 if up else 1)
    p.drawPolyline(
        [QPointF(x - size, y - dy), QPointF(x, y + dy), QPointF(x + size, y - dy)]
    )


def placeholder(edit):
    pal = edit.palette()
    pal.setColor(QPalette.PlaceholderText, QColor(th.MUTED_LIGHT))
    edit.setPalette(pal)


class TextField(QLineEdit):
    def __init__(self, hint="", search=False):
        super().__init__()
        self.search = search
        self.setPlaceholderText(hint)
        self.setAccessibleName(hint)
        self.setClearButtonEnabled(True)
        self.setFixedHeight(40)
        placeholder(self)
        if search:
            self.setTextMargins(22, 0, 0, 0)
            self.setToolTip("Ctrl+F 定位搜索框，Esc 清空")

    def keyPressEvent(self, event):
        if self.search and event.key() == Qt.Key_Escape and self.text():
            self.clear()
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.search:
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(pen(th.ACCENT if self.hasFocus() else "#7D90A5"))
            x, y = 18, self.height() / 2 - 1
            p.drawEllipse(QPointF(x, y), 5.7, 5.7)
            p.drawLine(QPointF(x + 4.3, y + 4.3), QPointF(x + 8, y + 8))
            p.end()


class MenuRows(QStyledItemDelegate):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner

    def sizeHint(self, opt, index):
        w = opt.fontMetrics.horizontalAdvance(self.owner.caption(index.row()))
        return QSize(w + 52, 37)

    def paint(self, p, opt, index):
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        box = QRectF(opt.rect).adjusted(4, 1, -4, -1)
        selected = index.row() == self.owner.currentIndex()
        hot = bool(opt.state & (QStyle.State_Selected | QStyle.State_MouseOver))
        if selected or hot:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#E3F4F1" if selected else "#F3F7FA"))
            p.drawRoundedRect(box, 6, 6)
        color = th.ACCENT if selected else th.INK_SOFT
        p.setPen(QColor(color))
        p.setFont(opt.font)
        text = opt.fontMetrics.elidedText(
            self.owner.caption(index.row()),
            Qt.ElideRight,
            max(0, int(box.width() - 40)),
        )
        p.drawText(box.adjusted(9, 0, -25, 0), Qt.AlignVCenter | Qt.AlignLeft, text)
        if selected:
            x, y = box.right() - 16, box.center().y()
            p.setPen(pen(color, 1.9))
            p.drawPolyline(
                [QPointF(x - 5, y), QPointF(x - 1.5, y + 3.5), QPointF(x + 5, y - 4)]
            )
        p.restore()


class Choice(QComboBox):
    def __init__(self):
        super().__init__()
        self.aliases = {}
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setFixedHeight(40)
        self.setMaxVisibleItems(9)
        self.setInsertPolicy(QComboBox.NoInsert)
        view = QListView()
        view.setMouseTracking(True)
        view.setUniformItemSizes(True)
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        view.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setView(view)
        self.setItemDelegate(MenuRows(self))
        view.installEventFilter(self)
        view.clicked.connect(self._commit_click)

    def _commit_click(self, index):
        # Some Qt popup styles forward clicks to QListView without committing
        # them on the combo. Let native activation win when it already closed.
        if not self.view().isVisible() or not index.isValid():
            return
        if (
            not index.flags() & Qt.ItemIsEnabled
            or not index.flags() & Qt.ItemIsSelectable
        ):
            return
        row = index.row()
        self.hidePopup()
        self.setCurrentIndex(row)
        self.activated.emit(row)
        self.textActivated.emit(self.itemText(row))

    def caption(self, i):
        value = self.itemText(i)
        return self.aliases.get(value, value)

    def sizeHint(self):
        size = super().sizeHint()
        if self.sizeAdjustPolicy() != QComboBox.AdjustToMinimumContentsLengthWithIcon:
            longest = max(
                [
                    self.fontMetrics().horizontalAdvance(self.caption(i))
                    for i in range(self.count())
                ]
                + [55]
            )
            size.setWidth(max(size.width(), min(330, longest + 54)))
        size.setHeight(40)
        return size

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Show, QEvent.Hide):
            self.update()
        return super().eventFilter(obj, event)

    def showPopup(self):
        if not self.count():
            return
        view = self.view()
        frame = view.window()
        if frame != self.window():
            frame.setStyleSheet(
                "QFrame {border:1px solid #D6E2EC;background:white;border-radius:9px;padding:4px;} QListView {border:0;padding:0;background:white;outline:0;}"
            )
        view.setMinimumWidth(max(0, self.width() - 8))
        super().showPopup()
        self.update()

    def wheelEvent(self, event):
        if self.view().isVisible():
            super().wheelEvent(event)
        else:
            event.ignore()

    def keyPressEvent(self, event):
        if (
            not self.isEditable()
            and event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space)
            and not self.view().isVisible()
        ):
            self.showPopup()
            event.accept()
            return
        super().keyPressEvent(event)

    def event(self, ev):
        if ev.type() == QEvent.ToolTip and not self.isEditable():
            text = self.caption(self.currentIndex())
            if self.fontMetrics().horizontalAdvance(text) > self.width() - 44:
                QToolTip.showText(ev.globalPos(), text, self)
                return True
        return super().event(ev)

    def paintEvent(self, event):
        # Keep Qt's model, keyboard handling and editable child, but draw the entire
        # closed surface in one pass so the native drop button cannot add a bevel.
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        opened = self.view().isVisible()
        focus = self.hasFocus() or opened
        enabled = self.isEnabled()
        hot = self.underMouse() and enabled
        border = (
            "#E2E9F0"
            if not enabled
            else (th.ACCENT if focus else ("#7DB7AF" if hot else th.LINE_STRONG))
        )
        fill = th.DISABLED_BG if not enabled else ("#F8FBFC" if hot or opened else "#FFFFFF")
        width = 2 if focus else 1
        offset = width / 2
        p.setPen(pen(border, width))
        p.setBrush(QColor(fill))
        p.drawRoundedRect(
            QRectF(self.rect()).adjusted(offset, offset, -offset, -offset), 8, 8
        )
        if not self.isEditable():
            text = self.caption(self.currentIndex()) or self.placeholderText()
            p.setPen(
                QColor(th.INK if enabled and self.currentIndex() >= 0 else th.MUTED_LIGHT)
            )
            p.setFont(self.font())
            text = self.fontMetrics().elidedText(
                text, Qt.ElideRight, max(0, self.width() - 45)
            )
            p.drawText(
                self.rect().adjusted(12, 0, -31, 0),
                Qt.AlignLeft | Qt.AlignVCenter,
                text,
            )
        chevron(
            p,
            self.width() - 19,
            self.height() / 2,
            opened,
            "#B5C3D1" if not enabled else (th.ACCENT if focus or hot else th.MUTED),
        )
        p.end()


class PortField(QSpinBox):
    def __init__(self):
        super().__init__()
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setFixedHeight(40)
        self.setMinimumWidth(105)
        self.setAccelerated(True)

    def wheelEvent(self, event):
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()

    def paintEvent(self, event):
        super().paintEvent(event)
        opt = QStyleOptionSpinBox()
        self.initStyleOption(opt)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pos = self.mapFromGlobal(QCursor.pos())
        for up, sub in [(True, QStyle.SC_SpinBoxUp), (False, QStyle.SC_SpinBoxDown)]:
            rect = self.style().subControlRect(QStyle.CC_SpinBox, opt, sub, self)
            hot = rect.contains(pos) and self.underMouse()
            avail = self.isEnabled() and (
                self.value() < self.maximum() if up else self.value() > self.minimum()
            )
            color = (
                "#B5C3D1"
                if not avail
                else (th.ACCENT if hot or self.hasFocus() else th.MUTED)
            )
            if hot and avail:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(th.ACCENT_SOFT))
                p.drawRoundedRect(QRectF(rect).adjusted(0, 2, -4, -1), 4, 4)
            chevron(
                p,
                self.width() - 18,
                self.height() / 2 + (-7 if up else 7),
                up,
                color,
                3.5,
            )
        p.end()
