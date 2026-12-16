// Dedicated Module: ISBN Packing & Stock
// Connected to index.html

window.PackingModule = (() => {
  function getStockEntry(isbn) {
      const raw = stockMaster[isbn];
      if (!raw) return { exists: false, wh2Qty: 0, wh3Qty: 0, sheetQty: 0, manualQty: null, location: '', remark: '', updatedBy: '' };
      if (typeof raw === 'number') {
        return { exists: true, wh2Qty: 0, wh3Qty: 0, sheetQty: raw, manualQty: null, location: '', remark: '', updatedBy: 'Stock Sheet' };
      }
      return {
        exists: true,
        wh2Qty: Number(raw.wh2Qty ?? 0),
        wh3Qty: Number(raw.wh3Qty ?? 0),
        sheetQty: Number(raw.sheetQty ?? 0),
        manualQty: (raw.manualQty !== null && raw.manualQty !== undefined && raw.manualQty !== '') ? Number(raw.manualQty) : null,
        location: raw.location || '',
        remark: raw.remark || '',
        updatedBy: raw.updatedBy || ''
      };
    }

  function getEffectiveQty(entry) {
      return entry.manualQty !== null ? entry.manualQty : entry.sheetQty;
    }

  async function handleStockUpload(e) {
      const file = e.target.files[0];
      e.target.value = '';
      if (!file || !validateMax300MB(file)) return;
      const prog = document.getElementById('whStockUploadProgress');
      prog.classList.remove('wh-hidden');
      prog.textContent = `Reading ${file.name}...`;
  
      const buf = await file.arrayBuffer();
      const wb = XLSX.read(new Uint8Array(buf), { type: 'array', dense: true });
      const rows = XLSX.utils.sheet_to_json(wb.Sheets[wb.SheetNames[0]], { header: 1, defval: '' });
      const nextMap = {};
  
      for (let i = 0; i < rows.length; i++) {
        const r = rows[i];
        if (!r || !r.length) continue;
        const isbn = normalizeCode(r[0]);
        if (!isbn || ['ISBN', 'ISBN13', 'ISBN10'].includes(isbn)) continue;
        const qty = parseInt(String(r[1] ?? '0').replace(/[^0-9-]/g, ''), 10) || 0;
        const loc = String(r[2] ?? '').trim().toUpperCase();
        const prev = getStockEntry(isbn);
        nextMap[isbn] = {
          wh2Qty: prev.wh2Qty,
          wh3Qty: prev.wh3Qty,
          sheetQty: qty,
          manualQty: prev.manualQty,
          location: loc || prev.location || '',
          remark: prev.remark || '',
          updatedBy: prev.manualQty !== null ? prev.updatedBy : 'Stock Sheet'
        };
      }
  
      stockMaster = nextMap;
      stockFile = file.name;
      await idbSetLarge(STORAGE.STOCK_MASTER, stockMaster);
      localStorage.setItem(STORAGE.STOCK_FILE, stockFile);
      renderStockHeader();
      notifyPeers();
      prog.textContent = `Loaded ${Object.keys(nextMap).length} ISBNs from ${file.name}`;
      setTimeout(() => prog.classList.add('wh-hidden'), 3500);
    }

  async function applyBulkStockPaste() {
      const ta = document.getElementById('whBulkStockPasteInput');
      if (!ta.value.trim()) return alert('Pehle lines paste karein: ISBN, wh2 stock, wh3 stock, total Qty');
      const lines = ta.value.split(/\r?\n/).map(l => l.trim()).filter(Boolean);
      const actor = currentUser ? `${currentUser.name} (${currentUser.role})` : 'Operator';
      let count = 0;
  
      for (const line of lines) {
        const parts = line.includes('\t')
          ? line.split('\t').map(s => s.trim())
          : line.split(/[,|]/).map(s => s.trim());
        const isbn = normalizeCode(parts[0] || '');
        if (!isbn || ['ISBN', 'ISBN13', 'ISBN10'].includes(isbn)) continue;
  
        const wh2 = parseInt(String(parts[1] ?? '0').replace(/[^0-9-]/g, ''), 10) || 0;
        const wh3 = parseInt(String(parts[2] ?? '0').replace(/[^0-9-]/g, ''), 10) || 0;
        const rawTot = String(parts[3] ?? '').trim();
        const parsedTot = parseInt(rawTot.replace(/[^0-9-]/g, ''), 10);
        const totalQty = (!rawTot || isNaN(parsedTot)) ? (wh2 + wh3) : Math.max(0, parsedTot);
        const loc = String(parts[4] ?? '').trim().toUpperCase();
        const prev = getStockEntry(isbn);
  
        stockMaster[isbn] = {
          wh2Qty: wh2,
          wh3Qty: wh3,
          sheetQty: totalQty,
          manualQty: totalQty,
          location: loc || prev.location || '',
          remark: `WH2:${wh2} + WH3:${wh3}`,
          updatedBy: actor,
          updatedAt: new Date().toISOString()
        };
  
        auditLogs.unshift({
          isbn,
          sheetQty: prev.sheetQty,
          manualQty: totalQty,
          location: loc || prev.location || '',
          remark: `Bulk Paste (WH2=${wh2}, WH3=${wh3}, Total=${totalQty})`,
          by: actor,
          at: new Date().toLocaleString()
        });
        count++;
      }
  
      if (!count) return alert('Koi valid ISBN line nahi mili.');
      if (stockFile === 'No stock file uploaded') stockFile = 'Bulk Pasted Stock';
      await idbSetLarge(STORAGE.STOCK_MASTER, stockMaster);
      localStorage.setItem(STORAGE.STOCK_FILE, stockFile);
      localStorage.setItem(STORAGE.AUDIT_LOGS, JSON.stringify(auditLogs));
      ta.value = '';
      renderStockHeader();
      renderStockScans();
      notifyPeers();
      alert(`${count} ISBNs update ho gaye (WH2 + WH3 + Total Qty)!`);
    }

  function handleStockManual(e) {
      e.preventDefault();
      const inp = document.getElementById('whStockManualInput');
      if (!inp.value.trim()) return;
      checkStockIsbn(inp.value, { fromCamera: false });
      inp.value = '';
      inp.focus();
    }

  function checkStockIsbn(raw, opts = { fromCamera: false }) {
      const parsed = parseStrictIsbn(raw);
      const notice = document.getElementById('whStockScanNotice');
      if (!parsed.valid) {
        notice.textContent = `⚠️ ${parsed.reason}`;
        notice.classList.remove('wh-hidden');
        setTimeout(() => notice.classList.add('wh-hidden'), 2800);
        if (!opts.fromCamera) triggerFeedback(false, 'Invalid ISBN');
        return;
      }
  
      const isbn = parsed.code;
      if (opts.fromCamera && !confirmStableCameraRead('stock', isbn, 2)) return;
      if (!canAcceptScan(`ST:${isbn}`)) return;
  
      const entry = getStockEntry(isbn);
      const eff = getEffectiveQty(entry);
      const isOk = eff > 0;
      const statusText = isOk
        ? (entry.manualQty !== null ? 'OK - MANUAL OVERRIDE' : 'OK - PACKING')
        : (entry.exists ? 'REJECT (0 STOCK)' : 'NOT IN SHEET (0)');
  
      triggerFeedback(isOk, isOk ? 'OK packing' : 'Reject');
  
      const box = document.getElementById('whStockResultBox');
      box.className = isOk ? 'wh-ok-box' : 'wh-err-box';
      box.classList.remove('wh-hidden');
      document.getElementById('whStockResultTag').textContent = statusText;
      document.getElementById('whStockResultIsbn').textContent = isbn;
      document.getElementById('whStockResultMeta').textContent =
        `WH2: ${entry.wh2Qty} | WH3: ${entry.wh3Qty} | Sheet: ${entry.sheetQty} | Manual: ${entry.manualQty ?? '-'} | Loc: ${entry.location || '-'}`;
      document.getElementById('whStockResultQty').textContent = eff;
      document.getElementById('whResultEditBtn').onclick = () => openEditModal(isbn);
      document.getElementById('whResultDeleteBtn').onclick = () => {
        const idx = stockScans.findIndex(x => x.isbn === isbn);
        if (idx !== -1) removeStockScan(idx);
        box.classList.add('wh-hidden');
      };
  
      stockScans.unshift({
        isbn,
        sheetStock: entry.sheetQty,
        manualStock: entry.manualQty ?? '',
        stock: eff,
        location: entry.location || '',
        status: statusText,
        updatedBy: currentUser ? currentUser.name : 'Operator',
        time: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
      });
      localStorage.setItem(STORAGE.STOCK_SCANS, JSON.stringify(stockScans));
      renderStockScans();
      notifyPeers();
    }

  function openEditModal(rawIsbn) {
      const isbn = normalizeCode(rawIsbn);
      if (!isbn) return alert('Pehle ISBN likhein ya scan karein.');
      editingIsbn = isbn;
      const entry = getStockEntry(isbn);
      document.getElementById('whEditModalIsbn').textContent = isbn;
      document.getElementById('whEditModalSheetQty').textContent = entry.sheetQty;
      document.getElementById('whEditModalManualQty').value = entry.manualQty !== null ? entry.manualQty : entry.sheetQty;
      document.getElementById('whEditModalLocation').value = entry.location || '';
      document.getElementById('whEditModalRemark').value = entry.remark || '';
      document.getElementById('whEditIsbnModal').classList.remove('wh-hidden');
    }

  function closeEditModal() {
      editingIsbn = null;
      document.getElementById('whEditIsbnModal').classList.add('wh-hidden');
    }

  function saveManualIsbnEdit() {
      if (!editingIsbn) return;
      const manualQty = Math.max(0, parseInt(document.getElementById('whEditModalManualQty').value || '0', 10) || 0);
      const loc = (document.getElementById('whEditModalLocation').value || '').trim().toUpperCase();
      const remark = (document.getElementById('whEditModalRemark').value || '').trim();
      const prev = getStockEntry(editingIsbn);
      const actor = currentUser ? `${currentUser.name} (${currentUser.role})` : 'Operator';
  
      stockMaster[editingIsbn] = {
        wh2Qty: prev.wh2Qty,
        wh3Qty: prev.wh3Qty,
        sheetQty: prev.sheetQty,
        manualQty,
        location: loc,
        remark,
        updatedBy: actor,
        updatedAt: new Date().toISOString()
      };
  
      const newStatus = manualQty > 0 ? 'OK - MANUAL OVERRIDE' : 'REJECT (0 MANUAL)';
      let updatedExisting = false;
      stockScans = stockScans.map(s => {
        if (s.isbn !== editingIsbn) return s;
        updatedExisting = true;
        return { ...s, sheetStock: prev.sheetQty, manualStock: manualQty, stock: manualQty, location: loc, status: newStatus, updatedBy: actor };
      });
  
      if (!updatedExisting) {
        stockScans.unshift({
          isbn: editingIsbn,
          sheetStock: prev.sheetQty,
          manualStock: manualQty,
          stock: manualQty,
          location: loc,
          status: newStatus,
          updatedBy: actor,
          time: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
        });
      }
  
      auditLogs.unshift({
        isbn: editingIsbn,
        sheetQty: prev.sheetQty,
        manualQty,
        location: loc,
        remark,
        by: actor,
        at: new Date().toLocaleString()
      });
  
      idbSetLarge(STORAGE.STOCK_MASTER, stockMaster);
      localStorage.setItem(STORAGE.STOCK_SCANS, JSON.stringify(stockScans));
      localStorage.setItem(STORAGE.AUDIT_LOGS, JSON.stringify(auditLogs));
      renderStockHeader();
      renderStockScans();
      notifyPeers();
      closeEditModal();
      triggerFeedback(manualQty > 0, 'Updated');
    }

  function removeStockScan(idx) {
      const item = stockScans[idx];
      if (!item) return;
      lastDeletedStockScan = { item, idx };
      stockScans.splice(idx, 1);
      localStorage.setItem(STORAGE.STOCK_SCANS, JSON.stringify(stockScans));
      document.getElementById('whUndoDeletedIsbnText').textContent = item.isbn;
      document.getElementById('whStockUndoBanner').classList.remove('wh-hidden');
      renderStockScans();
      notifyPeers();
    }

  function undoLastStockDelete() {
      if (!lastDeletedStockScan) return;
      stockScans.splice(Math.min(lastDeletedStockScan.idx, stockScans.length), 0, lastDeletedStockScan.item);
      lastDeletedStockScan = null;
      localStorage.setItem(STORAGE.STOCK_SCANS, JSON.stringify(stockScans));
      document.getElementById('whStockUndoBanner').classList.add('wh-hidden');
      renderStockScans();
      notifyPeers();
    }

  function clearStockScans() {
      if (!confirm('Clear all scanned ISBNs?')) return;
      stockScans = [];
      localStorage.setItem(STORAGE.STOCK_SCANS, '[]');
      renderStockScans();
      notifyPeers();
    }

  async function clearStockMaster() {
      if (!confirm('Reset entire Stock Master?')) return;
      stockMaster = {};
      stockFile = 'No stock file uploaded';
      await idbDeleteLarge(STORAGE.STOCK_MASTER);
      localStorage.removeItem(STORAGE.STOCK_FILE);
      renderStockHeader();
      notifyPeers();
    }

  function copyStockOk() {
      const ok = stockScans.filter(x => x.status.startsWith('OK')).map(x => x.isbn);
      if (!ok.length) return alert('No OK ISBNs');
      navigator.clipboard.writeText(ok.join('\n'));
      alert(`${ok.length} OK ISBNs copied!`);
    }

  function renderStockHeader() {
      document.getElementById('whStockMasterCount').textContent = `${Object.keys(stockMaster).length.toLocaleString()} ISBNs`;
      document.getElementById('whStockFileLabel').textContent = stockFile;
    }

  function renderStockScans() {
      const okCnt = stockScans.filter(x => x.status.startsWith('OK')).length;
      document.getElementById('whStAllCnt').textContent = stockScans.length;
      document.getElementById('whStOkCnt').textContent = okCnt;
      document.getElementById('whStRejCnt').textContent = stockScans.length - okCnt;
  
      const el = document.getElementById('whStockScanList');
      if (!stockScans.length) {
        el.innerHTML = `<div style="color:#64748b; text-align:center; padding:16px;">Abhi koi ISBN scan nahi hua hai.</div>`;
        return;
      }
      el.innerHTML = stockScans.map((it, idx) => {
        const ok = it.status.startsWith('OK');
        const m = getStockEntry(it.isbn);
        return `
          <div class="wh-item-row" style="border-color:${ok ? '#1e293b' : '#be123c'};">
            <div>
              <strong style="font-family:monospace;">${it.isbn}</strong>
              <span class="wh-pill" style="margin-left:6px; color:${ok ? '#34d399' : '#fb7185'};">${it.status}</span>
              <div style="font-size:0.75rem; color:#94a3b8; font-family:monospace; margin-top:2px;">
                Sheet: ${it.sheetStock ?? m.sheetQty} • Manual: ${it.manualStock !== '' ? it.manualStock : (m.manualQty ?? '-')} • Effective: ${it.stock} • Loc: ${it.location || m.location || '-'}
              </div>
            </div>
            <div class="wh-row">
              <button type="button" class="wh-btn wh-btn-amber" onclick="WhOps.openEditModal('${it.isbn}')">✏️ Edit</button>
              <span style="font-size:0.74rem; color:#64748b; font-family:monospace;">${it.time}</span>
              <button type="button" class="wh-btn wh-btn-red" onclick="WhOps.removeStockScan(${idx})">🗑️</button>
            </div>
          </div>
        `;
      }).join('');
    }

  function exportStockExcel() {
      const wb = XLSX.utils.book_new();
      const scanRows = stockScans.map(it => {
        const m = getStockEntry(it.isbn);
        const sheetStock = it.sheetStock !== undefined ? it.sheetStock : m.sheetQty;
        const manualStock = (it.manualStock !== undefined && it.manualStock !== '') ? Number(it.manualStock) : (m.manualQty !== null ? m.manualQty : '');
        const finalStock = manualStock !== '' ? manualStock : sheetStock;
        return {
          'ISBN': it.isbn,
          'Sheet Stock': sheetStock,
          'Manual Updated Stock': manualStock,
          'Final Effective Stock': finalStock,
          'Warehouse Location': it.location || m.location || '',
          'Packing Status': it.status,
          'Remark': m.remark || '',
          'Updated By': it.updatedBy || m.updatedBy || '',
          'Scan Time': it.time
        };
      });
      if (scanRows.length) XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(scanRows), 'ISBN_Packing_Report');
  
      const masterRows = Object.keys(stockMaster).map(isbn => {
        const m = getStockEntry(isbn);
        return {
          'ISBN': isbn,
          'WH2 Stock': m.wh2Qty,
          'WH3 Stock': m.wh3Qty,
          'Sheet Stock': m.sheetQty,
          'Manual Updated Stock': m.manualQty ?? '',
          'Final Effective Stock': getEffectiveQty(m),
          'Warehouse Location': m.location || '',
          'Remark': m.remark || '',
          'Updated By': m.updatedBy || ''
        };
      });
      if (masterRows.length) XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(masterRows), 'Stock_Master');
      if (!wb.SheetNames.length) return alert('Export karne ke liye koi data nahi hai.');
      XLSX.writeFile(wb, `ISBN_Packing_Stock_${new Date().toISOString().slice(0, 10)}.xlsx`);
    }

  return { getStockEntry, getEffectiveQty, handleStockUpload, applyBulkStockPaste, handleStockManual, checkStockIsbn, openEditModal, closeEditModal, saveManualIsbnEdit, removeStockScan, undoLastStockDelete, clearStockScans, clearStockMaster, copyStockOk, renderStockHeader, renderStockScans, exportStockExcel };
})();
