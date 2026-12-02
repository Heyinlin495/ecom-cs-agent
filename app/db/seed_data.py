"""跨境店小蜜的演示配置数据：商品 / 活动 / FAQ / 跟单场景 / 问答流。

为什么单独一个文件
------------------
这些是**数据**不是逻辑。`app/db/init_db.py` 启动时按业务键补齐，`scripts/seed_config.py`
给已有库做增量刷新 + 知识库同步，两边共用同一份，避免「脚本灌的」和「启动灌的」两套内容。

口径
----
- 面向跨境独立站：美元计价、美国/德国仓 + 深圳直发、关税（DDP / de minimis）单独讲清楚；
- 商品 `code` 与订单、前端 product_id 对齐，**不要随便改**（改了老订单就查不到档案）；
- 活动用 `window`（相对今天的天数区间）表达，写死日期过两周就全变「已过期」；
- FAQ 的 `question` 是幂等键：改文案可以，改问法等于是新增一条。
"""

from __future__ import annotations

from datetime import datetime, timedelta


def relative_window(window: tuple[int, int] | None, now: datetime) -> tuple[datetime | None, datetime | None]:
    """把 `window=(开始, 结束)` 的天数偏移换算成时间；None 表示不限期。

    活动日期写成相对值，是为了「什么时候跑一遍数据都是进行中的活动」——
    写死 2026-12-02 的话，过两周演示环境里全是过期活动。
    """
    if not window:
        return None, None
    start, end = window
    return now + timedelta(days=start), now + timedelta(days=end)

