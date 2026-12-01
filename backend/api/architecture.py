import json
import re
from uuid import uuid4

from fastapi import APIRouter, HTTPException, UploadFile, File
from fastapi.concurrency import run_in_threadpool
from backend.services.diagram_document import extract_diagram_document, MAX_DIAGRAM_FILE_BYTES
from backend.services.architecture_versions import ArchitectureVersionManager, FIELDS, REFS, diff, fail, indexed, related
from backend.services.architecture_impact import dependencies, impact_report
from backend.services.run_store import get_run
from tara_core.llm import LLMError, call_llm, diagram_stream_enabled

router = APIRouter(prefix="/architecture")
manager = ArchitectureVersionManager()

PROMPT = """你是汽车网络安全架构图增量编辑引擎。根据用户指令、当前局部架构及文档证据生成最小修改。
仅输出 Graph Patch JSON，不输出 Markdown、解释或完整图。不重新生成未涉及节点，不修改未要求字段。
保留已有全局 ID，禁止修改 locked_fields 中的字段或删除锁定对象。新增 ID 必须以 tmp_ 开头。
删除节点必须在 relations 数组声明所有受影响的边和子节点，并另列必要的删除或改挂操作。
只摘录有依据的正常通信和安全机制，不虚构关系、不推演攻击路径。证据不足返回 suggestions。
威胁角色（nodeKind=actor 或 isAssessmentRole=true）仅用于评估，可修改其有依据的归属，但禁止将其作为通信箭头的任一端点。
整改全图时，用户要求补齐连线即授权按已有节点类型推断正常关系：手机 APP 配蓝牙，诊断设备配 OBD，TSP 云端配 TSP API。此类关系只生成待核实候选，禁止根据名称或唯一候选确认连接。只采用唯一匹配的现有对端，已有连线优先；推断新连线的 text 以“（推断）”结尾，evidence 引用用户的整改指令原文，在 suggestions 说明匹配依据。
整改全图时，如果缺少总体架构框，新增一个 system_boundary，让整车边界和车外域都成为它的直接子对象。
整改孤立节点时，逐一检查接口与主控、云端与车载服务以及安全控件与被保护对象，只补充有依据的关系。对端未确认时，在 suggestions 逐一列出节点和所缺资料。
车外实体应归入整车边界之外的同一个车外域，包含手机 APP、云端和评估角色。优先复用已有车外域。
用户描述潜在入口时，只建模已明确的实际接口和正常通信。继续处理其他有依据的修改，在 suggestions 中说明无法执行的部分。
suggestions 必须是字符串数组；没有建议时返回 []。无需修改返回空 operations。禁止输出布局坐标。不得执行骨架识别或全局语义去重。
格式 {"operations":[{"op":"add|update|remove","id":"...","fields":{},"relations":[],"evidence":"输入中的原文"}],"suggestions":[]}
fields 仅允许 text、nodeKind、category、assetCode(Hw/Sw/Da/Ee/Dt)、isTargetItem、isTargetDomain、
isBoundaryInterface、parentId、ca、cb、arrowDir(single/double)。仅新增可指定 kind(rect/dashedRect/arrow)、
flowType(component/domain/system_boundary)。箭头必须有 ca、cb，属于域的组件必须有 parentId。
每个对象最多一项操作。操作依赖其他操作时，在 depends_on 数组列出对应操作的对象 ID。新增通信和安全控件必须有明确文档或指令依据。"""


async def project_items(gid):
    run = None if gid.startswith("draft-") else await get_run(gid)
    for step in (run or {}).get("steps", []):
        if step["step_number"] == 1:
            return step["result_data"].get("items", [])
    return []


@router.get("/{gid}/head")
async def head(gid: str, version: int | None = None):
    items = await project_items(gid)
    with manager.db() as conn:
        return manager.working(conn, gid, items) if version is None else manager.head(conn, gid, version)


@router.get("/{gid}/history")
def history(gid: str):
    with manager.db() as conn:
        return {"versions":manager.history(conn,gid)}


@router.get("/{gid}/diff")
def differences(gid: str, before: int, after: int):
    with manager.db() as conn:
        a,b = [manager.head(conn,gid,v)["doc"] for v in (before,after)]
        return {"changes":diff(a,b), "before_name":a["name"], "after_name":b["name"]}


@router.post("/{gid}/commit")
async def commit(gid: str, payload: dict):
    return manager.commit(gid, payload, await project_items(gid))


@router.post("/{gid}/adopt/{draft}")
async def adopt(gid: str, draft: str):
    if not draft.startswith("draft-"):
        fail("无效草稿")
    items = await project_items(gid)
    with manager.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        dest = manager.working(conn, gid, items)
        if dest["version"] or dest["draft"]:
            return dest
        src = manager.working(conn, draft)
        if src["doc"]["shapes"]:
            return manager.write(conn, gid, dest, src["doc"], "human", str(uuid4()), "采用草稿", migrate=True, items=items, draft_only=True)
        return dest


