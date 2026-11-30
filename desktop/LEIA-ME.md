# DJ Crate Manager — aplicativo local para Windows

Um único programa (`DJCrateManager.exe`) que reúne o que antes eram 5 processos
(gateway Node, ms-downloader, ms-storage, ms-dj-bridge e Redis):

- baixa músicas com o **yt-dlp** (sem `.bat`), converte com o **ffmpeg** e resolve o desafio do YouTube com o **Deno**;
- indexa a biblioteca (local e pastas sincronizadas de nuvem) num banco SQLite;
- gera `rekordbox.xml` e `.m3u8` das músicas baixadas;
- abre a interface (React) no navegador, em `http://127.0.0.1:8765`, e fica na **bandeja do Windows**.

Tudo vem dentro do pacote: **a pessoa não precisa instalar Python, Node, ffmpeg nem yt-dlp.**
Requisito: Windows 10 ou 11, 64 bits.

---

## 1. Gerar o instalador (feito por você, uma vez por versão)

Não existe `.exe` pronto neste pacote: ele precisa ser gerado **no Windows** (o PyInstaller não gera
executável de Windows a partir de outro sistema). São duas formas:

### Forma A — na sua máquina (um comando)

Instale uma vez:

| O quê | Como |
|---|---|
| Python 3.12 (64 bits) | python.org — marque **Add python.exe to PATH** e mantenha **tcl/tk** marcado |
| Node.js LTS | nodejs.org (você já tem) |
| Inno Setup 6.3+ (para o instalador) | `winget install JRSoftware.InnoSetup` |

Depois:

1. Extraia este ZIP em `AppMusica - DJ\desktop` (ao lado da pasta `frontend`).
2. Copie `frontend-patch\App.tsx` por cima de `frontend\src\App.tsx`.
3. No PowerShell, dentro da pasta `desktop`:

```powershell
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

O script: prepara o ambiente Python, compila o front, baixa yt-dlp/ffmpeg/Deno, gera o executável,
**roda um autoteste do pacote** e gera o instalador.

Resultado:

- `output\DJCrateManager-Setup-1.0.0.exe` — **o instalador que você entrega às pessoas**;
- `dist\DJCrateManager\DJCrateManager.exe` — o programa sem instalar (para testar).

Opções úteis: `-SkipInstaller`, `-SkipFrontend`, `-RefreshTools` (baixa as ferramentas de novo),
`-FfmpegVariant gpl`, `-FrontendDir "C:\caminho\frontend"`.

### Forma B — na nuvem, sem instalar nada (GitHub Actions)

1. Suba o projeto (`frontend` e `desktop`) para um repositório no GitHub.
2. Copie `github-workflow\build-windows.yml` para `.github/workflows/build-windows.yml` do repositório.
3. No GitHub: aba **Actions → Build Windows installer → Run workflow**.
4. Ao terminar, baixe o instalador em **Artifacts**.

---

## 2. Instalar e usar (a pessoa que vai usar)

1. Execute `DJCrateManager-Setup-1.0.0.exe`. A instalação é por usuário: **não pede senha de administrador**.
2. Se o Windows mostrar "O Windows protegeu o computador" (SmartScreen): **Mais informações → Executar assim mesmo**.
   Isso acontece com programas sem assinatura digital (veja a seção 5).
3. Ao abrir, o navegador mostra o app e aparece um **ícone de disco verde** perto do relógio.
   Clique com o botão direito nele para: abrir o app, abrir a pasta de músicas, abrir a exportação do
   Rekordbox, abrir a pasta de logs ou **Sair**.
4. **Baixar:** aba "Baixar MP3 (Link)". Cole o link (ou ligue "Vários links"), escolha o modo e clique em baixar.
   Sem escolher pasta, as músicas vão para `Músicas\DJ Crate Manager`.
5. **Mixes:** modo 9 → "Buscar faixas" → edite os nomes, desmarque o que não quiser → "Baixar N faixas".
6. **Biblioteca:** aba "Biblioteca DJ" → "Pastas da biblioteca" → adicione suas pastas (para Drive/Dropbox/iCloud,
   use a pasta sincronizada no PC) → "Atualizar biblioteca".
7. **Rekordbox:** o app mantém `Músicas\DJ Crate Manager\_dj_export\rekordbox.xml` atualizado com o que você baixa.
   No Rekordbox: *Preferências → Avançado → Banco de dados → rekordbox xml* → aponte para esse arquivo.
8. **yt-dlp parou de baixar?** Clique em **Atualizar yt-dlp** (rodapé do formulário). O YouTube muda com
   frequência e isso resolve a maior parte dos erros.

Abrir o atalho de novo com o app já rodando só traz o navegador de volta (não abre uma segunda cópia).

### Onde ficam os dados

| O quê | Onde |
|---|---|
| Índice da biblioteca, logs, yt-dlp atualizável | `%LOCALAPPDATA%\DJCrateManager\` |
| Músicas baixadas | `Músicas\DJ Crate Manager` (ou a pasta que você escolher) |
| Programa | `%LOCALAPPDATA%\Programs\DJCrateManager\` |

Desinstalar remove o programa; seus dados e músicas **não** são apagados.

---

## 3. Rodar sem instalar (desenvolvimento)

```powershell
python -m venv .venv ; .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt -r requirements-dev.txt
# front: cd ..\frontend ; npm run build ; copie dist\* para desktop\djcrate\web\
python run.py --no-tray          # sobe em http://127.0.0.1:8765
```

Em modo dev, o yt-dlp, o ffmpeg e o Deno são procurados no `PATH` (ou em `bin\`).
Para o front em modo dev (`npm run dev`, porta 5173): `$env:DJCRATE_DEV="1"` no servidor e
`VITE_API_BASE=http://127.0.0.1:8765` no front.

