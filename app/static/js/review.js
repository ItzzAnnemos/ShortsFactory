/* Clip review: status, scores, compliance, editing, re-render, captions, approval, publishing. */
let bufferChannels = [];
let clipFilter = 'all';
const rerenderWatchers = {};

const CLIP_STATUS_STYLE = {
  generated: 'border-zinc-600 text-zinc-300', in_review: 'border-sky-500/40 bg-sky-500/10 text-sky-300',
  approved: 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300', scheduled: 'border-indigo-500/40 bg-indigo-500/10 text-indigo-300',
  published: 'border-violet-500/40 bg-violet-500/10 text-violet-300', submission_required: 'border-amber-500/40 bg-amber-500/10 text-amber-300',
  submitted: 'border-cyan-500/40 bg-cyan-500/10 text-cyan-300', verified: 'border-emerald-400/60 bg-emerald-400/20 text-emerald-200',
  rejected: 'border-rose-500/40 bg-rose-500/10 text-rose-300', failed: 'border-rose-500/40 bg-rose-500/10 text-rose-300',
};
const PUB_STATUS_STYLE = {
  uploading: 'border-zinc-600 text-zinc-300', queued: 'border-indigo-500/40 bg-indigo-500/10 text-indigo-300',
  scheduled: 'border-indigo-500/40 bg-indigo-500/10 text-indigo-300', published: 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300',
  failed: 'border-rose-500/40 bg-rose-500/10 text-rose-300', unknown: 'border-amber-500/40 bg-amber-500/10 text-amber-300',
  draft: 'border-zinc-600 text-zinc-300',
};
const SEVERITY_STYLE = { high: 'text-rose-300', medium: 'text-amber-300', low: 'text-zinc-400', info: 'text-sky-300' };
const REVIEWABLE = ['generated', 'in_review', 'rejected'];
const PUBLISHABLE = ['approved', 'scheduled', 'published', 'submission_required', 'submitted', 'verified'];
const METHOD_LABELS = {
  local_heatmap_transcript: 'Heatmap + Transcript (Local)', groq_llama: 'Groq Llama 3.3', ollama_local: 'Ollama Local',
  gemini_youtube_multimodal: 'Gemini Multimodal', gemini_transcript_fallback: 'Gemini Transcript',
};

function setClipFilter(f, rerender = true) {
  clipFilter = f;
  document.querySelectorAll('#clipFilter .filter-btn').forEach(b => b.classList.toggle('active', b.dataset.filter === f));
  if (rerender && currentJob) renderResults(currentJob);
}

function clipVisible(clip) {
  if (clipFilter === 'review') return ['generated', 'in_review'].includes(clip.status);
  if (clipFilter === 'approved') return PUBLISHABLE.includes(clip.status);
  if (clipFilter === 'rejected') return ['rejected', 'failed'].includes(clip.status);
  return true;
}

async function loadBufferChannels(showAlert) {
  try {
    const data = await api('/api/buffer/channels');
    bufferChannels = data.channels || [];
    if (currentJob) renderResults(currentJob);
    if (showAlert) toast(`Loaded ${bufferChannels.length} Buffer channel(s)`, 'ok');
  } catch (err) {
    if (showAlert) toast('Buffer: ' + err.message, 'error');
  }
}

function scoreColor(score) {
  if (score === null || score === undefined) return 'text-zinc-400 border-zinc-700 bg-zinc-800';
  if (score >= 85) return 'text-emerald-400 border-emerald-500/40 bg-emerald-500/10';
  if (score >= 70) return 'text-amber-300 border-amber-500/40 bg-amber-500/10';
  return 'text-zinc-300 border-zinc-700 bg-zinc-800';
}

function renderSubScore(label, val) {
  if (val === null || val === undefined) return '';
  return `<div class="rounded-lg border border-zinc-800 bg-zinc-900/80 px-2.5 py-1.5">
    <div class="flex justify-between text-[11px] text-zinc-400"><span>${label}</span><span class="font-semibold text-zinc-200">${val}</span></div>
    <div class="mt-1 h-1 w-full rounded-full bg-zinc-800"><div class="h-full rounded-full bg-violet-500" style="width:${Number(val)}%"></div></div></div>`;
}

