# 代码评审报告

- `model`: `deepseek`
- `perspective`: `correctness / persistence / tests`
- `command`: `review`
- `feature`: `checkout-refactor`
- `target`: `working tree`
- `base`: `HEAD`（`main`）
- `report_language`: `zh-CN`
- `created_at`: `2026-12-02T15:12:25+08:00`

## 评审范围

评审当前工作区相对 `HEAD` 的未提交改动（25 个修改文件 + 2 个新增组件，约 +1479/−381），重点覆盖：

- 资产识别拆分（`generate_diagram_assets`、`identifyOnly`、CIA 属性校验、手工内联编辑）。
- 损害场景独立步骤（新 `/generate-damage-scenarios`、S/F/O/P 校验、场景 ID 分配）。
- 威胁/攻击路径/风险处置的分批执行与增量持久化（`merge_attack_path_batch`、`merge_risk_treatment_batch`、`_save_analysis_batch`）。
- 前端步骤从 6 步扩展为 7 步、跳过项提示、断点恢复、批量进度流。
- 逐条风险处置的评分来源（`score_risk_from_sources`）与 Excel 导出的数据衔接。

验证基线：`python -m unittest discover -s tests -q` 共 127 个测试全部通过；`node_modules/.bin/tsc -b frontend` 退出码 0。未执行数据库联调和真实 LLM 端到端流程。评审中的 RF-DS-001/002/003 另用 `merge_attack_path_batch` / `merge_risk_treatment_batch` 的内存样例独立复现。

## 发现

### RF-DS-001 · 失败的威胁仍会把上一轮攻击路径作为本轮结果返回并导出

- `severity`: `high`
- `status`: `open`
- `status_label`: 待处理
- `affected_files`: `backend/services/run_store.py:62–89`、`backend/api/routes.py:808–816`、`frontend/src/App.tsx:234–237, 681–687, 698–708, 806–810`
- `evidence`: `merge_attack_path_batch` 在 `failure is not None` 时只追加跳过记录，不删除该威胁已保存的旧路径；随后 `analyze_attack_path_batches` 只按 `active_threats` 过滤，失败威胁仍属于 active，因此旧路径照常返回。内存样例：先保存 T1 路径 P1，之后让 T1 失败，返回的 `attackPaths` 仍为 `[('P1', 'AP_AS_Hw_001')]`，同时 `skippedThreats` 含 T1。前端 `handleGenerateAttackPaths` 直接 `setAttackPaths(data.attackPaths)`；导出使用同一份 `attackPaths` 状态。
- `risk`: 用户看到并导出的攻击路径并不属于本轮成功的威胁；后续风险处置可对这些陈旧路径继续生成处置方案，形成与当前威胁分析不一致的 TARA 报告。
- `suggested_fix`: 失败威胁的旧路径只保留在历史检查点中，不进入“本轮可用结果”。可在 `merge_attack_path_batch` 失败分支把该威胁路径移入单独的 `stalePaths`/历史字段，或在 `analyze_attack_path_batches` 返回值中按 `skippedThreats` 排除，并让断点恢复与导出复用同一可用性规则。
- `suggested_tests`: 保存两条威胁路径，重跑时令其中一条失败：断言返回的 `attackPaths` 不含失败威胁的旧路径，`skippedThreats` 含该威胁；重新打开项目并导出，断言同样不含旧路径。

### RF-DS-002 · 批次合并按下标复用旧 ID，重排后同一 ID 指向不同业务记录

