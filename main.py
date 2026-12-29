import time
import requests
import pandas as pd
from datetime import datetime, timezone, timedelta
from collections import deque
import json

# ==================== 配置区 ====================
SERVERCHAN_SENDKEY = "SCT440554TBR9un4ZZPUOu6r28LJvNDpY8"

SYMBOLS = ["BTC-USDT", "ETH-USDT"]
CHECK_INTERVAL = 20
MIN_BUY_SELL_RATIO = 2.8
MIN_SELL_BUY_RATIO = 2.8

NEAR_LOWER_15 = 0.30
NEAR_MID_15 = 0.20
NEAR_UPPER_15 = 0.35
NEAR_LOWER_5 = 0.20
NEAR_LOWER_3 = 0.18

SIGNAL_COOLDOWN = 180
PRICE_DIFF_LIMIT = 0.15
BBW_RANGE_THRESHOLD = 2.2

# ========== 模拟配置 ==========
SIM_ORDER_SIZE_USDC = 5.0
SIM_ENTRY_PRICE = 0.50          # 先固定，后续可改实时盘口
HK_TZ = timezone(timedelta(hours=8))

states = {
    "BTC-USDT": {
        "pending": deque(),
        "stats_3m": {"win": 0, "total": 0},
        "stats_5m": {"win": 0, "total": 0},
        "last_long_price": 0, "last_short_price": 0,
        "last_long_time": 0, "last_short_time": 0,
        "sim_orders": deque(),
        "sim_pnl": 0.0,
        "sim_win": 0,
        "sim_total": 0,
    },
    "ETH-USDT": {
        "pending": deque(),
        "stats_3m": {"win": 0, "total": 0},
        "stats_5m": {"win": 0, "total": 0},
        "last_long_price": 0, "last_short_price": 0,
        "last_long_time": 0, "last_short_time": 0,
        "sim_orders": deque(),
        "sim_pnl": 0.0,
        "sim_win": 0,
        "sim_total": 0,
    }
}

def now_hk():
    return datetime.now(HK_TZ)

def send_wechat(title: str, content: str):
    url = f"https://sctapi.ftqq.com/{SERVERCHAN_SENDKEY}.send"
    data = {"title": title, "desp": content}
    try:
        resp = requests.post(url, data=data, timeout=10)
        print("微信提醒发送成功" if resp.json().get("code") == 0 else f"发送失败: {resp.text}")
    except Exception as e:
        print(f"微信发送异常: {e}")

def get_okx_orderbook(symbol):
    try:
        url = f"https://www.okx.com/api/v5/market/books?instId={symbol}&sz=10"
        data = requests.get(url, timeout=5).json()
        if data.get("code") != "0" or not data.get("data"):
            return 0, 0
        bids = sum(float(p) * float(q) for p, q, _, _ in data["data"][0]["bids"])
        asks = sum(float(p) * float(q) for p, q, _, _ in data["data"][0]["asks"])
        return bids, asks
    except Exception as e:
        print(f"{symbol} 订单簿错误: {e}")
        return 0, 0

def get_okx_klines(symbol, interval="15m", limit=100):
    try:
        url = f"https://www.okx.com/api/v5/market/candles?instId={symbol}&bar={interval}&limit={limit}"
        data = requests.get(url, timeout=5).json()
        if data.get("code") != "0" or not data.get("data"):
            raise ValueError("K线数据异常")
        rows = data["data"][::-1]
        df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "vol", "volCcy", "volCcyQuote", "confirm"])
        df["close"] = df["close"].astype(float)
        return df
    except Exception as e:
        print(f"{symbol} {interval} K线失败: {e}")
        return None

def get_current_price(symbol):
    try:
        url = f"https://www.okx.com/api/v5/market/ticker?instId={symbol}"
        data = requests.get(url, timeout=5).json()
        if data.get("code") == "0" and data.get("data"):
            return float(data["data"][0]["last"])
    except:
        pass
    return None

def calculate_bollinger(df, period=20, std=2):
    df = df.copy()
    df["ma"] = df["close"].rolling(period).mean()
    df["std"] = df["close"].rolling(period).std()
    df["upper"] = df["ma"] + std * df["std"]
    df["lower"] = df["ma"] - std * df["std"]
    return df

def get_bb_info(symbol, interval):
    df = get_okx_klines(symbol, interval)
    if df is None or len(df) < 30:
        return None
    df = calculate_bollinger(df)
    latest = df.iloc[-1]
    price = latest["close"]
    lower = latest["lower"]
    upper = latest["upper"]
    mid = latest["ma"]
    dist_lower = (price - lower) / price * 100 if price > 0 else 999
    dist_upper = (upper - price) / price * 100 if price > 0 else 999
    dist_mid = abs(price - mid) / price * 100 if price > 0 else 999
    bbw = (upper - lower) / mid * 100 if mid > 0 else 999
    is_ranging = bbw < BBW_RANGE_THRESHOLD
    return {
        "price": price, "lower": lower, "upper": upper, "mid": mid,
        "dist_lower": dist_lower, "dist_upper": dist_upper, "dist_mid": dist_mid,
        "bbw": bbw, "is_ranging": is_ranging
    }

