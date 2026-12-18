"""pdfium render thread.  All pdfium calls happen on this one thread (pdfium is not thread-safe)."""
import queue
import pypdfium2 as pdfium
from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QImage


class RenderThread(QThread):
    opened = Signal(int, bool, str)                               # token, ok, message
    rendered = Signal(int, QImage, float, float, float, float, float)   # req, image, x0, y0, w, h, scale

    def __init__(self, parent=None):
        super().__init__(parent)
        self.q = queue.Queue()
        self.doc = None
        self.page = None
        self._keep = None
        self.size = (0.0, 0.0)

    # --- API (called from the GUI thread)
    def open_source(self, token, source):
        self.q.put(("open", token, source))

    def render(self, req, x0, y0, w, h, scale):
        self.q.put(("render", req, x0, y0, w, h, scale))

    def stop(self):
        self.q.put(None)
        self.wait(5000)

    # --- thread body
    def run(self):
        while True:
            item = self.q.get()
            if item is None:
                return
            batch = [item]
            while True:
                try:
                    nxt = self.q.get_nowait()
                except queue.Empty:
                    break
                if nxt is None:
                    return
                batch.append(nxt)
            opens = [b for b in batch if b[0] == "open"]
            renders = [b for b in batch if b[0] == "render"]
            if opens:
                self._open(*opens[-1][1:])
            if renders and self.page is not None:
                self._render(*renders[-1][1:])

    def _open(self, token, source):
        try:
            if self.page is not None:
                self.page.close()
            if self.doc is not None:
                self.doc.close()
            self._keep = source
            self.doc = pdfium.PdfDocument(source)
            self.page = self.doc[0]
            self.size = self.page.get_size()
            self.opened.emit(token, True, "")
        except Exception as e:                         # pragma: no cover
            self.page = None
            self.opened.emit(token, False, str(e))

    def _render(self, req, x0, y0, w, h, scale):
        W, H = self.size
        x0 = max(0.0, x0); y0 = max(0.0, y0)
        w = min(w, W - x0); h = min(h, H - y0)
        if w <= 0 or h <= 0:
            return
        try:
            bmp = self.page.render(scale=scale, crop=(x0, H - (y0 + h), W - (x0 + w), y0))
            pil = bmp.to_pil().convert("RGB")
            img = QImage(pil.tobytes(), pil.width, pil.height, 3 * pil.width, QImage.Format_RGB888).copy()
            self.rendered.emit(req, img, x0, y0, w, h, scale)
        except Exception:                              # pragma: no cover
            pass
