-- ============================================================
-- Mock 数据（与 app/db/init_db.py 保持一致）
-- 密码：普通用户 123456，客服 agent123（sha256）
-- ============================================================
SET NAMES utf8mb4;

INSERT INTO `user` (id, username, password_hash, nickname, phone, is_agent) VALUES
(1,'alice','8d969eef6ecad3c29a3a629280e686cf0c3f5d5a86aff3ca12020c923adc6c92','Alice','13800000001',0),
(2,'bob',  '8d969eef6ecad3c29a3a629280e686cf0c3f5d5a86aff3ca12020c923adc6c92','Bob','13900000002',0),
(3,'carol','8d969eef6ecad3c29a3a629280e686cf0c3f5d5a86aff3ca12020c923adc6c92','Carol','13700000003',0),
(4,'agent01','f44d1ac9bf0c69b083380b86dbdf3b73797150e3cca4820ac399f7917e607647','客服小美','',1),
(5,'agent02','f44d1ac9bf0c69b083380b86dbdf3b73797150e3cca4820ac399f7917e607647','客服小王','',1);

INSERT INTO `agent_account` (id, name, account, password_hash, `group`, is_online) VALUES
(1,'客服小美','agent01','f44d1ac9bf0c69b083380b86dbdf3b73797150e3cca4820ac399f7917e607647','售后组',1),
(2,'客服小王','agent02','f44d1ac9bf0c69b083380b86dbdf3b73797150e3cca4820ac399f7917e607647','物流组',1);

INSERT INTO `order` (order_id, user_id, product_name, quantity, pay_amount, coupon_amount, status, receiver, receiver_phone, receiver_address, created_at, paid_at, shipped_at) VALUES
('SO20261101001',1,'星空气氛加湿器',1,199.0,0,'shipped','李雷','13800000001','湖南省长沙市岳麓区麓谷大道 627 号', NOW() - INTERVAL 4 DAY, NOW() - INTERVAL 4 DAY, NOW() - INTERVAL 2 DAY),
('SO20261101002',1,'轻量折叠无人机',1,1299.0,100,'delivered','李雷','13800000001','湖南省长沙市岳麓区麓谷大道 627 号', NOW() - INTERVAL 6 DAY, NOW() - INTERVAL 6 DAY, NOW() - INTERVAL 5 DAY),
('SO20261102003',2,'天然乳胶枕（升级款）',2,276.0,0,'paid','韩梅梅','13900000002','广东省深圳市南山区科技园南区 8 栋', NOW() - INTERVAL 1 DAY, NOW() - INTERVAL 1 DAY, NULL),
('SO20261102004',1,'USB-C 65W 氮化镓充电器',1,129.0,0,'paid','李雷','13800000001','湖南省长沙市岳麓区麓谷大道 627 号', NOW() - INTERVAL 10 HOUR, NOW() - INTERVAL 10 HOUR, NULL),
('SO20241026005',1,'蓝牙触控键盘 K380',1,199.0,0,'completed','李雷','13800000001','湖南省长沙市岳麓区麓谷大道 627 号', NOW() - INTERVAL 30 DAY, NOW() - INTERVAL 30 DAY, NOW() - INTERVAL 29 DAY);

INSERT INTO `logistics` (order_id, carrier, tracking_no, status, current_node, eta, traces) VALUES
('SO20261101001','顺丰速运','SF1382612345678','in_transit','长沙转运中心','明天送达',
 JSON_ARRAY(
   JSON_OBJECT('time', DATE_FORMAT(NOW() - INTERVAL 51 HOUR,'%m-%d %H:%i'),'node','商家已发货','desc','商品已从杭州仓发出'),
   JSON_OBJECT('time', DATE_FORMAT(NOW() - INTERVAL 1 DAY,'%m-%d %H:%i'),'node','运输中','desc','到达杭州中转场'),
   JSON_OBJECT('time', DATE_FORMAT(NOW() - INTERVAL 6 HOUR,'%m-%d %H:%i'),'node','运输中','desc','到达长沙转运中心'))),
