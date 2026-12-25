# Remote connector: claude.ai, iPhone and iPad

This runs the same five read-only tools on a small Linux VM so that Claude on the web, iOS and iPadOS can use them.
claude.ai calls custom connectors from Anthropic's cloud, so the server must be reachable over public HTTPS and
protected by OAuth.

- **Host:** an Oracle Cloud Always Free x86_64 VM running Ubuntu 24.04 (systemd 255). Oracle Linux 9 and the Arm
  (aarch64) shape also work but are secondary.
- **Public URL:** Tailscale Funnel, `https://<machine>.<tailnet>.ts.net`. No inbound port is opened for it.
- **Login:** your GitHub account, checked by numeric user id. Any other account gets 403 and nothing is issued.
- **Approval:** each client that Claude registers must be approved once on the server before it gets anything.
- **Cost:** $0.

Nothing here changes anything at Plaid or Wealthsimple. The server has no tool, route or endpoint that writes.

## How it fits together

```
claude.ai / iOS / iPadOS ──HTTPS──> Tailscale Funnel ──> 127.0.0.1:8765  python -m app.cli serve-http
                                                            ├─ /mcp            MCP Streamable HTTP, bearer token required
                                                            ├─ /.well-known/*  OAuth metadata (RFC 9728, RFC 8414)
                                                            ├─ /register       dynamic client registration (Claude callbacks only)
                                                            ├─ /authorize      -> GitHub login -> approval check -> consent page
                                                            └─ /token          PKCE S256, 1 h access tokens, rotating refresh tokens
```

Your tailnet is shared with another account, so tailnet membership is never treated as a credential. The service
listens on 127.0.0.1 only, and the only way in is the OAuth flow, which ends at your GitHub id and your approval.

Secrets on the server (the Plaid client id, secret and access tokens, the GitHub client secret and the token-signing
key) are systemd credentials. They are encrypted at rest with the host's credential key and decrypted by systemd only
for the service. They are never stored as plaintext files.

## 1. Oracle Cloud account

1. **Upgrade to Pay As You Go.** Console → **Billing & Cost Management** → **Upgrade and Manage Payment** →
   **Upgrade to Pay As You Go**. Always Free resources stay free. The upgrade stops Oracle from reclaiming an idle
   Always Free instance.
2. **Add a $1 budget alert.** **Billing & Cost Management** → **Budgets** → **Create Budget**:
   - Target: your root compartment.
   - Amount: 1 (USD).
   - Alert rule: actual spend, threshold 100 % of the budget, sent to your email.

   Add a second rule at forecast spend if you like. Any charge at all means something is not Always Free.

## 2. The VM

1. **Create the instance.** **Compute** → **Instances** → **Create instance**:
   - Image: **Canonical Ubuntu 24.04** (the tested target). Oracle Linux 9 also works. You need systemd 250 or later.
   - Shape: `VM.Standard.E2.1.Micro` (x86_64, Always Free eligible), the tested target. The Arm shape
     `VM.Standard.A1.Flex` (aarch64) also works; its uv hash in `setup.sh` has not been run on hardware.
   - SSH keys: paste your **public** key. Do not let Oracle generate a password.
2. **Use SSH keys only.** The Ubuntu image already disables password login. Check, and enforce it:

   ```bash
   ssh ubuntu@<public-ip>            # opc@ on Oracle Linux
   sudo sshd -T | grep -E 'passwordauthentication|permitrootlogin'   # expect "no" and "without-password"/"no"
   echo -e 'PasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin no' | \
     sudo tee /etc/ssh/sshd_config.d/90-keys-only.conf
   sudo systemctl reload ssh || sudo systemctl reload sshd
   ```

3. **Close every ingress port except SSH.** Open **Networking** → your VCN → **Security Lists** → default list. Delete
   every ingress rule except TCP 22. Better still, limit port 22 to your home IP. Funnel needs no inbound rule.
