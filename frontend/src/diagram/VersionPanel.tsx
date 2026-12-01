import { useState } from 'react';
import type { DrawShape } from './shapes';

export type Operation = { op: 'add'|'update'|'remove'; id: string; fields?: Partial<DrawShape>; relations?: string[]; depends_on?: string[]; evidence?: string };
export type Proposal = { patch_id: string; base_version: number; operations: Operation[]; suggestions: string[] };

export function PatchPreview({ proposal, shapes, stale, onApply, onClose, onResolve }: {
  proposal:Proposal; shapes:DrawShape[]; stale:boolean; onApply:(selected:number[],confirmed:string[])=>Promise<void>; onClose:()=>void; onResolve:()=>void
}) {
  const [selected,select]=useState(proposal.operations.map((_,i)=>i));
  const [confirmed,confirm]=useState<string[]>([]);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  return <section className="arch-revision-panel" aria-label="AI 修改预览">
    <header><strong>AI 修改预览</strong><button onClick={onClose} disabled={busy}>关闭</button></header>
    {stale && <p role="alert">画布版本已更新，请对照当前值重新确认选中的修改。</p>}
    {proposal.operations.length===0 && <p>没有可提交的操作。</p>}
    {proposal.operations.map((o,i)=>{
      const current=shapes.find(s=>s.id===o.id);
      const locked=current?.locked_fields?.some(f=>o.op==='remove'||Object.prototype.hasOwnProperty.call(o.fields??{},f));
      const conflict=!!current && (current.user_confirmed || stale);
      const refs=new Set<string>();
      for(const field of ['ca','cb','parentId'] as const){
        const old=current?.[field];
        const next=o.op==='remove'?null:o.fields?.[field]??old;
        if(old!==next)for(const id of [old,next])if(id && shapes.some(s=>s.id===id && s.user_confirmed))refs.add(id);
      }
      return <article key={o.id} className={'arch-op arch-op-'+o.op}>
        <label><input type="checkbox" checked={selected.includes(i)} onChange={e=>select(e.target.checked?[...selected,i]:selected.filter(v=>v!==i))}/>
          {{add:'新增',update:'修改',remove:'删除'}[o.op]} · {current?.text||o.fields?.text||o.id}</label>
        <small>{o.id}</small>
        {Object.entries(o.fields??{}).map(([f,v])=><div key={f}>{f}　{current ? String(current[f as keyof DrawShape]??'—')+' → ' : ''}{String(v)}</div>)}
        {o.relations?.length ? <div>影响关系　{o.relations.join('、')}</div>:null}
        {o.depends_on?.length ? <div>依赖操作　{o.depends_on.join('、')}</div>:null}
        {o.evidence && <div>依据　{o.evidence}</div>}
        {locked && <strong>含锁定字段，请取消此操作或先解锁。</strong>}
        {Array.from(refs).map(id=><label key={id}><input type="checkbox" checked={confirmed.includes(id)} onChange={e=>confirm(e.target.checked?[...confirmed,id]:confirmed.filter(x=>x!==id))}/>确认更改 {id} 的关联关系</label>)}
        {conflict && !locked && <label><input type="checkbox" checked={confirmed.includes(o.id)} onChange={e=>confirm(e.target.checked?[...confirmed,o.id]:confirmed.filter(x=>x!==o.id))}/>确认对当前版本执行此修改</label>}
      </article>})}
    {error && <p role="alert">{error}</p>}
    {proposal.operations.length ? <footer><button disabled={busy} onClick={onResolve}>拒绝</button><button disabled={busy||!selected.length} onClick={async()=>{
      setBusy(true);setError('');
      try { await onApply(selected,confirmed); } catch(e){setError(String(e));} finally{setBusy(false);}
    }}>同意所选修改</button></footer> : <footer><button onClick={onResolve}>已读</button></footer>}
  </section>;
}
