"""PySide6 read-only supervisor window UI."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from ._qt import resolve_qt
from . import viewmodel as vm

QtCore, QtGui, QtWidgets, QT_INFO = resolve_qt()

QEventLoop = QtCore.QEventLoop
QTimer = QtCore.QTimer


APP_QSS = """
QWidget {
    background-color: #161a23;
    color: #e5eaf4;
    font-family: "__FONT_FAMILY__", sans-serif;
    font-size: 13px;
}
QMainWindow, QDialog { background-color: #141821; }
QLabel { background-color: transparent; }
QScrollArea { background-color: transparent; border: none; }
QWidget#scrollInner, QWidget#innerPanel { background-color: transparent; }
QGroupBox {
    background-color: #1c2230;
    border: 1px solid #2e384e;
    border-radius: 8px;
    margin-top: 12px;
    padding: 8px 8px 7px 8px;
    font-weight: bold;
    color: #9ec5ff;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 10px;
    top: 2px;
    padding: 0 6px;
    background-color: #1c2230;
}
QLabel#appTitle { font-size: 20px; font-weight: bold; color: #f2f6ff; }
QLabel#appSubtitle { font-size: 12px; color: #9aa7c2; }
QLabel#sectionHint { font-size: 12px; color: #95a3be; }
QLabel#banner {
    background-color: #1b2838;
    color: #b9d6f7;
    border: 1px solid #2c4361;
    border-radius: 6px;
    padding: 7px 10px;
}
QLabel#daemonPill {
    border-radius: 6px;
    padding: 6px 12px;
    font-weight: bold;
}
QLabel#gatePass {
    background-color: #173f31;
    color: #5eead4;
    border: 1px solid #256e57;
    border-radius: 6px;
    padding: 8px 10px;
    font-weight: bold;
    font-size: 14px;
}
QLabel#gateFail {
    background-color: #4a1d26;
    color: #fda4af;
    border: 1px solid #7f2d3b;
    border-radius: 6px;
    padding: 8px 10px;
    font-weight: bold;
    font-size: 14px;
}
QLabel#gateNone {
    background-color: #262d3b;
    color: #cbd5e1;
    border: 1px solid #3b475d;
    border-radius: 6px;
    padding: 8px 10px;
}
QLabel#stepBadge {
    border-radius: 5px;
    padding: 6px 6px;
    font-weight: bold;
    font-size: 12px;
}
QLabel#stepDone { background-color: #173f31; color: #5eead4; border: 1px solid #256e57; }
QLabel#stepCurrent { background-color: #1e3a5f; color: #93c5fd; border: 1px solid #3b82f6; }
QLabel#stepTodo { background-color: #222938; color: #8491ab; border: 1px solid #333e54; }
QLabel#stageBanner {
    background-color: #1f2c44;
    color: #e0ecff;
    border: 1px solid #355282;
    border-radius: 6px;
    padding: 8px 10px;
    font-weight: bold;
}
QTreeWidget, QTableWidget {
    background-color: #181d28;
    alternate-background-color: #1d2330;
    border: 1px solid #2c3548;
    border-radius: 6px;
    gridline-color: #252d3d;
    selection-background-color: #2b4674;
    selection-color: #ffffff;
    outline: none;
}
QTreeWidget::item, QTableWidget::item { height: 28px; padding-left: 4px; }
QTreeWidget::item:selected, QTableWidget::item:selected { background-color: #2b4674; color: #ffffff; }
QHeaderView::section {
    background-color: #232b3b;
    color: #c4d0e6;
    padding: 7px 6px;
    border: none;
    border-right: 1px solid #2d374b;
    border-bottom: 1px solid #334059;
    font-weight: bold;
}
QTabWidget::pane {
    border: 1px solid #2d364a;
    border-radius: 6px;
    background-color: #181d28;
    top: -1px;
}
QTabBar::tab {
    background-color: #202737;
    color: #b7c3da;
    padding: 8px 16px;
    margin-right: 3px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    border: 1px solid #2d364a;
    border-bottom: none;
}
QTabBar::tab:selected { background-color: #263657; color: #ffffff; font-weight: bold; }
QPushButton {
    background-color: #2a3d63;
    color: #f1f5ff;
    border: 1px solid #3f5a92;
    border-radius: 5px;
    padding: 6px 13px;
    font-weight: bold;
}
QPushButton:hover { background-color: #36508a; }
QPushButton:pressed { background-color: #223252; }
QPushButton#secondaryBtn { background-color: #232b3b; border-color: #394660; font-weight: normal; }
QPushButton#secondaryBtn:hover { background-color: #2e3950; }
QLineEdit, QComboBox {
    background-color: #11151d;
    border: 1px solid #35415a;
    border-radius: 5px;
    padding: 5px 8px;
    color: #e6ecf7;
}
QComboBox QAbstractItemView { background-color: #1c2230; color: #e6ecf7; selection-background-color: #2b4674; }
QSplitter::handle { background-color: #232b3b; }
QStatusBar { background-color: #11151d; color: #9aa7c2; border-top: 1px solid #242c3d; }
QScrollBar:vertical { background: #161b25; width: 10px; margin: 0; }
QScrollBar::handle:vertical { background: #3a475f; border-radius: 4px; min-height: 24px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
"""


def _selectable_label(text: str = "", word_wrap: bool = True) -> Any:
    lbl = QtWidgets.QLabel(text)
    lbl.setWordWrap(word_wrap)
    lbl.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
    lbl.setMinimumWidth(0)
    lbl.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
    return lbl


class PreviewCanvas(QtWidgets.QLabel):
    """Aspect-ratio-preserving pixmap canvas with downscaled decode and signature caching."""

    def __init__(self, parent: Any = None) -> None:
        super().__init__(parent)
        self.setAlignment(QtCore.Qt.AlignCenter)
        self.setMinimumSize(420, 300)
        self.setStyleSheet("background-color: #0f131b; border: 1px solid #2b3549; border-radius: 6px; color: #8c99b4;")
        self.setText("暂无预览图（引擎生成预览后将自动显示）")
        self._pixmap = None
        self._src_path = ""
        self._sig = None

    def current_path(self) -> str:
        return self._src_path

    def set_source_path(self, path: str, force: bool = False) -> None:
        self._src_path = str(path or "")
        if not self._src_path or not Path(self._src_path).is_file():
            self._pixmap = None
            self._sig = None
            self.setPixmap(QtGui.QPixmap())
            self.setText("该视图暂无已生成的图片\n（预览由外部 Agent 执行试算/导出后产生）")
            return
        p = Path(self._src_path)
        try:
            st = p.stat()
            sig = (st.st_size, st.st_mtime_ns)
        except OSError:
            sig = None
        if not force and self._pixmap is not None and sig == self._sig:
            self._apply_scale()
            return

        reader = QtGui.QImageReader(self._src_path)
        reader.setAutoTransform(True)
        sz = reader.size()
        if sz.isValid():
            target = sz
            max_w, max_h = 1800, 1150
            if sz.width() > max_w or sz.height() > max_h:
                target = sz.scaled(max_w, max_h, QtCore.Qt.KeepAspectRatio)
                reader.setScaledSize(target)
        img = reader.read()
        if img.isNull():
            self._pixmap = None
            self._sig = None
            self.setPixmap(QtGui.QPixmap())
            self.setText(f"图片解码失败：\n{p.name}\n{reader.errorString()}")
            return
        self._pixmap = QtGui.QPixmap.fromImage(img)
        self._sig = sig
        self.setToolTip(self._src_path)
        self._apply_scale()

    def _apply_scale(self) -> None:
        if self._pixmap is None or self._pixmap.isNull():
            return
        area = self.size() - QtCore.QSize(16, 16)
        if area.width() < 32 or area.height() < 32:
            return
        scaled = self._pixmap.scaled(area, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation)
        self.setPixmap(scaled)

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 (Qt API)
        super().resizeEvent(event)
        self._apply_scale()


class _Bridge(QtCore.QObject):
    snapshot_ready = QtCore.Signal(object)


class SupervisorWindow(QtWidgets.QMainWindow):
    def __init__(
        self,
        repo_root: Path,
        extra_paths: list[str] | None = None,
        auto_refresh_seconds: int = 5,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self.repo_root = Path(repo_root)
        self.extra_paths: list[str] = list(extra_paths or [])
        self.projects: list[dict[str, Any]] = []
        self.batches: list[dict[str, Any]] = []
        self.errors: list[str] = []
        self.processes: list[dict[str, Any]] = []
        self.daemon_status: dict[str, Any] = {}
        self._suppress_selection = False
        self._refresh_busy = False
        self._bridge = _Bridge(self)
        self._bridge.snapshot_ready.connect(self._on_snapshot_ready)

        self.setWindowTitle("修图引擎监工窗口（只读 · 外部 Agent 决策） — Photo Engine Supervisor")
        self.setMinimumSize(1280, 820)
        self.resize(1560, 960)

        self._build_ui()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh_all)
        if auto_refresh_seconds and int(auto_refresh_seconds) > 0:
            self.timer.start(int(auto_refresh_seconds) * 1000)

    # ------------------------------------------------------------------ UI building
    def _build_ui(self) -> None:
        central = QtWidgets.QWidget(self)
        self.setCentralWidget(central)
        root_lay = QtWidgets.QVBoxLayout(central)
        root_lay.setContentsMargins(12, 10, 12, 8)
        root_lay.setSpacing(8)

        # Header row
        hdr = QtWidgets.QHBoxLayout()
        title_col = QtWidgets.QVBoxLayout()
        title_lbl = QtWidgets.QLabel("修图引擎监工窗口")
        title_lbl.setObjectName("appTitle")
        sub_lbl = QtWidgets.QLabel("Photo Retouch Engine · Supervisor（只读观察：外部 AI 看图决策，人在对话中确认）")
        sub_lbl.setObjectName("appSubtitle")
        title_col.addWidget(title_lbl)
        title_col.addWidget(sub_lbl)
        hdr.addLayout(title_col, 1)

        self.daemon_pill = QtWidgets.QLabel("daemon 状态检测中…")
        self.daemon_pill.setObjectName("daemonPill")
        self.daemon_pill.setStyleSheet("background-color:#262d3b;color:#cbd5e1;border:1px solid #3b475d;")
        hdr.addWidget(self.daemon_pill)

        self.btn_refresh = QtWidgets.QPushButton("立即刷新")
        self.btn_refresh.clicked.connect(self.refresh_all)
        hdr.addWidget(self.btn_refresh)

        self.auto_combo = QtWidgets.QComboBox()
        for label, secs in (("手动刷新", 0), ("每 5 秒刷新", 5), ("每 10 秒刷新", 10), ("每 30 秒刷新", 30)):
            self.auto_combo.addItem(label, secs)
        idx = max(0, self.auto_combo.findData(5))
        self.auto_combo.setCurrentIndex(idx)
        self.auto_combo.currentIndexChanged.connect(self._on_auto_changed)
        hdr.addWidget(self.auto_combo)
        root_lay.addLayout(hdr)

        # Watch roots / filter toolbar
        bar = QtWidgets.QHBoxLayout()
        self.btn_add_watch = QtWidgets.QPushButton("添加监看目录…")
        self.btn_add_watch.setObjectName("secondaryBtn")
        self.btn_add_watch.clicked.connect(self._on_add_watch_dir)
        bar.addWidget(self.btn_add_watch)

        self.btn_remove_watch = QtWidgets.QPushButton("清空自定义目录")
        self.btn_remove_watch.setObjectName("secondaryBtn")
        self.btn_remove_watch.clicked.connect(self._on_clear_watch_dirs)
        bar.addWidget(self.btn_remove_watch)

        self.filter_edit = QtWidgets.QLineEdit()
        self.filter_edit.setPlaceholderText("筛选：项目名 / 源片名 / 批次状态 / 路径关键字…")
        self.filter_edit.textChanged.connect(self._rebuild_left_trees)
        bar.addWidget(self.filter_edit, 1)

        self.watch_summary_lbl = QtWidgets.QLabel("")
        self.watch_summary_lbl.setObjectName("sectionHint")
        bar.addWidget(self.watch_summary_lbl)
        root_lay.addLayout(bar)

        # Banner
        banner = QtWidgets.QLabel(
            "只读边界：只读取 state.json / 报告 / 已有渲染预览，绝不写 state.json 或改变 state_token，不读取 RAW 原片字节，不代替你在对话里选方案或点批准。"
        )
        banner.setObjectName("banner")
        banner.setWordWrap(True)
        root_lay.addWidget(banner)

        # Main horizontal splitter: left navigation / right details
        main_split = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        main_split.setChildrenCollapsible(False)
        root_lay.addWidget(main_split, 1)

        self.left_tabs = QtWidgets.QTabWidget()
        self.left_tabs.setMinimumWidth(420)
        self.left_tabs.setMaximumWidth(720)

        self.proj_tree = QtWidgets.QTreeWidget()
        self.proj_tree.setTextElideMode(QtCore.Qt.ElideMiddle)

        self.proj_tree.setColumnCount(4)
        self.proj_tree.setHeaderLabels(["项目 ID", "源片", "质量门", "占用"])
        self.proj_tree.setAlternatingRowColors(True)
        self.proj_tree.setRootIsDecorated(False)
        self.proj_tree.setColumnWidth(0, 210)
        self.proj_tree.setColumnWidth(1, 108)
        self.proj_tree.setColumnWidth(2, 58)
        self.proj_tree.setColumnWidth(3, 58)
        self.proj_tree.itemSelectionChanged.connect(self._on_left_selection)
        self.proj_tree.itemDoubleClicked.connect(lambda *_: self._open_selected_folder())

        self.batch_tree = QtWidgets.QTreeWidget()
        self.batch_tree.setTextElideMode(QtCore.Qt.ElideMiddle)
        self.batch_tree.setColumnCount(3)
        self.batch_tree.setHeaderLabels(["批次目录", "状态", "阶段"])
        self.batch_tree.setAlternatingRowColors(True)
        self.batch_tree.setRootIsDecorated(False)
        self.batch_tree.setColumnWidth(0, 225)
        self.batch_tree.setColumnWidth(1, 120)
        self.batch_tree.setColumnWidth(2, 60)
        self.batch_tree.itemSelectionChanged.connect(self._on_left_selection)
        self.batch_tree.itemDoubleClicked.connect(lambda *_: self._open_selected_folder())

        self.left_tabs.addTab(self.proj_tree, "项目 (0)")
        self.left_tabs.addTab(self.batch_tree, "批量审批 (0)")
        self.left_tabs.currentChanged.connect(self._on_left_tab_changed)
        main_split.addWidget(self.left_tabs)

        # Right inspector tabs
        self.right_tabs = QtWidgets.QTabWidget()
        self.right_tabs.addTab(self._build_project_page(), "项目详情")
        self.right_tabs.addTab(self._build_batch_page(), "批量审批详情")
        self.right_tabs.addTab(self._build_process_page(), "引擎进程与 daemon")
        main_split.addWidget(self.right_tabs)
        main_split.setStretchFactor(0, 0)
        main_split.setStretchFactor(1, 1)
        main_split.setSizes([470, 1080])

        self.status_label = QtWidgets.QLabel("")
        self.statusBar().addWidget(self.status_label, 1)
        self.statusBar().showMessage("就绪")

    def _build_project_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(6, 6, 6, 6)
        split = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        split.setChildrenCollapsible(False)
        lay.addWidget(split)

        # Left info column
        left_scroll = QtWidgets.QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        left_scroll.viewport().setStyleSheet("background-color: transparent;")
        left_inner = QtWidgets.QWidget()
        left_inner.setObjectName("scrollInner")
        left_lay = QtWidgets.QVBoxLayout(left_inner)
        left_lay.setContentsMargins(2, 2, 6, 2)
        left_lay.setSpacing(5)
        left_scroll.setWidget(left_inner)

        info_box = QtWidgets.QGroupBox("项目与状态")
        form = QtWidgets.QFormLayout(info_box)
        form.setLabelAlignment(QtCore.Qt.AlignRight)
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(4)
        form.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)

        self.p_source_lbl = _selectable_label("-")
        self.p_dir_lbl = _selectable_label("-")
        self.p_dims_lbl = _selectable_label("-")
        self.p_scene_lbl = _selectable_label("-")
        self.p_branch_lbl = _selectable_label("-")
        self.p_updated_lbl = _selectable_label("-")
        self.p_busy_lbl = _selectable_label("-")

        tok_row = QtWidgets.QHBoxLayout()
        self.p_token_edit = QtWidgets.QLineEdit("-")
        self.p_token_edit.setReadOnly(True)
        self.p_token_edit.setMinimumWidth(120)
        self.p_token_edit.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        self.p_token_edit.setStyleSheet('font-family: Consolas, monospace; font-size: 12px;')
        btn_copy_tok = QtWidgets.QPushButton("复制")
        btn_copy_tok.setObjectName("secondaryBtn")
        btn_copy_tok.clicked.connect(self._copy_project_token)
        tok_row.addWidget(self.p_token_edit, 1)
        tok_row.addWidget(btn_copy_tok)
        tok_wrap = QtWidgets.QWidget()
        tok_wrap.setObjectName("innerPanel")
        tok_wrap.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        tok_wrap.setLayout(tok_row)
        tok_row.setContentsMargins(0, 0, 0, 0)

        form.addRow("源文件：", self.p_source_lbl)
        form.addRow("项目目录：", self.p_dir_lbl)
        form.addRow("原片/工作尺寸：", self.p_dims_lbl)
        form.addRow("场景 / 解码：", self.p_scene_lbl)
        form.addRow("活动分支：", self.p_branch_lbl)
        form.addRow("state_token：", tok_wrap)
        form.addRow("更新时间：", self.p_updated_lbl)
        form.addRow("占用锁状态：", self.p_busy_lbl)
        left_lay.addWidget(info_box)

        gate_box = QtWidgets.QGroupBox("最近修容报告与质量门（引擎缓存产物）")
        glay = QtWidgets.QVBoxLayout(gate_box)
        self.p_gate_banner = QtWidgets.QLabel("尚无修容缓存报告")
        self.p_gate_banner.setObjectName("gateNone")
        self.p_gate_banner.setWordWrap(True)
        glay.addWidget(self.p_gate_banner)
        gform = QtWidgets.QFormLayout()
        gform.setLabelAlignment(QtCore.Qt.AlignRight)
        gform.setVerticalSpacing(3)
        gform.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        self.p_gate_face_lbl = _selectable_label("-")
        self.p_gate_sub_lbl = _selectable_label("-")
        self.p_gate_post_lbl = _selectable_label("-")
        self.p_gate_energy_lbl = _selectable_label("-")
        self.p_gate_file_lbl = _selectable_label("-")
        gform.addRow("人脸 / 轮廓预设：", self.p_gate_face_lbl)
        gform.addRow("子模块：", self.p_gate_sub_lbl)
        gform.addRow("形变硬指标：", self.p_gate_post_lbl)
        gform.addRow("皮肤纹理能量比：", self.p_gate_energy_lbl)
        gform.addRow("报告来源：", self.p_gate_file_lbl)
        glay.addLayout(gform)
        left_lay.addWidget(gate_box)

        stack_box = QtWidgets.QGroupBox("EditStack 活跃栈（游标内，顺序 cleanup→retouch→color→snow）")
        sly = QtWidgets.QVBoxLayout(stack_box)
        self.p_stack_table = QtWidgets.QTableWidget(0, 5)
        self.p_stack_table.setHorizontalHeaderLabels(["#", "类型", "标签", "状态/强度", "关键参数"])
        self.p_stack_table.verticalHeader().setVisible(False)
        self.p_stack_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.p_stack_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.p_stack_table.setMinimumHeight(100)
        self.p_stack_table.setMaximumHeight(150)
        self.p_stack_table.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        self.p_stack_table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        self.p_stack_table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        self.p_stack_table.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.Stretch)
        self.p_stack_table.horizontalHeader().setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeToContents)
        self.p_stack_table.horizontalHeader().setSectionResizeMode(4, QtWidgets.QHeaderView.Stretch)
        sly.addWidget(self.p_stack_table)
        self.p_stack_note = QtWidgets.QLabel("")
        self.p_stack_note.setObjectName("sectionHint")
        sly.addWidget(self.p_stack_note)
        left_lay.addWidget(stack_box)
        left_lay.addStretch(1)

        left_wrap = QtWidgets.QWidget()
        left_wrap.setObjectName("innerPanel")
        lw_lay = QtWidgets.QVBoxLayout(left_wrap)
        lw_lay.setContentsMargins(0, 0, 0, 0)
        lw_lay.setSpacing(4)
        lw_lay.addWidget(left_scroll, 1)
        lw_lay.addWidget(self._folder_row("打开项目目录", self._open_selected_folder, "打开预览目录", self._open_project_previews), 0)
        split.addWidget(left_wrap)

        # Right preview column
        right_col = QtWidgets.QWidget()
        right_col.setObjectName("innerPanel")
        rc_lay = QtWidgets.QVBoxLayout(right_col)
        rc_lay.setContentsMargins(4, 2, 2, 2)
        self.p_preview_combo = QtWidgets.QComboBox()
        self.p_preview_combo.currentIndexChanged.connect(self._on_project_preview_combo)
        rc_lay.addWidget(self.p_preview_combo)
        hint = QtWidgets.QLabel("以下为引擎已渲染的预览产物；是否满意、选哪套方案请在豆包 / DSH 对话中确认。")
        hint.setObjectName("sectionHint")
        hint.setWordWrap(True)
        rc_lay.addWidget(hint)
        self.p_canvas = PreviewCanvas()
        rc_lay.addWidget(self.p_canvas, 1)
        split.addWidget(right_col)

        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([560, 900])
        return page

    def _build_batch_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(6, 6, 6, 6)
        split = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        split.setChildrenCollapsible(False)
        lay.addWidget(split)

        left_scroll = QtWidgets.QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        left_scroll.viewport().setStyleSheet("background-color: transparent;")
        left_inner = QtWidgets.QWidget()
        left_inner.setObjectName("scrollInner")
        left_lay = QtWidgets.QVBoxLayout(left_inner)
        left_lay.setContentsMargins(2, 2, 6, 2)
        left_lay.setSpacing(6)
        left_scroll.setWidget(left_inner)

        prog_box = QtWidgets.QGroupBox("批量审批状态机（只读映射 job.json）")
        pbl = QtWidgets.QVBoxLayout(prog_box)
        steps_row = QtWidgets.QHBoxLayout()
        self.b_step_labels: list[Any] = []
        for txt in ("① 提案", "② 交付", "③ 批准", "④ 导出"):
            s = QtWidgets.QLabel(txt)
            s.setObjectName("stepBadge")
            s.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
            s.setAlignment(QtCore.Qt.AlignCenter)
            steps_row.addWidget(s, 1)
            self.b_step_labels.append(s)
        pbl.addLayout(steps_row)
        self.b_stage_banner = QtWidgets.QLabel("-")
        self.b_stage_banner.setObjectName("stageBanner")
        self.b_stage_banner.setWordWrap(True)
        pbl.addWidget(self.b_stage_banner)
        left_lay.addWidget(prog_box)

        binfo_box = QtWidgets.QGroupBox("批次信息")
        bform = QtWidgets.QFormLayout(binfo_box)
        bform.setLabelAlignment(QtCore.Qt.AlignRight)
        bform.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        self.b_id_lbl = _selectable_label("-")
        self.b_status_lbl = _selectable_label("-")
        self.b_sel_lbl = _selectable_label("-")
        self.b_deliv_lbl = _selectable_label("-")
        self.b_cnt_lbl = _selectable_label("-")
        self.b_upd_lbl = _selectable_label("-")
        self.b_dir_lbl = _selectable_label("-")
        bform.addRow("批次 ID：", self.b_id_lbl)
        bform.addRow("status / 批准：", self.b_status_lbl)
        bform.addRow("选定方案：", self.b_sel_lbl)
        bform.addRow("预览交付登记：", self.b_deliv_lbl)
        bform.addRow("图片数量：", self.b_cnt_lbl)
        bform.addRow("更新时间：", self.b_upd_lbl)
        bform.addRow("批次目录：", self.b_dir_lbl)
        left_lay.addWidget(binfo_box)

        scheme_box = QtWidgets.QGroupBox("方案列表（proposals.json）")
        sm_lay = QtWidgets.QVBoxLayout(scheme_box)
        self.b_scheme_table = QtWidgets.QTableWidget(0, 3)
        self.b_scheme_table.setHorizontalHeaderLabels(["方案", "名称", "预设 / 轮廓"])
        self.b_scheme_table.verticalHeader().setVisible(False)
        self.b_scheme_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.b_scheme_table.setMinimumHeight(90)
        self.b_scheme_table.setMaximumHeight(175)
        self.b_scheme_table.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
        self.b_scheme_table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        self.b_scheme_table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        self.b_scheme_table.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.Stretch)
        sm_lay.addWidget(self.b_scheme_table)
        left_lay.addWidget(scheme_box)

        rep_box = QtWidgets.QGroupBox("导出与核验报告（final-report.json）")
        rl = QtWidgets.QVBoxLayout(rep_box)
        self.b_report_lbl = _selectable_label("-")
        rl.addWidget(self.b_report_lbl)
        left_lay.addWidget(rep_box)
        left_lay.addStretch(1)

        left_wrap = QtWidgets.QWidget()
        left_wrap.setObjectName("innerPanel")
        lw_lay = QtWidgets.QVBoxLayout(left_wrap)
        lw_lay.setContentsMargins(0, 0, 0, 0)
        lw_lay.setSpacing(4)
        lw_lay.addWidget(left_scroll, 1)
        lw_lay.addWidget(self._folder_row("打开批次目录", self._open_selected_folder, "打开方案预览目录", self._open_batch_schemes), 0)
        split.addWidget(left_wrap)

        right_col = QtWidgets.QWidget()
        right_col.setObjectName("innerPanel")
        rc_lay = QtWidgets.QVBoxLayout(right_col)
        rc_lay.setContentsMargins(4, 2, 2, 2)
        self.b_preview_combo = QtWidgets.QComboBox()
        self.b_preview_combo.currentIndexChanged.connect(self._on_batch_preview_combo)
        rc_lay.addWidget(self.b_preview_combo)
        hint = QtWidgets.QLabel("批量预览与面部统一细节对比图。批准动作必须来自对话中的真实用户确认。")
        hint.setObjectName("sectionHint")
        rc_lay.addWidget(hint)
        self.b_canvas = PreviewCanvas()
        rc_lay.addWidget(self.b_canvas, 1)
        split.addWidget(right_col)

        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([560, 900])
        return page

    def _build_process_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(10, 10, 10, 10)

        box = QtWidgets.QGroupBox("daemon 常驻服务状态（只读探测）")
        bl = QtWidgets.QVBoxLayout(box)
        self.d_daemon_lbl = QtWidgets.QLabel("-")
        self.d_daemon_lbl.setWordWrap(True)
        self.d_daemon_lbl.setStyleSheet("font-size:14px;font-weight:bold;")
        bl.addWidget(self.d_daemon_lbl)
        note = QtWidgets.QLabel(
            "说明：引擎推荐以 --local 模式直接跑 CLI 单步（无常驻 daemon），此时 daemon 显示“未运行”完全正常；"
            "当 DSH / 豆包正在调用引擎 CLI 或 MCP 时，下方进程表会实时列出对应的 python 进程。"
        )
        note.setObjectName("sectionHint")
        note.setWordWrap(True)
        bl.addWidget(note)
        lay.addWidget(box)

        pbox = QtWidgets.QGroupBox("当前运行中的引擎进程（photo_engine CLI / daemon / MCP）")
        pl = QtWidgets.QVBoxLayout(pbox)
        self.d_proc_table = QtWidgets.QTableWidget(0, 5)
        self.d_proc_table.setHorizontalHeaderLabels(["PID", "角色", "内存 (MB)", "已运行 (分)", "命令行"])
        self.d_proc_table.verticalHeader().setVisible(False)
        self.d_proc_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.d_proc_table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        self.d_proc_table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        self.d_proc_table.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
        self.d_proc_table.horizontalHeader().setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeToContents)
        self.d_proc_table.horizontalHeader().setSectionResizeMode(4, QtWidgets.QHeaderView.Stretch)
        pl.addWidget(self.d_proc_table)
        lay.addWidget(pbox, 1)
        return page

    def _folder_row(self, t1: str, cb1: Any, t2: str, cb2: Any) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        h = QtWidgets.QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        b1 = QtWidgets.QPushButton(t1)
        b1.setObjectName("secondaryBtn")
        b1.setMinimumHeight(32)
        b1.setMinimumWidth(104)
        b1.clicked.connect(cb1)
        b2 = QtWidgets.QPushButton(t2)
        b2.setObjectName("secondaryBtn")
        b2.setMinimumHeight(32)
        b2.setMinimumWidth(118)
        b2.clicked.connect(cb2)
        h.addWidget(b1)
        h.addWidget(b2)
        h.addStretch(1)
        return w

    # ------------------------------------------------------------------ actions & refresh
    def _on_auto_changed(self, idx: int) -> None:
        secs = int(self.auto_combo.itemData(idx) or 0)
        self.timer.stop()
        if secs > 0:
            self.timer.start(secs * 1000)

    def _on_add_watch_dir(self) -> None:
        path = QtWidgets.QFileDialog.getExistingDirectory(self, "选择项目目录 / 项目根目录 / 批量目录", str(self.repo_root))
        if path and path not in self.extra_paths:
            self.extra_paths.append(path)
            self.refresh_all()

    def _on_clear_watch_dirs(self) -> None:
        self.extra_paths.clear()
        self.refresh_all()

    def refresh_all(self, force_preview: bool = False) -> None:
        """Non-blocking UI entry point: collects pure-Python data in a daemon worker thread."""
        if self._refresh_busy:
            return
        self._refresh_busy = True
        import threading

        extra_snapshot = list(self.extra_paths)
        repo_root = self.repo_root

        def _worker() -> None:
            try:
                snap = vm.collect_snapshot(repo_root, extra_snapshot, check_http=False)
                payload: dict[str, Any] = {"ok": True, "snap": snap, "force_preview": force_preview}
            except Exception as exc:
                payload = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "force_preview": force_preview}
            try:
                self._bridge.snapshot_ready.emit(payload)
            except Exception:
                pass

        t = threading.Thread(target=_worker, name="supervisor-collector", daemon=True)
        t.start()

    def refresh_sync(self, force_preview: bool = False) -> None:
        """Deterministic synchronous refresh used by self-test and tests."""
        snap = vm.collect_snapshot(self.repo_root, list(self.extra_paths), check_http=False)
        self._apply_snapshot_data(snap, force_preview=force_preview)

    def _on_snapshot_ready(self, payload: dict[str, Any]) -> None:
        self._refresh_busy = False
        if payload.get("ok"):
            self._apply_snapshot_data(payload["snap"], force_preview=bool(payload.get("force_preview")))

    def _apply_snapshot_data(self, snap: dict[str, Any], force_preview: bool = False) -> None:
        t0 = time.perf_counter()
        self.projects = list(snap.get("projects") or [])
        self.batches = list(snap.get("batches") or [])
        self.errors = list(snap.get("errors") or [])
        self.daemon_status = dict(snap.get("daemon_status") or {})
        self.processes = list(snap.get("processes") or [])

        self.left_tabs.setTabText(0, f"项目 ({len(self.projects)})")
        self.left_tabs.setTabText(1, f"批量审批 ({len(self.batches)})")

        if self.daemon_status.get("running"):
            self.daemon_pill.setText("● " + str(self.daemon_status.get("text")))
            self.daemon_pill.setStyleSheet("background-color:#173f31;color:#5eead4;border:1px solid #256e57;")
        else:
            self.daemon_pill.setText("● daemon 未运行（--local 正常）")
            self.daemon_pill.setStyleSheet("background-color:#262d3b;color:#cbd5e1;border:1px solid #3b475d;")
        self.d_daemon_lbl.setText(str(self.daemon_status.get("text") or "-"))

        self.watch_summary_lbl.setText(
            f"自定义监看 {len(self.extra_paths)} 个" if self.extra_paths else "默认监听仓库 projects / project_index"
        )
        self.watch_summary_lbl.setToolTip("\n".join(self.extra_paths) if self.extra_paths else "")

        self._rebuild_left_trees(keep_selection=True)
        self._populate_process_table()

        rt = self.right_tabs.currentIndex()
        if rt == 0 and self.projects:
            cur_p = self._selected_project_summary()
            if cur_p:
                self._populate_project_detail(cur_p, force_preview=force_preview)
        elif rt == 1 and self.batches:
            cur_b = self._selected_batch_summary()
            if cur_b:
                self._populate_batch_detail(cur_b, force_preview=force_preview)

        dt_ms = (time.perf_counter() - t0) * 1000.0
        c_ms = (snap.get("timings_ms") or {}).get("total", "?")
        msg = (
            f"上次刷新：{time.strftime('%H:%M:%S')} · 采集 {c_ms} ms / 界面更新 {dt_ms:.0f} ms · "
            f"项目 {len(self.projects)} 个 · 批量 {len(self.batches)} 个 · 运行中引擎进程 {len(self.processes)} 个"
        )
        if self.errors:
            msg += f" · 提示/跳过 {len(self.errors)} 条（悬停查看）"
            self.status_label.setToolTip("\n".join(self.errors[:50]))
        else:
            self.status_label.setToolTip("")
        self.status_label.setText(msg)

    def closeEvent(self, event: Any) -> None:  # noqa: N802 (Qt API)
        self.timer.stop()
        super().closeEvent(event)

    def _rebuild_left_trees(self, keep_selection: bool = True) -> None:
        old_p = self._current_tree_dir(self.proj_tree) if keep_selection else ""
        old_b = self._current_tree_dir(self.batch_tree) if keep_selection else ""
        query = self.filter_edit.text() if hasattr(self, "filter_edit") else ""

        self._suppress_selection = True
        try:
            self.proj_tree.clear()
            f_projs = vm.filter_items(self.projects, query, ("project_id", "source_name", "project_dir", "source_path", "state_token"))
            for s in f_projs:
                rrep = s.get("retouch_report") or {}
                gp = rrep.get("gate_pass")
                gate_txt = "PASS" if gp is True else ("FAIL" if gp is False else "—")
                busy_txt = "占用" if s["busy"]["locked"] and not s["busy"].get("stale") else ("残留" if s["busy"]["locked"] else "空闲")
                item = QtWidgets.QTreeWidgetItem([str(s["project_id"]), str(s["source_name"]), gate_txt, busy_txt])
                item.setData(0, QtCore.Qt.UserRole, s["project_dir"])
                item.setToolTip(0, f"{s['project_id']}\n源片：{s['source_name']}\n栈操作：{s['active_op_count']} 项\n目录：{s['project_dir']}\n更新：{s['updated_at_text']}")
                item.setToolTip(1, str(s["source_path"]))
                if gp is False:
                    item.setForeground(2, QtGui.QBrush(QtGui.QColor("#fda4af")))
                elif gp is True:
                    item.setForeground(2, QtGui.QBrush(QtGui.QColor("#5eead4")))
                self.proj_tree.addTopLevelItem(item)
                if s["project_dir"] == old_p:
                    self.proj_tree.setCurrentItem(item)

            self.batch_tree.clear()
            f_bats = vm.filter_items(self.batches, query, ("batch_id", "status", "stage_text", "batch_dir", "batch_dir_name"))
            for s in f_bats:
                busy_txt = "占用" if s["busy"]["locked"] and not s["busy"].get("stale") else ("残留" if s["busy"]["locked"] else "空闲")
                item = QtWidgets.QTreeWidgetItem([s["batch_dir_name"], s["status"], f"{s['step']}/4"])
                item.setData(0, QtCore.Qt.UserRole, s["batch_dir"])
                item.setToolTip(0, f"{s['batch_dir']}\n{s['stage_text']}")
                self.batch_tree.addTopLevelItem(item)
                if s["batch_dir"] == old_b:
                    self.batch_tree.setCurrentItem(item)
        finally:
            self._suppress_selection = False

        # Ensure a selection exists on the active left tab
        active_tree = self.batch_tree if self.left_tabs.currentIndex() == 1 else self.proj_tree
        if active_tree.topLevelItemCount() > 0 and active_tree.currentItem() is None:
            active_tree.setCurrentItem(active_tree.topLevelItem(0))
        self._on_left_selection()

    @staticmethod
    def _current_tree_dir(tree: Any) -> str:
        it = tree.currentItem()
        return str(it.data(0, QtCore.Qt.UserRole)) if it is not None else ""

    def _selected_project_summary(self) -> dict[str, Any] | None:
        d = self._current_tree_dir(self.proj_tree)
        for s in self.projects:
            if s["project_dir"] == d:
                return s
        return self.projects[0] if self.projects else None

    def _selected_batch_summary(self) -> dict[str, Any] | None:
        d = self._current_tree_dir(self.batch_tree)
        for s in self.batches:
            if s["batch_dir"] == d:
                return s
        return self.batches[0] if self.batches else None

    def _on_left_tab_changed(self, index: int) -> None:
        if index == 0 and self.right_tabs.currentIndex() != 0:
            self.right_tabs.setCurrentIndex(0)
        elif index == 1 and self.right_tabs.currentIndex() != 1:
            self.right_tabs.setCurrentIndex(1)
        self._on_left_selection()

    def _on_left_selection(self) -> None:
        if self._suppress_selection:
            return
        idx = self.left_tabs.currentIndex()
        if idx == 0:
            s = self._selected_project_summary()
            if s:
                self._populate_project_detail(s)
        elif idx == 1:
            s = self._selected_batch_summary()
            if s:
                self._populate_batch_detail(s)

    def _populate_project_detail(self, s: dict[str, Any], force_preview: bool = False) -> None:
        self._active_project = s
        self.p_source_lbl.setText(f"{s['source_path']}" + ("" if s["source_exists"] else "  [原片路径当前不可见]"))
        self.p_source_lbl.setToolTip(s["source_path"])
        ms = str(s.get("metadata_source_path") or "")
        self.p_dir_lbl.setText(s["project_dir"] + ("\n[警告：从 state.json.bak 备份恢复显示]" if s.get("used_backup") else ""))
        self.p_dir_lbl.setToolTip(f"项目目录: {s['project_dir']}\nEXIF 供体: {ms}\n源 SHA-256: {s['source_sha256']}")
        self.p_dims_lbl.setText(f"{s['original_dimensions']} → {s['working_dimensions']}")
        self.p_scene_lbl.setText(f"{s['scene']} / {s['decode_backend'] or '-'}")
        self.p_branch_lbl.setText(f"{s['active_branch']}（共 {s['branch_count']} 个分支） · revision={s['revision']}")
        self.p_branch_lbl.setToolTip("所有分支：" + ", ".join(s["branch_names"]))
        self.p_token_edit.setText(str(s["state_token"]))
        self.p_updated_lbl.setText(f"{s['updated_at_text']}（创建 {s['created_at_text']}）")
        busy_text = str(s["busy"]["text"])
        if s["busy"].get("command"):
            busy_text += f"\n命令：{s['busy']['command']}"
        self.p_busy_lbl.setText(busy_text)

        rr = s.get("retouch_report") or {}
        if rr.get("available"):
            gp = rr.get("gate_pass")
            if gp is True:
                self.p_gate_banner.setStyleSheet("background-color:#173f31;color:#5eead4;border:1px solid #256e57;border-radius:6px;padding:8px 10px;font-weight:bold;font-size:14px;")
                self.p_gate_banner.setText("PASS：修容质量门全部通过（identity/texture/semantic/normal/budget）")
            elif gp is False:
                self.p_gate_banner.setStyleSheet("background-color:#4a1d26;color:#fda4af;border:1px solid #7f2d3b;border-radius:6px;padding:8px 10px;font-weight:bold;font-size:14px;")
                failed = [k for k, v in (rr.get("gate_flags") or {}).items() if v is False]
                self.p_gate_banner.setText(f"FAIL：修容质量门未通过（{', '.join(failed) or '见报告'}）")
            else:
                self.p_gate_banner.setStyleSheet("background-color:#262d3b;color:#cbd5e1;border:1px solid #3b475d;border-radius:6px;padding:8px 10px;")
                self.p_gate_banner.setText("质量门字段未提供")
            elapsed = rr.get("elapsed_seconds")
            self.p_gate_face_lbl.setText(f"人脸 {rr.get('faces_detected')} 张 · 轮廓预设：{rr.get('contour_preset') or '-'} · 耗时 {elapsed}s")
            self.p_gate_sub_lbl.setText(str(rr.get("submodules_text") or "-"))
            pc = rr.get("post_checks") or {}
            if pc:
                self.p_gate_post_lbl.setText(
                    f"Jac: [{pc.get('jac_min_all')}, {pc.get('jac_max_all')}] · "
                    f"五官核偏移: {pc.get('feature_core_map_shift_px_max')} px · 下巴偏移: {pc.get('chin_shift_pct_fw_max')}%"
                )
            else:
                self.p_gate_post_lbl.setText("-")
            self.p_gate_energy_lbl.setText(str(rr.get("skin_gradient_energy_ratios") or "-"))
            self.p_gate_file_lbl.setText(f"{rr.get('file_name')}\n生成于 {rr.get('mtime_text')}（引擎 {rr.get('engine')}）")
        else:
            self.p_gate_banner.setStyleSheet("background-color:#262d3b;color:#cbd5e1;border:1px solid #3b475d;border-radius:6px;padding:8px 10px;")
            self.p_gate_banner.setText("该项目尚未产生修容缓存报告（cache/retouch_*.json）")
            for lbl in (self.p_gate_face_lbl, self.p_gate_sub_lbl, self.p_gate_post_lbl, self.p_gate_energy_lbl, self.p_gate_file_lbl):
                lbl.setText("-")

        self.p_stack_table.setRowCount(len(s["ops"]))
        for r, op in enumerate(s["ops"]):
            vals = [
                str(op["index"]),
                str(op["kind"]),
                str(op["label"]),
                ("启用" if op["enabled"] else "停用") + f" / {op['strength']}",
                str(op["summary"]),
            ]
            for c, v in enumerate(vals):
                cell = QtWidgets.QTableWidgetItem(v)
                cell.setToolTip(v)
                self.p_stack_table.setItem(r, c, cell)
        self.p_stack_note.setText(
            f"游标内 {s['active_op_count']} 项（启用 {s['enabled_op_count']} 项） · 游标后撤销重做尾 {s['redo_tail_count']} 项 · 已生成预览图 {s['preview_total']} 张"
        )

        # Preview combo — preserve currently shown file if still in list
        prev_shown = self.p_canvas.current_path()
        self.p_preview_combo.blockSignals(True)
        self.p_preview_combo.clear()
        labels = {"detail": "面部细节对比", "compare": "前后对比", "preview": "整体预览", "working": "工作原图/未修底图"}
        ordered: list[str] = []
        for gkey in ("detail", "compare", "preview", "working"):
            paths = s["preview_groups"].get(gkey) or []
            for path in paths:
                self.p_preview_combo.addItem(f"{labels[gkey]} · {Path(path).name}", str(path))
                ordered.append(str(path))
        target_idx = 0
        if prev_shown and not force_preview and prev_shown in ordered:
            target_idx = ordered.index(prev_shown)
        self.p_preview_combo.setCurrentIndex(target_idx if ordered else -1)
        self.p_preview_combo.blockSignals(False)
        if ordered:
            self.p_canvas.set_source_path(ordered[target_idx], force=force_preview)
        else:
            self.p_canvas.set_source_path("")

    def _populate_batch_detail(self, s: dict[str, Any], force_preview: bool = False) -> None:
        self._active_batch = s
        step = int(s.get("step", 1))
        for i, lbl in enumerate(self.b_step_labels, 1):
            if i < step:
                bg = "background-color:#173f31;color:#5eead4;border:1px solid #256e57;"
            elif i == step:
                bg = "background-color:#1e3a5f;color:#93c5fd;border:1px solid #3b82f6;"
            else:
                bg = "background-color:#222938;color:#8491ab;border:1px solid #333e54;"
            lbl.setStyleSheet(f"border-radius:5px;padding:6px 6px;font-weight:bold;font-size:12px;{bg}")
        self.b_stage_banner.setText(str(s["stage_text"]))

        self.b_id_lbl.setText(str(s["batch_id"]))
        self.b_status_lbl.setText(f"{s['status']}  /  approved={s['approved']}")
        self.b_sel_lbl.setText(s["selected_scheme_id"] or "(尚未选定)")
        self.b_deliv_lbl.setText(s["preview_delivery_text"])
        reps = f"，代表张：{', '.join(s['representative_ids'])}" if s["representative_ids"] else ""
        self.b_cnt_lbl.setText(f"{s['images_count']} 张{reps}")
        self.b_upd_lbl.setText(f"{s['updated_at_text']}（占用：{s['busy']['text']}）")
        self.b_dir_lbl.setText(s["batch_dir"])

        self.b_scheme_table.setRowCount(len(s["schemes"]))
        for r, sch in enumerate(s["schemes"]):
            for c, v in enumerate((sch["id"], sch["name"], f"{sch['preset_id']} / {sch['contour_preset']}")):
                cell = QtWidgets.QTableWidgetItem(v)
                cell.setToolTip(v)
                self.b_scheme_table.setItem(r, c, cell)

        rep = s.get("report") or {}
        if rep.get("available"):
            cnts = rep.get("counts") or {}
            self.b_report_lbl.setText(
                f"选定方案：{rep.get('scheme_id') or '-'} · 统计：{json.dumps(cnts, ensure_ascii=False)}\n"
                f"逐图核验：共 {rep['images_count']} 条记录，原像素尺寸一致 {rep['same_dimensions_count']} 条，metadata_ok=True 共 {rep['metadata_ok_count']} 条，错误 {rep['errors_count']} 条\n"
                f"partial={rep['partial']} · cancelled={rep['cancelled']} · 生成时间 {rep['generated_at']}\n"
                f"输出目录：{rep['output_dir']}"
            )
        else:
            self.b_report_lbl.setText("尚未生成 final-report.json（说明还没有执行过 finalize 全尺寸导出）")

        prev_shown = self.b_canvas.current_path()
        self.b_preview_combo.blockSignals(True)
        self.b_preview_combo.clear()
        for label, path in s["preview_choices"]:
            self.b_preview_combo.addItem(label, path)
        choices = [p for _, p in s["preview_choices"]]
        target_idx = 0
        if prev_shown and not force_preview and prev_shown in choices:
            target_idx = choices.index(prev_shown)
        self.b_preview_combo.setCurrentIndex(target_idx if choices else -1)
        self.b_preview_combo.blockSignals(False)
        self.b_canvas.set_source_path(choices[target_idx] if choices else "", force=force_preview)

    def _populate_process_table(self) -> None:
        self.d_proc_table.setRowCount(len(self.processes))
        for r, p in enumerate(self.processes):
            vals = [str(p["pid"]), str(p["role"]), f"{p['rss_mb']:.1f}", str(p["elapsed_min"]), str(p["cmdline"])]
            for c, v in enumerate(vals):
                cell = QtWidgets.QTableWidgetItem(v)
                cell.setToolTip(v)
                self.d_proc_table.setItem(r, c, cell)

    def _on_project_preview_combo(self, idx: int) -> None:
        path = self.p_preview_combo.itemData(idx)
        self.p_canvas.set_source_path(str(path or ""))

    def _on_batch_preview_combo(self, idx: int) -> None:
        path = self.b_preview_combo.itemData(idx)
        self.b_canvas.set_source_path(str(path or ""))

    def _copy_project_token(self) -> None:
        QtWidgets.QApplication.clipboard().setText(self.p_token_edit.text())

    def _open_path_in_explorer(self, path: str) -> None:
        p = Path(path)
        target = p if p.is_dir() else p.parent
        if target.is_dir() and os.name == "nt":
            os.startfile(str(target))  # noqa: S606 - local user initiated read-only open folder

    def _open_selected_folder(self) -> None:
        if self.right_tabs.currentIndex() == 1 and hasattr(self, "_active_batch"):
            self._open_path_in_explorer(str(self._active_batch["batch_dir"]))
        elif hasattr(self, "_active_project"):
            self._open_path_in_explorer(str(self._active_project["project_dir"]))

    def _open_project_previews(self) -> None:
        if hasattr(self, "_active_project"):
            self._open_path_in_explorer(str(Path(self._active_project["project_dir"]) / "previews"))

    def _open_batch_schemes(self) -> None:
        if hasattr(self, "_active_batch"):
            self._open_path_in_explorer(str(Path(self._active_batch["batch_dir"]) / "schemes"))

    # ------------------------------------------------------------------ headless self-test & screenshots
    def _pump_events(self, ms: int = 120) -> None:
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    def run_self_test(self, screenshot_dir: str | Path | None = None) -> dict[str, Any]:
        shot_paths: list[str] = []
        self.timer.stop()
        self.auto_combo.blockSignals(True)
        self.auto_combo.setCurrentIndex(self.auto_combo.findData(0))
        self.auto_combo.blockSignals(False)

        self.refresh_sync(force_preview=True)
        self.show()
        self._pump_events(200)

        # Prefer a project with rendered previews and retouch report for representative screenshot
        best_idx = None
        for i, s in enumerate(self.projects):
            if s["preview_total"] > 0 and (s.get("retouch_report") or {}).get("available"):
                best_idx = i
                break
        if best_idx is None:
            for i, s in enumerate(self.projects):
                if s["preview_total"] > 0:
                    best_idx = i
                    break

        selected_project_id = None
        if best_idx is not None:
            target_dir = self.projects[best_idx]["project_dir"]
            selected_project_id = self.projects[best_idx]["project_id"]
            self.left_tabs.setCurrentIndex(0)
            self.right_tabs.setCurrentIndex(0)
            for row in range(self.proj_tree.topLevelItemCount()):
                it = self.proj_tree.topLevelItem(row)
                if it and it.data(0, QtCore.Qt.UserRole) == target_dir:
                    self.proj_tree.setCurrentItem(it)
                    break
            self._populate_project_detail(self.projects[best_idx], force_preview=True)
            self._pump_events(250)
            if screenshot_dir:
                self._pump_events(120)
                out = Path(screenshot_dir)
                out.mkdir(parents=True, exist_ok=True)
                p = out / "supervisor_01_projects.png"
                self.grab().save(str(p), "PNG")
                shot_paths.append(str(p))

        # Batch screenshot
        selected_batch_id = None
        if self.batches:
            best_b = None
            for b in self.batches:
                if b["preview_choices"] and b["report"].get("available"):
                    best_b = b
                    break
            if best_b is None:
                best_b = self.batches[0]
            selected_batch_id = best_b["batch_id"]
            self.left_tabs.setCurrentIndex(1)
            self.right_tabs.setCurrentIndex(1)
            for row in range(self.batch_tree.topLevelItemCount()):
                it = self.batch_tree.topLevelItem(row)
                if it and it.data(0, QtCore.Qt.UserRole) == best_b["batch_dir"]:
                    self.batch_tree.setCurrentItem(it)
                    break
            self._populate_batch_detail(best_b, force_preview=True)
            self._pump_events(250)
            if screenshot_dir:
                out = Path(screenshot_dir)
                out.mkdir(parents=True, exist_ok=True)
                p = out / "supervisor_02_batch.png"
                self.grab().save(str(p), "PNG")
                shot_paths.append(str(p))

        # Processes screenshot: spawn our own temporary probe subprocess so live monitoring is genuinely exercised
        import subprocess
        import sys

        probe_py = getattr(sys, "_base_executable", None) or sys.executable
        probe_cmd = [probe_py, "-c", "import time; time.sleep(5)", "--photo_engine_supervisor_selftest_probe"]
        kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        probe = subprocess.Popen(probe_cmd, **kwargs)
        process_probe_detected = False
        try:
            self._pump_events(250)
            self.processes = vm.collect_engine_processes(include_probe=True)
            self._populate_process_table()
            process_probe_detected = any(int(p.get("pid", -1)) == int(probe.pid) for p in self.processes)
            self.right_tabs.setCurrentIndex(2)
            self._pump_events(120)
            if screenshot_dir:
                out = Path(screenshot_dir)
                out.mkdir(parents=True, exist_ok=True)
                p = out / "supervisor_03_processes.png"
                self.grab().save(str(p), "PNG")
                shot_paths.append(str(p))
        finally:
            try:
                probe.terminate()
            except Exception:
                pass
            try:
                probe.wait(timeout=3)
            except Exception:
                pass

        # Rendered pixel verification on saved screenshots
        shot_stats: list[dict[str, Any]] = []
        for sp in shot_paths:
            img = QtGui.QImage(sp)
            w, h = img.width(), img.height()
            colors = set()
            for y in range(0, h, 24):
                for x in range(0, w, 24):
                    colors.add(img.pixelColor(x, y).name())
            shot_stats.append({"path": sp, "width": w, "height": h, "distinct_sample_colors": len(colors), "size_bytes": Path(sp).stat().st_size if w else 0})

        heavy = sorted(m for m in ("numpy", "cv2", "mediapipe", "torch", "photo_engine.pipeline.render", "photo_engine.pipeline.retouch") if m in sys_modules())
        shots_ok = all(s["width"] >= 1200 and s["height"] >= 800 and s["distinct_sample_colors"] >= 25 and s["size_bytes"] >= 15000 for s in shot_stats)
        ok = (len(self.projects) > 0 or len(self.batches) > 0) and not heavy and process_probe_detected and (shots_ok if screenshot_dir else True)

        return {
            "ok": bool(ok),
            "qt_info": QT_INFO,
            "projects_found": len(self.projects),
            "batches_found": len(self.batches),
            "selected_project_id": selected_project_id,
            "selected_batch_id": selected_batch_id,
            "heavy_modules_loaded_in_gui": heavy,
            "state_writes_performed": 0,
            "process_probe_detected": process_probe_detected,
            "screenshots": shot_stats,
            "errors": self.errors[:20],
        }


def sys_modules() -> list[str]:
    import sys

    return list(sys.modules.keys())


def pick_ui_font_family() -> str:
    try:
        families = set(QtGui.QFontDatabase.families())
    except Exception:
        families = set()
    for cand in ("Microsoft YaHei UI", "Microsoft YaHei", "Noto Sans SC", "SimHei", "PingFang SC"):
        if not families or cand in families:
            return cand
    return "sans-serif"


def create_application(argv: list[str] | None = None) -> Any:
    if os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen":
        win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        if win_fonts.is_dir():
            os.environ.setdefault("QT_QPA_FONTDIR", str(win_fonts))
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication(list(argv or ["supervisor_gui"]))
    app.setApplicationName("PhotoEngineSupervisor")
    app.setOrganizationName("PhotoRetouchEngine")
    fam = pick_ui_font_family()
    font = QtGui.QFont()
    font.setFamilies([fam, "Noto Sans SC", "SimHei"])
    font.setPointSize(10)
    app.setFont(font)
    app.setStyleSheet(APP_QSS.replace("__FONT_FAMILY__", fam))
    return app
