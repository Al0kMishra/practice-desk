# Deployment

The app ships as one Docker image (`Dockerfile`): the React build, a Python API, and a separate
background worker process, supervised by `scripts/start.sh`. It needs no paid services, GPU or external
APIs. The chosen free host is an **Oracle Cloud Always Free VM**, with Caddy in front for HTTPS
(`deploy/oracle/`).

## Status

| Item | Status |
|---|---|
| Public GitHub repository | https://github.com/Al0kMishra/practice-desk (public) |
| Live demo URL | **https://practicedesk-assignment.duckdns.org**: live and verified on 2026-12-17. `scripts/run_eval.py` passed **18/18**, and `scripts/check_endpoints.py` passed **50/50 with all 31 API operations** (commit `c5670cf`), both against the public URL. Demo credentials are in the private submission form only. |
| Current host | Oracle Cloud, VM.Standard.E5.Flex (x86, 1 OCPU, 4 GB, Ubuntu 24.04), Mumbai, behind Caddy with a Let's Encrypt certificate. Always Free Arm capacity was unavailable, so this VM runs on the account's **30-day trial credits**. Before the trial ends, move to the Always Free Arm VM (`launch-retry.sh` keeps trying) or upgrade the account; the DuckDNS name is then pointed at the new IP, so the URL stays the same. |
| Image and deployment stack | Built and tested end to end in this environment (§7) |

## 1. What the app needs (measured, not estimated)

Measured by seeding all 12 demo uploads on a local server and sampling the resident memory of the API,
the worker and the OCR subprocesses every 0.2 s:

| Configuration | Peak memory | Memory once idle | Time to process all 12 |
|---|---|---|---|
| 1 worker, both OCR engines | **1,040 MB** | 508 MB | 28 s |
| 2 workers, both OCR engines (default) | 1,215 MB | 621 MB | 26 s |
| 1 worker, Tesseract only (no consensus check) | 474 MB | 282 MB | 17 s |

The platform also has to provide:

* **System packages:** Tesseract 5 with the `eng` and `osd` data, plus the OpenCV runtime libraries.
* **An always-running background process:** the worker claims jobs from the queue. Platforms that scale
  to zero, or stop the CPU between requests, leave uploads stuck in *queued*.
* **A persistent disk:** SQLite (users, documents, the index, the job queue) and the original files live
  under `/data`. If the disk is wiped on restart, users and uploads disappear.
* **HTTPS:** session cookies are `Secure`.

Running Tesseract only would fit in 512 MB, but it removes the second OCR engine, which is how disagreeing
readings are detected and flagged as *uncertain* instead of guessed. That behaviour is required by the
brief, so the target needs about 1 GB of RAM or more.

## 2. Free platforms evaluated (checked December 2026)

| Platform | Free resources | Fits? | Why |
|---|---|---|---|
| **Oracle Cloud Always Free, Ampere A1 VM** | 2 Arm OCPUs and 12 GB RAM (older accounts may still show 4 OCPUs / 24 GB), 200 GB block storage, always on | **Yes: chosen** | Over 10× the measured peak, a persistent disk, an always-on worker, and full control of HTTPS. Every Python dependency has an ARM64 wheel (checked), and Ubuntu 24.04 ships Tesseract for arm64. |
| Oracle Cloud Always Free, AMD Micro VM | 1/8 OCPU, 1 GB RAM (up to 2 VMs) | Fallback | Works with 1 worker plus the 2 GB swap that `setup-vm.sh` adds. Slow, but complete. |
| Google Cloud e2-micro (Always Free) | 1 GB RAM, 30 GB standard disk, 3 US regions | Possible | Same 1 GB squeeze, and third-party guides say the external IPv4 address is billed. |
| Hugging Face Spaces | Docker and Gradio Spaces now require a paid plan; free accounts get static Spaces only | No | Paid requirement (seen on your account and stated in the current docs). |
| Render free web service | 512 MB RAM, 0.1 CPU, sleeps after 15 min idle, no persistent disk | No | Below the 1 GB peak, and the disk is wiped on every restart or spin-down. |
| Koyeb free instance | 512 MB RAM, 0.1 vCPU, scales to zero | No | Too little RAM, and reportedly no longer offered to new sign-ups. |
| Railway free plan | 0.5 GB RAM per service, 0.5 GB volume | No | Too little RAM. |
| Fly.io free plan | $5/month of usage once a card is added | No | A 1 GB always-on machine plus a volume exceeds the allowance, so it would be billed. |
| Google Cloud Run | Free allowance of request-time CPU and memory | No | CPU is throttled between requests (the worker stalls), it scales to zero, and there's no persistent disk. |

