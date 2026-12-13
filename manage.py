#!/usr/bin/env python3
"""Adiciona ou remove ativos do config.json a partir do titulo de um pedido (issue).

Formatos aceitos (sem diferenciar maiusculas):
  [ativo] adicionar b3 WEGE3
  [ativo] adicionar solana JTO      (grupos: solana, sui, ethereum, outros)
  [ativo] remover ZEC
Escreve a resposta para o usuario em resultado.md.
"""
import json, os, re, sys, urllib.parse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from engine import get_json, yahoo_chart, binance_symbols

ROOT = os.path.dirname(os.path.abspath(__file__))
CFG = os.path.join(ROOT, "config.json")
GROUPS = ("solana", "sui", "ethereum", "outros")


def answer(msg, ok):
    with open(os.path.join(ROOT, "resultado.md"), "w") as f:
        f.write(msg + "\n\n---\n_Resposta automática do INVEST AI PRO_\n")
    print(msg)
    sys.exit(0 if ok else 2)


def main():
    title = os.environ.get("TITULO", "")
    m = re.match(r"^\s*\[ativo\]\s+(adicionar|remover)\s+(?:(b3|solana|sui|ethereum|outros)\s+)?([A-Za-z0-9.\-]{1,20})\s*$", title, re.I)
    if not m:
        answer("Não entendi o pedido. Use, por exemplo: `[ativo] adicionar b3 WEGE3`, `[ativo] adicionar sui DEEP` ou `[ativo] remover ZEC`.", False)
    acao, grupo, sym = m.group(1).lower(), (m.group(2) or "").lower(), m.group(3).upper().replace(".SA", "")
    cfg = json.load(open(CFG))
    cfg.setdefault("incluir", {}); cfg.setdefault("b3_incluir", []); cfg.setdefault("excluir", [])

    if acao == "remover":
        found = False
        if sym in cfg["b3_incluir"]:
            cfg["b3_incluir"].remove(sym); found = True
        for g in list(cfg["incluir"]):
            before = len(cfg["incluir"][g])
            cfg["incluir"][g] = [x for x in cfg["incluir"][g] if x["simbolo"].upper() != sym]
            found = found or len(cfg["incluir"][g]) != before
        if sym not in cfg["excluir"]:
            cfg["excluir"].append(sym)
        json.dump(cfg, open(CFG, "w"), ensure_ascii=False, indent=2)
        answer(f"{sym} foi removido e não entra mais na análise. O painel será atualizado em alguns minutos.", True)

    if not grupo:
        answer("Diga onde o ativo entra: `b3`, `solana`, `sui`, `ethereum` ou `outros`. Exemplo: `[ativo] adicionar b3 WEGE3`.", False)
    if sym in cfg["excluir"]:
        cfg["excluir"].remove(sym)

    if grupo == "b3":
        try:
            d, meta = yahoo_chart(sym + ".SA", "1y", "1d")
            if len(d) < 30:
                raise RuntimeError("histórico curto")
        except Exception:
            answer(f"Não encontrei a ação {sym} na B3 (fonte Yahoo Finance). Confira o código, por exemplo PETR4 ou WEGE3.", False)
        liq = float((d["c"] * d["v"]).tail(20).mean())
        if sym not in cfg["b3_incluir"]:
            cfg["b3_incluir"].append(sym)
        json.dump(cfg, open(CFG, "w"), ensure_ascii=False, indent=2)
        aviso = "" if liq >= 10e6 else f" Atenção: liquidez média de R$ {liq/1e6:.1f} mi por dia, baixa para swing trade."
        answer(f"Ação {sym} adicionada ao painel (última cotação R$ {d['c'].iloc[-1]:.2f}).{aviso} O painel será atualizado em alguns minutos.", True)

    # cripto: localizar o token na CoinGecko pelo simbolo
    res = get_json("https://api.coingecko.com/api/v3/search?query=" + urllib.parse.quote(sym), pause=10)
    coins = [c for c in res.get("coins", []) if (c.get("symbol") or "").upper() == sym]
    coins.sort(key=lambda c: c.get("market_cap_rank") or 10**9)
    if not coins:
        answer(f"Não encontrei a criptomoeda {sym} na CoinGecko. Confira o símbolo.", False)
    c = coins[0]
    for g in GROUPS:
        cfg["incluir"].setdefault(g, [])
        cfg["incluir"][g] = [x for x in cfg["incluir"][g] if x["simbolo"].upper() != sym]
    cfg["incluir"][grupo].append({"simbolo": sym, "coingecko": c["id"]})
    json.dump(cfg, open(CFG, "w"), ensure_ascii=False, indent=2)
    try:
        on_binance = (sym + "USDT") in binance_symbols()
    except Exception:
        on_binance = False
    fonte = "Binance" if on_binance else "CoinGecko (sem par na Binance, candles aproximados)"
    answer(f"{c['name']} ({sym}) adicionado ao grupo {grupo}. Ranking de capitalização: {c.get('market_cap_rank') or 'sem ranking'}. Dados: {fonte}. "
           f"Se não for esse token, remova e me avise. O painel será atualizado em alguns minutos.", True)


if __name__ == "__main__":
    main()
