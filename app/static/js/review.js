/* Clip review: status, scores, compliance, editing, re-render, captions, approval, publishing. */
let bufferChannels = [];
let clipFilter = 'all';
const rerenderWatchers = {};

const CLIP_STATUS = {  // label and pill style; new clips need no label
  generated: null, in_review: null, approved: ['Approved', ''], scheduled: ['Sent to Buffer', 'pill-on'], published: ['Live', 'pill-on'],
  submission_required: ['Submit it now', 'pill-warn'], submitted: ['Submitted', 'pill-on'], verified: ['Accepted by campaign', 'pill-on'],
  rejected: ['Rejected', 'pill-bad'], failed: ['Failed', 'pill-bad'],
};
const PUB_STATUS_STYLE = { published: 'pill-on', failed: 'pill-bad', unknown: 'pill-warn' };
const SEVERITY_STYLE = { high: 'bad', medium: '', low: 'muted', info: 'muted' };
const REVIEWABLE = ['generated', 'in_review', 'rejected'];
const PUBLISHABLE = ['approved', 'scheduled', 'published', 'submission_required', 'submitted', 'verified'];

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

function renderSubScore(label, val) {
  if (val === null || val === undefined) return '';
  return `<div class="meter"><span class="between"><span>${label}</span><b class="num">${val}</b></span><div><div style="width:${Number(val)}%"></div></div></div>`;
}

function renderResults(job) {
  currentJob = job;
  document.getElementById('resultsSection').classList.remove('hidden');
  document.getElementById('videoSummary').textContent = job.video_summary || '';
  const cBadge = document.getElementById('jobCampaignBadge');
  const snap = job.campaign_snapshot;
  cBadge.classList.toggle('hidden', !snap);
  if (snap) { cBadge.className = 'pill pill-on'; cBadge.textContent = snap.name; }
  const sBadge = document.getElementById('jobSourceBadge');
  const sc = job.source_check;
  const showSrc = sc && sc.status !== 'no_campaign';
  sBadge.classList.toggle('hidden', !showSrc);
  if (showSrc) {
    sBadge.className = `pill ${sc.approved ? PERMISSION_STYLE.authorized : PERMISSION_STYLE.unverified}`;
    sBadge.textContent = sc.approved ? 'Video approved by campaign' : `Video ${sc.status.replace('_', ' ')}`;
    sBadge.title = sc.message;
  }
  const sourceNotice = document.getElementById('sourceNotice');  // once for the video, instead of on every clip
  sourceNotice.classList.toggle('hidden', !showSrc || sc.approved);
  if (showSrc) {
    sourceNotice.innerHTML = `${sc.status === 'not_listed' ? 'This video is not on the approved list of this campaign, so its clips may be rejected. Check the campaign rules.' : escapeHtml(sc.message)}
      <button class="linkish" onclick="openCampaignEditor('${escapeHtml(job.campaign_id)}')">Edit campaign</button>`;
  }
  const notice = document.getElementById('analysisNotice');
  notice.classList.toggle('hidden', !job.analysis_notice);
  notice.textContent = job.analysis_notice || '';
  // Clips that are approved or posted are never replaced.
  const replaceable = job.clips.every(c => ['generated', 'in_review', 'rejected'].includes(c.status) && !c.published_posts.length);
  document.getElementById('askGemini').classList.toggle('hidden', !(job.status === 'completed' && job.use_built_in_rules && replaceable));
  const skipped = job.analysis_warnings || [];
  document.getElementById('skippedBox').classList.toggle('hidden', !skipped.length);
  document.getElementById('skippedTitle').textContent = `${skipped.length} weaker moment${skipped.length === 1 ? ' was' : 's were'} left out`;
  document.getElementById('skippedList').innerHTML = skipped.map(x => `<li>${escapeHtml(x)}</li>`).join('');

  // Filtering only helps when the clips are in different states.
  const groups = new Set((job.clips || []).map(c => (PUBLISHABLE.includes(c.status) ? 'approved' : ['rejected', 'failed'].includes(c.status) ? 'rejected' : 'new')));
  document.getElementById('clipFilter').classList.toggle('hidden', groups.size < 2 && clipFilter === 'all');

  const grid = document.getElementById('clipsGrid');
  grid.innerHTML = '';
  (job.clips || []).forEach((clip, idx) => {
    if (!clipVisible(clip)) return;
    const card = document.createElement('div');
    card.id = `clip-card-${idx}`;
    card.className = 'clip';
    card.innerHTML = clipCardHtml(job, clip, idx);
    grid.appendChild(card);
    loadPublications(idx);
    if (clip.render_status === 'rendering') watchRerender(idx);
  });
  if (!grid.children.length) grid.innerHTML = '<p>No clips here.</p>';
}

