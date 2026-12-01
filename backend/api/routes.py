import asyncio
import json
from threading import Event
from time import perf_counter
from urllib.parse import quote

from fastapi import APIRouter, UploadFile, File, Query, HTTPException
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.concurrency import run_in_threadpool

from backend.schemas import (
    ApiConfigRequest,
    AssetRequest,
    AssetInventoryPreviewRequest,
    AttackPathRequest,
    DiagramItemDefinitionRequest,
    DiagramRequest,
    ExportExcelRequest,
    ItemDefinitionRequest,
    RiskTreatmentRequest,
    StructureDocxRequest,
    ThreatRequest,
)
from backend.services.file_extraction import extract_upload
from backend.services.diagram_document import extract_diagram_document, MAX_DIAGRAM_FILE_BYTES
from backend import rag as knowledge
from backend.rag.embeddings import encode_query, vector_literal
from backend.services import asset_request_status
from backend.api.architecture import project_items
from backend.services.architecture_impact import annotate_run
from backend.services.architecture_versions import ArchitectureVersionManager
from backend.services.asset_import import parse_assets_with_ai
from backend.core.database import is_database_configured
from tara_core.config import (
    activate_saved_config,
    build_provider_info,
    clear_runtime_config,
    delete_saved_config,
    get_runtime_config,
    list_saved_configs,
    resolve_provider,
    save_current_config,
    set_runtime_config,
)
from tara_core.llm import LLMError, call_llm_with_info
from tara_core.providers import describe_providers, mask_key
from tara_core.config_store import ConfigStoreError
from tara_core import services
from tara_core.inventory_preview import preview_asset_inventory
from tara_core.export_excel import export_to_excel
from backend.services.run_store import (
    complete_run,
    create_run,
    delete_project,
    delete_run,
    get_run,
    list_runs,
    rename_project,
    save_step_result,
    update_run_metadata,
)


router = APIRouter()


def to_payload(request) -> dict:
    if hasattr(request, "model_dump"):
        return request.model_dump()
    return request.dict()


def service_response(payload: dict):
    if payload.get("success") is False:
        status_code = payload.get("statusCode", 400)
        return JSONResponse(status_code=status_code, content=payload)
    return payload


def run_service(service, payload: dict):
    try:
        return service_response(service(payload))
    except LLMError as error:
        return JSONResponse(
            status_code=error.status_code,
            content={"success": False, "error": "LLM call failed.", "message": str(error)},
        )
    except Exception as error:
        return JSONResponse(
            status_code=500,
            content={"success": False, "error": "Analysis failed.", "message": str(error)},
        )


async def _maybe_save_step(run_id: str | None, step_number: int, step_name: str, result: dict) -> None:
    """If a runId was provided, persist the successful step result."""
    if not run_id:
        return
    try:
        await save_step_result(run_id, step_number, step_name, result)
    except Exception:
        pass  # persistence is best-effort; don't break the response


async def _rag_context(libraries: list[str], query: str) -> str:
    """Best-effort RAG augmentation; analysis remains usable without PostgreSQL."""
    if not query.strip() or not is_database_configured():
        return ""
    blocks: list[str] = []
    for library in libraries:
        try:
            rows = await knowledge.search(library, query, 3)
            for row in rows:
                row.pop("relevance", None)
                blocks.append(f"[{library}] {row}")
        except Exception:
            continue
    return "\n".join(blocks)


async def _canvas_asset_rag_context(query: str, progress_id: str | None) -> str:
    """The canvas asks the same query of three libraries. Reuse its embedding.

    Only this interactive route offloads the blocking embedding call; no
    changes to other analysis stages or knowledge content.
    """
    if not query.strip() or not is_database_configured():
        asset_request_status.update(progress_id, "knowledge", "未配置知识库，跳过知识检索")
        return ""
    asset_request_status.update(progress_id, "embedding", "等待本地 BGE 向量服务（单次读取超时为 120 秒）")
    try:
        vector = await run_in_threadpool(lambda: vector_literal(encode_query(query)))
    except Exception:
        vector = None
    blocks = []
    labels = {"assets": "资产模板库", "golden-cases": "案例库", "corrections": "纠错库"}
    for library, label in labels.items():
        detail = f"检索{label}" + ("（向量不可用，按关键词检索）" if vector is None else "")
        asset_request_status.update(progress_id, "knowledge", detail)
        try:
            rows = await knowledge.search(library, query, 3, prepared_vector=vector, embedding_prepared=True)
            for row in rows:
                row.pop("relevance", None)
                blocks.append(f"[{library}] {row}")
        except Exception:
            continue
    return "\n".join(blocks)


