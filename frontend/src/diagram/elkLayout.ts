import type { ElkNode } from 'elkjs/lib/elk-api';
import type { DrawShape } from './shapes';
import { resolveConnectors, textWidth } from './shapes';

const isFrame = (s: DrawShape) => s.kind === 'dashedRect' || (s.kind === 'rect' && s.dashed);
const inside = (outer: DrawShape, inner: DrawShape, tolerance = 0) =>
  inner.x >= outer.x - tolerance && inner.y >= outer.y - tolerance &&
  inner.x + inner.w <= outer.x + outer.w + tolerance && inner.y + inner.h <= outer.y + outer.h + tolerance;
const area = (s: DrawShape) => s.w * s.h;

/** Arrange each trust domain independently, then arrange the domains as groups.
 * Keep captions and hosted service text at their original offsets from their host.
 * Connectors are recalculated against final obstacle geometry (also during edits).
 */
export async function arrangeWithElk(shapes: DrawShape[]): Promise<DrawShape[]> {
  const { default: ELK } = await import('elkjs/lib/elk.bundled.js');
  const elk = new ELK();
  const nodes = shapes.filter(s => s.kind === 'rect' || s.kind === 'dashedRect' || s.kind === 'circle');
  if (nodes.length < 2) return shapes;

  const root = '__layout_root__';
  const byId = new Map(nodes.map(s => [s.id, s]));
  const frames = nodes.filter(isFrame).sort((a, b) => area(a) - area(b));
  function explicitParent(s: DrawShape) {
    const owner = s.parentId && byId.get(s.parentId);
    if (owner && ((s.flowType === 'component' && owner.flowType === 'domain') ||
                  ((s.flowType === 'domain' || s.flowType === 'system_boundary') && owner.flowType === 'system_boundary'))) return owner.id;
    return root;
  }
  const parent = new Map(nodes.map(s => [s.id,
    s.flowType ? explicitParent(s) :
    frames.find(f => f.id !== s.id && area(f) > area(s) && inside(f, s))?.id ?? root
  ]));
  const children = new Map<string, DrawShape[]>();
  for (const n of nodes) {
    const key = parent.get(n.id)!;
    const members = children.get(key) ?? [];
    members.push(n);
    children.set(key, members);
  }
  const labelHost = new Map<string, DrawShape>();
  for (const label of shapes.filter(s => s.kind === 'text')) {
    let host: DrawShape | undefined;
    if (label.id.startsWith('frame-title-')) {
      const name = label.id.slice('frame-title-'.length);
      host = byId.get('frame-' + name) ?? frames.find(f => inside(f, label, 20) && Math.abs(label.y - f.y) < 32);
    } else {
      host = nodes.filter(n => inside(n, label, 2)).sort((a,b)=>area(a)-area(b))[0];
    }
    if (host) labelHost.set(label.id, host);
  }
  const graphEdges = shapes.filter(s => s.kind === 'arrow' && s.ca && s.cb && byId.has(s.ca) && byId.has(s.cb));
  const childIn = (id: string, group: string): string | null => {
    let current = id;
    while (parent.has(current)) {
      const p = parent.get(current)!;
      if (p === group) return current;
      current = p;
    }
    return null;
  };

  const positions = new Map<string, { x: number; y: number; w: number; h: number }>();
  async function arrangeGroup(group: string): Promise<ElkNode> {
    const host = byId.get(group);
    const members = children.get(group) ?? [];
    const childNodes = await Promise.all(members.map(n => arrangeGroup(n.id)));
    if (!members.length && host) {
      return { id: group, width: Math.max(24, host.w), height: Math.max(24, host.h) };
    }
    const edges = graphEdges.flatMap(s => {
      const source = childIn(s.ca!, group), target = childIn(s.cb!, group);
      return source && target && source !== target ? [{ id: 'elk-' + s.id, sources: [source], targets: [target] }] : [];
    });
    const result: ElkNode = await elk.layout({
      id: group,
      layoutOptions: {
        'elk.algorithm': 'layered',
        'elk.direction': 'RIGHT',
        'elk.edgeRouting': 'ORTHOGONAL',
        'elk.spacing.nodeNode': '100',
        'elk.spacing.edgeNode': '32',
        'elk.spacing.edgeEdge': '24',
        'elk.layered.spacing.nodeNodeBetweenLayers': '160',
        'elk.layered.spacing.edgeNodeBetweenLayers': '32',
        'elk.padding': host ? '[top=56,left=38,bottom=38,right=38]' : '[top=50,left=50,bottom=50,right=50]',
        'elk.layered.considerModelOrder.strategy': 'NODES_AND_EDGES',
      },
      children: childNodes.map(n => ({ id: n.id, width: n.width, height: n.height })),
      edges,
    });
    // ELK treats child groups as measured boxes. Restore their layout trees.
    for (const child of result.children ?? []) {
      const arranged = childNodes.find(n => n.id === child.id);
      if (arranged) child.children = arranged.children;
    }
    if (host) {
      const titleWidth = Math.max(host.text ? textWidth(host.text, host.fontSize) + 36 : 0,
        ...shapes.filter(s => s.id.startsWith('frame-title-') && labelHost.get(s.id)?.id === group)
          .map(s => s.w + 36));
      result.width = Math.max(result.width ?? 0, titleWidth, 180);
    }
    return result;
  }
  const result = await arrangeGroup(root);
  function record(n: ElkNode, px: number, py: number) {
    const x = px + (n.x ?? 0), y = py + (n.y ?? 0);
    if (n.id !== root) positions.set(n.id, { x, y, w: n.width ?? 24, h: n.height ?? 24 });
    for (const c of n.children ?? []) record(c, x, y);
  }
  record(result, 0, 0);
  const dx = Math.min(...nodes.map(n => n.x)) - Math.min(...Array.from(positions.values()).map(n => n.x));
  const dy = Math.min(...nodes.map(n => n.y)) - Math.min(...Array.from(positions.values()).map(n => n.y));

  const moved = shapes.map(s => {
    const point = positions.get(s.id);
    if (point) return { ...s, x: point.x + dx, y: point.y + dy, w: point.w, h: point.h };
    const host = labelHost.get(s.id);
    const next = host ? positions.get(host.id) : undefined;
    if (host && next) return { ...s, x: s.x + next.x + dx - host.x, y: s.y + next.y + dy - host.y };
    return s;
  });
  return resolveConnectors(moved);
}
