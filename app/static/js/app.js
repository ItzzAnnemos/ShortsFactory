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
  el.className = `toast toast-${kind}`;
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
function fmtClock(seconds) {
  const s = Math.floor(seconds), h = Math.floor(s / 3600), two = n => String(n).padStart(2, '0');
  return `${h ? `${h}:${two(Math.floor((s % 3600) / 60))}` : Math.floor(s / 60)}:${two(s % 60)}`;
}
function fmtMoney(v) { return v === null || v === undefined ? '—' : `$${Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`; }
function fmtNum(v) { return v === null || v === undefined ? '—' : Number(v).toLocaleString(); }

/* ---------- tabs & modal ---------- */
const tabLoaders = {};
function showTab(name) {
  document.querySelectorAll('[data-panel]').forEach(p => p.classList.toggle('hidden', p.dataset.panel !== name));
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
  location.hash = name;
  if (tabLoaders[name]) tabLoaders[name]();
}

/* The Clips tab shows either the link field with all videos, or one video. */
function showHome() {
  clearInterval(pollTimer);
  currentJobId = null;
  currentJob = null;
  document.getElementById('submitBtn').disabled = false;
  showJobView(false);
  showTab('clip');
  loadJobHistory();
  window.scrollTo(0, 0);
}

function showJobView(open) {
  document.getElementById('homeView').classList.toggle('hidden', open);
  document.getElementById('jobView').classList.toggle('hidden', !open);
}

function openModal(title, bodyHtml, footerHtml = '') {
  document.getElementById('modalTitle').textContent = title;
  document.getElementById('modalBody').innerHTML = bodyHtml;
  document.getElementById('modalFooter').innerHTML = footerHtml || '<button onclick="closeModal()" class="btn-secondary">Close</button>';
  const m = document.getElementById('modal');
  if (m.classList.contains('hidden')) openModal.returnTo = document.activeElement;
  m.classList.remove('hidden');
  (m.querySelector('.modal-body .inp') || m.querySelector('.modal-foot button')).focus();
}
function closeModal() {
  document.getElementById('modal').classList.add('hidden');
  if (openModal.returnTo && openModal.returnTo.isConnected) openModal.returnTo.focus();
}

/* Keep the keyboard inside an open dialog; Escape closes it. */
document.addEventListener('keydown', e => {
  const m = document.getElementById('modal');
  if (m.classList.contains('hidden')) return;
  if (e.key === 'Escape') closeModal();
  if (e.key !== 'Tab') return;
  const items = [...m.querySelectorAll('a[href], button, input, select, textarea')].filter(x => !x.disabled && x.offsetParent);
  const edge = e.shiftKey ? items[0] : items[items.length - 1];
  if (document.activeElement === edge || !m.contains(document.activeElement)) {
    e.preventDefault();
    (e.shiftKey ? items[items.length - 1] : items[0]).focus();
  }
});