function refreshCard(idx) {
  const card = document.getElementById(`clip-card-${idx}`);
  if (!card || !currentJob) return;
  const open = [...card.querySelectorAll('details')].map(d => d.open);  // keep what was unfolded
  card.innerHTML = clipCardHtml(currentJob, currentJob.clips[idx], idx);
  card.querySelectorAll('details').forEach((d, i) => { d.open = Boolean(open[i]); });
  loadPublications(idx);
}

async function reloadJobCard(idx) {
  currentJob = await api(`/api/jobs/${currentJobId}`);
  refreshCard(idx);
  loadJobHistory();
}

function captionEditor(idx, platform, cfg) {
  const name = `<h4 class="strong">${PLATFORM_NAMES[platform] || escapeHtml(platform)}</h4>`;
  const tags = value => escapeHtml((value || []).join(' '));
  if (platform === 'youtube') {
    return `<div class="stack">${name}
      <label class="lbl">Title<input id="yt-title-${idx}" maxlength="100" class="inp" value="${escapeHtml(cfg.title || '')}" /></label>
      <label class="lbl">Description<textarea id="yt-desc-${idx}" rows="3" class="inp">${escapeHtml(cfg.description || '')}</textarea></label>
      <label class="lbl">Tags<input id="yt-tags-${idx}" class="inp" value="${tags(cfg.tags)}" /></label></div>`;
  }
  return `<div class="stack">${name}
    <label class="lbl">Caption<textarea id="${platform}-cap-${idx}" rows="3" class="inp">${escapeHtml(cfg.caption || '')}</textarea></label>
    <label class="lbl">Hashtags<input id="${platform}-tags-${idx}" class="inp" value="${tags(cfg.hashtags)}" /></label></div>`;
}

function onOff(id, label, on, disabled) {
  return `<label class="lbl">${label}<select id="${id}" class="inp" ${disabled}><option value="true" ${on ? 'selected' : ''}>On</option><option value="false" ${on ? '' : 'selected'}>Off</option></select></label>`;
}

