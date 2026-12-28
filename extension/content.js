(() => {
  const sentUrls = new Set();
  let sentDetailUrl = null;
  let timer = null;

  function detectSource(href) {
    if (href.includes("avito.ma")) return "avito";
    if (href.includes("facebook.com/marketplace")) return "facebook";
    return "other";
  }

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

  function extractPayload() {
    const href = location.href;
    const source = detectSource(href);
    const seen = new Map();
    let detail = null;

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

  function sendIfNew() {
    chrome.storage.local.get({ autoSend: true }, (cfg) => {
      if (!cfg.autoSend) return;
      const payload = extractPayload();
      const newItems = payload.items.filter((it) => !sentUrls.has(it.url));
      const newDetail = payload.detail && payload.detail.url !== sentDetailUrl ? payload.detail : null;

      if (!newItems.length && !newDetail) return;

      newItems.forEach((it) => sentUrls.add(it.url));
      if (newDetail) sentDetailUrl = newDetail.url;

      chrome.runtime.sendMessage({
        type: "ingest",
        payload: {
          source: payload.source,
          page_url: payload.page_url,
          page_title: payload.page_title,
          items: newItems,
          detail: newDetail,
        },
      });
    });
  }

  function scheduleSend() {
    if (timer) return;
    timer = setTimeout(() => {
      timer = null;
      sendIfNew();
    }, 3000);
  }

  sendIfNew();
  const observer = new MutationObserver(() => scheduleSend());
  observer.observe(document.documentElement, { childList: true, subtree: true });
})();
