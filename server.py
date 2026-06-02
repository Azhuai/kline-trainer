#!/usr/bin/env python3
"""
K线训练系统 - 使用离线数据
支持 Qlib 格式和 baostock 下载格式，自动识别
配置路径：config.json
"""
import os
import json
import random
from datetime import datetime
from http.server import HTTPServer, SimpleHTTPRequestHandler
import urllib.parse as urlparse
import pandas as pd
import numpy as np

# ========== 配置加载 ==========
CONFIG_FILE = os.path.join(os.path.dirname(__file__), "config.json")

def load_config():
    """加载配置文件"""
    default = {
        "data_dirs": [
            os.path.expanduser("~/.qlib/qlib_data/cn_data/stock"),
            os.path.join(os.path.dirname(__file__), "data", "daily")
        ],
        "port": 8889
    }
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, 'r') as f:
                cfg = json.load(f)
            # 展开 ~ 路径
            cfg["data_dirs"] = [os.path.expanduser(d) for d in cfg.get("data_dirs", default["data_dirs"])]
            cfg["port"] = cfg.get("port", default["port"])
            return cfg
        except Exception:
            pass
    return default

CONFIG = load_config()
DATA_DIRS = CONFIG["data_dirs"]

LEADERBOARD_FILE = os.path.join(os.path.dirname(__file__), "data", "leaderboard.json")
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")

# ========== 工具函数 ==========
def r2(x):
    if pd.isna(x) or x is None:
        return 0.0
    return round(float(x), 2)

def r4(x):
    if pd.isna(x) or x is None:
        return 0.0
    return round(float(x), 4)

def calc_ma(series, window):
    return series.rolling(window=window, min_periods=1).mean().apply(r4)

def calc_ema(series, span):
    return series.ewm(span=span, adjust=False).mean().apply(r4)

def calc_macd(close, fast=12, slow=26, signal=9):
    ema_fast = close.ewm(span=fast, adjust=False).mean()
    ema_slow = close.ewm(span=slow, adjust=False).mean()
    dif = ema_fast - ema_slow
    dea = dif.ewm(span=signal, adjust=False).mean()
    macd = (dif - dea) * 2
    return dif.apply(r4), dea.apply(r4), macd.apply(r4)

def calc_kdj(high, low, close, n=9, m1=3, m2=3):
    lowest_low = low.rolling(window=n, min_periods=1).min()
    highest_high = high.rolling(window=n, min_periods=1).max()
    rsv = ((close - lowest_low) / (highest_high - lowest_low) * 100).fillna(50)
    k = rsv.ewm(com=2, adjust=False).mean()
    d = k.ewm(com=2, adjust=False).mean()
    j = (3 * k - 2 * d)
    return k.apply(r4), d.apply(r4), j.apply(r4)

def calc_dma(close, short=10, long=50, m=10):
    dma = (calc_ma(close, short) - calc_ma(close, long)).apply(r4)
    ama = calc_ma(dma, m).apply(r4)
    return dma, ama

# ========== 数据目录识别 ==========
def detect_format(data_dir):
    """识别数据目录格式：qlib 或 baostock"""
    # Qlib格式：{data_dir}/{sh|sz}/{code}/{code}.csv
    for m in ['sh', 'sz']:
        mdir = os.path.join(data_dir, m)
        if os.path.isdir(mdir):
            for code in os.listdir(mdir):
                csv = os.path.join(mdir, code, f"{code}.csv")
                if os.path.isfile(csv):
                    return 'qlib'
    # baostock格式：{data_dir}/{code}.csv
    for f in os.listdir(data_dir):
        if f.endswith('.csv'):
            return 'baostock'
    return None

def normalize_df(df, fmt):
    """统一列名，返回标准化的 DataFrame"""
    if fmt == 'baostock':
        # baostock下载格式：date,code,open,high,low,close,volume,amount,turn,pctChg
        col_map = {'turn': 'turnover', 'pctChg': 'pct_chg'}
        df = df.rename(columns=col_map)
    # Qlib格式已经是标准列名
    return df

# ========== 统一股票列表 ==========
_stock_cache = None