function clipCardHtml(job, clip, idx) {
  const s = clip.scores || {};
  const captions = clip.platform_captions || {};
  const warnings = clip.compliance_warnings || [];
  const serious = warnings.filter(w => w.severity === 'high' && w.code !== 'source_not_authorized');  // that one is shown above the clips
  const rendering = clip.render_status === 'rendering';
  const locked = !['generated', 'in_review', 'approved', 'rejected', 'failed'].includes(clip.status);
  const off = locked ? 'disabled' : '';
  const canReview = REVIEWABLE.includes(clip.status) && clip.render_status === 'ready';
  const publishable = PUBLISHABLE.includes(clip.status) && clip.render_status === 'ready';
  const status = CLIP_STATUS[clip.status];
  const fit = clip.campaign_suitability_score;

  return `
    <div class="clip-media">
      ${rendering ? '<div class="clip-busy display">Making it again</div>' : ''}
      <video controls playsinline preload="none" poster="${escapeHtml(clip.thumbnail_url)}" src="${escapeHtml(clip.video_url)}"></video>
    </div>
    <div class="clip-main">
      <div class="clip-head">
        <span class="score display num" title="How likely people are to keep watching, out of 100">${clip.virality_score}</span>
        <h3 class="clip-title">${escapeHtml(clip.title)}</h3>
      </div>
      ${idx === 0 || status || (fit !== null && fit !== undefined) ? `<div class="row">
        ${idx === 0 ? '<span class="pill">Best pick</span>' : ''}${status ? `<span class="pill ${status[1]}">${status[0]}</span>` : ''}
        ${fit !== null && fit !== undefined ? `<span class="pill">Fits campaign ${fit}</span>` : ''}</div>` : ''}
      <p class="clip-caption prewrap small">${escapeHtml(clip.social_caption)}</p>
      ${clip.render_status === 'failed' ? `<p class="note note-bad small">This clip could not be made: ${escapeHtml(clip.render_error || '')}</p>` : ''}
      ${serious.map(w => `<p class="note note-bad small">${escapeHtml(w.message)}</p>`).join('')}
      <div class="clip-post">
        ${postButtonHtml(job, clip, idx)}
        <div id="postStatus-${idx}" class="small"></div>
        <div id="pubList-${idx}" class="stack small"></div>
      </div>

      <details class="more" ontoggle="if (this.open) this.closest('.clip').scrollIntoView({ block: 'start' })">
        <summary>Edit and details</summary>
        <div>
          <details class="fold"><summary>Title and captions</summary>
            <div class="stack">
              <label class="lbl">Title<input id="title-${idx}" class="inp" value="${escapeHtml(clip.title)}" /></label>
              <label class="lbl">Caption<textarea id="caption-${idx}" rows="3" class="inp">${escapeHtml(clip.social_caption)}</textarea></label>
              <div class="thirds">${Object.keys(captions).map(p => captionEditor(idx, p, captions[p])).join('')}</div>
              <label class="lbl">Notes for yourself<textarea id="notes-${idx}" rows="2" class="inp">${escapeHtml(clip.notes)}</textarea></label>
              <div class="row"><button onclick="saveClipEdits(${idx})" class="btn-ok">Save</button>
                <button onclick="regenerateCaptions(${idx})" class="btn-secondary">Write new platform captions</button></div>
            </div>
          </details>

          <details class="fold"><summary>Trim, headline, picture, music</summary>
            <div class="stack">
              ${locked ? '<p><span class="warn">This clip is already in the queue, so it can no longer be changed.</span></p>' : ''}
              <label class="lbl">Opening headline<input id="hook-${idx}" maxlength="70" class="inp" value="${escapeHtml((clip.edit || {}).hook_text || '')}" ${off}/></label>
              <div class="fields">
                <label class="lbl">Start (seconds)<input id="start-${idx}" type="number" step="0.1" min="0" class="inp" value="${clip.start_seconds}" ${off}/></label>
                <label class="lbl">End (seconds)<input id="end-${idx}" type="number" step="0.1" min="0" class="inp" value="${clip.end_seconds}" ${off}/></label>
                <label class="lbl">Picture<select id="framing-${idx}" class="inp" ${off}><option value="crop" ${clip.framing === 'crop' ? 'selected' : ''}>Follow the person</option><option value="blur" ${clip.framing === 'blur' ? 'selected' : ''}>Show everything</option></select></label>
                ${onOff(`burn-${idx}`, 'Captions', clip.burn_captions, off)}
                ${onOff(`music-${idx}`, 'Music', clip.music, off)}
              </div>
              <div><button onclick="rerenderClip(${idx})" class="btn-ok" ${locked || rendering ? 'disabled' : ''}>Make it again</button></div>
            </div>
          </details>

          <details class="fold"><summary>Choose channels or a time</summary>
            <div class="stack">${publishable ? publishPanelHtml(idx, clip) : '<p>Approve the clip below first. The Post button does both in one go.</p>'}</div>
          </details>

          <details class="fold"><summary>Approve or reject without posting</summary>
            <div class="row">
              <input id="reviewNote-${idx}" class="inp grow" aria-label="Note" placeholder="Note (optional)" />
              <button onclick="approveClip(${idx})" class="btn-ok" ${canReview ? '' : 'disabled'}>Approve</button>
              <button onclick="rejectClip(${idx})" class="btn-danger" ${['generated', 'in_review', 'approved', 'failed'].includes(clip.status) ? '' : 'disabled'}>Reject</button>
            </div>
          </details>

          <details class="fold"><summary>Why this clip</summary>
            <div class="stack">
              <p>${escapeHtml(clip.reasoning)}</p>
              <div class="meters">
                ${renderSubScore('Hook', s.hook_strength)}${renderSubScore('Flow', s.flow)}${renderSubScore('Value', s.value)}${renderSubScore('Shareable', s.shareability)}
                ${renderSubScore('Opening', s.opening_impact)}${renderSubScore('Makes sense alone', s.context_completeness)}
                ${renderSubScore('Fits the topic', s.campaign_relevance)}${renderSubScore('Follows the rules', s.compliance)}
              </div>
              ${warnings.length ? `<ul class="small">${warnings.map(w => `<li class="${SEVERITY_STYLE[w.severity] || ''}">${escapeHtml(w.message)}</li>`).join('')}</ul>` : ''}
              <p class="small muted num">From ${fmtClock(clip.start_seconds)} to ${fmtClock(clip.end_seconds)} in the original, ${Math.round(clip.duration)} seconds long.</p>
              <div><a href="${escapeHtml(clip.video_url)}" download="${escapeHtml(clip.filename)}" class="btn-secondary">Download the clip</a></div>
            </div>
          </details>
        </div>
      </details>
    </div>`;
}

