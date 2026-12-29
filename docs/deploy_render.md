# Deploying to Render (Web Service) + Neon Free PostgreSQL

> **Why pair Render with Neon for the database?**
> Render's **Free Web Service** is permanent (750 hrs/month; sleeps after 15 min idle, ~50–60s cold start).
> However, Render's **Free PostgreSQL database expires and is deleted after 30 days**.
> **Neon Free** gives **1 GB permanent storage** (our full indexed Olist DB is **202 MB** — ~20% used) and wakes in ~1–2s after 5 min idle.

## Step 1: Provision Neon Free PostgreSQL (2 minutes)
1. Create a free project at [neon.tech](https://neon.tech) and copy the admin connection string (`postgresql://...?sslmode=require`).
2. Load the 9 Olist CSVs from your local machine:
   ```bash
   DATABASE_URL_ADMIN="<your-neon-admin-url>" python scripts/load_data.py --data-dir data/raw
   ```
   *(If you later use a host with <500 MB storage, pass `--dedupe-geo` and document the parity note.)*
3. Create the least-privilege roles (`agent_ro` and `app_writer`) and `app_ops` tables:
   ```bash
   psql "<your-neon-admin-url>" -v ON_ERROR_STOP=1 \
     -v agent_ro_pw="<STRONG_RO_PASSWORD>" \
     -v app_writer_pw="<STRONG_WRITER_PASSWORD>" \
     -f scripts/create_roles.sql
   ```
4. Build your two restricted connection URLs (replacing username/password from the Neon host):
   - `DATABASE_URL_RO=postgresql://agent_ro:<STRONG_RO_PASSWORD>@<neon-host>/<db>?sslmode=require`
   - `DATABASE_URL_WRITER=postgresql://app_writer:<STRONG_WRITER_PASSWORD>@<neon-host>/<db>?sslmode=require`

## Step 2: Deploy on Render via `render.yaml` Blueprint (2 minutes)
1. Go to [dashboard.render.com](https://dashboard.render.com) → **New → Blueprint**.
2. Connect **`Harshpandey9984/AI-Data-Analyst-Agent`** (branch `main`).
3. Render detects [render.yaml](../render.yaml) automatically.
4. Fill the 3 secret variables prompted (`sync: false`):
   - `GEMINI_API_KEY` *(rotate any key ever pasted in chat!)*
   - `DATABASE_URL_RO`
   - `DATABASE_URL_WRITER`
5. Click **Apply**. Render builds the Docker image and checks `GET /health`.

## Step 3: Verify Live Demo
```bash
curl https://<your-service>.onrender.com/health
# Expected: {"status":"ok","provider":"gemini","model":"gemini-3.5-flash-lite","db_configured":true}
```
Open `https://<your-service>.onrender.com/` in your browser and test all 4 example chips!