# ---------------------------------------------------------------------------
# 商品档案
# ---------------------------------------------------------------------------
PRODUCTS = [
    dict(code="humidifier", name="星空气氛加湿器", category="小家电", price=199.0,
         specs={"容量": "5L", "功率": "25W", "噪音": "≤28dB", "加水方式": "上加水", "续航": "18 小时"},
         selling_points=["28dB 静音，睡眠不扰", "上加水不搬桶", "5L 大容量续航一夜"],
         media_assets=[{"type": "image", "url": "/app/static/products/humidifier.jpg", "caption": "主图：暖光氛围"},
                       {"type": "text", "url": "", "caption": "详情页第 3 屏：静音实测对比图"}]),
    dict(code="drone", name="轻量折叠无人机", category="数码", price=1299.0,
         specs={"重量": "249g", "续航": "31 分钟", "图传": "10km", "像素": "4K/60fps", "抗风": "5 级"},
         selling_points=["249g 免实名登记", "4K/60fps 三轴增稳", "折叠后可放进口袋"],
         media_assets=[{"type": "image", "url": "/app/static/products/drone.jpg", "caption": "主图：折叠态对比手机"}]),
    dict(code="pillow", name="天然乳胶枕（升级款）", category="家居", price=138.0,
         specs={"高度": "10/12cm 双面", "材质": "93% 天然乳胶", "尺寸": "60×40cm", "枕套": "可拆洗"},
         selling_points=["双面高度可选，仰睡侧睡都合适", "93% 天然乳胶，回弹 3 秒", "蜂窝透气孔不闷汗"],
         media_assets=[{"type": "image", "url": "/app/static/products/pillow.jpg", "caption": "主图：双面高度示意"}]),
    dict(code="charger", name="USB-C 65W 氮化镓充电器", category="数码", price=129.0,
         specs={"功率": "65W", "接口": "2C1A", "协议": "PD3.0/QC4+",
                "电压": "100-240V 宽压", "插头": "US/EU/UK 可换"},
         selling_points=["65W 笔记本直充", "三口同时用不降速", "折叠插脚不刮包，出国不用带转换头"],
         media_assets=[{"type": "image", "url": "/app/static/products/charger.jpg", "caption": "主图：三口同充"}]),
    dict(code="keyboard", name="蓝牙触控键盘 K380", category="数码", price=199.0,
         specs={"连接": "蓝牙 5.1 三设备", "键程": "1.5mm", "续航": "24 个月", "重量": "423g"},
         selling_points=["一键切换三台设备", "圆形静音键帽", "两节电池用两年"],
         media_assets=[{"type": "image", "url": "/app/static/products/keyboard.jpg",
                        "caption": "主图：圆键帽键位"}]),
    dict(code="lamp", name="无频闪护眼台灯 L2", category="小家电", price=89.0,
         specs={"照度": "AA 级", "色温": "2700-6500K", "显色": "Ra95", "功率": "15W",
                "插头": "US/EU/UK 可选"},
         selling_points=["RG0 豁免级无可视频闪，久看不酸眼", "自动感光，桌面亮度跟着环境走",
                         "双折臂，不占桌面还能压低到屏幕以下"],
         media_assets=[{"type": "image", "url": "/app/static/products/lamp.jpg", "caption": "主图：夜间阅读场景"},
                       {"type": "text", "url": "", "caption": "详情页：频闪测试对比（手机慢门拍摄）"}]),
    dict(code="bottle", name="316 不锈钢保温杯 750ml", category="户外", price=35.0,
         specs={"容量": "750ml", "材质": "316 不锈钢内胆", "保温": "12 小时 ≥55℃",
                "重量": "320g", "杯盖": "一键弹盖"},
         selling_points=["316 内胆装咖啡不吸味", "单手弹盖，开车等红灯也能喝", "整杯可进洗碗机"],
         media_assets=[{"type": "image", "url": "/app/static/products/bottle.jpg", "caption": "主图：车载杯架实拍"}]),
    dict(code="backpack", name="轻量通勤双肩包 22L", category="箱包", price=69.0,
         specs={"容量": "22L", "重量": "780g", "面料": "500D 防泼水",
                "电脑仓": "16 寸", "拉杆带": "可套行李箱"},
         selling_points=["独立电脑仓 + 贴背防盗袋", "500D 防泼水，小雨不慌", "可套在行李箱拉杆上"],
         media_assets=[{"type": "image", "url": "/app/static/products/backpack.jpg", "caption": "主图：通勤场景"}]),
    dict(code="watch", name="智能运动手表 S2", category="数码", price=159.0,
         specs={"续航": "14 天", "防水": "5ATM", "定位": "双频 GPS",
                "表带": "22mm 快拆", "屏幕": "1.43 英寸 AMOLED"},
         selling_points=["双频 GPS，城市高楼间跑步不飘", "5ATM 可游泳", "14 天续航，出差不用带充电线"],
         media_assets=[{"type": "image", "url": "/app/static/products/watch.jpg", "caption": "主图：运动场景"}]),
    dict(code="petfeeder", name="智能定时喂食器 4L", category="宠物", price=119.0,
         specs={"容量": "4L", "出粮": "1-10 份/次", "定时": "每日 6 组",
                "供电": "双电源（适配器 + 电池）", "材质": "食品级 ABS"},
         selling_points=["断网也能按时出粮", "防卡粮出粮口", "粮桶可整桶拆洗"],
         media_assets=[{"type": "image", "url": "/app/static/products/petfeeder.jpg", "caption": "主图：猫咪取食"}]),
    dict(code="diffuser", name="木纹香薰机（独立香薰仓）", category="家居", price=79.0,
         specs={"容量": "300ml", "覆盖": "20-30㎡", "香薰仓": "独立可拆",
                "定时": "1/3/6 小时", "噪音": "≤25dB"},
         selling_points=["精油放独立香薰仓，不碰雾化片不腐蚀", "无水自动断电", "木纹外壳配原木家具"],
         media_assets=[{"type": "image", "url": "/app/static/products/diffuser.jpg", "caption": "主图：木质桌面场景"}]),
    dict(code="blanket", name="珊瑚绒保暖毯 150×200", category="家居", price=59.0,
         specs={"尺寸": "150×200cm", "克重": "480g/㎡", "材质": "双层珊瑚绒", "洗涤": "可机洗"},
         selling_points=["双面绒不掉毛", "可机洗不结块", "黑五主推，叠满减最划算"],
         media_assets=[{"type": "image", "url": "/app/static/products/blanket.jpg", "caption": "主图：沙发场景"}]),
    dict(code="heater", name="PTC 桌面暖风机", category="小家电", price=49.0,
         specs={"功率": "1000W", "档位": "2 档", "送风": "45° 摆头",
                "电压": "120V（美规）", "保护": "倾倒断电"},
         selling_points=["3 秒出热风", "倾倒自动断电", "桌面不占地"],
         media_assets=[{"type": "image", "url": "", "caption": "主图：桌面场景"}],
         # 上新排期中：配置中心能看到 draft 状态，不同步知识库
         status="draft"),
]

