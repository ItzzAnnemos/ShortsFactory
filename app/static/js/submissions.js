/* Submission tracker with live deadline countdowns and manual workflows. */
let submissionsCache = [];
let countdownTimer = null;

const SUB_STATUS_STYLE = { pending: 'pill-warn', submitted: '', approved: 'pill-on', rejected: 'pill-bad' };
const DEADLINE_STYLE = { open: 'strong', approaching: 'strong warn', overdue: 'bad', met: '', missed: 'bad', awaiting_publication_time: '', no_deadline: 'muted' };

tabLoaders.submissions = () => loadSubmissions();

async function loadSubmissions() {
  const cid = document.getElementById('subFilterCampaign').value;
  const st = document.getElementById('subFilterStatus').value;
  const data = await api(`/api/submissions?campaign_id=${encodeURIComponent(cid)}&status=${encodeURIComponent(st)}`);
  submissionsCache = data.submissions.map(s => ({ ...s, _loadedAt: Date.now() }));
  renderSubmissions();
  clearInterval(countdownTimer);
  countdownTimer = setInterval(tickCountdowns, 1000);
}

function deadlineText(s) {
  switch (s.deadline_state) {
    case 'no_deadline': return 'No deadline';
    case 'awaiting_publication_time': return 'Deadline starts once you confirm the publication time';
    case 'met': return `Submitted in time (deadline ${fmtTime(s.deadline_at)})`;
    case 'missed': return `Submitted late (deadline was ${fmtTime(s.deadline_at)})`;
    default: {
      const remaining = s.seconds_remaining - Math.floor((Date.now() - s._loadedAt) / 1000);
      return remaining >= 0 ? `${fmtDuration(remaining)} left · due ${fmtTime(s.deadline_at)}` : `OVERDUE by ${fmtDuration(remaining)}`;
    }
  }
}

function tickCountdowns() {
  if (document.querySelector('[data-panel="submissions"]').classList.contains('hidden')) return;
  for (const s of submissionsCache) {
    const el = document.getElementById(`cd-${s.id}`);
    if (el && ['open', 'approaching', 'overdue'].includes(s.deadline_state)) el.textContent = deadlineText(s);
  }
  // Deadline states (open → approaching → overdue) are decided by the server; refresh them every minute.
  if (submissionsCache.length && Date.now() - submissionsCache[0]._loadedAt > 60000) loadSubmissions();
}

function renderSubmissions() {
  const el = document.getElementById('submissionList');
  if (!submissionsCache.length) {
    el.innerHTML = '<p>No submissions yet. One is created when you confirm that a campaign clip is live. For posts made outside this app, use "Track a manual post".</p>';
    return;
  }
  el.innerHTML = submissionsCache.map(s => `
    <article class="box sub">
      ${s.clip_thumbnail_url ? `<img src="${escapeHtml(s.clip_thumbnail_url)}" alt="" />` : '<span></span>'}
      <div class="stack" style="gap: 6px">
        <div class="row"><span class="pill ${SUB_STATUS_STYLE[s.status]}">${s.status}</span>
          <span>${escapeHtml(PLATFORM_NAMES[s.platform] || s.platform)}${s.social_account ? `, ${escapeHtml(s.social_account)}` : ''}${s.campaign_name ? `, ${escapeHtml(s.campaign_name)}` : ''}</span></div>
        <h3 class="job-title">${escapeHtml(s.clip_title || `Clip ${s.clip_index + 1}`)}</h3>
        <div><span id="cd-${s.id}" class="num ${DEADLINE_STYLE[s.deadline_state] || ''}">${escapeHtml(deadlineText(s))}</span></div>
        <div class="small">${s.published_at ? `Live since ${fmtTime(s.published_at)}` : '<span class="warn">Publication time not confirmed</span>'}
          ${s.published_url ? `<a href="${escapeHtml(s.published_url)}" target="_blank" rel="noopener">See the post</a>` : '<span class="warn">No link yet</span>'}</div>
        ${s.submitted_at ? `<div class="small">Submitted ${fmtTime(s.submitted_at)} ${s.submission_url ? `<a href="${escapeHtml(s.submission_url)}" target="_blank" rel="noopener">See the submission</a>` : ''}</div>` : ''}
        ${s.rejection_reason ? `<div class="bad">Rejected: ${escapeHtml(s.rejection_reason)}</div>` : ''}
        ${s.views_total !== null || s.confirmed_earnings !== null ? `<div class="small num">Views ${fmtNum(s.views_total)}, eligible ${fmtNum(s.views_eligible)}, approved ${fmtNum(s.views_approved)}. Earned ${fmtMoney(s.confirmed_earnings)}</div>` : ''}
        <div class="row" style="margin-top: 6px">${submissionActions(s)}</div>
      </div>
    </article>`).join('');
}

