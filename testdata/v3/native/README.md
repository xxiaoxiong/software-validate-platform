# 原生安装交付样例

自有工程样例（非公司真实产品）：

- `install.sh`：校验 python3、复制 `app/app.py` 与 `config/app.yaml` 到 `/opt/vvp-native-app`、创建系统账号与数据目录 `/var/lib/vvp-native-demo`、写入并启动 systemd 服务 `vvp-native-demo.service`，随后在 Guest 内真实探测健康接口。
- `app/app.py`：Python 标准库服务，提供登录 / 会话 Cookie / 记录新增与查询（SQLite 持久化），监听 8081。
- `start.sh`：排障或手工模式手动启动脚本。
- 测试账号：`demo` / `Demo@12345`。
