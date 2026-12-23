# 失败安装样例

- `fail-exit.sh`：输出缺依赖诊断并以退出码 42 失败，用于验证部署失败步骤、脱敏日志、精确退出码与现场保留（E15）。
- `fail-timeout.sh`：阻塞 30 秒，用于通过 `timeout_seconds` 触发超时失败（E15）。
- `slow-start.sh`：启动 systemd 服务后延迟 8 秒才监听 8081，用于验证健康等待（就绪总时限/间隔退避）与观察窗口复查（E16）。
- `port-conflict.sh`：先在 Guest 内占用 8081，再启动第二个监听进程触发真实 `Address already in use` 失败（E15 端口冲突）。
- `missing-config.sh`：安装脚本读取交付包内 `config/app.yaml`，但本样例包未提供该文件，触发真实配置缺失失败（E15）。
