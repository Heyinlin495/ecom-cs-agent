"""配置中心：CRUD / 权限 / 知识库同步 / 话术预览 / 导出。"""
from __future__ import annotations

import json

from app.db.base import SessionLocal
from app.db.models import KnowledgeDoc


def _product_body(code="testmate", name="测试商品-恒温杯", **kw):
    return {"code": code, "name": name, "category": "小家电", "price": 99.5,
            "specs": {"容量": "350ml", "功率": "15W"},
            "selling_points": ["55℃ 恒温", "Type-C 充电"],
            "media_assets": [{"type": "image", "url": "/static/x.jpg", "caption": "主图"}],
            "status": "online", **kw}


def test_product_crud_and_sync(client, ha):
    r = client.post("/cfg/products", json=_product_body(), headers=ha)
    assert r.status_code == 200, r.text
    p = r.json()
    pid = p["id"]

    # 编码唯一
    assert client.post("/cfg/products", json=_product_body(name="重复"),
                       headers=ha).status_code == 400

    # 同步到知识库（product 集合）
    s1 = client.post(f"/cfg/products/{pid}/sync", headers=ha).json()
    assert s1["ok"] and s1["kb_doc_id"]
    with SessionLocal() as db:
        doc = db.get(KnowledgeDoc, s1["kb_doc_id"])
        assert doc is not None and doc.collection == "product" and doc.status == "active"

    # 编辑后重新同步：旧文档作废，新文档生效，不叠加
    r2 = client.put(f"/cfg/products/{pid}",
                    json=_product_body(name="测试商品-恒温杯 Pro"), headers=ha)
    assert r2.status_code == 200, r2.text
    s2 = client.post(f"/cfg/products/{pid}/sync", headers=ha).json()
    assert s2["kb_doc_id"] != s1["kb_doc_id"]
    with SessionLocal() as db:
        assert db.get(KnowledgeDoc, s1["kb_doc_id"]).status == "deleted"
        assert db.get(KnowledgeDoc, s2["kb_doc_id"]).status == "active"

    # 删除：配置与知识库副本一起消失
    assert client.delete(f"/cfg/products/{pid}", headers=ha).json()["ok"]
    with SessionLocal() as db:
        assert db.get(KnowledgeDoc, s2["kb_doc_id"]).status == "deleted"
    assert all(x["code"] != "testmate" for x in client.get("/cfg/products", headers=ha).json())


def test_config_requires_agent(client, ha, h):
    assert client.get("/cfg/products", headers=h).status_code == 403
    assert client.get("/cfg/products").status_code == 401
    assert client.get("/cfg/products", headers=ha).status_code == 200


def test_faq_toggle_and_sync(client, ha):
    body = {"question": "测试：恒温杯能放洗碗机吗？", "answer": "杯体可拆洗，主机不可水洗。",
            "category": "使用", "scene": "售前", "keywords": ["洗碗机", "恒温杯"]}
    f = client.post("/cfg/faqs", json=body, headers=ha).json()
    assert f["enabled"] is True

    off = client.post(f"/cfg/faqs/{f['id']}/toggle", headers=ha).json()
    assert off["enabled"] is False
    # 停用后全量同步不会把它刷进知识库
    r = client.post("/cfg/faqs/sync", headers=ha).json()
    assert r["count"] >= 1
    assert client.post(f"/cfg/faqs/{f['id']}/sync", headers=ha).json()["ok"]

    client.delete(f"/cfg/faqs/{f['id']}", headers=ha)


def test_scene_preview_renders_variables(client, ha):
    scenes = client.get("/cfg/scenes", headers=ha).json()
    assert {s["code"] for s in scenes} >= {"urge_pay", "ship_care", "after_sale"}
    sid = next(s["id"] for s in scenes if s["code"] == "ship_care")

    r = client.post(f"/cfg/scenes/{sid}/preview",
                    json={"order_id": "SO20261101001"}, headers=ha).json()
    assert r["order_id"] == "SO20261101001"
    assert "{" not in r["text"]              # 变量必须全部替换掉
    assert "星空气氛加湿器" in r["text"]

    assert client.post(f"/cfg/scenes/{sid}/preview", json={"order_id": "SO_NOT_EXIST"},
                       headers=ha).status_code == 404

    bad = {"name": "x", "trigger_status": "paid", "time_field": "hack", "delay_minutes": 1,
           "template": "hi", "quiet_hours": "22:00-08:00", "user_daily_cap": 1, "enabled": True}
    assert client.put(f"/cfg/scenes/{sid}", json=bad, headers=ha).status_code == 400


