# V3 任务书（单一历史原文索引指针）

> 本文件是合并去重后的短索引指针，不再重复保存 V3 任务书全文；不是现行产品规范。

## 权威原文位置

- **V3 任务书唯一权威历史原文**：[docs/v3/TASKBOOK.md](v3/TASKBOOK.md)。
- 现行产品、架构、契约与 V4 规格的唯一入口：[`specs/`](../specs/)（[产品规格](../specs/product.md)、[架构与信任边界](../specs/architecture.md)、[V4 规格](../specs/features/V4/spec.md)）。

## 去重证据与历史可追溯性

- 合并前，本路径与 `docs/v3/TASKBOOK.md` 内容字节完全相同：均为 **86,170 字节**，Git blob SHA-1 均为 `bb8f5eb22f700735053b3cbbad51b9302c58661a`，文件 SHA-256 均为 `0ea5b00aa687d9b5d456c89cef49d9e030ea21741fa230313d0dd5f5af3d56a8`。
- 按 [ADR-0005 代码治理与兼容性决策](../specs/adr/ADR-0005-code-governance-and-compatibility.md)（CG08/F16），保留 `docs/v3/TASKBOOK.md` 原全文一字不改，本路径改为指针文件而不物理删除，确保已发表的外部 URL 或深链打开本路径时仍能导航到唯一原文。
- 治理前完整原文仍原样保存在 Git 提交 `a52c8e3c3567e57162e3ad19d47e7aa50b040d5b` 及之后的历史提交中，可随时用 `git show a52c8e3c3567e57162e3ad19d47e7aa50b040d5b:docs/v3/TASKBOOK.md` 读取核对。
- V3 历史结果真实性说明：V3 交付报告中 E01–E30 为 26 PASS / 4 BLOCKED，历史 BLOCKED 项未被改写；现行 V4.1 验收状态以 `specs/features/V4/` 下当前任务与验收记录为准。

## 治理记录索引

- 比较证据、替代路径、六类复核结论：[`specs/governance/code-inventory.csv`](../specs/governance/code-inventory.csv) 中本路径对应行。
- 人类可读治理摘要：[`specs/governance/code-inventory-summary.md`](../specs/governance/code-inventory-summary.md)。
