import React, { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  Cloud,
  Copy,
  FolderOpen,
  FolderPlus,
  GripVertical,
  HardDrive,
  Loader2,
  RefreshCw,
  Search,
  Trash2,
  X,
} from 'lucide-react';
import type { LocalTrack } from '../types';

const PAGE_SIZE = 200;
const SOURCES = ['all', 'local', 'gdrive', 'dropbox', 'icloud'];
const STORAGE_OPTIONS = [
  { value: 'local', label: 'Local' },
  { value: 'gdrive', label: 'Google Drive' },
  { value: 'dropbox', label: 'Dropbox' },
  { value: 'icloud', label: 'iCloud' },
];
const DEPTH_OPTIONS = [
  { value: 0, label: 'Somente a pasta raiz' },
  { value: 1, label: 'Até 1 nível de subpastas' },
  { value: 2, label: 'Até 2 níveis de subpastas' },
  { value: 3, label: 'Até 3 níveis de subpastas' },
  { value: 4, label: 'Até 4 níveis de subpastas' },
  { value: 5, label: 'Até 5 níveis de subpastas' },
];

interface LibraryTrack extends LocalTrack {
  duration?: number;
  bitrate?: number;
  year?: string;
}

interface RootInfo {
  id: number;
  path: string;
  storage_type: string;
  label?: string | null;
  last_scan?: number | null;
  track_count: number;
  exists: boolean;
}

interface Stats {
  total: number;
  by_source: Record<string, number>;
  last_scan?: number | null;
}

interface GenreCount {
  genre: string;
  count: number;
}

interface EstimateRoot {
  root_id: number;
  path: string;
  storage_type: string;
  exists: boolean;
  files: number;
  to_index: number;
  truncated: boolean;
  estimated_seconds: number;
}

interface Estimate {
  roots: EstimateRoot[];
  total_files: number;
  to_index: number;
  truncated: boolean;
  estimated_seconds: number;
  slow: boolean;
  max_depth: number | null;
}

type ScanPhase = 'idle' | 'walking' | 'reading' | 'cleanup' | 'done' | 'cancelled' | 'error';

interface ScanStatus {
  phase: ScanPhase;
  message?: string;
  discovered?: number;
  to_index?: number;
  indexed?: number;
  unchanged?: number;
  failed?: number;
  removed?: number;
  current?: string;
  percent?: number | null;
  elapsed?: number;
  warnings?: string[];
  error?: string;
  partial?: boolean;
  max_depth?: number | null;
}

interface PendingScan {
  rootIds?: number[];
  full: Estimate | null;
  partial: Estimate | null;
  mode: 'full' | 'partial';
  depth: number;
  estimating: boolean;
}

