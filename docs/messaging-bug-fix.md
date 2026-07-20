# Bug fix: "Importing..." button stuck indefinitely

**Date:** 2026-07-15
**Files touched:** `extension/content.js`, `extension/background.js`

## 1. Symptom

Clicking the "Import to Agent" button on a job posting page set its label to
`Importing...` and left it there forever. It never resolved to `✓ Imported`
or `✗ Failed`.

The backend itself was healthy: a `fetch()` POST to
`http://localhost:8000/import-posting` issued directly from the DevTools
console (bypassing the extension) returned `200 OK` with correct data. CORS
and the `Authorization: Bearer <API_KEY>` check both worked. This isolated
the bug to the message-passing chain between `content.js` and
`background.js`.

## 2. Root cause

Chrome logged the real error under the extension's service worker "Errors"
panel (`chrome://extensions` → the extension card → **Errors**), not in the
page's own DevTools console:

```
Uncaught Error: Extension context invalidated.
  at content.js:50
```

**"Extension context invalidated"** fires when a content script that is
already injected into an open tab outlives the extension instance it was
loaded from. During development, reloading the extension in
`chrome://extensions` does *not* re-inject content scripts into tabs that
were already open — those tabs keep running the *old* `content.js`, whose
connection to `chrome.runtime` has been severed. Any call to
`chrome.runtime.sendMessage(...)` on that stale connection throws
synchronously.

Because the throw happened before the `sendMessage` callback was ever
registered, the callback responsible for updating the button text never ran
— and nothing was catching the exception, so it silently vanished into the
uncaught-error log instead of surfacing on the page. The button was left
frozen on `Importing...` with no success or failure path ever reached.

This also explains why the direct DevTools `fetch()` test worked: it never
touches `chrome.runtime`, so it was never affected by the invalidated
context.

A secondary, related risk found during review: neither side of the
messaging chain had a timeout. `chrome.runtime.sendMessage`'s callback has
no built-in timeout, and the original `fetch()` in `background.js` had none
either — so *any* stall (an invalidated context, a service worker torn down
mid-request, a hung network call) had no recovery path and would hang the
UI forever with no error surfaced.

## 3. What changed

### `extension/content.js`

Wrapped the `sendMessage` call in a `try/catch` so a synchronous throw (like
"Extension context invalidated") is caught and fails the button immediately
instead of leaving it stuck. Also added a 12s fallback timer as a second
safety net in case the callback never fires for any other reason.

**Before:**
```js
button.innerText = 'Importing...';

 chrome.runtime.sendMessage({ type: 'IMPORT_POSTING', data: posting }, (response) => {
  console.log('Import response:', response);
  if (chrome.runtime.lastError) {
    console.error('Runtime error:', chrome.runtime.lastError);
  }
  if (response?.success) {
    button.innerText = '✓ Imported';
  } else {
    button.innerText = '✗ Failed';
  }
  setTimeout(() => (button.innerText = '📥 Import to Agent'), 2000);
});
```

**After:**
```js
button.innerText = 'Importing...';

let settled = false;
const giveUp = setTimeout(() => {
  if (settled) return;
  settled = true;
  console.error('Import timed out waiting for a response from the background script');
  button.innerText = '✗ Failed';
  setTimeout(() => (button.innerText = '📥 Import to Agent'), 2000);
}, 12000);

try {
  chrome.runtime.sendMessage({ type: 'IMPORT_POSTING', data: posting }, (response) => {
    if (settled) return;
    settled = true;
    clearTimeout(giveUp);

    console.log('Import response:', response);
    if (chrome.runtime.lastError) {
      console.error('Runtime error:', chrome.runtime.lastError);
    }
    if (response?.success) {
      button.innerText = '✓ Imported';
    } else {
      button.innerText = '✗ Failed';
    }
    setTimeout(() => (button.innerText = '📥 Import to Agent'), 2000);
  });
} catch (err) {
  if (!settled) {
    settled = true;
    clearTimeout(giveUp);
    console.error('Extension context invalidated — refresh this tab to reload content.js:', err);
    button.innerText = '✗ Failed (reload page)';
    setTimeout(() => (button.innerText = '📥 Import to Agent'), 2000);
  }
}
```

### `extension/background.js`

Added a 10s `AbortController` timeout around the backend `fetch()` so the
request is guaranteed to resolve or reject — and therefore call
`sendResponse` — even if the network call itself stalls.

**Before:**
```js
const BACKEND_URL = "http://localhost:8000/import-posting";
const API_KEY = "your-personal-api-key-here";

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message.type === "IMPORT_POSTING") {
    fetch(BACKEND_URL, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "Authorization": `Bearer ${API_KEY}`
      },
      body: JSON.stringify(message.data)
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
      });

    return true;
  }
});
```

**After:**
```js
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
```

## 4. Why the fix works

- **The `try/catch` in `content.js`** directly addresses the confirmed root
  cause: a synchronous throw from `chrome.runtime.sendMessage` on an
  invalidated context now fails the button immediately with a clear
  `✗ Failed (reload page)` state and a console message telling the
  developer exactly what to do (refresh the tab), instead of throwing an
  uncaught exception that silently aborts the click handler.
- **The 12s fallback timer in `content.js`** is a general safety net,
  independent of the specific root cause: if `sendResponse` is ever not
  called for *any* reason (message port dropped, service worker killed
  mid-flight, a future bug), the UI still recovers on its own instead of
  hanging forever.
- **The `AbortController` timeout in `background.js`** closes the matching
  gap on the backend side: the `fetch()` call is now guaranteed to settle
  within 10 seconds, so `sendResponse` always fires even if the network
  request itself would otherwise hang.

Together, these changes mean the button can no longer get stuck
indefinitely regardless of which specific failure occurs — but the
underlying dev-workflow trigger still applies: **after reloading the
extension in `chrome://extensions`, refresh any job posting tabs that were
already open** so they pick up a fresh `content.js` tied to the current
extension instance.