def get_current_5m_window_start():
    now = int(time.time())
    return now - (now % 300)

def get_market_by_slug(slug: str):
    """从 Gamma 获取市场详情"""
    try:
        url = f"https://gamma-api.polymarket.com/markets/slug/{slug}"
        r = requests.get(url, timeout=6)
        if r.status_code == 200:
            return r.json()
    except Exception as e:
        print(f"获取市场 {slug} 失败: {e}")
    return None

def parse_json_field(value):
    """处理 Gamma 返回的字符串形式 JSON"""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    try:
        return json.loads(value)
    except:
        return []

def get_real_resolution(slug: str):
    """
    尝试获取 Polymarket 真实结算结果
    返回: ("Up", True) / ("Down", True) / (None, False)
    """
    data = get_market_by_slug(slug)
    if not data:
        return None, False

    closed = data.get("closed", False)
    status = (data.get("umaResolutionStatus") or data.get("resolutionStatus") or "").lower()

    outcomes = parse_json_field(data.get("outcomes"))
    prices = parse_json_field(data.get("outcomePrices"))

    # 已关闭 + 有明确 1/0 价格 → 视为已解析
    if closed and len(outcomes) >= 2 and len(prices) >= 2:
        try:
            p0 = float(prices[0])
            p1 = float(prices[1])
            if p0 >= 0.99:
                return outcomes[0], True          # 通常是 "Up"
            if p1 >= 0.99:
                return outcomes[1], True          # 通常是 "Down"
        except:
            pass

    # 有些市场用 status 字段
    if closed and "resolved" in status:
        # 再尝试一次
        if len(outcomes) >= 2 and len(prices) >= 2:
            try:
                if float(prices[0]) > 0.9:
                    return outcomes[0], True
                if float(prices[1]) > 0.9:
                    return outcomes[1], True
            except:
                pass

    return None, False

def place_sim_order(symbol, direction, price, ranging_count):
    state = states[symbol]
    name = "BTC" if "BTC" in symbol else "ETH"
    asset = "btc" if "BTC" in symbol else "eth"

    window_start = get_current_5m_window_start()
    slug = f"{asset}-updown-5m-{window_start}"

    market_info = get_market_by_slug(slug)
    question = market_info.get("question", f"{name} 5m Up/Down") if market_info else f"{name} 5m Up/Down"

    side = "Up" if direction == "long" else "Down"
    shares = SIM_ORDER_SIZE_USDC / SIM_ENTRY_PRICE

    order = {
        "time": now_hk(),
        "symbol": symbol,
        "direction": direction,
        "side": side,
        "entry_price_spot": price,
        "sim_entry": SIM_ENTRY_PRICE,
        "size_usdc": SIM_ORDER_SIZE_USDC,
        "shares": shares,
        "market_slug": slug,
        "question": question,
        "checked_3m": False,
        "checked_5m": False,
        "resolved": False,
        "resolution_source": None,      # "polymarket" 或 "spot_fallback"
    }

    state["sim_orders"].append(order)
    state["pending"].append({
        "time": now_hk(),
        "price": price,
        "direction": direction,
        "checked_3m": False,
        "checked_5m": False,
        "sim": True,
        "sim_order": order,
    })

    print(f"\n{'='*60}")
    print(f"【模拟下单 - 方案B】{name} {side} | {SIM_ORDER_SIZE_USDC} USDC")
    print(f"市场: {slug}")
    print(f"问题: {question}")
    print(f"现货价: {price:.2f} | 模拟成交价: {SIM_ENTRY_PRICE}")
    print(f"{'='*60}\n")

    title = f"【模拟下单】{name} {side} 5USDC"
    content = f"""
**时间**：{now_hk().strftime('%H:%M:%S')} (GMT+8)
**方向**：{side}
**金额**：{SIM_ORDER_SIZE_USDC} USDC
**现货价**：{price:.2f}
**市场Slug**：{slug}
**结算方式**：优先使用 Polymarket 真实结果
"""
    send_wechat(title, content)
    return order

