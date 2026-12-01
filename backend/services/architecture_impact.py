"""Map saved TARA results to architecture revisions without rewriting generated results."""
import json
from datetime import datetime

from .architecture_versions import FIELDS, diff, indexed


def dependencies(steps):
    records = {}
    def add(row, id_field, kind, refs, stamp):
        key = row.get(id_field)
        if key:
            records[key] = {"id":key,"kind":kind,"refs":[r for r in refs if r],
                            "generated_at":stamp,"result":row}
    for step in steps:
        data, stamp = step["result_data"], step["created_at"]
        for a in data.get("assets",[]):
            add(a,"assetId","资产",[a.get("sourceDiagramId"), *a.get("sourceDiagramIds",[])],stamp)
            for ds in a.get("damageScenarios",[]):
                add(ds,"scenarioId","Damage Scenario",[a.get("assetId")],stamp)
        for t in data.get("threats",[]):
            add(t,"threatId","Threat Scenario",[t.get("targetAsset"),t.get("relatedDamageScenarioId")],stamp)
        for p in data.get("attackPaths",[]):
            add(p,"attackPathId","Attack Path",[*p.get("relatedThreats",[]),p.get("relatedDamageScenarioId")],stamp)
        for r in data.get("riskTreatments",[]):
            add(r,"treatmentId","Risk Assessment",[r.get("relatedAttackPath"),r.get("relatedThreatId"),r.get("relatedDamageScenarioId")],stamp)
    return records


def target_scope(doc):
    rows=indexed(doc)
    scope=set()
    for key,shape in rows.items():
        ancestors=[]
        parent=shape.get("parentId")
        while parent in rows and parent not in ancestors:
            ancestors.append(parent)
            parent=rows[parent].get("parentId")
        if shape.get("isTargetItem") or shape.get("isTargetDomain") or any(rows[k].get("isTargetDomain") for k in ancestors):
            scope.add((key,tuple(ancestors)))
    return scope


def impact_report(conn,manager,gid,steps):
    records=dependencies(steps)
    affected={}
    previous={"shapes":[]}
    head=0
    for row in conn.execute("SELECT version,modified_at,snapshot,summary FROM versions WHERE graph_id=? ORDER BY version",(gid,)):
        doc=json.loads(row["snapshot"])
        changes=diff(previous,doc)
        head=row["version"]
        ids=set()
        broad=target_scope(previous)!=target_scope(doc)
        for c in changes:
            a,b=c["before"] or {},c["after"] or {}
            if a and b and all(a.get(f)==b.get(f) for f in FIELDS|{"kind","flowType"}):
                continue
            ids.add(c["id"])
            broad |= any(a.get(f)!=b.get(f) for f in ("isTargetItem","isTargetDomain")) or bool(
                (a.get("isTargetItem") or b.get("isTargetItem") or a.get("isTargetDomain") or b.get("isTargetDomain"))
                and any(a.get(f)!=b.get(f) for f in ("parentId","text")))
            for s in (a,b):
                ids.update(x for x in (s.get("ca"),s.get("cb")) if x)
        if ids and row["summary"] != "导入已有画布":
            for snapshot in (previous,doc):
                rows=indexed(snapshot)
                frontier=set(ids)
                while frontier:
                    children={k for k,s in rows.items() if s.get("parentId") in frontier or s.get("ca") in frontier or s.get("cb") in frontier}
                    frontier=children-ids
                    ids.update(children)
            touched=set(records) if broad else set()
            for rec in records.values():
                if not rec["refs"]: touched.add(rec["id"])  # legacy result without traceability
            while True:
                more={key for key,r in records.items() if set(r["refs"]) & (ids|touched)}
                if more<=touched: break
                touched.update(more)
            for key in touched:
                if datetime.fromisoformat(records[key]["generated_at"]) <= datetime.fromisoformat(row["modified_at"]):
                    affected[key]={**records[key],"status":"needs_review" if broad or not records[key]["refs"] else "stale",
                                   "version":head,"scope_changed":broad}
        previous=doc
    reviewed=[]
    for review in conn.execute("SELECT * FROM reviews WHERE graph_id=?", (gid,)):
        result=affected.get(review["result_id"])
        if result and result["version"] <= review["reviewed_version"] and result["generated_at"] == review["generated_at"]:
            reviewed.append(dict(review))
            del affected[review["result_id"]]
    return {"version":head,"results":list(affected.values()),"reviewed":reviewed}


def annotate_run(conn, manager, run):
    """Expose review status on read while retaining the original saved analysis."""
    report=impact_report(conn,manager,run["id"],run["steps"])
    results=dependencies(run["steps"])
    for affected in report["results"]:
        record=results[affected["id"]]["result"]
        record["architecture_status"]=affected["status"]
        record["affected_version"]=affected["version"]
    run["architecture_version"]=report["version"]
    run["architecture_review_count"]=len(report["results"])