def _append_rag(payload: dict, field: str, context: str) -> None:
    if context:
        payload[field] = f"{payload.get(field, '')}\n\n【RAG 专家知识，仅作分析依据】\n{context}".strip()


@router.get("/providers")
def get_providers():
    """Return the provider catalog (defaults, auth style, capability flags).

    The settings page renders its options from this list so the frontend never
    needs its own copy of the per-provider defaults.
    """
    return {"success": True, "providers": describe_providers()}


def _config_error(error: ValueError):
    return JSONResponse(
        status_code=500 if isinstance(error, ConfigStoreError) else 400,
        content={"success": False, "message": str(error)},
    )


def _config_status():
    info = resolve_provider()
    return {
        "provider": info.provider if info else "none",
        "model": info.model if info else None,
        "hasApiKey": bool(info),
    }


@router.get("/config")
def get_config():
    """Return the current persistent API configuration (key masked)."""
    try:
        return {"success": True, "config": get_runtime_config()}
    except ConfigStoreError as error:
        return _config_error(error)


@router.post("/config")
def set_config(request: ApiConfigRequest):
    """Save and activate a named configuration in the project's .env."""
    try:
        entry = set_runtime_config(
            provider=request.provider,
            api_key=request.api_key or "",
            model=request.model or "",
            base_url=request.base_url or "",
            name=request.name,
            original_name=request.original_name,
            keep_key=request.keep_key,
            use_env_key=request.use_env_key,
        )
        return {"success": True, "entry": entry, **_config_status()}
    except ValueError as error:
        return _config_error(error)


@router.post("/config/test")
def test_config(request: ApiConfigRequest):
    """Test form values without saving or changing the current profile."""
    info = None
    try:
        if (
            request.provider == "auto" and not request.api_key and not request.model
            and not request.base_url and not request.keep_key and request.original_name is None
        ):
            info = resolve_provider()
            if not info:
                raise ValueError("No active API configuration was found.")
        else:
            info = build_provider_info(
                request.provider,
                request.api_key or "",
                request.model or "",
                request.base_url or "",
                original_name=request.original_name,
                keep_key=request.keep_key,
                use_env_key=request.use_env_key,
            )
        started = perf_counter()
        answer = call_llm_with_info(
            info, "Reply with exactly OK.", "Connection test",
            temperature=0, max_tokens=256, connection_test=True,
        )
        if not answer.strip():
            raise LLMError("The model returned an empty answer.", 502)
        return {
            "success": True,
            "provider": info.provider,
            "model": info.model,
            "baseUrl": info.base_url,
            "latencyMs": round((perf_counter() - started) * 1000),
        }
    except ValueError as error:
        return _config_error(error)
    except LLMError as error:
        message = str(error)
        if info and info.api_key:
            message = message.replace(info.api_key, mask_key(info.api_key))
        return JSONResponse(status_code=error.status_code, content={"success": False, "message": message})


@router.delete("/config")
def delete_config():
    """Deactivate a named profile without deleting any saved configuration."""
    try:
        clear_runtime_config()
        return {"success": True, **_config_status()}
    except ConfigStoreError as error:
        return _config_error(error)


@router.get("/configs")
def get_configs():
    """List persistent profiles and the currently selected configuration."""
    try:
        return {"success": True, "current": get_runtime_config(), "saved": list_saved_configs()}
    except ConfigStoreError as error:
        return _config_error(error)


@router.post("/configs")
def create_config(payload: dict):
    """Save a copy of the currently selected configuration with a new name."""
    try:
        name = (payload or {}).get("name", "")
        if not isinstance(name, str):
            raise ValueError("Configuration name must be text.")
        entry = save_current_config(name)
        if not entry:
            raise ValueError("No active API configuration to save.")
        return {"success": True, "entry": entry}
    except ValueError as error:
        return _config_error(error)


