# Arquitetura e Regras de Desenvolvimento — DJ Crate Manager

Você é um arquiteto de software sênior auxiliando no desenvolvimento de um gerenciador e downloader de faixas de áudio (MP3 320kbps) integrado aos softwares de DJ **Rekordbox** e **Algoriddim djay Pro**.

## 1. Arquitetura em 3 Camadas (Estritamente Desacoplada)

O projeto é um monorepo dividido em três camadas independentes que nunca devem acessar o banco de dados ou o sistema de arquivos umas das outras diretamente:

1. **Camada 1 — Apresentação (`/frontend`)**
   - **Stack:** React 18+, TypeScript, Vite, Tailwind CSS, Shadcn/UI, Lucide Icons.
   - **Regra:** O frontend se comunica **exclusivamente** com o `/gateway` via REST (Axios/Fetch) e WebSockets nativos (para barras de progresso de download). Nunca chame os microserviços Python diretamente do React.
   - **UX/UI:** Visual clean, modo escuro por padrão (focado em uso em cabines de DJ), alto contraste, suporte a Drag-and-Drop HTML5 para arrastar faixas direto para o Rekordbox/djay.

2. **Camada 2 — Orquestração (`/gateway`)**
   - **Stack:** Node.js, TypeScript, Fastify (`@fastify/websocket`, `@fastify/cors`, `@fastify/http-proxy`).
   - **Regra:** Atua como API Gateway e BFF (Backend for Frontend). Gerencia autenticação OAuth (Google Drive, Dropbox), roteia chamadas REST para os microserviços na rede interna e assina canais do **Redis Pub/Sub** para transmitir eventos de `%` de download em tempo real para o frontend via WebSocket. Não deve conter lógica pesada de processamento de áudio.

3. **Camada 3 — Domínio e Infraestrutura (`/services/*`)**
   - **Stack:** Python 3.11+, FastAPI, Pydantic v2, Celery, Redis, PostgreSQL (SQLAlchemy Async).
   - **Microserviços:**
     - `ms-search` (Porta 8001): Busca metadados musicais (artista, álbum, gênero) e valida a qualidade/bitrate da fonte antes de liberar o download.
     - `ms-downloader` (Porta 8002): Worker assíncrono que baixa o stream em chunks, publica o progresso (`0` a `100%`) no Redis, transcodifica para **MP3 CBR 320kbps (44.1kHz)** via `ffmpeg` e grava tags ID3v2.4 (capa, artista, álbum, gênero).
     - `ms-storage` (Porta 8003): Indexa diretórios locais e sincroniza pastas/arquivos do Google Drive, Dropbox e iCloud Drive local.
     - `ms-dj-bridge` (Porta 8004): Atualiza automaticamente o arquivo `rekordbox.xml` (padrão `DJ_PLAYLISTS`) e gera playlists `.m3u8` para leitura instantânea no djay Pro e Rekordbox.

## 2. Padrões de Código e Contratos

- **Comunicação Assíncrona (Progresso):** Sempre que o `ms-downloader` processar um chunk, deve publicar um JSON no canal Redis `download:progress:{job_id}` no formato:
  `{"job_id": "uuid", "status": "downloading|converting|completed|error", "progress": 45.5, "bitrate": "320kbps", "file_path": "/music/..."}`
- **Qualidade de Áudio:** Rejeitar ou sinalizar fontes com bitrate inferior a 256kbps, a menos que o usuário force o download explicitamente (`force_low_quality: true`).
- **Armazenamento Compartilhado:** Todos os serviços que manipulam arquivos de áudio devem ler e gravar no volume compartilhado montado em `/data/music` (e `/data/dj_export` para XML/M3U8).
- **Tipagem:** Use TypeScript estrito (`strict: true`) no Frontend e Gateway, e Type Hints + Pydantic em todos os endpoints e schemas Python.