import asyncio
import io
import json
import threading
import time
import unittest
from unittest.mock import patch

from tara_core import architecture as arch
from tara_core.services import assets_from_architecture
from tara_core.config import ProviderInfo


def node(key, label, kind, category):
    return {"key": key, "label": label, "type": kind, "category": category}


class DomainArchitectureTests(unittest.TestCase):
    def test_domain_pipeline(self):
        provider = ProviderInfo("openai", "main", "", "fake")
        batches = {
            "S00": [node("phone", "手机", "device", "external")],
            "S01": [node("tbox", "T-Box", "ecu", "hardware"), node("can", "通信CAN", "can", "bus")],
            "S02": [node("tcu", "远程信息处理器", "ecu", "hardware"),
                    node("motor", "电机", "actuator", "hardware"), node("lin", "LIN", "lin", "bus"),
                    node("key", "密钥", "key", "asset"), node("hsm", "安全芯片", "hsm", "control")],
            "S03": [], "S04": [], "S05": [],
        }
        requests = []
        lock = threading.Lock()
        active = peak = 0

        def respond(stage, instructions, context, selected, small, *, stream=None):
            nonlocal active, peak
            self.assertEqual(selected, provider)
            if stage == "systems":
                self.assertEqual(small, "small")
                return {"item_name": "测试架构", "systems": [
                    {"id": f"S{i:02d}", "name": f"域{i}"} for i in range(1, 6)]}
            if stage == "nodes":
                domain = context["system"]["id"]
                with lock:
                    active += 1
                    peak = max(peak, active)
                time.sleep(0.03)
                with lock:
                    active -= 1
                    requests.append(domain)
                return {"system_id": domain, "nodes": batches[domain]}
            self.assertCountEqual(requests, batches)
            ids = [n["id"] for n in context["nodes"]]
            if "仅分析不同域" in instructions:
                self.assertEqual(set(ids), {"S00_N001", "S01_N001", "S01_N002"})
                pairs = [("S00_N001", "S01_N002", "通信"), ("S02_N001", "S00_N001", "越界")]
            elif len(ids) == 2:
                pairs = [("can", "tbox", "控制指令"), ("tbox", "can", "控制指令"),
                         ("tbox", "tbox", "自环"), ("fake", "can", "幻觉")]
            else:
                pairs = [("tcu", "lin", "信号"), ("lin", "motor", "驱动"),
                         ("key", "tcu", "存储"), ("tcu", "motor", "绕过总线")]
            return {"edges": [{"source": a, "target": b, "direction": "single", "data_flow": flow}
                              for a, b, flow in pairs]}

        def encode(labels):
            basis = [0] * len(labels)
            vectors = {}
            for i, label in enumerate(labels):
                vector = basis.copy()
                vector[i] = 5
                vectors[label] = vector
            return list(vectors.values())

        with patch.object(arch, "ask", side_effect=respond), patch.object(arch, "resolve_provider", return_value=provider), \
             patch.dict(arch.os.environ, {"TARA_DIAGRAM_SMALL_MODEL": "small"}), \
             patch("backend.rag.embeddings.encode_documents", side_effect=encode):
            progress = []
            graph = asyncio.run(arch.extract_graph("T-Box 通过通信CAN与手机通信。", "测试",
                                                   lambda kind, text: progress.append(text)))
        self.assertIn("识别架构骨架", progress[0])
        self.assertTrue(any("S02" in line and "识别到 5 个候选节点" in line for line in progress))
        self.assertTrue(any("别名合并" in line and "S01_N001" in line for line in progress))
        self.assertIn("保留 2 条", progress[-1])
        self.assertEqual(peak, 4)
        self.assertEqual(graph["alias_map"]["S02"]["tcu"], "S01_N001")
        self.assertEqual(len(graph["edges"]), 2)
        self.assertEqual(len(graph["candidates"]), 3)
        self.assertEqual(sum(e["direction"] == "double" for e in graph["edges"]), 1)
        self.assertEqual(len(graph["warnings"]), 5)
        self.assertCountEqual([n["label"] for n in graph["registry"] if n["orphan"]], ["电机","LIN","密钥","安全芯片"])
        nodes = {n["id"]: n for n in graph["reactFlow"]["nodes"]}
        self.assertEqual(nodes["S00"]["type"], "domain")
        self.assertEqual(nodes["S00"]["parentId"], "BOUNDARY_ARCHITECTURE")
        self.assertEqual(nodes["S00_N001"]["parentId"], "S00")
        self.assertEqual(nodes["S02"]["type"], "domain")
        self.assertEqual(nodes["S02_N001"]["extent"], "parent")
        self.assertEqual(nodes["S02_N001"]["parentId"], "S02")
        self.assertTrue(all(n["created_by"] == n["last_modified_by"] == "ai" for n in graph["registry"]))
        self.assertTrue(all(n["data"]["created_by"] == n["data"]["last_modified_by"] == "ai"
                            for n in graph["reactFlow"]["nodes"]))

    def test_model_provenance_is_assigned_by_application(self):
        from copy import deepcopy
        from tara_core.services import normalize_arch_model
        raw = {"item": {"id": "item", "name": "显示系统"},
               "components": [{"id": "c1", "name": "显示器", "category": "hardware", "kind": "ecu",
                               "created_by": "human", "last_modified_by": "human"}]}
        generated, _ = normalize_arch_model(raw)
        self.assertEqual(generated["components"][0]["created_by"], "ai")
        generated["components"][0].update(created_by="human", last_modified_by="human")
        updated, _ = normalize_arch_model(deepcopy(generated), base=generated)
        self.assertEqual(updated["components"][0]["last_modified_by"], "human")
        proposal = deepcopy(generated)
        proposal["components"][0]["name"] = "改名后的显示器"
        updated, _ = normalize_arch_model(proposal, base=generated)
        self.assertEqual(updated["components"][0]["created_by"], "human")
        self.assertEqual(updated["components"][0]["last_modified_by"], "ai")

    def test_stream_accepts_new_skeleton_without_legacy_item_name(self):
        from tara_core.llm import _is_complete_stream_json
        skeleton = {"boundary_name": "整车边界", "target_item": {"name": "TBOX", "system_id": "S01"},
                    "systems": [{"id": "S01", "name": "通信域", "zone_type": "domain", "is_target_domain": True}]}
        self.assertTrue(_is_complete_stream_json(json.dumps(skeleton), "systems"))
        del skeleton["target_item"]["name"]
        self.assertFalse(_is_complete_stream_json(json.dumps(skeleton), "systems"))

    def test_target_boundary_and_missing_local_interface_connection(self):
        # The model supplies non-contiguous domain IDs. Both CAN endpoints already
        # have other edges, so orphan-only review would miss the local bus link.
        long_flow = "远程车辆控制业务请求及状态反馈"
        batches = {
            "S00": [node("app", "手机APP", "device", "external"), node("cloud", "云端", "vendor", "external")],
            "S01": [node("gateway", "中央网关", "gateway", "hardware"),
                    {**node("duplicate", "T-Box", "ecu", "hardware"), "is_target_item": True}],
            "S02": [node("unit", "远程信息处理器", "ecu", "hardware"), node("bus", "整车CAN", "can", "bus"),
                    node("hsm", "安全芯片", "hsm", "control")],
        }

        def respond(stage, instructions, context, *args, **kwargs):
            if stage == "systems":
                return {"boundary_name": "试验车边界", "target_item": {"name": "车载终端", "system_id": "S07"},
                        "systems": [{"id": "S04", "name": "网关域"}, {"id": "S07", "name": "终端域"}]}
            if stage == "nodes":
                self.assertEqual(context["target_item"], {"name": "车载终端", "system_id": "S02"})
                return {"system_id": context["system"]["id"], "nodes": batches[context["system"]["id"]]}
            ids = {n["label"]: n["id"] for n in context["nodes"]}
            pairs = []
            if context["scope"] == "跨域":
                pairs = [("整车CAN", "中央网关", "CAN报文"), ("手机APP", "云端", long_flow)]
            elif context["scope"] == "终端域":
                if "focus_nodes" in context:
                    self.assertIn(ids["整车CAN"], context["focus_nodes"])
                    pairs = [("远程信息处理器", "整车CAN", "CAN报文")]
                else:
                    pairs = [("安全芯片", "远程信息处理器", "密钥保护")]
            return {"edges": [{"source": ids[a], "target": ids[b], "data_flow": flow, "direction": "double"}
                              for a, b, flow in pairs]}

        source = "远程信息处理器经整车CAN与中央网关通信，安全芯片保护远程信息处理器。手机APP与云端通信。"
        with patch.object(arch, "ask", side_effect=respond), patch.object(arch, "embeddings", return_value={}):
            graph = asyncio.run(arch.extract_graph(source, "试验车", items=[{"itemName":"远程信息处理器"}]))
        self.assertEqual([s["is_target_domain"] for s in graph["systems"]], [False, False, True])
        nodes = {n["id"]: n for n in graph["reactFlow"]["nodes"]}
        self.assertEqual(nodes["BOUNDARY_VEHICLE"]["data"]["label"], "试验车边界")
        self.assertEqual(nodes["S02"]["parentId"], "BOUNDARY_VEHICLE")
        self.assertEqual(nodes["S00_N001"]["parentId"], "S00")
        item = nodes[graph["alias_map"]["S01"]["duplicate"]]
        self.assertEqual(item["parentId"], "S02")
        self.assertTrue(item["data"]["isTargetItem"])
        self.assertEqual(item["data"]["taraAssetType"], "Hw")
        self.assertEqual(len(graph["edges"]), 4)
        flow = next(e for e in graph["reactFlow"]["edges"] if e["data"]["data_flow"] == long_flow)
        self.assertEqual((flow["label"], flow["data"]["full_label"]), (long_flow[:8] + "...", long_flow))

    def test_source_evidence_survives_domain_split_and_recovers_missing_edges(self):
        provider = ProviderInfo("openai", "main", "", "fake")
        systems = [{"id": "S01", "name": "温度采集域"}, {"id": "S02", "name": "显示域"}]
        batches = {
            "S00": [node("terminal", "操作终端", "device", "external"),
                    node("cloud", "云平台", "vendor", "external"),
                    node("actor", "攻击者", "attacker", "external")],
            "S01": [node("controller", "采集控制器", "ecu", "hardware"),
                    node("bus", "设备 CAN 总线", "can", "bus"),
                    node("spare", "备用接口", "usb", "bus")],
            "S02": [node("display", "显示控制器", "ecu", "hardware"),
                    node("firewall", "防火墙", "firewall", "control")],
        }
        bus_statement = "采集控制器经设备CAN总线与显示控制器通信"
        external_statement = "操作终端和云平台交换状态"
        protection_statement = "显示域的控制器由防火墙保护"
        source = "；".join([bus_statement, external_statement, "另有攻击者角色待评审，" + protection_statement])
        calls = []

        def respond(stage, instructions, context, selected, small, *, stream=None):
            if stage == "systems":
                return {"item_name": "显示系统", "systems": systems}
            if stage == "nodes":
                domain = context["system"]["id"]
                return {"system_id": domain, "nodes": batches[domain]}
            scope = context["scope"]
            ids = {n["label"]: n["id"] for n in context["nodes"]}
            focused = context.get("focus_nodes")
            calls.append((scope, bool(focused)))
            self.assertNotIn("攻击者", ids)
            if scope in {"温度采集域", "跨域"}:
                self.assertIn(bus_statement, context["evidence"])
            if scope == "显示域":
                self.assertIn(protection_statement, context["evidence"])
            if scope == "车外外部实体":
                self.assertIn(external_statement, context["evidence"])

            pair = None
            if scope == "跨域" and not focused:
                pair = ("设备 CAN 总线", "显示控制器")
            elif focused and scope == "温度采集域":
                self.assertNotIn(ids["备用接口"], focused)
                pair = ("采集控制器", "设备 CAN 总线")
            elif focused and scope == "车外外部实体":
                pair = ("操作终端", "云平台")
            elif focused and scope == "显示域":
                pair = ("防火墙", "显示控制器")
            return {"edges": [] if not pair else [
                {"source": ids[pair[0]], "target": ids[pair[1]], "direction": "single", "data_flow": "关系"}]}

        with patch.object(arch, "resolve_provider", return_value=provider), \
             patch.object(arch, "ask", side_effect=respond), patch.object(arch, "embeddings", return_value={}):
            progress = []
            graph = asyncio.run(arch.extract_graph(source, "显示系统", lambda kind, text: progress.append(text)))

        names = {n["id"]: n["label"] for n in graph["registry"]}
        links = {(names[e["source"]], names[e["target"]]) for e in graph["edges"]}
        self.assertEqual(links, {("采集控制器", "设备 CAN 总线"), ("设备 CAN 总线", "显示控制器"),
                                 ("操作终端", "云平台")})
        self.assertCountEqual([n["label"] for n in graph["registry"] if n["orphan"]], ["攻击者", "备用接口", "防火墙"])
        self.assertTrue(any("遗漏复核完成" in line for line in progress))
        self.assertTrue(any(focused for _, focused in calls))

    def test_infers_only_compatible_unique_interface_peers(self):
        from tara_core.architecture import infer_missing_interface_links

        registry = [
            {"id": "app", "system_id": "S00", "type": "device", "label": "Mobile App"},
            {"id": "cloud", "system_id": "S00", "type": "vendor", "label": "TSP Cloud"},
            {"id": "role", "system_id": "S00", "type": "actor", "category": "external", "label": "attacker"},
            {"id": "host", "system_id": "S01", "type": "ecu", "label": "TBOX"},
            *({"id": kind, "system_id": "S01", "type": kind, "label": label, "is_boundary_interface": True}
              for kind, label in (("bluetooth", "BLE"), ("protocol", "TSP API"), ("obd", "OBD"))),
        ]
        links = infer_missing_interface_links(registry, [])
        self.assertEqual({(edge["source"], edge["target"]) for edge in links},
                         {("app", "bluetooth"), ("cloud", "protocol"), ("host", "bluetooth"), ("host", "protocol")})
        self.assertTrue(all(edge["inferred"] for edge in links))

    def test_external_interfaces_participate_in_cross_domain_inference_and_review(self):
        batches = {
            "S00": [node("app", "手机APP", "device", "external"), {**node("tester", "诊断适配器", "device", "external"), "is_boundary_interface": True}],
            "S01": [node("unit", "通信主控", "ecu", "hardware"), node("BT01", "蓝牙接口", "bluetooth", "bus"),
                    node("OBD01", "诊断插座", "obd", "bus"),
                    {**node("port", "维护端口", "protocol", "bus"), "is_boundary_interface": True},
                    node("local", "内部协议", "protocol", "bus"),
                    {**node("sensor", "温度传感器", "sensor", "hardware"), "is_boundary_interface": True}],
        }
        observed = []

        def respond(stage, instructions, context, *args, **kwargs):
            if stage == "systems":
                return {"item_name": "通信系统", "systems": [{"id": "S01", "name": "通信域"}]}
            if stage == "nodes":
                return {"system_id": context["system"]["id"], "nodes": batches[context["system"]["id"]]}
            ids = {n["label"]: n["id"] for n in context["nodes"]}
            pairs = []
            if context["scope"] == "跨域":
                observed.append(set(context.get("focus_nodes", [])))
                self.assertEqual(set(context["boundary_interface_ids"]), {ids[n] for n in ("蓝牙接口", "诊断插座", "维护端口", "诊断适配器")})
                self.assertEqual(context["domain_names"]["S01"], "通信域")
                self.assertNotIn("内部协议", ids)
                self.assertNotIn("温度传感器", ids)
                self.assertIn("另支持 BLE 配对", context["evidence"])
                if context.get("focus_nodes"):
                    self.assertIn(ids["维护端口"], context["focus_nodes"])
                    pairs = [("手机APP", "蓝牙接口"), ("诊断适配器", "诊断插座")]
            elif context["scope"] == "通信域":
                pairs = [("通信主控", "蓝牙接口"), ("通信主控", "诊断插座")]
            return {"edges": [{"source": ids[a], "target": ids[b], "direction": "double", "data_flow": "通信"}
                              for a, b in pairs]}

        source = "手机APP经蓝牙连接通信主控。另支持 BLE 配对。诊断适配器经 OBD-II 读取通信主控状态。维护端口预留。"
        progress = []
        with patch.object(arch, "ask", side_effect=respond), patch.object(arch, "embeddings", return_value={}):
            graph = asyncio.run(arch.extract_graph(source, "通信系统", lambda kind, msg: progress.append(msg)))
        self.assertEqual(len(observed), 2)
        self.assertEqual(len(graph["edges"]), 4)
        self.assertEqual({n["label"] for n in graph["registry"] if n["orphan"]},
                         {"内部协议", "维护端口", "温度传感器"})
        self.assertTrue(any("3/4" in line for line in progress))
        self.assertTrue(any("跨域对端待确认" in line and "维护端口" in line for line in progress))

    def test_documented_interface_connections_and_unverified_context(self):
        batches = {
            "S00": [node("role", "外部攻击者", "actor", "external")],
            "S01": [node("display", "显示控制器", "ecu", "hardware"),
                    node("BT01", "蓝牙接口", "bluetooth", "bus"),
                    node("obd", "OBD接口", "obd", "bus")],
        }

        def respond(stage, instructions, context, *args, **kwargs):
            if stage == "systems":
                return {"item_name": "显示系统", "systems": [{"id": "S01", "name": "显示域"}]}
            if stage == "nodes":
                domain = context["system"]["id"]
                return {"system_id": domain, "nodes": batches[domain]}
            ids = {n["label"]: n["id"] for n in context["nodes"]}
            self.assertNotIn("外部攻击者", ids)
            self.assertTrue(all("攻击者" not in clause for clause in context["evidence"]))
            # A candidate for an undocumented port must not become a normal edge.
            return {"edges": [{"source": ids["显示控制器"], "target": ids["OBD接口"],
                               "direction": "double", "data_flow": "组件连接"}]} if "显示控制器" in ids else {"edges": []}

        progress = []
        with patch.object(arch, "ask", side_effect=respond), patch.object(arch, "embeddings", return_value={}):
            graph = asyncio.run(arch.extract_graph(
                "显示控制器连接蓝牙接口。外部攻击者与OBD接口仅列为评估背景。", "显示系统",
                lambda kind, text: progress.append(text)))
        registry = {n["label"]: n for n in graph["registry"]}
        self.assertEqual(len(graph["edges"]), 1)
        edge = graph["edges"][0]
        self.assertEqual({edge["source"], edge["target"]},
                         {registry["显示控制器"]["id"], registry["蓝牙接口"]["id"]})
        self.assertTrue(registry["OBD接口"]["interface_review_pending"])
        self.assertTrue(registry["外部攻击者"]["is_assessment_role"])
        self.assertFalse(registry["蓝牙接口"]["orphan"])
        self.assertTrue(any("依据原文明确" in line for line in progress))
        self.assertTrue(any("接口缺少正常架构资料依据" in warning for warning in graph["warnings"]))

    def test_review_failure_keeps_initial_connections(self):
        provider = ProviderInfo("openai", "main", "", "fake")

        def respond(stage, instructions, context, selected, small, *, stream=None):
            if stage == "systems":
                return {"item_name": "显示系统", "systems": [{"id": "S01", "name": "显示域"}]}
            if stage == "nodes":
                domain = context["system"]["id"]
                rows = [] if domain == "S00" else [
                    node("display", "显示器", "ecu", "hardware"),
                    node("bus", "显示总线", "can", "bus"),
                    node("control", "保护模块", "hsm", "control")]
                return {"system_id": domain, "nodes": rows}
            if context.get("focus_nodes"):
                raise arch.LLMError("Read timed out", 504)
            return {"edges": [{"source": "display", "target": "bus", "direction": "double", "data_flow": "状态"}]}

        with patch.object(arch, "resolve_provider", return_value=provider), patch.object(arch, "ask", side_effect=respond):
            graph = asyncio.run(arch.extract_graph("显示器连接显示总线，保护模块的部署位置待确认。", "显示系统"))
        self.assertEqual(len(graph["edges"]), 1)
        self.assertEqual([n["label"] for n in graph["registry"] if n["orphan"]], ["保护模块"])
        self.assertTrue(any("遗漏关系复核失败" in warning for warning in graph["warnings"]))

    def test_alias_matching_handles_spacing_without_matching_identifier_substrings(self):
        self.assertIsNotNone(arch.alias_pattern("TBOX").search("t-box 经总线连接"))
        self.assertIsNotNone(arch.alias_pattern("设备CAN总线").search("设备 can 总线"))
        self.assertIsNone(arch.alias_pattern("can").search("candidate"))

    def test_custom_gateway_defaults_to_active_model(self):
        provider = ProviderInfo("anthropic", "gpt-6.1-sol", "https://gateway.example", "fake", "anthropic")
        self.assertEqual(arch.select_skeleton_model(provider, ""), provider.model)
        self.assertEqual(arch.select_skeleton_model(provider, "small"), "small")
        official = ProviderInfo("anthropic", "main", "https://api.anthropic.com", "fake", "anthropic")
        self.assertEqual(arch.select_skeleton_model(official, ""), "claude-haiku-4-5")

    def test_unavailable_skeleton_model_retries_with_active_model(self):
        provider = ProviderInfo("anthropic", "main", "https://gateway.example", "fake", "anthropic")
        requests, progress = [], []

        def respond(selected, system, prompt, *args, **options):
            requests.append((options["stream_schema"], selected.model))
            if selected.model == "claude-haiku-4-5":
                raise arch.LLMError("No available channel for model claude-haiku-4-5 under group GPT-Codex-Pro (distributor)", 503)
            if options["stream_schema"] == "systems":
                return json.dumps({"item_name": "显示系统", "systems": []})
            return json.dumps({"system_id": "S00", "nodes": [node("phone", "手机", "device", "external")]})

        with patch.object(arch, "resolve_provider", return_value=provider), \
             patch.dict(arch.os.environ, {"TARA_DIAGRAM_SMALL_MODEL": "claude-haiku-4-5"}), \
             patch.object(arch, "call_llm_with_info", side_effect=respond):
            graph = asyncio.run(arch.extract_graph("手机显示系统。", "显示系统", lambda kind, text: progress.append(text)))

        self.assertEqual(requests, [("systems", "claude-haiku-4-5"), ("systems", "main"), ("nodes", "main")])
        self.assertEqual(len(graph["registry"]), 1)
        self.assertTrue(any("自动切换" in line and "main" in line for line in progress))

    def test_domain_empty_stream_switches_to_buffered_without_regenerating_successful_domains(self):
        from tara_core import llm
        provider = ProviderInfo("anthropic", "main", "https://gateway.example", "fake", "anthropic")
        requests = []
        progress = []
        lock = threading.Lock()

        def respond(request, timeout):
            body = json.loads(request.data)
            data = json.loads(body["messages"][-1]["content"].split("\n输入资料\n", 1)[1])
            domain = data.get("system", {}).get("id")
            scope = domain or data.get("scope", "systems")
            with lock:
                requests.append((scope, body["stream"]))
            if domain == "S01" and body["stream"]:
                return io.BytesIO(b": keepalive\r\n\r\n: ping\r\n\r\n")
            if scope == "systems":
                result = {"item_name": "显示系统", "systems": [
                    {"id": "S01", "name": "显示域"}, {"id": "S02", "name": "采集域"}]}
            elif domain:
                rows = {"S00": [node("terminal", "终端", "device", "external")],
                        "S01": [node("display", "显示器", "ecu", "hardware")],
                        "S02": [node("sampler", "采集器", "ecu", "hardware")]}
                result = {"system_id": domain, "nodes": rows[domain]}
            else:
                result = {"edges": []}
            return io.BytesIO(json.dumps({"content": [{"type": "text", "text": json.dumps(result)}],
                                          "stop_reason": "end_turn"}).encode())

        with patch.object(arch, "resolve_provider", return_value=provider), \
             patch.dict(arch.os.environ, {"TARA_DIAGRAM_SMALL_MODEL": "", "TARA_DIAGRAM_STREAM": "true"}), \
             patch.object(llm.urllib.request, "urlopen", side_effect=respond), \
             patch.object(arch, "embeddings", return_value={}):
            graph = asyncio.run(arch.extract_graph("显示系统与外部终端连接。", "显示系统",
                                                   lambda kind, text: progress.append(text)))

        self.assertCountEqual([mode for scope, mode in requests if scope == "S01"], [True, False])
        for scope in ("systems", "S00", "S02"):
            self.assertEqual(sum(key == scope for key, _ in requests), 1)
        self.assertTrue(all(not stream for scope, stream in requests if scope == "跨域"))
        self.assertCountEqual([entry["system_id"] for entry in graph["registry"]], ["S00", "S01", "S02"])
        self.assertTrue(any("S01 收到空响应" in line and "非流式" in line for line in progress))
        cards = [line.split("\n", 1) for line in progress if "\n#" in line]
        by_card = {}
        for trace_id, detail in cards:
            by_card[trace_id] = detail
        self.assertEqual(len([v for v in by_card.values() if "域内节点 S01" in v]), 2)
        self.assertTrue(any("域内节点 S01" in v and "本次请求未完成" in v for v in by_card.values()))
        self.assertTrue(any("域内节点 S01" in v and "已完成结构化输出" in v for v in by_card.values()))

    def test_empty_response_retry_is_bounded_and_preserves_diagnostics(self):
        from tara_core import llm
        provider = ProviderInfo("anthropic", "main", "https://gateway.example", "fake", "anthropic")
        requests = []

        def respond(request, timeout):
            requests.append(json.loads(request.data)["stream"])
            return io.BytesIO(b": ping\n\n")

        with patch.object(arch, "resolve_provider", return_value=provider), \
             patch.dict(arch.os.environ, {"TARA_DIAGRAM_SMALL_MODEL": "", "TARA_DIAGRAM_STREAM": "false"}), \
             patch.object(llm.urllib.request, "urlopen", side_effect=respond):
            with self.assertRaises(arch.LLMError) as err:
                asyncio.run(arch.extract_graph("显示系统。", "显示系统"))
        self.assertEqual(requests, [False, False])
        self.assertIn("事件 0 个", str(err.exception))
        self.assertIn("已重试一次", str(err.exception))
        self.assertEqual(err.exception.status_code, 502)

    def test_edge_proxy_timeout_recovers_only_the_failed_scope(self):
        from tara_core import llm
        import urllib.error
        provider = ProviderInfo("anthropic", "main", "https://gateway.example", "fake", "anthropic")
        requests, progress = [], []
        message = ("The origin web server did not return a complete response within the 120-second "
                   "Proxy Read Timeout window. (request id: edge-test)")
        lock = threading.Lock()

        def respond(request, timeout):
            body = json.loads(request.data)
            data = json.loads(body["messages"][-1]["content"].split("\n输入资料\n", 1)[1])
            domain = data.get("system", {}).get("id")
            scope = domain or data.get("scope", "systems")
            with lock:
                requests.append((scope, body["stream"]))
                attempt = sum(key == scope for key, _ in requests)
            if scope == "systems" and body["stream"]:
                # Prior empty responses can leave the pipeline using JSON mode.
                return io.BytesIO(b": ping\n\n")
            if scope == "systems":
                result = {"item_name": "显示系统", "systems": [
                    {"id": "S01", "name": "显示域"}, {"id": "S02", "name": "采集域"}]}
            elif domain:
                rows = [] if domain == "S00" else [
                    node("unit", "显示器" if domain == "S01" else "采集器", "ecu", "hardware"),
                    node("bus", "显示总线" if domain == "S01" else "采集总线", "can", "bus")]
                result = {"system_id": domain, "nodes": rows}
            elif scope == "显示域" and attempt == 1:
                raise urllib.error.HTTPError("https://gateway.example", 500, "Gateway timeout", {},
                                             io.BytesIO(json.dumps({"error": {"message": message}}).encode()))
            elif scope in ("显示域", "采集域"):
                source, target = [n["id"] for n in data["nodes"]]
                result = {"edges": [{"source": source, "target": target, "direction": "double", "data_flow": "状态"}]}
            else:
                result = {"edges": []}
            return io.BytesIO(json.dumps({"content": [{"type": "text", "text": json.dumps(result)}],
                                          "stop_reason": "end_turn"}).encode())

        with patch.object(arch, "resolve_provider", return_value=provider), \
             patch.dict(arch.os.environ, {"TARA_DIAGRAM_SMALL_MODEL": "", "TARA_DIAGRAM_STREAM": "true"}), \
             patch.object(llm.urllib.request, "urlopen", side_effect=respond), \
             patch.object(arch, "embeddings", return_value={}):
            graph = asyncio.run(arch.extract_graph("显示器连接显示总线。采集器连接采集总线。", "显示系统",
                                                   lambda kind, text: progress.append(text)))

        self.assertEqual([stream for scope, stream in requests if scope == "显示域"], [False, True])
        self.assertEqual(sum(scope == "采集域" for scope, _ in requests), 1)
        self.assertEqual(sum(scope == "S01" for scope, _ in requests), 1)
        self.assertEqual([stream for scope, stream in requests if scope == "跨域"], [True])
        self.assertEqual(len(graph["edges"]), 2)
        self.assertTrue(any("显示域" in line and "网关超时重试成功" in line for line in progress))

    def test_gateway_timeout_retry_is_bounded_and_respects_stream_opt_out(self):
        from tara_core import llm
        provider = ProviderInfo("anthropic", "main", "https://gateway.example", "fake", "anthropic")
        for enabled in ("true", "false"):
            with self.subTest(enabled=enabled), patch.object(arch, "resolve_provider", return_value=provider), \
                 patch.dict(arch.os.environ, {"TARA_DIAGRAM_SMALL_MODEL": "", "TARA_DIAGRAM_STREAM": enabled}), \
                 patch.object(arch, "call_llm_with_info", side_effect=[
                    llm.LLMGatewayTimeoutError("Proxy Read Timeout (request id: first)", 504),
                    llm.LLMGatewayTimeoutError("Proxy Read Timeout (request id: second)", 504),
                 ]) as model:
                with self.assertRaises(arch.LLMError) as raised:
                    asyncio.run(arch.extract_graph("显示系统。", "显示系统"))
                self.assertEqual(model.call_count, 2)
                self.assertEqual([call.kwargs["stream"] for call in model.call_args_list], [enabled == "true"] * 2)
                self.assertIn("request id: first", str(raised.exception))
                self.assertIn("request id: second", str(raised.exception))
                self.assertIn("已重试一次", str(raised.exception))

    def test_official_deepseek_length_limit_retries_only_the_failed_domain(self):
        from tara_core import llm
        provider = ProviderInfo("deepseek", "deepseek-flash", "https://api.deepseek.com", "fake", "openai")
        lock = threading.Lock()
        for stream in ("true", "false"):
            with self.subTest(stream=stream):
                requests, progress = [], []

                def respond(request, timeout):
                    body = json.loads(request.data)
                    data = json.loads(body["messages"][-1]["content"].split("\n输入资料\n", 1)[1])
                    domain = data.get("system", {}).get("id")
                    scope = domain or data.get("scope", "systems")
                    with lock:
                        requests.append((scope, body))
                        attempt = sum(key == scope for key, _ in requests)
                    if domain == "S01" and attempt == 1:
                        if body["stream"]:
                            events = [
                                {"choices": [{"delta": {"reasoning_content": "reasoning sample"}}]},
                                {"choices": [{"delta": {"content": '{"system_id":"S01","nodes":['}, "finish_reason": "length"}],
                                 "usage": {"completion_tokens": 16384, "completion_tokens_details": {"reasoning_tokens": 16370}}},
                            ]
                            return io.BytesIO(("".join("data: " + json.dumps(event) + "\n\n" for event in events)
                                               + "data: [DONE]\n\n").encode())
                        return io.BytesIO(json.dumps({"choices": [{"message": {"content": '{"nodes":['},
                                                                  "finish_reason": "length"}]}).encode())
                    if scope == "systems":
                        result = {"item_name": "显示系统", "systems": [
                            {"id": "S01", "name": "显示域", "zone_type": "domain"},
                            {"id": "S02", "name": "采集域", "zone_type": "domain"}]}
                    elif domain:
                        rows = {"S00": [node("terminal", "终端", "device", "external")],
                                "S01": [node("display", "显示器", "ecu", "hardware")],
                                "S02": [node("sampler", "采集器", "ecu", "hardware")]}
                        result = {"system_id": domain, "nodes": rows[domain]}
                    else:
                        result = {"edges": []}
                    return io.BytesIO(json.dumps({"choices": [{"message": {"content": json.dumps(result)},
                                                              "finish_reason": "stop"}]}).encode())

                with patch.object(arch, "resolve_provider", return_value=provider), \
                     patch.dict(arch.os.environ, {"TARA_DIAGRAM_SMALL_MODEL": "", "TARA_DIAGRAM_STREAM": stream}), \
                     patch.object(llm.urllib.request, "urlopen", side_effect=respond), \
                     patch.object(arch, "embeddings", return_value={}):
                    graph = asyncio.run(arch.extract_graph("显示系统。", "显示系统",
                                                           lambda kind, text: progress.append(text)))

                retries = [body for scope, body in requests if scope == "S01"]
                self.assertEqual([body["max_tokens"] for body in retries], [16384, 32768])
                self.assertEqual(retries[1], {**retries[0], "max_tokens": 32768})
                self.assertEqual([body["max_tokens"] for scope, body in requests if scope == "systems"], [8192])
                self.assertEqual(sum(scope == "S02" for scope, _ in requests), 1)
                self.assertCountEqual([entry["system_id"] for entry in graph["registry"]], ["S00", "S01", "S02"])
                self.assertTrue(any("S01 达到输出上限" in line and "32768" in line for line in progress))
                self.assertTrue(any("S01 输出长度重试成功" in line for line in progress))

    def test_deepseek_output_limit_retry_is_bounded(self):
        from tara_core import llm
        provider = ProviderInfo("deepseek", "deepseek-flash", "https://api.deepseek.com", "fake", "openai")
        with patch.object(arch, "resolve_provider", return_value=provider), \
             patch.dict(arch.os.environ, {"TARA_DIAGRAM_SMALL_MODEL": ""}), \
             patch.object(arch, "call_llm_with_info", side_effect=llm.LLMOutputLimitError("limit", 502)) as model:
            with self.assertRaises(arch.LLMError) as raised:
                asyncio.run(arch.extract_graph("显示系统。", "显示系统"))
        self.assertEqual([call.args[4] for call in model.call_args_list], [8192, 16384])
        self.assertIn("已重试一次", str(raised.exception))
        custom = ProviderInfo("deepseek", "deepseek-flash", "https://gateway.example", "fake", "openai")
        self.assertEqual(arch.diagram_output_budget("nodes", custom, custom.model), 4096)

    def test_busy_domain_recovers_with_shared_cooldown_and_serial_requests(self):
        from tara_core import llm
        provider = ProviderInfo("deepseek", "deepseek-flash", "https://api.deepseek.com", "fake", "openai")
        lock = threading.Lock()
        counts, after_busy, progress = {}, [], []
        degraded = threading.Event()
        active = 0

        def respond(stage, instructions, context, *args, **kwargs):
            nonlocal active
            if stage == "systems":
                return {"item_name": "显示系统", "systems": [
                    {"id": f"S{i:02d}", "name": f"显示域{i}"} for i in range(1, 6)]}
            domain = context.get("system", {}).get("id") or context.get("scope")
            with lock:
                counts[domain] = counts.get(domain, 0) + 1
                attempt = counts[domain]
                active += 1
                if degraded.is_set():
                    after_busy.append(active)
            try:
                time.sleep(0.015 if domain == "S00" else 0.025)
                if domain == "S00" and attempt <= 2:
                    raise llm.LLMServiceBusyError(f"Service is too busy (request_id: busy-{attempt})")
                if stage == "nodes":
                    return {"system_id": domain, "nodes": [
                        node("terminal", "显示终端" + domain, "device" if domain == "S00" else "ecu",
                             "external" if domain == "S00" else "hardware")]}
                return {"edges": []}
            finally:
                with lock:
                    active -= 1

        def report(kind, text):
            progress.append(text)
            if "本轮剩余模型请求改为串行" in text:
                degraded.set()

        with patch.object(arch, "resolve_provider", return_value=provider), \
             patch.object(arch, "BUSY_BACKOFF_SECONDS", (0.01, 0.02)), \
             patch.object(arch, "ask", side_effect=respond), patch.object(arch, "embeddings", return_value={}):
            graph = asyncio.run(arch.extract_graph("显示系统。", "显示系统", report))
        self.assertEqual(counts["S00"], 3)
        self.assertTrue(all(counts[f"S{i:02d}"] == 1 for i in range(1, 6)))
        self.assertTrue(after_busy)
        self.assertEqual(max(after_busy), 1)
        self.assertEqual(len(graph["registry"]), 6)
        self.assertTrue(any("S00 服务繁忙重试成功" in line for line in progress))

    def test_busy_retries_are_bounded_and_respect_long_retry_after(self):
        from tara_core import llm
        provider = ProviderInfo("deepseek", "deepseek-flash", "https://api.deepseek.com", "fake", "openai")
        for delay, expected in ((None, 3), (90, 1)):
            with self.subTest(delay=delay), patch.object(arch, "resolve_provider", return_value=provider), \
                 patch.object(arch, "BUSY_BACKOFF_SECONDS", (0.001, 0.002)), \
                 patch.object(arch, "call_llm_with_info", side_effect=[
                     llm.LLMServiceBusyError(f"busy (request_id: {i})", delay) for i in range(3)]) as model:
                with self.assertRaises(arch.LLMError) as raised:
                    asyncio.run(arch.extract_graph("显示系统。", "显示系统"))
                self.assertEqual(model.call_count, expected)
                self.assertIn(f"request_id: {expected - 1}", str(raised.exception))
                if expected == 3:
                    self.assertIn("已重试两次", str(raised.exception))

    def test_initial_response_timeout_switches_transport_and_continues(self):
        from tara_core import llm
        provider = ProviderInfo("anthropic", "main", "https://gateway.example", "fake", "anthropic")
        requests = []

        def buffered(result):
            return io.BytesIO(json.dumps({
                "content": [{"type": "text", "text": json.dumps(result)}],
                "stop_reason": "end_turn",
            }).encode())

        def respond(request, timeout):
            body = json.loads(request.data)
            requests.append((body.get("stream", False), timeout, body["model"]))
            if len(requests) == 1:
                raise TimeoutError("Read timed out")
            if len(requests) == 2:
                return buffered({"item_name": "显示系统", "systems": []})
            return buffered({"system_id": "S00", "nodes": [node("terminal", "显示终端", "device", "external")]})

        with patch.object(arch, "resolve_provider", return_value=provider), \
             patch.dict(arch.os.environ, {"TARA_DIAGRAM_SMALL_MODEL": "", "TARA_DIAGRAM_STREAM": "true",
                                        "TARA_LLM_TIMEOUT_SECONDS": "300", "TARA_DIAGRAM_SKELETON_TIMEOUT_SECONDS": "90"}), \
             patch.object(llm.urllib.request, "urlopen", side_effect=respond):
            progress = []
            graph = asyncio.run(arch.extract_graph("外部显示终端。", "显示系统", lambda kind, text: progress.append(text)))

        self.assertEqual(requests, [(True, 90, "main"), (False, 90, "main"), (False, 300, "main")])
        self.assertEqual(len(graph["registry"]), 1)
        self.assertTrue(any("非流式请求自动重试一次" in line for line in progress))

    def test_initial_response_timeout_retries_at_most_once_and_respects_stream_opt_out(self):
        from tara_core import llm
        provider = ProviderInfo("anthropic", "main", "https://gateway.example", "fake", "anthropic")
        with patch.object(arch, "resolve_provider", return_value=provider), \
             patch.dict(arch.os.environ, {"TARA_DIAGRAM_SMALL_MODEL": "", "TARA_DIAGRAM_STREAM": "false"}), \
             patch.object(llm.urllib.request, "urlopen", side_effect=TimeoutError("Read timed out")) as model:
            with self.assertRaises(arch.LLMError) as raised:
                asyncio.run(arch.extract_graph("显示系统。", "显示系统"))

        self.assertEqual(model.call_count, 2)
        self.assertTrue(all(not json.loads(call.args[0].data).get("stream", False) for call in model.call_args_list))
        self.assertIn("已重试一次", str(raised.exception))

    def test_retry_is_limited_to_unavailable_alternate_model(self):
        provider = ProviderInfo("anthropic", "main", "https://gateway.example", "fake", "anthropic")
        cases = [
            ("small", [arch.LLMError("Read timed out", 504)], "small", 1),
            ("small", [arch.LLMError("Invalid API key", 401)], "small", 1),
            ("main", [arch.LLMError("No available channel for model main", 503)], "main", 1),
            ("small", [arch.LLMError("model_not_found", 404), arch.LLMError("No available channel for model main", 503)], "main", 2),
        ]
        for override, errors, last_model, calls in cases:
            with self.subTest(override=override, errors=errors), \
                 patch.object(arch, "resolve_provider", return_value=provider), \
                 patch.dict(arch.os.environ, {"TARA_DIAGRAM_SMALL_MODEL": override}), \
                 patch.object(arch, "call_llm_with_info", side_effect=errors) as model:
                with self.assertRaises(arch.LLMError) as failure:
                    asyncio.run(arch.extract_graph("显示系统。", "显示系统"))
                self.assertEqual(model.call_count, calls)
                self.assertIn(f"架构骨架（{last_model}）", str(failure.exception))
                self.assertEqual(failure.exception.status_code, errors[-1].status_code)

    def test_stream_reports_activity_before_generation_finishes(self):
        from backend.api.routes import diagram_progress_response
        release = threading.Event()

        def service(payload, report):
            report("step", "正在识别")
            if not release.wait(5):
                raise AssertionError("进度未及时送达")
            raise ValueError("本域生成失败")

        async def receive():
            stream = diagram_progress_response(service, {}).body_iterator
            first = json.loads(await anext(stream))
            self.assertEqual(first, {"type": "progress", "kind": "step", "text": "正在识别"})
            release.set()
            rest = [json.loads(line) async for line in stream]
            self.assertEqual(rest, [{"type": "error", "message": "本域生成失败"}])

        asyncio.run(receive())

    def test_registry_threshold_and_fallback(self):
        systems = arch.make_systems([{"name":"甲"}, {"name":"乙"}])
        batches = [{"nodes":[]}, {"nodes":[node("a","A","bad","hardware")]},
                   {"nodes":[node("b","B","bad","hardware"), node("s","S","bad","software"),
                             node("p","P","bad","bus")]}]
        with patch.object(arch, "embeddings", return_value={"A":[1, 0], "B":[0.88, 0.475]}):
            rows, _, _ = arch.register(systems, batches, [])
        self.assertEqual([n["type"] for n in rows], ["hw_other","hw_other","sw_other","protocol"])

    def test_semantic_match_uses_cosine_and_keeps_separate_categories(self):
        systems = arch.make_systems([{"name": "甲"}, {"name": "乙"}])
        batches = [{"nodes": []}, {"nodes": [node("a", "名称一", "ecu", "hardware")]},
                   {"nodes": [node("b", "名称二", "ecu", "hardware"), node("c", "名称三", "key", "asset")]}]
        with patch("backend.rag.embeddings.encode_documents", return_value=[[4, 0], [9, 1], [4, 0]]):
            registry, aliases, _ = arch.register(systems, batches, [])
        self.assertEqual(len(registry), 2)
        self.assertEqual(aliases["S01"]["a"], aliases["S02"]["b"])
        self.assertNotEqual(aliases["S01"]["a"], aliases["S02"]["c"])

    def test_reverse_flows_with_different_meanings_survive(self):
        rows = [{"source": "A", "target": "B", "direction": "single", "data_flow": "日志"},
                {"source": "B", "target": "A", "direction": "single", "data_flow": "升级固件"}]
        with patch.object(arch, "embeddings", return_value={"日志": [1, 0], "升级固件": [0, 1]}):
            self.assertEqual(len(arch.merge_edges(rows, [])), 2)

    def test_edited_board_inventory(self):
        shapes = [
            {"id": k, "flowType":"component", "text": k, "assetCode": code, "category": cat}
            for k, code, cat in [("修改后的 ECU","Hw","hardware"),("云","Ee","external"),("密钥","Dt","asset")]
        ] + [{"id":"F1","kind":"arrow","ca":"修改后的 ECU","cb":"云","text":"遥测"},
             {"id":"R","flowType":"component","text":"攻击者","nodeKind":"actor","assetCode":"Ee"},
             {"id":"candidate","kind":"arrow","ca":"云","cb":"修改后的 ECU","relationStatus":"candidate"},
             {"id":"F2","kind":"arrow","ca":"密钥","cb":"修改后的 ECU","text":"存储"}]
        result = assets_from_architecture({"diagram":{"shapes":shapes}})
        self.assertEqual([a["assetId"] for a in result["assets"]], ["AS_Hw_001","AS_Ee_001","AS_Dt_001","AS_Da_001"])
        self.assertEqual(result["assets"][-1]["description"], "修改后的 ECU → 云")
