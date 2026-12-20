/**
 * Warehouse Ops - cloud sync backend (Google Apps Script).  NO GitHub token / API needed.
 *
 * SETUP (once):
 *  1. script.google.com -> New project -> paste this whole file as Code.gs.
 *  2. Change SECRET below to a long random string (only you know it).
 *  3. Deploy -> New deployment -> type "Web app" -> Execute as: Me -> Who has access: Anyone -> Deploy.
 *  4. Authorize when asked. Copy the "Web app URL" (ends with /exec).
 *  5. In the app: login as ADMIN -> Admin tab -> Cloud Sync -> paste URL + SECRET -> Enable.
 *  After EVERY code change here: Deploy -> Manage deployments -> edit -> New version.
 *
 * Data is stored as JSON files in YOUR Google Drive (wh_sync_<collection>.json). Last write wins per record.
 */
const SECRET = '4971349005b24f51bd8922878dcc980413582d373456';
const COLLS = ['users', 'boxes', 'isbnchk', 'packing', 'rows', 'stock'];
const LIMIT_ITEMS = 4000;            // max records returned per collection per call
const LIMIT_BYTES = 2500000;         // max approx response size per collection per call

/** Ek baar RUN karein (function dropdown me authorizeOnce chunke): ye Google Drive ki permission maangta hai. */
function authorizeOnce() {
  const f = DriveApp.createFile('wh_sync_authcheck.txt', 'ok');
  f.setTrashed(true);
  PropertiesService.getScriptProperties().getKeys();
  Logger.log('Drive permission OK');
}

function doGet() {
  return json_({ ok: true, service: 'warehouse-sync', note: 'POST only. Service is running.' });
}

function doPost(e) {
  const lock = LockService.getScriptLock();
  try {
    lock.waitLock(30000);
  } catch (err) {
    return json_({ ok: false, error: 'busy, retry' });
  }
  try {
    const req = JSON.parse((e && e.postData && e.postData.contents) || '{}');
    if (!SECRET || SECRET === 'CHANGE_ME_TO_A_LONG_RANDOM_SECRET') return json_({ ok: false, error: 'Code.gs me SECRET change karein' });
    if (req.key !== SECRET) return json_({ ok: false, error: 'wrong key' });
    if (req.action === 'ping') return json_({ ok: true, seq: seqs_(), time: new Date().toISOString() });
    if (req.action === 'reset') return json_(reset_());
    return json_(sync_(req));
  } catch (err) {
    return json_({ ok: false, error: String(err && err.message || err) });
  } finally {
    lock.releaseLock();
  }
}

function sync_(req) {
  const props = PropertiesService.getScriptProperties();
  const out = { ok: true, seq: {}, changes: {}, more: {} };
  COLLS.forEach(function (coll) {
    const pushObj = (req.push && req.push[coll]) || null;
    const pushedIds = {};
    let store = null;
    let seq = Number(props.getProperty('seq_' + coll) || 0);
    let since = Number((req.since && req.since[coll]) || 0);

    if (pushObj) {
      const ids = Object.keys(pushObj);
      if (ids.length) {
        store = load_(coll);
        seq = store.seq;
        ids.forEach(function (id) {
          const r = pushObj[id];
          seq++;
          store.items[id] = r && r.d ? { d: 1, s: seq } : { v: r.v, s: seq };
          pushedIds[id] = true;
        });
        store.seq = seq;
        save_(coll, store);
      }
    }
    if (since > seq) since = 0;           // cloud was reset -> send everything
    if (seq > since) {
      if (!store) store = load_(coll);
      const list = [];
      Object.keys(store.items).forEach(function (id) {
        const it = store.items[id];
        if (it.s > since && !pushedIds[id]) list.push([it.s, id, it]);
      });
      list.sort(function (a, b) { return a[0] - b[0]; });
      const ch = {};
      let bytes = 0, n = 0, lastS = since, truncated = false;
      for (let i = 0; i < list.length; i++) {
        const row = list[i];
        const rec = row[2].d ? { d: 1 } : { v: row[2].v };
        const sz = JSON.stringify(rec).length + row[1].length;
        if (n >= LIMIT_ITEMS || (bytes + sz > LIMIT_BYTES && n > 0)) { truncated = true; break; }
        ch[row[1]] = rec; bytes += sz; n++; lastS = row[0];
      }
      if (n) out.changes[coll] = ch;
      if (truncated) { out.seq[coll] = lastS; out.more[coll] = true; } else { out.seq[coll] = seq; }
    } else {
      out.seq[coll] = seq;
    }
  });
  return out;
}

/* ---------- storage: one JSON file per collection in Drive ---------- */
function file_(coll) {
  const props = PropertiesService.getScriptProperties();
  const id = props.getProperty('file_' + coll);
  if (id) { try { return DriveApp.getFileById(id); } catch (e) { /* recreate below */ } }
  const f = DriveApp.createFile('wh_sync_' + coll + '.json', JSON.stringify({ seq: 0, items: {} }), MimeType.PLAIN_TEXT);
  props.setProperty('file_' + coll, f.getId());
  return f;
}
function load_(coll) {
  try {
    const o = JSON.parse(file_(coll).getBlob().getDataAsString());
    if (o && o.items) return o;
  } catch (e) { /* fall through */ }
  return { seq: 0, items: {} };
}
function save_(coll, obj) {
  file_(coll).setContent(JSON.stringify(obj));
  PropertiesService.getScriptProperties().setProperty('seq_' + coll, String(obj.seq));
}
function seqs_() {
  const props = PropertiesService.getScriptProperties();
  const o = {};
  COLLS.forEach(function (c) { o[c] = Number(props.getProperty('seq_' + c) || 0); });
  return o;
}
function reset_() {
  COLLS.forEach(function (c) { save_(c, { seq: 0, items: {} }); });
  return { ok: true, reset: true };
}
function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
