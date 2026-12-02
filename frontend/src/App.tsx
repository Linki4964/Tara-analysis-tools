import { useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import {
  Activity,
  AlertTriangle,
  ArrowLeft,
  Check,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Copy,
  Download,
  FileJson,
  FileSearch,
  FolderOpen,
  Loader2,
  Map,
  Plus,
  KeyRound,
  Shield,
  ShieldCheck,
  Target,
  Upload,
  Workflow,
  X
} from 'lucide-react';
import { taraApi } from './api/taraApi';
import { DiagramEmbed, type DiagramDocument, type DiagramAnalyzeProgress, type DiagramAnalyzeResult } from './pages/Diagram';
import AssetReviewDrawer, { type AssetReviewStatus } from './components/AssetReviewDrawer';
import AssetCiaProperties from './components/AssetCiaProperties';
import DefensiveReviewPanel from './components/DefensiveReviewPanel';
import { buildLocalItemDraft } from './diagram/localItemDraft';
import type { ApiProvider, Asset, AttackPath, CiaProperty, Health, ItemDefinition, RiskTreatment, SkippedAttackThreat, SkippedRiskPath, Threat, UploadedDocument } from './types/tara';
import './styles.css';

const EMPTY_ITEM_DEFINITIONS: ItemDefinition[] = [];
const ignoreAssetHighlight = () => {};

type Step = 0 | 1 | 2 | 3 | 4 | 5 | 6;
type JsonKey = 'assets' | 'threats' | 'attackPaths' | 'riskTreatments';

/** Clamp an arbitrary navigation hint (e.g. `startAt`) into a valid Step. */
function clampStep(value: number | undefined): Step {
  const n = Math.floor(Number.isFinite(value) ? (value as number) : 0);
  return Math.max(0, Math.min(6, n)) as Step;
}

const steps: Array<{ id: Step; label: string }> = [
  { id: 0, label: '结构图' },
  { id: 1, label: '相关项定义' },
  { id: 2, label: '资产识别' },
  { id: 3, label: '损害场景' },
  { id: 4, label: '威胁分析' },
  { id: 5, label: '攻击路径' },
  { id: 6, label: '风险处置' }
];

const PROVIDER_SHORT: Record<ApiProvider, string> = {
  auto: '自动',
  anthropic: 'Anthropic',
  openai: 'OpenAI',
  deepseek: 'DeepSeek',
  local: '本地',
};

export default function App() {
  const navigate = useNavigate();
  const location = useLocation();

  const [health, setHealth] = useState<Health | null>(null);
  const [currentStep, setCurrentStep] = useState<Step>(0);
  const [diagramNodeCount, setDiagramNodeCount] = useState(0);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [toast, setToast] = useState('');
  const [showExportModal, setShowExportModal] = useState(false);
  const [currentRunId, setCurrentRunId] = useState<string | null>(null);
  // True while an in-flight loadRunId navigation is fetching the run — gates the
  // Step-0 board mount so it never reads/writes the wrong `tara-arch:pending` key.
  const [resolvingRun, setResolvingRun] = useState<boolean>(() => {
    const ls = location.state as { loadRunId?: string } | null;
    return Boolean(ls?.loadRunId);
  });

  const [projectName, setProjectName] = useState('');
  const [document, setDocument] = useState<UploadedDocument | null>(null);
  const [manualItemDefinition, setManualItemDefinition] = useState('');
  const [localItemDraft, setLocalItemDraft] = useState<string | null>(null);
  const [structuredDocxJson, setStructuredDocxJson] = useState<unknown>(null);
  const [itemDefinition, setItemDefinition] = useState('');
  const [items, setItems] = useState<ItemDefinition[]>([]);
  const [itemDraft, setItemDraft] = useState<ItemDefinition | null>(null);
  const [diagramItemSource, setDiagramItemSource] = useState(false);

  const [systemDescription, setSystemDescription] = useState('');
  const [threatContext, setThreatContext] = useState('');
  const [assets, setAssets] = useState<Asset[]>([]);
  const [pendingAssets, setPendingAssets] = useState<Asset[]>([]);
  const inlineAssetSaving = useRef(false);
  const [showAssetReview, setShowAssetReview] = useState(false);
  const [assetReviewStatus, setAssetReviewStatus] = useState<AssetReviewStatus | null>(null);
  const [assetReviewStage, setAssetReviewStage] = useState<'none' | 'draft' | 'confirmed'>('none');
  const reviewState = assetReviewStatus?.kind ?? assetReviewStage;

  const [threats, setThreats] = useState<Threat[]>([]);
  const [attackPaths, setAttackPaths] = useState<AttackPath[]>([]);
  const [skippedAttackThreats, setSkippedAttackThreats] = useState<SkippedAttackThreat[]>([]);
  const [riskTreatments, setRiskTreatments] = useState<RiskTreatment[]>([]);
  const [skippedRiskPaths, setSkippedRiskPaths] = useState<SkippedRiskPath[]>([]);

  // True when the backend has no database configured (DATABASE_URL unset), so
  // nothing created in this session can actually be persisted.
  const [historyDisabled, setHistoryDisabled] = useState(false);

  const [showKeySwitcher, setShowKeySwitcher] = useState(false);
  const [savedConfigs, setSavedConfigs] = useState<import('./types/tara').SavedConfig[]>([]);
  const [saveName, setSaveName] = useState('');
  const [showSaveInput, setShowSaveInput] = useState(false);

  useEffect(() => {
    taraApi
      .health()
      .then((h) => {
        setHealth(h);
        setHistoryDisabled(h.historyStorage === 'disabled');
      })
      .catch(() => setHealth({ status: 'error', provider: 'none', model: null, hasApiKey: false }));
  }, []);

  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(''), 2200);
    return () => window.clearTimeout(timer);
  }, [toast]);

  const assetProgressId = assetReviewStatus?.kind === 'loading' ? assetReviewStatus.progressId : null;
  useEffect(() => {
    if (!assetProgressId) return;
    const start = Date.now();
    let active = true;
    let polling = false;
    const refresh = async () => {
      if (!active) return;
      setAssetReviewStatus(current => current?.kind === 'loading' && current.progressId === assetProgressId
        ? { ...current, elapsedSeconds: Math.floor((Date.now() - start) / 1000) } : current);
      if (polling) return;
      polling = true;
      try {
        const status = await taraApi.assetRequestStatus(assetProgressId);
        if (active) setAssetReviewStatus(current => current?.kind === 'loading' && current.progressId === assetProgressId
          ? { ...current, detail: status.detail || current.detail } : current);
      } catch {
        // Older servers/multiple workers may not share the ephemeral status.
        // The elapsed timer remains available without pretending the task completed.
      } finally {
        polling = false;
      }
    };
    void refresh();
    const timer = window.setInterval(() => void refresh(), 1200);
    return () => { active = false; window.clearInterval(timer); };
  }, [assetProgressId]);

  function reviewArchitectureAssets(result: { systemDescription: string; assets: Asset[] }) {
    setPendingAssets(result.assets);
    setItemDefinition(existing => existing || result.systemDescription);
    setSystemDescription(existing => existing || result.systemDescription);
    setDiagramItemSource(true);
    setAssetReviewStatus(null);
    setAssetReviewStage('draft');
    setShowAssetReview(true);
    setCurrentStep(2);
  }

  // Load a run from history when navigated with loadRunId
  useEffect(() => {
    const state = location.state as { loadRunId?: string; startAt?: number; diagramAssets?: { systemDescription: string; assets: Asset[] }; diagramItemResult?: { items?: ItemDefinition[]; systemDescription?: string } } | null;
    if (!state?.loadRunId && state?.diagramAssets) {
      reviewArchitectureAssets(state.diagramAssets);
      window.history.replaceState({}, window.document.title);
      return;
    }
    if (!state?.loadRunId && state?.diagramItemResult) {
      const result = state.diagramItemResult;
      setItems(result.items || []);
      setDiagramItemSource(true);
      setItemDefinition(result.systemDescription || '');
      setSystemDescription(result.systemDescription || '');
      setCurrentStep(clampStep(state.startAt ?? 1));
      window.history.replaceState({}, window.document.title);
      return;
    }
    if (!state?.loadRunId) return;
    const runId = state.loadRunId;
    const startAt = clampStep(state.startAt);
    // Clear the location state so it doesn't re-trigger on re-renders
    window.history.replaceState({}, window.document.title);
    setResolvingRun(true);
    taraApi.getRun(runId).then((res) => {
      const run = res.run;
      if (!run) {
        // Run not found: still let the user continue from the requested step.
        setCurrentStep(startAt);
        return;
      }
      setCurrentRunId(run.id);
      if (run.project_name) setProjectName(run.project_name);
      for (const step of run.steps) {
        const data = step.result_data;
        if (step.step_number === 1) {
          if (data.itemDefinition) setItemDefinition(data.itemDefinition as string);
          if (data.systemDescription) {
            setSystemDescription(data.systemDescription as string);
            setItemDefinition(data.systemDescription as string);
          }
          if (data.items) setItems(data.items as ItemDefinition[]);
          setDiagramItemSource(data.source === "architecture_diagram");
        }
        if (step.step_number === 2) {
          if (data.source === 'architecture_registry' && typeof data.systemDescription === 'string') {
            const description = data.systemDescription;
            setSystemDescription(existing => existing || description);
            setItemDefinition(existing => existing || description);
          }
          if (data.projectName) setProjectName(data.projectName as string);
          if (Array.isArray(data.assets)) {
            setAssets(data.assets as Asset[]);
            setPendingAssets(data.assets as Asset[]);
            setAssetReviewStage(data.confirmed === true ? 'confirmed' : 'draft');
          }
        }
        if (step.step_number === 3 && data.threats) setThreats(data.threats as Threat[]);
        if (step.step_number === 4 && Array.isArray(data.attackPaths)) {
          setAttackPaths(data.attackPaths as AttackPath[]);
          setSkippedAttackThreats(Array.isArray(data.skippedThreats) ? data.skippedThreats as SkippedAttackThreat[] : []);
        }
        if (step.step_number === 5 && Array.isArray(data.riskTreatments)) {
          const skipped = Array.isArray(data.skippedPaths) ? data.skippedPaths as SkippedRiskPath[] : [];
          const failedIds = new Set(skipped.map(item => item.attackPathId));
          setRiskTreatments((data.riskTreatments as RiskTreatment[]).filter(item => !failedIds.has(item.relatedAttackPath)));
          setSkippedRiskPaths(skipped);
        }
      }
      // Jump to the deepest completed step; otherwise honour startAt (e.g. enter at step 1).
      let deepest = 0;
      for (const s of run.steps) {
        if (s.step_number >= 1 && s.step_number <= 5 && s.step_number > deepest) deepest = s.step_number;
      }
      const hasDamageScenarios = run.steps.some(step => step.step_number === 2 &&
        (step.result_data.assets as Asset[] | undefined)?.some(asset => asset.damageScenarios?.length));
      const restored = deepest >= 3 ? deepest + 1 : deepest === 2 && hasDamageScenarios ? 3 : deepest;
      setCurrentStep(restored > 0 ? clampStep(restored) : startAt);
      setToast(deepest > 0 ? '已加载历史记录' : startAt > 0 ? '已进入 TARA 向导，请继续第 1 步' : '已加载历史记录');
    }).catch(() => {
      // Backend unavailable / run missing: still allow continuing from the requested step.
      setCurrentStep(startAt);
    }).finally(() => {
      if (state.diagramAssets) reviewArchitectureAssets(state.diagramAssets);
      setResolvingRun(false);
    });
  }, [location.state]);

  const damageScenarioCount = assets.reduce((total, asset) => total + (asset.damageScenarios?.length ?? 0), 0);
  const pendingDamageAssets = assets.filter(assetNeedsDamageScenarios);
  const damageScenariosReady = damageScenarioCount > 0;

  const stepDone = (step: Step) => {
    if (step === 0) return diagramNodeCount > 0;
    if (step === 1) return Boolean(itemDefinition);
    if (step === 2) return assets.length > 0;
    if (step === 3) return damageScenariosReady;
    if (step === 4) return threats.length > 0;
    if (step === 5) return attackPaths.length > 0;
    if (step === 6) return riskTreatments.length > 0;
    return false;
  };

  function loadSavedConfigs() {
    taraApi.listConfigs().then((res) => setSavedConfigs(res.saved || [])).catch(() => {});
  }

  async function switchToConfig(name: string) {
    setError('');
    try {
      const res = await taraApi.activateConfig(name);
      setHealth({ status: 'ok', provider: res.provider, model: res.model, hasApiKey: res.hasApiKey });
      setToast(`已切换到: ${name}`);
      setShowKeySwitcher(false);
      loadSavedConfigs();
    } catch (err) {
      setError(err instanceof Error ? err.message : '切换失败');
    }
  }

  async function handleSaveCurrentConfig() {
    const name = saveName.trim();
    if (!name) return;
    setError('');
    try {
      await taraApi.saveConfig(name);
      setSaveName('');
      setShowSaveInput(false);
      setToast(`已保存配置: ${name}`);
      loadSavedConfigs();
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存失败');
    }
  }

  async function handleDeleteConfig(name: string) {
    if (!window.confirm(`确定删除 API 配置「${name}」？`)) return;
    setError('');
    try {
      const result = await taraApi.deleteSavedConfig(name);
      setHealth({ status: 'ok', provider: result.provider, model: result.model, hasApiKey: result.hasApiKey });
      setToast(`已删除: ${name}`);
      loadSavedConfigs();
    } catch (err) {
      setError(err instanceof Error ? err.message : '删除失败');
    }
  }

  async function ensureRun(projectNameOverride?: string, documentFilename?: string): Promise<string | null> {
    if (currentRunId) return currentRunId;
    try {
      const res = await taraApi.createRun({
        projectName: projectNameOverride || projectName || undefined,
        documentFilename,
      });
      if (res.runId) {
        setCurrentRunId(res.runId);
        return res.runId;
      }
      // Backend answered but refused to persist (HTTP 503 "Database not available").
      setHistoryDisabled(true);
      console.warn('[TARA] 项目未能保存：后端未配置数据库 (DATABASE_URL)。');
    } catch (err) {
      // Exception path (503 surfaced by the client, or backend unreachable):
      // continue without persistence, but stop pretending the run was saved.
      setHistoryDisabled(true);
      console.warn('[TARA] 项目未能保存：', err);
    }
    return null;
  }

  async function persistAfterStep(stepNumber: number, stepName: string) {
    // Persistence is best-effort; silently ignore failures
    const runId = currentRunId;
    if (!runId || stepNumber !== 5) return;
    try {
      await taraApi.completeRun(runId);
    } catch { /* ignore */ }
  }

  async function run<T>(label: string, task: () => Promise<T>, after: (value: T) => void | Promise<void>) {
    setBusy(label);
    setError('');
    try {
      const value = await task();
      await after(value);
    } catch (err) {
      setError(err instanceof Error ? err.message : '操作失败');
    } finally {
      setBusy('');
    }
  }

  async function handleUpload(file: File) {
    await run('正在从文档中提取文本...', () => taraApi.uploadExtract(file), async (data) => {
      setDocument(data);
      const nextProjectName = projectName || data.metadata.filename.replace(/\.[^.]+$/, '');
      if (!projectName) setProjectName(nextProjectName);
      const runId = await ensureRun(nextProjectName, data.metadata.filename);

      let sourceText = data.extractedText;
      if (data.metadata.fileType === '.docx' && data.extractedHtml) {
        try {
          setBusy('AI 正在结构化文档内容...');
          const structured = await taraApi.structureDocx({
            extractedText: data.extractedText,
            extractedHtml: data.extractedHtml,
            filename: data.metadata.filename
          });
          setStructuredDocxJson(structured.structuredJson);
          sourceText = JSON.stringify(structured.structuredJson, null, 2);
        } catch {
          setStructuredDocxJson(null);
        }
      }

      setBusy('AI 正在识别 Item Definition...');
      const extracted = await taraApi.extractItems({ extractedText: sourceText, filename: data.metadata.filename });
      await applyExtractedItems(extracted, runId, items.length > 0);
    });
  }

  function itemDescription(entries: ItemDefinition[]) {
    return entries.map(item => [
      item.itemName, item.description,
      ...item.functions.map(fn => [fn.functionName, fn.description].filter(Boolean).join('：')),
    ].filter(Boolean).join('\n')).join('\n\n');
  }

  async function saveItemResults(nextItems: ItemDefinition[], description: string, runId: string | null, fromDiagram = diagramItemSource) {
    if (runId) await taraApi.saveItems(runId, { items: nextItems, systemDescription: description, fromDiagram });
    setItems(nextItems);
    setItemDefinition(description);
    setSystemDescription(description);
  }

  async function applyExtractedItems(
    data: { items: ItemDefinition[]; systemDescription: string }, runId: string | null, append: boolean,
  ) {
    const existing = append ? items : [];
    const ids = new Set(existing.map(item => item.itemId));
    let sequence = existing.length + 1;
    const imported = (data.items || []).map(item => {
      let id = item.itemId;
      while (!id || ids.has(id)) id = 'ITEM-' + String(sequence++).padStart(3, '0');
      ids.add(id);
      return { ...item, itemId: id };
    });
    const description = append
      ? [itemDefinition, data.systemDescription].filter(Boolean).join('\n\n')
      : data.systemDescription;
    await saveItemResults([...existing, ...imported], description, runId, append && diagramItemSource);
    if (!append) setDiagramItemSource(false);
  }

  async function requestDiagramAssets(
    name: string, description: string, runId: string | null | undefined, report: DiagramAnalyzeProgress,
  ): Promise<void> {
    setBusy('AI 正在根据架构图识别资产...');
    const progressId = typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID()
      : Array.from(crypto.getRandomValues(new Uint8Array(16))).map((byte, i) => ([4,6,8,10].includes(i) ? '-' : '') + byte.toString(16).padStart(2, '0')).join('');
    setAssetReviewStatus({ kind: 'loading', progressId, detail: '正在提交资产请求，等待后端进度…', elapsedSeconds: 0 });
    setShowAssetReview(true);
    report('step', '正在识别资产，已打开审核面板显示实时进度…');
    try {
      const assetData = await taraApi.generateAssets({
        projectName: name,
        systemDescription: description,
        runId: runId || undefined,
        fromDiagram: true,
        identifyOnly: true,
        progressId,
      });
      if (!Array.isArray(assetData.assets)) throw new Error("后端未返回有效的资产数组。");
      setPendingAssets(assetData.assets);
      setAssetReviewStage("draft");
      setAssetReviewStatus(null);
      setShowAssetReview(true);
      setToast(`已识别 ${assetData.assets?.length ?? 0} 个资产，请在右下角审核确认。`);
      report('ok', `已识别 ${assetData.assets?.length ?? 0} 个资产，等待审核。`);
    } catch (err) {
      const message = err instanceof Error ? err.message : '资产识别失败';
      setError(`资产识别未完成（相关项已生成）：${message}`);
      setAssetReviewStatus({ kind: "error", detail: message });
      setShowAssetReview(true);
    }
  }

  async function handleDiagramItemExtraction(diagram: DiagramDocument, report: DiagramAnalyzeProgress): Promise<DiagramAnalyzeResult> {
    setBusy('AI 正在解析架构图并生成相关项定义...');
    setError('');
    try {
      const name = projectName || diagram.name;
      const runId = await ensureRun(name);
      const data = await taraApi.extractDiagramItems({
        projectName: name,
        diagram,
        runId: runId || undefined,
      });
      if (!data.success || !Array.isArray(data.items) || !data.items.length || typeof data.systemDescription !== 'string' || !data.systemDescription.trim()) {
        throw new Error('AI 未返回有效的相关项定义。');
      }
      setItemDefinition(data.systemDescription);
      setSystemDescription(data.systemDescription);
      setItems(data.items);
      setManualItemDefinition(data.systemDescription);
      setDiagramItemSource(true);
      report('ok', `已解析 ${data.items.length} 个相关项，相关项定义已保留。`);
      return { items: data.items, systemDescription: data.systemDescription };
    } catch (err) {
      const message = err instanceof Error ? err.message : '架构图 AI 解析失败';
      setError(message);
      throw new Error(message);
    } finally {
      setBusy('');
    }
  }

  function openLocalItemDraft(diagram: DiagramDocument) {
    setLocalItemDraft(buildLocalItemDraft(diagram.name, diagram.shapes));
    setError('');
    setShowAssetReview(false);
    setCurrentStep(1);
  }

  function useManualInput() {
    const text = manualItemDefinition.trim();
    if (text.length < 20) {
      setError('请输入至少 20 个字符的系统描述。');
      return;
    }
    void run('AI 正在识别 Item Definition...', async () => {
      const runId = await ensureRun(projectName);
      const extracted = await taraApi.extractItems({ extractedText: text });
      await applyExtractedItems(extracted, runId, items.length > 0);
      setManualItemDefinition('');
    }, () => undefined);
  }

  async function updateItem(updated: ItemDefinition) {
    const existing = items.some(item => item.itemId === updated.itemId);
    const nextItems = existing
      ? items.map(item => item.itemId === updated.itemId ? updated : item)
      : [...items, updated];
    const description = existing ? itemDescription(nextItems)
      : [itemDefinition, itemDescription([updated])].filter(Boolean).join('\n\n');
    setBusy('正在保存相关项...');
    try {
      const runId = currentRunId ?? await ensureRun(projectName);
      await saveItemResults(nextItems, description, runId);
    } finally {
      setBusy('');
    }
  }

  function handleGenerateAssets() {
    if (systemDescription.trim().length < 20) {
      setError('系统描述至少需要 20 个字符。');
      return;
    }
    if (diagramItemSource) {
      void run('正在分析系统并识别资产...', async () => {
        const runId = await ensureRun(projectName);
        return requestDiagramAssets(projectName, systemDescription, runId, () => undefined);
      }, () => undefined);
      return;
    }
    run(
      '正在分析系统并识别资产...',
      async () => {
        const runId = await ensureRun(projectName);
        return taraApi.generateAssets({ projectName, systemDescription, runId: runId || undefined, fromDiagram: diagramItemSource, identifyOnly: true });
      },
      (data) => {
        setPendingAssets(data.assets || []);
        setAssetReviewStage("draft");
        setAssetReviewStatus(null);
        setShowAssetReview(true);
        setToast('AI 资产识别完成，请先审核确认。');
      }
    );
  }

  async function saveInlineAsset(index: number, fields: Partial<Asset>): Promise<boolean> {
    if (busy || inlineAssetSaving.current) return false;
    const draft = assetReviewStage === 'draft';
    const source = draft ? pendingAssets : assets;
    if (!source[index]) return false;
    const updated = source.map((asset, position) => position === index ? { ...asset, ...fields } : asset);
    if (draft) {
      setPendingAssets(current => current.map((asset, position) => position === index ? { ...asset, ...fields } : asset));
      return true;
    }

    inlineAssetSaving.current = true;
    setError('');
    setBusy('正在保存资产...');
    try {
      const saved = currentRunId ? (await taraApi.saveAssets(currentRunId, updated)).assets : updated;
      setAssets(saved);
      setPendingAssets(saved);
      setAssetReviewStage('confirmed');
      return true;
    } catch (error) {
      setError(error instanceof Error ? error.message : '保存资产失败。');
      return false;
    } finally {
      inlineAssetSaving.current = false;
      setBusy('');
    }
  }

  function updatePendingAsset(index: number, field: keyof Asset, value: string) {
    setAssetReviewStage("draft");
    setPendingAssets((current) => current.map((asset, assetIndex) => (
      assetIndex === index ? { ...asset, [field]: value } : asset
    )));
  }

  function updatePendingProperty(index: number, property: CiaProperty, enabled: boolean) {
    setAssetReviewStage('draft');
    setPendingAssets(current => current.map((asset, assetIndex) => assetIndex === index
      ? { ...asset, securityProperties: { ...asset.securityProperties, [property]: enabled } }
      : asset));
  }

  function removePendingAsset(index: number) {
    setAssetReviewStage("draft");
    setPendingAssets((current) => current.filter((_, assetIndex) => assetIndex !== index));
  }

  function addPendingAsset() {
    setAssetReviewStage("draft");
    setPendingAssets((current) => [...current, {
      assetId: `AS_MAN_${String(current.length + 1).padStart(3, '0')}`,
      assetName: '新资产',
      assetType: '数据',
      description: '',
      valueRationale: '',
      securityProperties: { confidentiality: false, integrity: false, availability: false },
      damageScenarios: [],
    }]);
  }

  async function confirmAssets() {
    if (!pendingAssets.length) {
      setError('请至少保留一个资产后再确认。');
      return;
    }
    if (busy) return;
    setBusy('正在保存资产...');
    setError('');
    try {
      const saved = currentRunId ? (await taraApi.saveAssets(currentRunId, pendingAssets)).assets : pendingAssets;
      setAssets(saved);
      setPendingAssets(saved);
      setAssetReviewStage('confirmed');
      setShowAssetReview(false);
      setToast(`已确认 ${pendingAssets.length} 个资产，可进入下一步。`);
    } catch (error) {
      setError(error instanceof Error ? error.message : '保存资产失败。');
    } finally {
      setBusy('');
    }
  }

  function handleGenerateDamageScenarios() {
    run(
      '正在生成损害场景...',
      async () => {
        const runId = await ensureRun(projectName);
        return taraApi.generateDamageScenarios(
          { systemDescription, assets, runId: runId || undefined }, (_, text) => setBusy(text),
        );
      },
      (data) => {
        setAssets(data.assets);
        setPendingAssets(data.assets);
      }
    );
  }

  function handleAnalyzeThreats() {
    if (!damageScenariosReady) return;
    run(
      '正在分析威胁场景...',
      async () => {
        const runId = await ensureRun(projectName);
        return taraApi.analyzeThreats({ projectName, systemDescription: `${systemDescription}\n\n${threatContext}`.trim(), assets: assets.filter(asset => asset.damageScenarios?.length), runId: runId || undefined }, (_, text) => setBusy(text));
      },
      (data) => {
        setThreats(data.threats || []);
        setCurrentStep(5);
        void persistAfterStep(3, 'threats');
      }
    );
  }

  function handleGenerateAttackPaths() {
    run(
      '正在构建攻击路径...',
      async () => {
        const runId = await ensureRun(projectName);
        return taraApi.generateAttackPaths({ projectName, systemDescription, assets, threats, runId: runId || undefined }, (_, text) => setBusy(text));
      },
      (data) => {
        setAttackPaths(data.attackPaths || []);
        const skipped = data.skippedThreats ?? [];
        setSkippedAttackThreats(skipped);
        if (data.attackPaths?.length && !skipped.length) setCurrentStep(6);
        if (skipped.length) setToast(`已跳过 ${skipped.length} 条威胁`);
      }
    );
  }

  async function handleExportExcel() {
    if (busy) return;
    setBusy('正在导出 Excel...');
    setError('');
    try {
      await taraApi.exportExcel({
        projectName,
        assets,
        threats,
        attackPaths,
        riskTreatments,
      });
      setToast('Excel 报告已导出');
      setShowExportModal(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : '导出失败');
    } finally {
      setBusy('');
    }
  }

  function handleGenerateRiskTreatment() {
    run(
      '正在生成风险处置方案...',
      async () => {
        const runId = await ensureRun(projectName);
        return taraApi.generateRiskTreatment({ projectName, systemDescription, assets, threats, attackPaths, runId: runId || undefined }, (_, text) => setBusy(text));
      },
      (data) => {
        const treatments = data.riskTreatments ?? [];
        const skipped = data.skippedPaths ?? [];
        setRiskTreatments(treatments);
        setSkippedRiskPaths(skipped);
        if (treatments.length && !skipped.length) {
          setShowExportModal(true);
          if (!skippedAttackThreats.length) void persistAfterStep(5, 'risk_treatments');
        }
      }
    );
  }

  async function handleRunFullAnalysis() {
    const initialText = (systemDescription || itemDefinition || manualItemDefinition).trim();
    if (initialText.length < 20) {
      setError('请先上传文档，或输入至少 20 个字符的系统描述。');
      return;
    }

    setError('');
    setShowExportModal(false);

    try {
      const runId = await ensureRun(projectName || document?.metadata.filename?.replace(/\.[^.]+$/, ''), document?.metadata.filename);
      let nextSystemDescription = initialText;
      let nextItems = items;

      if (!itemDefinition) {
        setBusy('AI 正在识别 Item Definition...');
        const itemData = await taraApi.extractItems({
          extractedText: initialText,
          filename: document?.metadata.filename,
          runId: runId || undefined,
        });
        nextSystemDescription = itemData.systemDescription;
        nextItems = itemData.items || [];
        setItemDefinition(itemData.systemDescription);
        setSystemDescription(itemData.systemDescription);
        setItems(nextItems);
        setCurrentStep(2);
      }

      setBusy('正在分析系统并识别资产...');
      const assetData = await taraApi.generateAssets({
        projectName,
        systemDescription: nextSystemDescription,
        identifyOnly: true,
        runId: runId || undefined,
      });
      const identifiedAssets = assetData.assets || [];
      setAssets(identifiedAssets);
      setPendingAssets(identifiedAssets);
      setCurrentStep(3);

      setBusy('正在生成损害场景...');
      const { assets: nextAssets } = await taraApi.generateDamageScenarios({
        systemDescription: nextSystemDescription, assets: identifiedAssets, runId: runId || undefined,
      }, (_, text) => setBusy(text));
      setAssets(nextAssets);
      setPendingAssets(nextAssets);
      if (!nextAssets.some(asset => asset.damageScenarios?.length)) {
        throw new Error('尚无损害场景，请检查资产的安全属性。');
      }
      setCurrentStep(4);

      setBusy('正在分析威胁场景...');
      const threatData = await taraApi.analyzeThreats({
        projectName,
        systemDescription: `${nextSystemDescription}\n\n${threatContext}`.trim(),
        assets: nextAssets.filter(asset => asset.damageScenarios?.length),
        runId: runId || undefined,
      }, (_, text) => setBusy(text));
      const nextThreats = threatData.threats || [];
      setThreats(nextThreats);
      setCurrentStep(5);

      setBusy('正在构建攻击路径...');
      const attackPathData = await taraApi.generateAttackPaths({
        projectName,
        systemDescription: nextSystemDescription,
        assets: nextAssets,
        threats: nextThreats,
        runId: runId || undefined,
      }, (_, text) => setBusy(text));
      const nextAttackPaths = attackPathData.attackPaths || [];
      setAttackPaths(nextAttackPaths);
      const skipped = attackPathData.skippedThreats ?? [];
      setSkippedAttackThreats(skipped);
      if (!nextAttackPaths.length) return;
      setCurrentStep(6);

      setBusy('正在生成风险处置方案...');
      const treatmentData = await taraApi.generateRiskTreatment({
        projectName,
        systemDescription: nextSystemDescription,
        assets: nextAssets,
        threats: nextThreats,
        attackPaths: nextAttackPaths,
        runId: runId || undefined,
      }, (_, text) => setBusy(text));
      const skippedRisks = treatmentData.skippedPaths ?? [];
      setRiskTreatments(treatmentData.riskTreatments || []);
      setSkippedRiskPaths(skippedRisks);

      if (skippedRisks.length) {
        setToast(`风险处置跳过了 ${skippedRisks.length} 条路径`);
      } else if (skipped.length) {
        setToast(`已完成可用路径的风险处置，跳过了 ${skipped.length} 条威胁`);
      } else if (runId) {
        await taraApi.completeRun(runId);
        setToast('完整分析已完成并保存');
      } else {
        setToast('分析已完成，但结果未保存（数据库未配置）');
      }
      setShowExportModal(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : '完整分析失败');
    } finally {
      setBusy('');
    }
  }

  function copyJson(key: JsonKey) {
    const payload = { projectName, [key]: { assets, threats, attackPaths, riskTreatments }[key] };
    navigator.clipboard?.writeText(JSON.stringify(payload, null, 2));
    setToast('JSON 已复制');
  }

  const resultActions = (jsonKey: JsonKey) => <ExportBar jsonKey={jsonKey}
    onExportReport={handleExportExcel} onCopy={copyJson} exportDisabled={Boolean(busy)} />;

  return (
    <div className="template-shell">
      {currentStep !== 0 && (
        <>
          <header className="header">
        <div className="header-left">
          <Shield size={34} className="logo-icon" />
          <h1 className="title">TARA 分析与风险处置工具</h1>
          <span className="badge">ISO/SAE 21434</span>
          <button className="btn-back" type="button" onClick={() => navigate('/projects')} title="返回项目管理">
            <ArrowLeft size={18} />
            <span>项目管理</span>
          </button>
        </div>
        <div className="header-center">
          <span className="project-display-name">{projectName}</span>
        </div>
        <div className="header-right">
          <span className={`status-indicator ${health?.hasApiKey ? 'status-connected' : health ? 'status-error' : 'status-disconnected'}`} />

          <div className="key-switcher">
            <button
              className="key-switcher-trigger"
              type="button"
              onClick={() => { setShowKeySwitcher(!showKeySwitcher); if (!showKeySwitcher) loadSavedConfigs(); }}
            >
              <span className="status-text">
                {health?.hasApiKey ? `${PROVIDER_SHORT[health.provider as ApiProvider] || health.provider}` : health ? '未设置' : '检查中...'}
              </span>
              <ChevronDown size={14} className={`key-switcher-arrow ${showKeySwitcher ? 'key-switcher-arrow--open' : ''}`} />
            </button>

            {showKeySwitcher && (
              <>
                <button className="key-switcher-backdrop" type="button" onClick={() => setShowKeySwitcher(false)} aria-label="关闭" />
                <div className="key-switcher-menu">
                  <div className="key-switcher-menu-header">已保存的 API Keys</div>

                  {savedConfigs.length === 0 && (
                    <div className="key-switcher-empty">暂无已保存的配置 — 前往 API 配置添加</div>
                  )}

                  {savedConfigs.map((cfg) => (
                    <div
                      key={cfg.name}
                      className={`key-switcher-item ${cfg.active ? 'key-switcher-item--active' : ''}`}
                    >
                      <button
                        type="button"
                        className="key-switcher-item-main"
                        onClick={() => switchToConfig(cfg.name)}
                      >
                        <span className={`key-switcher-dot ${cfg.active ? 'key-switcher-dot--active' : ''}`} />
                        <span className="key-switcher-item-name">{cfg.name}</span>
                        <span className="key-switcher-item-provider">{cfg.provider}</span>
                        <span className="key-switcher-item-key">{cfg.api_key || '(无 key)'}</span>
                      </button>
                      <button
                        type="button"
                        className="key-switcher-item-delete"
                        onClick={(e) => { e.stopPropagation(); handleDeleteConfig(cfg.name); }}
                        aria-label={`删除 ${cfg.name}`}
                      >
                        <X size={14} />
                      </button>
                    </div>
                  ))}

                  <div className="key-switcher-menu-footer">
                    {showSaveInput ? (
                      <div className="key-switcher-save-row">
                        <input
                          className="form-input key-switcher-save-input"
                          value={saveName}
                          onChange={(e) => setSaveName(e.target.value)}
                          placeholder="输入名称..."
                          onKeyDown={(e) => { if (e.key === 'Enter') handleSaveCurrentConfig(); }}
                        />
                        <button className="btn-export btn-export--small" type="button" onClick={handleSaveCurrentConfig}>
                          <Check size={14} />
                        </button>
                        <button className="btn-export btn-export--secondary btn-export--small" type="button" onClick={() => setShowSaveInput(false)}>
                          <X size={14} />
                        </button>
                      </div>
                    ) : (
                      <button
                        className="key-switcher-save-btn"
                        type="button"
                        onClick={() => setShowSaveInput(true)}
                        disabled={!health?.hasApiKey}
                      >
                        <Plus size={14} /> 保存当前配置
                      </button>
                    )}
                  </div>
                </div>
              </>
            )}
          </div>

          <button className="btn-settings" type="button" onClick={() => navigate('/api-configs')} title="API 配置">
            <KeyRound size={18} />
          </button>
        </div>
      </header>

      <nav className="workflow-nav">
        {steps.map((step, index) => (
          <div className="step-wrap" key={step.id}>
            <button
              className={`step-item ${currentStep === step.id ? 'active' : ''} ${stepDone(step.id) ? 'done' : ''}`}
              aria-current={currentStep === step.id ? 'step' : undefined}
              aria-label={step.label}
              onClick={() => setCurrentStep(step.id)}
              type="button"
            >
              <span className="step-number">
                {stepDone(step.id) ? <Check size={17} /> : step.id === 0 ? <Workflow size={17} /> : step.id}
              </span>
              <span className="step-label">{step.label}</span>
            </button>
            {index < steps.length - 1 && <ChevronRight className="step-arrow" size={18} />}
          </div>
        ))}
      </nav>
        </>
      )}

      {historyDisabled && (
        <div className="inline-alert inline-alert--warning">
          <AlertTriangle size={16} />
          <span>
            数据库未配置，本次分析不会保存到项目列表。请在项目根目录的 <code>.env</code> 中设置
            <code> DATABASE_URL</code> 并重启后端。
          </span>
        </div>
      )}

      {(currentStep === 5 || currentStep === 6) && skippedAttackThreats.length > 0 && (
        <div className="inline-alert inline-alert--warning">
          <AlertTriangle size={16} />
          <details>
            <summary>攻击路径分析跳过了 {skippedAttackThreats.length} 条威胁</summary>
            <ul>{skippedAttackThreats.map(threat => (
              <li key={threat.threatId}>{threat.threatName}（{threat.threatId}） · {threat.reason}</li>
            ))}</ul>
          </details>
        </div>
      )}

      {currentStep === 6 && skippedRiskPaths.length > 0 && (
        <div className="inline-alert inline-alert--warning">
          <AlertTriangle size={16} />
          <details>
            <summary>风险处置跳过了 {skippedRiskPaths.length} 条路径</summary>
            <ul>{skippedRiskPaths.map(path => (
              <li key={path.attackPathId}>{path.attackPathName}（{path.attackPathId}） · {path.reason}</li>
            ))}</ul>
          </details>
        </div>
      )}

      {error && (
        <div className="inline-alert">
          <AlertTriangle size={16} />
          <span>{error}</span>
          <button type="button" onClick={() => setError('')} aria-label="关闭">
            <X size={16} />
          </button>
        </div>
      )}

      <div className="workspace-body">
      <main className="main-container">
        {currentStep === 0 && (
          currentRunId === null && resolvingRun ? (
            <div className="loading-area">
              <Loader2 className="spinner-icon" size={34} />
              <p className="loading-text">正在载入分析进度…</p>
            </div>
          ) : (
            <div className="diagram-step-host">
              <DiagramEmbed
                runId={currentRunId}
                notify={setToast}
                onStats={setDiagramNodeCount}
                onBack={() => navigate('/projects')}
                onEnsureRun={async (diagramName) => { await ensureRun(projectName || diagramName); }}
                onAnalyze={handleDiagramItemExtraction}
                recognizedItems={diagramItemSource ? items : EMPTY_ITEM_DEFINITIONS}
                onOpenItemDraft={openLocalItemDraft}
                onNext={async diagram => {
                  if (diagramItemSource && items.length) { setCurrentStep(1); return; }
                  if(assets.length || pendingAssets.length){setCurrentStep(2);return;}
                  if (!diagram.shapes.some(s => s.flowType === 'component')) {
                    setCurrentStep(1);
                    return;
                  }
                  const runId = await ensureRun(projectName || diagram.name);
                  reviewArchitectureAssets(await taraApi.diagramAssets({ projectName, diagram, runId: runId || undefined }));
                }}
              />
            </div>
          )
        )}

        {currentStep === 1 && (
          <StepPanel
            leftTitle="相关项定义"
            leftSubtitle="上传文档或手动输入，提取 Item Definition"
            rightTitle="提取结果"
            rightSubtitle={itemDefinition ? `已识别 ${items.length} 个相关项` : '等待提取...'}
            left={
              <>
                <Field label={items.length ? '上传并追加相关项' : '上传文档'}>
                  <label className="drop-zone">
                    <input
                      className="file-input-hidden"
                      type="file"
                      disabled={Boolean(busy)}
                      accept=".docx,.pdf,.txt,.json,.md,.csv"
                      onChange={(event) => {
                        const file = event.target.files?.[0];
                        event.target.value = '';
                        if (file) void handleUpload(file);
                      }}
                    />
                    <span className="drop-zone-content">
                      <Upload size={38} />
                      <span className="drop-zone-text">
                        <strong>{document ? document.metadata.filename : '拖拽文件到此处或点击上传'}</strong>
                        <span className="drop-zone-hint">.docx .pdf .txt .json .md .csv - 最大 50MB</span>
                      </span>
                    </span>
                  </label>
                  {document && (
                    <div className="file-info">
                      <FolderOpen size={16} />
                      <span>{document.metadata.filename}</span>
                      <span>{formatFileSize(document.metadata.fileSize)}</span>
                    </div>
                  )}
                </Field>
                <BusyBlock busy={busy} match={['正在从文档中提取文本...', 'AI 正在结构化文档内容...', 'AI 正在识别 Item Definition...']} />
                {localItemDraft !== null && (
                  <div className="inventory-preview-panel">
                    <div className="inventory-preview-heading">画板文字草稿 · 待人工核对</div>
                    <p className="inventory-preview-note">仅摘录现有图元文字，不是正式相关项结果；不会覆盖已解析的相关项。</p>
                    <textarea className="form-textarea" rows={6} readOnly value={localItemDraft} aria-label="画板人工草稿" />
                    <div className="asset-review-actions">
                      <button className="btn-export btn-export--secondary" type="button" onClick={() => setLocalItemDraft(null)}>关闭草稿</button>
                      <button className="btn-export" type="button" onClick={() => {
                        if (manualItemDefinition.trim() && !window.confirm('将草稿填入手动输入框？原输入内容将被替换，已识别结果不受影响。')) return;
                        setManualItemDefinition(localItemDraft); setLocalItemDraft(null);
                      }}>填入手动输入</button>
                    </div>
                  </div>
                )}
                <Field label="手动输入（可选）">
                  <textarea
                    className="form-textarea"
                    rows={6}
                    value={manualItemDefinition}
                    onChange={(event) => setManualItemDefinition(event.target.value)}
                    placeholder="如不上传文档，可在此手动输入系统描述..."
                  />
                </Field>
                <button className="btn-generate" type="button" onClick={useManualInput} disabled={Boolean(busy)}>
                  <FileSearch size={20} /> 提取相关项定义
                </button>
                <button className="btn-generate btn-generate--secondary" type="button" onClick={handleRunFullAnalysis} disabled={Boolean(busy)}>
                  <ShieldCheck size={20} /> 一键完整分析
                </button>
                {itemDefinition && (
                  <button className="btn-generate" type="button" onClick={() => setCurrentStep(2)}
                    disabled={Boolean(busy) || Boolean(itemDraft)}>
                    进入资产识别 <ChevronRight size={20} />
                  </button>
                )}
              </>
            }
            right={<Step1Result items={items} itemDefinition={itemDefinition} structuredDocxJson={structuredDocxJson}
              filename={document?.metadata.filename} busy={Boolean(busy)} onSave={updateItem}
              draft={itemDraft} setDraft={setItemDraft} />}
          />
        )}

        {currentStep === 2 && (
          <section className="step-panel asset-identification">
            <div className="panel-left asset-identification-actions">
              <PanelHeader title="资产识别" />
              <div className="panel-body">
                <button className="btn-generate" type="button" onClick={handleGenerateAssets} disabled={Boolean(busy)}>
                  <Activity size={20} /> 解析资产
                </button>
                <button className="btn-generate btn-generate--secondary" type="button" onClick={() => setCurrentStep(3)}
                  disabled={Boolean(busy) || assets.length === 0 || reviewState === 'draft'}>
                  下一步 <ChevronRight size={20} />
                </button>
              </div>
            </div>
            <div className="panel-right asset-identification-items">
              <PanelHeader title="识别的相关项" subtitle={items.length ? items.length + ' 个相关项' : undefined} />
              <div className="panel-body panel-body-results">
                {items.length ? (
                  <div className="result-list">
                    {items.map((item, index) => (
                      <article className="item-def-card" key={item.itemId + '-' + index}>
                        <div className="item-def-card-header">
                          <span className="item-def-card-id">{item.itemId}</span>
                          <span className="item-def-card-name">{item.itemName}</span>
                        </div>
                        {item.description && <div className="item-def-card-desc">{item.description}</div>}
                        {item.functions.length > 0 && (
                          <ul className="item-def-functions">
                            {item.functions.map((fn, index) => (
                              <li key={fn.functionId + '-' + index}>
                                {fn.functionName}{fn.description && '：' + fn.description}
                              </li>
                            ))}
                          </ul>
                        )}
                      </article>
                    ))}
                  </div>
                ) : <Placeholder icon={<FileSearch size={42} />} text="暂无已识别的相关项。" />}
              </div>
            </div>
            <div className="panel-right asset-identification-results">
              <PanelHeader title="识别出的资产" subtitle={assets.length ? '已识别 ' + assets.length + ' 个资产' : undefined} />
              {showAssetReview ? (
                <AssetReviewDrawer assets={pendingAssets} status={assetReviewStatus}
                  confirmed={assetReviewStage === 'confirmed'} canvasLink={false} matchCount={null}
                  onHighlight={ignoreAssetHighlight} onClose={() => setShowAssetReview(false)}
                  onAdd={addPendingAsset} onRemove={removePendingAsset} onChange={updatePendingAsset} onPropertyChange={updatePendingProperty} saving={Boolean(busy)} onConfirm={() => void confirmAssets()} />
              ) : (
                <div className="panel-body panel-body-results">
                  {assetReviewStage === 'draft' && (
                    <div className="asset-identification-review asset-result-draft-actions">
                      <button className="btn-link" type="button" disabled={Boolean(busy)} onClick={() => {
                        setAssetReviewStatus(null);
                        setShowAssetReview(true);
                      }}>打开资产审核</button>
                      <button className="btn-export btn-export--small" type="button"
                        disabled={Boolean(busy) || !pendingAssets.length} onClick={() => void confirmAssets()}>确认资产</button>
                    </div>
                  )}
                  <BusyBlock busy={busy} match={['正在分析系统并识别资产...']} />
                  <AssetResults assets={assetReviewStage === 'draft' ? pendingAssets : assets} editingDisabled={Boolean(busy)}
                    draft={assetReviewStage === 'draft'} onEdit={saveInlineAsset} actions={resultActions('assets')} />
                </div>
              )}
            </div>
          </section>
        )}

        {currentStep === 3 && (
          <StepPanel
            leftTitle="损害场景"
            leftSubtitle="评估资产安全属性受损后的影响"
            rightTitle="损害场景"
            rightSubtitle={`共 ${damageScenarioCount} 个损害场景`}
            left={
              <>
                <ContextSummary title={`${pendingDamageAssets.length} 个资产待分析`}
                  lines={pendingDamageAssets.slice(0, 8).map(asset => asset.assetName)} />
                <button className="btn-generate" type="button" onClick={handleGenerateDamageScenarios}
                  disabled={Boolean(busy) || !pendingDamageAssets.length || reviewState === 'draft'}>
                  <Activity size={20} /> 生成损害场景
                </button>
                <button className="btn-generate btn-generate--secondary" type="button" onClick={() => setCurrentStep(4)}
                  disabled={Boolean(busy) || !damageScenariosReady}>
                  进入威胁分析 <ChevronRight size={20} />
                </button>
                <BusyBlock busy={busy} match={[busy.startsWith('正在生成损害场景') ? busy : '']} />
              </>
            }
            right={<DamageScenarioResults assets={assets} />}
          />
        )}

        {currentStep === 4 && (
          <StepPanel
            leftTitle="威胁分析"
            leftSubtitle="使用 STRIDE 模型分析每个资产面临的威胁"
            rightTitle="威胁场景"
            rightSubtitle={threats.length ? `已识别 ${threats.length} 个威胁` : '等待分析...'}
            left={
              <>
                <ContextSummary title={`已生成 ${damageScenarioCount} 个损害场景`} lines={assets.filter(asset => asset.damageScenarios?.length).slice(0, 8).map(asset => `${asset.assetName} · ${asset.damageScenarios.length} 个场景`)} />
                <Field label="补充威胁情报（可选）">
                  <textarea className="form-textarea form-textarea--small" rows={3} value={threatContext} onChange={(event) => setThreatContext(event.target.value)} />
                </Field>
                <button className="btn-generate" type="button" onClick={handleAnalyzeThreats} disabled={Boolean(busy) || !damageScenariosReady}>
                  <AlertTriangle size={20} /> 分析威胁场景
                </button>
                <button className="btn-generate btn-generate--secondary" type="button" onClick={handleRunFullAnalysis} disabled={Boolean(busy)}>
                  <ShieldCheck size={20} /> 一键重新完整分析
                </button>
                <BusyBlock busy={busy} match={['正在分析威胁场景...', ...(busy.startsWith('正在分析威胁场景 ·') ? [busy] : [])]} />
                <DefensiveReviewPanel assets={assets} busy={Boolean(busy)} />
              </>
            }
            right={<ThreatResults threats={threats} actions={resultActions('threats')} />}
          />
        )}

        {currentStep === 5 && (
          <StepPanel
            leftTitle="攻击路径分析"
            leftSubtitle="从攻击者视角分析如何实现威胁"
            rightTitle="攻击路径"
            rightSubtitle={attackPaths.length ? `已生成 ${attackPaths.length} 条攻击路径` : '等待生成...'}
            left={
              <>
                <ContextSummary title={`已识别 ${threats.length} 个威胁`} lines={threats.slice(0, 8).map((threat) => `${threat.threatId} ${threat.threatName} [${threat.strideCategory}]`)} />
                <button className="btn-generate" type="button" onClick={handleGenerateAttackPaths} disabled={Boolean(busy) || threats.length === 0}>
                  <Target size={20} /> 生成攻击路径
                </button>
                <button className="btn-generate btn-generate--secondary" type="button" onClick={handleRunFullAnalysis} disabled={Boolean(busy)}>
                  <ShieldCheck size={20} /> 一键重新完整分析
                </button>
                <BusyBlock busy={busy} match={['正在构建攻击路径...', ...(busy.startsWith('正在构建攻击路径 ·') ? [busy] : [])]} />
              </>
            }
            right={<AttackPathResults attackPaths={attackPaths} actions={resultActions('attackPaths')} />}
          />
        )}

        {currentStep === 6 && (
          <StepPanel
            leftTitle="风险处置声明"
            leftSubtitle="制定安全控制措施与处置决策"
            rightTitle="风险处置方案"
            rightSubtitle={riskTreatments.length ? `已生成 ${riskTreatments.length} 条处置方案` : '等待生成...'}
            left={
              <>
                <ContextSummary title={`已生成 ${attackPaths.length} 条攻击路径`} lines={attackPaths.slice(0, 8).map((path) => `${path.attackPathId} ${path.attackPathName} [${path.attackFeasibility}]`)} />
                <button className="btn-generate" type="button" onClick={handleGenerateRiskTreatment} disabled={Boolean(busy) || attackPaths.length === 0}>
                  <ShieldCheck size={20} /> 生成处置方案
                </button>
                <button className="btn-generate btn-generate--secondary" type="button" onClick={handleRunFullAnalysis} disabled={Boolean(busy)}>
                  <ShieldCheck size={20} /> 一键重新完整分析
                </button>
                <BusyBlock busy={busy} match={['正在生成风险处置方案...', ...(busy.startsWith('正在生成风险处置方案 ·') ? [busy] : [])]} />
              </>
            }
            right={<RiskTreatmentResults riskTreatments={riskTreatments} actions={resultActions('riskTreatments')} />}
          />
        )}
      </main>

      </div>

      {showExportModal && (
        <div className="modal">
          <button className="modal-overlay" type="button" onClick={() => setShowExportModal(false)} aria-label="关闭" />
          <div className="modal-content">
            <h3>导出完整 TARA 报告</h3>
            <p>使用标准 Excel 模板生成包含全部分析结果的报告。</p>
            <div className="modal-actions">
              <button
                className="btn-export btn-export--excel"
                type="button"
                onClick={handleExportExcel}
                disabled={riskTreatments.length === 0 || Boolean(busy)}
              >
                <Download size={16} /> 导出 Excel 报告
              </button>
              <button className="btn-export btn-export--secondary" type="button" onClick={() => setShowExportModal(false)}>
                关闭
              </button>
            </div>
          </div>
        </div>
      )}

      {toast && <div className="toast toast--visible">{toast}</div>}
    </div>
  );
}

