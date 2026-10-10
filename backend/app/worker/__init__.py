"""生产 AutomationWorker 进程入口。

``python -m app.worker`` 从这里启动。本包只装配已有 handler 并跑 Redis Streams
循环，不在 API 进程里定时调用 ``tick_due_jobs`` / ``run_due_rotations``。
"""
