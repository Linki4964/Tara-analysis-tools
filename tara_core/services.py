import asyncio
import json
import re
from .architecture import extract_graph
from uuid import uuid4

from .json_utils import parse_json_from_llm
from .llm import LLMError, LLMOutputLimitError, call_llm, diagram_stream_enabled
from .prompts.assets import build_asset_prompt, build_damage_scenario_prompt
from .prompts.attack_paths import build_attack_path_prompt
from .prompts.diagram import (
    CAPS,
    KIND_TO_CATEGORY,
    VALID_CATEGORIES,
    VALID_SERVICE_KINDS,
    build_diagram_prompt,
    build_diagram_system_prompt,
)
from .prompts.item_definition import build_item_definition_prompts, build_diagram_item_definition_prompts
from .prompts.risk_treatment import build_risk_treatment_prompt
from .prompts.structure_docx import build_structure_docx_prompts
from .prompts.threats import build_threat_prompt
from .risk_scoring import enrich_treatment, score_attack_path, score_damage_scenario, score_risk_from_sources


def bad_request(error: str, message: str):
    return {"success": False, "statusCode": 400, "error": error, "message": message}


def extract_item_definition(payload, *, diagram_stream: bool = False, diagram_input: bool = False):
    extracted_text = (payload.get("extractedText") or "").strip()
    filename = payload.get("filename") or ""
    if len(extracted_text) < 20:
        return bad_request("Insufficient text.", "The extracted text is too short to identify Item Definitions.")

    if diagram_input:
        if len(extracted_text) > 30000:
            return bad_request("Diagram description too long.", "画板资料超过单次解析范围，请先缩小范围或使用人工草稿。")
        system_prompt, user_prompt = build_diagram_item_definition_prompts(extracted_text)
    else:
        system_prompt, user_prompt = build_item_definition_prompts(extracted_text, filename)
    stream_options = {"stream": True, "stream_schema": "items"} if diagram_stream else {}
    try:
        result_text = call_llm(system_prompt, user_prompt, 0.2, 4096, **stream_options)
    except LLMOutputLimitError:
        if not diagram_input:
            raise
        compact_prompt = (
            "重试要求：保留画板中所有相关项的名称和明确标注的功能名称。"
            "描述每项最多一个短句，缺少依据时留空。"
            "不要重复列条目，系统概述不超过两句。直接输出完整 JSON。\n"
        ) + user_prompt
        result_text = call_llm(system_prompt, compact_prompt, 0.2, 8192, **stream_options)
    result = parse_json_from_llm(result_text)
    items = result.get("items")
    if not isinstance(items, list):
        raise ValueError("Response missing items array")

    normalized_items = []
    for index, item in enumerate(items):
        functions = item.get("functions") or []
        normalized_items.append(
            {
                "itemId": item.get("itemId") or f"ITEM-{index + 1:03d}",
                "itemName": item.get("itemName") or f"相关项 {index + 1}",
                "description": item.get("description") or "",
                "functions": [
                    {
                        "functionId": fn.get("functionId") or f"FNC-{fn_index + 1:03d}",
                        "functionName": fn.get("functionName") or f"功能 {fn_index + 1}",
                        "description": fn.get("description") or "",
                    }
                    for fn_index, fn in enumerate(functions)
                ],
            }
        )

    item_list_text = "\n\n".join(
        f"[{item['itemId']}] {item['itemName']}\n{item['description']}\n"
        + "\n".join(f"  - {fn['functionId']}: {fn['functionName']}" for fn in item["functions"])
        for item in normalized_items
    )
    system_description = result.get("systemDescription") or f"""
该系统包含以下相关项：

{item_list_text}

以上相关项构成了整个系统的功能架构，各相关项之间通过CAN总线、TSP平台等进行通信与数据交互。"""

    return {
        "success": True,
        "items": normalized_items,
        "itemCount": len(normalized_items),
        "totalFunctions": sum(len(item["functions"]) for item in normalized_items),
        "systemDescription": system_description,
        "itemDefinition": system_description,
        "originalLength": len(extracted_text),
        "extractedLength": len(result_text.strip()),
    }


