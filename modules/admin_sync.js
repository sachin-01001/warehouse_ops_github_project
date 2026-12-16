// Dedicated Module: Auth, Admin Panel, Custom Work Subheads & Cloud Sync
// Connected to index.html

window.WhOps = (() => {
  const STORAGE = {
    AUTH_USERS: 'wh_gh_auth_users_v2',
    SESSION: 'wh_gh_session_v2',
    AUDIT_LOGS: 'wh_gh_audit_logs_v2',
    STOCK_MASTER: 'wh_gh_stock_master_v1',
    STOCK_FILE: 'wh_gh_stock_file_v1',
    STOCK_SCANS: 'wh_gh_stock_scans_v1',
    BOXES: 'wh_gh_boxes_v1',
    FILE: 'wh_gh_file_v1',
    SAVED: 'wh_gh_saved_v1',
    ACTIVE: 'wh_gh_active_v1',
    DRAFTS: 'wh_gh_drafts_v1',
    MODULE: 'wh_gh_active_module_v2',
    WORK_SUBHEADS: 'wh_gh_work_subheads_v1',
    SETTINGS: 'wh_gh_settings_v1'
  };

  const BUILTIN_WORKS = [
    { key: 'extractor', label: 'Book Extractor & USPS', file: 'builtin', desc: 'Existing ISBN, Link, PDF & USPS Tracking' },
    { key: 'packing', label: 'ISBN Packing & Stock', file: 'builtin', desc: 'Stock master, bulk paste, strict ISBN scan & manual edit' },
    { key: 'box_qc', label: 'Box QC Scanner', file: 'builtin', desc: 'Box series lookup & ISBN/FNSKU case verification' },
    { key: 'check_z', label: 'Check (Col Z)', file: 'builtin', desc: 'Column Z flagged boxes status' },
    { key: 'cloud_files', label: 'Data Cloud & Backup', file: 'builtin', desc: 'File storage & Google Drive folder backup' },
    { key: 'cloud_files', label: 'Data Cloud Storage', file: 'builtin', desc: 'Upload files and download from any device/system' }
  ];

  // Default passwords: admin -> admin123 | packer1 -> 123456
  const SEED_USERS = {
    admin: {
      username: 'admin',
      name: 'Sachin (Admin)',
      role: 'ADMIN',
      allowedWorks: ['*'],
      passHash: '240be518fabd2724ddb6f04eeb1da5967448d7e831c08c8fa822809f74c720a9',
      active: true,
      createdAt: '2026-12-16'
    },
    packer1: {
      username: 'packer1',
      name: 'Packer 01',
      role: 'PACKER',
      allowedWorks: ['extractor', 'packing', 'box_qc', 'check_z'],
      passHash: '8d969eef6ecad3c29a3a629280e686cf0c3f5d5a86aff3ca12020c923adc6c92',
      active: true,
      createdAt: '2026-12-16'
    }
  };

  let authUsers = {};
  let currentUser = null;
  let auditLogs = [];
  let workSubheads = [...BUILTIN_WORKS];
  let activeModule = 'extractor';

  let stockMaster = {};
  let stockFile = 'No stock file uploaded';
  let stockScans = [];
  let lastDeletedStockScan = null;
  let editingIsbn = null;

  let boxesMap = {};
  let fileName = 'No packing sheet uploaded';
  let savedQc = {};
  let activeSeries = '';
  let drafts = {};

  let settings = {
    syncProvider: 'auto',
    gasUrl: '',
    gasKey: '',
    ghRepo: '',
    ghBranch: 'main',
    ghToken: '',
    room: 'DEFAULT',
    autoSync: true,
    delayMs: 2500,
    voice: true,
    vibrate: true
  };

  let activeQr = null;
  let activeCamMode = null;
  let torchOn = false;
  let torchSupported = false;
  let lastScanCode = '';
  let lastScanTimestamp = 0;
  let cooldownInterval = null;
  let autoPushTimer = null;
  let autoPullInterval = null;
  let isSyncingNow = false;
  let lastRemoteUpdatedAt = '';
  const pendingFrameReads = {};

  const bcChannel = ('BroadcastChannel' in window) ? new BroadcastChannel('wh_ops_gh_channel_v2') : null;
  if (bcChannel) {
    bcChannel.onmessage = (ev) => {
      if (ev.data && ev.data.type === 'DATA_UPDATED') reloadAllFromStorage();
    };
  }

  const DB_NAME = 'wh_ops_large_db_v1';
  const STORE_NAME = 'large_datasets';

  function openLargeDb() {
    return new Promise((resolve, reject) => {
      if (!('indexedDB' in window)) return reject(new Error('No IndexedDB'));
      const req = indexedDB.open(DB_NAME, 1);
      req.onupgradeneeded = () => {
        if (!req.result.objectStoreNames.contains(STORE_NAME)) req.result.createObjectStore(STORE_NAME);
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }

  async function idbSetLarge(key, val) {
    try {
      const db = await openLargeDb();
      await new Promise((resolve) => {
        const tx = db.transaction(STORE_NAME, 'readwrite');
        tx.objectStore(STORE_NAME).put(val, key);
        tx.oncomplete = resolve;
        tx.onerror = resolve;
      });
    } catch (_) {}
    try { localStorage.setItem(key, JSON.stringify(val)); } catch (_) {}
  }

  async function idbGetLarge(key, fallback = {}) {
    try {
      const db = await openLargeDb();
      const res = await new Promise((resolve) => {
        const tx = db.transaction(STORE_NAME, 'readonly');
        const req = tx.objectStore(STORE_NAME).get(key);
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => resolve(undefined);
      });
      if (res && typeof res === 'object') return res;
    } catch (_) {}
    try {
      const ls = localStorage.getItem(key);
      if (ls) return JSON.parse(ls);
    } catch (_) {}
    return fallback;
  }

  async function idbDeleteLarge(key) {
    try {
      const db = await openLargeDb();
      await new Promise((resolve) => {
        const tx = db.transaction(STORE_NAME, 'readwrite');
        tx.objectStore(STORE_NAME).delete(key);
        tx.oncomplete = resolve;
        tx.onerror = resolve;
      });
    } catch (_) {}
    try { localStorage.removeItem(key); } catch (_) {}
  }

  function normalizeCode(v) {
    if (v === null || v === undefined) return '';
    if (typeof v === 'number' && Number.isFinite(v)) return String(Math.round(v)).trim().toUpperCase();
    return String(v).trim().toUpperCase().replace(/[^0-9A-Z_-]/g, '');
  }

  function isValidISBN13(digits) {
    if (!/^\d{13}$/.test(digits)) return false;
    if (!digits.startsWith('978') && !digits.startsWith('979')) return false;
    let sum = 0;
    for (let i = 0; i < 12; i++) sum += parseInt(digits[i], 10) * (i % 2 === 0 ? 1 : 3);
    return ((10 - (sum % 10)) % 10) === parseInt(digits[12], 10);
  }

  function isValidISBN10(code10) {
    if (!/^\d{9}[\dX]$/.test(code10)) return false;
    let sum = 0;
    for (let i = 0; i < 9; i++) sum += parseInt(code10[i], 10) * (10 - i);
    sum += (code10[9] === 'X' ? 10 : parseInt(code10[9], 10));
    return (sum % 11) === 0;
  }

  function parseStrictIsbn(raw) {
    const code = normalizeCode(raw);
    if (!code) return { valid: false, code: '', reason: 'Empty ISBN' };
    const dOnly = code.replace(/[^0-9]/g, '');
    const dAndX = code.replace(/[^0-9X]/g, '');
    if (/^\d+$/.test(code) && code.length < 10) {

  window.AdminSyncModule = {
    handleLogin, logoutUser, switchMainModule,
    renderNewUserWorkPermissions, handleCreateUser, toggleUserStatus, deleteUserAccount,
    handleAddWorkSubhead, removeWorkSubhead, downloadStarterWorkTemplate,
    exportAuditExcel, clearAuditLogs,
    toggleCam, toggleTorch, toggleSyncModal, updateSettings, pushToCloud, pullFromCloud,
    reloadAllFromStorage, validateMax300MB, normalizeCode, parseStrictIsbn,
    confirmStableCameraRead, canAcceptScan, triggerFeedback, notifyPeers, idbSetLarge, idbGetLarge, idbDeleteLarge
  };

  window.WhOps = {
    handleLogin, logoutUser, switchMainModule,
    handleStockUpload: (...a) => window.PackingModule.handleStockUpload(...a),
    clearStockMaster: (...a) => window.PackingModule.clearStockMaster(...a),
    applyBulkStockPaste: (...a) => window.PackingModule.applyBulkStockPaste(...a),
    handleStockManual: (...a) => window.PackingModule.handleStockManual(...a),
    openEditModal: (...a) => window.PackingModule.openEditModal(...a),
    closeEditModal: (...a) => window.PackingModule.closeEditModal(...a),
    saveManualIsbnEdit: (...a) => window.PackingModule.saveManualIsbnEdit(...a),
    removeStockScan: (...a) => window.PackingModule.removeStockScan(...a),
    undoLastStockDelete: (...a) => window.PackingModule.undoLastStockDelete(...a),
    clearStockScans: (...a) => window.PackingModule.clearStockScans(...a),
    copyStockOk: (...a) => window.PackingModule.copyStockOk(...a),
    exportStockExcel: (...a) => window.PackingModule.exportStockExcel(...a),
    handleSheetUpload: (...a) => window.BoxQcModule.handleSheetUpload(...a),
    clearQcData: (...a) => window.BoxQcModule.clearQcData(...a),
    previewPasteColumns: (...a) => window.BoxQcModule.previewPasteColumns(...a),
    applyPastedPackingSheet: (...a) => window.BoxQcModule.applyPastedPackingSheet(...a),
    selectChip: (...a) => window.BoxQcModule.selectChip(...a),
    openBox: (...a) => window.BoxQcModule.openBox(...a),
    toggleActiveBoxCheckStatus: (...a) => window.BoxQcModule.toggleActiveBoxCheckStatus(...a),
    handleScanSubmit: (...a) => window.BoxQcModule.handleScanSubmit(...a),
    removeBoxScan: (...a) => window.BoxQcModule.removeBoxScan(...a),
    resetBoxScans: (...a) => window.BoxQcModule.resetBoxScans(...a),
    saveBoxQc: (...a) => window.BoxQcModule.saveBoxQc(...a),
    exportQcExcel: (...a) => window.BoxQcModule.exportQcExcel(...a),
    exportCheckStatusExcel: (...a) => window.CheckZModule.exportCheckStatusExcel(...a),
    renderNewUserWorkPermissions, handleCreateUser, toggleUserStatus, deleteUserAccount,
    handleAddWorkSubhead, removeWorkSubhead, downloadStarterWorkTemplate,
    exportAuditExcel, clearAuditLogs,
    toggleCam, toggleTorch, toggleSyncModal, updateSettings, pushToCloud, pullFromCloud
  };
})();