def get_stock_list():
    """从所有数据目录获取可用股票（去重）"""
    global _stock_cache
    if _stock_cache is not None:
        return _stock_cache

    seen = set()
    stocks = []
    for data_dir in DATA_DIRS:
        if not os.path.isdir(data_dir):
            continue
        fmt = detect_format(data_dir)
        if fmt == 'qlib':
            for market in ['sh', 'sz']:
                market_dir = os.path.join(data_dir, market)
                if not os.path.isdir(market_dir):
                    continue
                for code in os.listdir(market_dir):
                    csv_path = os.path.join(market_dir, code, f"{code}.csv")
                    full_code = f"{market}.{code}"
                    if os.path.isfile(csv_path) and full_code not in seen:
                        seen.add(full_code)
                        stocks.append({"code": full_code, "market": market, "name": code})
        elif fmt == 'baostock':
            for f in os.listdir(data_dir):
                if not f.endswith('.csv'):
                    continue
                code = f.replace('.csv', '')
                # 尝试识别 sh.600000 或 600000.SH 格式
                if '.' in code:
                    parts = code.split('.')
                    if parts[0].lower() in ('sh', 'sz'):
                        full_code = parts[0].lower() + '.' + parts[1]
                    else:
                        full_code = parts[1].lower() + '.' + parts[0]
                else:
                    continue
                csv_path = os.path.join(data_dir, f)
                market = full_code.split('.')[0]
                if full_code not in seen:
                    seen.add(full_code)
                    stocks.append({"code": full_code, "market": market, "name": code})
    _stock_cache = stocks
    return stocks

def find_csv_path(stock_code):
    """查找股票CSV文件路径，遍历所有数据目录"""
    parts = stock_code.split('.')
    if len(parts) != 2:
        return None
    market, code = parts[0].lower(), parts[1]

    for data_dir in DATA_DIRS:
        if not os.path.isdir(data_dir):
            continue
        # Qlib格式
        qlib_path = os.path.join(data_dir, market, code, f"{code}.csv")
        if os.path.isfile(qlib_path):
            return qlib_path
        # baostock格式
        for fname in [f"{stock_code}.csv", f"{code}.{market.upper()}.csv"]:
            bs_path = os.path.join(data_dir, fname)
            if os.path.isfile(bs_path):
                return bs_path
    return None

# ========== 数据加载 ==========
def load_stock_data(code):
    """加载股票日线数据"""
    csv_path = find_csv_path(code)
    if not csv_path:
        return None
    df = pd.read_csv(csv_path)
    df = normalize_df(df, detect_format(os.path.dirname(csv_path)) if 'daily' in csv_path else 'qlib')
    for col in ['open', 'high', 'low', 'close', 'volume']:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce')
    df = df.dropna(subset=['close'])
    df = df[df['volume'] > 0]
    df = df.sort_values('date').reset_index(drop=True)
    return df