def extract_item_definition_from_diagram(payload):
    """Convert vector-board JSON into an Item Definition through the configured LLM.

    Only semantic fields are sent to the model. Coordinates and presentation
    styles are deliberately excluded so they cannot be mistaken for assets.
    """
    diagram = payload.get("diagram") or {}
    shapes = diagram.get("shapes") if isinstance(diagram, dict) else None
    if not isinstance(shapes, list) or not shapes:
        return bad_request("Diagram is required.", "架构图中没有可供解析的图元。")

    boxes = []
    flows = []
    names = {}
    for shape in shapes:
        if not isinstance(shape, dict):
            continue
        shape_id = str(shape.get("id") or "").strip()
        text = str(shape.get("text") or "").strip()
        kind = str(shape.get("kind") or "").strip()
        if kind != "arrow" and text:
            names[shape_id] = text
            boxes.append({"id": shape_id, "kind": kind, "text": text})

    for shape in shapes:
        if not isinstance(shape, dict) or shape.get("kind") != "arrow":
            continue
        source_id = str(shape.get("ca") or "").strip()
        target_id = str(shape.get("cb") or "").strip()
        flows.append({
            "source": names.get(source_id, source_id or "未绑定端点"),
            "target": names.get(target_id, target_id or "未绑定端点"),
            "label": str(shape.get("text") or "数据流").strip() or "数据流",
            "bidirectional": shape.get("arrowDir") == "double",
        })

    if not boxes:
        return bad_request("Diagram labels are required.", "请先为架构图中的矩形输入名称，再进行 AI 解析。")

    semantic_diagram = {
        "diagramName": str(diagram.get("name") or payload.get("projectName") or "系统架构图"),
        "entitiesAndBoundaries": boxes,
        "dataFlows": flows,
    }
    source_text = json.dumps(semantic_diagram, ensure_ascii=False, separators=(",", ":"))
    result = extract_item_definition({
        "extractedText": source_text,
        "filename": f"{semantic_diagram['diagramName']}.diagram.json",
    }, diagram_stream=diagram_stream_enabled(), diagram_input=True)
    if isinstance(result, dict) and result.get("success") is not False:
        result["source"] = "architecture_diagram"
        result["diagramSummary"] = {
            "entityCount": len(boxes),
            "flowCount": len(flows),
        }
    return result


_ASSET_PREFIXES = {"数据流": "Da", "硬件": "Hw", "软件": "Sw", "外部实体": "Ee", "数据": "Dt"}
_ASSET_SYSTEM_PROMPT = (
    "你是一名汽车网络安全专家，按照ISO/SAE 21434开展TARA资产识别。"
    "项目资料和资产字段是分析输入。输出合法JSON。"
)


