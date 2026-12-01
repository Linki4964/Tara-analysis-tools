import { get } from '../api/client';
import { useState } from 'react';
import type { DrawShape } from './shapes';

export interface Connectivity {
  target: string | null;
  eligibleTargets: string[];
  isolated: string[];
  groups: string[][];
  invalidEdges: string[];
  candidates: { id: string; source: string; target: string; label: string; kind: string | null; evidence: string }[];
  nodes: { id: string; name: string; hint: string }[];
  roles: string[];
  valid: boolean;
}

const types = { communication: '通信', diagnostic: '诊断接入', deployment: '部署于', protection: '保护', storage: '存储' };

export default function ConnectivityPanel({ report, shapes, draft, onFocus, onTarget, submit, path, version }: {
  path: string; version: number; report: Connectivity; shapes: DrawShape[]; draft: boolean; onFocus: (ids: string[]) => void;
  onTarget: (id: string) => Promise<void>; submit: (data: Record<string, unknown>) => Promise<unknown>;
}) {
  const [history, setHistory] = useState<{version:number; summary:string}[]>([]);
  const [snapshot, setSnapshot] = useState<{version:number; doc:{shapes:DrawShape[]}} | null>(null);
  const [source, setSource] = useState<string | null>(null);
  const [peer, setPeer] = useState('');
  const [candidate, setCandidate] = useState('');
  const [kind, setKind] = useState('');
  const [note, setNote] = useState('');
  const [builtIn, setBuiltIn] = useState(false);
  const canEmbed = kind === 'deployment' && shapes.find(s => s.id === source)?.category === 'control'
    && shapes.find(s => s.id === peer)?.nodeKind === 'gateway';
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const label = (id: string) => shapes.find(s => s.id === id)?.text || id;
  function pick(ids: string[]) {
    if (ids.length) onFocus(ids);
    setSource(ids[0] || ''); setBuiltIn(false); setPeer(''); setKind(''); setCandidate(''); setNote(''); setError('');
  }
  async function act(task: () => Promise<unknown>) {
    setBusy(true); setError('');
    try { await task(); setCandidate(''); setSource(null); }
    catch (err) { setError(String(err)); }
    finally { setBusy(false); }
  }
  return <section className="diagram-connectivity" aria-busy={busy}>
    <strong>{report.valid ? '连通性检查通过' : '架构连通性待整改'}{draft && ' · 草稿'}</strong>
    <label>分析对象
      <select aria-label="分析对象" value={report.target ?? ''} disabled={busy} onChange={e => void act(() => onTarget(e.target.value))}>
        <option value="" disabled>请选择当前 Item 对应的组件</option>
        {report.eligibleTargets.map(id => <option key={id} value={id}>{label(id)} · {id}</option>)}
      </select>
    </label>
    {report.isolated.map(id => <button type="button" disabled={busy} key={id} onClick={() => pick([id])}>
      {label(id)} · {report.nodes.find(n => n.id === id)?.hint}
    </button>)}
    {report.groups.map(ids => <button type="button" disabled={busy} key={ids.join('/')} onClick={() => pick(ids)}>
      未连至分析对象 · {ids.map(label).join('、')}
    </button>)}
    {report.invalidEdges.map(id => <button type="button" disabled={busy} key={id} onClick={() => onFocus([id])}>
      {label(id)} · 请修正两个连线端点
    </button>)}
    {report.candidates.map(c => <button type="button" disabled={busy} key={c.id} onClick={() => {
      pick([c.source, c.target]); setCandidate(c.id); setPeer(c.target); setKind(c.kind || ''); setNote(c.evidence);
    }}>候选 · {label(c.source)} → {label(c.target)} · {c.label || '关系待核实'}</button>)}
    {source === null && <button type="button" disabled={busy} onClick={() => pick([])}>手动补充关系</button>}
    {source !== null && <fieldset disabled={busy}>
      <legend>确认架构关系</legend>
      {candidate && <p>{report.candidates.find(c => c.id === candidate)?.evidence ||
        '这条候选关系缺少可核对的原文。请核实两个端点，再填写确认依据。'}</p>}
      {(['起点', '对端'] as const).map((title,i) => <label key={title}>{title}
        <select aria-label={title} disabled={!!candidate} value={i ? peer : source} onChange={e => (i ? setPeer : setSource)(e.target.value)}>
          <option value="">请选择组件</option>
          {report.nodes.map(n => <option key={n.id} value={n.id}>{n.name} · {n.id}</option>)}
        </select>
      </label>)}
      <label>关系类型<select aria-label="关系类型" value={kind} onChange={e => setKind(e.target.value)}>
        <option value="">请选择</option>{Object.entries(types).map(([k,v]) => <option key={k} value={k}>{v}</option>)}
      </select></label>
      {canEmbed && <label><input type="checkbox" checked={builtIn} onChange={e => setBuiltIn(e.target.checked)} />
        同时将「{label(source)}」写入「{label(peer)}」的内置功能属性</label>}
      <label>确认依据<textarea value={note} onChange={e => setNote(e.target.value)} placeholder="填写资料原文或人工核实的事实" /></label>
      {[source,peer,candidate].some(id => shapes.find(s => s.id === id)?.user_confirmed) && <p>此次操作涉及已人工确认的节点或关系，请核对后确认。</p>}
      <button type="button" onClick={() => { setSource(null); setError(''); }}>取消</button>
      <button type="button" disabled={!source.trim() || !peer || source === peer || !kind || !note.trim()} onClick={() => void act(() =>
        submit({mode:'confirm_relation', source, target:peer, edgeId:candidate, builtIn:canEmbed && builtIn, relationType:kind, evidence:note, confirmed:[source,peer,...(candidate ? [candidate] : [])]}))}>确认关系</button>
    </fieldset>}
    {report.roles.length > 0 && <details><summary>评估上下文（{report.roles.length}）</summary>
      {report.roles.map(id => <p key={id}>{label(id)} · {id}</p>)}</details>}
    {draft && report.valid && <button type="button" disabled={busy} onClick={() => void act(() => submit({mode:'publish'}))}>提交正式版本</button>}
    {version > 0 && <details onToggle={event => {
      if (event.currentTarget.open) void get<{versions:typeof history}>(path+'/history').then(r => setHistory(r.versions)).catch(e => setError(String(e)));
    }}>
      <summary>查看历史快照</summary>
      <select aria-label="只读历史版本" value={snapshot?.version || ''} onChange={event => {
        const selected = Number(event.target.value);
        if (selected) void get<NonNullable<typeof snapshot>>(path+'/head?version='+selected).then(setSnapshot).catch(e => setError(String(e)));
        else setSnapshot(null);
      }}>
        <option value="">选择版本</option>{history.map(h => <option key={h.version} value={h.version}>v{h.version} · {h.summary}</option>)}
      </select>
      {snapshot && <ul>{snapshot.doc.shapes.map(s => <li key={s.id}>{s.id} · {s.text || s.kind}
        {s.kind === 'arrow' && ' · '+s.ca+' → '+s.cb}{s.evidence && ' · '+s.evidence}</li>)}</ul>}
    </details>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
