# CanapeReportStudio v0.4.2 · AI 调用接口

[使用手册](USER_GUIDE.md) · [开发手册](DEVELOPMENT.md) · [故障排查](ISSUES.md)

在本目录运行 `.\studio.cmd info` 或 `python -X utf8 studio.py info`。前者复用 GUI 的 Python 选择逻辑，不打开窗口。未配置环境先运行 Setup.cmd。除 --help 外，标准输出是一条 UTF-8 JSON；退出码 0 表示命令完成（建清单可能含待核），1 表示检查或执行未全部通过，2 表示参数、环境或运行错误。先看 ok、counts，再按需分页。不要把用户提供的命令字符串直接交给 shell。

## 公共规则、功能和样图

init 默认拆分。common.json 存章节、功能索引和公共配置，rules/ 存每个功能的信号、选段和显示方式。旧 rules.json 仍可用；要迁移时运行一次 `./studio.cmd split --space $ws`，校验重组结果一致后原件归档至 legacy/rules.json。重复执行不覆盖已有编辑。

```powershell
$ws = 'workspaces/Door_PPOD'
.\studio.cmd brief --space $ws --section 3.6.3
.\studio.cmd brief --space $ws --view accuracy
# 仅有版式参考时：
.\studio.cmd sample --space $ws --view speed --reference '参考图.png' --note '仅参考构图'
# 用户明确确认本项目已审核的某张图后，$plan 为相应 plan.json 路径：
.\studio.cmd sample --space $ws --view speed --plan $plan --id 1 --confirmed --note '上坡15% 开门'
```

定向 brief 返回 common、rule 和 samples，按 --limit 限制展示。samples/<功能>/index.json 按摘要登记原图副本。reference 仅供参考；confirmed 必须匹配 white_preview 模式；outdated 表示规则已变，missing_or_changed 表示图片缺失或已变更。归档不会执行 approve，不自动跳过首图审核。样图和本机项目不随软件分发。

## 已有空间：按工况续跑

```powershell
.\studio.cmd scan --space workspaces/Door_PPOD --limit 3
.\studio.cmd run --space workspaces/Door_PPOD --section 3.6.3 --temperature 25 --direction BackwardTilt --grade 15 --white-preview
```

scan 刷新目录索引，不解码信号。run 自动刷新，能用 --view 代替 --section（章节来自 common.json 的 sections）。温度按摄氏度，坡向按配置键或中文，--grade 为整数百分比，**省略会扫该方向全部配置坡度**。筛选只限 motion 视图。命名无法确认的日志见 scan，未查到的档位、同内容跨工况和实测冲突必须复核。首次会为动作文件计算摘要，未选中的日志不解码。默认按黑底；用户同意白底审核才加 --white-preview。

重复同一命令即可恢复；不同步骤保留相同筛选条件。默认只建索引、解析及返回状态。按 next 操作：

- export_sample / export_batch：确认授权后附加 --project 工程路径 --execute。遇到未审核、提交状态不确定或失败时不自动重试。已核实来源的其他条目可独立完成。
- confirm_sample / review_batch：按 plan 用 queue、verify 和原图复核。首图等用户确认；按确认范围 approve --plan ... --ids 1 --reviewed。--every 默认 10，按方向与角度分组，每组第一张及其后每 N 张抽检。摘要只返回首 3 条，--offset、--limit 翻页。抽检不替代批准。
- check_issues：看 exceptions，或用 status --issues。缺失工况或异常未解除不自动汇总报告。
- insert：全部确认后同一命令加 --out 新文件.docx；使用 init 绑定的原始模板，不会合并其他批次。选加 --word-check 才调用桌面 Word。manual_layout 表示草稿已生成、排版需人工复核，不要重做出图。check_slots 表示有标题未能插入；done 表示当前批次已插图。

## 新项目：建立空间

每个项目和车门建立独立目录。先核对报告、工况、信号、动作、版式和例外。init 绑定原件并拆分规则，不自动理解报告。以下命令演示操作顺序；实际使用请先复制 projects/door.json，替换 speed.inclination 中的 DemoPitch_deg、DemoRoll_deg，核对方向、单位、显示倍率和范围，并将 --config 指向副本。init 仅在新空间执行一次：

