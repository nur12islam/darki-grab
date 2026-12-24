import {
  ApiError,
  type CreateJobResponse,
  type HealthResponse,
  type InfoResponse,
  type JobStatus,
} from "./types";

const RAW_BASE = (import.meta.env.VITE_API_URL as string | undefined) ?? "";
export const API_BASE_URL = RAW_BASE.trim().replace(/\/+$/, "");

function endpoint(path: string): string {
  return `${API_BASE_URL}${path}`;
}

async function parseError(res: Response): Promise<ApiError> {
  try {
    const data = await res.json();
    const detail = data?.detail;
    if (detail && typeof detail === "object") {
      return new ApiError(
        detail.message || `Request failed (${res.status})`,
        res.status,
        detail.error_code || "API_ERROR",
      );
    }
    if (typeof detail === "string") {
      return new ApiError(detail, res.status, "API_ERROR");
    }
  } catch {
    // Non-JSON response
  }
  return new ApiError(`Request failed (${res.status})`, res.status, "API_ERROR");
}

export async function fetchHealth(signal?: AbortSignal): Promise<HealthResponse> {
  const res = await fetch(endpoint("/api/health"), {
    method: "GET",
    signal,
  });
  if (!res.ok) {
    throw await parseError(res);
  }
  return res.json();
}

export async function fetchInfo(url: string, appKey: string): Promise<InfoResponse> {
  const res = await fetch(endpoint("/api/info"), {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-App-Key": appKey,
    },
    body: JSON.stringify({ url }),
  });
  if (!res.ok) {
    throw await parseError(res);
  }
  return res.json();
}

export async function createJob(
  url: string,
  qualityId: string,
  appKey: string,
): Promise<CreateJobResponse> {
  const res = await fetch(endpoint("/api/jobs"), {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-App-Key": appKey,
    },
    body: JSON.stringify({ url, quality_id: qualityId }),
  });
  if (!res.ok) {
    throw await parseError(res);
  }
  return res.json();
}

export async function fetchJob(jobId: string, signal?: AbortSignal): Promise<JobStatus> {
  const res = await fetch(endpoint(`/api/jobs/${encodeURIComponent(jobId)}`), {
    method: "GET",
    signal,
  });
  if (!res.ok) {
    throw await parseError(res);
  }
  return res.json();
}

export function jobFileUrl(jobId: string): string {
  return endpoint(`/api/jobs/${encodeURIComponent(jobId)}/file`);
}

export function formatBytes(bytes: number | null | undefined): string {
  if (!bytes || bytes <= 0) return "Size unknown";
  const units = ["B", "KB", "MB", "GB"];
  let value = bytes;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  return `${value >= 100 || idx === 0 ? value.toFixed(0) : value.toFixed(1)} ${units[idx]}`;
}

export function formatDuration(seconds: number | null | undefined): string {
  if (!seconds || seconds <= 0) return "—";
  const total = Math.floor(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) {
    return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }
  return `${m}:${String(s).padStart(2, "0")}`;
}

export function formatSpeed(bps: number | null | undefined): string {
  if (!bps || bps <= 0) return "";
  return `${formatBytes(bps)}/s`;
}

export function formatEta(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || seconds < 0) return "";
  if (seconds === 0) return "0s";
  if (seconds < 60) return `${seconds}s`;
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}m ${s}s`;
}