('SO20261101002','中通快递','ZT77120000345','delivered','已签收','已送达',
 JSON_ARRAY(
   JSON_OBJECT('time', DATE_FORMAT(NOW() - INTERVAL 6 DAY,'%m-%d %H:%i'),'node','已发货','desc','商家已发货'),
   JSON_OBJECT('time', DATE_FORMAT(NOW() - INTERVAL 5 DAY,'%m-%d %H:%i'),'node','运输中','desc','到达深圳转运中心'),
   JSON_OBJECT('time', DATE_FORMAT(NOW() - INTERVAL 4 DAY,'%m-%d %H:%i'),'node','已签收','desc','已由本人签收'))),
('SO20261102004','中通快递','ZT77120000999','picked','已揽收','明天送达',
 JSON_ARRAY(JSON_OBJECT('time', DATE_FORMAT(NOW() - INTERVAL 10 HOUR,'%m-%d %H:%i'),'node','已揽收','desc','快递员已取件')));

-- ============================================================
-- 配置中心（跨境店小蜜参数）：商品 / 活动 / FAQ / 跟单场景 / 问答流
-- 与 app/db/init_db.py::_seed_config 保持一致
-- ============================================================
INSERT INTO `product_profile` (code, name, category, price, specs, selling_points, media_assets, status, listed_at) VALUES
('humidifier','星空气氛加湿器','小家电',199.0,
 JSON_OBJECT('容量','5L','功率','25W','噪音','≤28dB','加水方式','上加水','续航','18 小时'),
 JSON_ARRAY('28dB 静音，睡眠不扰','上加水不搬桶','5L 大容量续航一夜'),
 JSON_ARRAY(JSON_OBJECT('type','image','url','/static/products/humidifier-1.jpg','caption','主图：暖光氛围'),
            JSON_OBJECT('type','text','url','','caption','详情页第 3 屏：静音实测对比图')),
 'online', NOW() - INTERVAL 20 DAY),
('drone','轻量折叠无人机','数码',1299.0,
 JSON_OBJECT('重量','249g','续航','31 分钟','图传','10km','像素','4K/60fps','抗风','5 级'),
 JSON_ARRAY('249g 免实名登记','4K/60fps 三轴增稳','折叠后可放进口袋'),
 JSON_ARRAY(JSON_OBJECT('type','image','url','/static/products/drone-1.jpg','caption','主图：折叠态对比手机')),
 'online', NOW() - INTERVAL 20 DAY),
('pillow','天然乳胶枕（升级款）','家居',138.0,
 JSON_OBJECT('高度','10/12cm 双面','材质','93% 天然乳胶','尺寸','60×40cm','枕套','可拆洗'),
 JSON_ARRAY('双面高度可选，仰睡侧睡都合适','93% 天然乳胶，回弹 3 秒','蜂窝透气孔不闷汗'),
 JSON_ARRAY(JSON_OBJECT('type','image','url','/static/products/pillow-1.jpg','caption','主图：双面高度示意')),
 'online', NOW() - INTERVAL 20 DAY),
('charger','USB-C 65W 氮化镓充电器','数码',129.0,
 JSON_OBJECT('功率','65W','接口','2C1A','协议','PD3.0/QC4+','体积','比原装小 40%'),
 JSON_ARRAY('65W 笔记本直充','三口同时用不降速','折叠插脚不刮包'),
 JSON_ARRAY(JSON_OBJECT('type','image','url','/static/products/charger-1.jpg','caption','主图：三口同充')),
 'online', NOW() - INTERVAL 20 DAY),
('keyboard','蓝牙触控键盘 K380','数码',199.0,
 JSON_OBJECT('连接','蓝牙 5.1 三设备','键程','1.5mm','续航','24 个月','重量','423g'),
 JSON_ARRAY('一键切换三台设备','圆形静音键帽','两节电池用两年'),
 JSON_ARRAY(), 'online', NOW() - INTERVAL 20 DAY);

INSERT INTO `promo_policy` (title, channel, benefit, rule_text, start_at, end_at, status) VALUES
('黑五网一全场满减','独立站','满 300 减 50，满 600 减 120',
 '活动时间 11 月 24 日 00:00 - 12 月 2 日 23:59（店铺币种计价）；满减与店铺券可叠加，与价保不同享；退货后按实付金额重新计算门槛。',
 NOW() - INTERVAL 2 DAY, NOW() + INTERVAL 12 DAY, 'active'),
