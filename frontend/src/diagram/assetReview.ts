import type { DrawShape } from './shapes';
import type { Asset } from '../types/tara';

export const ASSET_GROUPS = ['数据流', '硬件', '软件', '外部实体', '数据', '其他'] as const;
export type AssetGroup = typeof ASSET_GROUPS[number];
export type AssetReviewFilter = '全部' | AssetGroup;
export type ReviewAssetFocus = Pick<Asset, 'assetName' | 'assetType'>;

export function assetGroup(type: string): AssetGroup {
  const name = (type || '').normalize('NFKC').trim().toLowerCase().replace(/\s+/g, ' ');
  const aliases: Record<string, AssetGroup> = {
    '数据流': '数据流', 'data flow': '数据流', dataflow: '数据流', da: '数据流',
    '硬件': '硬件', hardware: '硬件', hw: '硬件',
    '软件': '软件', software: '软件', sw: '软件',
    '外部实体': '外部实体', 'external entity': '外部实体', 'external': '外部实体', ee: '外部实体',
    '数据': '数据', data: '数据', dt: '数据',
  };
  return aliases[name] ?? '其他';
}

export function assetGroupCounts(assets: Pick<Asset, 'assetType'>[]): Record<AssetReviewFilter, number> {
  const counts = { 全部: assets.length, 数据流: 0, 硬件: 0, 软件: 0, 外部实体: 0, 数据: 0, 其他: 0 };
  for (const asset of assets) counts[assetGroup(asset.assetType)]++;
  return counts;
}

function norm(text: string): string {
  return (text || '').normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]/gu, '');
}

function labelScore(terms: string[], label: string): number {
  const target = norm(label);
  if (!target) return 0;
  if (terms.includes(target)) return 100;
  const generic = new Set(['数据', '信号', '控制', '通信', '服务', '请求', '响应', '硬件', '软件']);
  let score = 0;
  for (const term of terms) {
    if (!term || generic.has(term) || generic.has(target)) continue;
    const min = Math.min(term.length, target.length);
    if (min < 2 || (min === 2 && !/^[\p{Script=Han}]+$/u.test(term.length <= target.length ? term : target))) continue;
    if (term.includes(target) || target.includes(term)) score = Math.max(score, 50 + min / Math.max(term.length, target.length) * 30);
  }
  return score;
}

function termsFor(name: string): string[] {
  const normalized = name.normalize('NFKC');
  const base = normalized.replace(/\([^)]*\)/g, '').trim();
  return [...new Set([norm(normalized), norm(base), norm(base.replace(/(?:数据流|流)$/, ''))].filter(Boolean))];
}

/** Read-only name matching against existing visible labels. No inferred paths. */
export function matchAssetToShapes(asset: ReviewAssetFocus | null | undefined, shapes: DrawShape[]): string[] {
  if (!asset?.assetName?.trim()) return [];
  const terms = termsFor(asset.assetName);
  const isFlow = assetGroup(asset.assetType) === '数据流';
  const eligible = shapes.filter(s => isFlow ? s.kind === 'arrow' :
    (s.kind === 'rect' && !s.dashed) || s.kind === 'circle' || (s.kind === 'text' && !s.id.startsWith('frame-title-')));
  const matches = eligible.map(s => ({ id: s.id, score: labelScore(terms, s.text || '') })).filter(s => s.score > 0);
  if (matches.length) {
    const best = Math.max(...matches.map(m => m.score));
    return matches.filter(m => m.score >= best - 0.01).map(m => m.id);
  }
  if (isFlow) {
    // Only use explicitly named endpoints to match an existing direct connector.
    // Never reconstruct multi-hop routes or infer connections.
    const normalized = asset.assetName.normalize('NFKC');
    const named = /\(([^()]+(?:→|↔|->)[^()]+)\)/.exec(normalized)?.[1] ?? normalized;
    const endpoints = named.split(/→|↔|->/).map(x => norm(x));
    if (endpoints.length === 2 && endpoints.every(Boolean)) {
      const hosts = new Map(shapes.filter(s => s.kind === 'rect' || s.kind === 'circle').map(s => [s.id, s.text || '']));
      const bidirectional = named.includes('↔');
      return eligible.filter(s => {
        if (!s.ca || !s.cb) return false;
        const start = hosts.get(s.ca) || '', end = hosts.get(s.cb) || '';
        const forward = labelScore([endpoints[0]], start) > 0 && labelScore([endpoints[1]], end) > 0;
        const reverse = (bidirectional || s.arrowDir === 'double') && labelScore([endpoints[1]], start) > 0 && labelScore([endpoints[0]], end) > 0;
        return forward || reverse;
      }).map(s => s.id);
    }
  }
  return [];
}
