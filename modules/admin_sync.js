// modules/admin_sync.js
window.WhOps = (() => {
  const BUILTIN_WORKS = [
    { key: 'extractor', label: 'Extractor Studio', file: 'builtin', desc: 'ISBN, Link, PDF & USPS extraction tools' },
    { key: 'packing', label: 'ISBN Packing & Stock', file: 'builtin', desc: 'Stock master, camera/manual ISBN scan & Excel export' },
    { key: 'box_qc', label: 'Box QC Scanner', file: 'builtin', desc: 'Packing sheet verification & Box QC report' },
    { key: 'check_z', label: 'Check (Col Z)', file: 'builtin', desc: 'Boxes flagged as Check in Column Z' }
  ];

  async function handleLogin(event) {
    if (event && typeof event.preventDefault === 'function') event.preventDefault();
    const userEl = document.getElementById('whLoginUser') || document.getElementById('loginUser');
    const passEl = document.getElementById('whLoginPass') || document.getElementById('loginPass');
    const errEl = document.getElementById('whLoginError') || document.getElementById('loginError');

    if (errEl) errEl.textContent = '';

    if (window.StandaloneAuth && typeof window.StandaloneAuth.login === 'function') {
      const res = await window.StandaloneAuth.login(userEl ? userEl.value : '', passEl ? passEl.value : '');
      if (!res.ok) {
        if (errEl) errEl.textContent = res.message || 'Login failed.';
        return false;
      }
      const gate = document.getElementById('whAuthGate');
      if (gate) gate.classList.add('wh-hidden');
      if (typeof renderAdminPanel === 'function') renderAdminPanel();
      if (typeof switchMainModule === 'function') switchMainModule('extractor');
      return true;
    }

    if (errEl) errEl.textContent = 'Auth module loaded nahi hai.';
    return false;
  }

  function logout() {
    if (window.StandaloneAuth && typeof window.StandaloneAuth.logout === 'function') {
      window.StandaloneAuth.logout();
    }
    const gate = document.getElementById('whAuthGate');
    if (gate) gate.classList.remove('wh-hidden');
  }

  function switchMainModule(modKey) {
    const sections = document.querySelectorAll('[id^="whSec_"]');
    sections.forEach(sec => sec.classList.add('wh-hidden'));

    const target = document.getElementById('whSec_' + modKey);
    if (target) target.classList.remove('wh-hidden');

    if (modKey === 'cloud_files' && window.CloudBackupModule && typeof window.CloudBackupModule.refreshCloudFiles === 'function') {
      window.CloudBackupModule.refreshCloudFiles();
    }
    if (modKey === 'admin' && typeof renderAdminPanel === 'function') {
      renderAdminPanel();
    }
  }

  function renderAdminPanel() {
    // Yahan apna existing renderAdminPanel logic rakhein
  }

  async function handleCreateUser(event) {
    if (event && typeof event.preventDefault === 'function') event.preventDefault();
    // Yahan apna existing handleCreateUser logic rakhein
  }

  function toggleUserStatus(username) {
    // Yahan apna existing toggleUserStatus logic rakhein
  }

  function deleteUserAccount(username) {
    // Yahan apna existing deleteUserAccount logic rakhein
  }

  function toggleCam() {
    // Yahan apna existing toggleCam logic rakhein
  }

  function toggleTorch() {
    // Yahan apna existing toggleTorch logic rakhein
  }

  function toggleSyncModal() {
    const modal = document.getElementById('whSyncModal') || document.getElementById('syncModal');
    if (modal) modal.classList.toggle('wh-hidden');
  }

  function updateSettings() {
    // Yahan apna existing updateSettings logic rakhein
  }

  async function pushToCloud() {
    // Yahan apna existing pushToCloud logic rakhein
  }

  async function pullFromCloud() {
    // Yahan apna existing pullFromCloud logic rakhein
  }

  return {
    BUILTIN_WORKS,
    handleLogin,
    logout,
    switchMainModule,
    renderAdminPanel,
    handleCreateUser,
    toggleUserStatus,
    deleteUserAccount,
    toggleCam,
    toggleTorch,
    toggleSyncModal,
    updateSettings,
    pushToCloud,
    pullFromCloud
  };
})();