('新品首发价保 30 天','全渠道','首发价保 30 天，降价补差',
 '自签收之日起 30 天内，同商品同规格出现更低成交价，可申请差价补偿；需提供截图，补偿以店铺优惠券形式发放。',
 NOW() - INTERVAL 2 DAY, NOW() + INTERVAL 12 DAY, 'active');

INSERT INTO `faq_item` (question, answer, category, scene, keywords, enabled) VALUES
('加湿器可以加精油吗？','不建议直接加精油。精油会腐蚀 ABS 水箱并堵塞雾化片，如需香薰请选购带独立香薰仓的型号。','使用','售前',JSON_ARRAY('精油','香薰','加湿器'),1),
('乳胶枕有味道正常吗？','天然乳胶本身带有淡淡乳胶味，通风 24-48 小时即可散去；若有刺鼻化学味请立即联系客服换货。','使用','售前',JSON_ARRAY('味道','异味','乳胶枕'),1),
('无人机需要实名登记吗？','整机重量 249g，低于 250g 免实名登记；仍建议在民航局 UOM 平台做一次备案，飞行更稳妥。','合规','售前',JSON_ARRAY('实名','登记','无人机'),1),
('发货后多久能到？','江浙沪皖次日达，其他地区 2-4 天；偏远地区（新疆/西藏/内蒙部分区域）3-6 天，具体以物流轨迹为准。','物流','售中',JSON_ARRAY('多久到','几天到','发货'),1),
('退款多久到账？','审核通过后原路退回：支付宝 1-3 个工作日，银行卡 3-7 个工作日。','售后','售后',JSON_ARRAY('退款','到账','多久'),1),
('支持七天无理由吗？','支持。商品需保持完好、配件齐全、不影响二次销售；定制类与拆封的贴身用品除外。','售后','售后',JSON_ARRAY('七天','无理由','退货'),1);

INSERT INTO `followup_scene` (code, name, trigger_status, time_field, delay_minutes, template, quiet_hours, user_daily_cap, enabled) VALUES
('urge_pay','催付','unpaid','created_at',120,
 '亲，您有一笔订单 {order_id}（{product}）还没付款哦～ 库存紧张，付款后我们会第一时间安排发货。需要我帮您看看能叠加哪些优惠吗？',
 '22:00-08:00',1,1),
('ship_care','发货关怀','shipped','shipped_at',60,
 '亲，{nickname} 您好～ 您的 {product} 已从仓库发出（{carrier} {tracking_no}），预计 {eta}。使用上有任何问题随时回我，我们在。',
 '22:00-08:00',1,1),
('after_sale','售后安抚','delivered','shipped_at',2880,
 '亲，{product} 已经签收两天啦，用得还顺手吗？如果有任何问题（不加热 / 有异味 / 尺寸不合适），直接回复我，我们优先给您安排退换。',
 '21:00-09:00',1,1);

INSERT INTO `qa_flow` (code, name, trigger_keywords, nodes, fallback_text, enabled, priority) VALUES
('refund_guide','退换货引导',
 JSON_ARRAY('怎么退货','退货流程','换货流程','想退货','怎么退'),
 JSON_ARRAY(
   JSON_OBJECT('id','n1','type','say','text','可以退的～ 为了帮您走对流程，先确认一下商品状态。'),
   JSON_OBJECT('id','n2','type','ask','text','请问商品现在是什么情况？','options',
     JSON_ARRAY(JSON_OBJECT('label','未拆封','next','n3'),
                JSON_OBJECT('label','已拆封','next','n4'),
                JSON_OBJECT('label','已使用有问题','next','n5'))),
   JSON_OBJECT('id','n3','type','end','text','未拆封支持 7 天无理由：订单页 → 申请售后 → 选择「退货退款」，寄回后 48 小时内退款。'),
   JSON_OBJECT('id','n4','type','end','text','已拆封需保持商品完好、配件齐全，同样支持 7 天无理由；运费险可抵扣退回运费。'),
   JSON_OBJECT('id','n5','type','end','text','已使用出现问题走质量问题通道：请拍下问题照片，回复「转人工」，我让售后专员优先处理。')),
 '没太明白～ 请回复「未拆封 / 已拆封 / 已使用有问题」，或输入「转人工」由客服协助。',1,10);
