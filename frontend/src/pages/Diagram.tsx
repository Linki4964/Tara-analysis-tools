/**
 * Step 0 · 结构图 — 矢量画板。
 *
 * 页面本身是一个自由矢量画板：右侧工具栏选图元（实线矩形 / 虚线矩形 /
 * 圆形 / 单向箭头 / 双向箭头 / 文字），直接在画布上按住拖拽绘制，之后可
 * 选中、拖动、改大小、双击编辑文字。所有内容（含底部 AI 生成图）都会变成
 * 普通可编辑的矢量对象；AI 草图使用语义布局，也可随时使用 ELK 整理。
 *
 * 保留的外围功能不变：顶部导航（返回 / 撤销重做 / 缩放 / 导出 / 下一步）、
 * 左侧运行记录、底部 AI 输入、localStorage 持久化（key `tara-arch:*`）。
 */
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import {
  ChevronLeft,
  CircleHelp,
  ClipboardList,
  PanelRightClose,
  PanelRightOpen,
  ArrowLeft,
  ArrowRight,
  Download,
  FileJson,
  LayoutGrid,
  Loader2,
  Menu,
  MessageSquare,
  Paperclip,
  Minus,
  Plus,
  Redo2,
  Scan,
  Send,
  Share2,
  Trash2,
  Undo2,
  X,
} from 'lucide-react';
import DrawCanvas, { type ContextOpen } from '../diagram/canvas';
import Toolbox from '../diagram/toolbox';
import { matchAssetToShapes } from '../diagram/assetReview';
import ItemRecognitionDrawer from '../components/ItemRecognitionDrawer';
import type { ItemDefinition } from '../types/tara';
import {
  contentBounds,
  flattenArchModel,
  makeShapeIdFactory,
  resolveConnectors,
  sanitizeShapes,
} from '../diagram/shapes';
import type { DrawShape, ShapeKind, ToolId } from '../diagram/shapes';
import { sanitizeModel } from '../diagram/types';
import { exportJson, exportPngFile, exportSvgFile } from '../diagram/export';
import { taraApi } from '../api/taraApi';
import { arrangeWithElk } from '../diagram/elkLayout';
import {
  safeCanvasRect,
  zoomCameraAt,
  wheelZoomFactor,
  MIN_CANVAS_ZOOM,
  MAX_CANVAS_ZOOM,
  type CanvasCamera,
} from '../diagram/viewport';

export interface DiagramAnalyzeResult {
  items: ItemDefinition[];
  systemDescription: string;
}
export type DiagramAnalyzeProgress = (kind: 'step' | 'ok', text: string) => void;

export interface DiagramEmbedProps {
  runId?: string | null;
  notify?: (msg: string) => void;
  onStats?: (count: number) => void;
  onBack?: () => void;
  onEnsureRun?: (diagramName: string) => void | Promise<void>;
  onAnalyze?: (diagram: DiagramDocument, report: DiagramAnalyzeProgress) => DiagramAnalyzeResult | Promise<DiagramAnalyzeResult>;
  recognizedItems?: ItemDefinition[];
  onNext?: (diagram: DiagramDocument) => void | Promise<void>;
  onOpenItemDraft?: (diagram: DiagramDocument) => void;
}

const DEFAULT_NAME = '系统架构画板';

const CHIP_EXAMPLES = [
  { label: '生成 TBOX-VCU 架构', prompt: 'TBOX 通过整车 CAN 总线连接 VCU 与中央网关；手机 APP 经 TSP 云端远程下发控制指令；攻击者可能经蓝牙或 OBD 进入，网关处有防火墙。' },
  { label: '为网关添加 IDS 服务', prompt: '为网关增加入侵检测（IDS）服务，并把 OBD 诊断口划入独立信任边界。' },
];

const HELP_ITEMS = [
  ['绘制与连线', '在右侧选择图元后，按住并拖拽绘制。选择箭头工具并点击矩形，拖动连接点到其他图元即可创建智能连线。'],
  ['编辑画板', '选中图元可移动或调整大小；双击文字编辑，右键可剪切、复制、粘贴、删除及调整层级。'],
  ['浏览画布', '鼠标中键拖动平移；在画布上按住 Ctrl 并滚动滚轮，以鼠标位置为中心缩放。也可使用顶部按钮或适应视图。'],
  ['AI 辅助绘图', '在底部描述架构或上传文档，生成可编辑的草图；打开相关项识别侧边栏，点击 AI 解析生成相关项，再进入下一步。'],
];

const SUGGEST = '描述整车系统构成，让 AI 画一版架构草图（可继续手动修改）…';

type LogLine = { kind: 'step' | 'ok' | 'err' | 'think'; text: string };

export interface DiagramDocument {
  name: string;
  shapes: DrawShape[];
}

type BoardDoc = DiagramDocument;

/* ------------------------------------------------------------------ */
/* Storage (with migration from the old semantic model format)         */
/* ------------------------------------------------------------------ */

function storageKey(runId?: string | null): string {
  return runId ? `tara-arch:${runId}` : 'tara-arch:pending';
}

function emptyDoc(): BoardDoc {
  return { name: DEFAULT_NAME, shapes: [] };
}

/** Coerce parsed localStorage / import payload into a BoardDoc. */
function coerceDoc(parsed: unknown): BoardDoc {
  if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
    const o = parsed as Record<string, unknown>;
    // new vector format
    if (Array.isArray(o.shapes)) {
      return { name: typeof o.name === 'string' ? o.name : DEFAULT_NAME, shapes: sanitizeShapes(o.shapes) };
    }
    // legacy semantic format → flatten into editable shapes once
    if (o.components || o.schemaVersion) {
      const model = sanitizeModel(parsed);
      return { name: model.item.name || DEFAULT_NAME, shapes: flattenArchModel(model) };
    }
    return emptyDoc();
  }
  if (Array.isArray(parsed)) return { name: DEFAULT_NAME, shapes: sanitizeShapes(parsed) };
  return emptyDoc();
}

