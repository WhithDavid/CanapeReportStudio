# 选段和复核

scan 只索引路径，不证明归属。run --space ... --section ... --temperature ... --direction ... [--grade 百分比] 按工况执行；省略坡度会选该方向全部配置档位。单文件用 sync --file，指定区间用 intervals 和 --input。白底审核才用 --white-preview。
按 brief 返回的功能选规则。首图优先看同模式 confirmed 标准；reference 只看版式，outdated 或 missing_or_changed 不作标准。没有适用标准时先确认首图。未知通道或起止时间用 signals、events、analyze 核对，不用文件名代替实测。

有实机授权才附加 --project 工程目录 --execute。按 next 停在 confirm_sample、review_batch 或 check_issues，查看 queue、verify、status --issues；按用户约定审图后仅对复核范围 approve --ids ... --reviewed，再次调用同一范围续跑。白底确认不用于黑底。不得手改进度，严禁启动测量或写 ECU。超时或状态不确定保留日志，先询问 ASAP3、授权及弹窗。