4. Install updates and enable automatic security updates:
   - Ubuntu: `sudo apt update && sudo apt full-upgrade -y && sudo apt install -y unattended-upgrades`
   - Oracle Linux: `sudo dnf upgrade -y && sudo dnf install -y dnf-automatic && sudo systemctl enable --now dnf-automatic.timer`

## 3. Tailscale and Funnel

1. Install Tailscale and join your tailnet:

   ```bash
   curl -fsSL https://tailscale.com/install.sh | sh
   sudo tailscale up
   ```

   Do not enable Tailscale SSH (`--ssh`). Someone else's account shares this tailnet.
2. In the Tailscale admin console:
   - **DNS** → enable **MagicDNS** and **HTTPS Certificates**.
   - **Access controls** → allow Funnel for this machine (the `funnel` node attribute). The console offers to add it
     the first time you run `tailscale funnel`.

   While you are there, restrict tailnet access to this machine to your own user. It isn't needed for the connector,
   but it keeps the other account away from its SSH port.
3. Note the machine's name. `tailscale status --self` or the admin console shows `<machine>.<tailnet>.ts.net`. Your
   public URL is `https://<machine>.<tailnet>.ts.net`, and the **connector URL** is that plus `/mcp`.
4. Turn Funnel on. Its target is the local port the service will listen on (default 8765):

   ```bash
   sudo tailscale funnel --bg 8765
   tailscale funnel status          # https://<machine>.<tailnet>.ts.net (Funnel on) -> proxy http://127.0.0.1:8765
   ```

   `--bg` keeps it on across reboots. Funnel serves on port 443 (443, 8443 and 10000 are the only Funnel ports).
   Check the syntax for your version with `tailscale funnel --help`.

## 4. GitHub OAuth App

1. Open GitHub → **Settings** → **Developer settings** → **OAuth Apps** → **New OAuth App**, and fill in:

   | Field | Value |
   | - | - |
   | Application name | `personal-finance-mcp` |
   | Homepage URL | `https://<machine>.<tailnet>.ts.net` |
   | Authorization callback URL | `https://<machine>.<tailnet>.ts.net/oauth/github/callback` |
   | Enable Device Flow | off |

2. Copy the **Client ID**. It is not secret and goes in the env file in step 5.
3. **Generate a new client secret** and keep the page open for step 6. Do not paste it anywhere else.
4. Find your numeric user id. It is the id, not your login name:

   ```bash
   curl -s https://api.github.com/users/<your-login> | grep '"id"'
   ```

The server asks GitHub for no scopes, and it revokes the GitHub token straight after reading your id.

## 5. Install the code

The server has no git checkout and no GitHub credentials. Copy a snapshot of `main` over SSH from the laptop (Git Bash,
in an up-to-date clone):

```bash
git archive --format=tar main | ssh ubuntu@<public-ip> \
  "sudo mkdir -p /opt/personal-finance-mcp && sudo tar -x -C /opt/personal-finance-mcp"
ssh ubuntu@<public-ip>
sudo bash /opt/personal-finance-mcp/deploy/setup.sh
```

`setup.sh` installs uv 0.13.5 only if the download matches the SHA-256 pinned in the script. The x86_64 hash was
checked against a real download on the VM; the aarch64 one comes from the same source but has not been run on
hardware. To change the uv version, update `UV_VERSION` and both hashes together, with hashes verified out of band
(for example `gh attestation verify <file> --repo astral-sh/uv`). A missing or malformed hash stops setup.

`setup.sh` does the following:
- Installs Python 3.12 and uv.
- Creates the unprivileged `pfmcp` user.
- Runs `uv sync --frozen --no-dev` from `uv.lock`.
- Installs the sandboxed unit `personal-finance-mcp.service` and the admin wrapper `/usr/local/bin/pfmcp`.
- Creates `/etc/personal-finance-mcp/env`.

It does not start anything.

