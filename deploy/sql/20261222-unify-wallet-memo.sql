-- 2026-12-22 统一钱包流水文案
--
-- 背景：早期自动开号写入的是「登录即领 3 张百元大钞」，#65 起统一成「算力币」口径，
-- 但历史行仍是旧文案，同一个「我的钱包」里会出现两种说法。
--
-- 只改备注文本：金额（delta）、余额（balance_after）、时间、ledger_id 一律不动；
-- 条件同时收窄到 kind='grant.initial' 与旧文案，重复执行不会二次生效。
BEGIN;

UPDATE event_wallet_ledger
   SET memo = '登录即领 ' || delta || ' 算力币'
 WHERE kind = 'grant.initial'
   AND memo LIKE '%百元大钞%';

COMMIT;
