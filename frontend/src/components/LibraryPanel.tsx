import React from 'react';
import { HardDrive, Cloud, CheckCircle2, GripVertical, FolderOpen, Search } from 'lucide-react';
import type { LocalTrack } from '../types';

interface Props {
  tracks: LocalTrack[];
  storageFilter: string;
  setStorageFilter: (source: string) => void;
  onSearch: (term: string, source: string) => void;
}

export function LibraryPanel({ tracks, storageFilter, setStorageFilter, onSearch }: Props) {
  const handleDragStart = (e: React.DragEvent, track: LocalTrack) => {
    const fileUri = `file:///${track.file_path.replace(/\\/g, '/')}`;
    e.dataTransfer.setData('text/uri-list', fileUri);
    e.dataTransfer.setData('text/plain', track.file_path);
    e.dataTransfer.setData('DownloadURL', `audio/mpeg:${track.artist} - ${track.title}.mp3:${fileUri}`);
    e.dataTransfer.effectAllowed = 'copy';
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4 bg-zinc-900/50 border border-zinc-800 rounded-xl p-4">
        <div className="flex items-center gap-2 flex-1 min-w-[240px]">
          <Search className="w-4 h-4 text-zinc-500" />
          <input
            type="text"
            placeholder="Filtrar músicas baixadas, Drive, Dropbox ou iCloud..."
            onChange={(e) => onSearch(e.target.value, storageFilter)}
            className="w-full bg-transparent text-sm focus:outline-none"
          />
        </div>

        <div className="flex items-center gap-1.5 text-xs">
          {['all', 'local', 'gdrive', 'dropbox', 'icloud'].map((src) => (
            <button
              key={src}
              type="button"
              onClick={() => {
                setStorageFilter(src);
                onSearch('', src);
              }}
              className={`px-3 py-1.5 rounded-lg border transition uppercase ${
                storageFilter === src
                  ? 'bg-zinc-800 border-zinc-700 text-zinc-100'
                  : 'border-transparent text-zinc-400 hover:text-zinc-200'
              }`}
            >
              {src === 'all' ? 'Todos' : src}
            </button>
          ))}
        </div>
      </div>

      <div className="space-y-2">
        {tracks.length === 0 ? (
          <div className="text-center py-16 border border-dashed border-zinc-800 rounded-xl text-zinc-500 text-sm">
            Nenhuma faixa indexada ainda.
          </div>
        ) : (
          tracks.map((track) => (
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
                    <span className="font-medium text-sm truncate">{track.title}</span>
                    <span className="text-[11px] px-2 py-0.5 rounded bg-zinc-800 text-zinc-400 flex items-center gap-1">
                      {track.storage_type === 'local' ? (
                        <HardDrive className="w-3 h-3" />
                      ) : (
                        <Cloud className="w-3 h-3 text-sky-400" />
                      )}
                      {track.storage_type.toUpperCase()}
                    </span>
                  </div>
                  <p className="text-xs text-zinc-400 truncate mt-0.5">
                    {track.artist} • {track.album} • {track.genre}
                  </p>
                </div>
              </div>

              <div className="flex items-center gap-2 shrink-0">
                <span className="text-xs text-emerald-400 flex items-center gap-1">
                  <CheckCircle2 className="w-3.5 h-3.5" /> Pronto
                </span>
                <button
                  type="button"
                  title="Copiar caminho"
                  onClick={() => navigator.clipboard.writeText(track.file_path)}
                  className="p-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-300"
                >
                  <FolderOpen className="w-4 h-4" />
                </button>
              </div>
            </div>
          ))
        )}
      </div>
    </div>
  );
}