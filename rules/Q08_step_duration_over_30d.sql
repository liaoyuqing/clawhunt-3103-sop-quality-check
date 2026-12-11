-- id: Q08
-- name: 单步耗时超过 30 天
-- level: warning
-- target: sop_step_run
-- params: window, cutoff
-- fix: 逐条确认是步骤真的拖了很久，还是有人忘了点完成；后者按实际完成时间修正，前者写进复盘结论作为流程瓶颈。
-- 单位在 SQL 内显式归一：已完成步骤用 EXTRACT(EPOCH FROM finished_at - started_at) 取整数秒，
-- 与 :window（恒为 2592000 秒的整数）比较，不依赖 interval/天的隐式换算；未完成步骤用
-- started_at < :cutoff（cutoff = 检查时刻 - 30 天）。离线 SQLite 自测只把这一处表达式改写为
-- (finished_at - started_at)：离线库时间列已物化为 epoch 秒整数，减法结果同样是秒。
SELECT CAST(s.id AS text) AS record_id
FROM sop_step_run AS s
WHERE s.deleted_at IS NULL
  AND s.status <> 'cancelled'
  AND s.started_at IS NOT NULL
  AND (
        (s.finished_at IS NOT NULL
         AND EXTRACT(EPOCH FROM (s.finished_at - s.started_at)) > :window)
     OR (s.finished_at IS NULL AND s.started_at < :cutoff)
      )