@router.post("/configs/{name}/activate")
def activate_config(name: str):
    """Switch to a saved profile and persist that selection."""
    try:
        entry = activate_saved_config(name)
        if not entry:
            return JSONResponse(status_code=404, content={"success": False, "message": "Configuration not found."})
        return {"success": True, "entry": entry, **_config_status()}
    except ValueError as error:
        return _config_error(error)


@router.delete("/configs/{name}")
def delete_config_entry(name: str):
    """Delete only the named saved profile."""
    try:
        if not delete_saved_config(name):
            return JSONResponse(status_code=404, content={"success": False, "message": "Configuration not found."})
        return {"success": True, **_config_status()}
    except ConfigStoreError as error:
        return _config_error(error)


# ---- Analysis Run persistence ----

@router.get("/runs")
async def get_runs():
    """List all past runs (summary only, no full result data)."""
    runs = await list_runs()
    return {"success": True, "runs": runs}


@router.get("/runs/{run_id}")
async def get_run_detail(run_id: str):
    """Full detail of a single run including all step results."""
    run = await get_run(run_id)
    if run is None:
        return JSONResponse(status_code=404, content={"success": False, "message": "Run not found"})
    manager = ArchitectureVersionManager()
    with manager.db() as conn:
        annotate_run(conn, manager, run)
    return {"success": True, "run": run}


@router.delete("/runs/{run_id}")
async def delete_run_route(run_id: str):
    """Delete a run and all its step results."""
    ok = await delete_run(run_id)
    if not ok:
        return JSONResponse(status_code=404, content={"success": False, "message": "Run not found"})
    return {"success": True}


@router.post("/runs")
async def create_run_route(payload: dict):
    """Create a new run. Returns the run ID."""
    project_name = (payload or {}).get("projectName", "")
    document_filename = (payload or {}).get("documentFilename")
    run_id = await create_run(project_name, document_filename)
    if run_id is None:
        return JSONResponse(status_code=503, content={"success": False, "message": "Database not available"})
    return {"success": True, "runId": run_id}


@router.post("/runs/{run_id}/item-definition")
async def save_run_items(run_id: str, payload: dict):
    items = payload.get("items")
    description = payload.get("systemDescription")
    if not isinstance(items, list) or not isinstance(description, str) or not description.strip():
        raise HTTPException(422, "Invalid item definition")
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("functions"), list) or any(
            not isinstance(item.get(field), str) for field in ("itemId", "itemName", "description")
        ):
            raise HTTPException(422, "Invalid item")
        for function in item["functions"]:
            if not isinstance(function, dict) or any(
                not isinstance(function.get(field), str) for field in ("functionId", "functionName", "description")
            ):
                raise HTTPException(422, "Invalid item function")
    if await get_run(run_id) is None:
        raise HTTPException(404, "Run not found")
    result = {
        "items": items, "itemDefinition": description, "systemDescription": description,
        "itemCount": len(items), "totalFunctions": sum(len(item["functions"]) for item in items),
    }
    if payload.get("fromDiagram") is True:
        result["source"] = "architecture_diagram"
    if not await save_step_result(run_id, 1, "item_definition", result):
        raise HTTPException(503, "Database not available")
    return {"success": True}


@router.post("/runs/{run_id}/complete")
async def complete_run_route(run_id: str):
    """Mark a run as completed."""
    await complete_run(run_id)
    return {"success": True}


@router.post("/projects/rename")
async def rename_project_route(payload: dict):
    """Rename a project (every run sharing the old project name)."""
    old_name = (payload or {}).get("oldName", "")
    new_name = (payload or {}).get("newName", "")
    if not old_name or not new_name:
        return JSONResponse(status_code=400, content={"success": False, "message": "oldName and newName are required"})
    if old_name == new_name:
        return {"success": True, "updated": 0}
    updated = await rename_project(old_name, new_name)
    if updated == 0:
        return JSONResponse(status_code=404, content={"success": False, "message": "Project not found"})
    return {"success": True, "updated": updated}


@router.delete("/projects/{project_name}")
async def delete_project_route(project_name: str):
    """Delete a project and all its runs / step results."""
    deleted = await delete_project(project_name)
    if deleted == 0:
        return JSONResponse(status_code=404, content={"success": False, "message": "Project not found"})
    return {"success": True, "deleted": deleted}


