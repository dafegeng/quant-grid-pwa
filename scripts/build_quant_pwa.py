#!/usr/bin/env python3
r"""
build_quant_pwa.py — 云端量化模拟盘只读监控 + 双源收盘核对 + AES-256-GCM 加密打包器 | v1.0 | 2026-12-19
========================================================================================================
遵循 01_量化部 铁律：
- 机器永不下单，纯只读监控，绝不修改本地/云端历史账本规则；
- 仅访问白名单公开行情源（quotes.sina.cn + web.ifzq.gtimg.cn），禁用重定向（allow_redirects=False），单次请求 <= 10 次；
- 双源收盘价独立交叉核对（容差 <= 0.01 元）；
- 标注 002027 幻影 1,900 股核查备注与“未计 1-tick 滑点 948 元”对外口径；
- 产出 docs/data.enc.json 全程 AES-256-GCM 加密，无口令零明文泄露。
"""

import sys

sys.dont_write_bytecode = True

import argparse
import base64
import datetime
import json
import os
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

sys.path.insert(0, str(Path(__file__).resolve().parent))
import shadow_engine  # noqa: E402

ALLOWED_HOSTS = frozenset(["quotes.sina.cn", "web.ifzq.gtimg.cn"])
MAX_REQUESTS = 10
TIMEOUT_S = 12
EXT_TOLERANCE = 0.01
ITERATIONS = 200_000
TZ_CN = datetime.timezone(datetime.timedelta(hours=8))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"


def derive_key(passphrase: str, salt: bytes, iterations: int = ITERATIONS) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=iterations,
    )
    return kdf.derive(passphrase.encode("utf-8"))


def encrypt_json(obj: dict, passphrase: str) -> dict:
    salt = os.urandom(16)
    iv = os.urandom(12)
    key = derive_key(passphrase, salt, ITERATIONS)
    plain = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ct = AESGCM(key).encrypt(iv, plain, None)
    return {
        "v": 1,
        "alg": "AES-256-GCM",
        "kdf": "PBKDF2-SHA256",
        "iter": ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "iv": base64.b64encode(iv).decode("ascii"),
        "ct": base64.b64encode(ct).decode("ascii"),
    }


def decrypt_json(enc_obj: dict, passphrase: str) -> dict:
    salt = base64.b64decode(enc_obj["salt"])
    iv = base64.b64decode(enc_obj["iv"])
    ct = base64.b64decode(enc_obj["ct"])
    iters = int(enc_obj.get("iter", ITERATIONS))
    key = derive_key(passphrase, salt, iters)
    plain = AESGCM(key).decrypt(iv, ct, None)
    return json.loads(plain.decode("utf-8"))


def market_symbol(code: str) -> str:
    return ("sz" if str(code).startswith(("0", "3")) else "sh") + str(code)


class SafeMarketFetcher:
    def __init__(self, max_requests: int = MAX_REQUESTS):
        self.max_requests = max_requests
        self.count = 0

    def _get(self, url: str, params: Optional[dict] = None) -> Tuple[Optional[str], str]:
        host = (urlparse(url).hostname or "").lower()
        if host not in ALLOWED_HOSTS:
            return None, f"Blocked host: {host}"
        if self.count >= self.max_requests:
            return None, "Request cap reached"
        self.count += 1
        try:
            r = requests.get(
                url,
                params=params,
                timeout=TIMEOUT_S,
                allow_redirects=False,
                headers={"User-Agent": UA},
            )
            if 300 <= r.status_code < 400:
                return None, f"Redirect blocked ({r.status_code})"
            r.raise_for_status()
            return r.text, "OK"
        except Exception as e:
            return None, f"{type(e).__name__}: {str(e)[:80]}"

    def fetch_sina_latest(self, code: str) -> Tuple[Optional[dict], str]:
        url = "https://quotes.sina.cn/cn/api/jsonp_v2.php/=/CN_MarketDataService.getKLineData"
        params = {"symbol": market_symbol(code), "scale": "240", "ma": "no", "datalen": "5"}
        text, err = self._get(url, params=params)
        if not text:
            return None, err
        try:
            s = text.strip()
            if "=(" in s:
                s = s.split("=(", 1)[1]
            if ");" in s:
                s = s.rsplit(");", 1)[0]
            elif s.endswith(")"):
                s = s[:-1]
            arr = json.loads(s)
            if not isinstance(arr, list) or not arr:
                return None, "Empty rows"
            last = arr[-1]
            prev = arr[-2] if len(arr) >= 2 else None
            close_p = round(float(last["close"]), 4)
            prev_close = round(float(prev["close"]), 4) if prev else close_p
            return {
                "date": str(last["day"])[:10],
                "open": round(float(last["open"]), 4),
                "high": round(float(last["high"]), 4),
                "low": round(float(last["low"]), 4),
                "close": close_p,
                "prev_close": prev_close,
                "pct": round((close_p / prev_close - 1.0) * 100.0, 2) if prev_close > 0 else 0.0,
            }, "OK"
        except Exception as e:
            return None, f"ParseError: {str(e)[:60]}"

    def fetch_tencent_kline(self, code: str, count: int = 240) -> Tuple[Optional[List[dict]], str]:
        sym = market_symbol(code)
        url = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
        params = {"param": f"{sym},day,,,{count},"}
        text, err = self._get(url, params=params)
        if not text:
            return None, err
        try:
            obj = json.loads(text)
            node = (obj.get("data") or {}).get(sym) or {}
            raw_rows = node.get("day") or node.get("qfqday") or []
            if not isinstance(raw_rows, list) or not raw_rows:
                return None, "Empty rows"
            out: List[dict] = []
            prev_c = None
            for it in raw_rows:
                o, c, h, l = round(float(it[1]), 4), round(float(it[2]), 4), round(float(it[3]), 4), round(float(it[4]), 4)
                pct = round((c / prev_c - 1.0) * 100.0, 2) if prev_c and prev_c > 0 else 0.0
                out.append({
                    "date": str(it[0])[:10],
                    "open": o,
                    "close": c,
                    "high": h,
                    "low": l,
                    "prev_close": prev_c if prev_c is not None else c,
                    "pct": pct,
                })
                prev_c = c
            return out, "OK"
        except Exception as e:
            return None, f"ParseError: {str(e)[:60]}"

    def fetch_tencent_latest(self, code: str) -> Tuple[Optional[dict], str]:
        rows, err = self.fetch_tencent_kline(code, count=5)
        if not rows:
            return None, err
        return rows[-1], "OK"


