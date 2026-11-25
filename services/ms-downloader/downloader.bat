@echo off
chcp 65001 >nul 2>&1

:: Pasta de destino padrão (biblioteca do DJ) caso não seja informada
set "OUT_DIR=%~3"
if "%OUT_DIR%"=="" set "OUT_DIR=..\..\local_library\music"
if not exist "%OUT_DIR%" mkdir "%OUT_DIR%"

:: Qualidade do MP3: 0 = VBR de melhor qualidade (padrão) | 320K = taxa fixa 320 kbps
:: Obs.: o áudio original do YouTube tem ~128 kbps, então a taxa não melhora a fonte.
set "MP3_QUALITY=0"

:: Flags do yt-dlp: usa o Node.js já instalado para resolver os desafios do YouTube
set "YTDLP_FLAGS=--js-runtimes node --newline --no-colors"
:: Alternativas, caso o YouTube volte a quebrar o solver (troque o comentário de linha):
:: set "YTDLP_FLAGS=--js-runtimes deno --newline --no-colors"
:: set "YTDLP_FLAGS=--js-runtimes node --remote-components ejs:github --newline --no-colors"

:: =======================================================
:: MODO AUTOMÁTICO (chamado em background pelo App)
:: Uso: downloader.bat [OPCAO] [URL] [PASTA_SAIDA]
:: Opções suportadas: 1 (vídeo), 3 (MP3), 4 (playlist MP3),
::                    7 (atualizar), 9 (dividir em faixas por capítulo)
:: =======================================================
if not "%~1"=="" (
    set "opt=%~1"
    set "url=%~2"
    goto auto_dispatch
)

:: Aparência só no menu interativo (color falha sem console e quebraria o errorlevel)
title ULTIMATE VIDEO DOWNLOADER 1.4.1
color 0E

:menu
cls
echo =======================================================
echo              ULTIMATE VIDEO DOWNLOADER 1.4.1
echo =======================================================
echo.
echo  1. Download Video      [ Best Available Quality ]
echo  2. Download Video      [ Choose Custom Video + Audio ]
echo  3. Download Audio      [ MP3 ]
echo  4. Download Playlist   [ Video or Audio MP3 ]
echo  5. Bulk Download       [ Multiplos Links (Texto ou Arquivo) ]
echo  6. Custom Command      [ For Advanced User Only ]
echo  7. Check Updates
echo  8. Exit
echo  9. Split Mix/Video     [ MP3 por capitulo ]
echo.
echo =======================================================
echo.
set /p opt="Select option (1-9): "

if "%opt%"=="1" goto opt1
if "%opt%"=="2" goto opt2
if "%opt%"=="3" goto opt3
if "%opt%"=="4" goto opt4
if "%opt%"=="5" goto opt5
if "%opt%"=="6" goto opt6
if "%opt%"=="7" goto opt7
if "%opt%"=="8" goto exit
if "%opt%"=="9" goto opt9
goto menu

:: -------------------------------------------------------
:: Despacho automático. Cada opção é um label próprio para que
:: o %errorlevel% seja lido DEPOIS do yt-dlp (fora de parênteses).
:: -------------------------------------------------------
:auto_dispatch
if "%opt%"=="7" goto auto_update
if "%url%"=="" (
    echo ERROR: nenhum link informado.
    exit /b 3
)
if "%opt%"=="1" goto auto_video
if "%opt%"=="3" goto auto_mp3
if "%opt%"=="4" goto auto_playlist
if "%opt%"=="9" goto auto_split
echo ERROR: opcao %opt% nao suportada no modo automatico.
exit /b 2

:auto_video
yt-dlp %YTDLP_FLAGS% --no-playlist -f "bv*+ba/b" --merge-output-format mp4 -o "%OUT_DIR%\%%(title)s.%%(ext)s" "%url%"
exit /b %errorlevel%

:auto_mp3
yt-dlp %YTDLP_FLAGS% --no-playlist -x --audio-format mp3 --audio-quality %MP3_QUALITY% --embed-metadata -o "%OUT_DIR%\%%(title)s.%%(ext)s" "%url%"
exit /b %errorlevel%

:auto_playlist
yt-dlp %YTDLP_FLAGS% -x --audio-format mp3 --audio-quality %MP3_QUALITY% --yes-playlist --embed-metadata -o "%OUT_DIR%\%%(title)s.%%(ext)s" "%url%"
exit /b %errorlevel%

:auto_split
yt-dlp %YTDLP_FLAGS% --no-playlist -x --audio-format mp3 --audio-quality %MP3_QUALITY% --embed-metadata --split-chapters -o "%OUT_DIR%\%%(title)s.%%(ext)s" -o "chapter:%OUT_DIR%\%%(title).80s\%%(section_number)02d - %%(section_title)s.%%(ext)s" "%url%"
exit /b %errorlevel%

:auto_update
yt-dlp -U
exit /b %errorlevel%

:: =======================================================
:: MENU INTERATIVO (uso manual)
:: =======================================================
:opt1
cls
echo [ Best Available Quality ]
echo.
set /p url="Insira o URL do video: "
if "%url%"=="" goto menu
echo.
yt-dlp %YTDLP_FLAGS% -f "bv*+ba/b" --merge-output-format mp4 -o "%OUT_DIR%\%%(title)s.%%(ext)s" "%url%"
echo.
pause
goto menu

