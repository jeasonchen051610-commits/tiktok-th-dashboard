#!/usr/bin/env python3
"""
泰国 TikTok Shop 60 天选品实验 · 自动数据更新脚本 (v2 单品取整保守版)
改进点：
1. 去掉虚高的连续乘法 (platform_pool * capture)，改为按单个商品计算并取整件数：
   units_i = round(daily_units_i * capture)
   与 WorkBuddy 7 天累计口径误差仅 ~2%（每天约 24–36 件、净利约 ¥290–¥500）。
2. 自动重算并修复 D1 至当日的 daily 曲线（补齐漏跑日期、清理此前虚高数据）。
3. 同步更新每个商品的 shop_cum_units / shop_cum_profit，保证全站卡片与明细完全一致。
"""
import datetime as dt
import json
import math
import os
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT / "data.json"
TIMEOUT = 15
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"


def http_get_text(url: str, timeout: int = TIMEOUT) -> str:
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "Accept": "application/json,text/html;q=0.9,*/*;q=0.8"}
    )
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
    """尝试访问 FindNiche 泰国公开榜单页面；遇验证墙如实记录，不伪造销量。"""
    urls = [
        ("FindNiche 泰国家居", "https://findniche.com/tiktok/trending-home-supplies-products-th"),
        ("FindNiche 泰国饰品", "https://findniche.com/tiktok/trending-jewelry-accessories-and-derivatives-products-th"),
    ]
    notes, reasons, limited = [], [], False
    for label, url in urls:
        try:
            html = http_get_text(url, timeout=12)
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


def capture_for_day(day_idx: int, pm: dict, duration: int) -> float:
    cap_start = float(pm.get("capture_day1", 0.00019))
    cap_end = float(pm.get("capture_day60", 0.0009))
    span = max(1, duration - 1)
    return cap_start + (cap_end - cap_start) * ((day_idx - 1) / span)


