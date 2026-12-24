# AI-DatabaseQuery 手动验证操作手册（Docker Compose + 原生部署）

本手册用于在**软件交付环境仿真与兼容性验证平台（V3）**界面中，从零手工完成
`AI-DatabaseQuery 1.0.0` 的 Docker Compose 与原生脚本两种部署验证，覆盖：
新建任务 → 环境与交付文件导入 → 就绪检查 → 自动部署 → 应用访问 → 业务链路验证 →
重启可靠性与自动检查复跑 → 验收签验 → 生成报告 → 清理环境。

---

## 0. 准备与入口信息

| 项目 | 值 |
|---|---|
| 平台地址 | `http://127.0.0.1:18288/` |
| 登录账号 | `admin` / `123456` |
| 所在项目 | `V3交付验证`（项目 #1，`v3delivery`） |
| 执行节点 / 模板 | 节点 `lab-node-v3`；项目 1 模板 `ubuntu-22.04-kvm-2c4g`（2 vCPU / 4 GiB / 30 GiB，KVM，隔离网络） |
| 建议目标环境画像 | 已有快照 `#4 customer-a-jammy-01`（Ubuntu 22.04 / x86_64 / Docker 24.0.7） |
| 交付物业务端口 | `9999`（应用同时提供前端静态页面与 `/api`） |

本次已准备好的部署材料全部位于：

```text
d:\MyPersonalFile\MyStudyFile\AI\MyCode\SoftwareValidatePlatform\artifacts\v3\manual-materials\
├─ ai-databasequery-docker-1.0.0\      # Docker Compose 交付目录（5 个文件，约 1.0 GB）
│  ├─ compose.yaml                     # app（后端+前端静态）+ db（MySQL 8.0）
│  ├─ .env.example                     # 可选环境变量示例
│  ├─ mysql-init\01-demo-data.sql      # 初始化演示业务库 demo_sales 与只读账号
│  └─ images\
│     ├─ ai-dbquery-backend-1.0.0.tar  # 应用镜像归档（linux/amd64）
│     └─ mysql-8.0.tar                 # MySQL 镜像归档（linux/amd64）
├─ ai-databasequery-native-1.0.0\      # 原生离线交付目录（100 个文件，约 24 MB）
│  ├─ install.sh                       # 原生离线安装脚本（root 执行）
│  ├─ init_demo_db.py                  # 创建演示业务 SQLite 库
│  ├─ backend\                         # 后端源码
│  ├─ web\                             # 已构建前端静态资源
│  └─ wheels\                          # Python 3.10 离线依赖 wheel
├─ customer-jammy-docker.json          # 客户环境采集报告（如需就地导入）
└─ start_mock_llm.sh                   # Guest 内离线 Mock LLM 启动脚本（验证 NL2SQL 用）
```

> 说明：Guest 为**隔离网络**（不能访问外网大模型）。为完整验证「自然语言 → SQL → 图表 → AI 解读」，
> 手册使用 Guest 内临时 Mock LLM（兼容 OpenAI 协议）；真实部署时在应用「系统设置」改回 DeepSeek 或内网模型地址即可。

**操作顺序建议**：先完整跑完「一、Docker Compose 方式」，再跑「二、原生脚本方式」。
两种方式各新建一个验证任务即可；如遇到节点内存不足，先按「六、清理环境」删除上一个验证环境。

---

## 一、Docker Compose 方式手动验证

### 1. 登录并新建部署验证

1. 浏览器打开 `http://127.0.0.1:18288/`，输入 `admin` / `123456` 登录。
2. 顶部项目下拉选择 `V3交付验证`，确认工作台顶部显示「平台就绪状态：已就绪」（在线节点、已实测镜像、环境模板齐全）。
3. 在「验证工作台」点击 **新建部署验证**（页面地址类似 `/projects/1/validation/new?task=...`）。
4. 顶部「验证名称」填写：`AI-DatabaseQuery 1.0.0 Docker 手动验证`。
5. 不要勾选「诊断模式」。

### 2. 目标环境

在「1 目标环境」区域：

- 方式 A（推荐）：在「客户环境画像」下拉选择
  `#4 customer-a-jammy-01 · ...`（其事实为 Ubuntu 22.04 / x86_64 / Docker 24.0.7）。
