import React, { useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  ClipboardPaste,
  Download,
  FolderOpen,
  Info,
  Link2,
  ListMusic,
  Loader2,
  RefreshCw,
  Search,
  Terminal,
  X,
  XCircle,
} from 'lucide-react';
import type { DownloadJob, DownloadStatus } from '../types';

const BAT_OPTIONS = [
  { value: '1', label: '1. Download Video [ Best Quality MP4 ]' },
  { value: '3', label: '3. Download Audio [ MP3 - Alta Qualidade ]' },
  { value: '4', label: '4. Download Playlist [ Audio MP3 ]' },
  { value: '9', label: '9. Dividir mix/vídeo em faixas [ 1 MP3 por faixa ]' },
];

const OPTION_HINTS: Record<string, string> = {
  '9': 'Para mixes e sets em um único vídeo. Clique em "Buscar faixas" para ver a lista, edite os nomes, desmarque as que não quiser e baixe. Cada faixa vira um MP3 numerado, numa subpasta com o nome do mix.',
  '4': 'Use com links de playlist do YouTube (com list=...). Para um vídeo único de mix, use a opção 9.',
};

// Opções que aceitam vários links de uma vez
const MULTI_OPTIONS = ['1', '3', '4'];
const MAX_LINKS = 50;
const UPDATE_LABEL = 'Atualizando yt-dlp';

const STATUS_META: Record<DownloadStatus, { label: string; text: string; bar: string }> = {
  queued: { label: 'Na fila', text: 'text-zinc-400', bar: 'bg-zinc-600' },
  downloading: { label: 'Baixando', text: 'text-emerald-400', bar: 'bg-emerald-500' },
  converting: { label: 'Convertendo', text: 'text-amber-400', bar: 'bg-amber-500' },
  completed: { label: 'Concluído', text: 'text-emerald-400', bar: 'bg-emerald-500' },
  error: { label: 'Erro', text: 'text-red-400', bar: 'bg-red-500' },
};

interface TrackRow {
  index: number;
  title: string;
  start: number;
  end: number;
  selected: boolean;
}

interface TracksPreview {
  mixTitle: string;
  duration: number;
  hasChapters: boolean;
}

interface CreatedJob {
  job_id: string;
  track?: string;
}

function extractDetail(data: unknown): string {
  if (!data || typeof data !== 'object') return '';
  const detail = (data as { detail?: unknown }).detail;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((item) =>
        item && typeof item === 'object' && 'msg' in item ? String((item as { msg: unknown }).msg) : String(item)
      )
      .join('; ');
  }
  return '';
}

function friendlyHttpError(status: number, detail: string): string {
  if (status === 502) {
    return `${detail || 'Serviço de download indisponível.'} Verifique se o ms-downloader está rodando.`;
  }
  if (status === 404) {
    return 'Rota não encontrada. Reinicie o gateway e o ms-downloader e tente novamente.';
  }
  return detail || `Erro inesperado (HTTP ${status}).`;
}

function formatTime(totalSeconds: number): string {
  const total = Math.max(0, Math.floor(totalSeconds));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const mm = h > 0 ? String(m).padStart(2, '0') : String(m);
  return `${h > 0 ? `${h}:` : ''}${mm}:${String(s).padStart(2, '0')}`;
}

function parseTimestamp(value: string): number {
  return value.split(':').map(Number).reduce((acc, part) => acc * 60 + part, 0);
}

