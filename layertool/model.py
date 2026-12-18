"""Document model: parsed objects, layers, selection logic, undo/redo.  No Qt dependency."""
if not __package__:      # python <이 파일>.py 로 직접 실행한 경우
    raise SystemExit("이 파일은 직접 실행하는 파일이 아닙니다.\n프로젝트 폴더(main.py 가 있는 곳)에서  python main.py  로 실행하세요.")
import io, json, collections
import numpy as np
import pikepdf
from . import pdfparse as sp
from . import geometry, export, xform, fontinfo, textfont
from .colors import ColorTable


class Layer:
    def __init__(self, lid, name, visible=True, color=(120, 120, 120), ocg=None, parent=None):
        self.id, self.name, self.visible, self.color = lid, name, visible, color
        self.ocg = ocg            # (objnum, gen) of the PDF's own OCG object, if the layer came from the file
        self.parent = parent      # parent layer id (hierarchy from the PDF's /Order), display/export only

    def depth(self, doc):
        d, p, seen = 0, self.parent, set()
        while p is not None and p not in seen:
            seen.add(p); d += 1
            q = doc.layer(p); p = q.parent if q else None
        return d


PALETTE = [(230, 57, 70), (29, 120, 116), (244, 162, 97), (69, 123, 157), (131, 56, 236),
           (42, 157, 143), (233, 196, 106), (214, 40, 40), (106, 76, 147), (0, 119, 182)]
DEFAULT_LAYERS = ["배경", "등고선", "도로", "건물", "마크", "글자"]


class StyleInfo:
    __slots__ = ("sid", "ptype", "fill", "stroke", "width", "dashed", "count", "example")