The unit's sandbox allows outbound IPv4 and IPv6 (`RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX`, no IP
allow-list), which the service needs for Plaid. The same path carries its only other request: a GET to
`www.bankofcanada.ca` for the public USD/CAD rate behind cash estimates. Set `FX_ENABLED=false` in the env file to
make Plaid the only outbound connection.

Edit the settings:

```bash
sudo nano /etc/personal-finance-mcp/env
# PUBLIC_URL=https://<machine>.<tailnet>.ts.net   (no path, no trailing slash)
# GITHUB_CLIENT_ID=<from step 4>
# GITHUB_ALLOWED_USER_ID=<numeric id from step 4>
```

To update later, repeat the `git archive` line, re-run `setup.sh`, then `sudo systemctl restart personal-finance-mcp`.
A restart cuts off requests that are still open after 5 seconds, and systemd kills the old process if it has not
exited after 20, so the stop takes seconds, not the 90 it once did.

## 6. Store the secrets

The service will not start until all five credentials exist.

**GitHub client secret and signing key** (on the VM):

```bash
cd /opt/personal-finance-mcp
sudo deploy/import-credential.sh github_client_secret            # paste; input is hidden
sudo deploy/import-credential.sh token_signing_key --generate    # 32 random bytes, never shown
```

**Plaid keys and the existing production access token: move them, do not relink.** Relinking would use another of
the 10 Production Trial slots. Instead, seal the keychain contents on the laptop to a one-time key made on the VM.
Only ciphertext ever leaves the laptop, so it does not matter where it is shown, piped or pasted. The cipher is
X25519 with HKDF-SHA256 and AES-256-GCM, from the `cryptography` package that is already locked.

1. On the VM, make the one-time key. Its private half is stored as an encrypted credential; only the public half is
   printed:

   ```bash
   sudo pfmcp bundle-key
   # Public key for export-bundle --to ...:
   # pfmcp-pub-1:3vQ...            <- copy this line
   ```

2. On the laptop, in the repo, with `PLAID_ENV=production` in `.env`, seal and send the bundle. `export-bundle`
   refuses to run without `--to`. Git Bash or PowerShell both work:

   ```bash
   py -3.12 -m uv run python -m app.cli status        # expect: plaid_env production, linked items: 1
   py -3.12 -m uv run python -m app.cli export-bundle --to pfmcp-pub-1:3vQ... | ssh ubuntu@<public-ip> "sudo pfmcp import-bundle"
   ```

   The pipe relies on the default `ubuntu` (or `opc`) user having passwordless sudo, as on Oracle's images. Without
   it, run `export-bundle --to ...` alone, copy the single `pfmcp-sealed-1:...` line it prints, then run
   `sudo pfmcp import-bundle` in an SSH session and paste the line. Both sides print the item's short id, so you can
   check they match.

3. Check on the VM:

   ```bash
   sudo pfmcp status                                   # plaid_env production, keys stored yes, linked items: 1
   sudo ls -l /etc/credstore.encrypted/personal-finance-mcp/   # five files, root-only, encrypted
   ```

`import-bundle` decrypts with the one-time key. It writes `plaid_client_id`, `plaid_secret_production` and
`plaid_items_production` with `systemd-creds encrypt`, then deletes the one-time key, so a stray copy of the
ciphertext is useless afterwards. If the key is lost or the import fails, run `bundle-key` again and re-export.

**The moved item keeps its products.** It was linked when Link also asked for `transactions`, so its consent still
covers cash and chequing activity, although the server never calls the Transactions endpoints. After the move, run
the `health` tool from Claude (or `sudo pfmcp status`) and look at `products`. The only way to drop `transactions`
is to relink, which uses another Trial slot.

The laptop keeps its copy, so the local stdio server still works. Both copies are the same Plaid item, and
`unlink` on either machine revokes it for both.

**Linking on the server instead, only if there is no token to move.** This creates a new Item and uses a Trial slot.

