import { useState, useEffect } from 'react';
import { Disc3 } from 'lucide-react';
import type { DownloadJob } from './types';
import { DownloadPanel } from './components/DownloadPanel';
import { LibraryPanel } from './components/LibraryPanel';

const GATEWAY_URL = import.meta.env.VITE_GATEWAY_URL || 'http://localhost:3000';
const WS_URL = import.meta.env.VITE_WS_URL || 'ws://localhost:3000/ws';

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
  const [activeTab, setActiveTab] = useState<'download' | 'library'>('download');
  const [downloads, setDownloads] = useState<Record<string, DownloadJob>>({});
  const [libraryTotal, setLibraryTotal] = useState(0);
  const [libraryRefreshKey, setLibraryRefreshKey] = useState(0);

  const refreshLibraryTotal = async () => {
    try {
      const res = await fetch(`${GATEWAY_URL}/api/library/stats`);
      const data = await res.json();
      if (res.ok && typeof data.total === 'number') setLibraryTotal(data.total);
    } catch {
      // gateway ou ms-storage fora do ar: mantém o último valor
    }
  };

  /** Quando um download termina, indexa o arquivo (ou a pasta do mix) e atualiza a biblioteca. */
  const indexDownloaded = async (filePath?: string) => {
    if (!filePath) return;
    try {
      await fetch(`${GATEWAY_URL}/api/library/index-path`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: filePath }),
      });
    } catch {
      // se falhar, o "Atualizar biblioteca" resolve depois
    }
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
          if (data.status === 'completed') void indexDownloaded(data.file_path);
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
      <header className="border-b border-zinc-800 bg-zinc-900/70 sticky top-0 z-20">
        <div className="max-w-6xl mx-auto px-6 h-16 flex items-center justify-between">
          <div className="flex items-center gap-3">
            <Disc3 className="w-6 h-6 text-emerald-400" />
            <div>
              <h1 className="font-semibold text-base">DJ Crate Manager</h1>
              <p className="text-xs text-zinc-400">Batch Audio Downloader • Rekordbox & djay</p>
            </div>
          </div>

          <nav className="flex bg-zinc-950 p-1 rounded-lg border border-zinc-800">
            <button
              type="button"
              onClick={() => setActiveTab('download')}
              className={`px-4 py-1.5 rounded-md text-sm font-medium transition ${
                activeTab === 'download' ? 'bg-emerald-500 text-zinc-950' : 'text-zinc-400 hover:text-zinc-100'
              }`}
            >
              Baixar MP3 (Link)
            </button>
            <button
              type="button"
              onClick={() => setActiveTab('library')}
              className={`px-4 py-1.5 rounded-md text-sm font-medium transition flex items-center gap-2 ${
                activeTab === 'library' ? 'bg-emerald-500 text-zinc-950' : 'text-zinc-400 hover:text-zinc-100'
              }`}
            >
              <span>Biblioteca DJ</span>
              <span className="text-xs px-1.5 py-0.5 rounded-full bg-zinc-800 text-zinc-300">
                {libraryTotal.toLocaleString('pt-BR')}
              </span>
            </button>
          </nav>
        </div>
      </header>

      <main className="flex-1 max-w-6xl w-full mx-auto px-6 py-8">
        {activeTab === 'download' ? (
          <DownloadPanel gatewayUrl={GATEWAY_URL} downloads={downloads} setDownloads={setDownloads} />
        ) : (
          <LibraryPanel
            gatewayUrl={GATEWAY_URL}
            refreshKey={libraryRefreshKey}
            onLibraryChanged={refreshLibraryTotal}
          />
        )}
      </main>
    </div>
  );
}