#!/usr/bin/env bash
# 启动服务（在项目根目录执行）
cd "$(dirname "$0")/src" && PYTHONPATH=$PWD exec gunicorn -w 2 --threads 8 -b 0.0.0.0:8000 seckill_service:app
