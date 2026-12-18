# Aivatar commercial deployment

Channel Studio now contains the local implementation for voice previews, assisted scene direction,
licensed local music selection, selectable transitions, a workspace credit ledger, and Stripe
checkout and fulfillment.

## Local mode

Local mode is deliberately single-user. On first API start it creates a local workspace, an owner
member, and a development credit balance. It does not send invitations or create payment sessions.
Use the Channel Studio controls to preview a configured voice, suggest scene direction, choose music
from `AIVATAR_MUSIC_CATALOG_DIR`, and select a transition before rendering.

## Stripe setup

Set these server-side values in the deployment secret manager, never in the browser or repository:

```dotenv
AIVATAR_PUBLIC_BASE_URL=https://studio.example.com
STRIPE_SECRET_KEY=sk_test_...
STRIPE_WEBHOOK_SECRET=whsec_...
STRIPE_PRICE_ID=price_monthly
STRIPE_CREDIT_PRICE_ID=price_pack
STRIPE_MONTHLY_CREDITS=0
STRIPE_PACK_CREDITS=0
AIVATAR_RENDER_CREDITS_PER_MINUTE=0
AIVATAR_MUSIC_CATALOG_DIR=/var/lib/aivatar/music
```

1. Create a monthly recurring Stripe Price and a one-time pack Price in Stripe's test environment. Set positive allotments for the offers you intend to enable. Set a positive render rate when you are ready to meter deliveries.
2. Register `/studio/commercial/stripe/webhook` on the same Aivatar backend that serves checkout and Studio. Use Stripe snapshot events for `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `invoice.paid`, and `customer.subscription.deleted`. Configure the endpoint signing secret and use Stripe's test API key with the test endpoint.
3. Create Checkout sessions through `POST /studio/commercial/checkout` with `{"kind":"subscription"}` or `{"kind":"credits"}`. Aivatar attaches the workspace and offer terms server-side. Complete Checkout and verify the corresponding monthly or prepaid balance in Studio. Confirm a repeated event leaves that balance unchanged.

Checkout sessions created before this integration lack the fulfillment metadata. Reconcile those payments from Stripe before migrating subscribers or granting credits manually. Monthly credit allotment changes for existing subscribers require updating the corresponding Stripe subscription metadata as part of the plan migration. Refunds, disputes, and mid-cycle plan changes require manual reconciliation.

References: [Stripe Checkout fulfillment](https://docs.stripe.com/checkout/fulfillment) and [Stripe webhook signatures](https://docs.stripe.com/events/manage-webhook-endpoints#signature-errors).

## Deployment shape

Run the FastAPI sidecar behind HTTPS with persistent storage for the database and media. This implementation shares one Studio workspace. For a remote deployment, keep Studio and Checkout behind your access controls and expose the signed webhook route to Stripe. Customer-isolated workspaces need an authenticated workspace mapping before a multitenant launch.
