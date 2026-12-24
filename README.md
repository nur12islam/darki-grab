# DARKI Grab

A private, cloud-hosted video and audio downloader built to run from a single GitHub repository:

- **`/web`**: React + TypeScript + Vite frontend deployed on **Cloudflare Pages**
- **`/api`**: Python FastAPI + `yt-dlp` (Python API, never shell strings) with **FFmpeg** and **Deno**, deployed on **Render** as a Docker web service

## Features & Limits

- **Video**: Best video + best audio, merged into MP4 (MKV fallback if needed). Video is **never** re-encoded.
- **Audio**: Keeps the original codec with zero conversion. Converts to **MP3 (320 kbps)** only when MP3 is chosen.
- **Speed**: Uses `8` concurrent fragment downloads.
- **Free-tier safe**: Runs **one job at a time** and queues the rest (fits Render's 512 MB RAM / 0.1 CPU free tier).
- **Auto-cleanup**: Deletes every downloaded file **15 minutes** after the job finishes.
- **Size limit**: Configurable via `MAX_FILE_SIZE_MB` (default `500` MB). Estimated size is shown before downloading.
- **Security**:
  - Requires `APP_KEY` env var on all `POST` requests (server refuses to start without it).
  - Strict CORS restricted to `ALLOWED_ORIGIN` (wildcards rejected).
  - `allowed_extractors: ["default", "-generic"]`, no playlists, no live streams.
  - Per-IP sliding-window rate limiting.
  - Plain-English notice if YouTube shows a bot check for the server's IP.
- **Maintenance**: All dependencies are pinned, with **Dependabot** checking `/api` (pip) daily so `yt-dlp` stays current.

---

## API Endpoints

| Method | Path | Auth | Description |
| ------ | ---- | ---- | ----------- |
| `GET` | `/api/health` | Public | Health check, `yt-dlp` version, queue depth, limits |
| `POST` | `/api/info` | `X-App-Key` | Title, thumbnail, duration, qualities, estimated sizes |
| `POST` | `/api/jobs` | `X-App-Key` | Enqueue a `video`, `audio` (original), or `mp3` job |
| `GET` | `/api/jobs/{id}` | Job ID | State (`queued`, `fetching`, `downloading`, `joining`, `converting`, `done`, `failed`, `expired`) and progress |
| `GET` | `/api/jobs/{id}/file` | Job ID | Download the finished file as an attachment |

---

## Click-by-Click Deployment

### 1. Deploy the Backend (`/api`) on Render

1. Go to [Render Dashboard](https://dashboard.render.com/) and click **New +** → **Blueprint** (or **Web Service**).
2. Connect your GitHub account and select the **`darki-grab`** repository.
3. Render reads [`render.yaml`](./render.yaml) automatically:
   - Service Name: `darki-grab-api`
   - Runtime: **Docker** (`dockerContext: ./api`, `dockerfilePath: ./api/Dockerfile`)
   - Plan: **Free**
   - Health Check Path: `/api/health`
4. Set the required environment variables when prompted:
   - `APP_KEY` — generate a long random secret (save it; you'll enter it once in the web UI).
   - `ALLOWED_ORIGIN` — your Cloudflare Pages URL (set a temporary value first, then update after Step 2).
   - Optional: `MAX_FILE_SIZE_MB` (default `500`), `FILE_TTL_SECONDS` (default `900`).
5. Click **Apply** / **Create Web Service** and wait for the Docker build to finish.
6. Copy your Render service URL, e.g. `https://darki-grab-api.onrender.com`.
7. Open `https://darki-grab-api.onrender.com/api/health` in your browser and confirm `"status": "ok"`.

> **Note:** Render's free tier spins down after inactivity. The first request after idle takes ~1 minute — the web UI shows a dedicated **"Server is waking up"** banner automatically.

### 2. Deploy the Frontend (`/web`) on Cloudflare Pages

1. Go to [Cloudflare Dashboard](https://dash.cloudflare.com/) → **Workers & Pages** → **Create** → **Pages** → **Connect to Git**.
2. Select the **`darki-grab`** repository and click **Begin setup**.
3. Configure the build settings:
   - **Production branch**: `main`
   - **Framework preset**: `Vite`
   - **Root directory**: `web`
   - **Build command**: `npm run build`
   - **Build output directory**: `dist`
4. Add the environment variable:
   - `VITE_API_URL` = `https://darki-grab-api.onrender.com` *(no trailing slash)*
5. Click **Save and Deploy**.
6. Copy your deployed Cloudflare Pages URL, e.g. `https://darki-grab.pages.dev`.

### 3. Finish CORS Wiring

1. Go back to **Render Dashboard** → `darki-grab-api` → **Environment**.
2. Update `ALLOWED_ORIGIN` to your exact Cloudflare Pages URL (e.g. `https://darki-grab.pages.dev`, no trailing slash).
3. Save changes (Render restarts automatically).
4. Open your Cloudflare Pages URL, click **App key**, enter your `APP_KEY`, and paste a video link!

---

## Local Testing with Docker

### Build & Run the API

```bash
docker build -t darki-grab-api ./api
docker run --rm -p 8000:8000 \
  -e APP_KEY="local-test-secret" \
  -e ALLOWED_ORIGIN="http://localhost:5173" \
  -e MAX_FILE_SIZE_MB="500" \
  darki-grab-api
```

Check health:

```bash
curl http://localhost:8000/api/health
```

### Run the Frontend

```bash
cd web
cp .env.example .env
npm install
npm run dev
```

Open `http://localhost:5173`, click **App key**, enter `local-test-secret`, and test a link.
