/* Earnings dashboard + activity (tasks & notifications). */
tabLoaders.dashboard = () => loadDashboard();
tabLoaders.activity = () => loadActivity();

function metricCard(label, value, hint = '') {
  return `<div class="glass rounded-xl p-4"><div class="text-[10px] uppercase tracking-wide text-zinc-500">${label}</div>
    <div class="mt-1 text-xl font-bold text-white">${escapeHtml(value)}</div>${hint ? `<div class="mt-0.5 text-[11px] text-zinc-500">${escapeHtml(hint)}</div>` : ''}</div>`;
}

async function loadDashboard() {
  const data = await api('/api/analytics/overview');
  const t = data.totals;
  document.getElementById('dashTotals').innerHTML = [
    metricCard('Confirmed earnings', fmtMoney(t.confirmed_earnings), 'Entered by you as confirmed/paid'),
    metricCard('Approved-view estimate (net)', fmtMoney(t.approved_net), `gross ${fmtMoney(t.approved_gross)}`),
    metricCard('Eligible-view estimate (net)', fmtMoney(t.estimated_net), `gross ${fmtMoney(t.estimated_gross)}`),
    metricCard('Actual CPM', t.actual_cpm === null ? '—' : `$${t.actual_cpm.toFixed(2)}`, 'confirmed ÷ approved views'),
    metricCard('Approved views', fmtNum(t.views_approved), `eligible ${fmtNum(t.views_eligible)} · total ${fmtNum(t.views_total)}`),
    metricCard('Submissions', `${t.submissions_approved}/${t.submissions_total} approved`, `${t.submissions_rejected} rejected`),
    metricCard('Published posts', fmtNum(t.posts_published)),
    metricCard('Clips', `${t.clips_approved}/${t.clips_generated} approved`),
  ].join('');
  const rows = data.campaigns.filter(c => c.clips_generated || c.submissions_total || c.status !== 'archived');
  document.getElementById('dashCampaigns').innerHTML = rows.length ? `
    <div class="glass overflow-x-auto rounded-2xl">
      <table class="w-full text-left text-xs">
        <thead class="text-[10px] uppercase tracking-wide text-zinc-500"><tr>
          <th class="p-3">Campaign</th><th class="p-3">Clips</th><th class="p-3">Posts</th><th class="p-3">Submissions</th>
          <th class="p-3">Views (total / eligible / approved)</th><th class="p-3">CPM adv. / actual</th>
          <th class="p-3">Est. net (eligible / approved)</th><th class="p-3">Confirmed</th><th class="p-3">Budget left</th></tr></thead>
        <tbody>${rows.map(c => `<tr class="border-t border-zinc-800">
          <td class="p-3"><div class="font-semibold text-white">${escapeHtml(c.name)}</div><div class="text-zinc-500">${c.status}${c.fee_percentage ? ` · fee ${c.fee_percentage}%` : ''}</div></td>
          <td class="p-3">${c.clips_approved}/${c.clips_generated}</td>
          <td class="p-3">${c.posts_published} live${c.posts_scheduled ? ` · ${c.posts_scheduled} queued` : ''}</td>
          <td class="p-3">${c.submissions_total}${c.max_submissions !== null ? '/' + c.max_submissions : ''} · <span class="text-emerald-400">${c.submissions_approved}✓</span> <span class="text-rose-400">${c.submissions_rejected}✕</span> <span class="text-amber-300">${c.submissions_pending}…</span></td>
          <td class="p-3">${fmtNum(c.views_total)} / ${fmtNum(c.views_eligible)} / ${fmtNum(c.views_approved)}</td>
          <td class="p-3">${c.advertised_cpm === null ? '—' : '$' + c.advertised_cpm} / ${c.actual_cpm === null ? '—' : '$' + c.actual_cpm.toFixed(2)}</td>
          <td class="p-3">${fmtMoney(c.estimated_net)} / ${fmtMoney(c.approved_net)}</td>
          <td class="p-3 font-semibold text-emerald-300">${fmtMoney(c.confirmed_earnings)}</td>
          <td class="p-3">${c.budget_remaining === null ? '—' : `${fmtMoney(c.budget_remaining)}${c.max_budget ? ` of ${fmtMoney(c.max_budget)}` : ''}<div class="text-[10px] text-zinc-500">as of ${fmtTime(c.budget_remaining_updated_at)}</div>`}</td>
        </tr>`).join('')}</tbody></table></div>` : '<div class="text-sm text-zinc-500">No campaign data yet.</div>';
}

const NOTE_STYLE = { info: 'border-zinc-700', success: 'border-emerald-500/40', warning: 'border-amber-500/40', danger: 'border-rose-500/50' };

async function loadActivity() {
  const [tasks, notes] = await Promise.all([api('/api/tasks'), api('/api/notifications')]);
  document.getElementById('taskList').innerHTML = tasks.tasks.length ? tasks.tasks.map(t => `
    <div class="glass flex items-center justify-between gap-3 rounded-xl p-3 text-xs">
      <div><div class="font-semibold text-white">${escapeHtml(t.action)}</div>
        <div class="text-zinc-400">${escapeHtml(t.title)}${t.platform ? ' · ' + escapeHtml(t.platform) : ''}${t.campaign_name ? ' · ' + escapeHtml(t.campaign_name) : ''}</div>
        ${t.deadline_at ? `<div class="${DEADLINE_STYLE[t.deadline_state] || ''}">${t.seconds_remaining < 0 ? 'Overdue' : 'Due'} ${fmtTime(t.deadline_at)}</div>` : ''}</div>
      <button onclick="${t.type === 'review' ? `loadSelectedJob('${t.id}')` : `showTab('submissions')`}" class="btn-secondary shrink-0">Open</button>
    </div>`).join('') : '<div class="text-sm text-zinc-500">Nothing to do right now.</div>';
  document.getElementById('notificationList').innerHTML = notes.notifications.length ? notes.notifications.map(n => `
    <div class="glass rounded-xl border-l-4 p-3 text-xs ${NOTE_STYLE[n.severity] || ''} ${n.read_at ? 'opacity-60' : ''}">
      <div class="flex justify-between gap-2"><span class="font-semibold text-white">${escapeHtml(n.title)}</span><span class="text-zinc-500">${fmtTime(n.created_at)}</span></div>
      ${n.body ? `<div class="mt-0.5 text-zinc-400">${escapeHtml(n.body)}</div>` : ''}
      ${!n.read_at ? `<button onclick="markRead(${n.id})" class="mt-1 text-[11px] text-violet-400 hover:underline">Mark read</button>` : ''}
    </div>`).join('') : '<div class="text-sm text-zinc-500">No notifications.</div>';
}

async function markRead(id) { await api(`/api/notifications/${id}/read`, { method: 'POST' }); loadActivity(); refreshBadges(); }
async function markAllRead() { await api('/api/notifications/read', { method: 'POST' }); loadActivity(); refreshBadges(); }