function submissionActions(s) {
  const b = [];
  if (s.status === 'pending' || s.status === 'rejected') {
    b.push(`<button onclick="openConfirmSubmissionPublished('${s.id}')" class="${s.published_at && s.published_url ? 'btn-secondary' : 'btn-ok'}">${s.published_at ? 'Edit' : 'Confirm'} publication</button>`);
  }
  if ((s.status === 'pending' || s.status === 'rejected') && s.published_at && s.published_url) {
    b.push(`<button onclick="openMarkSubmitted('${s.id}')" class="btn-ok">Mark submitted</button>`);
  }
  if (s.status === 'submitted') {
    b.push(`<button onclick="reviewSubmission('${s.id}', 'approved')" class="btn-ok">Approved</button>`);
    b.push(`<button onclick="reviewSubmission('${s.id}', 'rejected')" class="btn-danger">Rejected</button>`);
  }
  b.push(`<button onclick="openMetrics('${s.id}')" class="btn-secondary">Views and earnings</button>`);
  b.push(`<button onclick="openSubmissionHistory('${s.id}')" class="btn-secondary">History</button>`);
  return b.join('');
}

function openConfirmSubmissionPublished(id) {
  const s = submissionsCache.find(x => x.id === id);
  const local = s.published_at ? new Date(new Date(s.published_at).getTime() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 16) : nowLocalInput();
  openModal('Confirm publication', `
    <p>Use the time the post actually went live on ${escapeHtml(s.platform)}. The deadline is calculated from it.</p>
    <div class="stack" style="margin-top: 14px">
      <label class="lbl">Public post URL<input id="spUrl" class="inp" value="${escapeHtml(s.published_url || '')}" placeholder="https://" /></label>
      <label class="lbl">Actual publication time (local)<input id="spAt" type="datetime-local" class="inp" value="${local}" /></label>
    </div>`,
    `<button onclick="closeModal()" class="btn-secondary">Cancel</button><button onclick="saveSubmissionPublication('${id}')" class="btn-ok">Save</button>`);
}

async function saveSubmissionPublication(id) {
  try {
    await api(`/api/submissions/${id}`, { method: 'PUT', body: {
      published_url: document.getElementById('spUrl').value.trim() || null, published_at: toIsoFromLocal(document.getElementById('spAt').value) } });
    closeModal(); toast('Confirmed. The deadline has started', 'ok'); loadSubmissions(); refreshBadges();
  } catch (err) { toast(err.message, 'error'); }
}

function openMarkSubmitted(id) {
  openModal('Mark as submitted', `
    <p>Only do this after you have actually submitted the post on ContentRewards.</p>
    <div class="stack" style="margin-top: 14px">
      <label class="lbl">Submitted at (local)<input id="msAt" type="datetime-local" class="inp" value="${nowLocalInput()}" /></label>
      <label class="lbl">Submission URL / reference (optional)<input id="msUrl" class="inp" placeholder="https://contentrewards.com/..." /></label>
      <label class="lbl">Note<input id="msNote" class="inp" /></label>
    </div>`,
    `<button onclick="closeModal()" class="btn-secondary">Cancel</button><button onclick="markSubmitted('${id}')" class="btn-ok">Mark submitted</button>`);
}

async function markSubmitted(id) {
  try {
    await api(`/api/submissions/${id}/mark-submitted`, { method: 'POST', body: {
      submitted_at: toIsoFromLocal(document.getElementById('msAt').value),
      submission_url: document.getElementById('msUrl').value.trim() || null, note: document.getElementById('msNote').value } });
    closeModal(); toast('Marked submitted', 'ok'); loadSubmissions(); refreshBadges();
  } catch (err) { toast(err.message, 'error'); }
}

async function reviewSubmission(id, outcome) {
  let reason = '';
  if (outcome === 'rejected') {
    reason = prompt('Rejection reason (from ContentRewards):');
    if (reason === null) return;
  }
  try {
    await api(`/api/submissions/${id}/mark-${outcome}`, { method: 'POST', body: { reason } });
    toast(`Submission ${outcome}`, outcome === 'approved' ? 'ok' : 'warn'); loadSubmissions();
  } catch (err) { toast(err.message, 'error'); }
}

function openMetrics(id) {
  const s = submissionsCache.find(x => x.id === id);
  const v = x => (x === null || x === undefined ? '' : x);
  openModal('Views and earnings', `
    <p>Enter the numbers shown by the campaign. Estimates use <b>eligible</b> and <b>approved</b> views only, never total views.</p>
    <div class="fields-2" style="margin-top: 14px">
      <label class="lbl">Total views<input id="mTotal" type="number" min="0" class="inp" value="${v(s.views_total)}" /></label>
      <label class="lbl">Eligible views<input id="mEligible" type="number" min="0" class="inp" value="${v(s.views_eligible)}" ${s.status === 'rejected' ? 'disabled' : ''}/></label>
      <label class="lbl">Approved views ${s.status !== 'approved' ? '(after approval)' : ''}<input id="mApproved" type="number" min="0" class="inp" value="${v(s.views_approved)}" ${s.status !== 'approved' ? 'disabled' : ''}/></label>
      <label class="lbl">Confirmed earnings ($)<input id="mConfirmed" type="number" min="0" step="0.01" class="inp" value="${v(s.confirmed_earnings)}" ${!['submitted', 'approved'].includes(s.status) ? 'disabled' : ''}/></label>
      <label class="lbl span-all">Note<input id="mNote" class="inp" /></label>
    </div>`,
    `<button onclick="closeModal()" class="btn-secondary">Cancel</button><button onclick="saveMetrics('${id}')" class="btn-primary">Save snapshot</button>`);
}