- 方式 B：点击 **选择采集报告 JSON**，选择
  `artifacts\v3\manual-materials\customer-jammy-docker.json`，页面提示「已导入客户环境采集报告」后会自动选中。

### 3. 软件交付（上传 Docker 交付目录）

1. 在「2 软件交付」区域点击 **选择目录**，选择文件夹：
   `artifacts\v3\manual-materials\ai-databasequery-docker-1.0.0`
2. 检查出现的「待上传文件」列表，应包含 5 个文件，相对路径均以
   `ai-databasequery-docker-1.0.0/` 开头，类型/角色应类似：

   | 相对路径 | 类型（kind） | 角色（role） | 说明 |
   |---|---|---|---|
   | `ai-databasequery-docker-1.0.0/compose.yaml` | `compose` | `compose` | 保持默认 |
   | `ai-databasequery-docker-1.0.0/.env.example` | `binary`（或 `config`） | `env` | 可选；若目录选择未带入隐藏文件可跳过，Compose 已内置默认值 |
   | `ai-databasequery-docker-1.0.0/images/ai-dbquery-backend-1.0.0.tar` | `docker-archive` | `image` | **必须是 docker-archive** |
   | `ai-databasequery-docker-1.0.0/images/mysql-8.0.tar` | `docker-archive` | `image` | **必须是 docker-archive** |
   | `ai-databasequery-docker-1.0.0/mysql-init/01-demo-data.sql` | `binary`（可改 `config`） | `binary`（可改 `data`） | 保持或按备注调整均可 |

3. 在列表下方填写：
   - 产品名称：`AI-DatabaseQuery`
   - 版本名称：`1.0.0`
   - 交付包名称（可选）：`AI-DatabaseQuery 1.0.0 Docker 手动交付包`
4. 点击 **上传并解析所选文件**。两个镜像归档约 1 GB，请保持页面打开等待；全部行显示「已解析」且出现交付包面板（草稿）即完成。

### 4. 安装方式（Docker Compose）

1. 在「3 安装方式」点击卡片 **使用 Docker Compose**。
2. 检查表单：
   - **Compose 文件**：应自动选中 `ai-databasequery-docker-1.0.0/compose.yaml`。
   - **环境变量文件（可选）**：若已上传 `.env.example` 会自动选中；否则保持「不使用 .env 文件」即可。
   - **Compose 项目名（可选）**：建议填写 `aidbquery`（便于终端查看容器与核对步骤）。
3. 点击下方 **检查就绪状态**。
   - 若页面出现「建议入口：app (9999) · 端口 9999 /」，可点击 **采用** 将其设为声明的应用入口（可选；不采用也会从 Compose 端口自动生成入口）。
   - 采用后请再次点击 **检查就绪状态** 刷新。
4. 确认页面出现绿色提示「就绪：可以确认并开始部署验证」，且检查项通常包括：
   目标环境 `ready`、软件交付 `ready`、安装方式 `ready`、Docker 运行时 `ready`、兼容性规则 `needs_review`（确认时自动发布）、复现计划 `ready`、兼容性预检 `ready`、应用入口 `ready`、自动检查 `ready`。

### 5. 确认并等待自动部署

1. 在「4 就绪检查与确认」填写可选确认说明（如 `手工验证 Docker Compose 离线部署与业务链路`）。
2. 点击 **确认方案并开始部署验证**，页面自动进入验证工作区（`/projects/1/validation/<任务号>`）。
3. 等待后台推进（通常约 1–2 分钟）：
   - 顶部四个业务阶段：准备资料 → 创建验证环境 → 部署软件 → 验收结果；
   - 当前任务卡会从部署进度自动切换为 **开始业务验收**；
   - 可切到 **安装与日志** 标签查看技术阶段（`precheck→plan→sandbox→repro→deploy→checks→endpoints`）、部署步骤与「自动检查」。
4. 预期部署成功特征：
   - 业务阶段显示「部署软件」完成；
   - 「自动检查」里 `端口 9999 监听`、`HTTP 应用页面响应`、`Guest 磁盘余量` 等项目全部通过；
   - 后续在「应用访问」标签能看到 `:9999` 入口且探测结论为「可访问」。

### 6. 打开应用并完成业务链路