- `severity`: `high`
- `status`: `open`
- `status_label`: 待处理
- `affected_files`: `backend/services/run_store.py:71–89, 144–170`、`backend/api/routes.py:752–816, 852–920`、`frontend/src/App.tsx:234–242, 710–728`
- `evidence`: 攻击路径与风险处置都按数组下标把 `existing[index]` 的旧 ID 赋给新记录。内存样例：第一次生成 `Path A→AP_AS_Hw_001、Path B→AP_AS_Hw_002`；LLM 以 `[Path B, Path A]` 顺序重跑后变成 `Path B→AP_AS_Hw_001、Path A→AP_AS_Hw_002`。风险处置同样复现：`Ctrl A/RT-001、Ctrl B/RT-002` 重排后两人互换 ID。
- `risk`: 第 5 步未重算时，旧风险处置、CsGO/CsCL 编号会挂到另一条攻击路径上；Excel 与页面显示出现跨路径错配，且很难在人工审核中发现。
- `suggested_fix`: 改用可验证的业务标识匹配记录（如 `relatedThreats + entryPoint + attackPathName` 或步骤内容哈希）；无法可靠匹配时分配新 ID，并把受影响的下游记录标记为待重算，禁止按下标复用。
- `suggested_tests`: 生成两条路径及其处置，交换 LLM 返回顺序重跑第 4 步，断言处置仍关联原路径；覆盖路径被替换/删除的情形。

### RF-DS-003 · 已移除威胁/路径的旧记录从不清理，项目重载后旧结果复活

- `severity`: `medium`
- `status`: `open`
- `status_label`: 待处理
- `affected_files`: `backend/services/run_store.py:62–170`、`backend/api/routes.py:808–816, 914–920`、`frontend/src/App.tsx:234–242, 660–670, 795–810`
- `evidence`: 合并函数只替换/追加本次传入的 threat/path，从不删除已不在输入中的记录。内存样例：先保存 T1、T2 两条路径，之后只重跑 T1，持久化快照仍保留 T2 的 P2；接口返回值会按 active 集合过滤，但写入 step 4 的整份快照包含 P2，重新打开项目时 `setAttackPaths(data.attackPaths)` 不做任何过滤（只有 step 5 按 `skippedPaths` 过滤处置）。重跑威胁分析时前端也不清空 `attackPaths`/`riskTreatments`。
- `risk`: 重新分析威胁或攻击路径后，旧项目重新加载会混入上一轮的路径与处置措施，Excel 报告可能同时包含两代结果；删除资产后同样会残留该资产的威胁/路径。
- `suggested_fix`: 在 `_save_analysis_batch` 的锁内按本次提交的 threat/path 集合裁剪现存记录（或显式标记 `inactive`，读取时默认过滤）；上游步骤重跑时清空/失效下游 step 并通知前端清空对应状态。
- `suggested_tests`: 保存 T1/T2 两条路径后仅重跑 T1，断言 step 4 快照不再含 T2 路径；重载项目断言 UI 与导出均一致。覆盖重跑威胁分析后旧攻击路径不再出现。

### RF-DS-004 · 保存资产接口只校验容器类型，损害场景条目与资产编号可含非法值

- `severity`: `medium`
- `status`: `open`
- `status_label`: 待处理
- `affected_files`: `backend/api/routes.py:387–417, 650–670`、`frontend/src/App.tsx:1550–1610`、`frontend/src/components/AssetReviewDrawer.tsx`
- `evidence`: `save_run_assets` 只检查 `damageScenarios` 是 `list`；`analyze_damage_scenarios` 直接对每个条目调用 `.get("scenarioId")`（`routes.py:657`），例如 `damageScenarios: [null]` 可以保存成功，之后生成损害场景时抛 `AttributeError`。前端 `DamageScenarioResults` 对条目做 `scenario.scenarioId` 访问，重载后会直接渲染崩溃。同时接口未校验 `assetId` 唯一性/非空。
- `risk`: 资产保存可以成功，但重载/继续分析时出现服务端 500 或页面白屏；重复 `assetId` 会让威胁与场景关联产生歧义。
- `suggested_fix`: 在保存入口复用结构化校验（至少要求每个场景为 dict 且 `scenarioId/scenarioName/affectedProperty` 为非空字符串、评分为非负整数），并校验 `assetId` 唯一；非法数据返回 422，读取旧数据时做规范化/跳过。
- `suggested_tests`: 用 `[null]` 场景保存资产，断言 422 且不写入；用重复 `assetId` 保存，断言 422；有效数据保存后重载并生成损害场景成功。

### RF-DS-005 · 资产/损害场景/威胁阶段首个失败即整批中止，与攻击路径/风险处置的逐条跳过不一致

