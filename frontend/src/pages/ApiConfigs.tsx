import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Check, Eye, EyeOff, Loader2, Pencil, PlugZap, Plus, Save, Settings as SettingsIcon,
  Shield, Trash2, X, Server, Database, Copy, Search, Link2,
} from 'lucide-react';
import { taraApi, type ApiProfileInput } from '../api/taraApi';
import type { ApiConfig, ApiProvider, ProviderSpec, SavedConfig } from '../types/tara';
import { compactKeyMask, profileTestId, profileTestPayload, targetFingerprint, type ApiTestTarget, type ProfileConnection } from './apiConfigUtils';

const FALLBACK_PROVIDERS: ProviderSpec[] = [
  { name: 'anthropic', label: 'Anthropic (Claude)', defaultModel: 'claude-sonnet-4-6', defaultBaseUrl: 'https://api.anthropic.com', requiresKey: true, allowsCustomBaseUrl: true, apiStyle: 'anthropic' },
  { name: 'openai', label: 'OpenAI / 兼容服务', defaultModel: 'gpt-4o', defaultBaseUrl: 'https://api.openai.com/v1', requiresKey: true, allowsCustomBaseUrl: true, apiStyle: 'openai' },
  { name: 'deepseek', label: 'DeepSeek', defaultModel: 'deepseek-flash', defaultBaseUrl: 'https://api.deepseek.com', requiresKey: true, allowsCustomBaseUrl: true, apiStyle: 'openai' },
  { name: 'local', label: '本地模型 (Ollama / LM Studio / vLLM)', defaultModel: 'llama3', defaultBaseUrl: 'http://localhost:11434/v1', requiresKey: false, allowsCustomBaseUrl: true, apiStyle: 'openai' },
];

const LABELS: Record<string, string> = {
  auto: '自动识别', anthropic: 'Anthropic', openai: 'OpenAI / 兼容', deepseek: 'DeepSeek', local: '本地模型',
};

type Editor = {
  name: string;
  originalName?: string;
  source?: 'profile' | 'env';
  provider: ApiProvider;
  apiKey: string;
  model: string;
  baseUrl: string;
  storedMask: string;
  retainKey: boolean;
  previousProvider?: string;
  previousBaseUrl?: string;
};

const blankEditor = (): Editor => ({
  name: '', provider: 'auto', apiKey: '', model: '', baseUrl: '', storedMask: '', retainKey: false,
});

function detectProvider(key: string): Exclude<ApiProvider, 'auto'> | null {
  const trimmed = key.trim();
  if (trimmed.startsWith('sk-ant-')) return 'anthropic';
  if (trimmed.startsWith('sk-proj-')) return 'openai';
  return null;
}

function editFrom(config: Partial<ApiConfig> | SavedConfig, name?: string): Editor {
  return {
    name: name ?? config.name ?? '环境默认配置',
    originalName: name,
    source: name ? 'profile' : 'env',
    provider: (config.provider || 'auto') as ApiProvider,
    apiKey: '',
    model: config.model || '',
    baseUrl: config.base_url || '',
    storedMask: config.api_key || '',
    retainKey: Boolean(config.hasStoredKey ?? config.api_key),
    previousProvider: config.provider,
    previousBaseUrl: config.base_url || '',
  };
}

