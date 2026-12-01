"""Append-only architecture versions. SQLite serializes CAS and snapshot writes across workers."""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException
from tara_core.architecture_connectivity import compatible, component, connectivity

AUDIT = {"created_by", "last_modified_by", "created_version", "modified_version"}
FIELDS = {"text", "nodeKind", "category", "assetCode", "isTargetItem", "isTargetDomain",
          "isBoundaryInterface", "parentId", "ca", "cb", "arrowDir"}
REFS = ("ca", "cb", "parentId")
EMPTY = {"name": "整车架构图", "shapes": []}


def fail(message, status=422):
    raise HTTPException(status, message)


def indexed(doc):
    return {s["id"]: s for s in doc["shapes"]}


def reordered(before, after):
    common = set(before) & set(after)
    left = [key for key in before if key in common]
    right = [key for key in after if key in common]
    if left == right:
        return set()
    stationary = {key for a,_,n in SequenceMatcher(None,left,right,autojunk=False).get_matching_blocks()
                  for key in left[a:a+n]}
    return common - stationary


def diff(before, after):
    left, right = indexed(before), indexed(after)
    moved = reordered(left,right)
    return [{"id": key, "op": "add" if key not in left else "remove" if key not in right else "update",
             "before": left.get(key), "after": right.get(key),
             **({"order_changed":True} if key in moved else {})}
            for key in dict.fromkeys([*left, *right]) if left.get(key) != right.get(key) or key in moved]


def related(rows, key):
    return {i for i, s in rows.items() if any(s.get(f) == key for f in REFS)}


def integrity(rows):
    for key, s in rows.items():
        for f in REFS:
            ref = s.get(f)
            if ref and (ref not in rows or ref == key or rows[ref].get("kind") == "arrow"):
                fail(f"{key}.{f} 引用了无效对象 {ref}，请同时选择依赖操作")
        seen = {key}
        parent = s.get("parentId")
        while parent:
            if parent in seen:
                fail("边界不能循环包含")
            seen.add(parent)
            parent = rows[parent].get("parentId") if parent in rows else None


def place(shape, rows):
    parent = rows.get(shape.get("parentId"), {})
    siblings = [s for s in rows.values() if s.get("parentId") == shape.get("parentId") and s.get("kind") != "arrow"]
    w, h = (280, 180) if shape.get("flowType") in ("system_boundary", "domain") else (152, 64)
    left, top = parent.get("x", 0) + 16, parent.get("y", 0) + 40
    def clear(x, y):
        return all(x+w+8 <= s.get("x",0) or x >= s.get("x",0)+s.get("w",0)+8 or
                   y+h+8 <= s.get("y",0) or y >= s.get("y",0)+s.get("h",0)+8 for s in siblings)

    # Try actual gaps beside/below existing objects before growing a container.
    xs = sorted({left, *(max(left,s.get("x",0)+s.get("w",0)+16) for s in siblings)})
    ys = sorted({top, *(max(top,s.get("y",0)+s.get("h",0)+16) for s in siblings)})
    available = [(x,y) for y in ys for x in xs if clear(x,y)]
    if parent:
        def growth(point):
            x,y=point
            return (max(0,x+w+12-parent["x"]-parent["w"])+max(0,y+h+12-parent["y"]-parent["h"]), y, x)
        available.sort(key=growth)
    for x,y in available:
        shape.update(x=x,y=y,w=w,h=h)
        if not parent:
            return
        # Compute all required ancestor bounds before changing any of them.
        updates = []
        child = shape
        container = parent
        while container:
            width=max(container["w"],child["x"]+child["w"]+12-container["x"])
            height=max(container["h"],child["y"]+child["h"]+12-container["y"])
            if (width,height)==(container["w"],container["h"]):
                break
            if container.get("user_confirmed") or set(container.get("locked_fields",[])) & {"w","h","width","height","size"}:
                break
            expanded={**container,"w":width,"h":height}
            def overlaps(box,other):
                return (box["x"]<other.get("x",0)+other.get("w",0) and other.get("x",0)<box["x"]+box["w"]
                        and box["y"]<other.get("y",0)+other.get("h",0) and other.get("y",0)<box["y"]+box["h"])
            if any(other["id"]!=container["id"] and other.get("kind")!="arrow" and
                   other.get("parentId")==container.get("parentId") and overlaps(expanded,other) and
                   not overlaps(container,other) for other in rows.values()):
                break
            updates.append((container,width,height))
            child,container=expanded,rows.get(container.get("parentId"))
        if container and (child["x"]+child["w"]+12>container["x"]+container["w"] or
                          child["y"]+child["h"]+12>container["y"]+container["h"]):
            continue
        for container,width,height in updates:
            container.update(w=width,h=height)
        return
    fail("域内空间不足，请调整或解锁边界后再接受新增节点")


