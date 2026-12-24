# Docker 多服务交付样例

用于平台 V3 真实离线部署闭环的自有工程样例（非公司真实产品）：

- `web`：nginx 静态前端 + `/api` 同源反向代理，发布端口 8080。
- `api`：Python 标准库 HTTP 服务 + psycopg，会话与记录存储使用 PostgreSQL。
- `db`：postgres:16-alpine，仅 Compose 私网 `backend` 可达，不发布宿主端口。

## 账号与验证

- 测试账号：`demo` / `Demo@12345`
- 页面：`http://<验证环境>:8080/`，登录 → 登记记录 → 刷新读回 → 注销。
- 健康接口：`/api/health`（由 API 校验数据库连接）。

## 交付文件

参考 `scripts/v3/build_fixtures.py` 将本目录的镜像归档构建到本地授权产物目录（不提交 Git 大文件）。
Compose 镜像：`demo/api:2.1`（本地构建）、`nginx:1.27-alpine`、`postgres:16-alpine`。