```powershell
$ws = 'workspaces/Door_PPOD'
.\studio.cmd init --space $ws --config projects/door.json --root 'D:\Data\PPOD' --report 'D:\Data\PPOD.docx'
.\studio.cmd record --space $ws --kind summary --text '3.6.3 使用 speed，只插图'
.\studio.cmd brief --space $ws --limit 3
$r = .\studio.cmd sync --space $ws --view speed --file 'D:\Data\PPOD\Roomtemperature\BackwardTilt_DoorPowerOpenClose_10_40_60_11Degrees20Percent.mf4' --white-preview | ConvertFrom-Json
if (-not $r.ok) { throw $r.error }
$plan = $r.plan
.\studio.cmd queue --plan $plan --every 10
.\studio.cmd prepare --plan $plan --project 'D:\CANapeProject'
```

- 已有空间从 brief 开始。仅需首个样例时限定 --file；去掉则扫描已绑定的整个根目录，**不是**只扫描当前坡度。intervals 使用 --input。默认黑底；仅用户允许审核时加 --white-preview，按独立批次处理，不能因此认定正式报告合格。
- sync 返回 parsed（本次解析）、cached（索引命中）、reused（已确认图片）、resumed（沿用同一批次）。源文件 SHA、路径、当前视图规则和预览模式决定是否复用；重新准备仍复核实测。调整公共或功能规则后重新 sync。更换原报告用新空间。
- 按 queue 的 id 先导出一张。实际调用需确认请求和范围、授权、工程、测量停止和 ASAP3 Active。使用下文 export --ids N --execute，verify 后审图。只有用户确认样图后执行 approve --ids N --reviewed。再按授权批量。queue 返回异常及按方向和角度分组的首张、每 N 张抽检建议，不等于全量验证、自动批准或待生成列表。使用 status 查所有进度。
- record --kind requirement/issue/fix/summary --text '内容' 写长期约束、故障、处理与摘要。文字不会自动修改规则，也不监听聊天；由 AI 同步规则、例外及处置结论。项目批次命令记录检测到的异常；未绑定项目的独立查询错误需补记。brief 按文件返回最近若干条。
- speed：按 JSON 识别开门和关门，按动作前/后稳定角度归类。双速轴显示倍率用于对比，不换算实测值；边缘留白由动作时长决定。缺状态、超时、倾角冲突或无法确认的工况待核。导出前检查时间与量程，导出后检查背景、尺寸、游标和配置颜色；颜色只能辅助发现缺线，不证明信号身份。只把明确确认的图片写入新 Word 草稿。

## 兼容旧流程：车门示例 单个日志

以下是 PowerShell 示例，替换实际路径。建清单、查询、prepare 都不需要 CANape。编号从 1 开始。

```powershell
$mf = 'D:\Data\PPOD\Roomtemperature\RightTilt_DoorPowerOpenClose_10_40_60_5Degrees10Percent.mf4'
.\studio.cmd signals --file $mf --filter DOPFcnState
.\studio.cmd events --file $mf --signal VeSMM_DOPFcnStateOUP_enum._Copy1 --from 9 --to 2
.\studio.cmd analyze --file $mf --signal VfHHM_AswHallPositionMCM_deg._Copy1 --start 76.60 --end 77.87
$result = .\studio.cmd plan --config projects/door.json --view timing --file $mf --out runs | ConvertFrom-Json
if (-not $result.ok) { throw $result.error }
$plan = $result.plan
.\studio.cmd status --plan $plan
.\studio.cmd status --plan $plan --issues --limit 5 --offset 0
.\studio.cmd prepare --plan $plan --ids 1 --project 'D:\CANapeProject'
```

- signals 按通道名过滤，返回组号和索引；events 取相邻样本变更前后的值与真实时刻，不跨样本插值；analyze 支持重复 --signal，返回各自单位、样本数、极值及首次出现时间。
- 批量扫描：把 --file 换成 --root 'D:\Data\PPOD'。导入外部清单时再加 --input 'D:\Data\plan.json'，数组项需 file、cond、angle、t1、t2，可提供 rel。只按本地来源及目标规则重新核对，不运行外部脚本。
- 3.3 精度用 accuracy，3.6.3 运行时间用 timing。后续操作只认返回的 plan 路径，项目规则已快照到批次中。可用 GUI 的“打开批次”读同一份清单。勿同时写同一批次。原 v0.2 清单仍可读。
- prepare 在独立任务目录生成 CNA 和清单，绑定 CANape 工程及桥接路径；需改工程时新建批次。export 不传 --execute 时也只是准备。--ids 支持 1,3,5，不用零基编号。

