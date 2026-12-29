#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
秒杀系统造数脚本
输出:
  data/order_detail_{mode}.tsv   HBase 明细（BulkLoad 用）
  data/t_order_{mode}.csv        MySQL 有效订单（LOAD DATA 用）
  data/t_item.csv                商品表
  data/t_stock.csv               库存表
用法:
  python3 gen_data.py --mode skew --rows 10000000 --mysql-rows 2000000
  python3 gen_data.py --mode uniform --rows 10000000 --mysql-rows 2000000   # 对比实验用
"""
import argparse
import json
import os
import random
import time
from datetime import datetime, timedelta

BASE_MS = 1764547200000  # 2025-12-01 00:00:00 起始时间戳(ms)
MAX_MS = 4102444800000   # 2100-01-01，用于反转时间戳固定 13 位


def rev_ts(ts_ms: int) -> str:
    return str(MAX_MS - ts_ms).zfill(13)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--mode', choices=['skew', 'uniform'], default='skew')
    ap.add_argument('--rows', type=int, default=10_000_000)
    ap.add_argument('--mysql-rows', type=int, default=2_000_000)
    ap.add_argument('--items', type=int, default=100_000)
    ap.add_argument('--hot-items', type=int, default=1000)
    ap.add_argument('--hot-ratio', type=float, default=0.8)
    ap.add_argument('--users', type=int, default=500_000)
    ap.add_argument('--big-ratio', type=float, default=0.01)
    ap.add_argument('--big-bytes', type=int, default=6000)
    ap.add_argument('--salts', type=int, default=16)
    ap.add_argument('--outdir', default='./data')
    a = ap.parse_args()

    os.makedirs(a.outdir, exist_ok=True)
    rnd = random.Random(20261228)
    hot_set = list(range(1, a.hot_items + 1))
    pad_block = 'x' * 512

    # ---------- 商品表 / 库存表 ----------
    with open(os.path.join(a.outdir, 't_item.csv'), 'w', encoding='utf-8') as fi, \
         open(os.path.join(a.outdir, 't_stock.csv'), 'w', encoding='utf-8') as fs:
        for i in range(1, a.items + 1):
            price = round(rnd.uniform(9.9, 999.9), 2)
            total = 500 if i <= a.hot_items else 20
            fi.write(f"{i},秒杀商品{i},{price},{total},1\n")
            fs.write(f"{i},{total},0\n")
    print(f"[ok] 商品 {a.items} 条 / 库存 {a.items} 条")

    # ---------- HBase 明细 + MySQL 订单 ----------
    tsv_path = os.path.join(a.outdir, f'order_detail_{a.mode}.tsv')
    csv_path = os.path.join(a.outdir, f't_order_{a.mode}.csv')
    t0 = time.time()
    base_id = 800000000000000000
    step_ms = 10  # 每条订单时间前进 10ms，制造单调递增时间

    with open(tsv_path, 'w', encoding='utf-8', buffering=1 << 20) as ft, \
         open(csv_path, 'w', encoding='utf-8', buffering=1 << 20) as fc:
        fc.write("order_id,user_id,item_id,amount,status,create_time\n")
        for i in range(a.rows):
            order_id = base_id + i
            ts_ms = BASE_MS + i * step_ms
            # 商品选择：skew=热点集中；uniform=均匀
            if a.mode == 'skew' and rnd.random() < a.hot_ratio:
                item_id = rnd.choice(hot_set)
            else:
                item_id = rnd.randint(1, a.items)
            user_id = rnd.randint(1, a.users)
            amount = round(rnd.uniform(9.9, 999.9), 2)
            status = 1
            ct = datetime(1970, 1, 1) + timedelta(milliseconds=ts_ms)
            ct_s = ct.strftime('%Y-%m-%d %H:%M:%S')

            # 大 value：1% 订单塞 6KB 明细
            if rnd.random() < a.big_ratio:
                detail = json.dumps({
                    "items": [{"sku": item_id, "qty": 1, "attr": pad_block} for _ in range(a.big_bytes // 512)],
                    "remark": "大value订单"
                }, ensure_ascii=False)
            else:
                detail = json.dumps({"sku": item_id, "qty": 1}, ensure_ascii=False)

            salt = order_id % a.salts
            rowkey = f"{salt:02d}{rev_ts(ts_ms)}{order_id}"
            ft.write(f"{rowkey}\t{user_id}\t{item_id}\t{amount}\t{status}\t{ct_s}\t{detail}\n")

            if i < a.mysql_rows:
                fc.write(f"{order_id},{user_id},{item_id},{amount},{status},{ct_s}\n")

            if (i + 1) % 1_000_000 == 0:
                el = time.time() - t0
                print(f"[{a.mode}] {i + 1} / {a.rows} 条, 用时 {el:.0f}s, 约 {(i + 1) / el:.0f} 条/s")

    print(f"[ok] 明细 -> {tsv_path}")
    print(f"[ok] 订单 -> {csv_path}")
    print(f"[ok] 总耗时 {time.time() - t0:.0f}s")


if __name__ == '__main__':
    main()
