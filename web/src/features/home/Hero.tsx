import { Link } from "react-router-dom";
import hero from "../../../art/hero.webp";
import golden from "../../../art/golden.webp";
import { Icon } from "../../components/Icon";
import { useNavigation } from "../../components/navigation";
import { useAuth } from "../../components/auth";
import { Opening } from "./Opening";
import styles from "./Hero.module.css";

export function Hero() {
  const { open, hallUrl } = useNavigation();
  return (
    <div className="hero">
      <img
        src={hero}
        width="2062"
        height="763"
        fetchPriority="high"
        alt="2026 Vibe 年度小赏 · 百万算力投资人计划"
      />
      <Opening />
      <div className="heroInfo">
        <div className="mask">
          <strong className={styles.dates}>12.21 — 12.30　正式开盘</strong>
        </div>
        <div className="mask">
          <p>
            带上你的 AI 作品来敲钟，或领 <b>300 算力币</b> 当投资人
          </p>
        </div>
        <div className="actions">
          <button
            className={`btn ${styles.launch}`}
            onClick={() => open("submit")}
          >
            <Icon name="bell" /> 我要挂牌
          </button>
          <Link viewTransition className="btn alt" to={hallUrl}>
            去投资 <Icon name="go" />
          </Link>
        </div>
      </div>
    </div>
  );
}

export function Awards() {
  const { open, hallUrl } = useNavigation();
  const { signedIn } = useAuth();
  return (
    <section
      className={`panel ${styles.awards}`}
      aria-labelledby="prizes"
      data-awards
    >
      <img src={golden} loading="lazy" alt="" />
      <div>
        <small>12.31　年度揭晓</small>
        <h2 id="prizes">一起瓜分百万 Token</h2>
        <p>
          <b>年度 Vibe 王</b>　按有效融资额选出 5 件作品，创作者 1 月 9
          日到北京敲钟，捧走年度奖杯。
        </p>
        <p>
          <b>投资人分红</b>　共享奖池的 30%，按投给获奖作品的有效票数占比分配。
        </p>
        <p>
          <b>创作者分红</b>　共享奖池的 70%，由总榜前 5 名按 25 / 15 / 12 / 10 / 8 分配。
        </p>
        {signedIn ? (
          <Link viewTransition className="btn alt" to={hallUrl}>
            已领 300 算力币 · 去投资 <Icon name="go" />
          </Link>
        ) : (
          <button className="btn" onClick={() => open("login")}>
            登录领 300 算力币 <Icon name="go" />
          </button>
        )}
      </div>
    </section>
  );
}