- `severity`: `medium`
- `status`: `open`
- `status_label`: 待处理
- `affected_files`: `tara_core/services.py:167–225`、`backend/api/routes.py:650–700, 703–741`（对照 `752–816, 852–920`）
- `evidence`: `generate_diagram_assets` 任意一个资产失败即抛错，整份资产清单丢弃；`analyze_damage_scenarios` 在第一个失败资产处 `return {"success": False}`，已完成资产的结果不保存；`analyze_threat_batches` 同样在第一个失败资产处整批返回。相反，攻击路径与风险处置会记录 `skippedThreats`/`skippedPaths` 并保存已完成部分。
- `risk`: 一次 LLM 超时/格式错误会让已经执行了很久的多资产、多威胁阶段全部作废，用户必须整批重跑；项目里已有的中间结果无法保留。
- `suggested_fix`: 统一采用“逐条跳过 + 保存已完成部分 + 返回跳过列表”的策略（或按条目重试一次），并为资产/威胁阶段增加对应的 `skippedAssets` 提示；同时对整批失败给出可继续的下一步。
- `suggested_tests`: 三个资产的批量分析中令第二个失败：断言其余资产结果已保存并返回，失败资产出现在跳过列表；重新进入页面可继续。

### RF-DS-006 · 非 identifyOnly 路径的默认场景 ID 在每个资产内重置，跨资产可能重复

- `severity`: `low`
- `status`: `open`
- `status_label`: 待处理
- `affected_files`: `tara_core/services.py:290–315`、`backend/api/routes.py:657–658, 828–849`
- `evidence`: `generate_assets` 的 `for scenario_index, scenario in enumerate(...)` 在每个资产内从 0 开始，LLM 未给 `scenarioId` 时默认生成 `CsDS_AS_UNK_001`；多个资产会得到相同默认 ID。新的 `risk_treatment_sources` 要求“损害场景编号唯一”，重复 ID 会使相关攻击路径被跳过（“缺失或编号不唯一”）。
- `risk`: 直接调用 `/api/generate-assets`（不带 `identifyOnly`）或历史项目中的重复场景 ID 会让风险处置静默跳过路径；当前 UI 主流程因 `identifyOnly: true` 暂不触发。
- `suggested_fix`: 场景 ID 由服务端按全局序号或资产前缀统一分配，不要依赖每个资产内的 `scenario_index`；读取旧数据时对重复 ID 做去重/重编号。
- `suggested_tests`: 用两个资产、LLM 返回无 `scenarioId` 的场景生成资产，断言所有 `scenarioId` 全局唯一；再断言风险处置可匹配到每条路径。

### RF-DS-007 · 手工新增资产 ID 可能重复，且 `AS_MAN` 前缀不被威胁编号识别

- `severity`: `low`
- `status`: `open`
- `status_label`: 待处理
- `affected_files`: `frontend/src/App.tsx:608–616`、`tara_core/services.py:349–352`
- `evidence`: `addPendingAsset` 用 `AS_MAN_${current.length + 1}` 生成编号：3 个资产时删除中间一个再新增，会再次生成 `AS_MAN_003`；`threat_asset_prefix` 只识别 `AS_(Da|Hw|Sw|Ee|Dt)_`，`AS_MAN_001` 会回退到资产类型前缀（如 `Dt`），与资产编号不一致。
- `risk`: step 2 可出现重复 `assetId`，威胁/场景引用产生歧义；威胁编号前缀与资产编号不一致，影响人工追溯。
- `suggested_fix`: 用当前最大后缀 + 1 生成唯一编号（必要时循环避让），并让 `threat_asset_prefix` 同时识别 `MAN` 或改为显式由 `assetType` 推导。
- `suggested_tests`: 新增 3 个资产、删除中间项再新增，断言 3 个 `assetId` 唯一；对 `AS_MAN_*` 资产断言威胁编号前缀符合预期。

### RF-DS-008 · 存在跳过项时运行永远不会标记为完成

