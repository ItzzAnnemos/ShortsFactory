/* Campaign management + campaign selection in the clipping form. */
const STATUS_STYLE = {
  draft: 'border-zinc-600 text-zinc-300', active: 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300',
  paused: 'border-amber-500/40 bg-amber-500/10 text-amber-300', completed: 'border-sky-500/40 bg-sky-500/10 text-sky-300',
  archived: 'border-zinc-700 bg-zinc-800 text-zinc-500',
};
const PERMISSION_STYLE = {
  authorized: 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300',
  restricted: 'border-amber-500/40 bg-amber-500/10 text-amber-300',
  unverified: 'border-rose-500/40 bg-rose-500/10 text-rose-300',
  not_listed: 'border-rose-500/40 bg-rose-500/10 text-rose-300',
};

tabLoaders.campaigns = () => loadCampaigns();

async function refreshCampaignSelects() {
  const data = await api('/api/campaigns?include_archived=true');
  campaignsCache = data.campaigns || [];
  const usable = campaignsCache.filter(c => !['archived', 'completed'].includes(c.status));
  const jobSel = document.getElementById('jobCampaign');
  const prev = jobSel.value;
  jobSel.innerHTML = '<option value="">No campaign (free clipping)</option>' +
    usable.map(c => `<option value="${c.id}">${escapeHtml(c.name)} (${c.status})</option>`).join('');
  if (usable.some(c => c.id === prev)) jobSel.value = prev;
  const subSel = document.getElementById('subFilterCampaign');
  const prevSub = subSel.value;
  subSel.innerHTML = '<option value="">All campaigns</option>' + campaignsCache.map(c => `<option value="${c.id}">${escapeHtml(c.name)}</option>`).join('');
  subSel.value = prevSub;
  onJobCampaignChange();
}

function campaignById(id) { return campaignsCache.find(c => c.id === id); }

function onJobCampaignChange() {
  const c = campaignById(document.getElementById('jobCampaign').value);
  const info = document.getElementById('campaignInfo');
  if (!c) { info.classList.add('hidden'); checkJobSource(); return; }
  const bits = [];
  if (c.min_duration || c.max_duration) bits.push(`Duration ${c.min_duration || '?'}–${c.max_duration || '?'}s (enforced)`);
  if (c.allowed_platforms.length) bits.push(`Platforms: ${c.allowed_platforms.join(', ')}`);
  if (c.required_hashtags.length) bits.push(`Hashtags: ${c.required_hashtags.join(' ')}`);
  if (c.submission_deadline_minutes) bits.push(`Submit within ${c.submission_deadline_minutes} min of publishing`);
  if (c.cpm !== null) bits.push(`CPM $${c.cpm}`);
  const sources = c.sources.map(s => `<button type="button" onclick="useSource('${jsArg(s.url)}')" class="pill ${PERMISSION_STYLE[s.permission]} hover:brightness-125">${escapeHtml(s.permission)} · ${escapeHtml(s.url.slice(0, 48))}</button>`).join(' ');
  info.innerHTML = `<div class="font-semibold text-zinc-100">${escapeHtml(c.name)}</div>
    <div class="mt-1 text-zinc-400">${bits.map(escapeHtml).join(' · ') || 'No specific requirements'}</div>
    ${c.sources.length ? `<div class="mt-2 flex flex-wrap gap-1">${sources}</div>` : '<div class="mt-2 text-amber-300">This campaign has no source videos listed yet.</div>'}`;
  info.classList.remove('hidden');
  checkJobSource();
}

