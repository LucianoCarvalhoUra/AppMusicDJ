---
title: "Busca visível e estado estável na Biblioteca DJ"
type: feature
ticket: ''
created: '2026-12-01'
status: built
baseline_revision: 'd65e7ef1f54bd101835fb20333bb190af1a91769'
route: oneshot
route_source: auto
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** A busca da Biblioteca DJ está afastada dos controles principais e não cobre claramente todos os metadados. Atualizações de tempo real podem atualizar a lista usando filtros capturados antes da alteração feita pelo usuário, e avisos repetidos para a mesma faixa prejudicam a leitura.

**Approach:** Exibir a busca junto aos controles de ordenação e atualização, filtrando por título, artista, álbum e gênero com normalização de acentos e mantendo a consulta paginada do servidor combinada aos filtros de gênero e Smart Crate. Proteger o estado atual durante eventos de biblioteca, atualizar faixas por ID/caminho e suprimir avisos duplicados por dez segundos. Reutilizar o WebSocket existente (`/ws`), pois não há endpoint SSE `/api/events` neste projeto; manter o enriquecimento automático restrito ao fluxo de downloads.

</frozen-after-approval>

## Implementation Notes

One-shot: mudança localizada no painel da Biblioteca; a inspeção não encontrou harness de testes frontend, então a validação inclui o build TypeScript/Vite e a suíte backend.

- A implementação reutiliza o WebSocket `/ws`; não há endpoint SSE `/api/events` no projeto.
- A busca do servidor continua paginada e combinada aos filtros de gênero/Smart Crate; a filtragem normalizada em memória acompanha o texto atual sem limitar a pesquisa aos primeiros resultados.
- O callback de eventos usa a função de busca atual por ref, consulta a faixa sob os filtros atuais e faz upsert/deduplicação por ID/caminho; o enriquecimento automático permanece chamado apenas após downloads.
- A paginação mantém offset independente do tamanho da lista, para eventos em tempo real não deslocarem as próximas páginas.
- `npm run build` passou; `python -m pytest tests -q` em `desktop` passou (33 passed, 1 skipped).

## Plan Change Log

## Review Triage Log

- `quick` — offset de paginação poderia ser afetado por faixas adicionadas por eventos: corrigido com offset independente em `nextOffset`.
- `quick` — uma faixa poderia permanecer visível após deixar de corresponder aos filtros: corrigido consultando seu ID com os filtros atuais e removendo-a se não corresponder.
- `quick` — novas faixas poderiam ficar fora da ordem selecionada: corrigido aplicando o comparador ativo ao inserir/atualizar faixas.
- `quick` — helper de deduplicação não utilizado em `desktop/djcrate/watcher.py`: preexistente e fora do escopo; o arquivo já estava modificado antes desta tarefa e foi preservado conforme solicitado. A supressão de avisos duplicados requerida foi implementada no frontend.

## Verification

**Commands:**
- `npm run build` em `frontend` — passou (TypeScript e Vite).
- `python -m pytest tests -q` em `desktop` — passou (33 passed, 1 skipped).

**Manual checks:**
- Confirmar que a busca aparece ao lado dos controles superiores, limpa pelo botão X e encontra título, artista, álbum e gênero sem distinção de acentos.
- Confirmar que gênero/Smart Crate permanecem ativos ao buscar, e que eventos de biblioteca não apagam nem substituem a busca ou os filtros selecionados.
- Confirmar que eventos repetidos para a mesma faixa não repetem o aviso dentro de dez segundos e que varreduras locais não disparam enriquecimento externo.
