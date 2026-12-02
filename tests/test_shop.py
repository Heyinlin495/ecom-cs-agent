"""店铺侧接口：关注 / 购物车 / 浏览记录（账号级持久化）。"""


def test_shop_state_requires_login(client):
    assert client.get("/shop/state").status_code == 401
    assert client.post("/shop/favorite", json={"product_id": "drone"}).status_code == 401
    assert client.post("/shop/cart", json={"product_id": "drone", "delta": 1}).status_code == 401


def test_shop_defaults_seeded(client, h):
    s = client.get("/shop/state", headers=h).json()
    assert "pillow" in s["favorites"]
    assert s["cart"].get("pillow") == 1


def test_favorite_toggle_persists(client, h):
    client.post("/shop/favorite", json={"product_id": "drone", "on": True}, headers=h)
    assert "drone" in client.get("/shop/state", headers=h).json()["favorites"]
    client.post("/shop/favorite", json={"product_id": "drone", "on": False}, headers=h)
    assert "drone" not in client.get("/shop/state", headers=h).json()["favorites"]


def test_cart_delta_and_remove(client, h):
    r = client.post("/shop/cart", json={"product_id": "drone", "delta": 2}, headers=h).json()
    assert r["cart"]["drone"] == 2
    r = client.post("/shop/cart", json={"product_id": "drone", "delta": -1}, headers=h).json()
    assert r["cart"]["drone"] == 1
    r = client.post("/shop/cart", json={"product_id": "drone", "delta": -1}, headers=h).json()
    assert "drone" not in r["cart"], "数量减到 0 应自动移除"


def test_browse_recorded_recent_first(client, h):
    client.post("/shop/browse", json={"product_id": "humidifier"}, headers=h)
    client.post("/shop/browse", json={"product_id": "drone"}, headers=h)
    browse = client.get("/shop/state", headers=h).json()["browse"]
    assert browse[0] == "drone" and "humidifier" in browse


def test_shop_data_is_per_user(client, h, ha):
    client.post("/shop/favorite", json={"product_id": "drone", "on": True}, headers=h)
    agent_favs = client.get("/shop/state", headers=ha).json()["favorites"]
    assert "drone" not in agent_favs, "不同账号的关注列表互不影响"


def test_catalog_comes_from_config_center(client):
    """客户页商品目录由配置中心下发，不再是前端写死的那 4 个。

    写死的时候配置里有 13 个 SKU，客户只看得到 4 个；而且价格已经漂了
    （pillow 前端 $276 / 档案 $138，charger $89 / $129）——客户看到的就是错价。
    """
    items = client.get("/shop/products").json()
    ids = {p["id"] for p in items}
    assert {"humidifier", "drone", "pillow", "charger", "bottle", "backpack"} <= ids
    assert "heater" not in ids, "草稿商品还没上架，不该出现在客户页"
    by = {p["id"]: p for p in items}
    assert by["pillow"]["price"] == 138.0
    assert by["charger"]["price"] == 129.0
    # 卡片要的字段一次给全，前端不再自己拼映射
    for p in items:
        assert p["id"] and p["name"] and "price" in p and "img" in p and p["ask"]


def test_catalog_image_urls_point_to_real_files(client):
    """下发的图片必须真的存在：早期档案写 /static/products/x-1.jpg，全部 404。"""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "web" / "static" / "products"
    for p in client.get("/shop/products").json():
        if not p["img"]:
            continue      # 没有素材的商品用首字占位，允许为空
        assert p["img"].startswith("/app/static/products/"), p["img"]
        name = p["img"].rsplit("/", 1)[-1]
        assert (root / name).is_file(), f"{p['id']} 的图片不存在：{p['img']}"


def test_unknown_product_is_rejected_instead_of_saved(client, h):
    """拼错的 product_id 直接 404：写进库只会变成客户页里删不掉的脏行。

    以前这里不限 id，脏行写进去后前端 BY_ID 反查不到，购物车合计也不算它。
    """
    r = client.post("/shop/cart", json={"product_id": "no-such-sku", "delta": 1}, headers=h)
    assert r.status_code == 404
    assert "no-such-sku" not in client.get("/shop/state", headers=h).json()["cart"]
    # 草稿商品同理（还没上架，不能加购）
    assert client.post("/shop/favorite", json={"product_id": "heater", "on": True},
                       headers=h).status_code == 404