# ---------------------------------------------------------------------------
# 活动政策：window = (开始, 结束) 相对今天的天数，None 表示不限期
# ---------------------------------------------------------------------------
PROMOS = [
    dict(title="黑五网一全场满减", channel="独立站", window=(-5, 2),
         benefit="满 $300 减 $50，满 $600 减 $120",
         rule_text="按店铺币种（USD）计价，满减与店铺券可叠加、与价保不同享；"
                   "退货后按实付金额重新计算门槛，多笔订单不合并计算。"),
    dict(title="新品首发价保 30 天", channel="全渠道", window=(-5, 2),
         benefit="首发价保 30 天，降价补差",
         rule_text="自签收之日起 30 天内，同商品同规格出现更低成交价可申请补差；"
                   "需提供截图或链接，补偿以店铺优惠券形式发放，不与满减同享。"),
    dict(title="新客首单 85 折", channel="独立站", window=None,
         benefit="首单 85 折，优惠上限 $40",
         rule_text="结算时输入 WELCOME15，仅限注册后首次下单；不与第二件半价、清仓价同享；"
                   "取消订单后优惠码可再次使用。"),
    dict(title="满 $99 免国际运费", channel="全渠道", window=None,
         benefit="满 $99 免运费（美国 / 欧洲仓）",
         rule_text="美国仓与德国仓发货订单满 $99 免运费，未满收取 $9.9；"
                   "深圳直发订单满 $149 免运费，未满收取 $14.9；大件（无人机、喂食器）不参与。"),
    dict(title="圣诞季预售定金膨胀", channel="独立站", window=(4, 20),
         benefit="付 $10 定金抵 $30",
         rule_text="指定 SKU 支付 $10 定金，12 月 18 日起按付款顺序发货；定金不可退，"
                   "尾款需在发货前 24 小时付清；美国 / 欧洲仓预计圣诞节前送达，直发地区不保证。"),
    dict(title="老客回归券 $20", channel="全渠道", window=None,
         benefit="30 天未下单老客领 $20 券",
         rule_text="距上次签收满 30 天的用户可领，券有效期 14 天，满 $120 可用，每人每月限领一次；"
                   "与新客首单折扣不同享。"),
    dict(title="家居专场第二件半价", channel="独立站", window=(-5, 2),
         benefit="家居类目第二件半价",
         rule_text="仅限家居类目（乳胶枕 / 保暖毯 / 香薰机），同款或跨款均可，"
                   "两件中价低者半价；与满减不叠加，系统自动取更优方案。",
         status="paused"),
    dict(title="会员日双倍积分", channel="全渠道", window=None,
         benefit="每月 8 日消费积分翻倍",
         rule_text="每月 8 日 00:00-23:59（店铺时区）下单积分翻倍，100 积分抵 $1，"
                   "单笔最多抵扣订单金额 20%；退款订单积分同步扣回。"),
]