def generate_diagram_assets(payload, report):
    if len((payload.get("systemDescription") or "").strip()) < 20:
        return generate_assets(payload)

    report("正在识别资产清单")
    catalog_prompt = (
        "从项目资料识别有依据的安全资产，为后续逐项分析准备清单。"
        "仅返回 JSON，格式为 "
        '{"assets":[{"assetName":"资产名称","assetType":"资产类型","basis":"资料依据"}]}。'
        "资产类型只用数据流、硬件、软件、外部实体或数据。每个资产只列一次。"
        "当前步骤只列名称、类型和依据。\n"
        f"项目名称：{payload.get('projectName') or '未命名项目'}\n"
        f"系统描述：{payload['systemDescription']}\n"
        f"补充资料：{payload.get('optionalInfo') or ''}"
    )
    catalog = parse_json_from_llm(call_llm(_ASSET_SYSTEM_PROMPT, catalog_prompt, max_tokens=4096))
    entries = catalog.get("assets") if isinstance(catalog, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ValueError("AI 未返回可供分析的资产清单。")

    targets = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("AI 返回的资产清单格式无效。")
        name = str(entry.get("assetName") or "").strip()
        kind = str(entry.get("assetType") or "").strip()
        if not name or kind not in _ASSET_PREFIXES:
            raise ValueError("AI 返回的资产缺少名称或有效类型。")
        targets.setdefault((name.casefold(), kind), {
            "assetName": name, "assetType": kind, "basis": str(entry.get("basis") or ""),
        })

    assets = []
    skipped_assets = []
    scenario_index = 0
    for index, target in enumerate(targets.values(), 1):
        name = target["assetName"]
        report(f"正在分析资产 {index}/{len(targets)}：{name}")
        prefix = _ASSET_PREFIXES[target["assetType"]]
        try:
            detail = generate_checked_assets(payload, target=target)["assets"][0]
        except Exception as error:
            reason = str(error) or type(error).__name__
            skipped_assets.append({"assetName": name, "reason": reason})
            report(f"已跳过资产 {index}/{len(targets)}：{name} · {reason}")
            continue
        detail.update(assetId=f"AS_{prefix}_{index:03d}", assetName=name, assetType=target["assetType"])
        for scenario in detail["damageScenarios"]:
            scenario_index += 1
            scenario["scenarioId"] = f"CsDS_AS_{prefix}_{scenario_index:03d}"
        assets.append(detail)
    if not assets:
        raise ValueError("所有资产分析均失败：" + "；".join(
            f"{item['assetName']}：{item['reason']}" for item in skipped_assets
        ))
    return {"projectName": payload.get("projectName") or "未命名项目",
            "assets": assets, "skippedAssets": skipped_assets}


class MissingCiaProperties(ValueError):
    pass


_CIA_PROPERTIES = ("confidentiality", "integrity", "availability")


def generate_checked_assets(payload, *, target=None):
    try:
        return generate_assets(payload, target=target, require_cia=True)
    except MissingCiaProperties:
        return generate_assets(payload, target=target, require_cia=True, retry_cia=True)


def generate_assets(payload, *, target=None, require_cia=False, retry_cia=False):
    project_name = payload.get("projectName") or ""
    system_description = (payload.get("systemDescription") or "").strip()
    optional_info = payload.get("optionalInfo") or ""
    if not system_description:
        return bad_request("System Description is required.", "Please provide a system description to analyze.")
    if len(system_description) < 20:
        return bad_request("System Description is too short.", "Please provide at least 20 characters for meaningful analysis.")

    identify_only = payload.get("identifyOnly") is True
    prompt = build_asset_prompt(project_name, system_description, optional_info, identify_only=identify_only)
    if target is not None:
        prompt += (
            "\n本轮范围：只分析以下目标资产。其他资产仅作为系统上下文。"
            "assets 数组必须恰好包含一项，资产名称和类型须与目标一致。\n"
            + json.dumps(target, ensure_ascii=False)
        )
    if retry_cia:
        prompt += "\n请补齐 securityProperties 的保密性、完整性、可用性三个字段，每项必须使用 true 或 false。"
    # Classify ordinary asset requests as assets too, so an upstream 524 can
    # switch the transport once without changing the prompt or scope.
    stream_options = {"stream_schema": "assets"}
    if payload.get("fromDiagram") is True and diagram_stream_enabled():
        stream_options["stream"] = True
    result_text = call_llm(
        "你是一名汽车网络安全专家，专门从事TARA分析中的资产识别工作。你严格按照ISO/SAE 21434标准进行分析，输出必须是合法的JSON格式。",
        prompt,
        max_tokens=4096 if target is not None else 16384,
        **stream_options,
    )
    result = parse_json_from_llm(result_text)
    assets = result.get("assets") if isinstance(result, dict) else None
    if not isinstance(assets, list):
        raise ValueError("Response missing assets array")
    if target is not None:
        if len(assets) != 1 or not isinstance(assets[0], dict):
            raise ValueError("AI 必须返回且仅返回当前目标资产。")
        if any(assets[0].get(field) != target[field] for field in ("assetName", "assetType")):
            raise ValueError("AI 返回的资产与当前目标不匹配。")


    if require_cia:
        for asset in assets:
            properties = asset.get("securityProperties")
            if not isinstance(properties, dict) or any(type(properties.get(key)) is not bool for key in _CIA_PROPERTIES):
                raise MissingCiaProperties(f"「{asset.get('assetName') or '未命名资产'}」缺少完整的 CIA 判断。")

    result["assets"] = [
        {
            "assetId": asset.get("assetId") or f"AS-{index + 1:03d}",
            "assetName": asset.get("assetName") or f"Asset {index + 1}",
            "assetType": asset.get("assetType") or "Unknown",
            "description": asset.get("description") or "",
            "valueRationale": asset.get("valueRationale") or "",
            "securityProperties": {
                key: (asset.get("securityProperties") or {}).get(key) is True
                for key in _CIA_PROPERTIES
            },
            "damageScenarios": [
                score_damage_scenario(
                    {
                        "scenarioId": scenario.get("scenarioId") or f"CsDS_AS_UNK_{scenario_index + 1:03d}",
                        "scenarioName": scenario.get("scenarioName") or f"损害场景 {scenario_index + 1}",
                        "description": scenario.get("description") or "",
                        "severity": scenario.get("severity") or "Medium",
                        "affectedProperty": scenario.get("affectedProperty") or "Unknown",
                        "safety": scenario.get("safety"),
                        "safetyRationale": scenario.get("safetyRationale", ""),
                        "financial": scenario.get("financial"),
                        "financialRationale": scenario.get("financialRationale", ""),
                        "operational": scenario.get("operational"),
                        "operationalRationale": scenario.get("operationalRationale", ""),
                        "privacy": scenario.get("privacy"),
                        "privacyRationale": scenario.get("privacyRationale", ""),
                    }
                )
                for scenario_index, scenario in enumerate([] if identify_only else asset.get("damageScenarios") or [])
            ],
        }
        for index, asset in enumerate(assets)
    ]
    return result


def generate_damage_scenarios(asset, system_description):
    fields = ("assetId", "assetName", "assetType", "description", "valueRationale", "securityProperties")
    project_asset = json.dumps({key: asset.get(key) for key in fields}, ensure_ascii=False)
    prompt = build_damage_scenario_prompt(system_description, project_asset)
    system = "你负责评估汽车网络安全事件的损害后果。直接输出合法JSON。"
    try:
        result_text = call_llm(system, prompt, max_tokens=8192)
    except LLMOutputLimitError:
        result_text = call_llm(system, prompt + "\n请用短句，直接输出完整JSON。", max_tokens=16384)
    parsed = parse_json_from_llm(result_text)
    scenarios = parsed.get("damageScenarios") if isinstance(parsed, dict) else None
    if not isinstance(scenarios, list) or not scenarios:
        raise ValueError("未生成损害场景")
    properties = asset.get("securityProperties") or {}
    allowed = {key for key in _CIA_PROPERTIES if properties.get(key) is True}
    valid = []
    for scenario in scenarios:
        if not isinstance(scenario, dict):
            raise ValueError("损害场景格式不正确")
        prop = str(scenario.get("affectedProperty") or "").lower()
        if prop not in allowed or not str(scenario.get("description") or "").strip():
            raise ValueError("损害场景缺少后果，或安全属性与资产不匹配")
        if any(type(scenario.get(key)) is not int or scenario[key] < 0
               for key in ("safety", "financial", "operational", "privacy")):
            raise ValueError("损害场景缺少完整的 S/F/O/P 评分")
        scored = score_damage_scenario(scenario)
        scored["severity"] = scored["damageImpactLevel"]
        valid.append(scored)
    return valid


def threat_asset_prefix(asset):
    match = re.match(r"^AS_(Da|Hw|Sw|Ee|Dt)_", str(asset.get("assetId") or ""))
    return match.group(1) if match else _ASSET_PREFIXES.get(asset.get("assetType"), "UNK")


def analyze_threats(payload):
    assets = payload.get("assets") or []
    if not isinstance(assets, list) or not assets:
        return bad_request("Assets required.", "Please complete Asset Identification (Step 2) first.")

    prompt = build_threat_prompt(payload.get("projectName") or "", payload.get("systemDescription") or "", assets)
    result_text = call_llm(
        "你是一名汽车网络安全威胁分析专家，严格遵循ISO/SAE 21434标准进行TARA威胁分析。输出必须是合法的JSON格式。",
        prompt,
        0.3,
        16384,
    )
    result = parse_json_from_llm(result_text)
    threats = result.get("threats") if isinstance(result, dict) else None
    if not isinstance(threats, list):
        raise ValueError("Response missing threats array")

    result["threats"] = [
        {
            "threatId": threat.get("threatId") or f"CsTS_UNK_{index + 1:03d}",
            "threatName": threat.get("threatName") or f"威胁 {index + 1}",
            "targetAsset": threat.get("targetAsset") or "",
            "targetAssetName": threat.get("targetAssetName") or "",
            "strideCategory": threat.get("strideCategory") or "Unknown",
            "description": threat.get("description") or "",
            "relatedDamageScenarioId": threat.get("relatedDamageScenarioId") or "",
            "affectedSecurityProperty": threat.get("affectedSecurityProperty") or "",
            "threatSeverity": threat.get("threatSeverity") or "Medium",
        }
        for index, threat in enumerate(threats)
    ]
    return result


def generate_attack_paths(payload, *, on_output_retry=None):
    threats = payload.get("threats") or []
    if not isinstance(threats, list) or not threats:
        return bad_request("Threats required.", "Please complete Threat Analysis (Step 3) first.")

    prompt = build_attack_path_prompt(payload.get("projectName") or "", payload.get("systemDescription") or "", threats)
    system_prompt = (
        "你是一名汽车网络安全攻击路径分析专家。你严格遵循ISO/SAE 21434标准。"
        "直接输出完整合法的JSON。"
    )
    single_threat = len(threats) == 1
    try:
        result_text = call_llm(system_prompt, prompt, 0.3, 8192 if single_threat else 16384)
    except LLMOutputLimitError:
        if not single_threat:
            raise
        if on_output_retry is not None:
            on_output_retry()
        compact_prompt = (
            prompt + "\n重试要求：直接输出完整JSON。路径步骤只写必要条件和影响，"
            "各字段及评分理由用短句，合并重复路径。"
        )
        try:
            result_text = call_llm(system_prompt, compact_prompt, 0.3, 16384)
        except LLMOutputLimitError as error:
            raise LLMOutputLimitError("已提高输出上限并重试一次，模型仍未完成当前威胁的结果。", error.status_code) from error
    result = parse_json_from_llm(result_text)
    attack_paths = result.get("attackPaths") if isinstance(result, dict) else None
    if not isinstance(attack_paths, list):
        raise ValueError("Response missing attackPaths array")

    current_threat = threats[0] if len(threats) == 1 else None
    if current_threat is not None:
        attack_paths = [
            {
                **path,
                "relatedThreats": [current_threat["threatId"]] if current_threat.get("threatId") else [],
                "relatedDamageScenarioId": current_threat.get("relatedDamageScenarioId") or "",
                "impactLevel": current_threat.get("threatSeverity") or "Medium",
            }
            for path in attack_paths
        ]

    normalized_paths = [
        score_attack_path(
            {
                "attackPathId": path.get("attackPathId") or f"AP-{index + 1:03d}",
                "attackPathName": path.get("attackPathName") or f"攻击路径 {index + 1}",
                "relatedThreats": path.get("relatedThreats") or [],
                "relatedDamageScenarioId": path.get("relatedDamageScenarioId") or "",
                "entryPoint": path.get("entryPoint") or "",
                "attackSteps": path.get("attackSteps") or [],
                "consequence": path.get("consequence") or "",
                "requiredCapability": path.get("requiredCapability") or "",
                # 5-dimension feasibility scoring
                "et": path.get("et"),
                "etRationale": path.get("etRationale", ""),
                "exp": path.get("exp"),
                "expRationale": path.get("expRationale", ""),
                "kn": path.get("kn"),
                "knRationale": path.get("knRationale", ""),
                "wo": path.get("wo"),
                "woRationale": path.get("woRationale", ""),
                "eq": path.get("eq"),
                "eqRationale": path.get("eqRationale", ""),
                # Legacy single-score fallback (still accepted)
                "attackFeasibility": path.get("attackFeasibility"),
                "attackFeasibilityScore": path.get("attackFeasibilityScore"),
                "attackFeasibilityLevel": path.get("attackFeasibilityLevel"),
                # Impact level
                "impactLevel": path.get("impactLevel") or "Medium",
            },
            _related_threats(path.get("relatedThreats") or [], threats),
        )
        for index, path in enumerate(attack_paths)
    ]
    result["attackPaths"] = normalized_paths
    return result


def generate_risk_treatment(payload):
    attack_paths = payload.get("attackPaths") or []
    if not isinstance(attack_paths, list) or not attack_paths:
        return bad_request("Attack paths required.", "Please complete Attack Path Analysis (Step 4) first.")

    scenario = payload.get("damageScenario")
    if scenario is not None:
        scenario, scored_path = score_risk_from_sources(scenario, attack_paths[0])
        attack_paths = [scored_path]

    prompt = build_risk_treatment_prompt(
        payload.get("projectName") or "",
        payload.get("systemDescription") or "",
        payload.get("threats") or [],
        attack_paths,
        damage_scenario=scenario,
    )
    system = "你是一名汽车网络安全风险处置专家。根据给定风险评分提出防御措施，直接输出合法JSON。"
    try:
        result_text = call_llm(system, prompt, 0.3, 8192 if scenario is not None else 16384)
    except LLMOutputLimitError:
        if scenario is None:
            raise
        result_text = call_llm(system, prompt + "\n直接输出精简、完整的JSON，各说明使用短句。", 0.3, 16384)
    result = parse_json_from_llm(result_text)
    treatments = result.get("riskTreatments") if isinstance(result, dict) else None
    if not isinstance(treatments, list):
        raise ValueError("Response missing riskTreatments array")

    if scenario is not None:
        path = attack_paths[0]
        threat = (payload.get("threats") or [{}])[0]
        treatments = [
            {**treatment,
             "relatedAttackPath": path["attackPathId"],
             "relatedThreatId": threat.get("threatId") or "",
             "relatedDamageScenarioId": scenario["scenarioId"]}
            for treatment in treatments
        ]
    path_by_id = {path.get("attackPathId"): path for path in attack_paths}
    result["riskTreatments"] = [
        enrich_treatment(
            {
                "treatmentId": treatment.get("treatmentId") or f"RT-{index + 1:03d}",
                "relatedAttackPath": treatment.get("relatedAttackPath") or "",
                "relatedThreatId": treatment.get("relatedThreatId") or "",
                "relatedDamageScenarioId": treatment.get("relatedDamageScenarioId") or "",
                "treatmentDecision": treatment.get("treatmentDecision") or "Mitigate",
                "treatmentDecisionLabel": treatment.get("treatmentDecisionLabel") or "",
                "controlName": treatment.get("controlName") or f"控制措施 {index + 1}",
                "controlDescription": treatment.get("controlDescription") or "",
                "controlType": treatment.get("controlType") or "Technical",
                "implementationPriority": treatment.get("implementationPriority") or "Medium",
                "residualRisk": treatment.get("residualRisk") or "Low",
                "verificationMethod": treatment.get("verificationMethod") or "",
                # Cybersecurity Goal / Claim / Requirement
                "cybersecurityGoalId": treatment.get("cybersecurityGoalId") or "",
                "cybersecurityGoal": treatment.get("cybersecurityGoal") or "",
                "cybersecurityRequirement": treatment.get("cybersecurityRequirement") or "",
                "cybersecurityClaimId": treatment.get("cybersecurityClaimId") or "",
                "cybersecurityClaim": treatment.get("cybersecurityClaim") or "",
            },
            path_by_id.get(treatment.get("relatedAttackPath") or ""),
        )
        for index, treatment in enumerate(treatments)
    ]
    if scenario is not None:
        for treatment in result["riskTreatments"]:
            treatment.update(
                impactLevelScore=scored_path["impactLevelScore"],
                impactLevel=scored_path["impactLevel"],
                attackFeasibilityLevel=scored_path["attackFeasibilityLevel"],
                damageImpactTotal=scenario.get("damageImpactTotal"),
            )
            if treatment["treatmentDecision"] == "Accept":
                treatment.update(dict.fromkeys(
                    ("cybersecurityGoalId", "cybersecurityGoal", "cybersecurityRequirement", "cybersecurityClaimId", "cybersecurityClaim"), "/"
                ))
    return result


def _related_threats(related_ids, threats):
    if not related_ids:
        return threats
    wanted = {str(item) for item in related_ids}
    matched = [threat for threat in threats if str(threat.get("threatId")) in wanted]
    return matched or threats


def structure_docx(payload):
    extracted_text = (payload.get("extractedText") or "").strip()
    if len(extracted_text) < 20:
        return bad_request("Insufficient content.", "The document content is too short to structure.")

    system_prompt, user_prompt = build_structure_docx_prompts(
        extracted_text,
        payload.get("extractedHtml") or "",
        payload.get("filename") or "",
    )
    result_text = call_llm(system_prompt, user_prompt, 0.1, 8192)
    structured_json = parse_json_from_llm(result_text)
    return {
        "success": True,
        "metadata": {
            "filename": payload.get("filename") or "unknown",
            "sourceType": "docx-html" if payload.get("extractedHtml") else "text",
            "originalLength": len(extracted_text),
        },
        "structuredJson": structured_json,
    }


_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _clean(value, limit=200):
    if value is None:
        return ""
    text = str(value).strip()
    return text[:limit]


def _gen_ai_id(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:8]}"