```bash
ssh -L 8766:127.0.0.1:8766 ubuntu@<public-ip>
sudo pfmcp link --port 8766        # open the printed http://127.0.0.1:8766/... URL in the laptop's browser
sudo systemctl restart personal-finance-mcp   # the service reads credentials only when it starts
```

Restart the service after any change to the credentials: `import-bundle`, `link`, `unlink` or
`import-credential.sh`.

## 7. Start and check

```bash
sudo systemctl enable --now personal-finance-mcp
systemctl status personal-finance-mcp
journalctl -u personal-finance-mcp -n 50
curl -s https://<machine>.<tailnet>.ts.net/.well-known/oauth-protected-resource/mcp
# {"resource":"https://<machine>.<tailnet>.ts.net/mcp","authorization_servers":["https://<machine>.<tailnet>.ts.net"],...}
curl -si https://<machine>.<tailnet>.ts.net/mcp -X POST | head -5   # HTTP 401 with WWW-Authenticate: Bearer ... resource_metadata=...
```

If the service fails to start with a `MemoryDenyWriteExecute` or `SystemCallFilter` error in the journal, comment
out that one line in `/etc/systemd/system/personal-finance-mcp.service`, run `sudo systemctl daemon-reload`, and
restart. Keep the other sandbox lines.

**Deploy gate: check that real client addresses arrive.** Per-address limits need the client's address, which Funnel
passes in `X-Forwarded-For`. uvicorn trusts that header from 127.0.0.1 only. Without it every caller would look like
127.0.0.1, and a stranger could rate limit your sign-ins and tool calls. So the server refuses such requests: every
request without a forwarded address gets `503 misconfigured_proxy`, except `/mcp` calls with a bearer token that
authenticates (those are limited per OAuth client only). After the first requests from outside (the `curl` lines
above, run from the laptop), check the journal:

```bash
journalctl -u personal-finance-mcp | grep "misconfigured proxy"
```

**If this appears, do not go live.** Fix the Funnel target to `http://127.0.0.1:8765` (`sudo tailscale funnel --bg
8765`, then `tailscale funnel status`), restart the service and check again. `REQUIRE_FORWARDED_FOR=false` in the env
file turns the check off; use it only to test the server directly on the VM, never behind Funnel.

## 8. Add the connector in Claude, with the one-time approval

1. In claude.ai, open **Customize → Connectors** (in older layouts, **Settings → Connectors**) → **Add custom
   connector**.
   - Name: `Personal finance`.
   - URL: `https://<machine>.<tailnet>.ts.net/mcp`. It must match `PUBLIC_URL` + `/mcp` exactly.
   - Leave the OAuth client ID and secret empty. If asked how Claude identifies itself, choose **Register
     automatically** (Dynamic Client Registration).
2. Click **Connect**. Sign in to GitHub and authorize the OAuth App.
3. The first time, you land on **New connection needs approval** at `/oauth/pending`. It shows the time the client
   registered and an 8-character **fingerprint**. Nothing has been issued yet. Keep that browser tab open. On the VM:

   ```bash
   sudo pfmcp list-clients                 # the new client: status pending, registered just now
   sudo pfmcp approve-client <fingerprint>
   ```

   Only approve if you just clicked Connect in your own claude.ai. Someone else can register a client by adding your
   URL to their claude.ai account and sending you the sign-in link. The approval step stops their Claude from getting
   your data. Pending requests expire after 30 minutes.
4. **Reload the approval page** in the same browser. It now shows the consent page: the client's name, fingerprint
   and registration time, and a reminder to continue only if you just clicked Connect yourself. Click **Allow**, and
   the browser goes back to claude.ai with the connection made.

   This works whether or not Claude would reuse its registration. The waiting sign-in is tied to that browser by a
   cookie, so nobody else can complete it. If the tab was closed, click **Connect** in Claude again instead. If
   Claude registers a new client then, approve the new fingerprint too.