# ---------------------------------------------------------------------------
# 常见问答：question 是幂等键
# ---------------------------------------------------------------------------
FAQS = [
    dict(question="加湿器可以加精油吗？", category="使用", scene="售前",
         answer="不建议直接加精油。精油会腐蚀 ABS 水箱并堵塞雾化片，久了会不出雾。"
                "需要香薰请选「木纹香薰机（独立香薰仓）」，精油放在独立香薰仓里，不接触雾化片。",
         keywords=["精油", "香薰", "加湿器"]),
    dict(question="乳胶枕有味道正常吗？", category="使用", scene="售前",
         answer="天然乳胶本身带淡淡乳胶味，通风 24-48 小时即可散去；"
                "若有刺鼻化学味请立即联系客服，凭照片直接换新，不用寄回旧枕。",
         keywords=["味道", "异味", "乳胶枕"]),
    # 「淋雨 / 防水」和商品参数里的「500D 防泼水」字面不重合，语义检索也常差一口气，
    # 补一条单独成答：既让这类问法有答案，又能明确「防泼水 ≠ 完全防水」，别让文案夸大。
    dict(question="双肩包能淋雨吗？防水吗？", category="商品", scene="售前",
         answer="轻量通勤双肩包 22L 用的是 500D 防泼水面料，日常小雨、短时溅水没问题。"
                "不过「防泼水」不等于「完全防水」：暴雨、长时间淋雨或整包浸水仍可能从缝线和拉链渗进来，"
                "出行遇到大雨建议加个防雨罩，电脑和证件也记得放进独立内胆袋。",
         keywords=["淋雨", "防水", "防泼水", "双肩包", "背包", "通勤包"]),
    dict(question="无人机需要实名登记吗？", category="合规", scene="售前",
         answer="按目的地法规走：美国 FAA 对 250g 以下娱乐飞行免注册（本机 249g），"
                "欧盟属 C0 类、需阅读随机说明并遵守当地禁飞区，中国 249g 免实名登记。"
                "跨境购买前请确认收货国的最新规定，机场、军事区、人群密集区一律禁飞。",
         keywords=["实名", "登记", "无人机", "FAA", "禁飞"]),
    dict(question="发货后多久能到？", category="物流", scene="售中",
         answer="美国仓（加州）1-2 个工作日发出，USPS/UPS 3-5 个工作日送达；"
                "德国仓 2-3 个工作日发出，DHL 3-6 个工作日送达欧盟；"
                "其余地区深圳仓直发（云途专线）7-12 个工作日，偏远地区再加 3-5 天。"
                "含锂电池商品只走标准空运，会比普通商品慢 1-2 个工作日。",
         keywords=["多久到", "几天到", "发货", "时效", "多久发货"]),
    dict(question="退款多久到账？", category="售后", scene="售后",
         answer="审核通过后原路退回：PayPal 3-5 个工作日，信用卡 5-10 个工作日（以发卡行入账为准），"
                "支付宝 1-3 个工作日。跨境退款手续费由我们承担，不会从退款金额里扣。",
         keywords=["退款", "到账", "多久", "退钱"]),
    dict(question="支持七天无理由吗？", category="售后", scene="售后",
         answer="支持。签收后 7 天内、商品完好配件齐全即可申请；定制款与已拆封的贴身用品（乳胶枕）除外。"
                "美国 / 德国仓订单可就近退回当地仓，直发订单需退回深圳仓，退回地址在售后单里给出。",
         keywords=["七天", "无理由", "退货"]),
    dict(question="关税和清关费用谁承担？", category="合规", scene="售前",
         answer="美国：单笔 $800 以下免关税（de minimis），收货时无需再付；"
                "欧盟 / 英国：价格已含 VAT，DDP 完税交付，派送不再补税；"
                "加拿大、澳大利亚、日本等可能产生进口税与清关费，由买家承担，承运商派送前会短信通知。"
                "需要 DDP 预缴请在订单备注，我们另出报价。",
         keywords=["关税", "清关", "税费", "duty", "tax", "VAT", "进口税"]),
    dict(question="支持哪些支付方式？", category="支付", scene="售前",
         answer="Visa / Mastercard / Amex、PayPal、Apple Pay、Google Pay，全部按美元结算；"
                "不支持货到付款（COD）与银行转账。信用卡可能产生 1-3% 货币转换费，由发卡行收取，我们不额外加价。",
         keywords=["支付", "付款", "PayPal", "信用卡", "支付方式", "COD"]),
    dict(question="从哪里发货？有海外仓吗？", category="物流", scene="售前",
         answer="美国仓在加州安大略市，覆盖北美；德国仓在法兰克福，覆盖欧盟与英国；"
                "其余地区从深圳仓直发（云途专线）。下单后系统按收货地址自动分配仓库，不能自选。",
         keywords=["发货地", "海外仓", "仓库", "从哪发", "哪里发货"]),
    dict(question="怎么查物流？", category="物流", scene="售中",
         answer="发货后「我的订单」里会显示承运商与追踪号：美国 USPS / UPS，欧盟 DHL，直发云途（YunExpress）。"
                "也可在 17TRACK 输入追踪号查询；轨迹超过 7 个工作日没有更新，直接回复「转人工」，我们发起查件。",
         keywords=["物流", "单号", "快递", "到哪", "tracking", "查件"]),
    dict(question="跨境退货运费谁承担？", category="售后", scene="售后",
         answer="质量问题、发错货、漏发：运费我们承担，美国 / 德国仓可就近退回，签收后 48 小时内退款；"
                "7 天无理由：运费买家承担，美国境内 $8 起、欧盟 €10 起，直接从退款里扣除。",
         keywords=["退货运费", "寄回", "退货地址", "运费谁出"]),
    dict(question="电压和插头能用吗？", category="合规", scene="售前",
         answer="小家电与充电器都是 100-240V 宽压，随机附 US / EU / UK 三种可换插头，出国也能用；"
                "暖风机为美规 120V 专用，其他地区请等对应版本上架。大功率电器请先确认当地电压与插座。",
         keywords=["电压", "插头", "110V", "220V", "插座", "转换头"]),
    dict(question="含锂电池的商品能空运吗？", category="物流", scene="售前",
         answer="无人机、手表、充电器都通过 UN38.3 认证，可正常空运；含锂电池商品只走标准空运，"
                "不能选海运拼柜，时效比普通商品慢 1-2 个工作日；电池不单独寄送，也不支持加急。",
         keywords=["电池", "锂电池", "空运", "UN38.3"]),
    dict(question="保修怎么处理？", category="售后", scene="售后",
         answer="整机保修 12 个月，小家电核心部件 24 个月。美国 / 德国仓订单支持先换后修，"
                "其他地区寄回深圳仓维修，往返运费各承担一半；人为损坏、私自拆修不在保修范围内。",
         keywords=["保修", "维修", "坏了", "不工作", "开不了机"]),
    dict(question="能开什么发票？", category="售后", scene="售中",
         answer="可开商业发票（Commercial Invoice）与欧盟 VAT 发票，下单备注抬头与税号即可，"
                "电子版 1 个工作日内发到邮箱；美国订单如需销售税豁免，请提供 resale certificate。",
         keywords=["发票", "invoice", "VAT", "报税", "税号"]),
    dict(question="优惠能叠加吗？", category="活动", scene="售前",
         answer="满减 + 店铺券可以叠加；新客首单 85 折不与第二件半价同享；价保不与满减同享；"
                "一个订单限用一个优惠码，系统会自动选最优组合并在结算页显示。",
         keywords=["叠加", "优惠券", "满减", "能用几张", "优惠码"]),
    dict(question="预售什么时候发货？", category="物流", scene="售中",
         answer="圣诞季预售 12 月 18 日起按付款顺序发货，美国 / 欧洲仓预计 12 月 24 日前送达；"
                "直发地区 7-12 个工作日，不保证圣诞节前到。定金不可退，尾款需在发货前 24 小时付清。",
         keywords=["预售", "什么时候发", "圣诞", "定金"]),
    dict(question="断货了什么时候补？", category="商品", scene="售前",
         answer="页面显示「补货中」的 SKU 可以点「到货提醒」，补货周期一般 2-3 周；"
                "黑五期间美国仓部分颜色会临时缺货，急用可以先拍其他颜色，我们按同价发。",
         keywords=["断货", "缺货", "补货", "什么时候有货"]),
    dict(question="可以修改收货地址吗？", category="订单", scene="售中",
         answer="未发货：下单 30 分钟内可在订单页自助改，超时回复「转人工」也行；"
                "已发货：可尝试拦截（美国 $15 / 欧盟 €12），拦截失败需拒收后重发；"
                "跨境订单一旦清关完成就无法改地址。",
         keywords=["改地址", "修改地址", "地址错了", "拦截"]),
    dict(question="保温杯可以装咖啡或茶吗？", category="使用", scene="售前",
         answer="可以。316 内胆耐酸碱，装咖啡、茶都不吸味；建议当天喝完就用温水冲一遍，"
                "茶垢用小苏打泡 10 分钟即可。不建议长时间装碳酸饮料和牛奶——前者有压力、后者易变质。",
         keywords=["咖啡", "茶", "保温杯", "碳酸", "牛奶"]),
    dict(question="乳胶枕可以水洗吗？", category="使用", scene="售后",
         answer="枕芯不能水洗也不能暴晒，会老化掉渣；脏了用湿布擦拭后阴干即可。"
                "枕套可拆下来机洗，建议另配一只枕套换洗。",
         keywords=["乳胶枕", "水洗", "清洗", "晒太阳"]),
    dict(question="币种和汇率怎么算？", category="支付", scene="售前",
         answer="全站以美元（USD）计价，价格不含当地税费（欧盟已含 VAT 的订单会单独标注）；"
                "信用卡按发卡行当日汇率结算，可能另有 1-3% 货币转换费；"
                "PayPal 会显示折算后金额，最终以 PayPal 结算页为准。",
         keywords=["汇率", "币种", "美元", "结算", "USD"]),
]