def check_pending_signals(symbol):
    state = states[symbol]
    now = now_hk()
    current_price = get_current_price(symbol)
    if current_price is None:
        return
    remaining = deque()
    name = "BTC" if "BTC" in symbol else "ETH"

    for sig in state["pending"]:
        elapsed = (now - sig["time"]).total_seconds()
        direction_text = "做多" if sig["direction"] == "long" else "做空"
        is_sim = sig.get("sim", False)

        # ---------- 3分钟验证（仍用现货） ----------
        if not sig["checked_3m"] and elapsed >= 180:
            win = (current_price > sig["price"]) if sig["direction"] == "long" else (current_price < sig["price"])
            state["stats_3m"]["total"] += 1
            if win:
                state["stats_3m"]["win"] += 1
            sig["checked_3m"] = True
            rate = state["stats_3m"]["win"] / state["stats_3m"]["total"] * 100
            result = "成功 ✅" if win else "失败 ❌"
            send_wechat(f"【3分钟验证】{name} {direction_text}",
                        f"**结果**：{result}\n开仓价：{sig['price']:.2f}\n当前价：{current_price:.2f}\n3分钟成功率：{rate:.1f}%")
            print(f">>> {name} 3分钟验证: {result}")

        # ---------- 5分钟验证 + 真实结算 ----------
        if not sig["checked_5m"] and elapsed >= 300:
            sig["checked_5m"] = True
            win = None
            resolution_source = "spot_fallback"
            real_outcome = None

            if is_sim and "sim_order" in sig:
                order = sig["sim_order"]
                slug = order["market_slug"]

                # 优先尝试 Polymarket 真实结果
                real_outcome, resolved = get_real_resolution(slug)

                if resolved and real_outcome:
                    resolution_source = "polymarket"
                    # 判断我们买的方向是否正确
                    if order["side"].lower() == real_outcome.lower():
                        win = True
                    else:
                        win = False
                    print(f">>> 【Polymarket真实结算】{name} {order['side']} vs 实际 {real_outcome} → {'赢' if win else '输'}")
                else:
                    # 回退到现货判断
                    win = (current_price > sig["price"]) if sig["direction"] == "long" else (current_price < sig["price"])
                    print(f">>> 【回退现货结算】{name} 尚未拿到 Polymarket 结果，使用现货判断")

                # 记录结算
                if not order.get("resolved"):
                    order["resolved"] = True
                    order["resolution_source"] = resolution_source
                    order["real_outcome"] = real_outcome

                    state["sim_total"] += 1
                    if win:
                        state["sim_win"] += 1
                        pnl = SIM_ORDER_SIZE_USDC
                    else:
                        pnl = -SIM_ORDER_SIZE_USDC
                    state["sim_pnl"] += pnl

                    result_text = "成功 ✅" if win else "失败 ❌"
                    source_text = "Polymarket真实结果" if resolution_source == "polymarket" else "现货回退"

                    print(f">>> 模拟结算完成 | {result_text} | PnL: {pnl:+.2f} | 来源: {source_text}")
                    print(f"    累计模拟PnL: {state['sim_pnl']:.2f} | 胜率: {state['sim_win']}/{state['sim_total']}")

                    send_wechat(f"【模拟结算】{name} {order['side']}",
                                f"**结果**：{result_text}\n"
                                f"**结算来源**：{source_text}\n"
                                f"**真实结果**：{real_outcome or '未知'}\n"
                                f"**本单PnL**：{pnl:+.2f} USDC\n"
                                f"**累计PnL**：{state['sim_pnl']:.2f} USDC\n"
                                f"**模拟胜率**：{state['sim_win']}/{state['sim_total']}\n"
                                f"Slug：{slug}")

            # 原有5分钟统计（无论是否模拟都更新）
            if win is None:
                win = (current_price > sig["price"]) if sig["direction"] == "long" else (current_price < sig["price"])
            state["stats_5m"]["total"] += 1
            if win:
                state["stats_5m"]["win"] += 1
            rate = state["stats_5m"]["win"] / state["stats_5m"]["total"] * 100
            result = "成功 ✅" if win else "失败 ❌"
            send_wechat(f"【5分钟验证】{name} {direction_text}",
                        f"**结果**：{result}\n开仓价：{sig['price']:.2f}\n当前价：{current_price:.2f}\n5分钟成功率：{rate:.1f}%")
            print(f">>> {name} 5分钟验证: {result}")

        if not (sig["checked_3m"] and sig["checked_5m"]):
            remaining.append(sig)
    state["pending"] = remaining

def get_success_rate_text(symbol):
    s = states[symbol]
    r3 = s["stats_3m"]["win"] / s["stats_3m"]["total"] * 100 if s["stats_3m"]["total"] > 0 else 0
    r5 = s["stats_5m"]["win"] / s["stats_5m"]["total"] * 100 if s["stats_5m"]["total"] > 0 else 0
    sim_rate = s["sim_win"] / s["sim_total"] * 100 if s["sim_total"] > 0 else 0
    return (f"3m: {r3:.1f}% ({s['stats_3m']['win']}/{s['stats_3m']['total']}) | "
            f"5m: {r5:.1f}% ({s['stats_5m']['win']}/{s['stats_5m']['total']}) | "
            f"模拟: {sim_rate:.1f}% ({s['sim_win']}/{s['sim_total']}) PnL:{s['sim_pnl']:.2f}")

