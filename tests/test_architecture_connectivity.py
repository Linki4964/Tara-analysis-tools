"""Exercise the production HTTP handlers with deterministic model replies and an isolated version DB."""
import json
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import AsyncMock, patch

import uvicorn
from fastapi import FastAPI

from backend.api import architecture, routes
from backend.services.architecture_versions import ArchitectureVersionManager
from tara_core.architecture_connectivity import connectivity


class ConnectivityWorkflow(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.manager = ArchitectureVersionManager(Path(directory.name) / "versions.db")
        for mock in (patch.object(architecture, "manager", self.manager),
                     patch.object(architecture, "get_run", new=AsyncMock(return_value={
                         "steps":[{"step_number":1,"result_data":{"items":[{"itemName":"热管理控制器"}]}}]}))):
            mock.start()
            self.addCleanup(mock.stop)
        app = FastAPI()
        app.include_router(architecture.router)
        app.include_router(routes.router)
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        self.base = "http://127.0.0.1:" + str(listener.getsockname()[1])
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets":[listener]}, daemon=True)
        thread.start()
        def stop():
            server.should_exit = True
            thread.join(5)
            listener.close()
        self.addCleanup(stop)
        for _ in range(200):
            if server.started:
                break
            time.sleep(.01)
        self.assertTrue(server.started)
        self.graph = "/architecture/project"

    def call(self, url, payload=None, expected=200):
        request = urllib.request.Request(self.base + url, data=json.dumps(payload).encode() if payload is not None else None,
                                         headers={"Content-Type":"application/json"})
        try:
            response = urllib.request.urlopen(request, timeout=10)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            data = json.load(response)
            self.assertEqual(response.status, expected, data)
            return data

    def commit(self, head, mode, expected=200, **fields):
        return self.call(self.graph + "/commit", {"mode":mode, "base_version":head["version"],
                          "revision":head.get("revision"), **fields}, expected)

    @staticmethod
    def fixture():
        def node(key, label, category, kind, x):
            return {"id":key,"text":label,"kind":"rect","flowType":"component","parentId":"D",
                    "nodeKind":kind,"category":category,"x":x,"y":15,"w":60,"h":30}
        return {"name":"测试架构", "shapes":[
            {"id":"D","kind":"dashedRect","flowType":"domain","x":0,"y":0,"w":900,"h":400},
            node("H","热管理控制器","hardware","ecu",100), node("V","VCU","hardware","ecu",200),
            node("C","CAN总线","bus","can",300), node("O","OBD接口","bus","obd",400),
            dict(node("R","攻击者","external","actor",500), isAssessmentRole=True),
            {"id":"ann","kind":"text","text":"节点说明"},
            {"id":"vc","kind":"arrow","ca":"V","cb":"C","text":"CAN报文","arrowDir":"single",
             "relationStatus":"documented","relationType":"communication","evidence":"VCU连接CAN总线"},
            {"id":"maybe","kind":"arrow","ca":"H","cb":"C","text":"通信（推断）","relationStatus":"candidate"}]}

    def test_draft_confirm_patch_and_history(self):
        doc = self.fixture()
        first = self.commit({"version":0}, "initial", doc=doc)
        report = first["connectivity"]
        self.assertEqual(first["version"],0)
        self.assertEqual(report["target"],"H")
        self.assertEqual(report["groups"],[["C","V"]])
        self.assertCountEqual(report["isolated"],["O","H"])
        self.assertEqual(report["roles"],["R"])
        self.assertIn("总线、网关或控制器", next(n["hint"] for n in report["nodes"] if n["id"]=="O"))
        self.commit(first, "publish", expected=422)
        self.assertEqual(self.call(self.graph+"/history")["versions"],[])
        # Opening and cancelling a preview does not mutate the working snapshot.
        self.assertEqual(self.call(self.graph+"/head")["doc"], first["doc"])
        second = self.commit(first,"confirm_relation",edgeId="maybe",source="H",target="C",
                             relationType="communication",evidence="接口表确认热管理控制器连接CAN总线")
        self.assertEqual(second["connectivity"]["groups"],[])
        self.assertEqual(second["connectivity"]["isolated"],["O"])
        self.commit(first,"confirm_relation",expected=409,source="O",target="C",relationType="diagnostic",evidence="旧请求")
        formal = self.commit(second,"confirm_relation",source="O",target="C",relationType="diagnostic",
                             evidence="测试接线表：OBD接口接入CAN总线")
        self.assertTrue(formal["connectivity"]["valid"])
        self.assertEqual(formal["version"],1)
        rows = {s["id"]:s for s in formal["doc"]["shapes"]}
        self.assertEqual(rows["H"]["created_by"],"ai")
        self.assertEqual(rows["maybe"]["created_by"],"ai")
        self.assertEqual(rows["maybe"]["last_modified_by"],"human")
        def geometry(doc):
            return {n["id"]:tuple(n.get(k) for k in ("x","y","w","h","parentId"))
                    for n in doc["shapes"] if n.get("kind") != "arrow"}
        self.assertEqual(geometry(doc),geometry(formal["doc"]))
        old = self.call(self.graph+"/head?version=1")
        kept = [s for s in formal["doc"]["shapes"] if s["id"] != "vc"]
        broken = self.commit(formal,"manual",edits=[{"id":"vc","op":"remove"}],order=[s["id"] for s in kept],name=doc["name"])
        self.assertTrue(broken["draft"])
        self.assertIn("V", broken["connectivity"]["isolated"])
        self.assertEqual(broken["version"],1)
        self.assertEqual(self.call(self.graph+"/head?version=1"),old)
        # Restore the working copy before exercising an atomic replacement in one AI patch.
        restored = self.commit(broken,"manual",doc=formal["doc"])
        instruction = "VCU连接热管理控制器"
        patch_json = {"operations":[{"op":"remove","id":"vc","relations":[]},
                      {"op":"add","id":"tmp_vh","fields":{"kind":"arrow","ca":"V","cb":"H","text":"通信"},
                       "evidence":instruction}], "suggestions":[]}
        with patch.object(architecture,"call_llm",return_value=json.dumps(patch_json)):
            proposal = self.call(self.graph+"/propose",{"base_version":restored["version"],"instruction":instruction,
                                                         "focus":["C","H","V"]})
        final = self.commit(restored,"patch",patch_id=proposal["patch_id"],selected=[0,1])
        self.assertFalse(final["draft"])
        self.assertTrue(final["connectivity"]["valid"])
        self.assertEqual(final["version"],2)
        self.assertEqual(geometry(doc),geometry(final["doc"]))
        self.assertEqual(self.call(self.graph+"/head?version=1"),old)

    def test_repointing_an_edge_cannot_reuse_old_evidence(self):
        doc = self.fixture()
        work = self.commit({"version":0},"initial",doc=doc)
        line = next(s for s in doc["shapes"] if s["id"] == "vc")
        line["cb"] = "H"
        work = self.commit(work,"manual",doc=doc)
        self.assertTrue(work["draft"])
        self.assertIn("V", work["connectivity"]["isolated"])
        self.assertEqual(next(c for c in work["connectivity"]["candidates"] if c["id"]=="vc")["evidence"],"")
        self.assertEqual(self.call(self.graph+"/history")["versions"],[])

    def test_generation_and_adoption(self):
        def ask(stage, instruction, context, *args, **kwargs):
            if stage == "systems":
                return {"target_item":{"name":"中央网关","system_id":"S01"},"systems":[{"id":"S01","name":"控制域"}]}
            if stage == "nodes":
                zone = context["system"]["id"]
                entries = ([("r","攻击者","actor","external")] if zone == "S00" else
                           [("g","中央网关","gateway","hardware"),("f","网关防火墙","firewall","control"),
                            ("d","OBD接口","obd","bus")])
                return {"system_id":zone,"nodes":[dict(key=k,label=l,type=t,category=c) for k,l,t,c in entries]}
            return {"edges":[]}
        with patch("tara_core.architecture.ask",side_effect=ask), patch("tara_core.architecture.embeddings",return_value={}), patch("tara_core.architecture.resolve_provider",return_value=None):
            result = self.call("/generate-diagram",{"description":"网关防火墙部署在中央网关。支持 OBD 诊断。攻击者为评估角色。"})
        self.assertTrue(result["success"],result)
        graph = result["reactFlow"]
        role = graph["assessmentRoles"][0]
        self.assertNotIn(role["id"],{n["id"] for n in graph["nodes"]})
        self.assertEqual(next(n["id"] for n in result["registry"] if n["is_assessment_role"]),role["id"])
        self.assertEqual(graph["edges"][0]["data"]["evidence"],"网关防火墙部署在中央网关")
        self.assertEqual(graph["edges"][0]["data"]["relationType"],"deployment")
        self.assertEqual(len(graph["edges"]),1)
        self.assertIsNone(result["connectivity"]["target"])
        staged = self.call("/architecture/draft-origin/commit",{"base_version":0,"mode":"migrate","doc":self.fixture()})
        adopted = self.call(self.graph+"/adopt/draft-origin",{})
        self.assertTrue(adopted["draft"])
        self.assertEqual(adopted["doc"],staged["doc"])
        self.assertEqual(adopted["version"],0)
        self.assertEqual(self.call(self.graph+"/history")["versions"],[])

    def test_old_version_repair_and_item_selection(self):
        doc = self.fixture()
        doc["shapes"][1]["text"] = "未映射的项目名称"
        with self.manager.db() as conn:
            conn.execute("INSERT INTO versions VALUES(?,?,?,?,?,?,?,?,?)",
                         ("project",1,0,"old","human","2025-01-01","历史版本","[]",json.dumps(doc)))
        old = self.call(self.graph+"/head?version=1")
        work = self.commit(old,"begin_repair")
        self.assertIsNone(work["connectivity"]["target"])
        work = self.commit(work,"select_target",target="V")
        self.assertEqual(work["connectivity"]["target"],"V")
        self.assertTrue(work["draft"])
        self.assertEqual(self.call(self.graph+"/head?version=1"),old)
        self.assertEqual(len(self.call(self.graph+"/history")["versions"]),1)
        # An already-saved threat can still follow its asset reference to the same role ID.
        steps = [{"step_number":1,"result_data":{"items":[]},"created_at":"2024-01-01T00:00:00"},
                 {"step_number":2,"result_data":{"assets":[{"assetId":"AS1","sourceDiagramId":"R"}]},
                  "created_at":"2024-01-01T00:00:00"},
                 {"step_number":3,"result_data":{"threats":[{"threatId":"TS1","targetAsset":"AS1"}]},
                  "created_at":"2024-01-01T00:00:00"}]
        with patch.object(architecture,"get_run",new=AsyncMock(return_value={"steps":steps})):
            trace = self.call(self.graph+"/reassess/TS1")
        self.assertIn("R", str(trace["evidence"]))
        self.assertIn("攻击者", str(trace["evidence"]))

    def test_gateway_control_review_and_locks(self):
        gateway = {"id":"g","kind":"rect","flowType":"component","text":"热管理控制器",
                   "nodeKind":"gateway","category":"hardware","user_confirmed":True}
        firewall = {"id":"f","kind":"rect","flowType":"component","text":"网关防火墙",
                    "nodeKind":"firewall","category":"control"}
        doc = {"name":"部署核验","shapes":[gateway,firewall]}
        work = self.commit({"version":0},"initial",doc=doc)
        fields = dict(source="f",target="g",relationType="deployment",evidence="网关设计清单确认内置防火墙",builtIn=True)
        self.commit(work,"confirm_relation",expected=409,**fields)
        self.commit(work,"confirm_relation",expected=422,**{**fields,"relationType":"communication"})
        work = self.commit(work,"manual",doc={**doc,"shapes":[{**gateway,"locked_fields":["builtInControls"]},firewall]})
        self.commit(work,"confirm_relation",expected=409,confirmed=["g"],**fields)
        work = self.commit(work,"manual",doc=doc)
        final = self.commit(work,"confirm_relation",confirmed=["g"],**fields)
        self.assertEqual(final["doc"]["shapes"][0]["builtInControls"][0]["id"],"f")
        self.assertFalse(final["draft"])

    def test_semantics_and_target_ambiguity(self):
        doc = self.fixture()
        rows = doc["shapes"]
        for shape in rows:
            shape["orphan"] = False
        rows += [{"id": "fw", "flowType":"component","kind":"rect","nodeKind":"firewall","category":"control"},
                 {"id": "bad", "kind":"arrow","ca":"fw","cb":"C","text":"CAN","evidence":"x",
                  "relationType":"communication","relationStatus":"confirmed"}]
        for i,(a,b) in enumerate([("V","V"),("V","missing"),("C","D")]):
            rows.append({"id":str(i),"kind":"arrow","ca":a,"cb":b})
        report = connectivity(doc, [{"itemName":"VCU"},{"itemName":"CAN总线"}])
        self.assertIsNone(report["target"])
        self.assertIn("fw", report["isolated"])
        self.assertCountEqual(report["invalidEdges"],["0","1","2"])
        self.assertFalse(report["valid"])
