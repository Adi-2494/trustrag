# TrustRAG: Oracle Always Free + Tailscale deployment runbook

This runbook deploys TrustRAG in `private_cloud` mode on an Oracle Cloud Infrastructure (OCI) Always Free Ampere A1
VM with HTTPS and SSO via Tailscale.  Every step is performed by the owner; Claude never creates cloud resources,
runs commands on the VM, reads secrets, or touches the VM at any point.

**Cost: $0.**  The setup uses only the OCI Always Free tier, the Tailscale free personal plan, and the owner's
existing Claude subscription.  No API key, no paid service, no domain purchase.

**Human gates:** backups, volume deletion, tailnet-policy changes, and any action on the OCI console are human-only
actions.  See section 12 for the full list.

**Security baseline.** Before starting, enable MFA on your OCI account and on the identity provider used by
Tailscale.  Do not create OCI API keys or instance principals on this tenancy.

---

## Forbidden on this VM

The following actions are explicitly forbidden because they would expose secrets, bypass SSO, or publish the app
without authentication:

- Running the default `docker-compose.yml` on the VM (it starts the FastAPI service and publishes port 8000 or
  7860 without SSO).
- Running `docker run trustrag:latest` or any bare `docker run` of the image.
- Enabling Tailscale Funnel on any node (see step 4 and V5).
- Creating OCI boot-volume backups or custom images of this VM — they capture `/etc/trustrag` (the token) and
  `/var/lib/tailscale` (private keys).
- Storing the token or any secret in `.env.cloud`, in an environment variable, or in a Docker secret value.

---

## Step 1 — Prerequisites and costs

Risks to understand before you begin:

- **SPEC-GAP-105**: The OCI Always Free tier may offer either 4 OCPU / 24 GB or 2 OCPU / 12 GB Ampere capacity.
  This setup is designed to fit within 2 OCPU / 12 GB.  If the tier offers only 1 OCPU / 6 GB, stop and seek a
  different host.
- **Idle reclamation**: OCI may reclaim Always Free instances that are idle for 7 days.  Enable the "recover idle
  instance" setting in the OCI console to allow automatic restart; this does not preserve the IP but preserves the
  boot volume.
- **No redundancy**: this is a single VM.  Hardware failure or reclamation means downtime and possible data loss
  without backups.

Checklist before proceeding:

