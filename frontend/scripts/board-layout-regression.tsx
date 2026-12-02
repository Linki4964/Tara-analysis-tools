/** Regression checks for board routing, label presentation and grouped layout. */
import assert from 'node:assert/strict';
import { renderToStaticMarkup } from 'react-dom/server';
import DrawCanvas from '../src/diagram/canvas';
import AssetReviewDrawer from '../src/components/AssetReviewDrawer';
import { assetGroupCounts, matchAssetToShapes } from '../src/diagram/assetReview';
import { buildLocalItemDraft } from '../src/diagram/localItemDraft';
import type { Asset } from '../src/types/tara';
import {
  arrowPolylinePoints, contentBounds, edgeLabels, flattenArchModel, makeArrowShape,
  makeRectShape, makeTextShape, resolveConnectors, TOOL_STYLE, type DrawShape,
} from '../src/diagram/shapes';
import { clearSegment, overlaps } from '../src/diagram/routing';
import { arrangeWithElk } from '../src/diagram/elkLayout';
import { safeCanvasRect, zoomCameraAt, wheelZoomFactor, MIN_CANVAS_ZOOM, MAX_CANVAS_ZOOM, type CanvasCamera } from '../src/diagram/viewport';
import type { ArchModel } from '../src/diagram/types';

const box = (id: string, x: number, y: number, w = 100, h = 80) =>
  makeRectShape('rect', id, x, y, x+w, y+h, TOOL_STYLE.rect);
const a = box('a', 0, 100), b = box('b', 460, 100), obstacle = box('obstacle', 180, 65, 120, 150);
const arrow = (id: string, text: string) => ({
  ...makeArrowShape(id, 100, 140, 460, 140, 'single', TOOL_STYLE.arrowSingle),
  ca: 'a', cb: 'b', caSide: 'e' as const, cbSide: 'w' as const, text,
});
const arrows = [arrow('edge1', 'CAN control messages'), arrow('edge2', 'Service response'), arrow('edge3', 'Diagnostic request')];
const board = resolveConnectors([a, b, obstacle, ...arrows]);
function assertRoute(s: DrawShape, boxes: DrawShape[]) {
  const points = arrowPolylinePoints(s);
  assert.ok(points.length >= 2, 'route contains endpoints');
  for (let i = 1; i < points.length; i++) {
    assert.ok(clearSegment(points[i-1], points[i], boxes), s.id + ' routes around unrelated nodes');
  }
}
for (const s of board.filter(s => s.kind === 'arrow')) assertRoute(s, [obstacle]);
const labels = [...edgeLabels(board).values()];
assert.equal(labels.length, 3);
for (let i = 0; i < labels.length; i++) {
  assert.ok(![a,b,obstacle].some(n => overlaps(labels[i],n)), 'label avoids nodes');
  assert.ok(!labels.slice(0,i).some(l => overlaps(labels[i], l)), 'labels do not overlap');
}
const bounds = contentBounds(board)!;
for (const l of labels) {
  assert.ok(l.x >= bounds.x && l.y >= bounds.y && l.x+l.w <= bounds.x+bounds.w && l.y+l.h <= bounds.y+bounds.h);
}
assert.deepEqual(resolveConnectors(board), board, 'routing is stable');
const moved = resolveConnectors(board.map(s => s.id === 'obstacle' ? { ...s, y: 110 } : s));
for (const s of moved.filter(s => s.kind === 'arrow')) assertRoute(s, [moved.find(s=>s.id==='obstacle')!]);

const html = renderToStaticMarkup(<DrawCanvas shapes={board} tool="select" zoom={1} selectedIds={[]} onSelect={()=>{}} onCommit={()=>{}} />);
assert.equal((html.match(/data-edge-label=/g) ?? []).length, 6, 'caption is rendered both on screen and in export');
assert.ok(/data-edge-label="edge1"><rect[^>]+rx="4" fill="#ffffff"/.test(html), 'opaque rounded label background');

