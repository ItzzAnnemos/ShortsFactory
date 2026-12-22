/* Campaign management + campaign selection in the clipping form. */
const STATUS_STYLE = { draft: '', active: 'pill-on', paused: 'pill-warn', completed: '', archived: '' };
const PERMISSION_STYLE = { authorized: 'pill-on', restricted: 'pill-warn', unverified: 'pill-bad', not_listed: 'pill-bad' };

tabLoaders.campaigns = () => loadCampaigns();

async function refreshCampaignSelects() {
  const data = await api('/api/campaigns?include_archived=true');
  campaignsCache = data.campaigns || [];
  const usable = campaignsCache.filter(c => !['archived', 'completed'].includes(c.status));
  const jobSel = document.getElementById('jobCampaign');
  const prev = jobSel.value;
  jobSel.innerHTML = '<option value="">None</option>' +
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
  if (c.cpm !== null) bits.push(`Pays ${fmtMoney(c.cpm)} per 1,000 views`);
  const sources = c.sources.map(s => `<button type="button" onclick="useSource('${jsArg(s.url)}')" class="pill ${PERMISSION_STYLE[s.permission]}">${escapeHtml(s.permission)}: ${escapeHtml(s.url.slice(0, 48))}</button>`).join(' ');
  info.innerHTML = `<ul>${bits.map(b => `<li>${escapeHtml(b)}</li>`).join('') || '<li>No specific requirements</li>'}</ul>
    ${c.sources.length ? `<div class="row">${sources}</div>` : c.any_source ? '<div>This campaign allows any video.</div>' : '<div><span class="warn">This campaign has no source videos listed yet.</span></div>'}`;
  info.classList.remove('hidden');
  checkJobSource();
}

