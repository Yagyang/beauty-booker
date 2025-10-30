# Beauty Booker – Baseline Checkpoint
_Recorded: 2025-10-22_

## Deployment Context
- Repo: `beauty-booker` (local dev)
- Active environment variables: `STRIPE_PUBLISHABLE_KEY`, `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, `RESEND_API_KEY`, `PUBLIC_BASE_URL`, `REQUIRE_EMAIL_VERIFICATION=1`, `STRIPE_CURRENCY=gbp`.
- Database: Supabase bookings table stores `stripe_payment_intent_id`, `stripe_payment_intent_status`, `payment_status`, `verify_token`, `verify_expires_at`.

## Payment Flow Snapshot
- Booking submission creates Supabase record with `STATUS_PENDING_VERIFICATION` when verification required.
- `/verify` route retrieves booking, updates or creates a Stripe PaymentIntent, mirrors its status, and renders `payment.html`.
- `static/pay.js` mounts Stripe Payment Element, calls `stripe.confirmPayment({ redirect: "if_required" })`, and directs to `/payment/success`.
- `/payment/success` shows booking summary, fetches Stripe intent (if possible) for receipt metadata; does not mutate database.
- `/stripe/webhook` listens for `payment_intent.*` and `charge.refunded`, updates booking status, clears verification tokens, and triggers confirmation email via Resend.

## Email & Notifications
- Resend API key present; verification email sent immediately on booking when `REQUIRE_EMAIL_VERIFICATION=1`.
- Confirmation email dispatched within webhook handler on `payment_intent.succeeded` when booking lookup succeeds.
- Known: success page copy currently assumes email sent even if webhook/email pending.

## Known UX Issues (Accepted for Baseline)
- Currency symbol renders as `A�` in several templates due to encoding mismatch.
- Payment page displays "Payment was not completed..." before the user submits card details.
- Success page can display "Payment received" banner while `payment_status` still `pending` until webhook processes.
- Minor typography inconsistencies and spacing/padding variations across pages.

## Rollback Indicators
Return to this checkpoint if you encounter any of the following after future changes:
- Supabase bookings remain at `requires_payment_method` or `pending` while Stripe dashboard shows `payment_intent.succeeded`.
- Confirmation emails stop sending when payments succeed.
- Stripe Payment Element fails to render or `stripe.confirmPayment` does not resolve.
- Verification emails stop delivering on initial booking.

## Manual Smoke Checklist (High Level)
1. Create a booking with verification enabled; confirm verification email received.
2. Follow verification link, land on Stripe payment form with correct amount/services.
3. Pay using Stripe test card 4242…; ensure redirect to `/payment/success`.
4. Verify Supabase booking updates to `payment_status=paid` after webhook.
5. Confirm confirmation email with Stripe receipt link received.

---
Keep this document unchanged to preserve the baseline reference. Update only when establishing a new checkpoint.