def _arr(raw: dict, key: str) -> list:
    value = raw.get(key)
    return value if isinstance(value, list) else []


def normalize_arch_model(raw, *, base=None, project_name: str = ""):
    """Normalize an AI-produced ArchModel into a canonical, fully-referenced model.

    Returns ``(model, warnings)``. Never fails on a single dangling element:
    invalid ids, unknown kinds and out-of-capacity elements are pruned individually
    and recorded as warnings instead of failing the whole diagram.
    """
    if not isinstance(raw, dict):
        raise ValueError("AI 返回格式异常：期望一个 JSON 对象。")
    warnings: list[str] = []

    raw_item = raw.get("item") if isinstance(raw.get("item"), dict) else {}
    item = {
        "id": _clean(raw_item.get("id")) or "item-001",
        "name": _clean(raw_item.get("name")) or _clean(project_name) or "未命名相关项",
        "description": _clean(raw_item.get("description")),
    }

    used: set[str] = {item["id"]}

    # ---- Pass 1: components ----
    comp_rename: dict[str, str] = {}
    comps: list[dict] = []
    for c in _arr(raw, "components"):
        if not isinstance(c, dict):
            continue
        name = _clean(c.get("name")) or f"部件 {len(comps) + 1}"
        raw_id = _clean(c.get("id"))
        nid = raw_id
        if not nid or not _ID_RE.fullmatch(nid) or nid in used:
            if nid:
                warnings.append(f"部件「{name}」id 非法或重复，已分配新 id")
            nid = _gen_ai_id("c")
        if raw_id:
            comp_rename[raw_id] = nid
        used.add(nid)
        is_ext = bool(c.get("isExternal"))
        kind = _clean(c.get("kind"))
        if kind not in KIND_TO_CATEGORY:
            kind = ""
        category = _clean(c.get("category"))
        if is_ext:
            category = "external"
        elif category not in VALID_CATEGORIES:
            category = KIND_TO_CATEGORY.get(kind, "hardware")
        comps.append(
            {
                "id": nid,
                "name": name,
                "kind": kind,
                "category": category,
                "isExternal": is_ext,
                "boundaryId": _clean(c.get("boundaryId")) or None,
                "description": _clean(c.get("description")),
            }
        )
    if len(comps) > CAPS["components"]:
        warnings.append(f"部件数超过上限 {CAPS['components']}，超出部分已丢弃")
        comps = comps[: CAPS["components"]]

    # ---- Pass 1: boundaries ----
    bd_rename: dict[str, str] = {}
    boundaries: list[dict] = []
    for b in _arr(raw, "boundaries"):
        if not isinstance(b, dict):
            continue
        name = _clean(b.get("name")) or f"安全域 {len(boundaries) + 1}"
        raw_id = _clean(b.get("id"))
        nid = raw_id
        if not nid or not _ID_RE.fullmatch(nid) or nid in used:
            if nid:
                warnings.append(f"边界「{name}」id 非法或重复，已分配新 id")
            nid = _gen_ai_id("b")
        if raw_id:
            bd_rename[raw_id] = nid
        used.add(nid)
        kind = _clean(b.get("kind")) or "security_domain"
        if kind not in ("security_domain", "trust_boundary"):
            kind = "security_domain"
        boundaries.append(
            {"id": nid, "name": name, "kind": kind, "description": _clean(b.get("description"))}
        )
    if len(boundaries) > CAPS["boundaries"]:
        warnings.append(f"安全域数量超过上限 {CAPS['boundaries']}，超出部分已丢弃")
        boundaries = boundaries[: CAPS["boundaries"]]

    # ---- Pass 1→2: resolve boundary membership on components ----
    valid_bd = {b["id"] for b in boundaries}
    for c in comps:
        raw_owner = c["boundaryId"] or ""
        if not raw_owner or c["isExternal"]:
            if c["isExternal"] and raw_owner:
                warnings.append(f"外部实体「{c['name']}」不能归属安全域，已移出")
            c["boundaryId"] = None
            continue
        resolved = bd_rename.get(raw_owner, raw_owner)
        if resolved in valid_bd:
            c["boundaryId"] = resolved
        else:
            warnings.append(f"部件「{c['name']}」归属的安全域不存在，已改为直属 Item")
            c["boundaryId"] = None

    # ---- Pass 2: services ----
    comp_by_id = {c["id"]: c for c in comps}
    svc_rename: dict[str, str] = {}
    services: list[dict] = []
    host_count: dict[str, int] = {}
    for s in _arr(raw, "services"):
        if not isinstance(s, dict):
            continue
        name = _clean(s.get("name")) or f"服务 {len(services) + 1}"
        raw_owner = _clean(s.get("componentId"))
        owner = comp_rename.get(raw_owner, raw_owner) if raw_owner else ""
        if not owner or owner not in comp_by_id:
            warnings.append(f"服务「{name}」的宿主部件不存在，已丢弃")
            continue
        if host_count.get(owner, 0) >= CAPS["services_per_component"]:
            warnings.append(
                f"部件「{comp_by_id[owner]['name']}」服务数量超过上限 "
                f"{CAPS['services_per_component']}，多余服务已丢弃"
            )
            continue
        raw_id = _clean(s.get("id"))
        nid = raw_id
        if not nid or not _ID_RE.fullmatch(nid) or nid in used:
            if nid:
                warnings.append(f"服务「{name}」id 非法或重复，已分配新 id")
            nid = _gen_ai_id("s")
        if raw_id:
            svc_rename[raw_id] = nid
        used.add(nid)
        kind = _clean(s.get("kind"))
        if kind not in VALID_SERVICE_KINDS:
            kind = ""
        host_count[owner] = host_count.get(owner, 0) + 1
        services.append(
            {
                "id": nid,
                "name": name,
                "componentId": owner,
                "kind": kind,
                "description": _clean(s.get("description")),
            }
        )
    if len(services) > CAPS["services"]:
        warnings.append(f"服务总数超过上限 {CAPS['services']}，超出部分已丢弃")
        services = services[: CAPS["services"]]

    # ---- Pass 2: flows ----
    comp_ids = {c["id"] for c in comps}
    svc_by_id = {s["id"]: s for s in services}

    def _resolve_ep(ep):
        if not isinstance(ep, dict):
            return None
        kind = _clean(ep.get("kind"))
        eid = _clean(ep.get("id"))
        if kind == "service":
            sid = svc_rename.get(eid, eid)
            if sid in svc_by_id:
                return ("service", sid)
        elif kind == "component":
            cid = comp_rename.get(eid, eid)
            if cid in comp_ids:
                return ("component", cid)
        return None

    def _ep_host(ep):
        kind, eid = ep
        return eid if kind == "component" else svc_by_id[eid]["componentId"]

    flows: list[dict] = []
    for f in _arr(raw, "flows"):
        if not isinstance(f, dict):
            continue
        label = _clean(f.get("label"), 80)
        src = _resolve_ep(f.get("source"))
        dst = _resolve_ep(f.get("target"))
        if not src or not dst:
            warnings.append(f"数据流「{label or '?'}」端点了不存在的部件/服务，已丢弃")
            continue
        if _ep_host(src) == _ep_host(dst):
            warnings.append(f"数据流「{label or '?'}」位于同一部件内部，无跨边界意义，已丢弃")
            continue
        raw_id = _clean(f.get("id"))
        nid = raw_id
        if not nid or not _ID_RE.fullmatch(nid) or nid in used:
            if nid:
                warnings.append(f"数据流「{label or '?'}」id 非法或重复，已分配新 id")
            nid = _gen_ai_id("f")
        used.add(nid)
        arrow = "double" if _clean(f.get("arrow")) == "double" else "single"
        flows.append(
            {
                "id": nid,
                "label": label,
                "source": {"kind": src[0], "id": src[1]},
                "target": {"kind": dst[0], "id": dst[1]},
                "arrow": arrow,
                "reason": _clean(f.get("reason")),
            }
        )
    if len(flows) > CAPS["flows"]:
        warnings.append(f"数据流数量超过上限 {CAPS['flows']}，超出部分已丢弃")
        flows = flows[: CAPS["flows"]]

    model = {
        "schemaVersion": 1,
        "item": item,
        "components": comps,
        "services": services,
        "boundaries": boundaries,
        "flows": flows,
    }
    # Provenance belongs to the application, not the model's proposed JSON.
    prior = base if isinstance(base, dict) else {}
    groups = [(model["item"], prior.get("item"))]
    for key in ("components", "services", "boundaries", "flows"):
        existing = {row["id"]: row for row in _arr(prior, key)
                    if isinstance(row, dict) and isinstance(row.get("id"), str)}
        groups.extend((row, existing.get(row["id"])) for row in model[key])
    for row, original in groups:
        if not isinstance(original, dict) or original.get("id") != row["id"]:
            row.update(created_by="ai", last_modified_by="ai")
            continue
        changed = any((original.get(key) if original.get(key) is not None else "")
                      != (value if value is not None else "") for key, value in row.items())
        creator = original.get("created_by")
        modifier = original.get("last_modified_by")
        row["created_by"] = creator if creator in ("ai", "human") else "unknown"
        row["last_modified_by"] = "ai" if changed else modifier if modifier in ("ai", "human") else "unknown"
    return model, warnings