# ---------------------------------------------------------------------------
# 跟单场景：trigger_status 对应 Order.status，time_field 只能是
# created_at / paid_at / shipped_at
# ---------------------------------------------------------------------------
SCENES = [
    dict(code="urge_pay", name="催付", trigger_status="unpaid", time_field="created_at",
         delay_minutes=120, quiet_hours="22:00-08:00",
         template="亲，您有一笔订单 {order_id}（{product}）还没付款哦～ 黑五满减还在继续，"
                  "库存只剩个位数，付款后我们会按仓库就近安排发货（美国仓 3-5 天 / 欧盟仓 3-6 天）。"
                  "需要我帮您看看能叠哪些优惠吗？"),
    dict(code="ship_care", name="发货关怀", trigger_status="shipped", time_field="shipped_at",
         delay_minutes=60, quiet_hours="22:00-08:00",
         template="亲，{nickname} 您好～ 您的{product}已从仓库发出（{carrier} {tracking_no}），"
                  "预计 {eta}。运输或清关途中轨迹可能停更 1-2 天，属正常现象，有问题随时回我。"),
    dict(code="arrive_care", name="签收关怀", trigger_status="delivered", time_field="shipped_at",
         delay_minutes=120, quiet_hours="22:00-08:00",
         template="亲，{product}已经送到啦～ 第一次用建议先看随机卡片上的 30 秒上手说明，"
                  "遇到问题直接回我。用得顺手的话，晒图评价能返 $5 券。"),
    dict(code="after_sale", name="售后安抚", trigger_status="delivered", time_field="shipped_at",
         delay_minutes=2880, quiet_hours="21:00-09:00",
         template="亲，{product}已经签收两天啦，用得还顺手吗？如果有任何问题"
                  "（用着不顺手 / 有异味 / 尺寸不合适），直接回复我，质量问题我们承担往返运费，优先给您换新。"),
    dict(code="review_invite", name="评价邀请", trigger_status="completed", time_field="shipped_at",
         delay_minutes=10080, quiet_hours="21:00-09:00",
         template="亲，{nickname}～ {product} 用了一周啦，方便的话帮我们留个真实评价？"
                  "带图评价返 $5 无门槛券，48 小时内到账，不满意也可以直接告诉我，我们先解决问题。"),
    dict(code="repurchase", name="复购提醒", trigger_status="completed", time_field="shipped_at",
         delay_minutes=43200, quiet_hours="21:00-09:00",
         template="亲，{product}用满一个月啦～ 耗材和贴身用品到这个时间一般该补货了，"
                  "给您留了一张老客回归券（满 $120 减 $20），需要我发链接吗？"),
    dict(code="refund_care", name="退款关怀", trigger_status="refunded", time_field="paid_at",
         delay_minutes=60, quiet_hours="22:00-08:00",
         template="亲，订单 {order_id} 的退款已经原路退回（PayPal 3-5 个工作日 / 信用卡 5-10 个工作日到账）。"
                  "这次没让您满意很抱歉，如果还想再试一次，回复我给您补一张 9 折券。"),
]

