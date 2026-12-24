#!/usr/bin/env bash
# 失败安装样例：模拟缺依赖/配置错误的非 0 退出，用于验证失败步骤/退出码/日志/现场保留。
set -euo pipefail
echo "模拟安装失败：缺少依赖 python3-extra 与离线仓库未配置" >&2
echo "请先补充缺失依赖或调整安装参数后重试" >&2
exit 42