const PLATFORM_NAMES = { youtube: 'YouTube', tiktok: 'TikTok', instagram: 'Instagram' };

function postChannels(job) {  // where the Post button sends a clip
  const allowed = (job.campaign_snapshot && job.campaign_snapshot.allowed_platforms) || [];
  return bufferChannels.filter(c => c.supported && (!allowed.length || allowed.includes(c.platform)));
}

const SENT = ['scheduled', 'published', 'submission_required', 'submitted', 'verified'];

function postButtonHtml(job, clip, idx) {
  if (SENT.includes(clip.status)) return `<div id="postMore-${idx}" class="clip-buttons"></div>`;  // see offerOtherChannels
  if (!bufferChannels.length) return '<p class="small"><button class="linkish" onclick="openSettings()">Connect Buffer</button> to post from here.</p>';
  const channels = postChannels(job);
  if (!channels.length) return '<p class="small"><span class="warn">None of your Buffer channels can be used for this campaign.</span></p>';
  return postButtons(idx, channels, clip.render_status === 'ready');
}

function postButtons(idx, channels, ready) {
  const off = ready ? '' : 'disabled';
  return `<button id="postBtn-${idx}" onclick="choosePost(${idx}, false)" class="btn-primary btn-big" ${off}>Post</button>
    <button id="postNowBtn-${idx}" onclick="choosePost(${idx}, true)" class="btn-secondary btn-big" ${off}>Post immediately</button>
    <p class="small muted">To ${[...new Set(channels.map(c => PLATFORM_NAMES[c.platform]))].join(', ')}</p>`;
}

/* A clip that went to some channels can still go to the others. */
const channelsInUse = {};  // job and clip -> channels that already have it

function offerOtherChannels(idx, publications) {
  channelsInUse[`${currentJobId}-${idx}`] = publications.filter(p => p.status !== 'failed').map(p => p.channel_id);
  const el = document.getElementById(`postMore-${idx}`);
  const left = openChannels(idx);
  if (el) el.innerHTML = left.length ? postButtons(idx, left, currentJob.clips[idx].render_status === 'ready') : '';
}

function openChannels(idx) {
  return postChannels(currentJob).filter(c => !(channelsInUse[`${currentJobId}-${idx}`] || []).includes(c.id));
}

/* Nothing is sent until these dialogs are confirmed; Cancel has the focus. */
function choosePost(idx, immediately) {
  const boxes = openChannels(idx).map(c => `<label class="check"><input type="checkbox" name="postTo" value="${escapeHtml(c.id)}" checked onchange="countPostChannels(${immediately})" />
      <span>${PLATFORM_NAMES[c.platform]}: ${escapeHtml(c.displayName || c.name)}</span></label>`).join('');
  openModal(immediately ? 'Post this clip immediately?' : 'Post this clip?', `<div class="stack">
      <p class="strong">${escapeHtml(currentJob.clips[idx].title)}</p>
      <div class="stack" style="gap: 8px" role="group" aria-label="Channels">${boxes}</div>
      <p class="${immediately ? '' : 'muted'}">${immediately ? '<b>It goes live right away</b>, and it can no longer be stopped in Buffer.'
    : 'It goes into your Buffer queue and will be published at the next free time on each account, without asking again.'}</p></div>`,
  '<button onclick="closeModal()" class="btn-secondary">Cancel</button><button id="postChosen" class="btn-primary"></button>');
  document.getElementById('postChosen').onclick = () => { const ids = chosenChannels(); closeModal(); postClip(idx, immediately, ids); };
  countPostChannels(immediately);
}

function chosenChannels() {
  return [...document.querySelectorAll('input[name="postTo"]:checked')].map(el => el.value);
}

