(function () {
  const steps = Array.from(document.querySelectorAll(".step"));
  if (!steps.length) return;

  const dots = Array.from(document.querySelectorAll(".step-dot"));
  const backBtn = document.getElementById("backBtn");
  const nextBtn = document.getElementById("nextBtn");
  const statusEl = document.getElementById("stepStatus");
  const progressBar = document.getElementById("bookingProgress");
  const alertEl = document.getElementById("stepAlert");
  const timeGrid = document.getElementById("time-grid");
  const totalSteps = steps.length;

  const nextLabelEl = nextBtn ? nextBtn.querySelector(".btn-label") : null;
  const nextIconEl = nextBtn ? nextBtn.querySelector("i") : null;
  const nextLabelDefault = nextBtn?.dataset.labelNext || "Next";
  const nextLabelConfirm = nextBtn?.dataset.labelConfirm || "Confirm Booking";

  let currentStep = 1;
  const state = {
    services: [],
    staff: null,
    date: null,
    time: null,
    name: "",
    phone: "",
    email: "",
    notes: "",
  };

  const setNextButtonMode = (mode) => {
    if (!nextBtn) return;
    const isConfirm = mode === "confirm";
    const label = isConfirm ? nextLabelConfirm : nextLabelDefault;

    if (nextLabelEl) {
      nextLabelEl.textContent = label;
    } else {
      nextBtn.textContent = label;
    }

    if (nextIconEl) {
      nextIconEl.className = isConfirm
        ? "bi bi-check-lg ms-1"
        : "bi bi-arrow-right-short ms-1";
      nextIconEl.classList.remove("d-none");
    }
  };

  const clearError = () => {
    if (!alertEl) return;
    alertEl.classList.add("d-none");
    alertEl.textContent = "";
  };

  const showError = (message) => {
    if (!alertEl) {
      window.alert(message);
      return;
    }
    alertEl.textContent = message;
    alertEl.classList.remove("d-none");
    alertEl.focus?.();
  };

  const showStep = (stepNumber) => {
    clearError();
    currentStep = stepNumber;
    steps.forEach((section) =>
      section.classList.toggle("d-none", +section.dataset.step !== stepNumber)
    );
    dots.forEach((dot, index) => {
      dot.classList.toggle("done", index < stepNumber - 1);
      dot.classList.toggle("current", index === stepNumber - 1);
    });
    if (backBtn) backBtn.disabled = stepNumber === 1;
    setNextButtonMode(stepNumber === 6 ? "confirm" : "next");
    if (statusEl) statusEl.textContent = `Step ${stepNumber} of ${totalSteps}`;
    if (progressBar && totalSteps > 1) {
      const percent = ((stepNumber - 1) / (totalSteps - 1)) * 100;
      progressBar.style.width = `${Math.min(Math.max(percent, 0), 100)}%`;
    }

    if (stepNumber === 4) buildTimeSlots();
    if (stepNumber === 6) buildReview();
  };

  const updateServices = () => {
    state.services = [];
    document.querySelectorAll(".svc").forEach((input) => {
      const pick = input.closest(".service-pick");
      if (input.checked) {
        state.services.push({
          id: input.value,
          name: input.dataset.name,
          price: Number(input.dataset.price) || 0,
          duration: Number(input.dataset.duration) || 0,
        });
        pick?.classList.add("picked");
      } else {
        pick?.classList.remove("picked");
      }
    });
  };

  document.querySelectorAll(".svc").forEach((input) => {
    input.addEventListener("change", updateServices);
  });
  updateServices();

  document.querySelectorAll('input[name="staff"]').forEach((input) => {
    const apply = () => {
      state.staff = { id: input.value, name: input.dataset.name };
    };
    input.addEventListener("change", apply);
    const label = document.querySelector(`label[for="${input.id}"]`);
    if (label) label.addEventListener("click", apply);
  });

  const dateInput = document.getElementById("bk-date");
  if (dateInput) {
    const today = new Date().toISOString().slice(0, 10);
    dateInput.setAttribute("min", today);
    dateInput.addEventListener("change", () => {
      state.date = dateInput.value;
      if (currentStep === 4) buildTimeSlots();
    });
  }

  const buildTimeSlots = () => {
    if (!timeGrid) return;
    timeGrid.innerHTML = "";
    if (!state.date) return;

    const slots = [
      "09:00", "09:30", "10:00", "10:30",
      "11:00", "11:30", "12:00", "12:30",
      "13:00", "13:30",
      "15:00", "15:30", "16:00", "16:30",
      "17:00", "17:30",
    ];

    slots.forEach((label) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-outline-brand";
      btn.textContent = label;
      btn.addEventListener("click", () => {
        if (btn.disabled) return;
        Array.from(timeGrid.children).forEach((child) =>
          child.classList.remove("btn-brand", "text-white")
        );
        btn.classList.add("btn-brand", "text-white");
        state.time = label;
      });
      timeGrid.appendChild(btn);
    });

    const totalMinutes =
      state.services.reduce((total, svc) => total + (svc.duration || 0), 0) || 30;
    const staffId = state.staff?.id || "any";
    markUnavailableSlots(state.date, staffId, totalMinutes);
  };

  const markUnavailableSlots = async (date, staffId, durationMins) => {
    if (!timeGrid || !date || !staffId || staffId === "any") return;

    try {
      const query = `/api/availability?from=${encodeURIComponent(
        date
      )}&to=${encodeURIComponent(date)}`;
      const response = await fetch(query);
      const payload = await response.json();
      if (!payload.ok || !Array.isArray(payload.events)) return;

      const events = payload.events.filter(
        (event) =>
          event.staff_id === staffId &&
          (event.status || "confirmed") === "confirmed"
      );

      Array.from(timeGrid.children).forEach((button) => {
        const label = button.textContent.trim();
        const slotStart = new Date(`${date}T${label}:00`);
        const slotEnd = new Date(slotStart.getTime() + durationMins * 60000);

        for (const event of events) {
          const eventStart = new Date(event.start);
          const eventEnd = new Date(event.end);
          const overlaps = eventStart < slotEnd && eventEnd > slotStart;
          if (overlaps) {
            button.disabled = true;
            button.classList.add("disabled");
            if (event.staff_name) {
              button.title = `Booked for ${event.staff_name}`;
            }
            break;
          }
        }
      });
    } catch (error) {
      console.warn("Availability check failed:", error);
    }
  };

  const nameInput = document.getElementById("name");
  const phoneInput = document.getElementById("phone");
  const emailInput = document.getElementById("email");
  const notesInput = document.getElementById("notes");

  const syncContact = () => {
    state.name = (nameInput?.value || "").trim();
    state.phone = (phoneInput?.value || "").trim();
    state.email = (emailInput?.value || "").trim();
    state.notes = (notesInput?.value || "").trim();
  };

  [nameInput, phoneInput, emailInput, notesInput].forEach((input) => {
    input?.addEventListener("input", syncContact);
  });

  const buildReview = () => {
    const wrap = document.getElementById("review");
    if (!wrap) return;

    const total = state.services
      .reduce((sum, svc) => sum + (svc.price || 0), 0)
      .toFixed(2);
    const totalMinutes = state.services.reduce(
      (sum, svc) => sum + (svc.duration || 0),
      0
    );

    const servicesList = state.services
      .map(
        (svc) =>
          `<li>${svc.name} &ndash; &pound;${svc.price.toFixed(
            2
          )} (${svc.duration} mins)</li>`
      )
      .join("");

    wrap.innerHTML = `
      <div class="card rounded-4 border-0 shadow-sm">
        <div class="card-body">
          <div class="d-flex justify-content-between">
            <div class="fw-semibold">Selected Services</div>
            <div class="text-brand fw-bold">&pound;${total}</div>
          </div>
          <div class="small text-muted">Total duration: ${totalMinutes} mins</div>
          <ul class="mt-2 mb-0">${servicesList}</ul>
        </div>
      </div>
      <div class="card rounded-4 border-0 shadow-sm">
        <div class="card-body">
          <div class="fw-semibold mb-1">Staff Member</div>
          <div class="text-muted">${state.staff?.name || "Any Available Staff"}</div>
        </div>
      </div>
      <div class="card rounded-4 border-0 shadow-sm">
        <div class="card-body">
          <div class="fw-semibold mb-1">Date &amp; Time</div>
          <div class="text-muted">${state.date || "-"} &middot; ${state.time || "-"}</div>
        </div>
      </div>
      <div class="card rounded-4 border-0 shadow-sm">
        <div class="card-body">
          <div class="fw-semibold mb-1">Contact Information</div>
          <div class="text-muted">
            <span class="d-block">${state.name || "-"}</span>
            <span class="d-block">${state.phone || "-"}</span>
            <span class="d-block">${state.email || "-"}</span>
          </div>
          ${
            state.notes
              ? `<div class="text-muted small mt-2">Notes: ${state.notes}</div>`
              : ""
          }
        </div>
      </div>
      <div class="small text-muted">Cancellation policy: please provide at least 24 hours notice.</div>
    `;
  };

  backBtn?.addEventListener("click", () => {
    if (currentStep > 1) showStep(currentStep - 1);
  });

  nextBtn?.addEventListener("click", async () => {
    updateServices();
    syncContact();

    clearError();

    if (currentStep === 1 && !state.services.length) {
      showError("Please select at least one service to continue.");
      return;
    }
    if (currentStep === 2 && !state.staff) {
      showError("Please choose a specialist.");
      return;
    }
    if (currentStep === 3 && !state.date) {
      showError("Please pick a date for your appointment.");
      if (dateInput) dateInput.focus();
      return;
    }
    if (currentStep === 4 && !state.time) {
      showError("Please pick a time slot to continue.");
      return;
    }
    if (
      currentStep === 5 &&
      (!state.name || !state.phone || !state.email)
    ) {
      showError("Name, phone, and email are required so we can confirm your booking.");
      return;
    }

    if (currentStep < 6) {
      showStep(currentStep + 1);
      return;
    }

    try {
      if (nextBtn) {
        nextBtn.disabled = true;
        if (nextLabelEl) {
          nextLabelEl.textContent = "Booking...";
        } else {
          nextBtn.textContent = "Booking...";
        }
        nextIconEl?.classList.add("d-none");
      }

      const response = await fetch("/api/bookings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          services: state.services,
          staff: state.staff || { id: "any", name: "Any Available Staff" },
          date: state.date,
          time: state.time,
          name: state.name,
          phone: state.phone,
          email: state.email,
          notes: state.notes,
        }),
      });

      const payload = await response.json();
      if (!payload.ok) {
        throw new Error(payload.error || "We could not save your booking.");
      }

      const message =
        payload.message ||
        (payload.requires_payment
          ? "Thanks! Please check your email to verify and finish payment."
          : payload.status === "pending_verification" || payload.status === "pending"
            ? "Thanks! Please check your email to verify your booking."
            : "Booking confirmed!");

      alert(message);
      window.location.href = "/";
    } catch (error) {
      showError(
        "Sorry, we could not complete your booking. " +
          (error && error.message ? error.message : error)
      );
      if (nextBtn) {
        nextBtn.disabled = false;
        setNextButtonMode("confirm");
        if (nextLabelEl) {
          nextLabelEl.textContent = nextLabelConfirm;
        }
        nextIconEl?.classList.remove("d-none");
      }
    }
  });

  showStep(1);
})();