#### 6.1 打开应用

1. 切到工作区 **应用访问** 标签。
2. 在入口卡片（端口 `9999`）点击 **打开应用**。浏览器会打开新标签：
   `http://<随机令牌>.verify-apps.localhost:18290/`（独立站点域，每次打开会轮换旧地址）。
3. 确认看到 AI DatabaseQuery 界面：左侧菜单「查询工作台 / 数据源管理 / 查询历史 / 系统设置」。

#### 6.2 在 Guest 内启动离线 Mock LLM（用于 NL2SQL）

1. 回到平台工作区，切到 **文件** 标签，确认路径为 `/opt/vvp-app`（可点 **交付目录**）。
2. 点击 **上传文件到当前目录**，选择：
   `artifacts\v3\manual-materials\start_mock_llm.sh`
3. 切到 **终端** 标签，在 Guest PTY 中执行：

   ```bash
   bash /opt/vvp-app/start_mock_llm.sh
   ```

   脚本会在后台启动 Mock LLM 并输出一行，例如：

   ```text
   LLM_BASE_URL=http://172.18.0.1:18081/v1
   API Key 填 mock-key，模型名称填 mock-model。Mock LLM 已在 Guest 内后台运行。
   ```

   > 请记录实际的 `LLM_BASE_URL`（Docker 模式通常为容器到 Guest 的网关地址 `http://172.18.0.1:18081/v1`；
   > 原生模式通常为 `http://127.0.0.1:18081/v1`）。若后续重启了应用容器或服务但未重启 Guest，Mock LLM 仍在运行。

#### 6.3 应用内业务操作（在步骤 6.1 打开的标签页中）

1. **创建数据源**：左侧点击 **数据源管理** → 右上角 **添加数据源**，填写：
   - 名称：`演示销售库`
   - 数据库类型：`MySQL`
   - 主机：`db`
   - 端口：`3306`
   - 用户名：`readonly`
   - 密码：`readonly123`
   - 数据库名：`demo_sales`
   - 点击 **保存**；卡片出现后点击 **测试连接**，应显示绿色 `连接成功`。
2. **配置 LLM 地址**：左侧点击 **系统设置**：
   - API Base URL：填入步骤 6.2 输出的 `LLM_BASE_URL`（如 `http://172.18.0.1:18081/v1`）
   - API Key：`mock-key`
   - 模型名称：`mock-model`
   - 点击 **保存设置**，等待出现 `已保存`。
3. **自然语言查询**：左侧点击 **查询工作台**：
   - 左上数据源下拉应已选中 `演示销售库`，左侧「表结构」应显示 `customers`、`sales_orders`（可点击展开字段）。
   - 在输入框输入：`各区域销售额排名`
   - 点击 **发送**。
   - 预期结果：
     - 出现「生成的 SQL」区域，SQL 为
       `SELECT region, SUM(amount) AS total_amount FROM sales_orders GROUP BY region ORDER BY total_amount DESC`；
     - 结果区显示 `4 行`，默认展示饼图；
     - 右侧出现 **AI 分析** 面板，显示 `各区域销售额中，华北与华东领先，西南占比最低；…`；
     - 点击结果区 **表格** 标签，可看到 华北 / 华东 / 华南 / 西南 四行及金额。
4. **导出 CSV**：在结果区点击 **导出** → **导出为 CSV**，浏览器下载 CSV 文件；用表格或文本打开确认中文地区与金额正常。
5. **刷新验证持久化**：按 `F5` 刷新应用页面，再点击左侧 **查询历史**：
   - 能看到刚才「各区域销售额排名」的记录，点击该记录可展开查看 SQL 与 AI 分析；
   - 返回「数据源管理」仍能看到 `演示销售库`。

### 7. 可靠性核对（重启 + 重新执行检查）

1. 切到工作区 **终端** 标签，确认并重启应用容器（容器名以实际 `docker ps` 为准，通常是 `aidbquery-app-1`）：

   ```bash
   sudo docker ps --format '{{.Names}}  {{.Status}}'
   sudo docker restart aidbquery-app-1
   sleep 5
   curl -s http://127.0.0.1:9999/health
   ```

   预期看到应用容器与数据库容器均为 `running / healthy`，健康检查返回 `{"status":"ok"}`。