def _counts(model: dict) -> dict:
    n_comp = len(model.get("components") or [])
    n_svc = len(model.get("services") or [])
    n_bd = len(model.get("boundaries") or [])
    n_flow = len(model.get("flows") or [])
    return {
        "components": n_comp,
        "services": n_svc,
        "boundaries": n_bd,
        "flows": n_flow,
        "totalElements": n_comp + n_svc + n_bd + n_flow,
    }


def _diff_model(base, current: dict) -> dict:
    """Compute structural changes between a previous canonical model and the new one."""
    if not isinstance(base, dict):
        return {}

    def _ids(m, key):
        return {str(e.get("id")) for e in (m.get(key) or []) if isinstance(e, dict)}

    def _names(m, key):
        return {
            str(e.get("id")): str(e.get("name") or "")
            for e in (m.get(key) or [])
            if isinstance(e, dict)
        }

    changes: dict = {}
    for key in ("components", "services", "boundaries", "flows"):
        cap = key[0].upper() + key[1:]
        base_ids = _ids(base, key)
        cur_ids = _ids(current, key)
        changes[f"added{cap}"] = sorted(cur_ids - base_ids)
        changes[f"removed{cap}"] = sorted(base_ids - cur_ids)
    modified = []
    for key in ("components", "services", "boundaries"):
        base_n = _names(base, key)
        cur_n = _names(current, key)
        for nid in base_n.keys() & cur_n.keys():
            if base_n[nid] != cur_n[nid]:
                modified.append({"id": nid, "before": base_n[nid], "after": cur_n[nid]})
    changes["modifiedNames"] = modified
    return changes