class ArchitectureVersionManager:
    def __init__(self, path=None):
        self.path = path

    @contextmanager
    def db(self):
        path = Path(self.path or os.getenv("TARA_ARCH_VERSION_DB") or Path.home()/".tara"/"architecture.sqlite3")
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                conn.execute("""CREATE TABLE IF NOT EXISTS versions(
                    graph_id TEXT, version INTEGER, parent_version INTEGER, patch_id TEXT, source TEXT,
                    modified_at TEXT, summary TEXT, affected TEXT, snapshot TEXT,
                    PRIMARY KEY(graph_id,version), UNIQUE(graph_id,patch_id))""")
                conn.execute("""CREATE TABLE IF NOT EXISTS proposals(
                    graph_id TEXT, patch_id TEXT PRIMARY KEY, base_version INTEGER, payload TEXT)""")
                conn.execute("""CREATE TABLE IF NOT EXISTS reviews(
                    graph_id TEXT, result_id TEXT, reviewed_version INTEGER, generated_at TEXT,
                    conclusion TEXT, PRIMARY KEY(graph_id,result_id))""")
                conn.execute("""CREATE TABLE IF NOT EXISTS architecture_drafts(
                    graph_id TEXT PRIMARY KEY, revision TEXT NOT NULL, snapshot TEXT NOT NULL)""")
                yield conn
        finally:
            conn.close()

    def head(self, conn, gid, version=None):
        row = conn.execute("SELECT version,snapshot FROM versions WHERE graph_id=? AND (? IS NULL OR version=?) ORDER BY version DESC LIMIT 1",
                           (gid, version, version)).fetchone()
        if not row and version not in (0, None):
            fail("版本不存在", 404)
        return {"version": row[0], "doc": json.loads(row[1])} if row else {"version": 0, "doc": EMPTY}

    def working(self, conn, gid, items=()):
        head = self.head(conn, gid)
        draft = conn.execute("SELECT revision,snapshot FROM architecture_drafts WHERE graph_id=?", (gid,)).fetchone()
        if draft:
            head.update(revision=draft["revision"], doc=json.loads(draft["snapshot"]))
        return {**head, "connectivity": connectivity(head["doc"], items), "draft": bool(draft)}

    def history(self, conn, gid):
        return [{**dict(r), "affected": json.loads(r["affected"])} for r in conn.execute(
            "SELECT graph_id,version,parent_version,patch_id,source,modified_at,summary,affected FROM versions WHERE graph_id=? ORDER BY version DESC", (gid,))]

    def write(self, conn, gid, head, doc, source, pid, summary, migrate=False, restore=False, items=(), draft_only=False):
        old = indexed(head["doc"])
        rows = indexed(doc)
        if len(rows) != len(doc["shapes"]):
            fail("对象 ID 重复")
        draft_row = conn.execute("SELECT snapshot FROM architecture_drafts WHERE graph_id=?", (gid,)).fetchone()
        staged = indexed(json.loads(draft_row[0])) if draft_row else {}
        # Carry per-object authorship across draft revisions and final publication.
        for key, shape in rows.items():
            previous = staged.get(key) or old.get(key)
            if migrate or restore or previous == shape:
                continue
            shape["created_by"] = (previous or {}).get("created_by") or source
            shape["last_modified_by"] = source
        report = connectivity(doc, items)
        if draft_only or not report["valid"]:
            revision = uuid4().hex
            conn.execute("INSERT OR REPLACE INTO architecture_drafts VALUES(?,?,?)",
                         (gid, revision, json.dumps(doc, ensure_ascii=False)))
            return {"version":head["version"], "revision":revision, "doc":doc, "draft":True, "connectivity":report}
        integrity(rows)
        conn.execute("DELETE FROM architecture_drafts WHERE graph_id=?", (gid,))
        moved = reordered(old,rows)
        version = head["version"] + 1
        for key, shape in rows.items():
            prev = old.get(key)
            if prev == shape and key not in moved:
                continue
            ignored = AUDIT | {"orphan"}
            if prev and shape.get("kind") == "arrow":
                if prev.get("ca") and prev.get("ca")==shape.get("ca"): ignored.update(("x1","y1"))
                if prev.get("cb") and prev.get("cb")==shape.get("cb"): ignored.update(("x2","y2"))
                if shape.get("ca") and shape.get("cb"): ignored.add("bends")
            if prev and key not in moved and all(prev.get(k) == shape.get(k) for k in (prev.keys() | shape.keys()) - ignored):
                rows[key] = prev
                continue
            shape.update(created_by=(prev or {}).get("created_by", shape.get("created_by", "unknown" if migrate or restore else source)),
                         last_modified_by=shape.get("last_modified_by", "unknown" if migrate else source),
                         created_version=(prev or {}).get("created_version",shape.get("created_version",version) if restore else version), modified_version=version,
                         locked_fields=shape.get("locked_fields", []), user_confirmed=shape.get("user_confirmed", False))
        doc = {**doc, "shapes": list(rows.values())}
        changes = diff(head["doc"], doc)
        if not changes and head["doc"] == doc and not summary.startswith("回滚"):
            return {**head, "connectivity":report, "draft":False}
        if changes and summary in ("人工编辑","接受 AI 增量修改"):
            counts={op:sum(c["op"]==op for c in changes) for op in ("add","update","remove")}
            details="、".join(f"{label} {counts[op]} 项" for op,label in
                             (("add","新增"),("update","修改"),("remove","删除")) if counts[op])
            summary=f"{summary} · {details}"
        conn.execute("INSERT INTO versions VALUES(?,?,?,?,?,?,?,?,?)",
                     (gid, version, head["version"], pid, source, datetime.now(timezone.utc).isoformat(),
                      summary, json.dumps([c["id"] for c in changes]), json.dumps(doc, ensure_ascii=False)))
        return {"version": version, "doc": doc, "draft": False, "connectivity": report}

    def commit(self, gid, data, items=()):
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            head = self.head(conn, gid)
            if data.get("base_version") != head["version"]:
                fail("版本已变化，请重新载入并检查修改", 409)
            work = self.working(conn, gid, items)
            if data.get("revision") != work.get("revision"):
                fail("草稿已变化，请重新载入并检查修改", 409)
            mode = data.get("mode")
            if mode == "begin_repair":
                if work["draft"]:
                    return work
                return self.write(conn,gid,head,work["doc"],"human",str(uuid4()),"建立整改草稿",items=items,draft_only=True)
            if mode == "select_target":
                target = data.get("target")
                if target not in work["connectivity"]["eligibleTargets"]:
                    fail("请选择当前 Item 对应的架构组件")
                rows = indexed(work["doc"])
                for key,node in rows.items():
                    if not component(node):
                        continue
                    if bool(node.get("isTargetItem")) != (key == target):
                        if "isTargetItem" in node.get("locked_fields",[]):
                            fail("分析对象标记已锁定",409)
                        node["isTargetItem"] = key == target
                    if key == target:
                        node["targetReviewed"] = True
                return self.write(conn,gid,head,{**work["doc"],"shapes":list(rows.values())},
                                  "human",str(uuid4()),"确认分析对象",items=items)
            if mode == "confirm_relation":
                rows = indexed(work["doc"])
                edge = rows.get(data.get("edgeId")) if data.get("edgeId") else None
                if data.get("edgeId") and (not edge or edge.get("kind") != "arrow"):
                    fail("候选关系不存在")
                a, b = data.get("source"), data.get("target")
                kind = data.get("relationType")
                evidence = str(data.get("evidence") or "").strip()
                if a == b or any(k not in rows or not component(rows[k]) for k in (a,b)):
                    fail("请选择两个不同的架构组件")
                if not compatible(kind, rows[a], rows[b]) or not evidence:
                    fail("请核对关系类型并填写确认依据")
                if edge and edge["id"] not in {c["id"] for c in work["connectivity"]["candidates"]}:
                    fail("这条关系已变化，请重新检查候选清单",409)
                if edge and edge.get("user_confirmed") and edge["id"] not in data.get("confirmed",[]):
                    fail("请确认更改已人工确认的关系",409)
                if edge and (a,b) != (edge.get("ca"),edge.get("cb")):
                    fail("候选关系的端点已变化",409)
                if any(rows[k].get("user_confirmed") and k not in data.get("confirmed",[]) for k in (a,b)):
                    fail("请确认更改人工确认节点的关联",409)
                labels = {"communication":"通信", "diagnostic":"诊断接入", "storage":"存储",
                          "protection":"保护", "deployment":"部署于"}
                updated = dict(edge or {"id":"arch_"+uuid4().hex, "kind":"arrow", "ca":a,"cb":b,
                                        "text":labels[kind], "arrowDir":"single"})
                updated.update(relationStatus="confirmed", relationType=kind, evidence=evidence, user_confirmed=True)
                if edge and any(updated.get(f) != edge.get(f) for f in edge.get("locked_fields",[])):
                    fail("关系字段已锁定",409)
                if data.get("builtIn"):
                    control, gateway = rows[a], rows[b]
                    if kind != "deployment" or control.get("category") != "control" or gateway.get("nodeKind") != "gateway":
                        fail("请选择控件部署于网关的关系")
                    if "builtInControls" in gateway.get("locked_fields",[]):
                        fail("网关内置功能已锁定",409)
                    existing = gateway.get("builtInControls", [])
                    gateway["builtInControls"] = [x for x in existing if x.get("id") != a] + [
                        {"id":a,"name":control.get("text",a),"evidence":evidence}]
                rows[updated["id"]] = updated
                doc = {**work["doc"], "shapes":list(rows.values())}
                return self.write(conn,gid,head,doc,"human",str(uuid4()),"确认架构关系",items=items)
            if mode == "publish":
                if not work["connectivity"]["valid"]:
                    fail({"message":"请先完成连通性整改", "connectivity":work["connectivity"]})
                return self.write(conn, gid, head, work["doc"], "human", str(uuid4()), "提交整改草稿", items=items)

            pid = str(uuid4())
            if mode == "rollback":
                target = data.get("target_version")
                if type(target) is not int or target < 0: fail("回滚版本无效")
                doc = self.head(conn, gid, target)["doc"]
                return self.write(conn, gid, head, doc, "human", pid, f"回滚到 v{target}", restore=True, items=items)
            if mode == "patch":
                row = conn.execute("SELECT * FROM proposals WHERE graph_id=? AND patch_id=?", (gid,data["patch_id"])).fetchone()
                if not row:
                    fail("修改预览不存在", 404)
                if conn.execute("SELECT 1 FROM versions WHERE graph_id=? AND patch_id=?", (gid,row["patch_id"])).fetchone():
                    fail("修改已提交", 409)
                original = self.head(conn, gid, row["base_version"])["doc"]
                proposal = json.loads(row["payload"])
                if proposal.get("_revision") != work.get("revision") and (work.get("revision") or proposal.get("_revision")):
                    fail("草稿已变化，请重新生成修改建议", 409)
                doc = apply_patch(proposal.get("_base",original), work["doc"], proposal, data)
                return self.write(conn, gid, head, doc, "ai", row["patch_id"], "接受 AI 增量修改", items=items)
            if mode not in ("manual", "initial", "migrate") or (mode == "migrate" and head["version"]) or (mode == "initial" and head["doc"]["shapes"]):
                fail("当前架构只能通过增量修改更新",409)
            doc = data.get("doc")
            if mode == "manual" and "edits" in data:
                rows = indexed(work["doc"])
                for edit in data["edits"]:
                    key=edit["id"]
                    if edit["op"]=="remove":
                        rows.pop(key,None)
                    elif edit["op"]=="add":
                        if key in rows: fail("新增 ID 已存在",409)
                        rows[key]={**edit["fields"],"id":key}
                    elif edit["op"]=="update" and key in rows:
                        previous = rows[key]
                        fields = edit["fields"]
                        locks = set(previous.get("locked_fields", []))
                        if any(f in locks and previous.get(f) != v for f,v in fields.items()):
                            fail("修改涉及锁定字段，请先解锁",409)
                        rows[key]={**previous,**fields,"id":key}
                    else: fail("人工修改操作无效")
                order=data["order"]
                if set(order)!=set(rows) or len(order)!=len(rows): fail("对象顺序无效")
                doc={"name":data["name"],"shapes":[rows[k] for k in order]}
            if not isinstance(doc,dict) or not isinstance(doc.get("shapes"),list) or not isinstance(doc.get("name"),str):
                fail("架构快照格式无效")
            if any(not isinstance(s,dict) or not isinstance(s.get("id"),str) or not s["id"] for s in doc["shapes"]):
                fail("对象缺少 ID")
            if mode == "manual":
                after = indexed(doc)
                for key,previous in indexed(work["doc"]).items():
                    updated = after.get(key)
                    if updated and previous.get("kind") == updated.get("kind") == "arrow":
                        changed = any(previous.get(f) != updated.get(f) for f in ("ca", "cb", "text", "relationType"))
                        if changed and updated.get("evidence") == previous.get("evidence"):
                            updated.update(relationStatus="candidate", evidence="")
                    locks = previous.get("locked_fields", [])
                    if locks and (key not in after or any(previous.get(f) != after[key].get(f) for f in locks)):
                        fail("修改涉及锁定字段，请先解锁",409)
            return self.write(conn, gid, head, doc, "ai" if mode=="initial" else "human", pid,
                              data.get("summary") or {"manual":"人工编辑","initial":"首次生成","migrate":"导入已有画布"}[mode],mode=="migrate", items=items, draft_only=mode=="migrate")


