#!/usr/bin/env python3
"""INVEST AI PRO 2.0 - motor de analise.

Busca dados reais (Binance, CoinGecko, Yahoo Finance), calcula indicadores,
classifica o regime de mercado, pontua oportunidades (0-100), dimensiona risco
para capital de R$ 5.000, valida a regra por backtest walk-forward, atualiza a
carteira simulada e grava out/data.json para o painel.

Nada aqui inventa dados: se uma fonte falha, o ativo fica marcado como
"dados indisponiveis" e nenhum sinal operacional e emitido.
"""
import json, math, os, sys, time, uuid
from datetime import datetime, timezone, timedelta
import urllib.request, urllib.parse
import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(ROOT, "state")
OUT = os.path.join(ROOT, "docs")
BRT = timezone(timedelta(hours=-3))
CAPITAL = 5000.0
RISK_BASE = 0.01
RISK_MAX = 0.02
MAX_POS_FRAC = 0.30      # no maximo 30% do capital em uma posicao
CASH_RESERVE = 0.20      # manter ao menos 20% em caixa
MAX_POSITIONS = 5
COST = {"B3": 0.0015, "CRIPTO": 0.0020}   # taxa + slippage por lado
UA = {"User-Agent": "Mozilla/5.0 (invest-ai-pro)"}

B3_UNIVERSE = {
    "PETR4": "Petroleo", "PRIO3": "Petroleo", "VALE3": "Mineracao", "GGBR4": "Siderurgia",
    "SUZB3": "Papel e celulose", "KLBN11": "Papel e celulose", "ITUB4": "Bancos", "BBDC4": "Bancos",
    "BBAS3": "Bancos", "BPAC11": "Bancos", "ITSA4": "Bancos", "B3SA3": "Financeiro",
    "AXIA3": "Energia", "EQTL3": "Energia", "CMIG4": "Energia", "CPLE3": "Energia", "SBSP3": "Saneamento",
    "ABEV3": "Consumo", "MBRF3": "Alimentos", "RADL3": "Varejo", "LREN3": "Varejo", "MGLU3": "Varejo",
    "WEGE3": "Industria", "EMBJ3": "Industria", "RENT3": "Locacao", "RAIL3": "Logistica",
    "VIVT3": "Telecom", "TOTS3": "Tecnologia", "CSAN3": "Energia", "HAPV3": "Saude",
}
STABLE = {"usdt", "usdc", "dai", "usde", "fdusd", "pyusd", "usds", "tusd", "usdd", "frax", "busd", "usdy",
          "susde", "rlusd", "usd1", "eurc", "usdg", "gho", "lusd", "crvusd", "buidl", "usdtb", "usdf", "usdb"}
BAD_WORDS = ("wrapped", "staked", "bridged", "liquid staking", "restaked", " usd", "tokenized", "binance-peg")
MAJORS = {"btc", "eth", "sol", "bnb", "xrp"}


# ---------------------------------------------------------------- utilidades
def now_brt():
    return datetime.now(BRT)

def iso(dt):
    return dt.astimezone(BRT).strftime("%Y-%m-%dT%H:%M:%S-03:00")

def get_json(url, tries=4, pause=2.0):
    last = None
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.loads(r.read().decode())
        except Exception as e:  # noqa
            last = e
            if getattr(e, "code", None) == 429:   # limite de requisicoes (comum na CoinGecko gratuita)
                time.sleep(45 * (k + 1))
            else:
                time.sleep(pause * (k + 1))
    raise RuntimeError(f"falha em {url.split('?')[0]}: {last}")

def r2(x, n=2):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), n)

def smart_round(x):
    if x is None:
        return None
    a = abs(x)
    return r2(x, 2 if a >= 10 else 4 if a >= 0.1 else 6)

def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default

def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)

def append_jsonl(path, obj):
    with open(path, "a") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")

def read_jsonl(path):
    out = []
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line:
                    out.append(json.loads(line))
    except FileNotFoundError:
        pass
    return out


# ---------------------------------------------------------------- fontes
def binance_klines(symbol, interval, limit=500):
    q = urllib.parse.urlencode({"symbol": symbol, "interval": interval, "limit": limit})
    d = get_json(f"https://data-api.binance.vision/api/v3/klines?{q}")
    df = pd.DataFrame(d, columns=["t", "o", "h", "l", "c", "v", "ct", "qv", "n", "tb", "tq", "x"])
    df = df[["t", "o", "h", "l", "c", "v", "qv"]].astype(float)
    df["t"] = pd.to_datetime(df["t"], unit="ms", utc=True)
    df = df.set_index("t")
    df["fv"] = df["qv"]           # volume financeiro na moeda de cotacao (USDT)
    return df

def binance_symbols():
    d = get_json("https://data-api.binance.vision/api/v3/ticker/price")
    return {x["symbol"] for x in d}

def yahoo_chart(sym, rng, interval):
    q = urllib.parse.urlencode({"range": rng, "interval": interval, "includePrePost": "false"})
    d = get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?{q}")
    res = d["chart"]["result"][0]
    ts = res.get("timestamp") or []
    qd = res["indicators"]["quote"][0]
    df = pd.DataFrame({"o": qd["open"], "h": qd["high"], "l": qd["low"], "c": qd["close"], "v": qd["volume"]},
                      index=pd.to_datetime(ts, unit="s", utc=True)).dropna(subset=["c"])
    df["v"] = df["v"].fillna(0)
    df["fv"] = df["c"] * df["v"]
    return df, res["meta"]

def resample(df, rule):
    agg = {"o": "first", "h": "max", "l": "min", "c": "last", "v": "sum", "fv": "sum"}
    return df.resample(rule, label="left", closed="left").agg(agg).dropna(subset=["c"])


# ---------------------------------------------------------------- indicadores
def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()

