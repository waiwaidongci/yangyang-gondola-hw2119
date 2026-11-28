# 数据库初始化

`bootstrap.py` 按 SQLAlchemy 模型初始化 v1 表结构。后端启动时执行，worker 在后端健康后启动。演示台账与账号使用自然键补齐，后续更新数据时通过导入建立独立快照。

盲测按周使用三张表：`blind_schedule` 只有一行，用作发布与报名的跨进程分周锁；`blind_weeks` 每个盲测周一行，保存复核负责人另交的共用实测与首份分数的发布时间；`blind_trials` 保存每次报名锁定的参数与训练历史。后端启动时创建调度行，worker 启动时把中断的 `running` 报名退回 `queued`，并保持原 `week_start`。
