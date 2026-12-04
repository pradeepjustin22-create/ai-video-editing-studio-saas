const appState = {
  user: null,
  subscription: null,
  plans: [],
  razorpayEnabled: false,
  sandboxEnabled: true,
  currency: "INR",
  businessName: "AI Video Editing Studio",
  tools: [],
  autoThemes: [],
  selectedToolId: null,
  videos: [],
  activeVideoId: null,
  activeJobId: null,
  pendingPlanCode: null,
  pendingSandboxOrder: null,
  adminPayments: [],
  selectedAdminPayment: null,
};

const $ = (id) => document.getElementById(id);

function esc(v) {
  return String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function toast(msg, type = "info") {
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  $("toast-container").appendChild(el);
  setTimeout(() => el.remove(), 4400);
}

async function api(url, opts = {}) {
  const res = await fetch(url, { credentials: "same-origin", ...opts });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || data.error || `Error ${res.status}`);
  }
  return data;
}

function formatPrice(subunit, currency) {
  const amount = (Number(subunit) || 0) / 100;
  const sym = currency === "INR" ? "₹" : "$";
  return `${sym}${Number.isInteger(amount) ? amount : amount.toFixed(2)}`;
}

function formatBytes(b) {
  const n = Number(b) || 0;
  return n < 1024 * 1024 ? `${(n / 1024).toFixed(1)} KB` : `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

// View Navigation
function showView(viewName) {
  document.querySelectorAll(".view-section").forEach((sec) => {
    sec.classList.toggle("active", sec.id === `view-${viewName}`);
  });
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    const active = btn.dataset.view === viewName;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", String(active));
  });
}

function updateHeaderForUser() {
  const loggedIn = Boolean(appState.user);
  const isAdmin = loggedIn && appState.user.role === "admin";
  $("main-nav").classList.toggle("hidden", !loggedIn);
  $("user-pill-area").classList.toggle("hidden", !loggedIn);
  $("guest-actions").classList.toggle("hidden", loggedIn);
  $("nav-admin").classList.toggle("hidden", !isAdmin);

  if (!loggedIn) return;
  $("header-user-name").textContent = appState.user.full_name;
  const sub = appState.subscription;
  if (sub && sub.plan) {
    const code = sub.effective_plan_code.toUpperCase();
    $("header-plan-badge").textContent = `${code} PLAN`;
    const limit = sub.plan.monthly_render_limit;
    $("header-quota-pill").textContent =
      limit < 0
        ? `${sub.renders_used_this_month} renders (Unlimited)`
        : `${sub.renders_used_this_month} / ${limit} renders`;
    $("upload-limit-note").textContent = `Max upload: ${sub.plan.max_upload_mb} MB (${sub.plan.name}) • Max export: ${sub.plan.max_export_quality.toUpperCase()}`;
  }
}

// Auth Handlers
function initAuthUI() {
  document.querySelectorAll("[data-auth-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const mode = btn.dataset.authMode;
      document.querySelectorAll("[data-auth-mode]").forEach((b) => {
        const a = b.dataset.authMode === mode;
        b.classList.toggle("active", a);
        b.setAttribute("aria-selected", String(a));
      });
      $("login-form").classList.toggle("hidden", mode !== "login");
      $("register-form").classList.toggle("hidden", mode !== "register");
    });
  });

  $("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const data = await api("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email: $("login-email").value.trim(),
          password: $("login-password").value,
        }),
      });
      appState.user = data.user;
      appState.subscription = data.subscription;
      await enterSignedInApp();
      toast(`Welcome back, ${data.user.full_name}!`, "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  $("register-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const data = await api("/api/auth/register", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          full_name: $("reg-name").value.trim(),
          email: $("reg-email").value.trim(),
          password: $("reg-password").value,
        }),
      });
      appState.user = data.user;
      appState.subscription = data.subscription;
      await enterSignedInApp();
      toast("Account created on the Free plan!", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  $("btn-logout").addEventListener("click", async () => {
    await api("/api/auth/logout", { method: "POST" }).catch(() => {});
    appState.user = null;
    appState.subscription = null;
    appState.videos = [];
    appState.activeVideoId = null;
    updateHeaderForUser();
    showView("auth");
    toast("Signed out.", "info");
  });

  $("btn-guest-pricing").addEventListener("click", async () => {
    await loadPlans();
    showView("pricing");
  });
  $("btn-guest-auth").addEventListener("click", () => showView("auth"));
}

// Studio State & Rendering
async function refreshStudioState() {
  const data = await api("/api/studio/state");
  appState.subscription = data.subscription;
  appState.tools = data.tools || [];
  appState.autoThemes = data.auto_themes || [];
  appState.videos = data.videos || [];
  updateHeaderForUser();

  const eng = data.engine || {};
  $("engine-status-text").textContent = eng.ffmpeg_available
    ? `FastAPI SaaS • Desktop Engine Linked (${eng.hardware?.cpu_count || 4} CPU Cores)`
    : "FastAPI SaaS • FFmpeg missing";

  renderTools();
  renderAutoThemes();
  renderLibrary();

  if (!appState.activeVideoId && appState.videos.length) {
    selectActiveVideo(appState.videos[0].id);
  } else if (appState.activeVideoId) {
    const stillExists = appState.videos.find((v) => v.id === appState.activeVideoId);
    if (stillExists) selectActiveVideo(stillExists.id);
    else renderPlayer(null);
  } else {
    renderPlayer(null);
  }
}

function renderTools() {
  const box = $("tool-list");
  box.innerHTML = "";
  if (!appState.selectedToolId && appState.tools.length) {
    appState.selectedToolId = appState.tools[0].id;
  }
  appState.tools.forEach((tool) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `tool-btn ${tool.id === appState.selectedToolId ? "active" : ""} ${tool.locked ? "locked" : ""}`;
    const tierCls = tool.required_tier === "pro" ? "badge-pro" : tool.required_tier === "basic" ? "badge-basic" : "";
    btn.innerHTML = `
      <span>${tool.locked ? "🔒 " : ""}${esc(tool.name)}</span>
      <span class="badge ${tierCls}">${esc(tool.required_tier.toUpperCase())}</span>
    `;
    btn.addEventListener("click", () => selectTool(tool.id));
    box.appendChild(btn);
  });
  if (appState.selectedToolId) selectTool(appState.selectedToolId, true);
}

function selectTool(toolId, skipRenderList = false) {
  appState.selectedToolId = toolId;
  if (!skipRenderList) {
    document.querySelectorAll(".tool-btn").forEach((el, idx) => {
      el.classList.toggle("active", appState.tools[idx]?.id === toolId);
    });
  }
  const tool = appState.tools.find((t) => t.id === toolId);
  if (!tool) return;

  $("selected-tool-name").textContent = tool.name;
  $("selected-tool-tier").textContent = tool.locked ? `REQUIRES ${tool.required_tier.toUpperCase()}` : tool.required_tier.toUpperCase();
  $("selected-tool-desc").textContent = tool.description;

  const sel = $("tool-option-select");
  sel.innerHTML = "";
  tool.options.forEach((o) => {
    const opt = document.createElement("option");
    opt.value = o;
    opt.textContent = o;
    sel.appendChild(opt);
  });

  const applyBtn = $("btn-apply-tool");
  applyBtn.textContent = tool.locked ? `Upgrade to ${tool.required_tier.toUpperCase()} to Unlock` : "Apply Effect";
  applyBtn.disabled = !appState.activeVideoId || Boolean(appState.activeJobId);
}

function selectActiveVideo(videoId) {
  appState.activeVideoId = videoId;
  const video = appState.videos.find((v) => v.id === videoId) || null;
  renderPlayer(video);
  updateStudioButtons();
}

function renderPlayer(video) {
  const player = $("video-player");
  const placeholder = $("player-placeholder");
  if (!video) {
    player.classList.add("hidden");
    player.removeAttribute("src");
    placeholder.classList.remove("hidden");
    $("active-video-label").textContent = "No Video Selected";
    $("active-video-meta").textContent = "—";
    return;
  }
  placeholder.classList.add("hidden");
  player.classList.remove("hidden");
  $("active-video-label").textContent = video.label;
  $("active-video-meta").textContent = `${video.width}x${video.height} • ${video.fps}fps • ${video.duration}s • ${formatBytes(video.size_bytes)}`;

  const streamUrl = `/api/studio/videos/${encodeURIComponent(video.id)}/stream`;
  if (!player.src.endsWith(streamUrl)) {
    player.src = streamUrl;
    player.load();
  }
}

function updateAutoThemeHint() {
  const sel = $("auto-theme");
  const hint = $("auto-theme-hint");
  if (!sel || !hint) return;
  const chosen = (appState.autoThemes || []).find((t) => t.key === sel.value);
  hint.textContent = chosen?.summary || "Smart AI picks look, music, FX & motion for each clip automatically";
}

function renderAutoThemes() {
  const sel = $("auto-theme");
  if (!sel || !(appState.autoThemes || []).length) return;
  const prev = sel.value || "auto";
  sel.innerHTML = "";
  appState.autoThemes.forEach((t) => {
    const opt = document.createElement("option");
    opt.value = t.key;
    opt.textContent = t.label;
    sel.appendChild(opt);
  });
  sel.value = appState.autoThemes.some((t) => t.key === prev) ? prev : appState.autoThemes[0].key;
  updateAutoThemeHint();
}

function updateStudioButtons() {
  const hasVid = Boolean(appState.activeVideoId);
  const busy = Boolean(appState.activeJobId);
  const allowedTiers = appState.subscription?.plan?.allowed_tiers || ["free"];
  const proLocked = !allowedTiers.includes("pro");
  const autoBtn = $("btn-run-auto-edit");
  $("btn-apply-tool").disabled = !hasVid || busy;
  autoBtn.textContent = proLocked ? "Upgrade to PRO to Unlock" : "Run Pro Auto Edit";
  autoBtn.disabled = !hasVid || busy;
  $("btn-export-video").disabled = !hasVid || busy;
  $("btn-ai-captions").disabled = !hasVid || busy;
}

function renderLibrary() {
  const list = $("video-library-list");
  if (!appState.videos.length) {
    list.innerHTML = '<p class="muted small-note">No videos yet. Upload a clip or click Load Demo Clip.</p>';
    return;
  }
  list.innerHTML = "";
  appState.videos.forEach((v) => {
    const item = document.createElement("div");
    item.className = "lib-item";
    item.innerHTML = `
      <div class="lib-top">
        <img class="lib-thumb" src="/api/studio/videos/${encodeURIComponent(v.id)}/thumb" alt="Thumbnail" />
        <div>
          <div><strong>${esc(v.label)}</strong></div>
          <div class="muted small-note">${esc(v.role.toUpperCase())} • ${v.width}x${v.height} • ${formatBytes(v.size_bytes)}</div>
        </div>
      </div>
      <div class="button-row">
        <button type="button" class="btn btn-secondary btn-sm" data-load-vid="${esc(v.id)}">Preview</button>
        <a class="btn btn-primary btn-sm" href="/api/studio/videos/${encodeURIComponent(v.id)}/stream?download=1" download>Download</a>
        <button type="button" class="btn btn-danger-ghost btn-sm" data-del-vid="${esc(v.id)}">Delete</button>
      </div>
    `;
    list.appendChild(item);
  });

  list.querySelectorAll("[data-load-vid]").forEach((btn) => {
    btn.addEventListener("click", () => selectActiveVideo(btn.dataset.loadVid));
  });
  list.querySelectorAll("[data-del-vid]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api(`/api/studio/videos/${encodeURIComponent(btn.dataset.delVid)}`, { method: "DELETE" });
        if (appState.activeVideoId === btn.dataset.delVid) appState.activeVideoId = null;
        await refreshStudioState();
        toast("Video deleted.", "info");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  });
}

// Job Polling
function setJobStatus(title, pct, msg) {
  $("job-status-title").textContent = title;
  $("job-status-pct").textContent = `${pct}%`;
  $("job-progress-fill").style.width = `${pct}%`;
  $("job-progressbar").setAttribute("aria-valuenow", String(pct));
  $("job-status-msg").textContent = msg;
}

function pollJob(jobId) {
  appState.activeJobId = jobId;
  updateStudioButtons();
  const timer = setInterval(async () => {
    try {
      const data = await api(`/api/studio/jobs/${encodeURIComponent(jobId)}`);
      const job = data.job;
      setJobStatus(job.label, job.progress || 0, job.message || "");
      if (job.status === "completed") {
        clearInterval(timer);
        appState.activeJobId = null;
        if (data.output_video) {
          appState.activeVideoId = data.output_video.id;
        }
        await refreshStudioState();
        toast(`${job.label} completed!`, "success");
      } else if (job.status === "failed") {
        clearInterval(timer);
        appState.activeJobId = null;
        updateStudioButtons();
        toast(job.error || "Processing failed.", "error");
      }
    } catch (err) {
      clearInterval(timer);
      appState.activeJobId = null;
      updateStudioButtons();
      toast(err.message, "error");
    }
  }, 550);
}

// Studio Actions
function initStudioUI() {
  document.querySelectorAll("[data-editor-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const m = btn.dataset.editorMode;
      document.querySelectorAll("[data-editor-mode]").forEach((b) => {
        const a = b.dataset.editorMode === m;
        b.classList.toggle("active", a);
        b.setAttribute("aria-selected", String(a));
      });
      $("tools-container").classList.toggle("hidden", m !== "tools");
      $("auto-edit-form").classList.toggle("hidden", m !== "auto");
    });
  });

  $("btn-upload-video").addEventListener("click", () => $("video-upload-input").click());
  $("video-upload-input").addEventListener("change", async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    try {
      setJobStatus("Uploading Video", 35, `Uploading ${file.name}...`);
      const form = new FormData();
      form.append("file", file);
      const data = await api("/api/studio/upload", { method: "POST", body: form });
      appState.activeVideoId = data.video.id;
      await refreshStudioState();
      setJobStatus("Processing Queue: Idle", 100, `Uploaded ${file.name}.`);
      toast(`Uploaded ${file.name}`, "success");
    } catch (err) {
      setJobStatus("Upload Blocked / Error", 0, err.message);
      toast(err.message, "error");
    } finally {
      e.target.value = "";
    }
  });

  $("btn-demo-video").addEventListener("click", async () => {
    try {
      setJobStatus("Generating Demo Clip", 45, "Synthesizing 720p clip with FFmpeg...");
      const data = await api("/api/studio/demo", { method: "POST" });
      appState.activeVideoId = data.video.id;
      await refreshStudioState();
      setJobStatus("Processing Queue: Idle", 100, "Demo clip ready.");
      toast("720p Demo Clip loaded!", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  $("btn-apply-tool").addEventListener("click", async () => {
    const tool = appState.tools.find((t) => t.id === appState.selectedToolId);
    if (!tool) return;
    if (tool.locked) {
      await loadPlans();
      showView("pricing");
      toast(`Upgrade to ${tool.required_tier.toUpperCase()} to use ${tool.name}.`, "info");
      return;
    }
    try {
      const data = await api("/api/studio/apply-tool", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          video_id: appState.activeVideoId,
          tool_id: tool.id,
          option: $("tool-option-select").value,
        }),
      });
      pollJob(data.job.id);
    } catch (err) {
      toast(err.message, "error");
    }
  });

  $("auto-theme").addEventListener("change", updateAutoThemeHint);

  $("auto-edit-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const data = await api("/api/studio/auto-edit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          video_id: appState.activeVideoId,
          theme: $("auto-theme").value,
          look: $("auto-look").value,
          shorts_mode: $("auto-shorts").value,
          title: $("auto-title").value.trim(),
          subscribe_text: $("auto-subscribe").value.trim(),
        }),
      });
      pollJob(data.job.id);
    } catch (err) {
      toast(err.message, "error");
      if (err.message.toLowerCase().includes("pro")) {
        await loadPlans();
        showView("pricing");
      }
    }
  });

  $("btn-export-video").addEventListener("click", async () => {
    try {
      const data = await api("/api/studio/export", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          video_id: appState.activeVideoId,
          quality: $("export-quality-select").value,
        }),
      });
      pollJob(data.job.id);
    } catch (err) {
      toast(err.message, "error");
      if (err.message.toLowerCase().includes("upgrade")) {
        await loadPlans();
        showView("pricing");
      }
    }
  });

  $("btn-ai-captions").addEventListener("click", async () => {
    try {
      const data = await api("/api/studio/ai-captions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ video_id: appState.activeVideoId }),
      });
      $("ai-captions-output").textContent = JSON.stringify(data.captions, null, 2);
      $("ai-captions-card").classList.remove("hidden");
    } catch (err) {
      toast(err.message, "error");
      if (err.message.toLowerCase().includes("plan")) {
        await loadPlans();
        showView("pricing");
      }
    }
  });
  $("btn-close-captions").addEventListener("click", () => $("ai-captions-card").classList.add("hidden"));
}

// Pricing & Razorpay Billing
async function loadPlans() {
  const data = await api("/api/billing/plans");
  appState.plans = data.plans || [];
  appState.razorpayEnabled = Boolean(data.razorpay_enabled);
  appState.sandboxEnabled = Boolean(data.sandbox_enabled);
  appState.currency = data.currency || "INR";
  appState.businessName = data.business_name || "AI Video Editing Studio";

  $("billing-mode-banner").textContent = appState.razorpayEnabled
    ? "Razorpay Checkout enabled (UPI, Cards, NetBanking & Wallets) — verified cryptographically server-side."
    : appState.sandboxEnabled
    ? "Local Razorpay Sandbox Test Mode active (configure Razorpay credentials in server .env for live gateway)."
    : "Secure monthly subscriptions powered by Razorpay Checkout (UPI, Cards, NetBanking & Wallets).";

  renderPlans();
}

function renderPlans() {
  const grid = $("plans-grid");
  grid.innerHTML = "";
  const activeCode = appState.subscription?.effective_plan_code || "free";

  appState.plans.forEach((plan) => {
    const isCurrent = Boolean(appState.user) && activeCode === plan.code;
    const card = document.createElement("div");
    card.className = `plan-card ${plan.code === "pro" ? "featured" : ""}`;
    const priceLabel = plan.price_subunit === 0 ? "Free" : formatPrice(plan.price_subunit, plan.currency);
    const featuresHtml = (plan.features || []).map((f) => `<li>${esc(f)}</li>`).join("");

    let ctaHtml = "";
    if (!appState.user) {
      ctaHtml = `<button type="button" class="btn btn-primary btn-full" data-goto-auth="1">Sign Up / Sign In</button>`;
    } else if (isCurrent) {
      ctaHtml = `<button type="button" class="btn btn-secondary btn-full" disabled>Current Active Plan</button>`;
    } else if (plan.code === "free") {
      ctaHtml = `<button type="button" class="btn btn-ghost btn-full" id="btn-select-free-plan">Switch to Free Plan</button>`;
    } else {
      ctaHtml = `<button type="button" class="btn btn-emerald btn-full" data-upgrade-plan="${esc(plan.code)}">Select ${esc(plan.name)} Plan</button>`;
    }

    card.innerHTML = `
      <div class="row-between">
        <h3 style="margin:0">${esc(plan.name)}</h3>
        ${isCurrent ? '<span class="badge badge-accent">ACTIVE</span>' : ""}
      </div>
      <div class="plan-price">${esc(priceLabel)}<span> / month</span></div>
      <ul class="feature-ul">${featuresHtml}</ul>
      ${ctaHtml}
    `;
    grid.appendChild(card);
  });

  grid.querySelectorAll("[data-goto-auth]").forEach((b) => {
    b.addEventListener("click", () => showView("auth"));
  });
  const freeBtn = $("btn-select-free-plan");
  if (freeBtn) {
    freeBtn.addEventListener("click", async () => {
      try {
        const res = await api("/api/billing/select-free", { method: "POST" });
        appState.subscription = res.subscription;
        await Promise.all([refreshStudioState(), loadPlans(), refreshAccountSummary()]);
        toast("Switched to Free plan.", "info");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }
  grid.querySelectorAll("[data-upgrade-plan]").forEach((b) => {
    b.addEventListener("click", () => openCheckoutSummary(b.dataset.upgradePlan));
  });
}

function openCheckoutSummary(planCode) {
  const plan = appState.plans.find((p) => p.code === planCode);
  if (!plan) return;
  appState.pendingPlanCode = planCode;
  const priceStr = formatPrice(plan.price_subunit, plan.currency);
  $("checkout-summary-body").innerHTML = `
    <div class="row-between"><span>Business</span><strong>${esc(appState.businessName)}</strong></div>
    <div class="row-between"><span>Selected Plan</span><strong>${esc(plan.name)}</strong></div>
    <div class="row-between"><span>Billing Period</span><span>Monthly (30 days)</span></div>
    <div class="row-between"><span>Subscription Price</span><span>${esc(priceStr)}</span></div>
    <div class="row-between" style="border-top:1px solid var(--border);padding-top:8px;">
      <strong>Total Amount</strong>
      <strong style="font-size:18px;color:var(--emerald-bright)">${esc(priceStr)}</strong>
    </div>
  `;
  $("checkout-summary-modal").classList.remove("hidden");
}

async function recordCheckoutOutcome(orderId, paymentId, reason, cancelled) {
  try {
    await api("/api/billing/fail", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ order_id: orderId, payment_id: paymentId || "", reason: reason || "", cancelled: Boolean(cancelled) }),
    });
    await refreshAccountSummary();
  } catch {
    // Non-blocking audit log
  }
}

async function startCheckout(planCode) {
  try {
    const res = await api("/api/billing/checkout", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ plan_code: planCode }),
    });
    const ck = res.checkout;

    if (ck.mode === "razorpay" && window.Razorpay) {
      let handled = false;
      const rzp = new window.Razorpay({
        key: ck.key_id,
        amount: ck.amount_subunit,
        currency: ck.currency,
        name: ck.business_name || appState.businessName,
        description: `${ck.plan.name} — ${ck.billing_period}`,
        order_id: ck.order_id,
        prefill: ck.prefill,
        theme: { color: "#0284c7" },
        modal: {
          ondismiss: async () => {
            if (!handled) {
              await recordCheckoutOutcome(ck.order_id, "", "Cancelled by customer", true);
              toast("Payment cancelled.", "info");
            }
          },
        },
        handler: async (response) => {
          handled = true;
          try {
            await verifyPayment(
              response.razorpay_order_id,
              response.razorpay_payment_id,
              response.razorpay_signature
            );
          } catch (err) {
            toast(err.message, "error");
          }
        },
      });
      rzp.on("payment.failed", async (resp) => {
        handled = true;
        const err = resp?.error || {};
        await recordCheckoutOutcome(
          ck.order_id,
          err.metadata?.payment_id || "",
          err.description || "Payment failed",
          false
        );
        toast(err.description || "Payment failed. Please try again.", "error");
      });
      rzp.open();
      return;
    }

    // Local Sandbox Test Modal
    appState.pendingSandboxOrder = ck;
    $("sandbox-order-summary").innerHTML = `
      <div class="row-between"><span>Business</span><strong>${esc(ck.business_name || appState.businessName)}</strong></div>
      <div class="row-between"><span>Plan</span><strong>${esc(ck.plan.name)} — ${esc(ck.billing_period)}</strong></div>
      <div class="row-between"><span>Order ID</span><code>${esc(ck.order_id)}</code></div>
      <div class="row-between"><span>Total Amount</span><strong>${esc(formatPrice(ck.amount_subunit, ck.currency))}</strong></div>
    `;
    $("sandbox-modal").classList.remove("hidden");
  } catch (err) {
    toast(err.message, "error");
  }
}

async function verifyPayment(orderId, paymentId, signature) {
  const data = await api("/api/billing/verify", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ order_id: orderId, payment_id: paymentId, signature }),
  });
  appState.subscription = data.subscription;
  await refreshStudioState();
  await loadPlans();
  await refreshAccountSummary();
  toast(`Upgraded to ${data.subscription.plan.name} plan!`, "success");
  showView("studio");
}

// Account & Billing View
async function refreshAccountSummary() {
  if (!appState.user) return;
  const data = await api("/api/account/summary");
  appState.user = data.user;
  appState.subscription = data.subscription;
  const sub = data.subscription;

  $("acct-email").value = data.user.email;
  $("acct-fullname").value = data.user.full_name;
  $("acct-plan-name").textContent = sub.plan.name;
  $("acct-sub-status").textContent = sub.subscription.cancel_at_period_end
    ? "active (cancels at period end)"
    : sub.subscription.status;
  $("acct-period-end").textContent =
    sub.effective_plan_code === "free" ? "Lifetime Free" : (sub.subscription.current_period_end || "").slice(0, 10);
  const lim = sub.plan.monthly_render_limit;
  $("acct-renders-used").textContent =
    lim < 0 ? `${sub.renders_used_this_month} (Unlimited)` : `${sub.renders_used_this_month} / ${lim}`;

  $("btn-cancel-sub").classList.toggle(
    "hidden",
    sub.effective_plan_code === "free" || Boolean(sub.subscription.cancel_at_period_end)
  );

  const tbody = $("payments-tbody");
  const payments = data.payments || [];
  if (!payments.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="muted">No payments yet.</td></tr>';
    return;
  }
  tbody.innerHTML = payments
    .map(
      (p) => `
      <tr>
        <td><code>${esc(p.receipt_code)}</code><br><span class="muted small-note">${esc(p.payment_id || p.order_id)}</span></td>
        <td>${esc(p.plan_code.toUpperCase())}</td>
        <td>${esc(formatPrice(p.amount_subunit, p.currency))}</td>
        <td><span class="badge">${esc(p.status)}</span></td>
        <td class="muted">${esc((p.created_at || "").slice(0, 10))}</td>
      </tr>
    `
    )
    .join("");
}

function initAccountAndBillingUI() {
  $("btn-summary-cancel").addEventListener("click", () => {
    appState.pendingPlanCode = null;
    $("checkout-summary-modal").classList.add("hidden");
  });
  $("btn-summary-proceed").addEventListener("click", async () => {
    const code = appState.pendingPlanCode;
    $("checkout-summary-modal").classList.add("hidden");
    if (code) await startCheckout(code);
  });

  $("btn-sandbox-cancel").addEventListener("click", async () => {
    const order = appState.pendingSandboxOrder;
    appState.pendingSandboxOrder = null;
    $("sandbox-modal").classList.add("hidden");
    if (order) {
      await recordCheckoutOutcome(order.order_id, "", "Cancelled by customer", true);
      toast("Payment cancelled.", "info");
    }
  });
  $("btn-sandbox-fail").addEventListener("click", async () => {
    const order = appState.pendingSandboxOrder;
    appState.pendingSandboxOrder = null;
    $("sandbox-modal").classList.add("hidden");
    if (order) {
      await recordCheckoutOutcome(order.order_id, `pay_fail_${Date.now()}`, "Simulated payment failure", false);
      toast("Simulated payment failure recorded.", "error");
    }
  });
  $("btn-sandbox-confirm").addEventListener("click", async () => {
    if (!appState.pendingSandboxOrder) return;
    const orderId = appState.pendingSandboxOrder.order_id;
    appState.pendingSandboxOrder = null;
    $("sandbox-modal").classList.add("hidden");
    try {
      await verifyPayment(orderId, `pay_sandbox_${Date.now()}`, "");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  $("btn-acct-upgrade").addEventListener("click", async () => {
    await loadPlans();
    showView("pricing");
  });

  $("btn-cancel-sub").addEventListener("click", async () => {
    try {
      const data = await api("/api/billing/cancel", { method: "POST" });
      appState.subscription = data.subscription;
      await refreshAccountSummary();
      toast("Subscription renewal cancelled. Access remains until period end.", "info");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  $("profile-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const data = await api("/api/account/profile", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ full_name: $("acct-fullname").value.trim() }),
      });
      appState.user = data.user;
      updateHeaderForUser();
      toast("Profile updated.", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  $("password-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/account/change-password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          current_password: $("pw-current").value,
          new_password: $("pw-new").value,
        }),
      });
      $("pw-current").value = "";
      $("pw-new").value = "";
      toast("Password changed successfully.", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });
}

// Admin Payment Dashboard
function statusBadgeClass(st) {
  if (st === "paid") return "badge-paid";
  if (st === "created" || st === "pending") return "badge-warn";
  if (st === "failed" || st === "cancelled" || st === "refunded") return "badge-danger";
  return "";
}

function buildAdminQueryParams() {
  const params = new URLSearchParams();
  const s = $("admin-search").value.trim();
  const st = $("admin-status").value;
  const df = $("admin-date-from").value;
  const dt = $("admin-date-to").value;
  if (s) params.set("search", s);
  if (st && st !== "all") params.set("status", st);
  if (df) params.set("date_from", df);
  if (dt) params.set("date_to", dt);
  return params.toString();
}

async function refreshAdminPayments() {
  if (!appState.user || appState.user.role !== "admin") return;
  const qs = buildAdminQueryParams();
  $("btn-admin-export-csv").href = `/api/admin/payments/export.csv${qs ? `?${qs}` : ""}`;
  const data = await api(`/api/admin/payments${qs ? `?${qs}` : ""}`);
  const st = data.stats || {};
  $("kpi-revenue").textContent = formatPrice(st.total_revenue_subunit || 0, appState.currency);
  $("kpi-paid").textContent = String(st.successful_count || 0);
  $("kpi-pending").textContent = String(st.pending_count || 0);
  $("kpi-failed").textContent = String((st.failed_count || 0) + (st.refunded_count || 0));

  appState.adminPayments = data.payments || [];
  const tbody = $("admin-payments-tbody");
  if (!appState.adminPayments.length) {
    tbody.innerHTML = '<tr><td colspan="7" class="muted">No payment records match your filters.</td></tr>';
    return;
  }
  tbody.innerHTML = appState.adminPayments
    .map(
      (p) => `
      <tr>
        <td><strong>${esc(p.customer_name)}</strong><br><span class="muted small-note">${esc(p.customer_email)}</span></td>
        <td><code>${esc(p.payment_id || p.order_id)}</code><br><span class="muted small-note">${esc(p.receipt_code)}</span></td>
        <td>${esc(p.plan_name)}</td>
        <td>${esc(formatPrice(p.amount_subunit, p.currency))}</td>
        <td class="muted">${esc((p.created_at || "").slice(0, 19).replace("T", " "))}</td>
        <td><span class="badge ${statusBadgeClass(p.status)}">${esc(p.status)}</span></td>
        <td><button type="button" class="btn btn-secondary btn-sm" data-admin-detail="${p.id}">Details</button></td>
      </tr>
    `
    )
    .join("");

  tbody.querySelectorAll("[data-admin-detail]").forEach((btn) => {
    btn.addEventListener("click", () => openAdminPaymentModal(Number(btn.dataset.adminDetail)));
  });
}

async function openAdminPaymentModal(recordId) {
  try {
    const data = await api(`/api/admin/payments/${recordId}`);
    const p = data.payment;
    appState.selectedAdminPayment = p;
    $("admin-detail-body").innerHTML = `
      <div class="row-between"><span>Customer</span><strong>${esc(p.customer_name)} (${esc(p.customer_email)})</strong></div>
      <div class="row-between"><span>Receipt Code</span><code>${esc(p.receipt_code)}</code></div>
      <div class="row-between"><span>Order ID</span><code>${esc(p.order_id)}</code></div>
      <div class="row-between"><span>Payment ID</span><code>${esc(p.payment_id || "—")}</code></div>
      <div class="row-between"><span>Plan &amp; Period</span><span>${esc(p.plan_name)} • ${esc(p.billing_period)}</span></div>
      <div class="row-between"><span>Amount</span><strong>${esc(formatPrice(p.amount_subunit, p.currency))}</strong></div>
      <div class="row-between"><span>Method / Provider</span><span>${esc(p.payment_method || "—")} (${esc(p.provider)})</span></div>
      <div class="row-between"><span>Status</span><span class="badge ${statusBadgeClass(p.status)}">${esc(p.status)}</span></div>
      ${p.failure_reason ? `<div class="row-between"><span>Failure Reason</span><span class="muted">${esc(p.failure_reason)}</span></div>` : ""}
      ${p.refund_id ? `<div class="row-between"><span>Refund ID</span><code>${esc(p.refund_id)}</code></div>` : ""}
    `;
    const canRefund = p.status === "paid";
    $("admin-refund-box").classList.toggle("hidden", !canRefund);
    $("btn-admin-issue-refund").classList.toggle("hidden", !canRefund);
    $("admin-refund-reason").value = "";
    $("admin-payment-modal").classList.remove("hidden");
  } catch (err) {
    toast(err.message, "error");
  }
}

function initAdminUI() {
  document.querySelectorAll("[data-admin-tab]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const t = btn.dataset.adminTab;
      document.querySelectorAll("[data-admin-tab]").forEach((b) => {
        const a = b.dataset.adminTab === t;
        b.classList.toggle("active", a);
        b.setAttribute("aria-selected", String(a));
      });
      $("admin-pane-payments").classList.toggle("hidden", t !== "payments");
      $("admin-pane-plans").classList.toggle("hidden", t !== "plans");
      $("admin-pane-users").classList.toggle("hidden", t !== "users");
      if (t === "plans") await refreshAdminPlans();
      if (t === "users") await refreshAdminUsers();
    });
  });

  $("admin-filter-form").addEventListener("submit", (e) => {
    e.preventDefault();
    refreshAdminPayments();
  });
  $("btn-admin-refresh").addEventListener("click", async () => {
    await Promise.all([refreshAdminPayments(), refreshAdminPlans(), refreshAdminUsers()]);
    toast("Admin dashboard refreshed.", "info");
  });
  $("btn-admin-clear").addEventListener("click", () => {
    $("admin-search").value = "";
    $("admin-status").value = "all";
    $("admin-date-from").value = "";
    $("admin-date-to").value = "";
    refreshAdminPayments();
  });
  $("admin-user-search-form").addEventListener("submit", (e) => {
    e.preventDefault();
    refreshAdminUsers();
  });
  $("btn-admin-detail-close").addEventListener("click", () => {
    appState.selectedAdminPayment = null;
    $("admin-payment-modal").classList.add("hidden");
  });
  $("btn-admin-issue-refund").addEventListener("click", async () => {
    const p = appState.selectedAdminPayment;
    if (!p) return;
    try {
      await api(`/api/admin/payments/${p.id}/refund`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reason: $("admin-refund-reason").value.trim() }),
      });
      $("admin-payment-modal").classList.add("hidden");
      await refreshAdminPayments();
      toast(`Refund issued for ${p.receipt_code}.`, "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });
}

async function refreshAdminPlans() {
  if (!appState.user || appState.user.role !== "admin") return;
  const data = await api("/api/admin/plans");
  const container = $("admin-plans-editor");
  container.innerHTML = "";
  (data.plans || []).forEach((pl) => {
    const form = document.createElement("form");
    form.className = "subcard stack-gap";
    const priceMajor = (Number(pl.price_subunit) || 0) / 100;
    form.innerHTML = `
      <div class="row-between"><strong>${esc(pl.code.toUpperCase())} PLAN</strong><span class="badge">${esc(pl.currency)}</span></div>
      <div class="field">
        <label for="adm-pl-name-${esc(pl.code)}">Display Name</label>
        <input id="adm-pl-name-${esc(pl.code)}" class="input input-sm" value="${esc(pl.name)}" required />
      </div>
      <div class="field">
        <label for="adm-pl-price-${esc(pl.code)}">Monthly Price (${esc(pl.currency)})</label>
        <input id="adm-pl-price-${esc(pl.code)}" type="number" step="1" min="0" class="input input-sm" value="${priceMajor}" ${pl.code === "free" ? "disabled" : ""} />
      </div>
      <div class="field">
        <label for="adm-pl-limit-${esc(pl.code)}">Monthly Render Limit (-1 = Unlimited)</label>
        <input id="adm-pl-limit-${esc(pl.code)}" type="number" min="-1" class="input input-sm" value="${pl.monthly_render_limit}" />
      </div>
      <div class="field">
        <label for="adm-pl-upload-${esc(pl.code)}">Max Upload (MB)</label>
        <input id="adm-pl-upload-${esc(pl.code)}" type="number" min="10" max="10240" class="input input-sm" value="${pl.max_upload_mb}" />
      </div>
      <div class="field">
        <label for="adm-pl-qual-${esc(pl.code)}">Max Export Quality</label>
        <select id="adm-pl-qual-${esc(pl.code)}" class="input input-sm">
          ${["720p", "1080p", "2k", "4k"]
            .map((q) => `<option value="${q}" ${pl.max_export_quality === q ? "selected" : ""}>${q.toUpperCase()}</option>`)
            .join("")}
        </select>
      </div>
      <button type="submit" class="btn btn-primary btn-sm">Save ${esc(pl.code.toUpperCase())}</button>
    `;
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const majorVal = Number($(`adm-pl-price-${pl.code}`).value || 0);
        await api(`/api/admin/plans/${encodeURIComponent(pl.code)}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            name: $(`adm-pl-name-${pl.code}`).value.trim(),
            price_subunit: pl.code === "free" ? 0 : Math.round(majorVal * 100),
            monthly_render_limit: Number($(`adm-pl-limit-${pl.code}`).value),
            max_upload_mb: Number($(`adm-pl-upload-${pl.code}`).value),
            max_export_quality: $(`adm-pl-qual-${pl.code}`).value,
          }),
        });
        await Promise.all([loadPlans(), refreshStudioState()]);
        toast(`Saved ${pl.code.toUpperCase()} plan settings!`, "success");
      } catch (err) {
        toast(err.message, "error");
      }
    });
    container.appendChild(form);
  });
}

