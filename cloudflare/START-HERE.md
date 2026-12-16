# ELI V53 Studio · Cloudflare release

Target domain **eliworkstation.com**. This is a Cloudflare Workers project with static assets and an optional Stripe checkout API. Extract the whole ZIP. Do not upload the archive as a Pages-only site. Pages-only hosting omits the subscription API.

## Publish the workstation

1. Install Node.js 24 LTS (22.19 or newer also works) with npm. Open a terminal in the extracted directory.
2. On Windows run Deploy-Windows.cmd. On macOS or Linux run `sh Deploy-Mac-Linux.command`. Both run npm ci, a mock billing test and a Wrangler deployment dry run. The login step opens Cloudflare in your browser.
3. Check the account and Worker name before typing DEPLOY. This publishes or updates eli-v53-studio. Save the workers.dev URL and test it before changing DNS.
4. Verify playback, kit loading and browser save/recall over HTTPS. Open /api/plan and check for 16 tracks. If the site shows an error, check that public/index.html, public/assets, worker.mjs and wrangler.jsonc remain together.
5. Only after verifying that eliworkstation.com is active in your Cloudflare account and that no existing site will be displaced, run `node domain.mjs`, review wrangler.domain.jsonc, then run `npx wrangler deploy --config wrangler.domain.jsonc`. Use that config for subsequent updates. This targets only the apex. Test https://eliworkstation.com and its /api/plan endpoint. Domain registration is separate.

For CI, this repository includes `.github/workflows/deploy.yml`. Every push and pull request runs the Python tests, the clock test, the mock billing test and a Wrangler dry run. Pushes to main also publish to workers.dev once you add two repository secrets under Settings → Secrets and variables → Actions: CLOUDFLARE_API_TOKEN (a token using the Edit Cloudflare Workers template) and CLOUDFLARE_ACCOUNT_ID. Until both exist the deploy job is skipped. You can add required reviewers to the production environment if you want to approve each deployment. From a terminal, `npm ci`, `npm test`, `npm run check` and `npm run publish:eli` build public/ from ../ELI.html automatically. Keep secrets out of this directory. To roll back, use the previous known-good deployment in Workers & Pages.

## Turn on Studio billing

Free gives everyone 16 tracks. Studio unlocks 64. Without both a Stripe key and a monthly price, the site stays free with checkout disabled. The separate Python team server is not deployed by this Worker.

### Try it without charging anyone

1. Publish the Worker first. Use a test site that customers cannot reach, not a store accepting real orders. Open a terminal in this folder, the one containing `setup.mjs`. If you are starting from source, run `npm ci` and `npm run check` first.
2. In Stripe, switch to a sandbox or test mode. Find the customer portal settings, enable payment-method updates and subscription cancellation, choose when cancellations take effect and save. Set your business information and return address. Repeat these settings separately in live mode. Use an account dedicated to ELI if possible: the portal can show other purchases by the same Stripe customer.
3. Run `node setup.mjs products`. Check the Cloudflare account and Worker name. At the hidden prompt, paste your **test** Stripe secret key. Nothing will appear as you type. Never paste a key into a command, support message, screenshot, repository or public file.
4. Press Enter to accept each suggested amount, or enter whole US cents (for example, 500 means $5.00). The first two prices renew monthly and yearly. Lifetime is one payment. Enter the full HTTPS address of your own ELI site for automatic payment notifications, or leave it blank to skip. The helper adds `/api/webhook`. Use notifications for lifetime access so payment can be recorded even if the buyer closes the checkout tab.
5. Check the amounts, address and account. Type `CONNECT` to create or reuse the ELI Studio product and prices. The helper prints the price IDs and sends them and the key to Cloudflare as Worker secrets. It saves the webhook signing secret when creating a new endpoint. Allow the setup to finish before testing. A repeat run with the same prices reuses them. If a price differs, the helper stops rather than replacing it. Changing a configured price ID can disconnect existing subscriptions.
6. Open `/api/plan` on the test site. Look for `ready: true`, 16 tracks and the expected amounts in cents. Choose Upgrade in Tracks. Check the price, interval and Stripe test indicator. Pay using Stripe's test payment details, not a real card. Return to the same browser and confirm 64 tracks. Copy the restore key and save it privately.
7. Test restoring in another browser, opening Billing, updating a payment method, canceling and reloading. Access lasts until the paid period ends if cancellation is scheduled. Past-due and ended subscriptions do not unlock 64 tracks. Test each offer with a separate test buyer. For lifetime, also check successful delivery of the payment event in Stripe. A buyer who closed the tab before returning will need help getting their restore key.

