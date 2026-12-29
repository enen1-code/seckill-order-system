-- 秒杀系统 MySQL 侧基础表结构
-- 说明：MySQL 只存“有效订单/库存/商品”，全量明细走 HBase

USE seckill;

CREATE TABLE IF NOT EXISTS t_item (
  id BIGINT PRIMARY KEY,
  title VARCHAR(128) NOT NULL,
  price DECIMAL(10,2) NOT NULL,
  total INT NOT NULL DEFAULT 0 COMMENT '总库存',
  status TINYINT NOT NULL DEFAULT 1 COMMENT '1上架 0下架'
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 库存表：DB 侧最终扣减，带 n>=1 条件兜底防超卖
CREATE TABLE IF NOT EXISTS t_stock (
  item_id BIGINT PRIMARY KEY,
  n INT NOT NULL COMMENT '剩余库存',
  version INT NOT NULL DEFAULT 0
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 订单表：唯一索引 (user_id,item_id) 是“一人一单”的最后一道防线
CREATE TABLE IF NOT EXISTS t_order (
  order_id BIGINT UNSIGNED NOT NULL COMMENT '雪花ID',
  user_id BIGINT NOT NULL,
  item_id BIGINT NOT NULL,
  amount DECIMAL(10,2) NOT NULL,
  status TINYINT NOT NULL DEFAULT 0 COMMENT '0待支付 1已支付 2已取消',
  create_time DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (order_id),
  UNIQUE KEY uk_user_item (user_id, item_id),
  KEY idx_item_time (item_id, create_time),
  KEY idx_create_time (create_time)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 对账结果表：每次三方比对落一行，报告里直接取数
CREATE TABLE IF NOT EXISTS t_reconcile (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  batch VARCHAR(32) NOT NULL,
  redis_sold BIGINT NOT NULL DEFAULT 0,
  mysql_sold BIGINT NOT NULL DEFAULT 0,
  hbase_rows BIGINT NOT NULL DEFAULT 0,
  diff_cnt BIGINT NOT NULL DEFAULT 0,
  create_time DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
