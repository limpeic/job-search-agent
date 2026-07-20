// click --> content.js scrapes the page --> sends message --> background.js receives it --> POSTs to your server
// --> server responds --> background.js relays the result back --> content.js updates the button
const BACKEND_URL = "http://localhost:8000/import-posting";
const API_KEY = "your-personal-api-key-here";
const REQUEST_TIMEOUT_MS = 10000;

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message.type === "IMPORT_POSTING") {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);

    fetch(BACKEND_URL, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "Authorization": `Bearer ${API_KEY}`
      },
      body: JSON.stringify(message.data),
      signal: controller.signal
    })
      .then((res) => {
        if (!res.ok) throw new Error(`Server responded ${res.status}`);
        return res.json();
      })
      .then((data) => {
        sendResponse({ success: true, data });
      })
      .catch((err) => {
        console.error("Import failed:", err);
        sendResponse({ success: false, error: err.message });
      })
      .finally(() => clearTimeout(timeoutId));

    return true;
  }
});