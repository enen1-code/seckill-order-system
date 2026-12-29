#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
秒杀服务：Redis Lua 原子扣减 + MySQL 落库兜底
启动: gunicorn -w 2 --threads 8 -b 0.0.0.0:8000 seckill_service:app
依赖: pip install flask redis pymysql gunicorn
"""
import os
import random
import time

import pymysql
import redis
from concurrent.futures import ThreadPoolExecutor
from flask import Flask, request, jsonify

REDIS_HOST = os.getenv("REDIS_HOST", "127.0.0.1")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))
MYSQL_HOST = os.getenv("MYSQL_HOST", "127.0.0.1")
MYSQL_PORT = int(os.getenv("MYSQL_PORT", "3306"))
MYSQL_USER = os.getenv("MYSQL_USER", "root")
MYSQL_PASS = os.getenv("MYSQL_PASS", "root123")
MYSQL_DB = os.getenv("MYSQL_DB", "seckill")

# 正式下单：判库存 + 记一人一单 + 扣减，三段操作在一个 Lua 里原子完成
LUA_ORDER = r"""
if redis.call('SISMEMBER', KEYS[2], ARGV[1]) == 1 then return -1 end
local n = tonumber(redis.call('GET', KEYS[1]) or '-1')
if n <= 0 then return 0 end
redis.call('DECR', KEYS[1])
redis.call('SADD', KEYS[2], ARGV[1])
return 1
"""

# 压测专用：去掉一人一单校验，只测扣减吞吐
LUA_BENCH = r"""
local n = tonumber(redis.call('GET', KEYS[1]) or '-1')
if n <= 0 then return 0 end
redis.call('DECR', KEYS[1])
return 1
"""

app = Flask(__name__)
pool = redis.ConnectionPool(host=REDIS_HOST, port=REDIS_PORT, max_connections=200, decode_responses=True)
r = redis.Redis(connection_pool=pool)
order_script = r.register_script(LUA_ORDER)
bench_script = r.register_script(LUA_BENCH)

executor = ThreadPoolExecutor(max_workers=64)
_seq = [0]


def new_order_id():
    _seq[0] = (_seq[0] + 1) % 1000
    return int(time.time() * 1000) * 1000 + _seq[0]


def db_conn():
    return pymysql.connect(
        host=MYSQL_HOST, port=MYSQL_PORT, user=MYSQL_USER, password=MYSQL_PASS,
        database=MYSQL_DB, charset="utf8mb4", autocommit=False,
        connect_timeout=5, read_timeout=10, write_timeout=10,
    )


def write_db(user_id, item_id, amount, oid):
    """MySQL 兜底：先带条件扣库存，再插订单，任一失败回滚"""
    conn = None
    try:
        conn = db_conn()
        cur = conn.cursor()
        cur.execute("UPDATE t_stock SET n = n - 1 WHERE item_id = %s AND n >= 1", (item_id,))
        if cur.rowcount == 0:
            conn.rollback()
            return False
        cur.execute(
            "INSERT IGNORE INTO t_order (order_id, user_id, item_id, amount, status) "
            "VALUES (%s, %s, %s, %s, 1)",
            (oid, user_id, item_id, amount),
        )
        conn.commit()
        return True
    except Exception as e:
        if conn:
            conn.rollback()
        app.logger.warning("db write fail: %s", e)
        return False
    finally:
        if conn:
            conn.close()


def sale(user_id, item_id, bench=False):
    key = "stock:%s" % item_id
    amount = round(random.uniform(9.9, 999.9), 2)
    if bench:
        res = bench_script(keys=[key], args=[user_id])
    else:
        res = order_script(keys=[key, "bought:%s" % item_id], args=[user_id])
    if res == -1:
        return 2, None            # 重复下单
    if res == 0:
        return 1, None            # 售罄
    oid = new_order_id()
    executor.submit(write_db, user_id, item_id, amount, oid)   # 异步落库
    return 0, oid                 # 成功


# ============ 业务接口 ============

@app.route("/seckill")
def seckill():
    try:
        user_id = int(request.args.get("user_id", 0))
        item_id = int(request.args.get("item_id", 1))
        bench = request.args.get("bench") == "1"
    except ValueError:
        return jsonify(code=400, msg="bad param"), 400
    code, oid = sale(user_id, item_id, bench)
    return jsonify(code=code, order_id=oid, msg={0: "ok", 1: "sold_out", 2: "duplicate"}[code])


@app.route("/seckill_random")
def seckill_random():
    """均匀分布压测入口：每次随机命中一个商品，用来和热点场景对比"""
    items = int(request.args.get("items", 100000))
    item_id = random.randint(1, items)
    code, oid = sale(random.randint(1, 500000), item_id, bench=True)
    return jsonify(code=code, order_id=oid, item=item_id)


@app.route("/seed", methods=["POST", "GET"])
def seed():
    item_id = int(request.args.get("item_id", 1))
    stock = int(request.args.get("stock", 1000))
    r.set("stock:%s" % item_id, stock)
    r.delete("bought:%s" % item_id)
    return jsonify(item=item_id, stock=stock)


@app.route("/stock/<int:item_id>")
def stock(item_id):
    v = r.get("stock:%s" % item_id)
    return jsonify(item=item_id, stock=int(v) if v is not None else None)


@app.route("/health")
def health():
    try:
        r.ping()
        conn = db_conn()
        conn.ping()
        conn.close()
        return jsonify(ok=True)
    except Exception as e:
        return jsonify(ok=False, err=str(e)), 500


# ============ 演示用只读接口（前端页面用，不改动下单逻辑） ============

def _dict_cur():
    conn = db_conn()
    return conn, conn.cursor(pymysql.cursors.DictCursor)


@app.route("/api/stats")
def api_stats():
    try:
        conn, cur = _dict_cur()
        cur.execute("SELECT COUNT(*) AS c FROM t_order")
        orders = cur.fetchone()["c"]
        cur.execute("SELECT COUNT(*) AS c FROM t_item")
        items = cur.fetchone()["c"]
        conn.close()
        return jsonify(orders=orders, items=items, redis_keys=r.dbsize())
    except Exception as e:
        return jsonify(err=str(e)), 500


@app.route("/api/item/<int:item_id>")
def api_item(item_id):
    try:
        conn, cur = _dict_cur()
        cur.execute("SELECT i.id, i.title, i.price, i.total, s.n AS db_stock "
                    "FROM t_item i LEFT JOIN t_stock s ON s.item_id = i.id "
                    "WHERE i.id = %s", (item_id,))
        row = cur.fetchone()
        conn.close()
    except Exception as e:
        return jsonify(err=str(e)), 500
    if not row:
        return jsonify(err="not_found"), 404
    v = r.get("stock:%s" % item_id)
    row["price"] = float(row["price"])
    row["redis_stock"] = int(v) if v is not None else None
    return jsonify(item=row)


@app.route("/api/items")
def api_items():
    try:
        limit = min(int(request.args.get("limit", 12)), 40)
        offset = int(request.args.get("offset", 0))
        conn, cur = _dict_cur()
        cur.execute("SELECT i.id, i.title, i.price, i.total, s.n AS db_stock "
                    "FROM t_item i LEFT JOIN t_stock s ON s.item_id = i.id "
                    "ORDER BY i.id LIMIT %s OFFSET %s", (limit, offset))
        rows = cur.fetchall()
        conn.close()
    except Exception as e:
        return jsonify(err=str(e)), 500
    out = []
    for x in rows:
        v = r.get("stock:%s" % x["id"])
        x["price"] = float(x["price"])
        x["redis_stock"] = int(v) if v is not None else None
        out.append(x)
    return jsonify(items=out, offset=offset)


@app.route("/api/orders")
def api_orders():
    try:
        uid = int(request.args.get("user_id", 0))
        conn, cur = _dict_cur()
        cur.execute("SELECT order_id, item_id, amount, status, create_time "
                    "FROM t_order WHERE user_id = %s "
                    "ORDER BY create_time DESC LIMIT 20", (uid,))
        rows = cur.fetchall()
        conn.close()
    except Exception as e:
        return jsonify(err=str(e)), 500
    for x in rows:
        x["amount"] = float(x["amount"])
        x["create_time"] = x["create_time"].strftime("%Y-%m-%d %H:%M:%S")
        x["status_text"] = {0: "待支付", 1: "已支付", 2: "已取消"}.get(x["status"], str(x["status"]))
    return jsonify(orders=rows)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, threaded=True)