/* ---------- init ---------- */
async function init() {
  document.querySelectorAll('.tab-btn').forEach(b => b.addEventListener('click', () => showTab(b.dataset.tab)));
  loadVideoTypes().catch(err => toast(err.message, 'error'));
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
    const alarm = document.getElementById('healthAlarm');
    alarm.classList.toggle('hidden', data.ready);
    alarm.textContent = 'yt-dlp or ffmpeg is missing. Install them with: brew install yt-dlp ffmpeg';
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
const JOB_STATUS = { queued: 'Waiting', running: 'Working', failed: 'Failed', paused: 'Your choice' };

async function loadJobHistory() {
  const { jobs = [] } = await api('/api/jobs');
  document.getElementById('jobList').innerHTML = jobs.map(j => {
    const counts = j.clip_status_counts || {};
    const total = Object.values(counts).reduce((a, b) => a + b, 0);
    const posted = ['scheduled', 'published', 'submission_required', 'submitted', 'verified'].reduce((n, k) => n + (counts[k] || 0), 0);
    const state = JOB_STATUS[j.status]
      ? `<span class="pill ${j.status === 'failed' ? 'pill-bad' : 'pill-warn'}">${JOB_STATUS[j.status]}</span>`
      : `<span>${total} clip${total === 1 ? '' : 's'}${posted ? `, ${posted} posted` : ''}</span>`;
    return `<button class="job" onclick="loadSelectedJob('${escapeHtml(j.job_id)}')">
      <span class="job-title">${escapeHtml(j.video_title || j.youtube_url)}${j.campaign_name ? ` <span class="pill">${escapeHtml(j.campaign_name)}</span>` : ''}</span>
      ${state}
      <span class="job-date muted num">${new Date(j.created_at).toLocaleDateString(undefined, { day: 'numeric', month: 'short' })}</span>
    </button>`;
  }).join('') || '<p style="padding: 14px 0">No videos yet. Paste a link above to make your first shorts.</p>';
}

async function loadSelectedJob(jobId) {
  if (!jobId) return;
  currentJobId = jobId;
  currentJob = null;
  clearInterval(pollTimer);
  openJobView('Opening');
  showTab('clip');
  window.scrollTo(0, 0);
  await pollJob();
  const job = currentJob;
  if (job && ['queued', 'running'].includes(job.status)) startPolling();
}

function openJobView(title) {
  showJobView(true);
  document.getElementById('videoTitle').textContent = title;
  for (const id of ['videoSummary', 'analysisNotice', 'progressError']) document.getElementById(id).textContent = '';
  for (const id of ['analysisNotice', 'jobCampaignBadge', 'jobSourceBadge', 'progressBox', 'progressError', 'pausedNote', 'retryBtn', 'builtInBtn', 'askGemini', 'sourceNotice', 'resultsSection', 'skippedBox']) {
    document.getElementById(id).classList.add('hidden');
  }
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

async function loadVideoTypes() {
  const types = await api('/api/video-types');
  document.getElementById('videoTypes').insertAdjacentHTML('beforeend', types.map(t => `
    <label class="kind"><input type="radio" name="videoType" value="${escapeHtml(t.key)}" required />
      <span class="strong">${escapeHtml(t.label)}</span><span class="muted small">${escapeHtml(t.hint)}</span></label>`).join(''));
}

/* A video file from this computer, instead of a link */
let chosenFile = null;  // { file, url }: url is set once the file has been copied into the app

function toggleFile() {
  if (chosenFile) pickFile(null);
  else document.getElementById('videoFile').click();
}

function pickFile(file) {
  chosenFile = file ? { file, url: null } : null;
  const field = document.getElementById('youtubeUrl');
  field.type = file ? 'text' : 'url';
  field.readOnly = !!file;
  field.value = file ? file.name : '';
  document.getElementById('videoFile').value = '';
  document.getElementById('fileToggle').textContent = file ? 'Use a link instead' : 'Or choose a video file';
  checkJobSource();
}

function uploadFile(file, onProgress) {  // fetch cannot report upload progress
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open('POST', `/api/uploads?name=${encodeURIComponent(file.name)}`);
    request.setRequestHeader('Content-Type', 'application/octet-stream');
    request.responseType = 'json';
    request.upload.onprogress = e => { if (e.lengthComputable) onProgress(Math.floor(e.loaded / e.total * 100)); };
    request.onload = () => request.status < 300 ? resolve(request.response.url)
      : reject(new Error((request.response && request.response.detail) || 'The video file could not be added.'));
    request.onerror = () => reject(new Error('The video file could not be added. Is the app still running?'));
    request.send(file);
  });
}