function StepPanel({ leftTitle, leftSubtitle, rightTitle, rightSubtitle, left, right }: {
  leftTitle: string;
  leftSubtitle: string;
  rightTitle: string;
  rightSubtitle: string;
  left: ReactNode;
  right: ReactNode;
}) {
  return (
    <section className="step-panel active">
      <div className="panel-left">
        <PanelHeader title={leftTitle} subtitle={leftSubtitle} />
        <div className="panel-body">{left}</div>
      </div>
      <div className="panel-right">
        <PanelHeader title={rightTitle} subtitle={rightSubtitle} />
        <div className="panel-body panel-body-results">{right}</div>
      </div>
    </section>
  );
}

function PanelHeader({ title, subtitle }: { title: string; subtitle?: string }) {
  return (
    <div className="panel-header">
      <h2 className="panel-title">{title}</h2>
      {subtitle && <span className="panel-subtitle">{subtitle}</span>}
    </div>
  );
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="form-group">
      <label className="form-label">{label}</label>
      {children}
    </div>
  );
}

function BusyBlock({ busy, match }: { busy: string; match: string[] }) {
  if (!busy || !match.includes(busy)) return null;
  return (
    <div className="loading-area">
      <Loader2 className="spinner-icon" size={34} />
      <p className="loading-text">{busy}</p>
    </div>
  );
}

