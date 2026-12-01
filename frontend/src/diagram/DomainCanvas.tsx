import { useEffect, useMemo, useRef, useState } from 'react';
import {
  ReactFlow, Handle, Panel, BaseEdge, EdgeLabelRenderer, getSmoothStepPath, Position, MarkerType, ConnectionMode, applyNodeChanges,
  type Edge, type EdgeProps, type Node, type NodeProps, type Viewport, type Connection,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import {
  arrowPolylinePoints, edgeLabels, makeShapeIdFactory, moveShape, resolveConnectors,
  roundedOrthogonalPath, sanitizeShapes, flowCaption, type DrawShape,
} from './shapes';

type DiagramNode = Node<{ created_by: DrawShape['created_by']; last_modified_by: DrawShape['last_modified_by']; label: string; orphan: boolean; highlight: boolean; isTargetItem: boolean; isTargetDomain: boolean; isAssessmentRole: boolean; isBoundaryInterface: boolean; taraAssetType?: DrawShape['assetCode'] }>;

function VehicleBoundary({ data }: NodeProps<DiagramNode>) {
  return <div className="architecture-vehicle"><strong>{data.label}</strong></div>;
}

function Domain({ data }: NodeProps<DiagramNode>) {
  return <div className="architecture-domain"><strong>{data.label}</strong></div>;
}

const positions = [['n', Position.Top], ['e', Position.Right], ['s', Position.Bottom], ['w', Position.Left]] as const;

function Component({ data }: NodeProps<DiagramNode>) {
  const orphan = data.orphan && !data.isAssessmentRole;
  return <div className={'architecture-component' + (orphan ? ' is-orphan' : '') +
      (data.isAssessmentRole ? ' is-assessment-role' : '') + (data.isTargetItem ? ' is-target-item' : '') +
      (data.highlight ? ' is-highlighted' : '')}>
    {data.isTargetItem && <b className="architecture-item-badge">分析对象 (Item)</b>}
    <span>{data.label}</span>
    {data.isAssessmentRole ? <small>外部威胁角色</small> :
      orphan && <small>{data.isBoundaryInterface ? '接口归属/通信待确认' : '孤立节点 · 待补线'}</small>}
    {positions.map(([side, position]) => <Handle key={side} id={side} type="source" position={position}
      isConnectable={!data.isAssessmentRole} />)}
  </div>;
}
const nodeTypes = { system_boundary: VehicleBoundary, domain: Domain, component: Component };

type DiagramEdge = Edge<{ caption: string; select: () => void; path: string; labelX?: number; labelY?: number }, 'architecture'>;

function FlowEdge(props: EdgeProps<DiagramEdge>) {
  const [fallbackPath, fallbackX, fallbackY] = getSmoothStepPath(props);
  const path = props.data?.path || fallbackPath;
  const x = props.data?.labelX ?? fallbackX;
  const y = props.data?.labelY ?? fallbackY;
  const full = String(props.label ?? '');
  const label = props.data?.caption || full;
  return <>
    <BaseEdge id={props.id} path={path} markerStart={props.markerStart} markerEnd={props.markerEnd} style={props.style} />
    {label && <EdgeLabelRenderer>
      <span className="architecture-edge-label nodrag nopan" title={full} onClick={props.data?.select}
        style={{ transform: 'translate(-50%, -50%) translate(' + x + 'px,' + y + 'px)' }}>{label}</span>
    </EdgeLabelRenderer>}
  </>;
}
const edgeTypes = { architecture: FlowEdge };

interface Props {
  reservedIds?: ReadonlySet<string>;
  shapes: DrawShape[];
  viewport: Viewport;
  selected: string[];
  highlighted: string[];
  onSelect: (ids: string[]) => void;
  onCommit: (shapes: DrawShape[]) => void;
}

export default function DomainCanvas({ shapes, reservedIds, viewport, selected, highlighted, onSelect, onCommit }: Props) {
  const byId = useMemo(() => new Map(shapes.map(s => [s.id, s])), [shapes]);
  function ancestors(shape: DrawShape) {
    const ids = new Set<string>();
    let id = shape.parentId;
    while (id && !ids.has(id)) {
      ids.add(id);
      id = byId.get(id)?.parentId;
    }
    return ids;
  }
  const canonical = useMemo(() => shapes.filter(s => s.flowType)
    .sort((a, b) => ancestors(a).size - ancestors(b).size)
    .map((s): DiagramNode => {
      const parent = s.parentId ? byId.get(s.parentId) : undefined;
      return {
        id: s.id, type: s.flowType, position: { x: s.x - (parent?.x ?? 0), y: s.y - (parent?.y ?? 0) },
        ...(parent && { parentId: parent.id, extent: 'parent' as const }),
        selected: selected.includes(s.id), width: s.w, height: s.h,
        style: { width: s.w, height: s.h },
        data: {
          created_by: s.created_by, last_modified_by: s.last_modified_by,
          label: s.text, isTargetItem: !!s.isTargetItem, isTargetDomain: !!s.isTargetDomain,
          isBoundaryInterface: !!s.isBoundaryInterface, isAssessmentRole: !!s.isAssessmentRole,
          taraAssetType: s.assetCode, orphan: !!s.orphan, highlight: highlighted.includes(s.id),
        },
      };
    }), [shapes, byId, selected, highlighted]);
  const [nodes, setNodes] = useState(canonical);
  const previousCanonical=useRef(canonical);
  useEffect(() => {
    const previous=new Map(previousCanonical.current.map(n=>[n.id,n]));
    previousCanonical.current=canonical;
    setNodes(current=>{
      const live=new Map(current.map(n=>[n.id,n]));
      return canonical.map(n=>JSON.stringify(n)===JSON.stringify(previous.get(n.id))?live.get(n.id)??n:n);
    });
  }, [canonical]);
  // Reuse the board's obstacle-aware connector geometry while React Flow nodes
  // are being dragged. Node positions are relative to their parent groups.
  const routed = useMemo(() => {
    const live = new Map(nodes.map(n => [n.id, n]));
    return resolveConnectors(shapes.map(s => {
      const node = live.get(s.id);
      if (!node) return s;
      let x = node.position.x, y = node.position.y;
      const seen = new Set([node.id]);
      let parent = node.parentId && live.get(node.parentId);
      while (parent && !seen.has(parent.id)) {
        seen.add(parent.id);
        x += parent.position.x;
        y += parent.position.y;
        parent = parent.parentId && live.get(parent.parentId);
      }
      return { ...s, x, y };
    }));
  }, [nodes, shapes]);
  const labels = useMemo(() => edgeLabels(routed), [routed]);
  const edgeCache=useRef(new Map<string,DiagramEdge>());
  const edges = routed.filter(s => s.kind === 'arrow' && s.ca && s.cb && byId.has(s.ca) && byId.has(s.cb))
    .map((s): DiagramEdge => {
      const label = labels.get(s.id);
      return {
        data: { caption: flowCaption(s, true), select: () => onSelect([s.id]), path: roundedOrthogonalPath(arrowPolylinePoints(s)),
          labelX: label ? label.x + label.w / 2 : undefined, labelY: label ? label.y + label.h / 2 : undefined },
        id: s.id, source: s.ca!, target: s.cb!, sourceHandle: s.caSide ?? 'e', targetHandle: s.cbSide ?? 'w',
        label: s.text, type: 'architecture', selected: selected.includes(s.id),
        markerEnd: { type: MarkerType.ArrowClosed },
        markerStart: s.arrowDir === 'double' ? { type: MarkerType.ArrowClosed } : undefined,
      };
    });
  const stableEdges=edges.map(edge=>{
    const old=edgeCache.current.get(edge.id);
    return old && JSON.stringify(old)===JSON.stringify(edge)?old:edge;
  });
  useEffect(()=>{edgeCache.current=new Map(stableEdges.map(e=>[e.id,e]));},[stableEdges]);
  function connect({ source, target, sourceHandle, targetHandle }: Connection) {
    if (!source || !target || source === target || byId.get(source)?.isAssessmentRole || byId.get(target)?.isAssessmentRole) return;
    const id = makeShapeIdFactory(shapes, reservedIds)('flow');
    const [edge] = sanitizeShapes([{ id, kind: 'arrow', ca: source, cb: target, caSide: sourceHandle, cbSide: targetHandle, bends: [], text: '' }]);
    onCommit([...shapes, edge]);
  }
  return <ReactFlow className="architecture-flow" nodes={nodes} edges={stableEdges} nodeTypes={nodeTypes} edgeTypes={edgeTypes} connectionMode={ConnectionMode.Loose} elevateNodesOnSelect={false} viewport={viewport}
    minZoom={0.02} maxZoom={8} panOnDrag={false} zoomOnScroll={false} zoomOnPinch={false}
    zoomOnDoubleClick={false} preventScrolling={false} deleteKeyCode={null} multiSelectionKeyCode={null}
    autoPanOnNodeDrag={false} autoPanOnConnect={false}
    onNodesChange={changes => setNodes(current => applyNodeChanges(changes, current))}
    onNodeClick={(_, n) => onSelect([n.id])} onEdgeClick={(_, e) => onSelect([e.id])}
    onPaneClick={() => onSelect([])} onConnect={connect}
    onNodeDragStop={(_, n) => {
      const before = byId.get(n.id);
      if (!before) return;
      const parent = before.parentId ? byId.get(before.parentId) : undefined;
      const dx = n.position.x + (parent?.x ?? 0) - before.x;
      const dy = n.position.y + (parent?.y ?? 0) - before.y;
      onCommit(shapes.map(s => {
        const moves = s.id === n.id || ancestors(s).has(n.id);
        return moves ? moveShape(s, dx, dy) : s;
      }));
    }}
  >
    <Panel position="bottom-left" className="architecture-legend" aria-label="架构图图例">
      <span><i className="target" />分析对象</span>
      <span><i className="vehicle" />整车系统边界</span>
      <span><i className="domain" />功能域 / 信任边界</span>
      <span><i className="orphan" />孤立节点（待确认）</span>
      <span><i className="role" />外部威胁角色</span>
    </Panel>
  </ReactFlow>;
}
