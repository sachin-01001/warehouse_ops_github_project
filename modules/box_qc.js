// Dedicated Module: Box QC Scanner
// Connected to index.html

window.BoxQcModule = (() => {
  async function handleSheetUpload(e) {
      const file = e.target.files[0];
      e.target.value = '';
      if (!file || !validateMax300MB(file)) return;
      const buf = await file.arrayBuffer();
      const wb = XLSX.read(new Uint8Array(buf), { type: 'array', dense: true });
      const rows = XLSX.utils.sheet_to_json(wb.Sheets[wb.SheetNames[0]], { header: 1, defval: '' });
      if (!rows.length) return;
  
      let cDate = 0, cPacker = 1, cBoxNo = 2, cSeries = 3, cScanIsbn = 4, cQty = 5, cWeight = 6, cLoc = 9, cTitle = 16, cCaseQty = 19, cColZ = 25, cAuthor = -1;
      const headers = rows[0].map(h => String(h || '').trim().toLowerCase());
      const hasHeader = headers.some(h => h.includes('box') || h.includes('isbn') || h.includes('case'));
      if (hasHeader) {
        headers.forEach((h, i) => {
          if (h === 'date') cDate = i;
          else if (h.includes('packer') || h.includes('packing person')) cPacker = i;
          else if (h === 'box no') cBoxNo = i;
          else if (h.includes('series')) cSeries = i;
          else if (h.includes('isbn') || h.includes('fnsku')) cScanIsbn = i;
          else if (h === 'weight' || h.includes('weight')) cWeight = i;
          else if (h.includes('location')) cLoc = i;
          else if (h === 'title') cTitle = i;
          else if (h.includes('author')) cAuthor = i;
          else if (h.includes('case qty')) cCaseQty = i;
          else if (h === 'qty' && cCaseQty === 19) cQty = i;
          else if (h.includes('check') || h === 'col z') cColZ = i;
        });
      }
  
      const parsed = {};
      for (let i = hasHeader ? 1 : 0; i < rows.length; i++) {
        const r = rows[i];
        const series = normalizeCode(r[cSeries]) || normalizeCode(r[cBoxNo]);
        if (!series) continue;
        const zRaw = String(r[cColZ] ?? '').trim();
        const isCheck = zRaw.toLowerCase() === 'check';
        parsed[series] = {
          series,
          boxNo: normalizeCode(r[cBoxNo]) || series,
          date: String(r[cDate] || '').slice(0, 10),
          packer: String(r[cPacker] || '').trim(),
          weight: String(r[cWeight] || '-').trim(),
          location: String(r[cLoc] || '-').trim(),
          expectedIsbn: normalizeCode(r[cScanIsbn]),
          title: String(r[cTitle] || '-').trim(),
          author: cAuthor >= 0 ? String(r[cAuthor] || '-').trim() : '-',
          caseQty: parseInt(String(r[cCaseQty] || r[cQty] || '0').replace(/[^0-9]/g, ''), 10) || 0,
          colZStatus: isCheck ? 'Check' : (zRaw || 'Blank'),
          isCheckBox: isCheck
        };
      }
  
      boxesMap = parsed;
      fileName = file.name;
      await idbSetLarge(STORAGE.BOXES, boxesMap);
      localStorage.setItem(STORAGE.FILE, fileName);
      renderQcHeader();
      renderCheckStatusPage();
      notifyPeers();
    }

  function parsePasteRows(txt) {
      const lines = txt.split(/\r?\n/).filter(l => l.trim());
      const hasTab = lines.some(l => l.includes('\t'));
      return lines.map(l => hasTab ? l.split('\t').map(c => c.trim()) : l.split(',').map(c => c.trim()));
    }

  function previewPasteColumns() {
      const txt = document.getElementById('whPackingPasteInput').value || '';
      const box = document.getElementById('whPasteMapperBox');
      const rows = parsePasteRows(txt);
      if (!rows.length) { box.classList.add('wh-hidden'); return; }
      const maxCols = Math.max(...rows.map(r => r.length));
      const hasHeader = document.getElementById('whPasteHasHeader').checked;
      const hRow = hasHeader ? rows[0] : [];
      const opts = Array.from({ length: maxCols }, (_, i) => `<option value="${i}">Col ${i + 1}${hRow[i] ? ` (${hRow[i]})` : ''}</option>`).join('') + `<option value="-1">-- None --</option>`;
      [
        { id: 'whMapSeries', kw: ['series', 'box'] },
        { id: 'whMapIsbn', kw: ['isbn', 'fnsku', 'barcode'] },
        { id: 'whMapQty', kw: ['case', 'qty', 'quantity'] },
        { id: 'whMapTitle', kw: ['title', 'book'] },
        { id: 'whMapLoc', kw: ['loc', 'rack'] },
        { id: 'whMapCheck', kw: ['check', 'z'] }
      ].forEach((m, idx) => {
        const sel = document.getElementById(m.id);
        sel.innerHTML = opts;
        let match = hasHeader ? hRow.findIndex(h => m.kw.some(k => String(h).toLowerCase().includes(k))) : -1;
        sel.value = String(match >= 0 ? match : (idx < maxCols ? idx : -1));
      });
      box.classList.remove('wh-hidden');
    }

  async function applyPastedPackingSheet() {
      const rows = parsePasteRows(document.getElementById('whPackingPasteInput').value || '');
      if (!rows.length) return alert('Pehle rows paste karein.');
      previewPasteColumns();
      const start = document.getElementById('whPasteHasHeader').checked && rows.length > 1 ? 1 : 0;
      const cS = +document.getElementById('whMapSeries').value;
      const cI = +document.getElementById('whMapIsbn').value;
      const cQ = +document.getElementById('whMapQty').value;
      const cT = +document.getElementById('whMapTitle').value;
      const cL = +document.getElementById('whMapLoc').value;
      const cZ = +document.getElementById('whMapCheck').value;
  
      let added = 0;
      for (let i = start; i < rows.length; i++) {
        const r = rows[i];
        const series = cS >= 0 ? normalizeCode(r[cS]) : '';
        if (!series) continue;
        const zRaw = cZ >= 0 ? String(r[cZ] || '').trim() : '';
        const isChk = ['check', 'yes', 'true', '1'].includes(zRaw.toLowerCase());
        boxesMap[series] = {
          series,
          boxNo: series,
          date: new Date().toISOString().slice(0, 10),
          packer: currentUser ? currentUser.name : '',
          weight: '-',
          location: cL >= 0 ? (r[cL] || '-') : '-',
          expectedIsbn: cI >= 0 ? normalizeCode(r[cI]) : '',
          title: cT >= 0 ? (r[cT] || '-') : '-',
          author: '-',
          caseQty: cQ >= 0 ? (parseInt(String(r[cQ] || '0').replace(/[^0-9]/g, ''), 10) || 0) : 0,
          colZStatus: isChk ? 'Check' : (zRaw || 'Blank'),
          isCheckBox: isChk
        };
        added++;
      }
      fileName = 'Pasted Packing Sheet';
      await idbSetLarge(STORAGE.BOXES, boxesMap);
      localStorage.setItem(STORAGE.FILE, fileName);
      document.getElementById('whPackingPasteInput').value = '';
      document.getElementById('whPasteMapperBox').classList.add('wh-hidden');
      renderQcHeader();
      renderCheckStatusPage();
      notifyPeers();
      alert(`${added} boxes loaded!`);
    }

  function renderQcHeader() {
      const keys = Object.keys(boxesMap);
      document.getElementById('whBoxCountText').textContent = `${keys.length} Boxes`;
      document.getElementById('whFileNameText').textContent = fileName;
      document.getElementById('whBoxSeriesList').innerHTML = keys.map(k => `<option value="${k}">`).join('');
      document.getElementById('whBoxChips').innerHTML = keys.map(k => {
        const isSaved = Boolean(savedQc[k]);
        const isChk = boxesMap[k]?.isCheckBox;
        return `<button type="button" class="wh-btn" style="padding:4px 10px; font-family:monospace; border-color:${isSaved ? '#10b981' : '#334155'};" onclick="WhOps.selectChip('${k}')">${k}${isChk ? ' [CHK]' : ''}${isSaved ? ' ✓' : ''}</button>`;
      }).join('');
    }

  function selectChip(series) {
      document.getElementById('whBoxSeriesInput').value = series;
      showBox(series);
    }

  function openBox() {
      const val = normalizeCode(document.getElementById('whBoxSeriesInput').value);
      const msg = document.getElementById('whBoxMessage');
      if (!val || !boxesMap[val]) {
        msg.textContent = val ? `"${val}" box nahi mila.` : 'Box Series likhein.';
        msg.classList.remove('wh-hidden');
        return;
      }
      msg.classList.add('wh-hidden');
      showBox(val);
    }

  function showBox(series) {
      const box = boxesMap[series];
      if (!box) return;
      activeSeries = series;
      localStorage.setItem(STORAGE.ACTIVE, series);
      if (!drafts[series]) drafts[series] = savedQc[series] ? [...savedQc[series].scans] : [];
  
      document.getElementById('whDetSeries').textContent = box.series;
      document.getElementById('whDetBoxNo').textContent = box.boxNo;
      document.getElementById('whDetCaseQty').textContent = box.caseQty;
      document.getElementById('whDetExpectedIsbn').textContent = box.expectedIsbn || '-';
      document.getElementById('whDetTitle').textContent = box.title;
      document.getElementById('whDetAuthor').textContent = box.author;
      document.getElementById('whDetWeight').textContent = box.weight;
      document.getElementById('whDetLocation').textContent = box.location;
      document.getElementById('whDetPacker').textContent = box.packer || '-';
      document.getElementById('whDetColZBadge').textContent = box.isCheckBox ? 'Col Z: Check' : `Col Z: ${box.colZStatus || 'Blank'}`;
      document.getElementById('whToggleCheckBtn').textContent = box.isCheckBox ? 'Unmark Check' : 'Mark Col Z: Check';
      document.getElementById('whBoxDetailCard').classList.remove('wh-hidden');
      renderBoxScans();
    }

  function toggleActiveBoxCheckStatus() {
      if (!activeSeries || !boxesMap[activeSeries]) return;
      boxesMap[activeSeries].isCheckBox = !boxesMap[activeSeries].isCheckBox;
      boxesMap[activeSeries].colZStatus = boxesMap[activeSeries].isCheckBox ? 'Check' : 'Blank';
      idbSetLarge(STORAGE.BOXES, boxesMap);
      showBox(activeSeries);
      renderQcHeader();
      renderCheckStatusPage();
      notifyPeers();
    }

  function handleScanSubmit(e) {
      e.preventDefault();
      const inp = document.getElementById('whScanIsbnInput');
      if (!inp.value.trim()) return;
      addBoxScan(inp.value, { fromCamera: false });
      inp.value = '';
      inp.focus();
    }

  function addBoxScan(raw, opts = { fromCamera: false }) {
      if (!activeSeries || !boxesMap[activeSeries]) return;
      const code = normalizeCode(raw);
      if (code.length < 6) return;
      if (opts.fromCamera && !confirmStableCameraRead('qc', code, 2)) return;
      if (!canAcceptScan(`QC:${activeSeries}:${code}`)) return;
  
      const box = boxesMap[activeSeries];
      const matched = box.expectedIsbn ? code === box.expectedIsbn : true;
      if (!drafts[activeSeries]) drafts[activeSeries] = [];
      drafts[activeSeries].unshift({
        isbn: code,
        matched,
        scannedBy: currentUser ? currentUser.name : 'Operator',
        time: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
      });
      localStorage.setItem(STORAGE.DRAFTS, JSON.stringify(drafts));
  
      const cnt = drafts[activeSeries].length;
      if (!matched) triggerFeedback(false, 'Mismatch');
      else if (box.caseQty > 0 && cnt === box.caseQty) triggerFeedback(true, `${cnt} of ${box.caseQty} Complete`);
      else if (box.caseQty > 0 && cnt > box.caseQty) triggerFeedback(false, 'Excess quantity');
      else triggerFeedback(true, `${cnt}`);
  
      renderBoxScans();
      notifyPeers();
    }

  function renderBoxScans() {
      const box = boxesMap[activeSeries];
      if (!box) return;
      const list = drafts[activeSeries] || [];
      const mismatch = list.filter(x => !x.matched).length;
      document.getElementById('whMatchQtyText').textContent = `${list.length} / ${box.caseQty}`;
  
      const banner = document.getElementById('whMatchStatusBanner');
      if (mismatch > 0) {
        banner.style.color = '#fb7185';
        banner.textContent = `MISMATCH (${mismatch} wrong scan) • Pending: ${Math.max(0, box.caseQty - list.length)}`;
      } else if (list.length === box.caseQty && list.length > 0) {
        banner.style.color = '#34d399';
        banner.textContent = `MATCH — ${list.length}/${box.caseQty} Complete`;
      } else if (list.length > box.caseQty) {
        banner.style.color = '#fbbf24';
        banner.textContent = `EXCESS QTY (+${list.length - box.caseQty})`;
      } else {
        banner.style.color = '#38bdf8';
        banner.textContent = `Pending Qty: ${Math.max(0, box.caseQty - list.length)}`;
      }
  
      document.getElementById('whScannedList').innerHTML = list.map((it, idx) => `
        <div class="wh-item-row" style="border-color:${it.matched ? '#1e293b' : '#be123c'};">
          <div>
            <strong style="color:${it.matched ? '#34d399' : '#fb7185'};">${it.matched ? 'MATCH' : 'MISMATCH'}</strong>
            <span style="font-family:monospace; margin-left:8px;">${it.isbn}</span>
          </div>
          <div class="wh-row">
            <span style="font-size:0.74rem; color:#94a3b8; font-family:monospace;">${it.time}</span>
            <button type="button" class="wh-btn wh-btn-red" onclick="WhOps.removeBoxScan(${idx})">🗑️</button>
          </div>
        </div>
      `).join('');
    }

  function removeBoxScan(idx) {
      if (!activeSeries || !drafts[activeSeries]) return;
      drafts[activeSeries].splice(idx, 1);
      localStorage.setItem(STORAGE.DRAFTS, JSON.stringify(drafts));
      renderBoxScans();
      notifyPeers();
    }

  function resetBoxScans() {
      if (!activeSeries) return;
      drafts[activeSeries] = [];
      localStorage.setItem(STORAGE.DRAFTS, JSON.stringify(drafts));
      renderBoxScans();
      notifyPeers();
    }

  function saveBoxQc() {
      if (!activeSeries || !boxesMap[activeSeries]) return;
      const box = boxesMap[activeSeries];
      const scans = drafts[activeSeries] || [];
      const mismatch = scans.filter(s => !s.matched).length;
      const isOk = mismatch === 0 && scans.length === box.caseQty && box.caseQty > 0;
      savedQc[activeSeries] = {
        ...box,
        qcVerifiedBy: currentUser ? currentUser.name : 'Operator',
        scannedQty: scans.length,
        status: isOk ? 'OK' : (mismatch > 0 ? 'ISBN MISMATCH' : `QTY MISMATCH (${scans.length}/${box.caseQty})`),
        qcState: isOk ? 'OK' : 'PENDING',
        scans: [...scans],
        savedAt: new Date().toLocaleString()
      };
      localStorage.setItem(STORAGE.SAVED, JSON.stringify(savedQc));
      triggerFeedback(isOk, isOk ? 'Box saved okay' : 'Box saved pending');
      renderQcHeader();
      renderSavedList();
      renderCheckStatusPage();
      notifyPeers();
    }

  function renderSavedList() {
      const items = Object.values(savedQc);
      document.getElementById('whSavedCount').textContent = items.length;
      document.getElementById('whSavedList').innerHTML = items.map(it => `
        <div class="wh-item-row">
          <div>
            <strong style="font-family:monospace;">${it.series}</strong>
            <span class="wh-pill" style="margin-left:6px; color:${it.qcState === 'OK' ? '#34d399' : '#fb7185'};">${it.status}</span>
            <div style="font-size:0.75rem; color:#94a3b8; font-family:monospace;">ISBN: ${it.expectedIsbn} • Qty: ${it.scannedQty}/${it.caseQty}</div>
          </div>
          <button type="button" class="wh-btn" onclick="WhOps.selectChip('${it.series}')">Open</button>
        </div>
      `).join('');
    }

  function exportQcExcel() {
      const items = Object.values(savedQc);
      if (!items.length) return alert('Kam se kam ek box QC save karein.');
      const rows = items.map(it => ({
        'Box Series': it.series,
        'BOX NO': it.boxNo,
        'Col Z Check': boxesMap[it.series]?.isCheckBox ? 'Check' : 'Blank',
        'Title': it.title,
        'Author': it.author,
        'Label ISBN / FNSKU': it.expectedIsbn,
        'Case Qty': it.caseQty,
        'Scanned Qty': it.scannedQty,
        'QC Status': it.qcState,
        'Detail Status': it.status,
        'Location': it.location,
        'Packer': it.packer,
        'QC Verified By': it.qcVerifiedBy,
        'Saved At': it.savedAt
      }));
      const wb = XLSX.utils.book_new();
      XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(rows), 'Box_QC_Report');
      XLSX.writeFile(wb, `Box_QC_Report_${new Date().toISOString().slice(0, 10)}.xlsx`);
    }

  async function clearQcData() {
      if (!confirm('Reset Packing Sheet & QC Data?')) return;
      await idbDeleteLarge(STORAGE.BOXES);
      [STORAGE.BOXES, STORAGE.FILE, STORAGE.SAVED, STORAGE.ACTIVE, STORAGE.DRAFTS].forEach(k => localStorage.removeItem(k));
      boxesMap = {}; savedQc = {}; drafts = {}; activeSeries = ''; fileName = 'No packing sheet uploaded';
      document.getElementById('whBoxDetailCard').classList.add('wh-hidden');
      renderQcHeader(); renderSavedList(); renderCheckStatusPage(); notifyPeers();
    }

  return { handleSheetUpload, parsePasteRows, previewPasteColumns, applyPastedPackingSheet, renderQcHeader, selectChip, openBox, showBox, toggleActiveBoxCheckStatus, handleScanSubmit, addBoxScan, renderBoxScans, removeBoxScan, resetBoxScans, saveBoxQc, renderSavedList, exportQcExcel, clearQcData };
})();
