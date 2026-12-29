#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
真实数据接入脚本：淘宝用户行为数据集 UserBehavior.csv -> 秒杀项目数据文件

输入（无表头，逗号分隔）:
  user_id,item_id,category_id,behavior_type,timestamp(秒)
  behavior_type: pv / cart / fav / buy

输出（与 gen_data.py 完全同格式，可直接替换）:
  data/t_item.csv              商品表（只含有购买行为的商品）
  data/t_stock.csv             库存表
  data/t_order_real.csv        MySQL 有效订单（来自 buy，按用户+商品去重）
  data/order_detail_real.tsv   HBase 明细（buy + cart + fav，带行为标签）

用法:
  1) 先看统计，不写文件：
     python3 realdata_to_seckill.py --in raw/UserBehavior.csv --dry-run
  2) 正式生成：
     python3 realdata_to_seckill.py --in raw/UserBehavior.csv --max-orders 2000000 --max-detail 10000000
  3) 内存紧张时（旧机器 < 2G 空闲）加 --no-dedup，重复订单交给 MySQL 唯一索引拦：
     python3 realdata_to_seckill.py --in raw/UserBehavior.csv --no-dedup

内存：流式读取，不加载整表。常驻约 60–150MB；开启去重时多占约 250MB（200 万对用户×商品）。
"""
import argparse
import csv
import json
import os
import random
import time
from datetime import datetime, timedelta
from collections import Counter

BASE_ID = 800_000_000_000_000_000
MAX_MS = 4102444800000   # 2100-01-01
TS_MIN = 1262275200      # 2010-01-01 00:00:00（秒），用于挡掉脏时间戳
TS_MAX = 4102444800      # 2100-01-01 00:00:00（秒）


def rev_ts(ts_ms):
    return str(MAX_MS - ts_ms).zfill(13)


def fmt(ts_s):
    return (datetime(1970, 1, 1) + timedelta(seconds=ts_s)).strftime('%Y-%m-%d %H:%M:%S')


def scan(path, date_lo, date_hi, items_keep=None, callback=None, log_every=20_000_000):
    """流式扫描一遍。items_keep 为 None 时统计全量，否则只处理集合内商品。"""
    n = 0
    stats = Counter()
    item_buy = Counter()
    t0 = time.time()
    with open(path, 'r', encoding='utf-8', errors='ignore', newline='') as f:
        for row in csv.reader(f):
            if len(row) < 5:
                continue
            n += 1
            if n % log_every == 0:
                el = time.time() - t0
                print("  已扫描 %d 行，用时 %.0fs，约 %.0f 行/s" % (n, el, n / max(el, 1)), flush=True)
            try:
                uid = int(row[0]); iid = int(row[1]); cid = int(row[2])
                bt = row[3].strip(); ts = int(row[4])
            except ValueError:
                continue
            if ts < TS_MIN or ts > TS_MAX:
                continue
            if (date_lo and ts < date_lo) or (date_hi and ts > date_hi):
                continue
            stats[bt] += 1
            if bt == 'buy':
                item_buy[iid] += 1
            if callback is not None and (items_keep is None or iid in items_keep):
                callback(uid, iid, cid, bt, ts)
    return n, stats, item_buy


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--in', dest='src', required=True, help='UserBehavior.csv 路径')
    ap.add_argument('--outdir', default='./data')
    ap.add_argument('--items', type=int, default=100_000, help='保留购买次数 Top N 的商品')
    ap.add_argument('--hot-items', type=int, default=1000)
    ap.add_argument('--max-orders', type=int, default=2_000_000)
    ap.add_argument('--max-detail', type=int, default=10_000_000)
    ap.add_argument('--date', default='', help='只取某一天，如 2017-11-26；留空为全量')
    ap.add_argument('--salts', type=int, default=16)
    ap.add_argument('--no-dedup', action='store_true', help='不做用户×商品去重，交给 MySQL 唯一索引')
    ap.add_argument('--dry-run', action='store_true', help='只统计，不写文件')
    a = ap.parse_args()

    date_lo = date_hi = 0
    if a.date:
        d = datetime.strptime(a.date, '%Y-%m-%d')
        date_lo = int(d.timestamp())
        date_hi = date_lo + 86400
        print("[info] 只取 %s 全天" % a.date)

    # ---------- 第一遍：统计行为分布、商品购买次数 ----------
    print("[1/2] 扫描统计中 …")
    n, stats, item_buy = scan(a.src, date_lo, date_hi)
    total_buy = sum(item_buy.values())
    print("[统计] 总行数 %d，行为分布：%s" % (n, dict(stats)))
    print("[统计] buy 记录 %d 条，涉及商品 %d 个" % (total_buy, len(item_buy)))
    top = item_buy.most_common()
    for k in (100, 1000, 10000):
        if len(top) >= k:
            print("[统计] 购买次数 Top%-6d 商品占全部购买的 %.1f%%" % (k, 100.0 * sum(c for _, c in top[:k]) / total_buy))
    if a.dry_run:
        print("[dry-run] 未写任何文件。")
        return

    keep = dict(top[:a.items])
    hot = set(i for i, _ in top[:a.hot_items])
    print("[info] 保留商品 %d 个，其中热点 %d 个" % (len(keep), len(hot)))

    # ---------- 商品表 / 库存表 ----------
    os.makedirs(a.outdir, exist_ok=True)
    rnd = random.Random(20261228)
    with open(os.path.join(a.outdir, 't_item.csv'), 'w', encoding='utf-8') as fi, \
         open(os.path.join(a.outdir, 't_stock.csv'), 'w', encoding='utf-8') as fs:
        for iid in keep:
            price = round(rnd.uniform(9.9, 999.9), 2)
            total = 500 if iid in hot else 20
            fi.write("%d,商品%d,%s,%d,1\n" % (iid, iid, price, total))
            fs.write("%d,%d,0\n" % (iid, total))
    print("[ok] t_item.csv / t_stock.csv 已写入")

    # ---------- 第二遍：订单 + 明细 ----------
    tsv = os.path.join(a.outdir, 'order_detail_real.tsv')
    csvp = os.path.join(a.outdir, 't_order_real.csv')
    st = {'order': 0, 'detail': 0, 'dup': 0, 'skip_item': 0, 'last_ts': 0}
    seen = None if a.no_dedup else set()
    fcsv = open(csvp, 'w', encoding='utf-8', buffering=1 << 20)
    ftsv = open(tsv, 'w', encoding='utf-8', buffering=1 << 20)
    fcsv.write("order_id,user_id,item_id,amount,status,create_time\n")

    def emit(uid, iid, cid, bt, ts):
        if bt == 'pv':          # 浏览行为不进明细，只留 cart / fav / buy
            return
        if st['detail'] < a.max_detail:
            oid = BASE_ID + st['detail']
            ts_ms = ts * 1000
            amount = round(9.9 + (iid % 9900) / 10.0, 2)
            ct = fmt(ts)
            detail = json.dumps({"sku": iid, "qty": 1, "action": bt, "cat": cid}, ensure_ascii=False)
            salt = oid % a.salts
            ftsv.write("%02d%s%d\t%d\t%d\t%s\t1\t%s\t%s\n" % (salt, rev_ts(ts_ms), oid, uid, iid, amount, ct, detail))
            st['detail'] += 1
        if bt != 'buy' or st['order'] >= a.max_orders:
            return
        if seen is not None:
            k = uid * 10_000_000 + iid
            if k in seen:
                st['dup'] += 1
                return
            seen.add(k)
        st['order'] += 1
        oid = BASE_ID + st['order']
        amount = round(9.9 + (iid % 9900) / 10.0, 2)
        fcsv.write("%d,%d,%d,%s,1,%s\n" % (oid, uid, iid, amount, fmt(ts)))

    print("[2/2] 生成订单与明细中 …")
    scan(a.src, date_lo, date_hi, items_keep=set(keep), callback=emit, log_every=10_000_000)
    fcsv.close(); ftsv.close()

    print("[ok] t_order_real.csv       %d 行（去重跳过 %d 条）" % (st['order'], st['dup']))
    print("[ok] order_detail_real.tsv  %d 行" % st['detail'])
    print("[ok] 完成，输出目录 %s" % os.path.abspath(a.outdir))


if __name__ == '__main__':
    main()