async function refreshAdminUsers() {
  if (!appState.user || appState.user.role !== "admin") return;
  const q = $("admin-user-search").value.trim();
  const data = await api(`/api/admin/users${q ? `?search=${encodeURIComponent(q)}` : ""}`);
  const tbody = $("admin-users-tbody");
  const users = data.users || [];
  if (!users.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="muted">No users found.</td></tr>';
    return;
  }
  tbody.innerHTML = users
    .map(
      (u) => `
      <tr>
        <td><strong>${esc(u.full_name)}</strong><br><span class="muted small-note">${esc(u.email)}</span></td>
        <td><span class="badge ${u.role === "admin" ? "badge-pro" : ""}">${esc(u.role)}</span></td>
        <td>
          <select class="input input-sm" data-user-plan="${u.id}" aria-label="Plan for ${esc(u.email)}">
            ${["free", "basic", "pro"]
              .map((c) => `<option value="${c}" ${u.active_plan === c ? "selected" : ""}>${c.toUpperCase()}</option>`)
              .join("")}
          </select>
        </td>
        <td><span class="badge ${u.is_active ? "badge-paid" : "badge-danger"}">${u.is_active ? "active" : "disabled"}</span></td>
        <td>
          <div class="button-row">
            <button type="button" class="btn btn-secondary btn-sm" data-save-user-plan="${u.id}">Save Plan</button>
            ${
              Number(u.id) !== Number(appState.user.id)
                ? `<button type="button" class="btn btn-danger-ghost btn-sm" data-toggle-user="${u.id}" data-next-active="${u.is_active ? "0" : "1"}">${
                    u.is_active ? "Disable" : "Enable"
                  }</button>`
                : ""
            }
          </div>
        </td>
      </tr>
    `
    )
    .join("");

  tbody.querySelectorAll("[data-save-user-plan]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const uid = btn.dataset.saveUserPlan;
      const sel = tbody.querySelector(`[data-user-plan="${uid}"]`);
      try {
        await api(`/api/admin/users/${uid}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ plan_code: sel.value }),
        });
        toast("User subscription plan updated.", "success");
        await refreshAdminUsers();
      } catch (err) {
        toast(err.message, "error");
      }
    });
  });

  tbody.querySelectorAll("[data-toggle-user]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const uid = btn.dataset.toggleUser;
      const nextActive = btn.dataset.nextActive === "1";
      try {
        await api(`/api/admin/users/${uid}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ is_active: nextActive }),
        });
        toast(nextActive ? "User enabled." : "User disabled.", "info");
        await refreshAdminUsers();
      } catch (err) {
        toast(err.message, "error");
      }
    });
  });
}

async function enterSignedInApp() {
  updateHeaderForUser();
  const tasks = [refreshStudioState(), loadPlans(), refreshAccountSummary()];
  if (appState.user?.role === "admin") {
    tasks.push(refreshAdminPayments());
  }
  await Promise.all(tasks);
  showView("studio");
}

// Bootstrap
async function init() {
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const view = btn.dataset.view;
      if (view === "pricing") await loadPlans();
      if (view === "account") await refreshAccountSummary();
      if (view === "admin") await refreshAdminPayments();
      showView(view);
    });
  });

  initAuthUI();
  initStudioUI();
  initAccountAndBillingUI();
  initAdminUI();

  await loadPlans();
  try {
    const me = await api("/api/auth/me");
    appState.user = me.user;
    appState.subscription = me.subscription;
    await enterSignedInApp();
  } catch {
    updateHeaderForUser();
    showView("auth");
  }
}

init();