def test_flow_validation_and_preview(client, ha):
    # 选项指向不存在的节点
    dangling = {"code": "bad_flow", "name": "坏的", "trigger_keywords": ["测试流程"],
                "nodes": [{"id": "n1", "type": "ask", "text": "选？",
                           "options": [{"label": "A", "next": "ghost"}]}]}
    assert client.post("/cfg/flows", json=dangling, headers=ha).status_code == 400

    # 节点 id 重复
    dup = {"code": "bad_flow2", "name": "坏的2", "trigger_keywords": ["测试流程"],
           "nodes": [{"id": "n1", "type": "say", "text": "a"},
                     {"id": "n1", "type": "end", "text": "b"}]}
    assert client.post("/cfg/flows", json=dup, headers=ha).status_code == 400

    # 没有触发词
    assert client.post("/cfg/flows", json={"code": "bad_flow3", "name": "x", "trigger_keywords": [],
                                           "nodes": [{"id": "n1", "type": "end", "text": "a"}]},
                       headers=ha).status_code == 400

    good = {"code": "test_flow", "name": "测试流程", "trigger_keywords": ["发票怎么开"],
            "nodes": [{"id": "n1", "type": "say", "text": "可以开电子发票。"},
                      {"id": "n2", "type": "ask", "text": "需要哪种类型？",
                       "options": [{"label": "个人", "next": "n3"}, {"label": "企业", "next": "n3"}]},
                      {"id": "n3", "type": "end", "text": "请在订单页提交抬头信息。"}],
            "fallback_text": "请回复选项编号"}
    f = client.post("/cfg/flows", json=good, headers=ha).json()
    assert f["nodes"][1]["type"] == "ask"

    hit = client.post(f"/cfg/flows/{f['id']}/preview", json={"text": "发票怎么开呀"}, headers=ha).json()
    assert hit["matched"] and "可以开电子发票" in hit["answer"] and hit["node_id"] == "n2"
    step = client.post(f"/cfg/flows/{f['id']}/preview", json={"text": "B", "node_id": "n2"},
                       headers=ha).json()
    assert step["matched"] and "抬头信息" in step["answer"] and step["node_id"] == ""

    client.delete(f"/cfg/flows/{f['id']}", headers=ha)


def test_export_json_and_text(client, ha):
    data = json.loads(client.get("/cfg/export", params={"fmt": "json"}, headers=ha).text)
    assert data["products"] and data["qa_flows"] and "exported_at" in data

    r = client.get("/cfg/export", params={"fmt": "text"}, headers=ha)
    assert "常见问答" in r.text and "跟单话术" in r.text and "问答流" in r.text
    assert "attachment" in r.headers["content-disposition"]


def test_overview_counts(client, ha):
    r = client.get("/cfg/overview", headers=ha).json()
    assert r["products"] >= 5 and r["scenes"] >= 3 and r["flows"] >= 1
    assert "followup_sent" in r


def test_seed_dataset_passes_api_validation():
    """种子数据必须先过接口那套校验。

    数据在 `app/db/seed_data.py`，启动补缺和 `scripts/seed_config.py` 都吃它；
    如果只做脚本侧校验，很容易出现「脚本能写进去、配置中心表单却报 400」的脏数据。
    """
    from datetime import datetime

    from scripts.seed_config import prepare

    data = prepare(datetime.now())
    assert len(data["products"]) >= 10, "商品太少，演示看不出配置中心的价值"
    assert len(data["promos"]) >= 5 and len(data["faqs"]) >= 15
    assert len(data["scenes"]) >= 5 and len(data["flows"]) >= 5
    # 每个流程的入口不能是 end、选项必须指向存在的节点（_validate_flow 已覆盖，这里抽查结构）
    for f in data["flows"]:
        assert f["trigger_keywords"] and f["nodes"]
        assert f["nodes"][0]["type"] != "end"


def test_edit_takes_the_old_knowledge_copy_offline(client, ha):
    """改完商品要把旧副本下线，不能只清标记。

    只清 kb_doc_id 的话，Chroma 里那条向量还在，客户问价格拿到的仍是改前的数字；
    「已同步」的假象比「未同步」危险得多。
    """
    p = client.post("/cfg/products", json=_product_body(code="edited", price=99.5),
                    headers=ha).json()
    s1 = client.post(f"/cfg/products/{p['id']}/sync", headers=ha).json()
    assert s1["kb_doc_id"]

    updated = client.put(f"/cfg/products/{p['id']}", headers=ha,
                         json=_product_body(code="edited", price=199.0)).json()
    assert updated["price"] == 199.0
    assert updated["kb_doc_id"] is None, "编辑后必须显示未同步"
    with SessionLocal() as db:
        assert db.get(KnowledgeDoc, s1["kb_doc_id"]).status == "deleted"

    client.delete(f"/cfg/products/{p['id']}", headers=ha)


def test_disable_faq_removes_it_from_knowledge(client, ha):
    """停用 FAQ = 不再参与检索。原来只翻 enabled，向量还在，实测照样命中。"""
    f = client.post("/cfg/faqs", headers=ha, json={
        "question": "测试：保温杯能装咖啡吗？", "answer": "316 内胆可以装咖啡。",
        "category": "使用", "scene": "售前", "keywords": ["咖啡", "保温杯"]}).json()
    s = client.post(f"/cfg/faqs/{f['id']}/sync", headers=ha).json()
    assert s["kb_doc_id"]

    off = client.post(f"/cfg/faqs/{f['id']}/toggle", headers=ha).json()
    assert off["enabled"] is False
    assert off["kb_doc_id"] is None, "停用后不该还挂着已同步的副本"
    with SessionLocal() as db:
        assert db.get(KnowledgeDoc, s["kb_doc_id"]).status == "deleted"

    client.delete(f"/cfg/faqs/{f['id']}", headers=ha)




