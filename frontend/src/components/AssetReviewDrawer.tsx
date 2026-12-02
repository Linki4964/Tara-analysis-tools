import { useEffect, useMemo, useState } from 'react';
import { AlertTriangle, Check, ChevronDown, ChevronRight, ClipboardList, Loader2, Plus, Scan, Trash2, X } from 'lucide-react';
import type { Asset, CiaProperty } from '../types/tara';
import AssetCiaProperties, { ciaProperties } from './AssetCiaProperties';
import { ASSET_GROUPS, assetGroup, assetGroupCounts, type AssetReviewFilter, type ReviewAssetFocus } from '../diagram/assetReview';

export type AssetReviewStatus =
  | { kind: 'loading'; progressId: string; detail: string; elapsedSeconds: number }
  | { kind: 'error'; detail: string };

interface Props {
  assets: Asset[];
  status: AssetReviewStatus | null;
  confirmed: boolean;
  canvasLink: boolean;
  matchCount: number | null;
  onHighlight: (asset: ReviewAssetFocus | null) => void;
  onClose: () => void;
  onAdd: () => void;
  onRemove: (index: number) => void;
  onChange: (index: number, field: keyof Asset, value: string) => void;
  onPropertyChange: (index: number, property: CiaProperty, enabled: boolean) => void;
  saving: boolean;
  onConfirm: () => void;
}

