# 秒杀订单系统（混合存储实践）

《大数据存储实践》课程设计 · 单人完成 · 黄淮学院计算机与人工智能学院
作者：张润风　学号：2434160226　班级：2402B

用 Redis + MySQL（HBase 预留）搭一个高并发秒杀系统，验证三件事：

1. **不超卖、不重复下单**——Lua 原子扣减 + MySQL 条件更新 + 唯一索引三道防线
2. **千万级真实数据能扛住**——天池 UserBehavior 真实行为日志转换出 192.6 万订单、808.7 万明细
3. **热点倾斜的代价可量化**——同商品压测 vs 均匀压测，QPS 掉 28.8%、P99 涨 54.1%

## 一、架构与职责

```
浏览器（移动端 H5）
        │ HTTP/JSON
        ▼
Flask + Gunicorn（2 worker × 8 线程，:8000）
        ├── Redis  6379   并发控制层：Lua 原子扣减、bought 集合拦重复
        └── MySQL  3306   持久层：订单落库、库存条件扣减、唯一索引兜底
```

| 组件 | 角色 | 关键实现 | 故障时行为 |
|---|---|---|---|
| Redis | 并发控制层 | Lua：`SISMEMBER` → 判库存 → `DECR` → `SADD` 四步原子 | 请求快速失败 500，MySQL 零变化 |
| MySQL | 事实来源 | `UPDATE t_stock SET n=n-1 WHERE n>=1` + `uk_user_item` | 接口仍返回成功，订单不落库，需对账补偿 |
| HBase | 明细层（预留） | rowkey = 2 位盐 + 倒序时间戳 + order_id | 本次未启用 |

## 二、目录结构

```
seckill-app/
├── src/
│   ├── seckill_service.py      # 后端：业务接口 + 只读查询接口
│   └── static/index.html       # 前端：移动端 H5 演示页（单文件，无外部依赖）
├── sql/init.sql                # 四张表：t_item / t_stock / t_order / t_reconcile
├── scripts/
│   ├── gen_data.py             # 合成数据生成（备用）
│   └── realdata_to_seckill.py  # 天池真实数据转换脚本
├── docs/环境启动清单.md
├── docker-compose.yml
├── requirements.txt
└── README.md
```

## 三、启动

### 1）依赖

```bash
pip install -r requirements.txt
```

### 2）起两个容器

```bash
docker run -d --name sk-mysql --restart unless-stopped \
  -e MYSQL_ROOT_PASSWORD=root123 -e MYSQL_DATABASE=seckill \
  -p 3306:3306 --memory 1g mysql:8.0.28

docker run -d --name sk-redis-master --restart unless-stopped -p 6379:6379 \
  redis:7-alpine redis-server --maxmemory 256mb --maxmemory-policy noeviction --save "" --appendonly no
```

### 3）建表

```bash
docker exec -i sk-mysql mysql -uroot -proot123 seckill < sql/init.sql
```

### 4）导数据（可选，没有数据也能空跑演示）

```bash
docker cp data/t_item.csv  sk-mysql:/tmp/
docker cp data/t_stock.csv sk-mysql:/tmp/
docker exec sk-mysql mysql -uroot -proot123 seckill --local-infile=1 -e "
  SET GLOBAL local_infile=1;
  LOAD DATA LOCAL INFILE '/tmp/t_item.csv'  INTO TABLE t_item  FIELDS TERMINATED BY ',';
  LOAD DATA LOCAL INFILE '/tmp/t_stock.csv' INTO TABLE t_stock FIELDS TERMINATED BY ',';"
zcat backup/t_order.sql.gz | docker exec -i sk-mysql mysql -uroot -proot123 seckill
```

### 5）起服务

```bash
cd src
PYTHONPATH=$PWD gunicorn -w 2 --threads 8 -b 0.0.0.0:8000 seckill_service:app
```