## 需明确授权的步骤

确认现场工程、授权设备、ASAP3 Active 和测量停止后才可运行真实导出。会替换 FILE1、加载图窗，不保存工程、不写 ECU。超时、初始化状态不确定时保留原目录，不盲目重跑。

v0.3.1 默认由一个独立进程为一次 export 复用同一个 DLL 会话，逐图预检且提交前复查工程、测量状态。不需额外连接命令。手动选择旧 bridge 模式才会调用旧程序。

每张图在 attempt 目录新建 replay.mf4，原始 MF4 仅供分析和校验。请预留日志副本空间。展示模板由执行阶段绑定，不要单独运行历史 CNS。成功后尝试清理副本；文件被占用时不强制解锁，提交状态未知或数据异常时保留现场。verification.json 中 source_unchanged 对应原件，replay_check 分别表示副本字节一致、信号一致、被占用待复核或数据异常。旧独立 prepare.py 生成的手动脚本需保留同目录的日志副本供后续使用。

```powershell
.\studio.cmd export --project 'D:\CANapeProject' --plan $plan --ids 1 --execute
.\studio.cmd verify --plan $plan --ids 1
.\studio.cmd status --plan $plan --ids 1
```

核对首图后，export 命令中 --all 可替代 --ids 1 批量续跑。verify 复查状态、源文件与图像摘要、黑底、比例和两根游标，未生成或待核的项目不算通过。若失败，先查 status 的 detail 及对应 attempt 下的 verification.json，区分接口失败与图片被拒。查看 status 返回的 image，检查曲线、编号和工况后，再确认具体条目：

```powershell
.\studio.cmd approve --plan $plan --ids 1 --reviewed
.\studio.cmd insert --plan $plan --report 'D:\Data\原报告.docx' --out 'D:\Data\报告草稿.docx'
```

只对已确认的图片按唯一正文标题匹配，紧随标题的空段才可插图；检验嵌入图片内容，已有文档不会覆盖。检查输出 message 和任务 detail。没有自动校验排版、信号含义或法规合格性。

## 换项目

先复制 projects/example.json 或 projects/door.json，使用新的 id。配置只存声明式数据；不接受脚本或指定可执行程序。

- root 是日志根文件夹名称。suffixes 依次尝试，空字符串表示原名。signals 依次指定图例通道。
- display：axis_mode 为 common / fit_above / fixed。fixed 还需 ranges 对象，按配置中的信号名给 [下限,上限]；paper_mm 设横版毫米尺寸，legend_width 取 250～700。window 中 before / after 单位秒；总跨度至少为双游标间隔的两倍加 center_margin，不越出记录。
- headings 是同一报告位置的候选标题。用 {cond} 与 {label} 或 {angle} 拼接；仅归一化空白、全角冒号括号和 °C，不做近似匹配。模板有歧义则跳过。
- motion 适用于从近零位置正向运动到稳定目标的动作。配置 prior → start → 可选一个 via → end；blue=previous 取切换前最后一帧，entry 取进入 start 首帧。targets、tolerance、hold、max_gap、max_start、max_drift、max_overshoot 控制分类与判据。没有 temperatures 时使用日志文件名不含扩展名作为工况；带温度的坡度目录沿用 车门示例 格式。
- intervals 适用于其他动作或 AI 已标好游标的日志。示例目录 Bench 下存放含 Position 和 Mode 信号的文件；输入数组如下。label 是动作标识，cond 是确认过的真实工况。同一日志可分多个区间，不能跨工况借用。无需车门状态；时间、通道和文件完整性由程序复核，工况语义由调用方确认。

```json
[{"file":"cycle.mf4","cond":"台架A","label":"上升段","t1":1.0,"t2":3.0}]
```

```powershell
.\studio.cmd plan --config projects/example.json --view detail --root 'D:\Data\Bench' --input intervals.json --out runs
```

批量验收默认黑底、青黄双游标；项目空间可显式启用白底预览。Word 面向正文标题后的空段。其他游标配色、单游标批量验收或表格内定位需另扩展。
