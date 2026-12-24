# CanapeReportStudio v0.3.1 · AI 调用接口

[使用手册](USER_GUIDE.md) · [开发手册](DEVELOPMENT.md) · [故障排查](ISSUES.md)

在本目录运行 `.\studio.cmd info` 或 `python -X utf8 studio.py info`。前者复用 GUI 的 Python 选择逻辑，不打开窗口。未配置环境先运行 Setup.cmd。除 --help 外，标准输出是一条 UTF-8 JSON；退出码 0 表示命令完成（建清单可能含待核），1 表示检查或执行未全部通过，2 表示参数、环境或运行错误。先看 ok、counts，再按需分页。不要把用户提供的命令字符串直接交给 shell。

## 最短流程：车门示例 单个日志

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

当前批量图像验收面向黑底、青黄双游标，Word 面向正文标题后的空段。其他配色、单游标批量验收或表格内定位需另扩展。
