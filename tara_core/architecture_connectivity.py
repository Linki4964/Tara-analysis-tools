"""Connectivity of the editable board. Coordinates and containment are never graph edges."""
import re


def assessment_role(shape):
    return shape.get("isAssessmentRole") is True or shape.get("nodeKind") in {"actor", "attacker"}


def component(shape):
    if assessment_role(shape):
        return False
    if shape.get("flowType"):
        return shape["flowType"] == "component"
    return shape.get("kind") in {"rect", "circle", "dashedRect"} and not shape["id"].startswith("frame-")


def relation_type(label):
    for kind, pattern in (
        ("deployment", r"部署|内置|承载|托管|deploy|hosted"),
        ("protection", r"保护|防护|protect"),
        ("diagnostic", r"诊断|diagnos"),
        ("storage", r"存储|读写|store"),
        ("communication", r"连接|接入|通信|通讯|报文|指令|信号|传输|会话|交换|反馈|CAN|API|communication|connect"),
    ):
        if re.search(pattern, label or "", re.I):
            return kind
    return None


def compatible(kind, a, b):
    categories = {a.get("category"), b.get("category")}
    control = "control" in categories or any(n.get("nodeKind") in {"firewall", "ids", "hsm", "secoc"} for n in (a, b))
    if kind == "protection":
        return control
    if kind == "deployment":
        return any(n.get("category") in {"control", "software"} or n.get("nodeKind") == "firewall" for n in (a,b)) and bool(categories & {"hardware", "software", "external"})
    if control:
        return False
    ports = [n for n in (a,b) if n.get("nodeKind") == "obd" or "OBD" in n.get("text","").upper()]
    if ports:
        other = b if ports[0] is a else a
        suitable = other.get("category") == "bus" or other.get("nodeKind") in {"ecu","gateway"} or re.search(
            r"总线|网关|控制器|诊断仪|诊断工具|诊断适配器|scan.?tool|controller|gateway", other.get("text",""), re.I)
        return kind in {"communication","diagnostic"} and bool(suitable)
    if kind == "storage":
        return bool(categories & {"asset", "data"})
    if kind == "diagnostic":
        return any(re.search(r"obd|诊断|diagnos", str(n.get("nodeKind","")) + str(n.get("text","")), re.I) for n in (a,b))
    return kind == "communication" and not categories.intersection({"asset","data"})


def missing_relation(shape):
    if shape.get("nodeKind") == "obd" or "OBD" in shape.get("text", "").upper():
        return "请确认 OBD 接口接入的总线、网关或控制器"
    if shape.get("category") == "control" or shape.get("nodeKind") == "firewall":
        return "请确认安全控件的部署位置或保护对象"
    return "请确认该组件的实际对端及关系类型"


def item_matches(nodes, items):
    names = {name.strip().casefold() for item in items if isinstance((name := item.get("itemName")), str) and name.strip()}
    return [key for key, node in nodes.items() if any(
        name.strip().casefold() in names for name in [node.get("text", ""), *node.get("itemAliases", [])] if isinstance(name, str)
    )]


def connectivity(doc, items=()):
    rows = doc["shapes"]
    nodes = {n["id"]: n for n in rows if component(n)}
    links = {key: set() for key in nodes}
    targets = [key for key,n in nodes.items() if n.get("isTargetItem")]
    matches = item_matches(nodes, items)
    if matches:
        marked = [key for key in matches if key in targets]
        targets = marked or matches
    elif items:
        targets = [key for key in targets if nodes[key].get("targetReviewed")]
    target = targets[0] if len(targets) == 1 else None
    candidates = []
    invalid = []
    for e in rows:
        if e.get("kind") != "arrow":
            continue
        a, b = e.get("ca"), e.get("cb")
        if a == b or a not in nodes or b not in nodes:
            invalid.append(e["id"])
            continue
        label = e.get("text") or ""
        kind = e.get("relationType") or relation_type(label)
        status = e.get("relationStatus")
        if status not in {"documented","confirmed"} or not compatible(kind, nodes[a], nodes[b]) or not (e.get("evidence") or "").strip():
            candidates.append({"id":e["id"], "source":a, "target":b, "kind":kind, "label":label, "evidence":e.get("evidence") or ""})
            continue
        links[a].add(b)
        links[b].add(a)
    def walk(start):
        found = {start}
        pending = [start]
        while pending:
            new = links[pending.pop()] - found
            found.update(new)
            pending.extend(new)
        return found
    isolated = [key for key in nodes if not links[key]]
    remaining = set(nodes) - set(isolated)
    if target:
        remaining -= walk(target)
    groups = []
    while remaining:
        group = walk(min(remaining))
        groups.append(sorted(group))
        remaining -= group
    return {"target":target, "eligibleTargets":matches or list(nodes), "isolated":isolated,
            "groups":groups if target else [], "candidates":candidates, "invalidEdges":invalid,
            "nodes":[{"id":key, "name":n.get("text") or key, "hint":missing_relation(n)} for key,n in nodes.items()],
            "roles":[n["id"] for n in rows if assessment_role(n)],
            "valid":bool(target and not isolated and not groups and not invalid)}