- `severity`: `low`
- `status`: `open`
- `status_label`: 待处理
- `affected_files`: `frontend/src/App.tsx:347–354, 710–730, 795–835`
- `evidence`: `persistAfterStep` 只在 `stepNumber === 5` 时调用 `completeRun`，而调用方又要求 `!skippedRiskPaths.length && !skippedAttackThreats.length`；一键分析同样只在零跳过时 `completeRun(runId)`。只要有一条威胁/路径被跳过，完整分析结束后项目在历史列表中仍显示为草稿。
- `risk`: 用户已完成并导出报告，但项目状态长期显示未完成，容易误以为结果未保存；若这是刻意行为，也缺少明确提示。
- `suggested_fix`: 明确产品语义：要么在存在跳过项时仍标记完成并记录 `skipped` 元数据，要么在 UI 中明确显示“完成但有 N 项跳过”。
- `suggested_tests`: 模拟一条威胁被跳过，完成分析后断言项目状态与提示符合约定。

### RF-DS-009 · 新增的批量合并、增量持久化与损害场景逻辑没有自动化测试

- `severity`: `medium`
- `status`: `open`
- `status_label`: 待处理
- `affected_files`: `tests/test_asset_request_status.py`（仅新增进度回调断言）、`backend/services/run_store.py`、`backend/api/routes.py`、`tara_core/services.py`
- `evidence`: 本次改动新增了 `merge_attack_path_batch`、`merge_risk_treatment_batch`、`_save_analysis_batch`、三个新的批量路由与 `/generate-damage-scenarios`，但测试目录没有覆盖这些函数或接口；修改后的 127 个既有测试全部通过，只说明旧行为未回归。
- `risk`: RF-DS-001/002/003 这类跨步骤一致性问题没有任何自动化护栏，后续重构极易复发。
- `suggested_fix`: 为合并函数增加纯内存单测（含失败、重排、删除、旧数据多 `relatedThreats` 等场景）；为 `/runs/{id}/assets` 和新批量路由增加 FastAPI 集成测试；补前端 `InlineAssetText`/步骤恢复的回归用例。
- `suggested_tests`: 见 RF-DS-001～003 的测试项；另加 `scenarioId` 唯一性与 `save_run_assets` 非法输入 422 的用例。

### RF-DS-010 · 损害场景保存冲突返回 503，且生成结果被丢弃

- `severity`: `low`
- `status`: `open`
- `status_label`: 待处理
- `affected_files`: `backend/api/routes.py:690–697`、`backend/services/run_store.py:121–129`
- `evidence`: `save_asset_damage_scenarios` 在资产与库中快照不一致时抛 `ValueError("项目中的资产已更新…")`，`analyze_damage_scenarios` 用统一的 `except Exception` 把它包装成 `statusCode: 503` 的“损害场景保存失败”。此时 LLM 已生成成功，但结果全部丢弃；503 也不是合适的冲突语义。
- `risk`: 用户在资产被其他会话修改时会拿到误导性的“保存失败/服务不可用”，需要重跑整个生成过程。
- `suggested_fix`: 区分冲突与真实故障：冲突返回 409/422 并携带“请重新载入”的可操作提示；可选地返回已生成结果供用户复制。
- `suggested_tests`: 在生成期间修改 step 2 资产，断言返回 409 且提示重新载入，而非 503。

## 评审备注

- 单一评审者（deepseek）。RF-DS-001/002 与 `codex.md` 的 RF-001/002 指向同一问题，本轮已用独立内存样例复现确认；RF-DS-004 与 codex RF-003 部分重叠。
- RF-DS-003 的根因是“检查点式增量持久化没有配套的失效/裁剪机制”，与 RF-DS-001/002 共享 `merge_*` 设计；建议综合评审时合并处理，避免只修返回值而继续在数据库里累积旧记录。
- 未运行数据库联调、真实 LLM 调用和浏览器交互，因此 RF-DS-003/005/008 的运行时表现基于代码与纯函数复现，未做端到端验证。
- 仓库 `code_review/` 目前未被 `.gitignore` 忽略（`git status` 显示 `?? code_review/`）。按 review-forge 约定建议加入 `.gitignore`，是否修改请由用户决定。
- 架构图相关的孤立节点/待确认标记被移除（`DomainCanvas.tsx`、`canvas.tsx`、`shapes.ts`、`Diagram.tsx`）符合提交意图，未作为缺陷记录。
