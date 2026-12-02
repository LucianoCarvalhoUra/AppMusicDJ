import React, { useEffect, useState } from 'react';
import {
  Sparkles,
  Search,
  Download,
  Disc3,
  Settings2,
  CheckCircle2,
  Loader2,
  ExternalLink,
  ListMusic,
  Wand2,
  FileDown,
} from 'lucide-react';

interface FoundLink {
  title: string;
  url: string;
  channel: string;
  duration: number;
  is_playlist: boolean;
  is_full_album: boolean;
  suggested_option: string;
  matched_query: string;
}

interface AiTrack {
  id: string;
  title: string;
  artist: string;
  genre: string;
  bpm: number;
  energy: number;
  camelot_key?: string;
  path?: string;
  ai_note?: string;
}

const LINK_SUGGESTIONS = [
  'Álbum completo do Bon Jovi',
  'Melhores MPB anos 80 acústico',
  'Clássicos Heavy Metal anos 90',
  'Samba Rock Brasil playlist',
];

const SET_SUGGESTIONS = [
  'Comece leve com MPB grooveada ~100 BPM e suba gradualmente para Rock/Heavy Metal',
  'Set de 45 min mantendo harmonia Camelot e energia crescente para pista animada',
  'Seleção nostálgica com transições suaves de BPM sem quebrar o clima',
];

function formatDuration(sec: number): string {
  if (!sec || sec <= 0) return 'Playlist';
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  if (h > 0) return `${h}h ${String(m).padStart(2, '0')}m`;
  return `${m}:${String(s).padStart(2, '0')}`;
}

