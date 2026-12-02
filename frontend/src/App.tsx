import { useState, useEffect } from 'react';
import { Disc3 } from 'lucide-react';
import type { DownloadJob } from './types';
import { DownloadPanel } from './components/DownloadPanel';
import { AiStudioPanel } from './components/AiStudioPanel';
import { LibraryPanel } from './components/LibraryPanel';
import { SetGeneratorView } from './components/set-generator/SetGeneratorView';

// No app local o front e a API ficam na MESMA origem (http://127.0.0.1:<porta>).
// Em desenvolvimento (npm run dev, porta 5173) defina VITE_API_BASE=http://127.0.0.1:8765
const API_BASE: string = import.meta.env.VITE_API_BASE ?? window.location.origin;
const GATEWAY_URL = API_BASE;
const WS_URL = `${API_BASE.replace(/^http/, 'ws')}/ws`;

const isFinished = (job?: DownloadJob) => job?.status === 'completed' || job?.status === 'error';

/** Mescla uma atualização do WebSocket sem deixar a barra regredir. */
function mergeJob(prev: DownloadJob | undefined, incoming: DownloadJob): DownloadJob {
  if (!prev) return incoming;
  // Mensagem atrasada de um job que já terminou: ignora
  if (isFinished(prev) && !isFinished(incoming)) return prev;

  const progress =
    incoming.status === 'completed'
      ? 100
      : Math.max(prev.progress ?? 0, incoming.progress ?? 0);

  return { ...prev, ...incoming, progress };
}

export default function App() {
  const [activeTab, setActiveTab] = useState<'download' | 'library' | 'generator' | 'ai'>('download');
  const [downloads, setDownloads] = useState<Record<string, DownloadJob>>({});
  const [libraryTotal, setLibraryTotal] = useState(0);
  const [libraryRefreshKey, setLibraryRefreshKey] = useState(0);
  const [generatorInitialGenre, setGeneratorInitialGenre] = useState<string | undefined>();

  const refreshLibraryTotal = async () => {
    try {
      const res = await fetch(`${GATEWAY_URL}/api/library/stats`);
      const data = await res.json();
      if (res.ok && typeof data.total === 'number') setLibraryTotal(data.total);
    } catch {
      // servidor local fora do ar: mantém o último valor
    }
  };

  /** Quando um download termina, atualiza a contagem e a lista da biblioteca (o app já indexou o arquivo). */
  const onDownloadCompleted = async () => {
    await refreshLibraryTotal();
    setLibraryRefreshKey((key) => key + 1);
  };

  useEffect(() => {
    let ws: WebSocket | null = null;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let disposed = false;
    let attempt = 0;

    const connectWs = () => {
      if (disposed) return;
      ws = new WebSocket(WS_URL);

      ws.onopen = () => {
        attempt = 0;
      };

      ws.onmessage = (event) => {
        try {
          const data: DownloadJob = JSON.parse(event.data);
          if (!data.job_id) return;
          setDownloads((prev) => ({
            ...prev,
            [data.job_id]: mergeJob(prev[data.job_id], data),
          }));
          if (data.status === 'completed') void onDownloadCompleted();
        } catch (err) {
          console.error('Erro WS:', err);
        }
      };

      ws.onclose = () => {
        if (disposed) return;
        // Espera crescente entre tentativas: 3s, 6s, 12s, até 15s
        const delay = Math.min(15000, 3000 * 2 ** attempt);
        attempt += 1;
        retryTimer = setTimeout(connectWs, delay);
      };
    };

    connectWs();
    void refreshLibraryTotal();

    return () => {
      disposed = true;
      if (retryTimer) clearTimeout(retryTimer);
      ws?.close();
    };
  }, []);

  return (
    <div className="min-h-screen flex flex-col bg-zinc-950 text-zinc-100">
      <header className="border-b border-zinc-800 bg-zinc-900/70 sticky top-0 z-20 max-w-full overflow-x-hidden">
        <div className="max-w-[1600px] mx-auto px-4 lg:px-6 min-h-16 py-2 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            <Disc3 className="w-6 h-6 text-emerald-400" />
            <div>
              <h1 className="font-semibold text-base">App Music DJ</h1>
              <p className="text-xs text-zinc-400">Batch Audio Downloader • Rekordbox & djay</p>
            </div>
          </div>

          <nav className="flex shrink-0 whitespace-nowrap bg-zinc-950 p-1 rounded-lg border border-zinc-800 max-w-full overflow-x-auto">
            <button
              type="button"
              onClick={() => setActiveTab('download')}
              className={`shrink-0 whitespace-nowrap px-4 py-1.5 rounded-md text-sm font-medium transition ${
                activeTab === 'download' ? 'bg-emerald-500 text-zinc-950' : 'text-zinc-400 hover:text-zinc-100'
              }`}
            >
              Baixar MP3 (Link)
            </button>
            <button
              type="button"
              onClick={() => setActiveTab('library')}
              className={`shrink-0 whitespace-nowrap px-4 py-1.5 rounded-md text-sm font-medium transition flex items-center gap-2 ${
                activeTab === 'library' ? 'bg-emerald-500 text-zinc-950' : 'text-zinc-400 hover:text-zinc-100'
              }`}
            >
              <span>Biblioteca DJ</span>
              <span className="text-xs px-1.5 py-0.5 rounded-full bg-zinc-800 text-zinc-300">
                {libraryTotal.toLocaleString('pt-BR')}
              </span>
            </button>
            <button
              type="button"
              onClick={() => setActiveTab('generator')}
              className={`shrink-0 whitespace-nowrap px-4 py-1.5 rounded-md text-sm font-medium transition ${
                activeTab === 'generator' ? 'bg-emerald-500 text-zinc-950' : 'text-zinc-400 hover:text-zinc-100'
              }`}
            >
              Gerador de Set
            </button>
            <button
              type="button"
              onClick={() => setActiveTab('ai')}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-colors whitespace-nowrap ${
                activeTab === 'ai'
                  ? 'bg-emerald-500 text-zinc-950 font-semibold'
                  : 'text-zinc-300 hover:text-white hover:bg-zinc-800'
              }`}
            >
              IA Copilot
            </button>
          </nav>
        </div>
      </header>

      <main className="flex-1 max-w-[1600px] w-full mx-auto px-6 py-5">
        {activeTab === 'download' ? (
          <DownloadPanel gatewayUrl={GATEWAY_URL} downloads={downloads} setDownloads={setDownloads} />
        ) : activeTab === 'library' ? (
          <LibraryPanel
            gatewayUrl={GATEWAY_URL}
            refreshKey={libraryRefreshKey}
            onLibraryChanged={refreshLibraryTotal}
            onGenerateSet={(genre) => {
              setGeneratorInitialGenre(genre);
              setActiveTab('generator');
            }}
          />
        ) : activeTab === 'ai' ? (
          <AiStudioPanel />
        ) : (
          <SetGeneratorView
            gatewayUrl={GATEWAY_URL}
            wsUrl={WS_URL}
            initialGenre={generatorInitialGenre}
          />
        )}
      </main>
    </div>
  );
}