def add_ind(df):
    df = df.copy()
    c = df["c"]
    df["ema9"], df["ema21"] = ema(c, 9), ema(c, 21)
    df["sma50"], df["sma200"] = c.rolling(50).mean(), c.rolling(200).mean()
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    df["rsi"] = 100 - 100 / (1 + up / dn.replace(0, np.nan))
    df["macd"] = ema(c, 12) - ema(c, 26)
    df["macds"] = ema(df["macd"], 9)
    df["macdh"] = df["macd"] - df["macds"]
    mid = c.rolling(20).mean(); sd = c.rolling(20).std()
    df["bbm"], df["bbu"], df["bbl"] = mid, mid + 2 * sd, mid - 2 * sd
    tr = pd.concat([df["h"] - df["l"], (df["h"] - c.shift()).abs(), (df["l"] - c.shift()).abs()], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    tp = (df["h"] + df["l"] + c) / 3
    df["vwap20"] = (tp * df["v"]).rolling(20).sum() / df["v"].rolling(20).sum().replace(0, np.nan)
    df["fv20"] = df["fv"].rolling(20).mean()
    df["v20"] = df["v"].rolling(20).mean()
    return df

def trend_of(df):
    """ALTA / BAIXA / LATERAL com base em EMAs, SMA50/200 e inclinacao."""
    if df is None or len(df) < 30:
        return "INDEFINIDA"
    x = df.iloc[-1]
    slope = df["ema21"].iloc[-1] / df["ema21"].iloc[-6] - 1 if len(df) > 6 else 0
    s50 = x["sma50"] if not math.isnan(x["sma50"]) else x["ema21"]
    up = (x["c"] > x["ema21"]) + (x["ema9"] > x["ema21"]) + (x["c"] > s50) + (slope > 0)
    if up >= 4:
        return "ALTA"
    if up <= 0:
        return "BAIXA"
    return "LATERAL"

def pivots_high(df, k=3, look=160):
    d = df.tail(look)
    h = d["h"].values
    out = []
    for i in range(k, len(h) - k):
        if h[i] == max(h[i - k:i + k + 1]):
            out.append(h[i])
    return out

def pivots_low(df, k=3, look=160):
    d = df.tail(look)
    lo = d["l"].values
    out = []
    for i in range(k, len(lo) - k):
        if lo[i] == min(lo[i - k:i + k + 1]):
            out.append(lo[i])
    return out

def fibo(df, look=120):
    d = df.tail(look)
    hi, lo = d["h"].max(), d["l"].min()
    rng = hi - lo
    return {str(k): smart_round(hi - rng * k) for k in (0.236, 0.382, 0.5, 0.618, 0.786)} | {"topo": smart_round(hi), "fundo": smart_round(lo)}


# ---------------------------------------------------------------- backtest
def setup_mask(df):
    slope = df["sma50"] / df["sma50"].shift(5) - 1
    return ((df["c"] > df["sma50"]) & (df["c"] > df["sma200"]) & (df["ema9"] > df["ema21"]) & (slope > 0)
            & (df["rsi"].between(45, 70)) & (df["macdh"] > 0) & (df["c"] < df["bbu"]))

def stop_for(df_slice, entry, atr):
    swing = df_slice["l"].tail(10).min()
    raw = max(swing - 0.25 * atr, entry - 2.5 * atr)
    return min(entry - 1.0 * atr, raw)

def backtest(df, cost, rr_target=2.0, max_bars=30):
    """Regra fixa (sem otimizacao): setup diario -> entrada na abertura seguinte,
    stop estrutural/ATR, alvo 2R, saida por tempo em 30 barras. Toque duplo no
    mesmo candle conta como stop (conservador). Resultados em multiplos de R
    ja descontados custos."""
    df = df.dropna(subset=["sma200", "atr", "rsi", "macdh", "bbu"])
    if len(df) < 120:
        return None
    m = setup_mask(df).values
    o, h, lo, c, atr = (df[k].values for k in ("o", "h", "l", "c", "atr"))
    vol_pct = (df["atr"] / df["c"]).values
    vmed = np.nanmedian(vol_pct)
    trades = []
    i = 0
    n = len(df)
    while i < n - 2:
        if not m[i]:
            i += 1; continue
        e = o[i + 1]
        st = stop_for(df.iloc[max(0, i - 9):i + 1], c[i], atr[i])
        R = e - st
        if R <= 0:
            i += 1; continue
        tgt = e + rr_target * R
        res, j = None, i + 1
        while j < n and j <= i + max_bars:
            if lo[j] <= st:
                res = (st - e); break
            if h[j] >= tgt:
                res = (tgt - e); break
            j += 1
        if res is None:
            j = min(j, n - 1)
            if j <= i + max_bars and j == n - 1 and n - 1 - i < max_bars:
                break  # operacao ainda aberta no fim da serie: descarta
            res = c[j] - e
        res -= 2 * cost * e
        trades.append({"i": i, "r": res / R, "hv": vol_pct[i] > vmed, "w": res > 0})
        i = j + 1
    return trades

def wilson(k, n, z=1.96):
    if n == 0:
        return (None, None)
    p = k / n
    d = 1 + z * z / n
    cen = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (cen - half, cen + half)

def stats(tr):
    n = len(tr)
    if n == 0:
        return {"n": 0}
    rs = np.array([t["r"] for t in tr])
    wins = rs[rs > 0]; loss = rs[rs <= 0]
    eq = np.cumsum(rs); dd = (eq - np.maximum.accumulate(np.concatenate([[0], eq]))[1:]).min()
    lo, hi = wilson(len(wins), n)
    return {"n": n, "acerto": r2(len(wins) / n * 100, 1), "ic95": [r2(lo * 100, 1), r2(hi * 100, 1)],
            "expect_R": r2(rs.mean(), 3), "ganho_med_R": r2(wins.mean(), 2) if len(wins) else None,
            "perda_med_R": r2(loss.mean(), 2) if len(loss) else None,
            "pf": r2(wins.sum() / -loss.sum(), 2) if len(loss) and loss.sum() < 0 else None,
            "dd_max_R": r2(dd, 2)}

def validate(df, cost):
    tr = backtest(df, cost)
    if tr is None:
        return {"status": "INSUFICIENTE", "texto": "PROBABILIDADE NÃO VALIDADA ESTATISTICAMENTE."}
    n = len(tr)
    cut = int(len(df) * 0.6)
    ins = [t for t in tr if t["i"] < cut]
    oos = [t for t in tr if t["i"] >= cut]
    # walk-forward: blocos sequenciais de 25% (treino = tudo antes, teste = bloco)
    blocks = []
    L = len(df)
    for a in (0.5, 0.625, 0.75, 0.875):
        b = a + 0.125
        blk = [t for t in tr if a * L <= t["i"] < b * L]
        blocks.append(stats(blk) | {"de": a, "ate": b})
    out = {"total": stats(tr), "in_sample": stats(ins), "out_sample": stats(oos), "walk_forward": blocks,
           "regime": {"vol_alta": stats([t for t in tr if t["hv"]]), "vol_baixa": stats([t for t in tr if not t["hv"]])},
           "regra": "Setup diário (preço > MM50 e MM200, EMA9 > EMA21, MM50 subindo, RSI 45–70, MACD hist > 0, abaixo da banda superior). Entrada na abertura seguinte, stop estrutural/ATR, alvo 2R, saída por tempo em 30 pregões/dias, custos e slippage descontados."}
    s = out["out_sample"]
    if s.get("n", 0) >= 30:
        out["status"] = "VALIDADA_OOS"
        out["texto"] = f"{s['acerto']}% (IC95% {s['ic95'][0]}–{s['ic95'][1]}%) de atingir 2R antes do stop, {s['n']} operações fora da amostra"
    elif n >= 30:
        out["status"] = "AMOSTRA_PARCIAL"
        t = out["total"]
        out["texto"] = f"PROBABILIDADE NÃO VALIDADA ESTATISTICAMENTE (fora da amostra: {s.get('n',0)} operações). Histórico total: {t['acerto']}% em {t['n']} operações, IC95% {t['ic95'][0]}–{t['ic95'][1]}%."
    else:
        out["status"] = "INSUFICIENTE"
        out["texto"] = f"PROBABILIDADE NÃO VALIDADA ESTATISTICAMENTE ({n} operações comparáveis)."
    return out


# ---------------------------------------------------------------- regime
def market_mode(daily, weekly, name, dd_portfolio=0.0):
    x = daily.iloc[-1]
    atrp = (daily["atr"] / daily["c"])
    pct = float((atrp.tail(252) <= atrp.iloc[-1]).mean() * 100)
    hi52 = daily["h"].tail(252).max()
    dd = x["c"] / hi52 - 1
    r5 = x["c"] / daily["c"].iloc[-6] - 1
    td, tw = trend_of(daily), trend_of(weekly)
    crash = -0.15 if name == "CRIPTO" else -0.07
    why = []
    if pct >= 85: why.append(f"volatilidade no percentil {pct:.0f} do último ano")
    if r5 <= crash: why.append(f"queda de {r5*100:.1f}% em 5 períodos")
    if dd <= -0.20 and td == "BAIXA": why.append(f"{dd*100:.1f}% abaixo da máxima de 52 semanas com tendência de baixa")
    if dd_portfolio <= -0.08: why.append(f"drawdown da carteira simulada de {dd_portfolio*100:.1f}%")
    if td == "BAIXA" and tw == "BAIXA": why.append("perda de estrutura no diário e no semanal")
    if why:
        mode = "DEFENSIVO"
    elif td == "ALTA" and tw == "ALTA" and pct < 70:
        mode = "AGRESSIVO CONTROLADO"; why.append("tendência definida no diário e semanal com volatilidade controlada")
    else:
        mode = "SELETIVO"
        why.append(f"diário {td.lower()}, semanal {tw.lower()}, volatilidade no percentil {pct:.0f}")
    return {"modo": mode, "motivos": why, "tend_d": td, "tend_w": tw, "vol_pct": r2(pct, 0),
            "dist_max52": r2(dd * 100, 1), "ret5": r2(r5 * 100, 2)}


# ---------------------------------------------------------------- analise de ativo
def analyze(asset, market, frames, meta, mode, held, fx=1.0, fund=None):
    """frames: dict W,D,H4,H1 de DataFrames com indicadores. Precos na moeda nativa
    (BRL para B3, USDT para cripto); valores em reais usam fx."""
    D, W, H4, H1 = frames.get("D"), frames.get("W"), frames.get("H4"), frames.get("H1")
    sig = {"ativo": asset, "mercado": market, "fonte": meta["fonte"], "atraso": meta["atraso"],
           "horario_cotacao": meta["horario"], "moeda": meta["moeda"], "setor": meta.get("setor")}
    if D is None or len(D) < 210 or H1 is None or len(H1) < 30:
        sig.update({"direcao": "AGUARDAR", "pontuacao": None, "acao": "Dados insuficientes: nenhum sinal operacional emitido.",
                    "dados_ok": False})
        return sig
    x, prev = D.iloc[-1], D.iloc[-2]
    price = float(H1["c"].iloc[-1])
    sig["cotacao"] = smart_round(price)
    sig["cotacao_brl"] = smart_round(price * fx)
    sig["var_dia"] = r2((price / prev["c"] - 1) * 100, 2)
    tends = {k: trend_of(v) for k, v in (("semanal", W), ("diario", D), ("4h", H4), ("1h", H1))}
    sig["tendencias"] = tends
    sig["tendencia"] = f"Semanal {tends['semanal'].lower()}, diário {tends['diario'].lower()}, 4h {tends['4h'].lower()}, 1h {tends['1h'].lower()}"
    atr = float(x["atr"])
    ind = {"ema9": smart_round(x["ema9"]), "ema21": smart_round(x["ema21"]), "mm50": smart_round(x["sma50"]),
           "mm200": smart_round(x["sma200"]), "rsi": r2(x["rsi"], 1), "rsi_4h": r2(H4["rsi"].iloc[-1], 1) if H4 is not None else None,
           "macd": smart_round(x["macd"]), "macd_sinal": smart_round(x["macds"]), "macd_hist": smart_round(x["macdh"]),
           "bb_sup": smart_round(x["bbu"]), "bb_inf": smart_round(x["bbl"]), "vwap20": smart_round(x["vwap20"]),
           "atr": smart_round(atr), "atr_pct": r2(atr / x["c"] * 100, 2)}
    sig["indicadores"] = ind
    sig["fibonacci"] = fibo(D)
    res_levels = sorted([p for p in pivots_high(D) if p > price * 1.003])
    sup_levels = sorted([p for p in pivots_low(D) if p < price * 0.997], reverse=True)
    sig["resistencias"] = [smart_round(v) for v in res_levels[:3]]
    sig["suportes"] = [smart_round(v) for v in sup_levels[:3]]
    sig["spark"] = [smart_round(v) for v in D["c"].tail(90).tolist()]
    sig["spark_t"] = [D.index[-90].strftime("%d/%m/%Y"), D.index[-1].strftime("%d/%m/%Y")] if len(D) >= 90 else None
    liq = float(D["fv"].tail(20).mean()) * fx  # em reais
    sig["liquidez_brl_dia"] = r2(liq, 0)

    # ---- plano de trade (somente compra a vista, sem alavancagem)
    entry = price
    stop = stop_for(D, entry, atr)
    R = entry - stop
    t1, t2 = entry + 2 * R, entry + 3 * R
    t3 = max(entry + 4 * R, res_levels[-1]) if res_levels else entry + 4 * R
    near_res = res_levels[0] if res_levels else None
    rr_struct = (near_res - entry) / R if near_res else 4.0
    cost = COST[market]

    # ---- pontuacao
    pts = {}
    tw = {"ALTA": 1, "LATERAL": 0.35, "BAIXA": 0, "INDEFINIDA": 0}
    pts["Tendência e estrutura"] = r2(6 * tw[tends["semanal"]] + 8 * tw[tends["diario"]] + 4 * tw[tends["4h"]] + 2 * tw[tends["1h"]], 1)
    c = 0
    if 45 <= x["rsi"] <= 70: c += 5
    elif 40 <= x["rsi"] < 45 or 70 < x["rsi"] <= 75: c += 2
    if x["macdh"] > 0 and x["macdh"] >= prev["macdh"]: c += 5
    elif x["macdh"] > 0: c += 3
    if price > x["vwap20"]: c += 3
    if price < x["bbu"]: c += 3
    if H4 is not None and H4["rsi"].iloc[-1] > 50 and H4["macdh"].iloc[-1] > 0: c += 4
    pts["Confluência técnica"] = c
    if market == "B3":
        lq = 8 if liq >= 100e6 else 5 if liq >= 30e6 else 2 if liq >= 10e6 else 0
    else:
        lq = 8 if liq >= 250e6 else 5 if liq >= 50e6 else 2 if liq >= 10e6 else 0
    vr = float(D["v"].tail(3).mean() / D["v20"].iloc[-1]) if D["v20"].iloc[-1] else 0
    up_day = price >= prev["c"]
    vc = 7 if (vr >= 1.2 and up_day) else 4 if vr >= 0.9 else 1
    pts["Volume e liquidez"] = lq + vc
    pts["Risco/retorno"] = 15 if rr_struct >= 3 else 11 if rr_struct >= 2 else 6 if rr_struct >= 1.5 else 0
    if fund is not None:
        pts["Fundamentos e catalisadores"] = fund["pts"]
    else:
        pts["Fundamentos e catalisadores"] = 5
    pts["Contexto macroeconômico"] = {"AGRESSIVO CONTROLADO": 9, "SELETIVO": 6, "DEFENSIVO": 2}[mode["modo"]]
    exp = 10
    same = [h for h in held if h.get("setor") and h.get("setor") == sig.get("setor") and h["ativo"] != asset]
    if same: exp -= 4
    if any(h["ativo"] == asset for h in held): exp -= 3
    if market == "CRIPTO" and sum(1 for h in held if h["mercado"] == "CRIPTO") >= 2: exp -= 3
    pts["Risco e exposição da carteira"] = max(exp, 0)
    score = int(round(sum(pts.values())))
    sig["pontos"] = pts
    sig["pontuacao"] = score
    sig["classe"] = ("Alta qualidade" if score >= 85 else "Interessante" if score >= 70 else "Monitoramento" if score >= 50 else "Descartar ou aguardar")
    sig["fundamentos"] = fund["texto"] if fund else "Fundamentos não avaliados automaticamente nesta versão (peso neutro de 5/10). Verifique resultados, endividamento e valuation antes de operar."

    # ---- riscos e bloqueios
    risks, blocks = [], []
    if mode["modo"] == "DEFENSIVO": blocks.append("mercado em modo DEFENSIVO")
    if tends["diario"] != "ALTA": blocks.append(f"tendência diária {tends['diario'].lower()}")
    if tends["semanal"] == "BAIXA": blocks.append("tendência semanal de baixa")
    if rr_struct < 2: blocks.append(f"resistência próxima limita o retorno a {rr_struct:.1f}R")
    if lq == 0: blocks.append("liquidez inadequada")
    if x["rsi"] > 75: risks.append(f"RSI diário esticado ({x['rsi']:.0f})")
    if price > x["bbu"]: risks.append("preço acima da banda de Bollinger superior")
    if ind["atr_pct"] and ind["atr_pct"] > (6 if market == "CRIPTO" else 3.5): risks.append(f"volatilidade elevada (ATR {ind['atr_pct']}% do preço)")
    if tends["1h"] == "BAIXA": risks.append("1h contra a tendência: aguardar gatilho no intraday")
    if market == "B3" and meta.get("fechado"): risks.append("pregão fechado: entrada válida só na próxima abertura, sujeita a gap")
    if fund and fund.get("riscos"): risks += fund["riscos"]
    sig["riscos"] = risks + [f"Bloqueio: {b}" for b in blocks]

    need = {"AGRESSIVO CONTROLADO": 70, "SELETIVO": 80, "DEFENSIVO": 101}[mode["modo"]]
    held_pos = next((h for h in held if h["ativo"] == asset), None)
    if held_pos and (tends["diario"] == "BAIXA" or price < held_pos["stop"]):
        direction = "VENDA"
    elif not blocks and score >= need:
        direction = "COMPRA"
    else:
        direction = "AGUARDAR"
    sig["direcao"] = direction
    sig["dados_ok"] = True

    # ---- dimensionamento
    risk_pct = RISK_MAX if (score >= 85 and mode["modo"] == "AGRESSIVO CONTROLADO") else RISK_BASE
    risk_brl = CAPITAL * risk_pct
    per_unit_risk = (R + 2 * cost * entry) * fx
    qty = risk_brl / per_unit_risk
    if market == "B3":
        qty = math.floor(qty)
    cap = CAPITAL * MAX_POS_FRAC
    if qty * entry * fx > cap:
        qty = math.floor(cap / (entry * fx)) if market == "B3" else cap / (entry * fx)
    qty = r2(qty, 0 if market == "B3" else 6)
    real_risk = qty * per_unit_risk
    sig.update({
        "entrada": smart_round(entry), "stop": smart_round(stop), "alvo1": smart_round(t1), "alvo2": smart_round(t2), "alvo3": smart_round(t3),
        "rr": f"1:{rr_struct:.1f} até a resistência" if near_res else "1:2 / 1:3 / 1:4 (sem resistência relevante acima)",
        "rr_num": r2(min(rr_struct, 4.0), 2),
        "risco_brl": r2(real_risk, 2), "risco_pct": r2(real_risk / CAPITAL * 100, 2),
        "qtd": qty, "valor_posicao_brl": r2(qty * entry * fx, 2),
        "tamanho": (f"{int(qty)} ações (R$ {qty*entry*fx:,.2f})" if market == "B3" else f"{qty} {asset} (R$ {qty*entry*fx:,.2f})").replace(",", "X").replace(".", ",").replace("X", "."),
        "invalidacao": f"Fechamento diário abaixo de {smart_round(stop)} ou perda da EMA21 diária ({ind['ema21']}) com volume.",
    })
    if direction == "COMPRA" and tends["1h"] == "BAIXA":
        sig["entrada_obs"] = "Refinamento 1h: aguardar 1h voltar acima da EMA9 antes de entrar."
    conf = "ALTA" if score >= 85 else "MÉDIA" if score >= 70 else "BAIXA"
    sig["confianca"] = conf
    just = []
    if tends["diario"] == "ALTA": just.append("estrutura diária de alta (preço acima de EMA21 e MM50, médias inclinadas para cima)")
    if tends["semanal"] == "ALTA": just.append("tendência semanal favorável")
    if 45 <= x["rsi"] <= 70: just.append(f"RSI {x['rsi']:.0f} com espaço para subir")
    if x["macdh"] > 0: just.append("MACD positivo")
    if vr >= 1.2 and up_day: just.append(f"volume {vr:.1f}x a média de 20 períodos em dia de alta")
    if price > x["vwap20"]: just.append("preço acima da VWAP de 20 períodos")
    if not just: just.append("sem confluência técnica relevante")
    sig["justificativa"] = "; ".join(just).capitalize() + "."
    if direction == "COMPRA":
        sig["acao"] = "Oportunidade para autorização humana (Operação Assistida). Entrar apenas com o tamanho indicado."
    elif direction == "VENDA":
        sig["acao"] = "Encerrar ou reduzir a posição: estrutura perdida."
    else:
        sig["acao"] = "AGUARDAR: " + (", ".join(blocks) if blocks else f"pontuação {score} abaixo do mínimo de {need} no modo {mode['modo']}") + "."
    return sig


# ---------------------------------------------------------------- coletores
def frames_crypto(sym):
    W = add_ind(binance_klines(sym, "1w", 300))
    D = add_ind(binance_klines(sym, "1d", 1000))
    H4 = add_ind(binance_klines(sym, "4h", 300))
    H1 = add_ind(binance_klines(sym, "1h", 300))
    return {"W": W, "D": D, "H4": H4, "H1": H1}

def coingecko_frames(cg_id):
    """Para tokens sem par na Binance: candles montados a partir dos precos da CoinGecko.
    Ultimos 90 dias com dados horarios (maxima/minima reais da serie horaria);
    antes disso, apenas o fechamento diario."""
    base = f"https://api.coingecko.com/api/v3/coins/{urllib.parse.quote(cg_id)}/market_chart?vs_currency=usd&days="
    def to_df(j):
        p = pd.DataFrame(j["prices"], columns=["t", "c"]); v = pd.DataFrame(j["total_volumes"], columns=["t", "fv"])
        df = p.merge(v, on="t", how="left"); df["t"] = pd.to_datetime(df["t"], unit="ms", utc=True)
        return df.set_index("t")
    daily = to_df(get_json(base + "365&interval=daily", pause=8)); time.sleep(6)
    hourly = to_df(get_json(base + "90", pause=8)); time.sleep(6)
    h = hourly.copy(); h["o"] = h["h"] = h["l"] = h["c"]; h["fv"] = h["fv"].diff().clip(lower=0).fillna(0) / 24
    h["v"] = h["fv"] / h["c"]
    H1 = h[["o", "h", "l", "c", "v", "fv"]]
    agg = {"o": "first", "h": "max", "l": "min", "c": "last", "v": "sum", "fv": "sum"}
    recent = H1.resample("1D").agg(agg).dropna(subset=["c"])
    old = daily[daily.index < recent.index[0]].copy()
    old["o"] = old["h"] = old["l"] = old["c"]; old["v"] = old["fv"] / old["c"]
    recent["fv"] = recent["fv"]; recent["v"] = recent["fv"] / recent["c"]
    D = pd.concat([old[["o", "h", "l", "c", "v", "fv"]], recent])
    D["fv"] = daily["fv"].reindex(D.index, method="nearest").values  # volume 24h diario da CoinGecko
    D["v"] = D["fv"] / D["c"]
    return {"W": add_ind(resample(D, "W-MON")), "D": add_ind(D), "H4": add_ind(H1.resample("4h").agg(agg).dropna(subset=["c"])),
            "H1": add_ind(H1)}

def load_config():
    cfg = load_json(os.path.join(ROOT, "config.json"), {})
    return cfg.get("incluir", {}), {x.upper() for x in cfg.get("excluir", [])}

def b3_universe():
    cfg = load_json(os.path.join(ROOT, "config.json"), {})
    exc = {x.upper() for x in cfg.get("excluir", [])}
    uni = {k: v for k, v in B3_UNIVERSE.items() if k not in exc}
    for tk in cfg.get("b3_incluir", []):
        if tk.upper() not in uni and tk.upper() not in exc:
            uni[tk.upper()] = "Incluída por você"
    return uni

def frames_b3(tk):
    d, meta = yahoo_chart(tk + ".SA", "5y", "1d")
    h, _ = yahoo_chart(tk + ".SA", "60d", "60m")
    W = add_ind(resample(d, "W-MON"))
    D = add_ind(d)
    H1 = add_ind(h)
    H4 = add_ind(resample(h, "4h"))
    return {"W": W, "D": D, "H4": H4, "H1": H1}, meta

def coingecko_markets(category=None, ids=None, per_page=100):
    p = {"vs_currency": "usd", "order": "market_cap_desc", "per_page": per_page, "page": 1,
         "price_change_percentage": "7d,30d"}
    if category: p["category"] = category
    if ids: p["ids"] = ids
    return get_json("https://api.coingecko.com/api/v3/coins/markets?" + urllib.parse.urlencode(p), pause=8)

def fund_crypto(c):
    """Pontos de 'fundamentos' cripto a partir de dados reais de mercado: tokenomics
    (capitalização circulante / FDV) e profundidade (volume / capitalização)."""
    mc, fdv, vol = c.get("market_cap") or 0, c.get("fully_diluted_valuation") or 0, c.get("total_volume") or 0
    ratio = mc / fdv if fdv else None
    pts = 2
    riscos = []
    if ratio is not None:
        pts = 8 if ratio >= 0.7 else 5 if ratio >= 0.4 else 2
        if ratio < 0.5: riscos.append(f"apenas {ratio*100:.0f}% da oferta em circulação: risco de diluição por desbloqueios")
    if mc >= 10e9: pts = min(10, pts + 2)
    texto = (f"Capitalização US$ {mc/1e9:.2f} bi; FDV US$ {fdv/1e9:.2f} bi; circulante/FDV {ratio*100:.0f}%; "
             f"volume 24h US$ {vol/1e6:,.0f} mi (CoinGecko).") if ratio else f"Capitalização US$ {mc/1e9:.2f} bi (CoinGecko); FDV indisponível."
    return {"pts": pts, "texto": texto, "riscos": riscos}

def select_alts(binance_set):
    """Seleção dinâmica: 3 por ecossistema, com filtros de liquidez, tokenomics e listagem na Binance."""
    groups = {"solana": "solana-ecosystem", "sui": "sui-ecosystem", "ethereum": "ethereum-ecosystem"}
    raw = {}
    for g, cat in groups.items():
        raw[g] = coingecko_markets(category=cat, per_page=150)
        time.sleep(7)
    raw["outros"] = coingecko_markets(per_page=200)
    time.sleep(7)
    try:
        memes = {c["id"] for c in coingecko_markets(category="meme-token", per_page=250)}
    except Exception:
        memes = set()
    eco_ids = {c["id"] for g in ("solana", "sui", "ethereum") for c in raw[g]}
    eth_ids = {c["id"] for c in raw["ethereum"]}
    incluir, excluir = load_config()
    forced_ids = [x["coingecko"] for lst in incluir.values() for x in lst]
    forced = {}
    if forced_ids:
        try:
            forced = {c["id"]: c for c in coingecko_markets(ids=",".join(forced_ids))}
        except Exception:
            forced = {}
        time.sleep(7)
    chosen, used, report = {}, set(forced), {}
    min_mc = {"solana": 150e6, "sui": 25e6, "ethereum": 300e6, "outros": 500e6}
    for g in ("solana", "sui", "ethereum", "outros"):
        cands, rejected = [], 0
        for c in raw[g]:
            s = (c.get("symbol") or "").lower()
            name = (c.get("name") or "").lower()
            if c["id"] in used or s in STABLE or s in MAJORS or any(w in name for w in BAD_WORDS) or s.upper() in excluir:
                continue
            if g == "outros" and c["id"] in eco_ids:
                continue
            if g in ("solana", "sui") and c["id"] in eth_ids:
                continue  # token multichain nascido no Ethereum: nao conta como projeto nativo
            if c["id"] in memes or abs((c.get("current_price") or 0) - 1) < 0.03:
                rejected += 1; continue  # memecoins e moedas atreladas ao dolar ficam fora
            mc, fdv, vol = c.get("market_cap") or 0, c.get("fully_diluted_valuation") or 0, c.get("total_volume") or 0
            pair = s.upper() + "USDT"
            ok = (mc >= min_mc[g] and vol >= 0.02 * mc and (not fdv or mc / fdv >= 0.3) and pair in binance_set)
            if not ok:
                rejected += 1; continue
            rs30 = c.get("price_change_percentage_30d_in_currency") or 0
            q = math.log10(mc) * 2 + min(vol / mc, 0.5) * 10 + max(min(rs30, 60), -60) / 20 + ((mc / fdv) if fdv else 0.5) * 2
            cands.append((q, c, pair))
        cands.sort(key=lambda z: -z[0])
        fixed = []
        for x in incluir.get(g, []):
            c = forced.get(x["coingecko"])
            if not c:
                continue
            pair = x["simbolo"].upper() + "USDT"
            mc, fdv, vol = c.get("market_cap") or 0, c.get("fully_diluted_valuation") or 0, c.get("total_volume") or 0
            falhas = []
            if mc < min_mc[g]: falhas.append(f"capitalização US$ {mc/1e6:,.0f} mi abaixo do mínimo do grupo")
            if mc and vol < 0.02 * mc: falhas.append("volume diário abaixo de 2% da capitalização")
            if fdv and mc / fdv < 0.3: falhas.append(f"só {mc/fdv*100:.0f}% da oferta em circulação")
            if pair not in binance_set: falhas.append("sem par spot na Binance (dados pela CoinGecko)")
            c = dict(c); c["_manual"] = falhas
            fixed.append((c, pair if pair in binance_set else None))
        chosen[g] = (fixed + [(c, pair) for q, c, pair in cands])[:max(3, len(fixed))]
        used |= {c["id"] for c, _ in chosen[g]}
        report[g] = {"avaliados": len(raw[g]), "reprovados_filtros": rejected}
    return chosen, report


# ---------------------------------------------------------------- carteira simulada
def update_portfolio(port, sigs_by_asset, prices_brl, h1_by_asset, fx_by_asset, ts):
    events = []
    for p in list(port["positions"]):
        H1 = h1_by_asset.get(p["ativo"])
        if H1 is None:
            continue
        since = pd.Timestamp(p["ultimo_check"])
        bars = H1[H1.index > since]
        fx = fx_by_asset.get(p["ativo"], 1.0)
        closed = False
        for t, b in bars.iterrows():
            if b["l"] <= p["stop"]:
                px = p["stop"]; motivo = "stop" if not p["parcial"] else "stop no breakeven"
                closed = True
            elif not p["parcial"] and b["h"] >= p["alvo1"]:
                half = p["qtd"] / 2 if p["mercado"] == "CRIPTO" else math.floor(p["qtd"] / 2)
                if half > 0:
                    cost = COST[p["mercado"]] * p["alvo1"] * half * fx
                    pnl = (p["alvo1"] - p["entrada"]) * half * fx - cost
                    port["cash"] += p["alvo1"] * half * fx - cost
                    p["qtd"] = r2(p["qtd"] - half, 6); p["parcial"] = True; p["pnl_realizado"] = r2(p.get("pnl_realizado", 0) + pnl)
                    events.append({"tipo": "PARCIAL_ALVO1", "ativo": p["ativo"], "preco": p["alvo1"], "qtd": half, "pnl_brl": r2(pnl), "quando": iso(t.to_pydatetime())})
                p["stop"] = p["entrada"]
                continue
            elif b["h"] >= p["alvo2"]:
                px = p["alvo2"]; motivo = "alvo 2"; closed = True
            if closed:
                cost = COST[p["mercado"]] * px * p["qtd"] * fx
                pnl = (px - p["entrada"]) * p["qtd"] * fx - cost
                port["cash"] += px * p["qtd"] * fx - cost
                total = r2(pnl + p.get("pnl_realizado", 0))
                trade = {"id": p["id"], "sinal_id": p["sinal_id"], "ativo": p["ativo"], "mercado": p["mercado"], "aberta": p["aberta"],
                         "fechada": iso(t.to_pydatetime()), "entrada": p["entrada"], "saida": px, "motivo": motivo,
                         "pnl_brl": total, "risco_brl": p["risco_brl"], "R": r2(total / p["risco_brl"], 2) if p["risco_brl"] else None,
                         "regime": p["regime"], "pontuacao": p["pontuacao"]}
                append_jsonl(os.path.join(STATE, "trades.jsonl"), trade)
                events.append({"tipo": "FECHADA", **trade, "quando": trade["fechada"]})
                port["positions"].remove(p)
                break
        if not closed:
            p["ultimo_check"] = str(H1.index[-1])
            s = sigs_by_asset.get(p["ativo"])
            if s and s.get("direcao") == "VENDA":
                px = s["cotacao"]
                cost = COST[p["mercado"]] * px * p["qtd"] * fx
                pnl = (px - p["entrada"]) * p["qtd"] * fx - cost
                port["cash"] += px * p["qtd"] * fx - cost
                total = r2(pnl + p.get("pnl_realizado", 0))
                trade = {"id": p["id"], "sinal_id": p["sinal_id"], "ativo": p["ativo"], "mercado": p["mercado"], "aberta": p["aberta"],
                         "fechada": ts, "entrada": p["entrada"], "saida": px, "motivo": "invalidação (estrutura perdida)",
                         "pnl_brl": total, "risco_brl": p["risco_brl"], "R": r2(total / p["risco_brl"], 2) if p["risco_brl"] else None,
                         "regime": p["regime"], "pontuacao": p["pontuacao"]}
                append_jsonl(os.path.join(STATE, "trades.jsonl"), trade)
                events.append({"tipo": "FECHADA", **trade, "quando": ts})
                port["positions"].remove(p)
    return events

def open_positions(port, signals, h1_by_asset, fx_by_asset, ts, modes):
    events = []
    for s in sorted([s for s in signals if s.get("direcao") == "COMPRA"], key=lambda z: -z["pontuacao"]):
        if len(port["positions"]) >= MAX_POSITIONS: break
        if any(p["ativo"] == s["ativo"] for p in port["positions"]): continue
        if s["mercado"] == "B3" and s.get("pregao_fechado"):
            continue  # simulacao so abre com pregao aberto
        fx = fx_by_asset.get(s["ativo"], 1.0)
        val = s["qtd"] * s["entrada"] * fx
        cost = COST[s["mercado"]] * val
        if s["qtd"] <= 0 or port["cash"] - val - cost < CAPITAL * CASH_RESERVE:
            continue
        port["cash"] -= val + cost
        H1 = h1_by_asset.get(s["ativo"])
        port["positions"].append({"id": "P" + uuid.uuid4().hex[:8], "sinal_id": s["sinal_id"], "ativo": s["ativo"], "mercado": s["mercado"],
                                  "setor": s.get("setor"), "qtd": s["qtd"], "entrada": s["entrada"], "stop": s["stop"], "alvo1": s["alvo1"],
                                  "alvo2": s["alvo2"], "risco_brl": s["risco_brl"], "aberta": ts, "parcial": False,
                                  "ultimo_check": str(H1.index[-1]), "regime": modes[s["mercado"]]["modo"], "pontuacao": s["pontuacao"]})
        events.append({"tipo": "ABERTA", "ativo": s["ativo"], "qtd": s["qtd"], "preco": s["entrada"], "quando": ts})
    return events

def perf(trades, curve):
    if not trades:
        return {"n": 0}
    pnl = np.array([t["pnl_brl"] for t in trades])
    Rs = np.array([t["R"] for t in trades if t.get("R") is not None])
    w, l = pnl[pnl > 0], pnl[pnl <= 0]
    out = {"n": len(trades), "acerto": r2(len(w) / len(pnl) * 100, 1), "pf": r2(w.sum() / -l.sum(), 2) if l.sum() < 0 else None,
           "expect_brl": r2(pnl.mean()), "expect_R": r2(Rs.mean(), 2) if len(Rs) else None, "pnl_total": r2(pnl.sum())}
    eq = np.array([c["equity"] for c in curve]) if curve else np.array([CAPITAL])
    out["dd_max_pct"] = r2(((eq / np.maximum.accumulate(eq)) - 1).min() * 100, 2)
    if len(curve) >= 30:
        rets = np.diff(eq) / eq[:-1]
        out["sharpe"] = r2(rets.mean() / rets.std() * math.sqrt(3 * 252), 2) if rets.std() > 0 else None
    else:
        out["sharpe"] = None
    by = {}
    for k in ("ativo", "regime"):
        g = {}
        for t in trades:
            g.setdefault(t[k], []).append(t["pnl_brl"])
        by[k] = {a: {"n": len(v), "pnl": r2(sum(v)), "acerto": r2(sum(1 for z in v if z > 0) / len(v) * 100, 0)} for a, v in g.items()}
    out["por"] = by
    return out


# ---------------------------------------------------------------- principal
def main():
    t0 = now_brt()
    ts = iso(t0)
    os.makedirs(STATE, exist_ok=True); os.makedirs(OUT, exist_ok=True)
    errors = []
    port = load_json(os.path.join(STATE, "portfolio.json"), {"cash": CAPITAL, "positions": [], "curve": [], "inicio": ts})

    # ---- macro e cambio
    macro = {}
    try:
        u = get_json("https://data-api.binance.vision/api/v3/ticker/price?symbol=USDTBRL")
        usdt_brl = float(u["price"])
        macro["USDT/BRL"] = {"valor": r2(usdt_brl, 4), "fonte": "Binance", "horario": ts}
    except Exception as e:
        errors.append(str(e)); usdt_brl = None
    for sym, label in (("USDBRL=X", "Dólar (USD/BRL)"), ("^TNX", "Juros EUA 10 anos (%)"), ("^GSPC", "S&P 500"), ("BZ=F", "Petróleo Brent (US$)")):
        try:
            d, m = yahoo_chart(sym, "1mo", "1d")
            macro[label] = {"valor": r2(m.get("regularMarketPrice"), 4), "var_dia": r2((d['c'].iloc[-1] / d['c'].iloc[-2] - 1) * 100, 2),
                            "var_mes": r2((d['c'].iloc[-1] / d['c'].iloc[0] - 1) * 100, 2), "fonte": "Yahoo Finance",
                            "horario": iso(datetime.fromtimestamp(m.get("regularMarketTime", 0), tz=timezone.utc))}
        except Exception as e:
            errors.append(f"{label}: {e}")
    try:
        sel = get_json("https://api.bcb.gov.br/dados/serie/bcdata.sgs.432/dados/ultimos/1?formato=json", tries=1)
        macro["Selic meta (% a.a.)"] = {"valor": float(sel[0]["valor"].replace(",", ".")), "fonte": "Banco Central (SGS 432)", "horario": sel[0]["data"]}
    except Exception:
        macro["Selic meta (% a.a.)"] = {"valor": None, "fonte": "Banco Central (SGS 432)", "horario": None, "obs": "API do BCB indisponível neste ciclo"}

    # ---- IBOVESPA
    modes = {}
    ibov = None
    try:
        d, m = yahoo_chart("^BVSP", "5y", "1d")
        D = add_ind(d); W = add_ind(resample(d, "W-MON"))
        modes["B3"] = market_mode(D, W, "B3", (port["curve"][-1]["equity"] / max(c["equity"] for c in port["curve"]) - 1) if port["curve"] else 0)
        last_t = datetime.fromtimestamp(m["regularMarketTime"], tz=timezone.utc)
        ibov = {"cotacao": r2(m["regularMarketPrice"], 0), "var_dia": r2((m["regularMarketPrice"] / D["c"].iloc[-2] - 1) * 100, 2),
                "horario": iso(last_t), "fonte": "Yahoo Finance (^BVSP)", "atraso": "até ~15 min de atraso",
                "spark": [r2(v, 0) for v in D["c"].tail(250).tolist()], "spark_t": [D.index[-250].strftime("%d/%m/%Y"), D.index[-1].strftime("%d/%m/%Y")],
                "mm50": r2(D["sma50"].iloc[-1], 0), "mm200": r2(D["sma200"].iloc[-1], 0), "rsi": r2(D["rsi"].iloc[-1], 1),
                "max52": r2(D["h"].tail(252).max(), 0), "min52": r2(D["l"].tail(252).min(), 0), **modes["B3"]}
    except Exception as e:
        errors.append(f"IBOV: {e}")
        modes["B3"] = {"modo": "DEFENSIVO", "motivos": ["dados do IBOVESPA indisponíveis"]}

    hour = t0.hour + t0.minute / 60
    b3_closed = t0.weekday() >= 5 or not (10 <= hour < 18)

    # ---- cripto majors
    try:
        bset = binance_symbols()
    except Exception as e:
        errors.append(str(e)); bset = set()
    signals, h1_by, fx_by = [], {}, {}
    held = port["positions"]
    crypto_frames = {}
    for a in ("BTC", "ETH", "SOL"):
        try:
            crypto_frames[a] = frames_crypto(a + "USDT")
        except Exception as e:
            errors.append(f"{a}: {e}")
    if "BTC" in crypto_frames:
        modes["CRIPTO"] = market_mode(crypto_frames["BTC"]["D"], crypto_frames["BTC"]["W"], "CRIPTO")
    else:
        modes["CRIPTO"] = {"modo": "DEFENSIVO", "motivos": ["dados do BTC indisponíveis"]}

    # dominancia BTC
    try:
        g = get_json("https://api.coingecko.com/api/v3/global", pause=8)["data"]
        macro["Dominância BTC (%)"] = {"valor": r2(g["market_cap_percentage"]["btc"], 2), "fonte": "CoinGecko", "horario": ts}
        macro["Cap. total cripto (US$ tri)"] = {"valor": r2(g["total_market_cap"]["usd"] / 1e12, 3), "var_dia": r2(g.get("market_cap_change_percentage_24h_usd"), 2), "fonte": "CoinGecko", "horario": ts}
    except Exception as e:
        errors.append(f"global: {e}")
    time.sleep(6)
    try:
        majors_cg = {c["symbol"].upper(): c for c in coingecko_markets(ids="bitcoin,ethereum,solana")}
    except Exception as e:
        errors.append(f"cg majors: {e}"); majors_cg = {}
    time.sleep(6)

    def crypto_signal(a, frames, group, cg=None, binance=True):
        H1 = frames["H1"]
        if binance:
            meta = {"fonte": "Binance spot (par USDT)", "atraso": "tempo real (candle 1h em formação)", "horario": iso(datetime.now(timezone.utc)),
                    "moeda": "USDT"}
        else:
            meta = {"fonte": "CoinGecko (preço agregado em US$; candles aproximados a partir de dados horários)",
                    "atraso": "até ~5 min de atraso", "horario": iso(H1.index[-1].to_pydatetime()), "moeda": "USD"}
        fx = usdt_brl or 0
        s = analyze(a, "CRIPTO", frames, meta, modes["CRIPTO"], held, fx=fx, fund=fund_crypto(cg) if cg else None)
        s["grupo"] = group
        if cg:
            s["nome"] = cg.get("name"); s["cap_usd"] = cg.get("market_cap"); s["var_7d"] = r2(cg.get("price_change_percentage_7d_in_currency"), 1)
            s["var_30d"] = r2(cg.get("price_change_percentage_30d_in_currency"), 1)
        h1_by[a] = H1; fx_by[a] = fx
        return s

    if usdt_brl:
        for a, fr in crypto_frames.items():
            signals.append(crypto_signal(a, fr, "prioritarias", majors_cg.get(a)))

    # ---- altcoins dinamicas
    alt_report = {}
    cache_path = os.path.join(STATE, "alts_cache.json")
    try:
        try:
            chosen, alt_report = select_alts(bset)
            save_json(cache_path, {"quando": ts, "chosen": chosen, "report": alt_report})
        except Exception as e:
            cache = load_json(cache_path, None)
            if not cache:
                raise
            chosen, alt_report = cache["chosen"], cache["report"]
            alt_report["_aviso"] = f"CoinGecko indisponível neste ciclo; seleção reaproveitada de {cache['quando'][:16].replace('T', ' ')}"
            errors.append(f"seleção de altcoins: {e} (usada a seleção anterior)")
        for g, lst in chosen.items():
            for c, pair in lst:
                a = c["symbol"].upper()
                try:
                    if pair:
                        fr = frames_crypto(pair)
                    else:
                        fr = coingecko_frames(c["id"])
                    sg = crypto_signal(a, fr, g, c, binance=bool(pair))
                    if c.get("_manual") is not None:
                        sg["manual"] = True
                        sg["riscos"] = [f"Incluído por você; não passou no filtro: {f}" for f in c["_manual"]] + sg.get("riscos", [])
                    signals.append(sg)
                except Exception as e:
                    errors.append(f"{a}: {e}")
    except Exception as e:
        errors.append(f"seleção de altcoins: {e}")

    # ---- acoes B3
    for tk, setor in b3_universe().items():
        try:
            fr, m = frames_b3(tk)
            last_t = datetime.fromtimestamp(m["regularMarketTime"], tz=timezone.utc)
            meta = {"fonte": "Yahoo Finance", "atraso": "fechamento do pregão" if b3_closed else "até ~15 min de atraso",
                    "horario": iso(last_t), "moeda": "BRL", "setor": setor, "fechado": b3_closed}
            s = analyze(tk, "B3", fr, meta, modes["B3"], held, fx=1.0)
            s["pregao_fechado"] = b3_closed
            s["grupo"] = "b3"
            # forca relativa vs IBOV (60 pregoes)
            if ibov:
                s["forca_rel_60d"] = r2((fr["D"]["c"].iloc[-1] / fr["D"]["c"].iloc[-61] - 1) * 100 - (ibov["spark"][-1] / ibov["spark"][-61] - 1) * 100, 1)
            h1_by[tk] = fr["H1"]; fx_by[tk] = 1.0
            signals.append(s)
            time.sleep(0.4)
        except Exception as e:
            errors.append(f"{tk}: {e}")

    # ---- probabilidade (backtest) para os ativos com sinal ou pontuacao >= 60
    for s in signals:
        if not s.get("dados_ok"):
            s["probabilidade"] = "PROBABILIDADE NÃO VALIDADA ESTATISTICAMENTE."; continue
        if s["direcao"] == "COMPRA" or (s.get("pontuacao") or 0) >= 60:
            try:
                if s["mercado"] == "B3":
                    d, _ = yahoo_chart(s["ativo"] + ".SA", "10y", "1d"); D = add_ind(d)
                elif s["fonte"].startswith("CoinGecko"):
                    s["probabilidade"] = "PROBABILIDADE NÃO VALIDADA ESTATISTICAMENTE (sem candles completos de corretora para backtest)."
                    continue
                else:
                    D = add_ind(binance_klines(s["ativo"] + "USDT", "1d", 1000))
                v = validate(D, COST[s["mercado"]])
                s["backtest"] = v; s["probabilidade"] = v["texto"]
            except Exception as e:
                s["probabilidade"] = "PROBABILIDADE NÃO VALIDADA ESTATISTICAMENTE."; errors.append(f"backtest {s['ativo']}: {e}")
        else:
            s["probabilidade"] = "PROBABILIDADE NÃO VALIDADA ESTATISTICAMENTE (setup ausente: backtest não executado)."

    # ---- registrar sinais emitidos (somente COMPRA/VENDA), imutavel
    hist_path = os.path.join(STATE, "signals.jsonl")
    for s in signals:
        if s["direcao"] in ("COMPRA", "VENDA"):
            s["sinal_id"] = "S" + t0.strftime("%Y%m%d%H%M") + "-" + s["ativo"]
            append_jsonl(hist_path, {k: s.get(k) for k in ("sinal_id", "ativo", "mercado", "direcao", "cotacao", "entrada", "stop", "alvo1", "alvo2", "alvo3",
                                                             "pontuacao", "justificativa", "probabilidade", "risco_brl", "qtd")}
                         | {"emitido": ts, "regime": modes[s["mercado"]]["modo"]})

    # ---- carteira simulada
    by = {s["ativo"]: s for s in signals}
    ev = update_portfolio(port, by, None, h1_by, fx_by, ts)
    ev += open_positions(port, signals, h1_by, fx_by, ts, modes)
    mtm = 0
    for p in port["positions"]:
        s = by.get(p["ativo"]); fx = fx_by.get(p["ativo"], 1.0)
        px = s["cotacao"] if s and s.get("cotacao") else p["entrada"]
        p["preco_atual"] = px; p["valor_brl"] = r2(px * p["qtd"] * fx); p["pnl_aberto"] = r2((px - p["entrada"]) * p["qtd"] * fx)
        mtm += px * p["qtd"] * fx
    equity = port["cash"] + mtm
    port["curve"].append({"t": ts, "equity": r2(equity)})
    port["cash"] = r2(port["cash"])
    save_json(os.path.join(STATE, "portfolio.json"), port)
    for e in ev:
        append_jsonl(os.path.join(STATE, "events.jsonl"), e)

    trades = read_jsonl(os.path.join(STATE, "trades.jsonl"))
    performance = perf(trades, port["curve"])
    exposure = {"caixa_pct": r2(port["cash"] / equity * 100, 1) if equity else None,
                "b3_pct": r2(sum(p["valor_brl"] for p in port["positions"] if p["mercado"] == "B3") / equity * 100, 1),
                "cripto_pct": r2(sum(p["valor_brl"] for p in port["positions"] if p["mercado"] == "CRIPTO") / equity * 100, 1),
                "risco_aberto_brl": r2(sum(max((p["entrada"] - p["stop"]) * p["qtd"] * fx_by.get(p["ativo"], 1), 0) for p in port["positions"]))}

    ranking = sorted([s for s in signals if s.get("pontuacao") is not None], key=lambda z: -z["pontuacao"])
    compra = [s for s in signals if s["direcao"] == "COMPRA"]
    data = {
        "versao": "2.0", "gerado": ts, "proximo_ciclo": None, "capital": CAPITAL, "modos": modes, "ibov": ibov, "macro": macro,
        "pregao_fechado": b3_closed, "sinais": signals, "ranking": [s["ativo"] for s in ranking],
        "resumo": {"compra": len(compra), "venda": sum(1 for s in signals if s["direcao"] == "VENDA"), "aguardar": sum(1 for s in signals if s["direcao"] == "AGUARDAR"),
                   "analisados": len(signals), "sem_dados": sum(1 for s in signals if not s.get("dados_ok"))},
        "veredito": None if compra else "NENHUMA OPERAÇÃO COM VANTAGEM SUFICIENTE NO MOMENTO. RECOMENDAÇÃO: AGUARDAR.",
        "selecao_alts": alt_report, "config": load_json(os.path.join(ROOT, "config.json"), {}),
        "carteira": {"caixa": port["cash"], "patrimonio": r2(equity), "inicio": port.get("inicio"), "posicoes": port["positions"],
                     "curva": port["curve"][-400:], "exposicao": exposure, "eventos_ciclo": ev},
        "historico": {"sinais": read_jsonl(hist_path)[-300:], "operacoes": trades[-300:], "desempenho": performance},
        "erros": errors, "duracao_s": r2((now_brt() - t0).total_seconds(), 1),
    }
    save_json(os.path.join(OUT, "data.json"), data)
    print(json.dumps({"ok": True, "gerado": ts, "sinais": len(signals), "compra": [s["ativo"] for s in compra],
                      "modos": {k: v["modo"] for k, v in modes.items()}, "erros": errors[:10], "duracao_s": data["duracao_s"]}, ensure_ascii=False))

if __name__ == "__main__":
    main()