print("=" * 60)
print("BTC + ETH + Polymarket 5分钟【方案B - 真实结算优先】模拟已启动")
print(f"每次模拟: {SIM_ORDER_SIZE_USDC} USDC | 优先使用 Polymarket 真实结果")
print("=" * 60)

while True:
    try:
        for symbol in SYMBOLS:
            name = "BTC" if "BTC" in symbol else "ETH"
            state = states[symbol]
            check_pending_signals(symbol)

            ok_bids, ok_asks = get_okx_orderbook(symbol)
            buy_sell_ratio = ok_bids / ok_asks if ok_asks > 0 else 0
            sell_buy_ratio = ok_asks / ok_bids if ok_bids > 0 else 0

            bb_15 = get_bb_info(symbol, "15m")
            bb_5  = get_bb_info(symbol, "5m")
            bb_3  = get_bb_info(symbol, "3m")

            if bb_15 is None or bb_5 is None or bb_3 is None:
                print(f"{name} 数据获取失败，跳过")
                continue

            price = bb_15["price"]
            now_str = now_hk().strftime("%H:%M:%S")
            now_ts = time.time()

            ranging_15 = bb_15["is_ranging"]
            ranging_5  = bb_5["is_ranging"]
            ranging_3  = bb_3["is_ranging"]
            ranging_count = sum([ranging_3, ranging_5, ranging_15])

            # 做多条件
            near_lower_15 = bb_15["dist_lower"] < NEAR_LOWER_15
            near_mid_15   = bb_15["dist_mid"] < NEAR_MID_15 and price <= bb_15["mid"]
            pos_15_ok = near_lower_15 or near_mid_15
            not_near_upper = bb_15["dist_upper"] > NEAR_UPPER_15
            near_lower_5 = bb_5["dist_lower"] < NEAR_LOWER_5
            near_lower_3 = bb_3["dist_lower"] < NEAR_LOWER_3
            tf_support = near_lower_5 or near_lower_3 or ranging_5 or ranging_3
            book_ok = buy_sell_ratio >= MIN_BUY_SELL_RATIO
            long_signal = pos_15_ok and not_near_upper and tf_support and book_ok

            # 做空条件
            near_upper_15 = bb_15["dist_upper"] < NEAR_LOWER_15
            near_mid_15_up = bb_15["dist_mid"] < NEAR_MID_15 and price >= bb_15["mid"]
            pos_15_short = near_upper_15 or near_mid_15_up
            not_near_lower = bb_15["dist_lower"] > NEAR_UPPER_15
            near_upper_5 = bb_5["dist_upper"] < NEAR_LOWER_5
            near_upper_3 = bb_3["dist_upper"] < NEAR_LOWER_3
            tf_support_short = near_upper_5 or near_upper_3 or ranging_5 or ranging_3
            book_ok_short = sell_buy_ratio >= MIN_SELL_BUY_RATIO
            short_signal = pos_15_short and not_near_lower and tf_support_short and book_ok_short

            rate_text = get_success_rate_text(symbol)
            print(f"[{now_str}] {name}:{price:.2f} | 下轨:{bb_15['dist_lower']:.2f}% 中轨:{bb_15['dist_mid']:.2f}% 上轨:{bb_15['dist_upper']:.2f}% | 买/卖:{buy_sell_ratio:.2f}")
            print(f"         震荡:3m={ranging_3} 5m={ranging_5} 15m={ranging_15} | {rate_text}")

            if long_signal:
                price_diff = abs(price - state["last_long_price"]) / price * 100 if state["last_long_price"] > 0 else 999
                if (now_ts - state["last_long_time"] > SIGNAL_COOLDOWN) and (price_diff > PRICE_DIFF_LIMIT):
                    place_sim_order(symbol, "long", price, ranging_count)
                    state["last_long_time"] = now_ts
                    state["last_long_price"] = price
                else:
                    print(f"（{name}做多被防重复过滤）")

            if short_signal:
                price_diff = abs(price - state["last_short_price"]) / price * 100 if state["last_short_price"] > 0 else 999
                if (now_ts - state["last_short_time"] > SIGNAL_COOLDOWN) and (price_diff > PRICE_DIFF_LIMIT):
                    place_sim_order(symbol, "short", price, ranging_count)
                    state["last_short_time"] = now_ts
                    state["last_short_price"] = price
                else:
                    print(f"（{name}做空被防重复过滤）")

            if not long_signal and not short_signal:
                print(f"{name} 暂无信号")

    except Exception as e:
        print(f"主循环错误: {e}")
        time.sleep(10)

    time.sleep(CHECK_INTERVAL)