def get_training_data(code, start_idx, length):
    """获取训练数据（带技术指标）"""
    df = load_stock_data(code)
    if df is None or len(df) < 170:
        return None
    if start_idx + length >= len(df):
        length = len(df) - start_idx - 1
    if length < 10:
        return None
    seg_start = max(0, start_idx - 60)
    segment = df.iloc[seg_start:start_idx+length].copy().reset_index(drop=True)
    close = segment['close']
    high = segment['high']
    low = segment['low']
    segment['ma5'] = calc_ma(close, 5)
    segment['ma10'] = calc_ma(close, 10)
    segment['ma20'] = calc_ma(close, 20)
    segment['ma30'] = calc_ma(close, 30)
    dif, dea, macd = calc_macd(close)
    segment['macd_dif'] = dif
    segment['macd_dea'] = dea
    segment['macd_bar'] = macd
    k, d, j = calc_kdj(high, low, close)
    segment['kdj_k'] = k
    segment['kdj_d'] = d
    segment['kdj_j'] = j
    dma, ama = calc_dma(close)
    segment['dma'] = dma
    segment['dma_ama'] = ama
    # RSI
    for p in [6, 12, 24]:
        delta = close.diff()
        gain = delta.clip(lower=0)
        loss = (-delta).clip(lower=0)
        avg_gain = gain.ewm(span=p, adjust=False).mean()
        avg_loss = loss.ewm(span=p, adjust=False).mean()
        rs = avg_gain / avg_loss.replace(0, np.nan)
        segment[f'rsi_{p}'] = (100 - (100 / (1 + rs))).fillna(50)
    # WR
    for p in [14, 6]:
        hh = high.rolling(window=p, min_periods=1).max()
        ll = low.rolling(window=p, min_periods=1).min()
        segment[f'wr_{p}'] = ((hh - close) / (hh - ll) * -100).fillna(-50)
    # BOLL
    mid = close.rolling(window=20, min_periods=1).mean()
    std = close.rolling(window=20, min_periods=1).std().fillna(0)
    segment['boll_upper'] = mid + 2 * std
    segment['boll_mid'] = mid
    segment['boll_lower'] = mid - 2 * std
    # BIAS
    for p in [6, 12, 24]:
        ma_p = close.rolling(window=p, min_periods=1).mean()
        segment[f'bias_{p}'] = (close - ma_p) / ma_p * 100
    # OBV
    direction = np.sign(close.diff()).fillna(0)
    segment['obv'] = (direction * segment['volume']).cumsum()
    # MFI
    tp = (high + low + close) / 3
    mf = tp * segment['volume']
    tp_diff = tp.diff()
    pos_mf = mf.where(tp_diff > 0, 0).rolling(window=14, min_periods=1).sum()
    neg_mf = mf.where(tp_diff <= 0, 0).rolling(window=14, min_periods=1).sum()
    segment['mfi'] = (100 - 100 / (1 + pos_mf / neg_mf.replace(0, np.nan))).fillna(50)
    # VR
    delta_c = close.diff()
    up_vol = segment['volume'].where(delta_c > 0, 0).rolling(window=24, min_periods=1).sum()
    down_vol = segment['volume'].where(delta_c < 0, 0).rolling(window=24, min_periods=1).sum()
    eq_vol = segment['volume'].where(delta_c == 0, 0).rolling(window=24, min_periods=1).sum()
    segment['vr'] = ((up_vol + eq_vol/2) / (down_vol + eq_vol/2).replace(0, np.nan) * 100).fillna(100)
    # WVAD
    wl = ((close - low) - (high - close)) / (high - low).replace(0, np.nan)
    wl = wl.fillna(0)
    segment['wvad'] = (wl * segment['volume']).rolling(window=24, min_periods=1).sum()
    # DMI
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0)
    minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0)
    tr1 = high - low
    tr2 = (high - close.shift(1)).abs()
    tr3 = (low - close.shift(1)).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    atr = tr.ewm(span=14, adjust=False).mean()
    segment['plus_di'] = (plus_dm.ewm(span=14, adjust=False).mean() / atr.replace(0, np.nan) * 100).fillna(0)
    segment['minus_di'] = (minus_dm.ewm(span=14, adjust=False).mean() / atr.replace(0, np.nan) * 100).fillna(0)
    dx = ((segment['plus_di'] - segment['minus_di']).abs() / (segment['plus_di'] + segment['minus_di']).replace(0, np.nan) * 100).fillna(0)
    segment['adx'] = dx.ewm(span=14, adjust=False).mean()
    result = segment.iloc[60:].copy().reset_index(drop=True)
    result = result.fillna(0)
    records = []
    for _, row in result.iterrows():
        records.append({
            "date": str(row['date']),
            "open": r2(row['open']), "high": r2(row['high']),
            "low": r2(row['low']), "close": r2(row['close']),
            "volume": int(row['volume']) if not pd.isna(row['volume']) else 0,
            "ma5": r2(row['ma5']), "ma10": r2(row['ma10']),
            "ma20": r2(row['ma20']), "ma30": r2(row['ma30']),
            "macd_dif": r2(row['macd_dif']), "macd_dea": r2(row['macd_dea']),
            "macd_bar": r2(row['macd_bar']),
            "kdj_k": r2(row['kdj_k']), "kdj_d": r2(row['kdj_d']),
            "kdj_j": r2(row['kdj_j']),
            "dma": r2(row['dma']), "dma_ama": r2(row['dma_ama']),
            "rsi_6": r2(row['rsi_6']), "rsi_12": r2(row['rsi_12']), "rsi_24": r2(row['rsi_24']),
            "wr_14": r2(row['wr_14']), "wr_6": r2(row['wr_6']),
            "boll_upper": r2(row['boll_upper']), "boll_mid": r2(row['boll_mid']), "boll_lower": r2(row['boll_lower']),
            "bias_6": r2(row['bias_6']), "bias_12": r2(row['bias_12']), "bias_24": r2(row['bias_24']),
            "obv": r2(row['obv']),
            "mfi": r2(row['mfi']),
            "vr": r2(row['vr']),
            "wvad": r2(row['wvad']),
            "adx": r2(row['adx']), "plus_di": r2(row['plus_di']), "minus_di": r2(row['minus_di'])
        })
    return records