def generate_diagram(payload: dict, *, report=None) -> dict:
    description = (payload.get("description") or "").strip()
    project_name = payload.get("projectName") or ""
    current_model = payload.get("currentModel")
    if not isinstance(current_model, dict) or not current_model.get("components"):
        current_model = None

    if not description:
        return bad_request("Description is required.", "请描述你想要绘制的系统架构内容，AI 将据此自动绘图。")
    if len(description) < 5:
        return bad_request("Description is too short.", "请提供至少 5 个字的描述，便于 AI 理解系统组成。")

    if current_model is not None or payload.get("mode") == "modify":
        return bad_request("Versioned patch required.", "已有架构请从架构版本的增量修改入口提交，以便预览和检查冲突。")
    return {**_domain_diagram(description, project_name, report, payload.get("projectItems",[])), "description": description}


def _domain_diagram(text, name, report, items):
    graph = asyncio.run(extract_graph(text, name, report, items=items))
    if not graph["registry"]:
        return bad_request("No documented components.", "未识别到明确的架构节点，请补充资料。")
    return {"success": True, **graph, "counts": _counts(graph["model"]), "changes": {},
            "summary": f"识别到 {len(graph['systems']) - 1} 个车内域、{len(graph['registry'])} 个节点和 {len(graph['edges'])} 条连线。"}