function countPostChannels(immediately) {
  const n = chosenChannels().length, btn = document.getElementById('postChosen');
  btn.disabled = !n;
  btn.textContent = n ? `Post to ${n} account${n === 1 ? '' : 's'}${immediately ? ' now' : ''}` : 'Choose a channel';
}

function confirmPost(idx, channels, send, dueAt) {
  openModal('Post this clip?', `<div class="stack">
      <p class="strong">${escapeHtml(currentJob.clips[idx].title)}</p>
      <ul class="stack" style="gap: 4px">${channels.map(c => `<li>${PLATFORM_NAMES[c.platform]}: ${escapeHtml(c.displayName || c.name)}</li>`).join('')}</ul>
      <p class="muted">${dueAt ? `It will be published on ${fmtTime(dueAt)}` : 'It goes into your Buffer queue and will be published at the next free time on each account'}, without asking again.</p></div>`,
    `<button onclick="closeModal()" class="btn-secondary">Cancel</button><button onclick="closeModal(); ${send}" class="btn-primary">Post to ${channels.length} account${channels.length === 1 ? '' : 's'}</button>`);
}

async function postClip(idx, immediately, channelIds, acknowledge = false) {
  const buttons = ['postBtn', 'postNowBtn'].map(id => document.getElementById(`${id}-${idx}`));
  const status = document.getElementById(`postStatus-${idx}`);
  buttons.forEach(b => { b.disabled = true; });
  status.innerHTML = `<b>${immediately ? 'Uploading and posting' : 'Uploading and adding to your Buffer queue'}</b>`;
  try {
    const data = await api(`/api/jobs/${currentJobId}/clips/${idx}/post`, { method: 'POST',
      body: { acknowledge_warnings: acknowledge, immediately, channel_ids: channelIds } });
    const failed = data.results.filter(r => !r.ok && !r.duplicate);
    await reloadJobCard(idx);
    document.getElementById(`postStatus-${idx}`).innerHTML = failed.map(r => `<div class="bad">${escapeHtml(r.channel_name || r.channel_id)}: ${escapeHtml(r.error)}</div>`).join('');
    if (!failed.length) toast(immediately ? 'Buffer is publishing it now' : 'Added to your Buffer queue', 'ok');
    refreshBadges();
  } catch (err) {
    buttons.forEach(b => { b.disabled = false; });
    status.innerHTML = '';
    if (err.body && err.body.confirmation_required === 'compliance_warnings') {
      openModal('Post despite serious warnings?', `<p>${escapeHtml(err.message)}</p>`,
        '<button onclick="closeModal()" class="btn-secondary">Cancel</button><button id="postAnyway" class="btn-danger">Post anyway</button>');
      document.getElementById('postAnyway').onclick = () => { closeModal(); postClip(idx, immediately, channelIds, true); };
      return;
    }
    status.innerHTML = `<span class="bad">${escapeHtml(err.message)}</span>`;
  }
}

function publishPanelHtml(idx, clip) {
  if (!bufferChannels.length) return '<p>No Buffer channels found. Add your Buffer key in Settings.</p>';
  const allowed = (currentJob.campaign_snapshot && currentJob.campaign_snapshot.allowed_platforms) || [];
  const pills = bufferChannels.map(ch => {
    const disabled = !ch.supported || (allowed.length && !allowed.includes(ch.platform));
    const why = !ch.supported ? ch.warnings[0] : (disabled ? 'Not allowed by this campaign' : ch.capabilities);
    return `<label title="${escapeHtml(why || '')}" class="check">
      <input type="checkbox" name="ch-${idx}" value="${escapeHtml(ch.id)}" ${disabled ? 'disabled' : ''}/>
      <span class="${disabled ? 'muted' : ''}">${escapeHtml(PLATFORM_NAMES[ch.platform] || ch.service || '')}: ${escapeHtml(ch.displayName || ch.name)}${disabled ? ` (${escapeHtml(why || 'not available')})` : ''}</span></label>`;
  }).join('');
  return `<div class="row" style="gap: 10px 20px">${pills}<button class="linkish" onclick="loadBufferChannels(true)">Refresh channels</button></div>
    <div class="fields">
      <label class="lbl">When<select id="mode-${idx}" onchange="document.getElementById('dueBox-${idx}').classList.toggle('hidden', this.value !== 'customScheduled')" class="inp">
        <option value="addToQueue">Next free slot in Buffer</option><option value="customScheduled">Pick a date and time</option></select></label>
      <label id="dueBox-${idx}" class="lbl hidden">Date and time<input id="due-${idx}" type="datetime-local" class="inp" /></label>
      <label class="lbl">YouTube category<select id="ytcat-${idx}" class="inp"><option value="22">People and blogs</option><option value="24">Entertainment</option><option value="27">Education</option><option value="17">Sport</option><option value="28">Science and technology</option><option value="23">Comedy</option></select></label>
    </div>
    <div><button id="pubBtn-${idx}" onclick="publishClip(${idx})" class="btn-ok">Send to Buffer</button></div>
    <div id="pubStatus-${idx}" class="small"></div>`;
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
      openModal('Approve despite serious warnings?', `<p class="strong">${escapeHtml(err.message)}</p>
        <p style="margin-top: 12px">Approving records that you checked these warnings yourself.</p>`,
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
      toast(job.clips[idx].render_status === 'ready' ? 'The new version is ready' : 'The clip could not be made again', job.clips[idx].render_status === 'ready' ? 'ok' : 'error');
    }
  }, 2000);
}

