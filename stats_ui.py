"""The Flow/History statistics page.  Kept separate from main.Window wiring."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from PySide6.QtCore import QDateTime, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

import analytics as an
import connection_info as info
from charts import FlowChart, RegionBarChart, TrendChart
from controls import Choice

RANGES = ["近1小时", "近24小时", "近7天", "近30天", "今日", "全部历史", "自定义…"]


def _now_ms():
    return int(datetime.now().timestamp() * 1000)


def _label(text="", style="", wrap=False):
    label = QLabel(text)
    label.setObjectName(style)
    label.setWordWrap(wrap)
    return label


def _button(text, slot, style=""):
    button = QPushButton(text)
    button.setObjectName(style)
    button.setCursor(Qt.PointingHandCursor)
    button.clicked.connect(lambda checked=False: slot())
    return button


def _combo(items=()):
    combo = Choice()
    combo.addItems(list(items))
    return combo


def _card(title, subtitle=""):
    frame = QFrame()
    frame.setObjectName("card")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(16, 13, 16, 12)
    layout.setSpacing(6)
    layout.addWidget(_label(title, "h2"))
    sub = _label(subtitle, "note", True)
    layout.addWidget(sub)
    return frame, layout, sub


def _stat_query(store, filters, metric, region_field):
    """Run in the stats worker thread; every reader owns its SQLite connection."""
    filters = dict(filters)
    totals = store.totals(filters)
    frm = filters.get("from_ms")
    to = filters.get("to_ms")
    if frm is None and to is None:
        lo, hi = store.time_bounds()
        if lo is None:
            frm = to = None
        else:
            frm, to = lo, hi + 1
    if frm is None or to is None:
        return {
            "totals": totals,
            "trend": [],
            "flow": {"nodes": [[], [], []], "links": [], "total": 0, "metric": metric},
            "regions": [],
            "bucket": 3600,
            "from_ms": None,
            "to_ms": None,
            "metric": metric,
            "region_field": region_field,
            "generated_at": _now_ms(),
        }
    bucket = an.choose_bucket(frm, to)
    trend = an.build_trend(store.trend_rows(filters), frm, to, bucket)
    flow = an.flow_summary(store.flow_groups(filters), metric=metric, top=6)
    regions = an.rank_regions(
        store.region_groups(filters, field="exit" if region_field == "exit" else "target"),
        metric=metric,
        top=8,
    )
    return {
        "totals": totals,
        "trend": trend,
        "flow": flow,
        "regions": regions,
        "bucket": bucket,
        "from_ms": frm,
        "to_ms": to,
        "metric": metric,
        "region_field": region_field,
        "generated_at": _now_ms(),
    }


class StatsPanel(QWidget):
    recordsRequested = Signal(object)
    ready = Signal(int, object)

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        self.setObjectName("canvas")
        self.filters = {}
        self._range_index = 1
        self._custom_bounds = None
        self.generation = 0
        self._loading = False
        self.dirty = True
        self._last_request = 0.0
        self._has_data = False
        self._closing = False
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="RouteDesk-Stats"
        )
        self.ready.connect(self._apply_result)
        self._build()
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(280)
        self._debounce.timeout.connect(self._submit_refresh)
        self._timer = QTimer(self)
        self._timer.setInterval(1500)
        self._timer.timeout.connect(self.refresh_if_needed)
        self._timer.start()

    # ---------- layout ----------

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(26, 20, 26, 18)
        root.setSpacing(10)
        root.addWidget(_label("流量统计", "h1"))
        root.addWidget(
            _label(
                "统计来自持续保存的连接历史，不受清空显示影响。目标地区是目标IP的估算；线路出口地区是各线路最近一次公网出口探测的结果，均不能当作每条连接的实时定位。",
                "note",
                True,
            )
        )
        bar_frame = QFrame()
        bar_frame.setObjectName("card")
        bar = QVBoxLayout(bar_frame)
        bar.setContentsMargins(12, 10, 12, 10)
        bar.setSpacing(7)
        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.range_combo = _combo(RANGES)
        self.range_combo.setCurrentIndex(1)
        self.range_combo.setAccessibleName("统计时间范围")
        self.range_combo.setMinimumWidth(104)
        self.result_combo = _combo(["全部结果"] + info.FILTERS[1:])
        self.result_combo.setAccessibleName("结果筛选")
        self.result_combo.setMinimumWidth(102)
        self.metric_combo = _combo(["连接次数", "转发字节"])
        self.metric_combo.setAccessibleName("图表指标")
        self.region_combo = _combo(["目标地区", "线路出口地区"])
        self.region_combo.setAccessibleName("地区排行口径")
        row1.addWidget(self.range_combo)
        row1.addWidget(self.result_combo)
        row1.addWidget(self.metric_combo)
        row1.addWidget(self.region_combo)
        row1.addStretch()
        row1.addWidget(_button("清除筛选", self.clear_filters))
        bar.addLayout(row1)
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.app_combo = _combo(["全部来源"])
        self.route_combo = _combo(["全部线路"])
        self.target_combo = _combo(["全部目标地区"])
        self.exit_combo = _combo(["全部出口地区"])
        for combo, name in (
            (self.app_combo, "来源应用筛选"),
            (self.route_combo, "线路筛选"),
            (self.target_combo, "目标地区筛选"),
            (self.exit_combo, "出口地区筛选"),
        ):
            combo.setAccessibleName(name)
            combo.setMinimumContentsLength(9)
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            row2.addWidget(combo, 1)
        self.updated_label = _label("", "note", True)
        bar.addLayout(row2)
        bar.addWidget(self.updated_label)
        root.addWidget(bar_frame)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("transparent")
        content = QVBoxLayout(body)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(12)
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(9)
        self.kpis = {}
        for key, title in (
            ("total", "连接总数"),
            ("success", "成功率"),
            ("failed", "失败"),
            ("rejected", "规则拒绝"),
            ("up", "上行字节"),
            ("down", "下行字节"),
        ):
            box = QFrame()
            box.setObjectName("kpiCard")
            box.setProperty("tone", key)
            bl = QVBoxLayout(box)
            bl.setContentsMargins(12, 8, 12, 9)
            bl.setSpacing(1)
            bl.addWidget(_label(title, "note"))
            value = _label("—", "kpiValue")
            value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            bl.addWidget(value)
            self.kpis[key] = value
            kpi_row.addWidget(box, 1)
        content.addLayout(kpi_row)
        self.error_label = _label("", "warn", True)
        self.error_label.hide()
        content.addWidget(self.error_label)

        trend_card, tl, self.trend_sub = _card(
            "结果趋势",
            "直连成功、代理或网卡成功、规则拒绝、失败按时间堆叠；可切换为已建立连接的上行和下行字节。",
        )
        self.trend = TrendChart()
        self.trend.segmentClicked.connect(self._trend_filter)
        tl.addWidget(self.trend)
        content.addWidget(trend_card)

        lower = QHBoxLayout()
        lower.setSpacing(12)
        flow_card, fl, self.flow_sub = _card(
            "流量走向",
            "来源应用 → 线路与出口地区 → 目标地区；点击节点可查看符合条件的连接记录。",
        )
        self.flow_chart = FlowChart()
        self.flow_chart.nodeClicked.connect(self._flow_filter)
        fl.addWidget(self.flow_chart, 1)
        lower.addWidget(flow_card, 3)
        region_card, rl, self.region_sub = _card(
            "地区排行",
            "按当前口径显示前八项和“其他”，未知、未探测和探测失败不会从统计中消失。",
        )
        self.region_chart = RegionBarChart()
        self.region_chart.regionClicked.connect(self._region_filter)
        rl.addWidget(self.region_chart, 1)
        lower.addWidget(region_card, 2)
        content.addLayout(lower)
        notes = _label(
            "次数包含进行中的连接；字节为入口转发的上行和下行，含进行中连接截至最近检查点的值。按字节统计时只计已建立连接，不包含运营商重传或计费口径。地区数据：IP Geolocation by DB-IP（https://db-ip.com），DB-IP Lite采用CC BY 4.0许可。",
            "note",
            True,
        )
        content.addWidget(notes)
        content.addStretch()
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        for combo in (self.range_combo, self.result_combo, self.metric_combo, self.region_combo,
                      self.app_combo, self.route_combo, self.target_combo, self.exit_combo):
            combo.currentIndexChanged.connect(self._on_control_changed)

    # ---------- state ----------

    def _current_bounds(self, now=None):
        now = _now_ms() if now is None else int(now)
        text = self.range_combo.currentText()
        if text == "全部历史":
            return None, None
        if text == "自定义…":
            return self._custom_bounds if self._custom_bounds else (now - 86400000, now)
        if text == "今日":
            midnight = datetime.fromtimestamp(now / 1000.0).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            return int(midnight.timestamp() * 1000), now
        spans = {
            "近1小时": 3600_000,
            "近24小时": 24 * 3600_000,
            "近7天": 7 * 24 * 3600_000,
            "近30天": 30 * 24 * 3600_000,
        }
        return now - spans.get(text, 24 * 3600_000), now

    def _collect_filters(self):
        frm, to = self._current_bounds()
        filters = {"from_ms": frm, "to_ms": to}
        if self.result_combo.currentIndex() > 0:
            filters["category"] = self.result_combo.currentIndex() - 1
        for key, combo in (
            ("source_process", self.app_combo),
            ("route_name", self.route_combo),
            ("target_region", self.target_combo),
            ("exit_region", self.exit_combo),
        ):
            value = combo.currentData()
            if value not in (None, ""):
                filters[key] = value
        return filters

    def mark_dirty(self):
        self.dirty = True

    def on_show(self):
        self._populate_options()
        self.dirty = True
        self._debounce.start(10)

    def _populate_options(self):
        try:
            options = self.store.filter_options()
        except Exception:
            options = {}
        for key, combo, label in (
            ("source_process", self.app_combo, "全部来源"),
            ("route_name", self.route_combo, "全部线路"),
            ("target_region", self.target_combo, "全部目标地区"),
            ("exit_region", self.exit_combo, "全部出口地区"),
        ):
            current = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(label, None)
            values = list(options.get(key, []))
            if current not in (None, "") and current not in values:
                values.append(current)
            for value in values:
                combo.addItem(str(value), value)
            idx = combo.findData(current)
            combo.setCurrentIndex(idx if idx >= 0 else 0)
            combo.blockSignals(False)

    @staticmethod
    def _set_combo_data(combo, value):
        idx = combo.findData(value)
        combo.blockSignals(True)
        if idx < 0 and value not in (None, ""):
            combo.addItem(str(value), value)
            idx = combo.count() - 1
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        combo.blockSignals(False)

    def _on_control_changed(self):
        if self.range_combo.currentText() == "自定义…":
            if not self._custom_bounds or self._range_index != self.range_combo.currentIndex():
                if not self._ask_custom_range():
                    self.range_combo.blockSignals(True)
                    self.range_combo.setCurrentIndex(self._range_index)
                    self.range_combo.blockSignals(False)
                    return
        self._range_index = self.range_combo.currentIndex()
        self.dirty = True
        self._debounce.start()

    def _ask_custom_range(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("自定义时间范围")
        dlg.setMinimumWidth(370)
        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)
        layout.addWidget(_label("开始时间（含）", "note"))
        start = QDateTimeEdit(dlg)
        start.setCalendarPopup(True)
        start.setDisplayFormat("yyyy-MM-dd HH:mm")
        start.setDateTime(QDateTime.currentDateTime().addSecs(-86400))
        layout.addWidget(start)
        layout.addWidget(_label("结束时间（不含）", "note"))
        end = QDateTimeEdit(dlg)
        end.setCalendarPopup(True)
        end.setDisplayFormat("yyyy-MM-dd HH:mm")
        end.setDateTime(QDateTime.currentDateTime())
        layout.addWidget(end)
        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(_button("取消", dlg.reject))
        buttons.addWidget(_button("应用", dlg.accept, "main"))
        layout.addLayout(buttons)
        if dlg.exec() != QDialog.Accepted:
            return False
        a = start.dateTime().toMSecsSinceEpoch()
        b = end.dateTime().toMSecsSinceEpoch()
        if b <= a:
            QMessageBox.warning(self, "时间范围", "结束时间必须晚于开始时间。")
            return False
        self._custom_bounds = (a, b)
        return True

    def clear_filters(self):
        for combo in (self.app_combo, self.route_combo, self.target_combo, self.exit_combo):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        self.result_combo.blockSignals(True)
        self.result_combo.setCurrentIndex(0)
        self.result_combo.blockSignals(False)
        self.range_combo.blockSignals(True)
        self.range_combo.setCurrentIndex(1)
        self.range_combo.blockSignals(False)
        self._range_index = 1
        self._custom_bounds = None
        self.dirty = True
        self._debounce.start()

    # ---------- filtering from charts ----------

    def _emit_records(self):
        filters = self._collect_filters()
        filters["include_hidden"] = False
        self.recordsRequested.emit(filters)

    def _trend_filter(self, category):
        self.result_combo.setCurrentIndex(int(category) + 1)
        self._emit_records()

    def _flow_filter(self, col, node):
        if node.get("is_other"):
            return
        if col == 0:
            self._set_combo_data(self.app_combo, node.get("key"))
        elif col == 1:
            self._set_combo_data(self.route_combo, node.get("route"))
            self._set_combo_data(self.exit_combo, node.get("exit_region"))
        else:
            self._set_combo_data(self.target_combo, node.get("region"))
        self._emit_records()

    def _region_filter(self, label):
        if self.region_combo.currentIndex() == 1:
            self._set_combo_data(self.exit_combo, label)
        else:
            self._set_combo_data(self.target_combo, label)
        self._emit_records()

    # ---------- async query ----------

    def refresh_if_needed(self):
        if self._closing or not self.isVisible():
            return
        now = datetime.now().timestamp()
        if self._loading:
            if self.dirty and not self._debounce.isActive():
                self._debounce.start()
            return
        if self.dirty or (now - self._last_request) >= 15.0:
            self.dirty = False
            self._submit_refresh()

    def _submit_refresh(self):
        if self._closing or not self.isVisible() or self._loading or self._executor is None:
            return
        self.dirty = False
        self._loading = True
        self._last_request = datetime.now().timestamp()
        self.generation += 1
        gen = self.generation
        filters = self._collect_filters()
        metric = "bytes" if self.metric_combo.currentIndex() == 1 else "count"
        region_field = "exit" if self.region_combo.currentIndex() == 1 else "target"
        self.updated_label.setText("正在更新统计…")
        store = self.store

        def work():
            try:
                data = _stat_query(store, filters, metric, region_field)
            except Exception as exc:
                data = {"error": str(exc)}
            try:
                self.ready.emit(gen, data)
            except RuntimeError:
                pass

        try:
            self._executor.submit(work)
        except RuntimeError:
            self._loading = False

    def _apply_result(self, gen, data):
        if gen != self.generation:
            return
        self._loading = False
        if "error" in data:
            self.error_label.setText("统计读取失败：" + str(data["error"]))
            self.error_label.show()
            self.updated_label.setText("统计暂不可用，请稍后重试。")
        else:
            self.error_label.hide()
            self._apply(data)
        if self.dirty and self.isVisible():
            self._debounce.start()

    def _apply(self, data):
        totals = data["totals"]
        counts = totals.get("categories", [0, 0, 0, 0])
        self.kpis["total"].setText("{:,}".format(int(totals.get("total", 0))))
        rate = an.success_rate(totals)
        self.kpis["success"].setText("—" if rate is None else "%.1f%%" % rate)
        self.kpis["failed"].setText("{:,}".format(int(counts[3])))
        self.kpis["rejected"].setText("{:,}".format(int(counts[2])))
        self.kpis["up"].setText(an.format_bytes(totals.get("bytes_up", 0)))
        self.kpis["down"].setText(an.format_bytes(totals.get("bytes_down", 0)))
        metric = data["metric"]
        if metric == "bytes":
            self.trend_sub.setText("已建立连接的上行与下行字节按时间堆叠，含进行中连接截至最近检查点的值。")
            self.flow_sub.setText("按转发字节展示来源应用→线路与出口地区→目标地区；点击节点可查看对应记录。")
            self.region_sub.setText("按转发字节显示前八项和其他；未探测、未解析、拒绝和失败等没有字节的类别不会被编造出数值。")
        else:
            self.trend_sub.setText("直连成功、代理或网卡成功、规则拒绝、失败按时间堆叠，含进行中的连接。")
            self.flow_sub.setText("按连接次数展示来源应用→线路与出口地区→目标地区；点击节点可查看对应记录。")
            self.region_sub.setText("按连接次数显示前八项和其他；未解析、未探测、探测失败等按真实类别保留。")
        self.trend.set_data(data["trend"], metric, data["bucket"])
        self.flow_chart.set_data(data["flow"])
        self.region_chart.set_data(data["regions"], metric)
        stamp = datetime.fromtimestamp(int(data["generated_at"]) / 1000.0).strftime("%H:%M:%S")
        self.updated_label.setText(
            "数据更新于 %s · 当前筛选共 %s 条记录 · 清空显示不会改变这里"
            % (stamp, "{:,}".format(int(totals.get("total", 0))))
        )
        self._has_data = int(totals.get("total", 0)) > 0

    def close_panel(self):
        self.prepare_restore()

    def prepare_restore(self):
        self._closing = True
        self._timer.stop()
        self._debounce.stop()
        self.generation += 1
        if self._executor is not None:
            self._executor.shutdown(wait=True, cancel_futures=True)
            self._executor = None
        self._loading = False

    def resume_after_restore(self):
        if self._executor is None:
            self._executor = ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="RouteDesk-Stats"
            )
        self._closing = False
        self.dirty = True
        self._has_data = False
        self._loading = False
        self._timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self.on_show()

    def hideEvent(self, event):
        self._debounce.stop()
        super().hideEvent(event)