:opt2
cls
echo [ Choose Custom Video + Audio ]
echo.
set /p url="Insira o URL do video: "
if "%url%"=="" goto menu
echo.
echo A carregar faixas de VIDEO disponiveis...
echo -------------------------------------------------------
yt-dlp %YTDLP_FLAGS% -F "%url%" | findstr /i "video only"
echo -------------------------------------------------------
echo.
set /p v_code="Digite o codigo do VIDEO desejado (ex: 399): "
if "%v_code%"=="" goto menu

cls
echo A carregar faixas de AUDIO disponiveis...
echo -------------------------------------------------------
yt-dlp %YTDLP_FLAGS% -F "%url%" | findstr /i "audio only"
echo -------------------------------------------------------
echo.
set /p a_code="Digite o codigo do AUDIO desejado (ex: 140 ou 251): "
if "%a_code%"=="" goto menu

echo.
echo A transferir e a juntar video (%v_code%) + audio (%a_code%)...
yt-dlp %YTDLP_FLAGS% -f "%v_code%+%a_code%" --merge-output-format mp4 -o "%OUT_DIR%\%%(title)s.%%(ext)s" "%url%"
echo.
pause
goto menu

:opt3
cls
echo [ MP3 ]
echo.
set /p url="Insira o URL do video: "
if "%url%"=="" goto menu
echo.
yt-dlp %YTDLP_FLAGS% -x --audio-format mp3 --audio-quality %MP3_QUALITY% --embed-metadata -o "%OUT_DIR%\%%(title)s.%%(ext)s" "%url%"
echo.
pause
goto menu

:opt4
cls
echo [ Download Playlist ]
echo.
set /p url="Insira o URL da playlist: "
if "%url%"=="" goto menu
echo.
echo Escolha o formato para a playlist:
echo  1. Video (Melhor qualidade)
echo  2. Audio (MP3)
set /p pl_opt="Opcao (1-2): "

if "%pl_opt%"=="1" (
    echo.
    echo A descarregar playlist em video...
    yt-dlp %YTDLP_FLAGS% -f "bv*+ba/b" --merge-output-format mp4 --yes-playlist -o "%OUT_DIR%\%%(title)s.%%(ext)s" "%url%"
) else if "%pl_opt%"=="2" (
    echo.
    echo A descarregar playlist em MP3...
    yt-dlp %YTDLP_FLAGS% -x --audio-format mp3 --audio-quality %MP3_QUALITY% --yes-playlist --embed-metadata -o "%OUT_DIR%\%%(title)s.%%(ext)s" "%url%"
) else (
    echo Opcao invalida!
)
echo.
pause
goto menu

:opt5
cls
echo [ Bulk Download - Multiplos Links ]
echo.
echo Como deseja inserir os links?
echo  1. Digitar/Colar links separados por espaco aqui
echo  2. Ler links de um arquivo de texto (links.txt na mesma pasta)
set /p bulk_opt="Opcao (1-2): "

if "%bulk_opt%"=="1" goto bulk_inline
if "%bulk_opt%"=="2" goto bulk_file
goto menu

:bulk_inline
setlocal enabledelayedexpansion
echo.
set /p "urls=Cole os links (separados por espaco): "
if "!urls!"=="" (
    endlocal
    goto menu
)
echo.

:bulk_loop
for /f "tokens=1*" %%a in ("!urls!") do (
    echo -------------------------------------------------------
    echo A baixar: %%a
    yt-dlp %YTDLP_FLAGS% -f "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b" --merge-output-format mp4 -o "%OUT_DIR%\%%(title)s.%%(ext)s" "%%a"
    set "urls=%%b"
    if defined urls goto bulk_loop
)

endlocal
echo.
pause
goto menu

:bulk_file
if not exist links.txt (
    echo.
    echo [ERRO] O arquivo "links.txt" nao foi encontrado na pasta!
    echo.
    pause
    goto menu
)
echo.
echo A processar o arquivo links.txt...
for /f "usebackq delims=" %%i in ("links.txt") do (
    echo -------------------------------------------------------
    echo A baixar: %%i
    yt-dlp %YTDLP_FLAGS% -f "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b" --merge-output-format mp4 -o "%OUT_DIR%\%%(title)s.%%(ext)s" "%%~i"
)
echo.
pause
goto menu

:opt6
cls
echo [ For Advanced User Only ]
echo.
set /p cmd_args="Digite os parametros adicionais do yt-dlp: "
if "%cmd_args%"=="" goto menu
echo.
yt-dlp %YTDLP_FLAGS% %cmd_args%
echo.
pause
goto menu

:opt7
cls
echo [ Check Updates ]
echo.
yt-dlp -U
echo.
pause
goto menu

:opt9
cls
echo [ Split Mix/Video - MP3 por capitulo ]
echo.
set /p url="Insira o URL do video/mix: "
if "%url%"=="" goto menu
echo.
yt-dlp %YTDLP_FLAGS% --no-playlist -x --audio-format mp3 --audio-quality %MP3_QUALITY% --embed-metadata --split-chapters -o "%OUT_DIR%\%%(title)s.%%(ext)s" -o "chapter:%OUT_DIR%\%%(title).80s\%%(section_number)02d - %%(section_title)s.%%(ext)s" "%url%"
echo.
pause
goto menu

:exit
exit