const navbar = {x:0,y:0,w:1360,h:56};
const chat = {x:360,y:760,w:640,h:84};
const log = {x:12,y:68,w:240,h:300};
const toolbox = {x:1232,y:68,w:112,h:430};
const safe = safeCanvasRect(1360,860,{navbar,chat,log,toolbox})!;
assert.ok(safe && ![navbar,chat,log,toolbox].some(o=>overlaps(safe,o)), 'safe area excludes all floating UI');
const collapsed = safeCanvasRect(1360,860,{navbar,chat,log:{...log,w:36,h:36}})!;
assert.ok(collapsed.w > safe.w, 'collapsing panels enlarges safe area');
const narrowLog = {x:12,y:68,w:140,h:190};
const narrowTools = {x:252,y:68,w:112,h:300};
const narrow = safeCanvasRect(380,800,{navbar,chat:{...chat,y:700},log:narrowLog,toolbox:narrowTools})!;
assert.ok(narrow && ![narrowLog,narrowTools].some(o=>overlaps(narrow,o)), 'narrow screen still has clear safe viewport');

// Camera zoom always preserves the world point underneath the pointer.
const anchor = {x: 640, y: 420};
const initialCamera: CanvasCamera = {zoom: 0.85, pan: {x: -120, y: 80}};
let camera = initialCamera;
const world = (c: CanvasCamera) => ({x: (anchor.x-c.pan.x)/c.zoom, y: (anchor.y-c.pan.y)/c.zoom});
const originalWorld = world(camera);
for (const delta of [-100, -3, -14, 40, 100, 170, -400]) {
  camera = zoomCameraAt(camera, camera.zoom * wheelZoomFactor(delta, 0, 800), anchor);
  const next = world(camera);
  assert.ok(Math.abs(next.x-originalWorld.x)<1e-8 && Math.abs(next.y-originalWorld.y)<1e-8,
    'repeated wheel zoom keeps the pointer anchor fixed');
}
assert.ok(wheelZoomFactor(-3,1,800)>1 && wheelZoomFactor(3,1,800)<1, 'line-mode mouse wheels zoom in the correct direction');
assert.ok(wheelZoomFactor(-1,2,800)>1 && wheelZoomFactor(1,2,800)<1, 'page-mode wheel normalized');
assert.equal(zoomCameraAt(camera, 999, anchor).zoom, MAX_CANVAS_ZOOM);
assert.equal(zoomCameraAt(camera, 0, anchor).zoom, MIN_CANVAS_ZOOM);
assert.equal(zoomCameraAt(camera, camera.zoom, anchor), camera);

// Review UI uses the existing labels only and never edits/exports the board.
const matchingBoard = resolveConnectors([
  { ...a, text: 'Temperature sensor' }, { ...b, text: 'Display' },
  arrow('readings', 'Temperature readings'),
]);
const beforeReview = JSON.stringify(matchingBoard);
assert.deepEqual(matchAssetToShapes({assetName:'Display', assetType:'硬件'}, matchingBoard), ['b']);
assert.deepEqual(matchAssetToShapes({assetName:'Temperature readings', assetType:'数据流'}, matchingBoard), ['readings']);
assert.deepEqual(matchAssetToShapes({assetName:'Readings (Temperature sensor→Display)', assetType:'数据流'}, matchingBoard), ['readings']);
assert.deepEqual(matchAssetToShapes({assetName:'Unknown module', assetType:'硬件'}, matchingBoard), []);
assert.equal(JSON.stringify(matchingBoard), beforeReview, 'review matching never changes diagram data');
const highlightHtml = renderToStaticMarkup(<DrawCanvas shapes={matchingBoard} tool="select" zoom={1}
  selectedIds={[]} reviewHighlightIds={['readings']} onSelect={()=>{}} onCommit={()=>{}} />);
assert.equal((highlightHtml.match(/data-review-highlight=/g) ?? []).length, 1, 'highlight appears only in interaction SVG, not export mirror');

const assetTypes = ['数据流','硬件','软件','外部实体','数据'];
const sampleAssets: Asset[] = Array.from({length:21}, (_,i) => ({
  assetId:`AS-${i}`, assetName:`Component ${i}`,
  assetType:assetTypes[i % assetTypes.length],description:'Review description',valueRationale:'',
  securityProperties:{confidentiality:false,integrity:false,availability:false},damageScenarios:[],
}));
const textDraft = buildLocalItemDraft('Sample', matchingBoard);
assert.ok(textDraft.includes('Temperature sensor') && textDraft.includes('Display') && textDraft.includes('Temperature readings'));
assert.ok(textDraft.includes('人工草稿') && textDraft.includes('仅文字摘录'));
assert.equal(JSON.stringify(matchingBoard), beforeReview, 'local draft never changes the source diagram');

