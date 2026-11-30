import { useEffect, useState } from 'react';
import { AlertTriangle, ChevronDown, ChevronRight, ClipboardList, Loader2, Scan, Sparkles, X } from 'lucide-react';
import type { ItemDefinition } from '../types/tara';

interface Props {
  items: ItemDefinition[];
  analyzing: boolean;
  canAnalyze: boolean;
  error: string;
  matchCount: number | null;
  onAnalyze: () => void;
  onClose: () => void;
  onHighlight: (item: ItemDefinition | null) => void;
}

/** Inspect the item definitions independently from asset identification. */
export default function ItemRecognitionDrawer({ items, analyzing, canAnalyze, error, matchCount, onAnalyze, onClose, onHighlight }: Props) {
  const [expanded, setExpanded] = useState<number | null>(null);
  const [hovered, setHovered] = useState<number | null>(null);
  const focusIndex = hovered ?? expanded;
  const focused = !analyzing && focusIndex !== null ? items[focusIndex] ?? null : null;
  useEffect(() => { onHighlight(focused); }, [focused, onHighlight]);
  useEffect(() => () => onHighlight(null), [onHighlight]);
  useEffect(() => { setExpanded(null); setHovered(null); }, [items, analyzing]);
  const totalFunctions = items.reduce((sum, item) => sum + (item.functions?.length ?? 0), 0);

  return (
    <aside id="item-recognition-drawer" className="asset-review-drawer item-recognition-drawer" role="dialog" aria-modal="false" aria-label="相关项识别">
      <div className="asset-review-header">
        <div className="asset-review-heading">
          <ClipboardList size={20} />
          <div>
            <strong>相关项识别{items.length ? ` · ${items.length} 项` : ''}</strong>
            <span>解析画板中的相关项及功能，不进行资产识别</span>
          </div>
        </div>
        <button className="asset-review-close" type="button" onClick={onClose} aria-label="收起相关项识别" title="收起侧边栏"><X size={18} /></button>
      </div>
      <div className="item-recognition-command">
        <button className="btn-generate" type="button" disabled={!canAnalyze || analyzing} onClick={onAnalyze}>
          {analyzing ? <Loader2 size={17} className="spinner-icon" /> : <Sparkles size={17} />}
          {analyzing ? 'AI 解析中…' : 'AI 解析'}
        </button>
        <p>{!canAnalyze && !analyzing ? '请先在画布中绘制架构图，再发起解析。' : '点击解析从当前架构图提取相关项及子功能。'}</p>
      </div>
      {analyzing && <div className="item-recognition-notice" role="status" aria-live="polite"><Loader2 size={16} className="spinner-icon" /><span>正在解析相关项，请稍候…{items.length ? '以下为上次识别结果。' : ''}</span></div>}
      {!analyzing && error && <div className="item-recognition-notice item-recognition-notice--error" role="alert"><AlertTriangle size={16} /><span>{error}{items.length ? ' · 已保留上次识别结果，可重新解析。' : ' · 可重新解析。'}</span></div>}
      {items.length > 0 && <>
        <div className="item-recognition-summary"><strong>{items.length} 个相关项</strong><span>{totalFunctions} 个子功能</span></div>
        <div className="asset-review-link-hint" aria-live="polite"><Scan size={13} /><span>{focused ? matchCount ? `已高亮 ${matchCount} 个匹配图元` : '未找到明确匹配的图元' : '悬停或展开相关项，定位名称匹配的图元'}</span></div>
      </>}
      <div className="asset-review-list">
        {!items.length && !analyzing && !error && <div className="asset-review-status"><ClipboardList size={30} /><strong>等待解析相关项</strong><p>点击上方 AI 解析，识别架构图中的相关项和功能。</p></div>}
        {items.map((item, index) => {
          const open = expanded === index;
          return <section className={`asset-review-item ${open ? 'asset-review-item--expanded' : ''}`} key={`${item.itemId}-${index}`}
            onMouseEnter={() => setHovered(index)} onMouseLeave={() => setHovered(old => old === index ? null : old)}>
            <div className="asset-review-compact-row">
              <button type="button" className="asset-review-row-toggle" aria-expanded={open} aria-controls={`item-recognition-detail-${index}`}
                onClick={() => setExpanded(old => old === index ? null : index)} title={item.itemName}>
                <span className="asset-review-type asset-review-type--0">相关项</span>
                <span className="asset-review-row-info"><span className="asset-review-name">{item.itemName || '未命名相关项'}</span><span className="asset-review-id">{item.itemId}</span></span>
                {open ? <ChevronDown className="asset-review-caret" size={15} /> : <ChevronRight className="asset-review-caret" size={15} />}
              </button>
            </div>
            {open && <div className="asset-review-detail item-recognition-detail" id={`item-recognition-detail-${index}`}>
              <p>{item.description || '暂无相关项描述'}</p>
              <strong>子功能 ({item.functions?.length ?? 0})</strong>
              {(item.functions ?? []).map((fn, fnIndex) => <div className="item-recognition-function" key={`${fn.functionId}-${fnIndex}`}><strong>{fn.functionName}</strong><span>{fn.functionId}</span><p>{fn.description || '暂无功能描述'}</p></div>)}
            </div>}
          </section>;
        })}
      </div>
      {items.length > 0 && <div className="item-recognition-footer">解析结果已同步到相关项定义，可通过顶部「进入相关项」查看完整结果。</div>}
    </aside>
  );
}