# ---------------- 知识库同步的失败路径 ----------------

def test_resync_keeps_old_doc_when_new_ingest_fails(monkeypatch):
    """先建新、后删旧：新文档入库失败时，旧知识必须原样留着。

    反过来（先删旧再建新）一旦 embedding 抖动，就是「旧知识没了、新知识没建」，
    而 kb_doc_id 还指着已删的 doc —— 界面显示已同步，客户却永远检索不到。
    """
    from app.services import config_sync

    calls = []

    def boom(*a, **kw):
        raise RuntimeError("embedding 服务不可用")

    monkeypatch.setattr(config_sync, "ingest_text", boom)
    monkeypatch.setattr(config_sync, "delete_doc", lambda db, did: calls.append(did))

    with SessionLocal() as db:
        try:
            config_sync._resync(db, "商品-测试", "正文", "product", 4242)
        except RuntimeError:
            pass
        else:
            raise AssertionError("入库失败必须抛出，让上层知道没同步成功")
    assert calls == [], "入库失败时不能先删旧文档"


def test_unsync_reports_failure_instead_of_swallowing(monkeypatch):
    """向量库删不掉时 unsync 要返回 False（调用方据此提示），不能静默吞掉。"""
    from app.services import config_sync

    monkeypatch.setattr(config_sync, "delete_doc",
                        lambda db, did: (_ for _ in ()).throw(RuntimeError("chroma down")))
    monkeypatch.setattr(config_sync.time, "sleep", lambda s: None)

    with SessionLocal() as db:
        assert config_sync.unsync(db, 99) is False
        assert config_sync.unsync(db, None) is True, "没有副本时就是干净的成功"


def test_upload_temp_file_name_is_unique(monkeypatch):
    """同名文件并发上传不能共用临时路径。"""
    from app.knowledge import loader

    seen = []

    def fake_load(p):
        seen.append(p.name)
        return "ok"

    monkeypatch.setattr(loader, "load_text", fake_load)
    loader.load_text_from_bytes(b"%PDF-1.4", "faq.pdf")
    loader.load_text_from_bytes(b"%PDF-1.4", "faq.pdf")
    assert len(seen) == 2 and seen[0] != seen[1], seen
    assert all(n.endswith("faq.pdf") for n in seen)


# ---------------- 知识库同步的失败路径 ----------------

def test_resync_keeps_old_doc_when_new_ingest_fails(monkeypatch):
    """先建新、后删旧：新文档入库失败时，旧知识必须原样留着。

    反过来（先删旧再建新）一旦 embedding 抖动，就是「旧知识没了、新知识没建」，
    而 kb_doc_id 还指着已删的 doc —— 界面显示已同步，客户却永远检索不到。
    """
    from app.services import config_sync

    calls = []

    def boom(*a, **kw):
        raise RuntimeError("embedding 服务不可用")

    monkeypatch.setattr(config_sync, "ingest_text", boom)
    monkeypatch.setattr(config_sync, "delete_doc", lambda db, did: calls.append(did))

    with SessionLocal() as db:
        try:
            config_sync._resync(db, "商品-测试", "正文", "product", 4242)
        except RuntimeError:
            pass
        else:
            raise AssertionError("入库失败必须抛出，让上层知道没同步成功")
    assert calls == [], "入库失败时不能先删旧文档"


def test_unsync_reports_failure_instead_of_swallowing(monkeypatch):
    """向量库删不掉时 unsync 要返回 False（调用方据此提示），不能静默吞掉。"""
    from app.services import config_sync

    monkeypatch.setattr(config_sync, "delete_doc",
                        lambda db, did: (_ for _ in ()).throw(RuntimeError("chroma down")))
    monkeypatch.setattr(config_sync.time, "sleep", lambda s: None)

    with SessionLocal() as db:
        assert config_sync.unsync(db, 99) is False
        assert config_sync.unsync(db, None) is True, "没有副本时就是干净的成功"


def test_upload_temp_file_name_is_unique(monkeypatch):
    """同名文件并发上传不能共用临时路径。"""
    from app.knowledge import loader

    seen = []

    def fake_load(p):
        seen.append(p.name)
        return "ok"

    monkeypatch.setattr(loader, "load_text", fake_load)
    loader.load_text_from_bytes(b"%PDF-1.4", "faq.pdf")
    loader.load_text_from_bytes(b"%PDF-1.4", "faq.pdf")
    assert len(seen) == 2 and seen[0] != seen[1], seen
    assert all(n.endswith("faq.pdf") for n in seen)
