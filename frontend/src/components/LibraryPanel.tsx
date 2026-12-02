import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  Cloud,
  Copy,
  Disc3,
  FolderOpen,
  FolderPlus,
  GripVertical,
  HardDrive,
  Loader2,
  Pause,
  Play,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react';
import type { LocalTrack } from '../types';
import { AudioTransitionDock, type AudioPlayRequest, type AudioTrack } from './AudioTransitionDock';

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
  mtime?: number;
  year?: string;
  genre_normalized?: string;
  camelot_key?: string;
  musical_key?: string;
  waveform?: number[][] | null;
  cues?: { slot: number; label: string; position_ms: number; color: string }[];
  lufs_integrated?: number | null;
  cutoff_khz?: number | null;
  is_transcoded?: boolean;
  cover_available?: boolean;
  energy_score?: number | null;
}

interface SmartCrate {
  id: number;
  name: string;
  color: string;
  count: number;
}

interface HygieneReport {
  duplicates: {
    key: string;
    recommended_id: string;
    recoverable_bytes: number;
    tracks: { id: string; title: string; artist: string; path: string; bitrate: number; cutoff_khz: number | null; lufs_integrated: number | null; recommended: boolean }[];
  }[];
  duplicate_count: number;
  recoverable_bytes: number;
  compressed: { id: string; title: string; artist: string; path: string; bitrate: number; cutoff_khz: number | null; lufs_integrated: number | null }[];
  compressed_count: number;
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
  avg_energy?: number | null;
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
  onGenerateSet: (genre: string) => void;
}

const GENRE_COLORS: Record<string, string> = {
  Samba: '#10B981',
  Axé: '#F59E0B',
  Pagode: '#3B82F6',
  MPB: '#8B5CF6',
  Forró: '#06B6D4',
  Sertanejo: '#EC4899',
  Funk: '#F43F5E',
  'Pop/Rock': '#A855F7',
  Eletrônica: '#6366F1',
  'Heavy Metal': '#EF4444',
  Outros: '#14B8A6',
  'Sem gênero': '#71717A',
};

function trackGenre(track: LibraryTrack): string {
  const raw = (track.genre || '').trim();
  const rawKey = raw.normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLocaleLowerCase('pt-BR');
  const generic = ['music', 'musica', 'audio', 'video'];
  if (raw && !generic.includes(rawKey)) return raw;
  if (track.genre_normalized && track.genre_normalized !== 'Outros') return track.genre_normalized;
  return 'Sem gênero';
}

function normalizeSearchText(value: string): string {
  return value.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '');
}

function compareTrackText(left: string, right: string): number {
  const normalizedLeft = left.toLowerCase();
  const normalizedRight = right.toLowerCase();
  return normalizedLeft < normalizedRight ? -1 : normalizedLeft > normalizedRight ? 1 : 0;
}

function compareTracks(left: LibraryTrack, right: LibraryTrack, sort: string): number {
  if (sort === 'recent') return (right.mtime ?? 0) - (left.mtime ?? 0);
  if (sort === 'artist') {
    return compareTrackText(left.artist, right.artist) || compareTrackText(left.title, right.title);
  }
  if (sort === 'title') return compareTrackText(left.title, right.title);
  return compareTrackText(left.genre, right.genre) || compareTrackText(left.artist, right.artist);
}

function appendUniqueTracks(current: LibraryTrack[], page: LibraryTrack[], sort: string): LibraryTrack[] {
  const next = [...current];
  for (const track of page) {
    const index = next.findIndex(
      (existing) => existing.id === track.id || existing.file_path === track.file_path
    );
    if (index >= 0) next[index] = { ...next[index], ...track };
    else next.push(track);
  }
  return next.sort((left, right) => compareTracks(left, right, sort));
}

