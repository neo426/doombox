/* DoomBox — TouchTunes-style Local Hi-Fi Jukebox Frontend */
(() => {
  "use strict";

  const USER_COLORS = [
    ["#e3a76d", "rgba(227, 167, 109, 0.16)"],
    ["#6cc3a4", "rgba(108, 195, 164, 0.16)"],
    ["#8ab4f8", "rgba(138, 180, 248, 0.16)"],
    ["#f28b82", "rgba(242, 139, 130, 0.16)"],
    ["#c58af9", "rgba(197, 138, 249, 0.16)"],
    ["#fdd663", "rgba(253, 214, 99, 0.16)"],
  ];

  const state = {
    data: null,
    tracks: [],
    artists: [],
    selectedArtist: "",
    query: "",
    isHost: false,
    lastQrUrl: "",
    toastTimer: null,
    searchTimer: null,
  };

  const els = {
    title: document.getElementById("jukebox-title"),
    subtitle: document.getElementById("library-subtitle"),
    turnRulePill: document.getElementById("turn-rule-pill"),
    demoPill: document.getElementById("demo-pill"),
    hostOpenBtn: document.getElementById("host-open-btn"),
    reqBadge: document.getElementById("req-badge"),

    npArtFallback: document.getElementById("np-art-fallback"),
    npArtImg: document.getElementById("np-art-img"),
    npStatusPill: document.getElementById("np-status-pill"),
    npQualityPill: document.getElementById("np-quality-pill"),
    npTurnPill: document.getElementById("np-turn-pill"),
    npTitle: document.getElementById("np-title"),
    npArtist: document.getElementById("np-artist"),
    npProgressFill: document.getElementById("np-progress-fill"),
    npElapsed: document.getElementById("np-elapsed"),
    npDuration: document.getElementById("np-duration"),
    hostQuickTransport: document.getElementById("host-quick-transport"),
    quickPauseBtn: document.getElementById("quick-pause-btn"),
    quickSkipBtn: document.getElementById("quick-skip-btn"),

    qrContainer: document.getElementById("qr-container"),
    kioskUrlText: document.getElementById("kiosk-url-text"),

    guestNameInput: document.getElementById("guest-name-input"),
    searchInput: document.getElementById("search-input"),
    clearSearchBtn: document.getElementById("clear-search-btn"),
    artistChips: document.getElementById("artist-chips"),

    catalogCount: document.getElementById("catalog-count"),
    frozenBanner: document.getElementById("frozen-banner"),
    trackList: document.getElementById("track-list"),
    missingCard: document.getElementById("missing-card"),
    missingQueryLabel: document.getElementById("missing-query-label"),
    requestMissingBtn: document.getElementById("request-missing-btn"),

    turnSummary: document.getElementById("turn-summary"),
    participantsStrip: document.getElementById("participants-strip"),
    queueList: document.getElementById("queue-list"),
    historyList: document.getElementById("history-list"),

    hostDialog: document.getElementById("host-dialog"),
    hostCloseBtn: document.getElementById("host-close-btn"),
    hostLoginForm: document.getElementById("host-login-form"),
    hostPinInput: document.getElementById("host-pin-input"),
    hostLoginErr: document.getElementById("host-login-err"),
    hostControlsBody: document.getElementById("host-controls-body"),
    hostPauseBtn: document.getElementById("host-pause-btn"),
    hostSkipBtn: document.getElementById("host-skip-btn"),
    hostRescanBtn: document.getElementById("host-rescan-btn"),
    hostClearBtn: document.getElementById("host-clear-btn"),
    hostVolSlider: document.getElementById("host-vol-slider"),
    hostVolVal: document.getElementById("host-vol-val"),
    ruleSpt: document.getElementById("rule-spt"),
    ruleMaxLen: document.getElementById("rule-maxlen"),
    ruleFrozen: document.getElementById("rule-frozen"),
    ruleDups: document.getElementById("rule-dups"),
    ruleAutoq: document.getElementById("rule-autoq"),
    ruleMusicDir: document.getElementById("rule-music-dir"),
    ruleSaveBtn: document.getElementById("rule-save-btn"),
    demoDropBtn: document.getElementById("demo-drop-btn"),
    missingInboxList: document.getElementById("missing-inbox-list"),
    hostLogoutBtn: document.getElementById("host-logout-btn"),

    toast: document.getElementById("toast"),
  };

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtTime(sec) {
    const s = Math.max(0, Math.floor(sec || 0));
    const m = Math.floor(s / 60);
    const rem = s % 60;
    return `${m}:${String(rem).padStart(2, "0")}`;
  }

  function userColor(name) {
    let h = 0;
    const str = String(name || "Guest").toLowerCase();
    for (let i = 0; i < str.length; i++) h = (h * 31 + str.charCodeAt(i)) >>> 0;
    return USER_COLORS[h % USER_COLORS.length];
  }

  function showToast(msg) {
    els.toast.textContent = msg;
    els.toast.hidden = false;
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => {
      els.toast.hidden = true;
    }, 3200);
  }

  async function api(path, options = {}) {
    const res = await fetch(path, {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const payload = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(payload.error || `Request failed (${res.status})`);
    return payload;
  }

  function getGuestName() {
    const val = (els.guestNameInput.value || "").trim();
    if (val) return val;
    return state.isHost ? state.data?.settings?.host_name || "Host" : "Guest";
  }

  async function refreshState() {
    const data = await api("/api/jukebox/state");
    renderState(data);
  }

  async function refreshLibrary() {
    const params = new URLSearchParams();
    if (state.query) params.set("q", state.query);
    if (state.selectedArtist) params.set("artist", state.selectedArtist);
    params.set("limit", "100");
    const res = await api(`/api/jukebox/library?${params.toString()}`);
    state.tracks = res.tracks || [];
    state.artists = res.artists || [];
    renderArtists();
    renderCatalog();
  }

  function renderState(data) {
    const prevCount = state.data?.library?.total_tracks;
    state.data = data;
    state.isHost = Boolean(data.is_host);
    const s = data.settings || {};
    const lib = data.library || {};
    const pl = data.player || {};
    const jb = data.jukebox || {};

    els.title.textContent = s.jukebox_name || "DoomBox Hi-Fi Jukebox";
    els.subtitle.textContent = `${lib.total_tracks || 0} tracks · ${lib.hires_tracks || 0} Hi-Res · Player: ${pl.backend || "ready"}`;
    els.turnRulePill.textContent = `${jb.songs_per_turn || 2} songs / turn`;
    els.demoPill.hidden = !data.demo;
    els.frozenBanner.hidden = !s.guest_queue_frozen;

    const pendingReqs = jb.pending_request_count || 0;
    els.reqBadge.textContent = String(pendingReqs);
    els.reqBadge.hidden = pendingReqs === 0;

    // QR Code for Wi-Fi Guests
    if (data.kiosk_url && data.kiosk_url !== state.lastQrUrl) {
      state.lastQrUrl = data.kiosk_url;
      els.kioskUrlText.textContent = data.kiosk_url;
      if (typeof window.renderDoomBoxQR === "function") {
        els.qrContainer.innerHTML = window.renderDoomBoxQR(data.kiosk_url);
      }
    }

    // Now Playing Stage
    const np = jb.now_playing;
    if (np && np.track) {
      const tr = np.track;
      els.npTitle.textContent = tr.title || "Untitled";
      els.npArtist.textContent = `${tr.artist || "Unknown"} · ${tr.album || ""}`;
      els.npStatusPill.textContent = pl.paused ? "PAUSED" : "NOW PLAYING";
      els.npStatusPill.className = `pill ${pl.paused ? "warn-pill" : "ok-pill"}`;
      els.npQualityPill.textContent = tr.quality_badge || tr.fmt?.toUpperCase() || "AUDIO";
      els.npQualityPill.hidden = false;
      els.npTurnPill.textContent = np.priority
        ? `⚡ Host Priority (${np.requester})`
        : `${np.requester} · Turn ${np.turn_slot || 1}/${jb.songs_per_turn || 2}`;
      els.npTurnPill.hidden = false;

      if (tr.has_art) {
        els.npArtImg.src = `/api/jukebox/art/${encodeURIComponent(tr.track_id)}`;
        els.npArtImg.hidden = false;
        els.npArtFallback.hidden = true;
      } else {
        els.npArtImg.hidden = true;
        els.npArtFallback.hidden = false;
        els.npArtFallback.textContent = (tr.artist || "DB").slice(0, 2).toUpperCase();
      }
    } else {
      els.npTitle.textContent = "Queue a song to start the jukebox";
      els.npArtist.textContent = "Type an artist or track below — fair round-robin turns apply automatically";
      els.npStatusPill.textContent = "IDLE";
      els.npStatusPill.className = "pill";
      els.npQualityPill.hidden = true;
      els.npTurnPill.hidden = true;
      els.npArtImg.hidden = true;
      els.npArtFallback.hidden = false;
      els.npArtFallback.textContent = "DB";
    }

    const dur = pl.duration_sec || 0;
    const elapsed = pl.elapsed_sec || 0;
    const pct = dur > 0 ? Math.min(100, (elapsed / dur) * 100) : 0;
    els.npProgressFill.style.width = `${pct.toFixed(1)}%`;
    els.npElapsed.textContent = fmtTime(elapsed);
    els.npDuration.textContent = fmtTime(dur);

    els.hostQuickTransport.hidden = !state.isHost;
    els.quickPauseBtn.textContent = pl.paused ? "Resume ▶" : "Pause ❚❚";

    // Render Queue & Participants
    renderQueue(jb);

    // Sync Host Dialog
    els.hostLoginForm.hidden = state.isHost;
    els.hostControlsBody.hidden = !state.isHost;
    if (state.isHost) {
      els.hostVolSlider.value = String(pl.volume ?? 85);
      els.hostVolVal.textContent = `${pl.volume ?? 85}%`;
      els.ruleSpt.value = String(s.songs_per_turn || 2);
      els.ruleMaxLen.value = String(s.max_track_minutes ?? 12);
      els.ruleFrozen.checked = Boolean(s.guest_queue_frozen);
      els.ruleDups.checked = Boolean(s.block_duplicates);
      els.ruleAutoq.checked = Boolean(s.auto_queue_fulfilled);
      if (document.activeElement !== els.ruleMusicDir) {
        els.ruleMusicDir.value = s.music_dir || "";
      }
      els.demoDropBtn.hidden = !data.demo;
      renderMissingInbox(jb.missing_requests || []);
    }

    // Auto-refresh catalog if watcher discovered newly added files!
    if (prevCount !== undefined && prevCount !== lib.total_tracks) {
      refreshLibrary().catch(() => {});
    }
  }

  function renderArtists() {
    const chips = [
      `<button type="button" class="chip ${!state.selectedArtist ? "active" : ""}" data-artist="">All Artists</button>`,
    ];
    for (const a of state.artists.slice(0, 24)) {
      const active = state.selectedArtist === a.artist ? "active" : "";
      chips.push(
        `<button type="button" class="chip ${active}" data-artist="${esc(a.artist)}">${esc(a.artist)} (${a.count})</button>`
      );
    }
    els.artistChips.innerHTML = chips.join("");
  }

  function renderCatalog() {
    els.catalogCount.textContent = `${state.tracks.length} track${state.tracks.length === 1 ? "" : "s"} shown`;
    if (!state.tracks.length) {
      els.trackList.innerHTML = `<div class="muted" style="padding:18px 6px;">No matching songs in the local library yet.</div>`;
    } else {
      els.trackList.innerHTML = state.tracks
        .map(
          (t) => `
          <div class="track-row">
            <div class="track-info">
              <div class="track-title">${esc(t.title)}</div>
              <div class="track-sub">
                <span>${esc(t.artist)}</span>
                <span>·</span>
                <span>${esc(t.album)}</span>
                <span class="pill mono">${esc(t.quality_badge)}</span>
                <span class="mono">${fmtTime(t.duration_sec)}</span>
              </div>
            </div>
            <div class="track-actions">
              ${
                state.isHost
                  ? `<button type="button" class="btn btn-secondary btn-xs queue-prio-btn" data-id="${esc(t.track_id)}" title="Play Next (Host Priority)">⚡ Next</button>`
                  : ""
              }
              <button type="button" class="btn btn-primary btn-xs queue-add-btn" data-id="${esc(t.track_id)}">+ Queue</button>
            </div>
          </div>`
        )
        .join("");
    }

    // Show "Request Missing Song" card whenever user has typed a search query
    const q = state.query.trim();
    if (q.length >= 2) {
      els.missingQueryLabel.textContent = q;
      els.missingCard.hidden = false;
    } else {
      els.missingCard.hidden = true;
    }
  }

  function renderQueue(jb) {
    const parts = jb.participants || [];
    els.participantsStrip.innerHTML = parts
      .map((p) => {
        const [fg, bg] = userColor(p.name);
        return `<span class="pill" style="color:${fg};background:${bg};border-color:${fg}55">${esc(p.name)} (${p.queued_count})${p.is_current_turn ? " ★" : ""}</span>`;
      })
      .join("");

    const q = jb.queue || [];
    els.turnSummary.textContent = q.length
      ? `${q.length} queued · ${jb.songs_per_turn || 2} songs per guest turn`
      : "Queue is empty — pick a song!";

    if (!q.length) {
      els.queueList.innerHTML = `<div class="muted" style="padding:14px 4px;">No upcoming tracks queued yet.</div>`;
    } else {
      els.queueList.innerHTML = q
        .map((item, idx) => {
          const [fg, bg] = userColor(item.requester);
          const tag = item.priority
            ? `⚡ Host Priority (${item.requester})`
            : `${item.requester} · Turn ${item.turn_slot}/${jb.songs_per_turn || 2}`;
          return `
            <div class="queue-row ${item.priority ? "priority-row" : ""}">
              <div class="queue-pos">${idx + 1}</div>
              <div class="queue-meta">
                <div class="track-title">${esc(item.track.title)}</div>
                <div class="muted">${esc(item.track.artist)} · ${fmtTime(item.track.duration_sec)}</div>
                <span class="queue-user-tag" style="color:${fg};background:${bg}">${esc(tag)}</span>
              </div>
              ${
                state.isHost
                  ? `<div class="track-actions">
                      ${!item.priority ? `<button type="button" class="btn btn-subtle btn-xs host-promote-btn" data-qid="${esc(item.queue_id)}" title="Play Next">⚡</button>` : ""}
                      <button type="button" class="btn btn-danger-outline btn-xs host-veto-btn" data-qid="${esc(item.queue_id)}" title="Veto / Remove">✕</button>
                    </div>`
                  : ""
              }
            </div>`;
        })
        .join("");
    }

    const hist = jb.history || [];
    els.historyList.innerHTML = hist.length
      ? hist.slice(0, 12).map((h) => `<li>${esc(h.played_at)} · <strong>${esc(h.title)}</strong> — ${esc(h.artist)} (${esc(h.requester)})</li>`).join("")
      : `<li>No tracks played yet.</li>`;
  }

  function renderMissingInbox(list) {
    if (!list.length) {
      els.missingInboxList.innerHTML = `<div class="muted">No guest missing-song requests yet.</div>`;
      return;
    }
    els.missingInboxList.innerHTML = list
      .map((r) => {
        const pillCls = r.status === "queued" || r.status === "ready" ? "ok-pill" : "warn-pill";
        return `
          <div class="inbox-row">
            <div>
              <strong>${esc(r.query)}</strong>
              <div class="muted">Asked by ${esc(r.requester)}${r.matched_label ? ` → Matched: ${esc(r.matched_label)}` : ""}</div>
            </div>
            <div class="track-actions">
              <span class="pill ${pillCls}">${esc(r.status.toUpperCase())}</span>
              <button type="button" class="btn btn-subtle btn-xs dismiss-req-btn" data-rid="${esc(r.request_id)}">✕</button>
            </div>
          </div>`;
      })
      .join("");
  }

  // Event Listeners
  els.guestNameInput.value = localStorage.getItem("doombox_guest_name") || "";
  els.guestNameInput.addEventListener("input", () => {
    localStorage.setItem("doombox_guest_name", els.guestNameInput.value.trim());
  });

  els.searchInput.addEventListener("input", () => {
    state.query = els.searchInput.value;
    els.clearSearchBtn.hidden = !state.query;
    clearTimeout(state.searchTimer);
    state.searchTimer = setTimeout(() => refreshLibrary().catch(() => {}), 140);
  });

  els.clearSearchBtn.addEventListener("click", () => {
    state.query = "";
    els.searchInput.value = "";
    els.clearSearchBtn.hidden = true;
    refreshLibrary().catch(() => {});
  });

  els.artistChips.addEventListener("click", (e) => {
    const chip = e.target.closest(".chip");
    if (!chip) return;
    state.selectedArtist = chip.dataset.artist || "";
    refreshLibrary().catch(() => {});
  });

  els.trackList.addEventListener("click", async (e) => {
    const addBtn = e.target.closest(".queue-add-btn");
    const prioBtn = e.target.closest(".queue-prio-btn");
    const btn = addBtn || prioBtn;
    if (!btn) return;
    const requester = getGuestName();
    try {
      const res = await api("/api/jukebox/queue", {
        method: "POST",
        body: JSON.stringify({
          track_id: btn.dataset.id,
          requester,
          priority: Boolean(prioBtn),
        }),
      });
      renderState(res.state);
      showToast(prioBtn ? "Added to Host Play Next!" : `Queued for ${requester}!`);
    } catch (err) {
      showToast(err.message);
    }
  });

  els.requestMissingBtn.addEventListener("click", async () => {
    const q = state.query.trim();
    if (!q) return;
    const requester = getGuestName();
    try {
      const res = await api("/api/jukebox/request-missing", {
        method: "POST",
        body: JSON.stringify({ requester, query: q }),
      });
      renderState(res.state);
      showToast(`Sent request "${q}" to Host — pick another song while you wait!`);
    } catch (err) {
      showToast(err.message);
    }
  });

  els.queueList.addEventListener("click", async (e) => {
    const veto = e.target.closest(".host-veto-btn");
    const promo = e.target.closest(".host-promote-btn");
    if (veto) {
      const res = await api("/api/host/veto", { method: "POST", body: JSON.stringify({ queue_id: veto.dataset.qid }) });
      renderState(res.state);
      showToast("Track vetoed");
    } else if (promo) {
      const res = await api("/api/host/promote", { method: "POST", body: JSON.stringify({ queue_id: promo.dataset.qid }) });
      renderState(res.state);
      showToast("Promoted to Play Next");
    }
  });

  // Host Controls Modal
  els.hostOpenBtn.addEventListener("click", () => {
    els.hostLoginErr.hidden = true;
    els.hostDialog.showModal();
  });
  els.hostCloseBtn.addEventListener("click", () => els.hostDialog.close());

  els.hostLoginForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    els.hostLoginErr.hidden = true;
    try {
      const res = await api("/api/host/login", { method: "POST", body: JSON.stringify({ pin: els.hostPinInput.value }) });
      els.hostPinInput.value = "";
      renderState(res.state);
      renderCatalog();
      showToast("Host Controls Unlocked");
    } catch (err) {
      els.hostLoginErr.textContent = err.message;
      els.hostLoginErr.hidden = false;
    }
  });

  els.hostLogoutBtn.addEventListener("click", async () => {
    const res = await api("/api/host/logout", { method: "POST", body: "{}" });
    renderState(res.state);
    renderCatalog();
    els.hostDialog.close();
  });

  const doPause = async () => {
    const res = await api("/api/host/pause", { method: "POST", body: "{}" });
    renderState(res.state);
  };
  const doSkip = async () => {
    const res = await api("/api/host/skip", { method: "POST", body: "{}" });
    renderState(res.state);
  };
  els.hostPauseBtn.addEventListener("click", doPause);
  els.quickPauseBtn.addEventListener("click", doPause);
  els.hostSkipBtn.addEventListener("click", doSkip);
  els.quickSkipBtn.addEventListener("click", doSkip);

  els.hostRescanBtn.addEventListener("click", async () => {
    const res = await api("/api/host/rescan", { method: "POST", body: "{}" });
    renderState(res.state);
    await refreshLibrary();
    showToast(`Rescanned library: ${res.scan?.total || 0} tracks (+${res.scan?.added || 0} new)`);
  });

  els.hostClearBtn.addEventListener("click", async () => {
    const res = await api("/api/host/clear-guests", { method: "POST", body: "{}" });
    renderState(res.state);
    showToast(`Cleared ${res.removed} guest track(s)`);
  });

  els.hostVolSlider.addEventListener("input", () => {
    els.hostVolVal.textContent = `${els.hostVolSlider.value}%`;
  });
  els.hostVolSlider.addEventListener("change", async () => {
    const res = await api("/api/host/volume", { method: "POST", body: JSON.stringify({ volume: Number(els.hostVolSlider.value) }) });
    renderState(res.state);
  });

  const saveRules = async () => {
    const res = await api("/api/host/settings", {
      method: "POST",
      body: JSON.stringify({
        songs_per_turn: Number(els.ruleSpt.value),
        max_track_minutes: Number(els.ruleMaxLen.value),
        guest_queue_frozen: els.ruleFrozen.checked,
        block_duplicates: els.ruleDups.checked,
        auto_queue_fulfilled: els.ruleAutoq.checked,
        music_dir: els.ruleMusicDir.value.trim(),
      }),
    });
    renderState(res.state);
    await refreshLibrary();
    showToast("Jukebox rules updated");
  };
  [els.ruleSpt, els.ruleMaxLen, els.ruleFrozen, els.ruleDups, els.ruleAutoq].forEach((el) =>
    el.addEventListener("change", saveRules)
  );
  els.ruleSaveBtn.addEventListener("click", saveRules);

  els.missingInboxList.addEventListener("click", async (e) => {
    const btn = e.target.closest(".dismiss-req-btn");
    if (!btn) return;
    const res = await api("/api/host/dismiss-request", {
      method: "POST",
      body: JSON.stringify({ request_id: btn.dataset.rid }),
    });
    renderState(res.state);
  });

  els.demoDropBtn.addEventListener("click", async () => {
    const pending = (state.data?.jukebox?.missing_requests || []).find((r) => r.status === "pending");
    const label = pending ? pending.query : "Black Sabbath - War Pigs";
    const parts = label.includes("-") ? label.split("-", 2) : ["Added Artist", label];
    const res = await api("/api/host/demo-drop", {
      method: "POST",
      body: JSON.stringify({ artist: parts[0].trim(), title: parts[1].trim() }),
    });
    renderState(res.state);
    await refreshLibrary();
    showToast(`Dropped "${res.track.artist} — ${res.track.title}" into library!`);
  });

  // Boot & Poll
  refreshState().then(refreshLibrary).catch((err) => showToast(err.message));
  setInterval(() => {
    if (!document.hidden) refreshState().catch(() => {});
  }, 2000);
})();