function renderResults(job) {
  currentJob = job;
  document.getElementById('resultsSection').classList.remove('hidden');
  document.getElementById('videoTitle').textContent = (job.video_meta && job.video_meta.title) || 'Extracted Shorts';
  document.getElementById('videoSummary').textContent = job.video_summary || '';
  document.getElementById('analysisBadge').textContent = METHOD_LABELS[job.analysis_method] || job.analysis_method || 'Analyzed';
  const cBadge = document.getElementById('jobCampaignBadge');
  const snap = job.campaign_snapshot;
  cBadge.classList.toggle('hidden', !snap);
  if (snap) { cBadge.className = 'pill border-fuchsia-500/40 bg-fuchsia-500/10 text-fuchsia-300'; cBadge.textContent = `Campaign: ${snap.name}`; }
  const sBadge = document.getElementById('jobSourceBadge');
  const sc = job.source_check;
  const showSrc = sc && sc.status !== 'no_campaign';
  sBadge.classList.toggle('hidden', !showSrc);
  if (showSrc) {
    sBadge.className = `pill ${sc.approved ? PERMISSION_STYLE.authorized : PERMISSION_STYLE.unverified}`;
    sBadge.textContent = sc.approved ? 'Source authorized' : `Source ${sc.status.replace('_', ' ')}${sc.acknowledged ? ' (acknowledged)' : ''}`;
    sBadge.title = sc.message;
  }
  const warnEl = document.getElementById('analysisWarnings');
  const dropped = job.analysis_warnings || [];
  const notes = [job.analysis_notice, dropped.length ? `Discarded ${dropped.length} candidate(s): ${dropped.join('; ')}` : ''].filter(Boolean);
  warnEl.classList.toggle('hidden', !notes.length);
  warnEl.textContent = notes.join(' ');

  const grid = document.getElementById('clipsGrid');
  grid.innerHTML = '';
  (job.clips || []).forEach((clip, idx) => {
    if (!clipVisible(clip)) return;
    const card = document.createElement('div');
    card.id = `clip-card-${idx}`;
    card.className = 'glass rounded-2xl p-5 grid grid-cols-1 lg:grid-cols-12 gap-6';
    card.innerHTML = clipCardHtml(job, clip, idx);
    grid.appendChild(card);
    loadPublications(idx);
    if (clip.render_status === 'rendering') watchRerender(idx);
  });
  if (!grid.children.length) grid.innerHTML = '<div class="text-sm text-zinc-500">No clips match this filter.</div>';
}

function refreshCard(idx) {
  const card = document.getElementById(`clip-card-${idx}`);
  if (!card || !currentJob) return;
  card.innerHTML = clipCardHtml(currentJob, currentJob.clips[idx], idx);
  loadPublications(idx);
}

async function reloadJobCard(idx) {
  currentJob = await api(`/api/jobs/${currentJobId}`);
  refreshCard(idx);
  loadJobHistory();
}

function captionEditor(idx, platform, cfg) {
  if (platform === 'youtube') {
    return `<div class="space-y-1.5 rounded-lg border border-zinc-800 p-2.5"><div class="text-[11px] font-bold uppercase text-red-400">YouTube Shorts</div>
      <input id="yt-title-${idx}" maxlength="100" class="inp" placeholder="Title (max 100)" value="${escapeHtml(cfg.title || '')}" />
      <textarea id="yt-desc-${idx}" rows="2" class="inp" placeholder="Description">${escapeHtml(cfg.description || '')}</textarea>
      <input id="yt-tags-${idx}" class="inp" placeholder="tags (space separated)" value="${escapeHtml((cfg.tags || []).join(' '))}" /></div>`;
  }
  const color = platform === 'tiktok' ? 'text-cyan-300' : 'text-pink-400';
  return `<div class="space-y-1.5 rounded-lg border border-zinc-800 p-2.5"><div class="text-[11px] font-bold uppercase ${color}">${platform}</div>
    <textarea id="${platform}-cap-${idx}" rows="2" class="inp" placeholder="Caption">${escapeHtml(cfg.caption || '')}</textarea>
    <input id="${platform}-tags-${idx}" class="inp" placeholder="#hashtags" value="${escapeHtml((cfg.hashtags || []).join(' '))}" /></div>`;
}

