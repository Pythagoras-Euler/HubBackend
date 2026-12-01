# TruckersHub 完成运单通知

TruckersHub Webhook 仍先持久化回执并快速返回 HTTP 200。新增独立任务每 2 秒检查启用后的回执；完成/取消事件只提供 jobID 提示，运单内容始终重新通过公司 API 获取。API 返回相同 jobID 且状态终结后才导入；进行中事件不产生完成运单。API 暂未反映完成状态、上游失败及待人工确认的匹配会保留并退避重试。原有历史扫描继续提供补漏。

TruckersHub 导入继续使用 historical 模式，避免重放奖励、挑战和经济付款。完成运单的频道通知现在独立写入 MariaDB outbox，与运单在同一事务提交。仅播报首次启用后完成、导入时不超过 24 小时、已关联 Hub 司机的新运单；取消、外部司机、历史补录及跨来源已关联的重复运单保持静默。启用边界持久保存，重启不会回溯发送。修复前已完成的运单不会补播。

每 5 秒尝试发送到现有 `hook_delivery_log`，优先级仍为 channel_id 优于 webhook_url。没有修改任何频道、Webhook 或 Bot 凭据。发送成功后保存 Discord message ID；失败、限流和缺失目标保留待发送记录，按目标共享退避，配置目标改变后解除旧目标退避。已保存的单条退避仍生效：无效频道等 HTTP 错误等待 5 分钟，网络异常逐步退避至最多 15 分钟；429 按 Discord 返回的 retry_after 等待。

使用配置中的站点语言、颜色、Public ID 运单链接和距离单位。燃油、车辆等可选数据缺失不会让通知丢失；禁止自动提及身份组或成员。管理接口 `/truckershub/settings` 增加 `notifications` 状态，错误只记录类别或 HTTP 状态，不包含密钥、URL、原始响应。

## 去重与边界

运单来源锁和跨来源匹配保持原样；outbox 的 logid 主键防止重复入队，发送任务使用 Redis 租约避免多进程并发。频道发送附带固定 nonce 和 enforce_nonce，覆盖 Discord 接受消息后、数据库记录成功前的短期重试窗口。Discord 与数据库没有分布式事务：长时间宕机后的不确定发送，以及 Webhook 发送遇到响应丢失，仍可能重复，不能声称严格 exactly-once。

启用仅新增三张表，不修改历史运单。启动数据库账号需要 CREATE TABLE 权限。旧版本回滚后新表可保留，新版本再次启动可继续发送尚未确认的通知；已成功通知不会重发。

## 验证

`python -m unittest discover -s tests -p 'test_truckershub*.py' -v`

测试隔离上游和 Discord，不发送生产测试消息。首次启用后，需要一单真实新完成运单验证完整链路；频道未修复前记录会留在队列等待重试。
