---
title: Padronizar BPM e waveform nos downloads
type: bugfix
ticket: ''
created: '2026-12-01'
status: built
baseline_revision: '57b4d765f0f903c65daeab77e72d301f62da0caf'
route: full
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

**Problem:** Faixas baixadas podem aparecer sem waveform ou BPM na Biblioteca, enquanto outras já exibem os dois. A análise roda em segundo plano, mas sua conclusão não atualiza a tela; reindexações repetidas também podem apagar resultados de arquivos que não mudaram.

**Approach:** Tornar o processamento de BPM/waveform resiliente, preservar os resultados quando o arquivo permanecer igual e atualizar a Biblioteca assim que a análise terminar. Exibir sempre o mesmo espaço de waveform e um estado explícito para BPM pendente ou não detectado.

## Boundaries & Constraints

**Always:** Usar primeiro o BPM embutido; na ausência dele, estimar a partir do áudio com os recursos instalados. Persistir BPM derivado nas tags compatíveis. Não apresentar valores inventados como medidos; distinguir análise pendente de análise concluída sem resultado. Preservar os metadados já obtidos da fonte e manter o enriquecimento externo opt-in.

**Never:** Alterar downloads, instalar ferramentas externas como requisito, ativar consultas externas automaticamente ou sobrescrever dados de áudio/metadados não relacionados. Não remover nem reverter alterações locais preexistentes.

## I/O & Edge-Case Matrix

| Cenário | Entrada / Estado | Resultado esperado | Tratamento de erro |
|----------|--------------|---------------------------|----------------|
| Download sem tag BPM | Áudio válido e analisável | BPM estimado, salvo no índice e em tag compatível; waveform persistida e Biblioteca atualizada ao concluir | Registrar falhas de escrita de tags sem descartar a análise no índice |
| Ferramenta FFmpeg indisponível | Arquivo decodificável pelas bibliotecas Python | Tentar estimativa BPM e waveform pelo fallback; emitir atualização após conclusão | Se decodificação também falhar, indicar BPM não detectado e manter a interface uniforme |
| Reindexação sem mudança | Mesmo caminho, tamanho e mtime | Preservar resultados de análise já existentes e não reanalisar sem necessidade | Propagar erro de banco; não mascarar falha como sucesso |
| Reindexação de arquivo alterado | Mesmo caminho, tamanho ou mtime diferente | Invalidar análise antiga e agendar nova análise | Exibir estado pendente até análise nova concluir |

</frozen-after-approval>

## Code Map

- `desktop/djcrate/analyzer.py` — `estimate_bpm`, `extract_waveform`, `_write_analysis_tags`, `analyze_track` e `start_analysis`; completar fallback e publicar evento de lote concluído. Reutilizar `librosa`, `numpy`, `MutagenFile`, `TBPM` e o executor existente.
- `desktop/djcrate/app.py` — ciclo de vida da aplicação; associar o loop ativo ao evento e retomar análises pendentes na inicialização.
- `desktop/djcrate/library.py` — `UPSERT_SQL` invalida análise em toda reindexação; `track_to_dict` pode expor `analyzed_at` para status da interface.
- `desktop/djcrate/watcher.py` — `_index_and_publish` reindexa e analisa todo evento; evitar reanálise de faixa inalterada e conservar a notificação após análise.
- `frontend/src/components/LibraryPanel.tsx` — eventos WebSocket atualizam tracks; waveform e BPM são atualmente condicionais. Reutilizar `fetchTracks` para atualização e renderizar status explícito.
- `frontend/src/types.ts` — `LocalTrack`; adicionar o campo opcional de estado da análise.
- `desktop/tests/test_roadmap_features.py` — testes focados existentes para funções de áudio e biblioteca; acrescentar casos de fallback e preservação/invalidação por mudança de arquivo.

## Tasks & Acceptance

**Execution:**
- [x] `desktop/djcrate/analyzer.py` — acrescentar fallback de BPM/waveform via áudio decodificável, persistir TBPM e emitir evento WebSocket ao terminar o lote — fechar as lacunas de análise assíncrona sem fabricar valores.
- [x] `desktop/djcrate/app.py` — vincular/desvincular o loop de eventos no lifespan e iniciar análises pendentes após inicializar o banco — cobrir faixas pendentes fora do fluxo de download.
- [x] `desktop/djcrate/library.py` e `desktop/djcrate/watcher.py` — invalidar resultados somente quando tamanho/mtime mudarem e evitar reanálise de arquivos inalterados — eliminar a corrida de reindexação.
- [x] `frontend/src/types.ts` e `frontend/src/components/LibraryPanel.tsx` — exibir waveform real ou placeholder rotulado, BPM ou status pendente/não detectado, atualizar por evento e consultar periodicamente enquanto houver análise pendente — manter linhas uniformes mesmo se o WebSocket for perdido.
- [x] `desktop/tests/test_roadmap_features.py` — cobrir fallback sem FFmpeg, persistência de BPM e reindexação idempotente/alterada — provar os limites da correção.

**Acceptance Criteria:**
- Given uma faixa baixada ainda em análise, when a análise termina, then a Biblioteca mostra os novos dados sem exigir recarga manual.
- Given uma faixa com áudio decodificável e sem BPM embutido, when a estimativa funciona, then BPM aparece na Biblioteca e em uma tag compatível.
- Given uma faixa cujo BPM não pode ser detectado, when a análise termina, then a interface indica isso explicitamente sem gerar um número fictício.
- Given uma faixa já analisada, when ela é reindexada sem mudança de tamanho/mtime, then BPM, waveform e estado analisado permanecem intactos.
- Given uma faixa alterada no mesmo caminho, when ela é reindexada, then os dados derivados antigos são invalidados e uma nova análise é agendada.

## Implementation Notes

- A análise por `librosa` é usada quando o FFmpeg está ausente ou falha. A gravação das tags evita reescrever valores iguais e atualiza tamanho/mtime no índice para não disparar reanálise repetida.
- `desktop/djcrate/scanner.py` também recebeu a mesma invalidação condicional, pois seu upsert não passa por `library.UPSERT_SQL`.
- O watcher reindexa arquivos modificados e utiliza os formatos já aceitos por `library.SUPPORTED_EXTENSIONS`.
- Validação local: 32 testes passaram, 1 foi ignorado; `npm run build` passou.

## Plan Change Log

## Review Triage Log

- **medium / patch** — `desktop/djcrate/watcher.py`: o monitor atendia criação e movimentação, mas ignorava alterações no mesmo caminho; a aplicação inicia o watcher no lifespan, então substituições deixavam BPM/waveform antigos. Adicionado `on_modified` com o debounce existente e coberta a fila do evento.
- **medium / patch** — `desktop/djcrate/watcher.py`: o filtro do watcher omitia `.aac` e `.ogg`, apesar de ambos serem formatos aceitos pela biblioteca e scanner; agora reutiliza `library.SUPPORTED_EXTENSIONS`, com teste confirmando que os formatos são enfileirados.

## Design Notes

O evento de conclusão e a atualização periódica enquanto houver registros com `analyzed_at` nulo cobrem tanto a sessão conectada quanto a análise iniciada antes de a Biblioteca abrir. O timestamp também distingue análise pendente de falha/ausência de resultado. O placeholder deve ser rotulado; nunca simular uma waveform real.

## Verification

**Commands:**
- `python -m pytest tests -q` em `desktop` — esperado: todos os testes passam, incluindo os novos casos.
- `npm run build` em `frontend` — esperado: compilação TypeScript e bundle Vite concluídos sem erros.