> 注意：gunicorn 23 不会把当前目录加进 `sys.path`，必须带 `PYTHONPATH`，否则报 `ModuleNotFoundError: No module named 'seckill_service'`。

### 6）打开页面

```
http://127.0.0.1:8000/static/index.html
```

## 四、接口清单

| 接口 | 方法 | 作用 | 数据来源 |
|---|---|---|---|
| `/seckill?user_id=&item_id=&bench=` | GET | 抢购下单 | Redis Lua + 异步 MySQL |
| `/seckill_random?items=` | GET | 均匀分布压测入口 | Redis Lua |
| `/seed?item_id=&stock=` | GET/POST | 预热/重置库存 | Redis |
| `/stock/<item_id>` | GET | 查缓存库存 | Redis |
| `/health` | GET | 健康检查（Redis + MySQL） | 两者 |
| `/api/stats` | GET | 全站规模（订单数、商品数） | MySQL + Redis |
| `/api/items?limit=&offset=` | GET | 商品列表（分页） | MySQL |
| `/api/item/<item_id>` | GET | 商品详情（Redis 库存 + MySQL 库存对比） | MySQL + Redis |
| `/api/orders?user_id=` | GET | 我的订单（最近 20 条） | MySQL |

`/seckill` 返回码：`0` 成功、`1` 售罄、`2` 重复下单（一人一单）。

## 五、演示流程（答辩用，1 分钟）

1. 打开页面 → 顶部显示「订单 1926027 · 商品 638962」
2. 点爆款卡 → 底部弹层，同时展示「缓存库存（Redis）」与「数据库库存（MySQL）」
3. 点「重置库存为 10」→ 库存 10
4. 点「立即抢购」→ 提示抢购成功 + 18 位单号，库存变 9
5. 再点一次 → 提示「你已经买过了，一人一单」，库存仍 9
6. 切到「我的订单」→ 刚才那一单在列表里，带支付状态和时间

## 六、已验证结果

**数据**（天池 UserBehavior，原始 100,150,807 行）

| 项 | 数值 |
|---|---|
| 有效订单 | 1,926,027 |
| 订单明细 | 8,087,017 |
| 商品 | 638,962 |
| 分布 | Top100 占 1.8%、Top1000 占 7.9%、Top10000 占 26.0% |

真实数据是**极端长尾**，Top1 商品（3122135）全年仅 1393 次购买（0.07%）。所以报告口径是：**数据侧真实长尾，热点靠压测侧注入**。

**压测**（ab，20 万请求，200 并发，同机）

| 场景 | QPS | P50 | P99 | 最长 | Failed |
|---|---|---|---|---|---|
| R1 均匀 `/seckill_random` | 1652.88 | 118ms | 244ms | 359ms | 20002 |
| R2 热点（商品 3122135） | 1176.95 | 158ms | 376ms | 1169ms | 0 |

热点场景 QPS −28.8%、P50 +33.9%、P99 +54.1%，瓶颈在 Redis 单实例 Lua 串行 + 同 key 排队。
**局限**：ab 与被测服务同机，QPS 绝对值偏低，只有两组之间的相对差异有效。

## 七、故障演练（待补日志）

- **演练 A**：`docker stop sk-redis-master` → 压 2000 请求 → 预期全部 500、MySQL 库存零变化 → 重启 Redis 后立即恢复
- **演练 B**：`docker stop sk-mysql` → 下单 → 预期接口返回 `code:0` 但 `t_order` 里查不到（异步落库静默失败）→ 证明需要「重试队列 + 定时对账」，`t_reconcile` 就是为这个留的

## 八、Git

```bash
git clone https://github.com/enen1-code/seckill-order-system.git
# 把本目录文件覆盖进仓库
git add -A
git commit -m "feat: 移动端演示页 + 只读查询接口"
git push origin main
```

认证用 GitHub Personal Access Token（classic，需勾 `repo`），用户名 `enen1-code`，密码填 PAT，不能用登录密码。

## 系统架构

![系统架构](docs/figs/system-arch.png)