function clipCardHtml(job, clip, idx) {
  const s = clip.scores || {};
  const captions = clip.platform_captions || {};
  const platforms = Object.keys(captions);
  const warnings = clip.compliance_warnings || [];
  const serious = warnings.filter(w => w.severity === 'high');
  const rendering = clip.render_status === 'rendering';
  const locked = !['generated', 'in_review', 'approved', 'rejected', 'failed'].includes(clip.status);
  const canReview = REVIEWABLE.includes(clip.status) && clip.render_status === 'ready';
  const publishable = PUBLISHABLE.includes(clip.status) && clip.render_status === 'ready';
  const complianceLabel = { issues_found: 'Issues found', needs_manual_review: 'Needs your review', no_campaign: 'No campaign', not_evaluated: 'Not evaluated' }[clip.compliance_status] || clip.compliance_status;

  return `
    <div class="lg:col-span-4 flex flex-col items-center">
      <div class="relative w-full max-w-[270px] overflow-hidden rounded-xl border border-zinc-800 bg-black shadow-lg">
        ${rendering ? '<div class="absolute inset-0 z-10 flex items-center justify-center bg-black/70 text-xs text-violet-300">Re-rendering…</div>' : ''}
        <video controls playsinline preload="metadata" poster="${escapeHtml(clip.thumbnail_url)}" class="aspect-9-16 w-full object-cover"><source src="${escapeHtml(clip.video_url)}" type="video/mp4" /></video>
      </div>
      <div class="mt-3 flex w-full max-w-[270px] items-center justify-between text-xs text-zinc-400">
        <span>${clip.start_seconds}s – ${clip.end_seconds}s (${clip.duration}s)</span>
        <a href="${escapeHtml(clip.video_url)}" download="${escapeHtml(clip.filename)}" class="btn-secondary">Download</a>
      </div>
      ${clip.render_status === 'failed' ? `<p class="mt-2 max-w-[270px] text-xs text-rose-400">Render failed: ${escapeHtml(clip.render_error || '')}</p>` : ''}
    </div>

    <div class="lg:col-span-8 space-y-4">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex flex-wrap items-center gap-2">
          <span class="rounded-full bg-zinc-800 px-2.5 py-0.5 text-[11px] font-semibold text-zinc-300">${idx === 0 ? 'Best pick' : `#${clip.rank}`}</span>
          <h3 class="text-base font-bold text-white">${escapeHtml(clip.title)}</h3>
          <span class="pill ${CLIP_STATUS_STYLE[clip.status] || ''}">${escapeHtml(clip.status.replace('_', ' '))}</span>
        </div>
        <div class="flex gap-2">
          <div class="rounded-xl border px-3 py-1 text-sm font-bold ${scoreColor(clip.virality_score)}" title="Virality score">${clip.virality_score}<span class="text-[10px] font-normal opacity-75"> viral</span></div>
          ${clip.campaign_suitability_score !== null && clip.campaign_suitability_score !== undefined ? `<div class="rounded-xl border px-3 py-1 text-sm font-bold ${scoreColor(clip.campaign_suitability_score)}" title="Campaign suitability">${clip.campaign_suitability_score}<span class="text-[10px] font-normal opacity-75"> campaign</span></div>` : ''}
        </div>
      </div>

      <p class="text-sm leading-relaxed text-zinc-300">${escapeHtml(clip.reasoning)}</p>
      <div class="whitespace-pre-line rounded-xl border border-zinc-800 bg-zinc-900/60 p-3 text-xs text-zinc-300">${escapeHtml(clip.social_caption)}</div>
      ${serious.length ? `<ul class="text-xs">${serious.map(w => `<li class="${SEVERITY_STYLE.high}">• ${escapeHtml(w.message)}</li>`).join('')}</ul>` : ''}
      ${postButtonHtml(job, clip, idx)}
      <div id="postStatus-${idx}" class="space-y-1 text-xs"></div>
      <div id="pubList-${idx}" class="space-y-2"></div>

      <details class="rounded-xl border border-zinc-800 p-3">
      <summary class="text-xs text-zinc-400 hover:text-zinc-200">More: edit, trim, schedule, scores</summary>
      <div class="mt-3 space-y-4">
      <div class="grid grid-cols-2 gap-2 text-xs sm:grid-cols-4">
        ${renderSubScore('Hook', s.hook_strength)}${renderSubScore('Flow', s.flow)}${renderSubScore('Value', s.value)}${renderSubScore('Shareable', s.shareability)}
        ${renderSubScore('Opening impact', s.opening_impact)}${renderSubScore('Context', s.context_completeness)}
        ${renderSubScore('Relevance', s.campaign_relevance)}${renderSubScore('Compliance (AI est.)', s.compliance)}
      </div>

      <p class="text-xs leading-relaxed text-zinc-400">${escapeHtml(clip.selection_explanation || clip.reasoning)}</p>

      <div class="rounded-xl border border-zinc-800 bg-zinc-900/60 p-3">
        <div class="mb-1 flex items-center justify-between text-xs"><span class="font-semibold text-zinc-200">Compliance: ${escapeHtml(complianceLabel)}</span>
          <span class="text-[10px] text-zinc-500">Advisory — approval is your decision</span></div>
        ${warnings.length ? `<ul class="space-y-0.5 text-[11px]">${warnings.map(w => `<li class="${SEVERITY_STYLE[w.severity] || ''}">• ${escapeHtml(w.message)}</li>`).join('')}</ul>` : '<p class="text-[11px] text-zinc-500">No automatic warnings.</p>'}
      </div>

      <details class="rounded-xl border border-zinc-800 bg-zinc-900/40 p-3">
        <summary class="text-xs font-semibold text-zinc-200">✎ Title, captions & notes</summary>
        <div class="mt-3 space-y-2">
          <div><label class="lbl">Title</label><input id="title-${idx}" class="inp" value="${escapeHtml(clip.title)}" /></div>
          <div><label class="lbl">Base social caption</label><textarea id="caption-${idx}" rows="2" class="inp">${escapeHtml(clip.social_caption)}</textarea></div>
          <div class="grid grid-cols-1 gap-2 md:grid-cols-3">${platforms.map(p => captionEditor(idx, p, captions[p])).join('') || '<p class="text-xs text-zinc-500">No platform captions yet.</p>'}</div>
          <div><label class="lbl">Internal notes</label><textarea id="notes-${idx}" rows="2" class="inp">${escapeHtml(clip.notes)}</textarea></div>
          <div class="flex gap-2"><button onclick="saveClipEdits(${idx})" class="btn-secondary">Save edits</button>
            <button onclick="regenerateCaptions(${idx})" class="btn-secondary">Regenerate platform captions</button></div>
        </div>
      </details>

      <details class="rounded-xl border border-zinc-800 bg-zinc-900/40 p-3">
        <summary class="text-xs font-semibold text-zinc-200">✂ Trim & re-render ${locked ? '<span class="text-zinc-500">(locked after scheduling)</span>' : ''}</summary>
        <div class="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-5">
          <div><label class="lbl">Start (s)</label><input id="start-${idx}" type="number" step="0.1" min="0" class="inp" value="${clip.start_seconds}" ${locked ? 'disabled' : ''}/></div>
          <div><label class="lbl">End (s)</label><input id="end-${idx}" type="number" step="0.1" min="0" class="inp" value="${clip.end_seconds}" ${locked ? 'disabled' : ''}/></div>
          <div><label class="lbl">Framing</label><select id="framing-${idx}" class="inp" ${locked ? 'disabled' : ''}><option value="crop" ${clip.framing === 'crop' ? 'selected' : ''}>Follow speaker</option><option value="blur" ${clip.framing === 'blur' ? 'selected' : ''}>Whole picture</option></select></div>
          <div><label class="lbl">Burned captions</label><select id="burn-${idx}" class="inp" ${locked ? 'disabled' : ''}><option value="true" ${clip.burn_captions ? 'selected' : ''}>On</option><option value="false" ${!clip.burn_captions ? 'selected' : ''}>Off</option></select></div>
          <div><label class="lbl">Music</label><select id="music-${idx}" class="inp" ${locked ? 'disabled' : ''}><option value="true" ${clip.music ? 'selected' : ''}>On</option><option value="false" ${!clip.music ? 'selected' : ''}>Off</option></select></div>
          <div class="col-span-2"><label class="lbl">Opening headline</label><input id="hook-${idx}" maxlength="70" class="inp" value="${escapeHtml((clip.edit || {}).hook_text || '')}" ${locked ? 'disabled' : ''}/></div>
          <div class="flex items-end"><button onclick="rerenderClip(${idx})" class="btn-secondary w-full" ${locked || rendering ? 'disabled' : ''}>Re-render</button></div>
        </div>
        <p class="mt-2 text-[11px] text-zinc-500">Source duration: ${(job.video_meta && job.video_meta.duration) || '?'}s. Re-rendering an approved clip sends it back to review.</p>
      </details>

      <div class="flex flex-wrap items-center gap-2 rounded-xl border border-zinc-800 bg-zinc-900/60 p-3">
        <input id="reviewNote-${idx}" class="inp flex-1 min-w-[180px]" placeholder="Review note (optional)" />
        <button onclick="approveClip(${idx})" class="btn-ok" ${canReview ? '' : 'disabled'}>Approve</button>
        <button onclick="rejectClip(${idx})" class="btn-danger" ${['generated', 'in_review', 'approved', 'failed'].includes(clip.status) ? '' : 'disabled'}>Reject</button>
      </div>

      <div class="rounded-xl border border-zinc-800 bg-zinc-900/60 p-4 space-y-3">
        <div class="flex items-center justify-between"><span class="text-xs font-semibold text-zinc-200">Publish via Buffer</span>
          <span class="text-[11px] text-zinc-500">${publishable ? 'Per-platform captions above are used' : 'Approve the clip to enable publishing'}</span></div>
        ${publishable ? publishPanelHtml(idx, clip) : ''}
      </div>
      </div>
      </details>
    </div>`;
}

const PLATFORM_NAMES = { youtube: 'YouTube', tiktok: 'TikTok', instagram: 'Instagram' };

function postButtonHtml(job, clip, idx) {
  if (['scheduled', 'published', 'submission_required', 'submitted', 'verified'].includes(clip.status)) return '';
  if (!bufferChannels.length) return '<p class="text-xs text-amber-300">Add your Buffer API key in Settings to post from here.</p>';
  const allowed = (job.campaign_snapshot && job.campaign_snapshot.allowed_platforms) || [];
  const names = [...new Set(bufferChannels.filter(c => c.supported && (!allowed.length || allowed.includes(c.platform))).map(c => PLATFORM_NAMES[c.platform]))];
  if (!names.length) return '<p class="text-xs text-amber-300">None of your Buffer channels can be used for this campaign.</p>';
  return `<button id="postBtn-${idx}" onclick="postClip(${idx})" class="btn-primary w-full !py-3 !text-sm" ${clip.render_status === 'ready' ? '' : 'disabled'}>Post to ${names.join(', ')}</button>`;
}

async function postClip(idx, acknowledge = false) {
  const btn = document.getElementById(`postBtn-${idx}`);
  const status = document.getElementById(`postStatus-${idx}`);
  btn.disabled = true;
  status.innerHTML = '<span class="text-zinc-400">Uploading and adding to your Buffer queue…</span>';
  try {
    const data = await api(`/api/jobs/${currentJobId}/clips/${idx}/post`, { method: 'POST', body: { acknowledge_warnings: acknowledge } });
    const failed = data.results.filter(r => !r.ok && !r.duplicate);
    await reloadJobCard(idx);
    document.getElementById(`postStatus-${idx}`).innerHTML = failed.map(r => `<div class="text-rose-400">✕ ${escapeHtml(r.channel_name || r.channel_id)}: ${escapeHtml(r.error)}</div>`).join('');
    if (!failed.length) toast('Added to your Buffer queue', 'ok');
    refreshBadges();
  } catch (err) {
    btn.disabled = false;
    status.innerHTML = '';
    if (err.body && err.body.confirmation_required === 'compliance_warnings') {
      openModal('Post despite serious warnings?', `<p class="text-amber-300">${escapeHtml(err.message)}</p>`,
        `<button onclick="closeModal()" class="btn-secondary">Cancel</button><button onclick="closeModal(); postClip(${idx}, true)" class="btn-danger">Post anyway</button>`);
      return;
    }
    status.innerHTML = `<span class="text-rose-400">${escapeHtml(err.message)}</span>`;
  }
}

function publishPanelHtml(idx, clip) {
  if (!bufferChannels.length) return '<p class="text-xs text-zinc-500">No Buffer channels loaded. Add your Buffer API key in Settings, then "Refresh Buffer Channels".</p>';
  const allowed = (currentJob.campaign_snapshot && currentJob.campaign_snapshot.allowed_platforms) || [];
  const pills = bufferChannels.map(ch => {
    const disabled = !ch.supported || (allowed.length && !allowed.includes(ch.platform));
    const why = !ch.supported ? ch.warnings[0] : (disabled ? 'Not allowed by this campaign' : ch.capabilities);
    return `<label title="${escapeHtml(why || '')}" class="inline-flex items-center gap-2 rounded-lg border border-zinc-700 bg-zinc-900 px-3 py-1.5 text-xs ${disabled ? 'opacity-40' : 'cursor-pointer hover:border-violet-500'}">
      <input type="checkbox" name="ch-${idx}" value="${escapeHtml(ch.id)}" class="accent-violet-500" ${disabled ? 'disabled' : ''}/>
      <span class="text-[10px] font-bold uppercase text-violet-400">${escapeHtml(ch.service || '')}</span>
      <span>${escapeHtml(ch.displayName || ch.name)}</span>${ch.warnings.length && ch.supported ? '<span class="text-amber-400">⚠</span>' : ''}</label>`;
  }).join('');
  return `<div class="flex flex-wrap gap-2">${pills}</div>
    <div class="flex flex-wrap items-center gap-3">
      <select id="mode-${idx}" onchange="document.getElementById('due-${idx}').classList.toggle('hidden', this.value !== 'customScheduled')" class="inp !w-auto">
        <option value="addToQueue">Add to Buffer queue</option><option value="customScheduled">Schedule date & time</option></select>
      <input id="due-${idx}" type="datetime-local" class="inp !w-auto hidden" />
      <input id="ytcat-${idx}" class="inp !w-20" value="22" title="YouTube category ID (22 = People & Blogs, 24 = Entertainment, 27 = Education)" />
      <button id="pubBtn-${idx}" onclick="publishClip(${idx})" class="btn-ok ml-auto">Send to Buffer</button>
    </div>
    <div id="pubStatus-${idx}" class="text-xs"></div>`;
}

/* ---------- actions ---------- */
function collectPlatformCaptions(idx) {
  const out = {};
  const caps = currentJob.clips[idx].platform_captions || {};
  for (const p of Object.keys(caps)) {
    if (p === 'youtube') {
      out.youtube = { title: document.getElementById(`yt-title-${idx}`).value, description: document.getElementById(`yt-desc-${idx}`).value,
        tags: document.getElementById(`yt-tags-${idx}`).value.split(/[\s,]+/).filter(Boolean) };
    } else {
      out[p] = { caption: document.getElementById(`${p}-cap-${idx}`).value, hashtags: document.getElementById(`${p}-tags-${idx}`).value.split(/[\s,]+/).filter(Boolean) };
    }
  }
  return out;
}

async function saveClipEdits(idx) {
  try {
    await api(`/api/jobs/${currentJobId}/clips/${idx}`, { method: 'PUT', body: {
      title: document.getElementById(`title-${idx}`).value,
      social_caption: document.getElementById(`caption-${idx}`).value,
      notes: document.getElementById(`notes-${idx}`).value,
      platform_captions: collectPlatformCaptions(idx),
    } });
    toast('Saved', 'ok');
    await reloadJobCard(idx);
  } catch (err) { toast(err.message, 'error'); }
}

async function regenerateCaptions(idx) {
  if (!confirm('Replace the platform captions with freshly generated ones (including campaign hashtags/text)?')) return;
  try { await api(`/api/jobs/${currentJobId}/clips/${idx}/regenerate-captions`, { method: 'POST' }); await reloadJobCard(idx); }
  catch (err) { toast(err.message, 'error'); }
}

async function approveClip(idx, acknowledge = false) {
  try {
    await api(`/api/jobs/${currentJobId}/clips/${idx}/approve`, { method: 'POST',
      body: { note: document.getElementById(`reviewNote-${idx}`).value, acknowledge_warnings: acknowledge } });
    toast('Clip approved', 'ok');
    await reloadJobCard(idx);
  } catch (err) {
    if (err.body && err.body.confirmation_required === 'compliance_warnings') {
      openModal('Approve despite serious warnings?', `<p class="text-amber-300">${escapeHtml(err.message)}</p>
        <p class="mt-3 text-xs text-zinc-400">Approving records that you reviewed these warnings yourself.</p>`,
        `<button onclick="closeModal()" class="btn-secondary">Cancel</button><button onclick="closeModal(); approveClip(${idx}, true)" class="btn-danger">Approve anyway</button>`);
      return;
    }
    toast(err.message, 'error');
  }
}

async function rejectClip(idx) {
  const note = document.getElementById(`reviewNote-${idx}`).value.trim();
  try { await api(`/api/jobs/${currentJobId}/clips/${idx}/reject`, { method: 'POST', body: { note } }); await reloadJobCard(idx); }
  catch (err) { toast(err.message, 'error'); }
}

async function rerenderClip(idx) {
  try {
    await api(`/api/jobs/${currentJobId}/clips/${idx}/rerender`, { method: 'POST', body: {
      start_seconds: Number(document.getElementById(`start-${idx}`).value),
      end_seconds: Number(document.getElementById(`end-${idx}`).value),
      framing: document.getElementById(`framing-${idx}`).value,
      burn_captions: document.getElementById(`burn-${idx}`).value === 'true',
      music: document.getElementById(`music-${idx}`).value === 'true',
      hook_text: document.getElementById(`hook-${idx}`).value,
    } });
    await reloadJobCard(idx);
    watchRerender(idx);
  } catch (err) { toast(err.message, 'error'); }
}

function watchRerender(idx) {
  if (rerenderWatchers[idx]) return;
  const jobId = currentJobId;
  rerenderWatchers[idx] = setInterval(async () => {
    const job = await api(`/api/jobs/${jobId}`).catch(() => null);
    if (!job || jobId !== currentJobId) { clearInterval(rerenderWatchers[idx]); delete rerenderWatchers[idx]; return; }
    if (job.clips[idx].render_status !== 'rendering') {
      clearInterval(rerenderWatchers[idx]); delete rerenderWatchers[idx];
      currentJob = job; refreshCard(idx);
      toast(job.clips[idx].render_status === 'ready' ? 'Re-render finished — review the clip again' : 'Re-render failed', job.clips[idx].render_status === 'ready' ? 'ok' : 'error');
    }
  }, 2000);
}

async function publishClip(idx) {
  const checked = [...document.querySelectorAll(`input[name="ch-${idx}"]:checked`)].map(el => el.value);
  const statusEl = document.getElementById(`pubStatus-${idx}`);
  if (!checked.length) { statusEl.innerHTML = '<span class="text-amber-400">Select at least one channel.</span>'; return; }
  const mode = document.getElementById(`mode-${idx}`).value;
  let dueAt = null;
  if (mode === 'customScheduled') {
    dueAt = toIsoFromLocal(document.getElementById(`due-${idx}`).value);
    if (!dueAt) { statusEl.innerHTML = '<span class="text-amber-400">Pick a date and time.</span>'; return; }
  }
  const btn = document.getElementById(`pubBtn-${idx}`);
  btn.disabled = true;
  statusEl.innerHTML = '<span class="text-zinc-400">Uploading clip & sending to Buffer…</span>';
  try {
    const cat = document.getElementById(`ytcat-${idx}`).value.trim() || '22';
    const data = await api(`/api/jobs/${currentJobId}/clips/${idx}/publish`, { method: 'POST',
      body: { targets: checked.map(id => ({ channel_id: id, youtube_category_id: cat })), mode, due_at: dueAt } });
    statusEl.innerHTML = data.results.map(r => r.ok
      ? `<div class="text-emerald-400">✓ ${escapeHtml(r.platform)} (${escapeHtml(r.channel_name)}): ${escapeHtml(r.publication.status)} — not published until confirmed</div>`
      : `<div class="${r.duplicate ? 'text-amber-400' : 'text-rose-400'}">✕ ${escapeHtml(r.channel_name || r.channel_id)}: ${escapeHtml(r.error)}</div>`).join('');
    currentJob = await api(`/api/jobs/${currentJobId}`);
    loadPublications(idx);
    refreshBadges();
  } catch (err) {
    statusEl.innerHTML = `<span class="text-rose-400">${escapeHtml(err.message)}</span>`;
  } finally { btn.disabled = false; }
}

/* ---------- publications ---------- */
async function loadPublications(idx) {
  const el = document.getElementById(`pubList-${idx}`);
  if (!el) return;
  const data = await api(`/api/publishing?job_id=${currentJobId}&clip_index=${idx}`).catch(() => ({ publications: [] }));
  autoCheckPublications(data.publications, idx);
  el.innerHTML = data.publications.map(p => `
    <div class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-zinc-800 bg-zinc-950/60 px-3 py-2 text-xs">
      <div class="space-y-0.5">
        <div><span class="pill ${PUB_STATUS_STYLE[p.status] || ''}">${escapeHtml(p.status)}</span>
          <span class="ml-1 font-semibold uppercase text-violet-300">${escapeHtml(p.platform)}</span> · ${escapeHtml(p.channel_name || p.channel_id)}</div>
        <div class="text-[11px] text-zinc-500">${p.scheduled_at ? 'Scheduled ' + fmtTime(p.scheduled_at) + ' · ' : ''}${p.buffer_post_id ? 'Buffer ' + escapeHtml(p.buffer_post_id) : ''}
          ${p.published_at ? ` · Published ${fmtTime(p.published_at)} (${escapeHtml(p.published_source)})` : ''}
          ${p.published_url ? ` · <a class="text-violet-400 hover:underline" href="${escapeHtml(p.published_url)}" target="_blank" rel="noopener">view post</a>` : ''}</div>
        ${p.error ? `<div class="text-[11px] text-rose-400">${escapeHtml(p.error)}</div>` : ''}
      </div>
      <div class="flex gap-1">
        ${['queued', 'scheduled', 'unknown'].includes(p.status) ? `
          <button onclick="refreshPublication('${p.id}', ${idx})" class="btn-secondary">Check Buffer</button>
          <button onclick="openConfirmPublished('${p.id}', ${idx}, '${p.platform}')" class="btn-ok">Confirm published</button>
          <button onclick="markPublicationFailed('${p.id}', ${idx})" class="btn-danger">Mark failed</button>` : ''}
      </div>
    </div>`).join('');
}

const autoChecked = new Set();

/* Once a queued post's time has passed, ask Buffer by ourselves whether it went live. */
function autoCheckPublications(publications, idx) {
  const due = publications.filter(p => ['queued', 'scheduled'].includes(p.status) && p.scheduled_at && new Date(p.scheduled_at) < new Date() && !autoChecked.has(p.id));
  due.forEach(p => { autoChecked.add(p.id); refreshPublication(p.id, idx); });
}

async function refreshPublication(id, idx) {
  try {
    const r = await api(`/api/publishing/${id}/refresh`, { method: 'POST' });
    const msg = { published: 'Buffer confirms it was sent — submission task created', unavailable: `Buffer unavailable: ${r.sync_error || ''}. Use "Confirm published" instead.` }[r.sync]
      || `Buffer status: ${r.sync}. Still not published.`;
    toast(msg, r.sync === 'published' ? 'ok' : (r.sync === 'unavailable' ? 'warn' : 'info'));
    await reloadJobCard(idx);
    refreshBadges();
  } catch (err) { toast(err.message, 'error'); }
}

function openConfirmPublished(id, idx, platform) {
  openModal('Confirm the post is live', `
    <p class="text-xs text-zinc-400">Open the post on ${escapeHtml(platform)} and copy its public URL and the time it actually went live.
    The submission deadline is counted from this time — not from the scheduled time.</p>
    <div class="mt-3 space-y-3">
      <div><label class="lbl">Public post URL</label><input id="cpUrl" class="inp" placeholder="https://..." /></div>
      <div><label class="lbl">Actual publication time (your local time)</label><input id="cpAt" type="datetime-local" class="inp" value="${nowLocalInput()}" /></div>
    </div>`,
    `<button onclick="closeModal()" class="btn-secondary">Cancel</button><button onclick="confirmPublished('${id}', ${idx})" class="btn-ok">Confirm</button>`);
}

async function confirmPublished(id, idx) {
  try {
    const r = await api(`/api/publishing/${id}/confirm-published`, { method: 'POST', body: {
      published_url: document.getElementById('cpUrl').value.trim(), published_at: toIsoFromLocal(document.getElementById('cpAt').value) } });
    closeModal();
    toast(r.submission ? `Published. Submit by ${fmtTime(r.submission.deadline_at)}` : 'Marked as published', 'ok');
    await reloadJobCard(idx);
    refreshBadges();
  } catch (err) { toast(err.message, 'error'); }
}

async function markPublicationFailed(id, idx) {
  const reason = prompt('Why did this post fail? (e.g. Buffer error message)');
  if (reason === null) return;
  try { await api(`/api/publishing/${id}/mark-failed`, { method: 'POST', body: { reason } }); loadPublications(idx); }
  catch (err) { toast(err.message, 'error'); }
}