/** Lê linhas como "0:00 Artista - Música" e monta a lista de faixas. */
function parseTracklist(text: string, duration: number): TrackRow[] {
  const lineRegex = /^\s*(?:\d+[.)]\s*)?[[(]?((?:\d{1,2}:)?\d{1,2}:\d{2})[\])]?\s*[-–—:|]?\s*(.+?)\s*$/;
  const found: { start: number; title: string }[] = [];

  for (const line of text.split(/\r?\n/)) {
    const match = line.match(lineRegex);
    if (match) found.push({ start: parseTimestamp(match[1]), title: match[2] });
  }
  found.sort((a, b) => a.start - b.start);

  return found.map((item, i) => {
    const next = found[i + 1];
    // Última faixa: vai até o fim do vídeo (o ffmpeg para sozinho no fim do arquivo)
    const fallbackEnd = duration > item.start ? duration : item.start + 3 * 3600;
    return {
      index: i + 1,
      title: item.title,
      start: item.start,
      end: next ? next.start : fallbackEnd,
      selected: true,
    };
  });
}

/** Separa links colados em linhas ou separados por espaço. Ignora o que não for http(s) e remove repetidos. */
function parseLinks(text: string): { links: string[]; ignored: number; duplicates: number } {
  const tokens = text
    .split(/\s+/)
    .map((token) => token.trim().replace(/[,;]+$/, ''))
    .filter(Boolean);

  const seen = new Set<string>();
  const links: string[] = [];
  let ignored = 0;
  let duplicates = 0;

  for (const token of tokens) {
    if (/^https?:\/\/\S+$/i.test(token)) {
      if (seen.has(token)) {
        duplicates += 1;
      } else {
        seen.add(token);
        links.push(token);
      }
    } else {
      ignored += 1;
    }
  }
  return { links, ignored, duplicates };
}

