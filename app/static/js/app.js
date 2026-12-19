/* Core: API helper, tabs, modal, toasts, job creation & polling. */
let currentJobId = null;
let currentJob = null;
let pollTimer = null;
let campaignsCache = [];

class ApiError extends Error {
  constructor(message, status, body) { super(message); this.status = status; this.body = body; }
}

async function api(path, options = {}) {
  const opts = { ...options, headers: { 'Content-Type': 'application/json', ...(options.headers || {}) } };
  if (opts.body && typeof opts.body !== 'string') opts.body = JSON.stringify(opts.body);
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch { data = null; }
  if (!res.ok) {
    let msg = (data && data.detail) || `Request failed (${res.status})`;
    if (Array.isArray(msg)) msg = msg.map(e => `${(e.loc || []).slice(1).join('.')}: ${e.msg}`).join('; ');
    throw new ApiError(msg, res.status, data);
  }
  return data;
}

function escapeHtml(str) {
  return String(str ?? '').replace(/[&<>"']/g, s => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[s]));
}

function toast(message, kind = 'info') {
  const el = document.getElementById('toast');
  const styles = {
    info: 'border-zinc-700 bg-zinc-900 text-zinc-200',
    ok: 'border-emerald-500/40 bg-emerald-950 text-emerald-200',
    error: 'border-rose-500/40 bg-rose-950 text-rose-200',
    warn: 'border-amber-500/40 bg-amber-950 text-amber-200',
  };
  el.className = `fixed bottom-4 right-4 z-[60] max-w-sm rounded-xl border px-4 py-3 text-xs shadow-xl ${styles[kind] || styles.info}`;
  el.textContent = message;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.add('hidden'), kind === 'error' ? 8000 : 4000);
}

/* ---------- time helpers ---------- */
function toIsoFromLocal(localValue) { return localValue ? new Date(localValue).toISOString() : null; }
function nowLocalInput() {
  const d = new Date(); d.setSeconds(0, 0);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}
function fmtTime(iso) { return iso ? new Date(iso).toLocaleString() : '—'; }
function fmtDuration(seconds) {
  const s = Math.abs(Math.round(seconds));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  return (h ? `${h}h ` : '') + `${m}m ${String(sec).padStart(2, '0')}s`;
}
function fmtMoney(v) { return v === null || v === undefined ? '—' : `$${Number(v).toFixed(2)}`; }
function fmtNum(v) { return v === null || v === undefined ? '—' : Number(v).toLocaleString(); }

/* ---------- tabs & modal ---------- */
const tabLoaders = {};
function showTab(name) {
  document.querySelectorAll('[data-panel]').forEach(p => p.classList.toggle('hidden', p.dataset.panel !== name));
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
  location.hash = name;
  if (tabLoaders[name]) tabLoaders[name]();
}

function openModal(title, bodyHtml, footerHtml = '') {
  document.getElementById('modalTitle').textContent = title;
  document.getElementById('modalBody').innerHTML = bodyHtml;
  document.getElementById('modalFooter').innerHTML = footerHtml || '<button onclick="closeModal()" class="btn-secondary">Close</button>';
  const m = document.getElementById('modal');
  m.classList.remove('hidden'); m.classList.add('flex');
}
function closeModal() {
  const m = document.getElementById('modal');
  m.classList.add('hidden'); m.classList.remove('flex');
}

/* ---------- init ---------- */
async function init() {
  document.querySelectorAll('.tab-btn').forEach(b => b.addEventListener('click', () => showTab(b.dataset.tab)));
  document.querySelectorAll('#clipFilter .filter-btn').forEach(b => b.addEventListener('click', () => setClipFilter(b.dataset.filter)));
  setClipFilter('all', false);
  showTab((location.hash || '#clip').slice(1) || 'clip');
  await Promise.allSettled([checkHealth(), refreshCampaignSelects(), loadJobHistory(), loadBufferChannels(false)]);
  refreshBadges();
  setInterval(refreshBadges, 30000);
}

async function checkHealth() {
  try {
    const data = await api('/api/health');
    const badge = document.getElementById('healthBadge');
    badge.classList.remove('hidden');
    badge.innerHTML = data.ready
      ? `<span class="h-2 w-2 rounded-full bg-emerald-400"></span> Ready · ${escapeHtml(data.ai_provider || 'heuristic')}`
      : '<span class="h-2 w-2 rounded-full bg-rose-400"></span> Missing yt-dlp or ffmpeg';
  } catch (e) { console.error(e); }
}

async function refreshBadges() {
  try {
    const [notes, tasks] = await Promise.all([api('/api/notifications?unread_only=true&limit=1'), api('/api/tasks')]);
    const a = document.getElementById('activityBadge');
    a.textContent = notes.unread; a.classList.toggle('hidden', !notes.unread);
    const urgent = tasks.tasks.filter(t => t.type === 'submission' && ['overdue', 'approaching', 'awaiting_publication_time'].includes(t.deadline_state)).length;
    const s = document.getElementById('subBadge');
    s.textContent = urgent; s.classList.toggle('hidden', !urgent);
  } catch (e) { console.error(e); }
}

/* ---------- job history ---------- */
async function loadJobHistory() {
  const data = await api('/api/jobs');
  const sel = document.getElementById('historySelect');
  sel.innerHTML = '<option value="">Recent jobs...</option>';
  for (const j of data.jobs || []) {
    const opt = document.createElement('option');
    opt.value = j.job_id;
    const label = (j.video_title || j.youtube_url).slice(0, 40);
    const review = (j.clip_status_counts.generated || 0) + (j.clip_status_counts.in_review || 0);
    opt.textContent = `[${j.status}] ${label}${j.campaign_name ? ' · ' + j.campaign_name : ''}${review ? ` · ${review} to review` : ''}`;
    sel.appendChild(opt);
  }
  if (currentJobId) sel.value = currentJobId;
}

async function loadSelectedJob(jobId) {
  if (!jobId) return;
  currentJobId = jobId;
  showTab('clip');
  await pollJob();
  const job = currentJob;
  if (job && ['queued', 'running'].includes(job.status)) startPolling();
}

function startPolling() {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = setInterval(pollJob, 1500);
}

/* ---------- job creation ---------- */
const sourceInfoCache = {};

async function getSourceInfo(url) {
  if (!sourceInfoCache[url]) sourceInfoCache[url] = api(`/api/source-info?url=${encodeURIComponent(url)}`).catch(() => null);
  return sourceInfoCache[url];
}

async function submitJob(e, acknowledge = false, acknowledgeLong = false) {
  if (e) e.preventDefault();
  const url = document.getElementById('youtubeUrl').value.trim();
  if (!url) return;

  if (!acknowledgeLong) {
    const btn = document.getElementById('submitBtn');
    btn.disabled = true;
    const label = btn.textContent;
    btn.textContent = 'Checking video...';
    const info = await getSourceInfo(url);  // null if it could not be read: the job reports the real error
    btn.disabled = false;
    btn.textContent = label;
    if (info && info.is_long) {
      openModal('Long source video',
        `<p class="font-semibold text-white">${escapeHtml(info.title)}</p>
         <p class="mt-2 text-amber-300">${escapeHtml(info.warning)}</p>`,
        `<button onclick="closeModal()" class="btn-secondary">Cancel</button>
         <button onclick="closeModal(); submitJob(null, ${acknowledge}, true)" class="btn-primary">Download and clip it</button>`);
      return;
    }
  }
  const [minDur, maxDur] = document.getElementById('durationPreset').value.split('-').map(Number);
  const campaignId = document.getElementById('jobCampaign').value || null;

  document.getElementById('submitBtn').disabled = true;
  document.getElementById('progressBox').classList.remove('hidden');
  document.getElementById('progressError').classList.add('hidden');
  document.getElementById('retryBtn').classList.add('hidden');

  try {
    const data = await api('/api/jobs', {
      method: 'POST',
      body: {
        youtube_url: url,
        num_clips: Number(document.getElementById('numClips').value),
        min_duration: minDur,
        max_duration: maxDur,
        framing: document.getElementById('framingMode').value,
        burn_captions: document.getElementById('burnCaptions').value === 'true',
        music: document.getElementById('addMusic').value === 'true',
        topic_focus: document.getElementById('topicFocus').value.trim(),
        campaign_id: campaignId,
        acknowledge_source_warning: acknowledge,
      },
    });
    currentJobId = data.job_id;
    document.getElementById('resultsSection').classList.add('hidden');
    startPolling();
    await pollJob();
  } catch (err) {
    document.getElementById('submitBtn').disabled = false;
    if (err.body && err.body.confirmation_required === 'source_not_authorized') {
      document.getElementById('progressBox').classList.add('hidden');
      openModal('Source not authorized for this campaign',
        `<p class="text-amber-300">${escapeHtml(err.message)}</p>
         <p class="mt-3 text-zinc-400 text-xs">Clipping a video you are not authorized to reuse can get submissions rejected or break the campaign's rules.
         If you continue, the job is recorded as using an <b>unapproved</b> source and every clip will carry a compliance warning.</p>`,
        `<button onclick="closeModal()" class="btn-secondary">Cancel</button>
         <button onclick="closeModal(); submitJob(null, true, true)" class="btn-danger">I understand — continue anyway</button>`);
      return;
    }
    document.getElementById('progressError').textContent = err.message;
    document.getElementById('progressError').classList.remove('hidden');
  }
}

async function retryJob() {
  if (!currentJobId) return;
  try {
    await api(`/api/jobs/${currentJobId}/retry`, { method: 'POST' });
    document.getElementById('retryBtn').classList.add('hidden');
    document.getElementById('progressError').classList.add('hidden');
    startPolling();
    await pollJob();
  } catch (err) { toast(err.message, 'error'); }
}

async function pollJob() {
  if (!currentJobId) return;
  let job;
  try { job = await api(`/api/jobs/${currentJobId}`); } catch { return; }
  currentJob = job;

  const box = document.getElementById('progressBox');
  box.classList.toggle('hidden', job.status === 'completed');
  document.getElementById('progressStep').textContent = job.step || job.status;
  document.getElementById('progressPct').textContent = `${job.progress || 0}%`;
  document.getElementById('progressBar').style.width = `${job.progress || 0}%`;

  if (job.status === 'failed') {
    clearInterval(pollTimer);
    document.getElementById('submitBtn').disabled = false;
    document.getElementById('progressError').textContent = job.error || 'Unknown error';
    document.getElementById('progressError').classList.remove('hidden');
    document.getElementById('retryBtn').classList.remove('hidden');
    if ((job.clips || []).length) renderResults(job);
    await loadJobHistory();
  } else if (job.status === 'completed') {
    clearInterval(pollTimer);
    document.getElementById('submitBtn').disabled = false;
    renderResults(job);
    await loadJobHistory();
    refreshBadges();
  }
}