@router.patch("/runs/{run_id}")
async def update_run_route(run_id: str, payload: dict):
    """Update metadata of a single run (e.g. document filename)."""
    document_filename = (payload or {}).get("documentFilename")
    ok = await update_run_metadata(run_id, document_filename)
    if not ok:
        return JSONResponse(status_code=404, content={"success": False, "message": "Run not found"})
    return {"success": True}


@router.get("/health")
def health():
    info = resolve_provider()
    return {
        "status": "ok",
        "provider": info.provider if info else "none",
        "model": info.model if info else None,
        "hasApiKey": bool(info),
        "historyStorage": "enabled" if is_database_configured() else "disabled",
    }


@router.post("/upload-extract")
async def upload_extract(file: UploadFile = File(...)):
    return await extract_upload(file)


# ---- TARA RAG knowledge management ----

@router.get("/knowledge/libraries")
def knowledge_libraries():
    return {"success": True, "libraries": [
        {"key": key, "fields": spec["fields"], "required": spec["required"]}
        for key, spec in knowledge.LIBRARIES.items()
    ]}


@router.get("/knowledge/{library}")
async def knowledge_list(library: str, q: str = "", page: int = 1, page_size: int = Query(20, alias="pageSize")):
    return {"success": True, **(await knowledge.list_entries(library, q, page, page_size))}


@router.post("/knowledge/{library}")
async def knowledge_create(library: str, payload: dict):
    return {"success": True, "item": await knowledge.create_entry(library, payload)}


@router.patch("/knowledge/{library}/{entry_id}")
async def knowledge_update(library: str, entry_id: str, payload: dict):
    return {"success": True, "item": await knowledge.update_entry(library, entry_id, payload)}


@router.delete("/knowledge/{library}/{entry_id}")
async def knowledge_delete(library: str, entry_id: str):
    if not await knowledge.delete_entry(library, entry_id):
        return JSONResponse(status_code=404, content={"success": False, "message": "Knowledge entry not found"})
    return {"success": True}


@router.post("/knowledge/{library}/search")
async def knowledge_search(library: str, payload: dict):
    return {"success": True, "items": await knowledge.search(library, str(payload.get("query", "")), int(payload.get("topK", 5)))}


@router.post("/knowledge-ingest")
async def knowledge_ingest(file: UploadFile = File(...), target: str | None = None):
    try:
        content = await file.read()
        await file.seek(0)
        extracted = await extract_upload(file)
        result = await knowledge.ingest_text(
            extracted["metadata"]["filename"], extracted["metadata"]["fileType"], content,
            extracted["extractedText"], target,
        )
        return {"success": True, **result}
    except HTTPException:
        raise
    except Exception as error:
        return JSONResponse(status_code=500, content={"success": False, "message": f"知识文件导入失败：{error}"})


@router.get("/asset-overview")
async def asset_overview():
    return {"success": True, **(await knowledge.asset_overview())}


@router.get("/knowledge-documents")
async def knowledge_documents(q: str = "", page: int = 1, page_size: int = Query(25, alias="pageSize")):
    return {"success": True, **(await knowledge.list_documents(query=q, page=page, page_size=page_size))}


@router.post("/asset-import/preview")
async def asset_import_preview(file: UploadFile = File(...)):
    extracted = await extract_upload(file)
    parsed = await run_in_threadpool(parse_assets_with_ai, extracted["extractedText"], extracted["metadata"]["filename"])
    return {"success": True, "filename": extracted["metadata"]["filename"], **parsed}


@router.post("/asset-import/confirm")
async def asset_import_confirm(payload: dict):
    assets = payload.get("assets") or []
    if not isinstance(assets, list) or not assets:
        return JSONResponse(status_code=422, content={"success": False, "message": "没有可导入的资产"})
    created, errors = [], []
    for index, asset in enumerate(assets):
        if not isinstance(asset, dict) or asset.get("selected") is False:
            continue
        clean = {key: asset.get(key) for key in knowledge.LIBRARIES["assets"]["fields"] if key in asset}
        try:
            created.append(await knowledge.create_entry("assets", clean))
        except Exception as error:
            errors.append({"row": asset.get("source_row", index + 1), "message": str(error)})
    return {"success": not errors, "created": len(created), "items": created, "errors": errors}