/* Safe value for an inline onclick='...' argument: no quotes or HTML-significant characters survive. */
function jsArg(value) { return encodeURIComponent(value).replace(/'/g, '%27'); }

function useSource(encoded) {
  pickFile(null);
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
      el.className = `note ${r.approved ? 'note-ok' : 'note-bad'}`;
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
    list.innerHTML = '<p>No campaigns yet. Create one for each ContentRewards campaign you join.</p>';
    return;
  }
  list.innerHTML = data.campaigns.map(c => {
    const s = stats[c.id] || {};
    return `
    <article class="box stack">
      <div class="between" style="align-items: start">
        <h3 class="display" style="font-size: 18px">${escapeHtml(c.name)}</h3>
        <span class="pill ${STATUS_STYLE[c.status]}">${c.status}</span>
      </div>
      ${c.campaign_url ? `<p class="small"><a href="${escapeHtml(c.campaign_url)}" target="_blank" rel="noopener">Campaign page</a></p>` : ''}
      <dl class="facts">
        ${stat('Pays per 1,000 views', fmtMoney(c.cpm))}
        ${stat('Submit within', c.submission_deadline_minutes ? c.submission_deadline_minutes + ' min' : '—')}
        ${stat('Platforms', c.allowed_platforms.map(p => PLATFORM_NAMES[p] || p).join(', ') || 'Any')}
        ${stat('Length', (c.min_duration || c.max_duration) ? `${c.min_duration || '?'}–${c.max_duration || '?'} s` : 'Any')}
        ${stat('Clips approved', `${s.clips_approved ?? 0} of ${s.clips_generated ?? 0}`)}
        ${stat('Submissions', `${s.submissions_total ?? 0}${c.max_submissions !== null ? ' of ' + c.max_submissions : ''}`)}
        ${stat('Approved views', fmtNum(s.views_approved))}
        ${stat('Earned', fmtMoney(s.confirmed_earnings))}
      </dl>
      <div class="row">${c.sources.map(src => `<span class="pill ${PERMISSION_STYLE[src.permission]}" title="${escapeHtml(src.note)}">${src.permission}: ${escapeHtml(src.url.slice(0, 40))}</span>`).join('') || (c.any_source ? 'Any video is allowed' : '<span class="warn">No source videos listed</span>')}</div>
      <div class="row">
        <button onclick="startJobForCampaign('${c.id}')" class="btn-ok" ${['archived', 'completed'].includes(c.status) ? 'disabled' : ''}>Make shorts</button>
        <button onclick="showSubmissionsFor('${c.id}')" class="btn-secondary">Submissions</button>
        <button onclick="openCampaignEditor('${c.id}')" class="btn-secondary">Edit</button>
        ${c.status !== 'archived' ? `<button onclick="archiveCampaign('${c.id}')" class="btn-danger">Archive</button>` : ''}
      </div>
    </article>`;
  }).join('');
}

function stat(label, value) {
  return `<div><dt>${label}</dt><dd class="num">${escapeHtml(value)}</dd></div>`;
}

function startJobForCampaign(id) {
  showHome();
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
  if (type === 'textarea') return `<label class="lbl ${opts.cls || 'span-all'}">${label}<textarea id="${id}" rows="${opts.rows || 2}" class="inp" placeholder="${opts.ph || ''}">${escapeHtml(v)}</textarea></label>`;
  return `<label class="lbl ${opts.cls || ''}">${label}<input id="${id}" type="${type}" ${opts.step ? `step="${opts.step}"` : ''} min="0" value="${escapeHtml(v)}" class="inp" placeholder="${opts.ph || ''}" /></label>`;
}

function sourceRow(src = { url: '', permission: 'unverified', note: '' }) {
  return `<div class="source-row">
    <input class="inp src-url" aria-label="Video link" placeholder="Video link" value="${escapeHtml(src.url)}" />
    <select class="inp src-perm" aria-label="Permission">${['authorized', 'restricted', 'unverified'].map(p => `<option value="${p}" ${p === src.permission ? 'selected' : ''}>${p}</option>`).join('')}</select>
    <input class="inp src-note" aria-label="Note" placeholder="Note" value="${escapeHtml(src.note)}" />
    <button type="button" onclick="this.parentElement.remove()" class="btn-danger">Remove</button></div>`;
}

function openCampaignEditor(id) {
  const c = id ? campaignById(id) : null;
  const v = k => (c ? c[k] : null);
  const platforms = c ? c.allowed_platforms : ['tiktok', 'instagram', 'youtube'];
  const body = `
    <div class="fields-2">
      ${field('cName', 'Name *', v('name'), { cls: 'span-all' })}
      <label class="lbl">Provider<select id="cProvider" class="inp"><option value="contentrewards">ContentRewards</option><option value="other">Other</option></select></label>
      <label class="lbl">Status<select id="cStatus" class="inp">${['draft', 'active', 'paused', 'completed', 'archived'].map(s => `<option>${s}</option>`).join('')}</select></label>
      ${field('cUrl', 'Campaign URL', v('campaign_url'), { cls: 'span-all', ph: 'https://contentrewards.com/...' })}
      <label class="check span-all"><input type="checkbox" id="cAnySource" ${c && c.any_source ? 'checked' : ''}/>
        <span>Any video is allowed <span class="muted small">(only if the campaign rules say so, for example a content pool)</span></span></label>
      <div class="span-all"><div class="small muted">Approved source videos (only "authorized" counts as approved)</div>
        <div id="sourceRows" class="stack" style="gap: 6px; margin-top: 5px">${(c ? c.sources : []).map(sourceRow).join('')}</div>
        <button type="button" onclick="document.getElementById('sourceRows').insertAdjacentHTML('beforeend', sourceRow())" class="btn-secondary" style="margin-top: 8px">Add source</button></div>
      <div class="span-all"><div class="small muted">Allowed platforms</div><div class="row" style="gap: 18px; margin-top: 5px">
        ${['tiktok', 'instagram', 'youtube'].map(p => `<label class="check"><input type="checkbox" class="c-platform" value="${p}" ${platforms.includes(p) ? 'checked' : ''}/> ${PLATFORM_NAMES[p]}</label>`).join('')}</div></div>
      ${field('cMin', 'Min duration (s)', v('min_duration'), { type: 'number' })}
      ${field('cMax', 'Max duration (s)', v('max_duration'), { type: 'number' })}
      ${field('cHashtags', 'Required hashtags', c ? c.required_hashtags.join(' ') : '', { cls: 'span-all', ph: '#ad #brand' })}
      ${field('cCaption', 'Required caption text', v('required_caption_text'), { type: 'textarea' })}
      ${field('cBranding', 'Required branding / overlays', v('required_branding'), { type: 'textarea' })}
      <div class="span-all stack" style="gap: 8px"><div class="small muted">Branding picture (PNG), shown on every new clip</div>
        <div id="cOverlay"></div>
        <input type="file" id="cOverlayFile" accept="image/png,.png" class="hidden" onchange="uploadOverlay(this.files[0])" /></div>
      ${field('cRestrictions', 'Content restrictions', v('content_restrictions'), { type: 'textarea' })}
      ${field('cMaxSubs', 'Max submissions', v('max_submissions'), { type: 'number' })}
      ${field('cDeadline', 'Submission deadline (minutes after publishing)', v('submission_deadline_minutes'), { type: 'number' })}
      ${field('cCpm', 'Advertised CPM ($ per 1,000 views)', v('cpm'), { type: 'number', step: '0.01' })}
      ${field('cFee', 'Platform fee (%)', v('fee_percentage'), { type: 'number', step: '0.1' })}
      ${field('cBudget', 'Max budget ($)', v('max_budget'), { type: 'number', step: '0.01' })}
      ${field('cBudgetRemaining', 'Budget remaining ($, as shown on campaign page)', v('budget_remaining'), { type: 'number', step: '0.01' })}
      <h4 class="span-all display" style="font-size: 17px; margin-top: 16px">Help the AI pick clips</h4>
      ${field('cDesc', 'Campaign description', v('description'), { type: 'textarea' })}
      ${field('cNiche', 'Niche', v('niche'))}
      ${field('cAudience', 'Target audience', v('target_audience'))}
      ${field('cStyle', 'Preferred clip style', v('preferred_style'))}
      ${field('cHook', 'Required opening hook', v('required_hook'))}
      ${field('cNotes', 'Notes', v('notes'), { type: 'textarea', rows: 3 })}
    </div>`;
  openModal(c ? 'Edit campaign' : 'New campaign', body,
    `<button onclick="closeModal()" class="btn-secondary">Cancel</button><button onclick="saveCampaign(${c ? `'${c.id}'` : 'null'})" class="btn-primary">Save</button>`);
  overlay = c && c.overlay ? { ...c.overlay } : null;
  showOverlay();
  document.getElementById('cProvider').value = c ? c.provider : 'contentrewards';
  document.getElementById('cStatus').value = c ? c.status : 'active';
}

/* The branding picture of the campaign in the editor: { image, position, size, shadow } or null */
let overlay = null;
const OVERLAY_POSITIONS = { top: 'Top', top_left: 'Top left', top_right: 'Top right', bottom: 'Bottom', bottom_left: 'Bottom left', bottom_right: 'Bottom right', full: 'Whole screen' };
const OVERLAY_SIZES = { small: 'Small', medium: 'Medium', large: 'Large' };

function showOverlay() {
  const choose = "document.getElementById('cOverlayFile').click()";
  const options = (all, now) => Object.entries(all).map(([k, name]) => `<option value="${k}" ${k === now ? 'selected' : ''}>${name}</option>`).join('');
  document.getElementById('cOverlay').innerHTML = !overlay
    ? `<button type="button" onclick="${choose}" class="btn-secondary">Choose a PNG</button>`
    : `<div class="overlay-edit">
        <img src="/api/branding/${overlay.image}/preview?position=${overlay.position}&size=${overlay.size}&shadow=${Boolean(overlay.shadow)}" width="162" height="288" alt="Example of a clip with this picture" />
        <div class="stack">
          <label class="lbl">Where<select class="inp" onchange="overlay.position = this.value; showOverlay()">${options(OVERLAY_POSITIONS, overlay.position)}</select></label>
          ${overlay.position === 'full' ? '' : `<label class="lbl">Size<select class="inp" onchange="overlay.size = this.value; showOverlay()">${options(OVERLAY_SIZES, overlay.size)}</select></label>`}
          <label class="check"><input type="checkbox" id="cShadow" ${overlay.shadow ? 'checked' : ''} onchange="overlay.shadow = this.checked; showOverlay()" />
            <span>Soft shadow <span class="muted small">(easier to read on bright videos; check that the campaign allows it)</span></span></label>
          <div class="row"><button type="button" onclick="${choose}" class="btn-secondary">Choose another</button>
            <button type="button" onclick="overlay = null; showOverlay()" class="btn-danger">Remove</button></div>
        </div></div>`;
}

async function uploadOverlay(file) {
  document.getElementById('cOverlayFile').value = '';
  if (!file) return;
  try {
    const res = await fetch('/api/branding', { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'The picture could not be added.');
    if (!document.getElementById('cOverlay')) return;  // the editor was closed meanwhile
    overlay = { ...data, shadow: Boolean(overlay && overlay.shadow) };
    showOverlay();
  } catch (err) { toast(err.message, 'error'); }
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
    required_caption_text: txt('cCaption'), required_branding: txt('cBranding'), overlay, any_source: document.getElementById('cAnySource').checked, content_restrictions: txt('cRestrictions'),
    max_submissions: num('cMaxSubs'), submission_deadline_minutes: num('cDeadline'), cpm: num('cCpm'),
    fee_percentage: num('cFee'), max_budget: num('cBudget'), budget_remaining: num('cBudgetRemaining'),
    description: txt('cDesc'), niche: txt('cNiche'), target_audience: txt('cAudience'), preferred_style: txt('cStyle'),
    required_hook: txt('cHook'), notes: txt('cNotes'),
  };
  try {
    await api(id ? `/api/campaigns/${id}` : '/api/campaigns', { method: id ? 'PUT' : 'POST', body: payload });
    closeModal();
    toast('Campaign saved', 'ok');
    if (currentJob && currentJob.campaign_id === id) await pollJob();  // its warnings may have changed
    await refreshCampaignSelects();
    loadCampaigns();
  } catch (err) { toast(err.message, 'error'); }
}