Sources:
* Hugging Face: [Spaces overview](https://huggingface.co/docs/hub/en/spaces-overview) and a
  [forum thread on the SDK change](https://discuss.huggingface.co/t/official-community-complaint-revert-free-cpu-basic-spaces-and-remove-anti-developer-sdk-restrictions/177703)
* Render: [srvrlss.io](https://www.srvrlss.io/provider/render/) and
  [runxbuild.com](https://www.runxbuild.com/blog/render-free/)
* [Koyeb instances](https://www.koyeb.com/docs/reference/instances)
* [Railway pricing](https://railway.com/pricing)
* Fly.io: [justinmckelvey.com](https://justinmckelvey.com/blog/fly-io-pricing)
* [Cloud Run pricing](https://cloud.google.com/run/pricing)
* [Google Cloud free tier (Compute)](https://cloud.google.com/free/docs/compute-getting-started)
* Oracle: [Always Free resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)
  and [InfoQ on the 2026 A1 change](https://www.infoq.com/news/2026/07/oracle-cloud-free-tier-limits/)

Free tiers change often. The shape panel in §3 step 3 shows your account's actual Always Free quota.

## 3. Deploy on Oracle Cloud Always Free (step by step)

You need an Oracle Cloud account. Sign-up asks for a card **for identity verification only**. Always Free
resources are not charged, and the account stays on the free tier unless you choose to upgrade it.
Everything below stays inside the Always Free limits.

### Step 1. Create the account (your action, about 10 minutes)

1. Go to https://signup.cloud.oracle.com and sign up. Choose a **home region** close to your reviewers.
   Always Free Arm capacity is only in your home region, and the home region can't be changed later.
2. Verify your email and card, then wait until the console says the account is ready.

### Step 2. Create an SSH key (on your computer)

Skip this if you already have `~/.ssh/id_ed25519.pub`.

```bash
ssh-keygen -t ed25519 -C practice-desk
```

### Step 3. Create the VM (your action)

1. In the console, open **Compute → Instances → Create instance**.
2. **Image and shape:**
   * Click **Edit**, then **Change image**, and pick **Canonical Ubuntu 24.04** (not "Minimal").
   * Click **Change shape**, then **Ampere**, and pick **VM.Standard.A1.Flex**.
   * Set the OCPUs and memory to what the panel marks *Always Free-eligible*, for example 2 OCPUs and
     12 GB.
3. **Networking:** keep **Create new virtual cloud network**, and make sure **Assign a public IPv4
   address** is selected.
4. **Add SSH keys:** choose **Paste public key** and paste the contents of `~/.ssh/id_ed25519.pub`.
5. Leave the boot volume at its default size (about 47–50 GB), then click **Create**.

If you see **"Out of capacity for shape VM.Standard.A1.Flex"**, Arm capacity in your region is
temporarily exhausted. Retry later, or try another availability domain in the same panel. As a last
resort, use **VM.Standard.E2.1.Micro** (AMD, 1 GB, also Always Free) with the 1 GB settings in step 6.

**Automatic retry.** Instead of clicking **Create** by hand, open **Cloud Shell** (the `>_` icon in
the console's top bar) and run the commands below. The script reuses or creates a public subnet, retries
the launch every 3 minutes, and stops as soon as one instance exists. It prints the public IP. Run the
clone first:

```bash
git clone https://github.com/Al0kMishra/practice-desk.git && cd practice-desk
```

Then start the retry loop with your SSH public key:

```bash
bash deploy/oracle/launch-retry.sh "ssh-ed25519 AAAA... practice-desk"
```

Keep the Cloud Shell tab open while it runs. This script was checked against a simulated `oci` command
only, not against a real Oracle account.

When the instance shows **Running**, copy its **Public IP address**.

### Step 4. Open ports 80 and 443 in the cloud firewall (your action)

1. On the instance page, open the **Subnet** link, then **Default Security List**, then **Add Ingress
   Rules**.
2. Set source CIDR `0.0.0.0/0`, protocol **TCP** and destination port range `80,443`. Save.

Port 80 is needed for the Let's Encrypt certificate check and for the redirect to HTTPS. Leave the
existing SSH rule as it is.

### Step 5. Prepare the VM

Connect to the VM. Replace `<IP>` with your public IP.

```bash
ssh ubuntu@<IP>
```

Then, on the VM:

```bash
git clone https://github.com/Al0kMishra/practice-desk.git && cd practice-desk
```

```bash
sudo bash deploy/oracle/setup-vm.sh
```

The script:
* installs Docker and Docker Compose;
* opens ports 80 and 443 in the VM's own firewall (Oracle's Ubuntu images reject them even when the
  Security List allows them);
* adds swap on VMs with less than 3 GB of RAM.

It is safe to re-run. Afterwards, log out and back in so your user can run Docker:

```bash
exit
```

```bash
ssh ubuntu@<IP>
```

### Step 6. Configure and start

```bash
cd practice-desk/deploy/oracle && cp .env.example .env && nano .env
```

Fill in `.env`:

* `SITE_ADDRESS`: your public IP with dashes instead of dots, followed by `.sslip.io`. For example,
  `140.238.1.2` becomes `140-238-1-2.sslip.io`. [sslip.io](https://sslip.io) is a free DNS service that
  points such names at the IP, so no domain purchase is needed.
* `DEMO_PASSWORD`: a long random value (run `openssl rand -base64 18` to generate one). This file stays on
  the VM and is git-ignored.
* On the 1 GB AMD Micro fallback only: `WORKER_CONCURRENCY=1` and `APP_MEM_LIMIT=900m`.

Build and start the stack. The first build takes roughly 5–10 minutes on the Arm VM.

```bash
docker compose up -d --build
```

Watch Caddy obtain the certificate. Wait for `certificate obtained successfully`, then press Ctrl-C.

```bash
docker compose logs -f caddy
```

If Caddy reports a Let's Encrypt rate limit for `sslip.io`, use a free DuckDNS name instead:
1. Sign in at https://www.duckdns.org and create a subdomain pointing at your IP.
2. Set `SITE_ADDRESS=yourname.duckdns.org` in `.env`.
3. Run `docker compose up -d`.

### Step 7. Verify

* Open `https://<SITE_ADDRESS>/api/health`. It should show `"ok": true`, `"ocr_primary": true` and
  `"ocr_secondary": true`. Seeding the demo data takes a minute or two after the first start.
* Sign in at `https://<SITE_ADDRESS>` as `asha@northstar.demo` with your `DEMO_PASSWORD`, then follow
  `docs/DEMO_GUIDE.md`.
* Check every endpoint against the live site, from the VM in `~/practice-desk` (standard library only;
  it creates its own test firm and signs up 3 accounts, so run it at most once per hour):

  ```bash
  python3 scripts/check_endpoints.py --base https://<SITE_ADDRESS>
  ```

* Optionally, run the full live evaluation from your computer:

  ```bash
  python scripts/run_eval.py --base https://<SITE_ADDRESS> --password '<DEMO_PASSWORD>' --no-report
  ```

* Put the URL in the Status table above and in the submission form. Give the password only through the
  private form.

### Updating, logs and backups

Update to the latest commit:

```bash
cd ~/practice-desk && git pull && cd deploy/oracle && docker compose up -d --build
```

Follow the app logs:

```bash
docker compose logs -f app
```

Back up the data volume to the current folder:

```bash
docker run --rm -v practice-desk_app-data:/data -v "$PWD":/b ubuntu tar czf /b/pd-backup.tgz -C /data .
```

**Idle reclamation.** Oracle's Always Free policy says an instance may be reclaimed when its CPU, network
and memory use all stay below 20% over 7 days (see the "Idle Always Free compute instances" section of the
[Always Free resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)
page). A quiet demo can fall under that. Oracle emails before reclaiming, and the data volume is lost with
the instance, so:
* check the instance and your email shortly before the review window;
* keep a backup (command above).

Upgrading the account to Pay As You Go removes this policy while Always Free resources stay free, but it
makes the account billable for anything beyond them. That is your choice, and nothing here requires it.

## 3a. Without a credit card

### What was tested (2026-12-17)

| Option | Result |
|---|---|
| **Vercel Hobby** (alone or as a hybrid) | **Not suitable.** See the list below the table. |
| **Northflank Sandbox, 1 GB size** (0.5 vCPU / 1 GB, about $12 of the $20 free credit) | **Runs out of memory.** The real image ran under a hard 1 GB limit with 0.5 CPU and 1 worker. The kernel killed the worker while it seeded the fixtures (`OOMKilled=true`). The 2 GB size costs $24 a month, more than the credit, and sources disagree on whether the Sandbox needs a card. |
| **512 MB free tiers** (Render, Koyeb, Railway) with the second OCR engine switched off | **Breaks required demos.** With Tesseract only, `run_eval.py` passed 15/18. E4 lost the GSTIN ambiguity, and Q1/Q2 (the brief's supplier/manufacturer demo) failed. E3 passed but raised 25 flags instead of 7. These tiers also sleep and wipe their disk. |
| **Shrinking the second engine's input** (to fit 1 GB) | **Rejected.** Peak memory dropped from 772 MB to 448 MB, but OCR output changed: 40 of 118 lines differed at 2000 px, and a new misreading appeared at 1600 px. |
| **Your own computer + Cloudflare Quick Tunnel** (`deploy/tunnel/`) | **Works, with nothing turned off.** No account or card. The catch: the URL is random, it changes whenever the tunnel restarts, and it works only while the computer is on. |

Why Vercel Hobby can't run this app:
* **Memory and time:** functions get 2 GB and 1 vCPU, a 300 s limit and a 4.5 MB request body cap
  ([limits](https://vercel.com/docs/functions/limitations), [Hobby plan](https://vercel.com/docs/plans/hobby)).
* **Uploads:** the app accepts files up to 25 MB, far above the 4.5 MB cap.
* **No persistent disk:** SQLite, the FTS5 index and the stored originals have nowhere to live. Moving to
  Postgres and object storage means rewriting every query and the search index.
* **No always-on process:** the leased job queue, the reaper and retry backoff need one. Hobby cron runs at
  most once a day ([cron limits](https://vercel.com/docs/cron-jobs/usage-and-pricing)).
* **No system packages:** Tesseract can't be installed with apt.
* **Rate limiting:** the login limiter is kept in each process's memory, which instances don't share.
* **A hybrid doesn't help:** putting only the static frontend on Vercel still leaves the backend needing
  a host.

Rewriting all of that before the deadline would put tested features at risk, so it wasn't attempted.

**Conclusion:** no card-free host found offers a stable URL, about 1.2 GB of RAM, an always-on worker and
a persistent disk together. The stable, laptop-free, full-function option is §3 (Oracle Always Free),
which needs a card for identity verification only; Oracle says Always Free resources are not charged.
Without a card, use the tunnel below for the review window.

### Run on your own computer with a public HTTPS link (Cloudflare Quick Tunnel)

You need Docker Desktop (Windows or macOS) or Docker Engine (Linux), and about 3 GB of free memory for
Docker.

1. Download the repository and open a terminal in `deploy/tunnel`:

   ```bash
   git clone https://github.com/Al0kMishra/practice-desk.git && cd practice-desk/deploy/tunnel
   ```

2. Create `.env` from the template and set `DEMO_PASSWORD` to a long random value. Anyone with the link
   can reach the sign-in page.

   ```bash
   cp .env.example .env
   ```

3. Build and start. The first build takes about 5–10 minutes.

   ```bash
   docker compose up -d --build
   ```

4. Print the public address:

   ```bash
   docker compose logs tunnel | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com'
   ```

   Open it, then check `/api/health` and sign in as `asha@northstar.demo`. On this computer the app is
   also at http://localhost:7860.

5. To stop it, run `docker compose down`. Your data stays in the Docker volume. Running `up -d` again
   brings it back, but with a **new** URL.

Limits of this option:
* **Stability:** Cloudflare describes Quick Tunnels as being for testing and development, with no uptime
  guarantee, a 200-concurrent-request cap and a URL that changes on every restart
  ([Cloudflare docs](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/trycloudflare/)).
* **Uptime:** keep the computer awake (no sleep) while reviewers use the link.
* **Upload size:** Cloudflare caps a request at 100 MB, so the web UI now splits uploads into requests of
  at most 90 MB each.

Security is the same as the Oracle setup:
* The app port is bound to `127.0.0.1` only.
* `X-Forwarded-For` is trusted only from the cloudflared container's fixed address. Cloudflare appends
  the real client address and the app takes the right-most untrusted one, so spoofed values are ignored.
* Cookies stay `Secure`.
* The password lives only in the git-ignored `.env`.

Tested in the build environment: the app side of `deploy/tunnel/docker-compose.yml` ran with the real
image and came up healthy. A test client at cloudflared's address showed per-client rate limiting with
spoofed prefixes ignored, and an untrusted peer's header was ignored. cloudflared itself was **not** run
here, because opening a public tunnel from the build sandbox was not permitted. The tunnel and its URL
are verified only when you run step 4.

## 4. Security of this deployment

* **Open sign-up.** Anyone can create an account. Each new account gets its own private firm and sees no
  other firm's data. To stop scripted abuse of the public site: at most 5 new accounts per client IP per
  hour (`SIGNUP_PER_IP_PER_HOUR`), at most 25 client workspaces per firm (`MAX_WORKSPACES_PER_FIRM`),
  and the existing 50-PDF, 25 MB-per-file and batch limits per workspace.
* **Only Caddy publishes ports** (80 and 443). The app container sits on a private Docker network and
  can't be reached directly.
* **HTTPS** uses an automatic Let's Encrypt certificate, and HTTP redirects to HTTPS. Caddy adds HSTS; the
  app's own CSP, `X-Frame-Options`, `nosniff` and `Referrer-Policy` headers pass through. Cookies stay
  `Secure`.
* **`X-Forwarded-For` is trusted only from Caddy's fixed address** (`FORWARDED_ALLOW_IPS`), and Caddy
  replaces any client-supplied value. A client therefore can't spoof its IP to get around the per-IP
  login rate limit. Before this change the server trusted that header from anyone; `scripts/start.sh`
  now defaults to `127.0.0.1`.
* **The demo password** lives only in `deploy/oracle/.env` on the VM. That file is git-ignored and
  excluded from the Docker build context.
* **The container** runs as an unprivileged user (uid 1000), with a memory limit and rotated logs.
* **Process supervision:** `scripts/start.sh` watches both processes. If the worker or the API exits, the
  container exits and Docker restarts it, instead of accepting uploads that would never be processed.

## 5. Other Docker hosts

The image runs on any Docker host with about 1 GB of RAM or more (Hugging Face Spaces on a paid plan uses
`PORT=7860`, the image default). Without Caddy, build and run it like this:

```bash
docker build -t practice-desk .
```

```bash
docker run -d -p 127.0.0.1:7860:7860 -e DEMO_PASSWORD='<secret>' -v pd-data:/data practice-desk
```

Put it behind your own HTTPS proxy and pass `-e FORWARDED_ALLOW_IPS=<proxy address>`. For plain-HTTP
local testing only, add `-e COOKIE_SECURE=0`. If you build behind a TLS-intercepting proxy, add
`--secret id=extra_ca,src=<proxy CA file>` to the `docker build` command.

## 6. Production hardening checklist

* `DEMO_FAULTS=0`, `SEED_DEMO=0` (no demo users), a strong secret store, HTTPS only.
* A persistent volume, or managed Postgres plus object storage (see `HLD/HLD.md` §7).
* Ship logs and the `/api/firms/{id}/ops` signals to monitoring, and alert on backlog age and p95 latency.

## 7. What was verified

### Live deployment (2026-12-17)

* The VM was created on Oracle Cloud (VM.Standard.E5.Flex, Ubuntu 24.04.5, x86-64). `setup-vm.sh` installed
  Docker 29.1.3 and Compose 2.40.3, and inserted the 80/443 rules before Oracle's REJECT rule on the real
  image.
* `docker compose up -d --build` built the image on the VM and started both containers.
* Caddy obtained a production Let's Encrypt certificate for `practicedesk-assignment.duckdns.org`. The first
  attempts failed only because the VM sat in a different subnet from the one whose security list had been
  opened.
* `scripts/run_eval.py --base https://practicedesk-assignment.duckdns.org` was run from the VM against the
  public HTTPS URL and passed **18/18**.
* After the update to commit `c5670cf` (sign-up limits, endpoint checker), `scripts/check_endpoints.py`
  against the live URL passed **50/50 checks, 31/31 API operations**. The run adds test documents to the demo workspaces, so reset the
  demo data afterwards with a fresh password, so reviewers start clean:
  `docker compose down && docker volume rm practice-desk_app-data && docker compose up -d`, after
  changing `DEMO_PASSWORD` in `.env`. The certificate is kept.

### Build environment (2026-12-16, x86-64)

* **The production `Dockerfile` built end to end**, both the Node and the Ubuntu stages, using the
  optional `extra_ca` build secret for this sandbox's proxy. Earlier, only the runtime stage could be
  checked.
* **ARM64 readiness:** every Python dependency resolved to an `aarch64` or pure-Python wheel for Python
  3.12 (`pip download --platform manylinux…aarch64`).
* **`deploy/oracle/docker-compose.yml` ran unchanged** (with `SITE_ADDRESS=localhost`, so Caddy used its
  internal CA instead of Let's Encrypt). Results:
  * the app was healthy after about 8 s, with both OCR engines;
  * `scripts/run_eval.py` passed **18/18** through Caddy over HTTPS;
  * HTTP returned `308` to HTTPS;
  * HSTS was added and the app's security headers were preserved;
  * port 7860 was not reachable from the host;
  * ten failed logins with a different spoofed `X-Forwarded-For` each were still rate limited on the
    9th (`429`), and the app logged the real client address;
  * `docker compose down` followed by `up` kept all 21 documents and 5 users;
  * killing the worker made the container restart itself, and it came back healthy with a worker
    running;
  * the demo password did not appear in any log.
* **`deploy/oracle/setup-vm.sh`** was run twice in an Ubuntu 24.04 container against a copy of Oracle's
  default firewall rules (Docker install stubbed out). The 80/443 rules landed before the REJECT rule,
  both live and in `/etc/iptables/rules.v4`, with no duplicates on the second run, and
  `iptables-restore --test` accepted the file.
* **Memory figures in §1** were measured locally on x86-64.

Not verified here, because it needs your Oracle account and a public IP:
* the Arm build itself;
* the Let's Encrypt certificate for the sslip.io name;
* the Oracle Security List;
* the live URL.

Step 7 covers all four.
