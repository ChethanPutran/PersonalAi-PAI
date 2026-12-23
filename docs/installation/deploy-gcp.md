# Deploy PAI on a Google Cloud VM (HTTPS, always on)

Files live in `deploy/gcp/`: `docker-compose.yml` (backend + Caddy), `Caddyfile`, `.env.example`,
`bootstrap-vm.sh`, `init-env.sh`, `create-first-account.sh`.

**Status:** the shell scripts pass `bash -n`, `init-env.sh` was run and `docker compose config` resolves.
The full flow (VM, image build, certificate, app login) has **not** been run end to end. Expect to fix small things.

## Why it is shaped this way
- The Android app needs `https://` (plain `http://` to a real server is blocked on current Android). Caddy gets and
  renews the certificate automatically and passes WebSockets through, so voice and agent sockets work over `wss://`.
- Only ports 80 and 443 are public. The backend (port 8000) is not published.
- **Public registration is blocked in the Caddyfile.** The first account to register becomes the admin, so on a public
  address a stranger could register first and own your server. You create your account from inside the VM instead.
- Database is the default SQLite file in a Docker volume. No Postgres, Redis or NATS needed to start.

## 1. Google Cloud (trial: $300 credit for 90 days, new customers only)
1. Sign up at the Google Cloud free trial page. A card is normally required. Do **not** click "upgrade" at the end
   unless you want to keep paying.
2. **Billing → Budgets & alerts:** create a budget (for example 500 INR) with email alerts, so a mistake is caught early.
3. **Compute Engine → Create instance**
   - Region: `asia-south1` (Mumbai) is the closest to Bengaluru.
   - Machine: **e2-standard-2** (2 vCPU, 8 GB). The backend image is large (several GB of Python/ML dependencies);
     avoid 1 GB machines. Check the price in the pricing calculator.
   - Boot disk: Debian 12 (or Ubuntu 24.04 LTS), **50 GB** balanced disk.
   - Firewall: tick **Allow HTTP traffic** and **Allow HTTPS traffic**. Do not open port 8000.
4. **VPC network → IP addresses:** promote the VM's external IP to **static** so DNS keeps working after a restart.
   A reserved IP that is not attached to a running VM can be charged, so release it if you delete the VM.

## 2. A domain name
Caddy needs a name that points at the VM's IP to get a certificate.
- Free option: create a name at duckdns.org (for example `pai-yourname.duckdns.org`) and set its IP to the VM's
  static external IP.
- Any domain you own works the same way (an `A` record to the IP).
- Check it resolves before continuing: `nslookup pai-yourname.duckdns.org`.

## 3. Set up the VM
SSH into the VM (Compute Engine → SSH button), then:
```bash
sudo apt-get update && sudo apt-get install -y git
git clone https://github.com/ChethanPutran/PersonalAi-PAI.git
cd PersonalAi-PAI
git checkout voice-enabled-features        # or the branch you want to run
sudo ./deploy/gcp/bootstrap-vm.sh          # Docker + compose plugin + 4 GB swap
exit                                       # log out and back in so the docker group applies
```
(If the repository is private, use a deploy token or SSH key rather than putting your password on the VM.)

## 4. Configure
```bash
cd PersonalAi-PAI/deploy/gcp
./init-env.sh                # writes .env with random SECURITY__* secrets, mode 600
nano .env                    # set PAI_DOMAIN and LLM_PROVIDERS__AIROUTER__API_KEY (one key variable per LLM provider)
```
Keep a private copy of the two `SECURITY__` values. `.env` is gitignored; never commit it.

## 5. Start
```bash
docker compose up -d --build        # first build takes several minutes
docker compose logs -f pai          # wait for the server to report it started (about a minute), Ctrl+C to leave
docker compose logs caddy | tail    # look for "certificate obtained"
```
Open `https://<your domain>/docs` in a browser to confirm the API answers over HTTPS.

## 6. Create your account (first account = admin)
```bash
./create-first-account.sh you@example.com      # prompts for the password, no echo
```

## 7. Connect the Android app
In the app: **Profile → PAI server** → `https://<your domain>` (no trailing slash, no path), then sign in with the
account from step 6. Chat, voice and device sockets all use that address.

## Everyday operations
| Task | Command (in `deploy/gcp`) |
|---|---|
| Update to new code | `git pull && docker compose up -d --build` |
| Logs | `docker compose logs -f pai` |
| Restart | `docker compose restart pai` |
| Stop (saves compute cost) | `docker compose down`, or stop the VM in the console |
| Backup data | `docker run --rm -v deploy-gcp_pai-data:/d -v "$PWD":/b busybox tar czf /b/pai-data.tgz -C /d .` (check the volume name with `docker volume ls`) |
| Free disk | `docker image prune -f` |

Copy backups off the VM. The data volume holds the database and anything PAI stores.

## Security checklist
- Registration stays blocked until you remove the two `@register` lines in `Caddyfile` and `docker compose restart caddy`.
  Before you open it, decide who may join in `security.authentication`: `registration_approval: true` makes every new
  account wait for you (admin panel, Registrations), `allow_registration: false` takes only people you gave an invite
  code (Registrations, Create invite). Set `llm_cost.default_user_limit_usd` too, so no account can run up your model bill.
- Only 80/443 are open. Restrict SSH to your own IP in the VPC firewall if you can.
- The admin console is served on the same address and protected by admin login. Use a strong password.
- Per-device "remote access" switches in PAI stay off by default; turn them on only for devices you want controlled
  remotely.
- Rotate `SECURITY__JWT_SECRET` if it leaks (this signs everyone out). Do not rotate `SECURITY__ENCRYPTION_KEY`
  casually: data encrypted with the old value may become unreadable.
- Install OS updates now and then (`sudo apt-get update && sudo apt-get upgrade`).

## Troubleshooting
- **No certificate / browser warning:** the domain must resolve to the VM's IP, and ports 80 and 443 must be open in the
  firewall. Check `docker compose logs caddy`.
- **Build runs out of memory or disk:** confirm swap is on (`swapon --show`), use a 50 GB disk, run `docker system df`.
- **Backend exits at start:** `docker compose logs pai`. A missing `SECURITY__JWT_SECRET` or `SECURITY__ENCRYPTION_KEY`,
  an unknown config key, or an unsupported model shows up there.
- **App cannot connect:** open `https://<domain>/docs` from the phone's browser first. Then re-check **Profile → PAI server**.
- **Voice or streaming drops:** confirm the app is on `https://` (so it uses `wss://`) and the Caddyfile still has
  `flush_interval -1`.

## When the 90-day trial ends
Either upgrade (billing starts), move to an always-free option, or run the same compose files on a home machine behind
Tailscale. The `deploy/gcp` files work unchanged on any Linux host with Docker. For a non-public host, drop Caddy and
publish the backend through `tailscale serve` instead.