/* Safe value for an inline onclick='...' argument: no quotes or HTML-significant characters survive. */
function jsArg(value) { return encodeURIComponent(value).replace(/'/g, '%27'); }

function useSource(encoded) {
  document.getElementById('youtubeUrl').value = decodeURIComponent(encoded);
  checkJobSource();
}

let _srcTimer = null;
function checkJobSource() {
  clearTimeout(_srcTimer);
  _srcTimer = setTimeout(async () => {
    const el = document.getElementById('sourceWarning');
    const cid = document.getElementById('jobCampaign').value;
    const url = document.getElementById('youtubeUrl').value.trim();
    if (!cid || !url) { el.classList.add('hidden'); return; }
    try {
      const r = await api(`/api/campaigns/${cid}/check-source?url=${encodeURIComponent(url)}`);
      el.className = `rounded-xl border p-3 text-xs ${r.approved ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300' : 'border-rose-500/40 bg-rose-500/10 text-rose-300'}`;
      el.textContent = r.message;
    } catch { el.classList.add('hidden'); }
  }, 300);
}

async function loadCampaigns() {
  const archived = document.getElementById('showArchived').checked;
  const [data, overview] = await Promise.all([
    api(`/api/campaigns?include_archived=${archived}`),
    api('/api/analytics/overview').catch(() => ({ campaigns: [] })),
  ]);
  const stats = Object.fromEntries((overview.campaigns || []).map(s => [s.campaign_id, s]));
  const list = document.getElementById('campaignList');
  if (!data.campaigns.length) {
    list.innerHTML = '<div class="glass rounded-2xl p-6 text-sm text-zinc-400">No campaigns yet. Create one for each ContentRewards campaign you join.</div>';
    return;
  }
  list.innerHTML = data.campaigns.map(c => {
    const s = stats[c.id] || {};
    return `
    <div class="glass rounded-2xl p-5 space-y-3">
      <div class="flex items-start justify-between gap-3">
        <div>
          <div class="flex items-center gap-2"><h3 class="font-semibold text-white">${escapeHtml(c.name)}</h3>
            <span class="pill ${STATUS_STYLE[c.status]}">${c.status}</span></div>
          <p class="text-[11px] text-zinc-500">${escapeHtml(c.provider)}${c.campaign_url ? ` · <a class="text-violet-400 hover:underline" href="${escapeHtml(c.campaign_url)}" target="_blank" rel="noopener">campaign page</a>` : ''}</p>
        </div>
        <div class="flex gap-2">
          <button onclick="openCampaignEditor('${c.id}')" class="btn-secondary">Edit</button>
          ${c.status !== 'archived' ? `<button onclick="archiveCampaign('${c.id}')" class="btn-danger">Archive</button>` : ''}
        </div>
      </div>
      <div class="grid grid-cols-2 gap-2 text-xs sm:grid-cols-4">
        ${stat('CPM', c.cpm !== null ? '$' + c.cpm : '—')}
        ${stat('Deadline', c.submission_deadline_minutes ? c.submission_deadline_minutes + ' min' : '—')}
        ${stat('Platforms', c.allowed_platforms.join(', ') || 'any')}
        ${stat('Duration', (c.min_duration || c.max_duration) ? `${c.min_duration || '?'}–${c.max_duration || '?'}s` : 'any')}
        ${stat('Clips', `${s.clips_approved ?? 0}/${s.clips_generated ?? 0} approved`)}
        ${stat('Submissions', `${s.submissions_total ?? 0}${c.max_submissions !== null ? ' / ' + c.max_submissions : ''}`)}
        ${stat('Approved views', fmtNum(s.views_approved))}
        ${stat('Confirmed', fmtMoney(s.confirmed_earnings))}
      </div>
      <div class="flex flex-wrap gap-1">${c.sources.map(src => `<span class="pill ${PERMISSION_STYLE[src.permission]}" title="${escapeHtml(src.note)}">${src.permission} · ${escapeHtml(src.url.slice(0, 40))}</span>`).join('') || '<span class="text-[11px] text-amber-300">No source videos listed</span>'}</div>
      <div class="flex gap-2"><button onclick="startJobForCampaign('${c.id}')" class="btn-secondary" ${['archived', 'completed'].includes(c.status) ? 'disabled' : ''}>Clip for this campaign</button>
        <button onclick="showSubmissionsFor('${c.id}')" class="btn-secondary">Submissions</button></div>
    </div>`;
  }).join('');
}

function stat(label, value) {
  return `<div class="rounded-lg border border-zinc-800 bg-zinc-900/70 px-2.5 py-1.5"><div class="text-[10px] uppercase tracking-wide text-zinc-500">${label}</div><div class="text-zinc-100">${escapeHtml(value)}</div></div>`;
}

function startJobForCampaign(id) {
  showTab('clip');
  document.getElementById('jobCampaign').value = id;
  onJobCampaignChange();
  document.getElementById('youtubeUrl').focus();
}

function showSubmissionsFor(id) {
  document.getElementById('subFilterCampaign').value = id;
  showTab('submissions');
}

async function archiveCampaign(id) {
  if (!confirm('Archive this campaign? Its jobs, posts, submissions and earnings history stay available.')) return;
  try { await api(`/api/campaigns/${id}`, { method: 'DELETE' }); toast('Campaign archived', 'ok'); }
  catch (err) { toast(err.message, 'error'); }
  await refreshCampaignSelects();
  loadCampaigns();
}

/* ---------- editor ---------- */
function field(id, label, value, opts = {}) {
  const type = opts.type || 'text';
  const v = value === null || value === undefined ? '' : value;
  if (type === 'textarea') return `<div class="${opts.cls || 'col-span-2'}"><label class="lbl">${label}</label><textarea id="${id}" rows="${opts.rows || 2}" class="inp" placeholder="${opts.ph || ''}">${escapeHtml(v)}</textarea></div>`;
  return `<div class="${opts.cls || ''}"><label class="lbl">${label}</label><input id="${id}" type="${type}" ${opts.step ? `step="${opts.step}"` : ''} min="0" value="${escapeHtml(v)}" class="inp" placeholder="${opts.ph || ''}" /></div>`;
}

function sourceRow(src = { url: '', permission: 'unverified', note: '' }) {
  return `<div class="source-row grid grid-cols-12 gap-2">
    <input class="inp col-span-6 src-url" placeholder="https://www.youtube.com/watch?v=..." value="${escapeHtml(src.url)}" />
    <select class="inp col-span-2 src-perm">${['authorized', 'restricted', 'unverified'].map(p => `<option ${p === src.permission ? 'selected' : ''}>${p}</option>`).join('')}</select>
    <input class="inp col-span-3 src-note" placeholder="note" value="${escapeHtml(src.note)}" />
    <button type="button" onclick="this.parentElement.remove()" class="btn-danger col-span-1">✕</button></div>`;
}

function openCampaignEditor(id) {
  const c = id ? campaignById(id) : null;
  const v = k => (c ? c[k] : null);
  const platforms = c ? c.allowed_platforms : ['tiktok', 'instagram', 'youtube'];
  const body = `
    <div class="grid grid-cols-2 gap-3">
      ${field('cName', 'Name *', v('name'), { cls: 'col-span-2' })}
      <div><label class="lbl">Provider</label><select id="cProvider" class="inp"><option value="contentrewards">ContentRewards</option><option value="other">Other</option></select></div>
      <div><label class="lbl">Status</label><select id="cStatus" class="inp">${['draft', 'active', 'paused', 'completed', 'archived'].map(s => `<option>${s}</option>`).join('')}</select></div>
      ${field('cUrl', 'Campaign URL', v('campaign_url'), { cls: 'col-span-2', ph: 'https://contentrewards.com/...' })}
      <div class="col-span-2"><label class="lbl">Approved source videos <span class="text-zinc-500">(only "authorized" counts as approved)</span></label>
        <div id="sourceRows" class="space-y-2">${(c ? c.sources : []).map(sourceRow).join('')}</div>
        <button type="button" onclick="document.getElementById('sourceRows').insertAdjacentHTML('beforeend', sourceRow())" class="btn-secondary mt-2">+ Add source</button></div>
      <div class="col-span-2"><label class="lbl">Allowed platforms</label><div class="flex gap-4 text-xs">
        ${['tiktok', 'instagram', 'youtube'].map(p => `<label class="flex items-center gap-1.5"><input type="checkbox" class="c-platform accent-violet-500" value="${p}" ${platforms.includes(p) ? 'checked' : ''}/> ${p}</label>`).join('')}</div></div>
      ${field('cMin', 'Min duration (s)', v('min_duration'), { type: 'number' })}
      ${field('cMax', 'Max duration (s)', v('max_duration'), { type: 'number' })}
      ${field('cHashtags', 'Required hashtags', c ? c.required_hashtags.join(' ') : '', { cls: 'col-span-2', ph: '#ad #brand' })}
      ${field('cCaption', 'Required caption text', v('required_caption_text'), { type: 'textarea' })}
      ${field('cBranding', 'Required branding / overlays', v('required_branding'), { type: 'textarea' })}
      ${field('cRestrictions', 'Content restrictions', v('content_restrictions'), { type: 'textarea' })}
      ${field('cMaxSubs', 'Max submissions', v('max_submissions'), { type: 'number' })}
      ${field('cDeadline', 'Submission deadline (minutes after publishing)', v('submission_deadline_minutes'), { type: 'number' })}
      ${field('cCpm', 'Advertised CPM ($ per 1,000 views)', v('cpm'), { type: 'number', step: '0.01' })}
      ${field('cFee', 'Platform fee (%)', v('fee_percentage'), { type: 'number', step: '0.1' })}
      ${field('cBudget', 'Max budget ($)', v('max_budget'), { type: 'number', step: '0.01' })}
      ${field('cBudgetRemaining', 'Budget remaining ($, as shown on campaign page)', v('budget_remaining'), { type: 'number', step: '0.01' })}
      <div class="col-span-2 border-t border-zinc-800 pt-3 text-[11px] uppercase tracking-wide text-zinc-500">AI analysis context</div>
      ${field('cDesc', 'Campaign description', v('description'), { type: 'textarea' })}
      ${field('cNiche', 'Niche', v('niche'))}
      ${field('cAudience', 'Target audience', v('target_audience'))}
      ${field('cStyle', 'Preferred clip style', v('preferred_style'))}
      ${field('cHook', 'Required opening hook', v('required_hook'))}
      ${field('cNotes', 'Notes', v('notes'), { type: 'textarea', rows: 3 })}
    </div>`;
  openModal(c ? 'Edit campaign' : 'New campaign', body,
    `<button onclick="closeModal()" class="btn-secondary">Cancel</button><button onclick="saveCampaign(${c ? `'${c.id}'` : 'null'})" class="btn-primary">Save campaign</button>`);
  document.getElementById('cProvider').value = c ? c.provider : 'contentrewards';
  document.getElementById('cStatus').value = c ? c.status : 'active';
}

async function saveCampaign(id) {
  const val = x => document.getElementById(x).value.trim();
  const num = x => (val(x) === '' ? null : Number(val(x)));
  const txt = x => (val(x) === '' ? null : val(x));
  const payload = {
    name: val('cName'), provider: val('cProvider'), status: val('cStatus'), campaign_url: txt('cUrl'),
    sources: [...document.querySelectorAll('#sourceRows .source-row')]
      .map(r => ({ url: r.querySelector('.src-url').value.trim(), permission: r.querySelector('.src-perm').value, note: r.querySelector('.src-note').value.trim() }))
      .filter(s => s.url),
    allowed_platforms: [...document.querySelectorAll('.c-platform:checked')].map(x => x.value),
    min_duration: num('cMin'), max_duration: num('cMax'),
    required_hashtags: val('cHashtags') ? val('cHashtags').split(/[\s,]+/).filter(Boolean) : [],
    required_caption_text: txt('cCaption'), required_branding: txt('cBranding'), content_restrictions: txt('cRestrictions'),
    max_submissions: num('cMaxSubs'), submission_deadline_minutes: num('cDeadline'), cpm: num('cCpm'),
    fee_percentage: num('cFee'), max_budget: num('cBudget'), budget_remaining: num('cBudgetRemaining'),
    description: txt('cDesc'), niche: txt('cNiche'), target_audience: txt('cAudience'), preferred_style: txt('cStyle'),
    required_hook: txt('cHook'), notes: txt('cNotes'),
  };
  try {
    await api(id ? `/api/campaigns/${id}` : '/api/campaigns', { method: id ? 'PUT' : 'POST', body: payload });
    closeModal();
    toast('Campaign saved', 'ok');
    await refreshCampaignSelects();
    loadCampaigns();
  } catch (err) { toast(err.message, 'error'); }
}