function upsertTracks(
  current: LibraryTrack[],
  updates: LibraryTrack[],
  eventTrackId: string | undefined,
  sort: string
): LibraryTrack[] {
  const next = [...current];
  const additions: LibraryTrack[] = [];
  for (const update of updates) {
    const index = next.findIndex(
      (track) => track.id === update.id || track.file_path === update.file_path
    );
    if (index >= 0) {
      next[index] = { ...next[index], ...update };
    } else {
      additions.push(update);
    }
  }

  const updatedIds = new Set(updates.map((track) => track.id));
  const reconciled = eventTrackId && !updatedIds.has(eventTrackId)
    ? next.filter((track) => track.id !== eventTrackId)
    : next;
  return [...reconciled, ...additions].sort((left, right) => compareTracks(left, right, sort));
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

function formatBytes(bytes: number): string {
  if (bytes < 1024 * 1024) return `${Math.max(0, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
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

export function LibraryPanel({ gatewayUrl, refreshKey, onLibraryChanged, onGenerateSet }: Props) {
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
  const [groupedView, setGroupedView] = useState(false);
  const [collapsedGenres, setCollapsedGenres] = useState<Record<string, boolean>>({});
  const [genreContextMenu, setGenreContextMenu] = useState<{ x: number; y: number; name: string; isCollapsed: boolean } | null>(null);
  useEffect(() => {
    if (!genreContextMenu) return;
    const close = () => setGenreContextMenu(null);
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close(); };
    window.addEventListener('click', close);
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('click', close);
      window.removeEventListener('keydown', onKey);
    };
  }, [genreContextMenu]);
  const [editingGenreTrack, setEditingGenreTrack] = useState<string | null>(null);
  const [groupByAlbum, setGroupByAlbum] = useState(false);
  const [crates, setCrates] = useState<SmartCrate[]>([]);
  const [selectedCrate, setSelectedCrate] = useState<number | null>(null);
  const [showCrateForm, setShowCrateForm] = useState(false);
  const [crateName, setCrateName] = useState('');
  const [crateGenre, setCrateGenre] = useState('');
  const [crateBpmMin, setCrateBpmMin] = useState('');
  const [crateBpmMax, setCrateBpmMax] = useState('');
  const [crateEnergyMin, setCrateEnergyMin] = useState('');
  const [crateEnergyMax, setCrateEnergyMax] = useState('');
  const [crateCamelot, setCrateCamelot] = useState('');
  const [crateOperator, setCrateOperator] = useState<'AND' | 'OR'>('AND');
  const [curationOpen, setCurationOpen] = useState(false);
  const [hygiene, setHygiene] = useState<HygieneReport | null>(null);
  const [hygieneStatus, setHygieneStatus] = useState('idle');
  const [enrichingTrack, setEnrichingTrack] = useState<string | null>(null);
  const [playingId, setPlayingId] = useState('');
  const [playRequest, setPlayRequest] = useState<AudioPlayRequest | null>(null);
  const [watcherNotice, setWatcherNotice] = useState('');
  const [autoEnrichment, setAutoEnrichment] = useState(false);
  const audioRequestId = useRef(0);
  const fetchTracksRef = useRef<
    (reset: boolean, merge?: boolean, eventTrackId?: string) => Promise<void>
  >(async () => undefined);
  const recentTrackNotices = useRef(new Map<string, number>());

  const [scan, setScan] = useState<ScanStatus>({ phase: 'idle' });
  const [pending, setPending] = useState<PendingScan | null>(null);
  const [errorMessage, setErrorMessage] = useState('');

  const [newRootPath, setNewRootPath] = useState('');
  const [newRootType, setNewRootType] = useState('local');
  const [typeTouched, setTypeTouched] = useState(false);
  const [addingRoot, setAddingRoot] = useState(false);

  const requestSeq = useRef(0);
  const nextOffset = useRef(0);
  const wasScanning = useRef(false);
  const currentFilters = {
    debouncedQuery,
    source,
    genre,
    sort,
    selectedCrate,
  };
  const currentFiltersRef = useRef(currentFilters);
  currentFiltersRef.current = currentFilters;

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
      const [statsData, genresData, rootsData, crateData, enrichmentData] = await Promise.all([
        api<Stats>('/stats'),
        api<{ genres: GenreCount[] }>('/genres'),
        api<{ roots: RootInfo[] }>('/roots'),
        api<SmartCrate[]>('/crates'),
        api<{ enabled: boolean }>('/enrichment/auto'),
      ]);
      setStats(statsData);
      setGenres(genresData.genres);
      setRoots(rootsData.roots);
      setCrates(crateData);
      setAutoEnrichment(enrichmentData.enabled);
    } catch (err) {
      setErrorMessage(describeError(err, 'Falha ao carregar a biblioteca.'));
    }
  }

  async function fetchTracks(reset: boolean, merge = false, eventTrackId?: string) {
    const seq = merge ? null : ++requestSeq.current;
    if (seq !== null) setLoadingTracks(true);
    try {
      const offset = reset ? 0 : nextOffset.current;
      const params = new URLSearchParams({
        q: debouncedQuery,
        source,
        sort,
        limit: String(PAGE_SIZE),
        offset: String(offset),
      });
      if (genre) params.set('genre', genre);
      if (selectedCrate !== null) params.set('crate_id', String(selectedCrate));
      const eventParams = eventTrackId ? new URLSearchParams(params) : null;
      if (eventParams && eventTrackId) {
        eventParams.set('track_id', eventTrackId);
        eventParams.set('limit', '1');
        eventParams.set('offset', '0');
      }
      const [data, eventTrackData] = await Promise.all([
        api<{ total: number; tracks: LibraryTrack[] }>(`?${params}`),
        eventParams
          ? api<{ total: number; tracks: LibraryTrack[] }>(`?${eventParams}`)
          : Promise.resolve(null),
      ]);
      if (seq !== null && seq !== requestSeq.current) return; // resposta antiga
      if (merge && (
        currentFiltersRef.current.debouncedQuery !== debouncedQuery
        || currentFiltersRef.current.source !== source
        || currentFiltersRef.current.genre !== genre
        || currentFiltersRef.current.sort !== sort
        || currentFiltersRef.current.selectedCrate !== selectedCrate
      )) return;
      setTotalMatches(data.total);
      if (merge) {
        setTracks((prev) => upsertTracks(
          prev,
          [...data.tracks, ...(eventTrackData?.tracks ?? [])],
          eventTrackId,
          sort
        ));
      } else {
        if (reset) nextOffset.current = data.tracks.length;
        else nextOffset.current = offset + data.tracks.length;
        setTracks((prev) => (reset ? data.tracks : appendUniqueTracks(prev, data.tracks, sort)));
      }
    } catch (err) {
      if (seq === null || seq === requestSeq.current) {
        setErrorMessage(describeError(err, 'Falha ao buscar músicas.'));
      }
    } finally {
      if (seq !== null && seq === requestSeq.current) setLoadingTracks(false);
    }
  }

  fetchTracksRef.current = fetchTracks;

  // Debounce da busca
  useEffect(() => {
    const timer = setTimeout(() => setDebouncedQuery(query), 300);
    return () => clearTimeout(timer);
  }, [query]);

  // Recarrega a lista quando filtros mudam ou algo novo foi indexado
  useEffect(() => {
    void fetchTracks(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [debouncedQuery, source, genre, sort, selectedCrate, refreshKey]);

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

  useEffect(() => {
    if (!curationOpen || hygieneStatus !== 'scanning') return;
    const timer = window.setInterval(() => {
      void api<{ status: string }>('/hygiene/status')
        .then(async (status) => {
          setHygieneStatus(status.status);
          if (status.status !== 'scanning') {
            const report = await api<HygieneReport>('/hygiene');
            setHygiene(report);
          }
        })
        .catch((err) => setErrorMessage(describeError(err, 'Falha ao acompanhar a análise de curadoria.')));
    }, 1000);
    return () => window.clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [curationOpen, hygieneStatus]);

  useEffect(() => {
    const socket = new WebSocket(`${gatewayUrl.replace(/^http/, 'ws')}/ws`);
    socket.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data);
        if (data.type !== 'track_indexed' && data.type !== 'track_enriched' && data.type !== 'analysis_completed') return;
        if (data.type === 'track_indexed') {
          const trackKey = String(data.track_id ?? data.path ?? `${data.title ?? ''}\u0000${data.artist ?? ''}`);
          const now = Date.now();
          for (const [key, shownAt] of recentTrackNotices.current) {
            if (now - shownAt >= 10000) recentTrackNotices.current.delete(key);
          }
          if (!recentTrackNotices.current.has(trackKey)) {
            recentTrackNotices.current.set(trackKey, now);
            setWatcherNotice(`Nova faixa indexada: ${data.title} (${data.genre} • ${data.bpm ? `${Math.round(data.bpm)} BPM` : 'BPM pendente'})`);
          }
        }
        void fetchTracksRef.current(
          true,
          true,
          typeof data.track_id === 'string' ? data.track_id : undefined
        );
        void loadMeta();
        onLibraryChanged();
      } catch {
        setErrorMessage('Recebi uma atualização inválida do monitor da biblioteca.');
      }
    };
    return () => socket.close();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [gatewayUrl]);

  useEffect(() => {
    if (!tracks.some((track) => !track.analyzed_at)) return;
    const timer = window.setInterval(() => {
      void fetchTracks(true);
    }, 3000);
    return () => window.clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tracks]);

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

  async function updateTrackGenre(track: LibraryTrack, selectedGenre: string) {
    try {
      await api(`/tracks/${encodeURIComponent(track.id)}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ genre: selectedGenre }),
      });
      setTracks((prev) =>
        prev.map((item) =>
          item.id === track.id
            ? {
                ...item,
                genre: selectedGenre,
                genre_normalized: selectedGenre || 'Outros',
              }
            : item
        )
      );
      setEditingGenreTrack(null);
      await loadMeta();
      onLibraryChanged();
    } catch (err) {
      setErrorMessage(describeError(err, 'Não foi possível atualizar o gênero da faixa.'));
    }
  }

  async function enrichTrack(track: LibraryTrack) {
    setEnrichingTrack(track.id);
    setErrorMessage('');
    try {
      const result = await api<{ year?: string; cover_available: boolean }>(
        `/tracks/${encodeURIComponent(track.id)}/enrich`,
        { method: 'POST' }
      );
      setTracks((prev) => prev.map((item) => item.id === track.id
        ? { ...item, year: result.year || item.year, cover_available: result.cover_available }
        : item));
    } catch (err) {
      setErrorMessage(describeError(err, 'Não foi possível enriquecer os metadados.'));
    } finally {
      setEnrichingTrack(null);
    }
  }

  async function loadHygiene() {
    try {
      const [report, status] = await Promise.all([
        api<HygieneReport>('/hygiene'),
        api<{ status: string }>('/hygiene/status'),
      ]);
      setHygiene(report);
      setHygieneStatus(status.status);
    } catch (err) {
      setErrorMessage(describeError(err, 'Não foi possível carregar a curadoria da biblioteca.'));
    }
  }

  async function toggleAutoEnrichment(enabled: boolean) {
    try {
      const result = await api<{ enabled: boolean }>('/enrichment/auto', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled }),
      });
      setAutoEnrichment(result.enabled);
    } catch (err) {
      setErrorMessage(describeError(err, 'Não foi possível salvar a preferência de enriquecimento automático.'));
    }
  }

  async function startHygieneScan() {
    try {
      const status = await api<{ status: string }>('/hygiene/scan', { method: 'POST' });
      setHygieneStatus(status.status);
    } catch (err) {
      setErrorMessage(describeError(err, 'Não foi possível iniciar a análise de qualidade.'));
    }
  }

  async function sendDuplicateToTrash(duplicateId: string, keepId: string) {
    const duplicate = hygiene?.duplicates.flatMap((group) => group.tracks).find((track) => track.id === duplicateId);
    if (!duplicate || !window.confirm(`Enviar esta duplicata à Lixeira?\n\n${duplicate.path}\n\nO arquivo recomendado será mantido.`)) return;
    try {
      await api('/hygiene/trash', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ duplicate_id: duplicateId, keep_id: keepId }),
      });
      await loadHygiene();
      await fetchTracks(true);
      await loadMeta();
      onLibraryChanged();
    } catch (err) {
      setErrorMessage(describeError(err, 'Não foi possível enviar a faixa à Lixeira.'));
    }
  }

  async function createSmartCrate(event: React.FormEvent) {
    event.preventDefault();
    const conditions: { field: string; op: string; value: string | number | number[] }[] = [];
    if (crateGenre) conditions.push({ field: 'genre', op: 'eq', value: crateGenre });
    if (crateBpmMin && crateBpmMax) conditions.push({ field: 'bpm', op: 'between', value: [Number(crateBpmMin), Number(crateBpmMax)] });
    else if (crateBpmMin) conditions.push({ field: 'bpm', op: 'gte', value: Number(crateBpmMin) });
    else if (crateBpmMax) conditions.push({ field: 'bpm', op: 'lte', value: Number(crateBpmMax) });
    if (crateEnergyMin && crateEnergyMax) conditions.push({ field: 'energy', op: 'between', value: [Number(crateEnergyMin), Number(crateEnergyMax)] });
    else if (crateEnergyMin) conditions.push({ field: 'energy', op: 'gte', value: Number(crateEnergyMin) });
    else if (crateEnergyMax) conditions.push({ field: 'energy', op: 'lte', value: Number(crateEnergyMax) });
    if (crateCamelot) conditions.push({ field: 'camelot_key', op: 'eq', value: crateCamelot });
    if (!conditions.length) {
      setErrorMessage('Defina pelo menos um filtro para a Smart Crate.');
      return;
    }
    try {
      await api('/crates', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: crateName, rules: { operator: crateOperator, conditions } }),
      });
      setCrateName('');
      setShowCrateForm(false);
      await loadMeta();
    } catch (err) {
      setErrorMessage(describeError(err, 'Não foi possível criar a Smart Crate.'));
    }
  }

  async function deleteSmartCrate(crate: SmartCrate) {
    if (!window.confirm(`Excluir a Smart Crate "${crate.name}"? As faixas não serão apagadas.`)) return;
    try {
      await api(`/crates/${crate.id}`, { method: 'DELETE' });
      if (selectedCrate === crate.id) setSelectedCrate(null);
      await loadMeta();
    } catch (err) {
      setErrorMessage(describeError(err, 'Não foi possível excluir a Smart Crate.'));
    }
  }

  const requestTrackAudio = (track: LibraryTrack, seekMs = 0, toggle = false) => {
    const audioTrack: AudioTrack = {
      id: track.id,
      title: track.title,
      artist: track.artist,
      bpm: track.bpm,
      duration_sec: track.duration || 0,
      waveform: track.waveform,
      cues: track.cues,
    };
    setPlayRequest({
      track: audioTrack,
      seekMs,
      action: toggle && playingId === track.id ? 'pause' : 'play',
      requestId: ++audioRequestId.current,
    });
  };

  // ----- Arrastar para Rekordbox/djay -----
  const handleDragStart = (e: React.DragEvent, track: LibraryTrack) => {
    const fileUri = `file:///${track.file_path.replace(/\\/g, '/')}`;
    e.dataTransfer.setData('text/uri-list', fileUri);
    e.dataTransfer.setData('text/plain', track.file_path);
    e.dataTransfer.setData('DownloadURL', `audio/mpeg:${track.artist} - ${track.title}.mp3:${fileUri}`);
    e.dataTransfer.effectAllowed = 'copy';
  };

  const noTracksYet = (stats?.total ?? 0) === 0;
  const normalizedQuery = normalizeSearchText(query).trim();
  const visibleTracks = useMemo(() => {
    if (!normalizedQuery) return tracks;
    const terms = normalizedQuery.split(/\s+/);
    return tracks.filter((track) => {
      const searchable = normalizeSearchText([
        track.title,
        track.artist,
        track.album,
        track.genre,
        track.genre_normalized ?? '',
      ].join(' '));
      return terms.every((term) => searchable.includes(term));
    });
  }, [normalizedQuery, tracks]);
  const selectedEstimate = pending ? (pending.mode === 'partial' ? pending.partial : pending.full) : null;
  const genreTabs = genres
    .filter((item) => item.genre && item.genre !== 'Sem gênero')
    .sort((a, b) => b.count - a.count || a.genre.localeCompare(b.genre, 'pt-BR'));
  const noGenreCount = genres.find((item) => item.genre === 'Sem gênero')?.count ?? 0;
  const groupedTracks = visibleTracks.reduce<Record<string, LibraryTrack[]>>((groups, track) => {
    const name = groupByAlbum ? (track.album || 'Sem álbum') : trackGenre(track);
    (groups[name] ??= []).push(track);
    return groups;
  }, {});
  const groupedGenreNames = Object.keys(groupedTracks).sort((a, b) => {
    const countA = groupByAlbum ? (groupedTracks[a]?.length ?? 0) : genres.find((item) => item.genre.toLocaleLowerCase('pt-BR') === a.toLocaleLowerCase('pt-BR'))?.count ?? 0;
    const countB = groupByAlbum ? (groupedTracks[b]?.length ?? 0) : genres.find((item) => item.genre.toLocaleLowerCase('pt-BR') === b.toLocaleLowerCase('pt-BR'))?.count ?? 0;
    return countB - countA || a.localeCompare(b, 'pt-BR');
  });
  const genreOptions = Array.from(
    new Set([...genres.map((item) => item.genre).filter((item) => item && item !== 'Sem gênero'), ...Object.keys(GENRE_COLORS)])
  ).sort((a, b) => a.localeCompare(b, 'pt-BR'));

  const renderTrack = (track: LibraryTrack) => {
    const displayedGenre = trackGenre(track);
    return (
      <div
        key={track.id}
        draggable
        onDragStart={(e) => handleDragStart(e, track)}
        className="group bg-zinc-900/40 hover:bg-zinc-900 border border-zinc-800 rounded-xl p-3.5 flex items-center justify-between gap-4 cursor-grab"
      >
        <div className="flex items-center gap-3 min-w-0">
          <GripVertical className="w-4 h-4 text-zinc-600 group-hover:text-emerald-400 shrink-0" />
          {track.cover_available ? (
            <img
              src={`${gatewayUrl}/api/library/tracks/${encodeURIComponent(track.id)}/cover`}
              alt=""
              className="h-10 w-10 shrink-0 rounded-md object-cover"
            />
          ) : (
            <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-md bg-zinc-800 text-zinc-500">
              <Disc3 className="h-5 w-5" />
            </div>
          )}
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <span className="font-medium text-sm truncate" title={track.title}>{track.title || 'Sem título'}</span>
              <span className="text-[11px] px-2 py-0.5 rounded bg-zinc-800 text-zinc-400 flex items-center gap-1 shrink-0">
                {track.storage_type === 'local' ? <HardDrive className="w-3 h-3" /> : <Cloud className="w-3 h-3 text-sky-400" />}
                {track.storage_type.toUpperCase()}
              </span>
            </div>
            <p className="text-xs text-zinc-400 truncate mt-0.5">
              {track.artist || 'Artista desconhecido'}
              {track.album ? ` • ${track.album}` : ''} •
              {editingGenreTrack === track.id ? (
                <select
                  autoFocus
                  value={displayedGenre === 'Sem gênero' ? '' : displayedGenre}
                  onChange={(event) => void updateTrackGenre(track, event.target.value)}
                  onBlur={() => setEditingGenreTrack(null)}
                  onClick={(event) => event.stopPropagation()}
                  aria-label={`Gênero de ${track.title}`}
                  className="ml-1 bg-zinc-950 border border-zinc-700 rounded px-1.5 py-0.5 text-xs text-zinc-200"
                >
                  <option value="">Sem gênero</option>
                  {genreOptions.map((option) => <option key={option} value={option}>{option}</option>)}
                </select>
              ) : (
                <button
                  type="button"
                  onClick={(event) => {
                    event.stopPropagation();
                    setEditingGenreTrack(track.id);
                  }}
                  title="Clique para editar o gênero"
                  className="ml-1 inline-flex items-center gap-1 hover:text-emerald-300"
                >
                  <span className="w-1.5 h-1.5 rounded-full" style={{ backgroundColor: GENRE_COLORS[displayedGenre] ?? '#71717A' }} />
                  {displayedGenre}
                </button>
              )}
            </p>
            {track.waveform?.length ? (
              <div className="mt-1 flex h-5 max-w-[220px] items-end gap-px" aria-label="Mini waveform RGB; clique para buscar">
                {Array.from({ length: 48 }, (_, index) => {
                  const bin = track.waveform?.[index * 2] || [0, 0, 0];
                  const cue = track.cues?.find((item) =>
                    Math.abs(item.position_ms / 1000 / Math.max(track.duration || 0, 1) * 48 - index) < 0.6
                  );
                  return (
                    <button
                      type="button"
                      key={index}
                      title={cue ? `${cue.label} • ${Math.round(cue.position_ms / 1000)}s` : `Pré-escuta em ${Math.round((track.duration || 0) * index / 48)}s`}
                      onClick={(event) => {
                        event.stopPropagation();
                        requestTrackAudio(track, (track.duration || 0) * index / 48 * 1000);
                      }}
                      className="min-w-[2px] flex-1 rounded-t-sm"
                      style={{
                        height: `${Math.max(10, Math.max(...bin) * 100)}%`,
                        background: `linear-gradient(to top,#EF4444 ${Math.round((bin[0] || 0) * 100)}%,#10B981 ${Math.round((bin[1] || 0) * 100)}%,#38BDF8 100%)`,
                        borderTop: cue ? `2px solid ${cue.color}` : undefined,
                      }}
                    />
                  );
                })}
              </div>
            ) : (
              <div className="mt-1 flex h-5 max-w-[220px] w-[220px] items-center rounded-sm border border-dashed border-zinc-700 px-2 text-[9px] text-zinc-500" aria-label="Waveform indisponível">
                {!track.analyzed_at ? 'Waveform em análise...' : 'Waveform não disponível'}
              </div>
            )}
          </div>
        </div>

        <div className="flex items-center gap-3 shrink-0">
          <div className="hidden sm:flex items-center gap-2 text-[11px] text-zinc-500 font-mono tabular-nums">
            {track.bpm
              ? <span>{Math.round(track.bpm)} BPM</span>
              : <span className="text-zinc-500">{track.analyzed_at ? 'BPM não detectado' : 'BPM pendente'}</span>}
            {track.bitrate ? <span>{track.bitrate} kbps</span> : null}
            {track.duration ? <span>{formatTrackTime(track.duration)}</span> : null}
            {typeof track.lufs_integrated === 'number' ? <span>{track.lufs_integrated.toFixed(1)} LUFS</span> : null}
            {track.cutoff_khz !== null && track.cutoff_khz !== undefined
              ? track.is_transcoded || track.cutoff_khz < 16
                ? <span title={`Corte espectral medido em ${track.cutoff_khz.toFixed(1)} kHz`} className="rounded bg-amber-500/10 px-1 text-amber-300">LOW SPEC</span>
                : (track.bitrate ?? 0) >= 256 && track.cutoff_khz >= 18
                  ? <span title={`Bitrate ${track.bitrate} kbps • corte espectral ${track.cutoff_khz.toFixed(1)} kHz`} className="rounded bg-emerald-500/10 px-1 text-emerald-300">HQ</span>
                  : null
              : null}
          </div>
          <div className="flex items-center gap-1.5">
            <button type="button" title={playingId === track.id ? 'Pausar pré-escuta' : 'Pré-escutar faixa'} aria-label="Pré-escutar faixa" onClick={() => requestTrackAudio(track, 0, true)} className={`p-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 ${playingId === track.id ? 'text-emerald-300' : 'text-zinc-300'}`}>
              {playingId === track.id ? <Pause className="w-4 h-4" /> : <Play className="w-4 h-4" />}
            </button>
            <button type="button" title="Enriquecer metadados e capa" aria-label="Enriquecer metadados e capa" disabled={enrichingTrack === track.id} onClick={() => void enrichTrack(track)} className="p-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-300 disabled:opacity-50">
              {enrichingTrack === track.id ? <Loader2 className="w-4 h-4 animate-spin" /> : <Sparkles className="w-4 h-4" />}
            </button>
            <button type="button" title="Abrir pasta do arquivo" aria-label="Abrir pasta do arquivo" onClick={() => void revealTrack(track)} className="p-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-300">
              <FolderOpen className="w-4 h-4" />
            </button>
            <button type="button" title="Copiar caminho" aria-label="Copiar caminho" onClick={() => void copyPath(track)} className="p-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-300">
              <Copy className="w-4 h-4" />
            </button>
          </div>
        </div>
      </div>
    );
  };

  return (
    <div className="space-y-5">
      {/* Barra de busca e filtros */}
      <div className="bg-zinc-900/50 border border-zinc-800 rounded-xl p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-1.5 text-xs flex-wrap">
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

        <div className="flex flex-wrap items-center gap-3">
          <label className="flex flex-1 max-w-md min-w-0 items-center gap-2 rounded-lg border border-zinc-800 bg-zinc-900 px-2.5 py-2">
            <Search className="w-4 h-4 text-zinc-500 shrink-0" />
            <input
              type="search"
              value={query}
              placeholder="Buscar música, artista, álbum ou gênero..."
              aria-label="Buscar música, artista, álbum ou gênero"
              onChange={(event) => setQuery(event.target.value)}
              className="w-full min-w-0 bg-transparent text-xs focus:outline-none"
            />
            {query ? (
              <button
                type="button"
                onClick={() => setQuery('')}
                aria-label="Limpar busca"
                className="shrink-0 text-zinc-500 hover:text-zinc-200"
              >
                <X className="h-4 w-4" />
              </button>
            ) : null}
          </label>
          <select
            value={sort}
            onChange={(e) => setSort(e.target.value)}
            className="bg-zinc-950 border border-zinc-800 rounded-lg px-2.5 py-1.5 text-xs focus:outline-none focus:border-emerald-500"
          >
            <option value="recent">Mais recentes</option>
            <option value="artist">Artista (A–Z)</option>
            <option value="title">Título (A–Z)</option>
            <option value="genre">Gênero (A–Z)</option>
          </select>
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
      {watcherNotice ? (
        <div role="status" className="flex items-center justify-between gap-3 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-2 text-sm text-emerald-300">
          <span>{watcherNotice}</span>
          <button type="button" onClick={() => setWatcherNotice('')} aria-label="Fechar aviso"><X className="h-4 w-4" /></button>
        </div>
      ) : null}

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
          className="w-full flex flex-col sm:flex-row sm:items-center sm:justify-between items-start gap-1 px-4 py-3 text-sm text-zinc-300 hover:text-zinc-100"
        >
          <span className="flex items-center gap-2">
            {rootsOpen ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
            Pastas da biblioteca ({roots.length})
          </span>
          <span className="text-xs text-zinc-500 ml-6 sm:ml-0">Local, Google Drive, Dropbox e iCloud (pastas sincronizadas)</span>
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

            <div className="flex flex-wrap sm:flex-nowrap items-center gap-2 min-w-0">
              <input
                type="text"
                value={newRootPath}
                onChange={(e) => {
                  setNewRootPath(e.target.value);
                  if (!typeTouched) setNewRootType(guessStorageType(e.target.value));
                }}
                placeholder="Ex: C:\Users\lucia\Google Drive\Musicas"
                className="min-w-0 flex-1 bg-zinc-950 border border-zinc-800 rounded-lg px-3 py-2 text-sm font-mono focus:outline-none focus:border-emerald-500"
              />
              <button
                type="button"
                onClick={() => void browseFolder()}
                className="shrink-0 whitespace-nowrap px-3 py-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-xs text-zinc-200 flex items-center gap-2"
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
                className="shrink-0 whitespace-nowrap bg-zinc-950 border border-zinc-800 rounded-lg px-2.5 py-2 text-xs focus:outline-none focus:border-emerald-500"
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
                className="shrink-0 whitespace-nowrap px-3 py-2 rounded-lg bg-emerald-500 hover:bg-emerald-400 disabled:opacity-40 text-xs font-semibold text-zinc-950 flex items-center gap-2"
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

      <nav aria-label="Filtrar por gênero" className="flex items-center gap-2 overflow-x-auto pb-2 no-scrollbar">
        <button
          type="button"
          onClick={() => {
            setGenre('');
            setSelectedCrate(null);
            setGroupedView(false);
          }}
          className={`shrink-0 flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs transition ${
            !genre && selectedCrate === null
              ? 'bg-emerald-500/15 border-emerald-500/60 text-emerald-300 font-medium'
              : 'bg-zinc-900 border-zinc-800 text-zinc-400 hover:text-zinc-200 hover:border-zinc-700'
          }`}
        >
          Todas <span className="tabular-nums">{stats?.total ?? 0}</span>
        </button>
        {genreTabs.map((item) => {
          const color = GENRE_COLORS[item.genre] ?? '#71717A';
          const active = genre === item.genre;
          return (
            <button
              key={item.genre}
              type="button"
              onClick={() => {
                setGenre(item.genre);
                setSelectedCrate(null);
                setGroupedView(false);
              }}
              className={`shrink-0 flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs transition ${
                active
                  ? 'bg-emerald-500/15 border-emerald-500/60 text-emerald-300 font-medium'
                  : 'bg-zinc-900 border-zinc-800 text-zinc-400 hover:text-zinc-200 hover:border-zinc-700'
              }`}
            >
              <span className="w-2 h-2 rounded-full" style={{ backgroundColor: color }} />
              {item.genre} <span className="tabular-nums">({item.count})</span>
            </button>
          );
        })}
        {noGenreCount > 0 && (
          <button
            type="button"
            onClick={() => {
              setGenre('__none__');
              setSelectedCrate(null);
              setGroupedView(false);
            }}
            className={`shrink-0 flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs transition ${
              genre === '__none__'
                ? 'bg-emerald-500/15 border-emerald-500/60 text-emerald-300 font-medium'
                : 'bg-zinc-900 border-zinc-800 text-zinc-400 hover:text-zinc-200 hover:border-zinc-700'
            }`}
          >
            <span className="w-2 h-2 rounded-full bg-zinc-500" />
            Sem gênero <span className="tabular-nums">({noGenreCount})</span>
          </button>
        )}
      </nav>

      <section className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-xs font-medium text-zinc-300">
            <Sparkles className="h-4 w-4 text-emerald-400" /> Smart Crates
          </div>
          <button type="button" onClick={() => setShowCrateForm((show) => !show)} className="rounded-lg border border-zinc-700 bg-zinc-800 px-3 py-1.5 text-xs text-zinc-200 hover:bg-zinc-700">
            + Nova Smart Crate
          </button>
        </div>
        <div className="mt-2 flex flex-wrap gap-2">
          {crates.map((crate) => (
            <span key={crate.id} className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-xs ${selectedCrate === crate.id ? 'border-emerald-500/60 bg-emerald-500/15 text-emerald-300' : 'border-zinc-700 bg-zinc-900 text-zinc-300'}`}>
              <button type="button" onClick={() => { setSelectedCrate(crate.id); setGenre(''); setGroupedView(false); }} className="flex items-center gap-1.5">
                <span className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: crate.color }} />
                {crate.name} <span className="tabular-nums text-zinc-500">({crate.count})</span>
              </button>
              <button type="button" onClick={() => void deleteSmartCrate(crate)} className="ml-1 text-zinc-500 hover:text-red-300" aria-label={`Excluir ${crate.name}`}>×</button>
            </span>
          ))}
          {!crates.length ? <span className="text-xs text-zinc-500">Crie filtros dinâmicos de gênero, BPM, energia ou tonalidade.</span> : null}
        </div>
        {showCrateForm ? (
          <form onSubmit={(event) => void createSmartCrate(event)} className="mt-3 grid grid-cols-2 gap-2 rounded-lg border border-zinc-800 bg-zinc-950/60 p-3 sm:grid-cols-3 lg:grid-cols-7">
            <input required value={crateName} onChange={(event) => setCrateName(event.target.value)} placeholder="Nome da Smart Crate" className="col-span-2 min-w-0 rounded border border-zinc-700 bg-zinc-900 px-2 py-1.5 text-xs lg:col-span-2" />
            <select value={crateOperator} onChange={(event) => setCrateOperator(event.target.value as 'AND' | 'OR')} className="min-w-0 rounded border border-zinc-700 bg-zinc-900 px-2 py-1.5 text-xs">
              <option value="AND">Todas as condições</option><option value="OR">Qualquer condição</option>
            </select>
            <select value={crateGenre} onChange={(event) => setCrateGenre(event.target.value)} className="min-w-0 rounded border border-zinc-700 bg-zinc-900 px-2 py-1.5 text-xs">
              <option value="">Qualquer gênero</option>
              {genreOptions.map((option) => <option key={option} value={option}>{option}</option>)}
            </select>
            <select value={crateCamelot} onChange={(event) => setCrateCamelot(event.target.value)} className="min-w-0 rounded border border-zinc-700 bg-zinc-900 px-2 py-1.5 text-xs">
              <option value="">Qualquer tom</option>
              {Array.from({ length: 12 }, (_, index) => index + 1).flatMap((number) =>
                ['A', 'B'].map((mode) => <option key={`${number}${mode}`}>{`${number}${mode}`}</option>)
              )}
            </select>
            <input type="number" min="1" max="300" value={crateBpmMin} onChange={(event) => setCrateBpmMin(event.target.value)} placeholder="BPM mín." className="min-w-0 rounded border border-zinc-700 bg-zinc-900 px-2 py-1.5 text-xs" />
            <input type="number" min="1" max="300" value={crateBpmMax} onChange={(event) => setCrateBpmMax(event.target.value)} placeholder="BPM máx." className="min-w-0 rounded border border-zinc-700 bg-zinc-900 px-2 py-1.5 text-xs" />
            <input type="number" min="1" max="10" value={crateEnergyMin} onChange={(event) => setCrateEnergyMin(event.target.value)} placeholder="Energia mín." className="min-w-0 rounded border border-zinc-700 bg-zinc-900 px-2 py-1.5 text-xs" />
            <input type="number" min="1" max="10" value={crateEnergyMax} onChange={(event) => setCrateEnergyMax(event.target.value)} placeholder="Energia máx." className="min-w-0 rounded border border-zinc-700 bg-zinc-900 px-2 py-1.5 text-xs" />
            <div className="col-span-2 flex justify-end gap-2 sm:col-span-3 lg:col-span-7">
              <button type="button" onClick={() => setShowCrateForm(false)} className="rounded px-3 py-1.5 text-xs text-zinc-400 hover:bg-zinc-800">Cancelar</button>
              <button type="submit" className="rounded bg-emerald-500 px-3 py-1.5 text-xs font-semibold text-zinc-950">Salvar Smart Crate</button>
            </div>
          </form>
        ) : null}
        <label className="mt-3 flex items-start gap-2 border-t border-zinc-800 pt-3 text-xs text-zinc-400">
          <input type="checkbox" checked={autoEnrichment} onChange={(event) => void toggleAutoEnrichment(event.target.checked)} className="mt-0.5 accent-emerald-500" />
          Enriquecer automaticamente faixas baixadas (consulta MusicBrainz e Cover Art Archive; envia título e artista)
        </label>
      </section>

      <section className="overflow-hidden rounded-xl border border-zinc-800 bg-zinc-900/40">
        <button type="button" onClick={() => {
          const opening = !curationOpen;
          setCurationOpen(opening);
          if (opening) void loadHygiene();
        }} className="flex w-full flex-wrap items-center justify-between gap-2 px-4 py-3 text-left">
          <span className="flex items-center gap-2 text-sm font-medium text-zinc-200">
            {curationOpen ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
            Curadoria & Limpeza
          </span>
          <span className="text-xs tabular-nums text-zinc-500">
            {hygiene ? `${hygiene.duplicate_count} duplicatas • ${hygiene.compressed_count} arquivos comprimidos` : 'Análise de duplicatas e espectro'}
          </span>
        </button>
        {curationOpen ? (
          <div className="space-y-3 border-t border-zinc-800 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-xs text-zinc-400">
                {hygiene ? `${hygiene.duplicate_count} duplicatas • ${formatBytes(hygiene.recoverable_bytes)} recuperáveis • ${hygiene.compressed_count} arquivos com áudio comprimido` : 'A análise de espectro mede arquivos na biblioteca.'}
              </p>
              <button type="button" disabled={hygieneStatus === 'scanning'} onClick={() => void startHygieneScan()} className="flex items-center gap-2 rounded-lg bg-zinc-800 px-3 py-1.5 text-xs text-zinc-200 hover:bg-zinc-700 disabled:opacity-50">
                {hygieneStatus === 'scanning' ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
                {hygieneStatus === 'scanning' ? 'Analisando espectro…' : 'Analisar biblioteca'}
              </button>
            </div>
            {hygieneStatus === 'scanning' ? (
              <p className="text-xs text-emerald-300">Análise em andamento. Arquivos: a análise pode levar alguns minutos.</p>
            ) : null}
            {hygiene?.duplicates.map((group) => (
              <section key={group.key} className="space-y-2 rounded-lg border border-zinc-800 bg-zinc-950/50 p-3">
                <h3 className="text-sm font-medium text-zinc-200">{group.tracks[0]?.artist} — {group.tracks[0]?.title}</h3>
                {group.tracks.map((track) => (
                  <div key={track.id} className="flex flex-wrap items-center justify-between gap-2 rounded bg-zinc-900 px-2.5 py-2 text-xs">
                    <div className="min-w-0">
                      <p className="truncate text-zinc-300" title={track.path}>{track.recommended ? 'Original recomendado • ' : 'Duplicata • '}{track.path}</p>
                      <p className="text-zinc-500">{track.bitrate} kbps • {track.cutoff_khz === null ? 'espectro não analisado' : `${track.cutoff_khz.toFixed(1)} kHz`} • {typeof track.lufs_integrated === 'number' ? `${track.lufs_integrated.toFixed(1)} LUFS` : 'LUFS pendente'}</p>
                    </div>
                    {!track.recommended ? (
                      <button type="button" onClick={() => void sendDuplicateToTrash(track.id, group.recommended_id)} className="shrink-0 rounded bg-red-500/10 px-2.5 py-1.5 text-red-300 hover:bg-red-500/20">Manter melhor e mover duplicata à Lixeira</button>
                    ) : null}
                  </div>
                ))}
              </section>
            ))}
            {hygiene?.compressed.map((track) => (
              <p key={track.id} className="truncate rounded bg-amber-500/5 px-3 py-2 text-xs text-amber-200" title={track.path}>
                {track.artist} — {track.title}: {track.bitrate} kbps, corte {track.cutoff_khz?.toFixed(1) ?? '—'} kHz
              </p>
            ))}
          </div>
        ) : null}
      </section>

      {/* Lista de músicas */}
      <div className="space-y-3">
        {visibleTracks.length === 0 && !loadingTracks ? (
          <div className="text-center py-16 border border-dashed border-zinc-800 rounded-xl text-zinc-500 text-sm">
            {noTracksYet
              ? 'Nenhuma música indexada ainda. Clique em "Atualizar biblioteca" para indexar as pastas.'
              : 'Nenhuma música encontrada com esses filtros.'}
          </div>
        ) : (
          <>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <p className="text-xs text-zinc-500 px-1">
                Mostrando {visibleTracks.length.toLocaleString('pt-BR')} de {totalMatches.toLocaleString('pt-BR')} músicas
              </p>
              <div className="flex items-center gap-2">
                <div className="flex items-center rounded-lg border border-zinc-800 bg-zinc-900 p-0.5 text-xs">
                  <button
                    type="button"
                    onClick={() => { setGroupedView(false); setGroupByAlbum(false); }}
                    className={`px-2.5 py-1.5 rounded-md ${!groupedView ? 'bg-zinc-800 text-zinc-100' : 'text-zinc-400 hover:text-zinc-200'}`}
                  >
                    Lista
                  </button>
                  <button
                    type="button"
                    disabled={Boolean(genre) || selectedCrate !== null}
                    onClick={() => { setGroupedView(true); setGroupByAlbum(false); }}
                    title={genre || selectedCrate !== null ? 'Limpe os filtros para agrupar' : 'Agrupar por gênero'}
                    className={`px-2.5 py-1.5 rounded-md disabled:opacity-40 ${groupedView && !groupByAlbum ? 'bg-zinc-800 text-zinc-100' : 'text-zinc-400 hover:text-zinc-200'}`}
                  >
                    Agrupar por Gênero
                  </button>
                  <button
                    type="button"
                    disabled={Boolean(genre) || selectedCrate !== null}
                    onClick={() => { setGroupedView(true); setGroupByAlbum(true); }}
                    title={genre || selectedCrate !== null ? 'Limpe os filtros para agrupar' : 'Agrupar por álbum'}
                    className={`px-2.5 py-1.5 rounded-md disabled:opacity-40 ${groupedView && groupByAlbum ? 'bg-zinc-800 text-zinc-100' : 'text-zinc-400 hover:text-zinc-200'}`}
                  >
                    Agrupar por Álbum
                  </button>
                </div>
              </div>
            </div>
            {groupedView && !genre && selectedCrate === null
              ? groupedGenreNames.map((name) => {
                  const color = groupByAlbum ? '#71717A' : GENRE_COLORS[name] ?? '#71717A';
                  const isCollapsed = collapsedGenres[name] ?? false;
                  const count = groupByAlbum
                    ? groupedTracks[name].length
                    : genres.find((item) => item.genre.toLocaleLowerCase('pt-BR') === name.toLocaleLowerCase('pt-BR'))?.count
                      ?? groupedTracks[name].length;
                  return (
                    <section key={name} className="rounded-xl border border-zinc-800 bg-zinc-900/30 overflow-hidden">
                      <div
                        onContextMenu={(e) => {
                          e.preventDefault();
                          setGenreContextMenu({ x: e.clientX, y: e.clientY, name, isCollapsed });
                        }}
                        className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5 select-none"
                      >
                        <button
                          type="button"
                          onClick={() => setCollapsedGenres((prev) => ({ ...prev, [name]: !isCollapsed }))}
                          className="flex items-center gap-2 text-sm font-medium text-zinc-200"
                        >
                          {isCollapsed ? <ChevronRight className="w-4 h-4" /> : <ChevronDown className="w-4 h-4" />}
                          <span className="w-2 h-2 rounded-full" style={{ backgroundColor: color }} />
                          {name}
                          <span className="text-xs tabular-nums text-zinc-500">({count})</span>
                        </button>
                        {!groupByAlbum ? (
                          <button
                            type="button"
                            onClick={() => onGenerateSet(name === 'Sem gênero' ? 'Outros' : name)}
                            className="text-xs text-emerald-400 hover:text-emerald-300"
                          >
                            Gerar Set deste Gênero
                          </button>
                        ) : null}
                      </div>
                      {!isCollapsed && <div className="space-y-2 px-2 pb-2">{groupedTracks[name].map(renderTrack)}</div>}
                    </section>
                  );
                })
                : visibleTracks.map(renderTrack)}
            {genreContextMenu && (
              <div
                style={{ top: genreContextMenu.y, left: genreContextMenu.x }}
                onClick={(e) => e.stopPropagation()}
                className="fixed z-50 min-w-[200px] rounded-xl border border-zinc-700 bg-zinc-900/95 backdrop-blur-md p-1.5 shadow-2xl shadow-black/70 text-xs text-zinc-200"
              >
                <button
                  type="button"
                  onClick={() => {
                    setCollapsedGenres((prev) => ({
                      ...prev,
                      [genreContextMenu.name]: !genreContextMenu.isCollapsed,
                    }));
                    setGenreContextMenu(null);
                  }}
                  className="w-full text-left px-3 py-2 rounded-lg hover:bg-zinc-800 hover:text-emerald-400 transition-colors flex items-center justify-between"
                >
                  <span>{genreContextMenu.isCollapsed ? 'Expandir este grupo' : 'Recolher (colapsar) este grupo'}</span>
                </button>
                <div className="my-1 h-px bg-zinc-800" />
                <button
                  type="button"
                  onClick={() => {
                    const next: Record<string, boolean> = {};
                    groupedGenreNames.forEach((g) => { next[g] = false; });
                    setCollapsedGenres(next);
                    setGenreContextMenu(null);
                  }}
                  className="w-full text-left px-3 py-2 rounded-lg hover:bg-zinc-800 transition-colors"
                >
                  Expandir todos os grupos
                </button>
                <button
                  type="button"
                  onClick={() => {
                    const next: Record<string, boolean> = {};
                    groupedGenreNames.forEach((g) => { next[g] = true; });
                    setCollapsedGenres(next);
                    setGenreContextMenu(null);
                  }}
                  className="w-full text-left px-3 py-2 rounded-lg hover:bg-zinc-800 transition-colors"
                >
                  Recolher (colapsar) todos os grupos
                </button>
              </div>
            )}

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
        {loadingTracks && visibleTracks.length === 0 && (
          <div className="flex justify-center py-10 text-zinc-500">
            <Loader2 className="w-5 h-5 animate-spin" />
          </div>
        )}
      </div>
      <AudioTransitionDock
        gatewayUrl={gatewayUrl}
        tracks={visibleTracks.map((track) => ({
          id: track.id,
          title: track.title,
          artist: track.artist,
          bpm: track.bpm,
          duration_sec: track.duration || 0,
          waveform: track.waveform,
          cues: track.cues,
        }))}
        request={playRequest}
        onActiveChange={setPlayingId}
      />
    </div>
  );
}