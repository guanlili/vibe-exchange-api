import { useLayoutEffect } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import { Header } from "../../components/Header";
import { Crest } from "../../components/Icon";
import styles from "./Rules.module.css";

/**
 * 公开规则页：口径与后端一致，防刷标准也写出来。
 *
 * 为什么把判定标准公开：活动只有三天申诉窗口，规则藏着只会让被判罚的人来吵架；
 * 写清楚「什么算异常、判了怎么办」，运营的复核成本反而最低。
 *
 * 文案由后端下发（后端也留了同一份默认值），运营在后台改完这里自动跟着变；
 * 请求还没回来或接口挂了就用下面的常量先渲染，规则页不能白屏。
 */
const TIMELINE: [string, string, string][] = [
  ["12.21 – 12.27", "公开投票", "每日 12:00 午间大盘播报，投票与改投开放"],
  ["12.28 – 12.30", "封榜锁仓", "隐藏排名，禁止改投，仍可投新票"],
  [
    "12.31",
    "收盘结算",
    "剔除异常票后按有效票数定榜，公布 Vibe 王 Top 5 与最佳投资人",
  ],
  ["2027.1.9", "北京颁奖", "Top 5 现场 Demo 与自由试玩"],
];

const VOTING: [string, string][] = [
  [
    "开局额度",
    "登录即领 3 张百元大钞，每张 100 票；虚拟计票，不可提现、不可交易",
  ],
  ["分享加钞", "分享专属活动页，好友有效点击后每日最多再领 3 张，不设签到"],
  ["每投必评", "每次投票或改投都要写不少于 8 字的真实体验评语"],
  ["同一作品", "同一件作品只能投一次，想加注请投给其他作品"],
  ["分散原则", "余额花到 0 之前，必须已投过至少 2 件不同作品"],
  ["改投上限", "最多改投 3 次；12.28 起锁仓，禁止改投但仍可投新票"],
  ["自投限制", "创作者不能给自己的作品注资"],
  ["截止作废", "12.30 24:00 截止，未投出的百元大钞作废"],
];

const FAIR_PLAY: [string, string][] = [
  ["同设备多号", "同一台设备上的其他账号也投过同一件作品，该票标记待复核"],
  ["同 IP 聚集", "同一 IP 下有 3 个以上账号投同一件作品，该票标记待复核"],
  ["评语雷同", "评语与其他账号高度重复（去标点后比对），标记待复核"],
  ["新号突击", "注册 15 分钟内开始投票、或 10 分钟内连投 3 件以上，标记待复核"],
  [
    "自动熔断",
    "某件作品近 30 分钟内的票有六成以上命中上述信号，自动停牌「异动停牌复核中」",
  ],
  ["人工复核", "运营逐条判定：有效保留、无效剔除并把本金退回投票人"],
  ["分享防刷", "分享凭证一次一用、当天累计上限，同一账号重复领不了"],
];

const TOKENDANCE: [string, string][] = [
  [
    "参评方式",
    "作品完成 TokenPay 接入后，报名时提交作品 App URL 与指定模型；主办方按该地址归集的真实调用核对成绩",
  ],
  [
    "接入可选",
    "接入 TokenPay、参评「2026 Token 老吃家」都是可选的；不参评不影响作品进主赛道，也不影响 Vibe 王与投资人奖",
  ],
  [
    "模型写死",
    "作品用哪个模型由创作者决定并写进代码，玩家不能切换；所有人面对同一模型，成绩才有可比性",
  ],
  [
    "与票无关",
    "算力体验是另一套系统：Token 消耗不折算成百元大钞，也不影响主赛道的票数与排名",
  ],
  [
    "地址唯一",
    "一个 App URL 只能登记一件作品，登记后不可更换——观猹按完整地址统计调用，换地址历史数据不会迁移",
  ],
  [
    "统计口径",
    "评奖看有效调用次数还是消耗金额，以主办方与观猹确认后的公示为准",
  ],
  ["自测消耗", "创作者自己调试产生的消耗是否计入成绩，以双方确认后的公示为准"],
];

