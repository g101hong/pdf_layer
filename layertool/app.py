"""PDF 레이어 분류 도구 - PySide6 GUI.

* 화면: pdfium 타일 렌더링 (확대/축소/이동), 선택된 개체는 벡터로 강조 표시
* 선택: 클릭(정밀 판정), 드래그 박스, 스타일 목록, 같은 스타일/겹친 선 선택
* 레이어: 만들기/이름 변경/삭제, 선택 개체 이동, 표시/숨김(실제 화면에 반영), Undo/Redo
* 저장: 원본 모양 그대로 OCG 레이어가 들어간 PDF 로 내보내기, 작업 상태 저장/불러오기
"""
if not __package__:      # python <이 파일>.py 로 직접 실행한 경우
    raise SystemExit("이 파일은 직접 실행하는 파일이 아닙니다.\n프로젝트 폴더(main.py 가 있는 곳)에서  python main.py  로 실행하세요.")
import sys
import math
import types
import numpy as np
from PySide6.QtCore import Qt, QTimer, QRectF, QPointF, Signal, QThread, QObject, QSize
from PySide6.QtGui import (QPainter, QPen, QColor, QPainterPath, QPixmap, QAction, QKeySequence,
                           QBrush, QShortcut, QCursor, QActionGroup, QIcon)
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QDockWidget,
                               QListWidget, QListWidgetItem, QTableWidget, QTableWidgetItem, QPushButton,
                               QLabel, QFileDialog, QMessageBox, QInputDialog, QProgressDialog, QToolBar,
                               QCheckBox, QMenu, QAbstractItemView, QHeaderView, QDoubleSpinBox, QGroupBox, QGridLayout,
                               QDialog, QDialogButtonBox, QPlainTextEdit, QComboBox, QColorDialog, QFormLayout)
from .model import LayerDocument
from .render import RenderThread
from . import textfont
from . import pdfparse as sp

HILITE = QColor(255, 40, 160)
MAX_PATHS = 4000


# ====================================================================== helpers
class Job(QThread):
    """Run fn(progress_callback) on a worker thread."""
    progress = Signal(str)
    ok = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self.fn = fn

    def run(self):
        try:
            self.ok.emit(self.fn(self.progress.emit))
        except Exception as e:                                   # pragma: no cover
            self.failed.emit(f"{type(e).__name__}: {e}")


class Bridge(QObject):
    event = Signal(str)


