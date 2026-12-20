/* Settings modal: secrets are write-only; saved keys can be cleared. */
const SECRET_FIELDS = [
  { key: 'gemini_api_key', short: 'gemini', label: 'Google Gemini API Key', link: 'https://aistudio.google.com/apikey', provider: 'gemini' },
  { key: 'groq_api_key', short: 'groq', label: 'Groq API Key', link: 'https://console.groq.com/keys', provider: 'groq' },
  { key: 'buffer_api_key', short: 'buffer', label: 'Buffer API Key', link: 'https://publish.buffer.com/settings/api' },
];
const SOURCE_LABEL = { config: 'saved in config.json', env: 'from environment/.env', default: 'default', unset: 'not set' };
let pendingClears = new Set();

function secretBlock(f, cfg) {
  const has = cfg[`has_${f.short}_key`];
  const source = cfg[`${f.short}_key_source`];
  const status = has ? `Set (${escapeHtml(cfg[`${f.short}_key_masked`])}, ${SOURCE_LABEL[source] || source})` : 'Not configured';
  const canClear = has && source === 'config';
  return `
    <div data-provider="${f.provider || ''}">
      <div class="between small muted"><label for="cfg_${f.key}">${f.label}</label>
        <a href="${f.link}" target="_blank" rel="noopener">Get a key</a></div>
      <div class="row" style="flex-wrap: nowrap; margin-top: 5px">
        <input id="cfg_${f.key}" type="password" autocomplete="off" placeholder="Leave blank to keep the current key" class="inp" />
        ${canClear ? `<button type="button" onclick="markClear('${f.key}', this)" class="btn-danger">Remove</button>` : ''}
      </div>
      <p class="small muted" style="margin-top: 5px" id="cfgStatus_${f.key}">${status}${has && source === 'env' ? '. To remove it, edit .env' : ''}</p>
    </div>`;
}

function markClear(key, btn) {
  pendingClears.add(key);
  btn.disabled = true;
  document.getElementById(`cfgStatus_${key}`).textContent = 'Will be cleared when you save.';
}

async function openSettings() {
  const cfg = await api('/api/config');
  pendingClears = new Set();
  const body = `
    <div class="stack-lg">
      <label class="lbl">Who picks the clips
        <select id="cfgAiProvider" onchange="toggleProviderFields()" class="inp">
          <option value="heuristic">Built-in rules (free, no key)</option>
          <option value="groq">Groq (Llama 3.3)</option>
          <option value="ollama">Ollama (on this computer)</option>
          <option value="gemini">Google Gemini (best)</option>
        </select></label>
      <div id="groqFields" class="stack">
        ${secretBlock(SECRET_FIELDS[1], cfg)}
        <label class="lbl">Groq model
          <select id="cfgGroqModel" class="inp"><option value="llama-3.3-70b-versatile">llama-3.3-70b-versatile</option><option value="llama-3.1-8b-instant">llama-3.1-8b-instant</option></select></label>
      </div>
      <div id="ollamaFields" class="fields">
        <label class="lbl">Ollama address<input id="cfgOllamaUrl" class="inp" /></label>
        <label class="lbl">Ollama model<input id="cfgOllamaModel" class="inp" /></label>
      </div>
      <div id="geminiFields" class="stack">
        ${secretBlock(SECRET_FIELDS[0], cfg)}
        <label class="lbl">Gemini model
          <select id="cfgGeminiModel" class="inp"><option value="gemini-3.8-flash">gemini-3.8-flash</option><option value="gemini-3.8-pro">gemini-3.8-pro</option></select></label>
      </div>
      <div>${secretBlock(SECRET_FIELDS[2], cfg)}</div>
      <div class="stack">
        <label class="check" style="align-items: start"><input id="cfgDeleteSource" type="checkbox" />
          <span>Delete the long video once its clips are made<br /><span class="small muted" style="font-weight: 400">Saves space, but editing a clip later downloads it again.</span></span></label>
        <div class="between">
          <div><div class="strong">Downloaded videos</div><div id="cacheSizeText" class="small muted">Measuring</div></div>
          <button type="button" onclick="clearDownloadCache()" class="btn-danger">Delete them</button>
        </div>
      </div>
    </div>`;
  openModal('Settings', body,
    '<button onclick="closeModal()" class="btn-secondary">Cancel</button><button onclick="saveSettings()" class="btn-primary">Save</button>');
  document.getElementById('cfgAiProvider').value = cfg.ai_provider || 'heuristic';
  document.getElementById('cfgGroqModel').value = cfg.groq_model;
  document.getElementById('cfgOllamaUrl').value = cfg.ollama_url || '';
  document.getElementById('cfgOllamaModel').value = cfg.ollama_model || '';
  document.getElementById('cfgGeminiModel').value = cfg.gemini_model;
  document.getElementById('cfgDeleteSource').checked = cfg.delete_source_after_render === 'true';
  toggleProviderFields();
  refreshCacheSize();
}

function toggleProviderFields() {
  const p = document.getElementById('cfgAiProvider').value;
  document.getElementById('groqFields').classList.toggle('hidden', p !== 'groq');
  document.getElementById('ollamaFields').classList.toggle('hidden', p !== 'ollama');
  document.getElementById('geminiFields').classList.toggle('hidden', p !== 'gemini');
}

async function saveSettings() {
  const payload = {
    ai_provider: document.getElementById('cfgAiProvider').value,
    groq_model: document.getElementById('cfgGroqModel').value,
    ollama_url: document.getElementById('cfgOllamaUrl').value.trim(),
    ollama_model: document.getElementById('cfgOllamaModel').value.trim(),
    gemini_model: document.getElementById('cfgGeminiModel').value,
    delete_source_after_render: document.getElementById('cfgDeleteSource').checked ? 'true' : 'false',
    clear: [...pendingClears],
  };
  // Emptied plain fields are cleared (fall back to env/default) instead of silently kept.
  for (const [k, id] of [['ollama_url', 'cfgOllamaUrl'], ['ollama_model', 'cfgOllamaModel']]) {
    if (!document.getElementById(id).value.trim()) { payload.clear.push(k); delete payload[k]; }
  }
  for (const f of SECRET_FIELDS) {
    const v = document.getElementById(`cfg_${f.key}`)?.value.trim();
    if (v) payload[f.key] = v;
  }
  try {
    await api('/api/config', { method: 'POST', body: payload });
    closeModal();
    toast('Settings saved', 'ok');
    await checkHealth();
    await loadBufferChannels(false);
  } catch (err) { toast(err.message, 'error'); }
}

function formatBytes(bytes) {
  if (!bytes) return '0 MB';
  const mb = bytes / (1024 * 1024);
  return mb >= 1024 ? `${(mb / 1024).toFixed(2)} GB` : `${mb.toFixed(1)} MB`;
}

async function refreshCacheSize() {
  const el = document.getElementById('cacheSizeText');
  try {
    const data = await api('/api/cache/downloads');
    el.textContent = `${formatBytes(data.total_bytes)} across ${data.files_count} file(s)`;
  } catch { el.textContent = 'Unavailable'; }
}

async function clearDownloadCache() {
  const data = await api('/api/cache/downloads', { method: 'DELETE' });
  document.getElementById('cacheSizeText').textContent = `Cleared ${formatBytes(data.freed_bytes)} (${data.deleted_files} files)`;
}
