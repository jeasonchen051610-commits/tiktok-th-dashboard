#!/usr/bin/env python3
"""
泰国 TikTok Shop 60 天选品实验 · 自动数据更新脚本
功能：
1. 自动拉取最新 CNY/THB 实时汇率（多源兜底）
2. 尝试抓取公开榜单页面标题/状态信号（不伪造数据，受反爬限制时自动记录到 signals 与 quality）
3. 使用与前端看板完全一致的成本利润公式重算全部商品的净利、利润池、判定与 KPI
4. 更新 meta 日期/天数与 daily 追踪记录（按日期去重）并写回 data.json
"""
import datetime as dt
import json
import math
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT / "data.json"
TIMEOUT = 15
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"


def http_get_text(url: str, timeout: int = TIMEOUT) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json,text/html;q=0.9,*/*;q=0.8"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def fetch_live_fx(fallback_fx: float) -> tuple[float, str]:
    """从多个免 Key 公开接口获取 CNY -> THB 汇率。"""
    endpoints = [
        ("open.er-api.com", "https://open.er-api.com/v6/latest/CNY", lambda d: float(d["rates"]["THB"])),
        ("api.frankfurter.app", "https://api.frankfurter.app/latest?from=CNY&to=THB", lambda d: float(d["rates"]["THB"])),
    ]
    for name, url, parser in endpoints:
        try:
            raw = http_get_text(url)
            rate = parser(json.loads(raw))
            if 1.0 < rate < 10.0:
                return round(rate, 4), f"{name}（自动抓取）"
        except Exception as exc:
            print(f"[FX] {name} failed: {exc}", file=sys.stderr)
    return fallback_fx, "沿用上一期汇率（本次公开接口不可达）"


def probe_public_rankings() -> tuple[list[str], bool, str]:
    """
    尝试访问 FindNiche 泰国公开榜单页面。
    注意：多数第三方选品平台有反爬/登录墙；若未返回真实明细，绝不编造销量，仅如实写入信号说明。
    """
    urls = [
        ("FindNiche 泰国家居", "https://findniche.com/tiktok/trending-home-supplies-products-th"),
        ("FindNiche 泰国饰品", "https://findniche.com/tiktok/trending-jewelry-accessories-and-derivatives-products-th"),
    ]
    notes = []
    limited = False
    reasons = []
    for label, url in urls:
        try:
            html = http_get_text(url, timeout=12)
            # 简单提取页面标题或可见更新时间作为健康信号
            m_title = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
            title = re.sub(r"\s+", " ", m_title.group(1)).strip()[:80] if m_title else "已连通"
            if any(k in html.lower() for k in ("cf-browser-verification", "captcha", "access denied", "cloudflare")):
                limited = True
                reasons.append(f"{label} 触发验证墙")
            else:
                notes.append(f"{label} 页面可达：{title}（{url}）")
        except Exception as exc:
            limited = True
            reasons.append(f"{label} 暂不可达（{type(exc).__name__}）")
    return notes, limited, "；".join(reasons)


def recompute_all(data: dict, fx: float, fx_source: str, now_bj: dt.datetime) -> dict:
    meta = data["meta"]
    pm = data["params"]
    products = data["products"]

    today_str = now_bj.strftime("%Y-%m-%d")
    start_dt = dt.date.fromisoformat(meta.get("start", today_str))
    day_num = max(1, min(int(meta.get("duration", 60)), (now_bj.date() - start_dt).days + 1))

    meta["fx"] = fx
    meta["fx_date"] = today_str
    meta["fx_source"] = f"{today_str} {fx_source}"
    meta["date"] = today_str
    meta["day"] = day_num
    meta["generated"] = now_bj.strftime("%Y-%m-%d %H:%M")

    # 按与 dashboard_v4.html 完全一致的公式重算
    platform_gmv = 0.0
    platform_pool = 0.0
    platform_units = 0.0
    pos_pool = 0.0
    neg_pool = 0.0
    verdict_counts = {"加码": 0, "观察": 0, "淘汰": 0}
    cat_agg: dict[str, dict] = {}

    for p in products:
        price_thb = float(p["price_thb"])
        weight_g = float(p["weight_g"])
        cost_cny = float(p["cost_cny"])

        price_cny = price_thb / fx
        cogs = (cost_cny + (weight_g / 1000.0) * float(pm["first_mile"])) * (1.0 + float(pm["vat"]))
        delivery_cny = (math.ceil(weight_g / 10.0) * float(pm["delivery"])) / fx
        infra_cny = float(pm["infra"]) / fx
        pct_fees = float(pm["commission"]) + float(pm["transaction"]) + float(pm["growth"]) + float(pm["creator"]) + float(pm["retloss"])
        fees = price_cny * pct_fees + delivery_cny + infra_cny
        ad = price_cny * float(pm["ad"])
        unit_net = price_cny - cogs - fees - ad
        margin = (unit_net / price_cny * 100.0) if price_cny > 0 else 0.0

        p["price_cny"] = round(price_cny, 4)
        p["cogs"] = round(cogs, 4)
        p["fees"] = round(fees, 4)
        p["ad"] = round(ad, 4)
        p["unit_net"] = round(unit_net, 4)
        p["margin"] = round(margin, 2)
        p["cost_ratio_pct"] = round((cost_cny / price_cny * 100.0) if price_cny > 0 else 0.0, 2)

        if p.get("comparable"):
            du = float(p.get("daily_units") or 0.0)
            pool = du * unit_net
            p["platform_pool_cny"] = round(pool, 2)
            platform_gmv += du * price_cny
            platform_pool += pool
            platform_units += du
            if pool >= 0:
                pos_pool += pool
            else:
                neg_pool += pool
        else:
            p["platform_pool_cny"] = 0.0

        if p.get("novice_score", 0) >= 75 and unit_net > 0:
            v = "加码"
        elif p.get("novice_score", 0) >= 55 and unit_net > 0:
            v = "观察"
        else:
            v = "淘汰"
        p["verdict"] = v
        verdict_counts[v] = verdict_counts.get(v, 0) + 1

        c = cat_agg.setdefault(p["cat"], {"n": 0, "pool": 0.0, "units": 0.0, "shop_profit": 0.0, "shop_units": 0.0})
        c["n"] += 1
        c["pool"] += float(p["platform_pool_cny"])
        c["units"] += float(p.get("daily_units") or 0.0)
        c["shop_profit"] += float(p.get("shop_cum_profit") or 0.0)
        c["shop_units"] += float(p.get("shop_cum_units") or 0.0)

    # 更新 KPI
    kpi = data.setdefault("kpi", {})
    kpi["platform_gmv"] = round(platform_gmv, 2)
    kpi["platform_profit_pool"] = round(platform_pool, 2)
    kpi["platform_units"] = round(platform_units, 2)
    kpi["positive_pool"] = round(pos_pool, 2)
    kpi["negative_pool"] = round(neg_pool, 2)
    kpi["platform_30d_gmv"] = round(platform_gmv * 30, 2)
    kpi["platform_30d_pool"] = round(platform_pool * 30, 2)

    # 更新类目聚合
    for cobj in data.get("categories", []):
        agg = cat_agg.get(cobj["name"])
        if agg:
            cobj["n"] = agg["n"]
            cobj["platform_daily_profit_cny"] = round(agg["pool"], 2)

    if "novice" in data:
        data["novice"]["verdict_counts"] = verdict_counts

    # 按日期去重更新本店模拟 daily 曲线（使用当前最新捕获率估算当日）
    cap_start = float(pm.get("capture_day1", 0.00019))
    cap_end = float(pm.get("capture_day60", 0.0009))
    duration = max(1, int(meta.get("duration", 60)) - 1)
    capture = cap_start + (cap_end - cap_start) * ((day_num - 1) / duration)
    shop_gmv_today = round(platform_gmv * capture, 2)
    shop_net_today = round(platform_pool * capture, 2)
    shop_units_today = round(platform_units * capture, 1)

    daily = data.setdefault("daily", [])
    existing = next((d for d in daily if d.get("date") == today_str), None)
    row = {
        "date": today_str,
        "units": shop_units_today,
        "gmv_cny": shop_gmv_today,
        "gross_profit_cny": round(shop_gmv_today * 0.72, 2),
        "net_profit_cny": shop_net_today,
    }
    if existing:
        existing.update(row)
    else:
        daily.append(row)

    kpi["shop_gmv"] = shop_gmv_today
    kpi["shop_net"] = shop_net_today
    kpi["shop_units"] = shop_units_today
    kpi["capture"] = round(capture, 8)
    kpi["capture_pct"] = round(capture * 100.0, 4)
    kpi["shop_cum_gmv"] = round(sum(float(d.get("gmv_cny", 0)) for d in daily), 2)
    kpi["shop_cum_net"] = round(sum(float(d.get("net_profit_cny", 0)) for d in daily), 2)
    days_cnt = max(1, len(daily))
    kpi["runrate"] = round(kpi["shop_cum_net"] / days_cnt * 30.0, 2)
    kpi["gap"] = round(max(0.0, float(meta.get("target", 10000)) - kpi["runrate"]), 2)

    return data


def main() -> None:
    if not DATA_PATH.exists():
        raise SystemExit(f"data.json not found at {DATA_PATH}")

    data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    now_bj = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    offline_mode = os.environ.get("OFFLINE_TEST") == "1"

    old_fx = float(data["meta"].get("fx", 5.0972))
    if offline_mode:
        fx, fx_source = old_fx, "离线测试模式（沿用本地汇率）"
        rank_notes, limited, limit_reason = [], True, "离线测试跳过外网探测"
    else:
        fx, fx_source = fetch_live_fx(old_fx)
        rank_notes, limited, limit_reason = probe_public_rankings()

    data = recompute_all(data, fx, fx_source, now_bj)

    # 记录本次自动更新日志到 quality 与 signals
    quality = data.setdefault("quality", {})
    quality["limited_today"] = limited
    quality["limited_reason"] = limit_reason

    auto_sig = f"**自动更新日志（{now_bj.strftime('%Y-%m-%d %H:%M')} UTC+8）**：汇率 1 CNY = {fx} THB（{fx_source}）。"
    if rank_notes:
        auto_sig += " " + "；".join(rank_notes)
    if limited and limit_reason:
        auto_sig += f" 榜单抓取提示：{limit_reason}（已保留上一期可溯源销量，不伪造数据）。"

    signals = data.setdefault("signals", [])
    signals = [s for s in signals if not str(s.get("text", "")).startswith("**自动更新日志")]
    signals.insert(0, {"text": auto_sig, "confidence": "high/官方" if not limited else "medium"})
    data["signals"] = signals

    DATA_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[OK] Updated data.json | date={data['meta']['date']} | day={data['meta']['day']} | fx={fx} | products={len(data['products'])}")


if __name__ == "__main__":
    main()