@router.post("/extract-item-definition")
async def extract_item_definition(request: ItemDefinitionRequest):
    payload = to_payload(request)
    result = run_service(services.extract_item_definition, payload)
    if isinstance(result, dict) and result.get("success") is not False:
        await _maybe_save_step(payload.get("runId"), 1, "item_definition", result)
    return result


@router.post("/extract-diagram-item-definition")
async def extract_diagram_item_definition(request: DiagramItemDefinitionRequest):
    payload = to_payload(request)
    result = await run_in_threadpool(run_service, services.extract_item_definition_from_diagram, payload)
    if isinstance(result, dict) and result.get("success") is not False:
        await _maybe_save_step(payload.get("runId"), 1, "item_definition", result)
    return result


@router.post("/diagram-assets")
async def diagram_assets(request: DiagramItemDefinitionRequest):
    payload = to_payload(request)
    if payload.get("runId"):
        saved = await get_run(payload["runId"])
        for step in (saved or {}).get("steps", []):
            previous = step["result_data"]
            if step["step_number"] == 2 and previous.get("assets"):
                return {"success": True, "systemDescription": previous.get("systemDescription", ""),
                        "assets": previous["assets"], "preserved": True}
    result = run_service(services.assets_from_architecture, payload)
    if isinstance(result, dict) and result.get("success"):
        await _maybe_save_step(payload.get("runId"), 2, "assets", result)
    return result


@router.post("/preview-asset-inventory")
async def preview_asset_inventory_route(request: AssetInventoryPreviewRequest):
    # Read-only preview: deliberately no runId, RAG, or step persistence.
    return await run_in_threadpool(run_service, preview_asset_inventory, to_payload(request))


@router.get("/asset-request-status/{progress_id}")
async def get_asset_request_status(progress_id: str):
    status = asset_request_status.get(progress_id)
    if status is None:
        return JSONResponse(status_code=404, content={"success": False, "message": "本次请求暂无进度记录"})
    return JSONResponse(content={"success": True, **status}, headers={"Cache-Control": "no-store"})


@router.post("/generate-assets")
async def generate_assets(request: AssetRequest):
    payload = to_payload(request)
    from_diagram = payload.get("fromDiagram") is True
    progress_id = asset_request_status.normalize_id(payload.pop("progressId", None)) if from_diagram else None
    try:
        if from_diagram:
            asset_request_status.update(progress_id, "knowledge", "正在准备知识库")
            context = await _canvas_asset_rag_context(payload.get("systemDescription") or "", progress_id)
        else:
            context = await _rag_context(["assets", "golden-cases", "corrections"], payload.get("systemDescription", ""))
        _append_rag(payload, "optionalInfo", context)
        asset_request_status.update(progress_id, "model", "等待 AI 返回完整资产数据")
        result = await run_in_threadpool(run_service, services.generate_assets, payload)
        if isinstance(result, dict) and result.get("success") is not False:
            asset_request_status.update(progress_id, "saving", "模型响应已返回，正在保存结果")
            await _maybe_save_step(payload.get("runId"), 2, "assets", result)
            asset_request_status.update(progress_id, "complete", "完整资产结果已返回，等待人工审核")
        else:
            asset_request_status.update(progress_id, "failed", "资产请求失败")
        return result
    except Exception:
        asset_request_status.update(progress_id, "failed", "资产请求失败")
        raise


@router.post("/analyze-threats")
async def analyze_threats(request: ThreatRequest):
    payload = to_payload(request)
    _append_rag(payload, "systemDescription", await _rag_context(["damages", "threats", "golden-cases", "corrections"], str(payload.get("assets", ""))))
    result = run_service(services.analyze_threats, payload)
    if isinstance(result, dict) and result.get("success") is not False:
        await _maybe_save_step(payload.get("runId"), 3, "threats", result)
    return result


@router.post("/generate-attack-paths")
async def generate_attack_paths(request: AttackPathRequest):
    payload = to_payload(request)
    _append_rag(payload, "systemDescription", await _rag_context(["attack-paths", "golden-cases", "corrections"], str(payload.get("threats", ""))))
    result = run_service(services.generate_attack_paths, payload)
    if isinstance(result, dict) and result.get("success") is not False:
        await _maybe_save_step(payload.get("runId"), 4, "attack_paths", result)
    return result


