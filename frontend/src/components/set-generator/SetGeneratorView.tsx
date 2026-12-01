import { useEffect, useRef, useState } from 'react';
import {
  ArrowDown,
  ArrowUp,
  Disc3,
  FolderPlus,
  GripVertical,
  Lock,
  LockOpen,
  Pause,
  Pencil,
  Play,
  RefreshCw,
  Save,
  Trash2,
  X,
} from 'lucide-react';
import { AudioTransitionDock, type AudioPlayRequest, type AudioTrack } from '../AudioTransitionDock';

export interface Track extends AudioTrack {
  id: string;
  title: string;
  artist: string;
  album?: string;
  genre_normalized: string;
  duration_sec: number;
  bpm?: number;
  energy_score: number;
  file_path: string;
  year?: string;
  camelot_key?: string;
  musical_key?: string;
  lufs_integrated?: number;
  cover_available?: boolean;
}

export interface SetTrack {
  position: number;
  phase: 'warmup' | 'buildup' | 'peak' | 'sustain';
  locked: boolean;
  track: Track;
}

interface GenreInfo {
  genre: string;
  count: number;
  avg_energy: number;
}

interface FolderInfo {
  id: number;
  path: string;
  enabled: number;
  last_scanned_at?: string;
  track_count: number;
}

interface Props {
  gatewayUrl: string;
  wsUrl: string;
  initialGenre?: string;
}

const phaseLabels: Record<string, string> = {
  warmup: 'Aquecimento',
  buildup: 'Ascensão',
  peak: 'Explosão',
  sustain: 'Encerramento',
};

const genreColors: Record<string, string> = {
  Samba: '#10B981',
  Axé: '#f59e0b',
  Pagode: '#3B82F6',
  MPB: '#8B5CF6',
  Forró: '#06B6D4',
  Sertanejo: '#EC4899',
  Funk: '#F43F5E',
  'Pop/Rock': '#A855F7',
  Eletrônica: '#6366F1',
  'Heavy Metal': '#EF4444',
  Outros: '#14B8A6',
};