def get_random_training(length, stock_code=None):
    """获取随机训练数据"""
    stocks = get_stock_list()
    if not stocks:
        return None
    for _ in range(10):
        if stock_code:
            stock = next((s for s in stocks if s['code'] == stock_code), None)
            if not stock:
                stock = random.choice(stocks)
        else:
            stock = random.choice(stocks)
        df = load_stock_data(stock['code'])
        if df is None or len(df) < 170:
            stock_code = None
            continue
        available = len(df) - 160
        if available <= 0:
            stock_code = None
            continue
        actual_length = min(length, available)
        max_start = len(df) - actual_length - 1
        start_idx = random.randint(100, max(100, max_start))
        klines = get_training_data(stock['code'], start_idx, actual_length)
        if not klines:
            stock_code = None
            continue
        answer_idx = start_idx + actual_length
        answer = None
        if answer_idx < len(df):
            row = df.iloc[answer_idx]
            prev_close = klines[-1]['close']
            answer = {
                "date": str(row['date']),
                "open": r2(float(row['open'])),
                "close": r2(float(row['close'])),
                "high": r2(float(row['high'])),
                "low": r2(float(row['low'])),
                "direction": "up" if row['close'] >= prev_close else "down",
                "change_pct": r2(abs(row['close'] - prev_close) / prev_close * 100)
            }
        initial_close = klines[0]['close'] if klines else 0
        if initial_close == 0 or (isinstance(initial_close, float) and np.isnan(initial_close)):
            buy_hold_return = 0.0
        else:
            buy_hold_return = r2((klines[-1]['close'] - initial_close) / initial_close * 100)
        return {
            "code": stock['code'],
            "klines": klines, "answer": answer,
            "start_idx": start_idx, "total_len": len(df),
            "buy_hold_return": buy_hold_return
        }
    return None

def get_stock_next_training(stock_code, start_idx, length):
    """获取个股连续训练数据"""
    df = load_stock_data(stock_code)
    if df is None or len(df) < 170:
        return None
    if start_idx < 100:
        start_idx = 100
    if start_idx + length >= len(df):
        start_idx = max(100, len(df) - length - 1)
    if start_idx + length >= len(df):
        length = len(df) - start_idx - 1
    if length < 10:
        return None
    klines = get_training_data(stock_code, start_idx, length)
    if not klines:
        return None
    answer_idx = start_idx + length
    answer = None
    if answer_idx < len(df):
        row = df.iloc[answer_idx]
        prev_close = klines[-1]['close']
        answer = {
            "date": str(row['date']),
            "open": r2(float(row['open'])),
            "close": r2(float(row['close'])),
            "high": r2(float(row['high'])),
            "low": r2(float(row['low'])),
            "direction": "up" if row['close'] >= prev_close else "down",
            "change_pct": r2(abs(row['close'] - prev_close) / prev_close * 100)
        }
    initial_close = klines[0]['close'] if klines else 0
    if initial_close == 0 or (isinstance(initial_close, float) and np.isnan(initial_close)):
        buy_hold_return = 0.0
    else:
        buy_hold_return = r2((klines[-1]['close'] - initial_close) / initial_close * 100)
    return {
        "code": stock_code,
        "klines": klines, "answer": answer,
        "start_idx": start_idx, "next_idx": start_idx + 1,
        "total_len": len(df), "buy_hold_return": buy_hold_return
    }

def get_stock_full_data(stock_code, length):
    """获取个股全部数据用于模拟交易"""
    df = load_stock_data(stock_code)
    if df is None or len(df) < 170:
        return None
    total_need = 500 + 60
    start_idx = max(60, len(df) - total_need)
    actual_length = min(500, len(df) - start_idx - 1)
    if actual_length < 10:
        return None
    klines = get_training_data(stock_code, start_idx, actual_length)
    if not klines:
        return None
    return {"code": stock_code, "klines": klines, "total": len(klines)}

# ========== 排行榜 ==========
def load_leaderboard():
    if os.path.exists(LEADERBOARD_FILE):
        with open(LEADERBOARD_FILE, 'r') as f:
            return json.load(f)
    return {"daily": [], "weekly": [], "monthly": [], "all_time": [], "blind_test": []}

