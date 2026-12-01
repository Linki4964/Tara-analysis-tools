import { arrangeWithElk } from './elkLayout';
import { sanitizeShapes, textWidth, type DrawShape } from './shapes';
import type { ShapeProvenance } from './types';

export type AssetCode = 'Hw' | 'Sw' | 'Da' | 'Ee' | 'Dt';
type GraphNode = {
  id: string;
  type: 'system_boundary' | 'domain' | 'component';
  parentId?: string;
  extent?: 'parent';
  data: Partial<ShapeProvenance> & { label: string; aliases?: {label: string}[]; is_assessment_role?: boolean; is_boundary_interface?: boolean; taraAssetType?: AssetCode; tara_asset_type?: AssetCode; isTargetItem?: boolean; isTargetDomain?: boolean; category?: string; type?: string; orphan?: boolean };
};
type GraphEdge = { id: string; source: string; target: string; label: string;
  data: Partial<ShapeProvenance> & Pick<DrawShape,'evidence'|'relationType'|'relationStatus'> & { full_label?: string; direction: 'single' | 'double' } };
export interface DomainGraph {
  assessmentRoles?: GraphNode[];
  candidates?: GraphEdge[];
  nodes: GraphNode[];
  edges: GraphEdge[];
}

export async function layOutDomainGraph(graph: DomainGraph): Promise<DrawShape[]> {
  const nodes = [...graph.nodes, ...(graph.assessmentRoles || [])].map(n => ({
    created_by: n.data.created_by ?? 'ai', last_modified_by: n.data.last_modified_by ?? 'ai',
    id: n.id, kind: n.type !== 'component' ? 'dashedRect' : 'rect',
    flowType: n.type, parentId: n.parentId, assetCode: n.data.taraAssetType ?? n.data.tara_asset_type,
    itemAliases: n.data.aliases?.map(alias => alias.label), isTargetItem: n.data.isTargetItem, isTargetDomain: n.data.isTargetDomain,
    isAssessmentRole: n.data.is_assessment_role, isBoundaryInterface: n.data.is_boundary_interface,
    nodeKind: n.data.type, category: n.data.category, text: n.data.label,
    w: Math.max(152, textWidth(n.data.label, 14) + 40), h: n.type !== 'component' ? 96 : 64,
    stroke: n.type === 'system_boundary' || n.data.isTargetItem ? '#171717' : undefined,
    strokeWidth: n.type === 'system_boundary' || n.data.isTargetItem ? 2 : 1,
    fontSize: 14, dashed: n.type !== 'component', fill: n.type !== 'component' ? 'none' : '#ffffff',
  }));
  const edges = [...graph.edges, ...(graph.candidates || [])].map(e => ({
    created_by: e.data.created_by ?? 'ai', last_modified_by: e.data.last_modified_by ?? 'ai',
    evidence: e.data.evidence, relationType: e.data.relationType, relationStatus: e.data.relationStatus,
    id: e.id, kind: 'arrow', ca: e.source, cb: e.target, text: e.data.full_label ?? e.label, arrowDir: e.data.direction, bends: [],
  }));
  const all = sanitizeShapes([...nodes, ...edges]);
  const context = all.filter(s => s.isAssessmentRole || s.relationStatus === 'candidate');
  const hidden = new Set(context.map(s => s.id));
  return [...await arrangeWithElk(all.filter(s => !hidden.has(s.id))), ...context];
}