function JobCard({ job, onRemove }: { job: DownloadJob; onRemove: (id: string) => void }) {
  const meta = STATUS_META[job.status] ?? STATUS_META.queued;
  const finished = job.status === 'completed' || job.status === 'error';
  const progress = Math.min(100, Math.max(0, job.progress ?? 0));
  const queued = job.status === 'queued';

  return (
    <div
      className={`bg-zinc-950 border rounded-lg p-3.5 space-y-2.5 ${
        job.status === 'error' ? 'border-red-500/40' : 'border-zinc-800'
      }`}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-center gap-2 min-w-0">
          {job.status === 'completed' && <CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0" />}
          {job.status === 'error' && <XCircle className="w-4 h-4 text-red-400 shrink-0" />}
          {!finished && <Loader2 className={`w-4 h-4 animate-spin shrink-0 ${meta.text}`} />}
          <span className="font-medium text-sm truncate" title={job.track_label}>
            {job.track_label}
          </span>
        </div>
        <div className="flex items-center gap-3 shrink-0">
          <span className={`text-[11px] font-semibold uppercase tracking-wide ${meta.text}`}>{meta.label}</span>
          <span className={`font-mono text-xs font-bold ${meta.text}`}>{progress.toFixed(0)}%</span>
          {finished && (
            <button
              type="button"
              onClick={() => onRemove(job.job_id)}
              className="text-zinc-500 hover:text-zinc-200"
              aria-label="Remover da lista"
            >
              <X className="w-4 h-4" />
            </button>
          )}
        </div>
      </div>

      <div className="w-full h-2.5 bg-zinc-800 rounded-full overflow-hidden">
        <div
          className={`h-full transition-all duration-500 ${meta.bar} ${queued ? 'animate-pulse' : ''}`}
          style={{ width: queued ? '100%' : `${progress}%`, opacity: queued ? 0.35 : 1 }}
        />
      </div>

      <p className={`text-xs ${job.status === 'error' ? 'text-red-300' : 'text-zinc-400'}`}>{job.message}</p>

      {job.status === 'completed' && job.file_path && (
        <p className="text-[11px] font-mono text-zinc-500 truncate" title={job.file_path}>
          Salvo em: {job.file_path}
        </p>
      )}

      {job.detail && (
        <details className="text-[11px] text-zinc-500">
          <summary className="cursor-pointer hover:text-zinc-300 select-none">Ver detalhes técnicos</summary>
          <pre className="mt-1.5 whitespace-pre-wrap break-words rounded bg-zinc-900 p-2 font-mono text-zinc-400">
            {job.detail}
          </pre>
        </details>
      )}
    </div>
  );
}

interface Props {
  gatewayUrl: string;
  downloads: Record<string, DownloadJob>;
  setDownloads: React.Dispatch<React.SetStateAction<Record<string, DownloadJob>>>;
}

export function DownloadPanel({ gatewayUrl, downloads, setDownloads }: Props) {
  const [urlInput, setUrlInput] = useState('');
  const [multiMode, setMultiMode] = useState(false);
  const [urlsText, setUrlsText] = useState('');
  const [selectedOption, setSelectedOption] = useState('3');
  const [outputDir, setOutputDir] = useState(() => localStorage.getItem('dj_output_dir') || '');
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isUpdating, setIsUpdating] = useState(false);
  const [errorMessage, setErrorMessage] = useState('');
  const [ytdlpVersion, setYtdlpVersion] = useState('');

  // Opção 9: prévia e edição das faixas
  const [tracks, setTracks] = useState<TrackRow[]>([]);
  const [preview, setPreview] = useState<TracksPreview | null>(null);
  const [folderName, setFolderName] = useState('');
  const [isLoadingPreview, setIsLoadingPreview] = useState(false);
  const [manualOpen, setManualOpen] = useState(false);
  const [manualText, setManualText] = useState('');

  const jobList = Object.values(downloads).slice().reverse(); // mais recentes primeiro
  const hasFinished = jobList.some((j) => j.status === 'completed' || j.status === 'error');
  const hasRunning = jobList.some((j) => j.status !== 'completed' && j.status !== 'error');
  const updatesDone = jobList.filter((j) => j.track_label === UPDATE_LABEL && j.status === 'completed').length;

  const isSplit = selectedOption === '9';
  const supportsMulti = MULTI_OPTIONS.includes(selectedOption);
  const useMulti = multiMode && supportsMulti;
  const parsed = useMemo(() => parseLinks(urlsText), [urlsText]);
  const hasTracks = isSplit && tracks.length > 0;
  const selectedCount = tracks.filter((t) => t.selected).length;
  const busy = isSubmitting || isLoadingPreview;
  const tooManyLinks = parsed.links.length > MAX_LINKS;

  let canSubmit: boolean;
  if (useMulti) {
    canSubmit = !busy && parsed.links.length > 0 && !tooManyLinks;
  } else if (hasTracks) {
    canSubmit = !busy && selectedCount > 0;
  } else {
    canSubmit = !busy && urlInput.trim().length > 0;
  }
  const optionHint = OPTION_HINTS[selectedOption];

  // Versão do yt-dlp instalada (atualiza depois de uma atualização concluída)
  useEffect(() => {
    let cancelled = false;
    fetch(`${gatewayUrl}/api/download/ytdlp-version`)
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (!cancelled && data?.version) setYtdlpVersion(String(data.version));
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [gatewayUrl, updatesDone]);

  const describeError = (err: unknown, fallback: string): string => {
    if (err instanceof TypeError) {
      return `Não foi possível conectar ao gateway em ${gatewayUrl}. Verifique se ele está rodando.`;
    }
    return err instanceof Error ? err.message : fallback;
  };

  const resetPreview = () => {
    setTracks([]);
    setPreview(null);
    setFolderName('');
    setManualOpen(false);
    setManualText('');
  };

  const handleUrlChange = (value: string) => {
    setUrlInput(value);
    if (tracks.length > 0 || preview) resetPreview();
  };

  const handleOptionChange = (value: string) => {
    setSelectedOption(value);
    resetPreview();
  };

  const handlePaste = async () => {
    try {
      const text = (await navigator.clipboard.readText()).trim();
      if (!text) return;
      if (useMulti) {
        setUrlsText((prev) => (prev.trim() ? `${prev.trimEnd()}\n${text}` : text));
      } else {
        handleUrlChange(text);
      }
    } catch {
      setErrorMessage('Não foi possível ler a área de transferência. Use Ctrl+V para colar o link.');
    }
  };

  const handleBrowseFolder = async () => {
    setErrorMessage('');
    try {
      const res = await fetch(`${gatewayUrl}/api/download/select-folder`);
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(extractDetail(data) || `Falha ao abrir o seletor de pastas (HTTP ${res.status}).`);
      }
      if (data.path) {
        setOutputDir(data.path);
        localStorage.setItem('dj_output_dir', data.path);
      }
    } catch (error) {
      setErrorMessage(
        describeError(error, 'Não foi possível abrir o seletor de pastas. Digite o caminho manualmente.')
      );
    }
  };

  const handleOutputDirChange = (value: string) => {
    setOutputDir(value);
    localStorage.setItem('dj_output_dir', value);
  };

  const validateUrl = (): string | null => {
    const url = urlInput.trim();
    if (!url) {
      setErrorMessage('Informe o link antes de iniciar.');
      return null;
    }
    if (!/^https?:\/\//i.test(url)) {
      setErrorMessage('O link precisa começar com http:// ou https://');
      return null;
    }
    return url;
  };

  const postDownload = async (payload: Record<string, unknown>): Promise<CreatedJob[]> => {
    const res = await fetch(`${gatewayUrl}/api/download`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(friendlyHttpError(res.status, extractDetail(data)));

    if (Array.isArray(data.jobs) && data.jobs.length > 0) return data.jobs as CreatedJob[];
    if (data.job_id) return [{ job_id: data.job_id, track: data.track }];
    return [];
  };

  const registerJobs = (created: CreatedJob[], fallbackLabel: string) => {
    if (created.length === 0) return;
    setDownloads((prev) => {
      const next = { ...prev };
      for (const item of created) {
        // Se o WebSocket já entregou algo deste job, o que existe vence (evita a barra voltar a 0%)
        const existing: DownloadJob | undefined = next[item.job_id];
        next[item.job_id] =
          existing ?? {
            job_id: item.job_id,
            track_label: item.track || fallbackLabel,
            status: 'queued',
            progress: 0,
            message: 'Na fila...',
          };
      }
      return next;
    });
  };

  const handleLoadTracks = async () => {
    setErrorMessage('');
    const url = validateUrl();
    if (!url) return;

    setIsLoadingPreview(true);
    try {
      const res = await fetch(`${gatewayUrl}/api/download/chapters?url=${encodeURIComponent(url)}`);
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(friendlyHttpError(res.status, extractDetail(data)));

      const chapters: Array<{ index: number; title: string; start: number; end: number }> = Array.isArray(
        data.chapters
      )
        ? data.chapters
        : [];

      setPreview({
        mixTitle: data.title || '',
        duration: Number(data.duration) || 0,
        hasChapters: chapters.length > 0,
      });
      setFolderName(data.title || '');
      setTracks(
        chapters.map((c) => ({ index: c.index, title: c.title, start: c.start, end: c.end, selected: true }))
      );
      setManualOpen(chapters.length === 0);
    } catch (err) {
      setErrorMessage(describeError(err, 'Falha ao buscar as faixas do vídeo.'));
    } finally {
      setIsLoadingPreview(false);
    }
  };

  const handleApplyManualList = () => {
    const parsedTracks = parseTracklist(manualText, preview?.duration ?? 0);
    if (parsedTracks.length === 0) {
      setErrorMessage('Não encontrei tempos no texto. Use uma linha por faixa, como: 0:00 Artista - Música');
      return;
    }
    setErrorMessage('');
    setTracks(parsedTracks);
    setManualOpen(false);
  };

  const updateTrack = (index: number, patch: Partial<TrackRow>) => {
    setTracks((prev) => prev.map((t) => (t.index === index ? { ...t, ...patch } : t)));
  };

  const setAllSelected = (selected: boolean) => {
    setTracks((prev) => prev.map((t) => ({ ...t, selected })));
  };

  const handleTriggerDownload = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setErrorMessage('');

    // Opção 9 ainda sem lista: o primeiro clique busca as faixas
    if (isSplit && tracks.length === 0) {
      await handleLoadTracks();
      return;
    }

    let payload: Record<string, unknown>;
    let fallbackLabel: string;

    if (useMulti) {
      if (parsed.links.length === 0) {
        setErrorMessage('Cole ao menos um link válido (começando com http:// ou https://).');
        return;
      }
      if (tooManyLinks) {
        setErrorMessage(`Limite de ${MAX_LINKS} links por envio. Remova alguns e tente de novo.`);
        return;
      }
      payload = { urls: parsed.links, option: selectedOption, output_dir: outputDir.trim() || null };
      fallbackLabel = `Opção ${selectedOption}`;
    } else {
      const url = validateUrl();
      if (!url) return;
      payload = { url, option: selectedOption, output_dir: outputDir.trim() || null };
      fallbackLabel = url;

      if (isSplit) {
        const chosen = tracks.filter((t) => t.selected);
        if (chosen.length === 0) {
          setErrorMessage('Selecione ao menos uma faixa para baixar.');
          return;
        }
        payload.mix_title = folderName.trim() || preview?.mixTitle || '';
        payload.tracks = chosen.map((t) => ({
          index: t.index,
          title: t.title.trim() || `Faixa ${String(t.index).padStart(2, '0')}`,
          start: t.start,
          end: t.end,
        }));
        fallbackLabel = folderName.trim() || url;
      }
    }

    setIsSubmitting(true);
    try {
      const created = await postDownload(payload);
      registerJobs(created, fallbackLabel);
      if (useMulti) {
        setUrlsText('');
      } else {
        setUrlInput('');
      }
      if (isSplit) resetPreview();
    } catch (err) {
      setErrorMessage(describeError(err, 'Falha ao iniciar o download.'));
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleUpdateYtdlp = async () => {
    if (busy || isUpdating || hasRunning) return;
    setErrorMessage('');
    setIsUpdating(true);
    try {
      const created = await postDownload({ option: '7', url: '' });
      registerJobs(created, UPDATE_LABEL);
    } catch (err) {
      setErrorMessage(describeError(err, 'Falha ao atualizar o yt-dlp.'));
    } finally {
      setIsUpdating(false);
    }
  };

  const removeJob = (jobId: string) => {
    setDownloads((prev) => {
      const next = { ...prev };
      delete next[jobId];
      return next;
    });
  };

  const clearFinished = () => {
    setDownloads((prev) =>
      Object.fromEntries(Object.entries(prev).filter(([, j]) => j.status !== 'completed' && j.status !== 'error'))
    );
  };

  let submitLabel = `Iniciar Download (Opção ${selectedOption})`;
  let SubmitIcon = Download;
  if (useMulti) {
    const n = parsed.links.length;
    submitLabel = `Baixar ${n} link${n === 1 ? '' : 's'} (Opção ${selectedOption})`;
  } else if (isSplit && !hasTracks) {
    submitLabel = isLoadingPreview ? 'Buscando faixas...' : 'Buscar faixas';
    SubmitIcon = Search;
  } else if (isSplit) {
    submitLabel = `Baixar ${selectedCount} faixa${selectedCount === 1 ? '' : 's'}`;
  }

  return (
    <div className="space-y-6">
      <form onSubmit={handleTriggerDownload} className="bg-zinc-900/60 border border-zinc-800 rounded-xl p-6 space-y-4">
        <div className="grid grid-cols-1 md:grid-cols-12 gap-4">
          <div className="md:col-span-7">
            <div className="flex items-center justify-between mb-1.5">
              <label className="block text-xs text-zinc-400">
                {useMulti ? 'Links (um por linha)' : 'Link da Música / Playlist'}
              </label>
              {supportsMulti && (
                <label className="flex items-center gap-2 text-xs text-zinc-400 cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={multiMode}
                    onChange={(e) => setMultiMode(e.target.checked)}
                    className="h-3.5 w-3.5 accent-emerald-500"
                  />
                  Vários links
                </label>
              )}
            </div>

            {useMulti ? (
              <div className="space-y-1.5">
                <div className="relative">
                  <textarea
                    value={urlsText}
                    onChange={(e) => setUrlsText(e.target.value)}
                    rows={5}
                    placeholder={'Cole um link por linha:\nhttps://www.youtube.com/watch?v=...\nhttps://www.youtube.com/watch?v=...'}
                    className="w-full bg-zinc-950 border border-zinc-800 rounded-lg pl-3 pr-20 py-2.5 text-sm font-mono focus:outline-none focus:border-emerald-500"
                  />
                  <button
                    type="button"
                    onClick={handlePaste}
                    className="absolute right-2 top-2 px-2.5 py-1 rounded bg-zinc-800 hover:bg-zinc-700 text-xs text-zinc-300 flex items-center gap-1"
                  >
                    <ClipboardPaste className="w-3.5 h-3.5" />
                    Colar
                  </button>
                </div>
                <p className="text-xs text-zinc-500">
                  <span className={parsed.links.length > 0 ? 'text-emerald-400' : ''}>
                    {parsed.links.length} link{parsed.links.length === 1 ? '' : 's'} válido
                    {parsed.links.length === 1 ? '' : 's'}
                  </span>
                  {parsed.duplicates > 0 && ` • ${parsed.duplicates} repetido(s) removido(s)`}
                  {parsed.ignored > 0 && (
                    <span className="text-amber-300/90"> • {parsed.ignored} item(ns) ignorado(s) (não é link)</span>
                  )}
                  {tooManyLinks && (
                    <span className="text-red-300"> • máximo de {MAX_LINKS} links por envio</span>
                  )}
                </p>
              </div>
            ) : (
              <div className="relative flex items-center">
                <Link2 className="w-4 h-4 text-zinc-500 absolute left-3" />
                <input
                  type="text"
                  value={urlInput}
                  onChange={(e) => handleUrlChange(e.target.value)}
                  placeholder="Cole aqui o link..."
                  className="w-full bg-zinc-950 border border-zinc-800 rounded-lg pl-9 pr-20 py-2.5 text-sm focus:outline-none focus:border-emerald-500"
                />
                <button
                  type="button"
                  onClick={handlePaste}
                  className="absolute right-2 px-2.5 py-1 rounded bg-zinc-800 hover:bg-zinc-700 text-xs text-zinc-300 flex items-center gap-1"
                >
                  <ClipboardPaste className="w-3.5 h-3.5" />
                  Colar
                </button>
              </div>
            )}
          </div>

          <div className="md:col-span-5">
            <label className="block text-xs text-zinc-400 mb-1.5">Modo de Download</label>
            <select
              value={selectedOption}
              onChange={(e) => handleOptionChange(e.target.value)}
              className="w-full bg-zinc-950 border border-zinc-800 rounded-lg px-3 py-2.5 text-sm focus:outline-none focus:border-emerald-500"
            >
              {BAT_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
        </div>

        {optionHint && (
          <div className="flex items-start gap-2.5 rounded-lg border border-zinc-800 bg-zinc-950/60 px-3.5 py-2.5 text-xs text-zinc-400">
            <Info className="w-4 h-4 mt-0.5 shrink-0 text-emerald-400" />
            <p>{optionHint}</p>
          </div>
        )}

        {/* Prévia das faixas (opção 9) */}
        {isSplit && preview && (
          <div className="rounded-lg border border-zinc-800 bg-zinc-950/60 p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 min-w-0">
                <ListMusic className="w-4 h-4 text-emerald-400 shrink-0" />
                <p className="text-sm font-medium truncate" title={preview.mixTitle}>
                  {preview.mixTitle || 'Mix'}
                </p>
                {preview.duration > 0 && (
                  <span className="text-xs text-zinc-500 shrink-0">{formatTime(preview.duration)}</span>
                )}
              </div>
              {hasTracks && (
                <div className="flex items-center gap-3 text-xs">
                  <span className="text-zinc-400">
                    {selectedCount} de {tracks.length} selecionadas
                  </span>
                  <button
                    type="button"
                    onClick={() => setAllSelected(true)}
                    className="text-zinc-400 hover:text-zinc-100"
                  >
                    Marcar todas
                  </button>
                  <button
                    type="button"
                    onClick={() => setAllSelected(false)}
                    className="text-zinc-400 hover:text-zinc-100"
                  >
                    Desmarcar todas
                  </button>
                </div>
              )}
            </div>

            {!preview.hasChapters && (
              <p className="text-xs text-amber-300/90">
                Este vídeo não tem capítulos. Cole abaixo a lista de tempos (uma faixa por linha) para dividir o mix.
              </p>
            )}

            {hasTracks && (
              <>
                <div>
                  <label className="block text-xs text-zinc-400 mb-1">Nome da pasta das faixas</label>
                  <input
                    type="text"
                    value={folderName}
                    onChange={(e) => setFolderName(e.target.value)}
                    className="w-full bg-zinc-950 border border-zinc-800 rounded-lg px-3 py-2 text-sm focus:outline-none focus:border-emerald-500"
                  />
                </div>

                <ul className="max-h-96 overflow-y-auto space-y-1.5 pr-1">
                  {tracks.map((track) => (
                    <li
                      key={track.index}
                      className={`flex items-center gap-3 rounded-lg border px-3 py-2 ${
                        track.selected ? 'border-zinc-800 bg-zinc-900/60' : 'border-zinc-900 bg-zinc-950 opacity-50'
                      }`}
                    >
                      <input
                        type="checkbox"
                        checked={track.selected}
                        onChange={(e) => updateTrack(track.index, { selected: e.target.checked })}
                        className="h-4 w-4 accent-emerald-500 shrink-0"
                        aria-label={`Baixar faixa ${track.index}`}
                      />
                      <span className="font-mono text-xs text-zinc-500 w-6 text-right shrink-0">
                        {String(track.index).padStart(2, '0')}
                      </span>
                      <input
                        type="text"
                        value={track.title}
                        onChange={(e) => updateTrack(track.index, { title: e.target.value })}
                        className="flex-1 min-w-0 bg-zinc-950 border border-zinc-800 rounded px-2 py-1 text-sm focus:outline-none focus:border-emerald-500"
                        aria-label={`Nome da faixa ${track.index}`}
                      />
                      <span className="font-mono text-[11px] text-zinc-500 shrink-0 whitespace-nowrap">
                        {formatTime(track.start)} – {formatTime(track.end)}
                      </span>
                    </li>
                  ))}
                </ul>
                <p className="text-[11px] text-zinc-500">
                  Cada arquivo será salvo como &quot;NN - Nome da faixa.mp3&quot;. Use o formato &quot;Artista - Música&quot; no
                  nome para preencher artista e título nas tags.
                </p>
              </>
            )}

            <div>
              <button
                type="button"
                onClick={() => setManualOpen((open) => !open)}
                className="text-xs text-emerald-400 hover:text-emerald-300"
              >
                {manualOpen ? 'Fechar lista manual' : 'Colar lista de tempos manualmente'}
              </button>
              {manualOpen && (
                <div className="mt-2 space-y-2">
                  <textarea
                    value={manualText}
                    onChange={(e) => setManualText(e.target.value)}
                    rows={6}
                    placeholder={'0:00 Artista - Música\n3:45 Artista - Outra música\n1:02:10 Mais uma faixa'}
                    className="w-full bg-zinc-950 border border-zinc-800 rounded-lg px-3 py-2 text-sm font-mono focus:outline-none focus:border-emerald-500"
                  />
                  <button
                    type="button"
                    onClick={handleApplyManualList}
                    className="px-3 py-1.5 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-xs text-zinc-200"
                  >
                    Usar esta lista
                  </button>
                </div>
              )}
            </div>
          </div>
        )}

        {/* Pasta de destino */}
        <div>
          <label className="block text-xs text-zinc-400 mb-1.5">
            Pasta para salvar (deixe em branco para usar a pasta padrão local_library\music)
          </label>
          <div className="flex gap-2">
            <input
              type="text"
              value={outputDir}
              onChange={(e) => handleOutputDirChange(e.target.value)}
              placeholder="Ex: C:\Users\lucia\Music\Sets_DJ (ou clique em Procurar)"
              className="flex-1 bg-zinc-950 border border-zinc-800 rounded-lg px-3 py-2 text-sm font-mono focus:outline-none focus:border-emerald-500"
            />
            <button
              type="button"
              onClick={handleBrowseFolder}
              className="px-4 py-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-200 text-xs font-medium flex items-center gap-2 shrink-0"
            >
              <FolderOpen className="w-4 h-4 text-emerald-400" />
              Procurar...
            </button>
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3 pt-3 border-t border-zinc-800">
          <div className="flex items-center gap-3 text-xs text-zinc-500">
            <button
              type="button"
              onClick={handleUpdateYtdlp}
              disabled={busy || isUpdating || hasRunning}
              title={
                hasRunning
                  ? 'Aguarde os downloads terminarem para atualizar'
                  : 'Baixa a versão mais recente do yt-dlp (use se os downloads começarem a falhar)'
              }
              className="flex items-center gap-1.5 text-zinc-400 hover:text-zinc-100 disabled:opacity-40 disabled:hover:text-zinc-400"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${isUpdating ? 'animate-spin' : ''}`} />
              Atualizar yt-dlp
            </button>
            {ytdlpVersion && <span className="font-mono">v{ytdlpVersion}</span>}
          </div>

          <button
            type="submit"
            disabled={!canSubmit}
            className="bg-emerald-500 hover:bg-emerald-400 disabled:opacity-40 text-zinc-950 font-semibold px-6 py-2.5 rounded-lg text-sm flex items-center gap-2"
          >
            {busy ? <Loader2 className="w-4 h-4 animate-spin" /> : <SubmitIcon className="w-4 h-4" />}
            {submitLabel}
          </button>
        </div>
      </form>

      {errorMessage && (
        <div
          role="alert"
          className="flex items-start gap-3 rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-red-300"
        >
          <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" />
          <p className="flex-1">{errorMessage}</p>
          <button
            type="button"
            onClick={() => setErrorMessage('')}
            className="text-red-300/70 hover:text-red-200"
            aria-label="Fechar aviso"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      )}

      <section className="bg-zinc-900/70 border border-zinc-800 rounded-xl p-5 space-y-4">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Terminal className="w-4 h-4 text-emerald-400" />
            <h2 className="text-xs font-semibold uppercase tracking-wider text-zinc-300">Progresso em Background</h2>
          </div>
          {hasFinished && (
            <button type="button" onClick={clearFinished} className="text-xs text-zinc-500 hover:text-zinc-300">
              Limpar concluídos
            </button>
          )}
        </div>

        {jobList.length === 0 ? (
          <div className="text-center py-10 border border-dashed border-zinc-800 rounded-lg text-zinc-500 text-sm">
            Cole um link acima, escolha a pasta de destino e clique em Iniciar Download.
          </div>
        ) : (
          <div className="space-y-3">
            {jobList.map((job) => (
              <JobCard key={job.job_id} job={job} onRemove={removeJob} />
            ))}
          </div>
        )}
      </section>
    </div>
  );
}