# ELI Teams • private pilot

The browser edition stores projects in IndexedDB in the current browser. The optional team service adds authenticated, shared audio saves. The desktop service remains independent. Use separate data directories.

## Start a local test

Use Python 3.11+ in a virtual environment. Install the hash-pinned hosted bundle (`requirements-hosted.lock.txt`, compiled from `requirements-hosted.txt`). Set ELI_REGISTRATION to a random private registration code. The server listens on loopback port 8754.

```sh
python3 -m pip install --require-hashes --no-deps -r requirements-hosted.lock.txt
export ELI_REGISTRATION="$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))')"
printf '%s\n' "$ELI_REGISTRATION"
python3 main.py --mode hosted --check
python3 main.py --mode hosted
```

`python3 hosted.py` remains supported as a thin wrapper calling the same startup path.

Open http://127.0.0.1:8754 and create an owner account using the code. Restart without ELI_REGISTRATION to disable new owner registration. Members join using the owner's one-time code within 24 hours. Users sign in with their username and password. Device sessions last seven days and can be revoked from Teams. Keep your account credentials safe. There is no automated account recovery.

Choose a beat and press Load team to recall an existing project before editing. Save checks the revision to prevent overwriting another person's work. Download a portable copy if a save conflicts. The team service shares samples, sequences, vocal takes and clip references. Video originals remain browser-local. Collaborators must import their own copy of each video. Team saves are limited to 80 MiB per request. Projects default to ~/ELITeams. Set ELI_TEAM_HOME to relocate the service. Back up that entire directory, including the account database, using private encrypted storage.

## Billing and deployment

This is a single-server pilot. The example Community tier allows five projects. Studio removes that limit. No price is hardcoded. Stripe Checkout and the customer portal appear only after configuring a price. Use test credentials for ELI_STRIPE_KEY, ELI_STRIPE_PRICE and ELI_STRIPE_WEBHOOK. Route signed customer.subscription.created, updated and deleted events to /webhook and configure the Stripe portal. Set ELI_TEAM_ORIGIN to the exact https origin without a trailing slash behind a TLS reverse proxy. Never expose the desktop service. No cloud infrastructure is provisioned by this code.

Before public registration, complete a security review, add account recovery, per-user throttling, storage quotas, member offboarding, billing lifecycle tests and monitored backups. This pilot uses browser sessions instead of hardware-bound licenses. Reload for client updates. No automatic native updates or continuous live co-editing.

## Checks

Run tests/team_smoke.py with the repository on PYTHONPATH, Playwright installed and CHROME set to your Chromium executable. It starts an isolated server and tests per-pad audio output, team save/recall, stale revision rejection, cross-team isolation and device revocation. No Stripe or AWS requests are required.
