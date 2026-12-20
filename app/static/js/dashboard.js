/* Earnings dashboard + activity (tasks & notifications). */
tabLoaders.dashboard = () => loadDashboard();
tabLoaders.activity = () => loadActivity();

function metricCard(label, value, hint = '') {
  return `<div class="figure"><div class="small strong">${label}</div><div class="display num">${escapeHtml(value)}</div>${hint ? `<div class="small muted num">${escapeHtml(hint)}</div>` : ''}</div>`;
}

async function loadDashboard() {
  const data = await api('/api/analytics/overview');
  const t = data.totals;
  document.getElementById('dashTotals').innerHTML = [
    metricCard('Earned', fmtMoney(t.confirmed_earnings), 'Confirmed by you as paid'),
    metricCard('Expected from approved views', fmtMoney(t.approved_net), `${fmtMoney(t.approved_gross)} before fees`),
    metricCard('Expected from eligible views', fmtMoney(t.estimated_net), `${fmtMoney(t.estimated_gross)} before fees`),
    metricCard('Really paid per 1,000 views', fmtMoney(t.actual_cpm)),
    metricCard('Approved views', fmtNum(t.views_approved), `${fmtNum(t.views_eligible)} eligible, ${fmtNum(t.views_total)} total`),
    metricCard('Submissions approved', `${t.submissions_approved}/${t.submissions_total}`, `${t.submissions_rejected} rejected`),
    metricCard('Posts live', fmtNum(t.posts_published)),
    metricCard('Clips approved', `${t.clips_approved}/${t.clips_generated}`),
  ].join('');
  const rows = data.campaigns.filter(c => c.clips_generated || c.submissions_total || c.status !== 'archived');
  document.getElementById('dashCampaigns').innerHTML = rows.length ? `
    <div class="scroll"><table class="num">
      <thead><tr><th>Campaign</th><th>Clips</th><th>Posts</th><th>Submissions</th><th>Views</th><th>Pay per 1,000</th><th>Expected</th><th>Earned</th><th>Budget left</th></tr></thead>
      <tbody>${rows.map(c => `<tr>
        <td><b>${escapeHtml(c.name)}</b><div class="small muted">${c.status}${c.fee_percentage ? `, ${c.fee_percentage}% fee` : ''}</div></td>
        <td>${c.clips_approved} of ${c.clips_generated}</td>
        <td>${c.posts_published} live${c.posts_scheduled ? `<div class="small muted">${c.posts_scheduled} queued</div>` : ''}</td>
        <td>${c.submissions_total}${c.max_submissions !== null ? ' of ' + c.max_submissions : ''}<div class="small muted">${c.submissions_approved} approved, ${c.submissions_rejected} rejected, ${c.submissions_pending} pending</div></td>
        <td>${fmtNum(c.views_approved)} approved<div class="small muted">${fmtNum(c.views_eligible)} eligible, ${fmtNum(c.views_total)} total</div></td>
        <td>${fmtMoney(c.advertised_cpm)}<div class="small muted">really ${fmtMoney(c.actual_cpm)}</div></td>
        <td>${fmtMoney(c.approved_net)}<div class="small muted">${fmtMoney(c.estimated_net)} from eligible</div></td>
        <td><b>${fmtMoney(c.confirmed_earnings)}</b></td>
        <td>${c.budget_remaining === null ? '—' : `${fmtMoney(c.budget_remaining)}${c.max_budget ? ` of ${fmtMoney(c.max_budget)}` : ''}<div class="small muted">on ${fmtTime(c.budget_remaining_updated_at)}</div>`}</td>
      </tr>`).join('')}</tbody></table></div>` : '<p>No campaign data yet.</p>';
}

const NOTE_PILL = { success: ['Good', 'pill-on'], warning: ['Check', 'pill-warn'], danger: ['Problem', 'pill-bad'] };

async function loadActivity() {
  const [tasks, notes] = await Promise.all([api('/api/tasks'), api('/api/notifications')]);
  document.getElementById('taskList').innerHTML = tasks.tasks.length ? tasks.tasks.map(t => `
    <button class="job" style="grid-template-columns: minmax(0, 1fr)" onclick="${t.type === 'review' ? `loadSelectedJob('${t.id}')` : `showTab('submissions')`}">
      <span class="strong">${escapeHtml(t.action)}</span>
      <span class="small muted">${[t.title, PLATFORM_NAMES[t.platform] || t.platform, t.campaign_name].filter(Boolean).map(escapeHtml).join(', ')}</span>
      ${t.deadline_at ? `<span class="small"><span class="${DEADLINE_STYLE[t.deadline_state] || ''}">${t.seconds_remaining < 0 ? 'Overdue since' : 'Due'} ${fmtTime(t.deadline_at)}</span></span>` : ''}
    </button>`).join('') : '<p style="padding: 14px 0">Nothing to do right now.</p>';
  document.getElementById('notificationList').innerHTML = notes.notifications.length ? notes.notifications.map(n => {
    const pill = NOTE_PILL[n.severity];
    return `
    <div class="stack" style="gap: 4px; padding: 14px 0; border-bottom: var(--hair)">
      <div class="between"><span class="${n.read_at ? '' : 'strong'}">${pill ? `<span class="pill ${pill[1]}">${pill[0]}</span> ` : ''}${escapeHtml(n.title)}</span><span class="small muted num">${fmtTime(n.created_at)}</span></div>
      ${n.body ? `<div class="small muted">${escapeHtml(n.body)}</div>` : ''}
      ${!n.read_at ? `<div><button onclick="markRead(${n.id})" class="linkish small">Mark as read</button></div>` : ''}
    </div>`;
  }).join('') : '<p style="padding: 14px 0">No news.</p>';
}

async function markRead(id) { await api(`/api/notifications/${id}/read`, { method: 'POST' }); loadActivity(); refreshBadges(); }
async function markAllRead() { await api('/api/notifications/read', { method: 'POST' }); loadActivity(); refreshBadges(); }
