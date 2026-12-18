/* Submission tracker with live deadline countdowns and manual workflows. */
let submissionsCache = [];
let countdownTimer = null;

const SUB_STATUS_STYLE = {
  pending: 'border-amber-500/40 bg-amber-500/10 text-amber-300', submitted: 'border-cyan-500/40 bg-cyan-500/10 text-cyan-300',
  approved: 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300', rejected: 'border-rose-500/40 bg-rose-500/10 text-rose-300',
};
const DEADLINE_STYLE = {
  open: 'text-emerald-300', approaching: 'text-amber-300 font-bold animate-pulse', overdue: 'text-rose-400 font-bold',
  met: 'text-emerald-400', missed: 'text-rose-400', awaiting_publication_time: 'text-amber-300', no_deadline: 'text-zinc-500',
};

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
    el.innerHTML = '<div class="glass rounded-2xl p-6 text-sm text-zinc-400">No submissions yet. They are created automatically when you confirm that a campaign clip is published, or use "Track a manual post".</div>';
    return;
  }
  el.innerHTML = submissionsCache.map(s => `
    <div class="glass rounded-2xl p-4">
      <div class="flex flex-wrap items-start gap-4">
        ${s.clip_thumbnail_url ? `<img src="${escapeHtml(s.clip_thumbnail_url)}" class="h-24 w-[54px] rounded-md object-cover" alt="" />` : ''}
        <div class="min-w-[240px] flex-1 space-y-1 text-xs">
          <div class="flex flex-wrap items-center gap-2">
            <span class="pill ${SUB_STATUS_STYLE[s.status]}">${s.status}</span>
            <span class="font-semibold uppercase text-violet-300">${escapeHtml(s.platform)}</span>
            <span class="text-zinc-300">${escapeHtml(s.social_account || '')}</span>
            <span class="text-zinc-500">· ${escapeHtml(s.campaign_name || '')}</span>
          </div>
          <div class="text-sm font-semibold text-white">${escapeHtml(s.clip_title || `Clip ${s.clip_index + 1}`)}</div>
          <div id="cd-${s.id}" class="${DEADLINE_STYLE[s.deadline_state] || ''}">${escapeHtml(deadlineText(s))}</div>
          <div class="text-zinc-400">Published: ${s.published_at ? `${fmtTime(s.published_at)} <span class="text-zinc-500">(${escapeHtml(s.published_at_source || '')})</span>` : '<span class="text-amber-300">not confirmed</span>'}
            ${s.published_url ? ` · <a href="${escapeHtml(s.published_url)}" target="_blank" rel="noopener" class="text-violet-400 hover:underline">post</a>` : ' · <span class="text-amber-300">no URL</span>'}</div>
          ${s.submitted_at ? `<div class="text-zinc-400">Submitted: ${fmtTime(s.submitted_at)}${s.submission_url ? ` · <a href="${escapeHtml(s.submission_url)}" target="_blank" rel="noopener" class="text-violet-400 hover:underline">submission</a>` : ''}</div>` : ''}
          ${s.rejection_reason ? `<div class="text-rose-300">Rejected: ${escapeHtml(s.rejection_reason)}</div>` : ''}
          ${s.views_total !== null || s.confirmed_earnings !== null ? `<div class="text-zinc-400">Views ${fmtNum(s.views_total)} · eligible ${fmtNum(s.views_eligible)} · approved ${fmtNum(s.views_approved)} · confirmed ${fmtMoney(s.confirmed_earnings)}</div>` : ''}
        </div>
        <div class="flex flex-wrap gap-1">${submissionActions(s)}</div>
      </div>
    </div>`).join('');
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
  b.push(`<button onclick="openMetrics('${s.id}')" class="btn-secondary">Views & earnings</button>`);
  b.push(`<button onclick="openSubmissionHistory('${s.id}')" class="btn-secondary">History</button>`);
  return b.join('');
}

function openConfirmSubmissionPublished(id) {
  const s = submissionsCache.find(x => x.id === id);
  const local = s.published_at ? new Date(new Date(s.published_at).getTime() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 16) : nowLocalInput();
  openModal('Confirm publication', `
    <p class="text-xs text-zinc-400">Use the time the post actually went live on ${escapeHtml(s.platform)}. The deadline is calculated from it.</p>
    <div class="mt-3 space-y-3">
      <div><label class="lbl">Public post URL</label><input id="spUrl" class="inp" value="${escapeHtml(s.published_url || '')}" placeholder="https://..." /></div>
      <div><label class="lbl">Actual publication time (local)</label><input id="spAt" type="datetime-local" class="inp" value="${local}" /></div>
    </div>`,
    `<button onclick="closeModal()" class="btn-secondary">Cancel</button><button onclick="saveSubmissionPublication('${id}')" class="btn-ok">Save</button>`);
}

