# 核心技术验证 · 2026-12-15

本轮以 7d795201 为起点，在用户授权的 Windows 11 开发机执行。路径相对 artifacts/test-evidence。时间使用本机 UTC+8，Guest 日志可为 UTC。不同轮次的沙箱编号、耗时不能合并成一条记录。

## 环境与执行路径

Intel Core Ultra 7 265K，20 逻辑处理器。WSL2 x86_64 Linux 6.18.33.2，约 23 GiB 可用总内存，初查 D 盘约 250 GB 空余。Docker Desktop Engine 28.3.2，Compose 2.39.1。专用 vvp-lab 使用独立 cgroup、内部网络、12 CPU 和 15 GiB 限制，libvirt 8.0.0、QEMU 6.2。/dev/kvm API 12，实际 KVM_CREATE_VM 与 domain 启动成功。控制面用 vvplocal 项目。未修改 Windows 防火墙。容器特权限实验使用。

|证据目录|实际运行|观察|
|---|---|---|
|p0-02-kvm-v3|Ubuntu 22.04.5 amd64，5.15.0-208-generic，cloud-init 26.1|SSH 约 31 s，总计 44 s，20 GiB 虚盘初始增量约 6.14 MiB|
|p0-03-kvm-v2|相同镜像，降低 CPU 能力|SSH 约 31 s，总计 45 s，增量约 6.51 MiB|
|p0-08-ubuntu2404|Ubuntu 24.04.5 amd64，6.8.0-155-generic，cloud-init 26.2|约 42 s，增量约 18.4 MiB。不能从版本号推断初始化耗时|
|p0-04-arm64-tcg|无外网 KVM 外层，内部限额节点，AAVMF_CODE.fd 与独立变量盘，virt-6.2、cortex-a72，2 核 2 GiB|创建 54 s，Ubuntu 22.04.5 ARM64 内核 5.15.0-208-generic，SSH、dpkg -i、HTTP 200、采集 91 项、销毁。详见 domain.xml、guest.txt、test.log、isolation.txt|
|p0-06-isolation、p7-01-security|两台隔离 Guest，预览与授权测试服务|默认访问超时，仅授权指定 /32 与 18080 后 POST 200、写入计数 1。拒绝同伴、管理端口与已撤销预览|
|p5-deployment、p8-at08-fresh-guest|独立 KVM 内分别离线启动 nginx Compose、原生 Python/SQLite systemd 服务|端口、HTTP、进程/容器、预览可用。浏览器写入后刷新仍为 1|

### CPU 结论

v3 AVX2 可见且可执行。v2 隐藏 AVX2，子进程实际触发非法指令。AES、BMI2 在 v2 隐藏后仍可执行，说明 CPUID 隐藏不足以证明某指令必然失败。报告分别保留暴露与执行结果。ARM 依据 HWCAP、架构对应的探针与反汇编，不能用 x86 基线判定。TCG 只给诊断证据，无法证明目标 CPU 的性能、时序和硬件兼容性。

### 平台实测耗时

按各自记录中的 started_at 和 finished_at 计算。p5-deployment 的 docker-ok-run 使用 20.31 s，native-after-fix-run 使用 6.78 s。p4-tcg-lifecycle 的 job-1 创建耗时 178.31 s，job-2 部署耗时 31.23 s，含配方就绪检查。与前面的直接启动计时边界不同。完整外层准备与清理见 timeline.log。

### 容量判断

p7-04-concurrency 的 1/2/4 台 KVM 批次耗时 32.3/36.2/42.3 秒，采样内存 965.8/1890.3/3699.7 MiB，采样值不代表峰值。8 vCPU 与 8192 MiB 配额下第五台 2 核 2 GiB 被拒绝。TCG 单任务运行，外层验证用 4 核 6 GiB，禁止据此扩推跨架构并发。

试点 24–32 逻辑核心、128 GiB、2 TB NVMe 适合作为待压测起点。按预留 8 核、32 GiB，每 Guest 4 核 8 GiB 且 CPU 不超配，CPU 限制为 4–6 台，内存限制 12 台。若每台虚盘 60 GiB、另存 5 GiB 包及 10 GiB 解包副本，6 台预算 450 GiB，另留镜像、日志、快照、备份与空闲水位。上述包大小是规划假设。缺真实产品峰值和持续写入数据，生产限额须重新测定。
