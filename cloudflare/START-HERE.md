# ELI V53 Studio · Cloudflare release

Target domain **eliworkstation.com**. This is a Cloudflare Workers project with static assets and an optional Stripe checkout API. Extract the whole ZIP. Do not upload the archive as a Pages-only site. Pages-only hosting omits the subscription API.

## Publish the workstation

1. Install Node.js 24 LTS (22.19 or newer also works) with npm. Open a terminal in the extracted directory.
2. On Windows run Deploy-Windows.cmd. On macOS or Linux run `sh Deploy-Mac-Linux.command`. Both run npm ci, a mock billing test and a Wrangler deployment dry run. The login step opens Cloudflare in your browser.
3. Check the account and Worker name before typing DEPLOY. This publishes or updates eli-v53-studio. Save the workers.dev URL and test it before changing DNS.
4. Verify playback, kit loading and browser save/recall over HTTPS. Open /api/plan and check for 16 tracks. If the site shows an error, check that public/index.html, public/assets, worker.mjs and wrangler.jsonc remain together.
5. Only after verifying that eliworkstation.com is active in your Cloudflare account and that no existing site will be displaced, run `node domain.mjs`, review wrangler.domain.jsonc, then run `npx wrangler deploy --config wrangler.domain.jsonc`. Use that config for subsequent updates. This targets only the apex. Test https://eliworkstation.com and its /api/plan endpoint. Domain registration is separate.

For CI, this repository includes `.github/workflows/deploy.yml`. Every push and pull request runs the Python tests, the clock test, the mock billing test and a Wrangler dry run. Pushes to main also publish to workers.dev once you add two repository secrets under Settings → Secrets and variables → Actions: CLOUDFLARE_API_TOKEN (a token using the Edit Cloudflare Workers template) and CLOUDFLARE_ACCOUNT_ID. Until both exist the deploy job is skipped. You can add required reviewers to the production environment if you want to approve each deployment. From a terminal, `npm ci`, `npm test`, `npm run check` and `npm run publish:eli` build public/ from ../ELI.html automatically. Keep secrets out of this directory. To roll back, use the previous known-good deployment in Workers & Pages.

## Studio subscription pilot

The default is 16 tracks. Checkout is off until configured. No live payment or pricing is included. In Stripe test mode, prepare a recurring price and configure the customer portal. After deployment run `npm run billing` in this directory. Enter CONNECT, then the test recurring price ID and test secret through Wrangler's interactive prompts. Use test credentials first. Click Tracks → Upgrade, verify the amount and interval and finish test checkout in the same browser. Test returning access, cancellation and the Billing portal. No secret belongs in public/.

This pilot rechecks subscription state on load. The browser holds an HTTP-only checkout cookie. Losing cookies or changing devices loses the link to that purchase. A subscription can remain active after cookie loss. Do not launch paid sales until account recovery, server-enforced entitlements, duplicate purchase prevention and live payment testing are complete. Client controls alone do not protect premium software. The separate Python team server is not deployed by this Worker.

## Studio controls

Tracks starts with 16 independent tracks. Each has 16 pads and its own kit, pan, level, mute and solo. The expansion exposes four pages of 16 tracks. Click a cell to toggle the selected pad. HIT sets touch velocity. MASTER starts at +6 dB with soft limiting in AudioWorklet. Start with your speaker level low. Import numbered WAVs or a ZIP of audio in Kits. Use MIDI Learn, per-track channel and gate, CC, clock and Type 1 export under MIDI. Hardware displays permitted inputs, outputs, connected devices, engine activity and four skins. Host temperature and drive space require the desktop edition. Save a portable copy for backup. Browser storage and video assets remain device-local.
