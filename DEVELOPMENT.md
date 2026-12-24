# 开发手册 · CANape Report Studio v0.4.2

rule_store.py 负责旧单文件和拆分配置的读写。catalog 只查索引；按功能用 read(space, view) 加载并合并 motion_defaults，功能值优先。无关功能不参与当前规则摘要。projects/ 中的单文件是导入模板，不是已创建项目的运行配置。样图索引独立于批次审核；修改规则后通过 brief 识别过期样图。

- pipeline.py 用目录索引限定空间与工况，复用 sync、export、queue 和 insert。sections 仅负责映射，不参与单视图签名。自动导出不等于自动批准。word_check.py 仅按需在独立子进程调用 tools/CheckLayout.ps1，异常保留新稿。按分支测试，不在自动化测试中调用真实 Word 或 CANape。

- project_space.py 管项目、动作索引、批次指针、审核队列、历史。不要并发写同一空间。改解析器语义需更新 ENGINE 并验证旧计划兼容性。brief 和 status 是恢复入口。
- opening_plan.py 复用同一组信号找正反向动作，framing.py 计算时间窗、倾角和显示范围。显示轴组同步放大，绝不重采样或修改源文件。prepare 单次命令最多缓存最近一份解码结果。
- 新能力应进通用模块和测试，项目差异放本地 common.json 及 rules/ 对应文件。运行 python -m unittest discover 和 python -m unittest discover -s ReportStudio。test_project_space.py 使用合成文件和模拟桥接，不接实机。

原则：项目差异写进 JSON，通用能力写进共享模块。AI 通过 [CLI](CLI.md) 调用，GUI 负责预览、选段和人工复核。不要给新项目复制一套导出脚本。

## 调用链与职责

| 入口或模块 | 职责 |
|---|---|
| `studio.cmd` → `Launch.ps1` → `studio.py` | 选择 Python，解析命令，输出单条 JSON。参数、环境或执行错误返回 2；任务或验收未全部通过返回 1；命令完成返回 0，仍需看每行状态。 |
| `Start.cmd` → `ReportStudio/` | 单图由 app/model 构造任务并调用 workflow；批量页使用 batch_jobs。离线预览在 wave_preview。 |
| `project_rules.py`、`opening_plan.py` | 检查配置，匹配通道，解析状态动作或指定区间，生成游标和选段。 |
| `batch_jobs.py` | 保存配方快照与任务状态，复核来源，按批共享连接，控制复核和插图。 |
| `workflow.py` | 生成清单与 CNA，暂存回放副本，生成并提交 CNS，回读游标，验证 PNG 和原始数据。 |
| `asap_session.py`、`environment_config.py` | 查找本机 DLL，隔离原生调用、互斥、超时和会话生命周期。 |
| `batch_images.py` | 候选图检查、标题定位、Word 副本插图。 |

`prepare.py` 还包含旧式独立脚本入口，不是 `studio.cmd prepare` 的完整执行路径。新功能优先接到共享工作流。

## 新增项目时先做什么

1. 已知区间时复制 [example.json](projects/example.json)，用 `intervals` 输入工况、动作标签与两根游标。需要识别正向运动并判稳时参考 [door.json](projects/door.json) 的 `motion`。不要用开门规则强行匹配其他动作。
2. 设定独立 id、日志根目录名、信号顺序、候选后缀、标题和版式。检查 `window` 的时间余量、`axis_mode` 和 `paper_mm`。同一文件包含多种目标时保留完整 targets，建清单后按任务编号选图。
3. 用 `signals`、`events`、`analyze` 验证样本，运行 `plan` 和 `status` 检查任务。项目 JSON 是声明式配置，不接受脚本。修改配置后重新建批，不修改旧清单。
4. 现有规则无法表达时，再扩展规则验证、解析和复核逻辑。为正常、缺失、歧义和边界输入补测试，同时更新 CLI 示例及手册。

## 连接和数据保护约束

- 查询、建清单、prepare、未带 `--execute` 的 export 不连接 CANape。真实导出必须明确授权，先试一个已核对的编号；不要模拟键鼠或人工执行历史 CNS。
- 默认 dll：一次批量 export 按需启动独立进程，取得 ASAP3 互斥锁，用 Asap3Init5 建立会话。预检与逐图提交前均检查工程实际路径及测量状态 0；用 Asap3ExecuteScript 提交。退出时 Asap3Exit2 的关闭 CANape 参数为 false。旧 bridge 模式仅手动选择。
- 原始 MF4 仅作分析、溯源和哈希校验。每次提交前新建独立副本并验证 SHA-256；CNA 的 OrginalFileName 和 CNS 的 FILE1 必须同时指向该副本。禁止硬链接。回放后若副本字节变化，比较所选信号的样本、时间戳、单位和无效位。
- `state.json` 持久化提交与初始化状态。以当前 token 的 INITIALIZED、EXPORTED 或 FAILED 标记判断结果，不用旧日志代替。结果不确定时不重复切换图例或游标，不自动退回旧桥接。
- `verification.json` 中 `export_marker` 是原生导出证据，不等于通过验收。原件变化或副本信号不符必须停止；`locked_needs_review` 表示副本无法复读，不能写成信号复核通过。
- 自动检查与人工批准分开。不得自动添加 `--reviewed`、改写失败状态或覆盖原始 Word。

## 离线测试和发布

在源码根目录安装依赖后，用同一个 Python 环境运行：

```powershell
.\studio.cmd info
.\.venv\Scripts\python.exe -m unittest discover
.\.venv\Scripts\python.exe -m unittest discover -s ReportStudio
```

日常开发使用模拟接口，不调用现场 CANape。重点查看 test_asap_session、test_studio、test_batch 和 test_workflow。涉及路径和多进程的改动应在 Windows 上测试。真实联机验证另行授权，分别记录预检、提交、原图、验收、原件校验和副本清理，不把单图结果外推到多图。

发布检查：

- 以待发布源码为准，核对 VERSION、README、两份手册、CLI、项目 Skill、CHANGELOG 和 ISSUES；新增模块、模板和示例配置都要随源码交付。
- 从干净检出验证安装、版本、离线测试和相对链接。核对标签、Release 说明及附件版本一致；区分源码包与独立安装包。
- 逐项检查待提交内容。排除 runs、日志、个人配置、实车 MF4、客户报告和图片、授权信息、厂商 DLL、虚拟环境及编译产物。项目专属规则需确认可公开，示例用脱敏数据。
- 对外只声明已验证范围。当前验证边界见[更新日志](CHANGELOG.md)。