function loadStored(key: string): BoardDoc {
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return emptyDoc();
    return coerceDoc(JSON.parse(raw) as unknown);
  } catch {
    return emptyDoc();
  }
}

function DiagramInner({ runId, notify, onStats, onBack, onEnsureRun, onAnalyze, onNext, onOpenItemDraft, recognizedItems }: DiagramEmbedProps) {
  const keyRef = useRef(storageKey(runId));
  const [doc, setDoc] = useState<BoardDoc>(() => loadStored(keyRef.current));
  const docRef = useRef(doc);
  const shapes = doc.shapes;

  const [past, setPast] = useState<DrawShape[][]>([]);
  const [future, setFuture] = useState<DrawShape[][]>([]);

  const [chatText, setChatText] = useState('');
  const [sending, setSending] = useState(false);
  const [activeFile, setActiveFile] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const aiBusyRef = useRef(false);
  const [analyzingItems, setAnalyzingItems] = useState(false);
  const [itemRecognitionOpen, setItemRecognitionOpen] = useState(false);
  const [itemAnalysisError, setItemAnalysisError] = useState('');
  const [localRecognizedItems, setLocalRecognizedItems] = useState<ItemDefinition[]>([]);
  const [focusedItem, setFocusedItem] = useState<ItemDefinition | null>(null);
  const itemResults = recognizedItems ?? localRecognizedItems;
  const [arranging, setArranging] = useState(false);
  const [aiLog, setAiLog] = useState<LogLine[]>([]);
  const [logOpen, setLogOpen] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);
  const [panelOpen, setPanelOpen] = useState(true);
  const [opsOpen, setOpsOpen] = useState(false);
  const [camera, setCamera] = useState<CanvasCamera>({ zoom: 0.85, pan: { x: 0, y: 0 } });
  const { zoom, pan } = camera;
  const [tool, setTool] = useState<ToolId>('select');
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [toast, setToast] = useState('');
  const [ctxMenu, setCtxMenu] = useState<{ x: number; y: number } | null>(null);

  const stageRef = useRef<HTMLDivElement>(null);
  const svgRef = useRef<SVGSVGElement | null>(null);
  const hostRef = useRef<HTMLDivElement | null>(null);
  const clipRef = useRef<DrawShape[]>([]);
  const logRef = useRef<HTMLDivElement>(null);
  const navbarRef = useRef<HTMLElement>(null);
  const logPanelRef = useRef<HTMLElement>(null);
  const logButtonRef = useRef<HTMLButtonElement>(null);
  const toolboxRef = useRef<HTMLElement>(null);
  const chatWrapRef = useRef<HTMLDivElement>(null);
  const chatInputRef = useRef<HTMLInputElement>(null);
  const helpButtonRef = useRef<HTMLButtonElement>(null);
  const helpCloseRef = useRef<HTMLButtonElement>(null);
  const persistTimer = useRef<number | null>(null);
  const toastTimer = useRef<number | null>(null);
  const creatingRunRef = useRef(false);

  const nonText = useMemo(() => shapes.filter((s) => s.kind !== 'text').length, [shapes]);
  const hasContent = nonText > 0;
  const empty = shapes.length === 0;
  const view = useMemo(() => resolveConnectors(shapes), [shapes]);
  const reviewHighlightIds = useMemo(() => matchAssetToShapes(itemRecognitionOpen && focusedItem
    ? { assetName: focusedItem.itemName, assetType: '' } : null, view), [itemRecognitionOpen, focusedItem, view]);
  // Selected ids in drawing order (keeps z-order ops predictable) + quick count.
  const selectedShapes = useMemo(() => {
    const set = new Set(selectedIds);
    return shapes.filter((s) => set.has(s.id));
  }, [shapes, selectedIds]);
  const selCount = selectedShapes.length;

  /* ---------- persistence (debounced) ---------- */
  useEffect(() => {
    docRef.current = doc;
    if (persistTimer.current) window.clearTimeout(persistTimer.current);
    persistTimer.current = window.setTimeout(() => {
      try {
        window.localStorage.setItem(keyRef.current, JSON.stringify({ name: doc.name, shapes }));
      } catch {
        /* storage full — ignore */
      }
    }, 250);
    return () => {
      if (persistTimer.current) window.clearTimeout(persistTimer.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [doc]);

  // A diagram can be drawn before the project has a persisted run ID.  When
  // the run is created, move that temporary board to the run-specific key so
  // reopening the project restores the same diagram instead of an empty one.
  useEffect(() => {
    const nextKey = storageKey(runId);
    if (nextKey === keyRef.current) return;

    const savedForRun = loadStored(nextKey);
    const currentDoc = docRef.current;
    const nextDoc = savedForRun.shapes.length > 0 ? savedForRun : currentDoc;
    keyRef.current = nextKey;
    setDoc(nextDoc);
    try {
      window.localStorage.setItem(nextKey, JSON.stringify(nextDoc));
    } catch {
      /* storage full / unavailable — normal debounced persistence will retry */
    }
  }, [runId]);

  // Create the project record as soon as the user has drawn meaningful
  // content.  Otherwise a brand-new board only has a temporary browser key
  // and cannot be reopened from the project list after the user leaves.
  useEffect(() => {
    if (runId || !onEnsureRun || nonText === 0 || creatingRunRef.current) return;
    creatingRunRef.current = true;
    Promise.resolve(onEnsureRun(doc.name)).catch(() => {
      creatingRunRef.current = false;
    });
  }, [runId, onEnsureRun, nonText, doc.name]);

  /* ---------- stats to parent ---------- */
  useEffect(() => {
    onStats?.(nonText);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nonText]);

  const showToast = useCallback((msg: string) => {
    notify?.(msg);
    setToast(msg);
    if (toastTimer.current) window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => setToast(''), 2200);
  }, [notify]);

  /* ---------- history ---------- */
  const canUndo = past.length > 0;
  const canRedo = future.length > 0;

  const commitShapes = useCallback(
    (next: DrawShape[], opts?: { record?: boolean }) => {
      const record = opts?.record !== false;
      const current = docRef.current.shapes;
      if (JSON.stringify(next) === JSON.stringify(current)) return;
      if (record) {
        setPast((p) => {
          const arr = [...p, current];
          return arr.length > 50 ? arr.slice(arr.length - 50) : arr;
        });
        setFuture([]);
      }
      setDoc((d) => ({ ...d, shapes: next }));
    },
    [shapes]
  );

  const undo = useCallback(() => {
    setPast((p) => {
      if (!p.length) return p;
      const prev = p[p.length - 1];
      setFuture((f) => [...f, shapes]);
      setDoc((d) => ({ ...d, shapes: prev }));
      setSelectedIds([]);
      return p.slice(0, -1);
    });
  }, [shapes]);

  const redo = useCallback(() => {
    setFuture((f) => {
      if (!f.length) return f;
      const nxt = f[f.length - 1];
      setPast((p) => [...p, shapes]);
      setDoc((d) => ({ ...d, shapes: nxt }));
      setSelectedIds([]);
      return f.slice(0, -1);
    });
  }, [shapes]);

  /* ---------- context menu / clipboard / z-order ---------- */
  const copySelection = useCallback(() => {
    if (!selCount) return;
    clipRef.current = selectedShapes;
    showToast(`已复制 ${selCount} 个对象`);
    setCtxMenu(null);
  }, [selCount, selectedShapes, showToast]);

  const cutSelection = useCallback(() => {
    if (!selCount) return;
    const gone = new Set(selectedIds);
    clipRef.current = selectedShapes;
    commitShapes(resolveConnectors(shapes.filter((s) => !gone.has(s.id))));
    setSelectedIds([]);
    setCtxMenu(null);
    showToast(`已剪切 ${selCount} 个对象`);
  }, [shapes, selectedIds, selectedShapes, selCount, commitShapes, showToast]);

  const pasteClipboard = useCallback(() => {
    const ones = clipRef.current;
    if (!ones.length) return;
    const factory = makeShapeIdFactory(shapes);
    const prefixFor = (k: ShapeKind) => (k === 'arrow' ? 'a' : k === 'circle' ? 'o' : k === 'text' ? 't' : 'r');
    const added = ones.map((s, i) => {
      const off = 20 + i * 24;
      const nid = factory(prefixFor(s.kind));
      if (s.kind === 'arrow') {
        // pasted lines become freehand so they don't bind to the original shapes
        return { ...s, id: nid, ca: null, cb: null, caSide: null, cbSide: null, bends: (s.bends ?? []).map(p => ({ x: p.x + off, y: p.y + off })), x1: s.x1 + off, y1: s.y1 + off, x2: s.x2 + off, y2: s.y2 + off };
      }
      return { ...s, id: nid, x: s.x + off, y: s.y + off };
    });
    commitShapes(resolveConnectors([...shapes, ...added]));
    setSelectedIds(added.map((a) => a.id));
    setCtxMenu(null);
    showToast(`已粘贴 ${added.length} 个对象`);
  }, [shapes, commitShapes, showToast]);

  const zMove = useCallback((toFront: boolean) => {
    if (!selCount) return;
    const picked = new Set(selectedIds);
    const keep = shapes.filter((s) => !picked.has(s.id));   // drawing order
    const chosen = shapes.filter((s) => picked.has(s.id));  // drawing order
    // The whole group jumps to the top (front) or bottom (back) of the stack;
    // relative order inside the group is preserved.
    commitShapes(toFront ? [...keep, ...chosen] : [...chosen, ...keep]);
    setCtxMenu(null);
  }, [shapes, selectedIds, selCount, commitShapes]);

  const openCtxMenu = useCallback((info: ContextOpen) => {
    const host = hostRef.current;
    if (!host) return;
    const r = host.getBoundingClientRect();
    setCtxMenu({
      x: Math.max(8, Math.min(info.clientX - r.left, host.clientWidth - 180)),
      y: Math.max(8, info.clientY - r.top),
    });
  }, []);

  /* ---------- middle-button pan: move the camera (pan) instead of scrolling ---------- */
  const onStagePointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.button !== 1) return;
    e.preventDefault();
    const st = stageRef.current;
    if (!st) return;
    st.setPointerCapture?.(e.pointerId);
    const start = { x: e.clientX, y: e.clientY, px: pan.x, py: pan.y };
    st.classList.add('panning');
    const move = (ev: PointerEvent) => {
      ev.preventDefault();
      setCamera(c => ({ ...c, pan: { x: start.px + (ev.clientX - start.x), y: start.py + (ev.clientY - start.y) } }));
    };
    const end = () => {
      st.classList.remove('panning');
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', end);
      window.removeEventListener('pointercancel', end);
    };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', end);
    window.addEventListener('pointercancel', end);
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const tag = target?.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
      if (target?.closest('button, a, [contenteditable="true"]')) return;
      if (e.key === 'Escape') {
        setCtxMenu(null);
        return;
      }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') {
        e.preventDefault();
        if (e.shiftKey) redo();
        else undo();
        return;
      }
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey) {
        const k = e.key.toLowerCase();
        if (k === 'c') { e.preventDefault(); copySelection(); return; }
        if (k === 'x') { e.preventDefault(); cutSelection(); return; }
        if (k === 'v') { e.preventDefault(); pasteClipboard(); return; }
      }
      if (selectedIds.length > 0 && (e.key === 'Enter' || e.key === 'Delete' || e.key === 'Backspace')) {
        e.preventDefault();
        const gone = new Set(selectedIds);
        commitShapes(resolveConnectors(shapes.filter((s) => !gone.has(s.id))));
        setSelectedIds([]);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [undo, redo, tool, selectedIds, shapes, commitShapes, copySelection, cutSelection, pasteClipboard]);

  /* ---------- helpers ---------- */
  const logLine = useCallback((kind: LogLine['kind'], text: string) => {
    setAiLog((lines) => {
      const next = [...lines, { kind, text }];
      return next.length > 120 ? next.slice(next.length - 120) : next;
    });
    requestAnimationFrame(() => {
      logRef.current?.scrollTo({ top: logRef.current.scrollHeight });
    });
  }, []);

  const pushStatus = (text: string) => logLine('ok', text);

  /* ---------- AI：按描述绘制一版草图（转成可编辑对象） ---------- */
  const handleChatSend = useCallback(async () => {
    const desc = chatText.trim();
    if (!desc || sending || aiBusyRef.current || analyzingItems || arranging) return;
    aiBusyRef.current = true;
    setSending(true);
    const wasEmpty = empty;
    setLogOpen(true);
    logLine('step', `AI 按描述绘制架构草图… ${desc.slice(0, 60)}`);
    try {
      const res = await taraApi.generateDiagram({
        runId: runId || undefined,
        description: desc,
        mode: 'create',
        currentModel: null,
      });
      if (!res.success) throw new Error('后端返回失败');
      if (res.plan) logLine('think', `计划：${res.plan}`);
      if (res.summary) pushStatus(`完成：${res.summary}`);
      if (!wasEmpty) logLine('think', '原有内容会保留在“撤销”历史中，可一步恢复。');
      for (const w of res.warnings ?? []) logLine('think', `提示：${w}`);
      const model = sanitizeModel(res.model);
      const nextShapes = flattenArchModel(model);
      commitShapes(nextShapes);
      setSelectedIds([]);
      setChatText('');
      showToast(nextShapes.length ? 'AI 草图已生成，可手动修改' : '模型为空，请补充描述');
      requestAnimationFrame(() => fitView(nextShapes));
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      logLine('err', `生成失败：${msg}`);
      showToast('AI 生成失败，请稍后重试');
    } finally {
      aiBusyRef.current = false;
      setSending(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chatText, sending, analyzingItems, arranging, empty, runId, commitShapes]);

  /* ---------- view / zoom (camera) ---------- */

  /** Largest unobstructed central viewing rectangle in stage coordinates. */
  const safeViewport = useCallback(() => {
    const st = stageRef.current;
    if (!st) return null;
    const full = st.getBoundingClientRect();
    const box = (el: HTMLElement | null) => {
      if (!el) return undefined;
      const r = el.getBoundingClientRect();
      return { x: r.left-full.left, y: r.top-full.top, w: r.width, h: r.height };
    };
    return safeCanvasRect(full.width, full.height, {
      navbar: box(navbarRef.current),
      chat: box(chatWrapRef.current),
      log: box(logPanelRef.current ?? logButtonRef.current),
      toolbox: box(toolboxRef.current),
    });
  }, []);

  /** Ctrl+wheel belongs to the canvas, not browser page zoom.
   * A native non-passive listener is required for preventDefault to work.
   * The atomic camera update preserves the pointer anchor even when React
   * batches several high-frequency wheel events together.
   */
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return;
    const onWheel = (event: WheelEvent) => {
      if (!event.ctrlKey) return;
      event.preventDefault();
      const rect = stage.getBoundingClientRect();
      const anchor = { x: event.clientX - rect.left, y: event.clientY - rect.top };
      const factor = wheelZoomFactor(event.deltaY, event.deltaMode, rect.height);
      setCamera(current => zoomCameraAt(current, current.zoom * factor, anchor));
    };
    stage.addEventListener('wheel', onWheel, { passive: false });
    return () => stage.removeEventListener('wheel', onWheel);
  }, []);

  /** Zoom toolbar actions retain the point at the unobstructed center. */
  const zoomAtCenter = useCallback((nextZoom: number, relative = false) => {
    const st = stageRef.current;
    if (!st) return;
    const safe = safeViewport();
    const anchor = {
      x: safe ? safe.x + safe.w / 2 : st.clientWidth / 2,
      y: safe ? safe.y + safe.h / 2 : st.clientHeight / 2,
    };
    setCamera(current => zoomCameraAt(current, relative ? current.zoom * nextZoom : nextZoom, anchor));
  }, [safeViewport]);

  const zoomBy = (factor: number) => zoomAtCenter(factor, true);

  /** Centre all visible geometry (including edge captions) in the safe area. */
  const fitView = useCallback((targetShapes = docRef.current.shapes) => {
    const safe = safeViewport();
    if (!safe) return;
    const cx = safe.x + safe.w / 2;
    const cy = safe.y + safe.h / 2;
    const b = contentBounds(resolveConnectors(targetShapes));
    if (!b) {
      setCamera({ zoom: 0.9, pan: { x: cx, y: cy } });
      return;
    }
    const margin = Math.min(24, safe.w / 8, safe.h / 8);
    const z = Math.max(MIN_CANVAS_ZOOM, Math.min((safe.w - margin * 2) / Math.max(b.w, 1), (safe.h - margin * 2) / Math.max(b.h, 1), 1.4));
    setCamera({ zoom: z, pan: { x: cx - (b.x + b.w / 2) * z, y: cy - (b.y + b.h / 2) * z } });
  }, [safeViewport]);

  const handleDocumentUpload = async (file: File) => {
    if (aiBusyRef.current || analyzingItems || arranging) return;
    if (!/\.(docx|pdf|xlsx|csv|txt|md|json)$/i.test(file.name)) {
      showToast('不支持此文件格式');
      return;
    }
    if (file.size > 20 * 1024 * 1024) {
      showToast('文件大小不能超过 20 MB');
      return;
    }
    aiBusyRef.current = true;
    setSending(true);
    setActiveFile(file.name);
    setLogOpen(true);
    logLine('step', `正在读取文档并让 AI 识别相关项与结构… ${file.name}`);
    try {
      const res = await taraApi.generateDiagramFromDocument(file);
      const model = sanitizeModel(res.model);
      if (!model.components.length) throw new Error('未识别到有效组件');
      const nextShapes = flattenArchModel(model);
      if (!nextShapes.length) throw new Error('未能生成有效图形');
      logLine('ok', `文档解析完成：${res.source.charCount.toLocaleString()} 字符；识别到相关项「${model.item.name}」、${res.counts.components} 个部件、${res.counts.services} 个功能/服务和 ${res.counts.flows} 条数据流。`);
      if (res.summary) logLine('ok', res.summary);
      for (const warning of res.warnings ?? []) logLine('think', `提示：${warning}`);
      if (docRef.current.shapes.length) logLine('think', '原画布可通过撤销恢复。');
      commitShapes(nextShapes);
      setSelectedIds([]);
      showToast('文档架构草图已生成，可手动编辑');
      requestAnimationFrame(() => fitView(nextShapes));
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      logLine('err', `文档绘图失败：${message}`);
      showToast(`文档绘图失败：${message}`);
    } finally {
      aiBusyRef.current = false;
      setSending(false);
      setActiveFile(null);
    }
  };

  const handleAutoLayout = useCallback(async () => {
    if (arranging || sending || shapes.length < 2) return;
    setArranging(true);
    try {
      const arranged = await arrangeWithElk(shapes);
      commitShapes(arranged);
      setSelectedIds([]);
      showToast('已使用 ELK 优化画板布局');
      window.setTimeout(() => fitView(arranged), 40);
    } catch (error) {
      showToast(`自动布局失败：${error instanceof Error ? error.message : String(error)}`);
    } finally {
      setArranging(false);
    }
  }, [arranging, sending, shapes, commitShapes, fitView, showToast]);

  /* Fit on initial load and when overlay visibility changes, not on ordinary
     drawing gestures. Let the floating panels settle before measuring them. */
  useEffect(() => {
    const t = window.setTimeout(() => fitView(), 220);
    return () => window.clearTimeout(t);
  }, [fitView, logOpen, panelOpen, runId]);

  useEffect(() => {
    const stage = stageRef.current;
    if (!stage || typeof ResizeObserver === 'undefined') return;
    let previous = { w: stage.clientWidth, h: stage.clientHeight };
    const observer = new ResizeObserver(() => {
      const next = { w: stage.clientWidth, h: stage.clientHeight };
      if (previous.w === next.w && previous.h === next.h) return;
      previous = next;
      fitView();
    });
    observer.observe(stage);
    return () => observer.disconnect();
  }, [fitView]);

  useEffect(() => {
    if (!helpOpen) return;
    helpCloseRef.current?.focus();
    const close = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setHelpOpen(false);
        helpButtonRef.current?.focus();
      }
    };
    window.addEventListener('keydown', close);
    return () => window.removeEventListener('keydown', close);
  }, [helpOpen]);

  /* ---------- export ---------- */
  const baseName = doc.name || 'architecture';

  const handleExportPng = () => {
    const svg = svgRef.current;
    if (!svg) return;
    exportPngFile(svg, baseName)
      .then(() => showToast('PNG 已导出'))
      .catch((e) => {
        logLine('err', String(e instanceof Error ? e.message : e));
        showToast('PNG 导出失败');
      });
  };
  const handleExportSvg = () => {
    const svg = svgRef.current;
    if (!svg) return;
    exportSvgFile(svg, baseName);
    showToast('SVG 已导出');
  };
  const handleExportJson = () => {
    exportJson({ name: doc.name, shapes }, baseName);
    showToast('矢量 JSON 已导出');
  };

  /* ---------- actions ---------- */
  const handleClear = () => {
    setPast((p) => [...p, shapes].slice(-50));
    setFuture([]);
    setDoc({ name: doc.name, shapes: [] });
    setSelectedIds([]);
    showToast('已清空画布（可撤销）');
  };

  const handleAnalyzeItems = useCallback(async () => {
    if (!onAnalyze || analyzingItems || sending || arranging || !hasContent) return;
    setAnalyzingItems(true);
    setItemAnalysisError('');
    setLogOpen(true);
    logLine('step', '正在将架构图 JSON 交给 AI 解析相关项与功能…');
    try {
      const result = await onAnalyze({ name: doc.name, shapes: resolveConnectors(shapes) }, logLine);
      if (!Array.isArray(result.items) || !result.items.length) throw new Error('AI 未返回有效相关项。');
      setLocalRecognizedItems(result.items);
      logLine('ok', '相关项定义已生成，可在侧边栏查看并进入下一步。');
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      setItemAnalysisError(message);
      logLine('err', `相关项解析失败：${message}`);
      showToast(`AI 解析失败：${message}`);
    } finally {
      setAnalyzingItems(false);
    }
  }, [onAnalyze, analyzingItems, sending, arranging, hasContent, doc.name, shapes, logLine, showToast]);

  const handleNext = useCallback(async () => {
    if (!onNext || analyzingItems) return;
    await onNext({ name: doc.name, shapes: resolveConnectors(shapes) });
  }, [onNext, analyzingItems, doc.name, shapes]);

  const deleteSelected = useCallback(() => {
    if (!selCount) return;
    const gone = new Set(selectedIds);
    commitShapes(resolveConnectors(shapes.filter((s) => !gone.has(s.id))));
    setSelectedIds([]);
    setCtxMenu(null);
  }, [shapes, selectedIds, selCount, commitShapes]);

  const toggleOps = () => setOpsOpen((v) => !v);

  return (
    <div className="diagram-recognition-workspace">
    <div className="diagram-canvas">
      {/* ------------------- infinite canvas stage (panels float above) ------------------- */}
      <div className="arch-stage" ref={stageRef} onPointerDown={onStagePointerDown}>
        <div className="arch-canvas-host" ref={hostRef}>
          <DrawCanvas
            shapes={view}
            tool={tool}
            zoom={zoom}
            pan={pan}
            selectedIds={selectedIds}
            reviewHighlightIds={reviewHighlightIds}
            onSelect={setSelectedIds}
            onCommit={(next) => commitShapes(next)}
            contentRef={svgRef}
            onContextOpen={openCtxMenu}
          />
            {empty && tool === 'select' && (
              <div className="dc-welcome">
                <Share2 size={34} />
                <p>在右侧选择图元，按住并拖拽绘制整车架构</p>
                <p className="dc-welcome-sub">图形需拖拽创建 · 连线从端点拖到端点 · 双击文字编辑 · 中键平移 · 右键菜单</p>
              </div>
            )}
            {ctxMenu && (
              <>
                <div className="ctx-backdrop" onClick={() => setCtxMenu(null)} />
                <div className="ctx-menu" style={{ left: ctxMenu.x, top: ctxMenu.y }} role="menu" aria-label="画板右键菜单">
                  <button type="button" className="ctx-item" disabled={!selCount} onClick={cutSelection} onMouseDown={(e) => e.preventDefault()}>
                    剪切
                  </button>
                  <button type="button" className="ctx-item" disabled={!selCount} onClick={copySelection} onMouseDown={(e) => e.preventDefault()}>
                    复制
                  </button>
                  <button type="button" className="ctx-item" disabled={clipRef.current.length === 0} onClick={pasteClipboard} onMouseDown={(e) => e.preventDefault()}>
                    粘贴
                  </button>
                  <div className="ctx-sep" />
                  <button type="button" className="ctx-item ctx-item--danger" disabled={!selCount} onClick={deleteSelected} onMouseDown={(e) => e.preventDefault()}>
                    删除
                  </button>
                  <div className="ctx-sep" />
                  <button type="button" className="ctx-item" disabled={!selCount} onClick={() => zMove(true)} onMouseDown={(e) => e.preventDefault()}>
                    置于顶层
                  </button>
                  <button type="button" className="ctx-item" disabled={!selCount} onClick={() => zMove(false)} onMouseDown={(e) => e.preventDefault()}>
                    置于底层
                  </button>
                </div>
              </>
            )}
        </div>
      </div>

      {/* ------------------------ navbar ------------------------ */}
      <header className="diagram-navbar" ref={navbarRef}>
        <div className="diagram-navbar-left">
          <div className="diagram-navbar-menu">
            <button type="button" className="diagram-navbar-iconbtn" onClick={toggleOps} title="菜单">
              <Menu size={18} />
            </button>
            {opsOpen && (
              <>
                <div className="diagram-menu-backdrop" onClick={() => setOpsOpen(false)} />
                <div className="diagram-navbar-menu-drop" onClick={(e) => e.stopPropagation()}>
                  {onBack && (
                    <>
                      <button type="button" className="diagram-menu-item" onClick={() => { setOpsOpen(false); onBack(); }}>
                        <ArrowLeft size={14} /> 返回项目
                      </button>
                      <div className="diagram-menu-separator" />
                    </>
                  )}
                  <button type="button" className="diagram-menu-item" onClick={() => { setOpsOpen(false); handleExportPng(); }}>
                    <Download size={14} /> 导出 PNG 图片
                  </button>
                  <button type="button" className="diagram-menu-item" onClick={() => { setOpsOpen(false); handleExportSvg(); }}>
                    <Download size={14} /> 导出 SVG 矢量图
                  </button>
                  <button type="button" className="diagram-menu-item" onClick={() => { setOpsOpen(false); handleExportJson(); }}>
                    <FileJson size={14} /> 导出矢量 JSON
                  </button>
                  <div className="diagram-menu-separator" />
                  <button type="button" className="diagram-menu-item diagram-menu-item--danger" onClick={() => { setOpsOpen(false); handleClear(); }}>
                    <Trash2 size={14} /> 清空画布
                  </button>
                </div>
              </>
            )}
          </div>
          <span className="diagram-navbar-title">{doc.name}</span>
          {!empty && <span className="arch-count-pill">{shapes.length} 个对象</span>}
        </div>

        <div className="diagram-navbar-right">
          <button type="button" className="diagram-navbar-iconbtn" title="撤销 (Ctrl+Z)" onClick={undo} disabled={!canUndo}>
            <Undo2 size={17} />
          </button>
          <button type="button" className="diagram-navbar-iconbtn" title="重做 (Ctrl+Shift+Z)" onClick={redo} disabled={!canRedo}>
            <Redo2 size={17} />
          </button>
          <button type="button" className="diagram-navbar-iconbtn" title="缩小（Ctrl + 滚轮向下）" onClick={() => zoomBy(0.85)} disabled={zoom <= MIN_CANVAS_ZOOM}>
            <Minus size={16} />
          </button>
          <button type="button" className="diagram-navbar-iconbtn" title="放大（Ctrl + 滚轮向上）" onClick={() => zoomBy(1.18)} disabled={zoom >= MAX_CANVAS_ZOOM}>
            <Plus size={16} />
          </button>
          <button type="button" className="diagram-navbar-iconbtn" title="100%" onClick={() => zoomAtCenter(1)}>
            <span className="arch-navzoom-pct">{Math.round(zoom * 100)}%</span>
          </button>
          <button type="button" className="diagram-navbar-iconbtn" title="使用 ELK 自动整理布局" onClick={() => void handleAutoLayout()} disabled={arranging || sending || shapes.length < 2}>
            {arranging ? <Loader2 size={16} className="diagram-chat-spin" /> : <LayoutGrid size={16} />}
          </button>
          <button type="button" className="diagram-navbar-iconbtn" title="适应视图" onClick={() => fitView()}>
            <Scan size={16} />
          </button>
          <button type="button" className="diagram-navbar-iconbtn" onClick={() => setPanelOpen(v => !v)}
            title={panelOpen ? '收起侧边面板' : '展开侧边面板'} aria-label={panelOpen ? '收起侧边面板' : '展开侧边面板'}
            aria-controls="diagram-toolbox" aria-expanded={panelOpen}>
            {panelOpen ? <PanelRightClose size={17} /> : <PanelRightOpen size={17} />}
          </button>
          <div className="diagram-help">
            <button ref={helpButtonRef} type="button" className="diagram-navbar-iconbtn" title="帮助" aria-label="帮助"
              aria-expanded={helpOpen} aria-controls="diagram-help-popover" onClick={() => setHelpOpen(v => !v)}>
              <CircleHelp size={17} />
            </button>
            {helpOpen && (
              <>
                <div className="diagram-menu-backdrop" onClick={() => setHelpOpen(false)} />
                <section id="diagram-help-popover" className="diagram-help-popover" role="dialog" aria-label="画板使用帮助">
                  <div className="diagram-help-head"><strong>画板使用帮助</strong>
                    <button ref={helpCloseRef} type="button" className="diagram-agentlog-close" aria-label="关闭帮助" onClick={() => { setHelpOpen(false); helpButtonRef.current?.focus(); }}><X size={16} /></button>
                  </div>
                  {HELP_ITEMS.map(([title, detail]) => <div key={title} className="diagram-help-item"><strong>{title}</strong><p>{detail}</p></div>)}
                </section>
              </>
            )}
          </div>
          {onAnalyze && (
            <button type="button"
              className={`diagram-navbar-next diagram-review-entry diagram-review-entry--${analyzingItems ? 'loading' : itemAnalysisError ? 'error' : itemResults.length ? 'confirmed' : 'none'}`}
              aria-expanded={itemRecognitionOpen} aria-controls="item-recognition-drawer"
              title={itemRecognitionOpen ? '收起相关项识别' : '打开相关项识别'}
              onClick={() => setItemRecognitionOpen(open => !open)}>
              {analyzingItems ? <Loader2 size={15} className="diagram-chat-spin" /> : <ClipboardList size={15} />}
              <span>相关项识别{itemResults.length ? ` (${itemResults.length})` : ''}</span>
            </button>
          )}
          {onNext && (
            <button type="button" className="diagram-navbar-next" onClick={() => void handleNext()} disabled={analyzingItems || sending} title="进入相关项定义">
              <ArrowRight size={16} /> 进入相关项
            </button>
          )}
        </div>
      </header>

      {/* --------------------- agent log (left) --------------------- */}
      {logOpen ? (
        <aside className="diagram-agentlog" ref={logPanelRef} id="diagram-run-log" aria-label="运行记录">
          <div className="diagram-agentlog-head">
            <span className="diagram-agentlog-title"><MessageSquare size={15} /> 运行记录</span>
            <button type="button" className="diagram-agentlog-close" title="折叠运行记录" aria-label="折叠运行记录" onClick={() => setLogOpen(false)}>
              <ChevronLeft size={16} />
            </button>
          </div>
          <div className="diagram-agentlog-body" ref={logRef} role="log" aria-live="polite">
            {aiLog.length === 0 && <div className="diagram-agentlog-empty">暂无运行记录</div>}
            {aiLog.map((line, i) => (
              <div className={`diagram-agentlog-line diagram-agentlog-line--${line.kind}`} key={i}>
                <span className="diagram-agentlog-dot">{line.kind === 'err' ? '✕' : line.kind === 'think' ? '✦' : '●'}</span>
                <span className="diagram-agentlog-text">{line.text}</span>
              </div>
            ))}
          </div>
          {(onAnalyze || onOpenItemDraft) && (
            <div className="diagram-agentlog-actions">
              {onAnalyze && <button className="diagram-chat-chip diagram-review-log-entry" type="button" onClick={() => setItemRecognitionOpen(open => !open)}>
                {itemRecognitionOpen ? '收起相关项识别' : '打开相关项识别'}
              </button>}
              {onOpenItemDraft && <button className="diagram-chat-chip" type="button" disabled={analyzingItems || sending || !hasContent}
                title="仅摘录画板已有文字，不调用 AI，也不自动确认结果"
                onClick={() => onOpenItemDraft({ name: doc.name, shapes })}>本地整理人工草稿</button>}
            </div>
          )}
        </aside>
      ) : (
        <button ref={logButtonRef} type="button" className="diagram-agentlog-reopen" title="显示运行记录" aria-label="显示运行记录" aria-expanded={false} onClick={() => setLogOpen(true)}>
          {sending || analyzingItems ? <Loader2 size={15} className="diagram-chat-spin" /> : <MessageSquare size={15} />}
        </button>
      )}

      {/* ------------------- right toolbox ------------------- */}
      {panelOpen && (
        <aside className="diagram-panel arch-panel arch-panel--tools" id="diagram-toolbox" ref={toolboxRef}>
          <div className="diagram-panel-head">
            <span className="diagram-panel-title">绘图工具</span>
            <button type="button" className="diagram-agentlog-close" title="收起面板" onClick={() => setPanelOpen(false)}>
              <X size={15} />
            </button>
          </div>
          <div className="diagram-panel-body arch-panel-body">
            <Toolbox tool={tool} onTool={setTool} onDelete={deleteSelected} canDelete={selCount > 0 && tool === 'select'} />
          </div>
        </aside>
      )}

      {/* ------------------------ chat ------------------------ */}
      <div className="diagram-chat-wrap" ref={chatWrapRef} style={{ bottom: 16 }}>
        {activeFile && (
          <div className="diagram-upload-status" role="status">
            <Loader2 size={14} className="diagram-chat-spin" />
            <span>{activeFile}</span>
            <small>正在解析并生成架构图…</small>
          </div>
        )}
        <div className="diagram-chat-chips">
          {CHIP_EXAMPLES.map(chip => (
            <button key={chip.label} type="button" className="diagram-chat-chip" disabled={sending}
              title={chip.prompt} onClick={() => { setChatText(chip.prompt); chatInputRef.current?.focus(); }}>
              {chip.label}
            </button>
          ))}
        </div>
        <div className="diagram-chat">
          <input
            ref={fileInputRef}
            type="file"
            accept=".docx,.pdf,.xlsx,.csv,.txt,.md,.json"
            hidden
            onChange={(event) => {
              const file = event.currentTarget.files?.[0];
              event.currentTarget.value = '';
              if (file) void handleDocumentUpload(file);
            }}
          />
          <button
            type="button"
            className="diagram-chat-upload"
            disabled={sending || analyzingItems || arranging}
            onClick={() => fileInputRef.current?.click()}
            title="上传文档自动绘图（DOCX / PDF / XLSX / CSV / TXT / MD / JSON，20 MB）；文字将发送到当前 AI 服务"
            aria-label="上传文档并生成架构图"
          >
            <Paperclip size={17} />
            <span>上传文档</span>
          </button>
          <MessageSquare size={16} className="diagram-chat-icon" />
          <input
            ref={chatInputRef}
            className="diagram-chat-input"
            placeholder={SUGGEST}
            value={chatText}
            onChange={(e) => setChatText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                void handleChatSend();
              }
            }}
            disabled={sending}
          />
          <button type="button" className="diagram-chat-send" disabled={sending || analyzingItems || arranging || !chatText.trim()} onClick={() => void handleChatSend()} title="让 AI 绘制架构草图">
            {sending ? <Loader2 size={16} className="diagram-chat-spin" /> : <Send size={16} />}
          </button>
        </div>
      </div>

      {/* ------------------------ toast ------------------------ */}
      {!notify && toast && <div className="toast toast--visible">{toast}</div>}
    </div>
    {onAnalyze && itemRecognitionOpen && <ItemRecognitionDrawer
      items={itemResults} analyzing={analyzingItems} canAnalyze={hasContent && !sending && !arranging}
      error={itemAnalysisError} matchCount={focusedItem ? reviewHighlightIds.length : null}
      onAnalyze={() => void handleAnalyzeItems()} onClose={() => setItemRecognitionOpen(false)} onHighlight={setFocusedItem}
    />}
    </div>
  );
}

export function DiagramEmbed(props: DiagramEmbedProps) {
  return <DiagramInner {...props} />;
}

/** Standalone full-screen page used by the `/diagram/:runId` route. */
export default function Diagram() {
  const { runId } = useParams<{ runId?: string }>();
  const navigate = useNavigate();
  const handleAnalyze = useCallback(async (diagram: DiagramDocument) => {
    const result = await taraApi.extractDiagramItems({
      projectName: diagram.name,
      diagram,
      runId,
    });
    if (!result.success || !Array.isArray(result.items) || !result.items.length) throw new Error('AI 未能生成相关项定义');
    return { items: result.items, systemDescription: result.systemDescription };
  }, [runId]);
  return (
    <div className="diagram-page">
      <DiagramInner
        runId={runId}
        notify={undefined}
        onBack={() => navigate('/projects')}
        onAnalyze={handleAnalyze}
        onNext={() => navigate('/workspace', { state: runId ? { loadRunId: runId, startAt: 1 } : { startAt: 1 } })}
      />
    </div>
  );
}
