const API_BASE = "http://127.0.0.1:8000";

async function sendToServer(payload) {
  try {
    const res = await fetch(`${API_BASE}/api/ingest`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const status = {
        ok: false,
        ts: Date.now(),
        error: data.error || data.detail || `HTTP ${res.status}`,
      };
      chrome.storage.local.set({ lastStatus: status });
      return status;
    }
    const status = {
      ok: true,
      ts: Date.now(),
      received: data.received || 0,
      newCount: data.new || 0,
      huntId: data.hunt_id,
      source: payload.source || "other",
    };
    chrome.storage.local.set({ lastStatus: status });
    return status;
  } catch (err) {
    const status = {
      ok: false,
      ts: Date.now(),
      error: `Cannot reach ${API_BASE}: ${err.message}`,
    };
    chrome.storage.local.set({ lastStatus: status });
    return status;
  }
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg && msg.type === "ingest" && msg.payload) {
    sendToServer(msg.payload).then(sendResponse);
    return true;
  }
  return false;
});
