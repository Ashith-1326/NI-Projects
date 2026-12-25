# Deploying live: Vercel (frontend + API) + MongoDB Atlas (database)

Total cost: **$0** on free tiers. Total time: **~10 minutes**.

```
Recruiter ──► Vercel CDN ──► public/        (dashboard: HTML/CSS/JS)
                  │
                  └──► /api/* ──► api/index.py ──► FastAPI (serverless)
                                                        │
                                                        ▼
                                              MongoDB Atlas (MONGODB_URI)
```

The app also runs **without** a database (in-memory demo mode), so the live
link works the second Vercel finishes — connecting Atlas afterwards simply
makes runs/deployments/audit persistent across restarts. The dashboard shows
which mode it is in (`DB: MongoDB Atlas ●` vs `DB: demo mode ○`).

## 1. MongoDB Atlas (database)

1. Go to [mongodb.com/atlas](https://www.mongodb.com/atlas) → create a free **M0** cluster.
2. **Database Access** → add a database user (username + password).
3. **Network Access** → allow access from anywhere (`0.0.0.0/0`) — required
   because Vercel serverless functions have dynamic IPs.
4. **Connect → Drivers** → copy the connection string. It looks like:
   `mongodb+srv://<user>:<password>@<cluster>.mongodb.net/?retryWrites=true&w=majority`
5. Keep it secret. It goes in an environment variable, never in git.

## 2. Vercel (hosting)

**Option A — GitHub (recommended, auto-deploys on every push)**
1. Push this repo to GitHub.
2. [vercel.com](https://vercel.com) → **Add New → Project** → import the repo.
   Framework preset: **Other**. Root directory: repo root. No build command.
3. **Settings → Environment Variables** → add:
   - `MONGODB_URI` = your Atlas connection string
   - `MONGODB_DB` = `hil_runner`
4. **Deploy**. You get a public URL like `https://hil-regression-runner.vercel.app`.

**Option B — Vercel CLI**
```bash
npm i -g vercel
vercel link
vercel env add MONGODB_URI production
vercel env add MONGODB_DB production
vercel --prod
```

## 3. Verify production

```bash
curl https://<your-app>.vercel.app/api/health
# {"status":"ok", ..., "database":"mongodb", ...}
```

Then open the site, click **Run the live demo**, and check Atlas →
**Browse Collections** → `hil_runner` → `runs` / `deployments` / `audit`
filling up in real time. That screenshot is gold for an interview.

**Resume link tip:** share `https://<your-app>.vercel.app/?demo=1` — it
auto-plays the full baseline → regression → rollback → promotion story.

## Local development

```bash
# Full stack with MongoDB, one command:
docker compose up --build          # http://localhost:8000

# Or without Docker (demo-mode DB):
pip install ".[api]"
python -m hil_runner.cli serve --port 8000

# Or with your Atlas cluster locally:
MONGODB_URI="mongodb+srv://..." python -m hil_runner.cli serve --port 8000
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| Dashboard says `DB: demo mode` | `MONGODB_URI` not set in Vercel env vars, or redeploy needed after adding it |
| `/api/health` times out | Atlas Network Access doesn't allow `0.0.0.0/0`, or wrong password in the URI |
| 404 on `/api/...` | `vercel.json` must be at the repo root; root directory must be the repo root |
| Demo state resets | Expected in demo mode (serverless memory). Connect Atlas for persistence |

## Backup host: Render (if Vercel login is unavailable)

`render.yaml` is included. Push the repo to GitHub, then Render dashboard →
**New → Blueprint** → connect the repo → set `MONGODB_URI` → deploy.
Same Docker image, same MongoDB, same `/?demo=1` link — only the host changes.