# ---------------------------------------------------------------------------
# 问答流：入口节点不能是 end；options[].next 必须指向存在的节点 id
# ---------------------------------------------------------------------------
FLOWS = [
    dict(code="refund_guide", name="退换货引导", priority=50,
         trigger_keywords=["怎么退货", "退货流程", "想退货", "怎么退", "申请退款"],
         fallback_text="没太明白～ 请回复「未拆封 / 已拆封 / 已使用有问题」，或输入「转人工」由客服协助。",
         nodes=[
             {"id": "n1", "type": "say", "text": "可以退的～ 为了帮您走对流程，先确认一下商品状态。"},
             {"id": "n2", "type": "ask", "text": "请问商品现在是什么情况？",
              "options": [{"label": "未拆封", "next": "n3"},
                          {"label": "已拆封", "next": "n4"},
                          {"label": "已使用有问题", "next": "n5"}]},
             {"id": "n3", "type": "end",
              "text": "未拆封支持 7 天无理由：订单页 → 申请售后 → 退货退款。"
                      "美国 / 德国仓订单退回当地仓，运费 $8 / €10 从退款里扣，签收后 48 小时内退款。"},
             {"id": "n4", "type": "end",
              "text": "已拆封需保持商品完好、配件齐全，同样支持 7 天无理由；乳胶枕等贴身用品除外。"
                      "退回地址在售后单里给出，不要直接寄回发货仓。"},
             {"id": "n5", "type": "end",
              "text": "已使用出现问题走质量问题通道：拍下问题照片或视频发我，运费我们承担，"
                      "美国 / 德国仓直接换新，其他地区可寄回深圳仓维修。"},
         ]),
    dict(code="exchange_guide", name="换货引导", priority=45,
         trigger_keywords=["换货", "换颜色", "换尺码", "换一个", "换新"],
         fallback_text="回复「未拆封 / 已拆封」也可以直接输入「转人工」，我让同事接手。",
         nodes=[
             {"id": "n1", "type": "ask", "text": "可以换的～ 请问商品拆封了吗？",
              "options": [{"label": "还没拆封", "next": "n2"},
                          {"label": "已经拆封", "next": "n3"}]},
             {"id": "n2", "type": "end",
              "text": "未拆封最省事：订单页申请「换货」，选好颜色/规格，"
                      "我们收到退回件后 48 小时内发出新品，换货运费我们承担。"},
             {"id": "n3", "type": "end",
              "text": "已拆封如遇质量问题可整机换新（拍照片给我即可，运费我们承担）；"
                      "只是不喜欢颜色的话，按 7 天无理由处理，退回运费需自理。"},
         ]),
    dict(code="track_parcel", name="物流查询", priority=40,
         trigger_keywords=["物流", "到哪了", "单号", "快递", "查件", "tracking"],
         fallback_text="回复「已发货 / 还没发货」，或直接把订单号发我。",
         nodes=[
             {"id": "n1", "type": "say", "text": "我帮您看一下包裹。"},
             {"id": "n2", "type": "ask", "text": "订单现在发货了吗？",
              "options": [{"label": "已发货", "next": "n3"},
                          {"label": "还没发货", "next": "n4"}]},
             {"id": "n3", "type": "end",
              "text": "已发货的话，「我的订单」里能看到承运商和追踪号（美国 USPS/UPS、欧盟 DHL、直发云途），"
                      "也可以把单号发我，我帮您在 17TRACK 查最新节点。清关期间停更 1-2 天属正常。"},
             {"id": "n4", "type": "end",
              "text": "还没发货的话：美国仓 1-2 个工作日、德国仓 2-3 个工作日、深圳直发 3-5 个工作日内发出。"
                      "预售款 12 月 18 日起按付款顺序发。"},
         ]),
    dict(code="duty_tax", name="关税清关", priority=30,
         trigger_keywords=["关税", "清关", "税费", "duty", "tax", "进口税"],
         fallback_text="告诉我收货国家/地区，我按当地规则说明；也可以输入「转人工」让关务同事解答。",
         nodes=[
             {"id": "n1", "type": "ask", "text": "关税要看收货地区，您寄到哪里？",
              "options": [{"label": "美国", "next": "n2"},
                          {"label": "欧盟/英国", "next": "n3"},
                          {"label": "其他地区", "next": "n4"}]},
             {"id": "n2", "type": "end",
              "text": "美国：单笔 $800 以下免关税（de minimis），收货时不需要再付任何费用；"
                      "超过 $800 的订单可能产生关税，承运商会提前通知。"},
             {"id": "n3", "type": "end",
              "text": "欧盟 / 英国：商品价格已含 VAT，DDP 完税交付，派送时不会再收税；"
                      "如遇快递员二次收费，请保留票据找我报销。"},
             {"id": "n4", "type": "end",
              "text": "加拿大、澳大利亚、日本等地可能产生进口税与清关费，由买家承担，"
                      "承运商派送前会通知；需要 DDP 预缴可以在订单备注，我们另出报价。"},
         ]),
    dict(code="pick_model", name="选型助手", priority=20,
         trigger_keywords=["选哪个", "怎么选", "选什么", "推荐", "哪个好", "买什么", "哪款"],
         fallback_text="说说您的使用场景（睡觉 / 办公 / 出行），我按场景给建议。",
         nodes=[
             {"id": "n1", "type": "ask", "text": "先看您主要想解决什么问题？",
              "options": [{"label": "睡眠/家居", "next": "n2"},
                          {"label": "办公/数码", "next": "n3"},
                          {"label": "出行/户外", "next": "n4"}]},
             {"id": "n2", "type": "end",
              "text": "睡眠家居：乳胶枕（护颈、双面高度）+ 加湿器（5L 静音）是常见组合，"
                      "怕干燥又爱香味的选香薰机；冬天怕冷加一条保暖毯，两件刚好走第二件半价。"},
             {"id": "n3", "type": "end",
              "text": "办公数码：护眼台灯 L2（RG0 无频闪）+ 65W 充电器（笔记本手机一起充）最实用；"
                      "要跨设备打字的加一把 K380，三台设备一键切换。"},
             {"id": "n4", "type": "end",
              "text": "出行户外：保温杯 750ml + 通勤双肩包 22L 是日常款；"
                      "想拍vlog上无人机（249g 免登记），运动记录选手表 S2（双频 GPS、5ATM）。"},
         ]),
    dict(code="warranty_guide", name="保修引导", priority=25,
         trigger_keywords=["保修", "维修", "坏了", "不工作", "开不了机"],
         fallback_text="方便的话回复一下购买时间，或直接输入「转人工」，我让售后专员跟进。",
         nodes=[
             {"id": "n1", "type": "ask", "text": "别急～ 请问购买多久了？",
              "options": [{"label": "30 天内", "next": "n2"},
                          {"label": "30 天到 1 年", "next": "n3"},
                          {"label": "超过 1 年", "next": "n4"}]},
             {"id": "n2", "type": "end",
              "text": "30 天内走优先换新：拍段故障视频发我，美国 / 德国仓直接寄新机，"
                      "旧机不用寄回；其他地区我们出运费换新。"},
             {"id": "n3", "type": "end",
              "text": "保修期内免费维修或换新（小家电核心部件 24 个月）。美国 / 德国仓先换后修，"
                      "其他地区寄回深圳仓，往返运费各承担一半。"},
             {"id": "n4", "type": "end",
              "text": "超过保修期也能修，按成本价收配件费，先报检测结果再确认要不要修，"
                      "不修只收单程运费。回复「转人工」，我把工单转给售后。"},
         ]),
]