const LEAD =
  "一句话：拿百元大钞投你看好的 AI 作品，收盘按有效票数结算奖金；算力体验（TokenPay）是另一套系统，不折算成票。";
const NOTE =
  "异常只标记、不当场拦截——正常用户也可能命中（比如同事共用一台电脑）。命中的票进后台复核，结算时按有效票计算。";
const SETTLEMENT = [
  "活动中不公开具体票数、金额与热度；12.28–12.30 隐藏排名，12.31 统一揭晓。",
  "创作者奖金池占总池 70%，Top 1–5 权重 25 / 15 / 12 / 10 / 8。",
  "投资人奖金池占总池 30%，按 Top 5 名次子池 40 / 30 / 15 / 10 / 5，再按个人对各作品的有效票占比分配。",
  "奖项：「2026 年度 Vibe 王」Top 5、「2026 最佳投资人」、「2026 Token 老吃家」。",
];
const PRIVACY = [
  "活动账号用邮箱注册登录，也可先用游客身份参与，之后在「我的」补邮箱密码升格为正式账号。",
  "反作弊只保存 IP 的哈希与设备指纹，不留明文 IP。",
];

export function RulesPage() {
  const copy = useQuery({
    queryKey: ["rules", "content"],
    queryFn: () => api.rulesCopy(),
    staleTime: 60_000,
    retry: 1,
  });

  useLayoutEffect(() => {
    document.title = "活动规则 · 2026 Vibe 年度小赏";
    window.scrollTo(0, 0);
  }, []);

  const live = copy.data;
  const timeline: [string, string, string][] = live
    ? live.timeline.map((row) => [row.when, row.title, row.detail])
    : TIMELINE;
  const voting: [string, string][] = live
    ? live.voting.map((row) => [row.key, row.value])
    : VOTING;
  const fairPlay: [string, string][] = live
    ? live.fairPlay.map((row) => [row.key, row.value])
    : FAIR_PLAY;
  const tokendance: [string, string][] = live
    ? live.tokendance.map((row) => [row.key, row.value])
    : TOKENDANCE;
  const lead = live?.lead ?? LEAD;
  const note = live?.note ?? NOTE;
  const settlement = live?.settlement ?? SETTLEMENT;
  const privacy = live?.privacy ?? PRIVACY;

  return (
    <div className="site">
      <Header />
      <main className="wrap interior">
        <section className={`panel ${styles.rules}`} aria-label="活动规则">
          <small className={styles.kicker}>VIBE　/　RULES</small>
          <h1>活动规则</h1>
          <p className={styles.lead}>{lead}</p>

          <h2>时间线</h2>
          <ul className={styles.timeline}>
            {timeline.map(([when, title, detail]) => (
              <li key={`${when}-${title}`}>
                <em>{when}</em>
                <b>{title}</b>
                <span>{detail}</span>
              </li>
            ))}
          </ul>

          <h2>投票规则</h2>
          <dl className={styles.list}>
            {voting.map(([key, value]) => (
              <div key={key}>
                <dt>{key}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>

          <h2>防刷与判罚标准</h2>
          <p className={styles.note}>{note}</p>
          <dl className={styles.list}>
            {fairPlay.map(([key, value]) => (
              <div key={key}>
                <dt>{key}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>

          <h2>「2026 Token 老吃家」（TokenPay）</h2>
          <dl className={styles.list}>
            {tokendance.map(([key, value]) => (
              <div key={key}>
                <dt>{key}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>

          <h2>榜单与结算</h2>
          <ul className={styles.bullets}>
            {settlement.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>

          <h2>隐私与数据</h2>
          <ul className={styles.bullets}>
            {privacy.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>

          <div className={styles.actions}>
            <Link className="btn" to="/hall">
              去挂牌大厅
            </Link>
            <Link className="btn alt" to="/me">
              我的投资
            </Link>
          </div>
        </section>
      </main>
      <footer>
        <Crest />
        <b>2026 Vibe 年度小赏</b>
        <small>虚拟算力币仅用于本次活动，不可提现或交易</small>
      </footer>
    </div>
  );
}
