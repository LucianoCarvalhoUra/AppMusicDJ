export interface OnlineTrack {
  id: string;
  source_id: string;
  title: string;
  artist: string;
  album: string;
  genre: string;
  duration: string;
  bitrate: number;
  source: string;
  download_url: string;
  license?: string;
}

export interface LocalTrack {
  id: string;
  title: string;
  artist: string;
  album: string;
  genre: string;
  bpm?: number;
  storage_type: 'local' | 'gdrive' | 'dropbox' | 'icloud';
  file_path: string;
  analyzed_at?: string | null;
}

export type DownloadStatus = 'queued' | 'downloading' | 'converting' | 'completed' | 'error';

export interface DownloadJob {
  job_id: string;
  track_label: string;
  status: DownloadStatus;
  progress: number;
  message: string;
  detail?: string;
  file_path?: string;
}