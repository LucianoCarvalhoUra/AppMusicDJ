# SPEC: Barra de Busca na Biblioteca DJ + Correção de Loop SSE

## 1. Barra de Busca Visível (`frontend/src/components/LibraryPanel.tsx` ou equivalente)
No painel superior da **Biblioteca DJ** (na mesma linha do select `Mais recentes` e do botão `Atualizar biblioteca`), inserir um input de busca ocupando o espaço livre (`flex-1 max-w-md`):
- **Input:** `placeholder="Buscar música, artista, álbum ou gênero..."` com ícone `Search` e botão `X` para limpar.
- **Filtro em memória (`useMemo`):**
  - Normalizar texto (`toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "")`).
  - Filtrar `tracks` quando qualquer um dos campos (`title`, `artist`, `album`, `genre`) contiver o termo digitado.
  - Combinar esse filtro com a aba de gênero ativa (`Todas`, `MPB`, `Heavy Metal`, etc.) e com a Smart Crate selecionada.

## 2. Preservar Busca durante Atualizações em Tempo Real (SSE)
- Quando chegar evento de nova faixa indexada via SSE (`/api/events`), atualizar apenas o array `tracks` (fazendo upsert pelo `id` ou `path`) **sem limpar** o estado `searchQuery`, `selectedGenre` ou `selectedCrate`.
- Agrupar ou suprimir toasts repetidos para a mesma faixa dentro de 10 segundos.

## 3. Botão `Enriquecer agora` sob demanda
- Manter o checkbox `Enriquecer automaticamente faixas baixadas` apenas para novos downloads, evitando disparar requisições externas em loop durante varreduras locais.