async function submitJob(e, acknowledge = false, acknowledgeLong = false) {
  if (e) e.preventDefault();
  let url = document.getElementById('youtubeUrl').value.trim();
  const kind = document.querySelector('input[name="videoType"]:checked');
  if (!url || !kind) return;

  if (chosenFile) {
    const picked = chosenFile, btn = document.getElementById('submitBtn'), toggle = document.getElementById('fileToggle');
    if (!picked.url) {
      btn.disabled = toggle.disabled = true;
      document.getElementById('formError').classList.add('hidden');
      try {
        picked.url = await uploadFile(picked.file, done => { btn.textContent = `Adding ${done}%`; });
      } catch (err) {
        document.getElementById('formError').textContent = err.message;
        document.getElementById('formError').classList.remove('hidden');
        return;
      } finally {
        btn.disabled = toggle.disabled = false;
        btn.textContent = 'Make shorts';
      }
    }
    url = picked.url;
  } else if (!acknowledgeLong) {
    const btn = document.getElementById('submitBtn');
    btn.disabled = true;
    const label = btn.textContent;
    btn.textContent = 'Checking';
    const info = await getSourceInfo(url);  // null if it could not be read: the job reports the real error
    btn.disabled = false;
    btn.textContent = label;
    if (info && info.is_long) {
      openModal('This is a long video',
        `<div class="stack"><p class="strong">${escapeHtml(info.title)}</p><p>${escapeHtml(info.warning)}</p></div>`,
        `<button onclick="closeModal()" class="btn-secondary">Cancel</button>
         <button onclick="closeModal(); submitJob(null, ${acknowledge}, true)" class="btn-primary">Download it anyway</button>`);
      return;
    }
  }
  const [minDur, maxDur] = document.getElementById('durationPreset').value.split('-').map(Number);
  const campaignId = document.getElementById('jobCampaign').value || null;

  document.getElementById('submitBtn').disabled = true;
  document.getElementById('formError').classList.add('hidden');

  try {
    const data = await api('/api/jobs', {
      method: 'POST',
      body: {
        youtube_url: url,
        video_type: kind.value,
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
    pickFile(null);
    kind.checked = false;  // the next video may be of another kind
    openJobView('Making shorts');
    window.scrollTo(0, 0);
    startPolling();
    await pollJob();
  } catch (err) {
    document.getElementById('submitBtn').disabled = false;
    if (err.body && err.body.confirmation_required === 'source_not_authorized') {
      openModal('This campaign has not approved this video',
        `<div class="stack"><p class="strong">${escapeHtml(err.message)}</p>
         <p>Clipping a video you are not authorized to reuse can get submissions rejected or break the campaign's rules.
         If you continue, the job is recorded as using an <b>unapproved</b> source and every clip will carry a compliance warning.</p></div>`,
        `<button onclick="closeModal()" class="btn-secondary">Cancel</button>
         <button onclick="closeModal(); submitJob(null, true, true)" class="btn-danger">Continue anyway</button>`);
      return;
    }
    document.getElementById('formError').textContent = err.message;
    document.getElementById('formError').classList.remove('hidden');
  }
}

async function retryJob(builtInRules = false) {
  if (!currentJobId) return;
  try {
    await api(`/api/jobs/${currentJobId}/retry?built_in_rules=${builtInRules}`, { method: 'POST' });
    openJobView('Making shorts');
    startPolling();
    await pollJob();
  } catch (err) { toast(err.message, 'error'); }
}

async function pollJob() {
  if (!currentJobId) return;
  const jobId = currentJobId;
  let job;
  try { job = await api(`/api/jobs/${jobId}`); } catch { return; }
  if (jobId !== currentJobId) return;  // another video was opened meanwhile
  currentJob = job;
  document.getElementById('videoTitle').textContent = (job.video_meta && job.video_meta.title) || 'Making shorts';

  const box = document.getElementById('progressBox');
  box.classList.toggle('hidden', job.status === 'completed');
  document.getElementById('progressStep').textContent = job.step || job.status;
  document.getElementById('progressPct').textContent = `${job.progress || 0}%`;
  document.getElementById('progressBar').style.width = `${job.progress || 0}%`;

  document.getElementById('retryBtn').textContent = job.status === 'paused' ? 'Try Gemini again' : 'Try again';

  if (job.status === 'paused') {
    clearInterval(pollTimer);
    document.getElementById('submitBtn').disabled = false;
    document.getElementById('pausedNote').textContent = 'Gemini did not answer, so no clips have been chosen yet. The video and its transcript are saved. '
      + `Wait a while and try Gemini again, or let the built-in rules choose now; their clips are usually weaker. (${job.error})`;
    for (const id of ['pausedNote', 'retryBtn', 'builtInBtn']) document.getElementById(id).classList.remove('hidden');
    await loadJobHistory();
  } else if (job.status === 'failed') {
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
