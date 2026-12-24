# Docker 自管安装脚本样例

用于验证 E12：客户式 `install.sh` 自己执行 `docker load` 与 `docker compose up`，平台选择“运行安装脚本”模式后只保障 Guest Docker 运行时，只出现一套加载/启动执行，不重复安装。

- 测试账号：`demo` / `Demo@12345`
- 页面端口：`8080`
- 交付文件：`install.sh`、`compose.yaml`、`.env.example`、`config/`、`web/`、`images/*.tar`（构建脚本 `scripts/v3/build_fixtures.py` 生成到本地 artifacts）。
