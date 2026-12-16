// Dedicated Module: Data Cloud Storage & Google Drive Local Folder Backup
// Connected to index.html
window.CloudBackupModule = (() => {
  let cloudFilesCache = [];

  function getApiBase() {
    const inp = document.getElementById('helperUrl');
    return (inp && inp.value && inp.value.trim())
      ? inp.value.trim().replace(/\/+$/, '')
      : 'http://127.0.0.1:8000';
  }

  function formatBytes(bytes) {
    const n = Number(bytes) || 0;
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  }

  function esc(str) {
    return String(str || '').replace(/[&<>"']/g, m => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[m]));
  }

  async function loadBackupConfig() {
    const base = getApiBase();
    try {
      const res = await fetch(`${base}/api/cloud-backup/config`);
      if (!res.ok) return;
      const data = await res.json();
      const inp = document.getElementById('whGdriveBackupPath');
      if (inp) inp.value = data.gdrive_backup_path || '';
    } catch (_) {}
  }

  async function saveBackupConfig() {
    const base = getApiBase();
    const gdrivePath = (document.getElementById('whGdriveBackupPath')?.value || '').trim();
    const statusEl = document.getElementById('whCloudUploadStatus');
    try {
      const res = await fetch(`${base}/api/cloud-backup/config`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ gdrive_backup_path: gdrivePath }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      if (statusEl) {
        statusEl.textContent = gdrivePath
          ? `Google Drive Sync Folder Saved ✓ (${gdrivePath})`
          : 'Google Drive Sync Folder Cleared';
      }
    } catch (err) {
      alert('Failed to save backup folder path: ' + err.message);
    }
  }

  async function createFullBackupSnapshot() {
    const base = getApiBase();
    const statusEl = document.getElementById('whCloudUploadStatus');
    const room = (localStorage.getItem('wh_room_v1') || 'DEFAULT').toUpperCase();
    const stateDump = JSON.stringify({
      exportedAt: new Date().toISOString(),
      localStorage: { ...localStorage },
    });

    const fd = new FormData();
    fd.append('room', room);
    fd.append('created_by', 'Operator');
    fd.append('state_json', stateDump);

    if (statusEl) statusEl.textContent = 'Creating full ZIP backup snapshot...';
    try {
      const res = await fetch(`${base}/api/cloud-backup/snapshot`, { method: 'POST', body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      if (statusEl) statusEl.textContent = `Backup Created ✓ ${data.file.name}`;
      await refreshCloudFiles();
    } catch (err) {
      if (statusEl) statusEl.textContent = `Backup failed: ${err.message}`;
      alert('Backup creation failed: ' + err.message);
    }
  }

  async function refreshCloudFiles() {
    const base = getApiBase();
    const room = (localStorage.getItem('wh_room_v1') || 'DEFAULT').toUpperCase();
    const roomLbl = document.getElementById('whCloudActiveRoom');
    if (roomLbl) roomLbl.textContent = room;
    await loadBackupConfig();
    await checkGdriveApiStatus();
    try {
      const res = await fetch(`${base}/api/cloud-files?room=${encodeURIComponent(room)}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      cloudFilesCache = Array.isArray(data.files) ? data.files : [];
      renderCloudFilesList();
    } catch (err) {
      const st = document.getElementById('whCloudUploadStatus');
      if (st) st.textContent = `Server offline (${base}): ${err.message}`;
    }
  }

  function renderCloudFilesList() {
    const q = (document.getElementById('whCloudSearchInput')?.value || '').trim().toLowerCase();
    const listEl = document.getElementById('whCloudFilesList');
    const cntEl = document.getElementById('whCloudFilesCount');
    if (!listEl) return;

    const items = cloudFilesCache.filter(f =>
      !q || String(f.name || '').toLowerCase().includes(q) || String(f.note || '').toLowerCase().includes(q)
    );
    if (cntEl) cntEl.textContent = items.length;

    if (!items.length) {
      listEl.innerHTML = `<div style="color:#64748b; text-align:center; padding:16px;">Abhi koi file ya backup snapshot upload nahi hua hai.</div>`;
      return;
    }

    const base = getApiBase();
    listEl.innerHTML = items.map(f => {
      const dlUrl = `${base}/api/cloud-files/${encodeURIComponent(f.id)}/download`;
      return `
        <div class="wh-item-row">
          <div>
            <strong style="font-family:monospace; color:#38bdf8;">${esc(f.name)}</strong>
            <span class="wh-pill" style="margin-left:6px;">${formatBytes(f.size)}</span>
            ${f.note ? `<span class="wh-pill" style="margin-left:4px; color:#fbbf24;">${esc(f.note)}</span>` : ''}
            <div style="font-size:0.74rem; color:#94a3b8; margin-top:2px;">
              By: ${esc(f.uploaded_by || 'Operator')} • ${esc(String(f.uploaded_at || '').replace('T', ' ').slice(0, 19))}
            </div>
          </div>
          <div class="wh-row">
            <a class="wh-btn wh-btn-blue" href="${dlUrl}" download="${esc(f.name)}" target="_blank" rel="noopener">⬇️ Download</a>
            <button type="button" class="wh-btn wh-btn-red" onclick="CloudBackupModule.deleteCloudFile('${esc(f.id)}')">🗑️</button>
          </div>
        </div>
      `;
    }).join('');
  }

  async function handleCloudFileUpload(e) {
    e.preventDefault();
    const fileInput = document.getElementById('whCloudFileInput');
    const noteInput = document.getElementById('whCloudFileNote');
    const statusEl = document.getElementById('whCloudUploadStatus');
    const file = fileInput?.files?.[0];
    if (!file) return alert('Pehle ek file select karein.');

    const base = getApiBase();
    const fd = new FormData();
    fd.append('file', file);
    fd.append('room', (localStorage.getItem('wh_room_v1') || 'DEFAULT').toUpperCase());
    fd.append('uploaded_by', 'Operator');
    fd.append('note', (noteInput?.value || '').trim());

    if (statusEl) statusEl.textContent = `Uploading ${file.name}...`;
    try {
      const res = await fetch(`${base}/api/cloud-files/upload`, { method: 'POST', body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      if (fileInput) fileInput.value = '';
      if (noteInput) noteInput.value = '';
      if (statusEl) statusEl.textContent = `Uploaded ✓ ${file.name} (${formatBytes(file.size)})`;
      await refreshCloudFiles();
    } catch (err) {
      if (statusEl) statusEl.textContent = `Upload failed: ${err.message}`;
    }
  }

  async function deleteCloudFile(fileId) {
    if (!confirm('Is file ko cloud storage se delete karna hai?')) return;
    const base = getApiBase();
    const res = await fetch(`${base}/api/cloud-files/${encodeURIComponent(fileId)}`, { method: 'DELETE' });
    if (res.ok) await refreshCloudFiles();
  }


  async function checkGdriveApiStatus() {
    const base = getApiBase();
    const badge = document.getElementById('whGdriveApiStatusBadge');
    const info = document.getElementById('whGdriveApiAccountInfo');
    if (!badge) return;
    try {
      const res = await fetch(`${base}/api/gdrive-api/status`);
      const data = await res.json();
      if (data.connected) {
        badge.textContent = '🟢 Connected';
        badge.style.color = '#34d399';
        if (info) info.textContent = `Account: ${data.email || 'Connected'} • Folder: ${data.folder_name}`;
      } else if (data.has_credentials_json) {
        badge.textContent = '🟡 Ready to Connect';
        badge.style.color = '#fbbf24';
        if (info) info.textContent = 'credentials.json loaded. Click "Connect My Google Drive".';
      } else {
        badge.textContent = '⚪ Not Connected';
        badge.style.color = '#94a3b8';
        if (info) info.textContent = 'Step 1: Upload credentials.json from Google Cloud Console.';
      }
    } catch (_) {
      badge.textContent = '🔴 Server Offline';
      badge.style.color = '#fb7185';
    }
  }

  async function uploadGdriveCredentials(e) {
    e.preventDefault();
    const inp = document.getElementById('whGdriveCredsFile');
    const file = inp?.files?.[0];
    if (!file) return alert('Pehle credentials.json select karein.');
    const fd = new FormData();
    fd.append('file', file);
    const res = await fetch(`${getApiBase()}/api/gdrive-api/upload-credentials`, { method: 'POST', body: fd });
    const data = await res.json();
    if (!res.ok) return alert(data.error || 'Upload failed');
    if (inp) inp.value = '';
    await checkGdriveApiStatus();
    alert('credentials.json saved! Ab "Connect My Google Drive" button click karein.');
  }

  async function connectGdriveApi() {
    const statusEl = document.getElementById('whCloudUploadStatus');
    if (statusEl) statusEl.textContent = 'Opening Google OAuth login in browser...';
    try {
      const res = await fetch(`${getApiBase()}/api/gdrive-api/connect`, { method: 'POST' });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      if (statusEl) statusEl.textContent = `Google Drive Connected ✓ (${data.email})`;
      await checkGdriveApiStatus();
    } catch (err) {
      if (statusEl) statusEl.textContent = `Connect failed: ${err.message}`;
      alert('Google Drive Connect Failed: ' + err.message);
    }
  }

  async function disconnectGdriveApi() {
    await fetch(`${getApiBase()}/api/gdrive-api/disconnect`, { method: 'POST' });
    await checkGdriveApiStatus();
  }

  async function backupToGdriveApiNow() {
    const base = getApiBase();
    const statusEl = document.getElementById('whCloudUploadStatus');
    const room = (localStorage.getItem('wh_room_v1') || 'DEFAULT').toUpperCase();
    const stateDump = JSON.stringify({
      exportedAt: new Date().toISOString(),
      localStorage: { ...localStorage },
    });
    const fd = new FormData();
    fd.append('room', room);
    fd.append('created_by', 'Operator');
    fd.append('state_json', stateDump);
    if (statusEl) statusEl.textContent = 'Uploading ZIP snapshot to Google Drive API...';
    try {
      const res = await fetch(`${base}/api/gdrive-api/backup-now`, { method: 'POST', body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      const link = data.gdrive_api?.webViewLink ? ` (Saved in Google Drive ✓)` : '';
      if (statusEl) statusEl.textContent = `Backup Done: ${data.file.name}${link}`;
      await refreshCloudFiles();
      await checkGdriveApiStatus();
    } catch (err) {
      alert('Drive API backup failed: ' + err.message);
    }
  }

  return {
    checkGdriveApiStatus,
    uploadGdriveCredentials,
    connectGdriveApi,
    disconnectGdriveApi,
    backupToGdriveApiNow,
    refreshCloudFiles,
    renderCloudFilesList,
    handleCloudFileUpload,
    deleteCloudFile,
    saveBackupConfig,
    createFullBackupSnapshot,
  };
})();