Testes (usam um yt-dlp simulado, não acessam a internet): `python -m pytest tests -q`

---

## 4. O que pode ser descartado

Depois de validar o executável, **não são mais necessários**: `gateway/` (Node), `services/ms-downloader`,
`services/ms-storage`, `services/ms-dj-bridge`, Redis, o `downloader.bat` e o deploy no Render.
A pasta `frontend/` continua sendo a fonte da interface (ela é compilada para dentro do executável).
Mantenha as pastas antigas como backup até confirmar que tudo funciona.

---

## 5. Problemas comuns

| Sintoma | O que fazer |
|---|---|
| SmartScreen avisa | **Mais informações → Executar assim mesmo.** Para eliminar o aviso é preciso assinar o instalador com certificado de código (pago). |
| O antivírus bloqueia ou apaga o programa | Falso positivo comum em programas empacotados. Adicione `%LOCALAPPDATA%\Programs\DJCrateManager` às exceções. Assinatura digital reduz isso. |
| O navegador não abre | Clique no ícone da bandeja → Abrir. Ou acesse `http://127.0.0.1:8765` (a porta pode ser a seguinte se a 8765 estiver ocupada: veja `%LOCALAPPDATA%\DJCrateManager\port.txt`). |
| Erro "Sign in to confirm you're not a bot" / 403 | Botão **Atualizar yt-dlp**. Se persistir, aguarde alguns minutos (limite do YouTube para o seu IP). |
| Algo não funciona e não há mensagem | Bandeja → **Abrir pasta de logs** → `app.log`. |
| Verificar o pacote | `DJCrateManager.exe --selftest` grava `logs\selftest.json` com o resultado de cada verificação. |

---

## 6. Limites desta versão

- Só Windows 10/11 64 bits. Mac exigiria outro build e ajustes.
- Cada pessoa baixa pelo **próprio PC e IP**. Respeite os termos de uso das plataformas e os direitos autorais.
- O app só atende o próprio computador (`127.0.0.1`) e recusa requisições de outros sites/hosts.
- Licenças: yt-dlp (Unlicense), Deno (MIT), ffmpeg (LGPL por padrão; `-FfmpegVariant gpl` usa a build GPL).
  Inclua os avisos de licença ao distribuir.

## 7. Estrutura

```
desktop/
  run.py                 ponto de entrada
  djcrate/               código (app, downloader, library, bridge, tools, launcher, hub)
  tests/                 testes automatizados (yt-dlp simulado)
  build.ps1              build completo (front + ferramentas + exe + autoteste + instalador)
  djcrate.spec           configuração do PyInstaller
  installer.iss          instalador (Inno Setup)
  frontend-patch/App.tsx única mudança necessária no front (mesma origem que a API)
  github-workflow/       build automático na nuvem
```