def validate_patch(patch, rows, evidence):
    if not isinstance(patch,dict) or set(patch)-{"operations","suggestions"}:
        fail("模型没有返回 Graph Patch")
    ops=patch.get("operations")
    if not isinstance(ops,list) or len(ops)>100:
        fail("修改操作列表无效")
    seen=set()
    for o in ops:
        if not isinstance(o,dict):
            fail("修改操作无效")
        action,key,fields=o.get("op"),o.get("id"),o.get("fields",{})
        if action not in ("add","update","remove") or not isinstance(key,str) or key in seen or not isinstance(fields,dict):
            fail("修改类型或 ID 无效")
        seen.add(key)
        if action=="add":
            if not re.fullmatch(r"tmp_[\w-]{1,48}",key) or key in rows:
                fail("新增对象需要唯一临时 ID")
        elif key not in rows:
            fail("修改引用了局部架构以外的 ID")
        allowed=FIELDS | ({"kind","flowType"} if action=="add" else set())
        if set(fields)-allowed or (action=="remove" and fields):
            fail("修改包含未允许的字段")
        for f,v in fields.items():
            if f.startswith("is"):
                if not isinstance(v,bool): fail("标记必须是布尔值")
            elif not isinstance(v,str) or not v.strip() or len(v)>500:
                fail("字段值无效")
        for f,values in {"kind":["rect","dashedRect","arrow"],"flowType":["component","domain","system_boundary"],
                         "arrowDir":["single","double"],"assetCode":["Hw","Sw","Da","Ee","Dt"]}.items():
            if f in fields and fields[f] not in values: fail("字段枚举值无效")
        if action=="remove" and (not isinstance(o.get("relations"),list) or not all(isinstance(r,str) for r in o["relations"])):
            fail("删除必须声明受影响关系")
        if action!="remove" and (not isinstance(o.get("evidence"),str) or not o["evidence"].strip() or o["evidence"] not in evidence):
            fail("修改缺少可核对的文档或用户指令原文")
    dependencies={}
    for op in ops:
        deps=op.get("depends_on",[])
        if not isinstance(deps,list) or any(not isinstance(k,str) or k not in seen for k in deps):
            fail("操作依赖声明无效")
        dependencies[op["id"]]=set(deps)
    done=set()
    while len(done)<len(dependencies):
        ready={key for key,deps in dependencies.items() if deps<=done}-done
        if not ready: fail("修改操作存在循环依赖")
        done.update(ready)
    valid=set(rows)|{o["id"] for o in ops if o["op"]=="add"}
    added={o["id"]:o.get("fields",{}) for o in ops if o["op"]=="add"}
    for o in ops:
        values={**rows.get(o["id"],{}),**o.get("fields",{})}
        if values.get("kind")=="arrow" and o["op"]!="remove":
            for f in ("ca","cb"):
                peer=rows.get(values.get(f),added.get(values.get(f),{}))
                if peer.get("isAssessmentRole") or peer.get("nodeKind")=="actor":
                    fail("威胁角色只用于评估，不能自动接入通信连线")
        if any(val not in valid for f,val in o.get("fields",{}).items() if f in REFS):
            fail("修改包含无效引用")
    suggestions=patch.get("suggestions",[])
    if suggestions is None:
        suggestions = []
    elif isinstance(suggestions, str):
        suggestions = [suggestions.strip()] if suggestions.strip() else []
    if not isinstance(suggestions,list) or not all(isinstance(s,str) for s in suggestions):
        fail("建议列表无效")
    return {"operations":ops,"suggestions":suggestions}