export const AiStudioPanel: React.FC = () => {
  const [activeMode, setActiveMode] = useState<'links' | 'set'>('links');
  const [showConfig, setShowConfig] = useState(false);

  // Motor IA
  const [provider, setProvider] = useState('ollama');
  const [model, setModel] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [ollamaUrl, setOllamaUrl] = useState('http://localhost:11434');
  const [hasSavedKey, setHasSavedKey] = useState(false);
  const [savingCfg, setSavingCfg] = useState(false);

  // Descoberta de Links
  const [linkQuery, setLinkQuery] = useState('');
  const [searchingLinks, setSearchingLinks] = useState(false);
  const [expandedQueries, setExpandedQueries] = useState<string[]>([]);
  const [foundLinks, setFoundLinks] = useState<FoundLink[]>([]);
  const [queuedUrls, setQueuedUrls] = useState<Record<string, boolean>>({});
  const [linkError, setLinkError] = useState('');

  // Gerador de Set por Prompt
  const [setPrompt, setSetPrompt] = useState('');
  const [setDuration, setSetDuration] = useState(45);
  const [generatingSet, setGeneratingSet] = useState(false);
  const [generatedSet, setGeneratedSet] = useState<{
    title: string;
    strategy: string;
    source?: string;
    tracks: AiTrack[];
  } | null>(null);
  const [setError, setSetError] = useState('');

  useEffect(() => {
    fetch('/api/ai/settings')
      .then((r) => r.json())
      .then((data) => {
        if (data.provider) setProvider(data.provider);
        if (data.model) setModel(data.model);
        if (data.ollama_url) setOllamaUrl(data.ollama_url);
        setHasSavedKey(Boolean(data.has_api_key));
      })
      .catch(() => {});
  }, []);

  const handleSaveSettings = async (e: React.FormEvent) => {
    e.preventDefault();
    setSavingCfg(true);
    try {
      await fetch('/api/ai/settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ provider, model, api_key: apiKey, ollama_url: ollamaUrl }),
      });
      if (apiKey.trim()) setHasSavedKey(true);
      setApiKey('');
      setShowConfig(false);
    } finally {
      setSavingCfg(false);
    }
  };

  const runLinkSearch = async (queryText: string) => {
    const q = queryText.trim();
    if (!q) return;
    setLinkQuery(q);
    setSearchingLinks(true);
    setLinkError('');
    try {
      const res = await fetch('/api/ai/find-links', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query: q, limit: 8 }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'Erro ao buscar links.');
      setFoundLinks(data.results || []);
      setExpandedQueries(data.expanded_queries || []);
    } catch (err: any) {
      setLinkError(err.message || 'Falha ao buscar links.');
    } finally {
      setSearchingLinks(false);
    }
  };

  const [queueStatus, setQueueStatus] = useState<Record<string, { state: 'queued' | 'error'; label: string }>>({});

  const handleQueueDownload = async (item: FoundLink) => {
    setQueueStatus((prev) => ({
      ...prev,
      [item.url]: { state: 'queued', label: 'Iniciando...' },
    }));
    try {
      const payload = {
        url: item.url,
        option: item.suggested_option || '3',
      };

      const res = await fetch('/api/download/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const detail = Array.isArray(data.detail)
          ? data.detail.map((d: any) => d.msg || JSON.stringify(d)).join('; ')
          : (data.detail || `Erro HTTP ${res.status}`);
        throw new Error(detail);
      }

      setQueuedUrls((prev) => ({ ...prev, [item.url]: true }));
      setQueueStatus((prev) => ({
        ...prev,
        [item.url]: { state: 'queued', label: 'Na Fila (veja em Baixar MP3)' },
      }));
    } catch (err: any) {
      setQueuedUrls((prev) => ({ ...prev, [item.url]: false }));
      setQueueStatus((prev) => ({
        ...prev,
        [item.url]: { state: 'error', label: err?.message || 'Falha ao iniciar' },
      }));
    }
  };

  const runSetGeneration = async (promptText: string) => {
    const p = promptText.trim();
    if (!p) return;
    setSetPrompt(p);
    setGeneratingSet(true);
    setSetError('');
    try {
      const res = await fetch('/api/ai/generate-set', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          prompt: p,
          duration_minutes: setDuration,
          max_tracks: Math.max(6, Math.round(setDuration / 3.2)),
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'Erro ao gerar set.');
      setGeneratedSet(data);
    } catch (err: any) {
      setSetError(err.message || 'Falha ao gerar set com IA.');
    } finally {
      setGeneratingSet(false);
    }
  };

  const handleExportM3U = () => {
    if (!generatedSet) return;
    const lines = ['#EXTM3U', `#PLAYLIST:${generatedSet.title}`];
    generatedSet.tracks.forEach((t) => {
      lines.push(`#EXTINF:-1,${t.artist} - ${t.title}`);
      if (t.path) lines.push(t.path);
    });
    const blob = new Blob([lines.join('\n')], { type: 'audio/x-mpegurl;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${generatedSet.title.replace(/[^a-zA-Z0-9_-]+/g, '_')}.m3u8`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="max-w-[1440px] mx-auto px-4 lg:px-6 py-5 space-y-5">
      {/* Barra Superior do IA Copilot */}
      <div className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-zinc-800 bg-zinc-900/90 p-4">
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 rounded-xl bg-emerald-500/15 border border-emerald-500/40 flex items-center justify-center text-emerald-400">
            <Sparkles className="w-5 h-5" />
          </div>
          <div>
            <h2 className="text-base font-semibold text-zinc-100">
              IA Copilot — Assistente de Cabine &amp; Curadoria
            </h2>
            <p className="text-xs text-zinc-400">
              Descubra links de álbuns/faixas para download imediato ou monte sets por linguagem natural.
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <div className="flex items-center rounded-xl border border-zinc-800 bg-zinc-950 p-1 text-xs">
            <button
              type="button"
              onClick={() => setActiveMode('links')}
              className={`flex items-center gap-1.5 px-3 py-1.5 rounded-lg font-medium transition-colors ${
                activeMode === 'links'
                  ? 'bg-emerald-500 text-zinc-950 font-semibold'
                  : 'text-zinc-400 hover:text-zinc-200'
              }`}
            >
              <Search className="w-3.5 h-3.5" />
              Achar Links para Baixar
            </button>
            <button
              type="button"
              onClick={() => setActiveMode('set')}
              className={`flex items-center gap-1.5 px-3 py-1.5 rounded-lg font-medium transition-colors ${
                activeMode === 'set'
                  ? 'bg-emerald-500 text-zinc-950 font-semibold'
                  : 'text-zinc-400 hover:text-zinc-200'
              }`}
            >
              <Wand2 className="w-3.5 h-3.5" />
              Gerar Set por Prompt
            </button>
          </div>

          <button
            type="button"
            onClick={() => setShowConfig((v) => !v)}
            className="flex items-center gap-1.5 px-3 py-2 rounded-xl border border-zinc-800 bg-zinc-950 hover:border-zinc-700 text-xs text-zinc-300"
          >
            <Settings2 className="w-3.5 h-3.5 text-emerald-400" />
            Motor IA: <span className="text-emerald-400 font-medium uppercase">{provider === 'ollama' ? 'Local' : provider}</span>
          </button>
        </div>
      </div>

      {/* Configuração de Provedor IA */}
      {showConfig && (
        <form
          onSubmit={handleSaveSettings}
          className="rounded-2xl border border-zinc-800 bg-zinc-900/90 p-4 grid grid-cols-1 md:grid-cols-4 gap-3 text-xs"
        >
          <div>
            <label className="block text-zinc-400 mb-1">Provedor de IA</label>
            <select
              value={provider}
              onChange={(e) => setProvider(e.target.value)}
              className="w-full h-9 rounded-lg bg-zinc-950 border border-zinc-800 px-2.5 text-zinc-100"
            >
              <option value="ollama">Ollama (100% Local / Grátis)</option>
              <option value="gemini">Google Gemini (API Key)</option>
              <option value="claude">Anthropic Claude (API Key)</option>
            </select>
          </div>

          <div>
            <label className="block text-zinc-400 mb-1">Modelo (opcional)</label>
            <input
              type="text"
              value={model}
              onChange={(e) => setModel(e.target.value)}
              placeholder={
                provider === 'ollama'
                  ? 'Ex: llama3.2 ou qwen2.5'
                  : provider === 'gemini'
                    ? 'gemini-2.5-flash'
                    : 'claude-3-5-haiku-latest'
              }
              className="w-full h-9 rounded-lg bg-zinc-950 border border-zinc-800 px-3 text-zinc-100"
            />
          </div>

          <div>
            <label className="block text-zinc-400 mb-1">
              {provider === 'ollama' ? 'URL do Ollama' : hasSavedKey ? 'API Key (já salva)' : 'API Key'}
            </label>
            {provider === 'ollama' ? (
              <input
                type="text"
                value={ollamaUrl}
                onChange={(e) => setOllamaUrl(e.target.value)}
                className="w-full h-9 rounded-lg bg-zinc-950 border border-zinc-800 px-3 text-zinc-100"
              />
            ) : (
              <input
                type="password"
                value={apiKey}
                onChange={(e) => setApiKey(e.target.value)}
                placeholder={hasSavedKey ? '????????????' : 'Cole sua chave de API'}
                className="w-full h-9 rounded-lg bg-zinc-950 border border-zinc-800 px-3 text-zinc-100"
              />
            )}
          </div>

          <div className="flex items-end">
            <button
              type="submit"
              disabled={savingCfg}
              className="w-full h-9 rounded-lg bg-emerald-500 hover:bg-emerald-600 text-zinc-950 font-semibold transition-colors"
            >
              {savingCfg ? 'Salvando...' : 'Salvar Configuração'}
            </button>
          </div>
        </form>
      )}

      {/* WORKSPACE EM 2 COLUNAS */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
        {/* COLUNA ESQUERDA (4 cols): COMANDO & SUGESTÕES */}
        <div className="lg:col-span-4 rounded-2xl border border-zinc-800 bg-zinc-900/90 p-4 space-y-4">
          {activeMode === 'links' ? (
            <>
              <div>
                <h3 className="text-sm font-semibold text-zinc-100">Buscar Links para Download</h3>
                <p className="text-xs text-zinc-400 mt-1">
                  Peça um álbum completo, discografia ou faixa específica. A IA localiza os melhores links e já prepara a opção ideal de download.
                </p>
              </div>

              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  runLinkSearch(linkQuery);
                }}
                className="space-y-3"
              >
                <textarea
                  rows={3}
                  value={linkQuery}
                  onChange={(e) => setLinkQuery(e.target.value)}
                  placeholder="Ex: Preciso baixar o álbum do Bon Jovi..."
                  className="w-full rounded-xl bg-zinc-950 border border-zinc-800 focus:border-emerald-500/60 outline-none p-3 text-sm text-zinc-100 resize-none"
                />
                <button
                  type="submit"
                  disabled={searchingLinks || !linkQuery.trim()}
                  className="w-full h-10 rounded-xl bg-emerald-500 hover:bg-emerald-600 disabled:opacity-50 text-zinc-950 font-semibold text-xs flex items-center justify-center gap-2 transition-colors"
                >
                  {searchingLinks ? (
                    <>
                      <Loader2 className="w-4 h-4 animate-spin" />
                      Procurando links potenciais...
                    </>
                  ) : (
                    <>
                      <Sparkles className="w-4 h-4" />
                      Buscar Links Potenciais
                    </>
                  )}
                </button>
              </form>

              <div className="space-y-2 pt-2 border-t border-zinc-800/80">
                <span className="block text-[11px] font-medium text-zinc-400">Sugestões rápidas:</span>
                <div className="flex flex-wrap gap-1.5">
                  {LINK_SUGGESTIONS.map((s) => (
                    <button
                      key={s}
                      type="button"
                      onClick={() => runLinkSearch(s)}
                      className="text-left text-[11px] px-2.5 py-1.5 rounded-lg bg-zinc-950 hover:bg-zinc-800 border border-zinc-800 text-zinc-300 transition-colors"
                    >
                      {s}
                    </button>
                  ))}
                </div>
              </div>
            </>
          ) : (
            <>
              <div>
                <h3 className="text-sm font-semibold text-zinc-100">Narrativa do Set (Prompt Livre)</h3>
                <p className="text-xs text-zinc-400 mt-1">
                  Descreva a sequência de estilos, BPM e energia. A IA escolhe e ordena as faixas da sua biblioteca.
                </p>
              </div>

              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  runSetGeneration(setPrompt);
                }}
                className="space-y-3"
              >
                <textarea
                  rows={4}
                  value={setPrompt}
                  onChange={(e) => setSetPrompt(e.target.value)}
                  placeholder="Ex: Comece com MPB suave por 15 min e suba para Rock e Heavy Metal mantendo transições compatíveis..."
                  className="w-full rounded-xl bg-zinc-950 border border-zinc-800 focus:border-emerald-500/60 outline-none p-3 text-sm text-zinc-100 resize-none"
                />

                <div className="flex items-center justify-between text-xs text-zinc-400">
                  <span>Duração alvo do set:</span>
                  <select
                    value={setDuration}
                    onChange={(e) => setSetDuration(Number(e.target.value))}
                    className="h-8 rounded-lg bg-zinc-950 border border-zinc-800 px-2.5 text-zinc-200"
                  >
                    <option value={20}>20 min</option>
                    <option value={30}>30 min</option>
                    <option value={45}>45 min</option>
                    <option value={60}>60 min</option>
                    <option value={90}>90 min</option>
                  </select>
                </div>

                <button
                  type="submit"
                  disabled={generatingSet || !setPrompt.trim()}
                  className="w-full h-10 rounded-xl bg-emerald-500 hover:bg-emerald-600 disabled:opacity-50 text-zinc-950 font-semibold text-xs flex items-center justify-center gap-2 transition-colors"
                >
                  {generatingSet ? (
                    <>
                      <Loader2 className="w-4 h-4 animate-spin" />
                      Montando Set Inteligente...
                    </>
                  ) : (
                    <>
                      <ListMusic className="w-4 h-4" />
                      Gerar Set com IA
                    </>
                  )}
                </button>
              </form>

              <div className="space-y-2 pt-2 border-t border-zinc-800/80">
                <span className="block text-[11px] font-medium text-zinc-400">Ideias de set:</span>
                <div className="flex flex-col gap-1.5">
                  {SET_SUGGESTIONS.map((s) => (
                    <button
                      key={s}
                      type="button"
                      onClick={() => runSetGeneration(s)}
                      className="text-left text-[11px] px-2.5 py-1.5 rounded-lg bg-zinc-950 hover:bg-zinc-800 border border-zinc-800 text-zinc-300 transition-colors"
                    >
                      {s}
                    </button>
                  ))}
                </div>
              </div>
            </>
          )}
        </div>

        {/* COLUNA DIREITA (8 cols): RESULTADOS ACIONÁVEIS */}
        <div className="lg:col-span-8 space-y-3">
          {activeMode === 'links' ? (
            <>
              {linkError && (
                <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-300">
                  {linkError}
                </div>
              )}

              {expandedQueries.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-zinc-400 px-1">
                  <span>Consultas geradas pela IA:</span>
                  {expandedQueries.map((q) => (
                    <span key={q} className="px-2 py-0.5 rounded-full bg-zinc-900 border border-zinc-800 text-zinc-300">
                      {q}
                    </span>
                  ))}
                </div>
              )}

              {foundLinks.length === 0 && !searchingLinks ? (
                <div className="rounded-2xl border border-dashed border-zinc-800 bg-zinc-900/30 py-20 px-6 text-center space-y-2">
                  <Sparkles className="w-7 h-7 text-zinc-600 mx-auto" />
                  <p className="text-sm text-zinc-400">
                    Digite ao lado o álbum, artista ou coletânea que você precisa baixar.
                  </p>
                  <p className="text-xs text-zinc-500">
                    Os links encontrados aparecem aqui com botão de download direto em MP3 (com ajuste automático de tags e waveform).
                  </p>
                </div>
              ) : (
                <div className="space-y-2.5">
                  {foundLinks.map((item) => {
                    const isQueued = Boolean(queuedUrls[item.url]);
                    return (
                      <div
                        key={item.url}
                        className="flex flex-wrap sm:flex-nowrap items-center justify-between gap-3 rounded-xl border border-zinc-800 bg-zinc-900/80 hover:border-zinc-700 p-3.5 transition-colors"
                      >
                        <div className="min-w-0 flex-1 space-y-1">
                          <div className="flex items-center gap-2">
                            <span className="text-sm font-semibold text-zinc-100 truncate">{item.title}</span>
                            {item.is_full_album && (
                              <span className="shrink-0 px-2 py-0.5 rounded-full text-[10px] font-medium bg-emerald-500/15 border border-emerald-500/40 text-emerald-300">
                                Álbum / Mix Completo
                              </span>
                            )}
                          </div>
                          <div className="flex flex-wrap items-center gap-2 text-xs text-zinc-400">
                            <span>{item.channel}</span>
                            <span>•</span>
                            <span className="tabular-nums">{formatDuration(item.duration)}</span>
                            <span>•</span>
                            <a
                              href={item.url}
                              target="_blank"
                              rel="noreferrer"
                              className="inline-flex items-center gap-1 text-zinc-400 hover:text-zinc-200"
                            >
                              Ver fonte <ExternalLink className="w-3 h-3" />
                            </a>
                          </div>
                        </div>

                        <div className="shrink-0 flex flex-col items-end gap-1">
                          <button
                            type="button"
                            disabled={isQueued}
                            onClick={() => handleQueueDownload(item)}
                            className={`h-9 px-4 rounded-lg text-xs font-semibold flex items-center gap-1.5 transition-colors ${
                              isQueued
                                ? 'bg-emerald-500/15 border border-emerald-500/40 text-emerald-300'
                                : queueStatus[item.url]?.state === 'error'
                                  ? 'bg-rose-500/20 border border-rose-500/50 text-rose-200 hover:bg-rose-500/30'
                                  : 'bg-emerald-500 hover:bg-emerald-600 text-zinc-950'
                            }`}
                          >
                            {isQueued ? (
                              <>
                                <CheckCircle2 className="w-4 h-4" />
                                {queueStatus[item.url]?.label || 'Na Fila de Download'}
                              </>
                            ) : (
                              <>
                                <Download className="w-4 h-4" />
                                {item.suggested_option === '9'
                                  ? 'Baixar e Dividir Faixas'
                                  : item.suggested_option === '4'
                                    ? 'Baixar Playlist MP3'
                                    : 'Baixar MP3'}
                              </>
                            )}
                          </button>
                          {queueStatus[item.url]?.state === 'error' && (
                            <span className="text-[11px] text-rose-400 max-w-[260px] text-right">
                              {queueStatus[item.url].label}
                            </span>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </>
          ) : (
            <>
              {setError && (
                <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-300">
                  {setError}
                </div>
              )}

              {!generatedSet && !generatingSet ? (
                <div className="rounded-2xl border border-dashed border-zinc-800 bg-zinc-900/30 py-20 px-6 text-center space-y-2">
                  <ListMusic className="w-7 h-7 text-zinc-600 mx-auto" />
                  <p className="text-sm text-zinc-400">
                    Descreva o clima do seu set ao lado e clique em Gerar Set com IA.
                  </p>
                  <p className="text-xs text-zinc-500">
                    A IA analisará BPM, tonalidade Camelot e gênero das suas músicas indexadas para montar a sequência.
                  </p>
                </div>
              ) : (
                generatedSet && (
                  <div className="rounded-2xl border border-zinc-800 bg-zinc-900/90 p-4 space-y-4">
                    <div className="flex flex-wrap items-start justify-between gap-3">
                      <div>
                        <h3 className="text-sm font-semibold text-emerald-400">{generatedSet.title}</h3>
                        {generatedSet.strategy && (
                          <p className="text-xs text-zinc-400 mt-0.5">{generatedSet.strategy}</p>
                        )}
                      </div>
                      <button
                        type="button"
                        onClick={handleExportM3U}
                        className="shrink-0 h-8 px-3 rounded-lg border border-zinc-700 bg-zinc-950 hover:border-emerald-500/50 text-xs text-zinc-200 flex items-center gap-1.5"
                      >
                        <FileDown className="w-3.5 h-3.5 text-emerald-400" />
                        Exportar Playlist (.m3u8)
                      </button>
                    </div>

                    <div className="divide-y divide-zinc-800/80">
                      {generatedSet.tracks.map((t, idx) => (
                        <div key={`${t.id}-${idx}`} className="py-2.5 flex items-center justify-between gap-3">
                          <div className="flex items-center gap-3 min-w-0">
                            <span className="w-6 text-xs tabular-nums text-zinc-500 font-semibold">
                              {String(idx + 1).padStart(2, '0')}
                            </span>
                            <Disc3 className="w-4 h-4 text-emerald-400 shrink-0" />
                            <div className="min-w-0">
                              <p className="text-sm font-medium text-zinc-100 truncate">{t.title}</p>
                              <p className="text-xs text-zinc-400 truncate">
                                {t.artist} ? {t.genre || 'Sem gênero'}
                                {t.ai_note ? ` ? ${t.ai_note}` : ''}
                              </p>
                            </div>
                          </div>
                          <div className="shrink-0 flex items-center gap-2.5 text-xs tabular-nums text-zinc-300">
                            {t.camelot_key && (
                              <span className="px-2 py-0.5 rounded bg-zinc-800 border border-zinc-700 text-cyan-300">
                                {t.camelot_key}
                              </span>
                            )}
                            <span>{t.bpm ? `${Math.round(t.bpm)} BPM` : '--'}</span>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
};
