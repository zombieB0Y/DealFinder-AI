(() => {
  const sentUrls = new Set();
  let sentDetailUrl = null;
  let lastHref = location.href;
  let timer = null;
  let toastTimer = null;

  function detectSource(href) {
    if (!href) return "other";
    if (href.includes("avito.ma")) return "avito";
    if (
      (href.includes("facebook.com/marketplace") ||
        href.includes("web.facebook.com/marketplace") ||
        href.includes("m.facebook.com/marketplace"))
    ) {
      return "facebook";
    }
    return "other";
  }

  function isFacebookHost() {
    return location.hostname.endsWith("facebook.com");
  }

  function showToast(text, isError) {
    let el = document.getElementById("dealfinder-toast");
    if (!el) {
      el = document.createElement("div");
      el.id = "dealfinder-toast";
      el.style.cssText = [
        "position:fixed",
        "right:18px",
        "bottom:18px",
        "z-index:2147483647",
        "padding:10px 14px",
        "border-radius:10px",
        "font:600 13px/1.35 system-ui,-apple-system,sans-serif",
        "color:#f8fafc",
        "box-shadow:0 8px 24px rgba(0,0,0,0.45)",
        "border:1px solid rgba(255,255,255,0.16)",
        "transition:opacity 0.25s ease",
        "pointer-events:none",
        "max-width:340px",
      ].join(";");
      document.documentElement.appendChild(el);
    }
    el.style.background = isError ? "rgba(153,27,27,0.94)" : "rgba(21,128,61,0.94)";
    el.style.opacity = "1";
    el.textContent = text;
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      if (el) el.style.opacity = "0";
    }, 4000);
  }

  const FB_CUTOFF_RE = /^\s*(today['’]s\s+picks|s[eé]lection\s+du\s+jour|similar\s+listings|annonces\s+similaires|more\s+from\s+this\s+seller|plus\s+d['’]annonces\s+de\s+ce\s+vendeur|related\s+searches|recherches\s+associ[eé]es|send\s+seller\s+a\s+message|envoyer\s+un\s+message\s+au\s+vendeur|اختيارات\s+اليوم|عمليات\s+بحث\s+ذات\s+صلة)\s*$/i;

  function cleanFbDetailText(raw) {
    const lines = String(raw || "").split(/\r?\n/);
    const kept = [];
    for (const line of lines) {
      if (FB_CUTOFF_RE.test(line)) break;
      kept.push(line);
    }
    return kept.join("\n").trim().slice(0, 20000);
  }

  function isFbFeedOrSearch(href) {
    return /\/marketplace\/(?:[^/]+\/)?(?:search|category)\b/i.test(href);
  }

  function collectImages(root, selector, limit, minWidth, excludeSelector) {
    const out = [];
    const imgs = (root || document).querySelectorAll(selector);
    for (const img of imgs) {
      if (excludeSelector && img.closest(excludeSelector)) continue;
      if (img.naturalWidth > 0 && img.naturalWidth < minWidth) continue;
      const s = (img.currentSrc || img.src || "").trim();
      if (s.startsWith("https://") && !out.includes(s)) out.push(s);
      if (out.length >= limit) break;
    }
    return out;
  }

  function extractPayload() {
    const href = location.href;
    const source = detectSource(href);
    const seen = new Map();
    let detail = null;

    if (source === "avito") {
      if (/_\d{6,}\.htm/.test(href)) {
        detail = {
          url: href.split("#")[0],
          text: (document.body.innerText || "").slice(0, 20000),
          images: collectImages(
            document,
            'img[src*="content.avito.ma"]',
            6,
            120,
            'a[href*=".htm"], nav'
          ),
        };
      } else {
        document.querySelectorAll("a[href]").forEach((a) => {
          const u = a.href || "";
          if (/_\d{6,}\.htm/.test(u)) {
            const clean = u.split("#")[0];
            const text = (a.innerText || "").trim();
            const images = collectImages(a, "img[src]", 3, 80, null);
            const prev = seen.get(clean);
            if (text && (!prev || text.length > prev.text.length)) {
              seen.set(clean, {
                url: clean,
                text: text.slice(0, 2000),
                images: images.length ? images : prev ? prev.images : [],
              });
            } else if (prev && images.length && !prev.images.length) {
              prev.images = images;
            }
          }
        });
      }
    } else if (source === "facebook") {
      if (href.includes("/marketplace/item/")) {
        const dlg = document.querySelector('[role="dialog"]');
        const main = document.querySelector('[role="main"]');
        const container =
          dlg && (dlg.innerText || "").trim().length > 100
            ? dlg
            : main && (main.innerText || "").trim().length > 100
            ? main
            : document.body;
        const excludeSel = 'a[href*="/marketplace/item/"], nav, a[href*="/profile"]';
        const detailImgs = collectImages(container, 'img[src*="scontent"]', 6, 120, excludeSel);
        detail = {
          url: href.split("?")[0],
          text: cleanFbDetailText(container.innerText || ""),
          images: detailImgs,
        };
      } else if (isFbFeedOrSearch(href)) {
        document.querySelectorAll('a[href*="/marketplace/item/"]').forEach((a) => {
          const u = a.href || "";
          const clean = u.split("?")[0];
          const text = (a.innerText || "").trim();
          const images = collectImages(a, "img[src]", 3, 80, null);
          const prev = seen.get(clean);
          if (text && (!prev || text.length > prev.text.length)) {
            seen.set(clean, {
              url: clean,
              text: text.slice(0, 2000),
              images: images.length ? images : prev ? prev.images : [],
            });
          } else if (prev && images.length && !prev.images.length) {
            prev.images = images;
          }
        });
      }
    }

    return {
      source,
      page_url: href,
      page_title: document.title || "",
      items: Array.from(seen.values()),
      detail,
    };
  }

  function sendIfNew() {
    if (detectSource(location.href) === "other") return;
    try {
      chrome.storage.local.get({ autoSend: true }, (cfg) => {
        if (cfg && cfg.autoSend === false) return;
        const payload = extractPayload();
        const newItems = payload.items.filter((it) => !sentUrls.has(it.url));
        const newDetail =
          payload.detail && payload.detail.url !== sentDetailUrl ? payload.detail : null;

        if (!newItems.length && !newDetail) return;

        newItems.forEach((it) => sentUrls.add(it.url));
        if (newDetail) sentDetailUrl = newDetail.url;

        chrome.runtime.sendMessage(
          {
            type: "ingest",
            payload: {
              source: payload.source,
              page_url: payload.page_url,
              page_title: payload.page_title,
              items: newItems,
              detail: newDetail,
            },
          },
          (resp) => {
            if (chrome.runtime.lastError || !resp) return;
            if (resp.ok) {
              showToast(
                `DealFinder: +${resp.newCount} new (${resp.received} total) sent to Hunt #${resp.huntId}`,
                false
              );
            } else if (resp.error) {
              showToast(`DealFinder: ${resp.error}`, true);
            }
          }
        );
      });
    } catch {}
  }

  function checkHrefChange() {
    if (location.href !== lastHref) {
      lastHref = location.href;
      // Allow re-checking newly opened SPA detail pages immediately
      scheduleSend(900);
    }
  }

  function scheduleSend(delayMs) {
    if (timer) return;
    timer = setTimeout(() => {
      timer = null;
      sendIfNew();
    }, delayMs || 2500);
  }

  if (detectSource(location.href) !== "other") {
    scheduleSend(1200);
  }

  const observer = new MutationObserver(() => {
    checkHrefChange();
    if (detectSource(location.href) !== "other") {
      scheduleSend(2500);
    }
  });
  observer.observe(document.documentElement, { childList: true, subtree: true });

  if (isFacebookHost()) {
    setInterval(checkHrefChange, 2000);
  }
})();
