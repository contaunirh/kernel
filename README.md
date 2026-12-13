# INVEST AI PRO 2.0 · Kernel In Panic

Painel de inteligência de investimentos para ações da B3, IBOVESPA e criptomoedas.
Análise técnica multitemporal (semanal, diário, 4h, 1h), regime de mercado
(agressivo controlado, seletivo, defensivo), pontuação de 0 a 100, gestão de risco
para capital de referência de R$ 5.000, backtest walk-forward, carteira simulada,
histórico imutável e relatórios.

**Ferramenta de análise e simulação. Não é recomendação de investimento. Nenhuma ordem real é executada.**

## Como funciona

1. Três vezes por dia (11h, 15h e 21h de Brasília) o GitHub Actions roda `engine.py`.
2. O motor busca dados públicos (Binance, CoinGecko, Yahoo Finance, Banco Central),
   calcula indicadores e grava o resultado em `docs/data.json`.
3. `report.py` escreve o relatório do ciclo em `docs/reports.json`.
   Se existir o segredo `ANTHROPIC_API_KEY`, o Claude escreve uma análise com notícias
   classificadas (Confirmada, Esperada, Rumor, Sem confirmação).
4. O GitHub Pages publica a pasta `docs/` como site. O painel só lê arquivos: nenhuma chave
   fica exposta no site.

## Pastas

| Caminho | O que é |
|---|---|
| `docs/index.html` | O painel (site) |
| `docs/data.json` | Resultado do último ciclo |
| `docs/reports.json` | Relatórios dos últimos ciclos |
| `state/` | Carteira simulada e registros históricos (não editar à mão) |
| `engine.py` | Motor de análise |
| `report.py` | Relatórios |
| `.github/workflows/ciclo.yml` | Agendamento |

## Rodar um ciclo agora

Aba **Actions** → **Ciclo INVEST AI PRO** → **Run workflow**.

## Fontes e limites

- Cripto: Binance spot (tempo real no momento do ciclo). B3: Yahoo Finance (até ~15 min de atraso).
- Funding rate, open interest, liquidações, métricas on-chain e token unlocks ainda não têm fonte
  gratuita conectada: aparecem como indisponíveis, nunca estimados.
- Fundamentos de ações não são avaliados automaticamente (peso neutro).
- Probabilidade só é exibida com pelo menos 30 operações comparáveis fora da amostra;
  caso contrário: "PROBABILIDADE NÃO VALIDADA ESTATISTICAMENTE."