2. 回到已打开的应用标签，按 `F5` 刷新并进入「查询历史」，确认数据源与查询历史仍然存在（验证 MySQL 数据卷与系统库持久化）。
   注意：应用「系统设置」的 LLM 地址保存在进程内存中，重启后如继续测 NL2SQL，需要重新在「系统设置」填一次 `LLM_BASE_URL` 并保存。
3. 回到平台工作区，在 **安装与日志** 或 **验收** 标签点击 **重新执行检查（不重装）**，等待自动检查再次全部通过（通常数秒）。

### 8. 验收签验与生成报告

1. 切到 **验收** 标签，在「业务验收」面板逐项提交（每次选择一项 → 实测结论选 **通过** → 可选填写实测备注 → 点击 **保存记录**）：

   | 验收项（Docker 方式） | 建议备注示例 |
   |---|---|
   | AI Database Query 业务入口可用 | 通过平台站点域打开应用，完成数据源创建/测试连接、NL2SQL 查询、图表与 AI 分析。 |
   | Compose 服务容器运行正常 | `docker ps` 显示应用与数据库容器均 running/healthy，重启次数 0。 |
   | 业务写入与刷新读回 | 查询记录写入系统库，刷新页面与重启应用后仍能在查询历史读回；CSV 导出正常。 |
   | 环境差异与部署证据核对 | 自动检查全部通过；复现结论为 DEGRADED（客户 Docker 24.0.7 与 Guest 离线安装 27.5.1 差异），无未处理阻断。 |

2. 4 项必测全部显示「通过」后，点击 **提交签验**，在弹窗中确认 **提交签验**。
3. 切到 **证据与报告** 标签，点击 **生成报告（真实内容）**；报告列表新增一条记录，结论通常为 **有条件通过（CONDITIONAL）**（由环境复现差异 DEGRADED 引起，属于如实记录，不是部署失败）。
4. 点击该行 **下载 HTML** 保存报告归档。

---

## 二、原生脚本方式手动验证

原生方式与 Docker 流程结构相同，以下只列出不同步骤与填写值。

### 1. 新建任务与环境

1. 回到「验证工作台」，点击 **新建部署验证**。
2. 验证名称填写：`AI-DatabaseQuery 1.0.0 原生手动验证`。
3. 目标环境同样选择 `#4 customer-a-jammy-01`（或导入 `customer-jammy-docker.json`）。

### 2. 软件交付（上传原生交付目录）

1. 点击 **选择目录**，选择文件夹：
   `artifacts\v3\manual-materials\ai-databasequery-native-1.0.0`
2. 待上传列表会出现 100 个文件（路径均以 `ai-databasequery-native-1.0.0/` 开头），自动推断大致为：
   - `install.sh`、`init_demo_db.py`、`backend/**/*.py`：类型 `script`、角色 `script`；
   - `wheels/*.whl`：类型 `binary`、角色 `binary`（上传后分析状态可能是 `ANALYZED_WITH_WARNINGS`，属正常）；
   - `web/index.html`、`web/assets/*`：类型 `config`、角色 `config`；
   - `backend/.env.example` 如被带入：角色 `env`（原生安装脚本不依赖它，保留或移除均可）。
3. 填写产品名称 `AI-DatabaseQuery`、版本名称 `1.0.0`，点击 **上传并解析所选文件**，等待 100 个文件全部「已解析」并出现交付包面板（约数十秒）。

### 3. 安装方式（运行安装脚本）

1. 在「3 安装方式」点击卡片 **运行安装脚本 / 命令**，保持子页签 **运行安装脚本**。
2. 检查/填写以下表单：
   - **安装脚本文件**：应自动选中 `ai-databasequery-native-1.0.0/install.sh`（若未选中请手动选择）。
   - **解释器**：`bash`
   - **参数（可选）**：留空
   - **相对工作目录（可选）**：留空即可（脚本按自身所在目录定位交付文件，不依赖工作目录）
   - **执行身份**：**必须选择 `root`**（脚本会安装 systemd 服务并解压离线依赖）
   - **超时（秒）**：保持 `1800`（或改为 `900`）
   - **systemd 服务名（可选）**：填写 `ai-dbquery.service`