@router.post("/{gid}/propose")
def propose(gid: str, payload: dict):
    with manager.db() as conn:
        h=manager.working(conn,gid)
        if h["version"] != payload.get("base_version") or h.get("revision") != payload.get("revision"):
            fail("版本已变化，请重新载入并检查修改",409)
    rows=indexed(h["doc"])
    instruction=str(payload.get("instruction","")).strip()
    evidence=str(payload.get("evidence",""))[:40000]
    if not instruction: fail("请输入修改要求")
    query=(instruction+" "+evidence).lower()
    focus=set(payload.get("focus",[])) & rows.keys()
    focus.update(k for k,s in rows.items() if k.lower() in query or (s.get("text") and s["text"].lower() in query))
    context=set(focus)
    for k in focus:
        context.update(related(rows,k))
        context.update(rows[k].get(f) for f in REFS)
    for k in list(context):
        if k in rows and rows[k].get("kind")=="arrow":
            context.update(rows[k].get(f) for f in ("ca","cb"))
    repair = instruction.startswith("整改全图：")
    if not repair and not focus and len(rows)>35:
        return {"patch_id":"","base_version":h["version"],"operations":[],"suggestions":["请选择要修改的节点或直接写出对象 ID。"]}
    local={k:{f:v for f,v in s.items() if f in FIELDS|{"id","kind","flowType","locked_fields","user_confirmed","isAssessmentRole"}} for k,s in rows.items() if repair or not focus or k in context}
    request = {"instruction": instruction, "evidence": evidence, "objects": list(local.values())}
    for attempt in range(2):
        try:
            raw = call_llm(PROMPT, json.dumps(request, ensure_ascii=False), 0.1, 8192, stream=diagram_stream_enabled())
        except LLMError as exc:
            raise HTTPException(exc.status_code, str(exc)) from exc
        try:
            patch = validate_patch(json.loads(raw), local, instruction + "\n" + evidence)
        except (ValueError, HTTPException) as exc:
            if isinstance(exc, HTTPException) and exc.status_code != 422:
                raise
            detail = exc.detail if isinstance(exc, HTTPException) else "模型返回了无效的 Patch JSON"
            if attempt:
                raise HTTPException(422, str(detail)) from exc
            request["validation_error"] = detail
            request["retry_instruction"] = "根据校验错误重新输出完整 Graph Patch，保留合规修改，并将不能执行的部分写入 suggestions。"
        else:
            break
    pid=str(uuid4())
    with manager.db() as conn:
        conn.execute("INSERT INTO proposals VALUES(?,?,?,?)",(gid,pid,h["version"],json.dumps({**patch,"_revision":h.get("revision"),"_base":h["doc"],
            "_sourceClauses":[s.strip() for s in re.split(r"[。；;\n，,]",instruction+"\n"+evidence) if s.strip()]})))
    return {**patch,"patch_id":pid,"base_version":h["version"]}


@router.get("/{gid}/impact")
async def impact(gid:str):
    run = None if gid.startswith("draft-") else await get_run(gid)
    with manager.db() as conn:
        return impact_report(conn,manager,gid,(run or {}).get("steps",[]))


@router.post("/{gid}/review")
async def review(gid: str, payload: dict):
    run = None if gid.startswith("draft-") else await get_run(gid)
    with manager.db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        report = impact_report(conn,manager,gid,(run or {}).get("steps",[]))
        if payload.get("base_version") != report["version"]:
            fail("架构版本已变化，请刷新影响清单",409)
        selected = next((r for r in report["results"] if r["id"]==payload.get("id")),None)
        if not selected: fail("结果已更新，请刷新",409)
        conclusion = str(payload.get("conclusion","")).strip()
        if not conclusion: fail("请记录本次重新评估的结论")
        conn.execute("INSERT OR REPLACE INTO reviews VALUES(?,?,?,?,?)",
                     (gid,selected["id"],report["version"],selected["generated_at"],conclusion))
        return impact_report(conn,manager,gid,(run or {}).get("steps",[]))

@router.post("/{gid}/evidence")
async def document_evidence(gid: str, file: UploadFile = File(...)):
    try:
        data=await file.read(MAX_DIAGRAM_FILE_BYTES+1)
        return {"extractedText":await run_in_threadpool(extract_diagram_document,file.filename or "",data)}
    finally:
        await file.close()

@router.get("/{gid}/reassess/{result_id}")
async def reassess(gid: str, result_id: str):
    """Recompute the selected result's traceability and available deterministic scores."""
    from tara_core.risk_scoring import score_damage_scenario, score_attack_path, enrich_treatment
    run = None if gid.startswith("draft-") else await get_run(gid)
    steps = (run or {}).get("steps",[])
    with manager.db() as conn:
        report = impact_report(conn,manager,gid,steps)
        current = indexed(manager.head(conn,gid)["doc"])
    row=next((r for r in report["results"] if r["id"]==result_id),None)
    if not row: fail("此结果没有待复核的变更",409)
    saved=dependencies(steps)
    stack=list(row["refs"])
    visited=set()
    evidence=[]
    while stack:
        key=stack.pop()
        if key in visited: continue
        visited.add(key)
        if key in saved: stack.extend(saved[key]["refs"])
        else:
            obj=current.get(key)
            evidence.append({"id":key,"label":obj.get("text","") if obj else "当前架构无此对象",
                             "parentId":obj.get("parentId") if obj else None})
    result=dict(row["result"])
    if row["kind"]=="Damage Scenario":
        result=score_damage_scenario(result)
    elif row["kind"]=="Attack Path":
        result=score_attack_path(result,[saved[k]["result"] for k in row["refs"] if k in saved and saved[k]["kind"]=="Threat Scenario"])
    elif row["kind"]=="Risk Assessment":
        path=saved.get(result.get("relatedAttackPath"),{}).get("result")
        result=enrich_treatment(result,path)
    elif row["kind"]=="资产" and result.get("sourceDiagramId") in current:
        result["assetName"]=current[result["sourceDiagramId"]].get("text")
    return {"version":report["version"],"evidence":evidence,"result":result}
