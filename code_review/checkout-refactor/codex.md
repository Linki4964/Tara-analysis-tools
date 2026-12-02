# 代码评审报告

- `model`: `codex`
- `perspective`: `correctness`
- `command`: `review`
- `feature`: `checkout-refactor`
- `target`: `working tree`
- `base`: `HEAD`（`main`）
- `report_language`: `zh-CN`
- `created_at`: `2026-12-02T06:55:13.155Z`

## 评审范围

`checkout-refactor` 是本次报告的目录名。评审以当前 TARA 工作区相对 `HEAD` 的未提交改动为准，重点检查资产确认、分析批次持久化、历史恢复和 Excel 导出之间的数据衔接。

## 发现

### RF-001 · 重试失败的旧路径仍会进入本轮风险处置和导出

- `severity`: `high`
- `status`: `open`
- `status_label`: 待处理
- `affected_files`: `backend/services/run_store.py:62–69`、`backend/api/routes.py:808–817`、`frontend/src/App.tsx:234–242, 692–704, 805–835`
- `evidence`: 批次失败时，合并函数保留已保存的路径，并追加跳过记录。API 返回路径时只检查关联威胁是否在当前请求中。前端一键分析只要收到非空路径，就会继续生成风险处置。历史恢复也会直接装载保存的路径。内存样例确认，同一威胁可以同时出现在返回的旧路径和跳过记录中。
- `risk`: 旧路径可能被当成本轮结果，进入风险处置和 Excel 报告。
- `suggested_fix`: 保留历史检查点供恢复，同时在本轮可用结果中排除失败威胁的旧路径，并让历史恢复、风险处置和导出使用一致的可用性规则。
- `suggested_tests`: 先保存两个威胁的路径，重跑时让一个成功、一个失败。验证失败项仍有历史记录，且其旧路径未进入本轮风险处置或导出。再验证重新打开项目时行为一致。

### RF-002 · 批次结果重排会把已有 ID 绑定到不同记录

- `severity`: `high`
- `status`: `open`
- `status_label`: 待处理
- `affected_files`: `backend/services/run_store.py:71–87, 144–167`、`frontend/src/App.tsx:234–242, 716–725`
- `evidence`: 攻击路径和风险处置的批次合并都按数组下标复用旧 ID。内存样例将两个路径的顺序对调后，原先分配给第一条路径的 ID 改为指向第二条。项目恢复时，第 4 步路径和第 5 步风险处置分别从保存的数据中装载，旧处置仍按路径 ID 关联。
- `risk`: 重新生成路径后，同一个 ID 可能代表另一条路径。如第 5 步尚未重算，旧的风险处置可能被关联到不同路径。
- `suggested_fix`: 通过可验证的业务标识匹配同一条记录。无法可靠匹配时分配新 ID，并标记受影响的下游记录需要重新计算。
- `suggested_tests`: 生成两条路径及其处置，交换路径顺序后重跑第 4 步并重新打开项目，确认处置关联仍正确。覆盖路径被替换或删除的情形。

### RF-003 · 资产保存接受下游无法读取的损害场景条目

- `severity`: `medium`
- `status`: `open`
- `status_label`: 待处理
- `affected_files`: `backend/api/routes.py:386–417, 650–660`
- `evidence`: 保存接口仅检查 `damageScenarios` 是列表，随后将资产标为已确认并持久化。损害场景分析在收集现有场景 ID 时直接调用每个条目的 `.get()`。例如列表中的 `null` 可以通过保存校验，后续读取则会抛出异常。
- `risk`: 资产保存可以返回成功，重新打开项目再分析时却遇到服务端错误。
- `suggested_fix`: 在保存和生成入口复用结构化校验，检查损害场景条目的形状与 ID，并为已存在的无效记录返回可操作的验证错误。
- `suggested_tests`: 用包含 `null` 的场景列表保存资产，断言返回 422 且不写入。再用有效列表验证保存与重新加载后的分析可用。

## 评审备注

- 单一评审者。RF-001 和 RF-002 已用独立于数据库和模型服务的内存样例验证，RF-003 来自静态检查。
- 本次未运行完整回归。上面的测试项用于验证后续修复。
