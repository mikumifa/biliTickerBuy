# 增加只读的任务状态、请求间隔估算和返回码说明命令

在程序目录使用 btb agent status --logs btb_logs 查询任务摘要，btb agent plan --tasks 10 --qps 5 --interval-ms 2000 模拟一轮请求时间，btb agent explain 429 查询建议。支持 python main.py agent。无需加载 UI、账号或发起网络请求。

快照由支持结构化状态的任务写入。没有数据或数据过期时标为 stale，不能据此断言已停止。计划仅供估算，返回码含义可能变化，应以实际阶段和平台提示为准。
