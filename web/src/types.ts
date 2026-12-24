export interface HealthResponse {
  status: string;
  yt_dlp_version: string;
  uptime_seconds: number;
  max_file_size_mb: number;
  file_ttl_minutes: number;
  deno_available: boolean;
  ffmpeg_available: boolean;
  active_jobs: number;
  queued_jobs: number;
  stored_files: number;
}

export interface QualityOption {
  id: string;
  mode: "video" | "audio" | "mp3";
  label: string;
  resolution: string | null;
  height: number | null;
  fps: number | null;
  container: string;
  vcodec: string | null;
  acodec: string | null;
  estimated_size_bytes: number | null;
  exceeds_limit: boolean;
}

export interface InfoResponse {
  url: string;
  title: string;
  thumbnail: string | null;
  duration: number | null;
  uploader: string | null;
  extractor: string | null;
  max_file_size_bytes: number;
  max_file_size_mb: number;
  qualities: QualityOption[];
  audio_options: QualityOption[];
}

export type JobState =
  | "queued"
  | "fetching"
  | "downloading"
  | "joining"
  | "converting"
  | "done"
  | "failed"
  | "expired";

export interface CreateJobResponse {
  job_id: string;
  state: JobState;
  queue_position: number;
  mode: "video" | "audio" | "mp3";
  height: number | null;
  max_file_size_mb: number;
  file_ttl_minutes: number;
}

export interface JobStatus {
  id: string;
  state: JobState;
  progress: number;
  downloaded_bytes: number;
  total_bytes: number | null;
  speed_bps: number | null;
  eta_seconds: number | null;
  mode: "video" | "audio" | "mp3";
  height: number | null;
  title: string | null;
  filename: string | null;
  size_bytes: number | null;
  container: string | null;
  queue_position: number | null;
  error: string | null;
  error_code: string | null;
  created_at: number;
  started_at: number | null;
  finished_at: number | null;
  expires_at: number | null;
}

export class ApiError extends Error {
  status: number;
  code: string;

  constructor(message: string, status: number, code: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}
