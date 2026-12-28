const API_BASE = "http://127.0.0.1:8000";
const ext = globalThis.browser || globalThis.chrome;

function storageGet(defaults) {
  try {
    const res = ext.storage.local.get(defaults);
    if (res && typeof res.then === "function") return res;
  } catch {}
  return new Promise((resolve) => ext.storage.local.get(defaults, resolve));
}

function storageSet(obj) {
  try {
    const res = ext.storage.local.set(obj);
    if (res && typeof res.then === "function") return res;
  } catch {}
  return new Promise((resolve) => ext.storage.local.set(obj, resolve));
}

function renderLast(st) {
  const el = document.getElementById("last-status");
  if (!st) {
    el.textContent = "Nothing sent yet.";
    return;
  }
  const t = new Date(st.ts).toLocaleTimeString();
  if (st.ok) {
    el.className = "muted ok";
    el.textContent = `Last send (${t}): ${st.received} received, ${st.newCount} new (${st.source}).`;
  } else {
    el.className = "muted err";
    el.textContent = `Last error (${t}): ${st.error}`;
  }
}

async function checkServer() {
  const statusEl = document.getElementById("server-status");
  const huntEl = document.getElementById("hunt-info");
  try {
    const res = await fetch(`${API_BASE}/api/status`);
    const data = await res.json();
    statusEl.textContent = "Server connected";
    statusEl.className = "ok";
    if (data.active_hunt_id) {
      huntEl.textContent = `Active hunt #${data.active_hunt_id}: ${data.active_hunt_query || ""} (${data.counts?.hunt_listings || 0} listings)`;
    } else {
      huntEl.textContent = "No active hunt — create one at http://127.0.0.1:8000";
    }
  } catch (e) {
    statusEl.textContent = "Server offline";
    statusEl.className = "err";
    huntEl.textContent = "Run: python dealfinder.py";
  }
}

function pageExtractFunc() {
  const href = location.href;
  const source = href.includes("avito.ma")
    ? "avito"
    : href.includes("facebook.com/marketplace") ||
      href.includes("web.facebook.com/marketplace") ||
      href.includes("m.facebook.com/marketplace")
    ? "facebook"
    : "other";
  const seen = new Map();
  let detail = null;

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

document.getElementById("send-now").addEventListener("click", async () => {
  const [tab] = await ext.tabs.query({ active: true, currentWindow: true });
  if (!tab || !tab.id) return;
  try {
    const [{ result }] = await ext.scripting.executeScript({
      target: { tabId: tab.id },
      func: pageExtractFunc,
    });
    if (!result || (!result.items.length && !result.detail)) {
      renderLast({ ok: false, ts: Date.now(), error: "No Avito/Marketplace listings found on this tab." });
      return;
    }
    const resp = await ext.runtime.sendMessage({ type: "ingest", payload: result });
    renderLast(resp);
    checkServer();
  } catch (e) {
    renderLast({ ok: false, ts: Date.now(), error: e.message });
  }
});

const autoChk = document.getElementById("auto-send");
autoChk.addEventListener("change", () => {
  storageSet({ autoSend: autoChk.checked });
});

storageGet({ autoSend: true, lastStatus: null }).then((data) => {
  autoChk.checked = Boolean(data && data.autoSend);
  renderLast(data ? data.lastStatus : null);
});
checkServer();
