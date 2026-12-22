-- 2026-12-22 统一钱包流水文案（算力币口径）
--
-- 背景：#65 起对外统一说「算力币」，但历史流水仍是「百元大钞」「今日第 N 张」的旧说法，
-- 同一个「我的钱包」里会出现两种口径。这里只改备注文本：
-- delta / balance_after / created_at / ledger_id 一律不动，重跑不会二次生效。
BEGIN;

-- 1) 初始额度：登录即领 3 张百元大钞 → 登录即领 300 算力币
UPDATE event_wallet_ledger
   SET memo = '登录即领 ' || delta || ' 算力币'
 WHERE kind = 'grant.initial'
   AND memo LIKE '%百元大钞%';

-- 2) 分享奖励：分享有效点击奖励（今日第 1 张） → 分享有效点击奖励 100 算力币（今日第 1 次）
--    「第几次」按北京时间的自然日重排，与新写入的文案保持一致。
WITH ranked AS (
    SELECT ledger_id,
           row_number() OVER (
               PARTITION BY uid, ((created_at::timestamptz + interval '8 hours')::date)
               ORDER BY created_at
           ) AS seq
      FROM event_wallet_ledger
     WHERE kind = 'grant.share'
)
UPDATE event_wallet_ledger l
   SET memo = '分享有效点击奖励 ' || l.delta || ' 算力币（今日第 ' || r.seq || ' 次）'
  FROM ranked r
 WHERE l.ledger_id = r.ledger_id
   AND l.memo NOT LIKE '%算力币%';

-- 3) 邀请奖励：邀请好友注册奖励 1 张（今日第 1 次） → 邀请好友注册奖励 100 算力币（今日第 1 次）
WITH ranked AS (
    SELECT ledger_id,
           row_number() OVER (
               PARTITION BY uid, ((created_at::timestamptz + interval '8 hours')::date)
               ORDER BY created_at
           ) AS seq
      FROM event_wallet_ledger
     WHERE kind = 'grant.invite.inviter'
)
UPDATE event_wallet_ledger l
   SET memo = '邀请好友注册奖励 ' || l.delta || ' 算力币（今日第 ' || r.seq || ' 次）'
  FROM ranked r
 WHERE l.ledger_id = r.ledger_id
   AND l.memo NOT LIKE '%算力币%';

COMMIT;
