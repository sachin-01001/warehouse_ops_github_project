// modules/auth_module.js
// Browser-based SHA-256 Authentication (Independent of local Python server)

window.StandaloneAuth = (() => {
  const USERS_KEY = 'wh_auth_users_v1';
  const SESSION_KEY = 'wh_auth_session_v1';

  async function sha256Hex(plainText) {
    const data = new TextEncoder().encode(String(plainText || ''));
    if (window.crypto && window.crypto.subtle) {
      const buf = await window.crypto.subtle.digest('SHA-256', data);
      return Array.from(new Uint8Array(buf))
        .map(b => b.toString(16).padStart(2, '0'))
        .join('');
    }
    // Fallback if non-HTTPS/file context restricts crypto.subtle
    let h = 2166136261;
    for (let i = 0; i < data.length; i++) {
      h ^= data[i];
      h = Math.imul(h, 16777619);
    }
    return (h >>> 0).toString(16).padStart(8, '0');
  }

  async function buildDefaultUsers() {
    return {
      admin: {
        username: 'admin',
        name: 'Administrator',
        role: 'ADMIN',
        canUploadFiles: true,
        allowedWorks: ['*'],
        passHash: await sha256Hex('admin123'),
        active: true
      },
      packer1: {
        username: 'packer1',
        name: 'Packer 1',
        role: 'OPERATOR',
        canUploadFiles: true,
        allowedWorks: ['extractor', 'packing', 'box_qc', 'check_z'],
        passHash: await sha256Hex('123456'),
        active: true
      }
    };
  }

  async function ensureUsersLoaded() {
    try {
      const raw = localStorage.getItem(USERS_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === 'object' && Object.keys(parsed).length > 0) {
          return parsed;
        }
      }
    } catch (_) {}
    const seeded = await buildDefaultUsers();
    try { localStorage.setItem(USERS_KEY, JSON.stringify(seeded)); } catch (_) {}
    return seeded;
  }

  async function login(usernameInput, passwordInput) {
    const username = String(usernameInput || '').trim().toLowerCase();
    const password = String(passwordInput || '');
    if (!username || !password) {
      return { ok: false, message: 'User ID aur password darj karein.' };
    }

    const users = await ensureUsersLoaded();
    const user = users[username];
    if (!user || user.active === false) {
      return { ok: false, message: 'Invalid credentials ya account inactive hai.' };
    }

    const inputHash = await sha256Hex(password);
    if (inputHash !== user.passHash) {
      return { ok: false, message: 'Invalid credentials.' };
    }

    const session = {
      username: user.username,
      name: user.name || user.username,
      role: user.role || 'OPERATOR',
      canUploadFiles: user.role === 'ADMIN' ? true : user.canUploadFiles !== false,
      allowedWorks: Array.isArray(user.allowedWorks) ? user.allowedWorks : ['extractor', 'packing', 'box_qc', 'check_z'],
      loggedInAt: new Date().toISOString()
    };

    try { localStorage.setItem(SESSION_KEY, JSON.stringify(session)); } catch (_) {}
    window.currentUser = session;
    return { ok: true, user: session };
  }

  function getSession() {
    try {
      const raw = localStorage.getItem(SESSION_KEY);
      if (!raw) return null;
      const s = JSON.parse(raw);
      if (s && s.username) {
        window.currentUser = s;
        return s;
      }
    } catch (_) {}
    return null;
  }

  function logout() {
    try { localStorage.removeItem(SESSION_KEY); } catch (_) {}
    window.currentUser = null;
  }

  async function resetDefaultUsers() {
    const seeded = await buildDefaultUsers();
    try { localStorage.setItem(USERS_KEY, JSON.stringify(seeded)); } catch (_) {}
    return seeded;
  }

  return {
    sha256Hex,
    ensureUsersLoaded,
    login,
    getSession,
    logout,
    resetDefaultUsers
  };
})();
