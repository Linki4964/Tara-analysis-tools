import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from backend.api import architecture
from backend.api.architecture import validate_patch
from backend.services.architecture_versions import ArchitectureVersionManager, indexed
from backend.services.architecture_impact import impact_report


class ArchitectureVersionsTest(TestCase):
    def setUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.manager=ArchitectureVersionManager(Path(folder.name)/"versions.db")
        self.initial=self.commit(0,mode="initial",doc={"name":"Test","shapes":[
            {"id":"D","flowType":"domain","kind":"dashedRect","x":30,"y":20,"w":600,"h":400},
            {"id":"A","text":"BCM","isTargetItem":True,"flowType":"component","parentId":"D","kind":"rect",
             "x":48,"y":70,"w":100,"h":60,"locked_fields":["category"],"user_confirmed":True},
            {"id":"B","text":"gateway","kind":"rect","x":800,"y":20,"w":120,"h":50},
            {"id":"E","kind":"arrow","ca":"A","cb":"B","relationStatus":"documented",
             "relationType":"communication","evidence":"BCM连接gateway","text":"通信"}]})

    def commit(self,version,**data):
        return self.manager.commit("graph",{"base_version":version,**data})

    def propose(self,ops):
        pid=str(uuid4())
        with self.manager.db() as db:
            db.execute("INSERT INTO proposals VALUES(?,?,?,?)",("graph",pid,1,json.dumps({"operations":ops})))
        return pid

    def test_stale_and_confirmed(self):
        pid=self.propose([{"op":"update","id":"A","fields":{"text":"alias"}}])
        doc=json.loads(json.dumps(self.initial["doc"]))
        doc["shapes"][1].update(text="user",x=140)
        self.commit(1,mode="manual",doc=doc)
        payload=dict(mode="patch",patch_id=pid,selected=[0])
        with self.assertRaises(HTTPException):self.commit(1,confirmed=["A"],**payload)
        with self.assertRaises(HTTPException):self.commit(2,**payload)
        result=self.commit(2,confirmed=["A"],**payload)
        a=indexed(result["doc"])["A"]
        self.assertEqual((a["text"],a["x"],a["parentId"],a["created_version"],a["modified_version"]),("alias",140,"D",1,3))
        self.assertEqual(indexed(result["doc"])["B"],indexed(self.initial["doc"])["B"])

    def test_locked_even_with_confirmation(self):
        pid=self.propose([{"op":"update","id":"A","fields":{"category":"software"}}])
        with self.assertRaises(HTTPException):
            self.commit(1,mode="patch",patch_id=pid,selected=[0],confirmed=["A"])

    def test_partial_acceptance_and_layout(self):
        pid=self.propose([{"op":"add","id":"tmp_c","fields":{"text":"C","parentId":"D"}},
                          {"op":"add","id":"tmp_e","fields":{"kind":"arrow","ca":"A","cb":"tmp_c"}}])
        with self.assertRaises(HTTPException):
            self.commit(1,mode="patch",patch_id=pid,selected=[1])
        final=self.commit(1,mode="patch",patch_id=pid,selected=[0,1],confirmed=["A"])
        before,after=indexed(self.initial["doc"]),indexed(final["doc"])
        self.assertTrue(all(after[k]==v for k,v in before.items()))
        child=next(s for s in after.values() if s.get("text")=="C")
        self.assertEqual(child["parentId"],"D")
        self.assertTrue(any(s.get("cb")==child["id"] for s in after.values()))
        self.assertGreater(child["x"],before["A"]["x"]+before["A"]["w"])

    def test_delete_deps_rollback(self):
        pid=self.propose([{"op":"remove","id":"B","relations":["E"]},{"op":"remove","id":"E","relations":[]}])
        with self.assertRaises(HTTPException):self.commit(1,mode="patch",patch_id=pid,selected=[0])
        draft=self.commit(1,mode="patch",patch_id=pid,selected=[0,1],confirmed=["A"])
        self.assertTrue(draft["draft"])
        res=self.commit(1,mode="rollback",revision=draft["revision"],target_version=1)
        self.assertEqual(res["version"],2)
        self.assertEqual(indexed(res["doc"])["B"]["created_by"],"ai")
        with self.manager.db() as db:
            self.assertEqual(len(self.manager.history(db,"graph")),2)
            self.assertIn("B",indexed(self.manager.head(db,"graph",2)["doc"]))

    def test_concurrent_writers(self):
        def submit(i):
            doc={**self.initial["doc"],"name":str(i)}
            try:return self.commit(1,mode="manual",doc=doc)["version"]
            except HTTPException as exc:return exc.status_code
        with ThreadPoolExecutor() as pool:self.assertEqual(sorted(pool.map(submit,[1,2])),[2,409])

    def test_prompt_validation(self):
        for fields in ({"x":99},{"id":"different"},{"assetCode":"invalid"},{"ca":"absent"}):
            with self.assertRaises(HTTPException):
                validate_patch({"operations":[{"op":"update","id":"A","evidence":"req","fields":fields}]},{"A":{}},"req")

    def test_proposal_repairs_invalid_actor_edge_and_accepts_suggestion_text(self):
        doc = self.initial["doc"]
        doc["shapes"].append({"id": "ACTOR", "kind": "rect", "nodeKind": "actor", "text": "External role"})
        self.commit(1, mode="manual", doc=doc)
        instruction = "Document a Bluetooth interface for gateway B."
        interface = {"op": "add", "id": "tmp_bt", "fields": {"kind": "rect", "text": "Bluetooth"},
                     "evidence": instruction}
        role_edge = {"op": "add", "id": "tmp_edge", "fields": {"kind": "arrow", "ca": "ACTOR", "cb": "tmp_bt"},
                     "evidence": instruction}
        first = {"operations": [interface, role_edge], "suggestions": []}
        corrected = {"operations": [interface], "suggestions": "The external role stays separate."}
        with patch.object(architecture, "manager", self.manager), patch.object(
            architecture, "call_llm", side_effect=[json.dumps(first), json.dumps(corrected)]
        ) as model:
            result = architecture.propose("graph", {"base_version": 2, "instruction": instruction,
                                                    "focus": ["B", "ACTOR"]})
        self.assertEqual(model.call_count, 2)
        self.assertIn("validation_error", json.loads(model.call_args.args[1]))
        self.assertEqual(result["operations"], [interface])
        self.assertEqual(result["suggestions"], [corrected["suggestions"]])

    def test_downstream_scope(self):
        steps=[{"result_data":{"assets":[{"assetId":"assetA","sourceDiagramId":"A","damageScenarios":[{"scenarioId":"ds"}]},
                                         {"assetId":"assetB","sourceDiagramId":"B"}],"threats":[{"threatId":"ts","targetAsset":"assetA"}],
                               "attackPaths":[{"attackPathId":"ap","relatedThreats":["ts"]}],
                               "riskTreatments":[{"treatmentId":"risk","relatedAttackPath":"ap"}]},
                "created_at":"2000-01-01T00:00:00+00:00"}]
        with self.manager.db() as db:
            steps[0]["created_at"]=self.manager.history(db,"graph")[0]["modified_at"]
        # Results generated after v1, before v2.
        from datetime import datetime,timezone
        steps[0]["created_at"]=datetime.now(timezone.utc).isoformat()
        doc=json.loads(json.dumps(self.initial["doc"]))
        doc["shapes"][1]["assetCode"]="Hw"
        self.commit(1,mode="manual",doc=doc)
        with self.manager.db() as db:
            rows=impact_report(db,self.manager,"graph",steps)["results"]
        self.assertEqual({r["id"] for r in rows},{"assetA","ds","ts","ap","risk"})
        doc["shapes"][1]["isTargetItem"]=False
        doc["shapes"][2]["isTargetItem"]=True
        self.commit(2,mode="manual",doc=doc)
        with self.manager.db() as db:
            rows=impact_report(db,self.manager,"graph",steps)["results"]
        self.assertEqual(len(rows),6)
        self.assertTrue(all(r["status"]=="needs_review" for r in rows))


    def test_geometry_only_and_reorder_audit(self):
        doc=json.loads(json.dumps(self.initial["doc"]))
        doc["shapes"][1]["x"]+=12
        doc["shapes"].append(doc["shapes"].pop(2))
        result=self.commit(1,mode="manual",doc=doc)
        with self.manager.db() as db:
            revision=self.manager.history(db,"graph")[0]
        self.assertEqual(result["version"],2)
        self.assertIn("A",revision["affected"])
        self.assertTrue(set(revision["affected"]) & {"E","B"})
        self.assertEqual(indexed(result["doc"])["D"]["modified_version"],1)

    def test_expand_only_local_container(self):
        doc=json.loads(json.dumps(self.initial["doc"]))
        doc["shapes"][0].update(w=155,h=120)
        self.commit(1,mode="manual",doc=doc)
        pid=self.propose([{"op":"add","id":"tmp_c","fields":{"text":"C","parentId":"D"}}])
        final=self.commit(2,mode="patch",patch_id=pid,selected=[0])
        rows=indexed(final["doc"])
        self.assertEqual(rows["B"],indexed(self.initial["doc"])["B"])
        child=next(s for s in rows.values() if s.get("text")=="C")
        self.assertGreaterEqual(rows["D"]["h"]+rows["D"]["y"],child["y"]+child["h"])