### Move to real payments

1. Before accepting orders, confirm your prices, portal settings, customer support address, refund policy and taxes in Stripe live mode. Keep checkout away from customers while switching modes: each Cloudflare secret updates separately. Never test by replacing a working store's live keys with test keys.
2. For stable restore keys, generate a long random password in a password manager. Run `npx wrangler secret put ELI_LICENSE_SECRET` and paste it at the prompt **before the first real purchase**. Keep a secure backup. Without this optional setting, rotating the Stripe key invalidates signed browser cookies and restore keys. Changing this setting also invalidates existing keys.
3. Repeat `node setup.mjs products` with your live Stripe key. Type `LIVE` only when you intend to use real payments. Recheck all prices and enter your production HTTPS address before typing `CONNECT`. Do not reuse test prices or the test webhook secret. If the endpoint already exists, verify it accepts `checkout.session.completed` and `checkout.session.async_payment_succeeded` and use `npx wrangler secret put ELI_STRIPE_WEBHOOK` to store its signing secret from the correct Stripe mode.
4. Verify the live plan amounts and portal, then complete an authorized live purchase and recovery check before advertising. Review refunds and disputes manually. For refunded lifetime purchases, remove the customer’s `eli_lifetime` metadata flag in Stripe after confirming the refund. Check for pending webhook deliveries before doing this.
5. Optional: create promotion codes in Stripe. For a trial, run `npx wrangler secret put ELI_TRIAL_DAYS` and enter the number of days (1 to 730, or 0 to turn it off). Only monthly and yearly checkouts without previous subscription history on the identified customer qualify. The site cannot recognize every repeat buyer across new browsers or separate Stripe accounts. A duplicate warning does not cancel anything. Check the customer's Stripe records before acting.

For an existing monthly price only, use `npm run billing` instead of the products helper. Type `CONNECT` and enter the monthly price ID and matching Stripe secret when asked. It does not remove previously configured yearly or lifetime prices. The secret names are `ELI_STRIPE_PRICE`, `ELI_STRIPE_PRICE_YEAR`, `ELI_STRIPE_PRICE_LIFETIME` and `ELI_STRIPE_KEY`. Omit optional prices you do not sell.

### Help a buyer restore access

1. Ask the buyer to use Restore before buying again. Their private key works in another browser, even in lowercase. It provides access to Studio and the billing portal. It is not printed on invoices. Signing out clears the browser cookie but does not cancel payments, invalidate the key or transfer projects.
2. If the key is lost, first verify the buyer through the original billing email and purchase details in Stripe. Do not rely on a customer ID or an email someone merely claims to own. In a private terminal run `node setup.mjs key`. Enter the exact Stripe customer ID or email, then the same Stripe key used by the site. For email matches, review the subscription states and choose the correct customer ID. Enter the same optional license secret if configured; otherwise leave that prompt blank.
3. Share only the resulting restore key through a verified private channel. Never share the Stripe or license secret. This reproduces the same key, not a replacement for a compromised key. Access is rechecked against Stripe at launch; the browser's track limit is not copy protection.

## Studio controls

Tracks starts with 16 independent tracks. Each has 16 pads and its own kit, pan, level, mute and solo. The expansion exposes four pages of 16 tracks. Click a cell to toggle the selected pad. HIT sets touch velocity. MASTER starts at +6 dB with soft limiting in AudioWorklet. Start with your speaker level low. Import numbered WAVs or a ZIP of audio in Kits. Use MIDI Learn, per-track channel and gate, CC, clock and Type 1 export under MIDI. Hardware displays permitted inputs, outputs, connected devices, engine activity and four skins. Host temperature and drive space require the desktop edition. Save a portable copy for backup. Browser storage and video assets remain device-local.