async function saveSubmissionPublication(id) {
  try {
    await api(`/api/submissions/${id}`, { method: 'PUT', body: {
      published_url: document.getElementById('spUrl').value.trim() || null, published_at: toIsoFromLocal(document.getElementById('spAt').value) } });
    closeModal(); toast('Publication confirmed — deadline started', 'ok'); loadSubmissions(); refreshBadges();
  } catch (err) { toast(err.message, 'error'); }
}

function openMarkSubmitted(id) {
  openModal('Mark as submitted', `
    <p class="text-xs text-zinc-400">Only do this after you have actually submitted the post on ContentRewards.</p>
    <div class="mt-3 space-y-3">
      <div><label class="lbl">Submitted at (local)</label><input id="msAt" type="datetime-local" class="inp" value="${nowLocalInput()}" /></div>
      <div><label class="lbl">Submission URL / reference (optional)</label><input id="msUrl" class="inp" placeholder="https://contentrewards.com/..." /></div>
      <div><label class="lbl">Note</label><input id="msNote" class="inp" /></div>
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
  openModal('Views & earnings', `
    <p class="text-xs text-zinc-400">Enter the numbers shown by the campaign. Estimates use <b>eligible</b> and <b>approved</b> views only, never total views.</p>
    <div class="mt-3 grid grid-cols-2 gap-3">
      <div><label class="lbl">Total views</label><input id="mTotal" type="number" min="0" class="inp" value="${v(s.views_total)}" /></div>
      <div><label class="lbl">Eligible views</label><input id="mEligible" type="number" min="0" class="inp" value="${v(s.views_eligible)}" ${s.status === 'rejected' ? 'disabled' : ''}/></div>
      <div><label class="lbl">Approved views ${s.status !== 'approved' ? '(after approval)' : ''}</label><input id="mApproved" type="number" min="0" class="inp" value="${v(s.views_approved)}" ${s.status !== 'approved' ? 'disabled' : ''}/></div>
      <div><label class="lbl">Confirmed earnings ($)</label><input id="mConfirmed" type="number" min="0" step="0.01" class="inp" value="${v(s.confirmed_earnings)}" ${!['submitted', 'approved'].includes(s.status) ? 'disabled' : ''}/></div>
      <div class="col-span-2"><label class="lbl">Note</label><input id="mNote" class="inp" /></div>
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
    <ul class="space-y-1 text-xs">${s.events.map(e => `<li><span class="text-zinc-500">${fmtTime(e.at)}</span> · <b>${escapeHtml(e.event)}</b>${e.from_status && e.from_status !== e.to_status ? ` (${escapeHtml(e.from_status)} → ${escapeHtml(e.to_status)})` : ''} ${escapeHtml(e.detail || '')}</li>`).join('')}</ul>
    ${s.snapshots.length ? `<h4 class="mt-4 text-xs font-semibold text-zinc-300">Metric snapshots</h4><ul class="mt-1 space-y-1 text-xs">${s.snapshots.map(m => `<li><span class="text-zinc-500">${fmtTime(m.recorded_at)}</span> · views ${fmtNum(m.views_total)} / eligible ${fmtNum(m.views_eligible)} / approved ${fmtNum(m.views_approved)} · confirmed ${fmtMoney(m.confirmed_earnings)} ${escapeHtml(m.note || '')}</li>`).join('')}</ul>` : ''}`);
}

/* ---------- manual submission (post made outside Buffer) ---------- */
async function openManualSubmission() {
  const jobs = (await api('/api/jobs?limit=100')).jobs.filter(j => j.campaign_id);
  if (!jobs.length) { toast('Create a clipping job linked to a campaign first.', 'warn'); return; }
  openModal('Track a post you published manually', `
    <div class="grid grid-cols-2 gap-3">
      <div class="col-span-2"><label class="lbl">Job</label><select id="mjJob" onchange="fillManualClips()" class="inp">${jobs.map(j => `<option value="${j.job_id}" data-campaign="${j.campaign_id}">${escapeHtml((j.video_title || j.youtube_url).slice(0, 50))} · ${escapeHtml(j.campaign_name || '')}</option>`).join('')}</select></div>
      <div class="col-span-2"><label class="lbl">Approved clip</label><select id="mjClip" class="inp"></select></div>
      <div><label class="lbl">Platform</label><select id="mjPlatform" class="inp"><option>tiktok</option><option>instagram</option><option>youtube</option></select></div>
      <div><label class="lbl">Account</label><input id="mjAccount" class="inp" placeholder="@handle" /></div>
      <div class="col-span-2"><label class="lbl">Public post URL</label><input id="mjUrl" class="inp" /></div>
      <div class="col-span-2"><label class="lbl">Actual publication time (local)</label><input id="mjAt" type="datetime-local" class="inp" value="${nowLocalInput()}" /></div>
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
    closeModal(); toast('Submission created — deadline started', 'ok'); loadSubmissions(); refreshBadges();
  } catch (err) { toast(err.message, 'error'); }
}
