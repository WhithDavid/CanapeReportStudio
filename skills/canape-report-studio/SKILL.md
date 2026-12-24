---
name: canape-report-studio
description: 在 CanapeReportStudio 中通过 studio.cmd 查询 MF4、配置项目出图规则、批量原生导出 CANape 图片、验证和填充 Word 草稿。适用于截图与报告任务，不用于在线测量、标定写入或 Excel 填表。
---

以包含 studio.cmd 的开发版目录为工作目录。先运行 `.\studio.cmd info`。用户只要求解释、分析或预览时，不执行导出、确认或插图。需要参数细节才读项目根目录 CLI.md，优先看对应项目 JSON，不必加载源码或整份日志。

- 通道和起止时间未知：用 signals --filter、events --from/--to 和 analyze --signal 验证同一动作，不凭文件名推断角度。不跨车门借数。
- 车门示例 精度用 projects/door.json 的 accuracy，运行时间用 timing。其他项目按已确认规则复制 JSON；完整状态动作选 motion，指定时间段选 intervals。不要把不相关的工况强套到 车门示例。用 plan 建批次，保存返回的绝对 plan 路径；重试复用这个路径。
- 默认只取 JSON 摘要。用 status --issues --limit 5，必要时 --offset 翻页。任务编号从 1 开始，待核不执行。不为凑图改时间、挪用其他项目或手改进度。
- prepare 和未加 --execute 的 export 均离线。仅在用户要求实际出图、授权范围明确、工程已核对且确认 ASAP3 Active、测量停止后，先 export --ids 1 --execute（用真实可执行编号）。不模拟键鼠，不重启工程。超时、工程不符或状态不确定，停止并反馈，不循环重试。
- verify 检查文件与游标，不代表工况通过。按用户约定复核图片后才可 approve --ids ... --reviewed；不得为跳过复核而自动批准。insert 仅写新 DOCX 草稿。汇报完成数、待核/失败原因和输出位置，区分离线准备、模拟测试和实际导出。