async function publishClip(idx, confirmed = false) {
  const checked = [...document.querySelectorAll(`input[name="ch-${idx}"]:checked`)].map(el => el.value);
  const statusEl = document.getElementById(`pubStatus-${idx}`);
  if (!checked.length) { statusEl.innerHTML = '<span class="warn">Select at least one channel.</span>'; return; }
  const mode = document.getElementById(`mode-${idx}`).value;
  let dueAt = null;
  if (mode === 'customScheduled') {
    dueAt = toIsoFromLocal(document.getElementById(`due-${idx}`).value);
    if (!dueAt) { statusEl.innerHTML = '<span class="warn">Pick a date and time.</span>'; return; }
  }
  if (!confirmed) {
    confirmPost(idx, bufferChannels.filter(c => checked.includes(c.id)), `publishClip(${idx}, true)`, dueAt);
    return;
  }
  const btn = document.getElementById(`pubBtn-${idx}`);
  btn.disabled = true;
  statusEl.innerHTML = '<b>Uploading and sending to Buffer</b>';
  try {
    const cat = document.getElementById(`ytcat-${idx}`).value.trim() || '22';
    const data = await api(`/api/jobs/${currentJobId}/clips/${idx}/publish`, { method: 'POST',
      body: { targets: checked.map(id => ({ channel_id: id, youtube_category_id: cat })), mode, due_at: dueAt } });
    statusEl.innerHTML = data.results.map(r => r.ok
      ? `<div>${escapeHtml(PLATFORM_NAMES[r.platform] || r.platform)} (${escapeHtml(r.channel_name)}): ${escapeHtml(r.publication.status)}</div>`
      : `<div class="${r.duplicate ? '' : 'bad'}">${escapeHtml(r.channel_name || r.channel_id)}: ${escapeHtml(r.error)}</div>`).join('');
    currentJob = await api(`/api/jobs/${currentJobId}`);
    loadPublications(idx);
    refreshBadges();
  } catch (err) {
    statusEl.innerHTML = `<span class="bad">${escapeHtml(err.message)}</span>`;
  } finally { btn.disabled = false; }
}

/* ---------- publications ---------- */
async function loadPublications(idx) {
  const el = document.getElementById(`pubList-${idx}`);
  if (!el) return;
  const jobId = currentJobId;
  const data = await api(`/api/publishing?job_id=${jobId}&clip_index=${idx}`).catch(() => null);
  if (!data || jobId !== currentJobId) return;
  autoCheckPublications(data.publications, idx);
  offerOtherChannels(idx, data.publications);
  el.innerHTML = data.publications.map(p => `
    <div class="pub">
      <div class="between"><b>${escapeHtml(PLATFORM_NAMES[p.platform] || p.platform)}</b>${p.buffer_status === 'deleted' ? '<span class="pill">Deleted in Buffer</span>' : `<span class="pill ${PUB_STATUS_STYLE[p.status] || ''}">${p.mode === 'shareNow' && p.status === 'queued' ? 'publishing now' : escapeHtml(p.status)}</span>`}</div>
      ${p.mode !== 'shareNow' && p.scheduled_at && !p.published_at && p.status !== 'failed' ? `<div class="muted">Planned for ${fmtTime(p.scheduled_at)}</div>` : ''}
      ${p.published_at ? `<div class="muted">Live since ${fmtTime(p.published_at)}</div>` : ''}
      ${p.published_url ? `<div><a href="${escapeHtml(p.published_url)}" target="_blank" rel="noopener">See the post</a></div>` : ''}
      ${p.error ? `<div class="bad">${escapeHtml(p.error)}</div>` : ''}
      ${['queued', 'scheduled', 'unknown'].includes(p.status) ? `<div class="row" style="gap: 4px 14px">
        <button onclick="refreshPublication('${p.id}', ${idx})" class="linkish">Check Buffer</button>
        <button onclick="openConfirmPublished('${p.id}', ${idx}, '${p.platform}')" class="linkish">It is live</button>
        <button onclick="markPublicationFailed('${p.id}', ${idx})" class="linkish">It failed</button></div>` : ''}
    </div>`).join('') + (data.publications.some(p => ['queued', 'scheduled', 'unknown'].includes(p.status))
    ? `<div><button onclick="deletedInBuffer(${idx}, this)" class="btn-secondary">I deleted it in Buffer</button></div>` : '');
}