5. The connector appears in the Claude apps on iPhone and iPad signed in to the same account, with nothing to set up
   there. In a chat, turn it on from the **+** menu → **Connectors**. Under **Customize → Connectors** you can mark
   the tools **Always allow** or keep approving each call.

**If adding the connector stalls.** Registration is public, so a flood of registrations from elsewhere can use up the
per-network or daily registration limits, and adding or re-adding the connector then fails with "too many requests"
for a while. An existing connection is not affected: its client is already registered and its calls are limited per
client. Wait (the limits are per hour and per day), or run `sudo pfmcp list-clients` to see what registered, revoke
anything that is not yours, and try again.

Claude registers a new client whenever the connector is added again. Approve each one the same way, and revoke old
ones with `sudo pfmcp revoke-client <fingerprint>`. Approved and revoked clients count toward a cap of 50
(`list-clients` shows how many are used), and only revoking makes room. Pending ones expire after 30 minutes, and
at most 20 wait at once, the oldest giving way.

## 9. Daily link check (email alert)

Plaid links to Canadian institutions are credential-based, so Wealthsimple can ask for a fresh sign-in at any time
(`ITEM_LOGIN_REQUIRED`), and nothing on Plaid's side warns you first. A timer on the VM checks every linked item once a
day at 13:00 UTC and emails you from your own Gmail to the same address when:

- an item needs you (a re-login or another `ITEM_` error): at once, with the `link --update` command to run on the
  laptop;
- another error (an outage, a timeout) is still there on the next day's run;
- the data is over 72 hours old with no error, which means Plaid's background refresh is quietly failing.

An unchanged problem is emailed again every 3 days, and you get one "working again" email after it clears. Emails hold
the short item id, institution, error code, data age and the fix command only, never balances, holdings or tokens.

1. Turn on 2-Step Verification for the Google account, then create an app password (Google Account, Security, App
   passwords). It is a 16-letter code that can read and send your mail (not change your account), so it is stored only as an
   encrypted credential on the VM; revoke it there at any time.
2. Store the address and app password, then send a test:

   ```bash
   sudo pfmcp set-alert-email
   sudo pfmcp check-links --test
   ```

3. Start the timer and see what it would send today:

   ```bash
   sudo systemctl enable --now personal-finance-mcp-alert.timer
   sudo pfmcp check-links --dry-run
   systemctl list-timers personal-finance-mcp-alert.timer
   ```

`journalctl -u personal-finance-mcp-alert` shows each run. Fixing a re-login happens on the laptop, which keeps its copy
of the access token; update mode leaves the token unchanged, so the VM needs nothing afterwards.

## Operating it

- **Audit log:** `/var/lib/personal-finance-mcp/audit.log`, JSON lines. It records:
  - tool calls: tool name, time and OAuth client id only, never arguments or results;
  - OAuth events: registration, login allowed or denied (with the denied GitHub id), consent, token issue, refresh,
    refresh-token reuse inside the grace window (`refresh_reuse_in_grace`) and reuse that revoked a login
    (`refresh_reuse_revoked`). `sudo grep -c refresh_reuse /var/lib/personal-finance-mcp/audit.log` shows how
    often Claude races itself.
- **Tokens:**
  - Access tokens last 1 hour.
  - Refresh tokens rotate on every use and last 30 days, and you sign in again after 90 days at most.
  - Claude refreshes both ahead of expiry and on a 401, so two refreshes can present the same token at once. A used
    refresh token presented again within 20 seconds (`REUSE_GRACE` in `app/auth.py`) gets a fresh pair in the same
    login instead of an error. After 20 seconds, reusing it revokes that whole login and returns `invalid_grant`.
    The trade-off: someone who stole a refresh token and uses it within 20 seconds of the owner's Claude also gets
    tokens, where before the race would have ended the login for both. The 90-day cap still applies.
  - Authorization responses (the redirect back to Claude after consent, and `access_denied`) carry `iss`, the
    issuer from the metadata (RFC 9207), and the metadata says so with
    `authorization_response_iss_parameter_supported`. The SDK's own early errors from `/authorize` (for example a
    wrong `resource`) do not carry it.
  - A code works once. Replaying it revokes the tokens it issued, and a wrong PKCE verifier destroys it.
  - Codes and tokens are stored only as HMAC digests keyed by the signing key.