export function SetGeneratorView({ gatewayUrl, wsUrl, initialGenre }: Props) {
  const [folders, setFolders] = useState<FolderInfo[]>([]);
  const [genres, setGenres] = useState<GenreInfo[]>([]);
  const [selectedGenres, setSelectedGenres] = useState<string[]>([]);
  const [profile, setProfile] = useState('party_arc');
  const [targetMinutes, setTargetMinutes] = useState(90);
  const [tracks, setTracks] = useState<SetTrack[]>([]);
  const [locked, setLocked] = useState<Record<number, string>>({});
  const [scanStatus, setScanStatus] = useState<any>(null);
  const [swapPosition, setSwapPosition] = useState<number | null>(null);
  const [alternatives, setAlternatives] = useState<Track[]>([]);
  const [playlistName, setPlaylistName] = useState('');
  const [error, setError] = useState('');
  const [hoveredTrack, setHoveredTrack] = useState<number | null>(null);
  const [prioritizeHarmony, setPrioritizeHarmony] = useState(true);
  const [playRequest, setPlayRequest] = useState<AudioPlayRequest | null>(null);
  const [playingId, setPlayingId] = useState('');
  const [pendingExport, setPendingExport] = useState<{ planId: string; folder: string; newCount: number; changedCount: number; unchangedCount: number; staleCount: number; estimatedSeconds: number } | null>(null);
  const [removeStale, setRemoveStale] = useState(false);
  const [operationMessage, setOperationMessage] = useState('');
  const [exportDestination, setExportDestination] = useState('');
  const requestId = useRef(0);

  const post = (path: string, body: unknown) =>
    fetch(`${gatewayUrl}${path}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });

  const loadLibrary = async () => {
    try {
      const [folderRes, genreRes] = await Promise.all([
        fetch(`${gatewayUrl}/api/library/folders`),
        fetch(`${gatewayUrl}/api/library/genres`),
      ]);
      setFolders(await folderRes.json());
      const genreData = await genreRes.json();
      const list: GenreInfo[] = Array.isArray(genreData)
        ? genreData
        : Array.isArray(genreData?.genres)
          ? genreData.genres
          : [];
      const official = ['Samba', 'Axé', 'Pagode', 'MPB', 'Sertanejo', 'Forró', 'Funk', 'Pop/Rock', 'Eletrônica', 'Outros'];
      const byGenre = new Map(list.map((item) => [item.genre, item]));
      const merged = official.map((genre) => byGenre.get(genre) || { genre, count: 0, avg_energy: 0 });
      const normalizedNames = new Set(official.map((genre) => genre.toLocaleLowerCase('pt-BR')));
      for (const item of list) {
        if (!normalizedNames.has(item.genre.toLocaleLowerCase('pt-BR'))) {
          merged.push(item);
        }
      }
      setGenres(merged);
    } catch {
      setError('Não foi possível carregar a biblioteca.');
    }
  };

  useEffect(() => {
    void loadLibrary();
    const ws = new WebSocket(wsUrl);
    ws.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data);
        if (data.type === 'scan_progress') {
          setScanStatus(data);
          if (data.status === 'done') void loadLibrary();
        }
      } catch {
        // ignora mensagens que não pertencem ao gerador
      }
    };
    return () => ws.close();
  }, [gatewayUrl, wsUrl]);

  useEffect(() => {
    if (tracks.length) {
      setPlaylistName(`Set ${selectedGenres.join(', ') || 'DJ'} - ${targetMinutes}min`);
    }
  }, [selectedGenres, targetMinutes, tracks.length]);

  useEffect(() => {
    if (initialGenre) setSelectedGenres([initialGenre]);
  }, [initialGenre]);

  const addFolder = async () => {
    const res = await fetch(`${gatewayUrl}/api/dj/pick-folder`);
    const data = await res.json();
    if (!data.path) return;
    await post('/api/library/folders', { path: data.path });
    await loadLibrary();
  };

  const rescan = async () => {
    await post('/api/library/scan', {});
  };

  const generate = async () => {
    setError('');
    const lockedTracks = Object.entries(locked).map(([position, trackId]) => ({
      position: Number(position),
      track_id: trackId,
    }));
    const res = await post('/api/playlists/generate', {
      genres: selectedGenres,
      profile,
      target_minutes: targetMinutes,
      prioritize_harmony: prioritizeHarmony,
      locked_tracks: lockedTracks,
    });
    const data = await res.json();
    if (!res.ok) {
      setError(data.detail || 'Não foi possível gerar o set.');
      return;
    }
    setTracks(data.tracks);
  };

  const togglePlayback = (track: Track) => {
    setPlayRequest({
      track,
      requestId: ++requestId.current,
      action: playingId === track.id ? 'pause' : 'play',
    });
  };

  const seekTrack = (track: Track, seekMs: number) => {
    setPlayRequest({ track, requestId: ++requestId.current, seekMs, action: 'play' });
  };

  const toggleLocked = (item: SetTrack) => {
    setLocked((prev) => {
      const next = { ...prev };
      if (next[item.position]) delete next[item.position];
      else next[item.position] = item.track.id;
      return next;
    });
  };

  const openSwap = async (item: SetTrack) => {
    setSwapPosition(item.position);
    const res = await post('/api/playlists/swap-candidates', {
      genres: selectedGenres,
      preferred_genre: item.track.genre_normalized,
      target_energy: item.track.energy_score,
      target_bpm: item.track.bpm || 120,
      exclude_track_ids: tracks.map((entry) => entry.track.id),
    });
    setAlternatives(await res.json());
  };

  const replaceTrack = (position: number, replacement: Track) => {
    setTracks((prev) =>
      prev.map((item) => (item.position === position ? { ...item, track: replacement } : item)),
    );
    setSwapPosition(null);
  };

  const moveTrack = (index: number, direction: -1 | 1) => {
    setTracks((prev) => {
      const next = [...prev];
      const target = index + direction;
      if (target < 0 || target >= next.length) return prev;
      [next[index], next[target]] = [next[target], next[index]];
      return next.map((item, i) => ({ ...item, position: i + 1 }));
    });
  };

  const removeTrack = (position: number) => {
    setTracks((prev) =>
      prev.filter((item) => item.position !== position).map((item, i) => ({ ...item, position: i + 1 })),
    );
  };

  const patchGenre = async (track: Track, genre: string) => {
    const res = await fetch(`${gatewayUrl}/api/library/tracks/${encodeURIComponent(track.id)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ genre_normalized: genre }),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      setError(data.detail || 'Não foi possível atualizar o gênero.');
      return;
    }
    setTracks((prev) => prev.map((item) =>
      item.track.id === track.id ? { ...item, track: { ...item.track, genre_normalized: genre } } : item,
    ));
  };

  const save = async () => {
    const res = await post('/api/playlists', {
      name: playlistName,
      profile,
      genres: selectedGenres,
      target_minutes: targetMinutes,
      total_duration_sec: tracks.reduce((sum, item) => sum + (item.track.duration_sec || 0), 0),
      tracks,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) setError(data.detail || 'Não foi possível salvar o set.');
    else setOperationMessage('Set salvo na biblioteca.');
  };

  const exportSet = async (format: 'm3u8' | 'rekordbox_xml' | 'usb_folder') => {
    const res = await post('/api/playlists/export-preview', {
      format,
      name: playlistName,
      tracks,
      destination_dir: format === 'usb_folder' ? exportDestination || undefined : undefined,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      setError(data.detail || 'Não foi possível exportar o set.');
      return;
    }
    if (format === 'usb_folder') {
      setPendingExport({
        planId: data.plan_id,
        folder: data.folder,
        newCount: data.new_count,
        changedCount: data.changed_count,
        unchangedCount: data.unchanged_count,
        staleCount: data.stale_count,
        estimatedSeconds: data.estimated_seconds,
      });
      setRemoveStale(false);
      return;
    }
    setOperationMessage(`Exportado em: ${data.path}`);
  };

  const chooseExportDestination = async () => {
    try {
      const res = await fetch(`${gatewayUrl}/api/dj/pick-folder`);
      const data = await res.json();
      if (data.path) setExportDestination(data.path);
    } catch {
      setError('Não foi possível abrir o seletor de destino do pendrive.');
    }
  };

  const confirmExport = async () => {
    if (!pendingExport) return;
    const res = await post('/api/playlists/export-confirm', {
      plan_id: pendingExport.planId,
      remove_stale: removeStale,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      setError(data.detail || 'Não foi possível sincronizar o pendrive.');
      return;
    }
    setOperationMessage(`Pendrive sincronizado: ${data.copied} copiadas, ${data.unchanged} ignoradas${data.sent_to_trash ? `, ${data.sent_to_trash} enviadas à Lixeira` : ''}.`);
    setPendingExport(null);
  };

  const harmonicDescription = (track: Track, index: number) => {
    const previous = tracks[index - 1]?.track;
    if (!track.camelot_key) return 'Tonalidade ainda não analisada';
    if (!previous?.camelot_key) return `${track.musical_key || 'Tom desconhecido'} • ${track.camelot_key}`;
    const [number, mode] = [Number(track.camelot_key.slice(0, -1)), track.camelot_key.slice(-1)];
    const [previousNumber, previousMode] = [Number(previous.camelot_key.slice(0, -1)), previous.camelot_key.slice(-1)];
    let relation = 'Choque harmônico';
    if (track.camelot_key === previous.camelot_key || (number === previousNumber && mode !== previousMode)) relation = 'Transição harmônica perfeita';
    else if (mode === previousMode && Math.min((number - previousNumber + 12) % 12, (previousNumber - number + 12) % 12) === 1) relation = 'Tonalidade adjacente';
    return `${track.musical_key || 'Tom desconhecido'} • ${relation} com #${String(index).padStart(2, '0')} (${previous.camelot_key})`;
  };

  const trackCountEstimate = Math.round((targetMinutes * 60) / 210);

  return (
    <div className="font-[Inter,system-ui,sans-serif]">
      <div className="grid lg:grid-cols-[340px_minmax(0,1fr)] gap-4">
        <aside className="flex flex-col gap-4">
          <section className="rounded-xl border border-zinc-800 bg-zinc-900/90 p-4">
            <h2 className="font-semibold mb-3">Fontes de Música</h2>
            <p className="text-sm text-zinc-400 mb-3">
              {folders.length} {folders.length === 1 ? 'pasta' : 'pastas'} • {folders.reduce((n, f) => n + f.track_count, 0)} músicas
            </p>
            {scanStatus?.status === 'scanning' || scanStatus?.status === 'analyzing' ? (
              <div className="mb-3">
                <div className="h-2 rounded-full bg-zinc-800 overflow-hidden">
                  <div
                    className="h-full bg-emerald-500"
                    style={{ width: `${scanStatus.total ? Math.min(100, scanStatus.processed / scanStatus.total * 100) : 8}%` }}
                  />
                </div>
                <p className="mt-2 text-xs text-zinc-400">{scanStatus.processed}/{scanStatus.total} • {scanStatus.current_file}</p>
              </div>
            ) : null}
            <div className="flex gap-2">
              <button onClick={addFolder} className="flex-1 h-9 px-3 rounded-lg bg-zinc-800/80 hover:bg-zinc-800 border border-zinc-700 text-xs font-medium flex items-center justify-center gap-2">
                <FolderPlus className="w-4 h-4" /> + Adicionar Pasta
              </button>
              <button onClick={rescan} className="w-9 h-9 rounded-lg border border-zinc-700 bg-zinc-900 flex items-center justify-center hover:bg-zinc-800" title="Re-escanear agora">
                <RefreshCw className="w-4 h-4" />
              </button>
            </div>
          </section>

          <section className="rounded-xl border border-zinc-800 bg-zinc-900/90 p-4 space-y-5">
            <div>
              <div className="flex justify-between mb-2">
                <h2 className="font-semibold">Ritmos</h2>
                <div className="text-xs space-x-2">
                  <button className="text-emerald-400" onClick={() => setSelectedGenres(genres.map((g) => g.genre))}>Todos</button>
                  <button className="text-zinc-400" onClick={() => setSelectedGenres([])}>Limpar</button>
                </div>
              </div>
              <div className="flex flex-wrap gap-2">
                {genres.map((genre) => (
                  <button
                    key={genre.genre}
                    onClick={() => setSelectedGenres((prev) =>
                      prev.includes(genre.genre) ? prev.filter((g) => g !== genre.genre) : [...prev, genre.genre],
                    )}
                    className={`px-3 py-1.5 rounded-full border text-xs transition-all ${
                      selectedGenres.includes(genre.genre)
                        ? 'border-current'
                        : 'border-zinc-700 text-zinc-300'
                    } ${genre.count === 0 ? 'opacity-45' : ''}`}
                    style={selectedGenres.includes(genre.genre) ? {
                      borderColor: genreColors[genre.genre] || genreColors.Outros,
                      backgroundColor: `${genreColors[genre.genre] || genreColors.Outros}1F`,
                      color: genreColors[genre.genre] || genreColors.Outros,
                    } : undefined}
                  >
                    <span className="tabular-nums">{genre.genre} ({genre.count})</span>
                  </button>
                ))}
              </div>
            </div>

            <label className="flex items-center gap-2 text-sm text-zinc-300">
              <input
                type="checkbox"
                checked={prioritizeHarmony}
                onChange={(event) => setPrioritizeHarmony(event.target.checked)}
                className="accent-emerald-500"
              />
              Priorizar Mistura Harmônica
            </label>

            <div>
              <h2 className="font-semibold mb-2">Perfil de energia</h2>
              <div className="space-y-2">
                {[
                  ['party_arc', 'Clássico de Festa', 'Começa calmo, sobe gradualmente e mantém o alto.'],
                  ['high_energy', 'Pista Quente', 'Arranca animado e sustenta o pico.'],
                  ['sunset_lounge', 'Sunset / Lounge', 'Clima leve e envolvente.'],
                ].map(([value, title, text]) => (
                  <button
                    key={value}
                    onClick={() => setProfile(value)}
                    className={`w-full text-left p-3 rounded-xl border cursor-pointer transition-all ${
                      profile === value ? 'border-emerald-500 bg-emerald-500/10 shadow-[inset_0_0_0_1px_rgba(16,185,129,0.2)]' : 'border-zinc-800 hover:border-zinc-700'
                    }`}
                  >
                    <div className="text-sm font-medium">{title}</div>
                    <div className="text-xs text-zinc-400">{text}</div>
                  </button>
                ))}
              </div>
            </div>

            <div>
              <div className="flex justify-between mb-2">
                <h2 className="font-semibold">Duração</h2>
                <span className="text-sm text-emerald-400">{targetMinutes} min</span>
              </div>
              <input
                type="range"
                min={30}
                max={300}
                value={targetMinutes}
                onChange={(e) => setTargetMinutes(Number(e.target.value))}
                className="w-full accent-emerald-500"
              />
              <p className="text-xs text-zinc-500 mt-1">Estimativa: cerca de {trackCountEstimate} faixas</p>
            </div>

            <button onClick={generate} className="w-full py-3 rounded-lg bg-emerald-500 text-zinc-950 font-semibold">
              {tracks.length ? 'Gerar Nova Variação' : 'Gerar Playlist Inteligente'}
            </button>
            {error ? <p className="text-sm text-red-400">{error}</p> : null}
          </section>
        </aside>

        <main className="flex flex-col gap-4 min-w-0 pb-24">
          {tracks.length ? (
            <>
              <section className="rounded-xl border border-zinc-800 bg-zinc-900/90 p-4">
                <div className="flex gap-3 mb-3 flex-wrap">
                  {Array.from(new Set(tracks.map((item) => item.track.genre_normalized))).map((genre) => (
                    <span key={genre} className="text-xs text-zinc-400 flex items-center gap-1">
                      <span className="w-2 h-2 rounded-full" style={{ background: genreColors[genre] || genreColors.Outros }} />
                      {genre}
                    </span>
                  ))}
                </div>
                <div className="h-44 flex items-end gap-1 border-b border-zinc-700 relative">
                  {tracks.map((item) => {
                    const color = genreColors[item.track.genre_normalized] || genreColors.Outros;
                    const height = 15 + ((item.track.energy_score - 1) / 9) * 85;
                    return (
                      <button
                        key={item.position}
                        onMouseEnter={() => setHoveredTrack(item.position)}
                        onMouseLeave={() => setHoveredTrack(null)}
                        onFocus={() => setHoveredTrack(item.position)}
                        onBlur={() => setHoveredTrack(null)}
                        onClick={() => document.getElementById(`track-${item.position}`)?.scrollIntoView({ behavior: 'smooth' })}
                        className={`relative flex-1 min-w-[3px] rounded-t border-t-2 transition-all ${
                          hoveredTrack === item.position ? 'brightness-125 shadow-[0_-4px_18px_rgba(255,255,255,0.08)]' : ''
                        }`}
                        style={{
                          height: `${height}%`,
                          background: `linear-gradient(to bottom, ${color}E6 0%, ${color}99 100%)`,
                          borderTopColor: `${color}`,
                        }}
                      >
                        {hoveredTrack === item.position ? (
                          <span className="absolute bottom-full left-1/2 -translate-x-1/2 mb-2 z-40 whitespace-nowrap rounded-md border border-zinc-700 bg-zinc-950 px-2 py-1.5 text-[11px] text-zinc-200 shadow-xl pointer-events-none">
                            #{String(item.position).padStart(2, '0')} • {item.track.title} • {item.track.bpm ? Math.round(item.track.bpm) : '?'} BPM • {item.track.energy_score}/10
                          </span>
                        ) : null}
                      </button>
                    );
                  })}
                </div>
              </section>

              <section className="rounded-xl border border-zinc-800 bg-zinc-900/90 overflow-visible">
                <div className="overflow-x-auto scrollbar-thin scrollbar-thumb-zinc-800">
                  <table className="w-full min-w-[1000px] table-fixed text-sm">
                    <colgroup>
                      <col className="w-14" />
                      <col className="w-28" />
                      <col className="w-auto" />
                      <col className="w-36" />
                      <col className="w-16" />
                      <col className="w-16" />
                      <col className="w-36" />
                      <col className="w-44" />
                    </colgroup>
                    <thead className="text-zinc-400 border-b border-zinc-800">
                      <tr>
                        <th className="px-2 py-3 text-left">#</th>
                        <th className="px-2 py-3 text-left">Fase</th>
                        <th className="px-2 py-3 text-left">Música / Artista</th>
                        <th className="px-2 py-3 text-left">Ritmo</th>
                        <th className="px-2 py-3 text-center">Tom</th>
                        <th className="px-2 py-3 text-right">BPM</th>
                        <th className="px-2 py-3 text-left">Energia</th>
                        <th className="px-2 pr-4 py-3 text-right">Ações</th>
                      </tr>
                    </thead>
                    <tbody>
                      {tracks.map((item, index) => (
                        <tr
                          id={`track-${item.position}`}
                          key={item.position}
                          onMouseEnter={() => setHoveredTrack(item.position)}
                          onMouseLeave={() => setHoveredTrack(null)}
                          className={`group border-b border-zinc-800/70 transition-colors ${
                            hoveredTrack === item.position ? 'bg-zinc-800/50' : 'hover:bg-zinc-800/40'
                          }`}
                        >
                          <td className="px-2 py-2.5 align-middle">
                            <div className="flex items-center gap-1.5 text-zinc-500">
                              <GripVertical className="w-3.5 h-3.5 shrink-0" />
                              <span className="tabular-nums text-sm font-medium text-zinc-300">{String(item.position).padStart(2, '0')}</span>
                            </div>
                          </td>
                          <td className="px-2 py-2.5 align-middle">
                            <span className="inline-block max-w-full whitespace-nowrap text-xs px-2.5 py-0.5 rounded-full bg-zinc-800/80 border border-zinc-700">
                              {phaseLabels[item.phase]}
                            </span>
                          </td>
                          <td className="px-2 py-2.5 align-middle min-w-0">
                            <div className="flex min-w-0 items-center gap-2">
                              {item.track.cover_available ? (
                                <img src={`${gatewayUrl}/api/library/tracks/${encodeURIComponent(item.track.id)}/cover`} alt="" className="h-8 w-8 shrink-0 rounded object-cover" />
                              ) : (
                                <Disc3 className="h-6 w-6 shrink-0 text-zinc-600" />
                              )}
                              <div className="min-w-0">
                                <div className="font-semibold text-sm text-zinc-100 truncate" title={item.track.title}>{item.track.title}</div>
                                <div className="text-xs text-zinc-400 truncate" title={`${item.track.artist}${item.track.album ? ` • ${item.track.album}` : ''}`}>
                                  {item.track.artist}{item.track.album ? ` • ${item.track.album}` : ''}
                                  {item.track.year ? ` • ${item.track.year}` : ''}
                                </div>
                              </div>
                            </div>
                            {item.track.waveform?.length ? (
                              <div className="mt-1 flex h-4 items-end gap-px" aria-label="Mini waveform RGB">
                                {Array.from({ length: 40 }, (_, binIndex) => {
                                  const bin = item.track.waveform?.[binIndex * 3] || [0, 0, 0];
                                  const cue = item.track.cues?.find((entry) => Math.abs(entry.position_ms / 1000 / Math.max(item.track.duration_sec, 1) * 40 - binIndex) < 0.6);
                                  return (
                                    <button
                                      type="button"
                                      key={binIndex}
                                      title={cue ? `${cue.label} • ${Math.round(cue.position_ms / 1000)}s` : `Pré-escuta em ${Math.round(item.track.duration_sec * binIndex / 40)}s`}
                                      onClick={() => seekTrack(item.track, item.track.duration_sec * binIndex / 40 * 1000)}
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
                            ) : null}
                          </td>
                          <td className="px-2 py-2.5 align-middle">
                            <select
                              value={item.track.genre_normalized}
                              onChange={(e) => void patchGenre(item.track, e.target.value)}
                              className="h-8 w-full text-xs bg-zinc-900 border border-zinc-700 rounded-md px-2.5"
                            >
                              {Array.from(new Set([...Object.keys(genreColors), item.track.genre_normalized])).map((genre) => <option key={genre}>{genre}</option>)}
                            </select>
                          </td>
                          <td className="px-2 py-2.5 align-middle text-center">
                            <span
                              className="inline-flex rounded-md border border-zinc-700 bg-zinc-800/80 px-2 py-1 font-mono text-xs tabular-nums text-zinc-200"
                              title={harmonicDescription(item.track, index)}
                            >
                              {item.track.camelot_key || '—'}
                            </span>
                            {index > 0 ? (
                              <div className="hidden text-[10px] text-zinc-500 group-hover:block" title={harmonicDescription(item.track, index)}>
                                {tracks[index - 1]?.track.camelot_key || '?'} → {item.track.camelot_key || '?'}
                                {tracks[index - 1]?.track.bpm && item.track.bpm
                                  ? ` • ${Math.round(item.track.bpm - (tracks[index - 1]?.track.bpm || 0))} BPM`
                                  : ''}
                              </div>
                            ) : null}
                          </td>
                          <td className="px-2 py-2.5 align-middle text-right tabular-nums text-sm font-medium text-zinc-200">
                            {item.track.bpm ? Math.round(item.track.bpm) : '—'}
                          </td>
                          <td className="px-2 py-2.5 align-middle">
                            <div className="flex items-center gap-2">
                              <div className="w-20 h-1.5 bg-zinc-800 rounded-full overflow-hidden shrink-0">
                                <div className="h-full rounded bg-emerald-500" style={{ width: `${item.track.energy_score * 10}%` }} />
                              </div>
                              <span className="text-xs tabular-nums text-zinc-400">{item.track.energy_score}/10</span>
                            </div>
                          </td>
                          <td className="px-2 pr-4 py-2.5 align-middle relative">
                            <div className="flex justify-end gap-0.5">
                              <button onClick={() => togglePlayback(item.track)} className={`w-7 h-7 rounded-md flex items-center justify-center text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800 ${playingId === item.track.id ? 'text-emerald-400 bg-emerald-500/10' : ''}`} title="Preview">
                                {playingId === item.track.id ? <Pause className="w-4 h-4" /> : <Play className="w-4 h-4" />}
                              </button>
                              <button onClick={() => void openSwap(item)} className="w-7 h-7 rounded-md flex items-center justify-center text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800" title="Trocar faixa"><RefreshCw className="w-4 h-4" /></button>
                              <button onClick={() => toggleLocked(item)} className={`w-7 h-7 rounded-md flex items-center justify-center text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800 ${locked[item.position] ? 'text-amber-400 bg-amber-500/10' : ''}`} title="Travar posição">
                                {locked[item.position] ? <Lock className="w-4 h-4" /> : <LockOpen className="w-4 h-4" />}
                              </button>
                              <button onClick={() => moveTrack(index, -1)} className="w-7 h-7 rounded-md flex items-center justify-center text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800" title="Mover para cima"><ArrowUp className="w-4 h-4" /></button>
                              <button onClick={() => moveTrack(index, 1)} className="w-7 h-7 rounded-md flex items-center justify-center text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800" title="Mover para baixo"><ArrowDown className="w-4 h-4" /></button>
                              <button onClick={() => removeTrack(item.position)} className="w-7 h-7 rounded-md flex items-center justify-center text-zinc-400 hover:text-red-400 hover:bg-red-500/10" title="Remover"><Trash2 className="w-4 h-4" /></button>
                            </div>
                            {swapPosition === item.position ? (
                              <div className="absolute right-8 mt-2 w-80 z-30 rounded-lg border border-zinc-700 bg-zinc-950 p-2 shadow-xl">
                                <div className="flex justify-between px-2 py-1"><b className="text-xs">Alternativas</b><button onClick={() => setSwapPosition(null)}><X className="w-4 h-4" /></button></div>
                                {alternatives.map((track) => (
                                  <button
                                    key={track.id}
                                    onClick={() => replaceTrack(item.position, track)}
                                    className="w-full text-left px-2 py-2 rounded hover:bg-zinc-800"
                                  >
                                    <div className="text-sm">{track.title}</div>
                                    <div className="text-xs text-zinc-400">{track.artist} • {track.genre_normalized} • {track.bpm ? Math.round(track.bpm) : '?'} BPM • {track.energy_score}/10</div>
                                  </button>
                                ))}
                              </div>
                            ) : null}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>

              <section className={`sticky ${playingId ? 'bottom-36' : 'bottom-4'} z-30 mx-auto w-fit bg-zinc-900/95 backdrop-blur-md border border-zinc-700/80 rounded-2xl px-3 py-2 shadow-2xl shadow-black/60 flex items-center gap-2`}>
                <div className="relative">
                  <Pencil className="w-3.5 h-3.5 absolute left-2.5 top-1/2 -translate-y-1/2 text-zinc-500 pointer-events-none" />
                  <input
                    value={playlistName}
                    onChange={(e) => setPlaylistName(e.target.value)}
                    className="w-72 h-8 bg-zinc-950/70 border border-zinc-800 focus:border-zinc-700 rounded-lg pl-8 pr-3 text-xs text-zinc-200 outline-none"
                    placeholder="Nome da playlist"
                  />
                </div>
                <div className="h-6 w-px bg-zinc-800" />
                <button onClick={save} className="h-8 px-3.5 rounded-lg bg-emerald-500 hover:bg-emerald-600 text-zinc-950 font-semibold text-xs flex items-center gap-1.5"><Save className="w-3.5 h-3.5" /> Salvar</button>
                <button onClick={() => void exportSet('m3u8')} className="h-8 px-3 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-200 text-xs font-medium border border-zinc-700">.m3u8</button>
                <button onClick={() => void exportSet('rekordbox_xml')} className="h-8 px-3 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-200 text-xs font-medium border border-zinc-700">Rekordbox XML</button>
                <button onClick={() => void chooseExportDestination()} title={exportDestination || 'Selecionar pasta do pendrive'} className="h-8 px-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-200 text-xs font-medium border border-zinc-700">Destino…</button>
                <button onClick={() => void exportSet('usb_folder')} className="h-8 px-3 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-200 text-xs font-medium border border-zinc-700">Pasta Pendrive</button>
              </section>
            </>
          ) : (
            <div className="h-96 rounded-xl border border-dashed border-zinc-800 flex items-center justify-center text-zinc-500">
              Selecione ritmos e gere seu set inteligente.
            </div>
          )}
        </main>
      </div>
      <AudioTransitionDock
        gatewayUrl={gatewayUrl}
        tracks={tracks.map((item) => item.track)}
        request={playRequest}
        onActiveChange={setPlayingId}
      />
      {pendingExport ? (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4">
          <section role="dialog" aria-modal="true" aria-labelledby="usb-sync-title" className="w-full max-w-lg rounded-xl border border-zinc-700 bg-zinc-900 p-5 shadow-2xl">
            <h2 id="usb-sync-title" className="text-lg font-semibold">Confirmar sincronização do pendrive</h2>
            <p className="mt-2 text-sm text-zinc-300">{pendingExport.newCount} faixas novas • {pendingExport.changedCount} modificadas • {pendingExport.unchangedCount} já existentes (ignoradas).</p>
            <p className="mt-1 text-xs text-zinc-400">Estimativa: {pendingExport.estimatedSeconds}s • Destino: {pendingExport.folder}</p>
            <label className="mt-4 flex items-start gap-2 text-sm text-amber-200">
              <input type="checkbox" checked={removeStale} onChange={(event) => setRemoveStale(event.target.checked)} className="mt-1 accent-amber-500" />
              Enviar à Lixeira {pendingExport.staleCount} faixa(s) que não fazem mais parte deste set
            </label>
            <div className="mt-5 flex justify-end gap-2">
              <button type="button" onClick={() => setPendingExport(null)} className="rounded-lg border border-zinc-700 px-3 py-2 text-sm text-zinc-300 hover:bg-zinc-800">Cancelar</button>
              <button type="button" onClick={() => void confirmExport()} className="rounded-lg bg-emerald-500 px-3 py-2 text-sm font-semibold text-zinc-950 hover:bg-emerald-400">Confirmar cópia</button>
            </div>
          </section>
        </div>
      ) : null}
      {operationMessage ? (
        <div role="status" className="fixed bottom-28 right-4 z-40 max-w-md rounded-lg border border-emerald-500/30 bg-zinc-900 px-4 py-3 text-sm text-emerald-300 shadow-xl">
          {operationMessage}
          <button type="button" onClick={() => setOperationMessage('')} className="ml-3 text-zinc-400" aria-label="Fechar mensagem"><X className="inline h-4 w-4" /></button>
        </div>
      ) : null}
    </div>
  );
}