3. **添加应用入口**（原生脚本模式不会自动出现端口建议）：
   - 在「应用入口（部署后自动探测与打开）」点击 **添加入口**；
   - 入口名称：`AI Database Query`；入口端口：`9999`；协议：`http`；入口路径：`/`。
4. 点击 **检查就绪状态**，确认绿色「就绪：可以确认并开始部署验证」：
   - 安装方式应显示「运行安装脚本 ai-databasequery-native-1.0.0/install.sh」；
   - 应用入口为 `AI Database Query → 127.0.0.1:9999/`；
   - 自动检查通常包含：端口 9999 监听、HTTP 首页响应、系统服务 `ai-dbquery.service`、Guest 磁盘余量。
5. 填写可选确认说明，点击 **确认方案并开始部署验证**，等待后台完成（通常约 1–2 分钟）。
   - 安装脚本在 Guest 内离线解压 wheel、写入 `/opt/ai-dbquery`、创建系统用户 `aidbquery`、初始化 SQLite 系统库 `/var/lib/ai-dbquery/app.db` 与演示业务库 `/var/lib/ai-dbquery/demo_sales.db`、注册并启动 systemd 服务 `ai-dbquery.service`。

### 4. 打开应用与业务链路

1. 工作区 **应用访问** → 点击 **打开应用** 打开站点域地址。
2. 启动离线 Mock LLM：
   - **文件** 标签 → `/opt/vvp-app` → **上传文件到当前目录** → 选择
     `artifacts\v3\manual-materials\start_mock_llm.sh`；
   - **终端** 标签执行 `bash /opt/vvp-app/start_mock_llm.sh`，记录输出的 `LLM_BASE_URL`
     （原生模式下应为 `http://127.0.0.1:18081/v1`）。
3. 在应用标签中：
   - **数据源管理** → **添加数据源**：
     - 名称：`演示销售库`
     - 数据库类型：`SQLite`
     - 文件路径：`/var/lib/ai-dbquery/demo_sales.db`
     - 点击 **保存**，再点 **测试连接**，应显示 `连接成功`。
   - **系统设置**：API Base URL 填步骤 2 输出的 `LLM_BASE_URL`（`http://127.0.0.1:18081/v1`），
     API Key 填 `mock-key`，模型名称填 `mock-model`，点击 **保存设置**。
   - **查询工作台**：确认左侧表结构包含 `sales_orders` / `customers`；输入 `各区域销售额排名` 点击 **发送**；
     预期同样出现生成的 SQL、`4 行` 结果、饼图、右侧 AI 分析与表格视图。
   - **导出 → 导出为 CSV** 下载并核对中文与数据；刷新页面后 **查询历史** 仍可读回该记录。

### 5. 可靠性核对与自动检查复跑

1. 在工作区 **终端** 执行：

   ```bash
   systemctl is-active ai-dbquery.service
   systemctl is-enabled ai-dbquery.service
   sudo systemctl restart ai-dbquery.service
   sleep 3
   curl -s http://127.0.0.1:9999/health
   ```

   预期分别为 `active`、`enabled`，重启后健康检查返回 `{"status":"ok"}`。
2. 刷新应用页面，确认「数据源管理」与「查询历史」数据仍在（SQLite 系统库持久化）。
   应用「系统设置」为进程内存配置，服务重启后如需继续 NL2SQL，需重新保存一次 `LLM_BASE_URL`。
3. 回到平台工作区，点击 **重新执行检查（不重装）**，确认自动检查全部通过
   （端口 9999、`/health` 或首页 HTTP、`ai-dbquery.service` 为 active、Guest 磁盘余量）。

### 6. 验收签验与报告

1. 工作区 **验收** 标签逐项选择「通过」并 **保存记录**（原生方式清单包含以下 4 项必测）：

   | 验收项（原生方式） | 建议备注示例 |
   |---|---|
   | AI Database Query 业务入口可用 | 通过平台站点域打开应用，完成 SQLite 数据源创建/测试连接、NL2SQL 查询、图表与 AI 分析。 |
   | 安装与启动步骤成功 | `install.sh` 以 root 退出码 0；`ai-dbquery.service` 为 active 且 enabled。 |
   | 业务写入与刷新读回 | 查询记录刷新后可读回；重启服务后数据源与历史仍存在且连接测试成功；CSV 导出正常。 |
   | 环境差异与部署证据核对 | 阶段全部 SUCCEEDED，自动检查全部通过；复现结论为 DEGRADED（已记录环境差异），无阻断。 |

