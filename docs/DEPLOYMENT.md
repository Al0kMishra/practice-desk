# Deployment

The app ships as one Docker image (`Dockerfile`): the React build, a Python API, and a separate background
worker process started by `scripts/start.sh`. It needs no paid services, GPU or external APIs.

## Status

| Item | Status |
|---|---|
| Public GitHub repository | https://github.com/Al0kMishra/practice-desk (public, `main` pushed and verified with `git ls-remote`) |
| Live demo URL | **Not deployed yet.** It needs the owner's hosting account (steps below). Add the URL here and to the submission form once it is verified. |
| Docker image | **Runtime verified in a container** (2026-12-16): the runtime stage of `Dockerfile` was built on the official Ubuntu 24.04 base (Ubuntu Base 24.04.5 rootfs, checksum-verified) and run. Health was OK with both OCR engines, it ran as uid 1000, and the worker was a separate process. `scripts/run_eval.py` passed **18/18** against the container, and data and seed survived `docker restart`. Not verified in the build environment: the node stage (Docker Hub rate-limited the sandbox; the same `npm ci && npm run build` was run directly instead) and pulling the base images from Docker Hub. |

## Option A: Hugging Face Spaces (recommended, free: 2 vCPU, 16 GB RAM)

You need a Hugging Face account and the public GitHub repository URL.

1. On huggingface.co choose **New Space**. Pick a name, **SDK: Docker**, template **Blank**, hardware
   **CPU basic (free)**, visibility **Public**.
2. In the Space's **Files** tab, add two files:
   * `README.md`: the contents of `deploy/huggingface/README.md` (the YAML header sets `sdk: docker`
     and `app_port: 7860`).
   * `Dockerfile`: the contents of `deploy/huggingface/Dockerfile`. Its `ARG REPO_URL` already points at
     `https://github.com/Al0kMishra/practice-desk.git`; change it only for a fork, and set `REF` to a tag
     or branch if you want to pin one.
3. In **Settings → Variables and secrets**, add the secret **`DEMO_PASSWORD`** with a strong value. This
   is the password reviewers use for the seeded demo accounts. Put it only in the private submission
   form, never in the repository.
4. The Space builds (about 5–8 minutes) and starts. On first boot it seeds the demo firms and processes
   the fixtures (1–3 minutes on the free CPU). Open
   `https://<you>-<space>.hf.space/api/health`. It should return `{"ok": true, "ocr_primary": true, …}`.
5. Sign in at `https://<you>-<space>.hf.space` as `asha@northstar.demo` and run the checks in
   `docs/DEMO_GUIDE.md`. Optionally, run the evaluation against it:

   ```bash
   python scripts/run_eval.py --base https://<you>-<space>.hf.space --password '<DEMO_PASSWORD>' --no-report
   ```

Notes: the Space disk is ephemeral, so every restart re-seeds a clean demo. A free Space sleeps after
48 hours without traffic and wakes on the next visit (the first request takes a minute). Keep it awake
during the review window by opening it occasionally.

## Option B: Render (free web service)

1. Push the repository to GitHub, then in Render choose **New → Blueprint** and select the repository
   (`render.yaml` is at the root).
2. When prompted, enter a value for `DEMO_PASSWORD`.
3. The free instance has 512 MB RAM and a fraction of a CPU, so the blueprint runs one worker with
   Tesseract only (`SECONDARY_OCR=0`). Processing is slower, and more words are flagged *uncertain*
   because there is no second engine to confirm them. Free services sleep after 15 minutes idle.

## Option C: any Docker host

```bash
docker build -t practice-desk .
```

```bash
docker run -d -p 80:7860 -e DEMO_PASSWORD='<secret>' -v pd-data:/data practice-desk
```

Put it behind HTTPS (the image sets `COOKIE_SECURE=1`; for plain-HTTP local testing add
`-e COOKIE_SECURE=0`). With the `/data` volume, data survives restarts.

## Production hardening checklist

* `DEMO_FAULTS=0`, `SEED_DEMO=0` (no demo users), a strong secret store, HTTPS only.
* Persistent volume or managed Postgres + object storage (see `HLD/HLD.md` §7).
* Ship logs and the `/api/firms/{id}/ops` signals to monitoring, and alert on backlog age and p95 latency.
