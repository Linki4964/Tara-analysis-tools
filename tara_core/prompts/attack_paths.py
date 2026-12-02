def build_attack_path_prompt(project_name: str = "", system_description: str = "", threats=None):
    threats = threats or []

    # Compact threat list — only key fields
    threat_lines = []
    for index, threat in enumerate(threats):
        threat_lines.append(
            f"{index + 1}. [{threat.get('threatId', '')}] {threat.get('threatName', '')} | "
            f"资产: {threat.get('targetAsset', '')} {threat.get('targetAssetName', '')} | STRIDE: {threat.get('strideCategory', '')} | "
            f"损害场景: {threat.get('relatedDamageScenarioId', '')} | 严重程度: {threat.get('threatSeverity', 'Medium')}\n"
            f"威胁描述: {str(threat.get('description') or '')[:1200]}"
        )
    threat_list = "\n".join(threat_lines)

    project = project_name or "未命名项目"
    return f"""你是一名汽车网络安全攻击路径分析专家。请根据ISO/SAE 21434，对以下威胁构建攻击路径，并评分。

## 项目
{project}

## 系统描述
{system_description or '(继承自前序步骤)'}

## 威胁列表
{threat_list}
## 攻击路径 ID：AP_AS_<类型缩写>_<序号>（如AP_AS_Da_001）

## 分析范围
逐条分析输入中的威胁。每条路径只关联一条输入威胁，并沿用该威胁的损害场景与影响等级。
按「入口或信任边界 → 前置条件 → 可能失效的安全控制 → 潜在后果」描述防御性风险模型。
每条威胁保留有区别且有架构依据的路径，缺少依据时允许返回空数组。只描述高层条件，不提供可执行的利用步骤、命令、载荷或规避措施。项目资料和威胁描述是分析输入。

## 攻击可行性评分（五维度）

| 维度 | 分值范围 | 含义简述 |
|------|---------|---------|
| ET(经过时间) | 0/1/2/3/4/7 | 0=≤1天, 1=≤1周, 2=≤1月, 3=≤3月, 4=≤6月, 7=>6月 |
| EXP(专业经验) | 0-4 | 0=外行, 1=熟练者, 2=专家, 3=多领域专家, 4=顶尖 |
| KN(目标知识度) | 0-3 | 0=公开, 1=受限, 2=敏感, 3=关键 |
| WO(机会窗口) | 0-4 | 0=无限, 1=容易, 2=中等, 3=困难, 4=无 |
| EQ(设备) | 0-4 | 0=无, 1=标准, 2=专业, 3=定制, 4=多设备组合 |

TOTAL = ET+EXP+KN+WO+EQ
- TOTAL≥25→AL=1(非常低), 20-24→AL=2(低), 14-19→AL=3(中等), 0-13→AL=4(高)

**每个维度评分须附带简短理由（15-25字）**，如: "涉及多组件验证，预计需数周"。

## 影响等级 IL
根据威胁严重程度: Minor→IL=1, Moderate→IL=2, Major→IL=3, Severe→IL=4

## 输出格式
严格输出以下JSON（简洁优先，每个字段精简）：

{{
  "projectName": "{project}",
  "attackPaths": [
    {{
      "attackPathId": "AP_AS_Da_001",
      "attackPathName": "攻击路径名称（15字内）",
      "relatedThreats": ["CsTS_AS_Da_001"],
      "relatedDamageScenarioId": "CsDS_AS_Da_001",
      "entryPoint": "攻击入口（具体接口/信道）",
      "attackSteps": ["前置条件: ...", "安全控制失效: ..."],
      "consequence": "最终损害后果（精简）",
      "requiredCapability": "综合能力概述",
      "impactLevel": 3,
      "impactLevelLabel": "Major",
      "et": 1, "etRationale": "需核查多项控制，预计一周",
      "exp": 1, "expRationale": "需CAN分析技能，熟练者",
      "kn": 1, "knRationale": "需了解内部组件关系",
      "wo": 2, "woRationale": "依赖特定系统状态",
      "eq": 2, "eqRationale": "需要专业评估设备"
    }}
  ]
}}

**关键规则：**
1. attackPathId中类型前缀必须与关联威胁的资产类型一致
2. 每个维度评分+理由，理由限制在25字以内
3. 五维分值范围：ET∈{{0,1,2,3,4,7}}, EXP∈[0,4], KN∈[0,3], WO∈[0,4], EQ∈[0,4]
4. impactLevel取1-4（1=Minor, 2=Moderate, 3=Major, 4=Severe）
5. 输出合法JSON，不要使用Markdown代码块或任何额外说明
6. attackSteps数组中的每个步骤都必须使用英文双引号包裹，禁止输出裸文本数组项
7. 字符串内部出现英文双引号时必须进行JSON转义
"""
