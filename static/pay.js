(function () {
  const configEl = document.getElementById("pay-config");
  let cfg = {};
  if (configEl) {
    try {
      cfg = JSON.parse(configEl.textContent || "{}");
    } catch (err) {
      console.error("Unable to parse payment configuration JSON.", err);
    }
  }

  if (!cfg.publishableKey || !cfg.clientSecret) {
    console.warn("Stripe payment config missing.");
    return;
  }

  if (!cfg.intentId && typeof cfg.clientSecret === "string") {
    const secretParts = cfg.clientSecret.split("_secret");
    if (secretParts[0]) cfg.intentId = secretParts[0];
  }

  const successUrlForIntent = (intentIdOverride) => {
    const intentId = intentIdOverride || cfg.intentId || "";
    if (!cfg.bookingId) return null;
    const url = new URL(`${window.location.origin}/payment/success`);
    url.searchParams.set("booking", cfg.bookingId);
    if (intentId) url.searchParams.set("pi", intentId);
    return url.toString();
  };

  const redirectToSuccess = (intentIdOverride) => {
    const url = successUrlForIntent(intentIdOverride);
    if (url) window.location.replace(url);
  };

  const stripe = Stripe(cfg.publishableKey);
  const elements = stripe.elements({ clientSecret: cfg.clientSecret });
  const paymentElement = elements.create("payment");
  paymentElement.mount("#payment-element");

  const form = document.getElementById("payment-form");
  const submitBtn = document.getElementById("payBtn");
  const messageEl = document.getElementById("payment-message");
  if (submitBtn && !submitBtn.dataset.defaultLabel) {
    submitBtn.dataset.defaultLabel = submitBtn.textContent.trim();
  }

  const defaultMessage = "We use Stripe secure checkout. Enter your card details to confirm your booking.";

  const setMessage = (text, tone = "muted") => {
    if (!messageEl) return;
    messageEl.textContent = text || "";
    messageEl.classList.remove("text-danger", "text-success", "text-muted");
    if (tone === "error") {
      messageEl.classList.add("text-danger");
    } else if (tone === "success") {
      messageEl.classList.add("text-success");
    } else {
      messageEl.classList.add("text-muted");
    }
  };

  const setLoading = (isLoading) => {
    if (!submitBtn) return;
    submitBtn.disabled = isLoading;
    submitBtn.textContent = isLoading
      ? "Processing..."
      : submitBtn.dataset.defaultLabel || "Pay";
    if (isLoading) {
      setMessage("Processing your payment…", "muted");
    } else if (!messageEl.textContent) {
      setMessage(defaultMessage);
    }
  };

  const handleIntent = (intent) => {
    if (!intent) return;
    const status = intent.status;
    if (status === "succeeded") {
      setMessage("Payment complete! Redirecting to your confirmation…", "success");
      if (submitBtn) submitBtn.disabled = true;
      redirectToSuccess(intent.id);
      return;
    } else if (status === "processing") {
      setMessage("Payment is processing. We will email you as soon as it completes.", "muted");
    } else if (status === "requires_payment_method") {
      setMessage("We couldn’t authorise that card. Please try another payment method.", "error");
    } else {
      setMessage(`Payment status: ${status}`);
    }
  };

  setMessage(defaultMessage);

  const checkReturningStatus = async (clientSecret) => {
    try {
      const { paymentIntent, error } = await stripe.retrievePaymentIntent(clientSecret);
      if (error) {
        setMessage(error.message || "Unable to check payment status.", "error");
        return;
      }
      handleIntent(paymentIntent);
    } catch (err) {
      console.warn("Unable to refresh payment status", err);
    }
  };

  if (cfg.intentStatus === "succeeded" || cfg.paymentStatus === "paid") {
    handleIntent({ status: "succeeded" });
  } else {
    const params = new URLSearchParams(window.location.search);
    const secretFromQuery = params.get("payment_intent_client_secret");
    if (secretFromQuery) {
      checkReturningStatus(secretFromQuery);
    } else {
      checkReturningStatus(cfg.clientSecret);
    }
  }

  if (!form) return;

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    setMessage("");
    setLoading(true);

    try {
      const returnUrl = successUrlForIntent();
      const confirmParams = {};
      if (returnUrl) confirmParams.return_url = returnUrl;

      const { error, paymentIntent } = await stripe.confirmPayment({
        elements,
        redirect: "if_required",
        confirmParams,
      });

      if (error) {
        setMessage(error.message || "Unable to process payment.", "error");
      } else if (paymentIntent) {
        if (paymentIntent.status === "succeeded") {
          redirectToSuccess(paymentIntent.id);
          return;
        }
        handleIntent(paymentIntent);
      } else {
        setMessage("Payment submitted. Please check your email shortly.");
      }
    } catch (err) {
      setMessage(err.message || "Payment failed.", "error");
    } finally {
      setLoading(false);
    }
  });
})();
