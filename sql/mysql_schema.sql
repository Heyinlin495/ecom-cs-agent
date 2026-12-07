-- ============================================================
-- 电商 Agent 智能客服系统 · MySQL 8 建表脚本
-- 字符集 utf8mb4；表与 app/db/models.py 一一对应
-- 使用：CREATE DATABASE ecom_cs DEFAULT CHARACTER SET utf8mb4; 然后执行本文件
-- ============================================================
SET NAMES utf8mb4;
SET FOREIGN_KEY_CHECKS = 0;

-- 1. 用户（普通用户与客服共用，is_agent 区分）
CREATE TABLE IF NOT EXISTS `user` (
  id            INT AUTO_INCREMENT PRIMARY KEY,
  username      VARCHAR(64)  NOT NULL UNIQUE COMMENT '登录名',
  password_hash VARCHAR(128) NOT NULL COMMENT 'sha256',
  nickname      VARCHAR(64)  DEFAULT '',
  phone         VARCHAR(20)  DEFAULT '',
  is_agent      TINYINT(1)   DEFAULT 0 COMMENT '1=人工客服',
  token_version INT          NOT NULL DEFAULT 0 COMMENT '令牌版本，登出时 +1 吊销该用户全部令牌',
  timezone      VARCHAR(64)  NOT NULL DEFAULT '' COMMENT '客户时区(IANA)：跟单静默时段/每日上限按它算',
  created_at    DATETIME     DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB COMMENT='用户';

-- 2. 会话
CREATE TABLE IF NOT EXISTS `session` (
  id                VARCHAR(32) PRIMARY KEY COMMENT 'session_id(uuid)',
  user_id           INT NULL,
  channel           VARCHAR(16) DEFAULT 'web' COMMENT 'web|miniapp|voice',
  channel_user_id   VARCHAR(64) DEFAULT '',
  status            VARCHAR(16) DEFAULT 'open' COMMENT 'open|human|closed',
  unresolved_rounds INT DEFAULT 0 COMMENT '连续未解决轮次',
  active_ticket_id  INT NULL COMMENT '当前关联工单',
  flow_state        JSON NULL COMMENT '问答流游标 {flow_id,node_id,expires}',
  deleted_at        DATETIME NULL COMMENT '客户删除会话（软删除）：列表不返回、链接 404，数据保留供客服追溯',
  claim_hash        VARCHAR(64) NOT NULL DEFAULT '' COMMENT '匿名会话访问凭证 sha256；登录会话为空',
  last_message_id   INT NULL COMMENT '最近一条消息 id（历史列表排序键，由写入消息的一端维护）',
  created_at        DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at        DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  KEY idx_session_user (user_id),
  KEY idx_session_status (status),
  KEY idx_session_user_deleted (user_id, deleted_at),
  KEY idx_session_user_last (user_id, deleted_at, last_message_id),
  CONSTRAINT fk_session_user FOREIGN KEY (user_id) REFERENCES `user`(id)
) ENGINE=InnoDB COMMENT='会话';

-- 3. 消息（trace 保存 Agent 决策轨迹 JSON）
CREATE TABLE IF NOT EXISTS `message` (
  id          INT AUTO_INCREMENT PRIMARY KEY,
  session_id  VARCHAR(32) NOT NULL,
  role        VARCHAR(16) NOT NULL COMMENT 'user|assistant|agent|system',
  content     TEXT,
  intent      VARCHAR(32) DEFAULT '',
  confidence  FLOAT DEFAULT 0,
  trace       JSON,
  sources     JSON NULL COMMENT '引用来源（index/title/source/collection，不含正文）',
  trace_id    VARCHAR(32) NULL COMMENT '生成这条回答的追踪号（点👎报障用）',
  fault       TINYINT(1) NOT NULL DEFAULT 0 COMMENT '是否故障兜底回答（前端默认显示追踪号）',
  ticket_id   INT NULL,
  media_url   VARCHAR(255) NULL COMMENT '客户随消息发来的图片（/uploads/xxx.jpg）',
  created_at  DATETIME DEFAULT CURRENT_TIMESTAMP,
  KEY idx_message_session (session_id),
  KEY idx_message_created (created_at),
  KEY idx_message_fault_created (fault, created_at),
  KEY idx_message_created_session (created_at, session_id),
  CONSTRAINT fk_message_session FOREIGN KEY (session_id) REFERENCES `session`(id)
) ENGINE=InnoDB COMMENT='消息';

-- 4. 意图识别日志
CREATE TABLE IF NOT EXISTS `intent_log` (
  id          INT AUTO_INCREMENT PRIMARY KEY,
  session_id  VARCHAR(32) NOT NULL,
  message_id  INT NULL,
  user_id     INT NULL,
  text        TEXT NOT NULL,
  intent      VARCHAR(32) NOT NULL,
  confidence  FLOAT NOT NULL,
  entities    JSON,
  method      VARCHAR(16) DEFAULT 'llm' COMMENT 'llm|rule',
  created_at  DATETIME DEFAULT CURRENT_TIMESTAMP,
  KEY idx_intent_session (session_id),
  KEY idx_intent_created (created_at)
) ENGINE=InnoDB COMMENT='意图识别日志';

-- 5. 知识文档登记
CREATE TABLE IF NOT EXISTS `knowledge_doc` (
  id           INT AUTO_INCREMENT PRIMARY KEY,
  title        VARCHAR(255) NOT NULL,
  collection   VARCHAR(32) NOT NULL COMMENT 'faq|product|history',
  source       VARCHAR(32) DEFAULT 'upload' COMMENT 'upload|seed|chat',
  file_name    VARCHAR(255) DEFAULT '',
  file_type    VARCHAR(16) DEFAULT '',
  chunk_count  INT DEFAULT 0,
  content_hash VARCHAR(64) DEFAULT '',
  status       VARCHAR(16) DEFAULT 'active' COMMENT 'active|deleted',
  created_by   VARCHAR(64) DEFAULT 'system',
  created_at   DATETIME DEFAULT CURRENT_TIMESTAMP,
  KEY idx_kd_collection (collection),
  KEY idx_kd_hash (content_hash)
) ENGINE=InnoDB COMMENT='知识文档';

-- 6. 工具调用日志
CREATE TABLE IF NOT EXISTS `tool_call_log` (
  id          INT AUTO_INCREMENT PRIMARY KEY,
  session_id  VARCHAR(32) NOT NULL,
  message_id  INT NULL,
  tool_name   VARCHAR(64) NOT NULL,
  arguments   JSON,
  result      JSON,
  success     TINYINT(1) DEFAULT 1,
  error       TEXT,
  duration_ms INT DEFAULT 0,
  retry_count INT DEFAULT 0,
  created_at  DATETIME DEFAULT CURRENT_TIMESTAMP,
  KEY idx_tool_session (session_id),
  KEY idx_tool_created (created_at)
) ENGINE=InnoDB COMMENT='工具调用日志';

-- 7. 工单
CREATE TABLE IF NOT EXISTS `ticket` (
  id            INT AUTO_INCREMENT PRIMARY KEY,
  ticket_no     VARCHAR(32) NOT NULL UNIQUE,
  session_id    VARCHAR(32) NOT NULL,
  user_id       INT NULL,
  subject       VARCHAR(255) DEFAULT '',
  intent        VARCHAR(32) DEFAULT '',
  reason        VARCHAR(64) DEFAULT '' COMMENT '触发兜底原因',
  summary       TEXT COMMENT '对话摘要',
  entities      JSON,
  tool_results  JSON,
  risk_level    VARCHAR(16) DEFAULT 'normal' COMMENT 'normal|high',
  status        VARCHAR(16) DEFAULT 'pending' COMMENT 'pending|handling|confirming|closed',
  priority      VARCHAR(16) DEFAULT 'normal' COMMENT 'low|normal|high|urgent',
  assignee_id   INT NULL,
  solution      TEXT,
  created_at    DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at    DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  closed_at     DATETIME NULL,
  KEY idx_ticket_status (status),
  KEY idx_ticket_session (session_id),
  KEY idx_ticket_user (user_id)
) ENGINE=InnoDB COMMENT='工单';

-- 8. 工单流转记录
CREATE TABLE IF NOT EXISTS `ticket_flow_log` (
  id            INT AUTO_INCREMENT PRIMARY KEY,
  ticket_id     INT NOT NULL,
  action        VARCHAR(32) NOT NULL COMMENT 'create|assign|transfer|reply|confirm|close|reopen',
  from_status   VARCHAR(16) DEFAULT '',
  to_status     VARCHAR(16) DEFAULT '',
  operator_id   VARCHAR(32) DEFAULT 'system',
  operator_type VARCHAR(16) DEFAULT 'system' COMMENT 'user|agent|system',
  content       TEXT,
  created_at    DATETIME DEFAULT CURRENT_TIMESTAMP,
  KEY idx_flow_ticket (ticket_id),
  CONSTRAINT fk_flow_ticket FOREIGN KEY (ticket_id) REFERENCES `ticket`(id)
) ENGINE=InnoDB COMMENT='工单流转记录';

-- 9. 满意度反馈
CREATE TABLE IF NOT EXISTS `feedback` (
  id          INT AUTO_INCREMENT PRIMARY KEY,
  session_id  VARCHAR(32) NOT NULL,
  message_id  INT NULL,
  ticket_id   INT NULL,
  user_id     INT NULL,
  rating      INT DEFAULT 5 COMMENT '1-5',
  comment     TEXT,
  created_at  DATETIME DEFAULT CURRENT_TIMESTAMP,
  KEY idx_fb_session (session_id)
) ENGINE=InnoDB COMMENT='满意度反馈';

-- 10. 订单（Mock 业务数据）
CREATE TABLE IF NOT EXISTS `order` (
  id               INT AUTO_INCREMENT PRIMARY KEY,
  order_id         VARCHAR(32) NOT NULL UNIQUE,
  user_id          INT NOT NULL,
  product_name     VARCHAR(255),
  quantity         INT DEFAULT 1,
  pay_amount       FLOAT DEFAULT 0,
  coupon_amount    FLOAT DEFAULT 0,
  status           VARCHAR(32) DEFAULT 'paid' COMMENT 'paid|shipped|delivered|completed|refunding|refunded|closed',
  receiver         VARCHAR(64) DEFAULT '',
  receiver_phone   VARCHAR(20) DEFAULT '',
  receiver_address VARCHAR(255) DEFAULT '',
  created_at       DATETIME DEFAULT CURRENT_TIMESTAMP,
  paid_at          DATETIME NULL,
  shipped_at       DATETIME NULL,
  KEY idx_order_user (user_id)
) ENGINE=InnoDB COMMENT='订单(Mock)';

-- 11. 物流（Mock 业务数据）
CREATE TABLE IF NOT EXISTS `logistics` (
  id            INT AUTO_INCREMENT PRIMARY KEY,
  order_id      VARCHAR(32) NOT NULL,
  carrier       VARCHAR(64) DEFAULT '',
  tracking_no   VARCHAR(64) DEFAULT '',
  status        VARCHAR(32) DEFAULT 'pending' COMMENT 'pending|picked|in_transit|delivered',
  current_node  VARCHAR(128) DEFAULT '',
  eta           VARCHAR(32) DEFAULT '',
  traces        JSON COMMENT '轨迹数组 [{time,node,desc}]',
  updated_at    DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  KEY idx_logi_order (order_id)
) ENGINE=InnoDB COMMENT='物流(Mock)';

-- 12. 退款（补充表：Mock 退款进度）
CREATE TABLE IF NOT EXISTS `refund` (
  id          INT AUTO_INCREMENT PRIMARY KEY,
  refund_id   VARCHAR(32) NOT NULL UNIQUE,
  order_id    VARCHAR(32) NOT NULL,
  user_id     INT NOT NULL,
  reason      VARCHAR(128),
  amount      FLOAT DEFAULT 0,
  status      VARCHAR(32) DEFAULT 'applied' COMMENT 'applied|approved|rejected|refunded',
  progress    JSON,
  created_at  DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at  DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uq_refund_order (order_id)
) ENGINE=InnoDB COMMENT='退款(Mock)';

-- 13. 客服账号（补充表）
CREATE TABLE IF NOT EXISTS `agent_account` (
  id            INT AUTO_INCREMENT PRIMARY KEY,
  name          VARCHAR(64),
  account       VARCHAR(64) NOT NULL UNIQUE,
  password_hash VARCHAR(128),
  `group`       VARCHAR(32) DEFAULT '售后组',
  is_online     TINYINT(1) DEFAULT 1,
  created_at    DATETIME DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB COMMENT='人工客服账号';

-- 14. 商品收藏（客户页「关注」，账号级）
CREATE TABLE IF NOT EXISTS `favorite` (
  id         INT AUTO_INCREMENT PRIMARY KEY,
  user_id    INT NOT NULL,
  product_id VARCHAR(32) NOT NULL,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_fav_user_product (user_id, product_id),
  KEY idx_fav_user (user_id)
) ENGINE=InnoDB COMMENT='商品收藏';

-- 15. 购物车
CREATE TABLE IF NOT EXISTS `cart_item` (
  id         INT AUTO_INCREMENT PRIMARY KEY,
  user_id    INT NOT NULL,
  product_id VARCHAR(32) NOT NULL,
  quantity   INT DEFAULT 1,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uq_cart_user_product (user_id, product_id),
  KEY idx_cart_user (user_id)
) ENGINE=InnoDB COMMENT='购物车';

-- 16. 浏览记录（同一商品只保留最近一次）
CREATE TABLE IF NOT EXISTS `browse_log` (
  id         INT AUTO_INCREMENT PRIMARY KEY,
  user_id    INT NOT NULL,
  product_id VARCHAR(32) NOT NULL,
  viewed_at  DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uq_browse_user_product (user_id, product_id),
  KEY idx_browse_user_time (user_id, viewed_at)
) ENGINE=InnoDB COMMENT='浏览记录';

-- 17. 商品档案（新品参数 / 卖点 / 图文素材）
CREATE TABLE IF NOT EXISTS `product_profile` (
  id             INT AUTO_INCREMENT PRIMARY KEY,
  code           VARCHAR(32) NOT NULL COMMENT '商品编码，与订单/前端 product_id 对齐',
  name           VARCHAR(255) NOT NULL,
  category       VARCHAR(64) DEFAULT '',
  price          DECIMAL(10,2) DEFAULT 0,
  specs          JSON NULL COMMENT '参数 {容量:5L, 功率:25W}',
  selling_points JSON NULL COMMENT '卖点数组',
  media_assets   JSON NULL COMMENT '图文素材 [{type,url,caption}]',
  status         VARCHAR(16) DEFAULT 'online' COMMENT 'online|offline|draft',
  listed_at      DATETIME NULL,
  kb_doc_id      INT NULL COMMENT '已同步的知识库文档',
  created_at     DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at     DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uq_product_code (code)
) ENGINE=InnoDB COMMENT='商品档案';

-- 18. 活动政策
CREATE TABLE IF NOT EXISTS `promo_policy` (
  id        INT AUTO_INCREMENT PRIMARY KEY,
  title     VARCHAR(255) NOT NULL,
  channel   VARCHAR(32) DEFAULT '全渠道',
  benefit   VARCHAR(255) DEFAULT '' COMMENT '一句话力度',
  rule_text TEXT COMMENT '完整规则（含例外）',
  start_at  DATETIME NULL,
  end_at    DATETIME NULL,
  status    VARCHAR(16) DEFAULT 'active' COMMENT 'active|paused',
  kb_doc_id INT NULL,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  KEY idx_promo_status (status)
) ENGINE=InnoDB COMMENT='活动政策';

-- 19. 常见问答
CREATE TABLE IF NOT EXISTS `faq_item` (
  id         INT AUTO_INCREMENT PRIMARY KEY,
  question   VARCHAR(255) NOT NULL,
  answer     TEXT NOT NULL,
  category   VARCHAR(64) DEFAULT '通用',
  scene      VARCHAR(16) DEFAULT '售前' COMMENT '售前|售中|售后',
  keywords   JSON NULL,
  enabled    TINYINT(1) DEFAULT 1,
  hits       INT DEFAULT 0,
  kb_doc_id  INT NULL,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  KEY idx_faq_scene (scene)
) ENGINE=InnoDB COMMENT='常见问答';

-- 20. 跟单场景
CREATE TABLE IF NOT EXISTS `followup_scene` (
  id             INT AUTO_INCREMENT PRIMARY KEY,
  code           VARCHAR(32) NOT NULL COMMENT 'urge_pay|ship_care|after_sale',
  name           VARCHAR(64) NOT NULL,
  trigger_status VARCHAR(64) DEFAULT '' COMMENT '逗号分隔的订单状态，空=不限',
  time_field     VARCHAR(16) DEFAULT 'paid_at' COMMENT 'created_at|paid_at|shipped_at',
  delay_minutes  INT DEFAULT 0,
  template       TEXT COMMENT '话术模板，支持 {nickname} 等变量',
  quiet_hours    VARCHAR(32) DEFAULT '22:00-08:00' COMMENT '静默时段，跨零点用 22:00-08:00',
  user_daily_cap INT DEFAULT 1 COMMENT '同一用户每天最多几条，<=0 不限',
  enabled        TINYINT(1) DEFAULT 1,
  created_at     DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at     DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uq_scene_code (code)
) ENGINE=InnoDB COMMENT='跟单场景';

-- 21. 跟单台账（一单一场景只发一次）
CREATE TABLE IF NOT EXISTS `followup_log` (
  id         INT AUTO_INCREMENT PRIMARY KEY,
  scene_id   INT NOT NULL,
  order_id   VARCHAR(32) NOT NULL,
  user_id    INT NOT NULL,
  session_id VARCHAR(32) DEFAULT '',
  message_id INT NULL,
  status     VARCHAR(16) DEFAULT 'sent' COMMENT 'sent|skipped',
  reason     VARCHAR(64) DEFAULT '',
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_followup_scene_order (scene_id, order_id),
  KEY idx_followup_scene (scene_id),
  KEY idx_followup_order (order_id),
  KEY idx_followup_user (user_id)
) ENGINE=InnoDB COMMENT='跟单发送台账';

-- 22. 问答流
CREATE TABLE IF NOT EXISTS `qa_flow` (
  id               INT AUTO_INCREMENT PRIMARY KEY,
  code             VARCHAR(32) NOT NULL,
  name             VARCHAR(64) NOT NULL,
  trigger_keywords JSON NULL,
  nodes            JSON NULL COMMENT '提示词树 [say|ask+options|end]',
  fallback_text    TEXT,
  enabled          TINYINT(1) DEFAULT 1,
  priority         INT DEFAULT 0,
  hits             INT DEFAULT 0,
  created_at       DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at       DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uq_flow_code (code)
) ENGINE=InnoDB COMMENT='问答流';

-- 23. 店铺对外身份（客户页顶栏）
-- 单行表：id 恒为 1；没有这一行表示用 .env 默认值（配置中心「恢复默认」= 删行）
CREATE TABLE IF NOT EXISTS `shop_profile` (
  id         INT PRIMARY KEY COMMENT '恒为 1',
  name       VARCHAR(64) NOT NULL COMMENT '店铺名',
  rating     DECIMAL(2,1) NULL COMMENT '0.0-5.0，NULL=不显示评分',
  badge      VARCHAR(32) DEFAULT '' COMMENT '自营标签，空=不显示',
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB COMMENT='店铺信息（顶栏）';

SET FOREIGN_KEY_CHECKS = 1;