- **Limits:**
  - Request bodies are capped at 64 KiB, and the whole body must arrive within 10 seconds (else 408).
  - At most 4 requests without a bearer token can be in flight at once from one address (/24 for IPv4, /64 for IPv6;
    else 429).
  - Requests without a forwarded client address get 503 (see the deploy gate in step 7).
  - Rate limits come in two layers (over a limit gives 429). The model is in the `RateLimiter` docstring in
    `app/remote.py`.
    - **Layer 1, every request, before any database work:**
      - 600 requests per minute per exact address, plus a per-endpoint limit for that address: 10 registrations an
        hour, 30 sign-in requests a minute, 60 token requests a minute.
      - A flood backstop of 6000 a minute per network (/24 or /64). Neighbours on a shared network never share the
        per-address limits.
    - **Global:** 200 registrations a day in total, counted only after the address passed its own limit.
    - **Layer 2, only after authentication:**
      - 120 MCP requests a minute per OAuth client, and 60 a minute per address for MCP requests without a valid
        token.
      - 30 successful token grants a minute per client.

      A `client_id` that has not been authenticated never selects a bucket.
  - Sign-ins in progress are capped at 2 per client, 5 per address and 50 in total. A stranger's sign-ins never push
    out one for an approved client.
- **Errors:** clients see only a short error code, never a traceback. The access log is off because query strings
  carry OAuth state and GitHub codes.

## Revoke everything

Do as many of these as the situation needs. Each one alone cuts Claude off.

1. **Remove the connector:** claude.ai → **Customize → Connectors** → the connector → **Remove**.
2. **Revoke the OAuth clients and their tokens:** `sudo pfmcp revoke-client <fingerprint>` for one, or
   `sudo pfmcp revoke-client --all` for every client. To start from nothing, stop the service and delete
   `/var/lib/personal-finance-mcp/oauth.db`.
3. **Rotate the signing key.** This invalidates every token and every confidential client's secret at once:

   ```bash
   sudo /opt/personal-finance-mcp/deploy/import-credential.sh token_signing_key --generate
   sudo systemctl restart personal-finance-mcp
   ```

   It does **not** undo the approval of public clients, and Claude registers as a public client. An approved Claude
   client could sign in again, though only through your GitHub login. So pair the rotation with step 2.
4. **Rotate the GitHub secret:**
   1. On GitHub, open the OAuth App and click **Generate a new client secret**.
   2. Run `sudo /opt/personal-finance-mcp/deploy/import-credential.sh github_client_secret` and restart the service.
   3. Delete the old secret on GitHub.

   To shut the door completely, delete the OAuth App instead.
5. **Revoke the Plaid item.** `sudo pfmcp unlink` lists the items. `sudo pfmcp unlink <short-id>` calls Plaid
   `item_remove`, which kills the token on the laptop too, and deletes it from the credentials. Then restart the
   service and check the Plaid dashboard and [my.plaid.com](https://my.plaid.com). On the Trial plan the slot stays
   used.
6. **Stop public access:**

   ```bash
   sudo tailscale funnel --https=443 off     # or: sudo tailscale funnel reset
   sudo systemctl disable --now personal-finance-mcp
   ```

7. **Remove the data:**

   ```bash
   sudo rm -rf /etc/credstore.encrypted/personal-finance-mcp /var/lib/personal-finance-mcp
   ```

   Terminate the VM if you no longer need it.