- [ ] MFA enabled on your OCI account.
- [ ] MFA enabled on the identity provider used by Tailscale (Google, GitHub, Microsoft, or Tailscale's own).
- [ ] No OCI API keys created on this tenancy.
- [ ] No OCI instance principals or dynamic groups configured.
- [ ] You have noted your Tailscale login (the value you will put in `SSO_ALLOWED_LOGIN`).

---

## Step 2 — Create the A1 VM

Perform in the OCI console:

1. Choose **Compute > Instances > Create instance**.
2. Shape: VM.Standard.A1.Flex (Ampere), 2 OCPU, 12 GB (or the available free size).
3. Image: Canonical Ubuntu 24.04 LTS (aarch64, "Minimal" or the standard LTS).  Record the exact image name and
   build date.
4. Boot volume: default size (at least 50 GB recommended); do NOT enable boot-volume backups (forbidden — see above).
5. Networking: use a new or existing VCN; create a public subnet; assign a public IPv4.
6. SSH: upload your public key; keep the private key safe.
7. After the instance is Running, navigate to **Networking > Security Lists** (or NSGs) for the subnet and set
   ingress rules to permit **TCP 22 from your current public IP only** (and nothing else).  This rule will be
   removed in step 10 once SSH is available over Tailscale.

Record: instance OCID, public IP, region.

---

## Step 3 — Host packages

SSH to the VM using the public IP and your key.  Install host packages from signed vendor repositories only.
Do not use `curl ... | sh` or `wget ... | bash` installer scripts.

### Docker Engine

Add the Docker apt repository following Docker's official documentation for Ubuntu
(https://docs.docker.com/engine/install/ubuntu/ — read the commands, do not pipe the script):

```bash
# Install prerequisites
sudo apt-get update
sudo apt-get install -y ca-certificates curl gnupg

# Add Docker's official GPG key
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
sudo chmod a+r /etc/apt/keyrings/docker.gpg
```

Before proceeding, compare the key fingerprint with Docker's published value at
https://docs.docker.com/engine/install/ubuntu/#set-up-the-repository and record it:

```bash
gpg --no-default-keyring --keyring /etc/apt/keyrings/docker.gpg --fingerprint
# Record the full fingerprint here: ____________________________________________
```

Continue only if the fingerprint matches Docker's published value.

```bash
# Add the repository
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
  https://download.docker.com/linux/ubuntu \
  $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | \
  sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

# Install
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

# Allow the ubuntu user to run docker without sudo
sudo usermod -aG docker ubuntu
# Log out and back in for the group to take effect
```

Record the installed version:

```bash
docker version
# Record Client Engine version and Server Engine version here.
# Verify the Engine release includes the loopback-publish fix (SPEC-GAP-127):
# Docker Engine 20.10.0+ (released 2020-12-08) added the ability to publish ports on
# 127.0.0.1 only.  Any release >= 20.10.0 satisfies this requirement.
```

### Tailscale

Add the Tailscale apt repository following Tailscale's official documentation for Ubuntu
(https://tailscale.com/download/linux — read the commands, do not pipe the script):

```bash
curl -fsSL https://pkgs.tailscale.com/stable/ubuntu/noble.noarmor.gpg | \
  sudo tee /usr/share/keyrings/tailscale-archive-keyring.gpg > /dev/null
curl -fsSL https://pkgs.tailscale.com/stable/ubuntu/noble.tailscale-keyring.list | \
  sudo tee /etc/apt/sources.list.d/tailscale.list
```

Compare the key fingerprint with Tailscale's published value at https://tailscale.com/kb/1216/linux-ubuntu and
record it:

```bash
gpg --no-default-keyring \
  --keyring /usr/share/keyrings/tailscale-archive-keyring.gpg \
  --fingerprint
# Record the full fingerprint here: ____________________________________________
```

Continue only if the fingerprint matches.

```bash
sudo apt-get update
sudo apt-get install -y tailscale
tailscale version
# Record version here: ____________________________________________
```

### Automatic security updates

```bash
sudo apt-get install -y unattended-upgrades
sudo dpkg-reconfigure --priority=low unattended-upgrades
# Choose "Yes" to enable.
```

---

## Step 4 — Tailscale setup and tailnet policy

**Configure the tailnet policy FIRST, before running `tailscale up` on the VM.**  The policy must be in place
before any VM traffic can reach `tag:trustrag`.

### 4a — Tailnet ACL policy (admin console, Tailscale)

In the Tailscale admin console (https://login.tailscale.com/admin/acls), edit the policy:

1. Add a tag owner definition so only you can assign the tag:

```json
"tagOwners": {
    "tag:trustrag": ["autogroup:owner"]
}
```

   `autogroup:owner` is the tailnet owner.  No other user or tag can self-assign `tag:trustrag`.
   This satisfies review H1: tagged nodes carry no user identity through serve (SPEC-GAP-116).

2. Add a grant so only your identity-provider account (or the owner group) can reach port 443 on `tag:trustrag`:

```json
"acls": [
    {
        "action": "accept",
        "src": ["autogroup:owner"],
        "dst": ["tag:trustrag:443"]
    }
]
```

   There is no grant from `tag:trustrag` to itself or to `tag:trustrag:443`, so a request that originates on the
   VM carries no user identity through serve (row 78, SPEC-GAP-116, review H1).

3. Remove or deny the `funnel` node attribute from every node (review M6, SPEC-GAP-123).  On the free personal
   plan, Funnel requires explicit enablement per node; verify that no node has the attribute set.  Record the
   policy excerpt that shows Funnel is absent or denied:

```json
"nodeAttrs": []
```

   Or, to explicitly deny it:

```json
"nodeAttrs": [
    {
        "target": ["*"],
        "attr": [],
        "deny": ["funnel"]
    }
]
```

   Record the final `nodeAttrs` section here: ____________________________________

4. Enable MagicDNS and HTTPS certificates in **DNS settings** of the admin console.

5. Record the full tailnet policy excerpt (tagOwners, acls, nodeAttrs) in `docs/phases/p8-report.md`.

### 4b — Start Tailscale on the VM

```bash
# Advertise the VM as tag:trustrag.  Tailscale will prompt you to authorize the tag in the admin console.
sudo tailscale up --advertise-tags=tag:trustrag

# Authorize the machine in the admin console if prompted.

# Check key-expiry status (tagged nodes may have key expiry disabled; record either way):
tailscale status --json | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('Self',{}).get('KeyExpiry','not set'))"
# Record the key-expiry state here: ____________________________________________

# Record the ts.net hostname (this is your PUBLIC_HOSTNAME value):
tailscale status --json | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('Self',{}).get('DNSName','').rstrip('.'))"
# Record here: ____________________________________________
```

Choose a machine name in the OCI console (Compute > Edit instance name) and a tailnet name that contain no
personal information — these names appear in public certificate transparency logs (row 75).

---

## Step 5 — Clone the repository

Check out the repository at the exact commit SHA of the phase gate (not a tag or branch name, to prevent
tag/branch-rewriting attacks; review L5):

```bash
cd ~
git clone https://github.com/your-org/talos_2.git trustrag
cd trustrag
# Replace <COMMIT_SHA> with the full 40-character SHA of the gate-A commit:
git checkout <COMMIT_SHA>
git rev-parse HEAD
# Record the output here (must equal <COMMIT_SHA>): ____________________________________________
```

---

## Step 6 — Token file

Perform this step on your local machine, then copy the token to the VM over the Tailscale network.

```bash
# On your local machine: generate and save the subscription token
claude setup-token
# This writes a token to stdout or a file; follow the CLI prompts.
# Save the token value to a local file (not in the repo).
```

On the VM, create the directory and place the token file:

```bash
# Find the uid that the container process runs as (appuser):
docker run --rm trustrag:latest id -u
# Record the uid here: ____________________________________________  (this is <CONTAINER_UID>)

# Create the directory, owned by root, mode 0700:
sudo mkdir -p /etc/trustrag
sudo chmod 700 /etc/trustrag

# Create the token file, owned by the container uid, mode 0400:
# Copy the token from your local machine to a temporary location, then move it.
# Example (from your local machine over tailnet SSH):
#   scp -i ~/.ssh/your-key ./token_file ubuntu@<tailnet-ip>:/tmp/claude_token_tmp
# Then on the VM:
sudo install -o <CONTAINER_UID> -g root -m 0400 /tmp/claude_token_tmp /etc/trustrag/claude_token
rm /tmp/claude_token_tmp

# Verify permissions:
sudo stat -c '%a %U %G %n' /etc/trustrag /etc/trustrag/claude_token
# Expected: 700 root root /etc/trustrag
#           400 <CONTAINER_UID_username_or_number> root /etc/trustrag/claude_token
```

The token is NEVER stored in `.env.cloud`, in an environment variable, or in `docker inspect` output.

---

## Step 7 — Settings file

```bash
cd ~/trustrag
cp .env.cloud.example .env.cloud
chmod 600 .env.cloud
# Edit .env.cloud with your values:
#   SSO_ALLOWED_LOGIN=your-tailscale-login@example.com
#   SSO_ACCOUNT=your-account-username
#   PUBLIC_HOSTNAME=machine-name.tailnet-name.ts.net
#
# NEVER put the token or any key/secret in .env.cloud.
```

---

## Step 8 — Build, create account, start

```bash
cd ~/trustrag

# Build the image:
docker compose -f docker-compose.cloud.yml build

# Create the single allowed account (this must match SSO_ACCOUNT in .env.cloud):
docker compose -f docker-compose.cloud.yml run --rm trustrag python -m src.accounts create <SSO_ACCOUNT>

# Start the container in the background:
docker compose -f docker-compose.cloud.yml up -d

# Check health:
docker compose -f docker-compose.cloud.yml ps
docker compose -f docker-compose.cloud.yml logs --tail=50
```

---

## Step 9 — Configure tailscale serve

Configure `tailscale serve` to proxy HTTPS traffic on the ts.net hostname to the container's loopback port.
Confirm the exact syntax with `tailscale serve --help` (SPEC-GAP-094):

```bash
# Check the available serve syntax on this Tailscale version:
tailscale serve --help

# Target the container's published port (127.0.0.1:7861).
# Preferred: unix-socket target if supported by this version (SPEC-GAP-121);
# otherwise use TCP loopback.
#
# TCP loopback target (always supported):
sudo tailscale serve https / http://127.0.0.1:7861

# Check the serve configuration:
tailscale serve status
# Record the full output here: ____________________________________________
# Verify: HTTPS only, target is http://127.0.0.1:7861, no Funnel line in the output.
```

---

## Step 10 — Remove public SSH ingress

Remove the OCI security list (or NSG) ingress rule for TCP 22 that was added in step 2.  SSH access from this
point forward is via the Tailscale tailnet address:

```bash
# From your local machine (tailnet SSH):
ssh ubuntu@<tailnet-ip>
```

---

## Step 11 — Verification (V1-V9)

Perform all checks in section V below.  Record every command and its output in `docs/phases/p8-report.md`.

**Stop rule (review H2):** any `200` response or the log line `auth.sso_login_succeeded` during V3, V3b, V3c, or
V9 is a failure.  If that happens: set `SSO_MODE=off` in `.env.cloud`, restart the container, and do not proceed
with `private_cloud` mode until the cause is understood and the human decides.

---

## Step 12 — Operations

### Upgrade

```bash
cd ~/trustrag
# Check out the new commit SHA (not a tag or branch):
git checkout <NEW_COMMIT_SHA>
git rev-parse HEAD
docker compose -f docker-compose.cloud.yml build
docker compose -f docker-compose.cloud.yml up -d
```

### Token rotation

1. Generate a new token with `claude setup-token` on your local machine.
2. Copy the new token to the VM over the tailnet (never over public SSH).
3. Replace the file on the VM:
   ```bash
   sudo install -o <CONTAINER_UID> -g root -m 0400 /tmp/new_token /etc/trustrag/claude_token
   rm /tmp/new_token
   ```
4. Restart the container: `docker compose -f docker-compose.cloud.yml restart trustrag`.

### Backup and restore

Data lives in the named volume `trustrag-cloud-data` (ChromaDB + SQLite state).  To back up:

```bash
docker run --rm \
  -v trustrag-cloud-data:/data:ro \
  -v /tmp:/backup \
  python:3.11-slim-bookworm \
  tar czf /backup/trustrag-backup-$(date +%Y%m%d).tar.gz -C /data .
```

Transfer the archive to your local machine over the tailnet.  Store it with mode `0600` or encrypt it.  The
archive does NOT contain the token (the token lives in `/etc/trustrag`, not in the data volume).

**Human gate**: volume deletion is irreversible.  Never run `docker compose down -v`.  To restore, stop the
container, copy the archive back, and extract it into the volume before restarting.

OCI boot-volume backups and custom images of this VM are FORBIDDEN — they capture `/etc/trustrag` and
`/var/lib/tailscale`.  Store backups only on your local machine, encrypted or at mode 0600.

### Revocation

After revoking a Tailscale device or identity-provider account:

```bash
# Disable the account (revokes all sessions immediately):
docker compose -f docker-compose.cloud.yml exec trustrag python -m src.accounts disable <SSO_ACCOUNT>

# Re-enable when the user should be allowed back:
docker compose -f docker-compose.cloud.yml exec trustrag python -m src.accounts enable <SSO_ACCOUNT>

# Alternatively, restart the container to clear all in-memory sessions:
docker compose -f docker-compose.cloud.yml restart trustrag
```

This satisfies review L6 (row 77): a revoked device retains a TrustRAG session until the account is disabled or
the container restarts.

### SSO_DIAGNOSTICS

The diagnostic endpoint (`GET /_trustrag/identity`) is available only when `SSO_DIAGNOSTICS=true`.  It is `false`
by default and should be turned off after completing V3, V4, and V9.  To disable it:

```bash
# In .env.cloud, ensure SSO_DIAGNOSTICS is absent or false, then restart:
docker compose -f docker-compose.cloud.yml restart trustrag
```

### Teardown

**Human gate**: the following commands delete all data permanently.

```bash
docker compose -f docker-compose.cloud.yml down
# Then, only if you want to delete all documents and account data:
docker volume rm trustrag-cloud-data
```

Terminate the OCI instance and delete the boot volume from the OCI console.

---

## V — Manual verification steps (human; record all outputs in docs/phases/p8-report.md)

The rule for V3, V3b, V3c, and V9 (review H2): **any `200` response or `auth.sso_login_succeeded` in container
logs is a failure.  Set `SSO_MODE=off` and do not enable `private_cloud` SSO until the cause is resolved and the
human decides.**

| # | Check | Expected pass |
|---|---|---|
| V1 | From a tailnet device: `curl -sSI https://<PUBLIC_HOSTNAME>/` (no `-k`) | Valid certificate (not expired, issued for `<PUBLIC_HOSTNAME>`), HTTP 200, all `SECURITY_HEADERS` present (`Strict-Transport-Security`, `X-Content-Type-Options`, `X-Frame-Options`, `Content-Security-Policy`, `Referrer-Policy`, `Permissions-Policy`, `Cross-Origin-Opener-Policy`) |
| V2 | On the VM: `sudo ss -tlnp` (record). From a tailnet device: `curl -m 5 http://<PUBLIC_HOSTNAME>/`, `curl -m 5 http://<tailnet-ip>/`, `curl -m 5 -k https://<tailnet-ip>/`, `curl -m 5 http://<tailnet-ip>:7861/`, `curl -m 5 http://<tailnet-ip>:7860/` | `ss` shows the app port on `127.0.0.1:7861` only (not `0.0.0.0`); every curl either times out or is refused (the `-k` HTTPS to the tailnet IP may reach serve but must not return the app — record what it returns) |
| V3 | Set `SSO_DIAGNOSTICS=true` and temporarily `SSO_ALLOWED_LOGIN=forged@example.invalid` in `.env.cloud`, restart. From the owner's device: `curl -H 'Tailscale-User-Login: forged@example.invalid' https://<PUBLIC_HOSTNAME>/_trustrag/identity`. Restore settings and restart. | 403 response with reason `not_allowed` or `duplicate`; check container logs: `auth.sso_refused` present, `auth.sso_login_succeeded` absent. Any 200 or succeeded = FAILURE (SSO stays off) |
| V3b | Same settings as V3; a WebSocket handshake to `wss://<PUBLIC_HOSTNAME>/_stcore/stream` with `Origin: https://<PUBLIC_HOSTNAME>` and the forged `Tailscale-User-Login` header (use a WebSocket client or a browser extension that allows custom headers); then inspect container logs. | No session created; logs show only `auth.sso_refused` (never `auth.sso_login_succeeded`). Any session or succeeded = FAILURE (SSO stays off) |
| V3c | From a tagged or shared-in device (if one exists) repeat V3; otherwise record the tailnet policy excerpt showing such sources have no grant to `tag:trustrag:443` and that a connection attempt from one fails or is refused. | 403 / connection refused; or policy evidence recorded in the report |
| V4 | Restore `SSO_ALLOWED_LOGIN` to your real Tailscale login; restart the container. Owner opens `https://<PUBLIC_HOSTNAME>/` in a browser on a tailnet device. | Signed in as `SSO_ACCOUNT`; the identity header reached the WebSocket; password form is not shown |
| V5 | From a non-tailnet network (e.g. mobile data, a different network): attempt to connect to the VM's public IP on ports 22, 80, 443, 7860, 7861. On the VM: `tailscale funnel status`; record the tailnet policy excerpt showing no `funnel` node attribute. | All ports refused or time out; `funnel status` shows Funnel is not enabled; policy excerpt shows no `funnel` attribute for any node |
| V6 | `sudo stat -c '%a %U %n' /etc/trustrag /etc/trustrag/claude_token`; `docker inspect $(docker compose -f docker-compose.cloud.yml ps -q trustrag) \| sudo grep -cFf /etc/trustrag/claude_token -`; `sudo -u ubuntu cat /etc/trustrag/claude_token` | `700 root /etc/trustrag`, `400 <uid> /etc/trustrag/claude_token`; grep count is `0` (token not in inspect output — it must never be expanded into argv); the `cat` as `ubuntu` fails with "Permission denied" (if the container uid equals the `ubuntu` uid of 1000, record it: SPEC-GAP-125) |
| V7 | `docker compose -f docker-compose.cloud.yml run --rm trustrag python -m src.accounts create second-user` | Refused with the fixed message ("private_cloud mode allows only one account") |
| V8 | `docker version`, `tailscale version`, `git rev-parse HEAD`, `nproc`, `free -g`, `docker stats --no-stream` idle and after one upload + question | Recorded; Docker Engine version includes the loopback-publish fix (>= 20.10.0, SPEC-GAP-127); SHA equals the gate-A commit; resolves SPEC-GAP-105 and SPEC-GAP-106 |
| V9 | Set `SSO_DIAGNOSTICS=true`, restart. Run from the VM host: `curl https://<PUBLIC_HOSTNAME>/_trustrag/identity`. Run from inside the container: `docker compose -f docker-compose.cloud.yml exec trustrag python -c "import urllib.request; print(urllib.request.urlopen('https://<PUBLIC_HOSTNAME>/_trustrag/identity').read())"`. Then set `SSO_DIAGNOSTICS=false` and restart. | Both requests return 403 with reason `missing` or `not_allowed` (the VM node is tagged `tag:trustrag` and carries no user identity through serve; row 78, review H1). Any 200 or `auth.sso_login_succeeded` = FAILURE (SSO stays off) |