interface Props {
  gatewayUrl: string;
  refreshKey: number;
  onLibraryChanged: () => void;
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

function jsonPost(body: unknown): RequestInit {
  return { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

function formatDuration(seconds: number): string {
  if (seconds < 60) return `${Math.max(1, Math.round(seconds))} s`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return m > 0 ? `${h} h ${m} min` : `${h} h`;
}

function formatTrackTime(seconds?: number): string {
  if (!seconds || seconds <= 0) return '';
  const total = Math.round(seconds);
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`;
}

function formatDate(epochSeconds?: number | null): string {
  if (!epochSeconds) return 'nunca';
  return new Date(epochSeconds * 1000).toLocaleString('pt-BR', { dateStyle: 'short', timeStyle: 'short' });
}

function guessStorageType(path: string): string {
  const lowered = path.toLowerCase();
  if (lowered.includes('dropbox')) return 'dropbox';
  if (lowered.includes('icloud')) return 'icloud';
  if (lowered.includes('google drive') || lowered.includes('googledrive') || lowered.includes('gdrive')) {
    return 'gdrive';
  }
  return 'local';
}

function storageLabel(type: string): string {
  return STORAGE_OPTIONS.find((o) => o.value === type)?.label ?? type.toUpperCase();
}

export function LibraryPanel({ gatewayUrl, refreshKey, onLibraryChanged }: Props) {
  const [tracks, setTracks] = useState<LibraryTrack[]>([]);
  const [totalMatches, setTotalMatches] = useState(0);
  const [loadingTracks, setLoadingTracks] = useState(false);

  const [query, setQuery] = useState('');
  const [debouncedQuery, setDebouncedQuery] = useState('');
  const [source, setSource] = useState('all');
  const [genre, setGenre] = useState('');
  const [sort, setSort] = useState('recent');

  const [stats, setStats] = useState<Stats | null>(null);
  const [genres, setGenres] = useState<GenreCount[]>([]);
  const [roots, setRoots] = useState<RootInfo[]>([]);
  const [rootsOpen, setRootsOpen] = useState(false);

  const [scan, setScan] = useState<ScanStatus>({ phase: 'idle' });
  const [pending, setPending] = useState<PendingScan | null>(null);
  const [errorMessage, setErrorMessage] = useState('');

  const [newRootPath, setNewRootPath] = useState('');
  const [newRootType, setNewRootType] = useState('local');
  const [typeTouched, setTypeTouched] = useState(false);
  const [addingRoot, setAddingRoot] = useState(false);

  const requestSeq = useRef(0);
  const wasScanning = useRef(false);

  const scanActive = scan.phase === 'walking' || scan.phase === 'reading' || scan.phase === 'cleanup';

  async function api<T>(path: string, init?: RequestInit): Promise<T> {
    const res = await fetch(`${gatewayUrl}/api/library${path}`, init);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(extractDetail(data) || `Erro HTTP ${res.status}`);
    return data as T;
  }

  const describeError = (err: unknown, fallback: string): string => {
    if (err instanceof TypeError) {
      return `Não foi possível conectar ao gateway em ${gatewayUrl}. Verifique se ele e o ms-storage estão rodando.`;
    }
    return err instanceof Error ? err.message : fallback;
  };

  async function loadMeta() {
    try {
      const [statsData, genresData, rootsData] = await Promise.all([
        api<Stats>('/stats'),
        api<{ genres: GenreCount[] }>('/genres'),
        api<{ roots: RootInfo[] }>('/roots'),
      ]);
      setStats(statsData);
      setGenres(genresData.genres);
      setRoots(rootsData.roots);
    } catch (err) {
      setErrorMessage(describeError(err, 'Falha ao carregar a biblioteca.'));
    }
  }

  async function fetchTracks(reset: boolean) {
    const seq = ++requestSeq.current;
    setLoadingTracks(true);
    try {
      const params = new URLSearchParams({
        q: debouncedQuery,
        source,
        sort,
        limit: String(PAGE_SIZE),
        offset: String(reset ? 0 : tracks.length),
      });
      if (genre) params.set('genre', genre);
      const data = await api<{ total: number; tracks: LibraryTrack[] }>(`?${params}`);
      if (seq !== requestSeq.current) return; // resposta antiga
      setTotalMatches(data.total);
      setTracks((prev) => (reset ? data.tracks : [...prev, ...data.tracks]));
    } catch (err) {
      if (seq === requestSeq.current) setErrorMessage(describeError(err, 'Falha ao buscar músicas.'));
    } finally {
      if (seq === requestSeq.current) setLoadingTracks(false);
    }
  }

  // Debounce da busca
  useEffect(() => {
    const timer = setTimeout(() => setDebouncedQuery(query), 300);
    return () => clearTimeout(timer);
  }, [query]);

  // Recarrega a lista quando filtros mudam ou algo novo foi indexado
  useEffect(() => {
    void fetchTracks(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [debouncedQuery, source, genre, sort, refreshKey]);

  // Carga inicial (metadados e varredura em andamento, se houver)
  useEffect(() => {
    void loadMeta();
    api<ScanStatus>('/scan/status')
      .then((status) => setScan(status))
      .catch(() => undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refreshKey]);

  // Acompanha a varredura
  useEffect(() => {
    if (!scanActive) return;
    const timer = setInterval(() => {
      api<ScanStatus>('/scan/status')
        .then((status) => setScan(status))
        .catch(() => undefined);
    }, 1000);
    return () => clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scanActive]);

  // Quando a varredura termina, atualiza tudo
  useEffect(() => {
    if (scanActive) {
      wasScanning.current = true;
      return;
    }
    if (wasScanning.current) {
      wasScanning.current = false;
      void loadMeta();
      void fetchTracks(true);
      onLibraryChanged();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scanActive]);

  // ----- Varredura -----
// ----- Varredura -----
  async function startScan(rootIds: number[] | undefined, maxDepth: number | null) {
    try {
      await api('/scan', jsonPost({ root_ids: rootIds ?? null, max_depth: maxDepth }));
      const status = await api<ScanStatus>('/scan/status');
      setScan(status);

      // Se a varredura foi instantânea e já terminou antes do polling iniciar, atualiza a tela agora
      if (status.phase === 'done') {
        wasScanning.current = false;
        void loadMeta();
        void fetchTracks(true);
        onLibraryChanged();
      }
    } catch (err) {
      setErrorMessage(describeError(err, 'Não foi possível iniciar a varredura.'));
    }
  }

  async function beginScan(rootIds?: number[]) {
    setErrorMessage('');
    setPending({ rootIds, full: null, partial: null, mode: 'full', depth: 2, estimating: true });
    try {
      const estimate = await api<Estimate>('/estimate', jsonPost({ root_ids: rootIds ?? null, max_depth: null }));
      if (!estimate.slow) {
        setPending(null);
        await startScan(rootIds, null);
        return;
      }
      setPending({ rootIds, full: estimate, partial: null, mode: 'full', depth: 2, estimating: false });
    } catch (err) {
      setPending(null);
      setErrorMessage(describeError(err, 'Não foi possível estimar o tamanho da biblioteca.'));
    }
  }

  async function loadPartialEstimate(depth: number) {
    if (!pending) return;
    setPending((prev) => (prev ? { ...prev, mode: 'partial', depth, estimating: true } : prev));
    try {
      const estimate = await api<Estimate>(
        '/estimate',
        jsonPost({ root_ids: pending.rootIds ?? null, max_depth: depth })
      );
      setPending((prev) => (prev && prev.depth === depth ? { ...prev, partial: estimate, estimating: false } : prev));
    } catch (err) {
      setPending((prev) => (prev ? { ...prev, estimating: false } : prev));
      setErrorMessage(describeError(err, 'Não foi possível estimar a varredura parcial.'));
    }
  }

  async function confirmScan() {
    if (!pending) return;
    const depth = pending.mode === 'partial' ? pending.depth : null;
    const rootIds = pending.rootIds;
    setPending(null);
    await startScan(rootIds, depth);
  }

  async function cancelScan() {
    try {
      await api('/scan/cancel', { method: 'POST' });
    } catch (err) {
      setErrorMessage(describeError(err, 'Não foi possível cancelar.'));
    }
  }

  // ----- Pastas -----
  async function browseFolder() {
    try {
      const data = await api<{ path: string }>('/select-folder');
      if (data.path) {
        setNewRootPath(data.path);
        if (!typeTouched) setNewRootType(guessStorageType(data.path));
      }
    } catch (err) {
      setErrorMessage(describeError(err, 'Não foi possível abrir o seletor de pastas.'));
    }
  }

  async function addRoot() {
    if (!newRootPath.trim()) {
      setErrorMessage('Informe o caminho da pasta.');
      return;
    }
    setErrorMessage('');
    setAddingRoot(true);
    try {
      const created = await api<{ id: number }>(
        '/roots',
        jsonPost({ path: newRootPath.trim(), storage_type: newRootType })
      );
      setNewRootPath('');
      setTypeTouched(false);
      await loadMeta();
      await beginScan([created.id]);
    } catch (err) {
      setErrorMessage(describeError(err, 'Não foi possível adicionar a pasta.'));
    } finally {
      setAddingRoot(false);
    }
  }

  async function removeRoot(root: RootInfo) {
    const ok = window.confirm(
      `Remover esta pasta do índice?\n\n${root.path}\n\nOs arquivos NÃO serão apagados do disco.`
    );
    if (!ok) return;
    try {
      await api(`/roots/${root.id}/remove`, { method: 'POST' });
      await loadMeta();
      await fetchTracks(true);
      onLibraryChanged();
    } catch (err) {
      setErrorMessage(describeError(err, 'Não foi possível remover a pasta.'));
    }
  }

  // ----- Ações da música -----
  async function revealTrack(track: LibraryTrack) {
    setErrorMessage('');
    try {
      const result = await api<{ status: string; warning?: string }>('/reveal', jsonPost({ id: track.id }));
      if (result.warning) setErrorMessage(result.warning);
    } catch (err) {
      setErrorMessage(describeError(err, 'Não foi possível abrir a pasta da música.'));
    }
  }

  async function copyPath(track: LibraryTrack) {
    try {
      await navigator.clipboard.writeText(track.file_path);
    } catch {
      setErrorMessage(`Não foi possível copiar automaticamente. Caminho: ${track.file_path}`);
    }
  }

  // ----- Arrastar para Rekordbox/djay -----
  const handleDragStart = (e: React.DragEvent, track: LibraryTrack) => {
    const fileUri = `file:///${track.file_path.replace(/\\/g, '/')}`;
    e.dataTransfer.setData('text/uri-list', fileUri);
    e.dataTransfer.setData('text/plain', track.file_path);
    e.dataTransfer.setData('DownloadURL', `audio/mpeg:${track.artist} - ${track.title}.mp3:${fileUri}`);
    e.dataTransfer.effectAllowed = 'copy';
  };

  const noTracksYet = (stats?.total ?? 0) === 0;
  const selectedEstimate = pending ? (pending.mode === 'partial' ? pending.partial : pending.full) : null;

  return (
    <div className="space-y-5">
      {/* Barra de busca e filtros */}
      <div className="bg-zinc-900/50 border border-zinc-800 rounded-xl p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-2 flex-1 min-w-[240px]">
            <Search className="w-4 h-4 text-zinc-500" />
            <input
              type="text"
              value={query}
              placeholder="Filtrar por título, artista, álbum ou gênero..."
              onChange={(e) => setQuery(e.target.value)}
              className="w-full bg-transparent text-sm focus:outline-none"
            />
          </div>

          <div className="flex items-center gap-1.5 text-xs">
            {SOURCES.map((src) => (
              <button
                key={src}
                type="button"
                onClick={() => setSource(src)}
                className={`px-3 py-1.5 rounded-lg border transition uppercase ${
                  source === src
                    ? 'bg-zinc-800 border-zinc-700 text-zinc-100'
                    : 'border-transparent text-zinc-400 hover:text-zinc-200'
                }`}
              >
                {src === 'all' ? 'Todos' : src}
                <span className="ml-1.5 text-zinc-500">
                  {src === 'all' ? stats?.total ?? 0 : stats?.by_source?.[src] ?? 0}
                </span>
              </button>
            ))}
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-3 text-xs">
            <select
              value={genre}
              onChange={(e) => setGenre(e.target.value)}
              className="bg-zinc-950 border border-zinc-800 rounded-lg px-2.5 py-1.5 focus:outline-none focus:border-emerald-500"
            >
              <option value="">Todos os gêneros</option>
              <option value="__none__">Sem gênero</option>
              {genres
                .filter((g) => g.genre)
                .map((g) => (
                  <option key={g.genre} value={g.genre}>
                    {g.genre} ({g.count})
                  </option>
                ))}
            </select>
            <select
              value={sort}
              onChange={(e) => setSort(e.target.value)}
              className="bg-zinc-950 border border-zinc-800 rounded-lg px-2.5 py-1.5 focus:outline-none focus:border-emerald-500"
            >
              <option value="recent">Mais recentes</option>
              <option value="artist">Artista (A–Z)</option>
              <option value="title">Título (A–Z)</option>
              <option value="genre">Gênero (A–Z)</option>
            </select>
          </div>

          <button
            type="button"
            onClick={() => void beginScan()}
            disabled={scanActive || pending !== null}
            className="flex items-center gap-2 px-4 py-2 rounded-lg bg-emerald-500 hover:bg-emerald-400 disabled:opacity-40 text-zinc-950 text-sm font-semibold"
          >
            <RefreshCw className={`w-4 h-4 ${scanActive || pending?.estimating ? 'animate-spin' : ''}`} />
            Atualizar biblioteca
          </button>
        </div>
      </div>

      {errorMessage && (
        <div
          role="alert"
          className="flex items-start gap-3 rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-red-300"
        >
          <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" />
          <p className="flex-1 break-words">{errorMessage}</p>
          <button type="button" onClick={() => setErrorMessage('')} aria-label="Fechar aviso">
            <X className="w-4 h-4 text-red-300/70 hover:text-red-200" />
          </button>
        </div>
      )}

      {/* Aviso: biblioteca grande */}
      {pending && (
        <div className="rounded-xl border border-amber-500/30 bg-amber-500/5 p-5 space-y-4">
          {pending.estimating && !pending.full ? (
            <p className="flex items-center gap-2 text-sm text-zinc-300">
              <Loader2 className="w-4 h-4 animate-spin" /> Contando os arquivos das pastas...
            </p>
          ) : (
            pending.full && (
              <>
                <div className="flex items-start gap-3">
                  <AlertTriangle className="w-5 h-5 text-amber-400 mt-0.5 shrink-0" />
                  <div className="text-sm space-y-1">
                    <p className="font-medium text-zinc-100">Essa varredura pode demorar</p>
                    <p className="text-zinc-400">
                      {pending.full.truncated ? 'Mais de ' : ''}
                      {pending.full.total_files.toLocaleString('pt-BR')} arquivos de áudio encontrados
                      {pending.full.truncated ? ' (a contagem foi interrompida por ser muito grande)' : ''},{' '}
                      {pending.full.to_index.toLocaleString('pt-BR')} novos ou alterados. Escolha como prosseguir:
                    </p>
                  </div>
                </div>

                <div className="space-y-2">
                  <label
                    className={`flex items-start gap-3 rounded-lg border p-3 cursor-pointer ${
                      pending.mode === 'full' ? 'border-emerald-500/60 bg-zinc-900' : 'border-zinc-800 bg-zinc-950/60'
                    }`}
                  >
                    <input
                      type="radio"
                      name="scan-mode"
                      checked={pending.mode === 'full'}
                      onChange={() => setPending((prev) => (prev ? { ...prev, mode: 'full' } : prev))}
                      className="mt-1 accent-emerald-500"
                    />
                    <span className="text-sm">
                      <span className="font-medium text-zinc-100">Varredura completa</span>
                      <span className="block text-xs text-zinc-400">
                        Todas as subpastas. Estimativa: ~{formatDuration(pending.full.estimated_seconds)}
                        {pending.full.truncated ? ' ou mais' : ''}. Também remove do índice o que foi apagado.
                      </span>
                    </span>
                  </label>

                  <label
                    className={`flex items-start gap-3 rounded-lg border p-3 cursor-pointer ${
                      pending.mode === 'partial'
                        ? 'border-emerald-500/60 bg-zinc-900'
                        : 'border-zinc-800 bg-zinc-950/60'
                    }`}
                  >
                    <input
                      type="radio"
                      name="scan-mode"
                      checked={pending.mode === 'partial'}
                      onChange={() => void loadPartialEstimate(pending.depth)}
                      className="mt-1 accent-emerald-500"
                    />
                    <span className="text-sm flex-1 space-y-2">
                      <span className="block">
                        <span className="font-medium text-zinc-100">Varredura parcial</span>
                        <span className="block text-xs text-zinc-400">
                          Limita quantos níveis de subpastas são percorridos. Mais rápida; você pode rodar a completa
                          depois.
                        </span>
                      </span>
                      <select
                        value={pending.depth}
                        onChange={(e) => void loadPartialEstimate(Number(e.target.value))}
                        className="bg-zinc-950 border border-zinc-800 rounded-lg px-2.5 py-1.5 text-xs focus:outline-none focus:border-emerald-500"
                      >
                        {DEPTH_OPTIONS.map((opt) => (
                          <option key={opt.value} value={opt.value}>
                            {opt.label}
                          </option>
                        ))}
                      </select>
                      {pending.mode === 'partial' && (
                        <span className="block text-xs text-zinc-400">
                          {pending.estimating || !pending.partial ? (
                            <span className="flex items-center gap-1.5">
                              <Loader2 className="w-3 h-3 animate-spin" /> Calculando...
                            </span>
                          ) : (
                            <>
                              {pending.partial.truncated ? 'Mais de ' : ''}
                              {pending.partial.total_files.toLocaleString('pt-BR')} arquivos,{' '}
                              {pending.partial.to_index.toLocaleString('pt-BR')} novos ou alterados. Estimativa: ~
                              {formatDuration(pending.partial.estimated_seconds)}
                              {pending.partial.truncated ? ' ou mais' : ''}.
                            </>
                          )}
                        </span>
                      )}
                    </span>
                  </label>
                </div>

                {selectedEstimate?.roots.some((r) => !r.exists) && (
                  <p className="text-xs text-amber-300/90">
                    Algumas pastas não foram encontradas e serão ignoradas (desconectadas?).
                  </p>
                )}

                <div className="flex items-center justify-end gap-2">
                  <button
                    type="button"
                    onClick={() => setPending(null)}
                    className="px-4 py-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-sm text-zinc-200"
                  >
                    Cancelar
                  </button>
                  <button
                    type="button"
                    onClick={() => void confirmScan()}
                    disabled={pending.estimating}
                    className="px-4 py-2 rounded-lg bg-emerald-500 hover:bg-emerald-400 disabled:opacity-40 text-sm font-semibold text-zinc-950"
                  >
                    Iniciar varredura
                  </button>
                </div>
              </>
            )
          )}
        </div>
      )}

      {/* Progresso da varredura */}
      {scan.phase !== 'idle' && (
        <div
          className={`rounded-xl border p-4 space-y-3 ${
            scan.phase === 'error' ? 'border-red-500/40 bg-red-500/5' : 'border-zinc-800 bg-zinc-900/50'
          }`}
        >
          <div className="flex items-center justify-between gap-3">
            <div className="flex items-center gap-2 text-sm min-w-0">
              {scanActive && <Loader2 className="w-4 h-4 animate-spin text-emerald-400 shrink-0" />}
              <span className="font-medium truncate">
                {scan.phase === 'walking' && `Procurando arquivos... ${(scan.discovered ?? 0).toLocaleString('pt-BR')} encontrados`}
                {scan.phase === 'reading' &&
                  `Lendo tags: ${(scan.indexed ?? 0).toLocaleString('pt-BR')} de ${(scan.to_index ?? 0).toLocaleString('pt-BR')}`}
                {scan.phase === 'cleanup' && 'Finalizando...'}
                {scan.phase === 'done' && 'Varredura concluída'}
                {scan.phase === 'cancelled' && 'Varredura cancelada'}
                {scan.phase === 'error' && 'A varredura falhou'}
              </span>
            </div>
            <div className="flex items-center gap-3 shrink-0">
              {scan.elapsed !== undefined && (
                <span className="text-xs text-zinc-500">{formatDuration(scan.elapsed)}</span>
              )}
              {scanActive ? (
                <button
                  type="button"
                  onClick={() => void cancelScan()}
                  className="text-xs px-3 py-1.5 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-200"
                >
                  Cancelar
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => setScan({ phase: 'idle' })}
                  aria-label="Fechar"
                  className="text-zinc-500 hover:text-zinc-200"
                >
                  <X className="w-4 h-4" />
                </button>
              )}
            </div>
          </div>

          {scanActive && (
            <div className="w-full h-2 bg-zinc-800 rounded-full overflow-hidden">
              <div
                className={`h-full bg-emerald-500 transition-all duration-500 ${
                  scan.percent == null ? 'animate-pulse w-full opacity-40' : ''
                }`}
                style={scan.percent == null ? undefined : { width: `${scan.percent}%` }}
              />
            </div>
          )}

          {scanActive && scan.current && (
            <p className="text-[11px] font-mono text-zinc-500 truncate" title={scan.current}>
              {scan.current}
            </p>
          )}

          {(scan.phase === 'done' || scan.phase === 'cancelled') && (
            <p className="text-xs text-zinc-400">
              {(scan.indexed ?? 0).toLocaleString('pt-BR')} novas ou atualizadas,{' '}
              {(scan.unchanged ?? 0).toLocaleString('pt-BR')} já estavam no índice
              {scan.removed ? `, ${scan.removed.toLocaleString('pt-BR')} removidas (não existem mais)` : ''}
              {scan.failed ? `, ${scan.failed.toLocaleString('pt-BR')} sem tags legíveis (usei o nome do arquivo)` : ''}.
              {scan.partial ? ' Varredura parcial: nada foi removido do índice.' : ''}
            </p>
          )}
          {scan.phase === 'error' && scan.error && <p className="text-xs text-red-300">{scan.error}</p>}
          {scan.warnings && scan.warnings.length > 0 && (
            <ul className="text-xs text-amber-300/90 space-y-0.5">
              {scan.warnings.map((warning) => (
                <li key={warning}>• {warning}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      {/* Pastas da biblioteca */}
      <div className="rounded-xl border border-zinc-800 bg-zinc-900/40">
        <button
          type="button"
          onClick={() => setRootsOpen((open) => !open)}
          className="w-full flex items-center justify-between px-4 py-3 text-sm text-zinc-300 hover:text-zinc-100"
        >
          <span className="flex items-center gap-2">
            {rootsOpen ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
            Pastas da biblioteca ({roots.length})
          </span>
          <span className="text-xs text-zinc-500">Local, Google Drive, Dropbox e iCloud (pastas sincronizadas)</span>
        </button>

        {rootsOpen && (
          <div className="px-4 pb-4 space-y-3 border-t border-zinc-800 pt-3">
            {roots.length === 0 ? (
              <p className="text-xs text-zinc-500">Nenhuma pasta cadastrada.</p>
            ) : (
              <ul className="space-y-2">
                {roots.map((root) => (
                  <li
                    key={root.id}
                    className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-zinc-800 bg-zinc-950/60 px-3 py-2"
                  >
                    <div className="min-w-0">
                      <p className="flex items-center gap-2 text-sm">
                        {root.storage_type === 'local' ? (
                          <HardDrive className="w-4 h-4 text-zinc-400 shrink-0" />
                        ) : (
                          <Cloud className="w-4 h-4 text-sky-400 shrink-0" />
                        )}
                        <span className="font-mono text-xs truncate" title={root.path}>
                          {root.path}
                        </span>
                      </p>
                      <p className="text-[11px] text-zinc-500 mt-0.5">
                        {storageLabel(root.storage_type)} • {root.track_count.toLocaleString('pt-BR')} músicas • última
                        varredura: {formatDate(root.last_scan)}
                        {!root.exists && <span className="text-amber-300"> • pasta não encontrada (desconectada?)</span>}
                      </p>
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                      <button
                        type="button"
                        onClick={() => void beginScan([root.id])}
                        disabled={scanActive || pending !== null || !root.exists}
                        className="text-xs px-3 py-1.5 rounded-lg bg-zinc-800 hover:bg-zinc-700 disabled:opacity-40 text-zinc-200"
                      >
                        Varrer
                      </button>
                      <button
                        type="button"
                        onClick={() => void removeRoot(root)}
                        disabled={scanActive}
                        aria-label="Remover pasta do índice"
                        className="p-1.5 rounded-lg text-zinc-500 hover:text-red-300 disabled:opacity-40"
                      >
                        <Trash2 className="w-4 h-4" />
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            )}

            <div className="flex flex-wrap items-center gap-2">
              <input
                type="text"
                value={newRootPath}
                onChange={(e) => {
                  setNewRootPath(e.target.value);
                  if (!typeTouched) setNewRootType(guessStorageType(e.target.value));
                }}
                placeholder="Ex: C:\Users\lucia\Google Drive\Musicas"
                className="flex-1 min-w-[220px] bg-zinc-950 border border-zinc-800 rounded-lg px-3 py-2 text-sm font-mono focus:outline-none focus:border-emerald-500"
              />
              <button
                type="button"
                onClick={() => void browseFolder()}
                className="px-3 py-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-xs text-zinc-200 flex items-center gap-2"
              >
                <FolderOpen className="w-4 h-4 text-emerald-400" />
                Procurar...
              </button>
              <select
                value={newRootType}
                onChange={(e) => {
                  setNewRootType(e.target.value);
                  setTypeTouched(true);
                }}
                className="bg-zinc-950 border border-zinc-800 rounded-lg px-2.5 py-2 text-xs focus:outline-none focus:border-emerald-500"
              >
                {STORAGE_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
              <button
                type="button"
                onClick={() => void addRoot()}
                disabled={addingRoot || scanActive}
                className="px-3 py-2 rounded-lg bg-emerald-500 hover:bg-emerald-400 disabled:opacity-40 text-xs font-semibold text-zinc-950 flex items-center gap-2"
              >
                <FolderPlus className="w-4 h-4" />
                Adicionar e varrer
              </button>
            </div>
            <p className="text-[11px] text-zinc-500">
              Para nuvem, use a pasta sincronizada no seu PC. No Google Drive, marque a pasta como &quot;disponível
              offline&quot; para a leitura das tags ser rápida.
            </p>
          </div>
        )}
      </div>

      {/* Lista de músicas */}
      <div className="space-y-2">
        {tracks.length === 0 && !loadingTracks ? (
          <div className="text-center py-16 border border-dashed border-zinc-800 rounded-xl text-zinc-500 text-sm">
            {noTracksYet
              ? 'Nenhuma música indexada ainda. Clique em "Atualizar biblioteca" para indexar as pastas.'
              : 'Nenhuma música encontrada com esses filtros.'}
          </div>
        ) : (
          <>
            <p className="text-xs text-zinc-500 px-1">
              Mostrando {tracks.length.toLocaleString('pt-BR')} de {totalMatches.toLocaleString('pt-BR')} músicas
            </p>
            {tracks.map((track) => (
              <div
                key={track.id}
                draggable
                onDragStart={(e) => handleDragStart(e, track)}
                className="group bg-zinc-900/40 hover:bg-zinc-900 border border-zinc-800 rounded-xl p-3.5 flex items-center justify-between gap-4 cursor-grab"
              >
                <div className="flex items-center gap-3 min-w-0">
                  <GripVertical className="w-4 h-4 text-zinc-600 group-hover:text-emerald-400 shrink-0" />
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span className="font-medium text-sm truncate">{track.title || 'Sem título'}</span>
                      <span className="text-[11px] px-2 py-0.5 rounded bg-zinc-800 text-zinc-400 flex items-center gap-1 shrink-0">
                        {track.storage_type === 'local' ? (
                          <HardDrive className="w-3 h-3" />
                        ) : (
                          <Cloud className="w-3 h-3 text-sky-400" />
                        )}
                        {track.storage_type.toUpperCase()}
                      </span>
                    </div>
                    <p className="text-xs text-zinc-400 truncate mt-0.5">
                      {track.artist || 'Artista desconhecido'}
                      {track.album ? ` • ${track.album}` : ''} • {track.genre || 'Sem gênero'}
                    </p>
                  </div>
                </div>

                <div className="flex items-center gap-3 shrink-0">
                  <div className="hidden sm:flex items-center gap-2 text-[11px] text-zinc-500 font-mono">
                    {track.bpm ? <span>{Math.round(track.bpm)} BPM</span> : null}
                    {track.bitrate ? <span>{track.bitrate} kbps</span> : null}
                    {track.duration ? <span>{formatTrackTime(track.duration)}</span> : null}
                  </div>
                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      title="Abrir pasta do arquivo"
                      aria-label="Abrir pasta do arquivo"
                      onClick={() => void revealTrack(track)}
                      className="p-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-300"
                    >
                      <FolderOpen className="w-4 h-4" />
                    </button>
                    <button
                      type="button"
                      title="Copiar caminho"
                      aria-label="Copiar caminho"
                      onClick={() => void copyPath(track)}
                      className="p-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-300"
                    >
                      <Copy className="w-4 h-4" />
                    </button>
                  </div>
                </div>
              </div>
            ))}

            {tracks.length < totalMatches && (
              <div className="flex justify-center pt-2">
                <button
                  type="button"
                  onClick={() => void fetchTracks(false)}
                  disabled={loadingTracks}
                  className="px-5 py-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 disabled:opacity-40 text-sm text-zinc-200 flex items-center gap-2"
                >
                  {loadingTracks && <Loader2 className="w-4 h-4 animate-spin" />}
                  Carregar mais
                </button>
              </div>
            )}
          </>
        )}
        {loadingTracks && tracks.length === 0 && (
          <div className="flex justify-center py-10 text-zinc-500">
            <Loader2 className="w-5 h-5 animate-spin" />
          </div>
        )}
      </div>
    </div>
  );
}