import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowDownToLine,
  CheckCircle2,
  ClipboardPaste,
  Clock,
  Film,
  KeyRound,
  Loader2,
  Music2,
  RefreshCw,
  ShieldAlert,
  X,
} from "lucide-react";
import {
  API_BASE_URL,
  createJob,
  fetchHealth,
  fetchInfo,
  fetchJob,
  formatBytes,
  formatDuration,
  formatEta,
  formatSpeed,
  jobFileUrl,
} from "./api";
import {
  ApiError,
  type HealthResponse,
  type InfoResponse,
  type JobStatus,
  type QualityOption,
} from "./types";

const STORAGE_KEY = "darki_grab_app_key";

type ServerStatus = "checking" | "waking" | "online" | "offline";

export default function App() {
  const [appKey, setAppKey] = useState<string>(() => localStorage.getItem(STORAGE_KEY) || "");
  const [keyDraft, setKeyDraft] = useState<string>("");
  const [showKeyModal, setShowKeyModal] = useState<boolean>(false);

  const [serverStatus, setServerStatus] = useState<ServerStatus>("checking");
  const [wakeSeconds, setWakeSeconds] = useState<number>(0);
  const [health, setHealth] = useState<HealthResponse | null>(null);

  const [url, setUrl] = useState<string>("");
  const [loadingInfo, setLoadingInfo] = useState<boolean>(false);
  const [info, setInfo] = useState<InfoResponse | null>(null);
  const [activeTab, setActiveTab] = useState<"video" | "audio">("video");

  const [startingJobId, setStartingJobId] = useState<string | null>(null);
  const [job, setJob] = useState<JobStatus | null>(null);
  const [nowSec, setNowSec] = useState<number>(() => Math.floor(Date.now() / 1000));

  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [errorCode, setErrorCode] = useState<string | null>(null);

  const pollTimerRef = useRef<number | null>(null);

  const clearError = () => {
    setErrorMsg(null);
    setErrorCode(null);
  };

  const checkServer = useCallback(async (isInitial = false) => {
    if (isInitial) setServerStatus("checking");
    const wakeTimer = window.setTimeout(() => {
      setServerStatus("waking");
    }, 2500);

    try {
      const data = await fetchHealth();
      window.clearTimeout(wakeTimer);
      setHealth(data);
      setServerStatus("online");
      setWakeSeconds(0);
      return true;
    } catch {
      window.clearTimeout(wakeTimer);
      setServerStatus("waking");
      return false;
    }
  }, []);

  // Initial wake-up / health ping with retry while waking on Render free tier
  useEffect(() => {
    let cancelled = false;
    let attempts = 0;
    let retryId: number | null = null;

    const ping = async () => {
      const ok = await checkServer(attempts === 0);
      if (cancelled || ok) return;
      attempts += 1;
      if (attempts >= 18) {
        setServerStatus("offline");
        return;
      }
      retryId = window.setTimeout(ping, 4000);
    };

    ping();
    return () => {
      cancelled = true;
      if (retryId) window.clearTimeout(retryId);
    };
  }, [checkServer]);

  // Elapsed timer while waking up
  useEffect(() => {
    if (serverStatus !== "waking") return;
    const id = window.setInterval(() => {
      setWakeSeconds((s) => s + 1);
    }, 1000);
    return () => window.clearInterval(id);
  }, [serverStatus]);

  // Countdown timer for 15-minute file expiry
  useEffect(() => {
    if (!job || job.state !== "done" || !job.expires_at) return;
    const id = window.setInterval(() => {
      setNowSec(Math.floor(Date.now() / 1000));
    }, 1000);
    return () => window.clearInterval(id);
  }, [job]);

  // Poll active job status
  useEffect(() => {
    if (pollTimerRef.current) {
      window.clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
    if (!job) return;
    if (job.state === "done" || job.state === "failed" || job.state === "expired") {
      return;
    }

    let cancelled = false;
    const poll = async () => {
      try {
        const updated = await fetchJob(job.id);
        if (cancelled) return;
        setJob(updated);
      } catch (err) {
        if (cancelled) return;
        if (err instanceof ApiError && err.status === 404) {
          setJob((prev) =>
            prev
              ? {
                  ...prev,
                  state: "expired",
                  error: "This job is no longer available on the server.",
                }
              : null,
          );
          return;
        }
      }
      if (!cancelled) {
        pollTimerRef.current = window.setTimeout(poll, 1200);
      }
    };

    pollTimerRef.current = window.setTimeout(poll, 900);
    return () => {
      cancelled = true;
      if (pollTimerRef.current) {
        window.clearTimeout(pollTimerRef.current);
      }
    };
  }, [job?.id, job?.state]);

  const handleSaveKey = (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = keyDraft.trim();
    if (!trimmed) {
      localStorage.removeItem(STORAGE_KEY);
      setAppKey("");
    } else {
      localStorage.setItem(STORAGE_KEY, trimmed);
      setAppKey(trimmed);
    }
    setShowKeyModal(false);
    clearError();
  };

  const openKeyModal = () => {
    setKeyDraft(appKey);
    setShowKeyModal(true);
  };

  const handlePaste = async () => {
    clearError();
    if (!navigator.clipboard?.readText) {
      setErrorMsg("Clipboard access is not available in this browser. Long-press or press Ctrl+V to paste.");
      setErrorCode("CLIPBOARD");
      return;
    }
    try {
      const text = (await navigator.clipboard.readText()).trim();
      if (text) {
        setUrl(text);
      } else {
        setErrorMsg("Clipboard is empty.");
        setErrorCode("CLIPBOARD");
      }
    } catch {
      setErrorMsg("Clipboard permission denied. Paste manually into the link box.");
      setErrorCode("CLIPBOARD");
    }
  };

  const handleLookup = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    clearError();
    const trimmed = url.trim();
    if (!trimmed) {
      setErrorMsg("Paste a video link first.");
      setErrorCode("INVALID_URL");
      return;
    }
    if (!appKey) {
      openKeyModal();
      return;
    }

    setLoadingInfo(true);
    setInfo(null);
    setJob(null);
    try {
      const data = await fetchInfo(trimmed, appKey);
      setInfo(data);
      setActiveTab(data.qualities.length > 0 ? "video" : "audio");
      setServerStatus("online");
    } catch (err) {
      if (err instanceof ApiError) {
        setErrorMsg(err.message);
        setErrorCode(err.code);
        if (err.status === 401) {
          openKeyModal();
        }
      } else {
        setErrorMsg("Could not reach the server. It may still be waking up (~1 minute on free tier).");
        setErrorCode("NETWORK");
        checkServer(false);
      }
    } finally {
      setLoadingInfo(false);
    }
  };

  const handleGrab = async (option: QualityOption) => {
    if (!info) return;
    clearError();
    if (!appKey) {
      openKeyModal();
      return;
    }
    setStartingJobId(option.id);
    try {
      const created = await createJob(info.url, option.id, appKey);
      setJob({
        id: created.job_id,
        state: created.state,
        progress: 0,
        downloaded_bytes: 0,
        total_bytes: option.estimated_size_bytes,
        speed_bps: null,
        eta_seconds: null,
        mode: created.mode,
        height: created.height,
        title: info.title,
        filename: null,
        size_bytes: null,
        container: option.container,
        queue_position: created.queue_position,
        error: null,
        error_code: null,
        created_at: Date.now() / 1000,
        started_at: null,
        finished_at: null,
        expires_at: null,
      });
    } catch (err) {
      if (err instanceof ApiError) {
        setErrorMsg(err.message);
        setErrorCode(err.code);
        if (err.status === 401) openKeyModal();
      } else {
        setErrorMsg("Could not start download job. Please try again.");
        setErrorCode("NETWORK");
      }
    } finally {
      setStartingJobId(null);
    }
  };

  const jobIsBusy =
    job !== null &&
    (job.state === "queued" ||
      job.state === "fetching" ||
      job.state === "downloading" ||
      job.state === "joining" ||
      job.state === "converting");

  const remainingExpirySec =
    job?.state === "done" && job.expires_at
      ? Math.max(0, Math.floor(job.expires_at - nowSec))
      : null;

  const isBotCheckError = (code: string | null) => code === "BOT_CHECK";

  const statusLabel = (s: JobStatus) => {
    switch (s.state) {
      case "queued":
        return s.queue_position ? `Queued (#${s.queue_position})` : "Queued";
      case "fetching":
        return "Preparing download…";
      case "downloading":
        return "Downloading…";
      case "joining":
        return "Joining video & audio…";
      case "converting":
        return "Converting to MP3…";
      case "done":
        return "Ready to download";
      case "failed":
        return s.error_code === "BOT_CHECK" ? "YouTube bot check blocked server IP" : "Failed";
      case "expired":
        return "File expired (auto-deleted)";
    }
  };

  const maxSizeMb = info?.max_file_size_mb ?? health?.max_file_size_mb ?? 500;
  const visibleOptions = info
    ? activeTab === "video"
      ? info.qualities
      : info.audio_options
    : [];

  return (
    <div className="app-shell">
      <header className="topbar">
        <a href="/" className="brand" aria-label="DARKI Grab Home">
          <span className="brand-mark" aria-hidden="true">
            <ArrowDownToLine size={18} strokeWidth={2.3} />
          </span>
          <span className="brand-text">
            <span className="brand-name">DARKI Grab</span>
            <span className="brand-sub">Private cloud grabber</span>
          </span>
        </a>

        <div className="topbar-actions">
          <span className={`status-chip ${serverStatus}`} title={API_BASE_URL || "Same origin"}>
            <span className="status-dot" />
            {serverStatus === "online" && "Online"}
            {serverStatus === "checking" && "Checking"}
            {serverStatus === "waking" && "Waking"}
            {serverStatus === "offline" && "Offline"}
          </span>

          <button
            id="open-key-btn"
            type="button"
            className={`icon-btn ${appKey ? "configured" : ""}`}
            onClick={openKeyModal}
            aria-label="Configure App Key"
          >
            <KeyRound size={15} />
            <span>{appKey ? "Key set" : "App key"}</span>
          </button>
        </div>
      </header>

      <section className="hero">
        <h1>Grab highest quality video &amp; audio.</h1>
        <p>
          Remuxed to MP4 without re-encoding, original audio codecs kept intact, or MP3 on demand.
          Files stay on the server for 15 minutes and are automatically deleted.
        </p>
      </section>

      {serverStatus === "waking" && (
        <div className="banner waking" role="status" aria-live="polite">
          <Loader2 size={18} className="banner-icon spin" />
          <div className="banner-body">
            <span className="banner-title">Server is waking up (about 1 minute)</span>
            <span className="banner-desc">
              Free-tier cloud containers spin down when idle. Retrying automatically
              {wakeSeconds > 0 ? ` · ${wakeSeconds}s elapsed` : ""}.
            </span>
          </div>
        </div>
      )}

      {serverStatus === "offline" && (
        <div className="banner error" role="alert">
          <AlertTriangle size={18} className="banner-icon" />
          <div className="banner-body">
            <span className="banner-title">Cannot reach the API server</span>
            <span className="banner-desc">
              Check that <code className="mono">VITE_API_URL</code> is configured and the Render service is running.
            </span>
          </div>
          <button type="button" className="icon-btn" onClick={() => checkServer(true)}>
            <RefreshCw size={14} />
            <span>Retry</span>
          </button>
        </div>
      )}

      {errorMsg && (
        <div className="banner error" role="alert">
          {isBotCheckError(errorCode) ? (
            <ShieldAlert size={18} className="banner-icon" />
          ) : (
            <AlertTriangle size={18} className="banner-icon" />
          )}
          <div className="banner-body">
            <span className="banner-title">
              {isBotCheckError(errorCode) ? "YouTube bot check triggered" : "Could not complete request"}
            </span>
            <span className="banner-desc">{errorMsg}</span>
          </div>
          <button
            type="button"
            className="clear-inline-btn"
            onClick={clearError}
            aria-label="Dismiss error"
          >
            <X size={16} />
          </button>
        </div>
      )}

      <form className="deck" onSubmit={handleLookup}>
        <div className="url-row">
          <div className="url-input-wrap">
            <input
              id="media-url-input"
              className="url-input"
              type="url"
              inputMode="url"
              autoComplete="off"
              placeholder="Paste a video or audio link (https://…)"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
            />
            {url && (
              <button
                type="button"
                className="clear-inline-btn"
                onClick={() => setUrl("")}
                aria-label="Clear link"
              >
                <X size={16} />
              </button>
            )}
            <button id="paste-btn" type="button" className="paste-btn" onClick={handlePaste}>
              <ClipboardPaste size={15} />
              <span>Paste</span>
            </button>
          </div>

          <button
            id="fetch-info-btn"
            type="submit"
            className="primary-btn"
            disabled={loadingInfo}
          >
            {loadingInfo ? (
              <>
                <Loader2 size={17} className="spin" />
                <span>Inspecting…</span>
              </>
            ) : (
              <span>Check link</span>
            )}
          </button>
        </div>

        <div className="deck-meta">
          <span>Single links only · No playlists or live streams</span>
          <span className="mono">Max {maxSizeMb} MB · Auto-delete 15 min</span>
        </div>
      </form>

      {job && (
        <section className="job-panel" aria-live="polite">
          <div className="job-head">
            <div className="job-state-wrap">
              <div className={`job-state-label ${job.state}`}>
                {job.state === "done" && <CheckCircle2 size={18} />}
                {(job.state === "failed" || job.state === "expired") && (
                  job.error_code === "BOT_CHECK" ? <ShieldAlert size={18} /> : <AlertTriangle size={18} />
                )}
                {job.state === "queued" && <Clock size={18} />}
                {(job.state === "fetching" ||
                  job.state === "downloading" ||
                  job.state === "joining" ||
                  job.state === "converting") && <Loader2 size={18} className="spin" />}
                <span>{statusLabel(job)}</span>
              </div>
              <div className="job-filename">
                {job.filename || job.title || "Processing media…"}
              </div>
            </div>
            <div className="job-pct">
              {job.state === "queued"
                ? "—"
                : job.state === "done"
                  ? "100%"
                  : `${Math.round(job.progress)}%`}
            </div>
          </div>

          <div className="progress-track" role="progressbar" aria-valuenow={Math.round(job.progress)} aria-valuemin={0} aria-valuemax={100}>
            <div
              className={`progress-fill ${
                job.state === "done"
                  ? "done"
                  : job.state === "failed" || job.state === "expired"
                    ? "failed"
                    : job.state === "queued" || job.state === "fetching" || job.state === "joining" || job.state === "converting"
                      ? "indeterminate"
                      : ""
              }`}
              style={
                job.state === "downloading" || job.state === "done"
                  ? { width: `${job.state === "done" ? 100 : Math.max(4, job.progress)}%` }
                  : undefined
              }
            />
          </div>

          {job.state === "downloading" && (
            <div className="job-stats">
              <span>
                {formatBytes(job.downloaded_bytes)}
                {job.total_bytes ? ` / ${formatBytes(job.total_bytes)}` : ""}
              </span>
              {job.speed_bps ? <span>{formatSpeed(job.speed_bps)}</span> : null}
              {job.eta_seconds !== null && job.eta_seconds > 0 ? (
                <span>ETA {formatEta(job.eta_seconds)}</span>
              ) : null}
            </div>
          )}

          {job.state === "done" && (
            <>
              <div className="job-stats">
                {job.container && <span>{job.container}</span>}
                {job.size_bytes && <span>{formatBytes(job.size_bytes)}</span>}
                {remainingExpirySec !== null && (
                  <span>
                    Deletes in {formatDuration(remainingExpirySec)}
                  </span>
                )}
              </div>
              <div className="job-actions">
                <a
                  id="download-file-link"
                  className="download-link-btn"
                  href={jobFileUrl(job.id)}
                  download={job.filename || undefined}
                >
                  <ArrowDownToLine size={18} />
                  <span>Download file</span>
                </a>
                <button
                  type="button"
                  className="secondary-btn"
                  onClick={() => setJob(null)}
                >
                  Dismiss
                </button>
              </div>
            </>
          )}

          {(job.state === "failed" || job.state === "expired") && (
            <div className="banner error">
              {job.error_code === "BOT_CHECK" ? (
                <ShieldAlert size={18} className="banner-icon" />
              ) : (
                <AlertTriangle size={18} className="banner-icon" />
              )}
              <div className="banner-body">
                <span className="banner-title">
                  {job.error_code === "BOT_CHECK"
                    ? "YouTube bot check on server IP"
                    : job.state === "expired"
                      ? "Download link expired"
                      : "Job failed"}
                </span>
                <span className="banner-desc">{job.error || "Please try again."}</span>
              </div>
            </div>
          )}
        </section>
      )}

      {info && (
        <section className="preview-panel" aria-label="Media preview and quality options">
          <div className="media-head">
            <div className="thumb-box">
              {info.thumbnail ? (
                <img src={info.thumbnail} alt={info.title} loading="lazy" />
              ) : (
                <div className="thumb-placeholder">
                  <Film size={28} />
                </div>
              )}
              {info.duration ? (
                <span className="duration-tag">{formatDuration(info.duration)}</span>
              ) : null}
            </div>

            <div className="media-meta">
              <h2 className="media-title">{info.title}</h2>
              <div className="media-sub">
                {info.uploader && <span>{info.uploader}</span>}
                {info.extractor && <span className="source-tag">{info.extractor}</span>}
              </div>
            </div>
          </div>

          <div className="tabs" role="tablist" aria-label="Output format">
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "video"}
              className={`tab-btn ${activeTab === "video" ? "active" : ""}`}
              onClick={() => setActiveTab("video")}
            >
              <Film size={15} />
              <span>Video ({info.qualities.length})</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "audio"}
              className={`tab-btn ${activeTab === "audio" ? "active" : ""}`}
              onClick={() => setActiveTab("audio")}
            >
              <Music2 size={15} />
              <span>Audio ({info.audio_options.length})</span>
            </button>
          </div>

          <div className="quality-list" role="tabpanel">
            {visibleOptions.length === 0 ? (
              <div className="deck-meta">No formats available in this category.</div>
            ) : (
              visibleOptions.map((opt) => {
                const isBest = opt.id === "video:best";
                const busy = startingJobId === opt.id;
                return (
                  <div
                    key={opt.id}
                    className={`quality-row ${opt.exceeds_limit ? "over-limit" : ""}`}
                  >
                    <div className="q-info">
                      <div className="q-label">
                        <span>{opt.label}</span>
                        {isBest && <span className="q-tag best">Best</span>}
                        {opt.exceeds_limit && (
                          <span className="q-tag limit">Over {maxSizeMb} MB</span>
                        )}
                      </div>
                      <div className="q-sub">
                        <span>{opt.container}</span>
                        {opt.vcodec && opt.vcodec !== "none" && <span>{opt.vcodec}</span>}
                        {opt.acodec && opt.acodec !== "none" && <span>{opt.acodec}</span>}
                        <span>{formatBytes(opt.estimated_size_bytes)}</span>
                      </div>
                    </div>

                    <button
                      type="button"
                      className="grab-btn"
                      disabled={opt.exceeds_limit || busy || jobIsBusy}
                      onClick={() => handleGrab(opt)}
                    >
                      {busy ? (
                        <Loader2 size={15} className="spin" />
                      ) : (
                        <ArrowDownToLine size={15} />
                      )}
                      <span>{opt.exceeds_limit ? "Too large" : jobIsBusy ? "Busy" : "Grab"}</span>
                    </button>
                  </div>
                );
              })
            )}
          </div>
        </section>
      )}

      <footer className="footer">
        <span>DARKI Grab · One job at a time (Render free tier safe)</span>
        <span className="mono">
          {health ? `yt-dlp ${health.yt_dlp_version}` : "Private instance"}
        </span>
      </footer>

      {showKeyModal && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-labelledby="app-key-title"
          onClick={(e) => {
            if (e.target === e.currentTarget) setShowKeyModal(false);
          }}
        >
          <form className="modal-card" onSubmit={handleSaveKey}>
            <h2 id="app-key-title">App access key</h2>
            <p>
              This instance requires <code className="mono">APP_KEY</code> on POST requests. It is
              stored only in this browser&apos;s local storage.
            </p>
            <input
              id="app-key-input"
              className="key-input"
              type="password"
              placeholder="Enter APP_KEY"
              value={keyDraft}
              onChange={(e) => setKeyDraft(e.target.value)}
              autoFocus
            />
            <div className="modal-actions">
              <button
                type="button"
                className="secondary-btn"
                onClick={() => setShowKeyModal(false)}
              >
                Cancel
              </button>
              <button type="submit" className="primary-btn">
                Save key
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
