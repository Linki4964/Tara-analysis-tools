const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
// Prefer the workspace dependency directly (also works with Windows UNC paths).
const workspaceTs = path.join(__dirname, '..', '..', 'node_modules', 'typescript', 'lib', 'typescript.js');
const ts = fs.existsSync(workspaceTs) ? require(workspaceTs) : require('typescript');

const file = path.join(__dirname, '..', 'src', 'pages', 'apiConfigUtils.ts');
const emitted = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText;
const utils = {};
new Function('exports', emitted)(utils);

const { compactKeyMask, profileTestPayload, profileTestId, targetFingerprint } = utils;

assert.equal(compactKeyMask('sk-E**************KNTl'), 'sk-E...KNTl');
assert.equal(compactKeyMask('********'), '••••••••');
assert.equal(compactKeyMask('a-possible-unmasked-key'), '••••••••');
assert.equal(compactKeyMask(''), '');
assert.equal(compactKeyMask(undefined), '');

const target = {
  provider: 'openai',
  model: 'example-model',
  base_url: 'https://example.invalid/v1',
  api_key: 'sk-E**************KNTl',
  hasStoredKey: true,
};
const named = profileTestPayload(target, 'Example');
assert.equal(named.api_key, '');
assert.equal(named.original_name, 'Example');
assert.equal(named.keep_key, true);
assert.equal(named.use_env_key, false);
assert.equal(named.base_url, target.base_url);

const environment = profileTestPayload(target);
assert.equal(environment.original_name, undefined);
assert.equal(environment.keep_key, true);
assert.equal(environment.use_env_key, true);
assert.equal(environment.api_key, '');

const local = profileTestPayload({ provider: 'local', model: 'local-model', hasStoredKey: false }, 'Local');
assert.equal(local.keep_key, false);
assert.equal(local.use_env_key, false);
assert.equal(local.api_key, '');

assert.notEqual(profileTestId(), profileTestId('environment'));
assert.notEqual(targetFingerprint(target), targetFingerprint({ ...target, model: 'other-model' }));
assert.notEqual(targetFingerprint(target), targetFingerprint({ ...target, base_url: 'https://other.invalid/v1' }));
console.log('API configuration UI helper checks passed.');
