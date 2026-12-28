const API_BASE = "http://127.0.0.1:8000";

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
    : href.includes("facebook.com/marketplace")
    ? "facebook"
    : "other";
  const seen = new Map();
  let detail = null;

  function collectImages(root, selector, limit) {
    const out = [];
    const imgs = root.querySelectorAll(selector);
    for (const img of imgs) {
      const s = (img.currentSrc || img.src || "").trim();
      if (s.startsWith("https://") && !out.includes(s)) out.push(s);
      if (out.length >= limit) break;
    }
    return out;
  }

  if (source === "avito") {
    document.querySelectorAll("a[href]").forEach((a) => {
      const u = a.href || "";
      if (/_\d{6,}\.htm/.test(u)) {
        const clean = u.split("#")[0];
        const text = (a.innerText || "").trim();
        const images = collectImages(a, "img[src]", 3);
        const prev = seen.get(clean);
        if (text && (!prev || text.length > prev.text.length)) {
          seen.set(clean, {
            url: clean,
            text: text.slice(0, 2000),
            images: images.length ? images : (prev ? prev.images : []),
          });
        } else if (prev && images.length && !prev.images.length) {
          prev.images = images;
        }
      }
    });
    if (/_\d{6,}\.htm/.test(href)) {
      detail = {
        url: href.split("#")[0],
        text: (document.body.innerText || "").slice(0, 20000),
        images: collectImages(document, 'img[src*="content.avito.ma"]', 6),
      };
    }
  } else if (source === "facebook") {
    document.querySelectorAll('a[href*="/marketplace/item/"]').forEach((a) => {
      const u = a.href || "";
      const clean = u.split("?")[0];
      const text = (a.innerText || "").trim();
      const images = collectImages(a, "img[src]", 3);
      const prev = seen.get(clean);
      if (text && (!prev || text.length > prev.text.length)) {
        seen.set(clean, {
          url: clean,
          text: text.slice(0, 2000),
          images: images.length ? images : (prev ? prev.images : []),
        });
      } else if (prev && images.length && !prev.images.length) {
        prev.images = images;
      }
    });
    if (href.includes("/marketplace/item/")) {
      detail = {
        url: href.split("?")[0],
        text: (document.body.innerText || "").slice(0, 20000),
        images: collectImages(document, 'img[src*="scontent"]', 6),
      };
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
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !tab.id) return;
  try {
    const [{ result }] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: pageExtractFunc,
    });
    if (!result || (!result.items.length && !result.detail)) {
      renderLast({ ok: false, ts: Date.now(), error: "No Avito/Marketplace listings found on this tab." });
      return;
    }
    const resp = await chrome.runtime.sendMessage({ type: "ingest", payload: result });
    renderLast(resp);
    checkServer();
  } catch (e) {
    renderLast({ ok: false, ts: Date.now(), error: e.message });
  }
});

const autoChk = document.getElementById("auto-send");
autoChk.addEventListener("change", () => {
  chrome.storage.local.set({ autoSend: autoChk.checked });
});

chrome.storage.local.get({ autoSend: true, lastStatus: null }, (data) => {
  autoChk.checked = Boolean(data.autoSend);
  renderLast(data.lastStatus);
});
checkServer();