@router.post("/generate-risk-treatment")
async def generate_risk_treatment(request: RiskTreatmentRequest):
    payload = to_payload(request)
    _append_rag(payload, "systemDescription", await _rag_context(["regulations", "golden-cases", "corrections"], str(payload.get("attackPaths", ""))))
    result = run_service(services.generate_risk_treatment, payload)
    if isinstance(result, dict) and result.get("success") is not False:
        await _maybe_save_step(payload.get("runId"), 5, "risk_treatments", result)
    return result


@router.post("/structure-docx")
def structure_docx(request: StructureDocxRequest):
    return run_service(services.structure_docx, to_payload(request))


def diagram_progress_response(service, payload):
    """Send each completed event on the same connection as its final diagram."""
    async def events():
        queue = asyncio.Queue()
        loop = asyncio.get_running_loop()
        stopped = Event()

        def report(kind, text):
            if stopped.is_set():
                raise RuntimeError("画板请求已关闭")
            loop.call_soon_threadsafe(queue.put_nowait, {"type": "progress", "kind": kind, "text": text})

        async def produce():
            try:
                if "extractedText" in payload:
                    report("ok", f"文档读取完成，提取到 {len(payload['extractedText'])} 个字符。")
                result = await run_in_threadpool(service, payload, report=report)
                if result.get("success") is False:
                    await queue.put({"type": "error", "message": result["message"]})
                else:
                    await queue.put({"type": "result", "result": result})
            except Exception as exc:
                await queue.put({"type": "error", "message": str(exc)})

        worker = asyncio.create_task(produce())
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    # An empty NDJSON line keeps the browser/proxy connection open
                    # while the upstream request is still waiting.
                    yield "\n"
                    continue
                yield json.dumps(event, ensure_ascii=False) + "\n"
                if event["type"] != "progress":
                    break
        finally:
            stopped.set()
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    return StreamingResponse(events(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"})


@router.post("/generate-diagram")
async def generate_diagram_route(request: DiagramRequest, progress: bool = False):
    """AI draws an ISO/SAE 21434 architecture image.

    Accepts a natural-language description (and optionally the current semantic
    ArchModel for a modify round-trip) and returns a normalized ArchModel which the
    frontend auto-layouts and renders as a standards vector image.
    """
    payload = to_payload(request)
    if payload.get("runId"):
        payload["projectItems"] = await project_items(payload["runId"])
    if progress:
        return diagram_progress_response(services.generate_diagram, payload)
    return await run_in_threadpool(run_service, services.generate_diagram, payload)


@router.post("/generate-diagram-from-document")
async def generate_diagram_from_document(file: UploadFile = File(...), progress: bool = False, runId: str | None = None):
    """Extract the document and generate an editable, documented architecture."""
    try:
        content = await file.read(MAX_DIAGRAM_FILE_BYTES + 1)
        filename = file.filename or "uploaded"
        extracted_text = await run_in_threadpool(extract_diagram_document, filename, content)
        payload = {"filename": filename, "extractedText": extracted_text}
        if runId:
            payload["projectItems"] = await project_items(runId)
        if progress:
            return diagram_progress_response(services.generate_document_diagram, payload)
        return await run_in_threadpool(run_service, services.generate_document_diagram, payload)
    finally:
        await file.close()


@router.post("/export-excel")
def export_excel(request: ExportExcelRequest):
    """Export TARA analysis results as an Excel file based on the template."""
    try:
        data = to_payload(request)
        excel_bytes = export_to_excel(
            project_name=data.get("projectName", ""),
            assets=data.get("assets") or [],
            threats=data.get("threats") or [],
            attack_paths=data.get("attackPaths") or [],
            risk_treatments=data.get("riskTreatments") or [],
            item_abbreviation=data.get("itemAbbreviation", "VIU"),
        )
        filename = (data.get("projectName") or "tara").replace("/", "_").replace("\\", "_")
        encoded_filename = quote(f"{filename}.xlsx")
        return Response(
            content=excel_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="tara_report.xlsx"; filename*=UTF-8\'\'{encoded_filename}'
                )
            },
        )
    except Exception as error:
        return JSONResponse(
            status_code=500,
            content={"success": False, "error": "Excel export failed.", "message": str(error)},
        )