const counts = assetGroupCounts(sampleAssets);
assert.equal(counts.全部,21);
assert.equal(counts.数据流,5);
assert.equal(counts.硬件,4);
const noop = () => {};
const reviewHtml = renderToStaticMarkup(<AssetReviewDrawer assets={sampleAssets} status={null} confirmed={false} canvasLink={true}
  matchCount={null} onHighlight={noop} onClose={noop} onAdd={noop} onRemove={noop} onChange={noop} onPropertyChange={noop} saving={false} onConfirm={noop} />);
assert.equal((reviewHtml.match(/class="asset-review-compact-row"/g) ?? []).length,21, 'all assets render in compact rows');
assert.ok(!reviewHtml.includes('<textarea'), 'all rows are collapsed by default');
assert.equal((reviewHtml.match(/aria-expanded="false"/g) ?? []).length,21);
assert.ok(reviewHtml.includes('确认 21 项') && reviewHtml.includes('全部'), 'review badge and count rendered');
const loadingHtml = renderToStaticMarkup(<AssetReviewDrawer assets={sampleAssets} status={{kind:'loading',progressId:'test',detail:'等待结果',elapsedSeconds:30}}
  confirmed={false} canvasLink={true} matchCount={null} onHighlight={noop} onClose={noop} onAdd={noop} onRemove={noop} onChange={noop} onPropertyChange={noop} saving={false} onConfirm={noop}/>);
assert.ok(!loadingHtml.includes('class="asset-review-compact-row"') && !loadingHtml.includes('确认 21 项'), 'loading does not show previous data as current review');

const model: ArchModel = {
  schemaVersion: 1,
  item: { id:'item', name:'Item' },
  boundaries: [{id:'domain',name:'Trust domain',kind:'security_domain'}],
  components: [
    { id:'a', name:'TBOX', category:'hardware', isExternal:false, boundaryId:'domain' },
    { id:'b', name:'Gateway', category:'network', isExternal:false, boundaryId:'domain' },
    { id:'c', name:'External', category:'external', isExternal:true, boundaryId:null },
  ],
  services: [{id:'svc',name:'Service',componentId:'a'}],
  flows: [
    {id:'f1',label:'CAN',arrow:'single',source:{kind:'component',id:'a'},target:{kind:'component',id:'b'}},
    {id:'f2',label:'Connection',arrow:'single',source:{kind:'component',id:'c'},target:{kind:'component',id:'a'}},
  ],
};
const generated = flattenArchModel(model);
const get = (list: DrawShape[], id: string) => { const v = list.find(s => s.id===id); assert.ok(v, id); return v; };
const contained = (outer: DrawShape, inner: DrawShape) =>
  inner.x >= outer.x && inner.y >= outer.y && inner.x+inner.w <= outer.x+outer.w+0.1 && inner.y+inner.h <= outer.y+outer.h+0.1;
async function main() {
  const narrowModel: ArchModel = {
    ...model, boundaries: [], services: [], flows: [],
    components: [
      {...model.components[0], boundaryId: null},
      model.components[2],
      {...model.components[2], id: 'd'},
    ],
  };
  const small = flattenArchModel(narrowModel);
  const smallFrame = get(small,'frame-item');
  assert.ok(!overlaps(smallFrame, get(small,'box-c')) && !overlaps(smallFrame, get(small,'box-d')), 'widened item frame cannot overlap external nodes');
  const next = await arrangeWithElk(generated);
  assert.equal(next.length, generated.length);
  const domain = get(next,'frame-domain'), item = get(next,'frame-item');
  const host = get(next,'box-a'), svc = get(next,'service-label-svc');
  assert.ok(contained(domain,host) && contained(domain,get(next,'box-b')), 'group retains its children');
  assert.ok(contained(item,domain), 'outer frame contains domain');
  assert.ok(!overlaps(item,get(next,'box-c')), 'external node remains outside item frame');
  assert.equal(svc.x-host.x, get(generated,'service-label-svc').x-get(generated,'box-a').x);
  assert.equal(svc.y-host.y, get(generated,'service-label-svc').y-get(generated,'box-a').y);
  const title = get(next,'frame-title-domain');
  assert.equal(title.x-domain.x, get(generated,'frame-title-domain').x-get(generated,'frame-domain').x);
  assert.ok(title.labelBg, 'trust boundary title uses white background');
  for (const edge of next.filter(s => s.kind==='arrow')) {
    assertRoute(edge, next.filter(s => s.kind==='rect' && s.id!==edge.ca && s.id!==edge.cb));
  }
  console.log('PASS: obstacle routing, collision-free labels, export, stable routing and grouped ELK layout');
}
main().catch(error => { console.error(error); process.exitCode = 1; });
