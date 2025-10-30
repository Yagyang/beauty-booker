# Manual Test Script – Booking & Payment Flow
_Version: 2025-10-22_

## Scope
Run this script after each UX phase to ensure core booking, payment, and notification flows remain intact.

## Preconditions
- `.env` populated with valid Stripe test keys, webhook secret, Resend API key, and `REQUIRE_EMAIL_VERIFICATION=1`.
- Flask app running locally with HTTPS tunnel (if using live Stripe webhook).
- Browser signed out of prior sessions; Stripe dashboard open in test mode for monitoring events.

## Steps
1. **Homepage → Booking**
   - Navigate to the homepage.
   - Select two services from different categories; verify selection summary updates.
   - Click primary CTA to proceed.
2. **Customer Details**
   - Fill in form with test data:
     - Name: `Test User`
     - Email: `customer+{{timestamp}}@example.com`
     - Phone: `07700 900123`
     - Notes: leave blank.
   - Submit; expect success toast and verification message.
3. **Verification Email**
   - Open inbox (Resend test inbox or email client).
   - Confirm “Verify your booking” email arrives within 60 seconds.
   - Click “Confirm & pay” button; ensure it opens `/verify?token=...`.
4. **Verify Route**
   - Page shows booking summary, amount, services list.
   - Developer console logs no errors.
   - Click “Proceed to secure payment”.
5. **Stripe Payment Page**
   - Payment Element loads with correct amount and currency `£`.
   - Enter card `4242 4242 4242 4242`, expiry `04/34`, CVC `123`, ZIP `EC1A 1BB`.
   - Submit; button shows loading state; no pre-submit error.
6. **Success Page**
   - Redirect to `/payment/success?booking=...`.
   - Page title “Payment received” (or “Processing” if webhook pending).
   - Stripe reference shown; services listed with correct totals.
7. **Database Verification**
   - In Supabase dashboard, confirm booking row:
     - `payment_status = paid`
     - `stripe_payment_intent_status = succeeded`
     - `verify_token = null`, `verify_expires_at = null`
8. **Confirmation Email**
   - Check inbox for “Booking confirmed” email with Stripe receipt link.
   - Open receipt; ensure Stripe-hosted receipt loads.
9. **Webhook Logs**
   - In Stripe dashboard → Developers → Events, confirm `payment_intent.succeeded` delivered (200 response) and any subsequent events handled.

## Expected Outcomes
- No console errors in browser or server logs.
- Booking status transitions: `pending_verification → pending_payment → confirmed`.
- Emails delivered (verification + confirmation).
- Stripe dashboard shows one successful charge; balances update accordingly.

## Variations (Run Weekly)
- Use 3DS test card `4000 0027 6000 3184` to verify challenge flow.
- Trigger decline with `4000 0000 0000 9995`; ensure UI communicates failure and Supabase status remains `requires_payment_method`.
- Initiate cancellation via manage link; confirm refund created in Stripe and booking marked refunded.
