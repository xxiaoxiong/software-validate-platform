# 支持矩阵 · 2026-12-16

以下均为授权实验范围。PASS 描述具体场景，客户产品结论为 INCOMPLETE。

|宿主 / 后端|系统与任务|判定与证据|
|---|---|---|
|Windows 11 / WSL2 x86_64 / Docker Desktop|专用控制面、KVM 执行节点、节点重启|PASS，local-20261215、p0-06-isolation。限开发环境|
|x86_64 KVM|Ubuntu 22.04.5 amd64，v2/v3、SSH、采集、原生与 Docker Compose 样例|PASS，p0-02-kvm-v3、p0-03-kvm-v2、p5-deployment|
|x86_64 KVM|Ubuntu 24.04.5 amd64 初始化、SSH|PASS，p0-08-ubuntu2404。未验全部业务适配器|
|x86_64 KVM 中独立离线节点 / QEMU TCG|Ubuntu 22.04.5 arm64、AAVMF、采集、原生、HTTP、预览、重置|功能 PASS，复现 DEGRADED，p0-04-arm64-tcg、p4-tcg-lifecycle。未测 ARM Docker、性能、外设|
|同一 Jammy 镜像 / 容器画像|关键项复核|同镜像 VERIFIED，Ubuntu 容器近似 DEGRADED，Debian 12 对 Ubuntu 为 BLOCKED，p4-07-gate|
|AMD64 制品 → ARM64 目标|架构约束与缺失事实|阻断 / 未验证，p8-acceptance。禁止隐式改用模拟|
|干净 KVM amd64 / Ubuntu 22.04.5、24.04.5|Linux 控制面离线安装、浏览器、恢复、端口变更、重启|各 28/28，at14-clean-guest、at14-ubuntu2404。未在这些 Guest 内证明可继续嵌套 KVM|
|物理 Linux、ARM KVM、国产 CPU/OS、RPM 主机、真实客户内核|安装、兼容性、性能|无授权目标实测，不能声明支持|

工作台实测 Chrome，未覆盖其他浏览器。Docker 27.5.1、Compose 2.32.4 为样例路径。新服务器先按 [部署指南](DEPLOY.md) 核验架构、硬件虚拟化、镜像来源、网络、资源和备份恢复能力，再进行同版本重放。未实测的特性须保持未知，禁止将诊断结果外推为硬件认证。
