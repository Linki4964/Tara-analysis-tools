const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const rootRequire = require('node:module').createRequire(path.join(__dirname, '..', '..', 'package.json'));
const React = rootRequire('react');
const { renderToStaticMarkup } = rootRequire('react-dom/server');
const ts = rootRequire('typescript');

const file = path.join(__dirname, '..', 'src', 'components', 'ItemRecognitionDrawer.tsx');
const emitted = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, jsx: ts.JsxEmit.ReactJSX },
}).outputText;
const exportsObject = {};
new Function('require', 'exports', emitted)(rootRequire, exportsObject);
const Drawer = exportsObject.default;
const noop = () => {};
const item = {itemId:'ITEM-001', itemName:'Temperature display', description:'Display measurement', functions:[
  {functionId:'FNC-001', functionName:'Show temperature', description:'Display the temperature value'},
]};
const html = (props={}) => renderToStaticMarkup(React.createElement(Drawer, {
  items:[], analyzing:false, canAnalyze:true, error:'', matchCount:null, onAnalyze:noop, onClose:noop, onHighlight:noop, ...props,
}));
const empty = html();
assert.ok(empty.includes('相关项识别') && empty.includes('AI 解析') && empty.includes('等待解析相关项'));
assert.ok(!empty.includes('资产审核'));
assert.ok(!empty.includes('disabled'), 'initial parse command is available with a drawn board');
assert.ok(html({canAnalyze:false}).includes('disabled'), 'empty board cannot send an analysis request');
const populated = html({items:[item]});
assert.ok(populated.includes('Temperature display') && populated.includes('1 个相关项') && populated.includes('1 个子功能'));
assert.equal((populated.match(/aria-expanded="false"/g) || []).length, 1);
const loading = html({items:[item], analyzing:true});
assert.ok(loading.includes('disabled') && loading.includes('上次识别结果'));
const failed = html({items:[item], error:'测试错误'});
assert.ok(failed.includes('已保留上次识别结果') && failed.includes('Temperature display'));

// Prevent reintroducing automatic asset generation from the canvas handler.
const app = ts.createSourceFile('App.tsx', fs.readFileSync(path.join(__dirname, '..', 'src', 'App.tsx'), 'utf8'), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
let handler;
function visit(node) {
  if (ts.isFunctionDeclaration(node) && node.name?.text === 'handleDiagramItemExtraction') handler = node;
  ts.forEachChild(node, visit);
}
visit(app);
assert.ok(handler?.body, 'canvas item handler exists');
const body = handler.body.getText(app);
assert.ok(body.includes('taraApi.extractDiagramItems'));
assert.ok(!body.includes('requestDiagramAssets') && !body.includes('generateAssets'), 'parsing related items never automatically generates assets');
console.log('Item recognition drawer and isolated request checks passed.');
