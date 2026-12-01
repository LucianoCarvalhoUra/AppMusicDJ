import { useCallback, useEffect, useRef, useState } from 'react';
import { AudioLines, Pause, Play, SkipBack, SkipForward, X } from 'lucide-react';

export interface AudioCue {
  slot: number;
  label: string;
  position_ms: number;
  color: string;
}

export interface AudioTrack {
  id: string;
  title: string;
  artist: string;
  bpm?: number;
  duration_sec: number;
  waveform?: number[][] | null;
  cues?: AudioCue[];
}

export interface AudioPlayRequest {
  track: AudioTrack;
  requestId: number;
  seekMs?: number;
  action?: 'play' | 'pause';
}

interface Props {
  gatewayUrl: string;
  tracks: AudioTrack[];
  request: AudioPlayRequest | null;
  onActiveChange: (trackId: string) => void;
}

interface Deck {
  source: AudioBufferSourceNode;
  gain: GainNode;
  filter: BiquadFilterNode;
  track: AudioTrack;
  offset: number;
  startedAt: number;
}

function formatTime(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds));
  return `${Math.floor(safe / 60)}:${String(safe % 60).padStart(2, '0')}`;
}

export function AudioTransitionDock({ gatewayUrl, tracks, request, onActiveChange }: Props) {
  const contextRef = useRef<AudioContext | null>(null);
  const decksRef = useRef<Deck[]>([]);
  const cacheRef = useRef(new Map<string, AudioBuffer>());
  const currentRef = useRef<AudioTrack | null>(null);
  const offsetRef = useRef(0);
  const startedAtRef = useRef(0);
  const [activeTrack, setActiveTrack] = useState<AudioTrack | null>(null);
  const [playing, setPlaying] = useState(false);
  const [position, setPosition] = useState(0);
  const [status, setStatus] = useState('');
  const [bassEq, setBassEq] = useState(true);

  const getContext = useCallback(async () => {
    if (!contextRef.current) contextRef.current = new AudioContext();
    if (contextRef.current.state === 'suspended') await contextRef.current.resume();
    return contextRef.current;
  }, []);

  const loadBuffer = useCallback(async (track: AudioTrack, context: AudioContext) => {
    const cached = cacheRef.current.get(track.id);
    if (cached) return cached;
    const response = await fetch(`${gatewayUrl}/api/library/stream/${encodeURIComponent(track.id)}`);
    if (!response.ok) throw new Error('Não foi possível carregar o áudio da faixa.');
    const buffer = await context.decodeAudioData(await response.arrayBuffer());
    cacheRef.current.set(track.id, buffer);
    while (cacheRef.current.size > 4) {
      const firstKey = cacheRef.current.keys().next().value;
      if (firstKey) cacheRef.current.delete(firstKey);
      else break;
    }
    return buffer;
  }, [gatewayUrl]);

  const stopDecks = useCallback(() => {
    for (const deck of decksRef.current) {
      deck.source.onended = null;
      try {
        deck.source.stop();
      } catch {
        // A source já pode ter terminado entre eventos.
      }
    }
    decksRef.current = [];
  }, []);

  const createDeck = useCallback((
    context: AudioContext, buffer: AudioBuffer, track: AudioTrack, offset: number, gainValue = 1,
  ): Deck => {
    const source = context.createBufferSource();
    const gain = context.createGain();
    const filter = context.createBiquadFilter();
    source.buffer = buffer;
    filter.type = 'lowshelf';
    filter.frequency.value = 200;
    filter.gain.value = 0;
    gain.gain.value = gainValue;
    source.connect(filter).connect(gain).connect(context.destination);
    return { source, gain, filter, track, offset, startedAt: context.currentTime };
  }, []);

  const playTrack = useCallback(async (track: AudioTrack, offset = 0) => {
    setStatus('Carregando pré-escuta…');
    try {
      const context = await getContext();
      const buffer = await loadBuffer(track, context);
      stopDecks();
      const safeOffset = Math.min(Math.max(0, offset), Math.max(0, buffer.duration - 0.1));
      const deck = createDeck(context, buffer, track, safeOffset);
      deck.source.onended = () => {
        if (currentRef.current?.id === track.id) {
          setPlaying(false);
          onActiveChange('');
        }
      };
      deck.source.start(0, safeOffset);
      decksRef.current = [deck];
      currentRef.current = track;
      offsetRef.current = safeOffset;
      startedAtRef.current = context.currentTime;
      setActiveTrack(track);
      setPosition(safeOffset);
      setPlaying(true);
      setStatus('');
      onActiveChange(track.id);
    } catch (error) {
      setStatus(error instanceof Error ? error.message : 'Falha ao iniciar a pré-escuta.');
      setPlaying(false);
      onActiveChange('');
    }
  }, [createDeck, getContext, loadBuffer, onActiveChange, stopDecks]);

  useEffect(() => {
    if (!request) return;
    if (request.action === 'pause' && currentRef.current?.id === request.track.id) {
      const context = contextRef.current;
      if (context) offsetRef.current += context.currentTime - startedAtRef.current;
      stopDecks();
      setPlaying(false);
      onActiveChange('');
      return;
    }
    void playTrack(request.track, (request.seekMs || 0) / 1000);
  }, [request?.requestId, playTrack, onActiveChange, stopDecks]);

  useEffect(() => {
    if (!playing) return;
    const timer = window.setInterval(() => {
      const context = contextRef.current;
      if (context) setPosition(offsetRef.current + context.currentTime - startedAtRef.current);
    }, 100);
    return () => window.clearInterval(timer);
  }, [playing]);

  useEffect(() => {
    const handleCueKey = (event: KeyboardEvent) => {
      if (event.key < '1' || event.key > '4' || event.altKey || event.ctrlKey || event.metaKey) return;
      const target = event.target as HTMLElement | null;
      if (target?.closest('input,textarea,select,[contenteditable="true"]')) return;
      const cue = activeTrack?.cues?.find((item) => item.slot === Number(event.key));
      if (activeTrack && cue) {
        event.preventDefault();
        void playTrack(activeTrack, cue.position_ms / 1000);
      }
    };
    document.addEventListener('keydown', handleCueKey);
    return () => document.removeEventListener('keydown', handleCueKey);
  }, [activeTrack, playTrack]);

  useEffect(() => () => {
    stopDecks();
    void contextRef.current?.close();
  }, [stopDecks]);

  const togglePlay = async () => {
    if (!activeTrack) return;
    if (playing) {
      const context = contextRef.current;
      if (context) offsetRef.current += context.currentTime - startedAtRef.current;
      stopDecks();
      setPlaying(false);
      onActiveChange('');
      return;
    }
    await playTrack(activeTrack, position);
  };

  const seek = (seconds: number) => {
    if (activeTrack) void playTrack(activeTrack, seconds);
  };

  const jumpBeats = (beats: number) => {
    if (!activeTrack) return;
    const currentPosition = playing && contextRef.current
      ? offsetRef.current + contextRef.current.currentTime - startedAtRef.current
      : position;
    seek(currentPosition + beats * 60 / Math.max(activeTrack.bpm || 120, 1));
  };

  const testTransition = async () => {
    if (!activeTrack) return;
    const currentIndex = tracks.findIndex((track) => track.id === activeTrack.id);
    const nextTrack = currentIndex >= 0 ? tracks[currentIndex + 1] : undefined;
    if (!nextTrack) {
      setStatus('Adicione uma próxima faixa ao set para testar a transição.');
      return;
    }
    setStatus('Preparando a transição de 8 segundos…');
    try {
      const context = await getContext();
      const [outBuffer, inBuffer] = await Promise.all([
        loadBuffer(activeTrack, context), loadBuffer(nextTrack, context),
      ]);
      stopDecks();
      const outro = activeTrack.cues?.find((cue) => cue.label.toLowerCase() === 'outro');
      const intro = nextTrack.cues?.find((cue) => cue.label.toLowerCase() === 'intro');
      const outOffset = Math.min(
        outro ? outro.position_ms / 1000 : Math.max(0, outBuffer.duration - 16),
        Math.max(0, outBuffer.duration - 8),
      );
      const inOffset = Math.min((intro?.position_ms || 0) / 1000, Math.max(0, inBuffer.duration - 0.1));
      const start = context.currentTime + 0.05;
      const outgoing = createDeck(context, outBuffer, activeTrack, outOffset, 1);
      const incoming = createDeck(context, inBuffer, nextTrack, inOffset, 0);
      incoming.source.onended = () => {
        if (currentRef.current?.id === nextTrack.id) {
          setPlaying(false);
          onActiveChange('');
        }
      };
      outgoing.gain.gain.setValueAtTime(1, start);
      outgoing.gain.gain.linearRampToValueAtTime(0, start + 8);
      incoming.gain.gain.setValueAtTime(0, start);
      incoming.gain.gain.linearRampToValueAtTime(1, start + 8);
      if (bassEq) outgoing.filter.gain.setValueAtTime(-7, start);
      outgoing.source.start(start, outOffset);
      incoming.source.start(start, inOffset);
      outgoing.source.stop(start + 8.05);
      decksRef.current = [outgoing, incoming];
      currentRef.current = nextTrack;
      offsetRef.current = inOffset;
      startedAtRef.current = start;
      setActiveTrack(nextTrack);
      setPosition(inOffset);
      setPlaying(true);
      setStatus('');
      onActiveChange(nextTrack.id);
      window.setTimeout(() => {
        if (currentRef.current?.id === nextTrack.id) decksRef.current = [incoming];
      }, 8100);
    } catch (error) {
      setStatus(error instanceof Error ? error.message : 'Falha ao testar a transição.');
    }
  };

  if (!activeTrack || !playing) {
    return status ? <p role="status" className="text-xs text-amber-300">{status}</p> : null;
  }

  const waveform = activeTrack.waveform || [];
  const progress = activeTrack.duration_sec > 0 ? Math.min(100, position / activeTrack.duration_sec * 100) : 0;

  return (
    <section className="fixed bottom-3 left-1/2 z-40 w-[min(900px,calc(100vw-24px))] -translate-x-1/2 rounded-xl border border-zinc-700 bg-zinc-900/95 p-3 shadow-2xl shadow-black/60 backdrop-blur-md">
      <div className="flex items-center gap-3">
        <AudioLines className="h-5 w-5 shrink-0 text-emerald-400" />
        <div className="min-w-0 w-44 shrink-0">
          <div className="truncate text-sm font-medium text-zinc-100" title={activeTrack.title}>{activeTrack.title}</div>
          <div className="truncate text-xs text-zinc-400">{activeTrack.artist}</div>
        </div>
        <div className="relative flex h-10 min-w-0 flex-1 items-end gap-px overflow-hidden rounded bg-zinc-950 px-1">
          {waveform.slice(0, 120).map((bin, index) => {
            const height = Math.max(8, Math.max(...bin) * 100);
            return (
              <button
                type="button"
                key={index}
                aria-label={`Buscar em ${Math.round(activeTrack.duration_sec * index / Math.max(waveform.length, 1))} segundos`}
                onClick={() => seek(activeTrack.duration_sec * index / Math.max(waveform.length, 1))}
                className="relative z-10 min-w-[2px] flex-1 rounded-t-sm"
                style={{
                  height: `${height}%`,
                  background: `linear-gradient(to top,#EF4444 ${Math.round((bin[0] || 0) * 100)}%,#10B981 ${Math.round((bin[1] || 0) * 100)}%,#38BDF8 100%)`,
                  opacity: index / Math.max(waveform.length, 1) * 100 <= progress ? 1 : 0.55,
                }}
              />
            );
          })}
          {activeTrack.cues?.map((cue) => (
            <span
              key={cue.slot}
              className="absolute top-0 z-20 h-full w-px"
              title={`${cue.label} (${cue.slot})`}
              style={{
                left: `${Math.min(100, cue.position_ms / Math.max(1, activeTrack.duration_sec * 1000) * 100)}%`,
                backgroundColor: cue.color,
              }}
            />
          ))}
        </div>
        <span className="w-20 shrink-0 text-right font-mono text-xs tabular-nums text-zinc-400">
          {formatTime(position)} / -{formatTime(activeTrack.duration_sec - position)}
        </span>
      </div>
      <div className="mt-2 flex flex-wrap items-center justify-center gap-1">
        <button type="button" onClick={() => jumpBeats(-32)} className="rounded px-2 py-1 text-[11px] text-zinc-400 hover:bg-zinc-800" title="-32 batidas">-32</button>
        <button type="button" onClick={() => jumpBeats(-16)} className="rounded px-2 py-1 text-[11px] text-zinc-400 hover:bg-zinc-800" title="-16 batidas"><SkipBack className="h-3.5 w-3.5" /></button>
        <button type="button" onClick={() => void togglePlay()} className="rounded-md bg-emerald-500 px-2.5 py-1 text-zinc-950" aria-label={playing ? 'Pausar' : 'Reproduzir'}>
          {playing ? <Pause className="h-4 w-4" /> : <Play className="h-4 w-4" />}
        </button>
        <button type="button" onClick={() => jumpBeats(16)} className="rounded px-2 py-1 text-[11px] text-zinc-400 hover:bg-zinc-800" title="+16 batidas"><SkipForward className="h-3.5 w-3.5" /></button>
        <button type="button" onClick={() => jumpBeats(32)} className="rounded px-2 py-1 text-[11px] text-zinc-400 hover:bg-zinc-800" title="+32 batidas">+32</button>
        {activeTrack.cues?.map((cue) => (
          <button key={cue.slot} type="button" onClick={() => seek(cue.position_ms / 1000)} className="rounded border border-zinc-700 px-2 py-1 text-[11px] text-zinc-300 hover:bg-zinc-800" title={cue.label}>
            {cue.slot} {cue.label}
          </button>
        ))}
        <label className="ml-1 inline-flex items-center gap-1 text-[11px] text-zinc-400">
          <input type="checkbox" checked={bassEq} onChange={(event) => setBassEq(event.target.checked)} />
          EQ graves
        </label>
        <button type="button" onClick={() => void testTransition()} className="rounded bg-cyan-500/15 px-2 py-1 text-[11px] font-medium text-cyan-300 hover:bg-cyan-500/25">
          Testar transição (8s)
        </button>
        <button type="button" onClick={() => { stopDecks(); currentRef.current = null; setActiveTrack(null); setPlaying(false); setPosition(0); onActiveChange(''); }} className="ml-auto rounded p-1 text-zinc-500 hover:bg-zinc-800 hover:text-zinc-200" aria-label="Fechar player">
          <X className="h-4 w-4" />
        </button>
      </div>
      {status ? <p role="status" className="mt-1 text-center text-xs text-amber-300">{status}</p> : null}
    </section>
  );
}
