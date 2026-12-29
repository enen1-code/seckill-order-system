# 明日续做清单（2026-12-29）
## 已完成
- 真实数据接入：UserBehavior 1.0015 亿行 -> 订单 1926027、明细 8087017、商品 638962
- MySQL 已导入 t_item 638962 / t_order 1926027 / t_stock 638962
- 压测 R1 均匀：QPS 1652.88  P50 118  P99 244  Failed 0
- 压测 R2 热点：QPS 1176.95  P50 158  P99 376  Failed 0

## 开机第一件事（容器不自启）
sudo docker start sk-mysql sk-redis-master
sleep 25 && sudo docker ps
cd ~/seckill && PYTHONPATH=/home/tidb/seckill nohup ~/.local/bin/gunicorn -w 4 --threads 16 -b 0.0.0.0:8000 seckill_service:app > ~/svc.log 2>&1 &
sleep 8 && curl -s http://127.0.0.1:8000/health

## 如果 t_order 空了，用备份恢复
zcat ~/backup_20261228/t_order.sql.gz | sudo docker exec -i sk-mysql mysql -uroot -proot123 seckill

## 剩余两件事
1. 故障演练：停 Redis 压 5000 请求；停 MySQL 下一单看落库是否丢失
2. 更新文档：数据来源改真实、加压测表、加演练日志