def swatch(fill, stroke, w=40, h=16):
    pm = QPixmap(w, h)
    pm.fill(QColor(235, 235, 235))
    p = QPainter(pm)
    if fill:
        p.fillRect(0, 0, w // 2, h, QColor(fill))
    if stroke:
        p.fillRect(w // 2, 0, w - w // 2, h, QColor(stroke))
    p.setPen(QColor(120, 120, 120)); p.drawRect(0, 0, w - 1, h - 1)
    p.end()
    return QIcon(pm)


def color_icon(rgb, s=14):
    pm = QPixmap(s, s); pm.fill(QColor(*rgb))
    return QIcon(pm)


# ====================================================================== map view
class TextDialog(QDialog):
    """text content + font / size / colour / alignment.  Korean, English, symbols; several lines."""

    def __init__(self, parent, defaults, text="", title="글자 입력"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(520, 380)
        self.color = tuple(defaults["color"])
        self.font_path = defaults["font"]
        lay = QVBoxLayout(self)
        self.edit = QPlainTextEdit(text)
        self.edit.setPlaceholderText("여기에 글자를 입력하세요 (한글·영문·특수문자, Enter = 줄바꿈)")
        f = self.edit.font(); f.setPointSize(14); self.edit.setFont(f)
        lay.addWidget(self.edit, 1)
        form = QFormLayout()
        self.size = QDoubleSpinBox(); self.size.setRange(1, 500); self.size.setDecimals(1); self.size.setValue(defaults["size"]); self.size.setSuffix(" pt")
        self.btn_color = QPushButton(); self.btn_color.clicked.connect(self._pick_color)
        self.lbl_font = QLabel(); self.lbl_font.setWordWrap(True)
        b = QPushButton("글꼴 파일..."); b.clicked.connect(self._pick_font)
        fr = QHBoxLayout(); fr.addWidget(self.lbl_font, 1); fr.addWidget(b)
        self.align = QComboBox(); self.align.addItems(["왼쪽", "가운데", "오른쪽"])
        self.align.setCurrentIndex({"left": 0, "center": 1, "right": 2}[defaults["align"]])
        self.leading = QDoubleSpinBox(); self.leading.setRange(0.8, 3.0); self.leading.setSingleStep(0.1); self.leading.setValue(defaults["leading"])
        form.addRow("크기", self.size); form.addRow("색", self.btn_color); form.addRow("글꼴", fr)
        form.addRow("정렬", self.align); form.addRow("줄 간격", self.leading)
        lay.addLayout(form)
        self.warn = QLabel(""); self.warn.setWordWrap(True); self.warn.setStyleSheet("color:#c0392b")
        lay.addWidget(self.warn)
        self.bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.bb.accepted.connect(self.accept); self.bb.rejected.connect(self.reject)
        lay.addWidget(self.bb)
        self.edit.textChanged.connect(self._check)
        self._show_color(); self._show_font(); self._check()

    def _show_color(self):
        r, g, b = self.color
        self.btn_color.setText("#%02x%02x%02x" % (r, g, b))
        self.btn_color.setStyleSheet(f"background:rgb({r},{g},{b}); color:{'white' if r * 0.3 + g * 0.6 + b * 0.1 < 128 else 'black'}")

    def _show_font(self):
        try:
            self.lbl_font.setText(textfont.FontKit.get(self.font_path).family + "  (" + self.font_path + ")")
        except Exception:
            self.lbl_font.setText("글꼴을 찾을 수 없습니다 - '글꼴 파일...' 로 .ttf/.otf/.ttc 를 선택하세요")

    def _pick_color(self):
        from PySide6.QtGui import QColor as _C
        c = QColorDialog.getColor(_C(*self.color), self, "글자 색")
        if c.isValid():
            self.color = (c.red(), c.green(), c.blue()); self._show_color()

    def _pick_font(self):
        path, _ = QFileDialog.getOpenFileName(self, "글꼴 파일", "", "글꼴 (*.ttf *.otf *.ttc)")
        if path:
            self.font_path = path; self._show_font(); self._check()

    def _check(self):
        text = self.edit.toPlainText()
        ok = bool(text.strip())
        msg = ""
        try:
            kit = textfont.FontKit.get(self.font_path)
            miss = kit.missing(text)
            if miss:
                msg = "이 글꼴에 없는 글자(출력되지 않음): " + " ".join(miss[:20])
            if not kit.embeddable:
                msg = "이 글꼴은 PDF 삽입이 허용되지 않습니다. 다른 글꼴을 선택하세요."; ok = False
        except Exception:
            msg = "글꼴을 열 수 없습니다."; ok = False
        self.warn.setText(msg)
        self.bb.button(QDialogButtonBox.Ok).setEnabled(ok)

    def spec(self):
        return dict(text=self.edit.toPlainText().rstrip("\n"), size=self.size.value(), color=self.color, font=self.font_path,
                    align=["left", "center", "right"][self.align.currentIndex()], leading=self.leading.value())


class MapView(QWidget):
    cursorMoved = Signal(float, float)
    zoomChanged = Signal(float)
    textRequested = Signal(float, float)          # click position (display coords) with the text tool
    editRequested = Signal(int)                   # double click on a typed-in text object

    def __init__(self, doc, rt, parent=None):
        super().__init__(parent)
        self.doc, self.rt = doc, rt
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumSize(400, 300)
        self.scale, self.ox, self.oy = 1.0, 0.0, 0.0
        self.base = None                                  # (QImage, x0, y0, w, h, scale)
        self.req = 0
        self.tool = "select"
        self.type_filter = None
        self.include_stack = True
        self._space = False
        self._press = None
        self._pan = None
        self._rubber = None
        self._sel_cache = None
        self._drag = None          # (kind, start_page_xy, centre_page_xy, start_angle)
        self._ghost = None         # ('move', dx, dy) | ('rotate', deg_cw)
        self._busy_text = ""
        self.timer = QTimer(self, singleShot=True, interval=70)
        self.timer.timeout.connect(self.request_render)
        rt.rendered.connect(self._on_rendered)

    # ---------------------------------------------------------------- coordinates
    def w2p(self, wx, wy):
        return wx / self.scale + self.ox, wy / self.scale + self.oy

    def p2w(self, px, py):
        return (px - self.ox) * self.scale, (py - self.oy) * self.scale

    def fit(self):
        if not self.doc.loaded:
            return
        s = min(self.width() / self.doc.W, self.height() / self.doc.H) * 0.98
        self.scale = max(s, 0.01)
        self.ox = -(self.width() / self.scale - self.doc.W) / 2
        self.oy = -(self.height() / self.scale - self.doc.H) / 2
        self._changed()

    def set_view_rect(self, x0, y0, w, h):
        """show page rectangle (page units, y down) filling the widget"""
        self.scale = min(self.width() / w, self.height() / h)
        self.ox = x0 - (self.width() / self.scale - w) / 2
        self.oy = y0 - (self.height() / self.scale - h) / 2
        self._changed()

    def zoom_at(self, factor, wx, wy):
        px, py = self.w2p(wx, wy)
        self.scale = min(max(self.scale * factor, 0.02), 60.0)
        self.ox = px - wx / self.scale
        self.oy = py - wy / self.scale
        self._changed()

    def _changed(self):
        self.update()
        self.zoomChanged.emit(self.scale)
        self.timer.start()

    # ---------------------------------------------------------------- rendering
    def schedule_render(self):
        self.timer.start()

    def request_render(self):
        if not self.doc.loaded:
            return
        self.req += 1
        w, h = self.width() / self.scale, self.height() / self.scale
        self._busy_text = "화면 그리는 중..."
        self.rt.render(self.req, self.ox, self.oy, w, h, self.scale)

    def _on_rendered(self, req, img, x0, y0, w, h, scale):
        if req != self.req:
            return
        self.base = (img, x0, y0, w, h, scale)
        self._busy_text = ""
        self.update()

    # ---------------------------------------------------------------- selection overlay
    def selection_changed(self):
        self._sel_cache = None
        self.update()

    def _build_sel_cache(self):
        sel = self.doc.selection
        if len(sel) > MAX_PATHS:
            self._sel_cache = ("boxes", None)
            return
        items = []
        for i in sel:
            path = QPainterPath()
            for pts, closed in self.doc.geometry_of(int(i)):
                if len(pts) == 0:
                    continue
                path.moveTo(QPointF(*pts[0]))
                for q in pts[1:]:
                    path.lineTo(QPointF(*q))
                if closed:
                    path.closeSubpath()
            items.append((path, self.doc.ptype[i] != 0, self.doc.bbox[i]))
        self._sel_cache = ("paths", items)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(62, 62, 66))
        if not self.doc.loaded:
            p.setPen(QColor(210, 210, 210))
            p.drawText(self.rect(), Qt.AlignCenter, "PDF 파일을 열어 주세요 (Ctrl+O)")
            return
        # page background
        x0, y0 = self.p2w(0, 0)
        p.fillRect(QRectF(x0, y0, self.doc.W * self.scale, self.doc.H * self.scale), Qt.white)
        if self.base:
            img, bx, by, bw, bh, bs = self.base
            tx, ty = self.p2w(bx, by)
            p.drawImage(QRectF(tx, ty, bw * self.scale, bh * self.scale), img)
        self._paint_selection(p)
        if self._rubber:
            r = self._rubber
            p.setPen(QPen(QColor(0, 120, 255), 1, Qt.DashLine)); p.setBrush(QColor(0, 120, 255, 40))
            p.drawRect(r)
        if self._busy_text:
            p.setPen(QColor(255, 255, 255)); p.fillRect(8, 8, 150, 22, QColor(0, 0, 0, 150))
            p.drawText(14, 24, self._busy_text)

    def _paint_selection(self, p):
        if len(self.doc.selection) == 0:
            return
        if self._sel_cache is None:
            self._build_sel_cache()
        kind, items = self._sel_cache
        p.setRenderHint(QPainter.Antialiasing, True)
        vx0, vy0 = self.ox, self.oy
        vx1, vy1 = self.ox + self.width() / self.scale, self.oy + self.height() / self.scale
        if kind == "boxes":
            bb = self.doc.bbox[self.doc.selection]
            m = (bb[:, 2] >= vx0) & (bb[:, 0] <= vx1) & (bb[:, 3] >= vy0) & (bb[:, 1] <= vy1)
            bb = bb[m][:20000]
            if self._ghost and self._ghost[0] == "move":
                bb = bb + np.array([self._ghost[1], self._ghost[2]] * 2)
            p.setPen(QPen(HILITE, 1)); p.setBrush(QColor(255, 40, 160, 60))
            for b in bb:
                ax, ay = self.p2w(b[0], b[1])
                p.drawRect(QRectF(ax, ay, max((b[2] - b[0]) * self.scale, 2), max((b[3] - b[1]) * self.scale, 2)))
            return
        p.save()
        p.translate(-self.ox * self.scale, -self.oy * self.scale)
        p.scale(self.scale, self.scale)
        if self._ghost:
            if self._ghost[0] == "move":
                p.translate(self._ghost[1], self._ghost[2])
            else:
                cx, cy = self._drag[2]
                p.translate(cx, cy); p.rotate(self._ghost[1]); p.translate(-cx, -cy)
        halo = QPen(QColor(255, 255, 255, 220), 5); halo.setCosmetic(True)
        pen = QPen(HILITE, 2.4); pen.setCosmetic(True)
        for path, filled, b in items:
            if b[2] < vx0 or b[0] > vx1 or b[3] < vy0 or b[1] > vy1:
                continue
            p.setBrush(Qt.NoBrush)
            p.setPen(halo); p.drawPath(path)
            p.setPen(pen)
            p.setBrush(QColor(255, 40, 160, 90) if filled else Qt.NoBrush)
            p.drawPath(path)
        p.restore()

    # ---------------------------------------------------------------- input
    def wheelEvent(self, ev):
        d = ev.angleDelta().y()
        if d:
            self.zoom_at(1.2 ** (d / 120.0), ev.position().x(), ev.position().y())

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key_Space and not ev.isAutoRepeat():
            self._space = True; self.setCursor(Qt.OpenHandCursor)
        elif ev.key() in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down) and len(self.doc.selection):
            step = 10.0 if ev.modifiers() & Qt.ShiftModifier else 1.0
            dx = {Qt.Key_Left: -step, Qt.Key_Right: step}.get(ev.key(), 0.0)
            dy = {Qt.Key_Up: -step, Qt.Key_Down: step}.get(ev.key(), 0.0)
            self.doc.move_selection(dx, dy)
        else:
            super().keyPressEvent(ev)

    def keyReleaseEvent(self, ev):
        if ev.key() == Qt.Key_Space and not ev.isAutoRepeat():
            self._space = False; self.set_tool(self.tool)
        else:
            super().keyReleaseEvent(ev)

    def set_tool(self, tool):
        self.tool = tool
        self.setCursor(Qt.OpenHandCursor if tool == "pan" else (Qt.SizeAllCursor if tool == "move" else (
            Qt.CrossCursor if tool == "rotate" else (Qt.IBeamCursor if tool == "text" else Qt.ArrowCursor))))

    def mousePressEvent(self, ev):
        self.setFocus()
        pos = ev.position()
        if ev.button() in (Qt.MiddleButton, Qt.RightButton) or (ev.button() == Qt.LeftButton and (self.tool == "pan" or self._space)):
            self._pan = (pos, self.ox, self.oy)
            self.setCursor(Qt.ClosedHandCursor)
        elif ev.button() == Qt.LeftButton and self.doc.loaded and self.tool == "text":
            px, py = self.w2p(pos.x(), pos.y())
            self.textRequested.emit(px, py)
        elif ev.button() == Qt.LeftButton and self.doc.loaded and self.tool in ("move", "rotate") and len(self.doc.selection):
            px, py = self.w2p(pos.x(), pos.y())
            c = self.doc.sel_center()
            self._drag = (self.tool, (px, py), c, math.degrees(math.atan2(py - c[1], px - c[0])))
            self._ghost = None
        elif ev.button() == Qt.LeftButton and self.doc.loaded:
            self._press = (pos, ev.modifiers())

    def mouseMoveEvent(self, ev):
        pos = ev.position()
        if self.doc.loaded:
            px, py = self.w2p(pos.x(), pos.y())
            self.cursorMoved.emit(px, py)
        if self._pan:
            p0, ox, oy = self._pan
            self.ox = ox - (pos.x() - p0.x()) / self.scale
            self.oy = oy - (pos.y() - p0.y()) / self.scale
            self._changed()
        elif self._drag:
            kind, (sx, sy), c, a0 = self._drag
            px, py = self.w2p(pos.x(), pos.y())
            if kind == "move":
                dx, dy = px - sx, py - sy
                if ev.modifiers() & Qt.ShiftModifier:          # constrain to one axis
                    if abs(dx) > abs(dy): dy = 0.0
                    else: dx = 0.0
                self._ghost = ("move", dx, dy)
            else:
                a = math.degrees(math.atan2(py - c[1], px - c[0])) - a0
                if ev.modifiers() & Qt.ShiftModifier:          # 15 degree steps
                    a = round(a / 15.0) * 15.0
                self._ghost = ("rotate", a)
            self.update()
        elif self._press:
            p0, _ = self._press
            if (pos - p0).manhattanLength() > 4:
                self._rubber = QRectF(p0, pos).normalized()
                self.update()

    def mouseReleaseEvent(self, ev):
        pos = ev.position()
        if self._pan:
            self._pan = None
            self.set_tool(self.tool if not self._space else "pan")
            if self._space:
                self.setCursor(Qt.OpenHandCursor)
            return
        if self._drag:
            g, self._drag, self._ghost = self._ghost, None, None
            if g and g[0] == "move" and (abs(g[1]) > 1e-6 or abs(g[2]) > 1e-6):
                self.doc.move_selection(g[1], g[2])
            elif g and g[0] == "rotate" and abs(g[1]) > 1e-6:
                self.doc.rotate_selection(g[1])
            self.update()
            return
        if not self._press:
            return
        p0, mods = self._press
        self._press = None
        mode = "add" if mods & Qt.ShiftModifier else ("toggle" if mods & Qt.ControlModifier else "replace")
        if self._rubber:
            r = self._rubber; self._rubber = None
            ax, ay = self.w2p(r.left(), r.top()); bx, by = self.w2p(r.right(), r.bottom())
            idx = self.doc.select_box(ax, ay, bx, by, intersect=bool(mods & Qt.AltModifier), type_filter=self.type_filter)
            if self.include_stack and len(idx) < 5000:
                idx = self.doc.with_stack(idx)
            self.doc.set_selection(idx, mode)
            self.update()
            return
        px, py = self.w2p(pos.x(), pos.y())
        hit = None
        for tol_px in (1.5, 5.0):
            hit = self.doc.pick(px, py, tol_px / self.scale, self.type_filter)
            if hit is not None:
                break
        if hit is None:
            if mode == "replace":
                self.doc.clear_selection()
            return
        idx = np.array([hit], np.int32)
        if self.include_stack:
            idx = self.doc.with_stack(idx)
        self.doc.set_selection(idx, mode)

    def mouseDoubleClickEvent(self, ev):
        if ev.button() == Qt.LeftButton and self.doc.loaded and self.tool == "select":
            px, py = self.w2p(ev.position().x(), ev.position().y())
            hit = self.doc.pick(px, py, 3.0 / self.scale)
            if hit is not None and self.doc.text_index(hit) is not None:
                self.doc.set_selection(np.array([hit], np.int32))
                self.editRequested.emit(int(hit))
                return
        super().mouseDoubleClickEvent(ev)

    def resizeEvent(self, ev):
        self.timer.start()


# ====================================================================== main window
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("PDF 레이어 분류 도구")
        self.resize(1500, 900)
        self.doc = LayerDocument()
        self.bridge = Bridge()
        self.doc.observers.append(self.bridge.event.emit)
        self.bridge.event.connect(self._on_event)
        self.rt = RenderThread(self)
        self.rt.opened.connect(self._on_opened)
        self.rt.start()
        self.view = MapView(self.doc, self.rt)
        self.setCentralWidget(self.view)
        self.jobs = []
        self._token = 0
        self._showing_rebuilt = False
        self._rebuild_timer = QTimer(self, singleShot=True, interval=450)
        self._rebuild_timer.timeout.connect(self._refresh_view)
        self._updating = False
        self._busy = None
        self.text_defaults = dict(size=12.0, color=(0, 0, 0), font=textfont.default_font_path() or "", align="left", leading=1.2)
        self._build_ui()
        self.view.textRequested.connect(self.add_text_at)
        self.view.editRequested.connect(self.edit_text_object)
        self.view.cursorMoved.connect(lambda x, y: self.coord_lbl.setText(f"x {x:,.1f}  y {y:,.1f} pt"))
        self.view.zoomChanged.connect(lambda s: self.zoom_lbl.setText(f"배율 {s*100:,.0f}%"))

    # ---------------------------------------------------------------- UI
    def _act(self, text, slot, shortcut=None, checkable=False, tip=None):
        a = QAction(text, self)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
        a.setCheckable(checkable)
        if tip:
            a.setStatusTip(tip); a.setToolTip(tip)
        a.triggered.connect(slot)
        return a

    def _build_ui(self):
        m = self.menuBar()
        f = m.addMenu("파일")
        f.addAction(self._act("PDF 열기...", self.open_dialog, "Ctrl+O"))
        f.addAction(self._act("작업 불러오기...", self.load_project_dialog))
        f.addAction(self._act("작업 저장...", self.save_project_dialog, "Ctrl+S"))
        f.addSeparator()
        f.addAction(self._act("레이어 PDF 내보내기...", self.export_dialog, "Ctrl+E"))
        f.addSeparator()
        f.addAction(self._act("종료", self.close, "Ctrl+Q"))
        e = m.addMenu("편집")
        e.addAction(self._act("되돌리기", self.doc.undo, "Ctrl+Z"))
        e.addAction(self._act("다시 실행", self.doc.redo, "Ctrl+Y"))
        e.addSeparator()
        e.addAction(self._act("같은 스타일 모두 선택", self.select_similar, "Ctrl+Shift+A"))
        e.addAction(self._act("선택 해제", self.doc.clear_selection, "Esc"))
        e.addSeparator()
        e.addAction(self._act("입력한 글자 편집...", self.edit_selected_text, "F2"))
        e.addAction(self._act("선택 개체 삭제", self.delete_selected_objects, "Delete"))
        e.addAction(self._act("삭제한 개체 모두 복원", self.restore_deleted_objects))
        v = m.addMenu("보기")
        v.addAction(self._act("전체 보기", self.view.fit, "F"))
        v.addAction(self._act("확대", lambda: self.view.zoom_at(1.5, self.view.width() / 2, self.view.height() / 2), "Ctrl+="))
        v.addAction(self._act("축소", lambda: self.view.zoom_at(1 / 1.5, self.view.width() / 2, self.view.height() / 2), "Ctrl+-"))

        tb = QToolBar("도구"); tb.setMovable(False); self.addToolBar(tb)
        grp = QActionGroup(self)
        self.a_sel = self._act("선택 (V)", lambda: self.view.set_tool("select"), "V", True, "클릭: 개체 선택 / 드래그: 박스 선택 (Shift 추가, Ctrl 토글, Alt 걸친 개체 포함)")
        self.a_pan = self._act("이동 (H)", lambda: self.view.set_tool("pan"), "H", True, "드래그로 화면 이동 (스페이스바 누른 채 드래그도 가능, 휠: 확대/축소)")
        self.a_move = self._act("개체 이동 (M)", lambda: self.view.set_tool("move"), "M", True, "선택한 개체를 드래그로 이동 (Shift: 가로/세로 고정). 방향키: 1pt, Shift+방향키: 10pt")
        self.a_rot = self._act("개체 회전 (R)", lambda: self.view.set_tool("rotate"), "R", True, "선택한 개체를 중심 기준으로 드래그해 회전 (Shift: 15° 단위)")
        self.a_text = self._act("글자 입력 (T)", lambda: self.view.set_tool("text"), "T", True, "지도를 클릭해 글자를 입력합니다 (한글·영문·특수문자·여러 줄). 입력한 글자는 더블클릭(또는 F2)으로 수정")
        for a in (self.a_sel, self.a_move, self.a_rot, self.a_text, self.a_pan):
            grp.addAction(a); tb.addAction(a)
        self.a_sel.setChecked(True)
        tb.addSeparator()
        tb.addAction(self._act("전체 보기 (F)", self.view.fit, None, False, "페이지 전체 보기"))
        tb.addSeparator()
        tb.addWidget(QLabel(" 선택 대상: "))
        self.chk_types = []
        for pt, nm in ((0, "선"), (1, "면"), (2, "면+선"), (3, "글자")):
            cb = QCheckBox(nm); cb.setChecked(True); cb.toggled.connect(self._filters_changed)
            tb.addWidget(cb); self.chk_types.append((pt, cb))
        tb.addSeparator()
        self.chk_stack = QCheckBox("겹친 선 함께 선택")
        self.chk_stack.setChecked(True)
        self.chk_stack.setToolTip("같은 경로에 겹쳐 그려진 선(도로 외곽선 + 내부선 등)을 함께 선택합니다")
        self.chk_stack.toggled.connect(self._filters_changed)
        tb.addWidget(self.chk_stack)
        tb.addSeparator()
        tb.addAction(self._act("같은 스타일 선택", self.select_similar, None, False, "선택한 개체와 색·굵기·종류가 같은 개체를 모두 선택"))

        # ---- left dock: styles
        self.style_tbl = QTableWidget(0, 5)
        self.style_tbl.setHorizontalHeaderLabels(["색(채움|선)", "종류", "굵기", "개체 수", "현재 레이어"])
        self.style_tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.style_tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.style_tbl.verticalHeader().setVisible(False)
        self.style_tbl.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.style_tbl.itemSelectionChanged.connect(self._style_selected)
        self.style_tbl.setContextMenuPolicy(Qt.CustomContextMenu)
        self.style_tbl.customContextMenuRequested.connect(self._style_menu)
        dl = QDockWidget("스타일 목록 (클릭하면 해당 스타일 전체 선택)", self); dl.setWidget(self.style_tbl)
        self.addDockWidget(Qt.LeftDockWidgetArea, dl)
        dl.setMinimumWidth(430)

        # ---- right dock: layers
        w = QWidget(); lay = QVBoxLayout(w)
        self.layer_list = QListWidget()
        self.layer_list.itemChanged.connect(self._layer_checked)
        self.layer_list.itemDoubleClicked.connect(lambda it: self.assign_to(it.data(Qt.UserRole)))
        lay.addWidget(self.layer_list)
        row = QHBoxLayout()
        for text, slot in (("+ 추가", self.add_layer_dialog), ("이름 변경", self.rename_layer_dialog), ("삭제", self.delete_layer)):
            b = QPushButton(text); b.clicked.connect(slot); row.addWidget(b)
        lay.addLayout(row)
        b = QPushButton("기본 레이어 만들기"); b.clicked.connect(self.doc.add_default_layers); lay.addWidget(b)
        self.btn_assign = QPushButton("선택 개체 → 선택한 레이어로 이동")
        self.btn_assign.setStyleSheet("font-weight:bold; padding:8px")
        self.btn_assign.clicked.connect(lambda: self.assign_to(self.current_layer_id()))
        lay.addWidget(self.btn_assign)
        gb = QGroupBox("선택 개체 변형 / 순서"); g = QGridLayout(gb)
        def spin(lo, hi, val, dec=2, suf=""):
            sb = QDoubleSpinBox(); sb.setRange(lo, hi); sb.setDecimals(dec); sb.setValue(val); sb.setSuffix(suf); return sb
        self.sp_dx, self.sp_dy = spin(-9999, 9999, 0, 2, " pt"), spin(-9999, 9999, 0, 2, " pt")
        self.sp_rot = spin(-360, 360, 0, 2, " °"); self.sp_scale = spin(1, 10000, 100, 1, " %")
        g.addWidget(QLabel("이동 X/Y"), 0, 0); g.addWidget(self.sp_dx, 0, 1); g.addWidget(self.sp_dy, 0, 2)
        b = QPushButton("적용"); b.clicked.connect(lambda: self.doc.move_selection(self.sp_dx.value(), self.sp_dy.value())); g.addWidget(b, 0, 3)
        g.addWidget(QLabel("회전(시계)"), 1, 0); g.addWidget(self.sp_rot, 1, 1)
        b = QPushButton("적용"); b.clicked.connect(lambda: self.doc.rotate_selection(self.sp_rot.value())); g.addWidget(b, 1, 3)
        g.addWidget(QLabel("크기"), 2, 0); g.addWidget(self.sp_scale, 2, 1)
        b = QPushButton("적용"); b.clicked.connect(lambda: self.doc.scale_selection(self.sp_scale.value() / 100.0)); g.addWidget(b, 2, 3)
        self.chk_kw = QCheckBox("크기 변경 시 선 굵기 유지"); self.chk_kw.setChecked(True)
        self.chk_kw.toggled.connect(self._keep_width_toggled); g.addWidget(self.chk_kw, 3, 0, 1, 4)
        for k, (text, mode) in enumerate((("맨 앞으로", "front"), ("앞으로", "forward"), ("뒤로", "backward"), ("맨 뒤로", "back"))):
            b = QPushButton(text); b.clicked.connect(lambda _=False, m=mode: self.doc.reorder(m)); g.addWidget(b, 4, k)
        b = QPushButton("변형 초기화"); b.clicked.connect(lambda: self.doc.reset_transform()); g.addWidget(b, 5, 0, 1, 2)
        b = QPushButton("순서 초기화"); b.clicked.connect(lambda: self.doc.reset_order()); g.addWidget(b, 5, 2, 1, 2)
        lay.addWidget(gb)
        gt = QGroupBox("글자"); g2 = QHBoxLayout(gt)
        b = QPushButton("선택 글자 편집..."); b.clicked.connect(self.edit_selected_text); g2.addWidget(b)
        b = QPushButton("선택 개체 삭제 (Del)"); b.clicked.connect(self.delete_selected_objects); g2.addWidget(b)
        lay.addWidget(gt)
        self.info = QLabel("선택 없음"); self.info.setWordWrap(True); self.info.setAlignment(Qt.AlignTop)
        self.info.setMinimumHeight(110)
        lay.addWidget(self.info)
        hint = QLabel("단축키: 숫자 0~9 = 해당 번호 레이어로 이동\nCtrl+Z/Y 되돌리기/다시 실행\n방향키 = 선택 개체 1pt 이동 (Shift: 10pt)\nDelete = 선택 개체 삭제\n체크 해제 = 해당 레이어 숨김")
        hint.setStyleSheet("color:#666"); lay.addWidget(hint)
        dr = QDockWidget("레이어", self); dr.setWidget(w)
        self.addDockWidget(Qt.RightDockWidgetArea, dr)
        dr.setMinimumWidth(300)
        for d in range(10):
            QShortcut(QKeySequence(str(d)), self, activated=lambda d=d: self.assign_by_index(d))

        sb = self.statusBar()
        self.coord_lbl = QLabel(""); self.zoom_lbl = QLabel(""); self.msg_lbl = QLabel("")
        sb.addWidget(self.msg_lbl, 1); sb.addPermanentWidget(self.zoom_lbl); sb.addPermanentWidget(self.coord_lbl)

    # ---------------------------------------------------------------- jobs / progress
    def run_job(self, text, fn, on_ok, modal=True):
        job = Job(fn, self)
        self.jobs.append(job)
        dlg = None
        if modal:
            dlg = QProgressDialog(text, None, 0, 0, self)
            dlg.setWindowTitle("잠시만 기다려 주세요"); dlg.setWindowModality(Qt.WindowModal)
            dlg.setMinimumDuration(0); dlg.show()
            job.progress.connect(dlg.setLabelText)
        self._busy = dlg

        def done(res):
            if dlg: dlg.close()
            self._busy = None
            self.jobs.remove(job)
            on_ok(res)

        def fail(msg):
            if dlg: dlg.close()
            self._busy = None
            self.jobs.remove(job)
            QMessageBox.critical(self, "오류", msg)
        job.ok.connect(done); job.failed.connect(fail)
        job.start()
        return job

    # ---------------------------------------------------------------- file actions
    def open_dialog(self):
        path, _ = QFileDialog.getOpenFileName(self, "PDF 열기", "", "PDF (*.pdf)")
        if path:
            self.open_path(path)

    def open_path(self, path):
        self._rebuild_timer.stop()
        self._token += 1                                      # drop results of pending view rebuilds
        for j in list(self.jobs):                             # a running rebuild still reads the old model
            j.wait()
        QApplication.processEvents()
        self.doc.__init__()                                   # reset model state
        self.doc.observers.append(self.bridge.event.emit)
        self.view.doc = self.doc
        self.run_job("PDF 불러오는 중...", lambda prog: self.doc.load(path, prog), lambda _: self._after_load(path))

    def _after_load(self, path):
        self._token += 1
        self._showing_rebuilt = False
        self.rt.open_source(self._token, path)
        self.setWindowTitle(f"PDF 레이어 분류 도구 - {path}")
        self.msg_lbl.setText(f"개체 {self.doc.n:,}개, 스타일 {len(self.doc.styles)}종  {' '.join(self.doc.warnings)}")

    def _on_opened(self, token, ok, msg):
        if not ok:
            QMessageBox.critical(self, "화면 오류", msg)
            return
        self.view.schedule_render()
        if self.msg_lbl.text() == "화면 갱신 중...":
            self.msg_lbl.setText("")

    def export_dialog(self):
        if not self.doc.loaded:
            return
        path, _ = QFileDialog.getSaveFileName(self, "레이어 PDF 내보내기", "layers.pdf", "PDF (*.pdf)")
        if path:
            self.export_to(path)

    def export_to(self, path, on_done=None):
        def fn(prog):
            prog("레이어 정보를 PDF에 기록하는 중...")
            return self.doc.export_pdf(path)
        n0 = int((self.doc.assign == 0).sum())
        note = f" · 미분류 {n0:,}개는 레이어 없이 저장(항상 표시)" if n0 else ""
        self.run_job("레이어 PDF 저장 중...", fn,
                     lambda info: (self.msg_lbl.setText(self._export_msg(path, info) + note), on_done and on_done(info)))

    @staticmethod
    def _export_msg(path, info):
        t = f"저장 완료: {path} (레이어 구간 {info['pairs']:,}개"
        if info.get("transformed"):
            t += f", 변형 {info['transformed']:,}개"
        if info.get("deleted"):
            t += f", 삭제 {info['deleted']:,}개"
        if info.get("relocated"):
            t += f", 순서 변경 {info['relocated']:,}개"
            if info.get("approx"):
                t += f" · 클리핑이 다른 위치로 옮겨진 {info['approx']:,}개는 순서가 근사"
        return t + ")"

    def _keep_width_toggled(self, on):
        self.doc.keep_width = bool(on)
        if self.doc.is_modified():
            self._rebuild_timer.start()

    def save_project_dialog(self):
        if not self.doc.loaded:
            return
        path, _ = QFileDialog.getSaveFileName(self, "작업 저장", "작업.layerproj.json", "작업 파일 (*.json)")
        if path:
            self.doc.save_project(path); self.msg_lbl.setText(f"작업 저장: {path}")

    def load_project_dialog(self):
        if not self.doc.loaded:
            return
        path, _ = QFileDialog.getOpenFileName(self, "작업 불러오기", "", "작업 파일 (*.json)")
        if path:
            try:
                self.doc.load_project(path); self.msg_lbl.setText(f"작업 불러옴: {path}")
            except Exception as ex:
                QMessageBox.critical(self, "오류", str(ex))

    # ---------------------------------------------------------------- events from the model
    def _on_event(self, kind):
        if kind == "loaded":
            self.refresh_style_table()
            self.refresh_layer_list()
            self.update_info()
            self.view.fit()
        elif kind == "selection":
            self.view.selection_changed()
            self.update_info()
        elif kind == "texts":
            self.refresh_style_table()
            self.refresh_layer_list()
            self.view.selection_changed()
            self.update_info()
            self._rebuild_timer.start()
        elif kind == "transform":
            self.view.selection_changed()
            self.update_info()
            self._rebuild_timer.start()
        elif kind in ("layers", "visibility"):
            self.refresh_layer_list()
            self.refresh_style_layers()
            self.update_info()
            self._rebuild_timer.start()

    # ---------------------------------------------------------------- display refresh (layer visibility)
    def _view_is_original(self):
        """The untouched PDF shows the current state iff nothing is hidden now or at load time,
        or visibility and assignment are exactly as they were when the file was opened."""
        d = self.doc
        if d.is_modified():
            return False
        hidden = frozenset(d.hidden_ids())
        if not hidden and not d.orig_hidden:
            return True
        return hidden == d.orig_hidden and np.array_equal(d.assign, d.orig_assign)

    def _refresh_view(self):
        if not self.doc.loaded:
            return
        if self._view_is_original():
            if self._showing_rebuilt:
                self._showing_rebuilt = False
                self._token += 1
                self.msg_lbl.setText("화면 갱신 중...")
                self.rt.open_source(self._token, self.doc.path)
            return
        snap = self.doc.snapshot()
        layers = [types.SimpleNamespace(id=L.id, name=L.name, visible=L.visible, ocg=L.ocg, parent=L.parent)
                  for L in self.doc.layers]
        self._token += 1
        tok = self._token
        self.msg_lbl.setText("화면 갱신 중...")

        def fn(prog):
            return self.doc.render_pdf_bytes(snap["assign"], layers, snap["xf"], snap["zkey"], snap["ctx"], snap["texts"], snap["deleted"])

        def ok(data):
            if tok != self._token:
                return
            self._showing_rebuilt = True
            self.rt.open_source(tok, data)
        self.run_job("화면 갱신 중...", fn, ok, modal=False)

    # ---------------------------------------------------------------- selection helpers
    def _filters_changed(self, *_):
        types_ = {pt for pt, cb in self.chk_types if cb.isChecked()}
        self.view.type_filter = None if len(types_) == 4 else types_
        self.view.include_stack = self.chk_stack.isChecked()

    def select_similar(self):
        if len(self.doc.selection):
            self.doc.set_selection(self.doc.similar_to(self.doc.selection))

    def update_info(self):
        d = self.doc
        n = len(d.selection)
        if not d.loaded or n == 0:
            self.info.setText("선택 없음"); return
        sel = d.selection
        pt = np.bincount(d.ptype[sel], minlength=4)
        lay = np.bincount(d.assign[sel], minlength=d.next_layer_id)
        parts = [f"{d.layer(l).name} {c:,}" for l, c in enumerate(lay) if c and d.layer(l)]
        bb = d.bbox[sel]
        w = bb[:, 2].max() - bb[:, 0].min(); h = bb[:, 3].max() - bb[:, 1].min()
        self.info.setText(f"<b>선택 {n:,}개</b><br>선 {pt[0]:,} · 면 {pt[1]:,} · 면+선 {pt[2]:,} · 글자 {pt[3]:,}"
                          f"<br>현재 레이어: {', '.join(parts)}<br>범위: {w:,.0f} × {h:,.0f} pt"
                          f"<br>스타일 {len(np.unique(d.sig[sel]))}종"
                          + (self._text_info(sel[0]) if n == 1 and d.ptype[sel[0]] == 3 else ""))

    def _text_info(self, i):
        o = self.doc.objs[i]
        s = o[sp.TEXT][3]
        s = (s or "(내용 없음 / 공백)").replace("\n", " ⏎ ")
        kind = "입력한 글자" if self.doc.text_index(i) is not None else "PDF 글자 (내용 수정 불가)"
        return f"<br>{kind}: {s[:60]}"

    # ---------------------------------------------------------------- typed-in text
    def add_text_at(self, px, py, spec=None):
        """px, py: display coordinates (y down) = top-left of the text.  Opens the input dialog unless spec is given."""
        if not self.doc.loaded:
            return None
        if spec is None:
            dlg = TextDialog(self, self.text_defaults)
            if dlg.exec() != QDialog.Accepted:
                return None
            spec = dlg.spec()
        if not spec["text"].strip():
            return None
        try:
            kit = textfont.FontKit.get(spec["font"])
            d = self.doc
            item = textfont.TextItem(spec["text"], px + d.box[0], d.box[3] - py - spec["size"] * kit.asc, spec["size"],
                                     tuple(spec["color"]), spec["font"], spec["align"], spec["leading"])
            i = d.add_text(item)
        except Exception as e:
            QMessageBox.critical(self, "글자 입력 오류", f"{type(e).__name__}: {e}")
            return None
        self.text_defaults.update({k: spec[k] for k in ("size", "color", "font", "align", "leading")})
        self.msg_lbl.setText("글자를 추가했습니다. 레이어 지정·이동·회전은 일반 개체와 같습니다.")
        return i

    def edit_text_object(self, i):
        k = self.doc.text_index(i)
        if k is None:
            return
        it = self.doc.texts[k]
        dflt = dict(size=it.size, color=it.color, font=it.font, align=it.align, leading=it.leading)
        dlg = TextDialog(self, dflt, it.text, "글자 편집")
        if dlg.exec() != QDialog.Accepted:
            return
        self.apply_text_edit(k, dlg.spec())

    def apply_text_edit(self, k, spec):
        it = self.doc.texts[k]
        if not spec["text"].strip():
            return
        try:
            kit_old = textfont.FontKit.get(it.font); kit_new = textfont.FontKit.get(spec["font"])
            # keep the top-left corner where it was when size / font change
            y = it.y + it.size * kit_old.asc - spec["size"] * kit_new.asc
            self.doc.edit_text(k, textfont.TextItem(spec["text"], it.x, y, spec["size"], tuple(spec["color"]), spec["font"],
                                                    spec["align"], spec["leading"]))
        except Exception as e:
            QMessageBox.critical(self, "글자 편집 오류", f"{type(e).__name__}: {e}")

    def edit_selected_text(self):
        d = self.doc
        sel = d.new_text_indices()
        if len(sel) == 1:
            self.edit_text_object(int(sel[0]))
        elif len(d.selection) == 1 and d.ptype[d.selection[0]] == 3:
            QMessageBox.information(self, "글자 편집", "PDF 에 원래 들어 있던 글자는 글꼴이 일부만 삽입되어 있어 내용을 수정할 수 없습니다.\n"
                                    "이동·회전·크기·레이어 지정은 가능합니다. (앱에서 입력한 글자는 수정할 수 있습니다.)")
        else:
            self.msg_lbl.setText("수정할 입력 글자 한 개를 선택하세요.")

    def delete_selected_objects(self):
        if not self.doc.loaded or len(self.doc.selection) == 0:
            self.msg_lbl.setText("삭제할 개체가 선택되지 않았습니다.")
            return
        nf, nt = self.doc.delete_objects()
        self.msg_lbl.setText(f"개체 {nf + nt:,}개를 삭제했습니다" + (f" (입력한 글자 {nt}개 포함)" if nt else "")
                             + " - 저장하면 PDF 에서 빠집니다. 되돌리기: Ctrl+Z")

    delete_selected_texts = delete_selected_objects            # old name

    def restore_deleted_objects(self):
        n = self.doc.restore_deleted()
        self.msg_lbl.setText(f"삭제한 개체 {n:,}개를 복원했습니다." if n else "복원할 삭제 개체가 없습니다.")

    # ---------------------------------------------------------------- layers panel
    def refresh_layer_list(self):
        cur = self.current_layer_id()
        self._updating = True
        self.layer_list.clear()
        counts = self.doc.layer_counts()
        for k, L in enumerate(self.doc.layers):
            it = QListWidgetItem(f"[{k}] " + "      " * L.depth(self.doc) + f"{L.name}   ({counts.get(L.id, 0):,})")
            it.setIcon(color_icon(L.color))
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if L.visible else Qt.Unchecked)
            it.setData(Qt.UserRole, L.id)
            self.layer_list.addItem(it)
            if L.id == cur:
                self.layer_list.setCurrentItem(it)
        if self.layer_list.currentRow() < 0 and self.layer_list.count() > 1:
            self.layer_list.setCurrentRow(1)
        self._updating = False

    def current_layer_id(self):
        it = self.layer_list.currentItem()
        return it.data(Qt.UserRole) if it else None

    def _layer_checked(self, it):
        if self._updating:
            return
        self.doc.set_visible(it.data(Qt.UserRole), it.checkState() == Qt.Checked)

    def assign_to(self, lid):
        if lid is None or len(self.doc.selection) == 0:
            return
        n = self.doc.assign_selection(lid)
        self.msg_lbl.setText(f"{n:,}개 개체를 '{self.doc.layer(lid).name}' 레이어로 이동")

    def assign_by_index(self, k):
        if k < len(self.doc.layers):
            self.assign_to(self.doc.layers[k].id)

    def add_layer_dialog(self):
        name, ok = QInputDialog.getText(self, "레이어 추가", "레이어 이름:")
        if ok and name.strip():
            self.doc.add_layer(name.strip())

    def rename_layer_dialog(self):
        lid = self.current_layer_id()
        if lid in (None, 0):
            return
        name, ok = QInputDialog.getText(self, "이름 변경", "새 이름:", text=self.doc.layer(lid).name)
        if ok and name.strip():
            self.doc.rename_layer(lid, name.strip())

    def delete_layer(self):
        lid = self.current_layer_id()
        if lid in (None, 0):
            return
        L = self.doc.layer(lid)
        if QMessageBox.question(self, "레이어 삭제", f"'{L.name}' 레이어를 삭제합니다.\n소속 개체는 '미분류'로 돌아갑니다.") == QMessageBox.Yes:
            self.doc.delete_layer(lid)

    # ---------------------------------------------------------------- style panel
    def refresh_style_table(self):
        d = self.doc
        self._style_order = sorted(range(len(d.styles)), key=lambda s: -d.styles[s].count)
        t = self.style_tbl
        t.blockSignals(True)
        t.setRowCount(len(d.styles))
        for r, s in enumerate(self._style_order):
            st = d.styles[s]
            it0 = QTableWidgetItem(); it0.setIcon(swatch(st.fill, st.stroke)); it0.setData(Qt.UserRole, s)
            t.setItem(r, 0, it0)
            t.setItem(r, 1, QTableWidgetItem(d.PT_NAMES[st.ptype] + (" (점선)" if st.dashed else "")))
            t.setItem(r, 2, QTableWidgetItem(f"{st.width:.1f}pt" if st.ptype == 3 else (f"{st.width:.2f}" if st.ptype != 1 else "-")))
            t.setItem(r, 3, QTableWidgetItem(f"{st.count:,}"))
            t.setItem(r, 4, QTableWidgetItem(""))
        t.setColumnWidth(0, 60); t.setColumnWidth(1, 90); t.setColumnWidth(2, 50); t.setColumnWidth(3, 70)
        t.blockSignals(False)
        self.refresh_style_layers()

    def refresh_style_layers(self):
        d = self.doc
        if not d.loaded or not hasattr(self, "_style_order"):
            return
        mat = np.zeros((len(d.styles), d.next_layer_id), np.int32)
        np.add.at(mat, (d.sig, d.assign), 1)
        for r, s in enumerate(self._style_order):
            row = mat[s]; nz = np.nonzero(row)[0]
            if len(nz) == 1:
                txt = d.layer(int(nz[0])).name if d.layer(int(nz[0])) else "?"
            else:
                top = sorted(nz, key=lambda k: -row[k])[:2]
                txt = "혼합: " + ", ".join(f"{d.layer(int(k)).name} {row[k]:,}" for k in top if d.layer(int(k)))
            self.style_tbl.item(r, 4).setText(txt)

    def _style_selected(self):
        rows = sorted({i.row() for i in self.style_tbl.selectedIndexes()})
        if not rows:
            return
        sids = [self._style_order[r] for r in rows]
        idx = np.concatenate([self.doc.style_members(s) for s in sids])
        self.doc.set_selection(idx)
        self.msg_lbl.setText(f"스타일 {len(sids)}종 선택: 개체 {len(idx):,}개")

    def _style_menu(self, pos):
        if not self.style_tbl.selectedIndexes():
            return
        m = QMenu(self)
        sub = m.addMenu("선택한 스타일 전체를 레이어로 이동")
        for L in self.doc.layers:
            sub.addAction(L.name, lambda lid=L.id: self.assign_to(lid))
        m.exec(self.style_tbl.viewport().mapToGlobal(pos))

    # ---------------------------------------------------------------- shutdown
    def closeEvent(self, ev):
        self.rt.stop()
        super().closeEvent(ev)


def main(argv=None):
    argv = sys.argv if argv is None else argv
    app = QApplication(argv)
    w = MainWindow()
    w.show()
    if len(argv) > 1:
        w.open_path(argv[1])
    return app.exec()
