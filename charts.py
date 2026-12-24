"""Lightweight Qt-painted charts for RouteDesk's history page."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QToolTip, QWidget

from analytics import format_bytes
import theme as th

CATEGORY_COLORS = list(th.CATEGORY_COLORS)
CATEGORY_LABELS = ["直连成功", "代理 / 网卡成功", "规则拒绝", "失败"]
BYTE_COLORS = list(th.BYTE_COLORS)  # up, down
BYTE_LABELS = ["上行", "下行"]
INK = QColor(th.INK)
MUTED = QColor(th.MUTED)
GRID = QColor("#E8EEF5")


def _fmt_value(value, metric):
    if metric == "bytes":
        return format_bytes(value)
    return "{:,}".format(int(value))


def _axis_value(value, metric):
    if metric != "bytes":
        return "{:,}".format(int(value))
    return format_bytes(value)


def _nice_max(value):
    value = max(1.0, float(value))
    magnitude = 10 ** max(0, len(str(int(value))) - 1)
    for step in (1, 2, 2.5, 5, 10):
        if value <= step * magnitude:
            return step * magnitude
    return 10 * magnitude


def _local_time(ms):
    return datetime.fromtimestamp(ms / 1000.0)


class TrendChart(QWidget):
    segmentClicked = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.points = []
        self.metric_kind = "count"
        self.bucket_seconds = 3600
        self._hits = []
        self._hover = None
        self.setMinimumHeight(230)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName("结果趋势图")
        self.setToolTip("悬停查看各时间桶的数值，点击某一结果类可按该类筛选连接记录。")

    def set_data(self, points, metric="count", bucket_seconds=3600):
        self.points = list(points or [])
        self.metric_kind = "bytes" if metric == "bytes" else "count"
        self.bucket_seconds = int(bucket_seconds or 3600)
        self._hover = None
        total = sum(
            (p.get("bytes_up", 0) + p.get("bytes_down", 0))
            if self.metric_kind == "bytes"
            else sum(p.get("counts", []))
            for p in self.points
        )
        self.setAccessibleDescription(
            "共%d个时间桶，合计%s" % (len(self.points), _fmt_value(total, self.metric_kind))
        )
        self.update()

    def _legend(self):
        if self.metric_kind == "bytes":
            return list(zip(BYTE_LABELS, BYTE_COLORS))
        return list(zip(CATEGORY_LABELS, CATEGORY_COLORS))

    def _bucket_total(self, point):
        if self.metric_kind == "bytes":
            return int(point.get("bytes_up", 0)) + int(point.get("bytes_down", 0))
        return sum(point.get("counts", [0, 0, 0, 0]))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setFont(QFont("Microsoft YaHei UI", 9))
        width, height = self.width(), self.height()
        left, right, top, bottom = 54, 12, 32, 28
        if width < 160 or height < 100:
            return
        metrics = QFontMetrics(painter.font())
        x = 8
        for label, color in self._legend():
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(color))
            painter.drawEllipse(QRectF(x, 8, 9, 9))
            painter.setPen(MUTED)
            painter.drawText(QPointF(x + 14, 17), label)
            x += 22 + metrics.horizontalAdvance(label)
        plot = QRectF(left, top, width - left - right, height - top - bottom)
        if not self.points or plot.height() <= 10:
            painter.setPen(MUTED)
            painter.drawText(plot, Qt.AlignCenter, "所选范围内暂无数据")
            self._hits = []
            return
        totals = [self._bucket_total(point) for point in self.points]
        maximum = _nice_max(max(totals or [1]))
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#F8FAFD"))
        painter.drawRoundedRect(plot.adjusted(0, 0, 0, 0), 10, 10)
        # grid + y labels
        for j in range(5):
            value = maximum * (4 - j) / 4.0
            y = plot.top() + plot.height() * j / 4.0
            painter.setPen(QPen(GRID, 1))
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            painter.setPen(MUTED)
            painter.drawText(QRectF(0, y - 8, left - 7, 16), Qt.AlignRight | Qt.AlignVCenter, _axis_value(value, self.metric_kind))
        n = len(self.points)
        slot = plot.width() / max(1, n)
        bar_width = min(42.0, max(2.0, slot * 0.62))
        hits = []
        for i, point in enumerate(self.points):
            bx = plot.left() + slot * i + (slot - bar_width) / 2.0
            top_value = self._bucket_total(point)
            if top_value <= 0:
                continue
            y = plot.bottom()
            if self.metric_kind == "count":
                parts = [(v, c, k) for k, (v, c) in enumerate(zip(point.get("counts", []), CATEGORY_COLORS)) if v]
            else:
                parts = [
                    (point.get("bytes_down", 0), BYTE_COLORS[1], 4),
                    (point.get("bytes_up", 0), BYTE_COLORS[0], 3),
                ]
                parts = [p for p in parts if p[0]]
            for value, color, key in parts:
                seg = plot.height() * float(value) / maximum
                rect = QRectF(bx, y - seg, bar_width, seg)
                hits.append((rect, i, key))
                y -= seg
            # Draw the stack inside a rounded-top clip so the columns read as
            # soft cards rather than raw filled rectangles.
            top_y = plot.bottom() - plot.height() * float(top_value) / maximum
            radius = min(3.5, bar_width / 2.0, max(0.5, (plot.bottom() - top_y) / 2.0))
            clip = QPainterPath()
            clip.moveTo(bx, plot.bottom())
            clip.lineTo(bx, top_y + radius)
            clip.quadTo(bx, top_y, bx + radius, top_y)
            clip.lineTo(bx + bar_width - radius, top_y)
            clip.quadTo(bx + bar_width, top_y, bx + bar_width, top_y + radius)
            clip.lineTo(bx + bar_width, plot.bottom())
            clip.closeSubpath()
            painter.save()
            painter.setClipPath(clip)
            y_cursor = plot.bottom()
            for value, color, key in parts:
                seg = plot.height() * float(value) / maximum
                painter.fillRect(QRectF(bx, y_cursor - seg, bar_width, seg), QColor(color))
                y_cursor -= seg
            painter.restore()
        self._hits = hits
        if self._hover:
            idx, _key = self._hover
            if 0 <= idx < n:
                hx = plot.left() + slot * idx + (slot - bar_width) / 2.0
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(15, 118, 110, 22))
                painter.drawRoundedRect(
                    QRectF(hx - 5, plot.top() + 1, bar_width + 10, plot.height() - 2),
                    6,
                    6,
                )
        # x labels
        step = max(1, (n + 5) // 6)
        painter.setPen(MUTED)
        for i in range(0, n, step):
            start = _local_time(self.points[i]["start"])
            if self.bucket_seconds >= 86400:
                text = start.strftime("%m-%d")
            else:
                text = start.strftime("%H:%M")
            cx = plot.left() + slot * (i + 0.5)
            painter.drawText(QRectF(cx - 38, plot.bottom() + 5, 76, 18), Qt.AlignHCenter | Qt.AlignTop, text)
        painter.setPen(MUTED)
        painter.drawText(QRectF(left, plot.top() - 18, plot.width(), 16), Qt.AlignRight, "每桶跨度 " + self._bucket_name())

    def _bucket_name(self):
        s = self.bucket_seconds
        if s % 604800 == 0:
            return "%d周" % (s // 604800)
        if s % 86400 == 0:
            return "%d天" % (s // 86400)
        if s % 3600 == 0:
            return "%d小时" % (s // 3600)
        return "%d分钟" % max(1, s // 60)

    def _hit(self, pos):
        for rect, i, key in self._hits:
            if rect.contains(pos):
                return i, key
        return None

    def _tooltip(self, idx, key):
        point = self.points[idx]
        start = _local_time(point["start"])
        end_ms = point["start"] + self.bucket_seconds * 1000
        end = _local_time(end_ms)
        head = "%s–%s" % (start.strftime("%m-%d %H:%M"), end.strftime("%H:%M"))
        if self.metric_kind == "bytes":
            return "%s\n上行 %s\n下行 %s" % (
                head,
                format_bytes(point.get("bytes_up", 0)),
                format_bytes(point.get("bytes_down", 0)),
            )
        lines = [head]
        for label, value in zip(CATEGORY_LABELS, point.get("counts", [])):
            lines.append("%s：%s" % (label, "{:,}".format(int(value))))
        lines.append("合计：%s" % "{:,}".format(sum(point.get("counts", []))))
        return "\n".join(lines)

    def mouseMoveEvent(self, event):
        pos = event.position() if hasattr(event, "position") else event.pos()
        hit = self._hit(pos)
        if hit != self._hover:
            self._hover = hit
            self.update()
        if hit:
            QToolTip.showText(event.globalPosition().toPoint(), self._tooltip(*hit), self)
        else:
            QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._hover = None
        QToolTip.hideText()
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        pos = event.position() if hasattr(event, "position") else event.pos()
        hit = self._hit(pos)
        if hit and self.metric_kind == "count":
            idx, key = hit
            if 0 <= key < 4:
                self.segmentClicked.emit(key)
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and self.metric_kind == "count":
            idx = self._hover[0] if self._hover else (len(self.points) - 1 if self.points else -1)
            if idx >= 0:
                counts = self.points[idx].get("counts", [])
                for key, value in enumerate(counts):
                    if value:
                        self.segmentClicked.emit(key)
                        break
                return
        super().keyPressEvent(event)


class FlowChart(QWidget):
    nodeClicked = Signal(int, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.flow = {"nodes": [[], [], []], "links": [], "total": 0, "metric": "count"}
        self._nodes = []
        self._hover = None
        self.setMinimumHeight(300)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName("流量走向图：来源应用、线路与出口地区、目标地区")
        self.setToolTip("悬停查看节点数值，点击节点把该来源、线路或地区设为筛选条件。")

    def set_data(self, flow):
        self.flow = flow or {"nodes": [[], [], []], "links": [], "total": 0, "metric": "count"}
        self._hover = None
        self.setAccessibleDescription(
            "来源应用、线路与出口地区、目标地区三列，合计%s"
            % _fmt_value(self.flow.get("total", 0), self.flow.get("metric", "count"))
        )
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        width, height = self.width(), self.height()
        if width < 320 or height < 150:
            return
        font = QFont("Microsoft YaHei UI", 9)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        nodes = self.flow.get("nodes") or [[], [], []]
        links = self.flow.get("links") or []
        outer = 8
        top = 30
        col_gap = 16
        col_width = (width - outer * 2 - col_gap * 2) / 3.0
        node_width = max(78.0, min(190.0, col_width * 0.84))
        plot_top = top
        plot_height = max(40, height - top - 8)
        max_nodes = max([len(n) for n in nodes] + [1])
        node_h = max(20.0, min(30.0, (plot_height - (max_nodes - 1) * 8.0) / max_nodes))
        gap = max(6.0, min(12.0, node_h * 0.35))
        headers = ["来源应用", "线路 · 出口地区", "目标地区"]
        geometry = []
        self._nodes = []
        if not links or not self.flow.get("total"):
            painter.setPen(MUTED)
            painter.drawText(QRectF(0, 0, width, height), Qt.AlignCenter, "所选范围内没有可显示的流向")
            return
        for col in range(3):
            col_x = outer + col * (col_width + col_gap)
            header_rect = QRectF(col_x, 6, col_width, 20)
            painter.setPen(QColor("#52677a"))
            painter.drawText(header_rect, Qt.AlignHCenter | Qt.AlignVCenter, headers[col])
            col_nodes = nodes[col] or []
            total_h = len(col_nodes) * node_h + max(0, len(col_nodes) - 1) * gap
            y = plot_top + max(0.0, (plot_height - total_h) / 2.0)
            node_x = col_x + (col_width - node_width) / 2.0
            col_map = {}
            for node in col_nodes:
                rect = QRectF(node_x, y, node_width, node_h)
                entry = (rect, col, node)
                geometry.append(entry)
                self._nodes.append(entry)
                col_map[node.get("key")] = entry
                y += node_h + gap
            if col == 0:
                self._maps = [col_map, {}, {}]
            else:
                self._maps[col] = col_map

        node_maps = getattr(self, "_maps", [{}, {}, {}])
        # aggregate ribbons per node pair for each of the two transitions
        def aggregate(left_col, right_col, color, key_left, key_right):
            pair = {}
            for link in links:
                left_entry = node_maps[left_col].get(link.get(key_left))
                right_entry = node_maps[right_col].get(link.get(key_right))
                if not left_entry or not right_entry:
                    continue
                marker = (id(left_entry), id(right_entry))
                item = pair.setdefault(marker, [left_entry, right_entry, 0])
                item[2] += int(link.get("value", 0))
            return pair, color

        pairs1, c1 = aggregate(0, 1, QColor(th.ROUTED_COLOR), "source", "middle")
        pairs2, c2 = aggregate(1, 2, QColor(th.SUCCESS_COLOR), "middle", "target")
        hovered = self._hover

        def incident(entry):
            return hovered is not None and entry is hovered

        def draw_pair(item, color):
            left_entry, right_entry, value = item
            lr, _, _ = left_entry
            rr, _, _ = right_entry
            start = QPointF(lr.right(), lr.center().y())
            end = QPointF(rr.left(), rr.center().y())
            dx = max(18.0, (end.x() - start.x()) * 0.5)
            path = QPainterPath(start)
            path.cubicTo(QPointF(start.x() + dx, start.y()), QPointF(end.x() - dx, end.y()), end)
            inch = incident(left_entry) or incident(right_entry)
            pen = QPen(QColor(color))
            pen.setWidthF(max(1.2, min(11.0, node_h * 0.34)))
            pen.setCapStyle(Qt.FlatCap)
            pen.setColor(QColor(color.red(), color.green(), color.blue(), 170 if inch else 44))
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(path)

        for item in pairs1.values():
            draw_pair(item, c1)
        for item in pairs2.values():
            draw_pair(item, c2)

        fills = ["#E8F6F2", "#EEF4FC", "#F3F6FB"]
        hover_fills = ["#CFEFE8", "#DAE8FA", "#E3EDF7"]
        borders = ["#8BCDC4", "#A7BCD6", "#B8C9DB"]
        hover_borders = [th.ACCENT, th.ROUTED_COLOR, "#527CA8"]
        for rect, col, node in geometry:
            is_hover = node is hovered
            fill = QColor(hover_fills[col] if is_hover else fills[col])
            painter.setBrush(fill)
            painter.setPen(QPen(QColor(hover_borders[col] if is_hover else borders[col]), 1.4 if is_hover else 1))
            painter.drawRoundedRect(rect, 8, 8)
            painter.setPen(INK)
            value_text = _fmt_value(node.get("value", 0), self.flow.get("metric", "count"))
            value_width = min(metrics.horizontalAdvance(value_text), rect.width() * 0.42)
            label_rect = QRectF(rect.left() + 7, rect.top(), rect.width() - value_width - 17, rect.height())
            label = metrics.elidedText(str(node.get("label", "")), Qt.ElideRight, int(label_rect.width()))
            painter.drawText(label_rect, Qt.AlignLeft | Qt.AlignVCenter, label)
            painter.setPen(QColor("#36546E"))
            painter.drawText(
                QRectF(rect.right() - value_width - 7, rect.top(), value_width, rect.height()),
                Qt.AlignRight | Qt.AlignVCenter,
                value_text,
            )

    def _hit(self, pos):
        for rect, col, node in self._nodes:
            if rect.contains(pos):
                return col, node
        return None

    def _tooltip(self, col, node):
        headers = ["来源应用", "线路与出口地区", "目标地区"]
        lines = ["%s：%s" % (headers[col], node.get("label", ""))]
        metric = self.flow.get("metric", "count")
        lines.append(("连接次数：" if metric == "count" else "转发字节：") + _fmt_value(node.get("value", 0), metric))
        lines.append("点击查看对应连接")
        return "\n".join(lines)

    def mouseMoveEvent(self, event):
        pos = event.position() if hasattr(event, "position") else event.pos()
        hit = self._hit(pos)
        node = hit[1] if hit else None
        if node is not self._hover:
            self._hover = node
            self.update()
        if hit:
            QToolTip.showText(event.globalPosition().toPoint(), self._tooltip(*hit), self)
        else:
            QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._hover = None
        QToolTip.hideText()
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        pos = event.position() if hasattr(event, "position") else event.pos()
        hit = self._hit(pos)
        if hit and not hit[1].get("is_other"):
            self.nodeClicked.emit(hit[0], hit[1])
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and self._hover is not None and not self._hover.get("is_other"):
            for col, node in self._nodes_by_object():
                if node is self._hover:
                    self.nodeClicked.emit(col, node)
                    return
        super().keyPressEvent(event)

    def _nodes_by_object(self):
        for rect, col, node in self._nodes:
            yield col, node


class RegionBarChart(QWidget):
    regionClicked = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.items = []
        self.metric_kind = "count"
        self._hits = []
        self._hover = None
        self.setMinimumHeight(220)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName("地区排行条形图")
        self.setToolTip("悬停查看数值，点击地区可筛选连接记录。")

    def set_data(self, items, metric="count"):
        self.items = list(items or [])
        self.metric_kind = "bytes" if metric == "bytes" else "count"
        self._hover = None
        self.setAccessibleDescription("共%d个地区分组" % len(self.items))
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setFont(QFont("Microsoft YaHei UI", 9))
        width, height = self.width(), self.height()
        if width < 220 or height < 80:
            return
        if not self.items:
            painter.setPen(MUTED)
            painter.drawText(QRectF(0, 0, width, height), Qt.AlignCenter, "所选范围内暂无地区数据")
            self._hits = []
            return
        metrics = QFontMetrics(painter.font())
        left, right, top, bottom = 126, 78, 6, 3
        row_h = min(30.0, max(19.0, (height - top - bottom) / len(self.items)))
        bar_w = max(12.0, width - left - right)
        max_value = max([int(i.get("value", 0)) for i in self.items] + [1])
        y = top
        hits = []
        for item in self.items:
            value = int(item.get("value", 0))
            rect = QRectF(0, y, width, row_h)
            hover = self._hover == item
            label_rect = QRectF(0, y, left - 10, row_h)
            painter.setPen(MUTED if item.get("is_other") else INK)
            label = metrics.elidedText(str(item.get("label", "")), Qt.ElideRight, int(label_rect.width()))
            painter.drawText(label_rect, Qt.AlignRight | Qt.AlignVCenter, label)
            trough = QRectF(left, y + row_h * 0.24, bar_w, row_h * 0.52)
            radius = trough.height() / 2.0
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#EEF4F8"))
            painter.drawRoundedRect(trough, radius, radius)
            length = bar_w * value / max_value
            color = QColor("#B7C6D4" if item.get("is_other") else (th.ACCENT if hover else th.SUCCESS_COLOR))
            fill_rect = QRectF(left, trough.top(), max(2.0, length), trough.height())
            painter.setBrush(color)
            painter.drawRoundedRect(fill_rect, min(radius, fill_rect.width() / 2.0), radius)
            painter.setPen(INK)
            painter.drawText(
                QRectF(left + bar_w + 8, y, right - 8, row_h),
                Qt.AlignLeft | Qt.AlignVCenter,
                _fmt_value(value, self.metric_kind),
            )
            hits.append((rect, item))
            y += row_h
        self._hits = hits

    def _hit(self, pos):
        for rect, item in self._hits:
            if rect.contains(pos):
                return item
        return None

    def mouseMoveEvent(self, event):
        pos = event.position() if hasattr(event, "position") else event.pos()
        item = self._hit(pos)
        if item is not self._hover:
            self._hover = item
            self.update()
        if item:
            QToolTip.showText(
                event.globalPosition().toPoint(),
                "%s\n%s：%s" % (
                    item.get("label", ""),
                    "连接次数" if self.metric_kind == "count" else "转发字节",
                    _fmt_value(item.get("value", 0), self.metric_kind),
                ),
                self,
            )
        else:
            QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._hover = None
        QToolTip.hideText()
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        pos = event.position() if hasattr(event, "position") else event.pos()
        item = self._hit(pos)
        if item and not item.get("is_other") and item.get("raw"):
            self.regionClicked.emit(str(item["raw"]))
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and self._hover is not None:
            item = self._hover
            if not item.get("is_other") and item.get("raw"):
                self.regionClicked.emit(str(item["raw"]))
                return
        super().keyPressEvent(event)