def generate_document_diagram(payload: dict, *, report=None) -> dict:
    text = (payload.get("extractedText") or "").strip()
    filename = payload.get("filename") or "document"
    if len(text) < 5:
        return bad_request("Insufficient document text.", "文档中缺少可识别的系统信息。")
    return {**_domain_diagram(text, filename, report, payload.get("projectItems",[])), "source": {"filename": filename, "charCount": len(text)}}

def assets_from_architecture(payload):
    """Build the review inventory from the edited board, keeping node and flow provenance."""
    from .architecture_connectivity import assessment_role
    diagram = payload.get("diagram", {})
    shapes = diagram.get("shapes")
    if not isinstance(shapes, list):
        return bad_request("Invalid diagram.", "画板中缺少节点列表。")
    names = {"Hw": "硬件", "Sw": "软件", "Da": "数据流", "Ee": "外部实体", "Dt": "数据"}
    counts = dict.fromkeys(names, 0)
    assets, nodes = [], {}

    def add(code, name, shape_id, description):
        counts[code] += 1
        assets.append({"assetId": f"AS_{code}_{counts[code]:03}", "assetType": names[code],
                       "assetName": name, "sourceDiagramId": shape_id, "description": description,
                       "valueRationale": "", "damageScenarios": [],
                       "securityProperties": dict.fromkeys(_CIA_PROPERTIES, False)})

    for s in shapes:
        if not isinstance(s, dict) or s.get("flowType") != "component" or assessment_role(s):
            continue
        code, label, nid = _clean(s.get("assetCode")), _clean(s.get("text"), 400), _clean(s.get("id"), 64)
        if code in names and label and nid and nid not in nodes:
            nodes[nid] = (label, _clean(s.get("category")))
            add(code, label, nid, label)
    if not nodes:
        return bad_request("No typed nodes.", "画板中没有已分类的架构节点。")

    for s in shapes:
        if not isinstance(s, dict) or s.get("kind") != "arrow" or s.get("relationStatus") == "candidate":
            continue
        a, b = nodes.get(_clean(s.get("ca"), 64)), nodes.get(_clean(s.get("cb"), 64))
        if not a or not b or s["ca"] == s["cb"] or {a[1], b[1]} & {"asset", "control"}:
            continue
        arrow = " ↔ " if s.get("arrowDir") == "double" else " → "
        path = a[0] + arrow + b[0]
        add("Da", _clean(s.get("text"), 400) or path, s.get("id"), path)
    name = diagram.get("name") or "系统架构图"
    return {"success": True, "projectName": payload.get("projectName") or name, "assets": assets,
            "source": "architecture_registry", "systemDescription": name + "\n" + "\n".join(a["assetName"] for a in assets)}