export default function AssetReviewDrawer({ assets, status, confirmed, canvasLink, matchCount, onHighlight,
  onClose, onAdd, onRemove, onChange, onPropertyChange, saving, onConfirm }: Props) {
  const [filter, setFilter] = useState<AssetReviewFilter>('全部');
  const [expanded, setExpanded] = useState<number | null>(null);
  const [hovered, setHovered] = useState<number | null>(null);
  const counts = useMemo(() => assetGroupCounts(assets), [assets]);
  const visible = useMemo(() => assets.map((asset, index) => ({ asset, index }))
    .filter(({ asset }) => filter === '全部' || assetGroup(asset.assetType) === filter), [assets, filter]);
  const focusIndex = hovered ?? expanded;
  const focused = !status && canvasLink && focusIndex !== null && visible.some(row => row.index === focusIndex)
    ? assets[focusIndex] : null;

  useEffect(() => { onHighlight(focused ?? null); }, [focused, onHighlight]);
  useEffect(() => () => onHighlight(null), [onHighlight]);
  useEffect(() => {
    if (filter !== '全部' && !counts[filter]) setFilter('全部');
  }, [filter, counts]);
  useEffect(() => {
    if (status) { setExpanded(null); setHovered(null); }
  }, [status?.kind]);

  const changeFilter = (next: AssetReviewFilter) => {
    setFilter(next);
    setExpanded(null);
    setHovered(null);
  };
  const remove = (index: number) => {
    setHovered(null);
    setExpanded(old => old === null || old === index ? null : old > index ? old - 1 : old);
    onRemove(index);
  };
  const add = () => {
    setFilter('全部');
    setExpanded(assets.length);
    setHovered(null);
    onAdd();
  };

  return (
    <aside id="asset-review-drawer" className="asset-review-drawer" role="dialog" aria-modal="false" aria-label="资产审核">
      <div className="asset-review-header">
        <div className="asset-review-heading">
          <ClipboardList size={20} />
          <div>
            <strong>资产审核 {status ? '' : `· ${assets.length} 项`}</strong>
            <span>{status?.kind === 'loading' ? '等待完整结果，暂不可确认' : status?.kind === 'error' ? '本次请求失败，相关项仍保留' : confirmed ? '已确认 · 编辑后需重新确认' : '点击条目展开编辑 · 确认后保留结果'}</span>
          </div>
        </div>
        <button className="asset-review-close" type="button" onClick={onClose} aria-label="收起审核列表" title="收起审核，保留草稿"><X size={18} /></button>
      </div>
      {status ? (
        <div className="asset-review-status" role="status" aria-live="polite">
          {status.kind === 'loading' ? <Loader2 className="spinner-icon" size={28} /> : <AlertTriangle size={24} />}
          <strong>{status.kind === 'loading' ? '资产识别尚未完成' : '资产识别未完成'}</strong>
          <p>{status.detail}</p>
          {status.kind === 'loading' && <small>已等待 {Math.floor(status.elapsedSeconds / 60)} 分 {status.elapsedSeconds % 60} 秒</small>}
          {status.kind === 'error' && <small>可收起抽屉，在资产识别页面点击「AI 解析资产」重试。</small>}
        </div>
      ) : <>
        <div className="asset-review-filters" role="group" aria-label="资产类型筛选">
          {(['全部', ...ASSET_GROUPS] as AssetReviewFilter[]).filter(type => type === '全部' || counts[type] > 0).map(type =>
            <button key={type} type="button" aria-pressed={filter === type}
              className={`asset-review-filter ${filter === type ? 'asset-review-filter--active' : ''}`} onClick={() => changeFilter(type)}>
              {type} <span>{counts[type]}</span>
            </button>
          )}
        </div>
        {canvasLink && (
          <div className="asset-review-link-hint" aria-live="polite">
            <Scan size={13} />
            <span>{focused ? matchCount === null ? '正在匹配画布名称…' : matchCount ? `已高亮 ${matchCount} 个匹配图元（名称匹配）` : '未找到明确匹配的现有图元' : '悬停或展开资产可高亮匹配图元'}</span>
          </div>
        )}
        <div className="asset-review-list">
          {visible.length === 0 && <p className="asset-review-empty">该类型暂无资产。</p>}
          {visible.map(({ asset, index }) => {
            const group = assetGroup(asset.assetType);
            const open = expanded === index;
            return (
              <section className={`asset-review-item ${open ? 'asset-review-item--expanded' : ''}`} key={index}
                onMouseEnter={() => setHovered(index)}
                onMouseLeave={() => setHovered(old => old === index ? null : old)}
                onFocus={() => setHovered(index)}
                onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) setHovered(old => old === index ? null : old); }}>
                <div className="asset-review-compact-row">
                  <button className="asset-review-row-toggle" type="button" aria-expanded={open} aria-controls={`asset-review-detail-${index}`}
                    onClick={() => setExpanded(old => old === index ? null : index)} title={asset.assetName || '未命名资产'}>
                    <span className={`asset-review-type asset-review-type--${ASSET_GROUPS.indexOf(group)}`}>{group}</span>
                    <span className="asset-review-row-info"><span className="asset-review-name">{asset.assetName || '未命名资产'}</span>
                      <span className="asset-review-id" title={asset.assetId}>{asset.assetId || '—'}</span></span>
                    <AssetCiaProperties asset={asset} compact />
                    {open ? <ChevronDown className="asset-review-caret" size={15} /> : <ChevronRight className="asset-review-caret" size={15} />}
                  </button>
                  <button className="asset-review-remove" type="button" disabled={saving} aria-label={`删除 ${asset.assetName}`} title="删除资产草稿" onClick={() => remove(index)}><Trash2 size={15} /></button>
                </div>
                {open && <div className="asset-review-detail" id={`asset-review-detail-${index}`}>
                  <label>资产名称<input disabled={saving} className="form-input" aria-label={`资产 ${index + 1} 名称`} value={asset.assetName} onChange={event => onChange(index, 'assetName', event.target.value)} /></label>
                  <div className="asset-review-row">
                    <label>编号<input disabled={saving} className="form-input" aria-label={`资产 ${index + 1} 编号`} value={asset.assetId} onChange={event => onChange(index, 'assetId', event.target.value)} /></label>
                    <label>类型<input disabled={saving} className="form-input" aria-label={`资产 ${index + 1} 类型`} value={asset.assetType} onChange={event => onChange(index, 'assetType', event.target.value)} /></label>
                  </div>
                  <div className="asset-review-property-fields" role="group" aria-label="CIA 属性">
                    {ciaProperties.map(([property, label]) => <label key={property}>
                      <input type="checkbox" checked={asset.securityProperties?.[property] === true} disabled={saving}
                        onChange={event => onPropertyChange(index, property, event.target.checked)} />
                      {label}
                    </label>)}
                  </div>
                  <label>资产描述<textarea disabled={saving} className="form-textarea form-textarea--small" rows={3} aria-label={`资产 ${index + 1} 描述`} value={asset.description} onChange={event => onChange(index, 'description', event.target.value)} /></label>
                </div>}
              </section>
            );
          })}
        </div>
        <div className="asset-review-actions">
          <button className="btn-export btn-export--secondary" type="button" disabled={saving} onClick={add}><Plus size={16} /> 新增资产</button>
          <button className="btn-export" type="button" onClick={onConfirm} disabled={!assets.length || confirmed || saving}><Check size={16} /> {confirmed ? '已确认' : `确认 ${assets.length} 项`}</button>
        </div>
      </>}
    </aside>
  );
}
