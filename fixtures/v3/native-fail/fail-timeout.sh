#!/usr/bin/env bash
# 超时安装样例：在执行步骤超时上限内故意阻塞，用于验证超时错误与现场保留。
set -euo pipefail
echo "模拟长时间安装（用于超时诊断）..."
sleep 30
echo "不该到达这里"