def build_dashboard(ledger_payload: dict, fetcher: SafeMarketFetcher, offline: bool = False) -> dict:
    now_str = datetime.datetime.now(TZ_CN).strftime("%Y-%m-%d %H:%M:%S")
    la = ledger_payload.get("live_account") or {}
    stocks_map = la.get("stocks") or {}
    processed_date = str(la.get("processed_date") or "")[:10]
    scheme = str(la.get("scheme") or "⑤ A+C+D")

    # 汇总历史净值曲线（按日期聚合各股票 daily_log.equity）
    by_date: Dict[str, float] = {}
    for _, acc in stocks_map.items():
        for rec in acc.get("daily_log") or []:
            dt = str(rec.get("date") or "")[:10]
            if dt:
                by_date[dt] = round(by_date.get(dt, 0.0) + float(rec.get("equity", 0.0)), 2)

    curve = [{"date": dt, "equity": by_date[dt]} for dt in sorted(by_date.keys())]
    initial_capital = round(sum(float(a.get("alloc", 0.0)) for a in stocks_map.values()), 2) or 200000.0

    stock_cards: List[dict] = []
    recent_trades: List[dict] = []
    source_checks: List[dict] = []
    tencent_klines: Dict[str, List[dict]] = {}

    total_cash = 0.0
    total_mv = 0.0
    total_ledger_eq = 0.0
    latest_mkt_date = processed_date

    for code, acc in sorted(stocks_map.items()):
        name = str(acc.get("name") or code)
        alloc = round(float(acc.get("alloc", 0.0)), 2)
        cash = round(float(acc.get("cash", 0.0)), 2)
        batches = acc.get("batches") or []
        dlog = acc.get("daily_log") or []
        last_log = dlog[-1] if dlog else {}
        ledger_close = round(float(last_log.get("close", 0.0)), 4)
        ledger_eq = round(float(last_log.get("equity", cash)), 2)

        shares = sum(int(b.get("shares", 0)) for b in batches)
        cost_sum = sum(int(b.get("shares", 0)) * float(b.get("price", 0.0)) for b in batches)
        avg_cost = round(cost_sum / shares, 4) if shares > 0 else 0.0

        sina_q, sina_err = (None, "offline") if offline else fetcher.fetch_sina_latest(code)
        qq_rows, qq_err = (None, "offline") if offline else fetcher.fetch_tencent_kline(code, count=240)
        if qq_rows:
            tencent_klines[code] = qq_rows
        qq_q = qq_rows[-1] if qq_rows else None

        # 选定最新展示价：优先新浪，次选腾讯，最后回退账本末日收盘
        mkt = sina_q or qq_q
        live_close = mkt["close"] if mkt else ledger_close
        live_date = mkt["date"] if mkt else processed_date
        live_pct = mkt["pct"] if mkt else 0.0
        if live_date and live_date > latest_mkt_date:
            latest_mkt_date = live_date

        # 双源收盘价核对
        diff = None
        check_ok = True
        check_note = "离线回退账本" if offline else ""
        if sina_q and qq_q and sina_q["date"] == qq_q["date"]:
            diff = round(abs(sina_q["close"] - qq_q["close"]), 4)
            check_ok = diff <= EXT_TOLERANCE + 1e-6
            check_note = "双源一致" if check_ok else f"偏差超限({diff:.4f})"
        elif sina_q and not qq_q:
            check_note = f"仅新浪({qq_err})"
        elif qq_q and not sina_q:
            check_note = f"仅腾讯({sina_err})"
        elif not offline:
            check_ok = False
            check_note = f"双源失败({sina_err})"

        source_checks.append({
            "code": code,
            "name": name,
            "date": live_date,
            "sina": sina_q["close"] if sina_q else None,
            "tencent": qq_q["close"] if qq_q else None,
            "ledger": ledger_close,
            "diff": diff,
            "ok": check_ok,
            "note": check_note,
        })

        mv = round(shares * live_close, 2)
        eq = round(cash + mv, 2)
        float_pnl = round(mv - cost_sum, 2) if shares > 0 else 0.0
        float_pct = round((live_close / avg_cost - 1.0) * 100.0, 2) if avg_cost > 0 else 0.0

        total_cash += cash
        total_mv += mv
        total_ledger_eq += ledger_eq

        # 网格参考档位（只读参考，机器永不下单）
        last_add = float(acc.get("last_add_price") or 0.0)
        pending_first = float(acc.get("pending_first_price") or 0.0)
        next_buy_ref = None
        if len(batches) == 0 and pending_first > 0:
            next_buy_ref = round(pending_first, 2)
        elif len(batches) < 5 and last_add > 0:
            next_buy_ref = round(last_add * 0.98, 2)

        next_sell_ref = None
        if batches:
            min_batch_p = min(float(b.get("price", 0.0)) for b in batches)
            if min_batch_p > 0:
                next_sell_ref = round(min_batch_p * 1.02, 2)

        buy_touched = bool(mkt and next_buy_ref and mkt["low"] <= next_buy_ref)
        sell_touched = bool(mkt and next_sell_ref and mkt["high"] >= next_sell_ref)

        notes = []
        if code == "002027":
            notes.append("审计备注：含已登记结案的幻影 1,900 股口径说明，模拟触发卖出时单列标注不计实盘统计")
        if buy_touched:
            notes.append(f"今日最低 {mkt['low']:.2f} 触及买档参考 {next_buy_ref:.2f}")
        if sell_touched:
            notes.append(f"今日最高 {mkt['high']:.2f} 触及卖档参考 {next_sell_ref:.2f}")

        closed_sum = round(sum(float(x) for x in (acc.get("closed") or [])), 2)

        stock_cards.append({
            "code": code,
            "name": name,
            "alloc": alloc,
            "cash": cash,
            "shares": shares,
            "batch_count": len(batches),
            "max_batches": 5,
            "avg_cost": avg_cost,
            "live_close": live_close,
            "live_date": live_date,
            "live_pct": live_pct,
            "high": mkt["high"] if mkt else None,
            "low": mkt["low"] if mkt else None,
            "mv": mv,
            "equity": eq,
            "float_pnl": float_pnl,
            "float_pct": float_pct,
            "closed_gross": closed_sum,
            "next_buy_ref": next_buy_ref,
            "next_sell_ref": next_sell_ref,
            "buy_touched": buy_touched,
            "sell_touched": sell_touched,
            "batches": [
                {
                    "date": str(b.get("date") or ""),
                    "price": round(float(b.get("price", 0.0)), 3),
                    "shares": int(b.get("shares", 0)),
                }
                for b in batches
            ],
            "notes": notes,
        })

        for tr in acc.get("trades") or []:
            recent_trades.append({
                "code": code,
                "name": name,
                "buy_date": str(tr.get("buy_date") or ""),
                "buy_price": round(float(tr.get("buy_price", 0.0)), 3),
                "sell_date": str(tr.get("sell_date") or ""),
                "sell_price": round(float(tr.get("sell_price", 0.0)), 3),
                "shares": int(tr.get("shares", 0)),
                "gross": round(float(tr.get("gross", 0.0)), 2),
                "fee": round(float(tr.get("fee", 0.0)), 2),
                "reason": str(tr.get("reason") or ""),
            })

    total_cash = round(total_cash, 2)
    total_mv = round(total_mv, 2)
    live_total_equity = round(total_cash + total_mv, 2)
    total_ledger_eq = round(total_ledger_eq, 2)

    # 若云端行情日期更新于账本日期，追加一个实时估值点到曲线尾部
    if latest_mkt_date and (not curve or latest_mkt_date > curve[-1]["date"]):
        curve.append({"date": latest_mkt_date, "equity": live_total_equity, "estimated": True})

    peak = 0.0
    max_dd = 0.0
    for pt in curve:
        eq_v = float(pt["equity"])
        if eq_v > peak:
            peak = eq_v
        if peak > 0:
            dd = (eq_v / peak - 1.0) * 100.0
            if dd < max_dd:
                max_dd = dd

    cum_return_pct = round((live_total_equity / initial_capital - 1.0) * 100.0, 2) if initial_capital > 0 else 0.0
    position_pct = round((total_mv / live_total_equity) * 100.0, 1) if live_total_equity > 0 else 0.0

    recent_trades.sort(key=lambda x: (x["sell_date"], x["code"]), reverse=True)
    all_checks_ok = all(c["ok"] for c in source_checks) if source_checks else False

    summary_obj = {
        "initial_capital": initial_capital,
        "live_equity": live_total_equity,
        "ledger_equity": total_ledger_eq,
        "equity_delta_vs_ledger": round(live_total_equity - total_ledger_eq, 2),
        "cash": total_cash,
        "market_value": total_mv,
        "position_pct": position_pct,
        "cum_return_pct": cum_return_pct,
        "max_drawdown_pct": round(max_dd, 2),
        "trade_count": len(recent_trades),
    }

    # 影子盘并行模拟（B2 3股共用池 + D 4股分桶）：复用已抓取的 3 只腾讯日线，仅补抓 002532（+1 次请求）
    shadow_section = None
    if not offline:
        now_cn = datetime.datetime.now(TZ_CN)
        today_cn = now_cn.strftime("%Y-%m-%d")
        before_close = (now_cn.hour < 15) or (now_cn.hour == 15 and now_cn.minute < 5)
        for scode, _ in shadow_engine.STOCKS_4:
            if scode not in tencent_klines:
                srows, _ = fetcher.fetch_tencent_kline(scode, count=240)
                if srows:
                    tencent_klines[scode] = srows
        if all(scode in tencent_klines for scode, _ in shadow_engine.STOCKS_4):
            closed_klines = {}
            for scode, rows in tencent_klines.items():
                if before_close and rows and rows[-1]["date"] == today_cn:
                    closed_klines[scode] = rows[:-1]
                else:
                    closed_klines[scode] = rows
            shadow_section = shadow_engine.build_shadow_section(closed_klines, summary_obj, curve)

    return {
        "updated_at": now_str,
        "ledger_synced_at": ledger_payload.get("synced_at", ""),
        "processed_date": processed_date,
        "market_date": latest_mkt_date,
        "scheme": scheme,
        "summary": summary_obj,
        "health": {
            "dual_source_ok": all_checks_ok,
            "requests_used": fetcher.count,
            "ledger_lagging": bool(latest_mkt_date and processed_date and latest_mkt_date > processed_date),
            "checks": source_checks,
        },
        "stocks": stock_cards,
        "trades": recent_trades[:30],
        "curve": curve[-90:],
        "shadow": shadow_section,
        "disclaimers": [
            "本看板为 01_量化部 方案⑤模拟盘只读监控，机器永不下单，不构成实盘交易建议。",
            "回测/模拟对外口径：未计 1-tick 滑点（全年约 948 元）与单笔 5 元最低佣金。",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Build encrypted Quant Grid PWA payload")
    parser.add_argument("--ledger", default="data/ledger.enc.json", help="Encrypted ledger input")
    parser.add_argument("--out", default="docs/data.enc.json", help="Encrypted PWA output")
    parser.add_argument("--offline", action="store_true", help="Skip live network fetch (local test)")
    args = parser.parse_args()

    passphrase = os.environ.get("QUANT_PASSPHRASE", "").strip()
    if not passphrase:
        print("[ERROR] 环境变量 QUANT_PASSPHRASE 未设置。")
        return 1

    ledger_path = Path(args.ledger)
    if not ledger_path.is_file():
        print(f"[ERROR] 找不到加密账本：{ledger_path}")
        return 2

    enc_ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    ledger_payload = decrypt_json(enc_ledger, passphrase)

    fetcher = SafeMarketFetcher(max_requests=MAX_REQUESTS)
    dashboard = build_dashboard(ledger_payload, fetcher, offline=args.offline)
    enc_out = encrypt_json(dashboard, passphrase)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(enc_out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    s = dashboard["summary"]
    print(
        f"[OK] Built {out_path} ({out_path.stat().st_size} B) | "
        f"market_date={dashboard['market_date']} | live_equity={s['live_equity']:.2f} | "
        f"requests={dashboard['health']['requests_used']} | dual_ok={dashboard['health']['dual_source_ok']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