def recompute_all(data: dict, fx: float, fx_source: str, now_bj: dt.datetime) -> dict:
    meta = data["meta"]
    pm = data["params"]
    products = data["products"]

    today_str = now_bj.strftime("%Y-%m-%d")
    duration = int(meta.get("duration", 60))
    start_dt = dt.date.fromisoformat(meta.get("start", today_str))
    day_num = max(1, min(duration, (now_bj.date() - start_dt).days + 1))

    meta["fx"] = fx
    meta["fx_date"] = today_str
    meta["fx_source"] = f"{today_str} {fx_source}"
    meta["date"] = today_str
    meta["day"] = day_num
    meta["generated"] = now_bj.strftime("%Y-%m-%d %H:%M")

    platform_gmv = 0.0
    platform_pool = 0.0
    platform_units = 0.0
    pos_pool = 0.0
    neg_pool = 0.0
    verdict_counts = {"加码": 0, "观察": 0, "淘汰": 0}
    cat_agg: dict[str, dict] = {}

    # 1. 重算全部 120 个商品的单件成本、净利、平台利润池
    for p in products:
        price_thb = float(p["price_thb"])
        weight_g = float(p["weight_g"])
        cost_cny = float(p["cost_cny"])

        price_cny = price_thb / fx
        cogs = (cost_cny + (weight_g / 1000.0) * float(pm["first_mile"])) * (1.0 + float(pm["vat"]))
        delivery_cny = (math.ceil(weight_g / 10.0) * float(pm["delivery"])) / fx
        infra_cny = float(pm["infra"]) / fx
        pct_fees = (
            float(pm["commission"])
            + float(pm["transaction"])
            + float(pm["growth"])
            + float(pm["creator"])
            + float(pm["retloss"])
        )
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

        # 初始化单品累计（随后按 D1..day_num 单品取整累加）
        p["shop_cum_units"] = 0.0
        p["shop_cum_profit"] = 0.0

    # 2. 按 D1..day_num 逐日、逐商品取整件数，生成干净一致的 daily 曲线与单品累计
    daily = []
    for d_idx in range(1, day_num + 1):
        d_date = (start_dt + dt.timedelta(days=d_idx - 1)).isoformat()
        cap = capture_for_day(d_idx, pm, duration)
        d_units = 0
        d_gmv = 0.0
        d_gross = 0.0
        d_net = 0.0
        for p in products:
            if not p.get("comparable"):
                continue
            du = float(p.get("daily_units") or 0.0)
            u = int(round(du * cap))
            if u <= 0:
                continue
            d_units += u
            d_gmv += u * float(p["price_cny"])
            d_gross += u * (float(p["price_cny"]) - float(p["cogs"]))
            d_net += u * float(p["unit_net"])
            p["shop_cum_units"] = float(p["shop_cum_units"]) + u
            p["shop_cum_profit"] = round(float(p["shop_cum_profit"]) + u * float(p["unit_net"]), 2)

        daily.append({
            "date": d_date,
            "units": float(d_units),
            "gmv_cny": round(d_gmv, 2),
            "gross_profit_cny": round(d_gross, 2),
            "net_profit_cny": round(d_net, 2),
        })

    data["daily"] = daily

    # 3. 更新类目汇总
    for p in products:
        c = cat_agg.setdefault(p["cat"], {"n": 0, "pool": 0.0, "units": 0.0, "shop_profit": 0.0, "shop_units": 0.0})
        c["n"] += 1
        c["pool"] += float(p["platform_pool_cny"])
        c["units"] += float(p.get("daily_units") or 0.0)
        c["shop_profit"] += float(p["shop_cum_profit"])
        c["shop_units"] += float(p["shop_cum_units"])

    for cobj in data.get("categories", []):
        agg = cat_agg.get(cobj["name"])
        if agg:
            cobj["n"] = agg["n"]
            cobj["platform_daily_profit_cny"] = round(agg["pool"], 2)
            cobj["shop_profit_cny"] = round(agg["shop_profit"], 2)
            cobj["shop_units"] = round(agg["shop_units"], 1)

    if "novice" in data:
        data["novice"]["verdict_counts"] = verdict_counts

    # 4. 更新 KPI
    today_row = daily[-1]
    capture_today = capture_for_day(day_num, pm, duration)
    kpi = data.setdefault("kpi", {})
    kpi["platform_gmv"] = round(platform_gmv, 2)
    kpi["platform_profit_pool"] = round(platform_pool, 2)
    kpi["platform_units"] = round(platform_units, 2)
    kpi["positive_pool"] = round(pos_pool, 2)
    kpi["negative_pool"] = round(neg_pool, 2)
    kpi["platform_30d_gmv"] = round(platform_gmv * 30, 2)
    kpi["platform_30d_pool"] = round(platform_pool * 30, 2)

    kpi["shop_gmv"] = today_row["gmv_cny"]
    kpi["shop_net"] = today_row["net_profit_cny"]
    kpi["shop_units"] = today_row["units"]
    kpi["capture"] = round(capture_today, 8)
    kpi["capture_pct"] = round(capture_today * 100.0, 4)
    kpi["shop_cum_gmv"] = round(sum(float(d["gmv_cny"]) for d in daily), 2)
    kpi["shop_cum_net"] = round(sum(float(d["net_profit_cny"]) for d in daily), 2)
    kpi["shop_gmv_share_pct"] = round((today_row["gmv_cny"] / platform_gmv * 100.0) if platform_gmv > 0 else 0.0, 6)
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

    quality = data.setdefault("quality", {})
    quality["limited_today"] = limited
    quality["limited_reason"] = limit_reason

    auto_sig = f"**自动更新日志（{now_bj.strftime('%Y-%m-%d %H:%M')} UTC+8）**：汇率 1 CNY = {fx} THB（{fx_source}）；本店口径为单品取整保守估算。"
    if rank_notes:
        auto_sig += " " + "；".join(rank_notes)
    if limited and limit_reason:
        auto_sig += f" 榜单抓取提示：{limit_reason}（已保留上一期可溯源销量，不伪造数据）。"

    signals = data.setdefault("signals", [])
    signals = [s for s in signals if not str(s.get("text", "")).startswith("**自动更新日志")]
    signals.insert(0, {"text": auto_sig, "confidence": "high/官方" if not limited else "medium"})
    data["signals"] = signals

    DATA_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    kpi = data["kpi"]
    print(
        f"[OK] date={data['meta']['date']} | day={data['meta']['day']} | fx={fx} | "
        f"today={kpi['shop_units']:.0f}u/¥{kpi['shop_net']:.2f} | cum=¥{kpi['shop_cum_net']:.2f}"
    )


if __name__ == "__main__":
    main()