def save_leaderboard(data):
    os.makedirs(os.path.dirname(LEADERBOARD_FILE), exist_ok=True)
    with open(LEADERBOARD_FILE, 'w') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

def add_score(name, score, mode, kl=60, details=None):
    board = load_leaderboard()
    entry = {"name": name, "score": score, "time": datetime.now().isoformat(), "details": details or {}}
    key = f"{mode}_{kl}"
    if key not in board:
        board[key] = []
    existing = next((e for e in board[key] if e['name'] == name), None)
    if existing:
        existing['score'] = score
        existing['time'] = entry['time']
        existing['details'] = details
    else:
        board[key].append(entry.copy())
    board[key].sort(key=lambda x: x['score'], reverse=True)
    board[key] = board[key][:100]
    save_leaderboard(board)
    return board

# ========== HTTP 服务 ==========
class KlineHandler(SimpleHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse.urlparse(self.path)
        path = parsed.path
        params = urlparse.parse_qs(parsed.query)

        if path == '/api/stocks':
            stocks = get_stock_list()
            self.send_json(stocks[:200])
        elif path == '/api/random':
            length = int(params.get('length', ['60'])[0])
            stock_code = params.get('code', [None])[0]
            blind = params.get('blind', ['false'])[0] == 'true'
            data = get_random_training(length, stock_code)
            if data and blind:
                data['blind_code'] = data['code']
                data['code'] = '??????'
            self.send_json(data)
        elif path == '/api/stock_next':
            stock_code = params.get('code', [None])[0]
            length = int(params.get('length', ['60'])[0])
            index = int(params.get('index', ['0'])[0])
            blind = params.get('blind', ['false'])[0] == 'true'
            if not stock_code:
                stocks = get_stock_list()
                if stocks:
                    stock = random.choice(stocks)
                    stock_code = stock['code']
                else:
                    self.send_json({'error': 'No stocks available'})
                    return
            data = get_stock_next_training(stock_code, index, length)
            if data and blind:
                data['blind_code'] = data['code']
                data['code'] = '??????'
            self.send_json(data)
        elif path == '/api/stock_train':
            stock_code = params.get('code', [None])[0]
            length = int(params.get('length', ['60'])[0])
            if not stock_code:
                stocks = get_stock_list()
                if stocks:
                    for _ in range(20):
                        stock = random.choice(stocks)
                        data = get_stock_full_data(stock['code'], length)
                        if data and len(data['klines']) >= length * 0.8:
                            self.send_json(data)
                            return
                    if data:
                        self.send_json(data)
                    else:
                        self.send_json({'error': 'No stocks with enough data'})
                else:
                    self.send_json({'error': 'No stocks available'})
                return
            data = get_stock_full_data(stock_code, length)
            self.send_json(data)
        elif path == '/api/leaderboard':
            self.send_json(load_leaderboard())
        elif path == '/' or path == '/index.html':
            self.send_response(200)
            self.send_header('Content-type', 'text/html; charset=utf-8')
            self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
            self.end_headers()
            with open(os.path.join(STATIC_DIR, 'index.html'), 'rb') as f:
                self.wfile.write(f.read())
        else:
            super().do_GET()

    def do_POST(self):
        if self.path == '/api/submit_score':
            content_length = int(self.headers['Content-Length'])
            post_data = self.rfile.read(content_length)
            data = json.loads(post_data.decode('utf-8'))
            name = data.get('name', 'Anonymous')
            score = data.get('score', 0)
            mode = data.get('mode', 'train')
            kl = int(data.get('kl', 60))
            blind = str(data.get('blind', 'false')).lower() == 'true'
            details = {
                "mode": mode, "blind": blind, "kl": kl,
                "total": data.get('total', 0),
                "correct": data.get('correct', 0),
                "stock": data.get('stock', '')
            }
            board = add_score(name, score, mode, kl, details)
            self.send_json({"success": True, "leaderboard": board})
        else:
            self.send_error(404)

    def send_json(self, data):
        self.send_response(200)
        self.send_header('Content-type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(json.dumps(data, ensure_ascii=False).encode('utf-8'))

def run_server():
    port = CONFIG.get("port", 8889)
    server = HTTPServer(('0.0.0.0', port), KlineHandler)
    print(f"K线训练服务器启动: http://localhost:{port}")
    print(f"数据目录: {DATA_DIRS}")
    server.serve_forever()

if __name__ == "__main__":
    run_server()
