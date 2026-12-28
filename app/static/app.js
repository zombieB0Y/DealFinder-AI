(() => {
  let activeHuntId = null;
  let activeHuntData = null;
  let activeJobId = null;
  let jobTimer = null;
  let activeTab = "ranked";
  let activeSource = "all";
  let lastIngestTs = 0;
  let lastResultsData = null;

  const FB_CITY_SLUGS = {
    marrakech: "marrakech",
    marrakesh: "marrakech",
    casablanca: "casablanca",
    rabat: "rabat",
    tanger: "tangier",
    tangier: "tangier",
    agadir: "agadir",
    fes: "fes",
    "fès": "fes",
    meknes: "meknes",
    "meknès": "meknes",
    oujda: "oujda",
    kenitra: "kenitra",
    "kénitra": "kenitra",
    tetouan: "tetouan",
    "tétouan": "tetouan",
    safi: "safi",
    mohammedia: "mohammedia",
    "el jadida": "eljadida",
    sale: "sale",
    "salé": "sale",
    temara: "temara",
    "témara": "temara",
  };

  function buildFbMarketplaceUrl(hunt) {
    const cityRaw = (hunt.city || "").trim().toLowerCase();
    const slug = FB_CITY_SLUGS[cityRaw] || "";
    const base = slug
      ? `https://www.facebook.com/marketplace/${slug}/search/`
      : "https://www.facebook.com/marketplace/search/";
    const params = new URLSearchParams();
    params.set("query", (hunt.keywords || hunt.query || "").trim());
    if (hunt.budget_max && hunt.budget_max > 0) {
      params.set("maxPrice", String(Math.round(hunt.budget_max * 2)));
    }
    params.set("sortBy", "creation_time_descend");
    return `${base}?${params.toString()}`;
  }

  const $ = (id) => document.getElementById(id);

  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined) continue;
      if (k === "class") node.className = v;
      else if (k === "text") node.textContent = String(v);
      else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
      else node.setAttribute(k, String(v));
    }
    for (const c of children) {
      if (c === null || c === undefined) continue;
      node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    }
    return node;
  }

  function fmtMad(val) {
    if (val === null || val === undefined) return "N/A";
    return `${Number(val).toLocaleString("en-US")} MAD`;
  }

  function timeAgo(ts) {
    if (!ts) return "never";
    const s = Math.max(0, Math.round(Date.now() / 1000 - ts));
    if (s < 60) return `${s}s ago`;
    if (s < 3600) return `${Math.floor(s / 60)}m ago`;
    return `${Math.floor(s / 3600)}h ago`;
  }

  function showError(msg) {
    const b = $("error-banner");
    if (!msg) {
      b.classList.add("hidden");
      b.textContent = "";
      return;
    }
    b.textContent = msg;
    b.classList.remove("hidden");
  }

  function showBlocked(msg) {
    const b = $("blocked-banner");
    if (!msg) {
      b.classList.add("hidden");
      return;
    }
    $("blocked-text").textContent = msg;
    b.classList.remove("hidden");
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json" },
      ...opts,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || data.detail || `HTTP ${res.status}`);
    }
    return data;
  }

  async function refreshStatus() {
    try {
      const s = await api("/api/status");
      const sel = $("provider-select");
      if (sel && s.provider && sel.value !== s.provider) {
        sel.value = s.provider;
      }
      const aiPill = $("ai-pill");
      if (s.ai_ready) {
        aiPill.textContent = `AI: ${s.model}`;
        aiPill.className = "pill ok";
        aiPill.title = "";
      } else {
        const err = String(s.ai_error || "unavailable");
        const shortErr = err.length > 60 ? err.slice(0, 57) + "..." : err;
        aiPill.textContent = `AI offline: ${shortErr}`;
        aiPill.className = "pill bad";
        aiPill.title = err;
      }

      $("hunt-pill").textContent = s.active_hunt_id
        ? `Hunt #${s.active_hunt_id}`
        : "No active hunt";

      const c = s.counts || {};
      $("count-pill").textContent = `${c.hunt_listings || 0} listings (${c.hunt_analysed || 0} ranked)`;

      if (s.last_ingest) {
        $("ingest-pill").textContent = `Last ingest: ${s.last_ingest.source} (${s.last_ingest.received}) ${timeAgo(s.last_ingest.ts)}`;
        if (s.last_ingest.ts && s.last_ingest.ts > lastIngestTs) {
          const isFirst = lastIngestTs === 0;
          lastIngestTs = s.last_ingest.ts;
          if (!isFirst && activeHuntId) {
            await loadResults(activeHuntId);
            await loadHunts();
          }
        }
      } else {
        $("ingest-pill").textContent = "Extension: setup";
      }

      if (s.active_hunt_id && s.active_hunt_id !== activeHuntId) {
        activeHuntId = s.active_hunt_id;
        await loadHunts();
        await loadResults(activeHuntId);
      }
    } catch (e) {
      $("ai-pill").textContent = "Server offline";
      $("ai-pill").className = "pill bad";
    }
  }

  async function loadHunts() {
    const data = await api("/api/hunts");
    activeHuntId = data.active_hunt_id;
    const list = $("hunts-list");
    list.textContent = "";

    if (!data.hunts.length) {
      list.appendChild(el("div", { class: "muted", text: "No hunts yet." }));
      updateActionButtons(null);
      return;
    }

    let activeHunt = null;
    for (const h of data.hunts) {
      const isActive = h.id === activeHuntId;
      if (isActive) activeHunt = h;
      const meta = [
        h.budget_max ? fmtMad(h.budget_max) : "No max",
        h.city || "",
        `${h.listing_count || 0} items`,
      ].filter(Boolean).join(" · ");

      const item = el(
        "div",
        {
          class: `hunt-item${isActive ? " active" : ""}`,
          onclick: () => activateHunt(h.id),
        },
        [
          el("div", {}, [
            el("div", { class: "hunt-item-title", text: h.query }),
            el("div", { class: "hunt-item-meta", text: meta }),
          ]),
          el("button", {
            class: "btn-icon",
            title: "Delete hunt",
            text: "×",
            onclick: (ev) => {
              ev.stopPropagation();
              deleteHunt(h.id);
            },
          }),
        ]
      );
      list.appendChild(item);
    }
    updateActionButtons(activeHunt);
  }

  function updateActionButtons(hunt) {
    activeHuntData = hunt || null;
    const enabled = Boolean(hunt);
    $("btn-edit").disabled = !enabled;
    $("btn-fetch").disabled = !enabled;
    $("btn-fb").disabled = !enabled;
    $("btn-rank").disabled = !enabled;
    $("btn-paste").disabled = !enabled;
    if (!hunt) {
      $("active-title").textContent = "Create or select a hunt to begin";
      $("active-meta").textContent = "";
      return;
    }
    $("active-title").textContent = hunt.query;
    const parts = [];
    if (hunt.budget_max) parts.push(`Budget: ${fmtMad(hunt.budget_max)}`);
    if (hunt.keywords) parts.push(`Keywords: ${hunt.keywords}`);
    if (hunt.city) parts.push(`City: ${hunt.city}`);
    if (hunt.auto_minutes > 0) parts.push(`Auto-refresh: ${hunt.auto_minutes}m`);
    if (hunt.notes) parts.push(`Notes: ${hunt.notes}`);
    $("active-meta").textContent = parts.join(" · ");
  }

  async function activateHunt(id) {
    showError("");
    showBlocked("");
    activeSource = "all";
    $("fb-hint").classList.add("hidden");
    await api(`/api/hunts/${id}/activate`, { method: "POST" });
    activeHuntId = id;
    await loadHunts();
    await loadResults(id);
    await refreshStatus();
  }

  async function deleteHunt(id) {
    if (!confirm("Delete this hunt and its listings?")) return;
    await api(`/api/hunts/${id}`, { method: "DELETE" });
    await loadHunts();
    if (activeHuntId) {
      await loadResults(activeHuntId);
    } else {
      $("results-list").textContent = "";
      $("summary-card").classList.add("hidden");
      $("results-empty").classList.remove("hidden");
    }
    await refreshStatus();
  }

  function renderSummary(summary, results) {
    const box = $("summary-card");
    box.textContent = "";
    if (!summary) {
      box.classList.add("hidden");
      return;
    }
    box.classList.remove("hidden");
    const byId = new Map(results.map((r) => [r.id, r]));
    const grid = el("div", { class: "summary-grid" });

    if (summary.best_pick_id && byId.has(summary.best_pick_id)) {
      const bp = byId.get(summary.best_pick_id);
      grid.appendChild(
        el("div", {}, [
          el("strong", { text: "Best pick: " }),
          el("span", { text: `${bp.title} (${fmtMad(bp.price)}) — score ${bp.analysis?.overall ?? "?"}` }),
        ])
      );
    }
    if (summary.market_overview) {
      grid.appendChild(el("div", { text: summary.market_overview }));
    }
    if (Array.isArray(summary.advice) && summary.advice.length) {
      const ul = el("ul", { class: "summary-list" });
      for (const tip of summary.advice) ul.appendChild(el("li", { text: tip }));
      grid.appendChild(el("div", {}, [el("strong", { text: "Buying & negotiation advice:" }), ul]));
    }
    box.appendChild(el("h2", { text: "AI Buyer Advice" }));
    box.appendChild(grid);
  }

  function formatPosted(postedAt, postedLabel) {
    if (postedAt) {
      const dt = new Date(postedAt);
      if (!Number.isNaN(dt.getTime())) {
        const ageDays = Math.max(0, Math.floor((Date.now() - dt.getTime()) / 86400000));
        const dateStr = dt.toLocaleDateString("en-US", {
          month: "short",
          day: "numeric",
          year: "numeric",
        });
        const label = ageDays === 0 ? `${dateStr} (today)` : `${dateStr} (${ageDays}d ago)`;
        return { text: label, stale: ageDays > 30, fresh: ageDays <= 7 };
      }
    }
    if (postedLabel) {
      return { text: postedLabel, stale: false, fresh: false };
    }
    return null;
  }

  function openImageModal(title, images) {
    if (!Array.isArray(images) || !images.length) return;
    $("img-modal-title").textContent = title || "Listing photos";
    const gal = $("img-gallery");
    gal.textContent = "";
    for (const src of images) {
      gal.appendChild(
        el("img", {
          src,
          loading: "lazy",
          referrerpolicy: "no-referrer",
          alt: title || "Listing photo",
        })
      );
    }
    $("img-modal").classList.remove("hidden");
  }

  function skipLabel(reason) {
    if (reason === "over_budget") return "Skipped: over budget";
    if (reason === "off_topic") return "Skipped: off-topic";
    return "Not yet ranked by AI";
  }

  function renderCard(item, bestPickId, avoidSet) {
    const a = item.analysis;
    const isBest = bestPickId && item.id === bestPickId;
    const isAvoid = avoidSet.has(item.id);
    const classes = ["card"];
    if (!a) classes.push("unanalysed");
    if (isBest) classes.push("best-pick");
    if (isAvoid) classes.push("avoid");

    let scoreCls = "score-none";
    let scoreText = "—";
    if (a) {
      scoreText = String(a.overall ?? 0);
      scoreCls = a.overall >= 75 ? "score-high" : a.overall >= 50 ? "score-mid" : "score-low";
    }
    const badge = el("div", { class: `score-badge ${scoreCls}` }, [
      el("div", { text: scoreText }),
      a ? el("span", { text: "/100" }) : null,
    ]);

    const imgs = Array.isArray(item.images) ? item.images : [];
    const thumb = imgs.length
      ? el(
          "button",
          {
            type: "button",
            class: "thumb-wrap",
            title: `View ${imgs.length} photo(s)`,
            onclick: () => openImageModal(item.title, imgs),
          },
          [
            el("img", {
              class: "card-thumb",
              src: imgs[0],
              loading: "lazy",
              referrerpolicy: "no-referrer",
              alt: item.title || "Listing photo",
            }),
            imgs.length > 1 ? el("span", { class: "thumb-count", text: `+${imgs.length - 1}` }) : null,
          ]
        )
      : null;

    const titleEl = item.url
      ? el("a", { class: "card-title", href: item.url, target: "_blank", rel: "noopener noreferrer", text: item.title || "Untitled" })
      : el("span", { class: "card-title", text: item.title || "Untitled" });

    const condStr = (item.condition || "").trim();
    const isNewCond = /neuf|new/i.test(condStr);
    const postedInfo = formatPosted(item.posted_at, item.posted_label);

    const titleRow = el("div", { class: "card-title-row" }, [
      titleEl,
      el("span", { class: "tag", text: item.source || "other" }),
      item.city ? el("span", { class: "tag", text: item.city }) : null,
      item.category ? el("span", { class: "tag", text: item.category }) : null,
      condStr ? el("span", { class: `tag tag-cond${isNewCond ? " tag-new" : ""}`, text: condStr }) : null,
      postedInfo
        ? el("span", {
            class: `tag${postedInfo.stale ? " tag-stale" : postedInfo.fresh ? " tag-fresh" : ""}`,
            title: postedInfo.stale ? "Older than 30 days — confirm item is still available" : postedInfo.fresh ? "Posted recently" : "",
            text: postedInfo.stale ? `Old: ${postedInfo.text}` : postedInfo.text,
          })
        : null,
      !a && item.skip_reason ? el("span", { class: "tag tag-skip", text: skipLabel(item.skip_reason) }) : null,
      isBest ? el("span", { class: "tag tag-best", text: "Best Pick" }) : null,
      isAvoid ? el("span", { class: "tag tag-avoid", text: "Avoid" }) : null,
    ]);

    const priceRow = el("div", { class: "price-row" }, [
      el("span", { class: "price-main", text: item.price !== null ? fmtMad(item.price) : "Price unknown" }),
    ]);
    if (item.prev_price && item.price !== null && item.price < item.prev_price) {
      priceRow.appendChild(el("span", { class: "price-drop", text: `↓ dropped from ${fmtMad(item.prev_price)}` }));
    } else if (item.prev_price && item.price !== null && item.price > item.prev_price) {
      priceRow.appendChild(el("span", { class: "muted", text: `(was ${fmtMad(item.prev_price)})` }));
    }
    if (a && a.suggested_offer_mad !== null) {
      priceRow.appendChild(el("span", { class: "muted", text: `Offer: ${fmtMad(a.suggested_offer_mad)}` }));
    }
    if (a && a.estimated_market_price_mad !== null) {
      priceRow.appendChild(el("span", { class: "muted", text: `Est. market: ${fmtMad(a.estimated_market_price_mad)}` }));
    }

    const body = el("div", { class: "card-body" }, [titleRow, priceRow]);

    if (a) {
      if (a.verdict) body.appendChild(el("p", { class: "verdict", text: a.verdict }));
      body.appendChild(
        el("div", { class: "sub-scores" }, [
          el("span", { text: `Relevance: ${a.relevance}/100` }),
          el("span", { text: `Value: ${a.value}/100` }),
          typeof a.age_adjustment === "number" && a.age_adjustment !== 0
            ? el("span", {
                style: a.age_adjustment > 0 ? "color:#86efac" : "color:#fde68a",
                text: `Age: ${a.age_adjustment > 0 ? "+" : ""}${a.age_adjustment}`,
              })
            : null,
          Array.isArray(a.red_flags) && a.red_flags.length
            ? el("span", { style: "color:#fca5a5", text: `${a.red_flags.length} red flag(s)` })
            : null,
        ])
      );

      const details = el("details", {}, [el("summary", { text: "Specs, photos, hidden details, red flags & reasoning" })]);

      if (imgs.length) {
        const strip = el("div", { class: "thumb-strip" });
        for (const src of imgs) {
          strip.appendChild(
            el("img", {
              class: "strip-img",
              src,
              loading: "lazy",
              referrerpolicy: "no-referrer",
              alt: item.title || "Listing photo",
              onclick: () => openImageModal(item.title, imgs),
            })
          );
        }
        details.appendChild(el("div", { class: "detail-block" }, [el("strong", { text: `Photos (${imgs.length})` }), strip]));
      }

      if (a.reasoning) {
        details.appendChild(el("div", { class: "detail-block" }, [
          el("strong", { text: "Reasoning" }),
          el("div", { class: "muted", style: "color:#cbd5e1", text: a.reasoning }),
        ]));
      }

      if (a.specs && Object.keys(a.specs).length) {
        const tbl = el("table", { class: "specs-table" });
        for (const [k, v] of Object.entries(a.specs)) {
          tbl.appendChild(el("tr", {}, [el("td", { text: k }), el("td", { text: String(v) })]));
        }
        details.appendChild(el("div", { class: "detail-block" }, [el("strong", { text: "Extracted specs" }), tbl]));
      }

      const addList = (title, items, cls = "") => {
        if (!Array.isArray(items) || !items.length) return;
        const ul = el("ul", { class: cls });
        for (const t of items) ul.appendChild(el("li", { text: t }));
        details.appendChild(el("div", { class: "detail-block" }, [el("strong", { text: title }), ul]));
      };
      addList("Hidden details", a.hidden_details, "hidden-list");
      addList("Red flags", a.red_flags, "flag-list");
      addList("Questions for seller", a.questions_for_seller);

      body.appendChild(details);
    } else {
      body.appendChild(el("div", { class: "muted", style: "margin-top:4px", text: skipLabel(item.skip_reason) }));
    }

    return el("article", { class: classes.join(" ") }, [el("div", { class: "card-top" }, [badge, thumb, body])]);
  }

  function renderResultsView() {
    const data = lastResultsData;
    const list = $("results-list");
    const tabsBar = $("results-tabs");
    const tipEl = $("budget-tip");
    list.textContent = "";

    if (!data || !data.results || !data.results.length) {
      tabsBar.classList.add("hidden");
      tipEl.classList.add("hidden");
      $("results-empty").classList.remove("hidden");
      return;
    }

    const results = data.results;
    const summary = data.summary || null;
    const counts = data.counts || {};
    const avitoCount = results.filter((r) => r.source === "avito").length;
    const fbCount = results.filter((r) => r.source === "facebook").length;

    const bySource =
      activeSource === "all" ? results : results.filter((r) => r.source === activeSource);
    const ranked = bySource.filter((r) => r.analysis !== null && r.analysis !== undefined);
    const skipped = bySource.filter((r) => r.analysis === null || r.analysis === undefined);

    tabsBar.classList.remove("hidden");
    $("tab-ranked").textContent = `Ranked (${ranked.length})`;
    $("tab-skipped").textContent = `Skipped / Unanalysed (${skipped.length})`;
    $("tab-all").textContent = `All (${bySource.length})`;
    $("src-all").textContent = `All sources (${results.length})`;
    $("src-avito").textContent = `Avito (${avitoCount})`;
    $("src-facebook").textContent = `Facebook (${fbCount})`;

    for (const [id, tabName] of [
      ["tab-ranked", "ranked"],
      ["tab-skipped", "skipped"],
      ["tab-all", "all"],
    ]) {
      $(id).classList.toggle("active", activeTab === tabName);
    }
    for (const [id, srcName] of [
      ["src-all", "all"],
      ["src-avito", "avito"],
      ["src-facebook", "facebook"],
    ]) {
      $(id).classList.toggle("active", activeSource === srcName);
    }

    const overBudget = counts.over_budget || 0;
    if (overBudget > 0) {
      tipEl.textContent = `${overBudget} listings were skipped (>200% of budget). Raise or clear Max budget in Edit hunt to rank higher-priced offers.`;
      tipEl.classList.remove("hidden");
    } else {
      tipEl.classList.add("hidden");
    }

    const visible = activeTab === "ranked" ? ranked : activeTab === "skipped" ? skipped : bySource;
    if (!visible.length) {
      $("results-empty").classList.remove("hidden");
      $("results-empty").textContent =
        activeTab === "ranked"
          ? "No ranked listings yet. Click Rank with AI or switch to All / Skipped."
          : "No listings in this tab.";
      return;
    }
    $("results-empty").classList.add("hidden");

    const bestPickId = summary ? summary.best_pick_id : null;
    const avoidSet = new Set(summary && Array.isArray(summary.avoid_ids) ? summary.avoid_ids : []);
    for (const r of visible) {
      list.appendChild(renderCard(r, bestPickId, avoidSet));
    }
  }

  async function loadResults(huntId) {
    if (!huntId) return;
    const data = await api(`/api/hunts/${huntId}/results`);
    lastResultsData = data;
    const results = data.results || [];
    const summary = data.summary || null;
    const rankedCount = results.filter((r) => r.analysis !== null && r.analysis !== undefined).length;
    activeTab = rankedCount > 0 ? "ranked" : "all";

    renderSummary(summary, results);
    renderResultsView();
  }

  function startJobPoll(jobId) {
    activeJobId = jobId;
    if (jobTimer) clearInterval(jobTimer);
    $("job-panel").classList.remove("hidden");
    const poll = async () => {
      try {
        const j = await api(`/api/jobs/${jobId}`);
        const badge = $("job-state");
        badge.textContent = j.state;
        badge.className = `job-badge ${j.state}`;
        const pct = j.total > 0 ? Math.min(100, Math.round((j.progress / j.total) * 100)) : 0;
        $("job-progress-bar").style.width = `${pct}%`;
        $("job-progress-text").textContent = j.total > 0 ? `${j.progress}/${j.total}` : "";
        const logEl = $("job-log");
        logEl.textContent = (j.log || []).join("\n");
        logEl.scrollTop = logEl.scrollHeight;

        if (j.state === "blocked") {
          showBlocked(j.error || "Avito returned a Cloudflare challenge.");
        } else if (j.state === "error") {
          showError(j.error || "Job failed.");
        }

        if (["done", "error", "blocked"].includes(j.state)) {
          clearInterval(jobTimer);
          jobTimer = null;
          if (activeHuntId) {
            await loadResults(activeHuntId);
            await loadHunts();
            await refreshStatus();
          }
        }
      } catch (e) {
        clearInterval(jobTimer);
        jobTimer = null;
        showError(`Job polling failed: ${e.message}`);
      }
    };
    poll();
    jobTimer = setInterval(poll, 2000);
  }

  $("hunt-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    showError("");
    const query = $("q").value.trim();
    if (!query) return;
    const budgetRaw = $("budget").value.trim();
    const body = {
      query,
      keywords: $("keywords").value.trim(),
      budget_max: budgetRaw ? parseInt(budgetRaw, 10) : null,
      city: $("city").value.trim(),
      notes: $("notes").value.trim(),
      avito_url: $("avito-url").value.trim(),
      auto_minutes: parseInt($("auto-min").value || "0", 10) || 0,
    };
    try {
      const h = await api("/api/hunts", { method: "POST", body: JSON.stringify(body) });
      $("q").value = "";
      $("keywords").value = "";
      $("notes").value = "";
      $("avito-url").value = "";
      activeHuntId = h.id;
      await loadHunts();
      await loadResults(h.id);
      await refreshStatus();
    } catch (err) {
      showError(err.message);
    }
  });

  $("btn-fetch").addEventListener("click", async () => {
    if (!activeHuntId) return;
    showError("");
    showBlocked("");
    try {
      const { job_id } = await api(`/api/hunts/${activeHuntId}/fetch`, { method: "POST" });
      startJobPoll(job_id);
    } catch (err) {
      showError(err.message);
    }
  });

  $("btn-fb").addEventListener("click", () => {
    if (!activeHuntData) return;
    const url = buildFbMarketplaceUrl(activeHuntData);
    window.open(url, "_blank", "noopener");
    const hint = $("fb-hint");
    hint.textContent =
      "Opened Facebook Marketplace filtered to your keywords and 200% budget. Scroll results or click listings you like — DealFinder Sender streams them here automatically (click 'Extension' in the top bar if you haven't loaded it yet).";
    hint.classList.remove("hidden");
  });

  const openExt = () => $("ext-modal").classList.remove("hidden");
  const closeExt = () => $("ext-modal").classList.add("hidden");
  $("ingest-pill").addEventListener("click", openExt);
  $("ext-close").addEventListener("click", closeExt);
  $("ext-done").addEventListener("click", closeExt);
  $("ext-modal").addEventListener("click", (e) => {
    if (e.target === $("ext-modal")) closeExt();
  });
  $("ext-copy").addEventListener("click", async () => {
    const inp = $("ext-path");
    try {
      await navigator.clipboard.writeText(inp.value);
      $("ext-copy").textContent = "Copied!";
      setTimeout(() => { $("ext-copy").textContent = "Copy"; }, 1500);
    } catch {
      inp.select();
    }
  });

  $("btn-rank").addEventListener("click", async () => {
    if (!activeHuntId) return;
    showError("");
    try {
      const { job_id } = await api(`/api/hunts/${activeHuntId}/rank`, { method: "POST" });
      startJobPoll(job_id);
    } catch (err) {
      showError(err.message);
    }
  });

  const openEdit = () => {
    if (!activeHuntData) return;
    $("edit-q").value = activeHuntData.query || "";
    $("edit-keywords").value = activeHuntData.keywords || "";
    $("edit-budget").value = activeHuntData.budget_max ? String(activeHuntData.budget_max) : "";
    $("edit-city").value = activeHuntData.city || "";
    $("edit-notes").value = activeHuntData.notes || "";
    $("edit-avito-url").value = activeHuntData.avito_url || "";
    $("edit-auto-min").value = String(activeHuntData.auto_minutes || 0);
    $("edit-modal").classList.remove("hidden");
  };
  const closeEdit = () => $("edit-modal").classList.add("hidden");
  $("btn-edit").addEventListener("click", openEdit);
  $("edit-close").addEventListener("click", closeEdit);
  $("edit-cancel").addEventListener("click", closeEdit);
  $("edit-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!activeHuntId) return;
    showError("");
    const query = $("edit-q").value.trim();
    if (!query) return;
    const budgetRaw = $("edit-budget").value.trim();
    const body = {
      query,
      keywords: $("edit-keywords").value.trim(),
      budget_max: budgetRaw ? parseInt(budgetRaw, 10) : null,
      city: $("edit-city").value.trim(),
      notes: $("edit-notes").value.trim(),
      avito_url: $("edit-avito-url").value.trim(),
      auto_minutes: parseInt($("edit-auto-min").value || "0", 10) || 0,
    };
    try {
      await api(`/api/hunts/${activeHuntId}`, { method: "PATCH", body: JSON.stringify(body) });
      closeEdit();
      await loadHunts();
      await loadResults(activeHuntId);
      await refreshStatus();
    } catch (err) {
      showError(err.message);
    }
  });

  const openPaste = () => $("paste-modal").classList.remove("hidden");
  const closePaste = () => $("paste-modal").classList.add("hidden");
  $("btn-paste").addEventListener("click", openPaste);
  $("paste-close").addEventListener("click", closePaste);
  $("paste-cancel").addEventListener("click", closePaste);
  $("paste-submit").addEventListener("click", async () => {
    if (!activeHuntId) return;
    const text = $("paste-text").value.trim();
    if (!text) return;
    try {
      await api(`/api/hunts/${activeHuntId}/paste`, {
        method: "POST",
        body: JSON.stringify({ text }),
      });
      $("paste-text").value = "";
      closePaste();
      await loadResults(activeHuntId);
      await loadHunts();
      await refreshStatus();
    } catch (err) {
      showError(err.message);
    }
  });

  $("img-close").addEventListener("click", () => $("img-modal").classList.add("hidden"));
  $("img-modal").addEventListener("click", (e) => {
    if (e.target === $("img-modal")) $("img-modal").classList.add("hidden");
  });

  for (const [id, tabName] of [
    ["tab-ranked", "ranked"],
    ["tab-skipped", "skipped"],
    ["tab-all", "all"],
  ]) {
    $(id).addEventListener("click", () => {
      activeTab = tabName;
      renderResultsView();
    });
  }

  for (const [id, srcName] of [
    ["src-all", "all"],
    ["src-avito", "avito"],
    ["src-facebook", "facebook"],
  ]) {
    $(id).addEventListener("click", () => {
      activeSource = srcName;
      renderResultsView();
    });
  }

  $("provider-select").addEventListener("change", async (e) => {
    const provider = e.target.value;
    showError("");
    try {
      await api("/api/settings/ai", {
        method: "POST",
        body: JSON.stringify({ provider }),
      });
      await refreshStatus();
    } catch (err) {
      showError(err.message);
    }
  });

  (async function init() {
    await loadHunts();
    if (activeHuntId) await loadResults(activeHuntId);
    await refreshStatus();
    setInterval(refreshStatus, 5000);
  })();
})();
