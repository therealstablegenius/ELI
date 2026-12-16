# ELI V53 Studio · SaaS release 0.3

**Howard Rice Media · Kansas City, Missouri**

This package runs the public ELI cover, 16-pad workstation and private project service on Cloudflare Workers. The Kansas City artwork is in `public/assets/eli-cover.webp`. The complete browser studio is in `public/index.html`. Extract the entire archive. The Worker must run for accounts and projects to work. A static Pages upload alone serves only the instrument.

## What a customer can do

- Choose **Open studio** and play immediately. **Save** writes to the current browser. **Disk → Portable copy** downloads a project to keep independently.
- Once sign-in is configured, choose **Projects**, sign in, open the studio and select **Cloud → Save to cloud**. Only explicitly selected saves transfer to the server. Reopen them on a second device with the same account and deployment.
- Free accounts have 16 tracks and five project slots. Studio has 64 tracks and 100 slots. These are initial service limits in `service.mjs`. Both use a 12 MiB limit per serialized project including base64 WAV data. Video edits sync as references. Keep a separate copy of all original clips.
- Updating a project checks its revision. If another device already saved, use **Save as new** or download a copy before reopening. Updates replace the last cloud copy. Keep backups. Delete permanently removes a project from the account.
- Under **Plans**, eligible accounts can activate 64 tracks. After a downgrade a customer can still download their larger projects. Cloud limits are checked server-side. The browser audio code is delivered to each visitor.

## Deploy the independent Cloudflare edition

1. Use Node.js 24 LTS (22.19 or newer also works), a Cloudflare account with Workers, D1 and R2 available, and permission to deploy and manage these resources. Review the account and plan before creating storage. Keep the bucket private. Use a test account first.
2. On Windows run **Deploy-Windows.cmd**. On macOS or Linux run `sh Deploy-Mac-Linux.command`. The equivalent commands are `node build.mjs`, `npm ci`, `npm test`, then `npm run setup`. From the GitHub checkout run these inside `cloudflare/`. The ZIP already contains a prebuilt front end.
3. Setup checks the Worker and opens Cloudflare login. Verify the displayed account. Typing **DEPLOY** publishes or updates `eli-v53-studio`, provisions or reuses the configured D1 database and R2 bucket, then runs `wrangler d1 migrations apply DB --remote`. Confirm the migration when prompted. Retain any resource IDs Wrangler writes back to the config. If an existing resource is already populated, review its identity and take a backup first.
4. Verify the workers.dev URL in guest mode. Check the artwork, pads, **Play**, **Disk**, and **Plans**. The endpoint `/api/eli/session` should report a signed-out visitor with 16 tracks. No credentials are packaged.
5. For **eliworkstation.com**, confirm the active zone and verify that the apex can be used without displacing another service. Run `node domain.mjs`, review `wrangler.domain.jsonc`, then run `npx wrangler deploy --config wrangler.domain.jsonc`. Keep this config for subsequent custom-domain releases. The supplied social cover URL targets the apex domain. Choose a canonical hostname before enabling sign-in.

## Turn on customer accounts

1. In Cloudflare Zero Trust, create a self-hosted Access application for `eliworkstation.com/account` on the production hostname. Keep the homepage and studio public. Set a suitable identity provider, an allow policy and a short session duration. Start with test users. Users not covered by that policy will not be able to sign in.
2. Run `npm run access`. Type **ACCESS** and enter the team **slug** only, then the application's **AUD** tag. The Worker uses `ELI_ACCESS_TEAM` and `ELI_ACCESS_AUD` to verify the signed user assertion with that team's keys. It stores an expiring assertion in a secure HttpOnly cookie scoped to the workspace API. An issued assertion can remain valid until it expires. The sign-out action clears the API cookie and starts Access logout.
3. Verify **Projects** with two different accounts and browsers. Test a save, a second-device open, a stale update, downloads, sign-out and deletion of a disposable beat. The separate hosted edition uses its own platform identity and database. To move beats between deployments, use **Disk → Portable copy**, then **Open** and **Cloud**.
4. Confirm the bucket is private and set backup, monitoring, throttling, recovery and orphan-object cleanup policies before opening a paid service. Each save stages a new object before switching the database pointer. Interrupted writes and storage errors can leave unreachable objects.

## Enable payments only when ready

No price, live payment key or live transaction is supplied. Configure a recurring Stripe test price and customer portal in the same test environment. Run `npm run billing` and type **CONNECT**. Supply the price ID and matching server key only through the Wrangler secret prompts for `ELI_STRIPE_PRICE` and `ELI_STRIPE_KEY`. Keep these values out of HTML, chat, Git and ZIP files. The separate hosted edition uses its own runtime secret settings.

Validate Checkout, customer portal, renewal, failed payment, cancellation, return on another device and downgrade in Stripe test mode. Account entitlements use server-side subscription status, refreshed on demand and cached for up to a minute on ordinary checks. A failed lookup leaves paid writes unavailable until verification succeeds. **Refresh** requests a new check. An open Checkout session is reused across devices. There is no webhook-based reconciliation job in this build. Confirm pricing, terms, tax handling, privacy, support and refunds before enabling live keys. No automatic account transfer occurs between deployments.

## Maintenance

Run `npm test` for the generated beat, two-account isolation, revision conflicts, plan caps, simulated Stripe and signed Access tests. Run `npm run check` for a deployment dry run. For local work run `npm run preview`. Access sign-in requires the configured production hostname. Protect backups and use Cloudflare's deployment history to roll the code back if necessary. Preserve customer data during rollbacks.


## GitHub Actions

The GitHub checkout includes `.github/workflows/deploy.yml`. Tests cover Python, the audio clock, accounts, simulated billing and a Worker dry run. The workflow targets workers.dev after pushes to main if both `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` are configured. Scope the token to your selected account and the Worker, D1 and R2 operations in the deployment script. Review your production environment protection before adding credentials. No credentials belong in source. The custom-domain config is separate.