/* The server checks with Buffer first, so a post that is still there cannot be sent twice. */
async function deletedInBuffer(idx, btn) {
  btn.disabled = true;
  const names = list => list.map(p => PLATFORM_NAMES[p] || p).join(', ');
  try {
    const r = await api(`/api/jobs/${currentJobId}/clips/${idx}/deleted-in-buffer`, { method: 'POST' });
    if (r.still_in_buffer.length) toast(`Still in Buffer: ${names(r.still_in_buffer)}. Delete it there first.`, 'warn');
    else toast('Removed. You can post this clip again', 'ok');
    await reloadJobCard(idx);
  } catch (err) { btn.disabled = false; toast(err.message, 'error'); }
}

const autoChecked = new Set();

/* Once a queued post's time has passed, ask Buffer by ourselves whether it went live. */
function autoCheckPublications(publications, idx) {
  const due = publications.filter(p => ['queued', 'scheduled'].includes(p.status) && p.scheduled_at && new Date(p.scheduled_at) < new Date() && !autoChecked.has(p.id));
  due.filter(p => p.mode !== 'shareNow').forEach(p => { autoChecked.add(p.id); refreshPublication(p.id, idx); });
  publications.filter(p => p.mode === 'shareNow' && p.status === 'queued' && !autoChecked.has(p.id))
    .forEach(p => { autoChecked.add(p.id); followPublication(p.id, idx, currentJobId); });
}

/* A post that goes out immediately: ask Buffer quietly every 20 seconds, for 5 minutes, until it is live or has failed. */
async function followPublication(id, idx, jobId) {
  for (let i = 0; i < 15; i++) {
    await new Promise(done => setTimeout(done, 20000));
    const r = await api(`/api/publishing/${id}/refresh`, { method: 'POST' }).catch(() => null);
    if (!r || r.status === 'queued') continue;
    if (r.status === 'published') toast(`Live on ${PLATFORM_NAMES[r.platform] || r.platform}`, 'ok');
    if (jobId === currentJobId) await reloadJobCard(idx);
    refreshBadges();
    return;
  }
}

async function refreshPublication(id, idx) {
  try {
    const r = await api(`/api/publishing/${id}/refresh`, { method: 'POST' });
    const msg = { published: 'Buffer confirms it is live. A submission task was created', unavailable: `Buffer unavailable: ${r.sync_error || ''}. Use "It is live" instead.` }[r.sync]
      || `Buffer status: ${r.sync}. Still not published.`;
    toast(msg, r.sync === 'published' ? 'ok' : (r.sync === 'unavailable' ? 'warn' : 'info'));
    await reloadJobCard(idx);
    refreshBadges();
  } catch (err) { toast(err.message, 'error'); }
}

function openConfirmPublished(id, idx, platform) {
  openModal('Confirm the post is live', `
    <div class="stack"><p>Open the post on ${escapeHtml(PLATFORM_NAMES[platform] || platform)} and copy its public URL and the time it actually went live.
    The submission deadline is counted from this time, not from the scheduled time.</p>
      <label class="lbl">Link to the post<input id="cpUrl" class="inp" placeholder="https://" /></label>
      <label class="lbl">When it went live (your time)<input id="cpAt" type="datetime-local" class="inp" value="${nowLocalInput()}" /></label>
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