class LayerDocument:
    PT_NAMES = {0: "선", 1: "면", 2: "면+선", 3: "글자"}

    def __init__(self):
        self.path = None
        self.observers = []
        self.layers = [Layer(0, "미분류", True, (160, 160, 160))]
        self.next_layer_id = 1
        self._undo, self._redo = [], []
        self.loaded = False

    # ------------------------------------------------------------------ events
    def _emit(self, kind):
        for cb in self.observers:
            cb(kind)

    # ------------------------------------------------------------------ existing layers (OCG)
    def _read_layers(self, pdf, page):
        """-> (layers, {content-stream property name -> layer id}, notes)"""
        layers = [Layer(0, "미분류", True, (160, 160, 160))]
        notes, by_gen = [], {}

        def new_layer(obj):
            lid = len(layers)
            name = str(obj.get("/Name", f"레이어 {lid}"))
            L = Layer(lid, name, True, PALETTE[(lid - 1) % len(PALETTE)], tuple(obj.objgen) if obj.is_indirect else None)
            layers.append(L)
            if L.ocg:
                by_gen[L.ocg] = L
            return L

        ocp = pdf.Root.get("/OCProperties")
        if ocp is not None:
            for o in ocp.get("/OCGs", []):
                if o.is_indirect:
                    new_layer(o)
            D = ocp.get("/D")
            if D is not None:
                vis = str(D.get("/BaseState", "/ON")) != "/OFF"
                for L in layers[1:]:
                    L.visible = vis
                for o in D.get("/ON", []):
                    L = by_gen.get(tuple(o.objgen))
                    if L:
                        L.visible = True
                for o in D.get("/OFF", []):
                    L = by_gen.get(tuple(o.objgen))
                    if L:
                        L.visible = False
                ordered = []

                def walk(arr, parent):
                    last = None
                    for it in arr:
                        if isinstance(it, pikepdf.Array):
                            items = list(it)
                            if items and isinstance(items[0], pikepdf.String):
                                walk(items[1:], parent)                       # labelled group
                            else:
                                walk(items, last.id if last else parent)      # children of previous layer
                        elif isinstance(it, pikepdf.Dictionary) and it.is_indirect:
                            L = by_gen.get(tuple(it.objgen))
                            if L is not None and L not in ordered:
                                L.parent = parent
                                ordered.append(L); last = L
                try:
                    walk(D.get("/Order", []), None)
                except Exception as e:
                    notes.append(f"레이어 계층(/Order)을 읽지 못했습니다: {e}")
                rest = [L for L in layers[1:] if L not in ordered]
                layers[1:] = ordered + rest
        # names used by '/OC /name BDC' in the content stream
        oc_map = {}
        try:
            res = getattr(page, "resources", None) or page.obj.get("/Resources")
            props = res.get("/Properties") if res is not None else None
        except Exception:
            props = None
        if props is not None:
            multi = 0
            for k, v in props.items():
                key = str(k).lstrip("/")
                typ = str(v.get("/Type", ""))
                target = None
                if typ == "/OCG":
                    target = v
                elif typ == "/OCMD":
                    g = v.get("/OCGs")
                    if isinstance(g, pikepdf.Array):
                        multi += 1 if len(g) > 1 else 0
                        target = g[0] if len(g) else None
                    else:
                        target = g
                if target is not None and target.is_indirect:
                    L = by_gen.get(tuple(target.objgen)) or new_layer(target)
                    oc_map[key] = L.id
            if multi:
                notes.append(f"복수 레이어 조건(OCMD) {multi}개는 첫 번째 레이어로 단순화했습니다.")
        return layers, oc_map, notes

    # ------------------------------------------------------------------ loading
    def load(self, path, progress=lambda m: None):
        progress("PDF 여는 중...")
        pdf = pikepdf.open(path)
        page = pdf.pages[0]
        self.page_count = len(pdf.pages)
        self.warnings = []
        if self.page_count > 1:
            self.warnings.append(f"{self.page_count}페이지 중 1페이지만 불러옵니다.")
        if int(page.obj.get("/Rotate", 0)) % 360:
            self.warnings.append("회전된 페이지는 아직 지원하지 않습니다.")
        box = [float(v) for v in (page.obj.get("/CropBox") or page.MediaBox)]
        self.box = box
        self.W, self.H = box[2] - box[0], box[3] - box[1]
        progress("콘텐츠 스트림 읽는 중...")
        contents = page.obj.Contents
        streams = [s.read_bytes() for s in (contents if isinstance(contents, pikepdf.Array) else [contents])]
        self.data = b"\n".join(streams)
        progress(f"개체 추출 중... ({len(self.data)/1e6:.0f} MB)")
        self.fonts = fontinfo.page_fonts(page)
        res = sp.parse(self.data, self.fonts)
        self.objs = res.objs
        self.specials = res.specials
        self.styles_raw = res.styles
        N = len(self.objs)
        progress("색상 변환 중...")
        self.colors = ColorTable(pdf, page, res.colors)
        self.warnings += self.colors.warnings[:3]
        progress("인덱스 만드는 중...")
        bb = np.empty((N, 4)); ptype = np.empty(N, np.int8)
        width = np.empty(N); nseg = np.empty(N, np.int32)
        fillid = np.empty(N, np.int32); strokeid = np.empty(N, np.int32)
        sigkey = []
        for i, o in enumerate(self.objs):
            bb[i] = (o[sp.X0] - box[0], box[3] - o[sp.Y1], o[sp.X1] - box[0], box[3] - o[sp.Y0])
            if o[sp.OP] == "T":
                pt = 3
                wv = o[sp.TEXT][2]
            else:
                pt = 2 if (o[sp.FILL] >= 0 and o[sp.STROKE] >= 0) else (1 if o[sp.FILL] >= 0 else 0)
                wv = o[sp.WIDTH]
            ptype[i] = pt
            width[i] = wv; nseg[i] = o[sp.NSEG]
            fillid[i] = o[sp.FILL]; strokeid[i] = o[sp.STROKE]
            d = res.styles[o[sp.STYLE]][3]
            dashed = not (b"[ ]" in d or b"[]" in d)
            sigkey.append((pt, o[sp.FILL], o[sp.STROKE], round(wv, 2 if pt != 3 else 1), dashed))
        self.bbox, self.ptype, self.width, self.nseg = bb, ptype, width, nseg
        sigidx, self.styles = {}, []
        self.sig = np.empty(N, np.int32)
        for i, k in enumerate(sigkey):
            s = sigidx.get(k)
            if s is None:
                s = len(self.styles); sigidx[k] = s
                si = StyleInfo(); si.sid = s; si.ptype = k[0]
                si.fill = self.colors.hex(k[1]); si.stroke = self.colors.hex(k[2])
                si.width = k[3]; si.dashed = k[4]; si.count = 0; si.example = i
                self.styles.append(si)
            self.sig[i] = s; self.styles[s].count += 1
        # objects drawn on the very same path (e.g. road casing + inner line)
        groups = collections.defaultdict(list)
        for i, o in enumerate(self.objs):
            if ptype[i] == 0:
                groups[(round(o[sp.X0], 1), round(o[sp.Y0], 1), round(o[sp.X1], 1), round(o[sp.Y1], 1), o[sp.NSEG])].append(i)
        self.stack_of = np.full(N, -1, np.int32); self.stacks = []
        for lst in groups.values():
            if len(lst) > 1:
                for i in lst:
                    self.stack_of[i] = len(self.stacks)
                self.stacks.append(np.array(lst, np.int32))
        progress("기존 레이어 읽는 중...")
        self.layers, oc_map, notes = self._read_layers(pdf, page)
        self.next_layer_id = max(L.id for L in self.layers) + 1
        self._undo, self._redo = [], []
        self.assign = np.zeros(N, np.int16)
        self.orig_bbox = self.bbox.copy()
        self.xf = np.tile(np.array([1, 0, 0, 1, 0, 0], float), (N, 1))      # per-object transform (page space)
        self.zkey = np.arange(N, dtype=float)                                # paint order key
        self.deleted = np.zeros(N, bool)                                     # soft-deleted objects (left out when saving)
        self.keep_width = True
        self.ctx = export.ExportContext(self.data, res, box)
        self.n0 = N                                   # objects of the file; typed-in text objects follow
        self.data0 = self.data
        self.texts = []
        self.end_ctm = res.end_ctm
        unresolved = 0
        for i, o in enumerate(self.objs):
            oc = o[sp.OC]
            if oc is not None:
                lid = oc_map.get(oc)
                if lid is None:
                    unresolved += 1
                else:
                    self.assign[i] = lid
        self.oc_strip = res.oc_strip
        self.orig_assign = self.assign.copy()
        self.orig_hidden = frozenset(L.id for L in self.layers if not L.visible)
        self.warnings += notes
        if len(self.layers) > 1:
            self.warnings.append(f"기존 레이어 {len(self.layers) - 1}개를 불러왔습니다.")
        if res.nested_oc:
            self.warnings.append(f"중첩 레이어 안의 개체 {res.nested_oc:,}개는 가장 안쪽 레이어로 분류했습니다.")
        if res.oc_with_specials:
            self.warnings.append(f"그라데이션·텍스트 등이 함께 든 레이어 구간 {res.oc_with_specials}개는 원본 표시를 유지합니다.")
        if unresolved:
            self.warnings.append(f"레이어 정의를 찾지 못한 개체 {unresolved:,}개는 미분류로 두었습니다.")
        if any(k == "Do" for _, k in self.specials):
            self.warnings.append("Form XObject/이미지가 있습니다. 그 내부 개체는 분류 대상이 아닙니다.")
        self.selection = np.zeros(0, np.int32)
        self._geom_cache = collections.OrderedDict(); self._geom_pts = 0
        self.path = path
        self.loaded = True
        progress("완료")
        self._emit("loaded")

    @property
    def n(self):
        return len(self.objs)

    # ------------------------------------------------------------------ layers
    def layer(self, lid):
        for L in self.layers:
            if L.id == lid:
                return L

    def layer_counts(self):
        c = np.bincount(self.assign[~self.deleted], minlength=self.next_layer_id)
        return {L.id: int(c[L.id]) if L.id < len(c) else 0 for L in self.layers}

    def hidden_ids(self):
        return [L.id for L in self.layers if not L.visible]

    def visible_mask(self):
        hid = self.hidden_ids()
        m = ~self.deleted
        if hid:
            m &= ~np.isin(self.assign, hid)
        return m

    def _push(self, cmd):
        cmd[0](); self._undo.append(cmd); self._redo.clear(); self._emit("layers")

    def add_layer(self, name):
        lid = self.next_layer_id; self.next_layer_id += 1
        col = PALETTE[(lid - 1) % len(PALETTE)]
        L = Layer(lid, name, True, col)
        self._push((lambda: self.layers.append(L), lambda: self.layers.remove(L)))
        return L

    def add_default_layers(self):
        have = {L.name for L in self.layers}
        for nm in DEFAULT_LAYERS:
            if nm not in have:
                self.add_layer(nm)

    def rename_layer(self, lid, name):
        L = self.layer(lid); old = L.name
        def do(): L.name = name
        def undo(): L.name = old
        self._push((do, undo))

    def delete_layer(self, lid):
        if lid == 0:
            return
        L = self.layer(lid); pos = self.layers.index(L)
        idx = np.nonzero(self.assign == lid)[0]
        def do():
            self.assign[idx] = 0; self.layers.remove(L)
        def undo():
            self.layers.insert(pos, L); self.assign[idx] = lid
        self._push((do, undo))

    def set_visible(self, lid, visible):
        self.layer(lid).visible = visible
        self._emit("visibility")

    def assign_selection(self, lid):
        return self.assign_objects(self.selection, lid)

    def assign_objects(self, idx, lid):
        idx = np.asarray(idx, np.int32)
        if len(idx) == 0:
            return 0
        old = self.assign[idx].copy()
        changed = int((old != lid).sum())
        if changed == 0:
            return 0
        def do(): self.assign[idx] = lid
        def undo(): self.assign[idx] = old
        self._push((do, undo))
        return changed

    def undo(self):
        if self._undo:
            cmd = self._undo.pop(); cmd[1](); self._redo.append(cmd); self._emit(cmd[2] if len(cmd) > 2 else "layers")

    def redo(self):
        if self._redo:
            cmd = self._redo.pop(); cmd[0](); self._undo.append(cmd); self._emit(cmd[2] if len(cmd) > 2 else "layers")

    # ------------------------------------------------------------------ selection
    def set_selection(self, idx, mode="replace"):
        idx = np.unique(np.asarray(idx, np.int32))
        if mode == "add":
            idx = np.union1d(self.selection, idx)
        elif mode == "toggle":
            idx = np.setxor1d(self.selection, idx)
        self.selection = idx.astype(np.int32)
        self._emit("selection")

    def clear_selection(self):
        self.set_selection([])

    def _geom(self, i):
        g = self._geom_cache.get(i)
        if g is None:
            g = geometry.polylines(self.data, self.objs[i])
            self._geom_cache[i] = g
            self._geom_pts += sum(len(p) for p, _ in g)
            while self._geom_pts > 8_000_000 and len(self._geom_cache) > 1:
                _, old = self._geom_cache.popitem(last=False)
                self._geom_pts -= sum(len(p) for p, _ in old)
        else:
            self._geom_cache.move_to_end(i)
        return g

    def geometry_of(self, i):
        """polylines in DISPLAY coords (y down, origin top-left of the page box)."""
        out = []
        T = xform.M3(self.xf[i]) if self._has_xf(i) else None
        for pts, cl in self._geom(i):
            q = pts.copy()
            if T is not None:
                q = q @ T[:2, :2] + T[2, :2]
            q[:, 0] -= self.box[0]; q[:, 1] = self.box[3] - q[:, 1]
            out.append((q, cl))
        return out

    def _has_xf(self, i):
        return not xform.is_identity(self.xf[i:i + 1])[0]

    def pick(self, x, y, tol, type_filter=None):
        """Topmost visible object under display point (x,y).  tol in page units."""
        bb = self.bbox
        m = (bb[:, 0] - tol <= x) & (x <= bb[:, 2] + tol) & (bb[:, 1] - tol <= y) & (y <= bb[:, 3] + tol)
        m &= self.visible_mask()
        if type_filter is not None:
            m &= np.isin(self.ptype, list(type_filter))
        cand = np.nonzero(m)[0][::-1]                         # last painted first
        py = self.box[3] - y; px = x + self.box[0]            # back to PDF space
        for i in cand:
            if self._hit(int(i), px, py, tol):
                return int(i)
        return None

    def _hit(self, i, px, py, tol):
        o = self.objs[i]
        polys = self._geom(i)
        p = np.array([px, py])
        if self._has_xf(i):                                  # test in the object's own (untransformed) space
            Ti = np.linalg.inv(xform.M3(self.xf[i]))
            p = p @ Ti[:2, :2] + Ti[2, :2]
        if o[sp.STROKE] >= 0:
            half = o[sp.WIDTH] / 2.0 + tol
            for pts, cl in polys:
                q = np.vstack([pts, pts[:1]]) if cl and len(pts) > 1 else pts
                if geometry._seg_dist(q, p) <= half:
                    return True
        if o[sp.FILL] >= 0:
            if geometry._inside(polys, p, o[sp.OP] in ("f*", "B*", "b*")):
                return True
            for pts, cl in polys:
                q = np.vstack([pts, pts[:1]]) if len(pts) > 1 else pts
                if geometry._seg_dist(q, p) <= tol:
                    return True
        return False

    def select_box(self, x0, y0, x1, y1, intersect=False, type_filter=None):
        bb = self.bbox
        if intersect:
            m = (bb[:, 2] >= x0) & (bb[:, 0] <= x1) & (bb[:, 3] >= y0) & (bb[:, 1] <= y1)
        else:
            m = (bb[:, 0] >= x0) & (bb[:, 2] <= x1) & (bb[:, 1] >= y0) & (bb[:, 3] <= y1)
        m &= self.visible_mask()
        if type_filter is not None:
            m &= np.isin(self.ptype, list(type_filter))
        return np.nonzero(m)[0].astype(np.int32)

    def similar_to(self, idx):
        """All visible objects sharing the style (colour, width, dash, paint type) of idx."""
        idx = np.asarray(idx, np.int32)
        if len(idx) == 0:
            return idx
        m = np.isin(self.sig, np.unique(self.sig[idx])) & self.visible_mask()
        return np.nonzero(m)[0].astype(np.int32)

    def with_stack(self, idx):
        """Add objects drawn on the same path (road casing + inner line)."""
        idx = np.asarray(idx, np.int32)
        st = np.unique(self.stack_of[idx]); st = st[st >= 0]
        extra = [self.stacks[s] for s in st]
        out = np.union1d(idx, np.concatenate(extra)).astype(np.int32) if extra else idx
        return out[~self.deleted[out]]

    def style_members(self, sid):
        return np.nonzero((self.sig == sid) & self.visible_mask())[0].astype(np.int32)

    # ------------------------------------------------------------------ export / projects
    def wrapped_stream(self, assign=None, wrap_unassigned=False, xf=None, zkey=None, ctx=None, deleted=None):
        stream, info = export.build_stream_ex(
            self.ctx if ctx is None else ctx, self.assign if assign is None else assign,
            self.xf if xf is None else xf, self.zkey if zkey is None else zkey,
            self.oc_strip, wrap_unassigned, self.keep_width, self.deleted if deleted is None else deleted)
        self.last_export_info = info
        return stream, info

    def export_pdf(self, target, compress=True):
        stream, info = self.wrapped_stream()
        # unassigned objects stay outside any layer (always visible); user-made layers are kept even if empty
        layers = [L for L in self.layers if L.id != 0]
        export.write_pdf(self.path, stream, layers, target, compress, self.texts)
        return info

    def snapshot(self):
        """state needed by render_pdf_bytes(), copied so a worker thread can use it"""
        return dict(assign=self.assign.copy(), xf=self.xf.copy(), zkey=self.zkey.copy(), ctx=self.ctx.snapshot(),
                    texts=list(self.texts), keep_width=self.keep_width, deleted=self.deleted.copy())

    def render_pdf_bytes(self, assign=None, layers=None, xf=None, zkey=None, ctx=None, texts=None, deleted=None):
        """In-memory PDF with OCG visibility applied (used by the viewer).  Pass snapshots when
        calling from a worker thread."""
        assign = self.assign if assign is None else assign
        layers = self.layers if layers is None else layers
        stream, _ = self.wrapped_stream(assign, True, xf, zkey, ctx, deleted)
        used = set(int(v) for v in np.unique(assign))
        bio = io.BytesIO()
        export.write_pdf(self.path, stream, [L for L in layers if L.id in used or L.id != 0], bio, compress=False,
                         texts=self.texts if texts is None else texts)
        return bio.getvalue()

    # ------------------------------------------------------------------ typed-in text
    _ROW_ARRAYS = ("bbox", "orig_bbox", "ptype", "width", "nseg", "sig", "stack_of", "assign", "xf", "zkey", "deleted")

    def text_index(self, i):
        """index into self.texts for object i, or None if it is an object of the file"""
        k = int(i) - self.n0
        return k if 0 <= k < len(self.texts) else None

    def new_text_indices(self, idx=None):
        idx = self.selection if idx is None else np.asarray(idx, np.int32)
        return idx[(idx >= self.n0) & (idx < self.n0 + len(self.texts))]

    def _blank_rows(self, m):
        return dict(bbox=np.zeros((m, 4)), orig_bbox=np.zeros((m, 4)), ptype=np.full(m, 3, np.int8), width=np.zeros(m),
                    nseg=np.ones(m, np.int32), sig=np.zeros(m, np.int32), stack_of=np.full(m, -1, np.int32),
                    assign=np.zeros(m, np.int16), xf=np.tile(np.array([1, 0, 0, 1, 0, 0], float), (m, 1)),
                    zkey=np.zeros(m), deleted=np.zeros(m, bool))

    def _insert_rows(self, pos, rows):
        for nm in self._ROW_ARRAYS:
            setattr(self, nm, np.insert(getattr(self, nm), pos, rows[nm], axis=0))

    def _delete_rows(self, pos):
        saved = {nm: getattr(self, nm)[pos:pos + 1].copy() for nm in self._ROW_ARRAYS}
        for nm in self._ROW_ARRAYS:
            setattr(self, nm, np.delete(getattr(self, nm), pos, axis=0))
        return saved

    def _text_style(self, item, i):
        hexc = "#%02x%02x%02x" % tuple(item.color)
        for st in self.styles:
            if st.ptype == 3 and st.fill == hexc and abs(st.width - round(item.size, 1)) < 1e-9:
                return st.sid
        si = StyleInfo(); si.sid = len(self.styles); si.ptype = 3; si.fill = hexc; si.stroke = self.colors.hex(-1)
        si.width = round(item.size, 1); si.dashed = False; si.count = 0; si.example = i
        self.styles.append(si)
        return si.sid

    def _rebuild_text_region(self):
        """regenerate the appended content (all typed-in text), object records and row geometry"""
        n0, items = self.n0, self.texts
        if items:
            region, infos, _ = textfont.generate(items, self.end_ctm)
            res = sp.parse(region, infos)
            recs = [o for o in res.objs if o[sp.OP] == "T"]
            if len(recs) != len(items):
                raise RuntimeError(f"글자 개체 생성 오류 ({len(recs)} / {len(items)})")
            base = len(self.data0) + 1
            self.data = self.data0 + b"\n" + region
            shifted = []
            for o, it in zip(recs, items):
                r = list(o); r[sp.START] += base; r[sp.END] += base; r[sp.STYLE] = 0; r[sp.OC] = None
                t = o[sp.TEXT]; r[sp.TEXT] = (t[0], t[1], t[2], it.text)
                shifted.append(tuple(r))
            recs = shifted
        else:
            self.data = self.data0
            recs = []
        self.objs[n0:] = recs
        self.ctx.data = self.data
        self.ctx.is_text = np.concatenate([self.ctx.is_text[:n0], np.ones(len(items), bool)])
        n = n0 + len(items)
        if len(self.assign) != n:
            raise RuntimeError("행 수 불일치")
        for k, (o, it) in enumerate(zip(recs, items)):
            i = n0 + k
            self.orig_bbox[i] = (o[sp.X0] - self.box[0], self.box[3] - o[sp.Y1], o[sp.X1] - self.box[0], self.box[3] - o[sp.Y0])
            self.width[i] = o[sp.TEXT][2]
            self.sig[i] = self._text_style(it, i)
        self.zkey[n0:] = np.arange(n0, n, dtype=float)
        if len(items):
            self._recompute_bbox(np.arange(n0, n))
        self._recount_styles()
        self._geom_cache.clear(); self._geom_pts = 0

    def _recount_styles(self):
        cnt = np.bincount(self.sig[~self.deleted], minlength=len(self.styles))
        for st in self.styles:
            st.count = int(cnt[st.sid])

    def _push_t(self, do, undo):
        do(); self._undo.append((do, undo, "texts")); self._redo.clear(); self._emit("texts")

    def add_text(self, item):
        """add typed-in text; returns object index"""
        k = len(self.texts)
        def do():
            self.texts.append(item)
            self._insert_rows(self.n0 + k, self._blank_rows(1))
            self._rebuild_text_region()
            self.selection = np.array([self.n0 + k], np.int32)
        def undo():
            self.texts.pop(); self._delete_rows(self.n0 + k)
            self._rebuild_text_region()
            self.selection = np.zeros(0, np.int32)
        self._push_t(do, undo)
        return self.n0 + k

    def edit_text(self, k, item):
        old = self.texts[k]
        def do():
            self.texts[k] = item; self._rebuild_text_region()
        def undo():
            self.texts[k] = old; self._rebuild_text_region()
        self._push_t(do, undo)

    def delete_text(self, k):
        item = self.texts[k]
        box = {}
        def do():
            box["rows"] = self._delete_rows(self.n0 + k)
            self.texts.pop(k); self._rebuild_text_region()
            self.selection = np.zeros(0, np.int32)
        def undo():
            self.texts.insert(k, item)
            self._insert_rows(self.n0 + k, box["rows"])
            self._rebuild_text_region()
            self.selection = np.zeros(0, np.int32)
        self._push_t(do, undo)

    # ------------------------------------------------------------------ deleting objects
    def _after_delete(self):
        self._recount_styles()
        if len(self.selection):
            self.selection = self.selection[~self.deleted[self.selection]]

    def delete_objects(self, idx=None):
        """delete objects (default: selection).  Objects of the PDF are only marked (undoable, left out when saving);
        typed-in text is removed.  Returns (file objects deleted, typed-in texts deleted)."""
        idx = np.unique(self.selection if idx is None else np.asarray(idx, np.int32))
        fidx = idx[idx < self.n0]
        fidx = fidx[~self.deleted[fidx]]
        if len(fidx):
            def do():
                self.deleted[fidx] = True; self._after_delete()
            def undo():
                self.deleted[fidx] = False; self._after_delete()
            self._push_t(do, undo)
        nt = self.delete_new_texts(idx)
        return len(fidx), nt

    def restore_deleted(self):
        """undoable: bring back every deleted object of the PDF"""
        idx = np.nonzero(self.deleted)[0]
        if len(idx) == 0:
            return 0
        def do():
            self.deleted[idx] = False; self._after_delete()
        def undo():
            self.deleted[idx] = True; self._after_delete()
        self._push_t(do, undo)
        return len(idx)

    def delete_new_texts(self, idx=None):
        """delete the typed-in text objects among idx (default: selection); returns how many"""
        ks = sorted((int(i) - self.n0 for i in self.new_text_indices(idx)), reverse=True)
        for k in ks:
            self.delete_text(k)
        return len(ks)

    # ------------------------------------------------------------------ transforms / order
    def is_modified(self):
        """True if any object was moved/rotated/scaled or re-ordered."""
        return bool(self.texts or self.deleted.any() or (~xform.is_identity(self.xf)).any() or (self.zkey != np.arange(self.n)).any())

    def _recompute_bbox(self, idx):
        ob = self.orig_bbox[idx]
        x = np.stack([ob[:, 0], ob[:, 2], ob[:, 0], ob[:, 2]], 1) + self.box[0]
        y = self.box[3] - np.stack([ob[:, 1], ob[:, 1], ob[:, 3], ob[:, 3]], 1)
        t = self.xf[idx]
        X = x * t[:, 0:1] + y * t[:, 2:3] + t[:, 4:5]
        Y = x * t[:, 1:2] + y * t[:, 3:4] + t[:, 5:6]
        self.bbox[idx, 0] = X.min(1) - self.box[0]; self.bbox[idx, 2] = X.max(1) - self.box[0]
        self.bbox[idx, 1] = self.box[3] - Y.max(1); self.bbox[idx, 3] = self.box[3] - Y.min(1)

    def _set_state(self, idx, xf_new, z_new=None):
        """undoable replacement of transform (and optionally z) values for objects idx"""
        idx = np.asarray(idx, np.int32)
        old_xf = self.xf[idx].copy(); old_z = self.zkey[idx].copy()
        def do():
            self.xf[idx] = xf_new
            if z_new is not None:
                self.zkey[idx] = z_new
            self._recompute_bbox(idx)
        def undo():
            self.xf[idx] = old_xf; self.zkey[idx] = old_z; self._recompute_bbox(idx)
        cmd = (do, undo)
        cmd[0](); self._undo.append(cmd); self._redo.clear()
        for i in idx[:2000]:
            self._geom_cache.pop(int(i), None)
        self._emit("transform")

    # display <-> page helpers (display: y down, origin = page box top-left)
    def sel_center(self, idx=None):
        idx = self.selection if idx is None else idx
        bb = self.bbox[idx]
        return ((bb[:, 0].min() + bb[:, 2].max()) / 2, (bb[:, 1].min() + bb[:, 3].max()) / 2)

    def _to_page(self, x, y):
        return x + self.box[0], self.box[3] - y

    def transform_objects(self, idx, P):
        idx = np.asarray(idx, np.int32)
        if len(idx) == 0:
            return
        self._set_state(idx, xform.compose_rows(self.xf[idx], P))

    def move_selection(self, dx, dy):
        """dx, dy in display units (dy > 0 moves DOWN on screen)"""
        self.transform_objects(self.selection, xform.move(dx, -dy))

    def rotate_selection(self, deg_cw, center=None):
        cx, cy = self.sel_center() if center is None else center
        px, py = self._to_page(cx, cy)
        self.transform_objects(self.selection, xform.rotate_ccw(-deg_cw, px, py))

    def scale_selection(self, sx, sy=None, center=None):
        cx, cy = self.sel_center() if center is None else center
        px, py = self._to_page(cx, cy)
        self.transform_objects(self.selection, xform.scale(sx, sx if sy is None else sy, px, py))

    def reset_transform(self, idx=None):
        idx = self.selection if idx is None else np.asarray(idx, np.int32)
        if len(idx):
            self._set_state(idx, np.tile(np.array([1, 0, 0, 1, 0, 0], float), (len(idx), 1)))

    def reset_order(self, idx=None):
        idx = self.selection if idx is None else np.asarray(idx, np.int32)
        if len(idx):
            self._set_state(idx, self.xf[idx].copy(), idx.astype(float))

    def reorder(self, mode):
        """mode: front | back | forward | backward   (the selection moves as one block)"""
        sel = self.selection
        sel = sel[self.ptype[sel] != 3]               # text objects keep their place in the paint order
        if len(sel) == 0:
            return 0
        z = self.zkey
        order = sel[np.argsort(z[sel], kind="stable")]
        k = len(order)
        sm = np.zeros(self.n, bool); sm[sel] = True
        if mode == "front":
            new = z.max() + 1.0 + np.arange(k)
        elif mode == "back":
            new = z.min() - k + np.arange(k, dtype=float)
        else:
            bb = self.bbox[sel]
            ux0, uy0, ux1, uy1 = bb[:, 0].min(), bb[:, 1].min(), bb[:, 2].max(), bb[:, 3].max()
            ov = ((self.bbox[:, 2] >= ux0) & (self.bbox[:, 0] <= ux1) & (self.bbox[:, 3] >= uy0) & (self.bbox[:, 1] <= uy1)) & ~sm
            if mode == "forward":
                cand = np.nonzero(ov & (z > z[order[-1]]))[0]
                if len(cand) == 0:
                    return 0
                t = cand[np.argmin(z[cand])]
                above = z[(~sm) & (z > z[t])]
                top = above.min() if len(above) else z[t] + 1.0
                new = z[t] + (top - z[t]) * (np.arange(1, k + 1) / (k + 1))
            else:
                cand = np.nonzero(ov & (z < z[order[0]]))[0]
                if len(cand) == 0:
                    return 0
                t = cand[np.argmax(z[cand])]
                below = z[(~sm) & (z < z[t])]
                bot = below.max() if len(below) else z[t] - 1.0
                new = z[t] - (z[t] - bot) * (np.arange(k, 0, -1) / (k + 1))
        self._set_state(order, self.xf[order].copy(), new)
        return k

    def save_project(self, fn):
        a = self.assign
        ch = np.nonzero(np.diff(a))[0] + 1
        starts = np.concatenate([[0], ch]); ends = np.concatenate([ch, [len(a)]])
        rle = [[int(a[s]), int(e - s)] for s, e in zip(starts, ends)]
        json.dump({"version": 1, "pdf": self.path, "object_count": self.n,
                   "layers": [dict(id=L.id, name=L.name, visible=L.visible, color=list(L.color), ocg=L.ocg, parent=L.parent) for L in self.layers],
                   "assign_rle": rle,
                   "xf": {"idx": np.nonzero(~xform.is_identity(self.xf))[0].tolist(),
                          "val": self.xf[~xform.is_identity(self.xf)].tolist()},
                   "z": {"idx": np.nonzero(self.zkey != np.arange(self.n))[0].tolist(),
                         "val": self.zkey[self.zkey != np.arange(self.n)].tolist()},
                   "keep_width": self.keep_width,
                   "base_count": self.n0, "texts": [t.to_json() for t in self.texts],
                   "deleted": np.nonzero(self.deleted)[0].tolist()},
                  open(fn, "w", encoding="utf-8"), ensure_ascii=False)

    def load_project(self, fn):
        d = json.load(open(fn, encoding="utf-8"))
        base = d.get("base_count", d["object_count"])
        if base != self.n0:
            raise ValueError(f"개체 수가 다릅니다 (저장 {base} / 현재 {self.n0}). 같은 PDF인지 확인하세요. "
                             "(글자 개체 인식이 추가되기 전 버전에서 저장한 작업 파일은 개체 수가 달라 불러올 수 없습니다.)")
        want = [textfont.TextItem.from_json(t) for t in d.get("texts", [])]
        if len(self.texts) != len(want):                 # resize the row arrays to the saved number of typed-in texts
            while len(self.texts) > len(want):
                self._delete_rows(self.n0 + len(self.texts) - 1); self.texts.pop()
            while len(self.texts) < len(want):
                self._insert_rows(self.n0 + len(self.texts), self._blank_rows(1)); self.texts.append(want[len(self.texts)])
        self.texts = want
        self._rebuild_text_region()
        self.layers = [Layer(l["id"], l["name"], l["visible"], tuple(l["color"]),
                             tuple(l["ocg"]) if l.get("ocg") else None, l.get("parent")) for l in d["layers"]]
        self.next_layer_id = max(L.id for L in self.layers) + 1
        self.assign = np.concatenate([np.full(c, v, np.int16) for v, c in d["assign_rle"]])
        self.xf[:] = [1, 0, 0, 1, 0, 0]; self.zkey[:] = np.arange(self.n)
        x = d.get("xf")
        if x and x["idx"]:
            self.xf[np.array(x["idx"])] = np.array(x["val"])
        zz = d.get("z")
        if zz and zz["idx"]:
            self.zkey[np.array(zz["idx"])] = np.array(zz["val"])
        self.keep_width = d.get("keep_width", True)
        self.deleted[:] = False
        if d.get("deleted"):
            self.deleted[np.array(d["deleted"], np.int64)] = True
        self._recount_styles()
        self.bbox[:] = self.orig_bbox
        ch = np.nonzero(~xform.is_identity(self.xf))[0]
        if len(ch):
            self._recompute_bbox(ch)
        self._geom_cache.clear(); self._geom_pts = 0
        self._undo.clear(); self._redo.clear()
        self.selection = np.zeros(0, np.int32)
        self._emit("texts")