def apply_patch(base, current, proposal, decision):
    rows = {k: dict(v) for k,v in indexed(current).items()}
    original = indexed(base)
    ops = proposal["operations"]
    chosen = decision.get("selected")
    if not isinstance(chosen,list) or not chosen or any(type(i) is not int or not 0 <= i < len(ops) for i in chosen):
        fail("请选择有效操作")
    selected = [op for i,op in enumerate(ops) if i in chosen]
    chosen_ids={op["id"] for op in selected}
    for op in selected:
        missing=set(op.get("depends_on",[]))-chosen_ids
        if missing:
            fail(f"{op['id']} 还依赖操作 {', '.join(sorted(missing))}")
    ids = {o["id"]: "arch_"+uuid4().hex for o in selected if o["op"]=="add"}
    confirmed = set(decision.get("confirmed", []))
    for o in selected:
        key, action = o["id"], o["op"]
        fields = dict(o.get("fields", {}))
        if (fields.get("kind") == "arrow" or rows.get(key, {}).get("kind") == "arrow") and action != "remove":
            if action == "add" or {"ca","cb","text"} & fields.keys():
                fields.update(relationStatus="candidate", relationType=None, evidence=o.get("evidence",""))
        for f in REFS:
            if fields.get(f) in ids:
                fields[f] = ids[fields[f]]
        if action == "add":
            rows[ids[key]] = {**fields, "id":ids[key], "kind":fields.get("kind","rect"),"flowType":fields.get("flowType","component") if fields.get("kind")!="arrow" else None}
            continue
        prev, now = original.get(key), rows.get(key)
        if not prev or not now:
            fail(f"{key} 已不存在，请重新生成建议",409)
        if action == "update" and fields.get("nodeKind") in {"actor","attacker"} and component(now):
            fail("架构组件不能通过改为评估角色消除连通性问题")
        locks = set(now.get("locked_fields", []))
        if locks and (action=="remove" or locks.intersection(fields)):
            fail(f"{key} 含人工锁定字段，请先解锁或取消该操作",409)
        conflict = now != prev if action=="remove" else any(now.get(f)!=prev.get(f) for f in fields)
        if (now.get("user_confirmed") or conflict) and key not in confirmed:
            fail(f"{key} 已人工确认或在预览期间被修改，请确认冲突",409)
        if action=="remove":
            if not related(indexed(current),key).issubset(set(o.get("relations",[]))):
                fail(f"{key} 的依赖声明不完整，请重新生成建议",409)
            del rows[key]
        else:
            rows[key].update(fields)
    integrity(rows)
    current_rows=indexed(current)
    for o in selected:
        old=current_rows.get(o["id"],{})
        new=rows.get(ids.get(o["id"],o["id"]),{})
        for f in REFS:
            if old.get(f)==new.get(f):
                continue
            for key in (old.get(f),new.get(f)):
                target=current_rows.get(key,{})
                if target.get("user_confirmed") and key not in confirmed:
                    fail(f"{key} 已确认，需先确认其关联关系变更",409)
    # Place new parents before their children, without moving existing siblings.
    pending = set(ids.values())
    while pending:
        for key in sorted(pending):
            s = rows[key]
            if s.get("parentId") in pending:
                continue
            if s["kind"] != "arrow":
                place(s,{k:v for k,v in rows.items() if k not in pending})
                parent = rows.get(s.get("parentId"))
                if parent and (s["x"]+s["w"] > parent.get("x",0)+parent.get("w",0) or s["y"]+s["h"] > parent.get("y",0)+parent.get("h",0)):
                    fail("域内空间不足，请先扩大边界再接受新增节点")
            pending.remove(key)
            break
    for o in selected:
        if o["op"] == "remove": continue
        key=ids.get(o["id"],o["id"])
        s=rows[key]
        if s["kind"]=="arrow" and (not s.get("ca") or not s.get("cb") or s["ca"]==s["cb"]):
            fail("新增连线需要两个不同的有效端点")
        if s.get("parentId") and rows[s["parentId"]].get("flowType") not in ("domain","system_boundary"):
            fail("父节点必须是功能域或系统边界")
    # Attribute accepted edges to the proposal quote only when it states this exact pair.
    from tara_core.architecture import architecture_evidence, documented_interface_connections
    registry = [{"id":n["id"], "type":n.get("nodeKind",""), "category":n.get("category",""),
                 "label":n.get("text",""), "aliases":[{"key":n["id"],"label":label} for label in [n.get("text",""), *n.get("itemAliases", [])]]}
                for n in rows.values() if component(n)]
    for op in selected:
        edge = rows.get(ids.get(op["id"],op["id"]), {})
        quote = op.get("evidence","")
        if quote not in proposal.get("_sourceClauses", []) or edge.get("kind") != "arrow" or edge.get("relationStatus") != "candidate" or not quote:
            continue
        if edge.get("ca") not in rows or edge.get("cb") not in rows:
            continue
        proposal_edge = {"source":edge["ca"], "target":edge["cb"], "data_flow":edge.get("text","")}
        documented_interface_connections(registry, architecture_evidence(quote,registry), [proposal_edge])
        if proposal_edge.get("relationStatus") == "documented":
            edge.update(relationType=proposal_edge["relationType"], evidence=proposal_edge["evidence"],relationStatus="documented")
    return {**current,"shapes":list(rows.values())}

