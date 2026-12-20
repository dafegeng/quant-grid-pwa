#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
shadow_engine.py — 云端自包含网格影子盘撮合引擎 (B2 & D) | v1.0 | 2026-12-20
=============================================================================
与现役 live_run.py 保持 100% 撮合口径一致（MA60 趋势闸门、5 日空仓重入、每 3 日重试、
1.4% 冲高回落移动止盈、+20% 年度达标清仓、买 0.10%/卖 0.15%、四舍五入整手、T+1、一字板过滤）。
纯内存无状态回放：每次由云端 GitHub Actions 从锚定日（2026-12-18）起逐日推进至最新已收盘日，
无需写回仓库状态文件，零冲突、零本机开机依赖、零改动现役主盘。
"""

import math
from typing import Dict, List, Optional, Tuple

CAPITAL = 200000.0
CASH_YIELD_ANNUAL = 0.018
GOAL_PCT = 0.20

GRID_PCT = 0.02
TAKE = 0.02
TRAIL = 0.014
FEE_B = 0.0010
FEE_S = 0.0015
MA60_LEN = 60
IDLE_REENTRY_DAYS = 5
IDLE_REENTRY_RETRY = 3

ANCHOR_DATE_DEFAULT = "2026-12-18"
MAIN_ANCHOR_EQUITY_FALLBACK = 200518.48

STOCKS_3: List[Tuple[str, str]] = [
    ("002600", "领益智造"),
    ("600989", "宝丰能源"),
    ("002027", "分众传媒"),
]

STOCKS_4: List[Tuple[str, str]] = [
    ("002600", "领益智造"),
    ("600989", "宝丰能源"),
    ("002027", "分众传媒"),
    ("002532", "天山铝业"),
]

ALL_NAMES = dict(STOCKS_4)


def arm_px(buy: float) -> float:
    return math.ceil(round(buy * (1.0 + TAKE) / (1.0 - TRAIL), 4) * 100.0) / 100.0


def lots(amount: float, price: float) -> int:
    if price <= 0:
        return 0
    return int(round(amount / price / 100.0)) * 100


def build_ma_gate(data: Dict[str, List[dict]], n: int = MA60_LEN) -> Dict[str, set]:
    g: Dict[str, set] = {}
    for c, rows in (data or {}).items():
        bad, closes = set(), []
        for r in rows:
            closes.append(r["close"])
            if len(closes) >= n and r["close"] < sum(closes[-n:]) / n:
                bad.add(r["date"])
        g[c] = bad
    return g


def new_stock_acc(code: str, last_close: float, name: str, alloc: float, unit: float) -> dict:
    return {
        "code": code,
        "name": name,
        "alloc": float(alloc),
        "unit": float(unit),
        "status": "empty",
        "cash": float(alloc),
        "batches": [],
        "grid_prices": [],
        "last_add_price": 0.0,
        "used_units": 0,
        "pending_first_price": round(float(last_close), 2),
        "closed": [],
        "trades": [],
        "processed_date": "",
        "idle_days": 0,
        "last_clear_price": 0.0,
        "stopped": False,
        "pending_clear": False,
        "gate_block": False,
    }


def step_acc(acc: dict, r: dict, grids: int, ma_gate: Dict[str, set], gate_on: bool = True) -> None:
    _u = float(acc["unit"])
    _cap = _u * grids
    dt, o, h, l, c = r["date"], r["open"], r["high"], r["low"], r["close"]
    frozen = (l == h) and abs(r.get("pct", 0.0)) >= 9.7
    frozen_up = frozen and (r.get("pct", 0.0) or 0.0) > 0
    frozen_dn = frozen and (r.get("pct", 0.0) or 0.0) < 0
    sh_before = sum(b["shares"] for b in acc["batches"])

    if acc.get("stopped"):
        if acc.get("pending_clear") and acc["batches"]:
            _px = c
            _qty = sum(b["shares"] for b in acc["batches"])
            _real = sum((_px - b["price"]) * b["shares"] for b in acc["batches"])
            acc["cash"] += _qty * _px * (1.0 - FEE_S)
            acc["closed"].append(round(_real, 2))
            acc["trades"].append({
                "buy_date": "-", "buy_price": None,
                "sell_date": dt, "sell_price": _px, "shares": _qty,
                "gross": round(_real, 2), "fee": round(_qty * _px * FEE_S, 2),
                "reason": "年度达标清仓(T+1)",
            })
            acc["batches"] = []
            acc["grid_prices"] = []
            acc["used_units"] = 0
            acc["last_add_price"] = 0.0
            acc["status"] = "empty"
        acc["pending_clear"] = False
        acc["pending_first_price"] = round(c, 2)
        acc["processed_date"] = dt
        return

    just_opened = False
    _gate = bool(gate_on and (dt in ma_gate.get(acc["code"], ())))

    if acc["status"] == "empty":
        px = acc["pending_first_price"]
        if _gate:
            acc["pending_first_price"] = round(c, 2)
        elif frozen_up:
            pass
        elif l <= px:
            sh = lots(_u, px)
            fill = min(px, o)
            cost = sh * fill * (1.0 + FEE_B)
            if sh > 0 and cost <= acc["cash"]:
                acc["cash"] -= cost
                acc["batches"] = [{"date": dt, "price": fill, "shares": sh, "hi": h, "qualified": False}]
                acc["grid_prices"] = [px]
                acc["last_add_price"] = round(fill, 2)
                acc["used_units"] = 1
                acc["status"] = "initial"
                just_opened = True
        else:
            acc["pending_first_price"] = round(c, 2)

    if acc["status"] != "empty":
        _anchor = round(acc["pending_first_price"] if just_opened else acc["last_add_price"], 2)
        while acc["used_units"] < grids and (not frozen_up) and (not _gate):
            bp = round(_anchor * (1.0 - GRID_PCT), 2)
            if l > bp:
                break
            sh = lots(_u, bp)
            fill = min(bp, o)
            cost = sh * fill * (1.0 + FEE_B)
            held = sum(b["shares"] * b["price"] for b in acc["batches"])
            if held + sh * fill > _cap + 1.0:
                left = _cap - held
                sh2 = int(left / (fill * (1.0 + FEE_B)) / 100.0) * 100
                if sh2 > 0 and held + sh2 * fill <= _cap + 1.0:
                    sh = sh2
                    cost = sh * fill * (1.0 + FEE_B)
                else:
                    break
            if sh <= 0 or cost > acc["cash"]:
                break
            acc["cash"] -= cost
            acc["batches"].append({"date": dt, "price": fill, "shares": sh, "hi": h, "qualified": False})
            acc["last_add_price"] = round(fill, 2)
            _anchor = bp
            acc["grid_prices"].append(bp)
            acc["used_units"] += 1

        if not frozen_dn:
            for i in range(len(acc["batches"]) - 1, -1, -1):
                b = acc["batches"][i]
                if b["date"] == dt:
                    continue
                trig = arm_px(b["price"])
                b["hi"] = h
                b["qualified"] = (h >= trig)
                if not b["qualified"]:
                    continue
                rt = round(b["hi"] * (1.0 - TRAIL), 2)
                if l > rt:
                    continue
                qu = lots(_u, rt)
                if qu <= 0:
                    continue
                qty = b["shares"] if b["shares"] < qu else qu
                realized = (rt - b["price"]) * qty
                acc["cash"] += qty * rt * (1.0 - FEE_S)
                acc["closed"].append(round(realized, 2))
                acc["trades"].append({
                    "buy_date": b["date"], "buy_price": b["price"],
                    "sell_date": dt, "sell_price": rt, "shares": qty,
                    "gross": round(realized, 2),
                    "fee": round(qty * rt * FEE_S + qty * b["price"] * FEE_B, 2),
                    "reason": "移动止盈",
                })
                b["shares"] -= qty
                if b["shares"] <= 0:
                    acc["batches"].pop(i)
                if len(acc["grid_prices"]) > 1:
                    acc["grid_prices"].pop()
                    acc["last_add_price"] = (
                        round(acc["batches"][-1]["price"], 2)
                        if acc["batches"]
                        else acc["grid_prices"][-1]
                    )
                acc["used_units"] = max(0, acc["used_units"] - 1)
                break

    if acc["status"] == "empty":
        acc["idle_days"] = 0
    elif not acc["batches"]:
        if sh_before > 0:
            acc["idle_days"] = 0
            num = den = 0.0
            for t in acc["trades"]:
                if t.get("sell_date") == dt and t.get("sell_price"):
                    num += t["sell_price"] * t["shares"]
                    den += t["shares"]
            if den:
                acc["last_clear_price"] = round(num / den, 3)
        else:
            acc["idle_days"] += 1
        n = acc["idle_days"]
        if n >= IDLE_REENTRY_DAYS and (
            n == IDLE_REENTRY_DAYS or (n - IDLE_REENTRY_DAYS) % IDLE_REENTRY_RETRY == 0
        ):
            anchor = round(c / (1.0 - GRID_PCT), 2)
            acc["last_add_price"] = anchor
            acc["grid_prices"] = [anchor]
    else:
        acc["idle_days"] = 0

    acc["processed_date"] = dt
    acc["gate_block"] = _gate


def simulate_book(
    mode: str,
    stocks_spec: List[Tuple[str, str]],
    data: Dict[str, List[dict]],
    ma_gate: Dict[str, set],
    anchor_date: str,
    end_date: Optional[str] = None,
    unit_amt: float = 0.0,
    grids: int = 5,
    exposure: float = 0.80,
    max_pool_util: float = 0.95,
    init_cap: float = CAPITAL,
    goal_pct: float = GOAL_PCT,
    cash_rate: float = CASH_YIELD_ANNUAL,
) -> dict:
    codes = [c for c, _ in stocks_spec]
    names = dict(stocks_spec)
    by_dt = {c: {r["date"]: r for r in data.get(c, [])} for c in codes}
    all_dates = sorted(set().union(*[by_dt[c].keys() for c in codes])) if codes else []

    anchor_closes: Dict[str, float] = {}
    actual_anchor = anchor_date
    for c in codes:
        prev = [r for r in data.get(c, []) if r["date"] <= anchor_date]
        if prev:
            anchor_closes[c] = prev[-1]["close"]
            actual_anchor = prev[-1]["date"]
        elif data.get(c):
            anchor_closes[c] = data[c][0]["open"]
        else:
            anchor_closes[c] = 0.0

    is_shared = (mode == "shared_pool")
    accs: Dict[str, dict] = {}
    per_cap = init_cap / len(codes)
    u = unit_amt if unit_amt > 0 else (per_cap * exposure / grids)
    for c in codes:
        acc = new_stock_acc(c, anchor_closes[c], names[c], init_cap if is_shared else per_cap, u)
        if is_shared:
            acc["cash"] = 0.0
        accs[c] = acc

    pool_cash = init_cap
    last_close = dict(anchor_closes)
    stopped = False
    goal_target = init_cap * (1.0 + goal_pct)

    sim_dates = [d for d in all_dates if d > anchor_date and (not end_date or d <= end_date)]
    peak = init_cap
    max_dd = 0.0
    cash_interest = 0.0
    util_sum = 0.0
    curve = [{"date": actual_anchor, "equity": round(init_cap, 2), "ret_pct": 0.0}]

    for dt in sim_dates:
        if is_shared:
            for c in codes:
                r = by_dt[c].get(dt)
                if r is None:
                    continue
                last_close[c] = r["close"]
                cur_mv = sum(sum(b["shares"] for b in accs[x]["batches"]) * last_close[x] for x in codes)
                cur_eq = pool_cash + cur_mv
                avail = max(0.0, pool_cash - cur_eq * (1.0 - max_pool_util))
                accs[c]["cash"] = avail
                step_acc(accs[c], r, grids=grids, ma_gate=ma_gate, gate_on=True)
                pool_cash += accs[c]["cash"] - avail
                accs[c]["cash"] = 0.0
            tot_cash = pool_cash
        else:
            for c in codes:
                r = by_dt[c].get(dt)
                if r is None:
                    continue
                last_close[c] = r["close"]
                step_acc(accs[c], r, grids=grids, ma_gate=ma_gate, gate_on=True)
            tot_cash = sum(accs[c]["cash"] for c in codes)

        tot_mv = sum(sum(b["shares"] for b in accs[c]["batches"]) * last_close[c] for c in codes)
        tot_eq = tot_cash + tot_mv

        if goal_pct and (not stopped) and tot_eq >= goal_target:
            stopped = True
            for c in codes:
                acc = accs[c]
                acc["stopped"] = True
                keep = []
                for b in acc["batches"]:
                    if b["date"] == dt:
                        keep.append(b)
                    else:
                        px = last_close[c]
                        qty = b["shares"]
                        proceeds = qty * px * (1.0 - FEE_S)
                        if is_shared:
                            pool_cash += proceeds
                        else:
                            acc["cash"] += proceeds
                        acc["trades"].append({"sell_date": dt, "shares": qty, "reason": "周期达标清仓"})
                acc["batches"] = keep
                if keep:
                    acc["pending_clear"] = True
                else:
                    acc["status"] = "empty"
                    acc["grid_prices"] = []
                    acc["used_units"] = 0
            tot_cash = pool_cash if is_shared else sum(accs[c]["cash"] for c in codes)
            tot_mv = sum(sum(b["shares"] for b in accs[c]["batches"]) * last_close[c] for c in codes)
            tot_eq = tot_cash + tot_mv

        if tot_eq > peak:
            peak = tot_eq
        dd = (tot_eq / peak - 1.0) if peak > 0 else 0.0
        if dd < max_dd:
            max_dd = dd

        cash_interest += tot_cash * (cash_rate / 252.0)
        util_sum += (tot_mv / tot_eq) if tot_eq > 0 else 0.0
        curve.append({
            "date": dt,
            "equity": round(tot_eq, 2),
            "ret_pct": round((tot_eq / init_cap - 1.0) * 100.0, 2),
        })

    tot_cash = pool_cash if is_shared else sum(accs[c]["cash"] for c in codes)
    tot_mv = sum(sum(b["shares"] for b in accs[c]["batches"]) * last_close[c] for c in codes)
    tot_eq = tot_cash + tot_mv
    days_run = len(sim_dates)
    cur_util = (tot_mv / tot_eq) if tot_eq > 0 else 0.0
    avg_util = (util_sum / days_run) if days_run > 0 else 0.0
    trades_cnt = sum(len(accs[c]["trades"]) for c in codes)

    stock_rows = []
    for c in codes:
        acc = accs[c]
        shares = sum(b["shares"] for b in acc["batches"])
        px = last_close[c]
        mv = round(shares * px, 2)
        if stopped:
            next_buy = None
        elif acc["status"] == "empty":
            next_buy = acc.get("pending_first_price")
        elif acc["used_units"] < grids and acc.get("last_add_price"):
            next_buy = round(acc["last_add_price"] * (1.0 - GRID_PCT), 2)
        else:
            next_buy = None
        next_sell = None
        if acc["batches"]:
            min_p = min(b["price"] for b in acc["batches"])
            next_sell = round(min_p * (1.0 + TAKE), 2)
        stock_rows.append({
            "code": c,
            "name": names[c],
            "status": acc["status"],
            "close": round(px, 2),
            "shares": shares,
            "mv": mv,
            "used_units": acc["used_units"],
            "max_units": grids,
            "next_buy": next_buy,
            "next_sell": next_sell,
            "gate_block": bool(acc.get("gate_block")),
            "trades": len(acc["trades"]),
        })

    return {
        "as_of": sim_dates[-1] if sim_dates else actual_anchor,
        "days_run": days_run,
        "equity": round(tot_eq, 2),
        "cash": round(tot_cash, 2),
        "mv": round(tot_mv, 2),
        "ret_trade_pct": round((tot_eq / init_cap - 1.0) * 100.0, 2),
        "ret_with_cash_pct": round(((tot_eq + cash_interest) / init_cap - 1.0) * 100.0, 2),
        "cash_interest": round(cash_interest, 2),
        "max_dd_pct": round(max_dd * 100.0, 2),
        "cur_util_pct": round(cur_util * 100.0, 1),
        "avg_util_pct": round(avg_util * 100.0, 1),
        "trades": trades_cnt,
        "stopped": stopped,
        "curve": curve[-90:],
        "stocks": stock_rows,
    }


def build_shadow_section(
    kline_map: Dict[str, List[dict]],
    main_summary: dict,
    main_curve: List[dict],
    anchor_date: str = ANCHOR_DATE_DEFAULT,
) -> dict:
    ma_gate = build_ma_gate(kline_map, n=MA60_LEN)

    b2 = simulate_book(
        mode="shared_pool",
        stocks_spec=STOCKS_3,
        data=kline_map,
        ma_gate=ma_gate,
        anchor_date=anchor_date,
        unit_amt=CAPITAL * 0.80 / 3.0 / 5.0,
        grids=7,
        max_pool_util=0.95,
    )
    d4 = simulate_book(
        mode="isolated",
        stocks_spec=STOCKS_4,
        data=kline_map,
        ma_gate=ma_gate,
        anchor_date=anchor_date,
        unit_amt=CAPITAL * 0.80 / 4.0 / 5.0,
        grids=5,
        exposure=0.80,
    )

    main_anchor_eq = MAIN_ANCHOR_EQUITY_FALLBACK
    for pt in main_curve or []:
        if pt.get("date") == anchor_date and pt.get("equity"):
            main_anchor_eq = float(pt["equity"])
            break

    main_eq = float(main_summary.get("live_equity") or main_anchor_eq)
    main_period_ret = round((main_eq / main_anchor_eq - 1.0) * 100.0, 2) if main_anchor_eq > 0 else 0.0

    return {
        "anchor_date": anchor_date,
        "as_of": max(b2["as_of"], d4["as_of"]),
        "days_run": max(b2["days_run"], d4["days_run"]),
        "main_anchor_equity": round(main_anchor_eq, 2),
        "compare": [
            {
                "id": "A",
                "name": "主盘 A（现役3股分桶）",
                "equity": round(main_eq, 2),
                "ret_trade_pct": main_period_ret,
                "ret_with_cash_pct": None,
                "max_dd_pct": main_summary.get("max_drawdown_pct", 0.0),
                "cur_util_pct": main_summary.get("position_pct", 0.0),
                "avg_util_pct": None,
                "trades": main_summary.get("trade_count", 0),
            },
            {
                "id": "B2",
                "name": "影子盘 B2（3股共用池·7档）",
                "equity": b2["equity"],
                "ret_trade_pct": b2["ret_trade_pct"],
                "ret_with_cash_pct": b2["ret_with_cash_pct"],
                "max_dd_pct": b2["max_dd_pct"],
                "cur_util_pct": b2["cur_util_pct"],
                "avg_util_pct": b2["avg_util_pct"],
                "trades": b2["trades"],
            },
            {
                "id": "D",
                "name": "影子盘 D（4股分桶·≤32元）",
                "equity": d4["equity"],
                "ret_trade_pct": d4["ret_trade_pct"],
                "ret_with_cash_pct": d4["ret_with_cash_pct"],
                "max_dd_pct": d4["max_dd_pct"],
                "cur_util_pct": d4["cur_util_pct"],
                "avg_util_pct": d4["avg_util_pct"],
                "trades": d4["trades"],
            },
        ],
        "books": {
            "B2": b2,
            "D": d4,
        },
        "note": "云端按腾讯不复权日线自 2026-12-18 起自动推进（MA60 闸门 + 5 日空仓重入 + 1.8% 货基单列），零改动现役主盘。",
    }
