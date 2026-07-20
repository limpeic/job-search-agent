// Shared across dashboard.html and posting.html: API config + rendering helpers
// for the two AI result shapes (quick-fit and full tailored resume).

const API_KEY = "your-personal-api-key-here";
const BASE_URL = "http://localhost:8000";

function escapeHtml(str) {
  const div = document.createElement('div');
  div.innerText = str ?? '';
  return div.innerHTML;
}

// Deterministic tag -> color mapping, no storage needed: hash the tag name
// into a fixed palette so the same tag always lands on the same color
// everywhere it's rendered (list, filter dropdown, detail page).
const TAG_PALETTE = [
  { bg: '#dbeafe', text: '#1e40af' }, // blue
  { bg: '#dcfce7', text: '#166534' }, // green
  { bg: '#ede9fe', text: '#5b21b6' }, // purple
  { bg: '#fce7f3', text: '#9d174d' }, // pink
  { bg: '#fef3c7', text: '#92400e' }, // amber
  { bg: '#ccfbf1', text: '#115e59' }, // teal
  { bg: '#fee2e2', text: '#991b1b' }, // red
  { bg: '#e0e7ff', text: '#3730a3' }, // indigo
];

function tagColor(tag) {
  const key = (tag || '').trim().toLowerCase();
  let hash = 0;
  for (let i = 0; i < key.length; i++) {
    hash = (hash << 5) - hash + key.charCodeAt(i);
    hash |= 0;
  }
  return TAG_PALETTE[Math.abs(hash) % TAG_PALETTE.length];
}

function renderFitResultHtml(result) {
  const skills = (result.missing_skills || []).length
    ? result.missing_skills.map(s => `<li>${escapeHtml(s)}</li>`).join('')
    : '<li>None identified</li>';

  return `
    <strong>Fit: ${result.fit_match_score}/100</strong>
    <p>${escapeHtml(result.fit_match_reasoning)}</p>
    <strong>Missing skills:</strong>
    <ul>${skills}</ul>
  `;
}

function renderTailoredResultHtml(result) {
  const experienceHtml = result.tailored_experience.map(job => `
    <div style="margin-top:10px;">
      <strong>${escapeHtml(job.title)} — ${escapeHtml(job.company)}</strong>
      <ul>${job.bullets.map(b => `<li>${escapeHtml(b)}</li>`).join('')}</ul>
    </div>
  `).join('');

  const underhighlightedHtml = result.underhighlighted.length
    ? result.underhighlighted.map(u => `<li><strong>${escapeHtml(u.skill)}:</strong> ${escapeHtml(u.where_to_add)}</li>`).join('')
    : '<li>None identified</li>';

  const gapsHtml = result.gaps.length
    ? result.gaps.map(g => `<li><strong>${escapeHtml(g.gap)}:</strong> ${escapeHtml(g.why_it_matters)}<br><em>Suggested: ${escapeHtml(g.suggested_line)}</em></li>`).join('')
    : '<li>None identified</li>';

  return `
    <strong>ATS Match: ${result.ats_match_score}/100</strong>
    <p><strong>Summary:</strong> ${escapeHtml(result.tailored_summary)}</p>
    <p><strong>Tailored Experience:</strong></p>
    ${experienceHtml}
    <p><strong>Underhighlighted:</strong></p>
    <ul>${underhighlightedHtml}</ul>
    <p><strong>Gaps:</strong></p>
    <ul>${gapsHtml}</ul>
  `;
}