export default function ApiConfigs() {
  const [providers, setProviders] = useState(FALLBACK_PROVIDERS);
  const [configs, setConfigs] = useState<SavedConfig[]>([]);
  const [current, setCurrent] = useState<Partial<ApiConfig>>({});
  const [editor, setEditor] = useState<Editor>(blankEditor);
  const [editorOpen, setEditorOpen] = useState(false);
  const [editorError, setEditorError] = useState('');
  const dialogRef = useRef<HTMLDialogElement>(null);
  const [showApiKey, setShowApiKey] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<'save' | 'test' | 'profile-test' | 'switch' | 'delete' | null>(null);
  const [search, setSearch] = useState('');
  const [checks, setChecks] = useState<Record<string, ProfileConnection>>({});
  const [hiddenKeys, setHiddenKeys] = useState<Record<string, boolean>>({});
  const [editorCopyFeedback, setEditorCopyFeedback] = useState('');
  const [testResult, setTestResult] = useState<{ ok: boolean; message: string } | null>(null);
  const [error, setError] = useState('');
  const [toast, setToast] = useState('');

  const visibleConfigs = useMemo(() => {
    const query = search.trim().toLowerCase();
    return query ? configs.filter(cfg =>
      [cfg.name, cfg.provider, LABELS[cfg.provider], cfg.model, cfg.base_url]
        .some(value => (value || '').toLowerCase().includes(query))
    ) : configs;
  }, [configs, search]);

  const providerMap = useMemo(() => Object.fromEntries(providers.map(p => [p.name, p])) as Record<string, ProviderSpec>, [providers]);
  const effectiveProvider = editor.provider === 'auto' ? detectProvider(editor.apiKey) : editor.provider;
  const spec = effectiveProvider ? providerMap[effectiveProvider] : undefined;
  const endpointChanged = editor.previousProvider !== effectiveProvider || editor.previousBaseUrl !== editor.baseUrl.trim();
  const canRetainKey = editor.retainKey && Boolean(editor.storedMask) && !endpointChanged;
  const keepKey = !editor.apiKey.trim() && canRetainKey;
  const validProvider = Boolean(effectiveProvider);
  const validKey = Boolean(editor.apiKey.trim()) || keepKey || spec?.requiresKey === false;
  const validName = editor.name.trim().length > 0 && editor.name.trim().length <= 80 && !['.', '..'].includes(editor.name.trim()) &&
    !editor.name.includes('/') && !editor.name.includes(String.fromCharCode(92)) && !configs.some(cfg => cfg.name === editor.name.trim() && cfg.name !== editor.originalName);
  const canSave = !loading && !busy && validProvider && validKey && validName;
  const canTest = !loading && !busy && validProvider && validKey;

  function patchEditor(update: Partial<Editor>) {
    setEditor(prev => ({ ...prev, ...update }));
    setTestResult(null);
    setEditorCopyFeedback('');
  }

  function openEditor(next: Editor) {
    setEditor(next);
    setShowApiKey(false);
    setTestResult(null);
    setEditorError('');
    setEditorCopyFeedback('');
    setEditorOpen(true);
  }

  function closeEditor() {
    setEditorOpen(false);
    setEditor(blankEditor());
    setShowApiKey(false);
    setTestResult(null);
    setEditorError('');
    setEditorCopyFeedback('');
  }

  async function reload() {
    const result = await taraApi.listConfigs();
    setConfigs(result.saved || []);
    setCurrent(result.current || {});
  }

  useEffect(() => {
    if (!editorOpen) return;
    const dialog = dialogRef.current;
    if (dialog && !dialog.open) dialog.showModal();
    return () => {
      if (dialog?.open) dialog.close();
    };
  }, [editorOpen]);

  useEffect(() => {
    taraApi.listProviders().then(res => {
      if (res.providers?.length) setProviders(res.providers);
    }).catch(() => {});
    reload().catch(err => setError(err instanceof Error ? err.message : '读取配置失败'))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(''), 2600);
    return () => window.clearTimeout(timer);
  }, [toast]);

  function getCheck(target: ApiTestTarget, name?: string) {
    const check = checks[profileTestId(name)];
    return check?.fingerprint === targetFingerprint(target) ? check : undefined;
  }

  function forgetCheck(name: string) {
    setChecks(prev => {
      const next = { ...prev };
      delete next[profileTestId(name)];
      return next;
    });
    setHiddenKeys(prev => {
      const next = { ...prev };
      delete next[profileTestId(name)];
      return next;
    });
  }

  async function testProfile(target: ApiTestTarget, name?: string) {
    if (busy || loading || !target.provider) return;
    const id = profileTestId(name);
    const fingerprint = targetFingerprint(target);
    setBusy('profile-test');
    setChecks(prev => ({ ...prev, [id]: { fingerprint, state: 'testing' } }));
    try {
      const result = await taraApi.testConfig(profileTestPayload(target, name));
      setChecks(prev => ({ ...prev, [id]: { fingerprint, state: 'success', latencyMs: result.latencyMs } }));
      setToast(`${name || '当前服务'}：连接成功 · ${result.latencyMs} ms`);
    } catch (err) {
      const message = err instanceof Error ? err.message : '连接失败';
      setChecks(prev => ({ ...prev, [id]: { fingerprint, state: 'error', message } }));
      setToast(`${name || '当前服务'}：连接失败`);
    } finally { setBusy(null); }
  }

  async function copyText(value: string, inEditor = false) {
    if (!value) return;
    try {
      let copied = false;
      if (navigator.clipboard?.writeText) {
        try { await navigator.clipboard.writeText(value); copied = true; } catch { /* fall back on HTTP */ }
      }
      if (!copied) {
        const previousFocus = document.activeElement as HTMLElement | null;
        const field = document.createElement('textarea');
        field.value = value;
        field.readOnly = true;
        field.style.position = 'fixed';
        field.style.opacity = '0';
        field.style.pointerEvents = 'none';
        (dialogRef.current?.open ? dialogRef.current : document.body).appendChild(field);
        try {
          field.select();
          copied = document.execCommand('copy');
        } finally {
          field.remove();
          previousFocus?.focus();
        }
      }
      if (!copied) throw new Error('Clipboard unavailable');
      if (inEditor) setEditorCopyFeedback('已复制');
      else setToast('已复制脱敏 Key');
    } catch {
      if (inEditor) setEditorCopyFeedback('复制失败');
      else setToast('复制失败，请检查剪贴板权限');
    }
  }

  const payload = (): ApiProfileInput => ({
    name: editor.name.trim(),
    original_name: editor.originalName,
    provider: effectiveProvider || 'auto',
    api_key: editor.apiKey.trim(),
    model: editor.model.trim() || undefined,
    base_url: editor.baseUrl.trim() || undefined,
    keep_key: keepKey,
    use_env_key: keepKey && editor.source === 'env',
  });

  async function saveSettings() {
    if (!canSave) return;
    setBusy('save');
    setEditorError('');
    let saved = false;
    try {
      const result = await taraApi.setConfig(payload());
      saved = true;
      forgetCheck(result.entry.name);
      if (editor.originalName && editor.originalName !== result.entry.name) forgetCheck(editor.originalName);
      closeEditor();
      setToast(`已保存并启用：${result.entry.name}`);
      await reload();
    } catch (err) {
      const message = err instanceof Error ? err.message : '保存配置失败';
      if (saved) setError(message);
      else setEditorError(message);
    } finally { setBusy(null); }
  }

  async function testConnection() {
    if (!canTest) return;
    setBusy('test');
    setEditorError('');
    setTestResult(null);
    try {
      const result = await taraApi.testConfig(payload());
      setTestResult({ ok: true, message: `连接成功 · ${result.model} · ${result.latencyMs} ms` });
    } catch (err) {
      setTestResult({ ok: false, message: err instanceof Error ? err.message : '连接失败' });
    } finally { setBusy(null); }
  }

  async function activate(name: string) {
    if (busy) return;
    setBusy('switch');
    setError('');
    try {
      await taraApi.activateConfig(name);
      setToast(`已启用：${name}`);
      await reload();
    } catch (err) {
      setError(err instanceof Error ? err.message : '切换失败');
    } finally { setBusy(null); }
  }

  async function remove(name: string) {
    if (busy || configs.some(cfg => cfg.name === name && cfg.active) || !window.confirm(`确定删除配置「${name}」？此操作会从 .env 中移除该配置。`)) return;
    setBusy('delete');
    setError('');
    try {
      await taraApi.deleteSavedConfig(name);
      forgetCheck(name);
      await reload();
      setToast(`已删除：${name}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : '删除失败');
    } finally { setBusy(null); }
  }

  const activeProfile = configs.find(cfg => cfg.active);
  const activeName = activeProfile?.name;
  const currentTarget = activeProfile || current;
  const currentCheck = getCheck(currentTarget, activeName);
  const connectionStatus = loading ? 'loading' : !currentTarget.provider ? 'unconfigured' : currentCheck?.state || 'unknown';
  const connectionLabel = connectionStatus === 'success' ? '已连接' : connectionStatus === 'error' ? '连接失败' :
    connectionStatus === 'testing' ? '测试中' : connectionStatus === 'loading' ? '加载中' :
    connectionStatus === 'unconfigured' ? '未配置' : '未测试';
  const connectionAddress = currentTarget.base_url || (currentTarget.provider ? providerMap[currentTarget.provider]?.defaultBaseUrl : '') || '—';
  const editorTitle = editor.originalName ? '编辑 API 配置' : editor.source === 'env' ? '保存环境默认配置' : '新建 API 配置';

  return (
    <div className="page-shell api-config-shell">
      <header className="page-header">
        <div className="page-header-left">
          <h1 className="page-title">API 配置</h1>
        </div>
        <div className="page-header-right">
          <button type="button" className="btn-export" onClick={() => openEditor(blankEditor())} disabled={!!busy || loading}><Plus size={16} /> 新建配置</button>
        </div>
      </header>

      <main className="page-body api-config-page">
        {error && (
          <div className="inline-alert" role="alert">
            <span>{error}</span><button type="button" onClick={() => setError('')} aria-label="关闭提示">×</button>
          </div>
        )}
        <div className="api-config-summary">
          <div className="api-config-summary-icon"><Server size={22} /></div>
          <div className="api-config-summary-copy">
            <span className="api-config-eyebrow">当前模型服务</span>
            <strong>{loading ? '正在读取配置…' : activeName || (currentTarget.provider ? '环境默认配置' : '尚未配置模型')}</strong>
            <span>{currentTarget.provider ? `${LABELS[currentTarget.provider] || currentTarget.provider} · ${currentTarget.model || '默认模型'}` : '尚未启用配置'}</span>
          </div>
          <div className="api-summary-controls">
            <div className="api-summary-connection">
              <div className="api-connection-status" role="status" title={currentCheck?.message || (currentCheck?.state === 'success' ? '最近一次连接测试成功' : undefined)}>
                <span className={`api-connection-dot api-connection-dot--${connectionStatus}`} />
                <span>{connectionLabel}</span>
                {currentCheck?.state === 'success' && <span className="api-latency">{currentCheck.latencyMs} ms</span>}
              </div>
              <div className="api-summary-address" title={connectionAddress}><Link2 size={13} /><span>{connectionAddress}</span></div>
            </div>
            {!activeName && current.provider && <button type="button" className="btn-export btn-export--secondary btn-export--small" disabled={!!busy || loading} onClick={() => openEditor(editFrom(current))}><Save size={14} /> 保存环境配置</button>}
          </div>
        </div>

        <section className="api-config-list-panel" aria-labelledby="api-profile-list-title">
          <div className="api-config-list-header">
            <h2 className="dash-section-title" id="api-profile-list-title">配置列表 <span className="api-config-count">{search.trim() ? `${visibleConfigs.length}/${configs.length}` : configs.length}</span></h2>
            <label className="api-config-search">
              <Search size={15} />
              <input type="search" aria-label="搜索配置" placeholder="搜索配置、模型或服务商" value={search} onChange={event => setSearch(event.target.value)} />
            </label>
          </div>
          {loading ? (
            <div className="api-config-empty"><Loader2 size={20} className="spinner-icon" /> 正在读取配置…</div>
          ) : configs.length === 0 ? (
            <div className="api-config-empty">
              <Database size={30} />
              <strong>暂无保存的配置</strong>
              <span>添加配置，随时在不同模型服务间切换。</span>
              <button type="button" className="btn-export btn-export--small" disabled={!!busy} onClick={() => openEditor(blankEditor())}><Plus size={14} /> 新建配置</button>
            </div>
          ) : visibleConfigs.length === 0 ? (
            <div className="api-config-empty"><Search size={26} /><strong>没有匹配的配置</strong><button className="api-text-button" type="button" onClick={() => setSearch('')}>清除搜索</button></div>
          ) : (
            <div className="api-config-table-scroll">
              <table className="api-config-table">
                <colgroup><col className="api-col-name" /><col className="api-col-provider" /><col className="api-col-model" /><col className="api-col-url" /><col className="api-col-key" /><col className="api-col-enabled" /><col className="api-col-actions" /></colgroup>
                <thead><tr><th scope="col">配置名称</th><th scope="col">服务商</th><th scope="col">模型</th><th scope="col">API 地址</th><th scope="col">API Key</th><th scope="col" className="api-enable-cell">启用</th><th scope="col">操作</th></tr></thead>
                <tbody>
                  {visibleConfigs.map(cfg => {
                    const check = getCheck(cfg, cfg.name);
                    const id = profileTestId(cfg.name);
                    const mask = compactKeyMask(cfg.api_key);
                    const hidden = Boolean(hiddenKeys[id]);
                    return (
                      <tr key={cfg.name} className={cfg.active ? 'api-config-row--active' : ''}>
                        <th scope="row"><div className="api-profile-name" title={cfg.name}>{cfg.name}</div></th>
                        <td><span className="api-profile-provider">{LABELS[cfg.provider] || cfg.provider}</span></td>
                        <td><div className="api-profile-model" title={cfg.model}>{cfg.model || '默认模型'}</div></td>
                        <td><div className="api-profile-url" title={cfg.base_url}>{cfg.base_url || '默认 API 地址'}</div></td>
                        <td>
                          {mask ? (
                            <div className="api-profile-key">
                              <code className="api-profile-key-mask">{hidden ? '••••••••' : mask}</code>
                              <button className="api-icon-button api-key-action" type="button" aria-label={hidden ? '显示脱敏 Key' : '隐藏脱敏 Key'} title={hidden ? '显示脱敏 Key' : '隐藏脱敏 Key'} aria-pressed={!hidden} onClick={() => setHiddenKeys(prev => ({ ...prev, [id]: !hidden }))}>{hidden ? <Eye size={14} /> : <EyeOff size={14} />}</button>
                              <button className="api-icon-button api-key-action" type="button" aria-label="复制脱敏 Key" title="复制脱敏 Key" onClick={() => copyText(mask)}><Copy size={14} /></button>
                            </div>
                          ) : <span className="api-empty-key">—</span>}
                        </td>
                        <td className="api-enable-cell">
                          <input className="api-enable-radio" type="radio" name="enabled-api-profile" checked={cfg.active} disabled={!!busy} onChange={() => activate(cfg.name)} aria-label={`启用 ${cfg.name}`} title={cfg.active ? '当前启用' : '设为当前配置'} />
                        </td>
                        <td>
                          <div className="api-profile-actions">
                            <button type="button" className="api-text-button api-row-test" disabled={!!busy} onClick={() => testProfile(cfg, cfg.name)} title="测试连接" aria-label={`测试 ${cfg.name}`}>{check?.state === 'testing' ? <Loader2 size={14} className="spinner-icon" /> : <PlugZap size={14} />}测试</button>
                            <button type="button" className="api-icon-button" disabled={!!busy} onClick={() => openEditor(editFrom(cfg, cfg.name))} title="编辑配置" aria-label={`编辑 ${cfg.name}`}><Pencil size={15} /></button>
                            <span className="api-delete-tooltip" title={cfg.active ? '无法删除正在使用的配置' : '删除配置'}>
                              <button type="button" className="api-icon-button api-delete-button" aria-label={cfg.active ? '无法删除正在使用的配置' : `删除 ${cfg.name}`} disabled={cfg.active || !!busy} onClick={() => remove(cfg.name)}><Trash2 size={15} /></button>
                            </span>
                          </div>
                          {check && <div className={`api-row-result api-row-result--${check.state}`} role="status" title={check.message}>{check.state === 'success' ? `已连接 · ${check.latencyMs} ms` : check.state === 'error' ? '连接失败' : '测试中…'}</div>}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </main>

      {editorOpen && (
        <dialog
          ref={dialogRef}
          className="api-config-dialog"
          aria-labelledby="api-config-dialog-title"
          onCancel={e => { e.preventDefault(); if (!busy) closeEditor(); }}
          onClick={e => { if (e.target === e.currentTarget && !busy) closeEditor(); }}
        >
          <div className="api-config-dialog-content">
            <div className="api-config-dialog-header">
              <div>
                <h2 id="api-config-dialog-title"><SettingsIcon size={18} /> {editorTitle}</h2>
                <p>{editor.originalName ? '修改此配置，保存后将启用新参数。' : '填写模型服务信息，保存到配置列表。'}</p>
              </div>
              <button type="button" className="modal-close" onClick={closeEditor} disabled={!!busy} aria-label="关闭配置表单"><X size={18} /></button>
            </div>
            <div className="settings-body api-config-dialog-body">
              {editorError && <div className="inline-alert" role="alert"><span>{editorError}</span><button type="button" onClick={() => setEditorError('')} aria-label="关闭提示">×</button></div>}
              <div className="form-group">
                <label className="form-label" htmlFor="api-profile-name">配置名称</label>
                <input id="api-profile-name" className="form-input" value={editor.name} onChange={e => patchEditor({ name: e.target.value })} placeholder="例如：公司网关 - DeepSeek" maxLength={80} disabled={!!busy || loading} />
                {editor.name.trim() && !validName && <div className="settings-hint settings-hint--warn">名称不可重复或包含斜线。</div>}
              </div>

              <div className="form-group">
                <label className="form-label">服务商</label>
                <div className="provider-tabs provider-tabs--compact">
                  <button type="button" className={`provider-tab provider-tab--small ${editor.provider === 'auto' ? 'provider-tab--active' : ''}`} onClick={() => patchEditor({ provider: 'auto' })} disabled={!!busy}>自动</button>
                  {providers.map(p => <button key={p.name} type="button" className={`provider-tab provider-tab--small ${editor.provider === p.name ? 'provider-tab--active' : ''}`} onClick={() => patchEditor({ provider: p.name })} disabled={!!busy}>{LABELS[p.name] || p.name}</button>)}
                </div>
                {editor.provider === 'auto' && <div className="form-caption">{effectiveProvider ? `已识别：${LABELS[effectiveProvider]}` : '第三方 OpenAI 兼容 API 请选择 OpenAI / 兼容；无法识别的密钥需手动选择。'}</div>}
              </div>

              <div className="form-group">
                <label className="form-label" htmlFor="api-profile-key">API Key</label>
                <div className="input-with-icon api-editor-key-input">
                  <input id="api-profile-key" className="form-input" type={showApiKey ? 'text' : 'password'} value={editor.apiKey} onChange={e => patchEditor({ apiKey: e.target.value })} placeholder={canRetainKey ? '已保存密钥，留空保留' : spec?.requiresKey === false ? '可留空（本地模型）' : '输入你的 API Key'} autoComplete="off" disabled={!!busy || loading} />
                  <button type="button" className="input-icon-btn" onClick={() => setShowApiKey(!showApiKey)} aria-label={showApiKey ? '隐藏输入的密钥' : '显示输入的密钥'}>{showApiKey ? <EyeOff size={16} /> : <Eye size={16} />}</button>
                  <button type="button" className="input-icon-btn api-editor-copy" title="复制已输入的 Key" aria-label="复制已输入的 Key" disabled={!editor.apiKey} onClick={() => copyText(editor.apiKey, true)}><Copy size={15} /></button>
                </div>
                {editorCopyFeedback && <div className="form-caption" role="status">{editorCopyFeedback}</div>}
                {editor.storedMask && <div className="form-caption"><Shield size={13} /> 已保存：{compactKeyMask(editor.storedMask)}</div>}
                {editor.storedMask && endpointChanged && !editor.apiKey.trim() && <div className="settings-hint settings-hint--warn">服务商或地址已更改，请重新输入该服务的 API Key。</div>}
                {editor.storedMask && !endpointChanged && spec?.requiresKey === false && <label className="api-retain-key"><input type="checkbox" checked={editor.retainKey} onChange={e => patchEditor({ retainKey: e.target.checked })} disabled={!!busy} /> 留空时保留已有密钥</label>}
              </div>

              <div className="form-group">
                <label className="form-label" htmlFor="api-profile-model">模型名称</label>
                <input id="api-profile-model" className="form-input" value={editor.model} onChange={e => patchEditor({ model: e.target.value })} placeholder={spec?.defaultModel || '请输入服务商提供的模型 ID'} disabled={!!busy || loading} />
              </div>

              <div className="form-group">
                <label className="form-label" htmlFor="api-profile-url">API 地址</label>
                <input id="api-profile-url" className="form-input" value={editor.baseUrl} onChange={e => patchEditor({ baseUrl: e.target.value })} placeholder={spec?.defaultBaseUrl || 'https://...'} disabled={!!busy || loading} />
                {spec && <div className="form-caption">留空使用默认地址 {spec.defaultBaseUrl}</div>}
              </div>

              {testResult && <div className={`connection-result ${testResult.ok ? 'connection-result--success' : 'connection-result--error'}`} role="status">{testResult.ok ? <Check size={16} /> : <X size={16} />}<span>{testResult.message}</span></div>}
              <div className="settings-actions api-config-form-actions">
                <button className="btn-export btn-export--secondary" type="button" onClick={testConnection} disabled={!canTest}>{busy === 'test' ? <Loader2 className="spinner-icon" size={16} /> : <PlugZap size={16} />} {busy === 'test' ? '测试中' : '测试连接'}</button>
                <button className="btn-export" type="button" onClick={saveSettings} disabled={!canSave}>{busy === 'save' ? <Loader2 className="spinner-icon" size={16} /> : <Save size={16} />} 保存并启用</button>
                <button className="btn-export btn-export--secondary" type="button" onClick={closeEditor} disabled={!!busy}><X size={16} /> 取消</button>
              </div>
              <div className="api-config-security-note"><Shield size={16} /><span>配置保存在服务器的 <code>.env</code> 文件中（非浏览器本地存储）。请勿提交该文件到 Git。测试连接不会修改当前启用的配置。</span></div>
            </div>
          </div>
        </dialog>
      )}
      {toast && <div className="toast toast--visible" role="status">{toast}</div>}
    </div>
  );
}
