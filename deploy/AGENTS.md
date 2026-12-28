# deploy/ 局部规则（只补充根 `AGENTS.md` 未覆盖的部署局部约束）

- `start.ps1`（Windows）与 `start.sh`（Linux）的前端构建编排只允许调用 `check_frontend_stamp.py ensure` 单一实现，不在两套 shell 里各写一套 hash 或 `npm run build` 逻辑（A02/CG05）。
- 前端构建必须先输出到独立临时目录 `dist.next-*` 并写入非空 `build-stamp.json`，再经 `swap_dist_with_rollback` 替换；失败必须保证旧 `dist` 可恢复。默认绝不静默复用指纹不匹配的 `dist`；`-AllowStaleFrontend` 仅限显式调试逃生门。
- 离线模式 `-OfflineFrontend` 只能使用本地锁定缓存（`--offline --prefer-offline`），无缓存时明确非零阻断，不得联网下载后声称离线成功。
- 本地验证启动脚本时不要覆盖或重启正在运行的 `vvpv3` 栈或挂载中的 `frontend/dist`；验证用临时 `--outDir`。
