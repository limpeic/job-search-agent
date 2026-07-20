// runs inside the job posting page, as if it were part of the page

function extractJobPosting() {
  const title = document.querySelector('[data-automation="job-detail-title"]')?.innerText.trim(); 
  const company = document.querySelector('[data-automation="advertiser-name"]')?.innerText.trim(); 
  const description = document.querySelector('[data-automation="jobAdDetails"]')?.innerText.trim();
  const salary = document.querySelector('[data-automation="job-detail-salary"]')?.innerText.trim();
  const location = document.querySelector('[data-automation="job-detail-location"]')?.innerText.trim();

  return {
    title: title || null,
    company: company || null,
    description: description || null,
    salary: salary || null,
    location: location || null,
    url: window.location.href,
    importedAt: new Date().toISOString()
  };
}

function createFitResultsBox() {
  const box = document.createElement('div');
  box.id = 'fit-results-box';
  box.style.cssText = `
    position: fixed;
    top: 200px;
    right: 20px;
    z-index: 9999;
    width: 320px;
    max-height: 400px;
    overflow-y: auto;
    padding: 16px;
    background: white;
    border: 1px solid #ddd;
    border-radius: 8px;
    box-shadow: 0 4px 12px rgba(0,0,0,0.15);
    font-size: 13px;
    line-height: 1.5;
    color: #1a1a1a;
    display: none;
  `;
  document.body.appendChild(box);
  return box;
}

const fitResultsBox = createFitResultsBox();

function createImportButton() {
  const button = document.createElement('button');
  button.innerText = '📥 Import to Agent';
  button.style.cssText = `
    position: fixed;
    top: 100px;
    right: 20px;
    z-index: 9999;
    padding: 10px 16px;
    background: #2563eb;
    color: white;
    border: none;
    border-radius: 6px;
    cursor: pointer;
    font-size: 14px;
    box-shadow: 0 2px 8px rgba(0,0,0,0.2);
  `;

  button.addEventListener('click', () => {
    const posting = extractJobPosting();

    if (!posting.title || !posting.description) {
      button.innerText = '⚠️ Missing data';
      setTimeout(() => (button.innerText = '📥 Import to Agent'), 2000);
      return;
    }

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

        const status = response?.data?.status;

        if (status === 'saved') {
            button.innerText = '✓ Imported';
        } else if (status === 'duplicate') {
            button.innerText = '⚠️ Already imported';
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
  });

  document.body.appendChild(button);
}

async function checkFit(posting, button) {
  button.innerText = 'Checking...';
  fitResultsBox.style.display = 'none';

  try {
    const response = await fetch("http://localhost:8000/quick-fit", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "Authorization": "Bearer your-personal-api-key-here"
      },
      body: JSON.stringify({
        title: posting.title,
        company: posting.company,
        description: posting.description,
        url: posting.url
      })
    });

    const result = await response.json();
    console.log('Fit check result:', result);

    button.innerText = `Fit: ${result.fit_match_score}/100`;

    const skillsList = result.missing_skills.length
      ? result.missing_skills.map(s => `<li>${s}</li>`).join('')
      : '<li>None identified</li>';

    fitResultsBox.innerHTML = `
      <strong>Fit Score: ${result.fit_match_score}/100</strong>
      <p style="margin-top:8px;">${result.fit_match_reasoning}</p>
      <strong>Missing skills:</strong>
      <ul style="margin-top:4px; padding-left:18px;">${skillsList}</ul>
    `;
    fitResultsBox.style.display = 'block';

  } catch (err) {
    console.error('Fit check failed:', err);
    button.innerText = '✗ Failed';
  }

  setTimeout(() => (button.innerText = '🔍 Check Fit'), 5000);
}

function createFitButton(getPosting) {
  const button = document.createElement('button');
  button.innerText = '🔍 Check Fit';
  button.style.cssText = `
    position: fixed;
    top: 150px;
    right: 20px;
    z-index: 9999;
    padding: 10px 16px;
    background: #16a34a;
    color: white;
    border: none;
    border-radius: 6px;
    cursor: pointer;
    font-size: 14px;
    box-shadow: 0 2px 8px rgba(0,0,0,0.2);
  `;

  button.addEventListener('click', () => {
    const posting = getPosting();
    if (!posting.title || !posting.description) {
      button.innerText = '⚠️ Missing data';
      setTimeout(() => (button.innerText = '🔍 Check Fit'), 2000);
      return;
    }
    checkFit(posting, button);
  });

  document.body.appendChild(button);

  // Click anywhere outside the results box (and outside this button, which
  // has its own open/refresh behavior) closes it — mirrors the dashboard's
  // fit-panel click-outside-to-collapse behavior.
  document.addEventListener('click', (e) => {
    if (fitResultsBox.style.display !== 'block') return;
    const clickedInsideBox = fitResultsBox.contains(e.target);
    const clickedButton = button.contains(e.target);
    if (!clickedInsideBox && !clickedButton) {
      fitResultsBox.style.display = 'none';
    }
  });
}

createImportButton();
createFitButton(extractJobPosting);

