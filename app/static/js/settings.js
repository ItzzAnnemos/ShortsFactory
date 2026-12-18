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
      <label class="lbl flex items-center justify-between"><span>${f.label}</span>
        <a href="${f.link}" target="_blank" rel="noopener" class="text-violet-400 hover:underline">Get key</a></label>
      <div class="flex gap-2">
        <input id="cfg_${f.key}" type="password" autocomplete="off" placeholder="Leave blank to keep the current key" class="inp" />
        ${canClear ? `<button type="button" onclick="markClear('${f.key}', this)" class="btn-danger shrink-0">Clear</button>` : ''}
      </div>
      <p class="mt-1 text-[11px] text-zinc-500" id="cfgStatus_${f.key}">${status}${has && source === 'env' ? ' — remove it from .env to clear' : ''}</p>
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
    <div class="space-y-4">
      <div>
        <label class="lbl">Clip Analyzer Engine</label>
        <select id="cfgAiProvider" onchange="toggleProviderFields()" class="inp">
          <option value="heuristic">Smart Heatmap + Transcript (Free, Zero API Key)</option>
          <option value="groq">Groq Free Tier (Llama 3.3 70B)</option>
          <option value="ollama">Ollama Local LLM (Offline)</option>
          <option value="gemini">Google Gemini (Free Tier)</option>
        </select>
      </div>
      <div id="groqFields" class="space-y-3 rounded-xl border border-zinc-800 bg-zinc-900/50 p-3">
        ${secretBlock(SECRET_FIELDS[1], cfg)}
        <div><label class="lbl">Groq Model</label>
          <select id="cfgGroqModel" class="inp"><option value="llama-3.3-70b-versatile">llama-3.3-70b-versatile</option><option value="llama-3.1-8b-instant">llama-3.1-8b-instant</option></select></div>
      </div>
      <div id="ollamaFields" class="grid grid-cols-2 gap-3 rounded-xl border border-zinc-800 bg-zinc-900/50 p-3">
        <div><label class="lbl">Ollama URL</label><input id="cfgOllamaUrl" class="inp" /></div>
        <div><label class="lbl">Ollama Model</label><input id="cfgOllamaModel" class="inp" /></div>
      </div>
      <div id="geminiFields" class="space-y-3 rounded-xl border border-zinc-800 bg-zinc-900/50 p-3">
        ${secretBlock(SECRET_FIELDS[0], cfg)}
        <div><label class="lbl">Gemini Model</label>
          <select id="cfgGeminiModel" class="inp"><option value="gemini-3.8-flash">gemini-3.8-flash</option><option value="gemini-3.8-pro">gemini-3.8-pro</option></select></div>
      </div>
      <div class="border-t border-zinc-800 pt-3">${secretBlock(SECRET_FIELDS[2], cfg)}</div>
      <div class="border-t border-zinc-800 pt-3">
        <label class="lbl">Public Video Host (required by Buffer)</label>
        <select id="cfgVideoHost" onchange="toggleCloudinaryFields()" class="inp">
          <option value="catbox">Catbox.moe (zero-config)</option><option value="cloudinary">Cloudinary free tier</option>
        </select>
        <div id="cloudinaryFields" class="mt-3 grid grid-cols-2 gap-3">
          <div><label class="lbl">Cloud Name</label><input id="cfgCloudName" class="inp" /></div>
          <div><label class="lbl">Unsigned Upload Preset</label><input id="cfgUploadPreset" class="inp" /></div>
        </div>
      </div>
      <div class="space-y-3 border-t border-zinc-800 pt-3">
        <label class="flex cursor-pointer items-center justify-between gap-3">
          <span class="text-xs text-zinc-200">Auto-delete long source video after rendering<br /><span class="text-[11px] text-zinc-500">Re-render will re-download it when needed</span></span>
          <input id="cfgDeleteSource" type="checkbox" class="h-4 w-4 accent-violet-500" />
        </label>
        <div class="flex items-center justify-between rounded-xl border border-zinc-800 bg-zinc-900/60 px-3 py-2.5">
          <div><span class="block text-xs text-zinc-300">Download Cache</span><span id="cacheSizeText" class="block text-[11px] text-zinc-500">Calculating...</span></div>
          <button type="button" onclick="clearDownloadCache()" class="btn-danger">Clear Cache</button>
        </div>
      </div>
    </div>`;
  openModal('API & Hosting Settings', body,
    '<button onclick="closeModal()" class="btn-secondary">Cancel</button><button onclick="saveSettings()" class="btn-primary">Save Settings</button>');
  document.getElementById('cfgAiProvider').value = cfg.ai_provider || 'heuristic';
  document.getElementById('cfgGroqModel').value = cfg.groq_model;
  document.getElementById('cfgOllamaUrl').value = cfg.ollama_url || '';
  document.getElementById('cfgOllamaModel').value = cfg.ollama_model || '';
  document.getElementById('cfgGeminiModel').value = cfg.gemini_model;
  document.getElementById('cfgVideoHost').value = cfg.video_host_provider || 'catbox';
  document.getElementById('cfgCloudName').value = cfg.cloudinary_cloud_name || '';
  document.getElementById('cfgUploadPreset').value = cfg.cloudinary_upload_preset || '';
  document.getElementById('cfgDeleteSource').checked = cfg.delete_source_after_render === 'true';
  toggleProviderFields();
  toggleCloudinaryFields();
  refreshCacheSize();
}

function toggleProviderFields() {
  const p = document.getElementById('cfgAiProvider').value;
  document.getElementById('groqFields').classList.toggle('hidden', p !== 'groq');
  document.getElementById('ollamaFields').classList.toggle('hidden', p !== 'ollama');
  document.getElementById('geminiFields').classList.toggle('hidden', p !== 'gemini');
}

function toggleCloudinaryFields() {
  document.getElementById('cloudinaryFields').classList.toggle('hidden', document.getElementById('cfgVideoHost').value !== 'cloudinary');
}

async function saveSettings() {
  const payload = {
    ai_provider: document.getElementById('cfgAiProvider').value,
    groq_model: document.getElementById('cfgGroqModel').value,
    ollama_url: document.getElementById('cfgOllamaUrl').value.trim(),
    ollama_model: document.getElementById('cfgOllamaModel').value.trim(),
    gemini_model: document.getElementById('cfgGeminiModel').value,
    video_host_provider: document.getElementById('cfgVideoHost').value,
    cloudinary_cloud_name: document.getElementById('cfgCloudName').value.trim(),
    cloudinary_upload_preset: document.getElementById('cfgUploadPreset').value.trim(),
    delete_source_after_render: document.getElementById('cfgDeleteSource').checked ? 'true' : 'false',
    clear: [...pendingClears],
  };
  // Emptied plain fields are cleared (fall back to env/default) instead of silently kept.
  for (const [k, id] of [['cloudinary_cloud_name', 'cfgCloudName'], ['cloudinary_upload_preset', 'cfgUploadPreset'], ['ollama_url', 'cfgOllamaUrl'], ['ollama_model', 'cfgOllamaModel']]) {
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
