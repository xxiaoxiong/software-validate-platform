# fixtures/v3 工程样例

均为本项目自有的工程样例（非公司真实产品/客户数据），用于真实 KVM 垂直切片验证：

- `docker/`：三服务 B/S 系统（nginx 静态前端 + Python/psycopg API + PostgreSQL 16 私网数据库），真实 Cookie 登录、会话、记录写入与持久化。`scripts/v3/build_fixtures.py` 将其与 `nginx:1.27-alpine`、`postgres:16-alpine`、`demo/api:2.1` 打成交付集合到本地 `artifacts/v3/fixtures/delivery-v2.1`（11 文件，约 0.57 GiB，不入库）。
- `native/`：`install.sh` + systemd + Python/SQLite 的原生安装样例（端口 8081），同样由构建脚本复制到 `artifacts/v3/fixtures/delivery-native-v1.0`（5 文件，约 14 KB）。
- `environment/customer-a-ubuntu2204-docker.json`：客户环境样例报告。由平台采集器从本机真实 Ubuntu 22.04 模板 Guest 采集的原始报告，按“客户目标 Ubuntu 22.04 + Docker 24.0.7”建模 `report_id`/匿名别名/`container.docker.*` 期望事实；用于触发真实环境差异/复现门禁，不作为公司真实客户材料。
- 测试账号（样例应用）：`demo` / `Demo@12345`。样例仅用于本地验证，不应暴露到公网。
