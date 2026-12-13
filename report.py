#!/usr/bin/env python3
"""INVEST AI PRO 2.0 - relatorio do ciclo.

Sempre gera um relatorio automatico a partir de docs/data.json (sem inventar nada).
Se o segredo ANTHROPIC_API_KEY existir no GitHub, pede ao Claude um relatorio
analitico com busca de noticias (classificadas como Confirmada / Esperada /
Rumor / Sem confirmacao). A chave fica apenas no servidor (GitHub Actions),
nunca no painel publico.
"""
import json, os, re, sys
from datetime import datetime, timezone, timedelta

ROOT = os.path.dirname(os.path.abspath(__file__))
DOCS = os.path.join(ROOT, "docs")
BRT = timezone(timedelta(hours=-3))
MODEL = "claude-opus-5-5"


def fmt(v, n=2):
    if v is None:
        return "indisponível"
    s = f"{v:,.{n}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def automatic(d):
    L = []
    m = d["modos"]
    L.append(f"## Ciclo de {d['gerado'][:16].replace('T', ' ')} (Brasília)")
    L.append("")
    if d.get("veredito"):
        L.append(f"**{d['veredito']}**")
    else:
        L.append(f"**{d['resumo']['compra']} oportunidade(s) de compra para autorização humana.**")
    L.append("")
    L.append("### Regime de mercado")
    for k, nome in (("B3", "Bolsa brasileira"), ("CRIPTO", "Criptomoedas")):
        if k in m:
            L.append(f"- {nome}: **{m[k]['modo']}**. " + "; ".join(m[k].get("motivos", [])).capitalize() + ".")
    if d.get("ibov"):
        i = d["ibov"]
        L.append(f"- IBOVESPA {fmt(i['cotacao'], 0)} pts ({fmt(i['var_dia'])}% no dia), {fmt(i['dist_max52'], 1)}% da máxima de 52 semanas.")
    L.append("")
    L.append("### Ranking de qualidade (pontuação não é probabilidade)")
    by = {s["ativo"]: s for s in d["sinais"]}
    for a in d["ranking"][:8]:
        s = by[a]
        L.append(f"- {a} ({s['mercado']}): {s['pontuacao']}/100, {s['classe'].lower()}, {s['direcao']}. {s.get('acao', '')}")
    L.append("")
    L.append("### Carteira simulada")
    c = d["carteira"]
    L.append(f"- Patrimônio R$ {fmt(c['patrimonio'])}, caixa R$ {fmt(c['caixa'])} ({fmt(c['exposicao']['caixa_pct'], 1)}%), {len(c['posicoes'])} posição(ões) aberta(s).")
    for e in c.get("eventos_ciclo", []):
        L.append(f"- Evento: {e['tipo']} {e['ativo']} ({e.get('motivo', '')}).")
    if d.get("erros"):
        L.append("")
        L.append("### Dados indisponíveis neste ciclo")
        for e in d["erros"][:8]:
            L.append(f"- {e}")
    return "\n".join(L)


def compact(d):
    keep = ("ativo", "mercado", "cotacao", "var_dia", "direcao", "pontuacao", "tendencia", "entrada", "stop", "alvo1", "alvo2",
            "rr", "risco_brl", "probabilidade", "riscos", "setor", "grupo", "nome")
    return {"gerado": d["gerado"], "modos": d["modos"], "macro": d["macro"],
            "ibov": {k: v for k, v in (d.get("ibov") or {}).items() if k not in ("spark", "spark_t")},
            "resumo": d["resumo"], "veredito": d["veredito"], "carteira": {k: d["carteira"][k] for k in ("patrimonio", "caixa", "posicoes", "exposicao")},
            "desempenho": d["historico"]["desempenho"],
            "sinais": [{k: s.get(k) for k in keep} for s in d["sinais"]]}


PROMPT = """Você é o INVEST AI PRO, analista quantitativo independente, disciplinado e orientado por dados, para um investidor brasileiro de perfil arrojado (capital de referência R$ 5.000, swing trade, ações da B3 e criptomoedas).

Abaixo está o resultado do ciclo de análise, gerado por código a partir de fontes reais. Use somente estes números para preços, indicadores, pontuações e probabilidades. Nunca invente preços, métricas ou probabilidades. A pontuação não é probabilidade.

Tarefas:
1. Pesquise na web notícias das últimas 48 horas que possam afetar o IBOVESPA, os ativos com pontuação mais alta e BTC/ETH/SOL (macro Brasil, Fed, fiscal, regulação cripto, resultados). Classifique cada notícia como Confirmada, Esperada, Rumor ou Sem confirmação. Não use rumor como fundamento.
2. Escreva um relatório objetivo em português brasileiro, em Markdown, com: veredito do ciclo, regime de mercado, as 3 a 5 situações mais relevantes do ranking, riscos e eventos da semana, e o que faria mudar a postura. Se não houver sinal de COMPRA, termine com: "NENHUMA OPERAÇÃO COM VANTAGEM SUFICIENTE NO MOMENTO. RECOMENDAÇÃO: AGUARDAR."
3. Ao final, inclua um bloco ```json com uma lista "noticias", cada item com: titulo, fonte, url, data (AAAA-MM-DD), horario (HH:MM ou null), classificacao, impacto (alto/médio/baixo), ativos (lista).

Dados do ciclo:
"""


def with_claude(d):
    import anthropic
    client = anthropic.Anthropic()
    messages = [{"role": "user", "content": PROMPT + json.dumps(compact(d), ensure_ascii=False)}]
    tools = [{"type": "web_search_20260318", "name": "web_search", "max_uses": 8}]
    msg = None
    for _ in range(4):
        with client.messages.stream(model=MODEL, max_tokens=16000, messages=messages, tools=tools,
                                    output_config={"effort": "medium"}) as stream:
            msg = stream.get_final_message()
        if msg.stop_reason != "pause_turn":
            break
        messages = messages + [{"role": "assistant", "content": msg.content}]
    if msg is None or msg.stop_reason == "refusal":
        raise RuntimeError("resposta recusada ou vazia")
    text = "".join(b.text for b in msg.content if b.type == "text").strip()
    news = []
    mm = re.search(r"```json\s*(.*?)```", text, re.S)
    if mm:
        try:
            j = json.loads(mm.group(1))
            news = j.get("noticias", j) if isinstance(j, dict) else j
        except Exception:
            news = []
        text = (text[:mm.start()] + text[mm.end():]).strip()
    return text, news


def main():
    d = json.load(open(os.path.join(DOCS, "data.json")))
    rep = {"gerado": datetime.now(BRT).strftime("%Y-%m-%dT%H:%M:%S-03:00"), "ciclo": d["gerado"],
           "automatico": automatic(d), "ia": None, "noticias": [], "modelo": None, "erro_ia": None}
    if os.environ.get("ANTHROPIC_API_KEY"):
        try:
            rep["ia"], rep["noticias"] = with_claude(d)
            rep["modelo"] = MODEL
        except Exception as e:
            rep["erro_ia"] = f"{type(e).__name__}: {e}"[:300]
    path = os.path.join(DOCS, "reports.json")
    try:
        old = json.load(open(path))
    except Exception:
        old = []
    old.append(rep)
    json.dump(old[-60:], open(path, "w"), ensure_ascii=False, separators=(",", ":"))
    print(json.dumps({"ok": True, "ia": bool(rep["ia"]), "noticias": len(rep["noticias"]), "erro_ia": rep["erro_ia"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