function ContextSummary({ title, lines }: { title: string; lines: string[] }) {
  return (
    <div className="context-summary">
      <strong>{title}</strong>
      {lines.map((line) => (
        <span key={line}>- {line}</span>
      ))}
    </div>
  );
}

function Step1Result({ items, itemDefinition, structuredDocxJson, filename, busy, onSave, draft, setDraft }: {
  items: ItemDefinition[]; itemDefinition: string; structuredDocxJson: unknown; filename?: string;
  busy: boolean; onSave: (item: ItemDefinition) => Promise<void>;
  draft: ItemDefinition | null; setDraft: (item: ItemDefinition | null) => void;
}) {
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState('');
  const [collapsed, setCollapsed] = useState(false);
  const newDraft = draft && !items.some(item => item.itemId === draft.itemId) ? draft : null;

  function closeEditor() {
    setCollapsed(false);
    setDraft(null);
    setSaveError('');
  }

  function toggleEditor(item: ItemDefinition) {
    if (draft?.itemId === item.itemId) {
      setCollapsed(!collapsed);
      return;
    }
    setSaveError('');
    setCollapsed(false);
    setDraft(item);
  }

  function addItem() {
    if (newDraft) {
      toggleEditor(newDraft);
      return;
    }
    const ids = new Set(items.map(item => item.itemId));
    let sequence = items.length + 1;
    let itemId = '';
    do {
      itemId = 'ITEM-' + String(sequence++).padStart(3, '0');
    } while (ids.has(itemId));
    toggleEditor({ itemId, itemName: '', description: '', functions: [] });
  }

  async function save() {
    if (busy || saving || !draft?.itemName.trim()) return;
    setSaving(true);
    setSaveError('');
    try {
      await onSave({ ...draft, itemName: draft.itemName.trim() });
      closeEditor();
    } catch (error) {
      setSaveError(error instanceof Error ? error.message : '保存失败');
    } finally {
      setSaving(false);
    }
  }

  function renderEditor(item: ItemDefinition, editorId: string, isNew = false) {
    return (
      <div className="item-def-editor" id={editorId}>
        <Field label="相关项名称">
          <input className="form-input" aria-label="相关项名称" value={item.itemName} disabled={saving} autoFocus={isNew}
            onChange={event => setDraft({ ...item, itemName: event.target.value })} />
        </Field>
        <Field label="描述">
          <textarea className="form-textarea" aria-label="相关项描述" rows={3} value={item.description} disabled={saving}
            onChange={event => setDraft({ ...item, description: event.target.value })} />
        </Field>
        {item.functions.map((fn, index) => (
          <Field key={fn.functionId} label={'子功能 ' + (index + 1)}>
            <input className="form-input" aria-label={'子功能名称 ' + (index + 1)} value={fn.functionName} disabled={saving}
              onChange={event => setDraft({ ...item, functions: item.functions.map((value, i) => i === index ? { ...value, functionName: event.target.value } : value) })} />
            <textarea className="form-textarea" aria-label={'子功能描述 ' + (index + 1)} rows={2} value={fn.description} disabled={saving}
              onChange={event => setDraft({ ...item, functions: item.functions.map((value, i) => i === index ? { ...value, description: event.target.value } : value) })} />
          </Field>
        ))}
        {saveError && <p role="alert">{saveError}</p>}
        <div className="asset-review-actions">
          <button type="button" className="btn-export btn-export--secondary" disabled={saving} onClick={closeEditor}>取消</button>
          <button type="button" className="btn-export" disabled={busy || saving || !item.itemName.trim()} onClick={() => void save()}>
            {isNew ? '新增相关项' : '保存修改'}
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="result-list">
      {structuredDocxJson != null && (
        <div className="result-card">
          <div className="result-card-header">
            <span className="result-card-title"><FileJson size={17} /> 结构化 JSON</span>
            <span className="result-card-badge badge-asset">{filename || 'document'}</span>
          </div>
          <pre className="structured-json-block">{truncate(JSON.stringify(structuredDocxJson, null, 2), 5000)}</pre>
        </div>
      )}
      <div className="item-def-list">
        <div className="item-def-list-header">
          <span className="item-def-list-title">相关项列表</span>
          <span className="item-def-list-count">{items.length} 个相关项</span>
        </div>
        {items.map((item, index) => {
          const activeDraft = draft?.itemId === item.itemId ? draft : null;
          const expanded = Boolean(activeDraft && !collapsed);
          const editorId = `item-definition-editor-${index}`;
          return (
            <div className="item-def-card item-def-interactive-card" key={item.itemId}>
              <button className="item-def-card-toggle item-def-card-heading" type="button"
                aria-expanded={expanded} aria-controls={expanded ? editorId : undefined}
                aria-label={`${expanded ? '收起' : '展开'} ${item.itemName}`}
                disabled={busy || saving || Boolean(draft && !activeDraft)} onClick={() => toggleEditor(item)}>
                <span className="item-def-card-header">
                  <span className="item-def-card-id">{item.itemId}</span>
                  <span className="item-def-card-name">{activeDraft?.itemName || item.itemName}</span>
                  {expanded ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
                </span>
              </button>
              {expanded && activeDraft && renderEditor(activeDraft, editorId)}
            </div>
          );
        })}
        <div className="item-def-card item-def-interactive-card item-def-add-card">
          <button type="button" className="item-def-card-toggle item-def-card-heading"
            aria-expanded={Boolean(newDraft && !collapsed)}
            aria-controls={newDraft && !collapsed ? 'item-definition-new-editor' : undefined}
            disabled={busy || saving || Boolean(draft && !newDraft)} onClick={addItem}>
            <span className="item-def-add-label"><Plus size={16} /> 新增相关项</span>
            {newDraft && !collapsed ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
          </button>
          {newDraft && !collapsed && renderEditor(newDraft, 'item-definition-new-editor', true)}
        </div>
      </div>
      {itemDefinition && (
        <details className="item-def-summary" open>
          <summary className="item-def-summary-header">
            <span>系统描述摘要</span>
            <span className="item-def-summary-hint">自动填入步骤2</span>
          </summary>
          <div className="item-def-summary-text">{truncate(itemDefinition, 3000)}</div>
        </details>
      )}
    </div>
  );
}

function assetNeedsDamageScenarios(asset: Asset) {
  return !asset.damageScenarios?.length && (
    asset.securityProperties?.confidentiality === true ||
    asset.securityProperties?.integrity === true ||
    asset.securityProperties?.availability === true
  );
}

function DamageScenarioResults({ assets }: { assets: Asset[] }) {
  const analyzed = assets.filter(asset => asset.damageScenarios?.length);
  if (!analyzed.length) return <Placeholder icon={<Activity size={48} />} text="暂无损害场景。请确认资产及其安全属性后生成。" />;
  return <div className="result-list">
    {analyzed.map(asset => (
      <article className="result-card" key={asset.assetId}>
        <div className="result-card-header">
          <div className="result-card-title-row">
            <span className="result-card-id-tag">{asset.assetId}</span>
            <span className="result-card-title">{asset.assetName}</span>
          </div>
        </div>
        <div className="damage-scenarios">
          <div className="damage-scenarios-title">损害场景 ({asset.damageScenarios.length})</div>
          {asset.damageScenarios.map((scenario) => (
            <div className="damage-scenario-item" key={scenario.scenarioId || scenario.scenarioName}>
              <div className="damage-scenario-header">
                <span className="damage-scenario-id">{scenario.scenarioId || '-'}</span>
                <span className="damage-scenario-name">{scenario.scenarioName}</span>
                <SeverityBadge value={scenario.damageImpactLevel || scenario.severity} />
                <span className="result-card-badge badge-stride">{scenario.affectedProperty}</span>
              </div>
              <div className="damage-scenario-desc">{scenario.description}</div>
              {(scenario.safetyScore !== undefined || scenario.safety !== undefined) && (
                <div className="sfop-scores">
                  <span className="sfop-score sfop-s" title={scenario.safetyRationale || ''}>S: {scenario.safetyScore ?? scenario.safety ?? '-'}</span>
                  <span className="sfop-score sfop-f" title={scenario.financialRationale || ''}>F: {scenario.financialScore ?? scenario.financial ?? '-'}</span>
                  <span className="sfop-score sfop-o" title={scenario.operationalRationale || ''}>O: {scenario.operationalScore ?? scenario.operational ?? '-'}</span>
                  <span className="sfop-score sfop-p" title={scenario.privacyRationale || ''}>P: {scenario.privacyScore ?? scenario.privacy ?? '-'}</span>
                  {scenario.damageImpactTotal !== undefined && (
                    <span className={`sfop-total sfop-total--${(scenario.damageImpactLevel || '').toLowerCase()}`}>
                      = {scenario.damageImpactTotal} [{scenario.damageImpactLevelLabel || scenario.damageImpactLevel}]
                    </span>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
      </article>
    ))}
  </div>;
}

function InlineAssetText({ label, value, className = '', multiline, required, disabled, onSave }: {
  label: string;
  value: string;
  className?: string;
  multiline?: boolean;
  required?: boolean;
  disabled: boolean;
  onSave: (value: string) => Promise<boolean>;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const submitting = useRef(false);

  async function commit() {
    if (draft === null || submitting.current || disabled) return;
    const next = draft.trim();
    if ((required && !next) || next === value) {
      setDraft(null);
      return;
    }
    submitting.current = true;
    try {
      if (await onSave(next)) setDraft(null);
    } finally {
      submitting.current = false;
    }
  }

  if (draft === null) {
    const startEdit = () => setDraft(value ?? '');
    return <button className={`asset-inline-text ${className}`} type="button" disabled={disabled}
      aria-label={`${label}：${value || '未填写'}`} title="双击修改"
      onDoubleClick={startEdit} onClick={event => { if (event.detail === 0) startEdit(); }}>
      {value || '—'}
    </button>;
  }

  const input = {
    'aria-label': label,
    value: draft,
    readOnly: disabled,
    onFocus: (event: React.FocusEvent<HTMLInputElement | HTMLTextAreaElement>) => event.currentTarget.select(),
    onChange: (event: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => setDraft(event.target.value),
    onBlur: () => void commit(),
    onKeyDown: (event: React.KeyboardEvent<HTMLInputElement | HTMLTextAreaElement>) => {
      if (event.nativeEvent.isComposing) return;
      if (event.key === 'Escape') {
        event.preventDefault();
        setDraft(null);
      } else if (event.key === 'Enter' && (!multiline || !event.shiftKey)) {
        event.preventDefault();
        void commit();
      }
    },
  };
  return multiline
    ? <textarea autoFocus className="form-textarea asset-inline-input" rows={3} {...input} />
    : <input autoFocus className="form-input asset-inline-input" {...input} />;
}

function AssetResults({ assets, editingDisabled, draft, onEdit, actions }: {
  assets: Asset[];
  editingDisabled: boolean;
  draft: boolean;
  onEdit: (index: number, fields: Partial<Asset>) => Promise<boolean>;
  actions: ReactNode;
}) {
  if (!assets.length) return <Placeholder icon={<Shield size={62} />} text="点击「解析资产」开始识别。" />;
  return (
    <>
      <SummaryBar items={[['资产总数', assets.length], ['资产类型', new Set(assets.map((asset) => asset.assetType)).size]]} />
      <div className="result-list">
        {assets.map((asset, index) => (
          <div className="result-card" key={asset.assetId || asset.assetName}>
            <div className="result-card-header asset-result-header">
              <div className="result-card-title-row">
                <span className="result-card-id-tag">{asset.assetId || '-'}</span>
                <InlineAssetText className="result-card-title" label="资产名称" value={asset.assetName} required disabled={editingDisabled}
                  onSave={assetName => onEdit(index, { assetName })} />
              </div>
              <div className="asset-result-type">
                <InlineAssetText className="result-card-badge badge-asset" label="资产类型" value={asset.assetType} required disabled={editingDisabled}
                  onSave={assetType => onEdit(index, { assetType })} />
              </div>
            </div>
            <div className="result-card-desc">
              <InlineAssetText label="资产描述" value={asset.description} multiline disabled={editingDisabled}
                onSave={description => onEdit(index, { description })} />
            </div>
            <div className="result-card-meta"><strong>保护价值：</strong>
              <InlineAssetText label="保护价值" value={asset.valueRationale} multiline disabled={editingDisabled}
                onSave={valueRationale => onEdit(index, { valueRationale })} />
            </div>
            <AssetCiaProperties asset={asset} disabled={editingDisabled} onToggle={(property, enabled) => {
              void onEdit(index, { securityProperties: { ...asset.securityProperties, [property]: enabled } });
            }} />
          </div>
        ))}
      </div>
      {!draft && actions}
    </>
  );
}

function ThreatResults({ threats, actions }: { threats: Threat[]; actions: ReactNode }) {
  if (!threats.length) return <Placeholder icon={<AlertTriangle size={62} />} text="完成资产识别后，AI 将使用 STRIDE 模型进行威胁分析。" />;
  return (
    <>
      <SummaryBar items={[['威胁总数', threats.length], ['STRIDE 类别', new Set(threats.map((threat) => threat.strideCategory)).size]]} />
      <div className="result-list">
        {threats.map((threat) => (
          <div className="result-card" key={threat.threatId}>
            <div className="result-card-header">
              <span className="result-card-id-tag">{threat.threatId}</span>
              <span className="result-card-title">{threat.threatName}</span>
              <div className="badge-row">
                <span className="result-card-badge badge-stride">{threat.strideCategory}</span>
                <SeverityBadge value={threat.threatSeverity} />
              </div>
            </div>
            <div className="result-card-desc">{threat.description}</div>
            <div className="result-card-meta"><strong>目标资产：</strong>{threat.targetAsset}{threat.targetAssetName ? ` (${threat.targetAssetName})` : ''}</div>
            <div className="result-card-meta"><strong>关联损害场景：</strong><span className="id-reference">{threat.relatedDamageScenarioId || threat.damageScenario || '-'}</span></div>
            <div className="result-card-meta"><strong>受影响属性：</strong>{threat.affectedSecurityProperty}</div>
          </div>
        ))}
      </div>
      {actions}
    </>
  );
}

function AttackPathResults({ attackPaths, actions }: { attackPaths: AttackPath[]; actions: ReactNode }) {
  if (!attackPaths.length) return <Placeholder icon={<Map size={62} />} text="完成威胁分析后，AI 将构建从攻击入口到目标资产的攻击链。" />;
  return (
    <>
      <SummaryBar items={[['攻击路径', attackPaths.length]]} />
      <div className="result-list">
        {attackPaths.map((path) => (
          <div className="result-card" key={path.attackPathId}>
            <div className="result-card-header">
              <span className="result-card-id-tag">{path.attackPathId}</span>
              <span className="result-card-title">{path.attackPathName}</span>
              <div className="badge-row">
                <span className="result-card-badge badge-feasibility">可行性: {path.attackFeasibility}</span>
                <SeverityBadge value={path.impactLevel} labelPrefix="影响: " />
                {path.securityRiskLevel && <span className={`result-card-badge badge-sl-${path.securityRiskLevel}`}>SL-{path.securityRiskLevel}</span>}
              </div>
            </div>
            <div className="risk-score-grid">
              <span>IL: {path.impactLevelScore || '-'} [{path.impactLevelLabel || path.impactLevel}]</span>
              <span>AL: {path.attackFeasibilityLevel || '-'} [{path.attackFeasibilityLabel || path.attackFeasibility}]</span>
              <span>SL: {path.treatmentDecisionLevel || path.securityRiskLevel || '-'} [{path.recommendedTreatmentLabel || path.recommendedTreatmentDecision || '-'}]</span>
            </div>
            {/* 5-dimension feasibility score grid */}
            {path.attackFeasibilityDimensions && Object.keys(path.attackFeasibilityDimensions).length > 0 && (
              <div className="feasibility-grid">
                {Object.entries(path.attackFeasibilityDimensions).map(([dim, info]) => (
                  <div className="feasibility-dim" key={dim} title={info.rationale || ''}>
                    <span className="feasibility-dim-label">{dim}</span>
                    <span className="feasibility-dim-score">{info.score}</span>
                    <span className="feasibility-dim-desc">{info.label}</span>
                  </div>
                ))}
                {path.attackFeasibilityTotal !== undefined && (
                  <div className="feasibility-total">
                    TOTAL = {path.attackFeasibilityTotal} → AL: {path.attackFeasibilityLabel || path.attackFeasibility}
                  </div>
                )}
              </div>
            )}
            {/* Legacy single-score display */}
            {!path.attackFeasibilityDimensions && (path.et !== undefined || path.attackFeasibilityScore !== undefined) && (
              <div className="feasibility-grid feasibility-grid--inline">
                {path.et !== undefined && <span className="feasibility-dim" title={path.etRationale || ''}>ET: {path.et}</span>}
                {path.exp !== undefined && <span className="feasibility-dim" title={path.expRationale || ''}>EXP: {path.exp}</span>}
                {path.kn !== undefined && <span className="feasibility-dim" title={path.knRationale || ''}>KN: {path.kn}</span>}
                {path.wo !== undefined && <span className="feasibility-dim" title={path.woRationale || ''}>WO: {path.wo}</span>}
                {path.eq !== undefined && <span className="feasibility-dim" title={path.eqRationale || ''}>EQ: {path.eq}</span>}
                <span className="feasibility-total">Total: {path.attackFeasibilityScore || '-'}</span>
              </div>
            )}
            {path.riskMeaning && <div className="result-card-meta"><strong>风险含义：</strong>{path.riskMeaning}</div>}
            <div className="result-card-meta"><strong>攻击入口：</strong>{path.entryPoint}</div>
            <div className="result-card-meta"><strong>关联威胁：</strong>{path.relatedThreats.join(', ') || '-'}</div>
            {path.relatedDamageScenarioId && <div className="result-card-meta"><strong>关联损害场景：</strong><span className="id-reference">{path.relatedDamageScenarioId}</span></div>}
            <div className="attack-steps">
              {path.attackSteps.map((step, index) => (
                <div className="attack-step" key={`${path.attackPathId}-${index}`}>
                  <span className="attack-step-num">{index + 1}</span>
                  <span>{step}</span>
                </div>
              ))}
            </div>
            {path.consequence && <div className="result-card-meta"><strong>后果：</strong>{path.consequence}</div>}
            <div className="result-card-meta"><strong>所需能力：</strong>{path.requiredCapability}</div>
          </div>
        ))}
      </div>
      {actions}
    </>
  );
}

function RiskTreatmentResults({ riskTreatments, actions }: { riskTreatments: RiskTreatment[]; actions: ReactNode }) {
  if (!riskTreatments.length) return <Placeholder icon={<ShieldCheck size={62} />} text="完成攻击路径分析后，AI 将制定风险处置措施。" />;
  return (
    <>
      <SummaryBar items={[['处置方案', riskTreatments.length]]} />
      <div className="result-list">
        {riskTreatments.map((treatment) => (
          <div className="result-card" key={treatment.treatmentId}>
            <div className="result-card-header">
              <span className="result-card-title">{treatment.treatmentId} - {treatment.controlName}</span>
              <div className="badge-row">
                <span className={`result-card-badge badge-decision-${treatment.treatmentDecision.toLowerCase()}`}>{treatment.treatmentDecision}</span>
                {treatment.treatmentDecisionLabel && <span className="result-card-badge badge-control">{treatment.treatmentDecisionLabel}</span>}
                {treatment.securityRiskLevel && <span className={`result-card-badge badge-sl-${treatment.securityRiskLevel}`}>SL-{treatment.securityRiskLevel}</span>}
                <span className="result-card-badge badge-control">{treatment.controlType}</span>
              </div>
            </div>
            <div className="result-card-desc">{treatment.controlDescription}</div>
            <div className="result-card-meta"><strong>关联攻击路径：</strong>{treatment.relatedAttackPath}</div>
            {treatment.relatedDamageScenarioId && <div className="result-card-meta">
              <strong>关联损害场景：</strong>{treatment.relatedDamageScenarioId}
            </div>}
            {treatment.impactLevelScore != null && treatment.attackFeasibilityLevel != null && <div className="result-card-meta">
              <strong>评分依据：</strong>影响等级 IL-{treatment.impactLevelScore} · 可行性等级 AL-{treatment.attackFeasibilityLevel}
              {treatment.damageImpactTotal != null && <> · S/F/O/P 总分 {treatment.damageImpactTotal}</>}
            </div>}
            {treatment.relatedThreatId && <div className="result-card-meta"><strong>关联威胁：</strong><span className="id-reference">{treatment.relatedThreatId}</span></div>}
            {treatment.treatmentDecisionRationale && <div className="result-card-meta"><strong>处置依据：</strong>{treatment.treatmentDecisionRationale}</div>}
            <div className="result-card-meta"><strong>实施优先级：</strong>{treatment.implementationPriority} | <strong>残余风险：</strong>{treatment.residualRisk}</div>
            <div className="result-card-meta"><strong>验证方法：</strong>{treatment.verificationMethod}</div>

            {/* Cybersecurity Goal & Claim section */}
            {treatment.cybersecurityGoalId && (
              <div className="cybersecurity-section">
                {treatment.cybersecurityGoalId !== '/' ? (
                  <>
                    <div className="cs-section-title">🔒 网络安全目标与声明</div>
                    <div className="cs-goal">
                      <span className="id-reference">{treatment.cybersecurityGoalId}</span>
                      <span className="cs-text">{treatment.cybersecurityGoal || '-'}</span>
                    </div>
                    {treatment.cybersecurityRequirement && treatment.cybersecurityRequirement !== '/' && (
                      <div className="cs-requirement">
                        <strong>网络安全需求：</strong>
                        <span className="cs-text">{treatment.cybersecurityRequirement}</span>
                      </div>
                    )}
                    <div className="cs-claim">
                      <span className="id-reference">{treatment.cybersecurityClaimId || '-'}</span>
                      <span className="cs-text">{treatment.cybersecurityClaim || '-'}</span>
                    </div>
                  </>
                ) : (
                  <div className="cs-section-title cs-section-title--retain">🔒 保留风险 — 不设网络安全目标/声明</div>
                )}
              </div>
            )}
          </div>
        ))}
      </div>
      {actions}
    </>
  );
}

function SummaryBar({ items }: { items: Array<[string, number]> }) {
  return (
    <div className="summary-bar">
      {items.map(([label, value], index) => (
        <div className="summary-fragment" key={label}>
          {index > 0 && <div className="summary-divider" />}
          <div className="summary-item">
            <span className="summary-value">{value}</span>
            <span className="summary-label">{label}</span>
          </div>
        </div>
      ))}
    </div>
  );
}

function ExportBar({ jsonKey, onExportReport, onCopy, exportDisabled }: {
  jsonKey: JsonKey;
  onExportReport: () => Promise<void>;
  onCopy: (key: JsonKey) => void;
  exportDisabled: boolean;
}) {
  return (
    <div className="export-bar">
      <button className="btn-export" type="button" disabled={exportDisabled} onClick={() => void onExportReport()}>
        <Download size={16} /> 导出报告
      </button>
      <button className="btn-export btn-export--secondary" type="button" onClick={() => onCopy(jsonKey)}>
        <Copy size={16} /> 复制 JSON
      </button>
    </div>
  );
}

function SeverityBadge({ value, labelPrefix = '' }: { value: string; labelPrefix?: string }) {
  return <span className={`result-card-badge badge-severity-${(value || 'Medium').toLowerCase()}`}>{labelPrefix}{value || 'Medium'}</span>;
}

function Placeholder({ icon, text }: { icon: ReactNode; text: string }) {
  return (
    <div className="placeholder-block">
      <span className="placeholder-icon">{icon}</span>
      <p>{text}</p>
    </div>
  );
}

function formatFileSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function truncate(value: string, limit: number) {
  if (value.length <= limit) return value;
  return `${value.slice(0, limit)}\n... 内容已截断`;
}