2. 4 项全部保存后点击 **提交签验** 并确认。
3. **证据与报告** → **生成报告（真实内容）** → 下载 HTML。结论同样预期为 **有条件通过（CONDITIONAL）**。

---

## 三、完成后清理环境（建议）

1. 在工作区 **应用访问** 标签对每个入口点击 **撤销访问**（旧访问地址立即失效）。
2. 打开左侧导航 **高级工具 → 沙箱与终端**，找到本次任务对应的运行中沙箱，点击 **删除**（确认销毁）。
   - 也可在工作区「概览 → 高级详情 → 沙箱 #（高级）」进入详情页执行停止/删除。
3. 等待沙箱状态变为「已删除」；如连续做第二种方式，确认上一沙箱已删除可避免节点内存紧张（节点内存上限 8 GiB）。

---

## 四、常见问题与处理

| 现象 | 原因与处理 |
|---|---|
| 上传目录后队列少 `.env.example` | 浏览器目录选择可能未包含点文件；Docker 方式可直接把「环境变量文件」留空（Compose 已有默认值），或点 **选择文件** 单独添加上传并将相对路径改为 `ai-databasequery-docker-1.0.0/.env.example`、角色选 `env`。 |
| 就绪检查提示缺少应用端口/入口 | 原生脚本模式需要手动声明入口：**添加入口** → 端口 `9999`、协议 `http`、路径 `/`；Docker 方式可先检查就绪，再点建议入口的 **采用**。 |
| 原生部署步骤失败并提示需要 root | 安装方式中「执行身份」需选择 `root`，重新检查就绪并确认新任务（或对失败工单修复后重建新尝试）。 |
| 应用内查询提示 `Connection error.` | 「系统设置」的 API Base URL 不可达：确认已在 Guest 内运行 `bash /opt/vvp-app/start_mock_llm.sh` 并使用了脚本输出的地址；Docker 方式不要填 `127.0.0.1`（容器内会指向自身），应使用脚本输出的 `http://<网关IP>:18081/v1`。 |
| 重启应用服务后 NL2SQL 报错 | 应用设置保存在进程内存，服务重启后 `LLM_BASE_URL` 恢复默认；在「系统设置」重新填写并保存即可（数据源与查询历史不受影响）。 |
| 应用页面 403 / 502 | 旧访问地址失效或入口未就绪：回到工作区刷新后重新点击 **打开应用**；若仍失败，到「应用访问 → 探测详情」查看分层原因（未监听端口/仅监听本地/网关异常等）。 |
| 创建沙箱失败 `CAPACITY_EXCEEDED` 或内存不足 | 节点同时最多承载 8 GiB 内存（当前模板每个 4 GiB）；先按「三、完成后清理环境」删除不需要的沙箱再重试。 |
| 报告结论是「有条件通过 CONDITIONAL」 | 目标画像记录的 Docker 版本为 24.0.7，Guest 离线安装 Docker 为 27.5.1，平台如实标记「存在复现差异」；只要阶段、自动检查与验收全部通过即属正常结果。 |
| 上传中断或关闭页面 | 上传支持分片续传：重新登录并打开同一验证草稿，重新选择相同目录/文件会自动续传已完成分片；确认方案后关闭页面不影响后台部署。 |

---

## 五、附：界面关键按钮速查

- 新建流程：`新建部署验证` → `选择采集报告 JSON`（或选已有画像）→ `选择目录` → `上传并解析所选文件` → 选择安装方式 → `检查就绪状态` → `确认方案并开始部署验证`。
- 工作区标签：`概览`、`安装与日志`、`终端`、`文件`、`应用访问`、`验收`、`证据与报告`。
- 应用访问：`打开应用`、`复制地址`、`重新探测`、`撤销访问`、`探测详情`。
- 验收与报告：`保存记录` → `提交签验` → `生成报告（真实内容）` → `下载 HTML`。
- 可靠性：`重新执行检查（不重装）`；清理：`高级工具 → 沙箱与终端 → 删除`。