async function saveMetrics(id) {
  const num = x => { const el = document.getElementById(x); return el.disabled || el.value === '' ? null : Number(el.value); };
  try {
    await api('/api/analytics/records', { method: 'POST', body: { submission_id: id, views_total: num('mTotal'), views_eligible: num('mEligible'),
      views_approved: num('mApproved'), confirmed_earnings: num('mConfirmed'), note: document.getElementById('mNote').value } });
    closeModal(); toast('Metrics saved', 'ok'); loadSubmissions();
  } catch (err) { toast(err.message, 'error'); }
}

async function openSubmissionHistory(id) {
  const s = await api(`/api/submissions/${id}`);
  openModal('Submission history', `
    <ul class="stack small" style="gap: 6px">${s.events.map(e => `<li><span class="muted">${fmtTime(e.at)}</span> · <b>${escapeHtml(e.event)}</b>${e.from_status && e.from_status !== e.to_status ? ` (${escapeHtml(e.from_status)} → ${escapeHtml(e.to_status)})` : ''} ${escapeHtml(e.detail || '')}</li>`).join('')}</ul>
    ${s.snapshots.length ? `<h4 class="strong" style="margin: 18px 0 6px">Views and earnings over time</h4><ul class="stack small" style="gap: 6px">${s.snapshots.map(m => `<li><span class="muted">${fmtTime(m.recorded_at)}</span> · views ${fmtNum(m.views_total)} / eligible ${fmtNum(m.views_eligible)} / approved ${fmtNum(m.views_approved)} · confirmed ${fmtMoney(m.confirmed_earnings)} ${escapeHtml(m.note || '')}</li>`).join('')}</ul>` : ''}`);
}

/* ---------- manual submission (post made outside Buffer) ---------- */
async function openManualSubmission() {
  const jobs = (await api('/api/jobs?limit=100')).jobs.filter(j => j.campaign_id);
  if (!jobs.length) { toast('Create a clipping job linked to a campaign first.', 'warn'); return; }
  openModal('Track a post you published manually', `
    <div class="fields-2">
      <label class="lbl span-all">Job<select id="mjJob" onchange="fillManualClips()" class="inp">${jobs.map(j => `<option value="${j.job_id}" data-campaign="${j.campaign_id}">${escapeHtml((j.video_title || j.youtube_url).slice(0, 50))} · ${escapeHtml(j.campaign_name || '')}</option>`).join('')}</select></label>
      <label class="lbl span-all">Approved clip<select id="mjClip" class="inp"></select></label>
      <label class="lbl">Platform<select id="mjPlatform" class="inp"><option>tiktok</option><option>instagram</option><option>youtube</option></select></label>
      <label class="lbl">Account<input id="mjAccount" class="inp" placeholder="@handle" /></label>
      <label class="lbl span-all">Public post URL<input id="mjUrl" class="inp" /></label>
      <label class="lbl span-all">Actual publication time (local)<input id="mjAt" type="datetime-local" class="inp" value="${nowLocalInput()}" /></label>
    </div>`,
    '<button onclick="closeModal()" class="btn-secondary">Cancel</button><button onclick="createManualSubmission()" class="btn-ok">Create submission</button>');
  fillManualClips();
}

async function fillManualClips() {
  const job = await api(`/api/jobs/${document.getElementById('mjJob').value}`);
  const ok = job.clips.filter(c => PUBLISHABLE.includes(c.status));
  document.getElementById('mjClip').innerHTML = ok.length
    ? ok.map(c => `<option value="${c.index}">#${c.rank} ${escapeHtml(c.title)} (${c.status})</option>`).join('')
    : '<option value="">No approved clips in this job</option>';
}

async function createManualSubmission() {
  const sel = document.getElementById('mjJob');
  try {
    await api('/api/submissions', { method: 'POST', body: {
      campaign_id: sel.selectedOptions[0].dataset.campaign, job_id: sel.value, clip_index: Number(document.getElementById('mjClip').value),
      platform: document.getElementById('mjPlatform').value, social_account: document.getElementById('mjAccount').value.trim(),
      published_url: document.getElementById('mjUrl').value.trim() || null, published_at: toIsoFromLocal(document.getElementById('mjAt').value) } });
    closeModal(); toast('Submission created. The deadline has started', 'ok'); loadSubmissions(); refreshBadges();
  } catch (err) { toast(err.message, 'error'); }
}
